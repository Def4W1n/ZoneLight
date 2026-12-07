"""Fixed Schedule Time Provider with weekday/weekend support."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time

from homeassistant.core import HomeAssistant

from ..models import LightStateContext
from ..phases import PhaseRegistry
from .base import BaseTimeProvider


@dataclass(frozen=True, slots=True)
class ScheduleSlot:
    """A single time-of-day trigger mapping a start time to a registered phase_id."""

    start: time
    phase_id: str

    @property
    def start_seconds(self) -> int:
        return self.start.hour * 3600 + self.start.minute * 60 + self.start.second


def _build_default_slots(
    registry: PhaseRegistry, *, start_hour: int = 6
) -> list[ScheduleSlot]:
    """Generate evenly distributed schedule slots for all phases in `registry`."""
    phases = registry.ordered_phases()
    count = len(phases)
    # Distribute across active waking hours (start_hour -> 23:00), wrapping smoothly
    total_minutes = (23 - start_hour) * 60
    step = total_minutes / max(1, count)
    slots: list[ScheduleSlot] = []
    for idx, phase in enumerate(phases):
        minutes_from_midnight = int(start_hour * 60 + idx * step) % (24 * 60)
        slots.append(
            ScheduleSlot(
                start=time(hour=minutes_from_midnight // 60, minute=minutes_from_midnight % 60),
                phase_id=phase.phase_id,
            )
        )
    return sorted(slots, key=lambda s: s.start_seconds)


class FixedScheduleTimeProvider(BaseTimeProvider):
    """Time-of-day schedule provider supporting distinct weekday & weekend schedules."""

    def __init__(
        self,
        registry: PhaseRegistry,
        *,
        weekday_slots: list[ScheduleSlot] | None = None,
        weekend_slots: list[ScheduleSlot] | None = None,
    ) -> None:
        super().__init__(registry)
        self._weekday_slots = self._validate_and_sort(
            weekday_slots if weekday_slots is not None else _build_default_slots(registry, start_hour=6)
        )
        self._weekend_slots = self._validate_and_sort(
            weekend_slots if weekend_slots is not None else _build_default_slots(registry, start_hour=8)
        )

    def _validate_and_sort(self, slots: list[ScheduleSlot]) -> list[ScheduleSlot]:
        """Validate that all referenced phase_ids exist in PhaseRegistry and sort by time."""
        valid = [s for s in slots if s.phase_id in self._registry]
        if not valid:
            raise ValueError("FixedScheduleTimeProvider requires at least one valid ScheduleSlot")
        return sorted(valid, key=lambda s: s.start_seconds)

    def _slots_for_day(self, now: datetime) -> list[ScheduleSlot]:
        """Return weekend slots for Saturday (5) / Sunday (6), else weekday slots."""
        if now.weekday() >= 5:
            return self._weekend_slots
        return self._weekday_slots

    def compute_context(self, hass: HomeAssistant, now: datetime) -> LightStateContext:
        """Determine active schedule slot, next phase, and normalized progress."""
        del hass  # Fixed schedule depends only on timestamp and registry
        slots = self._slots_for_day(now)
        now_sec = now.hour * 3600 + now.minute * 60 + now.second

        # Find the last slot whose start_seconds <= now_sec; wrap to last slot if before first.
        active_idx = len(slots) - 1
        for idx, slot in enumerate(slots):
            if slot.start_seconds <= now_sec:
                active_idx = idx
            else:
                break

        current_slot = slots[active_idx]
        next_slot = slots[(active_idx + 1) % len(slots)]

        start_sec = current_slot.start_seconds
        end_sec = next_slot.start_seconds

        # Compute elapsed and duration handling midnight wrap-around
        if end_sec > start_sec:
            duration = end_sec - start_sec
            elapsed = now_sec - start_sec
        else:
            duration = (86400 - start_sec) + end_sec
            elapsed = (now_sec - start_sec) if now_sec >= start_sec else (86400 - start_sec) + now_sec

        progress = max(0.0, min(1.0, elapsed / max(1, duration)))

        return LightStateContext(
            phase_id=current_slot.phase_id,
            next_phase_id=next_slot.phase_id,
            progress=progress,
            timestamp=now,
        )
