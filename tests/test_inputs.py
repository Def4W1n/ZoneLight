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
    assert translate_raw_event("brightness_move_up") == InputIntent.DIM_UP_START
    assert translate_raw_event("brightness_move_down") == InputIntent.DIM_DOWN_START
    assert translate_raw_event("release") == InputIntent.DIM_STOP
    assert translate_raw_event("brightness_stop") == InputIntent.DIM_STOP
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


async def test_step_brighten_and_dim_preserves_warm_color_and_locks_override(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, object]]],
) -> None:
    """Kitchen night scenario: BRIGHTEN/DIM changes ONLY brightness, keeps warm Kelvin, locks override."""
    from custom_components.zonelight.const import INTENT_BRIGHTEN, INTENT_DIM
    from homeassistant.util import dt as dt_util

    from custom_components.zonelight.drivers import ParameterDriver
    from custom_components.zonelight.models import LightConfig, LightStateContext
    from custom_components.zonelight.queue import ZigbeeCommandQueue

    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    driver = ParameterDriver(hass, registry, queue)

    room = RoomController(hass, RoomConfig(room_id="kitchen", name="Kitchen"), registry)
    await room.async_handle_global_context(
        LightStateContext(
            phase_id="night",
            next_phase_id="morning",
            progress=0.0,
            timestamp=dt_util.now(),
        )
    )
    room.bind_light(
        LightConfig("light.kitchen_main", "kitchen", "Kitchen Main", "parameter"),
        driver,
    )
    # Night phase, bulb is ON at low warm brightness (38 ~= 15%)
    hass.states.async_set(
        "light.kitchen_main",
        "on",
        {
            "supported_color_modes": ["color_temp"],
            "brightness": 38,
            "color_temp_kelvin": 2200,
        },
    )

    manager = InputAdapterManager(hass, {"kitchen": room})
    sw_up = SwitchConfig(
        switch_id="kitchen_up",
        room_id="kitchen",
        source_type=INPUT_SOURCE_EVENT,
        entity_id="event.kitchen_remote",
        event_map={"on": INTENT_BRIGHTEN},
        strict_event_map=True,
    )
    sw_down = SwitchConfig(
        switch_id="kitchen_down",
        room_id="kitchen",
        source_type=INPUT_SOURCE_EVENT,
        entity_id="event.kitchen_remote",
        event_map={"off": INTENT_DIM},
        strict_event_map=True,
    )
    await manager.async_bind_switch(sw_up)
    await manager.async_bind_switch(sw_down)

    try:
        # Boot event ignored
        hass.states.async_set(
            "event.kitchen_remote", "2026-12-11T22:00:00+00:00", {"event_type": "on"}
        )
        await hass.async_block_till_done()

        # Press BRIGHTEN (+20% = +51 -> 38 + 51 = 89), MUST NOT touch color_temp_kelvin!
        hass.states.async_set(
            "event.kitchen_remote", "2026-12-11T22:00:05+00:00", {"event_type": "on"}
        )
        await hass.async_block_till_done()
        await queue.wait_until_idle()

        assert len(capture_service_calls["light.turn_on"]) == 1
        call = capture_service_calls["light.turn_on"][0]
        assert call == {"entity_id": "light.kitchen_main", "brightness": 89}
        assert "color_temp_kelvin" not in call
        assert room.is_override_active is True

        # Simulate bulb reporting brightness=89, then press DIM (-51 -> 38)
        hass.states.async_set(
            "light.kitchen_main",
            "on",
            {
                "supported_color_modes": ["color_temp"],
                "brightness": 89,
                "color_temp_kelvin": 2200,
            },
        )
        hass.states.async_set(
            "event.kitchen_remote", "2026-12-11T22:00:10+00:00", {"event_type": "off"}
        )
        await hass.async_block_till_done()
        await queue.wait_until_idle()
        assert capture_service_calls["light.turn_on"][-1] == {
            "entity_id": "light.kitchen_main",
            "brightness": 38,
        }

        # Press DIM again from 38 -> clamps to floor 1 (never turns bulb off)
        hass.states.async_set(
            "light.kitchen_main",
            "on",
            {"supported_color_modes": ["color_temp"], "brightness": 38},
        )
        hass.states.async_set(
            "event.kitchen_remote", "2026-12-11T22:00:15+00:00", {"event_type": "off"}
        )
        await hass.async_block_till_done()
        await queue.wait_until_idle()
        assert capture_service_calls["light.turn_on"][-1] == {
            "entity_id": "light.kitchen_main",
            "brightness": 1,
        }
    finally:
        manager.async_unload()
        await queue.stop()


