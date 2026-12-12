"""Unified internal data contracts for ZoneLight's 4-layer architecture."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from homeassistant.helpers.device_registry import DeviceInfo

from .const import (
    DEFAULT_LIGHT_ROLE,
    DOMAIN,
    LIGHT_ROLE_FIXTURE_GROUP,
    LIGHT_ROLE_LEGACY_GROUP,
    LIGHT_ROLE_ZONE_GROUP,
)

from .trace import EventTraceBuffer

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

    from .coordinator import ZoneLightCoordinator
    from .drivers.base import BaseOutputDriver
    from .inputs.adapter import InputAdapterManager
    from .phases import PhaseRegistry
    from .queue import ZigbeeCommandQueue
    from .rooms.controller import RoomController


@dataclass(frozen=True, slots=True)
class LightStateContext:
    """Layer 1 -> Layer 2/4 unified circadian state contract.

    In v0.1, Rooms and Output Drivers react to discrete `phase_id` transitions.
    `next_phase_id` and `progress` (0.0..1.0) are populated on every update so
    a v0.2 InterpolatedCurve module can plug in without modifying downstream layers.
    """

    phase_id: str
    next_phase_id: str
    progress: float
    timestamp: datetime

    def __post_init__(self) -> None:
        """Validate progress bounds."""
        if not 0.0 <= self.progress <= 1.0:
            raise ValueError(
                f"LightStateContext.progress must be within [0.0, 1.0], got {self.progress}"
            )


class RoomMode(StrEnum):
    """Layer 2 Room state machine modes."""

    AUTO = "auto"
    PHASE_OVERRIDE = "phase_override"
    # v0.2 extension hook: user manually dimmed brightness while color_temp keeps adapting
    MANUAL_DIM = "manual_dim"


class InputIntent(StrEnum):
    """Layer 3 abstract intents produced by physical switch adapters."""

    TOGGLE = "toggle"
    TURN_ON = "turn_on"
    TURN_OFF = "turn_off"
    NEXT_PHASE = "next_phase"
    PREV_PHASE = "prev_phase"
    BRIGHTEN = "brighten"
    DIM = "dim"
    DIM_UP_START = "dim_up_start"
    DIM_DOWN_START = "dim_down_start"
    DIM_TOGGLE_START = "dim_toggle_start"
    SET_BRIGHTNESS = "set_brightness"
    FORCE_DAY = "force_day"
    RESET_OVERRIDE = "reset_override"
    # Legacy alias kept for backward compatibility (maps to 1-button toggle-direction hold)
    DIM_START = "dim_start"
    DIM_STOP = "dim_stop"


class CommandPriority(int):
    """Queue priority levels (lower integer = higher priority)."""

    HIGH = 0  # Direct interactive user action (toggle / proxy turn_on / turn_off)
    NORMAL = 10  # Background circadian phase sync / room updates


@dataclass(frozen=True, slots=True)
class LightConfig:
    """Configuration for a single physical light, fixture group, or zone group."""

    entity_id: str
    room_id: str
    name: str
    driver_type: str
    light_role: str = DEFAULT_LIGHT_ROLE
    member_entity_ids: tuple[str, ...] = ()
    z2m_friendly_name: str | None = None
    calibrated_scenes: dict[str, int] = field(default_factory=dict)
    custom_phase_params: dict[str, dict[str, Any]] = field(default_factory=dict)
    ha_scenes: dict[str, str] = field(default_factory=dict)
    capability_override: str | None = None
    fallback_to_params: bool = True

    def __post_init__(self) -> None:
        """Normalize legacy `group` role to `zone_group` and member_entity_ids to tuple."""
        if self.light_role == LIGHT_ROLE_LEGACY_GROUP:
            object.__setattr__(self, "light_role", LIGHT_ROLE_ZONE_GROUP)
        if not isinstance(self.member_entity_ids, tuple):
            object.__setattr__(
                self, "member_entity_ids", tuple(str(m) for m in self.member_entity_ids)
            )

    @property
    def is_fixture_group(self) -> bool:
        """Return True if this proxy wraps a multi-bulb Z2M fixture/chandelier."""
        return self.light_role == LIGHT_ROLE_FIXTURE_GROUP

    @property
    def is_zone_group(self) -> bool:
        """Return True if this proxy wraps a composite room/zone group."""
        return self.light_role == LIGHT_ROLE_ZONE_GROUP

    @property
    def is_group(self) -> bool:
        """Return True if this proxy wraps either a fixture_group or zone_group."""
        return self.is_fixture_group or self.is_zone_group


@dataclass(frozen=True, slots=True)
class RoomConfig:
    """Configuration for a ZoneLight room."""

    room_id: str
    name: str


@dataclass(frozen=True, slots=True)
class SwitchConfig:
    """Configuration for a Layer 3 physical switch input adapter."""

    switch_id: str
    room_id: str
    source_type: str
    entity_id: str | None = None
    mqtt_topic: str | None = None
    target_light_entity_id: str | None = None
    event_map: dict[str, str] = field(default_factory=dict)
    strict_event_map: bool = False


@dataclass(frozen=True, slots=True)
class ColorTarget:
    """Computed target light parameters produced by a BaseCurveStrategy."""

    brightness_255: int
    color_temp_kelvin: int
    hs_color: tuple[float, float] | None = None


@dataclass(slots=True)
class ZoneLightRuntimeData:
    """Typed runtime container stored on ConfigEntry.runtime_data."""

    phase_registry: PhaseRegistry
    command_queue: ZigbeeCommandQueue
    coordinator: ZoneLightCoordinator
    rooms: dict[str, RoomController]
    lights: dict[str, LightConfig]
    input_manager: InputAdapterManager
    drivers: dict[str, BaseOutputDriver]
    dry_run: bool
    homekit_label: str
    z2m_base_topic: str
    trace: EventTraceBuffer = field(default_factory=EventTraceBuffer)
    extra: dict[str, Any] = field(default_factory=dict)

    def driver_for(self, light_cfg: LightConfig) -> BaseOutputDriver:
        """Return the shared Output Driver instance for `light_cfg`."""
        return self.drivers.get(light_cfg.driver_type) or next(iter(self.drivers.values()))


def build_room_device_info(entry_id: str, room_id: str, room_name: str) -> DeviceInfo:
    """Build consistent Home Assistant DeviceInfo for a ZoneLight Room device."""
    return DeviceInfo(
        identifiers={(DOMAIN, f"{entry_id}_room_{room_id}")},
        name=f"ZoneLight {room_name}",
        manufacturer="ZoneLight",
        model="Circadian Room Controller",
    )


type ZoneLightConfigEntry = ConfigEntry[ZoneLightRuntimeData]
