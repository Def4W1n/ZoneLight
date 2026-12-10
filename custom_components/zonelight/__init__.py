"""ZoneLight Home Assistant Custom Integration entry point."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError

from .const import (
    ATTR_ROOM_ID,
    CONF_ANTI_ZOMBIE_WINDOW_S,
    CONF_CALIBRATED_SCENES,
    CONF_CAPABILITY_OVERRIDE,
    CONF_CUSTOM_PHASE_PARAMS,
    CONF_DRIVER_TYPE,
    CONF_DRY_RUN,
    CONF_ENTITY_ID,
    CONF_EVENT_MAP,
    CONF_FALLBACK_TO_PARAMS,
    CONF_FIXED_SCHEDULE,
    CONF_HA_SCENES,
    CONF_HOMEKIT_LABEL,
    CONF_HYBRID_BOUNDS,
    CONF_LIGHT_NAME,
    CONF_LIGHT_ROLE,
    CONF_LIGHTS,
    CONF_MEMBER_ENTITY_IDS,
    CONF_PHASES,
    CONF_PRESET_OVERRIDE_TIMEOUT_S,
    CONF_QUEUE_DELAY_MS,
    CONF_ROOM_ID,
    CONF_ROOM_NAME,
    CONF_ROOMS,
    CONF_STRICT_EVENT_MAP,
    CONF_SWITCH_ENTITY_ID,
    CONF_SWITCH_ID,
    CONF_SWITCH_MQTT_TOPIC,
    CONF_SWITCH_SOURCE_TYPE,
    CONF_SWITCHES,
    CONF_SYNC_ON_EXTERNAL_TURN_ON,
    CONF_TARGET_LIGHT_ENTITY_ID,
    CONF_TIME_PROVIDER,
    CONF_Z2M_BASE_TOPIC,
    CONF_Z2M_FRIENDLY_NAME,
    DEFAULT_ANTI_ZOMBIE_WINDOW_S,
    DEFAULT_DRY_RUN,
    DEFAULT_HOMEKIT_LABEL,
    DEFAULT_LIGHT_ROLE,
    DEFAULT_PRESET_OVERRIDE_TIMEOUT_S,
    DEFAULT_QUEUE_DELAY_MS,
    DEFAULT_SYNC_ON_EXTERNAL_TURN_ON,
    DEFAULT_TIME_PROVIDER,
    DEFAULT_Z2M_BASE_TOPIC,
    DOMAIN,
    DRIVER_PARAMETER,
    DRIVER_SCENE,
    PLATFORMS,
    SERVICE_NEXT_PHASE,
    SERVICE_PREV_PHASE,
    SERVICE_RESET_OVERRIDE,
)
from .coordinator import ZoneLightCoordinator, build_time_provider
from .drivers import BaseOutputDriver, ParameterDriver, SceneDriver
from .inputs import InputAdapterManager
from .models import (
    LightConfig,
    RoomConfig,
    SwitchConfig,
    ZoneLightConfigEntry,
    ZoneLightRuntimeData,
)
from .phases import PhaseRegistry
from .queue import ZigbeeCommandQueue
from .rooms import RoomController
from .trace import EventTraceBuffer

_LOGGER = logging.getLogger(__name__)

SERVICE_ROOM_SCHEMA = vol.Schema({vol.Required(ATTR_ROOM_ID): str})


def _merged_config(entry: ZoneLightConfigEntry) -> dict[str, Any]:
    merged = dict(entry.data)
    merged.update(entry.options)
    return merged


async def async_setup_entry(hass: HomeAssistant, entry: ZoneLightConfigEntry) -> bool:
    """Set up ZoneLight from a ConfigEntry using typed `entry.runtime_data`."""
    cfg = _merged_config(entry)

    phase_registry = PhaseRegistry.from_config(cfg.get(CONF_PHASES))
    delay_ms = int(cfg.get(CONF_QUEUE_DELAY_MS, DEFAULT_QUEUE_DELAY_MS))
    anti_zombie_s = float(
        cfg.get(CONF_ANTI_ZOMBIE_WINDOW_S, DEFAULT_ANTI_ZOMBIE_WINDOW_S)
    )
    preset_timeout_s = float(
        cfg.get(CONF_PRESET_OVERRIDE_TIMEOUT_S, DEFAULT_PRESET_OVERRIDE_TIMEOUT_S)
    )
    sync_external = bool(
        cfg.get(CONF_SYNC_ON_EXTERNAL_TURN_ON, DEFAULT_SYNC_ON_EXTERNAL_TURN_ON)
    )
    dry_run = bool(cfg.get(CONF_DRY_RUN, DEFAULT_DRY_RUN))
    homekit_label = str(cfg.get(CONF_HOMEKIT_LABEL, DEFAULT_HOMEKIT_LABEL))
    z2m_base_topic = str(cfg.get(CONF_Z2M_BASE_TOPIC, DEFAULT_Z2M_BASE_TOPIC))
    provider_type = str(cfg.get(CONF_TIME_PROVIDER, DEFAULT_TIME_PROVIDER))

    # Layer 1: Time Engine & Coordinator
    provider = build_time_provider(
        provider_type,
        phase_registry,
        fixed_schedule=cfg.get(CONF_FIXED_SCHEDULE),
        hybrid_bounds=cfg.get(CONF_HYBRID_BOUNDS),
    )
    coordinator = ZoneLightCoordinator(hass, provider)
    await coordinator.async_config_entry_first_refresh()
    coordinator.async_subscribe_sun()

    # Core Infrastructure: black-box trace buffer + centralized rate-limited Zigbee queue
    trace = EventTraceBuffer()
    command_queue = ZigbeeCommandQueue(delay_ms=delay_ms, dry_run=dry_run, trace=trace)
    command_queue.start()

    # Layer 4: Shared Output Drivers
    param_driver = ParameterDriver(hass, phase_registry, command_queue)
    scene_driver = SceneDriver(
        hass,
        phase_registry,
        command_queue,
        param_driver,
        z2m_base_topic=z2m_base_topic,
    )

    # Layer 2: Room State Machines
    rooms: dict[str, RoomController] = {}
    for raw_room in cfg.get(CONF_ROOMS, []):
        room_cfg = RoomConfig(
            room_id=str(raw_room[CONF_ROOM_ID]),
            name=str(raw_room[CONF_ROOM_NAME]),
        )
        controller = RoomController(
            hass,
            room_cfg,
            phase_registry,
            anti_zombie_window_s=anti_zombie_s,
            preset_override_timeout_s=preset_timeout_s,
            sync_on_external_turn_on=sync_external,
            trace=trace,
        )
        if coordinator.data is not None:
            await controller.async_handle_global_context(coordinator.data)
        rooms[room_cfg.room_id] = controller

    # Bind individual physical lights to their Rooms
    lights: dict[str, LightConfig] = {}
    for raw_light in cfg.get(CONF_LIGHTS, []):
        light_cfg = LightConfig(
            entity_id=str(raw_light[CONF_ENTITY_ID]),
            room_id=str(raw_light[CONF_ROOM_ID]),
            name=str(raw_light.get(CONF_LIGHT_NAME, raw_light[CONF_ENTITY_ID])),
            driver_type=str(raw_light.get(CONF_DRIVER_TYPE, DRIVER_PARAMETER)),
            light_role=str(raw_light.get(CONF_LIGHT_ROLE, DEFAULT_LIGHT_ROLE)),
            member_entity_ids=tuple(
                str(m) for m in (raw_light.get(CONF_MEMBER_ENTITY_IDS) or [])
            ),
            z2m_friendly_name=raw_light.get(CONF_Z2M_FRIENDLY_NAME) or None,
            calibrated_scenes={
                str(k): int(v)
                for k, v in (raw_light.get(CONF_CALIBRATED_SCENES) or {}).items()
            },
            custom_phase_params={
                str(k): dict(v)
                for k, v in (raw_light.get(CONF_CUSTOM_PHASE_PARAMS) or {}).items()
                if isinstance(v, dict)
            },
            ha_scenes={
                str(k): str(v)
                for k, v in (raw_light.get(CONF_HA_SCENES) or {}).items()
            },
            capability_override=raw_light.get(CONF_CAPABILITY_OVERRIDE) or None,
            fallback_to_params=bool(raw_light.get(CONF_FALLBACK_TO_PARAMS, True)),
        )
        lights[light_cfg.entity_id] = light_cfg
        room = rooms.get(light_cfg.room_id)
        if room is not None:
            driver: BaseOutputDriver = (
                scene_driver if light_cfg.driver_type == DRIVER_SCENE else param_driver
            )
            room.bind_light(light_cfg, driver)

    for room in rooms.values():
        room.async_start_tracking()

    # Forward Layer 1 LightStateContext ticks to all Layer 2 Rooms
    @callback
    def _on_coordinator_update() -> None:
        ctx = coordinator.data
        if ctx is None:
            return
        for room_ctrl in rooms.values():
            hass.async_create_task(room_ctrl.async_handle_global_context(ctx))

    unsub_coord = coordinator.async_add_listener(_on_coordinator_update)

    # Layer 3: Physical Switch Input Adapters
    input_manager = InputAdapterManager(hass, rooms, trace=trace)
    for raw_sw in cfg.get(CONF_SWITCHES, []):
        sw_cfg = SwitchConfig(
            switch_id=str(raw_sw[CONF_SWITCH_ID]),
            room_id=str(raw_sw[CONF_ROOM_ID]),
            source_type=str(raw_sw[CONF_SWITCH_SOURCE_TYPE]),
            entity_id=raw_sw.get(CONF_SWITCH_ENTITY_ID) or None,
            mqtt_topic=raw_sw.get(CONF_SWITCH_MQTT_TOPIC) or None,
            target_light_entity_id=raw_sw.get(CONF_TARGET_LIGHT_ENTITY_ID) or None,
            event_map={
                str(k): str(v) for k, v in (raw_sw.get(CONF_EVENT_MAP) or {}).items()
            },
            strict_event_map=bool(raw_sw.get(CONF_STRICT_EVENT_MAP, False)),
        )
        await input_manager.async_bind_switch(sw_cfg)

    entry.runtime_data = ZoneLightRuntimeData(
        phase_registry=phase_registry,
        command_queue=command_queue,
        coordinator=coordinator,
        rooms=rooms,
        lights=lights,
        input_manager=input_manager,
        drivers={
            DRIVER_PARAMETER: param_driver,
            DRIVER_SCENE: scene_driver,
        },
        dry_run=dry_run,
        homekit_label=homekit_label,
        z2m_base_topic=z2m_base_topic,
        trace=trace,
        extra={"unsub_coord": unsub_coord},
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _async_register_services(hass, entry)

    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))
    _LOGGER.info(
        "ZoneLight initialized (provider=%s, rooms=%d, lights=%d, dry_run=%s)",
        provider_type,
        len(rooms),
        len(lights),
        dry_run,
    )
    return True


async def _async_reload_entry(
    hass: HomeAssistant, entry: ZoneLightConfigEntry
) -> None:
    """Reload ZoneLight when options are updated."""
    await hass.config_entries.async_reload(entry.entry_id)


def _async_register_services(
    hass: HomeAssistant, entry: ZoneLightConfigEntry
) -> None:
    """Register ZoneLight room phase cycling services."""

    def _get_room(room_id: str) -> RoomController:
        room = entry.runtime_data.rooms.get(room_id)
        if room is None:
            raise HomeAssistantError(f"Unknown ZoneLight room_id '{room_id}'")
        return room

    async def _handle_next_phase(call: ServiceCall) -> None:
        await _get_room(str(call.data[ATTR_ROOM_ID])).async_next_phase()

    async def _handle_prev_phase(call: ServiceCall) -> None:
        await _get_room(str(call.data[ATTR_ROOM_ID])).async_prev_phase()

    async def _handle_reset_override(call: ServiceCall) -> None:
        await _get_room(str(call.data[ATTR_ROOM_ID])).async_reset_override()

    hass.services.async_register(
        DOMAIN, SERVICE_NEXT_PHASE, _handle_next_phase, schema=SERVICE_ROOM_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, SERVICE_PREV_PHASE, _handle_prev_phase, schema=SERVICE_ROOM_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, SERVICE_RESET_OVERRIDE, _handle_reset_override, schema=SERVICE_ROOM_SCHEMA
    )


async def async_unload_entry(hass: HomeAssistant, entry: ZoneLightConfigEntry) -> bool:
    """Unload ZoneLight cleanly."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if not unload_ok:
        return False

    runtime = entry.runtime_data
    unsub_coord = runtime.extra.get("unsub_coord")
    if callable(unsub_coord):
        unsub_coord()

    runtime.coordinator.async_unsubscribe_sun()
    await runtime.coordinator.async_shutdown()
    runtime.input_manager.async_unload()
    for room in runtime.rooms.values():
        room.async_stop_tracking()
    await runtime.command_queue.stop()

    for service_name in (SERVICE_NEXT_PHASE, SERVICE_PREV_PHASE, SERVICE_RESET_OVERRIDE):
        if hass.services.has_service(DOMAIN, service_name):
            hass.services.async_remove(DOMAIN, service_name)

    return True
