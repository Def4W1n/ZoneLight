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

    # Select the Z2M light
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_ENTITY_ID: z2m_entity_id}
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


async def test_options_flow_rejects_light_groups(hass: HomeAssistant) -> None:
    """Rule 3 guardrail: Options Flow add_light rejects HA Light Group entities."""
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

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "add_light"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_ROOM_ID: "living",
            CONF_ENTITY_ID: "light.living_group",
            CONF_DRIVER_TYPE: "parameter",
        },
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {CONF_ENTITY_ID: "group_not_allowed"}

    assert await hass.config_entries.async_unload(entry.entry_id)
