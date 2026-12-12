"""RoomController: Per-room circadian state machine with Anti-Zombie protection."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
import time
from typing import Any

from homeassistant.components.light import ATTR_BRIGHTNESS
from homeassistant.const import STATE_ON
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

from ..const import (
    DEFAULT_ANTI_ZOMBIE_WINDOW_S,
    DEFAULT_DIM_STEP_PCT,
    DEFAULT_PRESET_OVERRIDE_TIMEOUT_S,
    DEFAULT_SMOOTH_DIM_INTERVAL_S,
    DEFAULT_SMOOTH_DIM_MAX_DURATION_S,
    DEFAULT_SMOOTH_DIM_STEP_PCT,
    DEFAULT_SYNC_ON_EXTERNAL_TURN_ON,
    DRIVER_PARAMETER,
    PHASE_DAY,
)
from ..drivers.base import BaseOutputDriver
from ..models import CommandPriority, LightConfig, LightStateContext, RoomConfig, RoomMode
from ..phases import PhaseRegistry
from ..trace import EventTraceBuffer

_LOGGER = logging.getLogger(__name__)


class RoomController:
    """Manages circadian phase state, overrides, and active-light sync for one Room.

    Architectural invariants enforced:
    - Phase cycling uses `PhaseRegistry` (`% len(phases)`), never hardcoded counts.
    - Phase sync updates ONLY individual lights currently reporting `"on"` and NOT
      inside an Anti-Zombie turn-off lockout window (never light groups).
    - Auto-reset clears `PHASE_OVERRIDE` -> `AUTO` only after ALL bound physical
      lights remain `"off"` past the Anti-Zombie debounce window.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        config: RoomConfig,
        registry: PhaseRegistry,
        *,
        anti_zombie_window_s: float = DEFAULT_ANTI_ZOMBIE_WINDOW_S,
        preset_override_timeout_s: float = DEFAULT_PRESET_OVERRIDE_TIMEOUT_S,
        sync_on_external_turn_on: bool = DEFAULT_SYNC_ON_EXTERNAL_TURN_ON,
        monotonic_fn: Callable[[], float] | None = None,
        trace: EventTraceBuffer | None = None,
    ) -> None:
        self._hass = hass
        self._config = config
        self._registry = registry
        self._anti_zombie_window_s = max(0.0, anti_zombie_window_s)
        self._preset_override_timeout_s = max(0.0, float(preset_override_timeout_s))
        self._sync_on_external_turn_on = sync_on_external_turn_on
        self._monotonic: Callable[[], float] = monotonic_fn or time.monotonic
        self._trace: EventTraceBuffer | None = trace

        self._mode: RoomMode = RoomMode.AUTO
        self._global_context: LightStateContext = LightStateContext(
            phase_id=registry.at_index(0).phase_id,
            next_phase_id=registry.next_phase(registry.at_index(0).phase_id).phase_id,
            progress=0.0,
            timestamp=dt_util.now(),
        )
        self._override_phase_id: str | None = None

        self._lights: dict[str, tuple[LightConfig, BaseOutputDriver]] = {}
        self._turn_off_lockouts: dict[str, float] = {}
        self._internal_turn_on_ts: dict[str, float] = {}
        self._manual_dim_brightness: dict[str, int] = {}
        self._auto_reset_task: asyncio.Task[None] | None = None
        self._dim_task: asyncio.Task[None] | None = None
        self._dim_direction: dict[str, int] = {}
        self._unsub_state_tracker: Callable[[], None] | None = None
        self._listeners: list[Callable[[], None]] = []

    @property
    def room_id(self) -> str:
        return self._config.room_id

    @property
    def name(self) -> str:
        return self._config.name

    @property
    def mode(self) -> RoomMode:
        return self._mode

    @property
    def is_override_active(self) -> bool:
        return self._mode == RoomMode.PHASE_OVERRIDE

    @property
    def registry(self) -> PhaseRegistry:
        return self._registry

    @property
    def current_phase_id(self) -> str:
        """Return the effective phase_id for this room."""
        if self._mode == RoomMode.PHASE_OVERRIDE and self._override_phase_id is not None:
            return self._override_phase_id
        return self._global_context.phase_id

    @property
    def effective_context(self) -> LightStateContext:
        """Return the LightStateContext reflecting any active room override."""
        if self._mode == RoomMode.PHASE_OVERRIDE and self._override_phase_id is not None:
            next_phase = self._registry.next_phase(self._override_phase_id)
            return LightStateContext(
                phase_id=self._override_phase_id,
                next_phase_id=next_phase.phase_id,
                progress=0.0,
                timestamp=dt_util.now(),
            )
        return self._global_context

    @property
    def light_configs(self) -> list[LightConfig]:
        return [cfg for cfg, _driver in self._lights.values()]

    def bind_light(self, light: LightConfig, driver: BaseOutputDriver) -> None:
        """Bind an individual physical light and its Output Driver to this room."""
        self._lights[light.entity_id] = (light, driver)

    def add_listener(self, update_callback: Callable[[], None]) -> Callable[[], None]:
        """Register an entity listener notified on room state/phase changes."""
        self._listeners.append(update_callback)

        def _remove() -> None:
            if update_callback in self._listeners:
                self._listeners.remove(update_callback)

        return _remove

    def _notify_listeners(self) -> None:
        for cb in list(self._listeners):
            cb()

    def async_start_tracking(self) -> None:
        """Start listening to physical light state changes for Anti-Zombie auto-reset."""
        self.async_stop_tracking()
        entity_ids = list(self._lights.keys())
        if not entity_ids:
            return

        @callback
        def _on_state_change(event: Event) -> None:
            entity_id = event.data.get("entity_id")
            old_state = event.data.get("old_state")
            new_state = event.data.get("new_state")
            old_state_val = old_state.state if old_state is not None else None
            new_state_val = new_state.state if new_state is not None else None
            if isinstance(entity_id, str):
                self._handle_light_state_change(
                    entity_id, new_state_val, old_state_val
                )

        self._unsub_state_tracker = async_track_state_change_event(
            self._hass, entity_ids, _on_state_change
        )

    def async_stop_tracking(self) -> None:
        """Stop state tracking and cancel any pending auto-reset or dimming tasks."""
        if self._unsub_state_tracker is not None:
            self._unsub_state_tracker()
            self._unsub_state_tracker = None
        self._cancel_auto_reset_timer()
        self.async_stop_dimming()

    def resolve_group_members(self, light_cfg: LightConfig) -> list[str]:
        """Resolve member bulb entity IDs for a configured light.

        - `fixture_group`: returns `[]` (acts as a single luminaire with no child lights).
        - `zone_group`: returns explicit `member_entity_ids` if configured, falling back
          to the entity's HA `entity_id` attribute if present.
        - `individual`: returns `[]`.
        """
        if not light_cfg.is_zone_group:
            return []

        if light_cfg.member_entity_ids:
            return list(light_cfg.member_entity_ids)

        state = self._hass.states.get(light_cfg.entity_id)
        if state is not None:
            raw_members = state.attributes.get("entity_id")
            if isinstance(raw_members, (list, tuple)):
                return [str(m) for m in raw_members if isinstance(m, str)]

        return []

    def _expand_zone_group_tree(
        self, light_cfg: LightConfig, _visited: set[str] | None = None
    ) -> tuple[list[str], set[str]]:
        """Recursively resolve a zone_group into (leaf_entities_to_check, all_covered_ids).

        Handles nested zone_groups (e.g. 'All Room' -> 'All Chandeliers' + 'All Lamps'
        -> fixture_groups + individual bulbs) safely without cycles or duplicate leaves.
        """
        visited = set(_visited) if _visited is not None else set()
        if light_cfg.entity_id in visited:
            return [], set()
        visited.add(light_cfg.entity_id)

        direct = self.resolve_group_members(light_cfg)
        if not direct:
            return [], set()

        leaves: list[str] = []
        seen_leaves: set[str] = set()
        covered: set[str] = set()
        for member_eid in direct:
            if member_eid in visited:
                _LOGGER.warning(
                    "Room '%s': cyclic zone_group reference detected (%s -> %s); skipping",
                    self.room_id,
                    light_cfg.entity_id,
                    member_eid,
                )
                continue
            covered.add(member_eid)
            sub_entry = self._lights.get(member_eid)
            if sub_entry is not None and sub_entry[0].is_zone_group:
                sub_direct = self.resolve_group_members(sub_entry[0])
                if sub_direct:
                    sub_leaves, sub_covered = self._expand_zone_group_tree(
                        sub_entry[0], visited
                    )
                    for leaf in sub_leaves:
                        if leaf not in seen_leaves:
                            seen_leaves.add(leaf)
                            leaves.append(leaf)
                    covered.update(sub_covered)
                elif member_eid not in seen_leaves:
                    seen_leaves.add(member_eid)
                    leaves.append(member_eid)
            elif member_eid not in seen_leaves:
                seen_leaves.add(member_eid)
                leaves.append(member_eid)
        return leaves, covered

    def _sorted_zone_groups(
        self,
    ) -> list[tuple[int, str, LightConfig, BaseOutputDriver, list[str], set[str]]]:
        """Return all bound zone_groups sorted top-down (largest leaf count first)."""
        zone_groups: list[
            tuple[int, str, LightConfig, BaseOutputDriver, list[str], set[str]]
        ] = []
        for entity_id, (light_cfg, driver) in self._lights.items():
            if light_cfg.is_zone_group:
                leaves, tree_covered = self._expand_zone_group_tree(light_cfg)
                zone_groups.append(
                    (len(leaves), entity_id, light_cfg, driver, leaves, tree_covered)
                )
        zone_groups.sort(key=lambda item: (item[0], len(item[5])), reverse=True)
        return zone_groups

    def record_turn_off(self, entity_id: str) -> None:
        """Mark `entity_id` (and nested members / fully-off parent zone_groups) as turned off."""
        deadline = self._monotonic() + self._anti_zombie_window_s
        self._turn_off_lockouts[entity_id] = deadline
        self._manual_dim_brightness.pop(entity_id, None)

        entry = self._lights.get(entity_id)
        if entry is not None and entry[0].is_zone_group:
            _leaves, covered = self._expand_zone_group_tree(entry[0])
            for member_eid in covered:
                self._turn_off_lockouts[member_eid] = deadline
                self._manual_dim_brightness.pop(member_eid, None)

        # Propagate lockout upward to any ancestor zone_group whose leaves are now all off/locked
        for group_eid, (group_cfg, _driver) in self._lights.items():
            if not group_cfg.is_zone_group or group_eid == entity_id:
                continue
            leaves, covered = self._expand_zone_group_tree(group_cfg)
            if entity_id in covered and leaves and not any(
                self._is_light_effectively_on(leaf) for leaf in leaves
            ):
                self._turn_off_lockouts[group_eid] = deadline
                self._manual_dim_brightness.pop(group_eid, None)

        if self._mode == RoomMode.MANUAL_DIM and not self._manual_dim_brightness:
            self._mode = RoomMode.AUTO
            self._notify_listeners()

        _LOGGER.debug(
            "Room '%s': anti-zombie lockout set for %s (%.1fs)",
            self.room_id,
            entity_id,
            self._anti_zombie_window_s,
        )
        if self._all_lights_effectively_off():
            self._schedule_auto_reset()

    def record_internal_turn_on(self, entity_id: str) -> None:
        """Record a recent ZoneLight-initiated turn-on so external sync does not double-fire."""
        deadline = self._monotonic() + 3.0
        self._internal_turn_on_ts[entity_id] = deadline
        entry = self._lights.get(entity_id)
        if entry is not None and entry[0].is_zone_group:
            _leaves, covered = self._expand_zone_group_tree(entry[0])
            for member_eid in covered:
                self._internal_turn_on_ts[member_eid] = deadline

    def _is_recent_internal_turn_on(self, entity_id: str) -> bool:
        deadline = self._internal_turn_on_ts.get(entity_id)
        if deadline is None:
            return False
        if self._monotonic() < deadline:
            return True
        self._internal_turn_on_ts.pop(entity_id, None)
        return False

    def record_manual_dim(self, entity_id: str, brightness: int) -> None:
        """Lock user-adjusted brightness for `entity_id` (RoomMode.MANUAL_DIM)."""
        clamped = max(1, min(255, int(brightness)))
        self._manual_dim_brightness[entity_id] = clamped
        entry = self._lights.get(entity_id)
        if entry is not None and entry[0].is_zone_group:
            _leaves, covered = self._expand_zone_group_tree(entry[0])
            for member_eid in covered:
                self._manual_dim_brightness[member_eid] = clamped
        if self._mode == RoomMode.AUTO:
            self._mode = RoomMode.MANUAL_DIM
            self._notify_listeners()

    def clear_manual_dim(self, entity_id: str) -> None:
        """Clear locked brightness for `entity_id` (and nested members if zone_group)."""
        self._manual_dim_brightness.pop(entity_id, None)
        entry = self._lights.get(entity_id)
        if entry is not None and entry[0].is_zone_group:
            _leaves, covered = self._expand_zone_group_tree(entry[0])
            for member_eid in covered:
                self._manual_dim_brightness.pop(member_eid, None)
        if self._mode == RoomMode.MANUAL_DIM and not self._manual_dim_brightness:
            self._mode = RoomMode.AUTO
            self._notify_listeners()

    def get_locked_brightness(self, entity_id: str) -> int | None:
        """Return locked brightness for `entity_id` if manually dimmed, else None."""
        return self._manual_dim_brightness.get(entity_id)

    def clear_turn_off_lockout(self, entity_id: str) -> None:
        """Clear Anti-Zombie lockout when a light or group is intentionally turned ON."""
        self._turn_off_lockouts.pop(entity_id, None)
        entry = self._lights.get(entity_id)
        if entry is not None and entry[0].is_zone_group:
            _leaves, covered = self._expand_zone_group_tree(entry[0])
            for member_eid in covered:
                self._turn_off_lockouts.pop(member_eid, None)
        # Clear lockout on ancestor zone_groups covering this light (siblings stay locked)
        for group_eid, (group_cfg, _driver) in self._lights.items():
            if not group_cfg.is_zone_group or group_eid == entity_id:
                continue
            _leaves, covered = self._expand_zone_group_tree(group_cfg)
            if entity_id in covered:
                self._turn_off_lockouts.pop(group_eid, None)
        self._cancel_auto_reset_timer()

    def is_in_lockout(self, entity_id: str) -> bool:
        """Return True if `entity_id` is currently within its Anti-Zombie turn-off window."""
        deadline = self._turn_off_lockouts.get(entity_id)
        if deadline is None:
            return False
        if self._monotonic() < deadline:
            return True
        self._turn_off_lockouts.pop(entity_id, None)
        return False

    def _is_light_effectively_on(self, entity_id: str) -> bool:
        """Return True iff physical light reports ON and is NOT in turn-off lockout."""
        if self.is_in_lockout(entity_id):
            return False
        state = self._hass.states.get(entity_id)
        return state is not None and state.state == STATE_ON

    def _all_lights_effectively_off(self) -> bool:
        """Return True if no bound physical light is effectively ON."""
        if not self._lights:
            return False
        return not any(self._is_light_effectively_on(eid) for eid in self._lights)

    def _cancel_auto_reset_timer(self) -> None:
        if self._auto_reset_task is not None and not self._auto_reset_task.done():
            self._auto_reset_task.cancel()
        self._auto_reset_task = None

    def _schedule_auto_reset(
        self, *, delay_s: float | None = None, reason: str = "anti_zombie"
    ) -> None:
        """Schedule auto-reset from PHASE_OVERRIDE -> AUTO after `delay_s` seconds."""
        if self._mode == RoomMode.AUTO:
            return
        wait_s = self._anti_zombie_window_s if delay_s is None else max(0.0, delay_s)
        self._cancel_auto_reset_timer()

        async def _delayed_reset() -> None:
            try:
                if wait_s > 0:
                    await asyncio.sleep(wait_s)
                if self._all_lights_effectively_off() and self._mode != RoomMode.AUTO:
                    _LOGGER.debug(
                        "Room '%s': all lights remained off (%s, %.1fs); "
                        "auto-resetting to AUTO",
                        self.room_id,
                        reason,
                        wait_s,
                    )
                    self._mode = RoomMode.AUTO
                    self._override_phase_id = None
                    if self._trace is not None:
                        self._trace.record(
                            "room",
                            "auto_reset",
                            room_id=self.room_id,
                            reason=reason,
                            delay_s=wait_s,
                        )
                    self._notify_listeners()
            except asyncio.CancelledError:
                pass

        self._auto_reset_task = asyncio.create_task(
            _delayed_reset(), name=f"zonelight_autoreset_{self.room_id}"
        )

    def _handle_light_state_change(
        self,
        entity_id: str,
        new_state: str | None,
        old_state: str | None = None,
    ) -> None:
        """Process physical light state transitions with Anti-Zombie & external sync."""
        if new_state == STATE_ON:
            if self.is_in_lockout(entity_id):
                _LOGGER.debug(
                    "Room '%s': ignoring zombie ON report from %s during lockout",
                    self.room_id,
                    entity_id,
                )
                if self._trace is not None:
                    self._trace.record(
                        "room",
                        "zombie_on_blocked",
                        room_id=self.room_id,
                        entity_id=entity_id,
                    )
                return
            # Legitimate ON event cancels any pending auto-reset
            self._cancel_auto_reset_timer()
            # Optional external turn-on sync (only on real state transition into ON,
            # ignoring initial HA boot restoration and attribute-only updates)
            if (
                self._sync_on_external_turn_on
                and old_state is not None
                and old_state != STATE_ON
                and not self._is_recent_internal_turn_on(entity_id)
            ):
                entry = self._lights.get(entity_id)
                if entry is not None and not entry[0].is_zone_group:
                    if self._trace is not None:
                        self._trace.record(
                            "room",
                            "external_turn_on_sync",
                            room_id=self.room_id,
                            entity_id=entity_id,
                            old_state=old_state,
                        )
                    self._hass.async_create_task(
                        self.async_sync_single_light(entity_id)
                    )
        else:
            self.clear_manual_dim(entity_id)
            if self._all_lights_effectively_off():
                self._schedule_auto_reset()

    async def async_sync_single_light(
        self, entity_id: str, *, priority: int = CommandPriority.NORMAL
    ) -> None:
        """Sync a single light to the room's active circadian phase."""
        entry = self._lights.get(entity_id)
        if entry is None or not self._is_light_effectively_on(entity_id):
            return
        light_cfg, driver = entry
        locked_b = self._manual_dim_brightness.get(entity_id)
        overrides = {ATTR_BRIGHTNESS: locked_b} if locked_b is not None else None
        await driver.async_apply_context(
            light_cfg, self.effective_context, priority=priority, overrides=overrides
        )

    async def async_handle_global_context(self, context: LightStateContext) -> None:
        """Receive a new LightStateContext from Layer 1 Time Engine."""
        prev_phase = self._global_context.phase_id
        self._global_context = context

        if self._mode in (RoomMode.AUTO, RoomMode.MANUAL_DIM) and context.phase_id != prev_phase:
            _LOGGER.debug(
                "Room '%s': global phase transition %s -> %s (mode=%s, syncing active lights)",
                self.room_id,
                prev_phase,
                context.phase_id,
                self._mode,
            )
            updated = await self.async_sync_active_lights(priority=CommandPriority.NORMAL)
            if self._trace is not None:
                self._trace.record(
                    "room",
                    "global_phase_sync",
                    room_id=self.room_id,
                    from_phase=prev_phase,
                    to_phase=context.phase_id,
                    mode=str(self._mode),
                    updated_lights=updated,
                )
            self._notify_listeners()

    async def async_set_phase(self, phase_id: str) -> None:
        """Manually select a phase for this room, entering PHASE_OVERRIDE.

        If all lights in the room are currently OFF and `preset_override_timeout_s > 0`,
        starts a preset timeout that resets PHASE_OVERRIDE back to AUTO if no light is
        turned on before the timeout expires.
        """
        if phase_id not in self._registry:
            raise ValueError(f"Unknown phase_id '{phase_id}' not in PhaseRegistry")
        self._manual_dim_brightness.clear()
        self._mode = RoomMode.PHASE_OVERRIDE
        self._override_phase_id = phase_id
        updated = await self.async_sync_active_lights(priority=CommandPriority.HIGH)
        if self._trace is not None:
            self._trace.record(
                "room",
                "phase_override",
                room_id=self.room_id,
                phase_id=phase_id,
                updated_lights=updated,
            )
        if not updated and self._all_lights_effectively_off():
            if self._preset_override_timeout_s > 0:
                self._schedule_auto_reset(
                    delay_s=self._preset_override_timeout_s,
                    reason="preset_override_timeout",
                )
        else:
            self._cancel_auto_reset_timer()
        self._notify_listeners()

    async def async_next_phase(self) -> str:
        """Cycle forward to the next registered phase (% len(phases))."""
        nxt = self._registry.next_phase(self.current_phase_id)
        await self.async_set_phase(nxt.phase_id)
        return nxt.phase_id

    async def async_prev_phase(self) -> str:
        """Cycle backward to the previous registered phase (% len(phases))."""
        prev = self._registry.prev_phase(self.current_phase_id)
        await self.async_set_phase(prev.phase_id)
        return prev.phase_id

    def activate_manual_override(self, *, reason: str = "manual_adjust") -> None:
        """Enter PHASE_OVERRIDE keeping current phase so background ticks preserve manual edits."""
        self._cancel_auto_reset_timer()
        was_override = self._mode == RoomMode.PHASE_OVERRIDE
        self._override_phase_id = self.current_phase_id
        self._mode = RoomMode.PHASE_OVERRIDE
        if not was_override:
            if self._trace is not None:
                self._trace.record(
                    "room",
                    "manual_override_activated",
                    room_id=self.room_id,
                    phase_id=self._override_phase_id,
                    reason=reason,
                )
            self._notify_listeners()

    async def async_reset_override(self) -> None:
        """Clear manual override & manual dim locks, return to AUTO, and sync active lights."""
        self._cancel_auto_reset_timer()
        self._manual_dim_brightness.clear()
        self._mode = RoomMode.AUTO
        self._override_phase_id = None
        await self.async_sync_active_lights(priority=CommandPriority.HIGH)
        self._notify_listeners()

    def has_custom_member_profiles(self, light_cfg: LightConfig, phase_id: str) -> bool:
        """Return True if a ParameterDriver zone_group cannot be flattened into one call.

        A single ParameterDriver `light.turn_on` on a `zone_group` cannot send different
        per-bulb calibrated `custom_phase_params` (or mix ParameterDriver + SceneDriver
        members). In that case ZoneLight must command sub-groups/members individually
        to respect each bulb's calibrated settings.
        """
        if not light_cfg.is_zone_group or light_cfg.driver_type != DRIVER_PARAMETER:
            return False
        group_profile = light_cfg.custom_phase_params.get(phase_id)
        _leaves, covered = self._expand_zone_group_tree(light_cfg)
        for member_eid in covered:
            entry = self._lights.get(member_eid)
            if entry is None:
                continue
            member_cfg = entry[0]
            if member_cfg.driver_type != DRIVER_PARAMETER:
                return True
            if member_cfg.custom_phase_params.get(phase_id) != group_profile:
                return True
        return False

    async def async_turn_on_zone_group_members(
        self,
        light_cfg: LightConfig,
        context: LightStateContext,
        *,
        priority: int = CommandPriority.HIGH,
    ) -> None:
        """Turn on a zone_group's members while respecting per-bulb custom profiles."""
        leaves, tree_covered = self._expand_zone_group_tree(light_cfg)
        handled: set[str] = set()

        # Coalesce any homogeneous sub-zone_groups inside this group
        for _size, sub_eid, sub_cfg, sub_driver, _sub_leaves, sub_covered in self._sorted_zone_groups():
            if sub_eid == light_cfg.entity_id or sub_eid not in tree_covered:
                continue
            if sub_eid in handled or (sub_covered and sub_covered.issubset(handled)):
                continue
            if self.has_custom_member_profiles(sub_cfg, context.phase_id):
                continue
            self.clear_turn_off_lockout(sub_eid)
            self.record_internal_turn_on(sub_eid)
            await sub_driver.async_apply_context(sub_cfg, context, priority=priority)
            handled.add(sub_eid)
            handled.update(sub_covered)

        # Turn on remaining leaves individually using each leaf's own driver & profile
        for leaf_eid in leaves:
            if leaf_eid in handled:
                continue
            entry = self._lights.get(leaf_eid)
            if entry is None:
                continue
            leaf_cfg, leaf_driver = entry
            self.clear_turn_off_lockout(leaf_eid)
            self.record_internal_turn_on(leaf_eid)
            await leaf_driver.async_apply_context(leaf_cfg, context, priority=priority)
            handled.add(leaf_eid)

    async def async_force_day_phase(self, turn_on_lights: bool = True) -> None:
        """Emergency / nursery override: force 'day' phase and optionally ignite all room lights.

        Activates `PHASE_OVERRIDE` so the background Time Engine scheduler will not
        revert the room back to night while active, clears all Anti-Zombie turn-off
        lockouts and manual dim locks, and (when `turn_on_lights=True`) turns on all
        room lights preferring largest-first `zone_group` / `fixture_group` multicast.
        """
        if PHASE_DAY in self._registry:
            target_phase_id = PHASE_DAY
        else:
            brightest = max(
                self._registry.ordered_phases(),
                key=lambda p: p.default_brightness_pct,
            )
            target_phase_id = brightest.phase_id

        self._cancel_auto_reset_timer()
        self._turn_off_lockouts.clear()
        self._manual_dim_brightness.clear()
        self._mode = RoomMode.PHASE_OVERRIDE
        self._override_phase_id = target_phase_id
        if self._trace is not None:
            self._trace.record(
                "room",
                "force_day",
                room_id=self.room_id,
                phase_id=target_phase_id,
                turn_on_lights=turn_on_lights,
            )

        if turn_on_lights:
            context = self.effective_context
            covered: set[str] = set()
            zone_groups = self._sorted_zone_groups()

            for _size, entity_id, light_cfg, driver, _leaves, tree_covered in zone_groups:
                if entity_id in covered or (tree_covered and tree_covered.issubset(covered)):
                    continue
                if self.has_custom_member_profiles(light_cfg, context.phase_id):
                    continue
                self.record_internal_turn_on(entity_id)
                await driver.async_apply_context(
                    light_cfg, context, priority=CommandPriority.HIGH
                )
                covered.add(entity_id)
                covered.update(tree_covered)

            for entity_id, (light_cfg, driver) in self._lights.items():
                if entity_id in covered or light_cfg.is_zone_group:
                    continue
                self.record_internal_turn_on(entity_id)
                await driver.async_apply_context(
                    light_cfg, context, priority=CommandPriority.HIGH
                )
        else:
            updated = await self.async_sync_active_lights(priority=CommandPriority.HIGH)
            if not updated and self._all_lights_effectively_off():
                if self._preset_override_timeout_s > 0:
                    self._schedule_auto_reset(
                        delay_s=self._preset_override_timeout_s,
                        reason="preset_override_timeout",
                    )

        self._notify_listeners()

    async def async_sync_active_lights(
        self, *, priority: int = CommandPriority.NORMAL
    ) -> list[str]:
        """3-pass Rule #3-safe phase sync supporting nested zone_groups & fixture_groups.

        Pass 1 (`zone_group`, largest-first): Resolves leaf members recursively. ONLY if
            non-empty AND 100% of leaf members are ON (and outside lockout) AND none are
            already handled, dispatches 1 single group command and marks all covered
            descendants (sub-groups, fixture_groups, individuals) in `handled_entity_ids`.
        Pass 2 (`fixture_group`): If not in `handled_entity_ids`, ON, and outside lockout,
            dispatches 1 single group command for the multi-bulb luminaire.
        Pass 3 (`individual`): Updates remaining ON individual lights not in
            `handled_entity_ids` and outside lockout.

        Returns the list of entity_ids queued for update.
        """
        context = self.effective_context
        handled_entity_ids: set[str] = set()
        updated: list[str] = []

        # Pass 1: Composite zone groups sorted largest-first (supports nested zone_groups!)
        for _size, group_eid, light_cfg, driver, leaves, covered in self._sorted_zone_groups():
            if not leaves or self.is_in_lockout(group_eid):
                continue
            if group_eid in handled_entity_ids:
                continue
            if any(leaf in handled_entity_ids for leaf in leaves):
                continue
            if any(self.is_in_lockout(cid) for cid in covered):
                continue
            # Do not coalesce into a group multicast if any member has a locked manual brightness
            if group_eid in self._manual_dim_brightness or any(
                cid in self._manual_dim_brightness for cid in covered
            ):
                continue
            # Do not coalesce a ParameterDriver zone_group when members have custom per-bulb profiles
            if self.has_custom_member_profiles(light_cfg, context.phase_id):
                continue
            if all(self._is_light_effectively_on(leaf) for leaf in leaves):
                await driver.async_apply_context(light_cfg, context, priority=priority)
                updated.append(group_eid)
                handled_entity_ids.add(group_eid)
                handled_entity_ids.update(covered)

        # Pass 2: Multi-bulb fixtures / chandeliers not already handled by a parent zone_group
        for fixture_eid, (light_cfg, driver) in self._lights.items():
            if not light_cfg.is_fixture_group or fixture_eid in handled_entity_ids:
                continue
            if not self._is_light_effectively_on(fixture_eid):
                continue
            locked_b = self._manual_dim_brightness.get(fixture_eid)
            overrides = {ATTR_BRIGHTNESS: locked_b} if locked_b is not None else None
            await driver.async_apply_context(
                light_cfg, context, priority=priority, overrides=overrides
            )
            updated.append(fixture_eid)
            handled_entity_ids.add(fixture_eid)

        # Pass 3: Individual lights not already handled by a zone_group command
        for entity_id, (light_cfg, driver) in self._lights.items():
            if light_cfg.is_group or entity_id in handled_entity_ids:
                continue
            if not self._is_light_effectively_on(entity_id):
                continue
            locked_b = self._manual_dim_brightness.get(entity_id)
            overrides = {ATTR_BRIGHTNESS: locked_b} if locked_b is not None else None
            await driver.async_apply_context(
                light_cfg, context, priority=priority, overrides=overrides
            )
            updated.append(entity_id)

        return updated

    async def async_turn_on_light(self, entity_id: str) -> None:
        """Turn on a single bound light (or zone_group respecting custom member profiles)."""
        entry = self._lights.get(entity_id)
        if entry is None:
            return
        light_cfg, driver = entry
        context = self.effective_context
        self.clear_turn_off_lockout(entity_id)
        self.clear_manual_dim(entity_id)
        self.record_internal_turn_on(entity_id)
        if self.has_custom_member_profiles(light_cfg, context.phase_id):
            await self.async_turn_on_zone_group_members(
                light_cfg, context, priority=CommandPriority.HIGH
            )
            return
        await driver.async_apply_context(
            light_cfg, context, priority=CommandPriority.HIGH
        )

    async def async_turn_off_light(self, entity_id: str) -> None:
        """Turn off a single bound light (or zone_group) with Anti-Zombie lockout."""
        entry = self._lights.get(entity_id)
        if entry is None:
            return
        light_cfg, driver = entry
        self.record_turn_off(entity_id)
        await driver.async_turn_off(light_cfg, priority=CommandPriority.HIGH)

    async def async_turn_off_room(self) -> None:
        """Turn off all lights in the room using largest-first zone_group coalescing."""
        covered: set[str] = set()
        for _size, entity_id, light_cfg, driver, _leaves, tree_covered in self._sorted_zone_groups():
            if entity_id in covered or (tree_covered and tree_covered.issubset(covered)):
                continue
            self.record_turn_off(entity_id)
            await driver.async_turn_off(light_cfg, priority=CommandPriority.HIGH)
            covered.add(entity_id)
            covered.update(tree_covered)
        for entity_id, (light_cfg, driver) in self._lights.items():
            if entity_id in covered or light_cfg.is_zone_group:
                continue
            self.record_turn_off(entity_id)
            await driver.async_turn_off(light_cfg, priority=CommandPriority.HIGH)

    async def async_turn_on_room(self) -> None:
        """Turn on all lights in the room using largest-first coalescing (respecting custom profiles)."""
        context = self.effective_context
        covered: set[str] = set()
        for _size, entity_id, light_cfg, driver, _leaves, tree_covered in self._sorted_zone_groups():
            if entity_id in covered or (tree_covered and tree_covered.issubset(covered)):
                continue
            if self.has_custom_member_profiles(light_cfg, context.phase_id):
                continue
            self.clear_turn_off_lockout(entity_id)
            self.record_internal_turn_on(entity_id)
            await driver.async_apply_context(
                light_cfg, context, priority=CommandPriority.HIGH
            )
            covered.add(entity_id)
            covered.update(tree_covered)
        for entity_id, (light_cfg, driver) in self._lights.items():
            if entity_id in covered or light_cfg.is_zone_group:
                continue
            self.clear_turn_off_lockout(entity_id)
            self.record_internal_turn_on(entity_id)
            await driver.async_apply_context(
                light_cfg, context, priority=CommandPriority.HIGH
            )

    async def async_toggle_room(self) -> None:
        """Toggle the entire room using largest-first zone_group coalescing (zero duplicates)."""
        any_on = any(self._is_light_effectively_on(eid) for eid in self._lights)
        if any_on:
            await self.async_turn_off_room()
        else:
            await self.async_turn_on_room()

    def _current_brightness_for(
        self, light_cfg: LightConfig, *, prefer_tracked: bool = False
    ) -> int:
        """Return best-known 1..255 brightness for a light (tracked, HA state, or phase default)."""
        tracked = self._manual_dim_brightness.get(light_cfg.entity_id)
        if prefer_tracked and tracked is not None:
            return tracked

        state = self._hass.states.get(light_cfg.entity_id)
        if state is not None:
            raw_b = state.attributes.get(ATTR_BRIGHTNESS)
            if isinstance(raw_b, (int, float)) and raw_b > 0:
                return max(1, min(255, int(round(raw_b))))

        if tracked is not None:
            return tracked

        phase = self._registry.get(self.current_phase_id)
        return max(1, min(255, round(phase.default_brightness_pct * 255 / 100)))

    def _resolve_dim_targets(
        self,
        target_light_entity_id: str | None,
        *,
        allow_from_off: bool,
    ) -> list[tuple[LightConfig, BaseOutputDriver, bool]]:
        """Resolve (light_cfg, driver, is_currently_on) targets for brightness stepping.

        Preserves Rule #3: if any target light is ON, only ON lights are dimmed;
        OFF lights are ignited only when `allow_from_off=True` and all targets are OFF.
        """
        phase_id = self.current_phase_id

        if target_light_entity_id is not None:
            entry = self._lights.get(target_light_entity_id)
            if entry is None:
                return []
            light_cfg, driver = entry
            if light_cfg.is_zone_group:
                leaves, _covered = self._expand_zone_group_tree(light_cfg)
                if leaves:
                    on_leaves = [
                        eid for eid in leaves if self._is_light_effectively_on(eid)
                    ]
                    if len(on_leaves) == len(leaves):
                        if not self.has_custom_member_profiles(light_cfg, phase_id):
                            return [(light_cfg, driver, True)]
                        return [
                            (self._lights[eid][0], self._lights[eid][1], True)
                            for eid in leaves
                            if eid in self._lights
                        ]
                    if on_leaves:
                        return [
                            (self._lights[eid][0], self._lights[eid][1], True)
                            for eid in on_leaves
                            if eid in self._lights
                        ]
                    if allow_from_off:
                        if not self.has_custom_member_profiles(light_cfg, phase_id):
                            return [(light_cfg, driver, False)]
                        return [
                            (self._lights[eid][0], self._lights[eid][1], False)
                            for eid in leaves
                            if eid in self._lights
                        ]
                    return []

            is_on = self._is_light_effectively_on(target_light_entity_id)
            if is_on:
                return [(light_cfg, driver, True)]
            if allow_from_off:
                return [(light_cfg, driver, False)]
            return []

        # Entire room
        any_on = any(self._is_light_effectively_on(eid) for eid in self._lights)
        targets: list[tuple[LightConfig, BaseOutputDriver, bool]] = []
        handled: set[str] = set()

        if any_on:
            for _size, group_eid, light_cfg, driver, leaves, covered in self._sorted_zone_groups():
                if not leaves or group_eid in handled:
                    continue
                if any(leaf in handled for leaf in leaves):
                    continue
                if self.has_custom_member_profiles(light_cfg, phase_id):
                    continue
                if all(self._is_light_effectively_on(leaf) for leaf in leaves):
                    targets.append((light_cfg, driver, True))
                    handled.add(group_eid)
                    handled.update(covered)
            for eid, (light_cfg, driver) in self._lights.items():
                if light_cfg.is_zone_group or eid in handled:
                    continue
                if self._is_light_effectively_on(eid):
                    targets.append((light_cfg, driver, True))
            return targets

        if not allow_from_off:
            return []

        for _size, group_eid, light_cfg, driver, _leaves, covered in self._sorted_zone_groups():
            if group_eid in handled or (covered and covered.issubset(handled)):
                continue
            if self.has_custom_member_profiles(light_cfg, phase_id):
                continue
            targets.append((light_cfg, driver, False))
            handled.add(group_eid)
            handled.update(covered)
        for eid, (light_cfg, driver) in self._lights.items():
            if light_cfg.is_zone_group or eid in handled:
                continue
            targets.append((light_cfg, driver, False))
        return targets

    async def async_step_brightness(
        self,
        delta_pct: int = DEFAULT_DIM_STEP_PCT,
        *,
        target_light_entity_id: str | None = None,
        _use_tracked_brightness: bool = False,
    ) -> int | None:
        """Step brightness up or down while preserving the active color temperature / RGB.

        - Already-ON targets receive ONLY `brightness` via `async_apply_manual_override()`
          (so warm night light stays warm when brightened).
        - If all targets are OFF and `delta_pct > 0`, ignites them into the active
          circadian phase at the stepped brightness.
        - Locks `Manual Override` (`PHASE_OVERRIDE`) so background ticks do not revert it.
        """
        delta_raw = round(delta_pct * 255 / 100)
        if delta_raw == 0:
            delta_raw = 1 if delta_pct >= 0 else -1

        targets = self._resolve_dim_targets(
            target_light_entity_id, allow_from_off=delta_pct > 0
        )
        if not targets:
            return None

        context = self.effective_context
        last_brightness: int | None = None

        for light_cfg, driver, is_on in targets:
            if is_on:
                cur_b = self._current_brightness_for(
                    light_cfg, prefer_tracked=_use_tracked_brightness
                )
                new_b = max(1, min(255, cur_b + delta_raw))
                self.record_manual_dim(light_cfg.entity_id, new_b)
                await driver.async_apply_manual_override(
                    light_cfg,
                    {ATTR_BRIGHTNESS: new_b},
                    priority=CommandPriority.HIGH,
                )
                last_brightness = new_b
            else:
                new_b = max(1, min(255, delta_raw))
                self.clear_turn_off_lockout(light_cfg.entity_id)
                self.record_internal_turn_on(light_cfg.entity_id)
                self.record_manual_dim(light_cfg.entity_id, new_b)
                await driver.async_apply_context(
                    light_cfg,
                    context,
                    priority=CommandPriority.HIGH,
                    overrides={ATTR_BRIGHTNESS: new_b},
                )
                last_brightness = new_b

        self.activate_manual_override(reason="switch_dim")
        if self._trace is not None:
            self._trace.record(
                "room",
                "brightness_step",
                room_id=self.room_id,
                delta_pct=delta_pct,
                target_light=target_light_entity_id,
                brightness=last_brightness,
                targets=len(targets),
            )
        return last_brightness

    async def async_start_dimming(
        self,
        direction: int,
        *,
        target_light_entity_id: str | None = None,
        step_pct: int = DEFAULT_SMOOTH_DIM_STEP_PCT,
        interval_s: float = DEFAULT_SMOOTH_DIM_INTERVAL_S,
        max_duration_s: float = DEFAULT_SMOOTH_DIM_MAX_DURATION_S,
    ) -> None:
        """Start smooth hold-to-dim loop (direction > 0 brightens, < 0 dims).

        Stops automatically on `async_stop_dimming()`, on hitting brightness 255 / 1,
        or when the safety watchdog `max_duration_s` expires (in case a Zigbee release
        packet is dropped).
        """
        self.async_stop_dimming()
        dir_key = target_light_entity_id or "__room__"
        self._dim_direction[dir_key] = +1 if direction >= 0 else -1
        signed_step = abs(step_pct) if direction >= 0 else -abs(step_pct)

        first_b = await self.async_step_brightness(
            signed_step,
            target_light_entity_id=target_light_entity_id,
            _use_tracked_brightness=False,
        )
        if (
            first_b is None
            or (signed_step > 0 and first_b >= 255)
            or (signed_step < 0 and first_b <= 1)
        ):
            return

        deadline = self._monotonic() + max(0.5, float(max_duration_s))

        async def _dim_loop() -> None:
            try:
                while self._monotonic() < deadline:
                    await asyncio.sleep(max(0.1, float(interval_s)))
                    new_b = await self.async_step_brightness(
                        signed_step,
                        target_light_entity_id=target_light_entity_id,
                        _use_tracked_brightness=True,
                    )
                    if (
                        new_b is None
                        or (signed_step > 0 and new_b >= 255)
                        or (signed_step < 0 and new_b <= 1)
                    ):
                        break
            except asyncio.CancelledError:
                return
            finally:
                self._dim_task = None

        self._dim_task = self._hass.async_create_task(_dim_loop())

    async def async_start_dimming_toggle(
        self,
        *,
        target_light_entity_id: str | None = None,
        step_pct: int = DEFAULT_SMOOTH_DIM_STEP_PCT,
        interval_s: float = DEFAULT_SMOOTH_DIM_INTERVAL_S,
        max_duration_s: float = DEFAULT_SMOOTH_DIM_MAX_DURATION_S,
    ) -> int:
        """1-button push-dimmer: alternates brighten/dim direction on each hold.

        - If at ceiling (>= 255), always dims downward (-1).
        - If at floor (<= 1) or OFF, always brightens upward (+1).
        - Otherwise reverses the previous direction (starting with +1 upward).
        Returns the chosen direction (+1 or -1).
        """
        dir_key = target_light_entity_id or "__room__"
        targets = self._resolve_dim_targets(
            target_light_entity_id, allow_from_off=True
        )
        direction: int
        if not targets or not any(is_on for _cfg, _drv, is_on in targets):
            direction = +1
        else:
            first_on_cfg = next(cfg for cfg, _drv, is_on in targets if is_on)
            cur_b = self._current_brightness_for(first_on_cfg, prefer_tracked=False)
            if cur_b >= 255:
                direction = -1
            elif cur_b <= 1:
                direction = +1
            else:
                last_dir = self._dim_direction.get(dir_key, -1)
                direction = -last_dir

        await self.async_start_dimming(
            direction,
            target_light_entity_id=target_light_entity_id,
            step_pct=step_pct,
            interval_s=interval_s,
            max_duration_s=max_duration_s,
        )
        return direction

    def async_stop_dimming(self) -> None:
        """Cancel any active smooth hold-to-dim loop immediately."""
        if self._dim_task is not None and not self._dim_task.done():
            self._dim_task.cancel()
        self._dim_task = None

    async def async_set_brightness(
        self,
        brightness: int,
        *,
        target_light_entity_id: str | None = None,
    ) -> int | None:
        """Set absolute brightness (1..255) from a rotary dial while preserving active color.

        - Stops any running hold-to-dim loop.
        - Only acts on currently ON lights outside Anti-Zombie lockout (Rule #3: turning a
          dial on an OFF light or accidentally bumping it while pressing OFF is a no-op).
        - Deduplicates repeated boundary values (e.g. repeated 255 / 1 at dial stops).
        - Sends ONLY `{ATTR_BRIGHTNESS: clamped}` via `async_apply_manual_override()`
          (preserving warm night Kelvin / RGB) and locks `Manual Override`.
        """
        self.async_stop_dimming()
        clamped = max(1, min(255, int(round(brightness))))

        targets = self._resolve_dim_targets(
            target_light_entity_id, allow_from_off=False
        )
        if not targets:
            return None

        dispatched = 0
        for light_cfg, driver, _is_on in targets:
            if (
                self._manual_dim_brightness.get(light_cfg.entity_id) == clamped
                or (
                    light_cfg.entity_id not in self._manual_dim_brightness
                    and self._current_brightness_for(light_cfg, prefer_tracked=False) == clamped
                )
            ):
                continue
            self.record_manual_dim(light_cfg.entity_id, clamped)
            await driver.async_apply_manual_override(
                light_cfg,
                {ATTR_BRIGHTNESS: clamped},
                priority=CommandPriority.HIGH,
            )
            dispatched += 1

        if dispatched == 0:
            return clamped

        self.activate_manual_override(reason="rotary_dim")
        if self._trace is not None:
            self._trace.record(
                "room",
                "brightness_set",
                room_id=self.room_id,
                target_light=target_light_entity_id,
                brightness=clamped,
                targets=dispatched,
            )
        return clamped

    def diagnostic_snapshot(self) -> dict[str, Any]:
        """Return a JSON-serializable runtime snapshot of this room for HA Diagnostics."""
        now = self._monotonic()
        active_lockouts = {
            eid: round(deadline - now, 2)
            for eid, deadline in self._turn_off_lockouts.items()
            if deadline > now
        }
        lights_state: dict[str, dict[str, Any]] = {}
        for eid, (cfg, _driver) in self._lights.items():
            st = self._hass.states.get(eid)
            lights_state[eid] = {
                "name": cfg.name,
                "role": cfg.light_role,
                "driver": cfg.driver_type,
                "member_entity_ids": list(cfg.member_entity_ids),
                "capability_override": cfg.capability_override,
                "calibrated_scenes_count": len(cfg.calibrated_scenes),
                "custom_phase_params_phases": sorted(cfg.custom_phase_params.keys()),
                "state": st.state if st is not None else None,
                "brightness": st.attributes.get("brightness") if st is not None else None,
                "color_temp_kelvin": (
                    st.attributes.get("color_temp_kelvin") if st is not None else None
                ),
                "hs_color": st.attributes.get("hs_color") if st is not None else None,
                "color_mode": st.attributes.get("color_mode") if st is not None else None,
                "supported_color_modes": (
                    [str(m) for m in (st.attributes.get("supported_color_modes") or [])]
                    if st is not None
                    else []
                ),
            }

        return {
            "name": self.name,
            "mode": str(self._mode),
            "active_phase_id": self.current_phase_id,
            "global_phase_id": self._global_context.phase_id,
            "override_phase_id": self._override_phase_id,
            "active_lockouts_remaining_s": active_lockouts,
            "manual_dim_brightness": dict(self._manual_dim_brightness),
            "auto_reset_timer_active": (
                self._auto_reset_task is not None and not self._auto_reset_task.done()
            ),
            "lights": lights_state,
        }
