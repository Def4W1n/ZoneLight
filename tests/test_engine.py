"""Tests for Layer 1 Time Engine providers (Astronomical, Fixed, Hybrid)."""

from __future__ import annotations

from datetime import datetime, time, timezone

from homeassistant.core import HomeAssistant

from custom_components.zonelight.engine import (
    AstronomicalTimeProvider,
    FixedScheduleTimeProvider,
    HybridBounds,
    HybridTimeProvider,
    ScheduleSlot,
)
from custom_components.zonelight.phases import PhaseDefinition, PhaseRegistry


def test_astronomical_provider_transitions(hass: HomeAssistant) -> None:
    """AstronomicalTimeProvider transitions cleanly across solar elevation bands."""
    registry = PhaseRegistry()
    provider = AstronomicalTimeProvider(registry)
    now = datetime(2026, 6, 21, 12, 0, tzinfo=timezone.utc)

    # Morning (rising, low sun)
    hass.states.async_set("sun.sun", "above_horizon", {"elevation": 5.0, "rising": True})
    ctx = provider.compute_context(hass, now)
    assert ctx.phase_id == "morning"
    assert ctx.next_phase_id == "day"
    assert 0.0 <= ctx.progress <= 1.0

    # Day (high sun)
    hass.states.async_set("sun.sun", "above_horizon", {"elevation": 45.0, "rising": True})
    ctx = provider.compute_context(hass, now)
    assert ctx.phase_id == "day"
    assert ctx.next_phase_id == "dusk"
    assert 0.0 <= ctx.progress <= 1.0

    # Dusk (setting, moderate sun)
    hass.states.async_set("sun.sun", "above_horizon", {"elevation": 4.0, "rising": False})
    ctx = provider.compute_context(hass, now)
    assert ctx.phase_id == "dusk"
    assert ctx.next_phase_id == "evening"

    # Evening (setting, twilight)
    hass.states.async_set("sun.sun", "below_horizon", {"elevation": -8.0, "rising": False})
    ctx = provider.compute_context(hass, now)
    assert ctx.phase_id == "evening"
    assert ctx.next_phase_id == "night"

    # Night (deep below horizon)
    hass.states.async_set("sun.sun", "below_horizon", {"elevation": -20.0, "rising": False})
    ctx = provider.compute_context(hass, now)
    assert ctx.phase_id == "night"
    assert ctx.next_phase_id == "morning"


def test_astronomical_provider_scales_to_six_phases(hass: HomeAssistant) -> None:
    """Adding a 6th phase dynamically partitions the astronomical cycle without hardcoding."""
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
    provider = AstronomicalTimeProvider(registry)
    now = datetime(2026, 6, 21, 2, 0, tzinfo=timezone.utc)

    # Daylight elevation bands MUST NOT drift when a 6th nocturnal phase is added
    hass.states.async_set("sun.sun", "above_horizon", {"elevation": 45.0, "rising": True})
    assert provider.compute_context(hass, now).phase_id == "day"

    # Below-horizon nocturnal arc subdivides cleanly across 'night' and 'deep_night'
    hass.states.async_set("sun.sun", "below_horizon", {"elevation": -15.0, "rising": True})
    ctx = provider.compute_context(hass, now)
    assert ctx.phase_id == "deep_night"
    assert ctx.next_phase_id == "morning"
    assert 0.0 <= ctx.progress <= 1.0


def test_fixed_schedule_weekday_vs_weekend(hass: HomeAssistant) -> None:
    """FixedScheduleTimeProvider honors separate weekday and weekend schedules."""
    registry = PhaseRegistry()
    weekday_slots = [
        ScheduleSlot(time(6, 0), "morning"),
        ScheduleSlot(time(9, 0), "day"),
        ScheduleSlot(time(18, 0), "dusk"),
        ScheduleSlot(time(20, 0), "evening"),
        ScheduleSlot(time(22, 0), "night"),
    ]
    weekend_slots = [
        ScheduleSlot(time(8, 30), "morning"),
        ScheduleSlot(time(11, 0), "day"),
        ScheduleSlot(time(18, 0), "dusk"),
        ScheduleSlot(time(21, 0), "evening"),
        ScheduleSlot(time(23, 0), "night"),
    ]
    provider = FixedScheduleTimeProvider(
        registry, weekday_slots=weekday_slots, weekend_slots=weekend_slots
    )

    # Monday 07:30 -> weekday 'morning' (progress 0.5 between 06:00 and 09:00)
    monday_730 = datetime(2026, 12, 7, 7, 30, tzinfo=timezone.utc)
    ctx_wd = provider.compute_context(hass, monday_730)
    assert ctx_wd.phase_id == "morning"
    assert ctx_wd.next_phase_id == "day"
    assert abs(ctx_wd.progress - 0.5) < 0.01

    # Saturday 07:30 -> still weekend 'night' (before 08:30)
    saturday_730 = datetime(2026, 12, 12, 7, 30, tzinfo=timezone.utc)
    ctx_we = provider.compute_context(hass, saturday_730)
    assert ctx_we.phase_id == "night"
    assert ctx_we.next_phase_id == "morning"


def test_hybrid_provider_clamps_solar_events(hass: HomeAssistant) -> None:
    """HybridTimeProvider clamps extreme solar sunrise/sunset to configured time bounds."""
    registry = PhaseRegistry()
    bounds = HybridBounds(
        earliest_day_start=time(6, 30),
        latest_day_start=time(8, 0),
        earliest_evening_start=time(17, 30),
        latest_evening_start=time(21, 0),
        night_start=time(22, 30),
    )
    provider = HybridTimeProvider(registry, bounds=bounds)

    # Extreme summer sunrise at 04:30 -> clamped to 06:30
    hass.states.async_set(
        "sun.sun",
        "above_horizon",
        {
            "next_rising": "2026-06-21T04:30:00+00:00",
            "next_setting": "2026-06-21T21:45:00+00:00",
        },
    )

    # At 05:30, sunrise is clamped to 06:30 so we should still be in 'night'
    ctx_early = provider.compute_context(
        hass, datetime(2026, 6, 21, 5, 30, tzinfo=timezone.utc)
    )
    assert ctx_early.phase_id == "night"

    # At 07:00, past clamped sunrise 06:30 -> 'morning'
    ctx_morning = provider.compute_context(
        hass, datetime(2026, 6, 21, 7, 0, tzinfo=timezone.utc)
    )
    assert ctx_morning.phase_id == "morning"
