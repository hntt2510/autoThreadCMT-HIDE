from __future__ import annotations

import json
import shutil
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from .models import PipelineCreate, PipelineStatus, PipelineUpdate, ProfileCreate, ProfileUpdate, utc_now


SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS profiles (
  id TEXT PRIMARY KEY, profile_name TEXT NOT NULL UNIQUE, expected_username TEXT NOT NULL,
  profile_dir TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'not_logged_in',
  last_login_check TEXT, last_used TEXT, enabled INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pipelines (
  pipeline_id TEXT PRIMARY KEY, account_profile TEXT NOT NULL, expected_username TEXT NOT NULL,
  keywords TEXT NOT NULL, source_urls TEXT NOT NULL DEFAULT '[]', content_template TEXT NOT NULL,
  persona TEXT NOT NULL, target_count INTEGER NOT NULL, schedule TEXT NOT NULL, mode TEXT NOT NULL,
  status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, last_error TEXT NOT NULL DEFAULT '',
  processed_count INTEGER NOT NULL DEFAULT 0, success_count INTEGER NOT NULL DEFAULT 0,
  failed_count INTEGER NOT NULL DEFAULT 0, skipped_count INTEGER NOT NULL DEFAULT 0,
  approval_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS candidates (
  id TEXT PRIMARY KEY, profile_id TEXT NOT NULL, pipeline_id TEXT NOT NULL, post_url TEXT NOT NULL,
  post_id TEXT, author_username TEXT, text TEXT, timestamp TEXT, matched_keyword TEXT,
  relevance_score REAL NOT NULL DEFAULT 0, risk_flags TEXT NOT NULL DEFAULT '[]',
  discovery_status TEXT NOT NULL, context_chain TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL,
  UNIQUE(profile_id, post_url, pipeline_id),
  FOREIGN KEY(profile_id) REFERENCES profiles(id), FOREIGN KEY(pipeline_id) REFERENCES pipelines(pipeline_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS approvals (
  id TEXT PRIMARY KEY, pipeline_id TEXT NOT NULL, candidate_id TEXT NOT NULL, account TEXT NOT NULL,
  draft TEXT NOT NULL, edited_draft TEXT NOT NULL DEFAULT '', confidence REAL NOT NULL,
  risk_flags TEXT NOT NULL DEFAULT '[]', reason TEXT NOT NULL, analysis TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending', approval_user TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, approved_at TEXT, published_at TEXT,
  FOREIGN KEY(pipeline_id) REFERENCES pipelines(pipeline_id) ON DELETE CASCADE,
  FOREIGN KEY(candidate_id) REFERENCES candidates(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS executions (
  id TEXT PRIMARY KEY, pipeline_id TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT,
  status TEXT NOT NULL, retry_count INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '',
  FOREIGN KEY(pipeline_id) REFERENCES pipelines(pipeline_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, pipeline_id TEXT, account TEXT, step TEXT NOT NULL,
  timestamp TEXT NOT NULL, url TEXT NOT NULL DEFAULT '', decision TEXT NOT NULL DEFAULT '',
  result TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '', retry_count INTEGER NOT NULL DEFAULT 0,
  prompt_version TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '', approval_user TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS personas (
  id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, description TEXT NOT NULL, rules TEXT NOT NULL DEFAULT '[]', updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL
);
"""


class Database:
    def __init__(self, path: Path):
        self.path = path

    def connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def initialize(self) -> None:
        with self.connect() as connection:
            connection.executescript(SCHEMA)
        defaults = {
            "concurrency_limit": 2, "max_retries": 2, "request_timeout_seconds": 60,
            "rate_budget_per_hour": 30, "quiet_hours": "23:00-07:00", "allowed_domains": [],
            "risk_threshold": 0.35, "enable_own_post_writes": False, "ai_provider": "rules",
            "auto_action_confidence": 0.95,
        }
        for key, value in defaults.items():
            if self.get_setting(key, None) is None:
                self.set_setting(key, value)

    @staticmethod
    def _dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        item = dict(row)
        for field in ("keywords", "source_urls", "risk_flags", "context_chain", "analysis", "rules"):
            if field in item and isinstance(item[field], str):
                try:
                    item[field] = json.loads(item[field])
                except json.JSONDecodeError:
                    item[field] = [] if field != "analysis" else {}
        if "enabled" in item:
            item["enabled"] = bool(item["enabled"])
        return item

    def create_profile(self, payload: ProfileCreate, profile_dir: str) -> dict[str, Any]:
        now, profile_id = utc_now(), str(uuid.uuid4())
        with self.connect() as connection:
            connection.execute(
                "INSERT INTO profiles VALUES (?, ?, ?, ?, 'not_logged_in', NULL, NULL, ?, ?, ?)",
                (profile_id, payload.profile_name, payload.expected_username, profile_dir, int(payload.enabled), now, now),
            )
        return self.get_profile(profile_id) or {}

    def list_profiles(self) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute("SELECT * FROM profiles ORDER BY profile_name").fetchall()
        return [self._dict(row) or {} for row in rows]

    def get_profile(self, profile_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            return self._dict(connection.execute("SELECT * FROM profiles WHERE id = ?", (profile_id,)).fetchone())

    def get_profile_by_name(self, name: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            return self._dict(connection.execute("SELECT * FROM profiles WHERE lower(profile_name) = lower(?)", (name,)).fetchone())

    def update_profile(self, profile_id: str, payload: ProfileUpdate, *, resolved_dir: str | None = None) -> dict[str, Any] | None:
        values = payload.model_dump(exclude_none=True)
        if resolved_dir is not None:
            values["profile_dir"] = resolved_dir
        if "enabled" in values:
            values["enabled"] = int(values["enabled"])
        if not values:
            return self.get_profile(profile_id)
        values["updated_at"] = utc_now()
        with self.connect() as connection:
            connection.execute(f"UPDATE profiles SET {', '.join(f'{key} = ?' for key in values)} WHERE id = ?", (*values.values(), profile_id))
        return self.get_profile(profile_id)

    def set_profile_status(self, profile_id: str, status: str, *, login_check: bool = False) -> None:
        now = utc_now()
        assignments = "status = ?, updated_at = ?, last_used = ?"
        params: list[Any] = [status, now, now]
        if login_check:
            assignments += ", last_login_check = ?"
            params.append(now)
        params.append(profile_id)
        with self.connect() as connection:
            connection.execute(f"UPDATE profiles SET {assignments} WHERE id = ?", params)

    def delete_profile(self, profile_id: str) -> bool:
        with self.connect() as connection:
            cursor = connection.execute("DELETE FROM profiles WHERE id = ?", (profile_id,))
        return cursor.rowcount > 0

    def create_pipeline(self, payload: PipelineCreate) -> dict[str, Any]:
        now, pipeline_id = utc_now(), str(uuid.uuid4())
        with self.connect() as connection:
            connection.execute(
                """INSERT INTO pipelines (pipeline_id,account_profile,expected_username,keywords,source_urls,content_template,persona,target_count,schedule,mode,status,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (pipeline_id, payload.account_profile, payload.expected_username, json.dumps(payload.keywords, ensure_ascii=False),
                 json.dumps(payload.source_urls, ensure_ascii=False), payload.content_template, payload.persona, payload.target_count,
                 payload.schedule, payload.mode.value, payload.status.value, now, now),
            )
        return self.get_pipeline(pipeline_id) or {}

    def list_pipelines(self) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute("SELECT * FROM pipelines ORDER BY created_at DESC").fetchall()
        return [self._dict(row) or {} for row in rows]

    def get_pipeline(self, pipeline_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            return self._dict(connection.execute("SELECT * FROM pipelines WHERE pipeline_id = ?", (pipeline_id,)).fetchone())

    def update_pipeline(self, pipeline_id: str, payload: PipelineUpdate) -> dict[str, Any] | None:
        values = payload.model_dump(exclude_none=True)
        for field in ("keywords", "source_urls"):
            if field in values:
                values[field] = json.dumps(values[field], ensure_ascii=False)
        for field in ("mode", "status"):
            if field in values and hasattr(values[field], "value"):
                values[field] = values[field].value
        if not values:
            return self.get_pipeline(pipeline_id)
        values["updated_at"] = utc_now()
        with self.connect() as connection:
            connection.execute(f"UPDATE pipelines SET {', '.join(f'{key} = ?' for key in values)} WHERE pipeline_id = ?", (*values.values(), pipeline_id))
        return self.get_pipeline(pipeline_id)

    def set_pipeline_runtime(self, pipeline_id: str, status: str, *, error: str = "", counters: dict[str, int] | None = None) -> None:
        values: dict[str, Any] = {"status": status, "last_error": error, "updated_at": utc_now()}
        values.update(counters or {})
        with self.connect() as connection:
            connection.execute(f"UPDATE pipelines SET {', '.join(f'{key} = ?' for key in values)} WHERE pipeline_id = ?", (*values.values(), pipeline_id))

    def reset_pipeline_counters(self, pipeline_id: str) -> None:
        with self.connect() as connection:
            connection.execute("UPDATE pipelines SET processed_count=0,success_count=0,failed_count=0,skipped_count=0,approval_count=0,last_error='',updated_at=? WHERE pipeline_id=?", (utc_now(), pipeline_id))

    def duplicate_pipeline(self, pipeline_id: str) -> dict[str, Any] | None:
        row = self.get_pipeline(pipeline_id)
        if not row:
            return None
        payload = PipelineCreate(**{key: row[key] for key in ("account_profile", "expected_username", "keywords", "source_urls", "content_template", "persona", "target_count", "schedule", "mode")})
        return self.create_pipeline(payload)

    def delete_pipeline(self, pipeline_id: str) -> bool:
        with self.connect() as connection:
            cursor = connection.execute("DELETE FROM pipelines WHERE pipeline_id = ?", (pipeline_id,))
        return cursor.rowcount > 0

    def create_candidate(self, profile_id: str, pipeline_id: str, candidate: dict[str, Any]) -> dict[str, Any] | None:
        candidate_id, now = str(uuid.uuid4()), utc_now()
        try:
            with self.connect() as connection:
                connection.execute(
                    """INSERT INTO candidates VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (candidate_id, profile_id, pipeline_id, candidate["post_url"], candidate.get("post_id", ""),
                     candidate.get("author_username", ""), candidate.get("text", ""), candidate.get("timestamp", ""),
                     candidate.get("matched_keyword", ""), candidate.get("relevance_score", 0),
                     json.dumps(candidate.get("risk_flags", []), ensure_ascii=False), candidate.get("discovery_status", "discovered"),
                     json.dumps(candidate.get("context_chain", []), ensure_ascii=False), now),
                )
        except sqlite3.IntegrityError:
            return None
        return self.get_candidate(candidate_id)

    def get_candidate(self, candidate_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            return self._dict(connection.execute("SELECT * FROM candidates WHERE id = ?", (candidate_id,)).fetchone())

    def create_approval(self, pipeline_id: str, candidate_id: str, account: str, analysis: dict[str, Any]) -> dict[str, Any]:
        approval_id, now = str(uuid.uuid4()), utc_now()
        with self.connect() as connection:
            connection.execute(
                """INSERT INTO approvals (id,pipeline_id,candidate_id,account,draft,confidence,risk_flags,reason,analysis,status,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,'pending',?,?)""",
                (approval_id, pipeline_id, candidate_id, account, analysis.get("reply_text", ""), analysis.get("confidence", 0),
                 json.dumps(analysis.get("risk_flags", []), ensure_ascii=False), analysis.get("reason", ""),
                 json.dumps(analysis, ensure_ascii=False), now, now),
            )
        return self.get_approval(approval_id) or {}

    def list_approvals(self, status: str | None = None) -> list[dict[str, Any]]:
        query, params = "SELECT a.*, c.post_url, c.author_username, c.text AS source_text, c.context_chain FROM approvals a JOIN candidates c ON c.id=a.candidate_id", ()
        if status:
            query += " WHERE a.status = ?"
            params = (status,)
        query += " ORDER BY a.created_at DESC"
        with self.connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [self._dict(row) or {} for row in rows]

    def get_approval(self, approval_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute("SELECT a.*, c.post_url, c.author_username, c.text AS source_text, c.context_chain FROM approvals a JOIN candidates c ON c.id=a.candidate_id WHERE a.id=?", (approval_id,)).fetchone()
        return self._dict(row)

    def update_approval(self, approval_id: str, status: str, *, draft: str | None = None, user: str = "local-owner") -> dict[str, Any] | None:
        fields: dict[str, Any] = {"status": status, "updated_at": utc_now(), "approval_user": user}
        if draft is not None:
            fields["edited_draft"] = draft
        if status == "approved":
            fields["approved_at"] = utc_now()
        if status == "published":
            fields["published_at"] = utc_now()
        with self.connect() as connection:
            connection.execute(f"UPDATE approvals SET {', '.join(f'{key}=?' for key in fields)} WHERE id=?", (*fields.values(), approval_id))
        return self.get_approval(approval_id)

    def create_execution(self, pipeline_id: str) -> str:
        execution_id = str(uuid.uuid4())
        with self.connect() as connection:
            connection.execute("INSERT INTO executions (id,pipeline_id,started_at,status) VALUES (?,?,?,'running')", (execution_id, pipeline_id, utc_now()))
        return execution_id

    def finish_execution(self, execution_id: str, status: str, error: str = "", retry_count: int = 0) -> None:
        with self.connect() as connection:
            connection.execute("UPDATE executions SET ended_at=?,status=?,error=?,retry_count=? WHERE id=?", (utc_now(), status, error, retry_count, execution_id))

    def log(self, pipeline_id: str | None, account: str, step: str, **fields: Any) -> None:
        allowed = {key: fields.get(key, "" if key != "retry_count" else 0) for key in ("url", "decision", "result", "error", "retry_count", "prompt_version", "model", "approval_user")}
        with self.connect() as connection:
            connection.execute("""INSERT INTO logs (pipeline_id,account,step,timestamp,url,decision,result,error,retry_count,prompt_version,model,approval_user)
                                  VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""", (pipeline_id, account, step, utc_now(), *allowed.values()))

    def list_logs(self, pipeline_id: str | None = None, limit: int = 300) -> list[dict[str, Any]]:
        query, params = "SELECT * FROM logs", []
        if pipeline_id:
            query += " WHERE pipeline_id = ?"
            params.append(pipeline_id)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with self.connect() as connection:
            return [dict(row) for row in connection.execute(query, params).fetchall()]

    def set_setting(self, key: str, value: Any) -> None:
        with self.connect() as connection:
            connection.execute("INSERT INTO settings VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at", (key, json.dumps(value, ensure_ascii=False), utc_now()))

    def get_setting(self, key: str, default: Any = None) -> Any:
        if not self.path.exists():
            return default
        with self.connect() as connection:
            row = connection.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["value"])
        except json.JSONDecodeError:
            return default

    def all_settings(self) -> dict[str, Any]:
        with self.connect() as connection:
            rows = connection.execute("SELECT key,value FROM settings ORDER BY key").fetchall()
        return {row["key"]: json.loads(row["value"]) for row in rows}

    def export_config(self) -> dict[str, Any]:
        return {"version": 1, "exported_at": utc_now(), "profiles": self.list_profiles(), "pipelines": self.list_pipelines(), "settings": self.all_settings()}

    def backup(self, target: Path) -> Path:
        target.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as source, sqlite3.connect(target) as destination:
            source.backup(destination)
        return target

    def clear_config(self) -> None:
        with self.connect() as connection:
            for table in ("approvals", "candidates", "executions", "logs", "pipelines", "profiles", "personas", "settings"):
                connection.execute(f"DELETE FROM {table}")
