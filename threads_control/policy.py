from __future__ import annotations

import re
from enum import StrEnum
from typing import Any

from .models import AIAnalysis, Candidate, PipelineMode
from .profiles import normalize_username


class GateDecision(StrEnum):
    DISCOVERED = "discovered"
    APPROVAL_REQUIRED = "approval_required"
    AUTO_ALLOWED = "auto_allowed"
    SKIP = "skip"


SENSITIVE_TERMS = {
    "medical": ("bệnh", "thuốc", "chẩn đoán", "medical", "doctor"),
    "legal": ("luật", "kiện", "pháp lý", "legal"),
    "financial": ("đầu tư", "lợi nhuận", "tài chính", "crypto", "financial"),
    "conflict": ("lừa đảo", "tệ", "phốt", "scam", "hate", "tranh cãi"),
}


def analyze_candidate(candidate: Candidate | dict[str, Any], pipeline: dict[str, Any]) -> AIAnalysis:
    item = candidate if isinstance(candidate, Candidate) else Candidate(**candidate)
    text = item.text.casefold()
    risks = [flag for flag, terms in SENSITIVE_TERMS.items() if any(term in text for term in terms)]
    has_external_link = bool(re.search(r"https?://", item.text))
    if has_external_link:
        risks.append("external_link")
    if "external_link" in risks:
        intent = "link_spam"
    elif any(flag in risks for flag in ("medical", "legal", "financial")):
        intent = "sensitive"
    elif any(term in text for term in ("cảm ơn", "thank", "thanks")):
        intent = "thanks"
    elif "?" in item.text:
        intent = "question"
    elif "conflict" in risks:
        intent = "complaint"
    else:
        intent = "knowledge_sharing" if len(item.text) > 80 else "other"
    template = pipeline.get("content_template", "").strip()
    reply = template.replace("{author}", item.author_username).replace("{keyword}", item.matched_keyword) if template else ""
    grounded = ["post_text"] if item.text else []
    confidence = 0.9 if item.text and item.relevance_score >= 0.5 else 0.65
    route = "reasoning" if risks or intent in {"complaint", "unclear"} else "medium" if reply else "light"
    return AIAnalysis(
        action="draft_reply" if reply else "skip",
        intent=intent,
        relevance_score=item.relevance_score,
        confidence=confidence,
        risk_flags=risks,
        reason="Draft dựa trên nội dung bài và template đã cấu hình." if reply else "Không có template được grounding để tạo draft.",
        reply_text=reply,
        grounded_by=grounded,
        requires_approval=True,
        model_route=route,
    )


def policy_gate(candidate: Candidate | dict[str, Any], analysis: AIAnalysis | dict[str, Any], pipeline: dict[str, Any]) -> GateDecision:
    item = candidate if isinstance(candidate, Candidate) else Candidate(**candidate)
    result = analysis if isinstance(analysis, AIAnalysis) else AIAnalysis(**analysis)
    if pipeline["mode"] == PipelineMode.DISCOVER_ONLY.value:
        return GateDecision.DISCOVERED
    if result.action == "skip" or not result.grounded_by:
        return GateDecision.SKIP
    if result.action != "hide_reply" and not result.reply_text:
        return GateDecision.SKIP
    expected = normalize_username(pipeline["expected_username"])
    own_post = normalize_username(item.author_username) == expected
    own_thread = own_post or normalize_username(item.parent_author_username) == expected
    if result.action == "hide_reply":
        return GateDecision.AUTO_ALLOWED if _can_auto_hide_spam(item, result, pipeline) else GateDecision.APPROVAL_REQUIRED
    if pipeline["mode"] == PipelineMode.OWN_POST_AUTOMATION.value and own_thread and not result.requires_approval and not result.risk_flags and result.confidence >= 0.85:
        return GateDecision.AUTO_ALLOWED
    return GateDecision.APPROVAL_REQUIRED


def _can_auto_hide_spam(item: Candidate, result: AIAnalysis, pipeline: dict[str, Any]) -> bool:
    if pipeline["mode"] != PipelineMode.OWN_POST_AUTOMATION.value:
        return False
    expected = normalize_username(pipeline["expected_username"])
    owns_parent = normalize_username(item.parent_author_username) == expected
    allowed = {domain.casefold().removeprefix("www.") for domain in pipeline.get("allowed_domains", [])}
    external = {domain.casefold().removeprefix("www.") for domain in item.external_domains}
    return (
        owns_parent
        and item.is_top_level_reply
        and bool(external)
        and external.isdisjoint(allowed)
        and result.intent == "link_spam"
        and result.confidence >= 0.99
        and not result.requires_approval
    )
