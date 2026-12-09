"""Home Assistant Diagnostics support for ZoneLight (1-click Download Diagnostics)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .models import ZoneLightConfigEntry

TO_REDACT: set[str] = {
    "token",
    "access_token",
    "password",
    "api_key",
    "latitude",
    "longitude",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ZoneLightConfigEntry
) -> dict[str, Any]:
    """Return a JSON-serializable diagnostic snapshot of ZoneLight runtime & recent events."""
    runtime = entry.runtime_data

    sun_state = hass.states.get("sun.sun")
    sun_info: dict[str, Any] | None = None
    if sun_state is not None:
        sun_info = {
            "state": sun_state.state,
            "elevation": sun_state.attributes.get("elevation"),
            "rising": sun_state.attributes.get("rising"),
            "next_rising": sun_state.attributes.get("next_rising"),
            "next_setting": sun_state.attributes.get("next_setting"),
        }

    ctx = runtime.coordinator.data
    time_engine_info: dict[str, Any] = {
        "current_context": (
            {
                "phase_id": ctx.phase_id,
                "next_phase_id": ctx.next_phase_id,
                "progress": round(ctx.progress, 4),
                "timestamp": ctx.timestamp.isoformat(),
            }
            if ctx is not None
            else None
        ),
        "sun": sun_info,
    }

    phases_info = [
        {
            "phase_id": p.phase_id,
            "z2m_scene_id": p.z2m_scene_id,
            "name": p.name,
            "default_brightness_pct": p.default_brightness_pct,
            "default_color_temp_kelvin": p.default_color_temp_kelvin,
            "default_hs_color": (
                list(p.default_hs_color) if p.default_hs_color is not None else None
            ),
        }
        for p in runtime.phase_registry.ordered_phases()
    ]

    queue_info = {
        "delay_ms": round(runtime.command_queue.delay_s * 1000),
        "dry_run": runtime.command_queue.dry_run,
        "pending_count": runtime.command_queue.pending_count,
        "dispatched_count": runtime.command_queue.dispatched_count,
        "dry_run_log_count": len(runtime.command_queue.dry_run_log),
    }

    rooms_info = {
        room_id: controller.diagnostic_snapshot()
        for room_id, controller in runtime.rooms.items()
    }

    payload: dict[str, Any] = {
        "config_entry": {
            "title": entry.title,
            "version": entry.version,
            "data": dict(entry.data),
            "options": dict(entry.options),
        },
        "time_engine": time_engine_info,
        "phases": phases_info,
        "queue": queue_info,
        "rooms": rooms_info,
        "recent_events": runtime.trace.snapshot(),
    }
    return async_redact_data(payload, TO_REDACT)
