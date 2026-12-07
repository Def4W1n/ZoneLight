"""Single Source of Truth for circadian phases (PhaseRegistry)."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from .const import DEFAULT_PHASES


@dataclass(frozen=True, slots=True)
class PhaseDefinition:
    """Immutable definition of a single circadian phase."""

    phase_id: str
    z2m_scene_id: int
    name: str
    default_brightness_pct: int
    default_color_temp_kelvin: int
    default_hs_color: tuple[float, float] | None = None

    @property
    def default_brightness_255(self) -> int:
        """Convert 1..100% brightness into Home Assistant's 0..255 scale."""
        clamped = max(1, min(100, self.default_brightness_pct))
        return round(clamped * 255 / 100)


class PhaseRegistry:
    """Central ordered registry of all circadian phases.

    All layers MUST query this registry instead of hardcoding phase names,
    IDs, or counts. Adding or removing a phase here automatically updates
    Room select options, modulo wrap-around cycling, Calibration Wizard steps,
    and SceneDriver fallback resolution.
    """

    def __init__(self, phases: Iterable[PhaseDefinition] | None = None) -> None:
        self._phases: list[PhaseDefinition] = []
        self._by_id: dict[str, PhaseDefinition] = {}
        self._index_by_id: dict[str, int] = {}

        source = phases if phases is not None else self._build_default_phases()
        for phase in source:
            self.register(phase)

        if not self._phases:
            raise ValueError("PhaseRegistry must contain at least one phase")

    @staticmethod
    def _build_default_phases() -> list[PhaseDefinition]:
        """Construct default PhaseDefinition objects from const.DEFAULT_PHASES."""
        result: list[PhaseDefinition] = []
        for raw in DEFAULT_PHASES:
            hs_raw = raw.get("default_hs_color")
            hs_color: tuple[float, float] | None = None
            if isinstance(hs_raw, (list, tuple)) and len(hs_raw) == 2:
                hs_color = (float(hs_raw[0]), float(hs_raw[1]))
            result.append(
                PhaseDefinition(
                    phase_id=str(raw["phase_id"]),
                    z2m_scene_id=int(raw["z2m_scene_id"]),  # type: ignore[arg-type]
                    name=str(raw["name"]),
                    default_brightness_pct=int(raw["default_brightness_pct"]),  # type: ignore[arg-type]
                    default_color_temp_kelvin=int(raw["default_color_temp_kelvin"]),  # type: ignore[arg-type]
                    default_hs_color=hs_color,
                )
            )
        return result

    @classmethod
    def from_config(cls, raw_phases: list[dict[str, Any]] | None) -> PhaseRegistry:
        """Create a PhaseRegistry from optional user-configured phase dicts."""
        if not raw_phases:
            return cls()
        parsed: list[PhaseDefinition] = []
        for raw in raw_phases:
            hs_raw = raw.get("default_hs_color")
            hs_color: tuple[float, float] | None = None
            if isinstance(hs_raw, (list, tuple)) and len(hs_raw) == 2:
                hs_color = (float(hs_raw[0]), float(hs_raw[1]))
            parsed.append(
                PhaseDefinition(
                    phase_id=str(raw["phase_id"]),
                    z2m_scene_id=int(raw["z2m_scene_id"]),
                    name=str(raw.get("name", raw["phase_id"])),
                    default_brightness_pct=int(raw["default_brightness_pct"]),
                    default_color_temp_kelvin=int(raw["default_color_temp_kelvin"]),
                    default_hs_color=hs_color,
                )
            )
        return cls(parsed)

    def register(self, phase: PhaseDefinition) -> None:
        """Register a new phase dynamically at the end of the ordered sequence."""
        if phase.phase_id in self._by_id:
            raise ValueError(f"Duplicate phase_id '{phase.phase_id}' in PhaseRegistry")
        idx = len(self._phases)
        self._phases.append(phase)
        self._by_id[phase.phase_id] = phase
        self._index_by_id[phase.phase_id] = idx

    def __len__(self) -> int:
        return len(self._phases)

    def __iter__(self) -> Iterator[PhaseDefinition]:
        return iter(self._phases)

    def __contains__(self, phase_id: object) -> bool:
        return isinstance(phase_id, str) and phase_id in self._by_id

    @property
    def phase_ids(self) -> list[str]:
        """Ordered list of all registered phase IDs."""
        return [p.phase_id for p in self._phases]

    def ordered_phases(self) -> tuple[PhaseDefinition, ...]:
        """Return an immutable snapshot of all registered phases in order."""
        return tuple(self._phases)

    def get(self, phase_id: str) -> PhaseDefinition:
        """Return the PhaseDefinition for `phase_id` or raise KeyError."""
        return self._by_id[phase_id]

    def index_of(self, phase_id: str) -> int:
        """Return zero-based order index of `phase_id`."""
        return self._index_by_id[phase_id]

    def at_index(self, index: int) -> PhaseDefinition:
        """Return the PhaseDefinition at modulo-wrapped `index`."""
        return self._phases[index % len(self._phases)]

    def next_phase(self, phase_id: str) -> PhaseDefinition:
        """Return the next phase using modulo wrap-around (% len(phases))."""
        idx = self._index_by_id[phase_id]
        return self._phases[(idx + 1) % len(self._phases)]

    def prev_phase(self, phase_id: str) -> PhaseDefinition:
        """Return the previous phase using modulo wrap-around (% len(phases))."""
        idx = self._index_by_id[phase_id]
        return self._phases[(idx - 1) % len(self._phases)]

    def nearest_available_phase(
        self, target_phase_id: str, available_phase_ids: Iterable[str]
    ) -> PhaseDefinition | None:
        """Find the closest registered phase in circular distance from `target_phase_id`."""
        available = [pid for pid in available_phase_ids if pid in self._index_by_id]
        if not available or target_phase_id not in self._index_by_id:
            return None

        total = len(self._phases)
        target_idx = self._index_by_id[target_phase_id]

        def _circular_distance(candidate_id: str) -> tuple[int, int]:
            cand_idx = self._index_by_id[candidate_id]
            raw_dist = abs(target_idx - cand_idx)
            circ_dist = min(raw_dist, total - raw_dist)
            return (circ_dist, cand_idx)

        best_id = min(available, key=_circular_distance)
        return self._by_id[best_id]
