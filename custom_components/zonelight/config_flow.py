"""Config Flow and Options Flow (including Interactive Scene Calibration Wizard)."""

from __future__ import annotations

import copy
import re
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er, selector

from .const import (
    CAPABILITY_BRIGHTNESS,
    CAPABILITY_COLOR,
    CAPABILITY_COLOR_TEMP,
    CAPABILITY_ONOFF,
    CONF_ANTI_ZOMBIE_WINDOW_S,
    CONF_CALIBRATED_SCENES,
    CONF_CAPABILITY_OVERRIDE,
    CONF_DRIVER_TYPE,
    CONF_DRY_RUN,
    CONF_ENTITY_ID,
    CONF_FALLBACK_TO_PARAMS,
    CONF_HOMEKIT_LABEL,
    CONF_LIGHT_NAME,
    CONF_LIGHTS,
    CONF_PHASES,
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
    DEFAULT_ANTI_ZOMBIE_WINDOW_S,
    DEFAULT_DRY_RUN,
    DEFAULT_HOMEKIT_LABEL,
    DEFAULT_QUEUE_DELAY_MS,
    DEFAULT_TIME_PROVIDER,
    DEFAULT_Z2M_BASE_TOPIC,
    DOMAIN,
    DRIVER_PARAMETER,
    DRIVER_SCENE,
    INPUT_SOURCE_EVENT,
    INPUT_SOURCE_MQTT,
    INPUT_SOURCE_SENSOR,
    MAX_QUEUE_DELAY_MS,
    MIN_QUEUE_DELAY_MS,
    TIME_PROVIDER_ASTRONOMICAL,
    TIME_PROVIDER_FIXED,
    TIME_PROVIDER_HYBRID,
)
from .drivers import (
    ParameterDriver,
    async_store_z2m_scene,
    resolve_z2m_friendly_name,
)
from .models import CommandPriority, LightConfig, LightStateContext
from .phases import PhaseDefinition, PhaseRegistry
from .queue import ZigbeeCommandQueue

CALIBRATION_ACTION_CONFIRM = "confirm"
CALIBRATION_ACTION_SKIP = "skip"


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_")
    return slug or "item"


