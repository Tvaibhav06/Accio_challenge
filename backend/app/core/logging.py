from __future__ import annotations

import logging
import sys
from typing import Any

import structlog

from app.core.pii import sanitize_log_value


def pii_redaction_processor(
    logger: Any, method_name: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    """Ensure no API keys, phone numbers, emails, or customer addresses enter structured logs."""
    sanitized: dict[str, Any] = {}
    for k, v in event_dict.items():
        if k in {"event", "timestamp", "level", "logger"}:
            sanitized[k] = sanitize_log_value(None, v) if isinstance(v, str) else v
        else:
            sanitized[k] = sanitize_log_value(str(k), v)
    return sanitized


def configure_logging(level: str = "INFO") -> None:
    """Configure structlog JSON logging with mandatory PII/secret redaction."""
    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=getattr(logging, level.upper(), logging.INFO),
        force=True,
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            pii_redaction_processor,
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, level.upper(), logging.INFO)
        ),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=False,
    )


def get_logger(name: str = "accio") -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)
