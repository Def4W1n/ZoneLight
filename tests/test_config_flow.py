"""Tests for ZoneLight ConfigFlow & OptionsFlow (sections, 2-step flows, manage/delete)."""

from __future__ import annotations

from unittest.mock import patch

from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.zonelight.config_flow import SECTION_ADVANCED
from custom_components.zonelight.const import (
    CONF_ANTI_ZOMBIE_WINDOW_S,
    CONF_DRIVER_TYPE,
    CONF_DRY_RUN,
    CONF_ENTITY_ID,
    CONF_FALLBACK_TO_PARAMS,
    CONF_HOMEKIT_LABEL,
    CONF_LIGHT_NAME,
    CONF_LIGHTS,
    CONF_QUEUE_DELAY_MS,
    CONF_ROOM_ID,
    CONF_ROOM_NAME,
    CONF_ROOMS,
    CONF_SWITCH_ENTITY_ID,
    CONF_SWITCH_ID,
    CONF_SWITCH_MQTT_TOPIC,
    CONF_SWITCH_SOURCE_TYPE,
    CONF_SWITCHES,
    CONF_TARGET_LIGHT_ENTITY_ID,
    CONF_TIME_PROVIDER,
    CONF_Z2M_BASE_TOPIC,
    CONF_Z2M_FRIENDLY_NAME,
    DOMAIN,
    DRIVER_PARAMETER,
    DRIVER_SCENE,
    INPUT_SOURCE_EVENT,
    INPUT_SOURCE_MQTT,
    TIME_PROVIDER_ASTRONOMICAL,
    TIME_PROVIDER_HYBRID,
)


async def test_config_flow_flattens_advanced_settings_section(
    hass: HomeAssistant,
) -> None:
    """ConfigFlow flattens nested `advanced_settings` section into top-level keys."""
    hass.config.components.add("sun")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "user"

    with patch.object(hass.config_entries, "async_setup", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_TIME_PROVIDER: TIME_PROVIDER_HYBRID,
                CONF_HOMEKIT_LABEL: "hk_custom",
                SECTION_ADVANCED: {
                    CONF_QUEUE_DELAY_MS: 450,
                    CONF_ANTI_ZOMBIE_WINDOW_S: 5.5,
                    CONF_Z2M_BASE_TOPIC: "z2m_custom",
                    CONF_DRY_RUN: True,
                },
            },
        )
        await hass.async_block_till_done()
    assert result["type"] == FlowResultType.CREATE_ENTRY
    data = result["data"]
    assert SECTION_ADVANCED not in data
    assert data[CONF_TIME_PROVIDER] == TIME_PROVIDER_HYBRID
    assert data[CONF_HOMEKIT_LABEL] == "hk_custom"
    assert data[CONF_QUEUE_DELAY_MS] == 450
    assert data[CONF_ANTI_ZOMBIE_WINDOW_S] == 5.5
    assert data[CONF_Z2M_BASE_TOPIC] == "z2m_custom"
    assert data[CONF_DRY_RUN] is True


