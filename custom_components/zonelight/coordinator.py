"""DataUpdateCoordinator driving ZoneLight's Layer 1 Time Engine."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
import logging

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
    HybridTimeProvider,
)
from .models import LightStateContext
from .phases import PhaseRegistry

_LOGGER = logging.getLogger(__name__)


def build_time_provider(provider_type: str, registry: PhaseRegistry) -> BaseTimeProvider:
    """Factory creating the configured Layer 1 Time Provider."""
    if provider_type == TIME_PROVIDER_FIXED:
        return FixedScheduleTimeProvider(registry)
    if provider_type == TIME_PROVIDER_HYBRID:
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
