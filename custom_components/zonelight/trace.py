"""Lightweight in-memory black-box event trace buffer for diagnostics and debug logging."""

from __future__ import annotations

from collections import deque
import logging
from typing import Any

from homeassistant.util import dt as dt_util

_LOGGER = logging.getLogger(__name__)

DEFAULT_TRACE_MAXLEN = 200


class EventTraceBuffer:
    """Bounded in-memory ring buffer recording recent ZoneLight runtime events.

    Runs continuously with negligible memory overhead (default 200 entries) so
    Home Assistant's "Download Diagnostics" always includes recent decisions
    even when debug logging was not enabled beforehand.
    """

    def __init__(self, maxlen: int = DEFAULT_TRACE_MAXLEN) -> None:
        self._events: deque[dict[str, Any]] = deque(maxlen=maxlen)

    def record(self, category: str, event: str, **details: Any) -> None:
        """Append a structured event to the ring buffer and mirror to debug log."""
        entry: dict[str, Any] = {
            "ts": dt_util.now().isoformat(),
            "category": category,
            "event": event,
        }
        if details:
            entry["details"] = details
        self._events.append(entry)
        _LOGGER.debug("ZoneLight [%s:%s] %s", category, event, details or "")

    def snapshot(self) -> list[dict[str, Any]]:
        """Return a JSON-serializable snapshot of all recorded events (oldest first)."""
        return list(self._events)

    def __len__(self) -> int:
        return len(self._events)
