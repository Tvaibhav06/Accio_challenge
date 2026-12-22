from __future__ import annotations

import re
from typing import Any

SENSITIVE_KEY_TOKENS = (
    "api_key",
    "tms_api_key",
    "authorization",
    "token",
    "secret",
    "password",
    "phone",
    "mobile",
    "contact",
    "address",
    "line1",
    "line2",
    "landmark",
    "street",
    "raw_message",
    "message_body",
    "body_display",
    "payment_link",
    "request_payload",
    "response_summary",
)

_BEARER_RE = re.compile(r"Bearer\s+[A-Za-z0-9._\-]+", re.IGNORECASE)
_KEY_PREFIX_RE = re.compile(r"\b(?:sk|pk|dlv|key|tok)_[A-Za-z0-9_\-]{6,}\b", re.IGNORECASE)
_PHONE_RE = re.compile(r"(?:\+?91[-\s]?)?[6-9]\d{9}\b")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")


def mask_phone(phone: str | None) -> str:
    """Return masked phone string keeping only last 4 digits (e.g. ******1521)."""
    if not phone:
        return "******"
    digits = re.sub(r"\D", "", phone)
    if len(digits) < 4:
        return "******"
    return f"******{digits[-4:]}"


def scrub_text(value: str) -> str:
    """Redact credentials, phones, and emails from arbitrary text before logging."""
    cleaned = _BEARER_RE.sub("Bearer <REDACTED>", value)
    cleaned = _KEY_PREFIX_RE.sub("<REDACTED_KEY>", cleaned)
    cleaned = _PHONE_RE.sub("<REDACTED_PHONE>", cleaned)
    cleaned = _EMAIL_RE.sub("<REDACTED_EMAIL>", cleaned)
    return cleaned


def sanitize_log_value(key: str | None, value: Any) -> Any:
    """Recursively redact sensitive keys/values from structured logs."""
    low_key = (key or "").lower()
    if any(tok in low_key for tok in SENSITIVE_KEY_TOKENS):
        return "<REDACTED>"
    if isinstance(value, dict):
        return {str(k): sanitize_log_value(str(k), v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize_log_value(key, item) for item in value]
    if isinstance(value, str):
        return scrub_text(value)
    return value
