"""ParameterDriver: Universal light output driver sending brightness & color parameters."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_HS_COLOR,
    ATTR_MAX_COLOR_TEMP_KELVIN,
    ATTR_MIN_COLOR_TEMP_KELVIN,
    ATTR_RGB_COLOR,
    ATTR_SUPPORTED_COLOR_MODES,
    ATTR_XY_COLOR,
    ColorMode,
)
from homeassistant.core import HomeAssistant
from homeassistant.util.color import color_RGB_to_hs, color_temperature_to_rgb

from ..const import (
    CAPABILITY_BRIGHTNESS,
    CAPABILITY_COLOR,
    CAPABILITY_COLOR_TEMP,
    CAPABILITY_ONOFF,
)
from ..models import CommandPriority, LightConfig, LightStateContext
from ..phases import PhaseRegistry
from ..queue import ZigbeeCommandQueue
from .base import BaseOutputDriver
from .curve import BaseCurveStrategy, DiscretePhaseCurve

_COLOR_MODES_WITH_COLOR: frozenset[str] = frozenset(
    {ColorMode.HS, ColorMode.XY, ColorMode.RGB, ColorMode.RGBW, ColorMode.RGBWW}
)


def detect_capability_tier(
    hass: HomeAssistant,
    entity_id: str,
    override: str | None = None,
) -> str:
    """Detect a physical light's capability tier from HA state or manual override."""
    if override in {
        CAPABILITY_ONOFF,
        CAPABILITY_BRIGHTNESS,
        CAPABILITY_COLOR_TEMP,
        CAPABILITY_COLOR,
    }:
        return override

    state = hass.states.get(entity_id)
    if state is None:
        return CAPABILITY_COLOR_TEMP

    raw_modes = state.attributes.get(ATTR_SUPPORTED_COLOR_MODES)
    if not raw_modes:
        return CAPABILITY_ONOFF

    modes = {str(m) for m in raw_modes}
    if ColorMode.COLOR_TEMP in modes:
        return CAPABILITY_COLOR_TEMP
    if modes & _COLOR_MODES_WITH_COLOR:
        return CAPABILITY_COLOR
    if ColorMode.BRIGHTNESS in modes:
        return CAPABILITY_BRIGHTNESS
    return CAPABILITY_ONOFF


def _clamp_kelvin_for_entity(
    hass: HomeAssistant, entity_id: str, kelvin: int
) -> int:
    """Clamp target Kelvin to the physical bulb's reported min/max Kelvin bounds."""
    state = hass.states.get(entity_id)
    if state is None:
        return kelvin
    min_k = state.attributes.get(ATTR_MIN_COLOR_TEMP_KELVIN)
    max_k = state.attributes.get(ATTR_MAX_COLOR_TEMP_KELVIN)
    result = kelvin
    if min_k is not None:
        result = max(int(min_k), result)
    if max_k is not None:
        result = min(int(max_k), result)
    return result


def _kelvin_to_hs(kelvin: int) -> list[float]:
    """Convert a color temperature in Kelvin to an [h, s] pair for RGB-only bulbs."""
    r, g, b = color_temperature_to_rgb(kelvin)
    h, s = color_RGB_to_hs(r, g, b)
    return [round(h, 1), round(s, 1)]


def _entity_supports_color_temp(hass: HomeAssistant, entity_id: str) -> bool:
    """Return True if the physical light explicitly reports ColorMode.COLOR_TEMP."""
    state = hass.states.get(entity_id)
    if state is None:
        return False
    raw_modes = state.attributes.get(ATTR_SUPPORTED_COLOR_MODES)
    if not raw_modes:
        return False
    return ColorMode.COLOR_TEMP in {str(m) for m in raw_modes}


