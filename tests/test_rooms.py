"""Tests for Layer 2 RoomController (Active-only sync, Anti-Zombie debounce, Auto-Reset)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from homeassistant.core import HomeAssistant

from custom_components.zonelight.drivers import ParameterDriver
from custom_components.zonelight.models import (
    LightConfig,
    LightStateContext,
    RoomConfig,
    RoomMode,
)
from custom_components.zonelight.phases import PhaseRegistry
from custom_components.zonelight.queue import ZigbeeCommandQueue
from custom_components.zonelight.rooms import RoomController


async def test_phase_sync_updates_only_on_individual_lights(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """Phase transitions update ONLY currently ON lights, never OFF lights."""
    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    driver = ParameterDriver(hass, registry, queue)

    room = RoomController(
        hass, RoomConfig(room_id="living", name="Living Room"), registry
    )
    light_on = LightConfig(
        entity_id="light.living_lamp",
        room_id="living",
        name="Lamp",
        driver_type="parameter",
    )
    light_off = LightConfig(
        entity_id="light.living_ceiling",
        room_id="living",
        name="Ceiling",
        driver_type="parameter",
    )
    room.bind_light(light_on, driver)
    room.bind_light(light_off, driver)

    hass.states.async_set(
        "light.living_lamp", "on", {"supported_color_modes": ["color_temp"]}
    )
    hass.states.async_set(
        "light.living_ceiling", "off", {"supported_color_modes": ["color_temp"]}
    )

    try:
        ctx = LightStateContext(
            phase_id="evening",
            next_phase_id="night",
            progress=0.1,
            timestamp=datetime(2026, 12, 7, 20, 0, tzinfo=timezone.utc),
        )
        await room.async_handle_global_context(ctx)
        await queue.wait_until_idle()
    finally:
        await queue.stop()

    turn_on_calls = capture_service_calls["light.turn_on"]
    assert len(turn_on_calls) == 1
    assert turn_on_calls[0]["entity_id"] == "light.living_lamp"
    assert turn_on_calls[0]["color_temp_kelvin"] == registry.get("evening").default_color_temp_kelvin


async def test_anti_zombie_lockout_blocks_phase_sync_and_enables_auto_reset(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """A delayed Zigbee ON report during anti-zombie lockout cannot re-trigger a turned-off light."""
    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    driver = ParameterDriver(hass, registry, queue)

    room = RoomController(
        hass,
        RoomConfig(room_id="bedroom", name="Bedroom"),
        registry,
        anti_zombie_window_s=0.15,
    )
    bulb = LightConfig(
        entity_id="light.bedroom_main",
        room_id="bedroom",
        name="Main",
        driver_type="parameter",
    )
    room.bind_light(bulb, driver)
    room.async_start_tracking()

    try:
        # Light is ON and user overrides phase to 'evening'
        hass.states.async_set(
            "light.bedroom_main", "on", {"supported_color_modes": ["color_temp"]}
        )
        await room.async_set_phase("evening")
        await queue.wait_until_idle()
        assert room.mode == RoomMode.PHASE_OVERRIDE
        capture_service_calls["light.turn_on"].clear()

        # User turns off the light -> anti-zombie lockout activates
        room.record_turn_off("light.bedroom_main")
        assert room.is_in_lockout("light.bedroom_main")

        # Even if HA state still reports "on" (delayed Zigbee report), phase sync MUST NOT touch it
        updated = await room.async_sync_active_lights()
        await queue.wait_until_idle()
        assert updated == []
        assert capture_service_calls["light.turn_on"] == []

        # Physical light reports "off"
        hass.states.async_set("light.bedroom_main", "off")
        await hass.async_block_till_done()

        # Wait past the anti-zombie window -> room auto-resets to AUTO
        await asyncio.sleep(0.22)
        assert room.mode == RoomMode.AUTO
    finally:
        room.async_stop_tracking()
        await queue.stop()