def _global_settings_schema(defaults: dict[str, Any]) -> vol.Schema:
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
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required(
                CONF_QUEUE_DELAY_MS,
                default=int(defaults.get(CONF_QUEUE_DELAY_MS, DEFAULT_QUEUE_DELAY_MS)),
            ): vol.All(vol.Coerce(int), vol.Range(min=MIN_QUEUE_DELAY_MS, max=MAX_QUEUE_DELAY_MS)),
            vol.Required(
                CONF_ANTI_ZOMBIE_WINDOW_S,
                default=float(
                    defaults.get(CONF_ANTI_ZOMBIE_WINDOW_S, DEFAULT_ANTI_ZOMBIE_WINDOW_S)
                ),
            ): vol.All(vol.Coerce(float), vol.Range(min=0.0, max=30.0)),
            vol.Required(
                CONF_HOMEKIT_LABEL,
                default=str(defaults.get(CONF_HOMEKIT_LABEL, DEFAULT_HOMEKIT_LABEL)),
            ): str,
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
            return self.async_create_entry(
                title="ZoneLight",
                data=user_input,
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
    """Options Flow managing Rooms, Proxy Lights, Switches, and Z2M Scene Calibration."""

    def __init__(self) -> None:
        # Calibration Wizard session state
        self._cal_light_entity_id: str | None = None
        self._cal_friendly_name: str | None = None
        self._cal_phases: tuple[PhaseDefinition, ...] = ()
        self._cal_phase_index: int = 0
        self._cal_results: dict[str, int] = {}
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
                "calibrate_select_light",
            ],
        )

    async def async_step_global_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit global ZoneLight settings."""
        if user_input is not None:
            opts = self._current_options_copy()
            opts.update(user_input)
            return self.async_create_entry(title="", data=opts)

        return self.async_show_form(
            step_id="global_settings",
            data_schema=_global_settings_schema(self._merged_settings()),
        )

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

    async def async_step_add_light(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Bind a physical light entity as a ZoneLight Proxy Light."""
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
            # Guardrail (Rule 3): reject HA Light Group entities and ZoneLight's own proxies
            ent_reg = er.async_get(self.hass)
            ent_entry = ent_reg.async_get(entity_id)
            state = self.hass.states.get(entity_id)
            if ent_entry is not None and ent_entry.platform == DOMAIN:
                errors[CONF_ENTITY_ID] = "proxy_not_allowed"
            elif state is not None and isinstance(
                state.attributes.get("entity_id"), (list, tuple)
            ):
                errors[CONF_ENTITY_ID] = "group_not_allowed"

            if not errors:
                friendly_override = (
                    str(user_input.get(CONF_Z2M_FRIENDLY_NAME, "")).strip() or None
                )
                cap_override = (
                    str(user_input.get(CONF_CAPABILITY_OVERRIDE, "")).strip() or None
                )
                display_name = (
                    str(user_input.get(CONF_LIGHT_NAME, "")).strip()
                    or entity_id.split(".", 1)[-1].replace("_", " ").title()
                )
                new_light: dict[str, Any] = {
                    CONF_ROOM_ID: str(user_input[CONF_ROOM_ID]),
                    CONF_ENTITY_ID: entity_id,
                    CONF_LIGHT_NAME: display_name,
                    CONF_DRIVER_TYPE: str(user_input[CONF_DRIVER_TYPE]),
                    CONF_Z2M_FRIENDLY_NAME: friendly_override,
                    CONF_CAPABILITY_OVERRIDE: cap_override,
                    CONF_FALLBACK_TO_PARAMS: bool(
                        user_input.get(CONF_FALLBACK_TO_PARAMS, True)
                    ),
                    CONF_CALIBRATED_SCENES: {},
                }
                # Replace if entity_id already configured
                opts[CONF_LIGHTS] = [
                    lt for lt in opts[CONF_LIGHTS] if lt.get(CONF_ENTITY_ID) != entity_id
                ]
                opts[CONF_LIGHTS].append(new_light)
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
                    CONF_DRIVER_TYPE, default=DRIVER_PARAMETER
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[DRIVER_PARAMETER, DRIVER_SCENE]
                    )
                ),
                vol.Optional(CONF_Z2M_FRIENDLY_NAME, default=""): str,
                vol.Optional(CONF_CAPABILITY_OVERRIDE, default=""): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            "",
                            CAPABILITY_ONOFF,
                            CAPABILITY_BRIGHTNESS,
                            CAPABILITY_COLOR_TEMP,
                            CAPABILITY_COLOR,
                        ]
                    )
                ),
                vol.Optional(CONF_FALLBACK_TO_PARAMS, default=True): bool,
            }
        )
        return self.async_show_form(
            step_id="add_light", data_schema=schema, errors=errors
        )

    async def async_step_add_switch(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Bind a physical switch (event / MQTT / sensor) to a Room or Proxy Light."""
        opts = self._current_options_copy()
        rooms: list[dict[str, Any]] = opts[CONF_ROOMS]
        if not rooms:
            return self.async_show_form(
                step_id="add_room",
                data_schema=vol.Schema({vol.Required(CONF_ROOM_NAME): str}),
                errors={"base": "no_rooms"},
            )

        if user_input is not None:
            room_id = str(user_input[CONF_ROOM_ID])
            source_type = str(user_input[CONF_SWITCH_SOURCE_TYPE])
            sw_entity = str(user_input.get(CONF_SWITCH_ENTITY_ID, "")).strip() or None
            mqtt_topic = str(user_input.get(CONF_SWITCH_MQTT_TOPIC, "")).strip() or None
            target_light = (
                str(user_input.get(CONF_TARGET_LIGHT_ENTITY_ID, "")).strip() or None
            )
            sw_id = _slugify(f"{room_id}_{sw_entity or mqtt_topic or len(opts[CONF_SWITCHES])}")
            opts[CONF_SWITCHES].append(
                {
                    CONF_SWITCH_ID: sw_id,
                    CONF_ROOM_ID: room_id,
                    CONF_SWITCH_SOURCE_TYPE: source_type,
                    CONF_SWITCH_ENTITY_ID: sw_entity,
                    CONF_SWITCH_MQTT_TOPIC: mqtt_topic,
                    CONF_TARGET_LIGHT_ENTITY_ID: target_light,
                }
            )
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
                vol.Required(
                    CONF_SWITCH_SOURCE_TYPE, default=INPUT_SOURCE_EVENT
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            INPUT_SOURCE_EVENT,
                            INPUT_SOURCE_MQTT,
                            INPUT_SOURCE_SENSOR,
                        ]
                    )
                ),
                vol.Optional(CONF_SWITCH_ENTITY_ID, default=""): str,
                vol.Optional(CONF_SWITCH_MQTT_TOPIC, default=""): str,
                vol.Optional(CONF_TARGET_LIGHT_ENTITY_ID, default=""): str,
            }
        )
        return self.async_show_form(step_id="add_switch", data_schema=schema)

    # ------------------------------------------------------------------
    # Interactive Scene Calibration Wizard (Options Flow)
    # ------------------------------------------------------------------

    async def async_step_calibrate_select_light(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 1 of Calibration Wizard: choose a SceneDriver light to calibrate."""
        opts = self._current_options_copy()
        scene_lights = [
            lt for lt in opts[CONF_LIGHTS] if lt.get(CONF_DRIVER_TYPE) == DRIVER_SCENE
        ]
        errors: dict[str, str] = {}

        if not scene_lights:
            return self.async_show_form(
                step_id="calibrate_select_light",
                data_schema=vol.Schema({}),
                errors={"base": "no_scene_lights"},
            )

        if user_input is not None:
            selected_entity_id = str(user_input[CONF_ENTITY_ID])
            light_dict = next(
                (lt for lt in scene_lights if lt[CONF_ENTITY_ID] == selected_entity_id),
                None,
            )
            explicit_name = (
                light_dict.get(CONF_Z2M_FRIENDLY_NAME) if light_dict is not None else None
            )
            friendly = resolve_z2m_friendly_name(
                self.hass, selected_entity_id, explicit_name
            )
            if not friendly:
                errors["base"] = "z2m_name_missing"
            else:
                registry = self._get_phase_registry()
                self._cal_light_entity_id = selected_entity_id
                self._cal_friendly_name = friendly
                self._cal_phases = registry.ordered_phases()
                self._cal_phase_index = 0
                self._cal_preview_sent_index = -1
                self._cal_results = dict(
                    (light_dict or {}).get(CONF_CALIBRATED_SCENES, {})
                )
                return await self.async_step_calibrate_phase()

        light_options = [
            selector.SelectOptionDict(
                value=lt[CONF_ENTITY_ID],
                label=f"{lt.get(CONF_LIGHT_NAME, lt[CONF_ENTITY_ID])} ({lt[CONF_ENTITY_ID]})",
            )
            for lt in scene_lights
        ]
        return self.async_show_form(
            step_id="calibrate_select_light",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ENTITY_ID): selector.SelectSelector(
                        selector.SelectSelectorConfig(options=light_options)
                    )
                }
            ),
            errors=errors,
        )

    async def async_step_calibrate_phase(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 2..N of Calibration Wizard: iterate dynamically over all registered phases."""
        assert self._cal_light_entity_id is not None
        assert self._cal_friendly_name is not None

        merged = self._merged_settings()
        z2m_base = str(merged.get(CONF_Z2M_BASE_TOPIC, DEFAULT_Z2M_BASE_TOPIC))
        registry = self._get_phase_registry()
        queue, _dry_run, owns_queue = self._get_queue_and_dry_run()

        try:
            if user_input is not None:
                current_phase = self._cal_phases[self._cal_phase_index]
                action = str(user_input.get("action", CALIBRATION_ACTION_CONFIRM))

                if action == CALIBRATION_ACTION_CONFIRM:
                    # Read live bulb state (logged for diagnostics) and store Z2M hardware scene
                    _live_state = self.hass.states.get(self._cal_light_entity_id)
                    await async_store_z2m_scene(
                        self.hass,
                        queue,
                        friendly_name=self._cal_friendly_name,
                        phase=current_phase,
                        z2m_base_topic=z2m_base,
                    )
                    await queue.wait_until_idle()
                    self._cal_results[current_phase.phase_id] = current_phase.z2m_scene_id

                self._cal_phase_index += 1

            # Completed all registered phases? Save calibrated_scenes to options!
            if self._cal_phase_index >= len(self._cal_phases):
                opts = self._current_options_copy()
                for lt in opts[CONF_LIGHTS]:
                    if lt.get(CONF_ENTITY_ID) == self._cal_light_entity_id:
                        lt[CONF_CALIBRATED_SCENES] = dict(self._cal_results)
                        break
                return self.async_create_entry(title="", data=opts)

            phase = self._cal_phases[self._cal_phase_index]

            # Send live preview of this phase's defaults to the physical bulb
            if self._cal_preview_sent_index != self._cal_phase_index:
                self._cal_preview_sent_index = self._cal_phase_index
                param_driver = ParameterDriver(self.hass, registry, queue)
                opts = self._current_options_copy()
                light_dict = next(
                    (
                        lt
                        for lt in opts[CONF_LIGHTS]
                        if lt.get(CONF_ENTITY_ID) == self._cal_light_entity_id
                    ),
                    {},
                )
                preview_cfg = LightConfig(
                    entity_id=self._cal_light_entity_id,
                    room_id=str(light_dict.get(CONF_ROOM_ID, "")),
                    name=str(light_dict.get(CONF_LIGHT_NAME, self._cal_light_entity_id)),
                    driver_type=DRIVER_PARAMETER,
                    capability_override=light_dict.get(CONF_CAPABILITY_OVERRIDE),
                )
                from homeassistant.util import dt as dt_util

                preview_ctx = LightStateContext(
                    phase_id=phase.phase_id,
                    next_phase_id=registry.next_phase(phase.phase_id).phase_id,
                    progress=0.0,
                    timestamp=dt_util.now(),
                )
                await param_driver.async_apply_context(
                    preview_cfg, preview_ctx, priority=CommandPriority.HIGH
                )
                await queue.wait_until_idle()

            topic = f"{z2m_base}/{self._cal_friendly_name}/set"
            return self.async_show_form(
                step_id="calibrate_phase",
                data_schema=vol.Schema(
                    {
                        vol.Required(
                            "action", default=CALIBRATION_ACTION_CONFIRM
                        ): selector.SelectSelector(
                            selector.SelectSelectorConfig(
                                options=[
                                    selector.SelectOptionDict(
                                        value=CALIBRATION_ACTION_CONFIRM,
                                        label="Confirm & Save Scene",
                                    ),
                                    selector.SelectOptionDict(
                                        value=CALIBRATION_ACTION_SKIP,
                                        label="Skip This Phase",
                                    ),
                                ]
                            )
                        )
                    }
                ),
                description_placeholders={
                    "phase_name": f"{phase.name} ({phase.phase_id})",
                    "light_name": self._cal_friendly_name,
                    "brightness_pct": str(phase.default_brightness_pct),
                    "color_temp_kelvin": str(phase.default_color_temp_kelvin),
                    "z2m_scene_id": str(phase.z2m_scene_id),
                    "z2m_topic": topic,
                },
            )
        finally:
            if owns_queue:
                await queue.stop()
