"""Pluggable curve strategy interface for resolving LightStateContext -> ColorTarget.

v0.1 ships `DiscretePhaseCurve` (discrete phase jumps).
v0.2 can drop in `InterpolatedCurve` using `context.progress` and `context.next_phase_id`
without modifying Rooms, Proxy Lights, Switches, or ParameterDriver.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from ..models import ColorTarget, LightStateContext
from ..phases import PhaseRegistry


class BaseCurveStrategy(ABC):
    """Abstract strategy mapping (PhaseRegistry, LightStateContext) -> ColorTarget."""

    @abstractmethod
    def compute_target(
        self, registry: PhaseRegistry, context: LightStateContext
    ) -> ColorTarget:
        """Compute target brightness and color parameters for `context`."""


class DiscretePhaseCurve(BaseCurveStrategy):
    """v0.1 discrete curve: returns the exact defaults of `context.phase_id`."""

    def compute_target(
        self, registry: PhaseRegistry, context: LightStateContext
    ) -> ColorTarget:
        phase = registry.get(context.phase_id)
        return ColorTarget(
            brightness_255=phase.default_brightness_255,
            color_temp_kelvin=phase.default_color_temp_kelvin,
            hs_color=phase.default_hs_color,
        )
