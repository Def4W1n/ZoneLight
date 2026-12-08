"""DataUpdateCoordinator driving ZoneLight's Layer 1 Time Engine."""

from __future__ import annotations

from collections.abc import Callable
from datetime import time, timedelta
import logging
from typing import Any

from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import (
    DEFAULT_COORDINATOR_UPDATE_S,
    DOMAIN,
    TIME_PROVIDER_ASTRONOMICAL,
    TIME_PROVIDER_FIXED,
    TIME_PROVIDER_HYBRID,
)
from .engine import (
    AstronomicalTimeProvider,
    BaseTimeProvider,
    FixedScheduleTimeProvider,
    HybridBounds,
    HybridTimeProvider,
    ScheduleSlot,
)
from .models import LightStateContext
from .phases import PhaseRegistry

_LOGGER = logging.getLogger(__name__)


def _parse_hhmm(raw: str | None, fallback: time) -> time:
    """Parse 'HH:MM' or 'HH:MM:SS' into a datetime.time object."""
    if not raw or not isinstance(raw, str):
        return fallback
    parts = raw.strip().split(":")
    try:
        hour = int(parts[0])
        minute = int(parts[1]) if len(parts) > 1 else 0
        second = int(parts[2]) if len(parts) > 2 else 0
        return time(hour=hour, minute=minute, second=second)
    except (ValueError, IndexError):
        return fallback


def _parse_schedule_slots(
    raw_map: dict[str, str] | None, registry: PhaseRegistry
) -> list[ScheduleSlot] | None:
    """Convert `{phase_id: 'HH:MM'}` dict into ordered ScheduleSlots dynamically."""
    if not raw_map or not isinstance(raw_map, dict):
        return None
    slots: list[ScheduleSlot] = []
    for phase in registry.ordered_phases():
        raw_t = raw_map.get(phase.phase_id)
        if isinstance(raw_t, str) and raw_t.strip():
            slots.append(
                ScheduleSlot(
                    start=_parse_hhmm(raw_t, time(0, 0)),
                    phase_id=phase.phase_id,
                )
            )
    return slots or None


def build_time_provider(
    provider_type: str,
    registry: PhaseRegistry,
    *,
    fixed_schedule: dict[str, Any] | None = None,
    hybrid_bounds: dict[str, Any] | None = None,
) -> BaseTimeProvider:
    """Factory creating the configured Layer 1 Time Provider."""
    if provider_type == TIME_PROVIDER_FIXED:
        weekday_slots = None
        weekend_slots = None
        if isinstance(fixed_schedule, dict):
            weekday_slots = _parse_schedule_slots(
                fixed_schedule.get("weekday"), registry
            )
            weekend_slots = _parse_schedule_slots(
                fixed_schedule.get("weekend"), registry
            )
        return FixedScheduleTimeProvider(
            registry, weekday_slots=weekday_slots, weekend_slots=weekend_slots
        )
    if provider_type == TIME_PROVIDER_HYBRID:
        defaults = HybridBounds()
        if isinstance(hybrid_bounds, dict):
            bounds = HybridBounds(
                earliest_day_start=_parse_hhmm(
                    hybrid_bounds.get("earliest_day_start"), defaults.earliest_day_start
                ),
                latest_day_start=_parse_hhmm(
                    hybrid_bounds.get("latest_day_start"), defaults.latest_day_start
                ),
                earliest_evening_start=_parse_hhmm(
                    hybrid_bounds.get("earliest_evening_start"),
                    defaults.earliest_evening_start,
                ),
                latest_evening_start=_parse_hhmm(
                    hybrid_bounds.get("latest_evening_start"),
                    defaults.latest_evening_start,
                ),
                night_start=_parse_hhmm(
                    hybrid_bounds.get("night_start"), defaults.night_start
                ),
            )
            return HybridTimeProvider(registry, bounds=bounds)
        return HybridTimeProvider(registry)
    return AstronomicalTimeProvider(registry)


class ZoneLightCoordinator(DataUpdateCoordinator[LightStateContext]):
    """Coordinator emitting `LightStateContext` updates to Rooms and entities."""

    def __init__(
        self,
        hass: HomeAssistant,
        provider: BaseTimeProvider,
        update_interval_s: int = DEFAULT_COORDINATOR_UPDATE_S,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_time_engine",
            update_interval=timedelta(seconds=update_interval_s),
        )
        self._provider = provider
        self._unsub_sun: Callable[[], None] | None = None

    @property
    def provider(self) -> BaseTimeProvider:
        """Active Layer 1 time provider."""
        return self._provider

    def async_subscribe_sun(self) -> None:
        """Listen for `sun.sun` state updates to trigger immediate recalculation."""
        if self._unsub_sun is not None:
            return

        @callback
        def _handle_sun_change(event: Event) -> None:
            del event
            self.hass.async_create_task(self.async_request_refresh())

        self._unsub_sun = async_track_state_change_event(
            self.hass, ["sun.sun"], _handle_sun_change
        )

    def async_unsubscribe_sun(self) -> None:
        """Unsubscribe from `sun.sun` state changes."""
        if self._unsub_sun is not None:
            self._unsub_sun()
            self._unsub_sun = None

    async def _async_update_data(self) -> LightStateContext:
        """Compute fresh LightStateContext via the active time provider."""
        now = dt_util.now()
        return self._provider.compute_context(self.hass, now)
