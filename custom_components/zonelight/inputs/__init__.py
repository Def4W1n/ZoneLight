"""Layer 3: Input Adapters — Hardware switch events to Abstract Intents."""

from __future__ import annotations

from .adapter import DEFAULT_EVENT_TO_INTENT, InputAdapterManager, translate_raw_event

__all__ = [
    "DEFAULT_EVENT_TO_INTENT",
    "InputAdapterManager",
    "translate_raw_event",
]
