"""Tests for PhaseRegistry (Single Source of Truth & dynamic extensibility)."""

from __future__ import annotations

import pytest

from custom_components.zonelight.phases import PhaseDefinition, PhaseRegistry


def test_default_five_phases() -> None:
    """Default registry contains the 5 standard circadian phases."""
    registry = PhaseRegistry()
    assert len(registry) == 5
    assert registry.phase_ids == ["morning", "day", "dusk", "evening", "night"]
    assert registry.get("morning").z2m_scene_id == 1
    assert registry.get("night").z2m_scene_id == 5


def test_dynamic_sixth_phase_updates_wrap_around() -> None:
    """Adding a 6th phase dynamically updates wrap-around math (% len(phases))."""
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

    assert len(registry) == 6
    assert registry.phase_ids[-1] == "deep_night"
    assert registry.next_phase("night").phase_id == "deep_night"
    assert registry.next_phase("deep_night").phase_id == "morning"
    assert registry.prev_phase("morning").phase_id == "deep_night"


def test_duplicate_phase_rejected() -> None:
    """Registering a duplicate phase_id raises ValueError."""
    registry = PhaseRegistry()
    with pytest.raises(ValueError, match="Duplicate phase_id"):
        registry.register(
            PhaseDefinition(
                phase_id="morning",
                z2m_scene_id=99,
                name="Duplicate",
                default_brightness_pct=50,
                default_color_temp_kelvin=3000,
            )
        )


def test_nearest_available_phase_circular_distance() -> None:
    """nearest_available_phase resolves closest calibrated phase cleanly."""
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
    # deep_night is adjacent to both 'night' (idx 4) and 'morning' (idx 0)
    nearest = registry.nearest_available_phase("deep_night", ["day", "evening", "night"])
    assert nearest is not None
    assert nearest.phase_id == "night"
