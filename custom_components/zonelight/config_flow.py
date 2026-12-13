"""Config Flow and Options Flow (including Manage/Delete & Z2M Scene Calibration Wizard)."""

from __future__ import annotations

import copy
from typing import Any

import voluptuous as vol

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_MODE,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_HS_COLOR,
    ATTR_RGB_COLOR,
    ATTR_XY_COLOR,
    ColorMode,
)
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import device_registry as dr, entity_registry as er, selector
from homeassistant.util import dt as dt_util, slugify as ha_slugify
from homeassistant.util.color import (
    color_hs_to_RGB,
    color_RGB_to_hs,
    color_temperature_to_rgb,
)

from .const import (
    CAPABILITY_BRIGHTNESS,
    CAPABILITY_COLOR,
    CAPABILITY_COLOR_TEMP,
    CAPABILITY_ONOFF,
    CONF_ANTI_ZOMBIE_WINDOW_S,
    CONF_CALIBRATED_SCENES,
    CONF_CAPABILITY_OVERRIDE,
    CONF_CUSTOM_PHASE_PARAMS,
    CONF_DOUBLE_INTENT,
    CONF_DRIVER_TYPE,
    CONF_DRY_RUN,
    CONF_ENTITY_ID,
    CONF_EVENT_MAP,
    CONF_FALLBACK_TO_PARAMS,
    CONF_FIXED_SCHEDULE,
    CONF_HOLD_INTENT,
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
    CONF_SINGLE_INTENT,
    CONF_STRICT_EVENT_MAP,
    CONF_SWITCH_ACTION,
    CONF_SWITCH_ADD_ANOTHER,
    CONF_SWITCH_DEVICE_ID,
    CONF_SWITCH_ENTITY_ID,
    CONF_SWITCH_ID,
    CONF_SWITCH_INTENT,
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
    INPUT_SOURCE_DEVICE,
    INPUT_SOURCE_EVENT,
    INPUT_SOURCE_MQTT,
    INPUT_SOURCE_SENSOR,
    INTENT_BRIGHTEN,
    INTENT_DIM,
    INTENT_DIM_DOWN_START,
    INTENT_DIM_STOP,
    INTENT_DIM_TOGGLE_START,
    INTENT_DIM_UP_START,
    INTENT_FORCE_DAY,
    INTENT_NEXT_PHASE,
    INTENT_PREV_PHASE,
    INTENT_RESET_OVERRIDE,
    INTENT_SET_BRIGHTNESS,
    INTENT_TOGGLE,
    INTENT_TURN_OFF,
    INTENT_TURN_ON,
    LIGHT_ROLE_FIXTURE_GROUP,
    LIGHT_ROLE_INDIVIDUAL,
    LIGHT_ROLE_LEGACY_GROUP,
    LIGHT_ROLE_ZONE_GROUP,
    MAX_QUEUE_DELAY_MS,
    MIN_QUEUE_DELAY_MS,
    TIME_PROVIDER_ASTRONOMICAL,
    TIME_PROVIDER_FIXED,
    TIME_PROVIDER_HYBRID,
)
from .drivers import (
    ParameterDriver,
    SceneDriver,
    async_store_z2m_scene,
    resolve_z2m_friendly_name,
)
from .models import CommandPriority, LightConfig, LightStateContext
from .phases import PhaseDefinition, PhaseRegistry
from .queue import ZigbeeCommandQueue

CALIBRATION_ACTION_CONFIRM = "confirm"
CALIBRATION_ACTION_SKIP = "skip"
SECTION_ADVANCED = "advanced_settings"


def _slugify(value: str) -> str:
    """Transliterate diacritics (e.g. Obývák -> obyvak) via HA's slugify."""
    return ha_slugify(value.strip()) or "item"


def _flatten_global_settings(user_input: dict[str, Any]) -> dict[str, Any]:
    """Flatten nested `advanced_settings` section into top-level config keys."""
    flat: dict[str, Any] = {}
    for key, val in user_input.items():
        if key == SECTION_ADVANCED and isinstance(val, dict):
            flat.update(val)
        else:
            flat[key] = val
    return flat


def _global_settings_schema(defaults: dict[str, Any]) -> vol.Schema:
    advanced_schema = vol.Schema(
        {
            vol.Required(
                CONF_QUEUE_DELAY_MS,
                default=int(defaults.get(CONF_QUEUE_DELAY_MS, DEFAULT_QUEUE_DELAY_MS)),
            ): vol.All(
                vol.Coerce(int),
                vol.Range(min=MIN_QUEUE_DELAY_MS, max=MAX_QUEUE_DELAY_MS),
            ),
            vol.Required(
                CONF_ANTI_ZOMBIE_WINDOW_S,
                default=float(
                    defaults.get(CONF_ANTI_ZOMBIE_WINDOW_S, DEFAULT_ANTI_ZOMBIE_WINDOW_S)
                ),
            ): vol.All(vol.Coerce(float), vol.Range(min=0.0, max=30.0)),
            vol.Required(
                CONF_PRESET_OVERRIDE_TIMEOUT_S,
                default=int(
                    defaults.get(
                        CONF_PRESET_OVERRIDE_TIMEOUT_S, DEFAULT_PRESET_OVERRIDE_TIMEOUT_S
                    )
                ),
            ): vol.All(vol.Coerce(int), vol.Range(min=0, max=3600)),
            vol.Required(
                CONF_SYNC_ON_EXTERNAL_TURN_ON,
                default=bool(
                    defaults.get(
                        CONF_SYNC_ON_EXTERNAL_TURN_ON, DEFAULT_SYNC_ON_EXTERNAL_TURN_ON
                    )
                ),
            ): bool,
            vol.Required(
                CONF_Z2M_BASE_TOPIC,
                default=str(defaults.get(CONF_Z2M_BASE_TOPIC, DEFAULT_Z2M_BASE_TOPIC)),
            ): str,
            vol.Required(
                CONF_DRY_RUN,
                default=bool(defaults.get(CONF_DRY_RUN, DEFAULT_DRY_RUN)),
            ): bool,
        }
    )

    return vol.Schema(
        {
            vol.Required(
                CONF_TIME_PROVIDER,
                default=defaults.get(CONF_TIME_PROVIDER, DEFAULT_TIME_PROVIDER),
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        TIME_PROVIDER_ASTRONOMICAL,
                        TIME_PROVIDER_FIXED,
                        TIME_PROVIDER_HYBRID,
                    ],
                    translation_key="time_provider",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required(
                CONF_HOMEKIT_LABEL,
                default=str(defaults.get(CONF_HOMEKIT_LABEL, DEFAULT_HOMEKIT_LABEL)),
            ): str,
            vol.Required(SECTION_ADVANCED): section(
                advanced_schema, {"collapsed": True}
            ),
        }
    )


