"""Home Assistant Light platform: Flicker-free Proxy Light entities."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_HS_COLOR,
    ATTR_MAX_COLOR_TEMP_KELVIN,
    ATTR_MIN_COLOR_TEMP_KELVIN,
    ATTR_RGB_COLOR,
    ATTR_XY_COLOR,
    ColorMode,
    LightEntity,
)
from homeassistant.const import STATE_ON
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event

from .drivers import BaseOutputDriver
from .lights import async_ensure_homekit_label, resolve_proxy_color_modes
from .models import (
    CommandPriority,
    LightConfig,
    ZoneLightConfigEntry,
    build_room_device_info,
)
from .rooms import RoomController


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ZoneLightConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up ZoneLight Proxy Light entities from ConfigEntry.runtime_data."""
    runtime = entry.runtime_data

    entities: list[ZoneLightProxyLight] = []
    proxy_by_physical: dict[str, ZoneLightProxyLight] = {}

    for light_cfg in runtime.lights.values():
        room = runtime.rooms.get(light_cfg.room_id)
        if room is None:
            continue
        driver = runtime.driver_for(light_cfg)
        proxy = ZoneLightProxyLight(
            hass=hass,
            entry_id=entry.entry_id,
            light_cfg=light_cfg,
            room=room,
            driver=driver,
            homekit_label=runtime.homekit_label,
        )
        entities.append(proxy)
        proxy_by_physical[light_cfg.entity_id] = proxy

    async def _toggle_proxy(target_entity_id: str) -> None:
        proxy = proxy_by_physical.get(target_entity_id)
        if proxy is None:
            for candidate in entities:
                if candidate.entity_id == target_entity_id:
                    proxy = candidate
                    break
        if proxy is None:
            return
        if proxy.is_on:
            await proxy.async_turn_off()
        else:
            await proxy.async_turn_on()

    runtime.input_manager.set_toggle_light_callback(_toggle_proxy)
    async_add_entities(entities)


