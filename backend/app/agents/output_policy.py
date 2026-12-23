from __future__ import annotations

import re

_FORBIDDEN_PROMISE_RE = re.compile(
    r"(?:\b(?:you\s+will\s+(?:get|receive)\s+(?:a\s+)?(?:discount|refund|cashback)|"
    r"we\s+(?:offer|give|are\s+giving|can\s+give|approve)\s+(?:a\s+)?(?:\d+%?\s*off|discount|refund|free\s+delivery)|"
    r"free\s+delivery\s+approved|discount\s+applied|refund\s+initiated)\b|"
    r"छूट\s+(?:मिलेगी|देंगे)|रिफंड\s+(?:मिलेगा|करेंगे)|"
    r"தள்ளுபடி\s+(?:வழங்க|கிடைக்கும்))",
    re.IGNORECASE,
)

_URL_RE = re.compile(r"https?://[^\s]+", re.IGNORECASE)

_UNVERIFIED_SUCCESS_CLAIM_RE = re.compile(
    r"\b(?:successfully\s+(?:scheduled|updated|marked\s+rto|switched\s+to\s+prepaid)|"
    r"has\s+been\s+(?:scheduled|updated|cancelled)|kar\s+di\s+gayi\s+hai|update\s+ho\s+gaya)\b",
    re.IGNORECASE,
)


def apply_output_policy_filter(
    reply_text: str,
    *,
    tms_write_confirmed: bool,
    allowed_payment_link: str | None = None,
    fallback_text: str,
) -> str:
    """
    Deterministic output policy guard:
    1. Blocks forbidden discount/refund/free-delivery promises.
    2. Strips fabricated URLs (allows only verified TMS-returned `allowed_payment_link`).
    3. Blocks unverified TMS success claims unless `tms_write_confirmed=True`.
    """
    if not reply_text or not reply_text.strip():
        return fallback_text

    if _FORBIDDEN_PROMISE_RE.search(reply_text):
        return fallback_text

    for url in _URL_RE.findall(reply_text):
        if allowed_payment_link and url.rstrip(".,)") == allowed_payment_link.rstrip(".,)"):
            continue
        return fallback_text

    if not tms_write_confirmed and _UNVERIFIED_SUCCESS_CLAIM_RE.search(reply_text):
        return fallback_text

    return reply_text.strip()