class ZoneLightConfigFlow(ConfigFlow, domain=DOMAIN):
    """Initial Config Flow for setting up the ZoneLight hub."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial configuration step."""
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()

        if user_input is not None:
            flat_data = _flatten_global_settings(user_input)
            return self.async_create_entry(
                title="ZoneLight",
                data=flat_data,
                options={
                    CONF_ROOMS: [],
                    CONF_LIGHTS: [],
                    CONF_SWITCHES: [],
                },
            )

        return self.async_show_form(
            step_id="user",
            data_schema=_global_settings_schema({}),
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the ZoneLight Options Flow."""
        del config_entry
        return ZoneLightOptionsFlow()


class ZoneLightOptionsFlow(OptionsFlow):
    """Options Flow managing Rooms, Proxy Lights, Switches, Cleanup & Z2M Calibration."""

    def __init__(self) -> None:
        # Two-step Add/Edit Light & Switch & Phase draft state
        self._pending_light: dict[str, Any] | None = None
        self._editing_light_entity_id: str | None = None
        self._editing_phase_id: str | None = None
        self._pending_switch_room_id: str | None = None
        self._pending_switch_source_type: str | None = None
        self._pending_switch_device_label: str = ""
        self._pending_switch_resolved_source: str = INPUT_SOURCE_MQTT
        self._pending_switch_resolved_topic: str | None = None
        self._pending_switch_resolved_entity: str | None = None
        self._pending_switch_actions: list[str] = []
        self._pending_switch_rules: list[dict[str, Any]] = []
        self._managing_switch_group: str | None = None
        self._editing_switch_id: str | None = None

        # Calibration Wizard session state (supports 1 or many lights in batch!)
        self._cal_targets: list[tuple[str, str, str]] = []
        self._cal_phases: tuple[PhaseDefinition, ...] = ()
        self._cal_phase_index: int = 0
        self._cal_results_by_eid: dict[str, dict[str, int]] = {}
        self._cal_custom_by_eid: dict[str, dict[str, dict[str, Any]]] = {}
        self._cal_preview_sent_index: int = -1

    def _merged_settings(self) -> dict[str, Any]:
        merged = dict(self.config_entry.data)
        merged.update(self.config_entry.options)
        return merged

    def _current_options_copy(self) -> dict[str, Any]:
        opts = copy.deepcopy(dict(self.config_entry.options))
        opts.setdefault(CONF_ROOMS, [])
        opts.setdefault(CONF_LIGHTS, [])
        opts.setdefault(CONF_SWITCHES, [])
        return opts

    def _get_phase_registry(self) -> PhaseRegistry:
        runtime = getattr(self.config_entry, "runtime_data", None)
        if runtime is not None:
            return runtime.phase_registry
        return PhaseRegistry.from_config(self._merged_settings().get(CONF_PHASES))

    def _get_queue_and_dry_run(self) -> tuple[ZigbeeCommandQueue, bool, bool]:
        """Return (queue, dry_run, owns_queue) so calibration works even if unloaded."""
        runtime = getattr(self.config_entry, "runtime_data", None)
        if runtime is not None:
            return runtime.command_queue, runtime.dry_run, False
        merged = self._merged_settings()
        dry_run = bool(merged.get(CONF_DRY_RUN, DEFAULT_DRY_RUN))
        delay_ms = int(merged.get(CONF_QUEUE_DELAY_MS, DEFAULT_QUEUE_DELAY_MS))
        q = ZigbeeCommandQueue(delay_ms=delay_ms, dry_run=dry_run)
        q.start()
        return q, dry_run, True

    def _remove_proxy_entity_from_registry(self, physical_entity_id: str) -> None:
        """Remove a deleted Proxy Light's orphaned entry from HA's Entity Registry."""
        ent_reg = er.async_get(self.hass)
        safe_slug = physical_entity_id.replace(".", "_")
        target_unique_id = f"{self.config_entry.entry_id}_proxy_{safe_slug}"
        for ent_entry in list(ent_reg.entities.values()):
            if (
                ent_entry.config_entry_id == self.config_entry.entry_id
                and ent_entry.unique_id == target_unique_id
            ):
                ent_reg.async_remove(ent_entry.entity_id)

    def _remove_room_from_registries(
        self, room_id: str, room_light_entity_ids: list[str]
    ) -> None:
        """Remove a deleted Room's orphaned entities and device from HA registries."""
        ent_reg = er.async_get(self.hass)
        dev_reg = dr.async_get(self.hass)
        entry_id = self.config_entry.entry_id

        # Remove all room entities (phase select, override switch, next/prev buttons)
        room_prefix = f"{entry_id}_room_{room_id}_"
        for ent_entry in list(ent_reg.entities.values()):
            if (
                ent_entry.config_entry_id == entry_id
                and ent_entry.unique_id.startswith(room_prefix)
            ):
                ent_reg.async_remove(ent_entry.entity_id)

        # Remove all proxy lights that belonged to this room
        for physical_eid in room_light_entity_ids:
            self._remove_proxy_entity_from_registry(physical_eid)

        # Remove the Room device from Device Registry (scoped to this config entry)
        room_identifier = (DOMAIN, f"{entry_id}_room_{room_id}")
        for device in dr.async_entries_for_config_entry(dev_reg, entry_id):
            if room_identifier in device.identifiers:
                dev_reg.async_remove_device(device.id)

    # ------------------------------------------------------------------
    # Main Menu
    # ------------------------------------------------------------------

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Main Options Flow menu."""
        del user_input
        return self.async_show_menu(
            step_id="init",
            menu_options=[
                "global_settings",
                "add_room",
                "add_light",
                "add_switch",
                "configure_phases",
                "configure_schedule",
                "calibrate_select_light",
                "manage_items",
            ],
        )

    # ------------------------------------------------------------------
    # Global Settings (with collapsible Advanced Settings section)
    # ------------------------------------------------------------------

    async def async_step_global_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit global ZoneLight settings."""
        if user_input is not None:
            opts = self._current_options_copy()
            opts.update(_flatten_global_settings(user_input))
            return self.async_create_entry(title="", data=opts)

        return self.async_show_form(
            step_id="global_settings",
            data_schema=_global_settings_schema(self._merged_settings()),
        )

    # ------------------------------------------------------------------
    # Add Room
    # ------------------------------------------------------------------

    async def async_step_add_room(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add a new circadian Room."""
        if user_input is not None:
            opts = self._current_options_copy()
            name = str(user_input[CONF_ROOM_NAME]).strip()
            room_id = _slugify(name)
            existing_ids = {r[CONF_ROOM_ID] for r in opts[CONF_ROOMS]}
            base_id = room_id
            suffix = 2
            while room_id in existing_ids:
                room_id = f"{base_id}_{suffix}"
                suffix += 1
            opts[CONF_ROOMS].append({CONF_ROOM_ID: room_id, CONF_ROOM_NAME: name})
            return self.async_create_entry(title="", data=opts)

        return self.async_show_form(
            step_id="add_room",
            data_schema=vol.Schema({vol.Required(CONF_ROOM_NAME): str}),
        )

    # ------------------------------------------------------------------
    # Two-Step Add Proxy Light (Step 1: Basic, Step 2: Z2M if SceneDriver)
    # ------------------------------------------------------------------

    async def async_step_add_light(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 1: Select room, physical light, driver mode, and optional capability override."""
        opts = self._current_options_copy()
        rooms: list[dict[str, Any]] = opts[CONF_ROOMS]
        if not rooms:
            return self.async_show_form(
                step_id="add_room",
                data_schema=vol.Schema({vol.Required(CONF_ROOM_NAME): str}),
                errors={"base": "no_rooms"},
            )

        errors: dict[str, str] = {}
        if user_input is not None:
            entity_id = str(user_input[CONF_ENTITY_ID])
            # Prevent recursive proxy loops: block ZoneLight's own *_proxy entities,
            # while allowing individual bulbs and HA/Z2M group light entities.
            ent_reg = er.async_get(self.hass)
            ent_entry = ent_reg.async_get(entity_id)
            if ent_entry is not None and ent_entry.platform == DOMAIN:
                errors[CONF_ENTITY_ID] = "proxy_not_allowed"

            if not errors:
                raw_cap = str(user_input.get(CONF_CAPABILITY_OVERRIDE, "auto")).strip()
                cap_override = None if raw_cap in {"", "auto"} else raw_cap
                display_name = (
                    str(user_input.get(CONF_LIGHT_NAME, "")).strip()
                    or entity_id.split(".", 1)[-1].replace("_", " ").title()
                )
                driver_type = str(user_input[CONF_DRIVER_TYPE])
                light_role = str(user_input.get(CONF_LIGHT_ROLE, DEFAULT_LIGHT_ROLE))
                existing_light = next(
                    (lt for lt in opts[CONF_LIGHTS] if lt.get(CONF_ENTITY_ID) == entity_id),
                    {},
                )
                draft: dict[str, Any] = {
                    CONF_ROOM_ID: str(user_input[CONF_ROOM_ID]),
                    CONF_ENTITY_ID: entity_id,
                    CONF_LIGHT_NAME: display_name,
                    CONF_LIGHT_ROLE: light_role,
                    CONF_MEMBER_ENTITY_IDS: list(
                        existing_light.get(CONF_MEMBER_ENTITY_IDS, [])
                    ),
                    CONF_DRIVER_TYPE: driver_type,
                    CONF_Z2M_FRIENDLY_NAME: existing_light.get(CONF_Z2M_FRIENDLY_NAME),
                    CONF_CAPABILITY_OVERRIDE: cap_override,
                    CONF_FALLBACK_TO_PARAMS: bool(
                        existing_light.get(CONF_FALLBACK_TO_PARAMS, True)
                    ),
                    CONF_CALIBRATED_SCENES: dict(
                        existing_light.get(CONF_CALIBRATED_SCENES, {})
                    ),
                }

                if driver_type == DRIVER_SCENE or light_role == LIGHT_ROLE_ZONE_GROUP:
                    self._pending_light = draft
                    return await self.async_step_add_light_details()

                draft[CONF_MEMBER_ENTITY_IDS] = []
                opts[CONF_LIGHTS] = [
                    lt for lt in opts[CONF_LIGHTS] if lt.get(CONF_ENTITY_ID) != entity_id
                ]
                opts[CONF_LIGHTS].append(draft)
                return self.async_create_entry(title="", data=opts)

        room_options = [
            selector.SelectOptionDict(value=r[CONF_ROOM_ID], label=r[CONF_ROOM_NAME])
            for r in rooms
        ]
        schema = vol.Schema(
            {
                vol.Required(CONF_ROOM_ID): selector.SelectSelector(
                    selector.SelectSelectorConfig(options=room_options)
                ),
                vol.Required(CONF_ENTITY_ID): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain="light")
                ),
                vol.Optional(CONF_LIGHT_NAME, default=""): str,
                vol.Required(
                    CONF_LIGHT_ROLE, default=DEFAULT_LIGHT_ROLE
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            LIGHT_ROLE_INDIVIDUAL,
                            LIGHT_ROLE_FIXTURE_GROUP,
                            LIGHT_ROLE_ZONE_GROUP,
                        ],
                        translation_key="light_role",
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Required(
                    CONF_DRIVER_TYPE, default=DRIVER_PARAMETER
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[DRIVER_PARAMETER, DRIVER_SCENE],
                        translation_key="driver_type",
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Optional(
                    CONF_CAPABILITY_OVERRIDE, default="auto"
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            "auto",
                            CAPABILITY_ONOFF,
                            CAPABILITY_BRIGHTNESS,
                            CAPABILITY_COLOR_TEMP,
                            CAPABILITY_COLOR,
                        ],
                        translation_key="capability_override",
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
            }
        )
        return self.async_show_form(
            step_id="add_light", data_schema=schema, errors=errors
        )

    async def async_step_add_light_details(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 2: Configure Z2M settings (SceneDriver) and/or explicit members (zone_group)."""
        assert self._pending_light is not None
        draft = self._pending_light
        entity_id = str(draft[CONF_ENTITY_ID])
        driver_type = str(draft[CONF_DRIVER_TYPE])
        light_role = str(draft[CONF_LIGHT_ROLE])

        if user_input is not None:
            opts = self._current_options_copy()
            if driver_type == DRIVER_SCENE:
                draft[CONF_Z2M_FRIENDLY_NAME] = (
                    str(user_input.get(CONF_Z2M_FRIENDLY_NAME, "")).strip() or None
                )
                draft[CONF_FALLBACK_TO_PARAMS] = bool(
                    user_input.get(CONF_FALLBACK_TO_PARAMS, True)
                )
            if light_role == LIGHT_ROLE_ZONE_GROUP:
                raw_members = user_input.get(CONF_MEMBER_ENTITY_IDS) or []
                draft[CONF_MEMBER_ENTITY_IDS] = [
                    str(m) for m in raw_members if str(m) != entity_id
                ]
            else:
                draft[CONF_MEMBER_ENTITY_IDS] = []

            opts[CONF_LIGHTS] = [
                lt for lt in opts[CONF_LIGHTS] if lt.get(CONF_ENTITY_ID) != entity_id
            ]
            opts[CONF_LIGHTS].append(draft)
            self._pending_light = None
            return self.async_create_entry(title="", data=opts)

        fields: dict[Any, Any] = {}
        if driver_type == DRIVER_SCENE:
            detected_name = (
                resolve_z2m_friendly_name(
                    self.hass, entity_id, draft.get(CONF_Z2M_FRIENDLY_NAME)
                )
                or ""
            )
            fields[vol.Optional(CONF_Z2M_FRIENDLY_NAME, default=detected_name)] = str
            fields[
                vol.Optional(
                    CONF_FALLBACK_TO_PARAMS,
                    default=bool(draft.get(CONF_FALLBACK_TO_PARAMS, True)),
                )
            ] = bool

        if light_role == LIGHT_ROLE_ZONE_GROUP:
            default_members = list(draft.get(CONF_MEMBER_ENTITY_IDS, []))
            fields[
                vol.Optional(CONF_MEMBER_ENTITY_IDS, default=default_members)
            ] = selector.EntitySelector(
                selector.EntitySelectorConfig(domain="light", multiple=True)
            )

        # If fixture_group + ParameterDriver has no extra fields, save directly!
        if not fields:
            opts = self._current_options_copy()
            draft[CONF_MEMBER_ENTITY_IDS] = []
            opts[CONF_LIGHTS] = [
                lt for lt in opts[CONF_LIGHTS] if lt.get(CONF_ENTITY_ID) != entity_id
            ]
            opts[CONF_LIGHTS].append(draft)
            self._pending_light = None
            return self.async_create_entry(title="", data=opts)

        return self.async_show_form(
            step_id="add_light_details",
            data_schema=vol.Schema(fields),
            description_placeholders={"light_name": str(draft[CONF_LIGHT_NAME])},
        )

    # ------------------------------------------------------------------
    # Two-Step Add Switch Adapter (Step 1: Room + Source, Step 2: Relevant Fields)
    # ------------------------------------------------------------------

    async def async_step_add_switch(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 1: Select room and hardware input source type."""
        opts = self._current_options_copy()
        rooms: list[dict[str, Any]] = opts[CONF_ROOMS]
        if not rooms:
            return self.async_show_form(
                step_id="add_room",
                data_schema=vol.Schema({vol.Required(CONF_ROOM_NAME): str}),
                errors={"base": "no_rooms"},
            )

        if user_input is not None:
            self._pending_switch_room_id = str(user_input[CONF_ROOM_ID])
            self._pending_switch_source_type = str(user_input[CONF_SWITCH_SOURCE_TYPE])
            if self._pending_switch_source_type == INPUT_SOURCE_DEVICE:
                self._pending_switch_rules = []
                return await self.async_step_add_switch_device()
            return await self.async_step_add_switch_details()

        room_options = [
            selector.SelectOptionDict(value=r[CONF_ROOM_ID], label=r[CONF_ROOM_NAME])
            for r in rooms
        ]
        schema = vol.Schema(
            {
                vol.Required(CONF_ROOM_ID): selector.SelectSelector(
                    selector.SelectSelectorConfig(options=room_options)
                ),
                vol.Required(
                    CONF_SWITCH_SOURCE_TYPE, default=INPUT_SOURCE_DEVICE
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            INPUT_SOURCE_DEVICE,
                            INPUT_SOURCE_EVENT,
                            INPUT_SOURCE_SENSOR,
                            INPUT_SOURCE_MQTT,
                        ],
                        translation_key="switch_source_type",
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
            }
        )
        return self.async_show_form(step_id="add_switch", data_schema=schema)

    async def _async_discover_device_switch_info(
        self, device_id: str, z2m_base: str
    ) -> tuple[str, str, str | None, str | None, list[str]]:
        """Auto-discover a physical switch's MQTT topic / event entity & supported actions."""
        dev_reg = dr.async_get(self.hass)
        ent_reg = er.async_get(self.hass)
        device = dev_reg.async_get(device_id)
        device_label = (
            (device.name_by_user or device.name or device_id)
            if device is not None
            else device_id
        )

        actions: list[str] = []
        mqtt_topic: str | None = None
        event_entity_id: str | None = None

        # 1. Query HA Device Triggers (works for ALL Z2M switches even without event.* entities!)
        try:
            from homeassistant.components.device_automation import (
                DeviceAutomationType,
                async_get_device_automations,
            )

            triggers_map = await async_get_device_automations(
                self.hass, DeviceAutomationType.TRIGGER, [device_id]
            )
            for trig in triggers_map.get(device_id, []):
                if trig.get("domain") == "mqtt" and trig.get("type") == "action":
                    act = str(trig.get("payload") or trig.get("subtype") or "").strip()
                    if act and act not in actions:
                        actions.append(act)
                    if not mqtt_topic and trig.get("topic"):
                        mqtt_topic = str(trig["topic"])
                elif trig.get("subtype"):
                    sub = str(trig["subtype"]).strip()
                    if sub and sub not in actions:
                        actions.append(sub)
        except Exception:  # noqa: BLE001
            pass

        # 2. Inspect entities attached to this device (e.g., Z2M event.* entities)
        for ent in er.async_entries_for_device(ent_reg, device_id):
            if ent.domain == "event" and event_entity_id is None:
                event_entity_id = ent.entity_id
                st = self.hass.states.get(ent.entity_id)
                if st is not None:
                    for et in st.attributes.get("event_types") or []:
                        et_str = str(et).strip()
                        if et_str and et_str not in actions:
                            actions.append(et_str)

        # 3. Fallback MQTT topic from Z2M device identifier / name
        if mqtt_topic is None and device is not None:
            is_z2m = any(
                dom == "mqtt" and str(ident).startswith("zigbee2mqtt_")
                for dom, ident in device.identifiers
            )
            if is_z2m and device.name:
                mqtt_topic = f"{z2m_base}/{device.name}/action"

        if mqtt_topic:
            resolved_source = INPUT_SOURCE_MQTT
        elif event_entity_id:
            resolved_source = INPUT_SOURCE_EVENT
        else:
            resolved_source = INPUT_SOURCE_MQTT
            mqtt_topic = f"{z2m_base}/{device_label}/action"

        return device_label, resolved_source, mqtt_topic, event_entity_id, actions

    async def async_step_add_switch_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 2 (Device mode): Pick a physical switch/remote device to auto-discover actions."""
        assert self._pending_switch_room_id is not None

        if user_input is not None:
            device_id = str(user_input[CONF_SWITCH_DEVICE_ID])
            z2m_base = str(
                self._merged_settings().get(CONF_Z2M_BASE_TOPIC, DEFAULT_Z2M_BASE_TOPIC)
            )
            (
                label,
                resolved_source,
                mqtt_topic,
                event_entity_id,
                actions,
            ) = await self._async_discover_device_switch_info(device_id, z2m_base)

            self._pending_switch_device_label = label
            self._pending_switch_resolved_source = resolved_source
            self._pending_switch_resolved_topic = mqtt_topic
            self._pending_switch_resolved_entity = event_entity_id
            self._pending_switch_actions = actions
            return await self.async_step_add_switch_action_rule()

        schema = vol.Schema(
            {
                vol.Required(CONF_SWITCH_DEVICE_ID): selector.DeviceSelector(
                    selector.DeviceSelectorConfig()
                )
            }
        )
        return self.async_show_form(
            step_id="add_switch_device",
            data_schema=schema,
        )

    async def async_step_add_switch_action_rule(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 3 (Device mode): Map one discovered button action -> ZoneLight intent -> target."""
        assert self._pending_switch_room_id is not None
        opts = self._current_options_copy()
        room_id = self._pending_switch_room_id

        if user_input is not None:
            action_name = str(user_input[CONF_SWITCH_ACTION]).strip().lower()
            intent = str(user_input[CONF_SWITCH_INTENT])
            target_light = (
                str(user_input.get(CONF_TARGET_LIGHT_ENTITY_ID, "")).strip() or None
            )
            mqtt_topic = (
                str(user_input.get(CONF_SWITCH_MQTT_TOPIC, "")).strip()
                or self._pending_switch_resolved_topic
            )
            sw_entity = self._pending_switch_resolved_entity
            source_type = self._pending_switch_resolved_source

            existing_sw_ids = {s.get(CONF_SWITCH_ID) for s in opts[CONF_SWITCHES]} | {
                s.get(CONF_SWITCH_ID) for s in self._pending_switch_rules
            }
            base_sw_id = _slugify(
                f"{room_id}_{self._pending_switch_device_label}_{action_name}"
            )
            sw_id = base_sw_id
            suffix = 2
            while sw_id in existing_sw_ids:
                sw_id = f"{base_sw_id}_{suffix}"
                suffix += 1

            self._pending_switch_rules.append(
                {
                    CONF_SWITCH_ID: sw_id,
                    CONF_ROOM_ID: room_id,
                    CONF_SWITCH_SOURCE_TYPE: source_type,
                    CONF_SWITCH_ENTITY_ID: (
                        sw_entity if source_type == INPUT_SOURCE_EVENT else None
                    ),
                    CONF_SWITCH_MQTT_TOPIC: (
                        mqtt_topic if source_type == INPUT_SOURCE_MQTT else None
                    ),
                    CONF_TARGET_LIGHT_ENTITY_ID: target_light,
                    CONF_EVENT_MAP: {action_name: intent},
                    CONF_STRICT_EVENT_MAP: True,
                }
            )

            if bool(user_input.get(CONF_SWITCH_ADD_ANOTHER, False)):
                return await self.async_step_add_switch_action_rule()

            opts[CONF_SWITCHES].extend(self._pending_switch_rules)
            self._pending_switch_rules = []
            self._pending_switch_room_id = None
            self._pending_switch_source_type = None
            return self.async_create_entry(title="", data=opts)

        action_choices = self._pending_switch_actions or [
            "single",
            "double",
            "triple",
            "hold",
            "single_left",
            "double_left",
            "single_right",
            "double_right",
            "on",
            "off",
        ]
        # Exclude actions already mapped in this session from the default suggestion
        mapped_so_far = {
            next(iter(r[CONF_EVENT_MAP].keys()), "") for r in self._pending_switch_rules
        }
        default_action = next(
            (a for a in action_choices if a not in mapped_so_far), action_choices[0]
        )

        room_lights = [
            lt for lt in opts[CONF_LIGHTS] if lt.get(CONF_ROOM_ID) == room_id
        ]
        target_options = [
            selector.SelectOptionDict(value="", label="Entire Room (default)")
        ] + [
            selector.SelectOptionDict(
                value=lt[CONF_ENTITY_ID],
                label=f"{lt.get(CONF_LIGHT_NAME, lt[CONF_ENTITY_ID])} ({lt[CONF_ENTITY_ID]})",
            )
            for lt in room_lights
        ]

        fields: dict[Any, Any] = {
            vol.Required(
                CONF_SWITCH_ACTION, default=default_action
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=action_choices,
                    custom_value=True,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required(
                CONF_SWITCH_INTENT, default=INTENT_TOGGLE
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        INTENT_TOGGLE,
                        INTENT_TURN_ON,
                        INTENT_TURN_OFF,
                        INTENT_NEXT_PHASE,
                        INTENT_PREV_PHASE,
                        INTENT_FORCE_DAY,
                        INTENT_RESET_OVERRIDE,
                        INTENT_BRIGHTEN,
                        INTENT_DIM,
                        INTENT_DIM_UP_START,
                        INTENT_DIM_DOWN_START,
                        INTENT_DIM_TOGGLE_START,
                        INTENT_DIM_STOP,
                        INTENT_SET_BRIGHTNESS,
                    ],
                    translation_key="switch_intent",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Optional(
                CONF_TARGET_LIGHT_ENTITY_ID, default=""
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=target_options,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
        }
        if self._pending_switch_resolved_source == INPUT_SOURCE_MQTT:
            fields[
                vol.Optional(
                    CONF_SWITCH_MQTT_TOPIC,
                    default=self._pending_switch_resolved_topic or "",
                )
            ] = str
        fields[vol.Optional(CONF_SWITCH_ADD_ANOTHER, default=False)] = bool

        return self.async_show_form(
            step_id="add_switch_action_rule",
            data_schema=vol.Schema(fields),
            description_placeholders={
                "device_name": self._pending_switch_device_label,
                "discovered_count": str(len(self._pending_switch_actions)),
                "rules_added": str(len(self._pending_switch_rules)),
            },
        )

    async def async_step_add_switch_details(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 2: Show only the relevant Entity Selector or MQTT topic + room lights."""
        assert self._pending_switch_room_id is not None
        assert self._pending_switch_source_type is not None

        opts = self._current_options_copy()
        room_id = self._pending_switch_room_id
        source_type = self._pending_switch_source_type

        if user_input is not None:
            sw_entity = str(user_input.get(CONF_SWITCH_ENTITY_ID, "")).strip() or None
            mqtt_topic = str(user_input.get(CONF_SWITCH_MQTT_TOPIC, "")).strip() or None
            target_light = (
                str(user_input.get(CONF_TARGET_LIGHT_ENTITY_ID, "")).strip() or None
            )
            base_sw_id = _slugify(
                f"{room_id}_{sw_entity or mqtt_topic or len(opts[CONF_SWITCHES])}"
            )
            existing_sw_ids = {s.get(CONF_SWITCH_ID) for s in opts[CONF_SWITCHES]}
            sw_id = base_sw_id
            suffix = 2
            while sw_id in existing_sw_ids:
                sw_id = f"{base_sw_id}_{suffix}"
                suffix += 1
            event_map: dict[str, str] = {}
            if user_input.get(CONF_SINGLE_INTENT):
                event_map["single"] = str(user_input[CONF_SINGLE_INTENT])
            if user_input.get(CONF_DOUBLE_INTENT):
                event_map["double"] = str(user_input[CONF_DOUBLE_INTENT])
            if user_input.get(CONF_HOLD_INTENT):
                event_map["hold"] = str(user_input[CONF_HOLD_INTENT])
            opts[CONF_SWITCHES].append(
                {
                    CONF_SWITCH_ID: sw_id,
                    CONF_ROOM_ID: room_id,
                    CONF_SWITCH_SOURCE_TYPE: source_type,
                    CONF_SWITCH_ENTITY_ID: sw_entity,
                    CONF_SWITCH_MQTT_TOPIC: mqtt_topic,
                    CONF_TARGET_LIGHT_ENTITY_ID: target_light,
                    CONF_EVENT_MAP: event_map,
                }
            )
            self._pending_switch_room_id = None
            self._pending_switch_source_type = None
            return self.async_create_entry(title="", data=opts)

        fields: dict[Any, Any] = {}
        if source_type == INPUT_SOURCE_MQTT:
            fields[vol.Required(CONF_SWITCH_MQTT_TOPIC)] = str
        elif source_type == INPUT_SOURCE_EVENT:
            fields[vol.Required(CONF_SWITCH_ENTITY_ID)] = selector.EntitySelector(
                selector.EntitySelectorConfig(domain="event")
            )
        else:
            fields[vol.Required(CONF_SWITCH_ENTITY_ID)] = selector.EntitySelector(
                selector.EntitySelectorConfig(
                    domain=["sensor", "binary_sensor", "input_select", "input_boolean"]
                )
            )

        # Target light dropdown: empty = entire room, or specific light in this room
        room_lights = [
            lt for lt in opts[CONF_LIGHTS] if lt.get(CONF_ROOM_ID) == room_id
        ]
        target_options = [
            selector.SelectOptionDict(value="", label="Entire Room (default)")
        ] + [
            selector.SelectOptionDict(
                value=lt[CONF_ENTITY_ID],
                label=f"{lt.get(CONF_LIGHT_NAME, lt[CONF_ENTITY_ID])} ({lt[CONF_ENTITY_ID]})",
            )
            for lt in room_lights
        ]
        fields[vol.Optional(CONF_TARGET_LIGHT_ENTITY_ID, default="")] = (
            selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=target_options,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )
        )
        intent_selector = selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=[
                    INTENT_TOGGLE,
                    INTENT_NEXT_PHASE,
                    INTENT_PREV_PHASE,
                    INTENT_FORCE_DAY,
                    INTENT_BRIGHTEN,
                    INTENT_DIM,
                    INTENT_DIM_UP_START,
                    INTENT_DIM_DOWN_START,
                    INTENT_DIM_TOGGLE_START,
                    INTENT_DIM_STOP,
                    INTENT_SET_BRIGHTNESS,
                ],
                translation_key="switch_intent",
                mode=selector.SelectSelectorMode.DROPDOWN,
            )
        )
        fields[vol.Optional(CONF_SINGLE_INTENT, default=INTENT_TOGGLE)] = intent_selector
        fields[vol.Optional(CONF_DOUBLE_INTENT, default=INTENT_NEXT_PHASE)] = intent_selector
        fields[vol.Optional(CONF_HOLD_INTENT, default=INTENT_FORCE_DAY)] = intent_selector

        return self.async_show_form(
            step_id="add_switch_details",
            data_schema=vol.Schema(fields),
        )

    # ------------------------------------------------------------------
    # Configure Phase Defaults & Fixed / Hybrid Schedules
    # ------------------------------------------------------------------

    async def async_step_configure_phases(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 1: Choose a registered phase to customize its default brightness & Kelvin."""
        registry = self._get_phase_registry()
        if user_input is not None:
            self._editing_phase_id = str(user_input["phase_id"])
            return await self.async_step_edit_phase()

        phase_options = [
            selector.SelectOptionDict(
                value=p.phase_id,
                label=(
                    f"{p.name} ({p.default_brightness_pct}%, {p.default_color_temp_kelvin} K"
                    + (", RGB" if p.default_hs_color is not None else "")
                    + ")"
                ),
            )
            for p in registry.ordered_phases()
        ]
        return self.async_show_form(
            step_id="configure_phases",
            data_schema=vol.Schema(
                {
                    vol.Required("phase_id"): selector.SelectSelector(
                        selector.SelectSelectorConfig(options=phase_options)
                    )
                }
            ),
        )

    async def async_step_edit_phase(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 2: Edit default brightness (%) and color temperature (K) for the chosen phase."""
        assert self._editing_phase_id is not None
        registry = self._get_phase_registry()
        phase = registry.get(self._editing_phase_id)

        if user_input is not None:
            opts = self._current_options_copy()
            updated_phases: list[dict[str, Any]] = []
            for p in registry.ordered_phases():
                is_target = p.phase_id == phase.phase_id
                entry_dict: dict[str, Any] = {
                    "phase_id": p.phase_id,
                    "z2m_scene_id": p.z2m_scene_id,
                    "name": p.name,
                    "default_brightness_pct": (
                        int(user_input["default_brightness_pct"])
                        if is_target
                        else p.default_brightness_pct
                    ),
                    "default_color_temp_kelvin": (
                        int(user_input["default_color_temp_kelvin"])
                        if is_target
                        else p.default_color_temp_kelvin
                    ),
                }
                if is_target:
                    use_rgb = bool(user_input.get("use_custom_rgb", False))
                    raw_rgb = user_input.get("default_rgb_color")
                    if (
                        use_rgb
                        and isinstance(raw_rgb, (list, tuple))
                        and len(raw_rgb) == 3
                    ):
                        h, s = color_RGB_to_hs(
                            float(raw_rgb[0]), float(raw_rgb[1]), float(raw_rgb[2])
                        )
                        entry_dict["default_hs_color"] = [round(h, 1), round(s, 1)]
                elif p.default_hs_color is not None:
                    entry_dict["default_hs_color"] = list(p.default_hs_color)
                updated_phases.append(entry_dict)
            opts[CONF_PHASES] = updated_phases
            self._editing_phase_id = None
            return self.async_create_entry(title="", data=opts)

        if phase.default_hs_color is not None:
            default_rgb = list(color_hs_to_RGB(*phase.default_hs_color))
        else:
            default_rgb = [
                round(c) for c in color_temperature_to_rgb(phase.default_color_temp_kelvin)
            ]

        schema = vol.Schema(
            {
                vol.Required(
                    "default_brightness_pct", default=phase.default_brightness_pct
                ): vol.All(vol.Coerce(int), vol.Range(min=1, max=100)),
                vol.Required(
                    "default_color_temp_kelvin", default=phase.default_color_temp_kelvin
                ): vol.All(vol.Coerce(int), vol.Range(min=1800, max=6500)),
                vol.Optional(
                    "use_custom_rgb", default=phase.default_hs_color is not None
                ): bool,
                vol.Optional(
                    "default_rgb_color", default=default_rgb
                ): selector.ColorRGBSelector(),
            }
        )
        return self.async_show_form(
            step_id="edit_phase",
            data_schema=schema,
            description_placeholders={"phase_name": f"{phase.name} ({phase.phase_id})"},
        )

    async def async_step_configure_schedule(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure Hybrid bounds or Fixed weekday/weekend schedule times."""
        merged = self._merged_settings()
        provider_type = str(merged.get(CONF_TIME_PROVIDER, DEFAULT_TIME_PROVIDER))

        if provider_type == TIME_PROVIDER_HYBRID:
            current_bounds = dict(merged.get(CONF_HYBRID_BOUNDS) or {})
            if user_input is not None:
                opts = self._current_options_copy()
                opts[CONF_HYBRID_BOUNDS] = {k: str(v) for k, v in user_input.items()}
                return self.async_create_entry(title="", data=opts)

            time_sel = selector.TimeSelector()
            schema = vol.Schema(
                {
                    vol.Required(
                        "earliest_day_start",
                        default=current_bounds.get("earliest_day_start", "06:00:00"),
                    ): time_sel,
                    vol.Required(
                        "latest_day_start",
                        default=current_bounds.get("latest_day_start", "08:30:00"),
                    ): time_sel,
                    vol.Required(
                        "earliest_evening_start",
                        default=current_bounds.get("earliest_evening_start", "17:00:00"),
                    ): time_sel,
                    vol.Required(
                        "latest_evening_start",
                        default=current_bounds.get("latest_evening_start", "21:30:00"),
                    ): time_sel,
                    vol.Required(
                        "night_start",
                        default=current_bounds.get("night_start", "22:30:00"),
                    ): time_sel,
                }
            )
            return self.async_show_form(step_id="configure_schedule", data_schema=schema)

        # Fixed schedule (weekday & weekend) built dynamically from PhaseRegistry
        registry = self._get_phase_registry()
        phases = registry.ordered_phases()
        current_sched = dict(merged.get(CONF_FIXED_SCHEDULE) or {})
        wd_cur = dict(current_sched.get("weekday") or {})
        we_cur = dict(current_sched.get("weekend") or {})

        if user_input is not None:
            opts = self._current_options_copy()
            new_wd: dict[str, str] = {}
            new_we: dict[str, str] = {}
            for p in phases:
                new_wd[p.phase_id] = str(user_input[f"weekday_{p.phase_id}"])
                new_we[p.phase_id] = str(user_input[f"weekend_{p.phase_id}"])
            opts[CONF_FIXED_SCHEDULE] = {"weekday": new_wd, "weekend": new_we}
            return self.async_create_entry(title="", data=opts)

        time_sel = selector.TimeSelector()
        fields: dict[Any, Any] = {}
        count = max(1, len(phases))
        for idx, p in enumerate(phases):
            wd_min = int(6 * 60 + idx * (17 * 60 / count)) % (24 * 60)
            we_min = int(8 * 60 + idx * (15 * 60 / count)) % (24 * 60)
            wd_def = wd_cur.get(
                p.phase_id, f"{wd_min // 60:02d}:{wd_min % 60:02d}:00"
            )
            we_def = we_cur.get(
                p.phase_id, f"{we_min // 60:02d}:{we_min % 60:02d}:00"
            )
            fields[vol.Required(f"weekday_{p.phase_id}", default=wd_def)] = time_sel
            fields[vol.Required(f"weekend_{p.phase_id}", default=we_def)] = time_sel

        return self.async_show_form(
            step_id="configure_schedule", data_schema=vol.Schema(fields)
        )

    # ------------------------------------------------------------------
    # Manage / Edit / Delete Rooms, Proxy Lights & Switches (with Registry Cleanup)
    # ------------------------------------------------------------------

    async def async_step_manage_items(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Sub-menu for editing or removing configured Rooms, Proxy Lights, or Switches."""
        del user_input
        return self.async_show_menu(
            step_id="manage_items",
            menu_options=[
                "edit_light",
                "manage_switches",
                "delete_room",
                "delete_light",
            ],
        )

    async def async_step_edit_light(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 1: Pick an existing Proxy Light to edit."""
        opts = self._current_options_copy()
        lights: list[dict[str, Any]] = opts[CONF_LIGHTS]
        if not lights:
            return self.async_show_form(
                step_id="edit_light",
                data_schema=vol.Schema({}),
                errors={"base": "no_lights"},
            )

        if user_input is not None:
            self._editing_light_entity_id = str(user_input[CONF_ENTITY_ID])
            return await self.async_step_edit_light_form()

        light_options = [
            selector.SelectOptionDict(
                value=lt[CONF_ENTITY_ID],
                label=f"{lt.get(CONF_LIGHT_NAME, lt[CONF_ENTITY_ID])} ({lt[CONF_ENTITY_ID]})",
            )
            for lt in lights
        ]
        return self.async_show_form(
            step_id="edit_light",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ENTITY_ID): selector.SelectSelector(
                        selector.SelectSelectorConfig(options=light_options)
                    )
                }
            ),
        )

    async def async_step_edit_light_form(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 2: Edit room, name, role, driver, and capability override (pre-filled)."""
        assert self._editing_light_entity_id is not None
        opts = self._current_options_copy()
        rooms: list[dict[str, Any]] = opts[CONF_ROOMS]
        existing = next(
            (
                lt
                for lt in opts[CONF_LIGHTS]
                if lt.get(CONF_ENTITY_ID) == self._editing_light_entity_id
            ),
            None,
        )
        if existing is None:
            return await self.async_step_manage_items()

        if user_input is not None:
            raw_cap = str(user_input.get(CONF_CAPABILITY_OVERRIDE, "auto")).strip()
            cap_override = None if raw_cap in {"", "auto"} else raw_cap
            driver_type = str(user_input[CONF_DRIVER_TYPE])
            light_role = str(user_input[CONF_LIGHT_ROLE])
            draft = dict(existing)
            draft[CONF_ROOM_ID] = str(user_input[CONF_ROOM_ID])
            draft[CONF_LIGHT_NAME] = (
                str(user_input.get(CONF_LIGHT_NAME, "")).strip()
                or str(existing[CONF_LIGHT_NAME])
            )
            draft[CONF_LIGHT_ROLE] = light_role
            draft[CONF_DRIVER_TYPE] = driver_type
            draft[CONF_CAPABILITY_OVERRIDE] = cap_override

            self._editing_light_entity_id = None
            if driver_type == DRIVER_SCENE or light_role == LIGHT_ROLE_ZONE_GROUP:
                self._pending_light = draft
                return await self.async_step_add_light_details()

            draft[CONF_MEMBER_ENTITY_IDS] = []
            opts[CONF_LIGHTS] = [
                lt
                for lt in opts[CONF_LIGHTS]
                if lt.get(CONF_ENTITY_ID) != draft[CONF_ENTITY_ID]
            ]
            opts[CONF_LIGHTS].append(draft)
            return self.async_create_entry(title="", data=opts)

        room_options = [
            selector.SelectOptionDict(value=r[CONF_ROOM_ID], label=r[CONF_ROOM_NAME])
            for r in rooms
        ]
        cur_role = str(existing.get(CONF_LIGHT_ROLE, DEFAULT_LIGHT_ROLE))
        if cur_role == LIGHT_ROLE_LEGACY_GROUP:
            cur_role = LIGHT_ROLE_ZONE_GROUP
        cur_cap = existing.get(CONF_CAPABILITY_OVERRIDE) or "auto"

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_ROOM_ID, default=str(existing[CONF_ROOM_ID])
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(options=room_options)
                ),
                vol.Optional(
                    CONF_LIGHT_NAME, default=str(existing.get(CONF_LIGHT_NAME, ""))
                ): str,
                vol.Required(
                    CONF_LIGHT_ROLE, default=cur_role
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            LIGHT_ROLE_INDIVIDUAL,
                            LIGHT_ROLE_FIXTURE_GROUP,
                            LIGHT_ROLE_ZONE_GROUP,
                        ],
                        translation_key="light_role",
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Required(
                    CONF_DRIVER_TYPE,
                    default=str(existing.get(CONF_DRIVER_TYPE, DRIVER_PARAMETER)),
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[DRIVER_PARAMETER, DRIVER_SCENE],
                        translation_key="driver_type",
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Optional(
                    CONF_CAPABILITY_OVERRIDE, default=cur_cap
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            "auto",
                            CAPABILITY_ONOFF,
                            CAPABILITY_BRIGHTNESS,
                            CAPABILITY_COLOR_TEMP,
                            CAPABILITY_COLOR,
                        ],
                        translation_key="capability_override",
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
            }
        )
        return self.async_show_form(
            step_id="edit_light_form",
            data_schema=schema,
            description_placeholders={"light_name": str(existing.get(CONF_LIGHT_NAME, ""))},
        )

    async def async_step_delete_room(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Delete a Room and clean up all its orphaned entities and HA device."""
        opts = self._current_options_copy()
        rooms: list[dict[str, Any]] = opts[CONF_ROOMS]
        if not rooms:
            return self.async_show_form(
                step_id="delete_room",
                data_schema=vol.Schema({}),
                errors={"base": "no_rooms"},
            )

        if user_input is not None:
            target_room_id = str(user_input[CONF_ROOM_ID])
            removed_lights = [
                str(lt[CONF_ENTITY_ID])
                for lt in opts[CONF_LIGHTS]
                if lt.get(CONF_ROOM_ID) == target_room_id
            ]
            opts[CONF_ROOMS] = [
                r for r in rooms if r.get(CONF_ROOM_ID) != target_room_id
            ]
            opts[CONF_LIGHTS] = [
                lt for lt in opts[CONF_LIGHTS] if lt.get(CONF_ROOM_ID) != target_room_id
            ]
            opts[CONF_SWITCHES] = [
                sw for sw in opts[CONF_SWITCHES] if sw.get(CONF_ROOM_ID) != target_room_id
            ]
            self._remove_room_from_registries(target_room_id, removed_lights)
            return self.async_create_entry(title="", data=opts)

        room_options = [
            selector.SelectOptionDict(
                value=r[CONF_ROOM_ID],
                label=f"{r[CONF_ROOM_NAME]} ({r[CONF_ROOM_ID]})",
            )
            for r in rooms
        ]
        return self.async_show_form(
            step_id="delete_room",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ROOM_ID): selector.SelectSelector(
                        selector.SelectSelectorConfig(options=room_options)
                    )
                }
            ),
        )

    async def async_step_delete_light(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Delete a Proxy Light and remove its orphaned entity from Entity Registry."""
        opts = self._current_options_copy()
        lights: list[dict[str, Any]] = opts[CONF_LIGHTS]
        if not lights:
            return self.async_show_form(
                step_id="delete_light",
                data_schema=vol.Schema({}),
                errors={"base": "no_lights"},
            )

        if user_input is not None:
            target_eid = str(user_input[CONF_ENTITY_ID])
            opts[CONF_LIGHTS] = [
                lt for lt in lights if lt.get(CONF_ENTITY_ID) != target_eid
            ]
            # Clear any switch targeting this deleted light so it falls back to room toggle
            for sw in opts[CONF_SWITCHES]:
                if sw.get(CONF_TARGET_LIGHT_ENTITY_ID) == target_eid:
                    sw[CONF_TARGET_LIGHT_ENTITY_ID] = None
            self._remove_proxy_entity_from_registry(target_eid)
            return self.async_create_entry(title="", data=opts)

        light_options = [
            selector.SelectOptionDict(
                value=lt[CONF_ENTITY_ID],
                label=f"{lt.get(CONF_LIGHT_NAME, lt[CONF_ENTITY_ID])} ({lt[CONF_ENTITY_ID]})",
            )
            for lt in lights
        ]
        return self.async_show_form(
            step_id="delete_light",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ENTITY_ID): selector.SelectSelector(
                        selector.SelectSelectorConfig(options=light_options)
                    )
                }
            ),
        )

    async def async_step_delete_switch(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Delete a configured Physical Switch Adapter."""
        opts = self._current_options_copy()
        switches: list[dict[str, Any]] = opts[CONF_SWITCHES]
        if not switches:
            return self.async_show_form(
                step_id="delete_switch",
                data_schema=vol.Schema({}),
                errors={"base": "no_switches"},
            )

        if user_input is not None:
            target_sw_id = str(user_input[CONF_SWITCH_ID])
            opts[CONF_SWITCHES] = [
                sw for sw in switches if sw.get(CONF_SWITCH_ID) != target_sw_id
            ]
            return self.async_create_entry(title="", data=opts)

        sw_options = []
        for sw in switches:
            ev_map = sw.get(CONF_EVENT_MAP) or {}
            map_str = ", ".join(f"{k}→{v}" for k, v in ev_map.items())
            src = (
                sw.get(CONF_SWITCH_ENTITY_ID)
                or sw.get(CONF_SWITCH_MQTT_TOPIC)
                or sw[CONF_SWITCH_SOURCE_TYPE]
            )
            label = f"{sw[CONF_SWITCH_ID]} ({src})" + (f" [{map_str}]" if map_str else "")
            sw_options.append(
                selector.SelectOptionDict(value=sw[CONF_SWITCH_ID], label=label)
            )
        return self.async_show_form(
            step_id="delete_switch",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_SWITCH_ID): selector.SelectSelector(
                        selector.SelectSelectorConfig(options=sw_options)
                    )
                }
            ),
        )

    def _group_switches_by_device(
        self, opts: dict[str, Any]
    ) -> dict[str, dict[str, Any]]:
        """Group flat SwitchConfig entries by (room_id, mqtt_topic / entity_id) for clean UI."""
        room_names = {
            r[CONF_ROOM_ID]: r.get(CONF_ROOM_NAME, r[CONF_ROOM_ID])
            for r in opts[CONF_ROOMS]
        }
        light_names = {
            lt[CONF_ENTITY_ID]: lt.get(CONF_LIGHT_NAME, lt[CONF_ENTITY_ID])
            for lt in opts[CONF_LIGHTS]
        }
        z2m_base = str(
            self._merged_settings().get(CONF_Z2M_BASE_TOPIC, DEFAULT_Z2M_BASE_TOPIC)
        ).strip("/")

        groups: dict[str, dict[str, Any]] = {}
        for sw in opts[CONF_SWITCHES]:
            room_id = str(sw.get(CONF_ROOM_ID, ""))
            room_name = room_names.get(room_id, room_id)
            mqtt_topic = sw.get(CONF_SWITCH_MQTT_TOPIC)
            ent_id = sw.get(CONF_SWITCH_ENTITY_ID)
            src_key = str(mqtt_topic or ent_id or sw.get(CONF_SWITCH_ID, ""))
            group_key = f"{room_id}|{src_key}"

            if mqtt_topic:
                clean = str(mqtt_topic)
                if clean.startswith(f"{z2m_base}/"):
                    clean = clean[len(z2m_base) + 1 :]
                if clean.endswith("/action"):
                    clean = clean[: -len("/action")]
                dev_name = clean
            elif ent_id:
                st = self.hass.states.get(str(ent_id))
                dev_name = (
                    str(st.attributes.get("friendly_name"))
                    if st is not None and st.attributes.get("friendly_name")
                    else str(ent_id)
                )
            else:
                dev_name = str(sw.get(CONF_SWITCH_ID, ""))

            grp = groups.setdefault(
                group_key,
                {
                    "room_id": room_id,
                    "room_name": room_name,
                    "device_name": dev_name,
                    "source_type": str(sw.get(CONF_SWITCH_SOURCE_TYPE, INPUT_SOURCE_MQTT)),
                    "mqtt_topic": mqtt_topic,
                    "entity_id": ent_id,
                    "rules": [],
                },
            )
            ev_map = sw.get(CONF_EVENT_MAP) or {}
            map_str = ", ".join(f"{k} → {v}" for k, v in ev_map.items()) or str(
                sw.get(CONF_SWITCH_ID, "")
            )
            target_eid = sw.get(CONF_TARGET_LIGHT_ENTITY_ID)
            target_label = (
                light_names.get(target_eid, target_eid)
                if target_eid
                else "Entire Room"
            )
            grp["rules"].append(
                {
                    "switch_id": str(sw[CONF_SWITCH_ID]),
                    "summary": f"{map_str} ({target_label})",
                    "raw": sw,
                }
            )
        return groups

    async def async_step_manage_switches(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 1: Pick a physical switch/remote grouped by (Room › Device)."""
        opts = self._current_options_copy()
        groups = self._group_switches_by_device(opts)
        if not groups:
            return self.async_show_form(
                step_id="manage_switches",
                data_schema=vol.Schema({}),
                errors={"base": "no_switches"},
            )

        if user_input is not None:
            self._managing_switch_group = str(user_input["switch_group"])
            return await self.async_step_manage_switch_group()

        group_options = [
            selector.SelectOptionDict(
                value=gkey,
                label=f"{g['room_name']} › {g['device_name']} ({len(g['rules'])})",
            )
            for gkey, g in groups.items()
        ]
        return self.async_show_form(
            step_id="manage_switches",
            data_schema=vol.Schema(
                {
                    vol.Required("switch_group"): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=group_options,
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
        )

    async def async_step_manage_switch_group(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 2: Show rules of one physical switch and choose edit / add / delete."""
        opts = self._current_options_copy()
        groups = self._group_switches_by_device(opts)
        grp = groups.get(self._managing_switch_group or "")
        if grp is None:
            return await self.async_step_manage_switches()

        if user_input is not None:
            action = str(user_input["manage_action"])
            if action == "delete_device":
                ids_to_remove = {r["switch_id"] for r in grp["rules"]}
                opts[CONF_SWITCHES] = [
                    sw
                    for sw in opts[CONF_SWITCHES]
                    if sw.get(CONF_SWITCH_ID) not in ids_to_remove
                ]
                self._managing_switch_group = None
                return self.async_create_entry(title="", data=opts)
            if action == "delete_rules":
                return await self.async_step_delete_switch_rules()
            if action == "edit_rule":
                if len(grp["rules"]) == 1:
                    self._editing_switch_id = grp["rules"][0]["switch_id"]
                    return await self.async_step_edit_switch_rule_form()
                return await self.async_step_edit_switch_rule_select()
            if action == "add_rule":
                self._pending_switch_room_id = grp["room_id"]
                self._pending_switch_source_type = INPUT_SOURCE_DEVICE
                self._pending_switch_device_label = grp["device_name"]
                self._pending_switch_resolved_source = grp["source_type"]
                self._pending_switch_resolved_topic = grp["mqtt_topic"]
                self._pending_switch_resolved_entity = grp["entity_id"]
                self._pending_switch_actions = []
                self._pending_switch_rules = []
                return await self.async_step_add_switch_action_rule()

        rules_summary = "\n".join(f"• {r['summary']}" for r in grp["rules"])
        return self.async_show_form(
            step_id="manage_switch_group",
            data_schema=vol.Schema(
                {
                    vol.Required("manage_action", default="edit_rule"): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                "edit_rule",
                                "add_rule",
                                "delete_rules",
                                "delete_device",
                            ],
                            translation_key="manage_switch_action",
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
            description_placeholders={
                "device_label": f"{grp['room_name']} › {grp['device_name']}",
                "rules_summary": rules_summary,
            },
        )

    async def async_step_edit_switch_rule_select(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick which button rule on this switch to edit."""
        opts = self._current_options_copy()
        grp = self._group_switches_by_device(opts).get(self._managing_switch_group or "")
        if grp is None:
            return await self.async_step_manage_switches()

        if user_input is not None:
            self._editing_switch_id = str(user_input[CONF_SWITCH_ID])
            return await self.async_step_edit_switch_rule_form()

        rule_options = [
            selector.SelectOptionDict(value=r["switch_id"], label=r["summary"])
            for r in grp["rules"]
        ]
        return self.async_show_form(
            step_id="edit_switch_rule_select",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_SWITCH_ID): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=rule_options,
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
            description_placeholders={
                "device_label": f"{grp['room_name']} › {grp['device_name']}",
            },
        )

    async def async_step_edit_switch_rule_form(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit button action, ZoneLight intent, and target light of a single switch rule."""
        opts = self._current_options_copy()
        sw = next(
            (
                item
                for item in opts[CONF_SWITCHES]
                if item.get(CONF_SWITCH_ID) == self._editing_switch_id
            ),
            None,
        )
        if sw is None:
            return await self.async_step_manage_switches()

        room_id = str(sw.get(CONF_ROOM_ID, ""))
        ev_map = sw.get(CONF_EVENT_MAP) or {}
        cur_action, cur_intent = (
            next(iter(ev_map.items())) if ev_map else ("single", INTENT_TOGGLE)
        )

        if user_input is not None:
            new_action = str(user_input[CONF_SWITCH_ACTION]).strip().lower() or cur_action
            new_intent = str(user_input[CONF_SWITCH_INTENT])
            new_target = (
                str(user_input.get(CONF_TARGET_LIGHT_ENTITY_ID, "")).strip() or None
            )
            sw[CONF_EVENT_MAP] = {new_action: new_intent}
            sw[CONF_TARGET_LIGHT_ENTITY_ID] = new_target
            self._editing_switch_id = None
            self._managing_switch_group = None
            return self.async_create_entry(title="", data=opts)

        room_lights = [
            lt for lt in opts[CONF_LIGHTS] if lt.get(CONF_ROOM_ID) == room_id
        ]
        target_options = [
            selector.SelectOptionDict(value="", label="Entire Room (default)")
        ] + [
            selector.SelectOptionDict(
                value=lt[CONF_ENTITY_ID],
                label=f"{lt.get(CONF_LIGHT_NAME, lt[CONF_ENTITY_ID])} ({lt[CONF_ENTITY_ID]})",
            )
            for lt in room_lights
        ]
        cur_target = str(sw.get(CONF_TARGET_LIGHT_ENTITY_ID) or "")
        valid_targets = {opt["value"] for opt in target_options}
        if cur_target not in valid_targets:
            cur_target = ""

        return self.async_show_form(
            step_id="edit_switch_rule_form",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_SWITCH_ACTION, default=cur_action): str,
                    vol.Required(
                        CONF_SWITCH_INTENT, default=cur_intent
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                INTENT_TOGGLE,
                                INTENT_TURN_ON,
                                INTENT_TURN_OFF,
                                INTENT_NEXT_PHASE,
                                INTENT_PREV_PHASE,
                                INTENT_FORCE_DAY,
                                INTENT_RESET_OVERRIDE,
                                INTENT_BRIGHTEN,
                                INTENT_DIM,
                                INTENT_DIM_UP_START,
                                INTENT_DIM_DOWN_START,
                                INTENT_DIM_TOGGLE_START,
                                INTENT_DIM_STOP,
                                INTENT_SET_BRIGHTNESS,
                            ],
                            translation_key="switch_intent",
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    vol.Optional(
                        CONF_TARGET_LIGHT_ENTITY_ID, default=cur_target
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=target_options,
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    ),
                }
            ),
        )

    async def async_step_delete_switch_rules(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Multi-select deletion of one or more rules on the selected physical switch."""
        opts = self._current_options_copy()
        grp = self._group_switches_by_device(opts).get(self._managing_switch_group or "")
        if grp is None:
            return await self.async_step_manage_switches()

        if user_input is not None:
            raw_ids = user_input.get(CONF_SWITCH_ID) or []
            ids_to_remove = (
                {str(x) for x in raw_ids}
                if isinstance(raw_ids, list)
                else {str(raw_ids)}
            )
            opts[CONF_SWITCHES] = [
                sw
                for sw in opts[CONF_SWITCHES]
                if sw.get(CONF_SWITCH_ID) not in ids_to_remove
            ]
            self._managing_switch_group = None
            return self.async_create_entry(title="", data=opts)

        rule_options = [
            selector.SelectOptionDict(value=r["switch_id"], label=r["summary"])
            for r in grp["rules"]
        ]
        return self.async_show_form(
            step_id="delete_switch_rules",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_SWITCH_ID): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=rule_options,
                            multiple=True,
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
            description_placeholders={
                "device_label": f"{grp['room_name']} › {grp['device_name']}",
            },
        )

    # ------------------------------------------------------------------
    # Interactive Calibration Wizard (SceneDriver Z2M + ParameterDriver software profiles)
    # ------------------------------------------------------------------

    def _snapshot_live_light_params(
        self, entity_id: str, phase: PhaseDefinition
    ) -> dict[str, Any]:
        """Read the physical bulb's live state for ParameterDriver per-phase calibration."""
        state = self.hass.states.get(entity_id)
        if state is None:
            return {
                ATTR_BRIGHTNESS: phase.default_brightness_255,
                ATTR_COLOR_TEMP_KELVIN: phase.default_color_temp_kelvin,
            }

        attrs = state.attributes
        snapshot: dict[str, Any] = {}
        raw_bri = attrs.get(ATTR_BRIGHTNESS)
        if raw_bri is not None:
            snapshot[ATTR_BRIGHTNESS] = max(1, min(255, int(raw_bri)))
        else:
            snapshot[ATTR_BRIGHTNESS] = phase.default_brightness_255

        color_mode = str(attrs.get(ATTR_COLOR_MODE) or "")
        if color_mode == ColorMode.COLOR_TEMP and attrs.get(ATTR_COLOR_TEMP_KELVIN) is not None:
            snapshot[ATTR_COLOR_TEMP_KELVIN] = int(attrs[ATTR_COLOR_TEMP_KELVIN])
        elif attrs.get(ATTR_HS_COLOR) is not None:
            hs = attrs[ATTR_HS_COLOR]
            snapshot[ATTR_HS_COLOR] = [round(float(hs[0]), 1), round(float(hs[1]), 1)]
        elif attrs.get(ATTR_XY_COLOR) is not None:
            xy = attrs[ATTR_XY_COLOR]
            snapshot[ATTR_XY_COLOR] = [round(float(xy[0]), 4), round(float(xy[1]), 4)]
        elif attrs.get(ATTR_RGB_COLOR) is not None:
            rgb = attrs[ATTR_RGB_COLOR]
            snapshot[ATTR_RGB_COLOR] = [int(rgb[0]), int(rgb[1]), int(rgb[2])]
        elif attrs.get(ATTR_COLOR_TEMP_KELVIN) is not None:
            snapshot[ATTR_COLOR_TEMP_KELVIN] = int(attrs[ATTR_COLOR_TEMP_KELVIN])

        return snapshot

    async def async_step_calibrate_select_light(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 1 of Calibration Wizard: select 1 or more lights (e.g. a whole room)."""
        opts = self._current_options_copy()
        all_lights: list[dict[str, Any]] = opts[CONF_LIGHTS]
        errors: dict[str, str] = {}

        if not all_lights:
            return self.async_show_form(
                step_id="calibrate_select_light",
                data_schema=vol.Schema({}),
                errors={"base": "no_lights"},
            )

        if user_input is not None:
            raw_sel = user_input[CONF_ENTITY_ID]
            selected_ids = (
                [str(e) for e in raw_sel]
                if isinstance(raw_sel, list)
                else [str(raw_sel)]
            )
            targets: list[tuple[str, str, str]] = []
            results_by_eid: dict[str, dict[str, int]] = {}
            custom_by_eid: dict[str, dict[str, dict[str, Any]]] = {}

            for selected_entity_id in selected_ids:
                light_dict = next(
                    (lt for lt in all_lights if lt[CONF_ENTITY_ID] == selected_entity_id),
                    None,
                )
                driver_type = (
                    str(light_dict.get(CONF_DRIVER_TYPE, DRIVER_PARAMETER))
                    if light_dict is not None
                    else DRIVER_PARAMETER
                )
                if driver_type == DRIVER_SCENE:
                    explicit_name = (
                        light_dict.get(CONF_Z2M_FRIENDLY_NAME)
                        if light_dict is not None
                        else None
                    )
                    friendly = resolve_z2m_friendly_name(
                        self.hass, selected_entity_id, explicit_name
                    )
                    if not friendly:
                        errors["base"] = "z2m_name_missing"
                        break
                else:
                    friendly = str(
                        (light_dict or {}).get(CONF_LIGHT_NAME, selected_entity_id)
                    )

                targets.append((selected_entity_id, friendly, driver_type))
                results_by_eid[selected_entity_id] = dict(
                    (light_dict or {}).get(CONF_CALIBRATED_SCENES, {})
                )
                custom_by_eid[selected_entity_id] = copy.deepcopy(
                    dict((light_dict or {}).get(CONF_CUSTOM_PHASE_PARAMS, {}))
                )

            if not targets and not errors:
                errors["base"] = "no_lights"

            if not errors:
                registry = self._get_phase_registry()
                all_ordered = registry.ordered_phases()
                raw_phases = user_input.get("phase_ids")
                if isinstance(raw_phases, list) and raw_phases:
                    wanted = {str(pid) for pid in raw_phases}
                    selected_phases = tuple(
                        p for p in all_ordered if p.phase_id in wanted
                    )
                else:
                    selected_phases = all_ordered
                self._cal_targets = targets
                self._cal_phases = selected_phases or all_ordered
                self._cal_phase_index = 0
                self._cal_preview_sent_index = -1
                self._cal_results_by_eid = results_by_eid
                self._cal_custom_by_eid = custom_by_eid
                return await self.async_step_calibrate_phase()

        registry = self._get_phase_registry()
        phase_options = [
            selector.SelectOptionDict(
                value=p.phase_id,
                label=f"{p.name} ({p.phase_id}, ID {p.z2m_scene_id})",
            )
            for p in registry.ordered_phases()
        ]
        light_options = [
            selector.SelectOptionDict(
                value=lt[CONF_ENTITY_ID],
                label=(
                    f"{lt.get(CONF_LIGHT_NAME, lt[CONF_ENTITY_ID])} "
                    f"({lt[CONF_ENTITY_ID]}) "
                    f"[{'Z2M Scene' if lt.get(CONF_DRIVER_TYPE) == DRIVER_SCENE else 'Parameter'}]"
                ),
            )
            for lt in all_lights
        ]
        return self.async_show_form(
            step_id="calibrate_select_light",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ENTITY_ID): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=light_options,
                            multiple=True,
                        )
                    ),
                    vol.Optional(
                        "phase_ids",
                        default=[p.phase_id for p in registry.ordered_phases()],
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=phase_options,
                            multiple=True,
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    ),
                }
            ),
            errors=errors,
        )

    async def async_step_calibrate_phase(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 2..N of Calibration Wizard: calibrate all selected lights phase by phase."""
        assert self._cal_targets

        merged = self._merged_settings()
        z2m_base = str(merged.get(CONF_Z2M_BASE_TOPIC, DEFAULT_Z2M_BASE_TOPIC))
        registry = self._get_phase_registry()
        queue, _dry_run, owns_queue = self._get_queue_and_dry_run()

        try:
            if user_input is not None:
                current_phase = self._cal_phases[self._cal_phase_index]
                action = str(user_input.get("action", CALIBRATION_ACTION_CONFIRM))

                if action == CALIBRATION_ACTION_CONFIRM:
                    for eid, friendly, driver_type in self._cal_targets:
                        if driver_type == DRIVER_SCENE:
                            await async_store_z2m_scene(
                                self.hass,
                                queue,
                                friendly_name=friendly,
                                phase=current_phase,
                                z2m_base_topic=z2m_base,
                            )
                            self._cal_results_by_eid[eid][current_phase.phase_id] = (
                                current_phase.z2m_scene_id
                            )
                        else:
                            self._cal_custom_by_eid[eid][current_phase.phase_id] = (
                                self._snapshot_live_light_params(eid, current_phase)
                            )
                    await queue.wait_until_idle()

                self._cal_phase_index += 1

            # Completed all registered phases? Persist results for all calibrated lights!
            if self._cal_phase_index >= len(self._cal_phases):
                opts = self._current_options_copy()
                target_map = {eid: drv for eid, _name, drv in self._cal_targets}
                for lt in opts[CONF_LIGHTS]:
                    eid = str(lt.get(CONF_ENTITY_ID, ""))
                    if eid not in target_map:
                        continue
                    if target_map[eid] == DRIVER_SCENE:
                        lt[CONF_CALIBRATED_SCENES] = dict(self._cal_results_by_eid[eid])
                    else:
                        lt[CONF_CUSTOM_PHASE_PARAMS] = copy.deepcopy(
                            self._cal_custom_by_eid[eid]
                        )
                return self.async_create_entry(title="", data=opts)

            phase = self._cal_phases[self._cal_phase_index]

            # Send live preview: recall existing calibrated Z2M scene / saved profile if present,
            # otherwise fall back to the phase's default brightness & Kelvin.
            if self._cal_preview_sent_index != self._cal_phase_index:
                self._cal_preview_sent_index = self._cal_phase_index
                param_driver = ParameterDriver(self.hass, registry, queue)
                scene_driver = SceneDriver(
                    self.hass,
                    registry,
                    queue,
                    param_driver,
                    z2m_base_topic=z2m_base,
                )
                opts = self._current_options_copy()
                light_by_eid = {
                    str(lt.get(CONF_ENTITY_ID, "")): lt for lt in opts[CONF_LIGHTS]
                }
                preview_ctx = LightStateContext(
                    phase_id=phase.phase_id,
                    next_phase_id=registry.next_phase(phase.phase_id).phase_id,
                    progress=0.0,
                    timestamp=dt_util.now(),
                )
                for eid, friendly, drv in self._cal_targets:
                    light_dict = light_by_eid.get(eid, {})
                    saved_scenes = dict(self._cal_results_by_eid.get(eid, {}))
                    if drv == DRIVER_SCENE and phase.phase_id in saved_scenes:
                        scene_cfg = LightConfig(
                            entity_id=eid,
                            room_id=str(light_dict.get(CONF_ROOM_ID, "")),
                            name=str(light_dict.get(CONF_LIGHT_NAME, eid)),
                            driver_type=DRIVER_SCENE,
                            z2m_friendly_name=friendly,
                            calibrated_scenes=saved_scenes,
                            capability_override=light_dict.get(CONF_CAPABILITY_OVERRIDE),
                        )
                        await scene_driver.async_apply_context(
                            scene_cfg, preview_ctx, priority=CommandPriority.HIGH
                        )
                    else:
                        preview_cfg = LightConfig(
                            entity_id=eid,
                            room_id=str(light_dict.get(CONF_ROOM_ID, "")),
                            name=str(light_dict.get(CONF_LIGHT_NAME, eid)),
                            driver_type=DRIVER_PARAMETER,
                            custom_phase_params=copy.deepcopy(
                                self._cal_custom_by_eid.get(eid, {})
                            ),
                            capability_override=light_dict.get(CONF_CAPABILITY_OVERRIDE),
                        )
                        await param_driver.async_apply_context(
                            preview_cfg, preview_ctx, priority=CommandPriority.HIGH
                        )
                await queue.wait_until_idle()

            light_names = ", ".join(name for _eid, name, _drv in self._cal_targets)
            scene_count = sum(1 for _e, _n, d in self._cal_targets if d == DRIVER_SCENE)
            param_count = len(self._cal_targets) - scene_count
            if scene_count and not param_count:
                if len(self._cal_targets) == 1:
                    target_label = f"Z2M Scene ID {phase.z2m_scene_id} (`{z2m_base}/{self._cal_targets[0][1]}/set`)"
                else:
                    target_label = f"{scene_count} Z2M scenes (ID {phase.z2m_scene_id})"
            elif param_count and not scene_count:
                target_label = f"{param_count} ZoneLight software profile(s) (ParameterDriver)"
            else:
                target_label = (
                    f"{scene_count} Z2M scene(s) (ID {phase.z2m_scene_id}) "
                    f"+ {param_count} ParameterDriver profile(s)"
                )

            return self.async_show_form(
                step_id="calibrate_phase",
                data_schema=vol.Schema(
                    {
                        vol.Required(
                            "action", default=CALIBRATION_ACTION_CONFIRM
                        ): selector.SelectSelector(
                            selector.SelectSelectorConfig(
                                options=[
                                    CALIBRATION_ACTION_CONFIRM,
                                    CALIBRATION_ACTION_SKIP,
                                ],
                                translation_key="calibration_action",
                                mode=selector.SelectSelectorMode.DROPDOWN,
                            )
                        )
                    }
                ),
                description_placeholders={
                    "phase_name": f"{phase.name} ({phase.phase_id})",
                    "light_name": light_names,
                    "brightness_pct": str(phase.default_brightness_pct),
                    "color_temp_kelvin": str(phase.default_color_temp_kelvin),
                    "calibration_target": target_label,
                },
            )
        finally:
            if owns_queue:
                await queue.stop()
