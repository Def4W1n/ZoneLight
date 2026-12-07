"""RoomController: Per-room circadian state machine with Anti-Zombie protection."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
import time

from homeassistant.const import STATE_ON
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

from ..const import DEFAULT_ANTI_ZOMBIE_WINDOW_S
from ..drivers.base import BaseOutputDriver
from ..models import CommandPriority, LightConfig, LightStateContext, RoomConfig, RoomMode
from ..phases import PhaseRegistry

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
        monotonic_fn: Callable[[], float] | None = None,
    ) -> None:
        self._hass = hass
        self._config = config
        self._registry = registry
        self._anti_zombie_window_s = max(0.0, anti_zombie_window_s)
        self._monotonic: Callable[[], float] = monotonic_fn or time.monotonic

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
        self._auto_reset_task: asyncio.Task[None] | None = None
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
            new_state = event.data.get("new_state")
            new_state_val = new_state.state if new_state is not None else None
            if isinstance(entity_id, str):
                self._handle_light_state_change(entity_id, new_state_val)

        self._unsub_state_tracker = async_track_state_change_event(
            self._hass, entity_ids, _on_state_change
        )

    def async_stop_tracking(self) -> None:
        """Stop state tracking and cancel any pending auto-reset task."""
        if self._unsub_state_tracker is not None:
            self._unsub_state_tracker()
            self._unsub_state_tracker = None
        self._cancel_auto_reset_timer()

    def record_turn_off(self, entity_id: str) -> None:
        """Mark `entity_id` as recently turned off for Anti-Zombie protection."""
        deadline = self._monotonic() + self._anti_zombie_window_s
        self._turn_off_lockouts[entity_id] = deadline
        _LOGGER.debug(
            "Room '%s': anti-zombie lockout set for %s (%.1fs)",
            self.room_id,
            entity_id,
            self._anti_zombie_window_s,
        )
        if self._all_lights_effectively_off():
            self._schedule_auto_reset()

    def clear_turn_off_lockout(self, entity_id: str) -> None:
        """Clear Anti-Zombie lockout when a light is intentionally turned ON."""
        self._turn_off_lockouts.pop(entity_id, None)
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

    def _schedule_auto_reset(self) -> None:
        """Schedule auto-reset from PHASE_OVERRIDE -> AUTO after anti-zombie debounce."""
        if self._mode == RoomMode.AUTO:
            return
        self._cancel_auto_reset_timer()

        async def _delayed_reset() -> None:
            try:
                if self._anti_zombie_window_s > 0:
                    await asyncio.sleep(self._anti_zombie_window_s)
                if self._all_lights_effectively_off() and self._mode != RoomMode.AUTO:
                    _LOGGER.debug(
                        "Room '%s': all lights remained off past anti-zombie window; "
                        "auto-resetting to AUTO",
                        self.room_id,
                    )
                    self._mode = RoomMode.AUTO
                    self._override_phase_id = None
                    self._notify_listeners()
            except asyncio.CancelledError:
                pass

        self._auto_reset_task = asyncio.create_task(
            _delayed_reset(), name=f"zonelight_autoreset_{self.room_id}"
        )

    def _handle_light_state_change(self, entity_id: str, new_state: str | None) -> None:
        """Process physical light state transitions with Anti-Zombie filtering."""
        if new_state == STATE_ON:
            if self.is_in_lockout(entity_id):
                _LOGGER.debug(
                    "Room '%s': ignoring zombie ON report from %s during lockout",
                    self.room_id,
                    entity_id,
                )
                return
            # Legitimate ON event cancels any pending auto-reset
            self._cancel_auto_reset_timer()
        else:
            if self._all_lights_effectively_off():
                self._schedule_auto_reset()

    async def async_handle_global_context(self, context: LightStateContext) -> None:
        """Receive a new LightStateContext from Layer 1 Time Engine."""
        prev_phase = self._global_context.phase_id
        self._global_context = context

        if self._mode == RoomMode.AUTO and context.phase_id != prev_phase:
            _LOGGER.debug(
                "Room '%s': global phase transition %s -> %s (syncing active lights)",
                self.room_id,
                prev_phase,
                context.phase_id,
            )
            await self.async_sync_active_lights(priority=CommandPriority.NORMAL)
            self._notify_listeners()

    async def async_set_phase(self, phase_id: str) -> None:
        """Manually select a phase for this room, entering PHASE_OVERRIDE."""
        if phase_id not in self._registry:
            raise ValueError(f"Unknown phase_id '{phase_id}' not in PhaseRegistry")
        self._mode = RoomMode.PHASE_OVERRIDE
        self._override_phase_id = phase_id
        await self.async_sync_active_lights(priority=CommandPriority.HIGH)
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

    async def async_reset_override(self) -> None:
        """Clear manual override, return to AUTO, and sync active lights."""
        self._cancel_auto_reset_timer()
        self._mode = RoomMode.AUTO
        self._override_phase_id = None
        await self.async_sync_active_lights(priority=CommandPriority.HIGH)
        self._notify_listeners()

    async def async_sync_active_lights(
        self, *, priority: int = CommandPriority.NORMAL
    ) -> list[str]:
        """Update ONLY currently ON individual lights (never groups or off lights).

        Returns the list of entity_ids that were queued for update.
        """
        context = self.effective_context
        updated: list[str] = []
        for entity_id, (light_cfg, driver) in self._lights.items():
            if not self._is_light_effectively_on(entity_id):
                continue
            await driver.async_apply_context(light_cfg, context, priority=priority)
            updated.append(entity_id)
        return updated

    async def async_toggle_room(self) -> None:
        """Toggle the entire room: turn OFF if any light is on, else turn ON into target phase."""
        any_on = any(self._is_light_effectively_on(eid) for eid in self._lights)
        if any_on:
            for entity_id, (light_cfg, driver) in self._lights.items():
                self.record_turn_off(entity_id)
                await driver.async_turn_off(light_cfg, priority=CommandPriority.HIGH)
        else:
            context = self.effective_context
            for entity_id, (light_cfg, driver) in self._lights.items():
                self.clear_turn_off_lockout(entity_id)
                await driver.async_apply_context(
                    light_cfg, context, priority=CommandPriority.HIGH
                )
