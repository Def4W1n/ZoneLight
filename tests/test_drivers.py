"""Tests for Layer 4 Output Drivers (ParameterDriver & SceneDriver + fallback)."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any

from homeassistant.core import HomeAssistant

from custom_components.zonelight.drivers import ParameterDriver, SceneDriver
from custom_components.zonelight.models import LightConfig, LightStateContext
from custom_components.zonelight.phases import PhaseDefinition, PhaseRegistry
from custom_components.zonelight.queue import ZigbeeCommandQueue


async def test_scene_driver_recalls_calibrated_z2m_scene(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """SceneDriver publishes `{"scene_recall": <id>}` to `zigbee2mqtt/<name>/set`."""
    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    param_driver = ParameterDriver(hass, registry, queue)
    scene_driver = SceneDriver(hass, registry, queue, param_driver)

    light = LightConfig(
        entity_id="light.kitchen_strip",
        room_id="kitchen",
        name="Strip",
        driver_type="scene",
        z2m_friendly_name="kitchen_strip",
        calibrated_scenes={"evening": 4},
    )
    ctx = LightStateContext(
        phase_id="evening",
        next_phase_id="night",
        progress=0.0,
        timestamp=datetime(2026, 12, 7, 20, 0, tzinfo=timezone.utc),
    )

    try:
        await scene_driver.async_apply_context(light, ctx)
        await queue.wait_until_idle()
    finally:
        await queue.stop()

    mqtt_calls = capture_service_calls["mqtt.publish"]
    assert len(mqtt_calls) == 1
    assert mqtt_calls[0]["topic"] == "zigbee2mqtt/kitchen_strip/set"
    assert json.loads(mqtt_calls[0]["payload"]) == {"scene_recall": 4}


async def test_scene_driver_uncalibrated_sixth_phase_falls_back_gracefully(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """Uncalibrated newly-added 6th phase falls back safely without raising."""
    registry = PhaseRegistry()
    registry.register(
        PhaseDefinition(
            phase_id="deep_night",
            z2m_scene_id=6,
            name="Deep Night",
            default_brightness_pct=5,
            default_color_temp_kelvin=2000,
        )
    )
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    param_driver = ParameterDriver(hass, registry, queue)
    scene_driver = SceneDriver(hass, registry, queue, param_driver)

    hass.states.async_set(
        "light.hall_bulb", "off", {"supported_color_modes": ["color_temp"]}
    )

    # Mode A: fallback_to_params=True -> delegates to ParameterDriver
    light_param_fb = LightConfig(
        entity_id="light.hall_bulb",
        room_id="hall",
        name="Hall",
        driver_type="scene",
        z2m_friendly_name="hall_bulb",
        calibrated_scenes={"night": 5},
        fallback_to_params=True,
    )
    # Mode B: fallback_to_params=False -> recalls nearest calibrated Z2M scene ('night' -> 5)
    light_scene_fb = LightConfig(
        entity_id="light.hall_bulb",
        room_id="hall",
        name="Hall",
        driver_type="scene",
        z2m_friendly_name="hall_bulb",
        calibrated_scenes={"day": 2, "night": 5},
        fallback_to_params=False,
    )
    ctx = LightStateContext(
        phase_id="deep_night",
        next_phase_id="morning",
        progress=0.0,
        timestamp=datetime(2026, 12, 7, 2, 0, tzinfo=timezone.utc),
    )

    try:
        await scene_driver.async_apply_context(light_param_fb, ctx)
        await queue.wait_until_idle()
        await scene_driver.async_apply_context(light_scene_fb, ctx)
        await queue.wait_until_idle()
    finally:
        await queue.stop()

    assert len(capture_service_calls["light.turn_on"]) == 1
    assert capture_service_calls["light.turn_on"][0]["color_temp_kelvin"] == 2000

    assert len(capture_service_calls["mqtt.publish"]) == 1
    assert json.loads(capture_service_calls["mqtt.publish"][0]["payload"]) == {
        "scene_recall": 5
    }


async def test_parameter_driver_clamps_kelvin_and_forwards_xy_color(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """ParameterDriver clamps Kelvin to bulb min/max and forwards xy_color overrides."""
    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    param_driver = ParameterDriver(hass, registry, queue)

    hass.states.async_set(
        "light.hue_bulb",
        "on",
        {
            "supported_color_modes": ["color_temp", "xy"],
            "min_color_temp_kelvin": 2700,
            "max_color_temp_kelvin": 6500,
        },
    )
    light = LightConfig(
        entity_id="light.hue_bulb",
        room_id="living",
        name="Hue",
        driver_type="parameter",
    )
    # Night default is 2200 K, which is below bulb's min 2700 K -> must clamp to 2700 K
    ctx = LightStateContext(
        phase_id="night",
        next_phase_id="morning",
        progress=0.0,
        timestamp=datetime(2026, 12, 7, 23, 0, tzinfo=timezone.utc),
    )

    try:
        await param_driver.async_apply_context(light, ctx)
        await queue.wait_until_idle()
        await param_driver.async_apply_context(
            light, ctx, overrides={"xy_color": (0.31, 0.33)}
        )
        await queue.wait_until_idle()
    finally:
        await queue.stop()

    calls = capture_service_calls["light.turn_on"]
    assert len(calls) == 2
    assert calls[0]["color_temp_kelvin"] == 2700
    assert calls[1]["xy_color"] == (0.31, 0.33)
