"""Constants and default phase registry definitions for ZoneLight."""

from __future__ import annotations

from typing import Final

from homeassistant.const import Platform

DOMAIN: Final[str] = "zonelight"

PLATFORMS: Final[list[Platform]] = [
    Platform.LIGHT,
    Platform.SELECT,
    Platform.SWITCH,
    Platform.BUTTON,
]

# Global configuration keys
CONF_TIME_PROVIDER: Final[str] = "time_provider"
CONF_QUEUE_DELAY_MS: Final[str] = "queue_delay_ms"
CONF_ANTI_ZOMBIE_WINDOW_S: Final[str] = "anti_zombie_window_s"
CONF_PRESET_OVERRIDE_TIMEOUT_S: Final[str] = "preset_override_timeout_s"
CONF_SYNC_ON_EXTERNAL_TURN_ON: Final[str] = "sync_on_external_turn_on"
CONF_HOMEKIT_LABEL: Final[str] = "homekit_label"
CONF_DRY_RUN: Final[str] = "dry_run"
CONF_Z2M_BASE_TOPIC: Final[str] = "z2m_base_topic"
CONF_FIXED_SCHEDULE: Final[str] = "fixed_schedule"
CONF_HYBRID_BOUNDS: Final[str] = "hybrid_bounds"
CONF_PHASES: Final[str] = "phases"

# Structured collection keys in ConfigEntry options
CONF_ROOMS: Final[str] = "rooms"
CONF_LIGHTS: Final[str] = "lights"
CONF_SWITCHES: Final[str] = "switches"

# Room config keys
CONF_ROOM_ID: Final[str] = "room_id"
CONF_ROOM_NAME: Final[str] = "name"

# Light config keys
CONF_ENTITY_ID: Final[str] = "entity_id"
CONF_LIGHT_NAME: Final[str] = "name"
CONF_LIGHT_ROLE: Final[str] = "light_role"
CONF_MEMBER_ENTITY_IDS: Final[str] = "member_entity_ids"
CONF_DRIVER_TYPE: Final[str] = "driver_type"
CONF_Z2M_FRIENDLY_NAME: Final[str] = "z2m_friendly_name"
CONF_CALIBRATED_SCENES: Final[str] = "calibrated_scenes"
CONF_CUSTOM_PHASE_PARAMS: Final[str] = "custom_phase_params"
CONF_CAPABILITY_OVERRIDE: Final[str] = "capability_override"
CONF_FALLBACK_TO_PARAMS: Final[str] = "fallback_to_params"
CONF_HA_SCENES: Final[str] = "ha_scenes"

# Switch / input adapter config keys
CONF_SWITCH_ID: Final[str] = "switch_id"
CONF_SWITCH_SOURCE_TYPE: Final[str] = "source_type"
CONF_SWITCH_ENTITY_ID: Final[str] = "entity_id"
CONF_SWITCH_MQTT_TOPIC: Final[str] = "mqtt_topic"
CONF_SWITCH_DEVICE_ID: Final[str] = "device_id"
CONF_SWITCH_ACTION: Final[str] = "action_name"
CONF_SWITCH_INTENT: Final[str] = "intent"
CONF_SWITCH_ADD_ANOTHER: Final[str] = "add_another"
CONF_STRICT_EVENT_MAP: Final[str] = "strict_event_map"
CONF_TARGET_LIGHT_ENTITY_ID: Final[str] = "target_light_entity_id"
CONF_EVENT_MAP: Final[str] = "event_map"
CONF_SINGLE_INTENT: Final[str] = "single_intent"
CONF_DOUBLE_INTENT: Final[str] = "double_intent"
CONF_HOLD_INTENT: Final[str] = "hold_intent"

# Time provider types
TIME_PROVIDER_ASTRONOMICAL: Final[str] = "astronomical"
TIME_PROVIDER_FIXED: Final[str] = "fixed"
TIME_PROVIDER_HYBRID: Final[str] = "hybrid"

# Driver types
DRIVER_SCENE: Final[str] = "scene"
DRIVER_PARAMETER: Final[str] = "parameter"

# Light roles (individual bulb, multi-bulb fixture, or composite zone group)
LIGHT_ROLE_INDIVIDUAL: Final[str] = "individual"
LIGHT_ROLE_FIXTURE_GROUP: Final[str] = "fixture_group"
LIGHT_ROLE_ZONE_GROUP: Final[str] = "zone_group"
LIGHT_ROLE_LEGACY_GROUP: Final[str] = "group"
DEFAULT_LIGHT_ROLE: Final[str] = LIGHT_ROLE_INDIVIDUAL

