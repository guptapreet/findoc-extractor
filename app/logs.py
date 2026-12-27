"""One JSON object per log line, with the id of the request it belongs to, and no personal data.

First rule: we never log document contents or file names, only ids, statuses and timings.
Two safety nets for what slips through, such as a library quoting a value in an error:
- for an exception we log its type and where it happened, never its message;
- account numbers, GSTINs, emails and the like are masked in every message.
Neither can recognise a name in ordinary text, which is why the first rule exists.
"""
import json
import logging
import re
import traceback
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path

# A global that has a separate value for each request, even with many running at once.
request_id: ContextVar[str] = ContextVar("request_id", default="-")

PATTERNS = [
    (re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z]{3}\b", re.IGNORECASE), "[GSTIN]"),
    (re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b", re.IGNORECASE), "[PAN]"),
    (re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)*"), "[EMAIL]"),  # also matches UPI ids like name@bank
    # accounts, cards ("1234 5678 9012 3456") and phones ("98765 43210")
    (re.compile(r"\b(\d{9,18}|\d{4}([ -]\d{4}){2,4}|\d{5}[ -]\d{5})\b"), "[NUMBER]"),
]


def mask(text: str) -> str:
    for pattern, replacement in PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": mask(record.getMessage()),
            "request_id": request_id.get(),
            **getattr(record, "data", {}),  # from log.info("...", extra={"data": {...}})
        }
        if record.exc_info and record.exc_info[0]:
            kind, _, trace = record.exc_info
            entry["error"] = kind.__name__
            entry["at"] = [f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in traceback.extract_tb(trace)[-5:]]
        return json.dumps(entry)


def setup_logging() -> None:
    logging.basicConfig(level=logging.INFO)
    # uvicorn has its own handlers, so changing only the root logger would miss its errors.
    for name in ("", "uvicorn", "uvicorn.error"):
        for handler in logging.getLogger(name).handlers:
            handler.setFormatter(JsonFormatter())
    logging.getLogger("uvicorn.access").disabled = True  # it logs client addresses; web.py logs requests instead
    for noisy in ("httpx", "google_genai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