class ParameterDriver(BaseOutputDriver):
    """Universal driver computing brightness + color via a pluggable BaseCurveStrategy."""

    def __init__(
        self,
        hass: HomeAssistant,
        registry: PhaseRegistry,
        queue: ZigbeeCommandQueue,
        *,
        curve: BaseCurveStrategy | None = None,
    ) -> None:
        super().__init__(hass, registry, queue)
        self._curve: BaseCurveStrategy = curve or DiscretePhaseCurve()

    async def async_apply_context(
        self,
        light: LightConfig,
        context: LightStateContext,
        *,
        priority: int = CommandPriority.NORMAL,
        overrides: dict[str, Any] | None = None,
    ) -> None:
        """Send computed phase parameters to `light` through ZigbeeCommandQueue."""
        target = self._curve.compute_target(self._registry, context)
        tier = detect_capability_tier(self._hass, light.entity_id, light.capability_override)
        extra = overrides or {}
        custom = light.custom_phase_params.get(context.phase_id, {})

        service_data: dict[str, Any] = {"entity_id": light.entity_id}

        if tier != CAPABILITY_ONOFF:
            brightness = extra.get(
                ATTR_BRIGHTNESS, custom.get(ATTR_BRIGHTNESS, target.brightness_255)
            )
            service_data[ATTR_BRIGHTNESS] = max(1, min(255, int(brightness)))

        if tier in {CAPABILITY_COLOR_TEMP, CAPABILITY_COLOR}:
            if ATTR_XY_COLOR in extra:
                service_data[ATTR_XY_COLOR] = extra[ATTR_XY_COLOR]
            elif ATTR_RGB_COLOR in extra:
                service_data[ATTR_RGB_COLOR] = extra[ATTR_RGB_COLOR]
            elif ATTR_HS_COLOR in extra:
                service_data[ATTR_HS_COLOR] = extra[ATTR_HS_COLOR]
            elif ATTR_COLOR_TEMP_KELVIN in extra:
                raw_k = int(extra[ATTR_COLOR_TEMP_KELVIN])
                if tier == CAPABILITY_COLOR_TEMP or _entity_supports_color_temp(
                    self._hass, light.entity_id
                ):
                    service_data[ATTR_COLOR_TEMP_KELVIN] = _clamp_kelvin_for_entity(
                        self._hass, light.entity_id, raw_k
                    )
                else:
                    service_data[ATTR_HS_COLOR] = _kelvin_to_hs(raw_k)
            elif ATTR_XY_COLOR in custom:
                service_data[ATTR_XY_COLOR] = list(custom[ATTR_XY_COLOR])
            elif ATTR_RGB_COLOR in custom:
                service_data[ATTR_RGB_COLOR] = list(custom[ATTR_RGB_COLOR])
            elif ATTR_HS_COLOR in custom:
                service_data[ATTR_HS_COLOR] = list(custom[ATTR_HS_COLOR])
            elif ATTR_COLOR_TEMP_KELVIN in custom:
                raw_k = int(custom[ATTR_COLOR_TEMP_KELVIN])
                if tier == CAPABILITY_COLOR_TEMP or _entity_supports_color_temp(
                    self._hass, light.entity_id
                ):
                    service_data[ATTR_COLOR_TEMP_KELVIN] = _clamp_kelvin_for_entity(
                        self._hass, light.entity_id, raw_k
                    )
                else:
                    service_data[ATTR_HS_COLOR] = _kelvin_to_hs(raw_k)
            elif tier == CAPABILITY_COLOR_TEMP:
                service_data[ATTR_COLOR_TEMP_KELVIN] = _clamp_kelvin_for_entity(
                    self._hass, light.entity_id, target.color_temp_kelvin
                )
            elif target.hs_color is not None:
                service_data[ATTR_HS_COLOR] = list(target.hs_color)
            else:
                service_data[ATTR_HS_COLOR] = _kelvin_to_hs(target.color_temp_kelvin)

        async def _call_turn_on() -> None:
            await self._hass.services.async_call(
                "light", "turn_on", service_data, blocking=False
            )

        await self._queue.enqueue(
            coalesce_key=f"light:{light.entity_id}",
            description=f"ParameterDriver light.turn_on {light.entity_id} ({context.phase_id})",
            action=_call_turn_on,
            priority=priority,
            payload_preview={"service": "light.turn_on", "data": service_data},
        )