class ZoneLightProxyLight(LightEntity):
    """Virtual Proxy Light exposed to Apple HomeKit and physical switches.

    Key behaviors:
    - Flicker-free turn-on: directly applies the Room's target circadian state.
    - HomeKit quirk handling: translates `brightness: 0` cleanly into `async_turn_off()`.
    - Auto-detects supported color modes from the physical light (with manual override).
    - Automatically applies the configured HA Label (default `homekit_proxy`).
    """

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(
        self,
        *,
        hass: HomeAssistant,
        entry_id: str,
        light_cfg: LightConfig,
        room: RoomController,
        driver: BaseOutputDriver,
        homekit_label: str,
    ) -> None:
        self.hass = hass
        self._entry_id = entry_id
        self._light_cfg = light_cfg
        self._room = room
        self._driver = driver
        self._homekit_label = homekit_label
        self._unsub_physical: Callable[[], None] | None = None

        safe_slug = light_cfg.entity_id.replace(".", "_")
        self._attr_unique_id = f"{entry_id}_proxy_{safe_slug}"
        self._attr_name = f"{light_cfg.name} Proxy"
        self._attr_device_info = build_room_device_info(
            entry_id, room.room_id, room.name
        )

    @property
    def supported_color_modes(self) -> set[ColorMode]:
        """Dynamically detect physical light color modes (or return manual override)."""
        return resolve_proxy_color_modes(
            self.hass,
            self._light_cfg.entity_id,
            self._light_cfg.capability_override,
        )

    @property
    def color_mode(self) -> ColorMode | None:
        """Mirror the physical light's active color mode, validated against supported modes."""
        if not self.is_on:
            return None
        supported = self.supported_color_modes
        state = self.hass.states.get(self._light_cfg.entity_id)
        if state is not None:
            raw_mode = state.attributes.get("color_mode")
            if raw_mode is not None:
                try:
                    mode = ColorMode(str(raw_mode))
                    if mode in supported:
                        return mode
                except ValueError:
                    pass
        return next(iter(supported)) if supported else ColorMode.ONOFF

    @property
    def is_on(self) -> bool:
        """Mirror the physical light's on/off state (respecting anti-zombie lockout)."""
        if self._room.is_in_lockout(self._light_cfg.entity_id):
            return False
        state = self.hass.states.get(self._light_cfg.entity_id)
        return state is not None and state.state == STATE_ON

    @property
    def brightness(self) -> int | None:
        state = self.hass.states.get(self._light_cfg.entity_id)
        if state is None:
            return None
        val = state.attributes.get(ATTR_BRIGHTNESS)
        return int(val) if val is not None else None

    @property
    def color_temp_kelvin(self) -> int | None:
        state = self.hass.states.get(self._light_cfg.entity_id)
        if state is None:
            return None
        val = state.attributes.get(ATTR_COLOR_TEMP_KELVIN)
        return int(val) if val is not None else None

    @property
    def min_color_temp_kelvin(self) -> int:
        state = self.hass.states.get(self._light_cfg.entity_id)
        if state is not None:
            val = state.attributes.get(ATTR_MIN_COLOR_TEMP_KELVIN)
            if val is not None:
                return int(val)
        return super().min_color_temp_kelvin

    @property
    def max_color_temp_kelvin(self) -> int:
        state = self.hass.states.get(self._light_cfg.entity_id)
        if state is not None:
            val = state.attributes.get(ATTR_MAX_COLOR_TEMP_KELVIN)
            if val is not None:
                return int(val)
        return super().max_color_temp_kelvin

    @property
    def hs_color(self) -> tuple[float, float] | None:
        state = self.hass.states.get(self._light_cfg.entity_id)
        if state is None:
            return None
        val = state.attributes.get(ATTR_HS_COLOR)
        if isinstance(val, (list, tuple)) and len(val) == 2:
            return (float(val[0]), float(val[1]))
        return None

    @property
    def xy_color(self) -> tuple[float, float] | None:
        state = self.hass.states.get(self._light_cfg.entity_id)
        if state is None:
            return None
        val = state.attributes.get(ATTR_XY_COLOR)
        if isinstance(val, (list, tuple)) and len(val) == 2:
            return (float(val[0]), float(val[1]))
        return None

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        state = self.hass.states.get(self._light_cfg.entity_id)
        if state is None:
            return None
        val = state.attributes.get(ATTR_RGB_COLOR)
        if isinstance(val, (list, tuple)) and len(val) == 3:
            return (int(val[0]), int(val[1]), int(val[2]))
        return None

    async def async_added_to_hass(self) -> None:
        """Attach HomeKit label and subscribe to physical light state updates."""
        await super().async_added_to_hass()
        if self.entity_id:
            await async_ensure_homekit_label(
                self.hass, self.entity_id, self._homekit_label
            )

        @callback
        def _on_physical_change(event: Event) -> None:
            del event
            self.async_write_ha_state()

        self._unsub_physical = async_track_state_change_event(
            self.hass, [self._light_cfg.entity_id], _on_physical_change
        )

    async def async_will_remove_from_hass(self) -> None:
        """Unsubscribe physical light state listener."""
        if self._unsub_physical is not None:
            self._unsub_physical()
            self._unsub_physical = None
        await super().async_will_remove_from_hass()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on into the exact circadian target state (or turn off if brightness==0)."""
        # Apple HomeKit quirk: HomeKit sends brightness=0 to turn off a light.
        raw_brightness = kwargs.get(ATTR_BRIGHTNESS)
        if raw_brightness is not None and int(raw_brightness) == 0:
            await self.async_turn_off()
            return

        # Check whether the light was already ON before clearing lockouts
        was_on = self.is_on

        # Clear any active Anti-Zombie lockout and mark internal turn-on
        self._room.clear_turn_off_lockout(self._light_cfg.entity_id)
        self._room.record_internal_turn_on(self._light_cfg.entity_id)

        overrides: dict[str, Any] = {}
        for attr in (
            ATTR_BRIGHTNESS,
            ATTR_COLOR_TEMP_KELVIN,
            ATTR_HS_COLOR,
            ATTR_XY_COLOR,
            ATTR_RGB_COLOR,
        ):
            if attr in kwargs and kwargs[attr] is not None:
                overrides[attr] = kwargs[attr]

        if overrides:
            if ATTR_BRIGHTNESS in overrides:
                self._room.record_manual_dim(
                    self._light_cfg.entity_id, int(overrides[ATTR_BRIGHTNESS])
                )
            # Any manual light adjustment activates Manual Override until lights or override turn off
            self._room.activate_manual_override(reason="proxy_manual_adjust")
            if was_on:
                # Forward ONLY the user's explicit attributes so color doesn't wipe brightness & vice versa
                await self._driver.async_apply_manual_override(
                    self._light_cfg, overrides, priority=CommandPriority.HIGH
                )
                return
        else:
            # Plain turn_on without explicit overrides clears any stale manual dim lock
            self._room.clear_manual_dim(self._light_cfg.entity_id)

        context = self._room.effective_context
        if not overrides and self._room.has_custom_member_profiles(
            self._light_cfg, context.phase_id
        ):
            await self._room.async_turn_on_zone_group_members(
                self._light_cfg, context, priority=CommandPriority.HIGH
            )
            return

        await self._driver.async_apply_context(
            self._light_cfg,
            context,
            priority=CommandPriority.HIGH,
            overrides=overrides or None,
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the physical light and activate Anti-Zombie turn-off protection."""
        del kwargs
        self._room.record_turn_off(self._light_cfg.entity_id)
        await self._driver.async_turn_off(
            self._light_cfg, priority=CommandPriority.HIGH
        )
