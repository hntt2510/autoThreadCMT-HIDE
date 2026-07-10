from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from threads_control.api import create_app
from threads_control.db import Database
from threads_control.engine import PipelineEngine
from threads_control.models import AIAnalysis, Candidate, PipelineCreate, PipelineMode, ProfileCreate
from threads_control.policy import GateDecision, policy_gate
from threads_control.profiles import (
    AccountMismatchError,
    ProfileManager,
    normalize_username,
    resolve_profile_dir,
    verify_expected_account,
)
from threads_control.security import redact_sensitive


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "control.db")
    database.initialize()
    return database


def create_profile_and_pipeline(db: Database, tmp_path: Path, *, mode: PipelineMode = PipelineMode.DRAFT_ONLY):
    profile = db.create_profile(ProfileCreate(profile_name="DECOR", expected_username="decor_owner"), str(tmp_path / "profile"))
    pipeline = db.create_pipeline(PipelineCreate(
        account_profile="DECOR", expected_username="decor_owner", keywords=["decor"],
        content_template="Cảm ơn @{author}", persona="Thân thiện", target_count=3, mode=mode,
    ))
    return profile, pipeline


def test_pipeline_crud_and_duplicate(db: Database, tmp_path: Path) -> None:
    _, pipeline = create_profile_and_pipeline(db, tmp_path)
    assert db.get_pipeline(pipeline["pipeline_id"])["keywords"] == ["decor"]
    duplicate = db.duplicate_pipeline(pipeline["pipeline_id"])
    assert duplicate and duplicate["pipeline_id"] != pipeline["pipeline_id"]
    assert len(db.list_pipelines()) == 2
    assert db.delete_pipeline(pipeline["pipeline_id"])


def test_profile_path_isolated_and_traversal_rejected(tmp_path: Path) -> None:
    project = tmp_path / "project"
    local = tmp_path / "local"
    path = resolve_profile_dir("NÀNG", project_root=project, local_app_data=str(local))
    assert path == (local / "ThreadsCommunityTool" / "profiles" / "NANG").resolve()
    with pytest.raises(ValueError):
        resolve_profile_dir("../DECOR", project_root=project, local_app_data=str(local))
    with pytest.raises(ValueError):
        resolve_profile_dir("DECOR", str(project / "profiles" / "DECOR"), project_root=project, local_app_data=str(local))
    chrome_default = local / "Google" / "Chrome" / "User Data" / "Profile 1"
    with pytest.raises(ValueError):
        resolve_profile_dir("DECOR", str(chrome_default), project_root=project, local_app_data=str(local))


class FakeLocator:
    def __init__(self, selector: str):
        self.selector = selector
        self.first = self

    async def count(self):
        return 1 if "Activity" in self.selector or "Profile" in self.selector else 0

    async def is_visible(self):
        return "Activity" in self.selector or "Profile" in self.selector

    def nth(self, _: int):
        return self

    async def get_attribute(self, name: str):
        return "/@Decor_Owner" if name == "href" and "Profile" in self.selector else None


class FakePage:
    url = "https://www.threads.com/"

    def locator(self, selector: str):
        return FakeLocator(selector)


@pytest.mark.asyncio
async def test_expected_username_verification() -> None:
    assert await verify_expected_account(FakePage(), "@decor_owner") == "decor_owner"
    with pytest.raises(AccountMismatchError):
        await verify_expected_account(FakePage(), "wrong_owner")
    assert normalize_username(" @DECOR_OWNER ") == "decor_owner"


def test_duplicate_candidate_constraint(db: Database, tmp_path: Path) -> None:
    profile, pipeline = create_profile_and_pipeline(db, tmp_path)
    candidate = Candidate(post_url="https://www.threads.com/@someone/post/1", author_username="someone", text="decor", matched_keyword="decor").model_dump()
    assert db.create_candidate(profile["id"], pipeline["pipeline_id"], candidate)
    assert db.create_candidate(profile["id"], pipeline["pipeline_id"], candidate) is None


def analysis(reply: str = "Draft", *, requires_approval: bool = True) -> AIAnalysis:
    return AIAnalysis(action="draft_reply", intent="other", relevance_score=.9, confidence=.95, reason="grounded", reply_text=reply, grounded_by=["post_text"], requires_approval=requires_approval)


def test_policy_gate_never_auto_publishes_other_accounts() -> None:
    pipeline = {"mode": PipelineMode.APPROVAL_ASSISTED.value, "expected_username": "owner"}
    other = Candidate(post_url="https://threads.com/@other/post/1", author_username="other", text="hello", relevance_score=.9)
    assert policy_gate(other, analysis(), pipeline) == GateDecision.APPROVAL_REQUIRED
    own_pipeline = {"mode": PipelineMode.OWN_POST_AUTOMATION.value, "expected_username": "owner"}
    own = other.model_copy(update={"author_username": "owner"})
    assert policy_gate(own, analysis(requires_approval=False), own_pipeline) == GateDecision.AUTO_ALLOWED
    risky = analysis(requires_approval=False); risky.risk_flags = ["medical"]
    assert policy_gate(own, risky, own_pipeline) == GateDecision.APPROVAL_REQUIRED


