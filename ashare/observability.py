"""Structured application logging and request context."""
from __future__ import annotations

import contextvars
import json
import logging
import os
from datetime import datetime, timezone


request_id_context: contextvars.ContextVar[str] = contextvars.ContextVar(
    "stock1_request_id", default="-"
)


class JsonLogFormatter(logging.Formatter):
    """Emit one JSON object per log line for log collectors."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.fromtimestamp(
                record.created, tz=timezone.utc
            ).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        request_id = getattr(record, "request_id", request_id_context.get())
        if request_id and request_id != "-":
            payload["request_id"] = request_id
        for field in ("method", "path", "status_code", "duration_ms", "job_id", "exception", "backup", "exported_backup", "sha256", "expired_backups_removed", "expired_exports_removed", "timezone", "jobs", "hint", "task_id", "status", "success_count", "failed_count", "alert_event"):
            value = getattr(record, field, None)
            if value is not None:
                payload[field] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def configure_logging(name: str = "stock1.api") -> logging.Logger:
    """Configure a dedicated structured logger without changing root handlers."""
    logger = logging.getLogger(name)
    level_name = os.getenv("STOCK1_LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    logger.setLevel(level)
    logger.propagate = False

    if not any(getattr(handler, "_stock1_handler", False) for handler in logger.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(JsonLogFormatter())
        handler._stock1_handler = True
        logger.addHandler(handler)

    return logger
