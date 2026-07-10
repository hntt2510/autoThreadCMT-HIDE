from __future__ import annotations

import json
import os
import sqlite3
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .db import Database
from .engine import PipelineEngine
from .models import ApprovalDecision, LoginConfirmation, PipelineCreate, PipelineUpdate, ProfileCreate, ProfileUpdate, SettingUpdate
from .profiles import ProfileError, ProfileManager, canonical_profile_name, normalize_username, resolve_profile_dir
from .security import redact_sensitive


PROJECT_ROOT = Path(__file__).resolve().parents[1]
STATIC_ROOT = PROJECT_ROOT / "static"
DEFAULT_DB = PROJECT_ROOT / "instance" / "threads_control.db"


def create_app(db_path: Path | None = None) -> FastAPI:
    database = Database(db_path or Path(os.environ.get("THREADS_CONTROL_DB", DEFAULT_DB)))
    profile_manager = ProfileManager()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        database.initialize()
        app.state.db = database
        app.state.profiles = profile_manager
        app.state.engine = PipelineEngine(database, profile_manager)
        yield
        await app.state.engine.shutdown()

    app = FastAPI(title="Threads Control Panel", version="0.1.0", lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=STATIC_ROOT), name="static")

    @app.exception_handler(ProfileError)
    async def profile_error_handler(_: Request, exc: ProfileError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": redact_sensitive(str(exc))})

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_ROOT / "index.html")

    @app.get("/api/health")
    async def health(request: Request) -> dict[str, Any]:
        return {"status": "ok", "version": "0.1.0", "runtime": request.app.state.engine.snapshot()}

    @app.get("/api/state")
    async def state(request: Request) -> dict[str, Any]:
        db: Database = request.app.state.db
        return {
            "profiles": db.list_profiles(),
            "pipelines": db.list_pipelines(),
            "approvals": db.list_approvals(),
            "logs": db.list_logs(limit=100),
            "settings": db.all_settings(),
            "runtime": request.app.state.engine.snapshot(),
        }

    @app.get("/api/profiles")
    async def list_profiles(request: Request) -> list[dict[str, Any]]:
        return request.app.state.db.list_profiles()

    @app.post("/api/profiles", status_code=201)
    async def create_profile(payload: ProfileCreate, request: Request) -> dict[str, Any]:
        name = canonical_profile_name(payload.profile_name)
        normalized = normalize_username(payload.expected_username)
        resolved = resolve_profile_dir(name, payload.profile_dir, project_root=PROJECT_ROOT)
        clean = payload.model_copy(update={"profile_name": name, "expected_username": normalized})
        try:
            return request.app.state.db.create_profile(clean, str(resolved))
        except sqlite3.IntegrityError as exc:
            raise HTTPException(409, "Tên profile đã tồn tại.") from exc

    @app.patch("/api/profiles/{profile_id}")
    async def update_profile(profile_id: str, payload: ProfileUpdate, request: Request) -> dict[str, Any]:
        db: Database = request.app.state.db
        existing = db.get_profile(profile_id)
        if not existing:
            raise HTTPException(404, "Không tìm thấy profile.")
        resolved = None
        if payload.profile_dir is not None:
            resolved = str(resolve_profile_dir(existing["profile_name"], payload.profile_dir, project_root=PROJECT_ROOT))
        if payload.expected_username is not None:
            payload = payload.model_copy(update={"expected_username": normalize_username(payload.expected_username)})
        return db.update_profile(profile_id, payload, resolved_dir=resolved) or {}

    @app.delete("/api/profiles/{profile_id}", status_code=204)
    async def delete_profile(profile_id: str, request: Request) -> None:
        try:
            if not request.app.state.db.delete_profile(profile_id):
                raise HTTPException(404, "Không tìm thấy profile.")
        except sqlite3.IntegrityError as exc:
            raise HTTPException(409, "Profile đã có lịch sử pipeline; hãy xóa config liên quan trước.") from exc

    @app.post("/api/profiles/{profile_id}/login/start")
    async def start_profile_login(profile_id: str, request: Request) -> dict[str, str]:
        db: Database = request.app.state.db
        profile = db.get_profile(profile_id)
        if not profile:
            raise HTTPException(404, "Không tìm thấy profile.")
        await request.app.state.profiles.start_login(profile)
        db.set_profile_status(profile_id, "login_pending")
        return {"status": "login_pending", "message": "Chrome đã mở. Hãy login, xử lý OTP và mở đúng profile Threads."}

    @app.post("/api/profiles/{profile_id}/login/confirm")
    async def confirm_profile_login(profile_id: str, payload: LoginConfirmation, request: Request) -> dict[str, str]:
        db: Database = request.app.state.db
        profile = db.get_profile(profile_id)
        if not profile:
            raise HTTPException(404, "Không tìm thấy profile.")
        try:
            username = await request.app.state.profiles.confirm_login(profile, payload.manual_username)
            db.set_profile_status(profile_id, "verified", login_check=True)
            return {"status": "verified", "username": username}
        except Exception:
            db.set_profile_status(profile_id, "verification_failed", login_check=True)
            raise

    @app.post("/api/profiles/{profile_id}/login/cancel")
    async def cancel_profile_login(profile_id: str, request: Request) -> dict[str, str]:
        await request.app.state.profiles.cancel_login(profile_id)
        request.app.state.db.set_profile_status(profile_id, "not_logged_in")
        return {"status": "cancelled"}

    @app.get("/api/pipelines")
    async def list_pipelines(request: Request) -> list[dict[str, Any]]:
        return request.app.state.db.list_pipelines()

    @app.post("/api/pipelines", status_code=201)
    async def create_pipeline(payload: PipelineCreate, request: Request) -> dict[str, Any]:
        profile = request.app.state.db.get_profile_by_name(payload.account_profile)
        if not profile:
            raise HTTPException(422, "Hãy tạo profile mapping trước.")
        if normalize_username(payload.expected_username) != normalize_username(profile["expected_username"]):
            raise HTTPException(422, "Username pipeline không khớp profile mapping.")
        return request.app.state.db.create_pipeline(payload)

    @app.patch("/api/pipelines/{pipeline_id}")
    async def update_pipeline(pipeline_id: str, payload: PipelineUpdate, request: Request) -> dict[str, Any]:
        updated = request.app.state.db.update_pipeline(pipeline_id, payload)
        if not updated:
            raise HTTPException(404, "Không tìm thấy pipeline.")
        return updated

    @app.delete("/api/pipelines/{pipeline_id}", status_code=204)
    async def delete_pipeline(pipeline_id: str, request: Request) -> None:
        task = request.app.state.engine.tasks.get(pipeline_id)
        if task and not task.done():
            raise HTTPException(409, "Hãy dừng pipeline trước khi xóa.")
        if not request.app.state.db.delete_pipeline(pipeline_id):
            raise HTTPException(404, "Không tìm thấy pipeline.")

    @app.post("/api/pipelines/{pipeline_id}/duplicate", status_code=201)
    async def duplicate_pipeline(pipeline_id: str, request: Request) -> dict[str, Any]:
        result = request.app.state.db.duplicate_pipeline(pipeline_id)
        if not result:
            raise HTTPException(404, "Không tìm thấy pipeline.")
        return result

    @app.post("/api/pipelines/{pipeline_id}/run", status_code=202)
    async def run_pipeline(pipeline_id: str, request: Request) -> dict[str, str]:
        try:
            await request.app.state.engine.start(pipeline_id)
            return {"status": "started"}
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/pipelines/run-many", status_code=202)
    async def run_many(pipeline_ids: list[str], request: Request) -> dict[str, Any]:
        return {"results": await request.app.state.engine.start_many(pipeline_ids)}

    @app.post("/api/pipelines/{pipeline_id}/pause")
    async def pause_pipeline(pipeline_id: str, request: Request) -> dict[str, str]:
        await request.app.state.engine.pause(pipeline_id)
        return {"status": "paused"}

    @app.post("/api/pipelines/{pipeline_id}/resume")
    async def resume_pipeline(pipeline_id: str, request: Request) -> dict[str, str]:
        await request.app.state.engine.resume(pipeline_id)
        return {"status": "running"}

    @app.post("/api/pipelines/{pipeline_id}/stop")
    async def stop_pipeline(pipeline_id: str, request: Request) -> dict[str, str]:
        await request.app.state.engine.stop(pipeline_id)
        return {"status": "stopped"}

    @app.post("/api/pipelines/{pipeline_id}/retry", status_code=202)
    async def retry_pipeline(pipeline_id: str, request: Request) -> dict[str, str]:
        await request.app.state.engine.retry(pipeline_id)
        return {"status": "started"}

    @app.post("/api/pipelines/{pipeline_id}/confirm-account")
    async def confirm_pipeline_account(pipeline_id: str, payload: LoginConfirmation, request: Request) -> dict[str, str]:
        request.app.state.engine.confirm_account(pipeline_id, payload.manual_username)
        return {"status": "confirmed"}

    @app.post("/api/runtime/stop-all")
    async def stop_all(request: Request) -> dict[str, str]:
        await request.app.state.engine.stop_all()
        return {"status": "kill_switch_enabled"}

    @app.post("/api/runtime/reset")
    async def reset_runtime(request: Request) -> dict[str, str]:
        request.app.state.engine.reset_kill_switch()
        return {"status": "ready"}

    @app.post("/api/runtime/accounts/{account}/stop")
    async def stop_account(account: str, request: Request) -> dict[str, str]:
        await request.app.state.engine.kill_account(account)
        return {"status": "account_killed"}

    @app.post("/api/runtime/accounts/{account}/reset")
    async def reset_account(account: str, request: Request) -> dict[str, str]:
        request.app.state.engine.reset_account(account)
        return {"status": "ready"}

    @app.get("/api/approvals")
    async def list_approvals(request: Request, status: str | None = None) -> list[dict[str, Any]]:
        return request.app.state.db.list_approvals(status)

    @app.post("/api/approvals/{approval_id}/approve")
    async def approve(approval_id: str, payload: ApprovalDecision, request: Request) -> dict[str, Any]:
        result = request.app.state.db.update_approval(approval_id, "approved", draft=payload.draft)
        if not result:
            raise HTTPException(404, "Không tìm thấy approval.")
        return result

    @app.post("/api/approvals/{approval_id}/edit")
    async def edit_approval(approval_id: str, payload: ApprovalDecision, request: Request) -> dict[str, Any]:
        current = request.app.state.db.get_approval(approval_id)
        if not current:
            raise HTTPException(404, "Không tìm thấy approval.")
        if current["status"] not in {"pending", "approved"}:
            raise HTTPException(409, "Approval đã kết thúc, không thể chỉnh sửa.")
        result = request.app.state.db.update_approval(approval_id, current["status"], draft=payload.draft)
        return result or {}

    @app.post("/api/approvals/{approval_id}/reject")
    async def reject(approval_id: str, request: Request) -> dict[str, Any]:
        result = request.app.state.db.update_approval(approval_id, "rejected")
        if not result:
            raise HTTPException(404, "Không tìm thấy approval.")
        return result

    @app.post("/api/approvals/{approval_id}/skip")
    async def skip(approval_id: str, request: Request) -> dict[str, Any]:
        result = request.app.state.db.update_approval(approval_id, "skipped")
        if not result:
            raise HTTPException(404, "Không tìm thấy approval.")
        return result

    @app.post("/api/approvals/{approval_id}/publish")
    async def publish(approval_id: str, request: Request) -> dict[str, Any]:
        return await request.app.state.engine.publish_approval(approval_id)

    @app.get("/api/logs")
    async def logs(request: Request, pipeline_id: str | None = None, limit: int = 300) -> list[dict[str, Any]]:
        return request.app.state.db.list_logs(pipeline_id, min(max(limit, 1), 1000))

    @app.get("/api/logs/export")
    async def export_logs(request: Request) -> JSONResponse:
        content = {"version": 1, "exported_at": datetime.now().isoformat(), "logs": request.app.state.db.list_logs(limit=10000)}
        return JSONResponse(content=content, headers={"Content-Disposition": "attachment; filename=threads-control-logs.json"})

    @app.get("/api/settings")
    async def settings(request: Request) -> dict[str, Any]:
        return request.app.state.db.all_settings()

    @app.put("/api/settings/{key}")
    async def update_setting(key: str, payload: SettingUpdate, request: Request) -> dict[str, Any]:
        request.app.state.db.set_setting(key, payload.value)
        if key == "concurrency_limit":
            request.app.state.engine.reload_limits()
        return {"key": key, "value": payload.value}

    @app.get("/api/package/export")
    async def export_package(request: Request) -> JSONResponse:
        content = request.app.state.db.export_config()
        return JSONResponse(content=content, headers={"Content-Disposition": "attachment; filename=threads-control-config.json"})

    @app.post("/api/package/import")
    async def import_package(request: Request, file: UploadFile = File(...)) -> dict[str, int]:
        try:
            package = json.loads((await file.read()).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HTTPException(422, "Package JSON không hợp lệ.") from exc
        if package.get("version") != 1:
            raise HTTPException(422, "Version package không được hỗ trợ.")
        db: Database = request.app.state.db
        counts = {"profiles": 0, "pipelines": 0, "settings": 0}
        for raw in package.get("profiles", []):
            if db.get_profile_by_name(raw.get("profile_name", "")):
                continue
            payload = ProfileCreate(profile_name=canonical_profile_name(raw["profile_name"]), expected_username=normalize_username(raw["expected_username"]), enabled=raw.get("enabled", True))
            resolved = resolve_profile_dir(payload.profile_name, project_root=PROJECT_ROOT)
            db.create_profile(payload, str(resolved))
            counts["profiles"] += 1
        for raw in package.get("pipelines", []):
            payload = PipelineCreate(**{key: raw[key] for key in ("account_profile", "expected_username", "keywords", "source_urls", "content_template", "persona", "target_count", "schedule", "mode")})
            if db.get_profile_by_name(payload.account_profile):
                db.create_pipeline(payload)
                counts["pipelines"] += 1
        for key, value in package.get("settings", {}).items():
            db.set_setting(key, value)
            counts["settings"] += 1
        return counts

    @app.get("/api/package/backup")
    async def backup(request: Request) -> FileResponse:
        target = PROJECT_ROOT / "backups" / f"threads-control-{datetime.now():%Y%m%d-%H%M%S}.db"
        request.app.state.db.backup(target)
        return FileResponse(target, filename=target.name)

    @app.delete("/api/config", status_code=204)
    async def clear_config(request: Request) -> None:
        if request.app.state.engine.snapshot()["running_count"]:
            raise HTTPException(409, "Hãy dừng toàn bộ pipeline trước khi xóa config.")
        request.app.state.db.clear_config()
        request.app.state.db.initialize()

    return app


app = create_app()


def main() -> None:
    uvicorn.run("threads_control.api:app", host="127.0.0.1", port=8765, reload=False)


if __name__ == "__main__":
    main()