def test_hide_spam_requires_every_strict_ownership_signal() -> None:
    pipeline = {"mode": PipelineMode.OWN_POST_AUTOMATION.value, "expected_username": "owner", "allowed_domains": ["trusted.example"]}
    spam = Candidate(
        post_url="https://threads.com/@spammer/post/1", author_username="spammer", parent_author_username="owner",
        text="visit https://spam.example", is_top_level_reply=True, external_domains=["spam.example"], relevance_score=.9,
    )
    result = AIAnalysis(action="hide_reply", intent="link_spam", relevance_score=.9, confidence=.995, reason="external spam", reply_text="", grounded_by=["post_text"], requires_approval=False)
    assert policy_gate(spam, result, pipeline) == GateDecision.AUTO_ALLOWED
    assert policy_gate(spam.model_copy(update={"is_top_level_reply": False}), result, pipeline) == GateDecision.APPROVAL_REQUIRED
    assert policy_gate(spam.model_copy(update={"external_domains": ["trusted.example"]}), result, pipeline) == GateDecision.APPROVAL_REQUIRED


def test_approval_flow_and_publish_blocked_before_approval(db: Database, tmp_path: Path) -> None:
    profile, pipeline = create_profile_and_pipeline(db, tmp_path)
    candidate = db.create_candidate(profile["id"], pipeline["pipeline_id"], Candidate(post_url="https://threads.com/@other/post/1", author_username="other", text="post").model_dump())
    approval = db.create_approval(pipeline["pipeline_id"], candidate["id"], "DECOR", analysis().model_dump())
    assert approval["status"] == "pending"
    updated = db.update_approval(approval["id"], "approved", draft="Draft đã sửa")
    assert updated["status"] == "approved" and updated["edited_draft"] == "Draft đã sửa"


@pytest.mark.asyncio
async def test_engine_publish_refuses_pending_approval(db: Database, tmp_path: Path) -> None:
    profile, pipeline = create_profile_and_pipeline(db, tmp_path)
    candidate = db.create_candidate(profile["id"], pipeline["pipeline_id"], Candidate(post_url="https://threads.com/@other/post/1", author_username="other", text="post").model_dump())
    approval = db.create_approval(pipeline["pipeline_id"], candidate["id"], "DECOR", analysis().model_dump())
    engine = PipelineEngine(db, ProfileManager())
    with pytest.raises(RuntimeError, match="Approve"):
        await engine.publish_approval(approval["id"])


@pytest.mark.asyncio
async def test_pause_resume_and_kill_switch(db: Database, tmp_path: Path) -> None:
    _, pipeline = create_profile_and_pipeline(db, tmp_path)
    engine = PipelineEngine(db, ProfileManager())
    pipeline_id = pipeline["pipeline_id"]
    engine.pause_events[pipeline_id] = asyncio.Event(); engine.pause_events[pipeline_id].set()
    engine.stop_events[pipeline_id] = asyncio.Event()
    engine.tasks[pipeline_id] = asyncio.create_task(asyncio.sleep(30))
    await engine.pause(pipeline_id)
    assert not engine.pause_events[pipeline_id].is_set()
    await engine.resume(pipeline_id)
    assert engine.pause_events[pipeline_id].is_set()
    engine.tasks[pipeline_id].cancel()
    await asyncio.gather(engine.tasks[pipeline_id], return_exceptions=True)
    await engine.stop_all()
    assert engine.kill_switch
    with pytest.raises(RuntimeError, match="Kill switch"):
        await engine.start(pipeline_id)


@pytest.mark.asyncio
async def test_retry_uses_backoff_and_eventually_succeeds(db: Database, tmp_path: Path) -> None:
    _, pipeline = create_profile_and_pipeline(db, tmp_path)
    sleeps: list[float] = []
    async def fake_sleep(value: float): sleeps.append(value)
    engine = PipelineEngine(db, ProfileManager(), sleep_fn=fake_sleep)
    attempts = 0
    async def fake_run(_: str):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise TimeoutError("network")
        db.set_pipeline_runtime(pipeline["pipeline_id"], "success")
    engine._run_once = fake_run  # type: ignore[method-assign]
    await engine._run_with_retry(pipeline["pipeline_id"])
    assert attempts == 2 and sleeps == [1]
    assert db.get_pipeline(pipeline["pipeline_id"])["status"] == "success"


def test_secret_redaction_and_safe_logs(db: Database) -> None:
    value = redact_sensitive("Authorization: Bearer secret.token Cookie=session access_token=abc OTP=123456")
    assert all(secret not in value for secret in ("secret.token", "session", "abc", "123456"))
    engine = PipelineEngine(db, ProfileManager())
    engine._log(None, "DECOR", "error", error="access_token=very-secret")
    assert "very-secret" not in db.list_logs()[0]["error"]


def test_source_has_no_storage_state_or_cookie_export() -> None:
    source = "\n".join(path.read_text(encoding="utf-8") for path in Path("threads_control").glob("*.py"))
    assert "storage_state" not in source
    assert ".cookies(" not in source


def test_api_crud_without_threads_network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    app = create_app(tmp_path / "api.db")
    with TestClient(app) as client:
        profile = client.post("/api/profiles", json={"profile_name":"DECOR","expected_username":"decor_owner"})
        assert profile.status_code == 201
        pipeline = client.post("/api/pipelines", json={"account_profile":"DECOR","expected_username":"decor_owner","keywords":["decor"],"content_template":"Draft","persona":"friendly","target_count":2,"mode":"DRAFT_ONLY"})
        assert pipeline.status_code == 201
        pipeline_id = pipeline.json()["pipeline_id"]
        assert client.get("/api/state").json()["pipelines"][0]["pipeline_id"] == pipeline_id
        assert client.post(f"/api/pipelines/{pipeline_id}/duplicate").status_code == 201
        assert client.delete(f"/api/pipelines/{pipeline_id}").status_code == 204