async def test_step_brighten_from_off_ignites_warm_and_dim_from_off_is_noop(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, object]]],
) -> None:
    """DIM when OFF does nothing (Rule #3); BRIGHTEN when OFF ignites in current phase."""
    from homeassistant.util import dt as dt_util

    from custom_components.zonelight.drivers import ParameterDriver
    from custom_components.zonelight.models import LightConfig, LightStateContext
    from custom_components.zonelight.queue import ZigbeeCommandQueue

    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    driver = ParameterDriver(hass, registry, queue)

    room = RoomController(hass, RoomConfig(room_id="kitchen", name="Kitchen"), registry)
    await room.async_handle_global_context(
        LightStateContext(
            phase_id="night",
            next_phase_id="morning",
            progress=0.0,
            timestamp=dt_util.now(),
        )
    )
    room.bind_light(
        LightConfig("light.kitchen_main", "kitchen", "Kitchen Main", "parameter"),
        driver,
    )
    hass.states.async_set(
        "light.kitchen_main", "off", {"supported_color_modes": ["color_temp"]}
    )

    try:
        # DIM when off -> no-op
        res_dim = await room.async_step_brightness(-20)
        await queue.wait_until_idle()
        assert res_dim is None
        assert len(capture_service_calls["light.turn_on"]) == 0

        # BRIGHTEN when off -> ignites into current phase (night: 2200K) with brightness=51
        res_up = await room.async_step_brightness(20)
        await queue.wait_until_idle()
        assert res_up == 51
        assert len(capture_service_calls["light.turn_on"]) == 1
        call = capture_service_calls["light.turn_on"][0]
        assert call["entity_id"] == "light.kitchen_main"
        assert call["brightness"] == 51
        assert call["color_temp_kelvin"] == 2200
        assert room.is_override_active is True
    finally:
        await queue.stop()


async def test_smooth_hold_dim_up_down_and_stop(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, object]]],
) -> None:
    """Hold-to-dim ramps brightness smoothly without changing color, and stops on DIM_STOP."""
    import asyncio

    from custom_components.zonelight.const import (
        INTENT_DIM_DOWN_START,
        INTENT_DIM_STOP,
        INTENT_DIM_UP_START,
    )
    from homeassistant.util import dt as dt_util

    from custom_components.zonelight.drivers import ParameterDriver
    from custom_components.zonelight.models import LightConfig, LightStateContext
    from custom_components.zonelight.queue import ZigbeeCommandQueue

    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    driver = ParameterDriver(hass, registry, queue)

    room = RoomController(hass, RoomConfig(room_id="kitchen", name="Kitchen"), registry)
    await room.async_handle_global_context(
        LightStateContext(
            phase_id="night",
            next_phase_id="morning",
            progress=0.0,
            timestamp=dt_util.now(),
        )
    )
    room.bind_light(
        LightConfig("light.kitchen_main", "kitchen", "Kitchen Main", "parameter"),
        driver,
    )
    hass.states.async_set(
        "light.kitchen_main",
        "on",
        {
            "supported_color_modes": ["color_temp"],
            "brightness": 40,
            "color_temp_kelvin": 2200,
        },
    )

    manager = InputAdapterManager(hass, {"kitchen": room})
    sw_cfg = SwitchConfig(
        switch_id="kitchen_hold",
        room_id="kitchen",
        source_type=INPUT_SOURCE_EVENT,
        entity_id="event.kitchen_hold",
        event_map={
            "brightness_move_up": INTENT_DIM_UP_START,
            "brightness_move_down": INTENT_DIM_DOWN_START,
            "brightness_stop": INTENT_DIM_STOP,
        },
        strict_event_map=True,
    )
    await manager.async_bind_switch(sw_cfg)

    try:
        # Start fast smooth brighten directly to verify multi-step loop + stop
        await room.async_start_dimming(+1, step_pct=15, interval_s=0.1, max_duration_s=2.0)
        await asyncio.sleep(0.25)
        room.async_stop_dimming()
        await queue.wait_until_idle()

        calls_after_stop = len(capture_service_calls["light.turn_on"])
        assert calls_after_stop >= 2
        # Verify strictly increasing brightness and NO color_temp_kelvin sent
        brightnesses = [int(c["brightness"]) for c in capture_service_calls["light.turn_on"]]
        assert brightnesses == sorted(brightnesses)
        assert brightnesses[-1] > brightnesses[0]
        assert all("color_temp_kelvin" not in c for c in capture_service_calls["light.turn_on"])

        # Ensure loop truly stopped after async_stop_dimming()
        await asyncio.sleep(0.15)
        assert len(capture_service_calls["light.turn_on"]) == calls_after_stop

        # Verify switch intent routing for DIM_DOWN_START + DIM_STOP
        hass.states.async_set(
            "light.kitchen_main",
            "on",
            {"supported_color_modes": ["color_temp"], "brightness": 180},
        )
        await manager.async_dispatch_intent(sw_cfg, InputIntent.DIM_DOWN_START)
        await manager.async_dispatch_intent(sw_cfg, InputIntent.DIM_STOP)
        await queue.wait_until_idle()
        assert capture_service_calls["light.turn_on"][-1] == {
            "entity_id": "light.kitchen_main",
            "brightness": 142,
        }
    finally:
        room.async_stop_tracking()
        manager.async_unload()
        await queue.stop()


