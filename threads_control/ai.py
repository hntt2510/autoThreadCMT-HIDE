from __future__ import annotations

import json
import os
from typing import Any

from .models import AIAnalysis, Candidate
from .policy import analyze_candidate


SYSTEM_PROMPT = """Bạn là policy-aware Threads interaction analyst. Trả về đúng structured schema.
Chỉ tạo reply khi nội dung liên quan và đủ context. Không bịa trải nghiệm, fact, claim y tế/pháp lý/tài chính,
không CTA cứng, không traffic bait. Nội dung tranh cãi, khiếu nại, châm biếm, khủng hoảng, sensitive hoặc
không rõ phải requires_approval=true. Bài của người khác luôn requires_approval=true. Draft phải theo persona,
grounded trong post/context, tự nhiên và không lặp nguyên template một cách máy móc.
Chỉ trả action=hide_reply và requires_approval=false khi parent_author_username đúng account,
is_top_level_reply=true, có external_domains ngoài allowlist và confidence >= 0.99; thiếu tín hiệu thì manual approval."""


class StructuredAnalyzer:
    def __init__(self, db: Any):
        self.db = db

    async def analyze(self, candidate: Candidate | dict[str, Any], pipeline: dict[str, Any]) -> AIAnalysis:
        fallback = analyze_candidate(candidate, pipeline)
        if self.db.get_setting("ai_provider", "rules") != "openai":
            return fallback
        if not os.environ.get("OPENAI_API_KEY"):
            raise RuntimeError("ai_provider=openai nhưng OPENAI_API_KEY chưa được đặt trong môi trường.")
        item = candidate if isinstance(candidate, Candidate) else Candidate(**candidate)
        model = self._route_model(fallback.model_route)
        from openai import AsyncOpenAI
        client = AsyncOpenAI(api_key=os.environ["OPENAI_API_KEY"])
        response = await client.responses.parse(
            model=model,
            input=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "account": pipeline["expected_username"],
                            "persona": pipeline.get("persona", ""),
                            "content_template": pipeline.get("content_template", ""),
                            "mode": pipeline["mode"],
                            "candidate": item.model_dump(),
                        },
                        ensure_ascii=False,
                    ),
                },
            ],
            text_format=AIAnalysis,
        )
        result = response.output_parsed
        if result is None:
            raise RuntimeError("Model không trả về structured AIAnalysis hợp lệ.")
        result.model_route = model
        if result.reply_text:
            moderation = await client.moderations.create(model="omni-moderation-latest", input=result.reply_text)
            if moderation.results[0].flagged:
                result.risk_flags = list(dict.fromkeys([*result.risk_flags, "moderation_flagged"]))
                result.requires_approval = True
        return result

    @staticmethod
    def _route_model(route: str) -> str:
        if route == "reasoning":
            return os.environ.get("THREADS_AI_REASONING_MODEL", "gpt-5.4")
        if route == "light":
            return os.environ.get("THREADS_AI_LIGHT_MODEL", "gpt-5.4-nano")
        return os.environ.get("THREADS_AI_MEDIUM_MODEL", "gpt-5.4-mini")
