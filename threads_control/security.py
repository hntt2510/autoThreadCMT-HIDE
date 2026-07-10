from __future__ import annotations

import re
from typing import Any


def redact_sensitive(value: str) -> str:
    redacted = re.sub(r"(?i)bearer\s+[A-Za-z0-9._~+/-]+=*", "Bearer [REDACTED]", value)
    redacted = re.sub(
        r"(?i)(access[_-]?token|authorization|cookie|password|otp|session)(\s*[:=]\s*)[^\s,;&]+",
        r"\1\2[REDACTED]",
        redacted,
    )
    return redacted


def sanitize_log_fields(fields: dict[str, Any]) -> dict[str, Any]:
    return {key: redact_sensitive(str(value)) if isinstance(value, str) else value for key, value in fields.items()}

