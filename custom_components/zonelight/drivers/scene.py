"""SceneDriver: Pro Zigbee2MQTT hardware scene driver with graceful fallback."""

from __future__ import annotations

import json
import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from ..const import DEFAULT_Z2M_BASE_TOPIC
from ..models import CommandPriority, LightConfig, LightStateContext
from ..phases import PhaseDefinition, PhaseRegistry
from ..queue import ZigbeeCommandQueue
from .base import BaseOutputDriver
from .parameter import ParameterDriver

_LOGGER = logging.getLogger(__name__)


def resolve_z2m_friendly_name(
    hass: HomeAssistant,
    entity_id: str,
    explicit_override: str | None = None,
) -> str | None:
    """Resolve a light's Zigbee2MQTT friendly_name from HA's Device/Entity Registry."""
    if explicit_override:
        return explicit_override.strip()

    ent_reg = er.async_get(hass)
    ent_entry = ent_reg.async_get(entity_id)
    if ent_entry is None or ent_entry.device_id is None:
        return None

    dev_reg = dr.async_get(hass)
    device = dev_reg.async_get(ent_entry.device_id)
    if device is None:
        return None

    # Z2M registers devices under domain "mqtt" with identifiers like
    # ("mqtt", "zigbee2mqtt_0x00158d0001234567") and device.name == friendly_name.
    for domain, _ident in device.identifiers:
        if domain in {"mqtt", "zigbee2mqtt"}:
            name = device.name_by_user or device.name
            if name:
                return name.strip()

    # Fallback to device name if present
    return (device.name_by_user or device.name or "").strip() or None


async def async_store_z2m_scene(
    hass: HomeAssistant,
    queue: ZigbeeCommandQueue,
    *,
    friendly_name: str,
    phase: PhaseDefinition,
    z2m_base_topic: str = DEFAULT_Z2M_BASE_TOPIC,
) -> dict[str, Any]:
    """Publish a Zigbee2MQTT `scene_store` command via ZigbeeCommandQueue."""
    topic = f"{z2m_base_topic}/{friendly_name}/set"
    payload_dict: dict[str, Any] = {
        "scene_store": {
            "ID": phase.z2m_scene_id,
            "name": phase.phase_id,
        }
    }
    payload_json = json.dumps(payload_dict)

    async def _publish() -> None:
        await hass.services.async_call(
            "mqtt",
            "publish",
            {"topic": topic, "payload": payload_json},
            blocking=False,
        )

    await queue.enqueue(
        coalesce_key=f"z2m_store:{friendly_name}:{phase.phase_id}",
        description=f"Z2M scene_store {friendly_name} -> {phase.phase_id} (ID {phase.z2m_scene_id})",
        action=_publish,
        priority=CommandPriority.HIGH,
        payload_preview={"topic": topic, "payload": payload_dict},
    )
    return {"topic": topic, "payload": payload_dict}