# Light capability tiers (shared by Layer 4 drivers & proxy lights)
CAPABILITY_ONOFF: Final[str] = "onoff"
CAPABILITY_BRIGHTNESS: Final[str] = "brightness"
CAPABILITY_COLOR_TEMP: Final[str] = "color_temp"
CAPABILITY_COLOR: Final[str] = "color"

# Input source types
INPUT_SOURCE_DEVICE: Final[str] = "device"
INPUT_SOURCE_EVENT: Final[str] = "event"
INPUT_SOURCE_MQTT: Final[str] = "mqtt"
INPUT_SOURCE_SENSOR: Final[str] = "sensor"

# Abstract switch intents
INTENT_TOGGLE: Final[str] = "toggle"
INTENT_TURN_ON: Final[str] = "turn_on"
INTENT_TURN_OFF: Final[str] = "turn_off"
INTENT_NEXT_PHASE: Final[str] = "next_phase"
INTENT_PREV_PHASE: Final[str] = "prev_phase"
INTENT_BRIGHTEN: Final[str] = "brighten"
INTENT_DIM: Final[str] = "dim"
INTENT_DIM_UP_START: Final[str] = "dim_up_start"
INTENT_DIM_DOWN_START: Final[str] = "dim_down_start"
INTENT_DIM_TOGGLE_START: Final[str] = "dim_toggle_start"
INTENT_DIM_STOP: Final[str] = "dim_stop"
INTENT_SET_BRIGHTNESS: Final[str] = "set_brightness"
INTENT_FORCE_DAY: Final[str] = "force_day"
INTENT_RESET_OVERRIDE: Final[str] = "reset_override"

# Dimming defaults (Zigbee-safe step & smooth hold loop parameters)
DEFAULT_DIM_STEP_PCT: Final[int] = 20
DEFAULT_SMOOTH_DIM_STEP_PCT: Final[int] = 15
DEFAULT_SMOOTH_DIM_INTERVAL_S: Final[float] = 0.4
DEFAULT_SMOOTH_DIM_MAX_DURATION_S: Final[float] = 10.0

# Well-known default phase ID for emergency / nursery full-light override
PHASE_DAY: Final[str] = "day"

# Defaults
DEFAULT_TIME_PROVIDER: Final[str] = TIME_PROVIDER_ASTRONOMICAL
DEFAULT_QUEUE_DELAY_MS: Final[int] = 350
MIN_QUEUE_DELAY_MS: Final[int] = 100
MAX_QUEUE_DELAY_MS: Final[int] = 2000
DEFAULT_ANTI_ZOMBIE_WINDOW_S: Final[float] = 4.0
DEFAULT_PRESET_OVERRIDE_TIMEOUT_S: Final[int] = 300
DEFAULT_SYNC_ON_EXTERNAL_TURN_ON: Final[bool] = False
DEFAULT_HOMEKIT_LABEL: Final[str] = "homekit_proxy"
DEFAULT_DRY_RUN: Final[bool] = False
DEFAULT_Z2M_BASE_TOPIC: Final[str] = "zigbee2mqtt"
DEFAULT_COORDINATOR_UPDATE_S: Final[int] = 60

# Service names
SERVICE_NEXT_PHASE: Final[str] = "next_phase"
SERVICE_PREV_PHASE: Final[str] = "prev_phase"
SERVICE_RESET_OVERRIDE: Final[str] = "reset_override"
ATTR_ROOM_ID: Final[str] = "room_id"

# Single Source of Truth: default phase definitions.
# Adding a new phase entry here (or registering it in PhaseRegistry)
# automatically propagates to Room selects, cycling math, Calibration Wizard,
# and SceneDriver fallback.
DEFAULT_PHASES: Final[tuple[dict[str, object], ...]] = (
    {
        "phase_id": "morning",
        "z2m_scene_id": 1,
        "name": "Morning",
        "default_brightness_pct": 75,
        "default_color_temp_kelvin": 4000,
    },
    {
        "phase_id": "day",
        "z2m_scene_id": 2,
        "name": "Day",
        "default_brightness_pct": 100,
        "default_color_temp_kelvin": 5000,
    },
    {
        "phase_id": "dusk",
        "z2m_scene_id": 3,
        "name": "Dusk",
        "default_brightness_pct": 70,
        "default_color_temp_kelvin": 3200,
    },
    {
        "phase_id": "evening",
        "z2m_scene_id": 4,
        "name": "Evening",
        "default_brightness_pct": 45,
        "default_color_temp_kelvin": 2700,
    },
    {
        "phase_id": "night",
        "z2m_scene_id": 5,
        "name": "Night",
        "default_brightness_pct": 15,
        "default_color_temp_kelvin": 2200,
    },
)
