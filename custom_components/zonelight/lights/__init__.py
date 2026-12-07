"""Layer 4: Proxy Light helpers (capability detection & HomeKit labeling)."""

from __future__ import annotations

from .proxy import async_ensure_homekit_label, resolve_proxy_color_modes

__all__ = [
    "async_ensure_homekit_label",
    "resolve_proxy_color_modes",
]
