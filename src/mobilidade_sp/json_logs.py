"""Logs with one JSON object per line, so that a program can search them."""

import json
import logging
from datetime import UTC, datetime
from typing import TextIO

# Python keeps the fields of `extra` next to its own ones in the record. An empty
# record shows which names are its own. A formatter of another handler can add the
# last two.
STANDARD_FIELDS = {*vars(logging.makeLogRecord({})), "message", "asctime"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        created = datetime.fromtimestamp(record.created, UTC)
        line: dict[str, object] = {
            "timestamp": created.isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            # The standard format has no local variables and respects "from None".
            # Both can hide a token, so do not replace it with a more detailed one.
            line["traceback"] = self.formatException(record.exc_info)
        for name, value in vars(record).items():
            if name not in STANDARD_FIELDS and name not in line:
                line[name] = _supported_by_json(value)
        return json.dumps(line)


def _supported_by_json(value: object) -> object:
    """Return the same value, or its text if JSON cannot represent it."""
    try:
        # Python writes NaN and Infinity by default, but they are not valid JSON.
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        return str(value)
    return value


def configure_logging(stream: TextIO) -> None:
    """Send the records of every logger to `stream`, at level INFO and above."""
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    # force=True removes older handlers, which would write lines that are not JSON.
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
