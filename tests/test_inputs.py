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


async def test_switch_force_day_intent_invokes_force_day_phase(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, object]]],
) -> None:
    """Triggering INTENT_FORCE_DAY from a mapped physical switch forces 'day' and turns on lights."""
    from custom_components.zonelight.const import INTENT_FORCE_DAY, PHASE_DAY
    from custom_components.zonelight.drivers import ParameterDriver
    from custom_components.zonelight.models import LightConfig
    from custom_components.zonelight.queue import ZigbeeCommandQueue

    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    driver = ParameterDriver(hass, registry, queue)

    room = RoomController(hass, RoomConfig(room_id="nursery", name="Nursery"), registry)
    room.bind_light(
        LightConfig(
            entity_id="light.crib_lamp",
            room_id="nursery",
            name="Crib Lamp",
            driver_type="parameter",
        ),
        driver,
    )
    hass.states.async_set(
        "light.crib_lamp", "off", {"supported_color_modes": ["color_temp"]}
    )

    manager = InputAdapterManager(hass, {"nursery": room})
    sw_cfg = SwitchConfig(
        switch_id="nursery_remote",
        room_id="nursery",
        source_type=INPUT_SOURCE_EVENT,
        entity_id="event.nursery_remote",
        event_map={"hold": INTENT_FORCE_DAY},
    )
    await manager.async_bind_switch(sw_cfg)

    try:
        # Initial boot state
        hass.states.async_set(
            "event.nursery_remote",
            "2026-12-09T01:00:00+00:00",
            {"event_type": "single"},
        )
        await hass.async_block_till_done()

        # Hold press mapped to INTENT_FORCE_DAY
        hass.states.async_set(
            "event.nursery_remote",
            "2026-12-09T02:00:00+00:00",
            {"event_type": "hold"},
        )
        await hass.async_block_till_done()
        await queue.wait_until_idle()
    finally:
        manager.async_unload()
        await queue.stop()

    assert room.current_phase_id == PHASE_DAY
    assert room.is_override_active is True
    assert len(capture_service_calls["light.turn_on"]) == 1
    assert capture_service_calls["light.turn_on"][0]["entity_id"] == "light.crib_lamp"
    assert capture_service_calls["light.turn_on"][0]["brightness"] == 255
    assert capture_service_calls["light.turn_on"][0]["color_temp_kelvin"] == 5000


async def test_strict_per_button_rules_isolate_left_and_right_buttons(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """Two-gang switch rules with strict_event_map only fire for their exact action."""
    from custom_components.zonelight.const import (
        INTENT_RESET_OVERRIDE,
        INTENT_TURN_OFF,
        INTENT_TURN_ON,
    )
    from custom_components.zonelight.drivers import ParameterDriver
    from custom_components.zonelight.models import LightConfig
    from custom_components.zonelight.queue import ZigbeeCommandQueue

    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    driver = ParameterDriver(hass, registry, queue)
    room = RoomController(hass, RoomConfig(room_id="lr", name="LR"), registry)
    room.bind_light(LightConfig("light.lustr", "lr", "Lustr", "parameter"), driver)
    room.bind_light(LightConfig("light.lampy", "lr", "Lampy", "parameter"), driver)
    hass.states.async_set("light.lustr", "off", {"supported_color_modes": ["color_temp"]})
    hass.states.async_set("light.lampy", "off", {"supported_color_modes": ["color_temp"]})

    manager = InputAdapterManager(hass, {"lr": room})
    rule_left = SwitchConfig(
        switch_id="sw_left",
        room_id="lr",
        source_type=INPUT_SOURCE_EVENT,
        entity_id="event.aqara_2gang",
        target_light_entity_id="light.lustr",
        event_map={"single_left": INTENT_TURN_ON},
        strict_event_map=True,
    )
    rule_right = SwitchConfig(
        switch_id="sw_right",
        room_id="lr",
        source_type=INPUT_SOURCE_EVENT,
        entity_id="event.aqara_2gang",
        target_light_entity_id="light.lampy",
        event_map={"single_right": INTENT_TURN_ON},
        strict_event_map=True,
    )
    rule_off = SwitchConfig(
        switch_id="sw_off",
        room_id="lr",
        source_type=INPUT_SOURCE_EVENT,
        entity_id="event.aqara_2gang",
        event_map={"double_right": INTENT_TURN_OFF},
        strict_event_map=True,
    )
    rule_reset = SwitchConfig(
        switch_id="sw_reset",
        room_id="lr",
        source_type=INPUT_SOURCE_EVENT,
        entity_id="event.aqara_2gang",
        event_map={"hold_left": INTENT_RESET_OVERRIDE},
        strict_event_map=True,
    )
    for r in (rule_left, rule_right, rule_off, rule_reset):
        await manager.async_bind_switch(r)

    try:
        # Boot state
        hass.states.async_set(
            "event.aqara_2gang", "2026-12-10T21:00:00+00:00", {"event_type": "single_left"}
        )
        await hass.async_block_till_done()

        # Press single_right -> ONLY rule_right fires (turns on light.lampy, NOT light.lustr!)
        hass.states.async_set(
            "event.aqara_2gang", "2026-12-10T21:00:05+00:00", {"event_type": "single_right"}
        )
        await hass.async_block_till_done()
        await queue.wait_until_idle()
        assert [c["entity_id"] for c in capture_service_calls["light.turn_on"]] == [
            "light.lampy"
        ]

        # Press double_right -> turns off room
        hass.states.async_set(
            "event.aqara_2gang", "2026-12-10T21:00:10+00:00", {"event_type": "double_right"}
        )
        await hass.async_block_till_done()
        await queue.wait_until_idle()
        assert len(capture_service_calls["light.turn_off"]) == 2

        # Activate override then press hold_left -> resets override back to AUTO
        await room.async_set_phase("day")
        assert room.is_override_active is True
        hass.states.async_set(
            "event.aqara_2gang", "2026-12-10T21:00:15+00:00", {"event_type": "hold_left"}
        )
        await hass.async_block_till_done()
        await queue.wait_until_idle()
        assert room.is_override_active is False
    finally:
        manager.async_unload()
        await queue.stop()
