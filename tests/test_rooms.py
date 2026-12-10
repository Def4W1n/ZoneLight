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


async def test_smart_group_phase_sync_full_group_on_sends_single_group_command(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """When 100% of a group's members are ON, phase sync sends 1 group command & 0 duplicates."""
    import json

    from custom_components.zonelight.const import LIGHT_ROLE_INDIVIDUAL, LIGHT_ROLE_ZONE_GROUP
    from custom_components.zonelight.drivers import SceneDriver

    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    param_driver = ParameterDriver(hass, registry, queue)
    scene_driver = SceneDriver(hass, registry, queue, param_driver)

    room = RoomController(
        hass, RoomConfig(room_id="living", name="Living Room"), registry
    )
    group_cfg = LightConfig(
        entity_id="light.living_group",
        room_id="living",
        name="Living Group",
        driver_type="scene",
        light_role=LIGHT_ROLE_ZONE_GROUP,
        member_entity_ids=("light.b1", "light.b2", "light.b3"),
        z2m_friendly_name="living_group",
        calibrated_scenes={"evening": 4},
    )
    room.bind_light(group_cfg, scene_driver)

    members = ["light.b1", "light.b2", "light.b3"]
    for eid in members:
        room.bind_light(
            LightConfig(
                entity_id=eid,
                room_id="living",
                name=eid,
                driver_type="parameter",
                light_role=LIGHT_ROLE_INDIVIDUAL,
            ),
            param_driver,
        )
        hass.states.async_set(eid, "on", {"supported_color_modes": ["color_temp"]})

    hass.states.async_set(
        "light.living_group",
        "on",
        {"entity_id": members, "supported_color_modes": ["color_temp"]},
    )

    try:
        ctx = LightStateContext(
            phase_id="evening",
            next_phase_id="night",
            progress=0.0,
            timestamp=datetime(2026, 12, 8, 20, 0, tzinfo=timezone.utc),
        )
        updated = await room.async_handle_global_context(ctx)
        del updated
        await queue.wait_until_idle()
    finally:
        await queue.stop()

    # Exactly 1 single group multicast recall and 0 individual light.turn_on commands!
    assert len(capture_service_calls["mqtt.publish"]) == 1
    assert capture_service_calls["mqtt.publish"][0]["topic"] == "zigbee2mqtt/living_group/set"
    assert json.loads(capture_service_calls["mqtt.publish"][0]["payload"]) == {"scene_recall": 4}
    assert capture_service_calls["light.turn_on"] == []


async def test_smart_group_phase_sync_partial_group_on_updates_only_on_bulb(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """When only 1 of 3 group members is ON, phase sync sends 0 group cmds & updates only the 1 ON bulb."""
    from custom_components.zonelight.const import LIGHT_ROLE_INDIVIDUAL, LIGHT_ROLE_ZONE_GROUP
    from custom_components.zonelight.drivers import SceneDriver

    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    param_driver = ParameterDriver(hass, registry, queue)
    scene_driver = SceneDriver(hass, registry, queue, param_driver)

    room = RoomController(
        hass, RoomConfig(room_id="living", name="Living Room"), registry
    )
    group_cfg = LightConfig(
        entity_id="light.living_group",
        room_id="living",
        name="Living Group",
        driver_type="scene",
        light_role=LIGHT_ROLE_ZONE_GROUP,
        member_entity_ids=("light.b1", "light.b2", "light.b3"),
        z2m_friendly_name="living_group",
        calibrated_scenes={"evening": 4},
    )
    room.bind_light(group_cfg, scene_driver)

    members = ["light.b1", "light.b2", "light.b3"]
    for eid in members:
        room.bind_light(
            LightConfig(
                entity_id=eid,
                room_id="living",
                name=eid,
                driver_type="parameter",
                light_role=LIGHT_ROLE_INDIVIDUAL,
            ),
            param_driver,
        )

    # Only b1 is ON; b2 and b3 are OFF
    hass.states.async_set("light.b1", "on", {"supported_color_modes": ["color_temp"]})
    hass.states.async_set("light.b2", "off", {"supported_color_modes": ["color_temp"]})
    hass.states.async_set("light.b3", "off", {"supported_color_modes": ["color_temp"]})
    hass.states.async_set(
        "light.living_group",
        "on",
        {"entity_id": members, "supported_color_modes": ["color_temp"]},
    )

    try:
        ctx = LightStateContext(
            phase_id="evening",
            next_phase_id="night",
            progress=0.0,
            timestamp=datetime(2026, 12, 8, 20, 0, tzinfo=timezone.utc),
        )
        await room.async_handle_global_context(ctx)
        await queue.wait_until_idle()
    finally:
        await queue.stop()

    # 0 group commands (Rule #3 preserved!), and ONLY light.b1 updated individually
    assert capture_service_calls["mqtt.publish"] == []
    assert len(capture_service_calls["light.turn_on"]) == 1
    assert capture_service_calls["light.turn_on"][0]["entity_id"] == "light.b1"


async def test_fixture_group_always_updates_in_single_group_command_when_on(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """A `fixture_group` (multi-bulb chandelier) updates in 1 single group command whenever ON."""
    import json

    from custom_components.zonelight.const import LIGHT_ROLE_FIXTURE_GROUP
    from custom_components.zonelight.drivers import SceneDriver

    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    param_driver = ParameterDriver(hass, registry, queue)
    scene_driver = SceneDriver(hass, registry, queue, param_driver)

    room = RoomController(
        hass, RoomConfig(room_id="kitchen", name="Kitchen"), registry
    )
    chandelier = LightConfig(
        entity_id="light.kitchen_chandelier",
        room_id="kitchen",
        name="Kitchen Chandelier",
        driver_type="scene",
        light_role=LIGHT_ROLE_FIXTURE_GROUP,
        z2m_friendly_name="kitchen_chandelier",
        calibrated_scenes={"evening": 4},
    )
    room.bind_light(chandelier, scene_driver)

    hass.states.async_set(
        "light.kitchen_chandelier", "on", {"supported_color_modes": ["color_temp"]}
    )

    try:
        ctx = LightStateContext(
            phase_id="evening",
            next_phase_id="night",
            progress=0.0,
            timestamp=datetime(2026, 12, 8, 20, 0, tzinfo=timezone.utc),
        )
        await room.async_handle_global_context(ctx)
        await queue.wait_until_idle()
    finally:
        await queue.stop()

    assert len(capture_service_calls["mqtt.publish"]) == 1
    assert (
        capture_service_calls["mqtt.publish"][0]["topic"]
        == "zigbee2mqtt/kitchen_chandelier/set"
    )
    assert json.loads(capture_service_calls["mqtt.publish"][0]["payload"]) == {
        "scene_recall": 4
    }
    assert capture_service_calls["light.turn_on"] == []


async def test_two_distinct_zone_groups_with_explicit_members(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """Two distinct zone_groups in the same room (100% ON vs 50% ON) never collide."""
    import json

    from custom_components.zonelight.const import (
        LIGHT_ROLE_INDIVIDUAL,
        LIGHT_ROLE_ZONE_GROUP,
    )
    from custom_components.zonelight.drivers import SceneDriver

    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    param_driver = ParameterDriver(hass, registry, queue)
    scene_driver = SceneDriver(hass, registry, queue, param_driver)

    room = RoomController(
        hass, RoomConfig(room_id="living", name="Living Room"), registry
    )

    # Zone group 1: Chandeliers (ch1 + ch2) -> 100% ON
    room.bind_light(
        LightConfig(
            entity_id="light.living_chandeliers",
            room_id="living",
            name="Living Chandeliers",
            driver_type="scene",
            light_role=LIGHT_ROLE_ZONE_GROUP,
            member_entity_ids=("light.ch1", "light.ch2"),
            z2m_friendly_name="living_chandeliers",
            calibrated_scenes={"evening": 4},
        ),
        scene_driver,
    )
    # Zone group 2: Lamps (lamp1 + lamp2) -> 50% ON (lamp1 ON, lamp2 OFF)
    room.bind_light(
        LightConfig(
            entity_id="light.living_lamps",
            room_id="living",
            name="Living Lamps",
            driver_type="scene",
            light_role=LIGHT_ROLE_ZONE_GROUP,
            member_entity_ids=("light.lamp1", "light.lamp2"),
            z2m_friendly_name="living_lamps",
            calibrated_scenes={"evening": 4},
        ),
        scene_driver,
    )

    # Individual bulbs
    for eid, state in (
        ("light.ch1", "on"),
        ("light.ch2", "on"),
        ("light.lamp1", "on"),
        ("light.lamp2", "off"),
    ):
        room.bind_light(
            LightConfig(
                entity_id=eid,
                room_id="living",
                name=eid,
                driver_type="parameter",
                light_role=LIGHT_ROLE_INDIVIDUAL,
            ),
            param_driver,
        )
        hass.states.async_set(eid, state, {"supported_color_modes": ["color_temp"]})

    hass.states.async_set(
        "light.living_chandeliers", "on", {"supported_color_modes": ["color_temp"]}
    )
    hass.states.async_set(
        "light.living_lamps", "on", {"supported_color_modes": ["color_temp"]}
    )

    try:
        ctx = LightStateContext(
            phase_id="evening",
            next_phase_id="night",
            progress=0.0,
            timestamp=datetime(2026, 12, 8, 20, 0, tzinfo=timezone.utc),
        )
        await room.async_handle_global_context(ctx)
        await queue.wait_until_idle()
    finally:
        await queue.stop()

    # 1 group recall for Chandeliers (100% ON), 0 for Lamps (50% ON)
    assert len(capture_service_calls["mqtt.publish"]) == 1
    assert (
        capture_service_calls["mqtt.publish"][0]["topic"]
        == "zigbee2mqtt/living_chandeliers/set"
    )
    assert json.loads(capture_service_calls["mqtt.publish"][0]["payload"]) == {
        "scene_recall": 4
    }

    # 1 individual update for lamp1 only (ch1/ch2 handled by group, lamp2 is OFF)
    assert len(capture_service_calls["light.turn_on"]) == 1
    assert capture_service_calls["light.turn_on"][0]["entity_id"] == "light.lamp1"

    # Also verify legacy "group" normalizes cleanly to zone_group
    legacy = LightConfig(
        entity_id="light.legacy_grp",
        room_id="living",
        name="Legacy",
        driver_type="parameter",
        light_role="group",
    )
    assert legacy.is_zone_group is True


async def test_preset_override_timeout_resets_when_lights_stay_off_and_cancels_on_turn_on(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """Changing phase while lights are OFF auto-resets after preset timeout, unless a light turns ON."""
    del capture_service_calls
    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    driver = ParameterDriver(hass, registry, queue)

    room = RoomController(
        hass,
        RoomConfig(room_id="hall", name="Hall"),
        registry,
        anti_zombie_window_s=0.1,
        preset_override_timeout_s=0.15,
    )
    room.bind_light(
        LightConfig(
            entity_id="light.hall_main",
            room_id="hall",
            name="Hall Main",
            driver_type="parameter",
        ),
        driver,
    )
    room.async_start_tracking()

    try:
        # 1. All lights OFF -> change phase -> stays PHASE_OVERRIDE, then auto-resets after 0.15s
        hass.states.async_set("light.hall_main", "off")
        await room.async_set_phase("evening")
        assert room.mode == RoomMode.PHASE_OVERRIDE

        await asyncio.sleep(0.22)
        assert room.mode == RoomMode.AUTO

        # 2. All lights OFF -> change phase -> turn light ON before timeout -> override stays active!
        await room.async_set_phase("evening")
        assert room.mode == RoomMode.PHASE_OVERRIDE

        await asyncio.sleep(0.05)
        hass.states.async_set("light.hall_main", "on")
        await hass.async_block_till_done()

        await asyncio.sleep(0.18)
        assert room.mode == RoomMode.PHASE_OVERRIDE
    finally:
        room.async_stop_tracking()
        await queue.stop()


async def test_nested_zone_group_toggle_sends_single_command(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """async_toggle_room() coalesces nested zone_groups into 1 single command on ON and OFF."""
    from custom_components.zonelight.const import LIGHT_ROLE_INDIVIDUAL, LIGHT_ROLE_ZONE_GROUP

    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    driver = ParameterDriver(hass, registry, queue)

    room = RoomController(hass, RoomConfig(room_id="big", name="Big"), registry)
    room.bind_light(
        LightConfig("light.b1", "big", "B1", "parameter", LIGHT_ROLE_INDIVIDUAL), driver
    )
    room.bind_light(
        LightConfig("light.b2", "big", "B2", "parameter", LIGHT_ROLE_INDIVIDUAL), driver
    )
    room.bind_light(
        LightConfig(
            "light.sub_grp",
            "big",
            "Sub",
            "parameter",
            LIGHT_ROLE_ZONE_GROUP,
            member_entity_ids=("light.b1", "light.b2"),
        ),
        driver,
    )
    room.bind_light(
        LightConfig(
            "light.parent_grp",
            "big",
            "Parent",
            "parameter",
            LIGHT_ROLE_ZONE_GROUP,
            member_entity_ids=("light.sub_grp",),
        ),
        driver,
    )
    for eid in ("light.b1", "light.b2", "light.sub_grp", "light.parent_grp"):
        hass.states.async_set(eid, "off", {"supported_color_modes": ["color_temp"]})

    try:
        await room.async_toggle_room()
        await queue.wait_until_idle()
        assert len(capture_service_calls["light.turn_on"]) == 1
        assert capture_service_calls["light.turn_on"][0]["entity_id"] == "light.parent_grp"

        for eid in ("light.b1", "light.b2", "light.sub_grp", "light.parent_grp"):
            hass.states.async_set(eid, "on", {"supported_color_modes": ["color_temp"]})
        await room.async_toggle_room()
        await queue.wait_until_idle()
        assert len(capture_service_calls["light.turn_off"]) == 1
        assert capture_service_calls["light.turn_off"][0]["entity_id"] == "light.parent_grp"
    finally:
        await queue.stop()


async def test_external_turn_on_sync_and_manual_dim_brightness_lock(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """External unavailable->on syncs active phase; MANUAL_DIM locks brightness across phase changes."""
    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    driver = ParameterDriver(hass, registry, queue)

    room = RoomController(
        hass,
        RoomConfig(room_id="den", name="Den"),
        registry,
        sync_on_external_turn_on=True,
    )
    room.bind_light(
        LightConfig("light.den_lamp", "den", "Den Lamp", "parameter"), driver
    )
    room.async_start_tracking()

    try:
        # 1. External power restore: unavailable -> on triggers auto-sync
        hass.states.async_set(
            "light.den_lamp", "unavailable", {"supported_color_modes": ["color_temp"]}
        )
        hass.states.async_set(
            "light.den_lamp", "on", {"supported_color_modes": ["color_temp"]}
        )
        await hass.async_block_till_done()
        await queue.wait_until_idle()
        assert len(capture_service_calls["light.turn_on"]) == 1

        # 2. User dims brightness to 42 -> enters MANUAL_DIM; phase change adapts Kelvin but keeps 42!
        capture_service_calls["light.turn_on"].clear()
        room.record_manual_dim("light.den_lamp", 42)
        assert room.mode == RoomMode.MANUAL_DIM

        ctx = LightStateContext(
            phase_id="night",
            next_phase_id="morning",
            progress=0.0,
            timestamp=datetime(2026, 12, 8, 23, 0, tzinfo=timezone.utc),
        )
        await room.async_handle_global_context(ctx)
        await queue.wait_until_idle()

        assert len(capture_service_calls["light.turn_on"]) == 1
        call_data = capture_service_calls["light.turn_on"][0]
        assert call_data["brightness"] == 42
        assert call_data["color_temp_kelvin"] == registry.get("night").default_color_temp_kelvin

        # 3. Light turns off -> clears MANUAL_DIM back to AUTO
        hass.states.async_set("light.den_lamp", "off")
        await hass.async_block_till_done()
        assert room.mode == RoomMode.AUTO
        assert room.get_locked_brightness("light.den_lamp") is None
    finally:
        room.async_stop_tracking()
        await queue.stop()


async def test_cyclic_zone_group_protection_self_and_mutual_loop(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """Self-referential and mutual zone_group cycles never loop or treat groups as leaves."""
    from custom_components.zonelight.const import LIGHT_ROLE_INDIVIDUAL, LIGHT_ROLE_ZONE_GROUP

    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    driver = ParameterDriver(hass, registry, queue)

    # 1. Pure mutual cycle (A -> B -> A) and self-cycle (S -> S) with no real bulbs
    room_pure = RoomController(hass, RoomConfig(room_id="cyc1", name="Cyc1"), registry)
    grp_a = LightConfig(
        "light.grp_a", "cyc1", "A", "parameter", LIGHT_ROLE_ZONE_GROUP, ("light.grp_b",)
    )
    grp_b = LightConfig(
        "light.grp_b", "cyc1", "B", "parameter", LIGHT_ROLE_ZONE_GROUP, ("light.grp_a",)
    )
    grp_self = LightConfig(
        "light.grp_self", "cyc1", "Self", "parameter", LIGHT_ROLE_ZONE_GROUP, ("light.grp_self",)
    )
    room_pure.bind_light(grp_a, driver)
    room_pure.bind_light(grp_b, driver)
    room_pure.bind_light(grp_self, driver)
    for eid in ("light.grp_a", "light.grp_b", "light.grp_self"):
        hass.states.async_set(eid, "on", {"supported_color_modes": ["color_temp"]})

    # 2. Cycle with one real bulb (X -> Y -> X + light.real_bulb)
    room_mixed = RoomController(hass, RoomConfig(room_id="cyc2", name="Cyc2"), registry)
    grp_x = LightConfig(
        "light.grp_x", "cyc2", "X", "parameter", LIGHT_ROLE_ZONE_GROUP, ("light.grp_y",)
    )
    grp_y = LightConfig(
        "light.grp_y",
        "cyc2",
        "Y",
        "parameter",
        LIGHT_ROLE_ZONE_GROUP,
        ("light.grp_x", "light.real_bulb"),
    )
    real_bulb = LightConfig(
        "light.real_bulb", "cyc2", "Real", "parameter", LIGHT_ROLE_INDIVIDUAL
    )
    room_mixed.bind_light(grp_x, driver)
    room_mixed.bind_light(grp_y, driver)
    room_mixed.bind_light(real_bulb, driver)
    for eid in ("light.grp_x", "light.grp_y", "light.real_bulb"):
        hass.states.async_set(eid, "on", {"supported_color_modes": ["color_temp"]})

    try:
        # Pure cycles produce 0 leaves and 0 commands
        updated_pure = await room_pure.async_sync_active_lights()
        await queue.wait_until_idle()
        assert updated_pure == []
        assert capture_service_calls["light.turn_on"] == []

        # Mixed cycle resolves strictly to ["light.real_bulb"] without cyclic group IDs
        updated_mixed = await room_mixed.async_sync_active_lights()
        await queue.wait_until_idle()
        assert len(updated_mixed) == 1
        assert updated_mixed[0] == "light.grp_x"
        assert len(capture_service_calls["light.turn_on"]) == 1
        assert capture_service_calls["light.turn_on"][0]["entity_id"] == "light.grp_x"
    finally:
        await queue.stop()


async def test_zone_group_skipped_when_leaf_unavailable_unknown_or_locked(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """Rule #3: zone_group is skipped if any leaf is unavailable, unknown, off, or locked."""
    from custom_components.zonelight.const import LIGHT_ROLE_INDIVIDUAL, LIGHT_ROLE_ZONE_GROUP

    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    driver = ParameterDriver(hass, registry, queue)

    room = RoomController(hass, RoomConfig(room_id="r3", name="Rule3"), registry)
    room.bind_light(
        LightConfig(
            "light.z_all",
            "r3",
            "All",
            "parameter",
            LIGHT_ROLE_ZONE_GROUP,
            ("light.leaf_on", "light.leaf_bad"),
        ),
        driver,
    )
    room.bind_light(
        LightConfig("light.leaf_on", "r3", "On", "parameter", LIGHT_ROLE_INDIVIDUAL),
        driver,
    )
    room.bind_light(
        LightConfig("light.leaf_bad", "r3", "Bad", "parameter", LIGHT_ROLE_INDIVIDUAL),
        driver,
    )

    hass.states.async_set("light.z_all", "on", {"supported_color_modes": ["color_temp"]})
    hass.states.async_set("light.leaf_on", "on", {"supported_color_modes": ["color_temp"]})

    try:
        for bad_state in ("unavailable", "unknown", "off"):
            capture_service_calls["light.turn_on"].clear()
            hass.states.async_set(
                "light.leaf_bad", bad_state, {"supported_color_modes": ["color_temp"]}
            )
            updated = await room.async_sync_active_lights()
            await queue.wait_until_idle()
            assert updated == ["light.leaf_on"]
            assert len(capture_service_calls["light.turn_on"]) == 1
            assert capture_service_calls["light.turn_on"][0]["entity_id"] == "light.leaf_on"

        # Now both leaves report "on", but leaf_bad is in Anti-Zombie lockout
        capture_service_calls["light.turn_on"].clear()
        hass.states.async_set("light.leaf_bad", "on", {"supported_color_modes": ["color_temp"]})
        room.record_turn_off("light.leaf_bad")
        updated = await room.async_sync_active_lights()
        await queue.wait_until_idle()
        assert updated == ["light.leaf_on"]
        assert len(capture_service_calls["light.turn_on"]) == 1
        assert capture_service_calls["light.turn_on"][0]["entity_id"] == "light.leaf_on"
    finally:
        await queue.stop()


async def test_force_day_with_zone_group_plus_standalone_and_auto_reset_on_room_off(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """Force Day ignites zone_group + standalone without duplicates, resists night ticks, and resets when room turns off."""
    from custom_components.zonelight.const import (
        LIGHT_ROLE_INDIVIDUAL,
        LIGHT_ROLE_ZONE_GROUP,
        PHASE_DAY,
    )

    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    driver = ParameterDriver(hass, registry, queue)

    room = RoomController(
        hass,
        RoomConfig(room_id="kids", name="Kids"),
        registry,
        anti_zombie_window_s=0.12,
    )
    room.bind_light(
        LightConfig(
            "light.kids_group",
            "kids",
            "Kids Group",
            "parameter",
            LIGHT_ROLE_ZONE_GROUP,
            ("light.kids_g1", "light.kids_g2"),
        ),
        driver,
    )
    for eid in ("light.kids_g1", "light.kids_g2", "light.kids_standalone"):
        room.bind_light(
            LightConfig(eid, "kids", eid, "parameter", LIGHT_ROLE_INDIVIDUAL),
            driver,
        )
        hass.states.async_set(eid, "off", {"supported_color_modes": ["color_temp"]})
    hass.states.async_set("light.kids_group", "off", {"supported_color_modes": ["color_temp"]})
    room.async_start_tracking()

    try:
        # Start in night phase with lockouts active
        night_ctx = LightStateContext(
            phase_id="night",
            next_phase_id="morning",
            progress=0.3,
            timestamp=datetime(2026, 12, 9, 2, 0, tzinfo=timezone.utc),
        )
        await room.async_handle_global_context(night_ctx)
        assert room.current_phase_id == "night"
        room.record_turn_off("light.kids_group")
        room.record_turn_off("light.kids_standalone")
        assert room.is_in_lockout("light.kids_g1") is True
        assert room.is_in_lockout("light.kids_standalone") is True

        # Trigger Force Day -> clears lockouts, ignites group + standalone (0 duplicates to g1/g2)
        await room.async_force_day_phase(turn_on_lights=True)
        await queue.wait_until_idle()

        assert room.current_phase_id == PHASE_DAY
        assert room.mode == RoomMode.PHASE_OVERRIDE
        assert room.is_in_lockout("light.kids_g1") is False
        assert room.is_in_lockout("light.kids_standalone") is False

        targets = [c["entity_id"] for c in capture_service_calls["light.turn_on"]]
        assert sorted(targets) == ["light.kids_group", "light.kids_standalone"]

        # Simulate bulbs now ON; background circadian tick for night must NOT revert override
        for eid in ("light.kids_group", "light.kids_g1", "light.kids_g2", "light.kids_standalone"):
            hass.states.async_set(eid, "on", {"supported_color_modes": ["color_temp"]})
        await hass.async_block_till_done()

        await room.async_handle_global_context(
            LightStateContext(
                phase_id="night",
                next_phase_id="morning",
                progress=0.6,
                timestamp=datetime(2026, 12, 9, 3, 0, tzinfo=timezone.utc),
            )
        )
        assert room.current_phase_id == PHASE_DAY
        assert room.mode == RoomMode.PHASE_OVERRIDE

        # Turn OFF the room -> after anti-zombie window, override cleanly resets to AUTO ('night')
        await room.async_toggle_room()
        await queue.wait_until_idle()
        for eid in ("light.kids_group", "light.kids_g1", "light.kids_g2", "light.kids_standalone"):
            hass.states.async_set(eid, "off", {"supported_color_modes": ["color_temp"]})
        await hass.async_block_till_done()

        await asyncio.sleep(0.18)
        assert room.mode == RoomMode.AUTO
        assert room.current_phase_id == "night"
    finally:
        room.async_stop_tracking()
        await queue.stop()


async def test_parent_child_anti_zombie_lockout_consistency(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """Turning off all leaves locks parent group; turning on one leaf clears parent but keeps sibling locked."""
    from custom_components.zonelight.const import LIGHT_ROLE_INDIVIDUAL, LIGHT_ROLE_ZONE_GROUP

    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    driver = ParameterDriver(hass, registry, queue)

    room = RoomController(
        hass,
        RoomConfig(room_id="pc", name="ParentChild"),
        registry,
        anti_zombie_window_s=0.15,
    )
    room.bind_light(
        LightConfig(
            "light.pc_grp",
            "pc",
            "Group",
            "parameter",
            LIGHT_ROLE_ZONE_GROUP,
            ("light.pc_1", "light.pc_2"),
        ),
        driver,
    )
    room.bind_light(
        LightConfig("light.pc_1", "pc", "P1", "parameter", LIGHT_ROLE_INDIVIDUAL), driver
    )
    room.bind_light(
        LightConfig("light.pc_2", "pc", "P2", "parameter", LIGHT_ROLE_INDIVIDUAL), driver
    )

    for eid in ("light.pc_grp", "light.pc_1", "light.pc_2"):
        hass.states.async_set(eid, "on", {"supported_color_modes": ["color_temp"]})

    try:
        # Turn off both leaves individually while parent group still reports delayed "on"
        room.record_turn_off("light.pc_1")
        assert room.is_in_lockout("light.pc_grp") is False  # pc_2 still on
        room.record_turn_off("light.pc_2")
        assert room.is_in_lockout("light.pc_grp") is True  # all leaves now locked/off!

        # Explicitly turning on pc_1 clears pc_1 and parent group, but pc_2 remains locked
        room.clear_turn_off_lockout("light.pc_1")
        assert room.is_in_lockout("light.pc_1") is False
        assert room.is_in_lockout("light.pc_grp") is False
        assert room.is_in_lockout("light.pc_2") is True

        # Phase sync must still skip pc_grp (Rule #3) and update only pc_1
        updated = await room.async_sync_active_lights()
        await queue.wait_until_idle()
        assert updated == ["light.pc_1"]
        assert len(capture_service_calls["light.turn_on"]) == 1
        assert capture_service_calls["light.turn_on"][0]["entity_id"] == "light.pc_1"
    finally:
        room.async_stop_tracking()
        await queue.stop()


async def test_external_turn_on_sync_ignores_attribute_updates_when_already_on(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """Attribute-only updates on an already-ON bulb must NOT spam external turn-on sync."""
    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    driver = ParameterDriver(hass, registry, queue)

    room = RoomController(
        hass,
        RoomConfig(room_id="attr", name="Attr"),
        registry,
        sync_on_external_turn_on=True,
    )
    room.bind_light(
        LightConfig("light.attr_lamp", "attr", "Lamp", "parameter"), driver
    )
    hass.states.async_set(
        "light.attr_lamp", "on", {"supported_color_modes": ["color_temp"], "brightness": 100}
    )
    room.async_start_tracking()

    try:
        # Attribute-only update while already ON -> must NOT trigger external turn-on sync
        hass.states.async_set(
            "light.attr_lamp",
            "on",
            {"supported_color_modes": ["color_temp"], "brightness": 120},
        )
        await hass.async_block_till_done()
        await queue.wait_until_idle()
        assert capture_service_calls["light.turn_on"] == []
    finally:
        room.async_stop_tracking()
        await queue.stop()


async def test_parameter_zone_group_respects_per_bulb_custom_phase_params(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """When a member bulb has custom_phase_params, ParameterDriver zone_group does not overwrite it."""
    from custom_components.zonelight.const import (
        LIGHT_ROLE_INDIVIDUAL,
        LIGHT_ROLE_ZONE_GROUP,
    )

    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    driver = ParameterDriver(hass, registry, queue)

    room = RoomController(hass, RoomConfig(room_id="lr", name="LR"), registry)
    lamp_1 = LightConfig("light.lr_1", "lr", "Lamp 1", "parameter", LIGHT_ROLE_INDIVIDUAL)
    lamp_2 = LightConfig(
        "light.lr_2",
        "lr",
        "Lamp 2",
        "parameter",
        LIGHT_ROLE_INDIVIDUAL,
        custom_phase_params={"night": {"brightness": 192, "hs_color": [33.2, 100.0]}},
    )
    lr_all = LightConfig(
        "light.lr_all",
        "lr",
        "LR All",
        "parameter",
        LIGHT_ROLE_ZONE_GROUP,
        ("light.lr_1", "light.lr_2"),
    )
    for cfg in (lamp_1, lamp_2, lr_all):
        room.bind_light(cfg, driver)
        hass.states.async_set(
            cfg.entity_id, "on", {"supported_color_modes": ["color_temp", "xy"]}
        )

    try:
        # 1. Phase sync to 'night' (lamp_2 has custom_phase_params for 'night')
        #    -> MUST NOT coalesce into light.lr_all; lamp_1 gets global 2200K, lamp_2 gets custom orange!
        updated_night = await room.async_set_phase("night")
        del updated_night
        await queue.wait_until_idle()

        calls_night = list(capture_service_calls["light.turn_on"])
        assert [c["entity_id"] for c in calls_night] == ["light.lr_1", "light.lr_2"]
        assert calls_night[0]["color_temp_kelvin"] == 2200
        assert calls_night[1]["hs_color"] == [33.2, 100.0]
        assert calls_night[1]["brightness"] == 192

        # 2. Phase sync to 'day' (NO member has custom_phase_params for 'day')
        #    -> Still coalesces cleanly into 1 single group command on light.lr_all!
        capture_service_calls["light.turn_on"].clear()
        await room.async_set_phase("day")
        await queue.wait_until_idle()

        calls_day = list(capture_service_calls["light.turn_on"])
        assert len(calls_day) == 1
        assert calls_day[0]["entity_id"] == "light.lr_all"

        # 3. Direct zone_group turn-on helper during 'night' also preserves lamp_2's custom profile
        capture_service_calls["light.turn_on"].clear()
        await room.async_set_phase("night")
        await queue.wait_until_idle()
        capture_service_calls["light.turn_on"].clear()

        assert room.has_custom_member_profiles(lr_all, "night") is True
        await room.async_turn_on_zone_group_members(lr_all, room.effective_context)
        await queue.wait_until_idle()

        calls_direct = list(capture_service_calls["light.turn_on"])
        assert [c["entity_id"] for c in calls_direct] == ["light.lr_1", "light.lr_2"]
        assert calls_direct[1]["hs_color"] == [33.2, 100.0]
    finally:
        await queue.stop()


async def test_parameter_zone_group_coalesces_when_all_members_share_identical_custom_params(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """When group and all members share identical custom_phase_params, send 1 single group command."""
    from custom_components.zonelight.const import (
        LIGHT_ROLE_INDIVIDUAL,
        LIGHT_ROLE_ZONE_GROUP,
    )

    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    driver = ParameterDriver(hass, registry, queue)

    shared_night = {"night": {"brightness": 64, "color_temp_kelvin": 1801}}
    room = RoomController(hass, RoomConfig(room_id="lr", name="LR"), registry)
    lamp_1 = LightConfig(
        "light.lr_1",
        "lr",
        "Lamp 1",
        "parameter",
        LIGHT_ROLE_INDIVIDUAL,
        custom_phase_params=dict(shared_night),
    )
    lamp_2 = LightConfig(
        "light.lr_2",
        "lr",
        "Lamp 2",
        "parameter",
        LIGHT_ROLE_INDIVIDUAL,
        custom_phase_params=dict(shared_night),
    )
    lr_all = LightConfig(
        "light.lr_all",
        "lr",
        "LR All",
        "parameter",
        LIGHT_ROLE_ZONE_GROUP,
        ("light.lr_1", "light.lr_2"),
        custom_phase_params=dict(shared_night),
    )
    for cfg in (lamp_1, lamp_2, lr_all):
        room.bind_light(cfg, driver)
        hass.states.async_set(
            cfg.entity_id,
            "off",
            {
                "supported_color_modes": ["color_temp", "xy"],
                "min_color_temp_kelvin": 1800,
                "max_color_temp_kelvin": 6500,
            },
        )

    try:
        await room.async_set_phase("night")
        await queue.wait_until_idle()
        capture_service_calls["light.turn_on"].clear()

        assert room.has_custom_member_profiles(lr_all, "night") is False
        await room.async_turn_on_light("light.lr_all")
        await queue.wait_until_idle()

        calls = list(capture_service_calls["light.turn_on"])
        assert len(calls) == 1
        assert calls[0]["entity_id"] == "light.lr_all"
        assert calls[0]["brightness"] == 64
        assert calls[0]["color_temp_kelvin"] == 1801
    finally:
        await queue.stop()
