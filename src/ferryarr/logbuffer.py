"""Recent log records in memory for ``GET /api/v1/system/logs``: a bounded ring buffer on the ``ferryarr``
logger. Nothing is written to disk."""

from __future__ import annotations

import logging
from collections import deque
from datetime import UTC, datetime
from typing import Any

CAPACITY = 1000


class RingBufferHandler(logging.Handler):
    def __init__(self, capacity: int = CAPACITY) -> None:
        super().__init__()
        self.records: deque[dict[str, Any]] = deque(maxlen=capacity)
        self.setFormatter(logging.Formatter("%(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.records.append(
                {
                    "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
                    "level": record.levelname,
                    "logger": record.name,
                    "message": self.format(record),
                }
            )
        except Exception:  # never let logging break the caller
            self.handleError(record)

    def recent(self, limit: int) -> list[dict[str, Any]]:
        """The last ``limit`` records, oldest first."""
        items = list(self.records)
        return items[-limit:] if limit > 0 else []


_handler: RingBufferHandler | None = None


def install(log_level: str = "info") -> RingBufferHandler:
    """Attach the buffer to the ``ferryarr`` logger once, at INFO or the configured level, whichever is more
    verbose. Calling it again (another ``create_app``) only adjusts the level."""
    global _handler
    level = min(logging.INFO, logging.getLevelNamesMapping().get(log_level.upper(), logging.INFO))
    logger = logging.getLogger("ferryarr")
    if _handler is None:
        _handler = RingBufferHandler()
    if _handler not in logger.handlers:
        logger.addHandler(_handler)
    _handler.setLevel(min(_handler.level or level, level))
    if logger.level == logging.NOTSET or logger.level > level:
        logger.setLevel(level)
    return _handler


def recent(limit: int = 200) -> list[dict[str, Any]]:
    return _handler.recent(limit) if _handler else []
