"""Tests for the Interactive Scene Calibration Wizard (Options Flow & MQTT scene_store)."""

from __future__ import annotations

import json
from typing import Any

from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.zonelight.config_flow import CALIBRATION_ACTION_CONFIRM
from custom_components.zonelight.const import (
    CONF_CALIBRATED_SCENES,
    CONF_DRIVER_TYPE,
    CONF_DRY_RUN,
    CONF_ENTITY_ID,
    CONF_LIGHT_NAME,
    CONF_LIGHTS,
    CONF_QUEUE_DELAY_MS,
    CONF_ROOM_ID,
    CONF_ROOM_NAME,
    CONF_ROOMS,
    CONF_TIME_PROVIDER,
    CONF_Z2M_BASE_TOPIC,
    DOMAIN,
    DRIVER_SCENE,
    TIME_PROVIDER_ASTRONOMICAL,
)


async def test_calibration_wizard_publishes_z2m_scene_store_and_persists_ids(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """Calibration Wizard resolves Z2M friendly_name, publishes scene_store, and saves IDs."""
    hass.states.async_set(
        "sun.sun", "above_horizon", {"elevation": 30.0, "rising": True}
    )
    hass.states.async_set(
        "light.living_spot",
        "on",
        {"supported_color_modes": ["color_temp"]},
    )

    # Register a fake MQTT/Z2M device & entity in HA registries so friendly_name auto-resolves
    mqtt_entry = MockConfigEntry(domain="mqtt", title="MQTT", data={})
    mqtt_entry.add_to_hass(hass)

    dev_reg = dr.async_get(hass)
    device = dev_reg.async_get_or_create(
        config_entry_id=mqtt_entry.entry_id,
        identifiers={("mqtt", "zigbee2mqtt_0x00158d0001234567")},
        name="living_room_spot",
    )
    ent_reg = er.async_get(hass)
    z2m_ent = ent_reg.async_get_or_create(
        domain="light",
        platform="mqtt",
        unique_id="0x00158d0001234567_light",
        suggested_object_id="living_spot",
        device_id=device.id,
        config_entry=mqtt_entry,
    )
    z2m_entity_id = z2m_ent.entity_id
    hass.states.async_set(
        z2m_entity_id,
        "on",
        {"supported_color_modes": ["color_temp"]},
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="ZoneLight",
        data={
            CONF_TIME_PROVIDER: TIME_PROVIDER_ASTRONOMICAL,
            CONF_QUEUE_DELAY_MS: 0,
            CONF_Z2M_BASE_TOPIC: "zigbee2mqtt",
            CONF_DRY_RUN: False,
        },
        options={
            CONF_ROOMS: [{CONF_ROOM_ID: "living", CONF_ROOM_NAME: "Living Room"}],
            CONF_LIGHTS: [
                {
                    CONF_ROOM_ID: "living",
                    CONF_ENTITY_ID: z2m_entity_id,
                    CONF_LIGHT_NAME: "Living Spot",
                    CONF_DRIVER_TYPE: DRIVER_SCENE,
                    CONF_CALIBRATED_SCENES: {},
                }
            ],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Open Options Flow menu -> choose calibrate_select_light
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == FlowResultType.MENU

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "calibrate_select_light"}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "calibrate_select_light"

    # Select the Z2M light (multi-select expects a list)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_ENTITY_ID: [z2m_entity_id]}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "calibrate_phase"

    # Confirm every phase dynamically from PhaseRegistry
    phases = entry.runtime_data.phase_registry.ordered_phases()
    for _phase in phases:
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"action": CALIBRATION_ACTION_CONFIRM}
        )

    assert result["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    # Verify MQTT scene_store payloads were published for every registered phase
    mqtt_calls = capture_service_calls["mqtt.publish"]
    assert len(mqtt_calls) == len(phases)
    for call, phase in zip(mqtt_calls, phases, strict=True):
        assert call["topic"] == "zigbee2mqtt/living_room_spot/set"
        assert json.loads(call["payload"]) == {
            "scene_store": {"ID": phase.z2m_scene_id, "name": phase.phase_id}
        }

    # Verify calibrated_scenes were saved in the updated options
    saved_lights = result["data"][CONF_LIGHTS]
    assert saved_lights[0][CONF_CALIBRATED_SCENES] == {
        p.phase_id: p.z2m_scene_id for p in phases
    }

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_options_flow_allows_group_role_and_rejects_self_proxy(
    hass: HomeAssistant,
) -> None:
    """Options Flow allows HA/Z2M group entities with zone_group/fixture_group but blocks ZoneLight proxies."""
    from custom_components.zonelight.const import (
        CONF_LIGHT_ROLE,
        CONF_MEMBER_ENTITY_IDS,
        LIGHT_ROLE_ZONE_GROUP,
    )

    hass.states.async_set("sun.sun", "above_horizon", {"elevation": 30.0, "rising": True})
    hass.states.async_set(
        "light.living_group",
        "off",
        {"entity_id": ["light.lamp_1", "light.lamp_2"]},
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="ZoneLight",
        data={CONF_TIME_PROVIDER: TIME_PROVIDER_ASTRONOMICAL, CONF_QUEUE_DELAY_MS: 0},
        options={
            CONF_ROOMS: [{CONF_ROOM_ID: "living", CONF_ROOM_NAME: "Living Room"}],
            CONF_LIGHTS: [],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # 1. Adding a group entity with light_role='zone_group' goes to Step 2 for member_entity_ids
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "add_light"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_ROOM_ID: "living",
            CONF_ENTITY_ID: "light.living_group",
            CONF_LIGHT_ROLE: LIGHT_ROLE_ZONE_GROUP,
            CONF_DRIVER_TYPE: "parameter",
        },
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "add_light_details"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_MEMBER_ENTITY_IDS: ["light.lamp_1", "light.lamp_2"]},
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert result["data"][CONF_LIGHTS][0][CONF_LIGHT_ROLE] == LIGHT_ROLE_ZONE_GROUP
    assert result["data"][CONF_LIGHTS][0][CONF_MEMBER_ENTITY_IDS] == [
        "light.lamp_1",
        "light.lamp_2",
    ]

    # 2. Wrapping ZoneLight's own newly created proxy entity is still blocked
    ent_reg = er.async_get(hass)
    proxy_ent = next(
        e
        for e in ent_reg.entities.values()
        if e.config_entry_id == entry.entry_id and e.domain == "light"
    )
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "add_light"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_ROOM_ID: "living",
            CONF_ENTITY_ID: proxy_ent.entity_id,
            CONF_LIGHT_ROLE: "individual",
            CONF_DRIVER_TYPE: "parameter",
        },
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {CONF_ENTITY_ID: "proxy_not_allowed"}

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_calibration_wizard_parameter_driver_snapshots_live_bulb_state(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """Calibration Wizard calibrates ParameterDriver lights into custom_phase_params without MQTT."""
    from custom_components.zonelight.config_flow import CALIBRATION_ACTION_SKIP
    from custom_components.zonelight.const import (
        CONF_CUSTOM_PHASE_PARAMS,
        DRIVER_PARAMETER,
    )

    hass.states.async_set(
        "sun.sun", "above_horizon", {"elevation": 30.0, "rising": True}
    )
    hass.states.async_set(
        "light.wifi_strip",
        "on",
        {
            "supported_color_modes": ["color_temp", "hs"],
            "color_mode": "color_temp",
            "brightness": 111,
            "color_temp_kelvin": 2650,
        },
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="ZoneLight",
        data={
            CONF_TIME_PROVIDER: TIME_PROVIDER_ASTRONOMICAL,
            CONF_QUEUE_DELAY_MS: 0,
            CONF_DRY_RUN: False,
        },
        options={
            CONF_ROOMS: [{CONF_ROOM_ID: "office", CONF_ROOM_NAME: "Office"}],
            CONF_LIGHTS: [
                {
                    CONF_ROOM_ID: "office",
                    CONF_ENTITY_ID: "light.wifi_strip",
                    CONF_LIGHT_NAME: "WiFi Strip",
                    CONF_DRIVER_TYPE: DRIVER_PARAMETER,
                }
            ],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "calibrate_select_light"}
    )
    assert result["step_id"] == "calibrate_select_light"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_ENTITY_ID: ["light.wifi_strip"]}
    )
    assert result["step_id"] == "calibrate_phase"

    phases = entry.runtime_data.phase_registry.ordered_phases()
    for phase in phases:
        if phase.phase_id == "morning":
            # User adjusts bulb to custom Kelvin
            hass.states.async_set(
                "light.wifi_strip",
                "on",
                {
                    "supported_color_modes": ["color_temp", "hs"],
                    "color_mode": "color_temp",
                    "brightness": 140,
                    "color_temp_kelvin": 3100,
                },
            )
            action = CALIBRATION_ACTION_CONFIRM
        elif phase.phase_id == "night":
            # User adjusts bulb to custom warm red HS color
            hass.states.async_set(
                "light.wifi_strip",
                "on",
                {
                    "supported_color_modes": ["color_temp", "hs"],
                    "color_mode": "hs",
                    "brightness": 25,
                    "hs_color": (10.0, 95.0),
                },
            )
            action = CALIBRATION_ACTION_CONFIRM
        else:
            action = CALIBRATION_ACTION_SKIP

        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"action": action}
        )

    assert result["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    # No MQTT scene_store published for ParameterDriver
    assert capture_service_calls["mqtt.publish"] == []

    saved_light = result["data"][CONF_LIGHTS][0]
    custom_params = saved_light[CONF_CUSTOM_PHASE_PARAMS]
    assert custom_params == {
        "morning": {"brightness": 140, "color_temp_kelvin": 3100},
        "night": {"brightness": 25, "hs_color": [10.0, 95.0]},
    }
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_calibration_wizard_batch_calibrates_multiple_scene_and_param_lights(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """Batch calibration stores Z2M scenes + ParameterDriver profiles for multiple lights in 1 pass."""
    from custom_components.zonelight.config_flow import CALIBRATION_ACTION_SKIP
    from custom_components.zonelight.const import (
        CONF_CUSTOM_PHASE_PARAMS,
        CONF_Z2M_FRIENDLY_NAME,
        DRIVER_PARAMETER,
    )

    hass.states.async_set(
        "sun.sun", "above_horizon", {"elevation": 30.0, "rising": True}
    )
    hass.states.async_set(
        "light.z2m_group", "on", {"supported_color_modes": ["color_temp"]}
    )
    hass.states.async_set(
        "light.z2m_bulb_1", "on", {"supported_color_modes": ["color_temp"]}
    )
    hass.states.async_set(
        "light.param_strip",
        "on",
        {
            "supported_color_modes": ["color_temp", "hs"],
            "color_mode": "hs",
            "brightness": 80,
            "hs_color": (30.0, 100.0),
        },
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="ZoneLight",
        data={
            CONF_TIME_PROVIDER: TIME_PROVIDER_ASTRONOMICAL,
            CONF_QUEUE_DELAY_MS: 0,
            CONF_Z2M_BASE_TOPIC: "zigbee2mqtt",
            CONF_DRY_RUN: False,
        },
        options={
            CONF_ROOMS: [{CONF_ROOM_ID: "living", CONF_ROOM_NAME: "Living"}],
            CONF_LIGHTS: [
                {
                    CONF_ROOM_ID: "living",
                    CONF_ENTITY_ID: "light.z2m_group",
                    CONF_LIGHT_NAME: "Living Group",
                    CONF_DRIVER_TYPE: DRIVER_SCENE,
                    CONF_Z2M_FRIENDLY_NAME: "Living_All",
                    CONF_CALIBRATED_SCENES: {},
                },
                {
                    CONF_ROOM_ID: "living",
                    CONF_ENTITY_ID: "light.z2m_bulb_1",
                    CONF_LIGHT_NAME: "Living Bulb 1",
                    CONF_DRIVER_TYPE: DRIVER_SCENE,
                    CONF_Z2M_FRIENDLY_NAME: "Living_Bulb_1",
                    CONF_CALIBRATED_SCENES: {},
                },
                {
                    CONF_ROOM_ID: "living",
                    CONF_ENTITY_ID: "light.param_strip",
                    CONF_LIGHT_NAME: "Param Strip",
                    CONF_DRIVER_TYPE: DRIVER_PARAMETER,
                },
            ],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    res = await hass.config_entries.options.async_init(entry.entry_id)
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "calibrate_select_light"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"],
        {CONF_ENTITY_ID: ["light.z2m_group", "light.z2m_bulb_1", "light.param_strip"]},
    )
    assert res["step_id"] == "calibrate_phase"

    phases = entry.runtime_data.phase_registry.ordered_phases()
    for phase in phases:
        action = (
            CALIBRATION_ACTION_CONFIRM
            if phase.phase_id == "night"
            else CALIBRATION_ACTION_SKIP
        )
        res = await hass.config_entries.options.async_configure(
            res["flow_id"], {"action": action}
        )

    assert res["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    # 2 Z2M scene_store messages published for 'night' (ID 5): group + bulb_1
    mqtt_calls = capture_service_calls["mqtt.publish"]
    assert len(mqtt_calls) == 2
    topics = {c["topic"] for c in mqtt_calls}
    assert topics == {"zigbee2mqtt/Living_All/set", "zigbee2mqtt/Living_Bulb_1/set"}
    for call in mqtt_calls:
        assert json.loads(call["payload"]) == {
            "scene_store": {"ID": 5, "name": "night"}
        }

    by_eid = {lt[CONF_ENTITY_ID]: lt for lt in res["data"][CONF_LIGHTS]}
    assert by_eid["light.z2m_group"][CONF_CALIBRATED_SCENES] == {"night": 5}
    assert by_eid["light.z2m_bulb_1"][CONF_CALIBRATED_SCENES] == {"night": 5}
    assert by_eid["light.param_strip"][CONF_CUSTOM_PHASE_PARAMS] == {
        "night": {"brightness": 80, "hs_color": [30.0, 100.0]}
    }

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_calibration_wizard_single_phase_recalls_saved_scene_as_preview(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """Editing a single phase recalls the saved Z2M scene as preview and completes in 1 step."""
    from custom_components.zonelight.const import CONF_Z2M_FRIENDLY_NAME

    hass.states.async_set("sun.sun", "above_horizon", {"elevation": 20.0, "rising": True})
    hass.states.async_set(
        "light.bedroom_all", "off", {"supported_color_modes": ["color_temp", "xy"]}
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="ZoneLight",
        data={
            CONF_TIME_PROVIDER: TIME_PROVIDER_ASTRONOMICAL,
            CONF_QUEUE_DELAY_MS: 0,
            CONF_Z2M_BASE_TOPIC: "zigbee2mqtt",
            CONF_DRY_RUN: False,
        },
        options={
            CONF_ROOMS: [{CONF_ROOM_ID: "bedroom", CONF_ROOM_NAME: "BedRoom"}],
            CONF_LIGHTS: [
                {
                    CONF_ROOM_ID: "bedroom",
                    CONF_ENTITY_ID: "light.bedroom_all",
                    CONF_LIGHT_NAME: "Bedroom All",
                    CONF_DRIVER_TYPE: DRIVER_SCENE,
                    CONF_Z2M_FRIENDLY_NAME: "Lightbulb_Bedroom_All",
                    CONF_CALIBRATED_SCENES: {
                        "morning": 1,
                        "day": 2,
                        "dusk": 3,
                        "evening": 4,
                        "night": 5,
                    },
                }
            ],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    res = await hass.config_entries.options.async_init(entry.entry_id)
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "calibrate_select_light"}
    )
    # Pick ONLY 'evening' phase to tweak
    res = await hass.config_entries.options.async_configure(
        res["flow_id"],
        {CONF_ENTITY_ID: ["light.bedroom_all"], "phase_ids": ["evening"]},
    )
    assert res["step_id"] == "calibrate_phase"

    # Preview MUST have recalled saved Z2M scene ID 4 (NOT sent default ParameterDriver light.turn_on!)
    assert len(capture_service_calls["light.turn_on"]) == 0
    assert len(capture_service_calls["mqtt.publish"]) == 1
    assert capture_service_calls["mqtt.publish"][0]["topic"] == "zigbee2mqtt/Lightbulb_Bedroom_All/set"
    assert json.loads(capture_service_calls["mqtt.publish"][0]["payload"]) == {
        "scene_recall": 4
    }

    # Confirming the single selected phase finishes the wizard immediately and preserves all 5 scenes
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"action": CALIBRATION_ACTION_CONFIRM}
    )
    assert res["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    assert len(capture_service_calls["mqtt.publish"]) == 2
    assert json.loads(capture_service_calls["mqtt.publish"][1]["payload"]) == {
        "scene_store": {"ID": 4, "name": "evening"}
    }
    saved = res["data"][CONF_LIGHTS][0][CONF_CALIBRATED_SCENES]
    assert saved == {"morning": 1, "day": 2, "dusk": 3, "evening": 4, "night": 5}

    assert await hass.config_entries.async_unload(entry.entry_id)
