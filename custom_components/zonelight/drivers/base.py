"""Abstract base interface for Layer 4 Output Drivers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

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
