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


async def test_parameter_driver_rgb_only_and_custom_phase_rgb(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """Pure RGB bulbs convert Kelvin->HS automatically and honor custom phase RGB."""
    registry = PhaseRegistry.from_config(
        [
            {
                "phase_id": "evening",
                "z2m_scene_id": 4,
                "name": "Evening",
                "default_brightness_pct": 55,
                "default_color_temp_kelvin": 2700,
            },
            {
                "phase_id": "night",
                "z2m_scene_id": 5,
                "name": "Night",
                "default_brightness_pct": 15,
                "default_color_temp_kelvin": 2200,
                "default_hs_color": [0.0, 100.0],
            },
        ]
    )
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    param_driver = ParameterDriver(hass, registry, queue)

    # Pure RGB strip (no color_temp support)
    hass.states.async_set(
        "light.rgb_strip", "on", {"supported_color_modes": ["rgb"]}
    )
    # RGB+CCT bulb (supports both color_temp and hs)
    hass.states.async_set(
        "light.rgbcct_bulb", "on", {"supported_color_modes": ["color_temp", "hs"]}
    )

    rgb_strip = LightConfig(
        entity_id="light.rgb_strip",
        room_id="living",
        name="RGB Strip",
        driver_type="parameter",
    )
    rgbcct_auto = LightConfig(
        entity_id="light.rgbcct_bulb",
        room_id="living",
        name="RGBCCT Auto",
        driver_type="parameter",
    )
    rgbcct_forced_color = LightConfig(
        entity_id="light.rgbcct_bulb",
        room_id="living",
        name="RGBCCT Color",
        driver_type="parameter",
        capability_override="color",
    )

    ctx_evening = LightStateContext(
        phase_id="evening",
        next_phase_id="night",
        progress=0.0,
        timestamp=datetime(2026, 12, 7, 20, 0, tzinfo=timezone.utc),
    )
    ctx_night = LightStateContext(
        phase_id="night",
        next_phase_id="evening",
        progress=0.0,
        timestamp=datetime(2026, 12, 7, 23, 0, tzinfo=timezone.utc),
    )

    try:
        # 1. Pure RGB strip on evening (no custom RGB) -> Kelvin 2700 converted to hs_color
        await param_driver.async_apply_context(rgb_strip, ctx_evening)
        await queue.wait_until_idle()
        # 2. Pure RGB strip on night (custom RGB [0.0, 100.0]) -> uses custom hs_color
        await param_driver.async_apply_context(rgb_strip, ctx_night)
        await queue.wait_until_idle()
        # 3. Pure RGB strip with explicit color_temp_kelvin override -> converted to hs_color
        await param_driver.async_apply_context(
            rgb_strip, ctx_evening, overrides={"color_temp_kelvin": 4000}
        )
        await queue.wait_until_idle()
        # 4. RGB+CCT bulb with auto capability -> stays on color_temp_kelvin
        await param_driver.async_apply_context(rgbcct_auto, ctx_night)
        await queue.wait_until_idle()
        # 5. RGB+CCT bulb with capability_override="color" -> uses custom phase hs_color
        await param_driver.async_apply_context(rgbcct_forced_color, ctx_night)
        await queue.wait_until_idle()
    finally:
        await queue.stop()

    calls = capture_service_calls["light.turn_on"]
    assert len(calls) == 5

    # Call 1: Kelvin 2700 -> warm orange hs_color, no color_temp_kelvin
    assert "color_temp_kelvin" not in calls[0]
    assert "hs_color" in calls[0]
    assert 20.0 <= calls[0]["hs_color"][0] <= 40.0
    assert calls[0]["hs_color"][1] > 40.0

    # Call 2: Custom phase hs_color
    assert "color_temp_kelvin" not in calls[1]
    assert calls[1]["hs_color"] == [0.0, 100.0]

    # Call 3: Explicit Kelvin override converted for pure RGB strip
    assert "color_temp_kelvin" not in calls[2]
    assert "hs_color" in calls[2]
    assert calls[2]["hs_color"] != calls[0]["hs_color"]

    # Call 4: RGB+CCT auto uses color_temp_kelvin
    assert calls[3]["color_temp_kelvin"] == 2200
    assert "hs_color" not in calls[3]

    # Call 5: RGB+CCT with capability_override="color" uses custom phase hs_color
    assert "color_temp_kelvin" not in calls[4]
    assert calls[4]["hs_color"] == [0.0, 100.0]


async def test_parameter_driver_honors_per_light_custom_phase_params(
    hass: HomeAssistant,
    capture_service_calls: dict[str, list[dict[str, Any]]],
) -> None:
    """Per-light custom_phase_params override global defaults, while interactive overrides win."""
    registry = PhaseRegistry()
    queue = ZigbeeCommandQueue(delay_ms=0)
    queue.start()
    param_driver = ParameterDriver(hass, registry, queue)

    hass.states.async_set(
        "light.ikea_lamp",
        "on",
        {
            "supported_color_modes": ["color_temp", "hs"],
            "min_color_temp_kelvin": 2200,
            "max_color_temp_kelvin": 4000,
        },
    )
    light = LightConfig(
        entity_id="light.ikea_lamp",
        room_id="bedroom",
        name="IKEA Lamp",
        driver_type="parameter",
        custom_phase_params={
            "evening": {"brightness": 95, "color_temp_kelvin": 2450},
            "night": {"brightness": 22, "hs_color": [15.0, 90.0]},
        },
    )
    ctx_evening = LightStateContext(
        phase_id="evening",
        next_phase_id="night",
        progress=0.0,
        timestamp=datetime(2026, 12, 7, 20, 0, tzinfo=timezone.utc),
    )
    ctx_night = LightStateContext(
        phase_id="night",
        next_phase_id="morning",
        progress=0.0,
        timestamp=datetime(2026, 12, 7, 23, 0, tzinfo=timezone.utc),
    )
    ctx_day = LightStateContext(
        phase_id="day",
        next_phase_id="dusk",
        progress=0.0,
        timestamp=datetime(2026, 12, 7, 13, 0, tzinfo=timezone.utc),
    )

    try:
        # 1. Calibrated evening -> uses custom brightness=95 and color_temp_kelvin=2450
        await param_driver.async_apply_context(light, ctx_evening)
        await queue.wait_until_idle()
        # 2. Calibrated night -> uses custom brightness=22 and hs_color=[15.0, 90.0]
        await param_driver.async_apply_context(light, ctx_night)
        await queue.wait_until_idle()
        # 3. Interactive brightness override takes precedence over custom_phase_params
        await param_driver.async_apply_context(
            light, ctx_evening, overrides={"brightness": 180}
        )
        await queue.wait_until_idle()
        # 4. Uncalibrated day -> falls back to global phase defaults (clamped to 4000 K)
        await param_driver.async_apply_context(light, ctx_day)
        await queue.wait_until_idle()
    finally:
        await queue.stop()

    calls = capture_service_calls["light.turn_on"]
    assert len(calls) == 4
    assert calls[0]["brightness"] == 95
    assert calls[0]["color_temp_kelvin"] == 2450

    assert calls[1]["brightness"] == 22
    assert calls[1]["hs_color"] == [15.0, 90.0]
    assert "color_temp_kelvin" not in calls[1]

    assert calls[2]["brightness"] == 180
    assert calls[2]["color_temp_kelvin"] == 2450

    assert calls[3]["brightness"] == 255
    assert calls[3]["color_temp_kelvin"] == 4000
