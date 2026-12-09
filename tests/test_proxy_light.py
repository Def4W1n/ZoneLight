"""Integration tests for Proxy Light entities (HomeKit brightness:0, Labels, Room entities)."""

from __future__ import annotations

from typing import Any

from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, label_registry as lr

from custom_components.zonelight.const import (
    CONF_ANTI_ZOMBIE_WINDOW_S,
    CONF_DRIVER_TYPE,
    CONF_DRY_RUN,
    CONF_ENTITY_ID,
    CONF_HOMEKIT_LABEL,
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


async def test_proxy_light_homekit_brightness_zero_and_label(
    hass: HomeAssistant,
) -> None:
    """Proxy Light applies HomeKit label and translates brightness:0 into turn_off."""
    service_events: list[dict[str, Any]] = []
    hass.bus.async_listen(
        EVENT_CALL_SERVICE, lambda ev: service_events.append(dict(ev.data))
    )

    hass.states.async_set(
        "sun.sun", "below_horizon", {"elevation": -10.0, "rising": False}
    )
    hass.states.async_set(
        "light.desk_bulb",
        "off",
        {"supported_color_modes": ["color_temp"]},
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="ZoneLight",
        data={
            CONF_TIME_PROVIDER: TIME_PROVIDER_ASTRONOMICAL,
            CONF_QUEUE_DELAY_MS: 0,
            CONF_ANTI_ZOMBIE_WINDOW_S: 2.0,
            CONF_HOMEKIT_LABEL: "homekit_proxy",
            CONF_DRY_RUN: False,
        },
        options={
            CONF_ROOMS: [{CONF_ROOM_ID: "office", CONF_ROOM_NAME: "Office"}],
            CONF_LIGHTS: [
                {
                    CONF_ROOM_ID: "office",
                    CONF_ENTITY_ID: "light.desk_bulb",
                    CONF_LIGHT_NAME: "Desk",
                    CONF_DRIVER_TYPE: DRIVER_PARAMETER,
                }
            ],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Locate created proxy light entity in Entity Registry
    ent_reg = er.async_get(hass)
    proxy_entries = [
        e for e in ent_reg.entities.values() if e.config_entry_id == entry.entry_id and e.domain == "light"
    ]
    assert len(proxy_entries) == 1
    proxy_ent = proxy_entries[0]

    # Verify HomeKit label was created and attached
    label_reg = lr.async_get(hass)
    hk_label = label_reg.async_get_label_by_name("homekit_proxy")
    assert hk_label is not None
    assert hk_label.label_id in proxy_ent.labels

    # Call turn_on with brightness=0 (Apple HomeKit quirk) -> must translate to light.turn_off!
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": proxy_ent.entity_id, "brightness": 0},
        blocking=True,
    )
    await entry.runtime_data.command_queue.wait_until_idle()
    await hass.async_block_till_done()

    desk_turn_off = [
        ev
        for ev in service_events
        if ev.get("domain") == "light"
        and ev.get("service") == "turn_off"
        and ev.get("service_data", {}).get("entity_id") == "light.desk_bulb"
    ]
    desk_turn_on = [
        ev
        for ev in service_events
        if ev.get("domain") == "light"
        and ev.get("service") == "turn_on"
        and ev.get("service_data", {}).get("entity_id") == "light.desk_bulb"
    ]
    assert len(desk_turn_off) == 1
    assert len(desk_turn_on) == 0

    # Verify Room select entity exposes all phases dynamically from PhaseRegistry
    select_entries = [
        e for e in ent_reg.entities.values() if e.config_entry_id == entry.entry_id and e.domain == "select"
    ]
    assert len(select_entries) == 1
    sel_state = hass.states.get(select_entries[0].entity_id)
    assert sel_state is not None
    assert sel_state.attributes["options"] == entry.runtime_data.phase_registry.phase_ids

    # Rapid off -> on clears Anti-Zombie lockout immediately
    room = entry.runtime_data.rooms["office"]
    assert room.is_in_lockout("light.desk_bulb") is True
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": proxy_ent.entity_id},
        blocking=True,
    )
    await entry.runtime_data.command_queue.wait_until_idle()
    await hass.async_block_till_done()
    assert room.is_in_lockout("light.desk_bulb") is False
    desk_turn_on = [
        ev
        for ev in service_events
        if ev.get("domain") == "light"
        and ev.get("service") == "turn_on"
        and ev.get("service_data", {}).get("entity_id") == "light.desk_bulb"
    ]
    assert len(desk_turn_on) == 1

    # Services: next_phase, prev_phase, reset_override
    before_phase = room.current_phase_id
    await hass.services.async_call(
        DOMAIN, "next_phase", {"room_id": "office"}, blocking=True
    )
    assert room.is_override_active is True
    assert room.current_phase_id == entry.runtime_data.phase_registry.next_phase(before_phase).phase_id

    await hass.services.async_call(
        DOMAIN, "reset_override", {"room_id": "office"}, blocking=True
    )
    assert room.is_override_active is False

    assert await hass.config_entries.async_unload(entry.entry_id)


def test_resolve_proxy_color_modes_filters_invalid_combinations(
    hass: HomeAssistant,
) -> None:
    """filter_supported_color_modes strips redundant BRIGHTNESS/ONOFF alongside COLOR_TEMP."""
    from homeassistant.components.light import ColorMode
    from custom_components.zonelight.lights import resolve_proxy_color_modes

    hass.states.async_set(
        "light.quirky_bulb",
        "on",
        {"supported_color_modes": ["onoff", "brightness", "color_temp"]},
    )
    modes = resolve_proxy_color_modes(hass, "light.quirky_bulb")
    assert modes == {ColorMode.COLOR_TEMP}


async def test_group_proxy_manual_turn_on_ignites_group_in_one_command(
    hass: HomeAssistant,
) -> None:
    """Manual turn_on on a `group` Proxy Light dispatches 1 single group command and clears member lockouts."""
    import json

    from custom_components.zonelight.const import (
        CONF_CALIBRATED_SCENES,
        CONF_LIGHT_ROLE,
        CONF_MEMBER_ENTITY_IDS,
        CONF_Z2M_FRIENDLY_NAME,
        DRIVER_SCENE,
        LIGHT_ROLE_INDIVIDUAL,
        LIGHT_ROLE_ZONE_GROUP,
    )

    service_events: list[dict[str, Any]] = []
    hass.bus.async_listen(
        EVENT_CALL_SERVICE, lambda ev: service_events.append(dict(ev.data))
    )
    hass.services.async_register("mqtt", "publish", lambda call: None)

    hass.states.async_set(
        "sun.sun", "below_horizon", {"elevation": -20.0, "rising": False}
    )
    hass.states.async_set(
        "light.bed_left", "off", {"supported_color_modes": ["color_temp"]}
    )
    hass.states.async_set(
        "light.bedroom_all",
        "off",
        {
            "entity_id": ["light.bed_left"],
            "supported_color_modes": ["color_temp"],
        },
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="ZoneLight",
        data={
            CONF_TIME_PROVIDER: TIME_PROVIDER_ASTRONOMICAL,
            CONF_QUEUE_DELAY_MS: 0,
            CONF_ANTI_ZOMBIE_WINDOW_S: 4.0,
            CONF_HOMEKIT_LABEL: "homekit_proxy",
            CONF_DRY_RUN: False,
        },
        options={
            CONF_ROOMS: [{CONF_ROOM_ID: "bedroom", CONF_ROOM_NAME: "Bedroom"}],
            CONF_LIGHTS: [
                {
                    CONF_ROOM_ID: "bedroom",
                    CONF_ENTITY_ID: "light.bed_left",
                    CONF_LIGHT_NAME: "Bed Left",
                    CONF_LIGHT_ROLE: LIGHT_ROLE_INDIVIDUAL,
                    CONF_DRIVER_TYPE: DRIVER_PARAMETER,
                },
                {
                    CONF_ROOM_ID: "bedroom",
                    CONF_ENTITY_ID: "light.bedroom_all",
                    CONF_LIGHT_NAME: "Bedroom All",
                    CONF_LIGHT_ROLE: LIGHT_ROLE_ZONE_GROUP,
                    CONF_MEMBER_ENTITY_IDS: ["light.bed_left"],
                    CONF_DRIVER_TYPE: DRIVER_SCENE,
                    CONF_Z2M_FRIENDLY_NAME: "bedroom_all",
                    CONF_CALIBRATED_SCENES: {"night": 5},
                },
            ],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    ent_reg = er.async_get(hass)
    group_proxy = next(
        e
        for e in ent_reg.entities.values()
        if e.config_entry_id == entry.entry_id
        and e.unique_id.endswith("_light_bedroom_all")
    )

    room = entry.runtime_data.rooms["bedroom"]
    # Turn off group first -> sets anti-zombie lockout on both group and member
    await hass.services.async_call(
        "light", "turn_off", {"entity_id": group_proxy.entity_id}, blocking=True
    )
    await entry.runtime_data.command_queue.wait_until_idle()
    assert room.is_in_lockout("light.bedroom_all") is True
    assert room.is_in_lockout("light.bed_left") is True

    # Manual turn_on on group proxy -> 1 single MQTT scene_recall + clears member lockouts
    await hass.services.async_call(
        "light", "turn_on", {"entity_id": group_proxy.entity_id}, blocking=True
    )
    await entry.runtime_data.command_queue.wait_until_idle()
    await hass.async_block_till_done()

    assert room.is_in_lockout("light.bedroom_all") is False
    assert room.is_in_lockout("light.bed_left") is False

    mqtt_publishes = [
        ev["service_data"]
        for ev in service_events
        if ev.get("domain") == "mqtt" and ev.get("service") == "publish"
    ]
    assert len(mqtt_publishes) == 1
    assert mqtt_publishes[0]["topic"] == "zigbee2mqtt/bedroom_all/set"
    assert json.loads(mqtt_publishes[0]["payload"]) == {"scene_recall": 5}

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_force_day_button_overrides_night_and_ignites_group_multicast(
    hass: HomeAssistant,
) -> None:
    """Pressing ZoneLightForceDayButton at night forces 'day', blocks revert, and ignites group."""
    from datetime import datetime, timezone
    import json

    from custom_components.zonelight.const import (
        CONF_CALIBRATED_SCENES,
        CONF_LIGHT_ROLE,
        CONF_MEMBER_ENTITY_IDS,
        CONF_Z2M_FRIENDLY_NAME,
        DRIVER_SCENE,
        LIGHT_ROLE_INDIVIDUAL,
        LIGHT_ROLE_ZONE_GROUP,
        PHASE_DAY,
    )
    from custom_components.zonelight.models import LightStateContext

    service_events: list[dict[str, Any]] = []
    hass.bus.async_listen(
        EVENT_CALL_SERVICE, lambda ev: service_events.append(dict(ev.data))
    )
    hass.services.async_register("mqtt", "publish", lambda call: None)

    hass.states.async_set(
        "sun.sun", "below_horizon", {"elevation": -20.0, "rising": False}
    )
    hass.states.async_set(
        "light.nursery_lamp", "off", {"supported_color_modes": ["color_temp"]}
    )
    hass.states.async_set(
        "light.nursery_all",
        "off",
        {
            "entity_id": ["light.nursery_lamp"],
            "supported_color_modes": ["color_temp"],
        },
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="ZoneLight",
        data={
            CONF_TIME_PROVIDER: TIME_PROVIDER_ASTRONOMICAL,
            CONF_QUEUE_DELAY_MS: 0,
            CONF_ANTI_ZOMBIE_WINDOW_S: 4.0,
            CONF_HOMEKIT_LABEL: "homekit_proxy",
            CONF_DRY_RUN: False,
        },
        options={
            CONF_ROOMS: [{CONF_ROOM_ID: "nursery", CONF_ROOM_NAME: "Nursery"}],
            CONF_LIGHTS: [
                {
                    CONF_ROOM_ID: "nursery",
                    CONF_ENTITY_ID: "light.nursery_lamp",
                    CONF_LIGHT_NAME: "Nursery Lamp",
                    CONF_LIGHT_ROLE: LIGHT_ROLE_INDIVIDUAL,
                    CONF_DRIVER_TYPE: DRIVER_PARAMETER,
                },
                {
                    CONF_ROOM_ID: "nursery",
                    CONF_ENTITY_ID: "light.nursery_all",
                    CONF_LIGHT_NAME: "Nursery All",
                    CONF_LIGHT_ROLE: LIGHT_ROLE_ZONE_GROUP,
                    CONF_MEMBER_ENTITY_IDS: ["light.nursery_lamp"],
                    CONF_DRIVER_TYPE: DRIVER_SCENE,
                    CONF_Z2M_FRIENDLY_NAME: "nursery_all",
                    CONF_CALIBRATED_SCENES: {"day": 2, "night": 5},
                },
            ],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    room = entry.runtime_data.rooms["nursery"]
    assert room.current_phase_id == "night"
    room.record_turn_off("light.nursery_lamp")
    assert room.is_in_lockout("light.nursery_lamp") is True

    ent_reg = er.async_get(hass)
    force_day_btn = next(
        e
        for e in ent_reg.entities.values()
        if e.config_entry_id == entry.entry_id
        and e.unique_id.endswith("_force_day_phase")
    )

    # Press Force Day Phase button at night
    await hass.services.async_call(
        "button", "press", {"entity_id": force_day_btn.entity_id}, blocking=True
    )
    await entry.runtime_data.command_queue.wait_until_idle()
    await hass.async_block_till_done()

    assert room.current_phase_id == PHASE_DAY
    assert room.is_override_active is True
    assert room.is_in_lockout("light.nursery_lamp") is False

    # Background scheduler tick for 'night' MUST NOT revert the room back to 'night'
    await room.async_handle_global_context(
        LightStateContext(
            phase_id="night",
            next_phase_id="morning",
            progress=0.5,
            timestamp=datetime(2026, 12, 9, 2, 0, tzinfo=timezone.utc),
        )
    )
    assert room.current_phase_id == PHASE_DAY
    assert room.is_override_active is True

    # Verify 1 single group multicast recall for 'day' (ID 2) and 0 individual light.turn_on calls
    mqtt_publishes = [
        ev["service_data"]
        for ev in service_events
        if ev.get("domain") == "mqtt" and ev.get("service") == "publish"
    ]
    assert len(mqtt_publishes) == 1
    assert mqtt_publishes[0]["topic"] == "zigbee2mqtt/nursery_all/set"
    assert json.loads(mqtt_publishes[0]["payload"]) == {"scene_recall": 2}
    indiv_turn_on = [
        ev
        for ev in service_events
        if ev.get("domain") == "light"
        and ev.get("service") == "turn_on"
        and ev.get("service_data", {}).get("entity_id") == "light.nursery_lamp"
    ]
    assert indiv_turn_on == []

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_integration_reload_and_unload_cleans_up_listeners_and_tasks(
    hass: HomeAssistant,
) -> None:
    """Reloading and unloading ZoneLight leaves zero dangling listeners, tasks, or services."""
    from custom_components.zonelight.const import (
        SERVICE_NEXT_PHASE,
        SERVICE_PREV_PHASE,
        SERVICE_RESET_OVERRIDE,
    )

    hass.states.async_set(
        "sun.sun", "above_horizon", {"elevation": 30.0, "rising": True}
    )
    hass.states.async_set(
        "light.reload_bulb", "off", {"supported_color_modes": ["color_temp"]}
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="ZoneLight",
        data={
            CONF_TIME_PROVIDER: TIME_PROVIDER_ASTRONOMICAL,
            CONF_QUEUE_DELAY_MS: 0,
            CONF_ANTI_ZOMBIE_WINDOW_S: 1.0,
            CONF_HOMEKIT_LABEL: "homekit_proxy",
            CONF_DRY_RUN: True,
        },
        options={
            CONF_ROOMS: [{CONF_ROOM_ID: "hall", CONF_ROOM_NAME: "Hall"}],
            CONF_LIGHTS: [
                {
                    CONF_ROOM_ID: "hall",
                    CONF_ENTITY_ID: "light.reload_bulb",
                    CONF_LIGHT_NAME: "Hall Bulb",
                    CONF_DRIVER_TYPE: DRIVER_PARAMETER,
                }
            ],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Reload cleanly
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    runtime = entry.runtime_data
    room = runtime.rooms["hall"]
    assert hass.services.has_service(DOMAIN, SERVICE_NEXT_PHASE)

    # Unload cleanly and verify zero dangling listeners, tasks, or services
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert runtime.coordinator._unsub_sun is None
    assert runtime.command_queue._worker_task is None
    assert room._unsub_state_tracker is None
    assert room._auto_reset_task is None
    assert runtime.input_manager._unsubs == []
    for svc in (SERVICE_NEXT_PHASE, SERVICE_PREV_PHASE, SERVICE_RESET_OVERRIDE):
        assert not hass.services.has_service(DOMAIN, svc)


async def test_proxy_light_brightness_none_and_plain_turn_on_clears_manual_dim(
    hass: HomeAssistant,
) -> None:
    """Proxy Light safely ignores brightness=None and clears MANUAL_DIM on plain turn_on."""
    hass.states.async_set(
        "sun.sun", "above_horizon", {"elevation": 30.0, "rising": True}
    )
    hass.states.async_set(
        "light.dim_bulb", "on", {"supported_color_modes": ["color_temp"]}
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="ZoneLight",
        data={
            CONF_TIME_PROVIDER: TIME_PROVIDER_ASTRONOMICAL,
            CONF_QUEUE_DELAY_MS: 0,
            CONF_DRY_RUN: True,
        },
        options={
            CONF_ROOMS: [{CONF_ROOM_ID: "study", CONF_ROOM_NAME: "Study"}],
            CONF_LIGHTS: [
                {
                    CONF_ROOM_ID: "study",
                    CONF_ENTITY_ID: "light.dim_bulb",
                    CONF_LIGHT_NAME: "Study Bulb",
                    CONF_DRIVER_TYPE: DRIVER_PARAMETER,
                }
            ],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    ent_reg = er.async_get(hass)
    proxy_ent = next(
        e
        for e in ent_reg.entities.values()
        if e.config_entry_id == entry.entry_id and e.domain == "light"
    )
    room = entry.runtime_data.rooms["study"]

    # Explicit brightness locks MANUAL_DIM
    await hass.services.async_call(
        "light", "turn_on", {"entity_id": proxy_ent.entity_id, "brightness": 120}, blocking=True
    )
    await entry.runtime_data.command_queue.wait_until_idle()
    assert room.get_locked_brightness("light.dim_bulb") == 120

    # Plain turn_on without brightness clears MANUAL_DIM lock
    await hass.services.async_call(
        "light", "turn_on", {"entity_id": proxy_ent.entity_id}, blocking=True
    )
    await entry.runtime_data.command_queue.wait_until_idle()
    assert room.get_locked_brightness("light.dim_bulb") is None

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_manual_color_and_brightness_edits_do_not_clobber_each_other_and_enable_override(
    hass: HomeAssistant,
) -> None:
    """Manual color/brightness edits on an ON Proxy send only changed attrs and enable Manual Override."""
    from datetime import datetime, timezone

    from custom_components.zonelight.models import LightStateContext

    service_events: list[dict[str, Any]] = []
    hass.bus.async_listen(
        EVENT_CALL_SERVICE, lambda ev: service_events.append(dict(ev.data))
    )

    hass.states.async_set(
        "sun.sun", "below_horizon", {"elevation": -20.0, "rising": False}
    )
    hass.states.async_set(
        "light.living_rgb",
        "on",
        {
            "supported_color_modes": ["color_temp", "xy"],
            "color_mode": "color_temp",
            "brightness": 100,
            "color_temp_kelvin": 2200,
        },
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="ZoneLight",
        data={CONF_TIME_PROVIDER: TIME_PROVIDER_ASTRONOMICAL, CONF_QUEUE_DELAY_MS: 0},
        options={
            CONF_ROOMS: [{CONF_ROOM_ID: "living", CONF_ROOM_NAME: "Living"}],
            CONF_LIGHTS: [
                {
                    CONF_ROOM_ID: "living",
                    CONF_ENTITY_ID: "light.living_rgb",
                    CONF_LIGHT_NAME: "Living RGB",
                    CONF_DRIVER_TYPE: DRIVER_PARAMETER,
                }
            ],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    ent_reg = er.async_get(hass)
    proxy_ent = next(
        e
        for e in ent_reg.entities.values()
        if e.config_entry_id == entry.entry_id and e.domain == "light"
    )
    room = entry.runtime_data.rooms["living"]
    assert room.is_override_active is False

    def _phys_turn_on_calls() -> list[dict[str, Any]]:
        return [
            dict(ev["service_data"])
            for ev in service_events
            if ev.get("domain") == "light"
            and ev.get("service") == "turn_on"
            and ev.get("service_data", {}).get("entity_id") == "light.living_rgb"
        ]

    # 1. User picks purple xy_color on already-ON bulb -> ONLY xy_color sent (no brightness=38!)
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": proxy_ent.entity_id, "xy_color": (0.313, 0.21)},
        blocking=True,
    )
    await entry.runtime_data.command_queue.wait_until_idle()
    await hass.async_block_till_done()
    assert room.is_override_active is True
    calls = _phys_turn_on_calls()
    assert len(calls) == 1
    assert calls[0] == {"entity_id": "light.living_rgb", "xy_color": (0.313, 0.21)}

    # 2. User drags brightness to 200 -> ONLY brightness sent (no color_temp_kelvin=2200!)
    service_events.clear()
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": proxy_ent.entity_id, "brightness": 200},
        blocking=True,
    )
    await entry.runtime_data.command_queue.wait_until_idle()
    await hass.async_block_till_done()
    assert room.is_override_active is True
    calls = _phys_turn_on_calls()
    assert len(calls) == 1
    assert calls[0] == {"entity_id": "light.living_rgb", "brightness": 200}

    # 3. Background phase transition MUST NOT overwrite user's manual light state
    service_events.clear()
    await room.async_handle_global_context(
        LightStateContext(
            phase_id="morning",
            next_phase_id="day",
            progress=0.0,
            timestamp=datetime(2026, 12, 10, 7, 30, tzinfo=timezone.utc),
        )
    )
    await entry.runtime_data.command_queue.wait_until_idle()
    await hass.async_block_till_done()
    assert _phys_turn_on_calls() == []

    # 4. Turning OFF Manual Override immediately restores circadian 'morning' phase
    await room.async_reset_override()
    await entry.runtime_data.command_queue.wait_until_idle()
    await hass.async_block_till_done()
    assert room.is_override_active is False
    calls = _phys_turn_on_calls()
    assert len(calls) == 1
    assert calls[0]["color_temp_kelvin"] == 4000

    assert await hass.config_entries.async_unload(entry.entry_id)
