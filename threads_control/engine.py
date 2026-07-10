from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import datetime
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo

from .ai import StructuredAnalyzer
from .db import Database
from .models import ApprovalStatus, PipelineMode, PipelineStatus, PipelineUpdate
from .policy import GateDecision, policy_gate
from .profiles import (
    AccountDetectionError,
    AccountMismatchError,
    LoginRequiredError,
    ProfileError,
    ProfileManager,
    discover_keyword,
    discover_url,
    hide_reply,
    publish_comment,
    verify_expected_account,
)
from .security import redact_sensitive, sanitize_log_fields


class PipelineStopped(RuntimeError):
    pass


class PipelineEngine:
    def __init__(
        self,
        db: Database,
        profiles: ProfileManager,
        *,
        discover_keyword_fn: Callable[..., Awaitable[list[Any]]] = discover_keyword,
        discover_url_fn: Callable[..., Awaitable[list[Any]]] = discover_url,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        analyzer: StructuredAnalyzer | None = None,
    ):
        self.db = db
        self.profiles = profiles
        self.discover_keyword = discover_keyword_fn
        self.discover_url = discover_url_fn
        self.sleep = sleep_fn
        self.analyzer = analyzer or StructuredAnalyzer(db)
        self.tasks: dict[str, asyncio.Task[None]] = {}
        self.pause_events: dict[str, asyncio.Event] = {}
        self.stop_events: dict[str, asyncio.Event] = {}
        self.account_locks: dict[str, asyncio.Lock] = {}
        self.account_kills: set[str] = set()
        self.failure_counts: dict[str, int] = {}
        self.kill_switch = False
        self.runtime: dict[str, dict[str, Any]] = {}
        self.account_confirmations: dict[str, asyncio.Future[str]] = {}
        self._semaphore = asyncio.Semaphore(int(self.db.get_setting("concurrency_limit", 2)))

    def snapshot(self) -> dict[str, Any]:
        active = {key: dict(value) for key, value in self.runtime.items()}
        return {
            "kill_switch": self.kill_switch,
            "account_kills": sorted(self.account_kills),
            "active": active,
            "running_count": sum(not task.done() for task in self.tasks.values()),
        }

    async def start(self, pipeline_id: str) -> None:
        current = self.tasks.get(pipeline_id)
        if current and not current.done():
            raise RuntimeError("Pipeline đang chạy.")
        pipeline = self.db.get_pipeline(pipeline_id)
        if not pipeline:
            raise KeyError("Không tìm thấy pipeline.")
        if self.kill_switch:
            raise RuntimeError("Kill switch toàn hệ thống đang bật.")
        if pipeline["account_profile"].casefold() in self.account_kills:
            raise RuntimeError("Kill switch của account đang bật.")
        pause = asyncio.Event()
        pause.set()
        self.pause_events[pipeline_id] = pause
        self.stop_events[pipeline_id] = asyncio.Event()
        self.db.reset_pipeline_counters(pipeline_id)
        self.tasks[pipeline_id] = asyncio.create_task(self._run_with_retry(pipeline_id), name=f"pipeline:{pipeline_id}")

    async def start_many(self, pipeline_ids: list[str]) -> dict[str, str]:
        result: dict[str, str] = {}
        for pipeline_id in pipeline_ids:
            try:
                await self.start(pipeline_id)
                result[pipeline_id] = "started"
            except Exception as exc:
                result[pipeline_id] = redact_sensitive(str(exc))
        return result

    async def pause(self, pipeline_id: str) -> None:
        event = self.pause_events.get(pipeline_id)
        if not event or pipeline_id not in self.tasks or self.tasks[pipeline_id].done():
            raise RuntimeError("Pipeline không ở trạng thái có thể pause.")
        event.clear()
        self.db.set_pipeline_runtime(pipeline_id, PipelineStatus.PAUSED.value)
        self._set_runtime(pipeline_id, step="paused")

    async def resume(self, pipeline_id: str) -> None:
        event = self.pause_events.get(pipeline_id)
        if not event:
            raise RuntimeError("Pipeline chưa được khởi chạy.")
        event.set()
        self.db.set_pipeline_runtime(pipeline_id, PipelineStatus.RUNNING.value)
        self._set_runtime(pipeline_id, step="resuming")

    async def stop(self, pipeline_id: str) -> None:
        event = self.stop_events.get(pipeline_id)
        if event:
            event.set()
        pause = self.pause_events.get(pipeline_id)
        if pause:
            pause.set()
        task = self.tasks.get(pipeline_id)
        if task and not task.done():
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(task), timeout=8)
        self.db.set_pipeline_runtime(pipeline_id, PipelineStatus.STOPPED.value)

    async def stop_all(self) -> None:
        self.kill_switch = True
        await asyncio.gather(*(self.stop(pipeline_id) for pipeline_id in list(self.tasks)), return_exceptions=True)

    def reset_kill_switch(self) -> None:
        self.kill_switch = False

    def reload_limits(self) -> None:
        if self.snapshot()["running_count"]:
            return
        self._semaphore = asyncio.Semaphore(int(self.db.get_setting("concurrency_limit", 2)))

    async def kill_account(self, account: str) -> None:
        key = account.casefold()
        self.account_kills.add(key)
        pipeline_ids = [item["pipeline_id"] for item in self.db.list_pipelines() if item["account_profile"].casefold() == key]
        await asyncio.gather(*(self.stop(pipeline_id) for pipeline_id in pipeline_ids), return_exceptions=True)

    def reset_account(self, account: str) -> None:
        self.account_kills.discard(account.casefold())
        self.failure_counts.pop(account.casefold(), None)

    async def retry(self, pipeline_id: str) -> None:
        self.db.update_pipeline(pipeline_id, PipelineUpdate(status=PipelineStatus.READY))
        await self.start(pipeline_id)

    async def publish_approval(self, approval_id: str) -> dict[str, Any]:
        approval = self.db.get_approval(approval_id)
        if not approval:
            raise KeyError("Không tìm thấy approval.")
        if approval["status"] != ApprovalStatus.APPROVED.value:
            raise RuntimeError("Chỉ được publish draft đã được Approve.")
        pipeline = self.db.get_pipeline(approval["pipeline_id"])
        if not pipeline:
            raise KeyError("Pipeline không còn tồn tại.")
        profile = self.db.get_profile_by_name(pipeline["account_profile"])
        if not profile or not profile["enabled"]:
            raise RuntimeError("Profile không tồn tại hoặc đã bị tắt.")
        text = approval.get("edited_draft") or approval["draft"]
        async with self._semaphore, self.account_locks.setdefault(profile["profile_name"].casefold(), asyncio.Lock()):
            async with self.profiles.session(profile) as session:
                await session.page.goto("https://www.threads.com/", wait_until="domcontentloaded", timeout=60_000)
                await verify_expected_account(session.page, profile["expected_username"])
                await publish_comment(session.page, approval["post_url"], text)
        updated = self.db.update_approval(approval_id, ApprovalStatus.PUBLISHED.value)
        self._log(pipeline["pipeline_id"], profile["profile_name"], "publish_approved", url=approval["post_url"], decision="explicit_user_publish", result="published", approval_user="local-owner")
        return updated or {}

    def confirm_account(self, pipeline_id: str, username: str) -> None:
        future = self.account_confirmations.get(pipeline_id)
        if not future or future.done():
            raise RuntimeError("Pipeline không chờ xác nhận account.")
        future.set_result(username)

    async def _run_with_retry(self, pipeline_id: str) -> None:
        pipeline = self.db.get_pipeline(pipeline_id)
        if not pipeline:
            return
        account = pipeline["account_profile"]
        max_retries = int(self.db.get_setting("max_retries", 2))
        execution_id = self.db.create_execution(pipeline_id)
        last_error = ""
        retry_count = 0
        try:
            while retry_count <= max_retries:
                try:
                    await self._run_once(pipeline_id)
                    final = self.db.get_pipeline(pipeline_id)
                    self.db.finish_execution(execution_id, final["status"] if final else "success", retry_count=retry_count)
                    self.failure_counts[account.casefold()] = 0
                    return
                except PipelineStopped:
                    self.db.set_pipeline_runtime(pipeline_id, PipelineStatus.STOPPED.value)
                    self.db.finish_execution(execution_id, PipelineStatus.STOPPED.value, retry_count=retry_count)
                    return
                except (AccountMismatchError, LoginRequiredError) as exc:
                    last_error = redact_sensitive(str(exc))
                    break
                except Exception as exc:
                    last_error = redact_sensitive(str(exc))
                    if retry_count >= max_retries:
                        break
                    retry_count += 1
                    self._set_runtime(pipeline_id, step="retry_backoff", retry_count=retry_count, error=last_error)
                    self._log(pipeline_id, account, "retry", error=last_error, retry_count=retry_count)
                    await self.sleep(min(30, 2 ** (retry_count - 1)))
            self.db.set_pipeline_runtime(pipeline_id, PipelineStatus.FAILED.value, error=last_error)
            self.db.finish_execution(execution_id, PipelineStatus.FAILED.value, last_error, retry_count)
            failures = self.failure_counts.get(account.casefold(), 0) + 1
            self.failure_counts[account.casefold()] = failures
            if failures >= 3:
                self.account_kills.add(account.casefold())
                self._log(pipeline_id, account, "circuit_breaker", decision="account_kill", error=last_error)
        finally:
            self.runtime.pop(pipeline_id, None)

    async def _run_once(self, pipeline_id: str) -> None:
        pipeline = self.db.get_pipeline(pipeline_id)
        if not pipeline:
            raise KeyError("Không tìm thấy pipeline.")
        profile = self.db.get_profile_by_name(pipeline["account_profile"])
        if not profile or not profile["enabled"]:
            raise RuntimeError("Profile mapping không tồn tại hoặc đã bị tắt.")
        if profile["expected_username"].casefold().lstrip("@") != pipeline["expected_username"].casefold().lstrip("@"):
            raise AccountMismatchError("Username pipeline không khớp profile mapping.")
        account_key = profile["profile_name"].casefold()
        account_lock = self.account_locks.setdefault(account_key, asyncio.Lock())
        counters = {"processed_count": 0, "success_count": 0, "failed_count": 0, "skipped_count": 0, "approval_count": 0}
        self.db.set_pipeline_runtime(pipeline_id, PipelineStatus.RUNNING.value, counters=counters)
        self._set_runtime(pipeline_id, account=profile["profile_name"], step="queued", keyword="", url="", ai_decision="", retry_count=0)
        self._log(pipeline_id, profile["profile_name"], "queued", result=f"account:{profile['profile_name']}")
        async with self._semaphore, account_lock:
            self._check_control(pipeline_id, account_key)
            async with self.profiles.session(profile) as session:
                self._set_runtime(pipeline_id, step="account_verification")
                await session.page.goto("https://www.threads.com/", wait_until="domcontentloaded", timeout=60_000)
                try:
                    username = await verify_expected_account(session.page, pipeline["expected_username"])
                except AccountDetectionError:
                    username = await self._wait_manual_account(pipeline_id, pipeline["expected_username"], account_key)
                self.db.set_profile_status(profile["id"], "verified", login_check=True)
                self._log(pipeline_id, profile["profile_name"], "account_verification", decision=f"@{username}", result="verified")
                sources: list[tuple[str, str]] = [("keyword", value) for value in pipeline["keywords"]] + [("url", value) for value in pipeline["source_urls"]]
                if not sources:
                    raise RuntimeError("Pipeline chưa có keyword hoặc source URL.")
                for source_type, source in sources:
                    await self._wait_if_paused(pipeline_id, account_key)
                    remaining = pipeline["target_count"] - counters["processed_count"]
                    if remaining <= 0:
                        break
                    self._set_runtime(pipeline_id, step="discovery", keyword=source if source_type == "keyword" else "", url=source if source_type == "url" else "")
                    timeout = int(self.db.get_setting("request_timeout_seconds", 60))
                    discovery = self.discover_keyword(session.page, source, remaining) if source_type == "keyword" else self.discover_url(session.page, source)
                    candidates = await asyncio.wait_for(discovery, timeout=timeout)
                    for candidate in candidates:
                        await self._wait_if_paused(pipeline_id, account_key)
                        if counters["processed_count"] >= pipeline["target_count"]:
                            break
                        item = candidate.model_dump() if hasattr(candidate, "model_dump") else dict(candidate)
                        saved = self.db.create_candidate(profile["id"], pipeline_id, item)
                        if not saved:
                            counters["skipped_count"] += 1
                            continue
                        counters["processed_count"] += 1
                        self._set_runtime(pipeline_id, step="ai_analysis", url=item["post_url"])
                        analysis = await self.analyzer.analyze(item, pipeline)
                        policy_pipeline = {**pipeline, "allowed_domains": self.db.get_setting("allowed_domains", [])}
                        decision = policy_gate(item, analysis, policy_pipeline)
                        self._set_runtime(pipeline_id, step="policy_gate", ai_decision=decision.value)
                        self._log(pipeline_id, profile["profile_name"], "policy_gate", url=item["post_url"], decision=decision.value, result=analysis.reason, prompt_version="rules-v1", model=analysis.model_route)
                        if decision == GateDecision.DISCOVERED:
                            counters["success_count"] += 1
                        elif decision == GateDecision.SKIP:
                            counters["skipped_count"] += 1
                        elif decision == GateDecision.APPROVAL_REQUIRED:
                            self.db.create_approval(pipeline_id, saved["id"], profile["profile_name"], analysis.model_dump())
                            counters["approval_count"] += 1
                        elif decision == GateDecision.AUTO_ALLOWED:
                            rate_budget = int(self.db.get_setting("rate_budget_per_hour", 30))
                            minimum_confidence = float(self.db.get_setting("auto_action_confidence", 0.95))
                            allow_auto_write = bool(self.db.get_setting("enable_own_post_writes", False)) and analysis.confidence >= minimum_confidence and not self._in_quiet_hours() and counters["success_count"] < rate_budget
                            if allow_auto_write:
                                if analysis.action == "hide_reply":
                                    await hide_reply(session.page, item["post_url"])
                                else:
                                    await publish_comment(session.page, item["post_url"], analysis.reply_text)
                                counters["success_count"] += 1
                                self._log(pipeline_id, profile["profile_name"], "safe_action", url=item["post_url"], decision="own_post_auto", result="published")
                            else:
                                analysis.requires_approval = True
                                analysis.reason += " Auto-write bài chính chủ đang tắt trong settings."
                                self.db.create_approval(pipeline_id, saved["id"], profile["profile_name"], analysis.model_dump())
                                counters["approval_count"] += 1
                        self.db.set_pipeline_runtime(pipeline_id, PipelineStatus.RUNNING.value, counters=counters)
                if counters["approval_count"]:
                    status = PipelineStatus.WAITING_APPROVAL.value
                elif counters["failed_count"] and counters["success_count"]:
                    status = PipelineStatus.PARTIAL_SUCCESS.value
                elif counters["failed_count"]:
                    status = PipelineStatus.FAILED.value
                else:
                    status = PipelineStatus.SUCCESS.value
                self.db.set_pipeline_runtime(pipeline_id, status, counters=counters)
                self._log(pipeline_id, profile["profile_name"], "result", result=status)

    def _check_control(self, pipeline_id: str, account: str) -> None:
        stop = self.stop_events.get(pipeline_id)
        if self.kill_switch or account in self.account_kills or (stop and stop.is_set()):
            raise PipelineStopped("Pipeline đã được dừng.")

    async def _wait_if_paused(self, pipeline_id: str, account: str) -> None:
        self._check_control(pipeline_id, account)
        event = self.pause_events[pipeline_id]
        await event.wait()
        self._check_control(pipeline_id, account)

    async def _wait_manual_account(self, pipeline_id: str, expected_username: str, account: str) -> str:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[str] = loop.create_future()
        self.account_confirmations[pipeline_id] = future
        self._set_runtime(pipeline_id, step="manual_account_confirmation", expected_username=expected_username)
        self.db.set_pipeline_runtime(pipeline_id, PipelineStatus.PAUSED.value)
        stop_event = self.stop_events[pipeline_id]
        stop_task = asyncio.create_task(stop_event.wait())
        try:
            done, _ = await asyncio.wait({future, stop_task}, timeout=300, return_when=asyncio.FIRST_COMPLETED)
            if stop_task in done and stop_task.result():
                raise PipelineStopped("Pipeline đã được dừng khi chờ xác nhận account.")
            if future not in done:
                raise AccountDetectionError("Hết thời gian chờ xác nhận account thủ công.")
            username = future.result().strip().casefold().lstrip("@")
            expected = expected_username.strip().casefold().lstrip("@")
            if username != expected:
                raise AccountMismatchError(f"Sai account: dự kiến @{expected}, xác nhận @{username}.")
            self.db.set_pipeline_runtime(pipeline_id, PipelineStatus.RUNNING.value)
            return username
        finally:
            stop_task.cancel()
            self.account_confirmations.pop(pipeline_id, None)

    def _set_runtime(self, pipeline_id: str, **fields: Any) -> None:
        current = self.runtime.setdefault(pipeline_id, {"pipeline_id": pipeline_id})
        current.update(fields)

    def _log(self, pipeline_id: str | None, account: str, step: str, **fields: Any) -> None:
        self.db.log(pipeline_id, account, step, **sanitize_log_fields(fields))

    def _in_quiet_hours(self) -> bool:
        value = str(self.db.get_setting("quiet_hours", "23:00-07:00"))
        try:
            start_raw, end_raw = value.split("-", 1)
            start_hour, start_minute = map(int, start_raw.split(":"))
            end_hour, end_minute = map(int, end_raw.split(":"))
            current = datetime.now(ZoneInfo("Asia/Bangkok")).time()
            start = current.replace(hour=start_hour, minute=start_minute, second=0, microsecond=0)
            end = current.replace(hour=end_hour, minute=end_minute, second=0, microsecond=0)
            return current >= start or current < end if start > end else start <= current < end
        except (ValueError, TypeError):
            return False

    async def shutdown(self) -> None:
        await self.stop_all()
        await self.profiles.close_all()
