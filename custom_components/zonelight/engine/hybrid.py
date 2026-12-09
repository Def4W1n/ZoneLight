"""Hybrid Time Provider: solar events clamped by earliest/latest wall-clock boundaries."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time

from homeassistant.core import HomeAssistant

from ..models import LightStateContext
from ..phases import PhaseRegistry
from .astronomical import AstronomicalTimeProvider
from .base import BaseTimeProvider
from .fixed import FixedScheduleTimeProvider, ScheduleSlot


@dataclass(frozen=True, slots=True)
class HybridBounds:
    """Earliest/latest wall-clock clamp boundaries for solar transitions."""

    earliest_day_start: time = time(6, 0)
    latest_day_start: time = time(8, 30)
    earliest_evening_start: time = time(17, 0)
    latest_evening_start: time = time(21, 30)
    night_start: time = time(22, 30)


def _time_to_seconds(t: time) -> int:
    return t.hour * 3600 + t.minute * 60 + t.second


def _clamp_seconds(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


class HybridTimeProvider(BaseTimeProvider):
    """Combines solar sunrise/sunset events with hard earliest/latest time bounds.

    Computes effective sunrise/sunset timestamps clamped to `HybridBounds`, then
    distributes all registered phases in `PhaseRegistry` across the clamped day
    and night windows.
    """

    def __init__(
        self,
        registry: PhaseRegistry,
        *,
        bounds: HybridBounds | None = None,
    ) -> None:
        super().__init__(registry)
        self._bounds = bounds or HybridBounds()
        self._astro_fallback = AstronomicalTimeProvider(registry)

    def _parse_sun_time_seconds(
        self,
        hass: HomeAssistant,
        attr_name: str,
        default_t: time,
        now: datetime,
    ) -> int:
        """Extract local seconds-since-midnight from a `sun.sun` ISO timestamp attribute."""
        sun_state = hass.states.get("sun.sun")
        if sun_state is None:
            return _time_to_seconds(default_t)
        raw = sun_state.attributes.get(attr_name)
        if not isinstance(raw, str):
            return _time_to_seconds(default_t)
        try:
            dt = datetime.fromisoformat(raw)
            if dt.tzinfo is not None and now.tzinfo is not None:
                dt = dt.astimezone(now.tzinfo)
            return dt.hour * 3600 + dt.minute * 60 + dt.second
        except ValueError:
            return _time_to_seconds(default_t)

    def compute_context(self, hass: HomeAssistant, now: datetime) -> LightStateContext:
        """Compute LightStateContext using clamped solar boundaries."""
        if hass.states.get("sun.sun") is None:
            return self._astro_fallback.compute_context(hass, now)

        sunrise_raw = self._parse_sun_time_seconds(
            hass, "next_rising", self._bounds.earliest_day_start, now
        )
        sunset_raw = self._parse_sun_time_seconds(
            hass, "next_setting", self._bounds.earliest_evening_start, now
        )

        clamped_sunrise = _clamp_seconds(
            sunrise_raw,
            _time_to_seconds(self._bounds.earliest_day_start),
            _time_to_seconds(self._bounds.latest_day_start),
        )
        clamped_sunset = _clamp_seconds(
            sunset_raw,
            _time_to_seconds(self._bounds.earliest_evening_start),
            _time_to_seconds(self._bounds.latest_evening_start),
        )
        night_sec = max(clamped_sunset + 1800, _time_to_seconds(self._bounds.night_start))
        night_sec = min(night_sec, 23 * 3600 + 55 * 60)

        phases = self._registry.ordered_phases()
        total = len(phases)

        if total == 1:
            p = phases[0]
            return LightStateContext(
                phase_id=p.phase_id,
                next_phase_id=p.phase_id,
                progress=0.0,
                timestamp=now,
            )

        # Build dynamic anchors spanning clamped_sunrise -> clamped_sunset -> night_sec
        # Anchor 0 starts at clamped_sunrise; last anchor starts at night_sec.
        # Intermediate anchors interpolate cleanly across sunrise..sunset..night.
        anchors: list[int] = []
        if total == 2:
            anchors = [clamped_sunrise, night_sec]
        else:
            # First half of phases span sunrise -> sunset, remaining span sunset -> night
            day_slots = max(1, total // 2)
            eve_slots = total - day_slots
            for i in range(day_slots):
                frac = i / day_slots
                anchors.append(int(clamped_sunrise + frac * (clamped_sunset - clamped_sunrise)))
            for j in range(eve_slots):
                frac = j / max(1, eve_slots - 1) if eve_slots > 1 else 0.0
                anchors.append(int(clamped_sunset + frac * (night_sec - clamped_sunset)))

        slots = [
            ScheduleSlot(
                start=time(hour=(sec // 3600) % 24, minute=(sec % 3600) // 60, second=sec % 60),
                phase_id=phase.phase_id,
            )
            for sec, phase in zip(anchors, phases, strict=True)
        ]

        schedule_engine = FixedScheduleTimeProvider(
            self._registry, weekday_slots=slots, weekend_slots=slots
        )
        return schedule_engine.compute_context(hass, now)