async def test_global_settings_flattens_advanced_settings_section(
    hass: HomeAssistant,
) -> None:
    """OptionsFlow global_settings flattens `advanced_settings` into top-level options."""
    hass.states.async_set("sun.sun", "above_horizon", {"elevation": 20.0, "rising": True})
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="ZoneLight",
        data={CONF_TIME_PROVIDER: TIME_PROVIDER_ASTRONOMICAL, CONF_QUEUE_DELAY_MS: 350},
        options={CONF_ROOMS: [], CONF_LIGHTS: [], CONF_SWITCHES: []},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "global_settings"}
    )
    assert result["step_id"] == "global_settings"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_TIME_PROVIDER: TIME_PROVIDER_ASTRONOMICAL,
            CONF_HOMEKIT_LABEL: "homekit_proxy",
            SECTION_ADVANCED: {
                CONF_QUEUE_DELAY_MS: 500,
                CONF_ANTI_ZOMBIE_WINDOW_S: 6.0,
                CONF_Z2M_BASE_TOPIC: "zigbee2mqtt",
                CONF_DRY_RUN: True,
            },
        },
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert SECTION_ADVANCED not in result["data"]
    assert result["data"][CONF_QUEUE_DELAY_MS] == 500
    assert result["data"][CONF_DRY_RUN] is True

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_two_step_add_light_scene_prefills_z2m_friendly_name(
    hass: HomeAssistant,
) -> None:
    """Selecting SceneDriver in Step 1 advances to Step 2 with pre-filled Z2M friendly_name."""
    hass.states.async_set("sun.sun", "above_horizon", {"elevation": 20.0, "rising": True})

    mqtt_entry = MockConfigEntry(domain="mqtt", title="MQTT", data={})
    mqtt_entry.add_to_hass(hass)
    dev_reg = dr.async_get(hass)
    device = dev_reg.async_get_or_create(
        config_entry_id=mqtt_entry.entry_id,
        identifiers={("mqtt", "zigbee2mqtt_0x00158d0009999999")},
        name="kitchen_pendant",
    )
    ent_reg = er.async_get(hass)
    z2m_ent = ent_reg.async_get_or_create(
        domain="light",
        platform="mqtt",
        unique_id="0x00158d0009999999_light",
        suggested_object_id="pendant",
        device_id=device.id,
        config_entry=mqtt_entry,
    )
    hass.states.async_set(
        z2m_ent.entity_id, "off", {"supported_color_modes": ["color_temp"]}
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="ZoneLight",
        data={CONF_TIME_PROVIDER: TIME_PROVIDER_ASTRONOMICAL, CONF_QUEUE_DELAY_MS: 0},
        options={
            CONF_ROOMS: [{CONF_ROOM_ID: "kitchen", CONF_ROOM_NAME: "Kitchen"}],
            CONF_LIGHTS: [],
            CONF_SWITCHES: [],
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
            CONF_ROOM_ID: "kitchen",
            CONF_ENTITY_ID: z2m_ent.entity_id,
            CONF_LIGHT_NAME: "Pendant",
            CONF_DRIVER_TYPE: DRIVER_SCENE,
        },
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "add_light_details"

    # Verify Z2M friendly_name default was auto-detected and pre-filled
    schema_defaults = {
        k.schema: k.default()
        for k in result["data_schema"].schema
        if hasattr(k, "default") and callable(k.default)
    }
    assert schema_defaults[CONF_Z2M_FRIENDLY_NAME] == "kitchen_pendant"

    # Confirm Step 2
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_Z2M_FRIENDLY_NAME: "kitchen_pendant",
            CONF_FALLBACK_TO_PARAMS: False,
        },
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    saved_light = result["data"][CONF_LIGHTS][0]
    assert saved_light[CONF_Z2M_FRIENDLY_NAME] == "kitchen_pendant"
    assert saved_light[CONF_FALLBACK_TO_PARAMS] is False
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_two_step_add_switch_event_and_mqtt(hass: HomeAssistant) -> None:
    """Add Switch Step 2 shows only relevant entity/topic fields for chosen source_type."""
    hass.states.async_set("sun.sun", "above_horizon", {"elevation": 20.0, "rising": True})
    hass.states.async_set("event.wall_btn", "unknown", {"event_type": "single"})

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="ZoneLight",
        data={CONF_TIME_PROVIDER: TIME_PROVIDER_ASTRONOMICAL, CONF_QUEUE_DELAY_MS: 0},
        options={
            CONF_ROOMS: [{CONF_ROOM_ID: "hall", CONF_ROOM_NAME: "Hall"}],
            CONF_LIGHTS: [
                {
                    CONF_ROOM_ID: "hall",
                    CONF_ENTITY_ID: "light.hall_lamp",
                    CONF_LIGHT_NAME: "Hall Lamp",
                    CONF_DRIVER_TYPE: DRIVER_PARAMETER,
                }
            ],
            CONF_SWITCHES: [],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Path 1: Event source
    res = await hass.config_entries.options.async_init(entry.entry_id)
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "add_switch"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"],
        {CONF_ROOM_ID: "hall", CONF_SWITCH_SOURCE_TYPE: INPUT_SOURCE_EVENT},
    )
    assert res["step_id"] == "add_switch_details"
    res = await hass.config_entries.options.async_configure(
        res["flow_id"],
        {
            CONF_SWITCH_ENTITY_ID: "event.wall_btn",
            CONF_TARGET_LIGHT_ENTITY_ID: "light.hall_lamp",
        },
    )
    assert res["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert res["data"][CONF_SWITCHES][0][CONF_SWITCH_ENTITY_ID] == "event.wall_btn"
    assert res["data"][CONF_SWITCHES][0][CONF_TARGET_LIGHT_ENTITY_ID] == "light.hall_lamp"

    # Path 2: MQTT source
    res = await hass.config_entries.options.async_init(entry.entry_id)
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "add_switch"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"],
        {CONF_ROOM_ID: "hall", CONF_SWITCH_SOURCE_TYPE: INPUT_SOURCE_MQTT},
    )
    assert res["step_id"] == "add_switch_details"
    res = await hass.config_entries.options.async_configure(
        res["flow_id"],
        {
            CONF_SWITCH_MQTT_TOPIC: "zigbee2mqtt/hall_switch/action",
            CONF_TARGET_LIGHT_ENTITY_ID: "",
        },
    )
    assert res["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert len(res["data"][CONF_SWITCHES]) == 2
    assert (
        res["data"][CONF_SWITCHES][1][CONF_SWITCH_MQTT_TOPIC]
        == "zigbee2mqtt/hall_switch/action"
    )

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_delete_light_removes_orphaned_entity_from_registry(
    hass: HomeAssistant,
) -> None:
    """Deleting a Proxy Light removes its orphaned entity from HA's Entity Registry."""
    hass.states.async_set("sun.sun", "above_horizon", {"elevation": 20.0, "rising": True})
    hass.states.async_set("light.desk_1", "off", {"supported_color_modes": ["color_temp"]})

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="ZoneLight",
        data={CONF_TIME_PROVIDER: TIME_PROVIDER_ASTRONOMICAL, CONF_QUEUE_DELAY_MS: 0},
        options={
            CONF_ROOMS: [{CONF_ROOM_ID: "office", CONF_ROOM_NAME: "Office"}],
            CONF_LIGHTS: [
                {
                    CONF_ROOM_ID: "office",
                    CONF_ENTITY_ID: "light.desk_1",
                    CONF_LIGHT_NAME: "Desk 1",
                    CONF_DRIVER_TYPE: DRIVER_PARAMETER,
                }
            ],
            CONF_SWITCHES: [],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    ent_reg = er.async_get(hass)
    proxy_before = [
        e
        for e in ent_reg.entities.values()
        if e.config_entry_id == entry.entry_id and e.domain == "light"
    ]
    assert len(proxy_before) == 1

    res = await hass.config_entries.options.async_init(entry.entry_id)
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "manage_items"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "delete_light"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_ENTITY_ID: "light.desk_1"}
    )
    assert res["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    assert res["data"][CONF_LIGHTS] == []
    proxy_after = [
        e
        for e in ent_reg.entities.values()
        if e.config_entry_id == entry.entry_id and e.domain == "light"
    ]
    assert proxy_after == []
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_delete_room_removes_orphaned_device_and_all_entities(
    hass: HomeAssistant,
) -> None:
    """Deleting a Room removes its device and all orphaned room & proxy entities."""
    hass.states.async_set("sun.sun", "above_horizon", {"elevation": 20.0, "rising": True})
    hass.states.async_set("light.bed_1", "off", {"supported_color_modes": ["color_temp"]})

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="ZoneLight",
        data={CONF_TIME_PROVIDER: TIME_PROVIDER_ASTRONOMICAL, CONF_QUEUE_DELAY_MS: 0},
        options={
            CONF_ROOMS: [{CONF_ROOM_ID: "bedroom", CONF_ROOM_NAME: "Bedroom"}],
            CONF_LIGHTS: [
                {
                    CONF_ROOM_ID: "bedroom",
                    CONF_ENTITY_ID: "light.bed_1",
                    CONF_LIGHT_NAME: "Bed 1",
                    CONF_DRIVER_TYPE: DRIVER_PARAMETER,
                }
            ],
            CONF_SWITCHES: [
                {
                    CONF_SWITCH_ID: "bed_sw",
                    CONF_ROOM_ID: "bedroom",
                    CONF_SWITCH_SOURCE_TYPE: INPUT_SOURCE_EVENT,
                    CONF_SWITCH_ENTITY_ID: "event.bed_switch",
                }
            ],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    room_ident = (DOMAIN, f"{entry.entry_id}_room_bedroom")
    assert any(e.config_entry_id == entry.entry_id for e in ent_reg.entities.values())
    assert any(
        room_ident in d.identifiers
        for d in dr.async_entries_for_config_entry(dev_reg, entry.entry_id)
    )

    res = await hass.config_entries.options.async_init(entry.entry_id)
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "manage_items"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "delete_room"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_ROOM_ID: "bedroom"}
    )
    assert res["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    assert res["data"][CONF_ROOMS] == []
    assert res["data"][CONF_LIGHTS] == []
    assert res["data"][CONF_SWITCHES] == []
    assert [
        e for e in ent_reg.entities.values() if e.config_entry_id == entry.entry_id
    ] == []
    assert not any(
        room_ident in d.identifiers
        for d in dr.async_entries_for_config_entry(dev_reg, entry.entry_id)
    )
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_diacritic_slugify_edit_light_and_phase_schedule_ui(
    hass: HomeAssistant,
) -> None:
    """Verify diacritic room slugify, Edit Proxy Light, Phase editor, and Hybrid schedule UI."""
    from custom_components.zonelight.const import (
        CONF_HYBRID_BOUNDS,
        CONF_LIGHT_ROLE,
        CONF_MEMBER_ENTITY_IDS,
        CONF_PHASES,
        LIGHT_ROLE_ZONE_GROUP,
    )

    hass.states.async_set("sun.sun", "above_horizon", {"elevation": 20.0, "rising": True})
    hass.states.async_set("light.obyvak_1", "off", {"supported_color_modes": ["color_temp"]})

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="ZoneLight",
        data={CONF_TIME_PROVIDER: TIME_PROVIDER_HYBRID, CONF_QUEUE_DELAY_MS: 0},
        options={CONF_ROOMS: [], CONF_LIGHTS: [], CONF_SWITCHES: []},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # 1. Diacritic room name "Obývák" -> room_id == "obyvak"
    res = await hass.config_entries.options.async_init(entry.entry_id)
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "add_room"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_ROOM_NAME: "Obývák"}
    )
    assert res["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert res["data"][CONF_ROOMS][0][CONF_ROOM_ID] == "obyvak"

    # 2. Add light, then Edit it via manage_items -> edit_light -> zone_group + members
    res = await hass.config_entries.options.async_init(entry.entry_id)
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "add_light"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"],
        {
            CONF_ROOM_ID: "obyvak",
            CONF_ENTITY_ID: "light.obyvak_1",
            CONF_LIGHT_NAME: "Obyvak 1",
            CONF_DRIVER_TYPE: DRIVER_PARAMETER,
        },
    )
    assert res["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    res = await hass.config_entries.options.async_init(entry.entry_id)
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "manage_items"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "edit_light"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_ENTITY_ID: "light.obyvak_1"}
    )
    assert res["step_id"] == "edit_light_form"
    res = await hass.config_entries.options.async_configure(
        res["flow_id"],
        {
            CONF_ROOM_ID: "obyvak",
            CONF_LIGHT_NAME: "Obyvak Edited",
            CONF_LIGHT_ROLE: LIGHT_ROLE_ZONE_GROUP,
            CONF_DRIVER_TYPE: DRIVER_PARAMETER,
        },
    )
    assert res["step_id"] == "add_light_details"
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_MEMBER_ENTITY_IDS: ["light.bulb_a"]}
    )
    assert res["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert res["data"][CONF_LIGHTS][0][CONF_LIGHT_NAME] == "Obyvak Edited"
    assert res["data"][CONF_LIGHTS][0][CONF_MEMBER_ENTITY_IDS] == ["light.bulb_a"]

    # 3. Customize phase brightness, Kelvin & custom RGB color (then clear RGB)
    res = await hass.config_entries.options.async_init(entry.entry_id)
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "configure_phases"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"phase_id": "night"}
    )
    assert res["step_id"] == "edit_phase"
    res = await hass.config_entries.options.async_configure(
        res["flow_id"],
        {
            "default_brightness_pct": 10,
            "default_color_temp_kelvin": 2000,
            "use_custom_rgb": True,
            "default_rgb_color": [255, 0, 0],
        },
    )
    assert res["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    night_def = next(p for p in res["data"][CONF_PHASES] if p["phase_id"] == "night")
    assert night_def["default_brightness_pct"] == 10
    assert night_def["default_color_temp_kelvin"] == 2000
    assert night_def["default_hs_color"] == [0.0, 100.0]

    # Disable custom RGB again -> default_hs_color removed
    res = await hass.config_entries.options.async_init(entry.entry_id)
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "configure_phases"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"phase_id": "night"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"],
        {
            "default_brightness_pct": 10,
            "default_color_temp_kelvin": 2000,
            "use_custom_rgb": False,
            "default_rgb_color": [255, 0, 0],
        },
    )
    assert res["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    night_def_cleared = next(
        p for p in res["data"][CONF_PHASES] if p["phase_id"] == "night"
    )
    assert "default_hs_color" not in night_def_cleared

    # 4. Configure Hybrid schedule bounds
    res = await hass.config_entries.options.async_init(entry.entry_id)
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "configure_schedule"}
    )
    assert res["step_id"] == "configure_schedule"
    res = await hass.config_entries.options.async_configure(
        res["flow_id"],
        {
            "earliest_day_start": "06:15:00",
            "latest_day_start": "08:00:00",
            "earliest_evening_start": "17:15:00",
            "latest_evening_start": "21:00:00",
            "night_start": "22:45:00",
        },
    )
    assert res["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert res["data"][CONF_HYBRID_BOUNDS]["night_start"] == "22:45:00"

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_device_switch_flow_auto_discovers_z2m_topic_and_maps_multiple_buttons(
    hass: HomeAssistant,
) -> None:
    """Device-picker switch flow auto-fills Z2M action topic and maps multiple buttons in 1 session."""
    from custom_components.zonelight.const import (
        CONF_EVENT_MAP,
        CONF_STRICT_EVENT_MAP,
        CONF_SWITCH_ACTION,
        CONF_SWITCH_ADD_ANOTHER,
        CONF_SWITCH_DEVICE_ID,
        CONF_SWITCH_INTENT,
        INPUT_SOURCE_DEVICE,
        INTENT_NEXT_PHASE,
        INTENT_TOGGLE,
    )

    hass.states.async_set("sun.sun", "above_horizon", {"elevation": 20.0, "rising": True})
    hass.states.async_set("light.lustr_1", "off", {"supported_color_modes": ["color_temp"]})
    hass.states.async_set("light.lampy_1", "off", {"supported_color_modes": ["color_temp"]})

    # Register a fake Z2M switch device in HA Device Registry
    mqtt_entry = MockConfigEntry(domain="mqtt", title="MQTT", data={})
    mqtt_entry.add_to_hass(hass)
    dev_reg = dr.async_get(hass)
    sw_dev = dev_reg.async_get_or_create(
        config_entry_id=mqtt_entry.entry_id,
        identifiers={("mqtt", "zigbee2mqtt_0x54ef441001676301")},
        name="Switch_LivingRoom_All",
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
                    CONF_ENTITY_ID: "light.lustr_1",
                    CONF_LIGHT_NAME: "Lustr",
                    CONF_DRIVER_TYPE: DRIVER_PARAMETER,
                },
                {
                    CONF_ROOM_ID: "living",
                    CONF_ENTITY_ID: "light.lampy_1",
                    CONF_LIGHT_NAME: "Lampy",
                    CONF_DRIVER_TYPE: DRIVER_PARAMETER,
                },
            ],
            CONF_SWITCHES: [],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Step 1: Pick Room + Device mode
    res = await hass.config_entries.options.async_init(entry.entry_id)
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "add_switch"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"],
        {CONF_ROOM_ID: "living", CONF_SWITCH_SOURCE_TYPE: INPUT_SOURCE_DEVICE},
    )
    assert res["step_id"] == "add_switch_device"

    # Step 2: Select the Z2M switch device
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_SWITCH_DEVICE_ID: sw_dev.id}
    )
    assert res["step_id"] == "add_switch_action_rule"

    # Step 3a: Map single_left -> toggle (light.lustr_1) + add_another=True
    res = await hass.config_entries.options.async_configure(
        res["flow_id"],
        {
            CONF_SWITCH_ACTION: "single_left",
            CONF_SWITCH_INTENT: INTENT_TOGGLE,
            CONF_TARGET_LIGHT_ENTITY_ID: "light.lustr_1",
            CONF_SWITCH_ADD_ANOTHER: True,
        },
    )
    assert res["step_id"] == "add_switch_action_rule"

    # Step 3b: Map double_left -> next_phase + add_another=False -> finishes!
    res = await hass.config_entries.options.async_configure(
        res["flow_id"],
        {
            CONF_SWITCH_ACTION: "double_left",
            CONF_SWITCH_INTENT: INTENT_NEXT_PHASE,
            CONF_TARGET_LIGHT_ENTITY_ID: "",
            CONF_SWITCH_ADD_ANOTHER: False,
        },
    )
    assert res["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    saved = res["data"][CONF_SWITCHES]
    assert len(saved) == 2
    assert saved[0][CONF_SWITCH_MQTT_TOPIC] == "zigbee2mqtt/Switch_LivingRoom_All/action"
    assert saved[0][CONF_EVENT_MAP] == {"single_left": INTENT_TOGGLE}
    assert saved[0][CONF_TARGET_LIGHT_ENTITY_ID] == "light.lustr_1"
    assert saved[0][CONF_STRICT_EVENT_MAP] is True

    assert saved[1][CONF_SWITCH_MQTT_TOPIC] == "zigbee2mqtt/Switch_LivingRoom_All/action"
    assert saved[1][CONF_EVENT_MAP] == {"double_left": INTENT_NEXT_PHASE}
    assert saved[1][CONF_STRICT_EVENT_MAP] is True

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_grouped_manage_switches_edit_delete_rules_and_delete_device(
    hass: HomeAssistant,
) -> None:
    """Grouped Manage Switches: edit a rule, delete selected rules, and delete entire device."""
    from custom_components.zonelight.const import (
        CONF_EVENT_MAP,
        CONF_STRICT_EVENT_MAP,
        CONF_SWITCH_ACTION,
        CONF_SWITCH_ID,
        CONF_SWITCH_INTENT,
        INTENT_FORCE_DAY,
        INTENT_NEXT_PHASE,
        INTENT_TURN_OFF,
        INTENT_TURN_ON,
    )

    hass.states.async_set("sun.sun", "above_horizon", {"elevation": 20.0, "rising": True})
    hass.states.async_set("light.kitchen_main", "off", {"supported_color_modes": ["color_temp"]})

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="ZoneLight",
        data={CONF_TIME_PROVIDER: TIME_PROVIDER_ASTRONOMICAL, CONF_QUEUE_DELAY_MS: 0},
        options={
            CONF_ROOMS: [{CONF_ROOM_ID: "kitchen", CONF_ROOM_NAME: "Kitchen"}],
            CONF_LIGHTS: [
                {
                    CONF_ENTITY_ID: "light.kitchen_main",
                    CONF_ROOM_ID: "kitchen",
                    CONF_LIGHT_NAME: "Kitchen Main",
                    CONF_DRIVER_TYPE: DRIVER_PARAMETER,
                }
            ],
            CONF_SWITCHES: [
                {
                    CONF_SWITCH_ID: "k_dial_on",
                    CONF_ROOM_ID: "kitchen",
                    CONF_SWITCH_SOURCE_TYPE: INPUT_SOURCE_MQTT,
                    CONF_SWITCH_MQTT_TOPIC: "zigbee2mqtt/Switch_Kitchen_Dial/action",
                    CONF_TARGET_LIGHT_ENTITY_ID: "light.kitchen_main",
                    CONF_EVENT_MAP: {"on": INTENT_TURN_ON},
                    CONF_STRICT_EVENT_MAP: True,
                },
                {
                    CONF_SWITCH_ID: "k_dial_off",
                    CONF_ROOM_ID: "kitchen",
                    CONF_SWITCH_SOURCE_TYPE: INPUT_SOURCE_MQTT,
                    CONF_SWITCH_MQTT_TOPIC: "zigbee2mqtt/Switch_Kitchen_Dial/action",
                    CONF_TARGET_LIGHT_ENTITY_ID: "light.kitchen_main",
                    CONF_EVENT_MAP: {"off": INTENT_TURN_OFF},
                    CONF_STRICT_EVENT_MAP: True,
                },
                {
                    CONF_SWITCH_ID: "k_dial_double",
                    CONF_ROOM_ID: "kitchen",
                    CONF_SWITCH_SOURCE_TYPE: INPUT_SOURCE_MQTT,
                    CONF_SWITCH_MQTT_TOPIC: "zigbee2mqtt/Switch_Kitchen_Dial/action",
                    CONF_TARGET_LIGHT_ENTITY_ID: "light.kitchen_main",
                    CONF_EVENT_MAP: {"on_double": INTENT_NEXT_PHASE},
                    CONF_STRICT_EVENT_MAP: True,
                },
            ],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    group_key = "kitchen|zigbee2mqtt/Switch_Kitchen_Dial/action"

    # 1. Edit rule k_dial_double: change on_double from next_phase -> force_day
    res = await hass.config_entries.options.async_init(entry.entry_id)
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "manage_items"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "manage_switches"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"switch_group": group_key}
    )
    assert res["step_id"] == "manage_switch_group"
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"manage_action": "edit_rule"}
    )
    assert res["step_id"] == "edit_switch_rule_select"
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_SWITCH_ID: "k_dial_double"}
    )
    assert res["step_id"] == "edit_switch_rule_form"
    res = await hass.config_entries.options.async_configure(
        res["flow_id"],
        {
            CONF_SWITCH_ACTION: "on_double",
            CONF_SWITCH_INTENT: INTENT_FORCE_DAY,
            CONF_TARGET_LIGHT_ENTITY_ID: "",
        },
    )
    assert res["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    edited = next(s for s in entry.options[CONF_SWITCHES] if s[CONF_SWITCH_ID] == "k_dial_double")
    assert edited[CONF_EVENT_MAP] == {"on_double": INTENT_FORCE_DAY}
    assert edited[CONF_TARGET_LIGHT_ENTITY_ID] is None

    # 2. Delete a single selected rule (k_dial_double) via multi-select
    res = await hass.config_entries.options.async_init(entry.entry_id)
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "manage_items"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "manage_switches"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"switch_group": group_key}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"manage_action": "delete_rules"}
    )
    assert res["step_id"] == "delete_switch_rules"
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {CONF_SWITCH_ID: ["k_dial_double"]}
    )
    assert res["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert len(entry.options[CONF_SWITCHES]) == 2

    # 3. Delete entire switch device at once (removes both remaining rules in 1 click)
    res = await hass.config_entries.options.async_init(entry.entry_id)
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "manage_items"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "manage_switches"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"switch_group": group_key}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"manage_action": "delete_device"}
    )
    assert res["type"] == FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_SWITCHES] == []

    assert await hass.config_entries.async_unload(entry.entry_id)
