"""Tests for Layer 3 Input Adapters (Switch event -> Abstract Intent translation)."""

from __future__ import annotations

from homeassistant.core import HomeAssistant

from custom_components.zonelight.const import INPUT_SOURCE_EVENT
from custom_components.zonelight.inputs import InputAdapterManager, translate_raw_event
from custom_components.zonelight.models import InputIntent, RoomConfig, SwitchConfig
from custom_components.zonelight.phases import PhaseRegistry
from custom_components.zonelight.rooms import RoomController


def test_translate_raw_events() -> None:
    """Hardware button actions map cleanly to abstract InputIntents."""
    assert translate_raw_event("single") == InputIntent.TOGGLE
    assert translate_raw_event("double") == InputIntent.NEXT_PHASE
    assert translate_raw_event("hold") == InputIntent.DIM_START
    assert translate_raw_event("release") == InputIntent.DIM_STOP
    assert translate_raw_event("unknown_action") is None


async def test_event_entity_ignores_boot_restore_and_dispatches_real_press(
    hass: HomeAssistant,
) -> None:
    """Initial boot state restore (old_state=None) is ignored; real button press advances phase."""
    registry = PhaseRegistry()
    room = RoomController(hass, RoomConfig(room_id="study", name="Study"), registry)
    initial_phase = room.current_phase_id

    manager = InputAdapterManager(hass, {"study": room})
    sw_cfg = SwitchConfig(
        switch_id="study_wall",
        room_id="study",
        source_type=INPUT_SOURCE_EVENT,
        entity_id="event.study_switch",
    )
    await manager.async_bind_switch(sw_cfg)

    try:
        # 1. Boot state restore (old_state=None) MUST NOT trigger phase change
        hass.states.async_set(
            "event.study_switch",
            "2026-12-07T20:00:00+00:00",
            {"event_type": "double"},
        )
        await hass.async_block_till_done()
        assert room.current_phase_id == initial_phase
        assert room.is_override_active is False

        # 2. Actual new hardware button press (new timestamp) MUST advance phase
        hass.states.async_set(
            "event.study_switch",
            "2026-12-07T21:00:00+00:00",
            {"event_type": "double"},
        )
        await hass.async_block_till_done()
    finally:
        manager.async_unload()

    assert room.current_phase_id == registry.next_phase(initial_phase).phase_id
    assert room.is_override_active is True
