"""Abstract base interface for Layer 1 Time Engine providers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

from homeassistant.core import HomeAssistant

from ..models import LightStateContext
from ..phases import PhaseRegistry


class BaseTimeProvider(ABC):
    """Abstract base class for pluggable circadian time providers.

    Layer 1 contract:
    - MUST NOT import from rooms/, inputs/, lights/, or drivers/.
    - MUST compute `LightStateContext` dynamically from `PhaseRegistry`.
    """

    def __init__(self, registry: PhaseRegistry) -> None:
        self._registry = registry

    @property
    def registry(self) -> PhaseRegistry:
        """Return the PhaseRegistry used by this provider."""
        return self._registry

    @abstractmethod
    def compute_context(
        self,
        hass: HomeAssistant,
        now: datetime,
    ) -> LightStateContext:
        """Compute the current LightStateContext for the given timestamp."""
