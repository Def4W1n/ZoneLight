"""Astronomical Time Provider based on sun.sun elevation and rising/setting state."""

from __future__ import annotations

from datetime import datetime
import logging

from homeassistant.core import HomeAssistant

from ..models import LightStateContext
from ..phases import PhaseRegistry
from .base import BaseTimeProvider

_LOGGER = logging.getLogger(__name__)

# Solar elevation thresholds defining the 4 daylight/twilight regimes + nocturnal arc:
# Band 0 (Dawn/Morning):  rising,  dawn_el <= el < day_el
# Band 1 (Day/High sun):  el >= day_el
# Band 2 (Dusk/Golden):   setting, dusk_end_el <= el < day_el
# Band 3 (Evening/Twil.): setting, night_el <= el < dusk_end_el
# Band 4+ (Night/Deep..): el < night_el or (rising and el < dawn_el)
DEFAULT_ELEVATION_THRESHOLDS: tuple[float, float, float, float] = (-6.0, 15.0, -4.0, -12.0)


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


class AstronomicalTimeProvider(BaseTimeProvider):
    """Computes LightStateContext from `sun.sun` elevation and `rising` attributes.

    Dynamic `PhaseRegistry` scaling:
    - For `N >= 5` phases: the 4 daylight/twilight elevation bands stay locked to
      indices `0..3`, while the `N - 4` nocturnal phases cleanly subdivide the
      below-horizon night arc (`el < night_el` or `rising` with `el < dawn_el`).
      Adding a 6th phase (e.g., `deep_night`) therefore subdivides night without
      shifting sunrise/day/dusk elevation thresholds.
    - For `N < 5` phases: the normalized solar cycle `[0.0, 1.0)` is partitioned
      evenly across `N` phases.
    """

    def __init__(
        self,
        registry: PhaseRegistry,
        *,
        dawn_elevation: float = DEFAULT_ELEVATION_THRESHOLDS[0],
        day_elevation: float = DEFAULT_ELEVATION_THRESHOLDS[1],
        dusk_end_elevation: float = DEFAULT_ELEVATION_THRESHOLDS[2],
        night_elevation: float = DEFAULT_ELEVATION_THRESHOLDS[3],
        max_elevation: float = 65.0,
    ) -> None:
        super().__init__(registry)
        self._dawn_el = dawn_elevation
        self._day_el = day_elevation
        self._dusk_end_el = dusk_end_elevation
        self._night_el = night_elevation
        self._max_el = max(day_elevation + 5.0, max_elevation)

    def _read_sun(self, hass: HomeAssistant) -> tuple[float, bool] | None:
        """Read (elevation, rising) from Home Assistant's `sun.sun` entity."""
        sun_state = hass.states.get("sun.sun")
        if sun_state is None:
            return None
        elevation = sun_state.attributes.get("elevation")
        rising = sun_state.attributes.get("rising")
        if elevation is None or rising is None:
            return None
        try:
            return float(elevation), bool(rising)
        except (TypeError, ValueError):
            return None

    def _classify_solar_band(self, elevation: float, rising: bool) -> tuple[int, float]:
        """Classify (elevation, rising) into (band_index 0..4, local_progress 0..1)."""
        if rising and self._dawn_el <= elevation < self._day_el:
            span = max(0.1, self._day_el - self._dawn_el)
            return 0, _clamp01((elevation - self._dawn_el) / span)

        if elevation >= self._day_el:
            span = max(0.1, self._max_el - self._day_el)
            norm = _clamp01((elevation - self._day_el) / span)
            local = norm * 0.5 if rising else 0.5 + (1.0 - norm) * 0.5
            return 1, _clamp01(local)

        if not rising and self._dusk_end_el <= elevation < self._day_el:
            span = max(0.1, self._day_el - self._dusk_end_el)
            return 2, _clamp01((self._day_el - elevation) / span)

        if not rising and self._night_el <= elevation < self._dusk_end_el:
            span = max(0.1, self._dusk_end_el - self._night_el)
            return 3, _clamp01((self._dusk_end_el - elevation) / span)

        # Band 4: Nocturnal arc (descending below night_el -> nadir -30° -> rising to dawn_el)
        if not rising:
            local = _clamp01((self._night_el - elevation) / 18.0) * 0.5
        else:
            local = 0.5 + _clamp01((elevation - (-30.0)) / max(0.1, self._dawn_el - (-30.0))) * 0.5
        return 4, _clamp01(local)

    def compute_context(self, hass: HomeAssistant, now: datetime) -> LightStateContext:
        """Compute LightStateContext from `sun.sun` (or clock fallback if unavailable)."""
        total_phases = len(self._registry)
        sun_data = self._read_sun(hass)

        if sun_data is None:
            _LOGGER.debug("sun.sun state unavailable; falling back to clock fraction")
            seconds = now.hour * 3600 + now.minute * 60 + now.second
            shifted = (seconds - 6 * 3600) % 86400
            cycle = shifted / 86400.0
            scaled = _clamp01(cycle) * total_phases
            phase_idx = min(int(scaled), total_phases - 1)
            progress = _clamp01(scaled - phase_idx)
        else:
            elevation, rising = sun_data
            band, local_progress = self._classify_solar_band(elevation, rising)
            if total_phases >= 5:
                if band < 4:
                    phase_idx = band
                    progress = local_progress
                else:
                    night_slots = total_phases - 4
                    scaled_night = local_progress * night_slots
                    offset = min(int(scaled_night), night_slots - 1)
                    phase_idx = 4 + offset
                    progress = _clamp01(scaled_night - offset)
            else:
                cycle = (band + local_progress) / 5.0
                scaled = _clamp01(cycle) * total_phases
                phase_idx = min(int(scaled), total_phases - 1)
                progress = _clamp01(scaled - phase_idx)

        current_phase = self._registry.at_index(phase_idx)
        next_phase = self._registry.next_phase(current_phase.phase_id)

        return LightStateContext(
            phase_id=current_phase.phase_id,
            next_phase_id=next_phase.phase_id,
            progress=progress,
            timestamp=now,
        )
