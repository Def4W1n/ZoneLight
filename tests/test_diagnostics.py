"""Tests for ZoneLight HA Diagnostics (1-click Download Diagnostics) & EventTraceBuffer."""

from __future__ import annotations

import json
from typing import Any

from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant

from custom_components.zonelight.const import (
    CONF_DRIVER_TYPE,
    CONF_ENTITY_ID,
    CONF_LIGHT_NAME,
    CONF_LIGHTS,
    CONF_QUEUE_DELAY_MS,
    CONF_ROOM_ID,
    CONF_ROOM_NAME,
    CONF_ROOMS,
    CONF_TIME_PROVIDER,
    DOMAIN,
    DRIVER_PARAMETER,
    TIME_PROVIDER_ASTRONOMICAL,
)
from custom_components.zonelight.diagnostics import async_get_config_entry_diagnostics
from custom_components.zonelight.trace import EventTraceBuffer


def test_event_trace_buffer_respects_maxlen() -> None:
    """EventTraceBuffer stays bounded in memory."""
    buf = EventTraceBuffer(maxlen=3)
    for idx in range(5):
        buf.record("test", "tick", idx=idx)
    snap = buf.snapshot()
    assert len(snap) == 3
    assert [e["details"]["idx"] for e in snap] == [2, 3, 4]


async def test_diagnostics_exports_runtime_state_and_recent_events(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """Download Diagnostics exports JSON-safe config, live states, and black-box trace."""
    del capture_service_calls
    hass.states.async_set(
        "sun.sun", "below_horizon", {"elevation": -15.0, "rising": False}
    )
    hass.states.async_set(
        "light.nursery_lamp",
        "off",
        {
            "supported_color_modes": ["color_temp"],
            "min_color_temp_kelvin": 2200,
            "max_color_temp_kelvin": 6500,
        },
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="ZoneLight",
        data={
            CONF_TIME_PROVIDER: TIME_PROVIDER_ASTRONOMICAL,
            CONF_QUEUE_DELAY_MS: 0,
        },
        options={
            CONF_ROOMS: [{CONF_ROOM_ID: "nursery", CONF_ROOM_NAME: "Nursery"}],
            CONF_LIGHTS: [
                {
                    CONF_ROOM_ID: "nursery",
                    CONF_ENTITY_ID: "light.nursery_lamp",
                    CONF_LIGHT_NAME: "Nursery Lamp",
                    CONF_DRIVER_TYPE: DRIVER_PARAMETER,
                }
            ],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Trigger a couple of real runtime events so the black-box trace is populated
    room = entry.runtime_data.rooms["nursery"]
    await room.async_force_day_phase(turn_on_lights=True)
    await entry.runtime_data.command_queue.wait_until_idle()

    diag = await async_get_config_entry_diagnostics(hass, entry)

    # Must be strictly JSON-serializable for HA Download Diagnostics
    encoded = json.dumps(diag)
    assert len(encoded) > 100

    assert diag["time_engine"]["sun"]["elevation"] == -15.0
    assert diag["queue"]["dispatched_count"] >= 1
    assert "nursery" in diag["rooms"]
    assert diag["rooms"]["nursery"]["mode"] == "phase_override"
    assert diag["rooms"]["nursery"]["active_phase_id"] == "day"
    assert "light.nursery_lamp" in diag["rooms"]["nursery"]["lights"]

    events = diag["recent_events"]
    event_keys = {(e["category"], e["event"]) for e in events}
    assert ("room", "force_day") in event_keys
    assert ("queue", "dispatched") in event_keys

    assert await hass.config_entries.async_unload(entry.entry_id)