async def test_single_button_toggle_dimming_alternates_direction_and_stops_at_bounds(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, object]]],
) -> None:
    """1-button hold dimming: goes up to 255 & stops -> next hold goes down -> next hold goes up."""
    from homeassistant.util import dt as dt_util

    from custom_components.zonelight.const import INTENT_DIM_STOP, INTENT_DIM_TOGGLE_START
    from custom_components.zonelight.drivers import ParameterDriver
    from custom_components.zonelight.models import LightConfig, LightStateContext
    from custom_components.zonelight.queue import ZigbeeCommandQueue

    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    driver = ParameterDriver(hass, registry, queue)

    room = RoomController(hass, RoomConfig(room_id="kitchen", name="Kitchen"), registry)
    await room.async_handle_global_context(
        LightStateContext(
            phase_id="night",
            next_phase_id="morning",
            progress=0.0,
            timestamp=dt_util.now(),
        )
    )
    room.bind_light(
        LightConfig("light.kitchen_main", "kitchen", "Kitchen Main", "parameter"),
        driver,
    )
    hass.states.async_set(
        "light.kitchen_main",
        "on",
        {"supported_color_modes": ["color_temp"], "brightness": 230},
    )

    manager = InputAdapterManager(hass, {"kitchen": room})
    sw_cfg = SwitchConfig(
        switch_id="single_btn",
        room_id="kitchen",
        source_type=INPUT_SOURCE_EVENT,
        entity_id="event.single_btn",
        event_map={
            "hold": INTENT_DIM_TOGGLE_START,
            "release": INTENT_DIM_STOP,
        },
        strict_event_map=True,
    )
    await manager.async_bind_switch(sw_cfg)

    try:
        # 1st hold from 230 -> goes UP (+1) to ceiling 255 and stops automatically
        await manager.async_dispatch_intent(sw_cfg, InputIntent.DIM_TOGGLE_START)
        await queue.wait_until_idle()
        assert capture_service_calls["light.turn_on"][-1] == {
            "entity_id": "light.kitchen_main",
            "brightness": 255,
        }
        await manager.async_dispatch_intent(sw_cfg, InputIntent.DIM_STOP)

        # Simulate bulb reporting 255 -> 2nd hold MUST go DOWN (-1)
        hass.states.async_set(
            "light.kitchen_main",
            "on",
            {"supported_color_modes": ["color_temp"], "brightness": 255},
        )
        await manager.async_dispatch_intent(sw_cfg, InputIntent.DIM_TOGGLE_START)
        await manager.async_dispatch_intent(sw_cfg, InputIntent.DIM_STOP)
        await queue.wait_until_idle()
        b_after_down = int(capture_service_calls["light.turn_on"][-1]["brightness"])
        assert b_after_down < 255

        # Simulate bulb at mid-level -> 3rd hold MUST reverse back UP (+1)
        hass.states.async_set(
            "light.kitchen_main",
            "on",
            {"supported_color_modes": ["color_temp"], "brightness": b_after_down},
        )
        await manager.async_dispatch_intent(sw_cfg, InputIntent.DIM_TOGGLE_START)
        await manager.async_dispatch_intent(sw_cfg, InputIntent.DIM_STOP)
        await queue.wait_until_idle()
        b_after_up = int(capture_service_calls["light.turn_on"][-1]["brightness"])
        assert b_after_up > b_after_down
    finally:
        room.async_stop_tracking()
        manager.async_unload()
        await queue.stop()


