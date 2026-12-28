"""Structured JSON logging with request correlation IDs and sensitive-data redaction."""

from __future__ import annotations

import json
import logging
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from app.utils.redaction import redact_value, scrub_text

request_id_ctx: ContextVar[str] = ContextVar("request_id", default="-")

_STANDARD_RECORD_ATTRS = frozenset(
    {
        "name",
        "msg",
        "args",
        "levelname",
        "levelno",
        "pathname",
        "filename",
        "module",
        "exc_info",
        "exc_text",
        "stack_info",
        "lineno",
        "funcName",
        "created",
        "msecs",
        "relativeCreated",
        "thread",
        "threadName",
        "processName",
        "process",
        "message",
        "taskName",
    }
)


class StructuredJSONFormatter(logging.Formatter):
    """Formats every log record as a single redacted JSON object."""

    def __init__(self, *, environment: str) -> None:
        super().__init__()
        self._environment = environment

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "environment": self._environment,
            "request_id": getattr(record, "request_id", None) or request_id_ctx.get(),
            "message": scrub_text(record.getMessage()),
        }

        for key, value in record.__dict__.items():
            if key in _STANDARD_RECORD_ATTRS or key.startswith("_"):
                continue
            payload[key] = redact_value(value, key=key)

        if record.exc_info:
            payload["exception"] = scrub_text(self.formatException(record.exc_info))

        return json.dumps(payload, default=str, ensure_ascii=True)


def configure_logging(*, level: str = "INFO", environment: str = "development") -> None:
    """Configure root and framework loggers with redacted structured JSON output."""
    formatter = StructuredJSONFormatter(environment=environment)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level.upper())

    # Route Uvicorn & SQLAlchemy logs through the same structured JSON handler.
    for logger_name in ("uvicorn", "uvicorn.error", "sqlalchemy.engine"):
        target = logging.getLogger(logger_name)
        target.handlers.clear()
        target.propagate = True

    # Access logging is emitted by our dedicated middleware with request_id & redaction.
    uvicorn_access = logging.getLogger("uvicorn.access")
    uvicorn_access.handlers.clear()
    uvicorn_access.propagate = False
    uvicorn_access.disabled = True
