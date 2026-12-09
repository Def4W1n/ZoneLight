"""Abstract base interface for Layer 4 Output Drivers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_MAX_COLOR_TEMP_KELVIN,
    ATTR_MIN_COLOR_TEMP_KELVIN,
)
from homeassistant.core import HomeAssistant

from ..models import CommandPriority, LightConfig, LightStateContext
from ..phases import PhaseRegistry
from ..queue import ZigbeeCommandQueue


class BaseOutputDriver(ABC):
    """Pluggable output driver contract for applying circadian states to a physical light.

    All outgoing Zigbee/MQTT and service calls MUST flow through `ZigbeeCommandQueue`.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        registry: PhaseRegistry,
        queue: ZigbeeCommandQueue,
    ) -> None:
        self._hass = hass
        self._registry = registry
        self._queue = queue

    @abstractmethod
    async def async_apply_context(
        self,
        light: LightConfig,
        context: LightStateContext,
        *,
        priority: int = CommandPriority.NORMAL,
        overrides: dict[str, Any] | None = None,
    ) -> None:
        """Apply the target LightStateContext to `light` via the ZigbeeCommandQueue."""

    async def async_turn_off(
        self,
        light: LightConfig,
        *,
        priority: int = CommandPriority.HIGH,
    ) -> None:
        """Turn off `light` via the ZigbeeCommandQueue."""
        service_data: dict[str, Any] = {"entity_id": light.entity_id}

        async def _call_turn_off() -> None:
            await self._hass.services.async_call(
                "light", "turn_off", service_data, blocking=False
            )

        await self._queue.enqueue(
            coalesce_key=f"light:{light.entity_id}",
            description=f"light.turn_off {light.entity_id}",
            action=_call_turn_off,
            priority=priority,
            payload_preview={"service": "light.turn_off", "data": service_data},
        )

    async def async_apply_manual_override(
        self,
        light: LightConfig,
        overrides: dict[str, Any],
        *,
        priority: int = CommandPriority.HIGH,
    ) -> None:
        """Apply ONLY explicit user overrides to an already-ON light without phase defaults."""
        service_data: dict[str, Any] = {"entity_id": light.entity_id}
        for key, value in overrides.items():
            if value is None:
                continue
            if key == ATTR_BRIGHTNESS:
                service_data[ATTR_BRIGHTNESS] = max(1, min(255, int(value)))
            elif key == ATTR_COLOR_TEMP_KELVIN:
                kelvin = int(value)
                state = self._hass.states.get(light.entity_id)
                if state is not None:
                    min_k = state.attributes.get(ATTR_MIN_COLOR_TEMP_KELVIN)
                    max_k = state.attributes.get(ATTR_MAX_COLOR_TEMP_KELVIN)
                    if min_k is not None:
                        kelvin = max(int(min_k), kelvin)
                    if max_k is not None:
                        kelvin = min(int(max_k), kelvin)
                service_data[ATTR_COLOR_TEMP_KELVIN] = kelvin
            else:
                service_data[key] = value

        async def _call_turn_on() -> None:
            await self._hass.services.async_call(
                "light", "turn_on", service_data, blocking=False
            )

        await self._queue.enqueue(
            coalesce_key=f"light:{light.entity_id}",
            description=f"manual light.turn_on {light.entity_id}",
            action=_call_turn_on,
            priority=priority,
            payload_preview={"service": "light.turn_on", "data": service_data},
        )
