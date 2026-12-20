"""Structured logging with request context and redaction.

Log an event name and fields: `log.info("stt.connected", extra={"attempt": 1})`.
Never pass conversation text, credentials or full phone numbers. Redaction is the
safety net for text that arrives from elsewhere, such as exception messages.
"""

import contextvars
import json
import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any

request_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("request_id", default=None)
connection_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "connection_id", default=None
)

_STANDARD = frozenset(vars(logging.makeLogRecord({}))) | {"message", "asctime", "taskName"}
_SECRET_FIELD = re.compile(r"password|secret|token|authorization|cookie|api_?key", re.I)
_PATTERNS = (
    (re.compile(r"(?i)\b(bearer|basic)\s+[\w.~+/=-]+"), r"\1 [redacted]"),
    (re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]*"), "[redacted]"),
    (re.compile(r"(?i)((?:token|key|secret|password|ticket)[\"']?\s*[=:]\s*[\"']?)[^\s&\"',}]+"),
     r"\1[redacted]"),
    (re.compile(r"(/exotel/ws/)[^\s?\"']+"), r"\1[redacted]"),
    (re.compile(r"(://)[^/\s:@]+:[^/\s@]+@"), r"\1[redacted]@"),
    (re.compile(r"\+?\d{6,}(\d{4})\b"), r"[number]\1"),
)  # fmt: skip


def redact(text: str) -> str:
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def _fields(record: logging.LogRecord) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, var in (("request_id", request_id), ("connection_id", connection_id)):
        if value := var.get():
            out[name] = value
    for key, value in vars(record).items():
        if key in _STANDARD or key.startswith("_"):
            continue
        if _SECRET_FIELD.search(key):
            value = "[redacted]"
        out[key] = redact(value) if isinstance(value, str) else value
    return out


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "event": redact(record.getMessage()),
            **_fields(record),
        }
        if record.exc_info:
            entry["exception"] = redact(self.formatException(record.exc_info))
        return json.dumps(entry, default=str)


class TextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        fields = " ".join(f"{k}={v}" for k, v in _fields(record).items())
        line = f"{self.formatTime(record, '%H:%M:%S')} {record.levelname:<7} "
        line += f"{redact(record.getMessage())} {fields}".rstrip()
        if record.exc_info:
            line += "\n" + redact(self.formatException(record.exc_info))
        return line


def configure_logging(level: str = "INFO", fmt: str = "text") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter() if fmt == "json" else TextFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    # aiohttp's access log prints raw URLs, which can hold the Exotel token.
    # The request middleware logs route templates instead.
    logging.getLogger("aiohttp.access").setLevel(logging.CRITICAL)
    for noisy in ("websockets", "urllib3", "aiosqlite", "alembic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
