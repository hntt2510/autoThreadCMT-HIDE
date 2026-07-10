from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class PipelineMode(StrEnum):
    DISCOVER_ONLY = "DISCOVER_ONLY"
    DRAFT_ONLY = "DRAFT_ONLY"
    APPROVAL_ASSISTED = "APPROVAL_ASSISTED"
    OWN_POST_AUTOMATION = "OWN_POST_AUTOMATION"


class PipelineStatus(StrEnum):
    DRAFT = "draft"
    READY = "ready"
    RUNNING = "running"
    PAUSED = "paused"
    WAITING_APPROVAL = "waiting_approval"
    SUCCESS = "success"
    PARTIAL_SUCCESS = "partial_success"
    FAILED = "failed"
    STOPPED = "stopped"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    SKIPPED = "skipped"
    PUBLISHED = "published"
    FAILED = "failed"


class ProfileCreate(BaseModel):
    profile_name: str = Field(min_length=1, max_length=64)
    expected_username: str = Field(min_length=1, max_length=64)
    profile_dir: str = ""
    enabled: bool = True


class ProfileUpdate(BaseModel):
    expected_username: str | None = None
    profile_dir: str | None = None
    enabled: bool | None = None


class LoginConfirmation(BaseModel):
    manual_username: str = ""


class PipelineCreate(BaseModel):
    account_profile: str = Field(min_length=1, max_length=64)
    expected_username: str = Field(min_length=1, max_length=64)
    keywords: list[str] = Field(default_factory=list)
    source_urls: list[str] = Field(default_factory=list)
    content_template: str = Field(default="", max_length=2000)
    persona: str = Field(default="", max_length=2000)
    target_count: int = Field(default=10, ge=1, le=500)
    schedule: str = "manual"
    mode: PipelineMode = PipelineMode.DRAFT_ONLY
    status: PipelineStatus = PipelineStatus.READY

    @field_validator("keywords", "source_urls")
    @classmethod
    def clean_list(cls, values: list[str]) -> list[str]:
        return list(dict.fromkeys(value.strip() for value in values if value.strip()))


class PipelineUpdate(BaseModel):
    account_profile: str | None = None
    expected_username: str | None = None
    keywords: list[str] | None = None
    source_urls: list[str] | None = None
    content_template: str | None = None
    persona: str | None = None
    target_count: int | None = Field(default=None, ge=1, le=500)
    schedule: str | None = None
    mode: PipelineMode | None = None
    status: PipelineStatus | None = None


class Candidate(BaseModel):
    post_url: str
    post_id: str = ""
    author_username: str = ""
    text: str = ""
    timestamp: str = ""
    matched_keyword: str = ""
    relevance_score: float = Field(default=0.0, ge=0, le=1)
    risk_flags: list[str] = Field(default_factory=list)
    discovery_status: str = "discovered"
    context_chain: list[dict[str, Any]] = Field(default_factory=list)
    parent_author_username: str = ""
    is_top_level_reply: bool = False
    external_domains: list[str] = Field(default_factory=list)


class AIAnalysis(BaseModel):
    action: str
    intent: Literal["question", "thanks", "disagreement", "complaint", "knowledge_sharing", "link_spam", "sensitive", "unclear", "other"]
    relevance_score: float = Field(ge=0, le=1)
    confidence: float = Field(ge=0, le=1)
    risk_flags: list[str] = Field(default_factory=list)
    reason: str
    reply_text: str = ""
    grounded_by: list[str] = Field(default_factory=list)
    requires_approval: bool = True
    model_route: str = "rules"


class ApprovalDecision(BaseModel):
    draft: str | None = Field(default=None, max_length=2000)


class SettingUpdate(BaseModel):
    value: Any