async def test_rotary_dial_e2490_mqtt_json_action_level_preserves_color(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, object]]],
    monkeypatch: object,
) -> None:
    """IKEA E2490 BILRESA: subscribes to parent JSON topic, applies action_level keeping color."""
    from types import SimpleNamespace

    from homeassistant.components import mqtt
    from homeassistant.util import dt as dt_util

    from custom_components.zonelight.const import INPUT_SOURCE_MQTT, INTENT_SET_BRIGHTNESS
    from custom_components.zonelight.drivers import ParameterDriver
    from custom_components.zonelight.models import LightConfig, LightStateContext
    from custom_components.zonelight.queue import ZigbeeCommandQueue

    subscriptions: dict[str, object] = {}

    async def _fake_subscribe(_hass: HomeAssistant, topic: str, cb: object) -> object:
        subscriptions[topic] = cb
        return lambda: subscriptions.pop(topic, None)

    monkeypatch.setattr(mqtt, "async_subscribe", _fake_subscribe)

    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    driver = ParameterDriver(hass, registry, queue)

    room = RoomController(hass, RoomConfig(room_id="kitchen", name="Kitchen"), registry)
    await room.async_handle_global_context(
        LightStateContext(
            phase_id="night",
            next_phase_id="morning",
            progress=0.0,
            timestamp=dt_util.now(),
        )
    )
    room.bind_light(
        LightConfig("light.kitchen_main", "kitchen", "Kitchen Main", "parameter"),
        driver,
    )
    hass.states.async_set(
        "light.kitchen_main",
        "on",
        {"supported_color_modes": ["color_temp"], "brightness": 40, "color_temp_kelvin": 2200},
    )

    manager = InputAdapterManager(hass, {"kitchen": room})
    sw_cfg = SwitchConfig(
        switch_id="e2490_dial",
        room_id="kitchen",
        source_type=INPUT_SOURCE_MQTT,
        mqtt_topic="zigbee2mqtt/0x6cd8fb00000acdb0/action",
        target_light_entity_id="light.kitchen_main",
        event_map={"brightness_move_to_level": INTENT_SET_BRIGHTNESS},
        strict_event_map=True,
    )
    await manager.async_bind_switch(sw_cfg)

    try:
        # Must subscribe to parent JSON topic (stripped '/action')
        assert "zigbee2mqtt/0x6cd8fb00000acdb0" in subscriptions
        cb = subscriptions["zigbee2mqtt/0x6cd8fb00000acdb0"]

        # 1. Periodic battery/linkquality payload without 'action' is ignored
        cb(SimpleNamespace(payload='{"battery":100,"linkquality":148,"voltage":3100}'))
        await hass.async_block_till_done()
        await queue.wait_until_idle()
        assert len(capture_service_calls["light.turn_on"]) == 0

        # 2. Scroll wheel payload sets brightness=199 ONLY (preserves warm night color!)
        cb(
            SimpleNamespace(
                payload='{"action":"brightness_move_to_level","action_group":21658,"action_level":199,"action_transition_time":1}'
            )
        )
        await hass.async_block_till_done()
        await queue.wait_until_idle()
        assert capture_service_calls["light.turn_on"][-1] == {
            "entity_id": "light.kitchen_main",
            "brightness": 199,
        }
        assert room.is_override_active is True

        # 3. Scroll wheel action_level=0 clamps to 1 (never turns off bulb)
        cb(
            SimpleNamespace(
                payload='{"action":"brightness_move_to_level","action_level":0}'
            )
        )
        await hass.async_block_till_done()
        await queue.wait_until_idle()
        assert capture_service_calls["light.turn_on"][-1] == {
            "entity_id": "light.kitchen_main",
            "brightness": 1,
        }
        calls_at_floor = len(capture_service_calls["light.turn_on"])

        # 4. Repeated boundary level=1 at dial stop is deduplicated (0 extra Zigbee commands)
        cb(
            SimpleNamespace(
                payload='{"action":"brightness_move_to_level","action_level":1}'
            )
        )
        await hass.async_block_till_done()
        await queue.wait_until_idle()
        assert len(capture_service_calls["light.turn_on"]) == calls_at_floor

        # 5. Manual phase change (next_phase) clears manual_dim_brightness -> applies full phase brightness
        await room.async_next_phase()
        await queue.wait_until_idle()
        assert capture_service_calls["light.turn_on"][-1]["brightness"] != 1

        # 6. Turning dial when OFF (or right after turn_off) is a strict no-op (3A)
        calls_before_off = len(capture_service_calls["light.turn_on"])
        await room.async_turn_off_light("light.kitchen_main")
        hass.states.async_set(
            "light.kitchen_main", "off", {"supported_color_modes": ["color_temp"]}
        )
        cb(
            SimpleNamespace(
                payload='{"action":"brightness_move_to_level","action_level":255}'
            )
        )
        await hass.async_block_till_done()
        await queue.wait_until_idle()
        assert len(capture_service_calls["light.turn_on"]) == calls_before_off
    finally:
        room.async_stop_tracking()
        manager.async_unload()
        await queue.stop()