class SceneDriver(BaseOutputDriver):
    """Pro Zigbee driver recalling Z2M hardware scenes with safe fallback.

    Resolution order for `context.phase_id`:
    1. If explicit user overrides (brightness/color) were supplied, delegate to ParameterDriver.
    2. If `phase_id` is calibrated in `light.calibrated_scenes` and `friendly_name` is known:
       publish `{"scene_recall": <id>}` to `<z2m_base_topic>/<friendly_name>/set`.
    3. Else if `phase_id` is mapped in `light.ha_scenes`: call `scene.turn_on`.
    4. Graceful fallback for uncalibrated phases (e.g. a newly added 6th phase):
       - If `light.fallback_to_params` is True -> delegate to `ParameterDriver`.
       - Else -> recall nearest calibrated phase in `PhaseRegistry` order (falling back
         to `ParameterDriver` if zero scenes are calibrated).
    """

    def __init__(
        self,
        hass: HomeAssistant,
        registry: PhaseRegistry,
        queue: ZigbeeCommandQueue,
        parameter_driver: ParameterDriver,
        *,
        z2m_base_topic: str = DEFAULT_Z2M_BASE_TOPIC,
    ) -> None:
        super().__init__(hass, registry, queue)
        self._param_driver = parameter_driver
        self._z2m_base_topic = z2m_base_topic

    async def _enqueue_z2m_recall(
        self,
        light: LightConfig,
        friendly_name: str,
        scene_id: int,
        phase_id: str,
        priority: int,
    ) -> None:
        topic = f"{self._z2m_base_topic}/{friendly_name}/set"
        payload_dict: dict[str, Any] = {"scene_recall": scene_id}
        payload_json = json.dumps(payload_dict)

        async def _publish() -> None:
            await self._hass.services.async_call(
                "mqtt",
                "publish",
                {"topic": topic, "payload": payload_json},
                blocking=False,
            )

        await self._queue.enqueue(
            coalesce_key=f"light:{light.entity_id}",
            description=(
                f"SceneDriver Z2M scene_recall {friendly_name} "
                f"phase={phase_id} scene_id={scene_id}"
            ),
            action=_publish,
            priority=priority,
            payload_preview={"topic": topic, "payload": payload_dict},
        )

    async def _enqueue_ha_scene(
        self,
        light: LightConfig,
        scene_entity_id: str,
        phase_id: str,
        priority: int,
    ) -> None:
        service_data: dict[str, Any] = {"entity_id": scene_entity_id}

        async def _call_scene() -> None:
            await self._hass.services.async_call(
                "scene", "turn_on", service_data, blocking=False
            )

        await self._queue.enqueue(
            coalesce_key=f"light:{light.entity_id}",
            description=f"SceneDriver scene.turn_on {scene_entity_id} ({phase_id})",
            action=_call_scene,
            priority=priority,
            payload_preview={"service": "scene.turn_on", "data": service_data},
        )

    async def async_apply_context(
        self,
        light: LightConfig,
        context: LightStateContext,
        *,
        priority: int = CommandPriority.NORMAL,
        overrides: dict[str, Any] | None = None,
    ) -> None:
        """Recall calibrated Z2M/HA scene for `context.phase_id` or fall back safely."""
        if overrides:
            await self._param_driver.async_apply_context(
                light, context, priority=priority, overrides=overrides
            )
            return

        phase_id = context.phase_id
        friendly_name = resolve_z2m_friendly_name(
            self._hass, light.entity_id, light.z2m_friendly_name
        )

        # 1. Exact Z2M calibrated hardware scene match
        if friendly_name and phase_id in light.calibrated_scenes:
            await self._enqueue_z2m_recall(
                light,
                friendly_name,
                light.calibrated_scenes[phase_id],
                phase_id,
                priority,
            )
            return

        # 2. Exact HA scene entity match
        if phase_id in light.ha_scenes:
            await self._enqueue_ha_scene(
                light, light.ha_scenes[phase_id], phase_id, priority
            )
            return

        # 3. Graceful fallback for uncalibrated phases (never raise)
        if not light.fallback_to_params and friendly_name and light.calibrated_scenes:
            nearest = self._registry.nearest_available_phase(
                phase_id, light.calibrated_scenes.keys()
            )
            if nearest is not None:
                _LOGGER.debug(
                    "Phase '%s' uncalibrated on %s; falling back to nearest calibrated phase '%s'",
                    phase_id,
                    light.entity_id,
                    nearest.phase_id,
                )
                await self._enqueue_z2m_recall(
                    light,
                    friendly_name,
                    light.calibrated_scenes[nearest.phase_id],
                    nearest.phase_id,
                    priority,
                )
                return

        _LOGGER.debug(
            "Phase '%s' uncalibrated on %s; falling back to ParameterDriver",
            phase_id,
            light.entity_id,
        )
        await self._param_driver.async_apply_context(
            light, context, priority=priority
        )
