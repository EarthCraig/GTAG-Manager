"""Structured logging for gtm-agent.

Dual handler: JSON-lines to a log file, human-readable to stderr via rich.
A redaction filter scrubs OAuth secrets and callback codes before they hit
either sink.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from rich.logging import RichHandler

REDACTED = "***REDACTED***"

_SECRET_KEYS = frozenset(
    {
        "Authorization",
        "authorization",
        "client_secret",
        "refresh_token",
        "access_token",
        "id_token",
    }
)

_OAUTH_CODE_RE = re.compile(r"code=[^&\s]+")


def _redact_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: (REDACTED if k in _SECRET_KEYS else _redact_value(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_value(v) for v in value]
    if isinstance(value, tuple):
        return tuple(_redact_value(v) for v in value)
    if isinstance(value, str):
        return _OAUTH_CODE_RE.sub("code=" + REDACTED, value)
    return value


class RedactingFilter(logging.Filter):
    """Redact secrets from the log record's msg and args before formatting."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = _OAUTH_CODE_RE.sub("code=" + REDACTED, record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = _redact_value(record.args)
            elif isinstance(record.args, tuple):
                record.args = tuple(_redact_value(a) for a in record.args)
            else:
                record.args = _redact_value(record.args)
        return True


class JsonLineFormatter(logging.Formatter):
    """One JSON object per line, suitable for `tail -f | jq`."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        for key, value in record.__dict__.items():
            if key in {
                "args",
                "asctime",
                "created",
                "exc_info",
                "exc_text",
                "filename",
                "funcName",
                "levelname",
                "levelno",
                "lineno",
                "module",
                "msecs",
                "message",
                "msg",
                "name",
                "pathname",
                "process",
                "processName",
                "relativeCreated",
                "stack_info",
                "thread",
                "threadName",
                "taskName",
            }:
                continue
            try:
                json.dumps(value)
            except (TypeError, ValueError):
                value = repr(value)
            payload[key] = value
        return json.dumps(payload, default=str)


def setup_logging(
    level: str = "INFO",
    log_file: Path | str | None = "./gtm-agent.log",
) -> logging.Logger:
    logger = logging.getLogger("gtm_agent")
    logger.setLevel(level)
    logger.propagate = False

    for handler in list(logger.handlers):
        logger.removeHandler(handler)

    redactor = RedactingFilter()

    if log_file is not None:
        path = Path(log_file)
        if path.parent and str(path.parent) not in {"", "."}:
            path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(path, encoding="utf-8")
        file_handler.setLevel(level)
        file_handler.setFormatter(JsonLineFormatter())
        file_handler.addFilter(redactor)
        logger.addHandler(file_handler)

    rich_handler = RichHandler(
        rich_tracebacks=True,
        show_time=True,
        show_path=False,
        markup=False,
    )
    rich_handler.setLevel(level)
    rich_handler.addFilter(redactor)
    logger.addHandler(rich_handler)

    return logger


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"gtm_agent.{name}" if not name.startswith("gtm_agent") else name)
