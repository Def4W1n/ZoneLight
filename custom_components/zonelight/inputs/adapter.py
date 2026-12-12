"""InputAdapterManager: Translates Z2M event, MQTT, and sensor actions to InputIntents."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
import json
import logging
from typing import Any

from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_state_change_event

from ..const import (
    DEFAULT_DIM_STEP_PCT,
    INPUT_SOURCE_EVENT,
    INPUT_SOURCE_MQTT,
    INTENT_SET_BRIGHTNESS,
)
from ..models import InputIntent, SwitchConfig
from ..rooms.controller import RoomController
from ..trace import EventTraceBuffer

_LOGGER = logging.getLogger(__name__)

DEFAULT_EVENT_TO_INTENT: dict[str, InputIntent] = {
    "single": InputIntent.TOGGLE,
    "single_left": InputIntent.TOGGLE,
    "single_right": InputIntent.TOGGLE,
    "toggle": InputIntent.TOGGLE,
    "on": InputIntent.TOGGLE,
    "double": InputIntent.NEXT_PHASE,
    "double_left": InputIntent.NEXT_PHASE,
    "double_right": InputIntent.NEXT_PHASE,
    "triple": InputIntent.FORCE_DAY,
    "force_day": InputIntent.FORCE_DAY,
    "hold": InputIntent.DIM_START,
    "hold_left": InputIntent.DIM_START,
    "hold_right": InputIntent.DIM_START,
    "brightness_move_up": InputIntent.DIM_UP_START,
    "brightness_move_down": InputIntent.DIM_DOWN_START,
    "brightness_move_to_level": InputIntent.SET_BRIGHTNESS,
    "release": InputIntent.DIM_STOP,
    "brightness_stop": InputIntent.DIM_STOP,
}


def _extract_level(data: Any) -> int | None:
    """Extract numeric brightness level (0..255) from a Z2M JSON payload or event attrs."""
    if not isinstance(data, Mapping):
        return None
    for key in ("action_level", "level", "brightness"):
        val = data.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return int(round(val))
    return None


def translate_raw_event(
    raw_action: str | None,
    custom_map: dict[str, str] | None = None,
    *,
    strict: bool = False,
) -> InputIntent | None:
    """Translate a raw hardware action string into an abstract InputIntent.

    When `strict=True` (per-button action rules), only actions explicitly listed in
    `custom_map` match — preventing e.g. `single_right` from triggering a `single_left` rule.
    """
    if not raw_action:
        return None
    normalized = raw_action.strip().lower()
    if custom_map and normalized in custom_map:
        try:
            return InputIntent(custom_map[normalized])
        except ValueError:
            return None
    if strict:
        return None
    return DEFAULT_EVENT_TO_INTENT.get(normalized)


class InputAdapterManager:
    """Manages Layer 3 physical switch bindings and dispatches Abstract Intents.

    Layer 3 invariant:
    - Translates hardware events strictly into `InputIntent` values.
    - NEVER calls `light.turn_on` or `mqtt.async_publish` directly.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        rooms: dict[str, RoomController],
        *,
        toggle_light_callback: Callable[[str], Awaitable[None]] | None = None,
        trace: EventTraceBuffer | None = None,
    ) -> None:
        self._hass = hass
        self._rooms = rooms
        self._toggle_light_callback = toggle_light_callback
        self._trace = trace
        self._unsubs: list[Callable[[], None]] = []

    def set_toggle_light_callback(
        self, cb: Callable[[str], Awaitable[None]]
    ) -> None:
        """Register the callback used to toggle a specific Proxy Light entity."""
        self._toggle_light_callback = cb

    async def async_bind_switch(self, cfg: SwitchConfig) -> None:
        """Subscribe to the configured switch source (event / sensor / MQTT)."""
        if cfg.source_type == INPUT_SOURCE_MQTT and cfg.mqtt_topic:
            await self._async_bind_mqtt(cfg)
        elif cfg.entity_id:
            self._bind_entity(cfg)
        else:
            _LOGGER.warning(
                "Switch '%s' has no valid entity_id or mqtt_topic configured",
                cfg.switch_id,
            )

    def _bind_entity(self, cfg: SwitchConfig) -> None:
        assert cfg.entity_id is not None

        @callback
        def _handle_state(event: Event) -> None:
            old_state = event.data.get("old_state")
            new_state = event.data.get("new_state")
            if old_state is None or new_state is None:
                # Ignore initial state restoration on HA boot/reload
                return
            if old_state.state == new_state.state:
                # Ignore attribute-only refreshes that do not represent a new press
                return
            level: int | None = None
            if cfg.source_type == INPUT_SOURCE_EVENT or cfg.entity_id.startswith("event."):
                raw_action = new_state.attributes.get("event_type")
                level = _extract_level(new_state.attributes)
            else:
                raw_action = new_state.state
                if raw_action in {"unknown", "unavailable", "off", ""}:
                    return

            intent = translate_raw_event(
                str(raw_action) if raw_action is not None else None,
                cfg.event_map,
                strict=cfg.strict_event_map,
            )
            if intent is not None:
                self._hass.async_create_task(
                    self.async_dispatch_intent(cfg, intent, level=level)
                )

        unsub = async_track_state_change_event(self._hass, [cfg.entity_id], _handle_state)
        self._unsubs.append(unsub)

    async def _async_bind_mqtt(self, cfg: SwitchConfig) -> None:
        assert cfg.mqtt_topic is not None
        try:
            from homeassistant.components import mqtt
        except ImportError:
            _LOGGER.warning("MQTT component not available; cannot bind topic %s", cfg.mqtt_topic)
            return

        # Rotary dial intents (e.g. IKEA E2490 BILRESA `brightness_move_to_level`)
        # carry `action_level` in the parent device JSON topic (`zigbee2mqtt/<name>`),
        # whereas `<name>/action` only publishes the bare action string.
        needs_json = INTENT_SET_BRIGHTNESS in cfg.event_map.values()
        subscribe_topic = (
            cfg.mqtt_topic[: -len("/action")]
            if needs_json and cfg.mqtt_topic.endswith("/action")
            else cfg.mqtt_topic
        )

        @callback
        def _handle_mqtt_message(msg: Any) -> None:
            payload = msg.payload
            if isinstance(payload, bytes):
                payload = payload.decode("utf-8", errors="ignore")
            text = str(payload).strip()
            raw_action: str | None = text
            level: int | None = None
            if needs_json or text.startswith("{"):
                try:
                    parsed = json.loads(text)
                except ValueError:
                    if needs_json:
                        return
                else:
                    if isinstance(parsed, dict):
                        act = parsed.get("action")
                        if not isinstance(act, str) or not act:
                            return
                        raw_action = act
                        level = _extract_level(parsed)

            intent = translate_raw_event(
                raw_action, cfg.event_map, strict=cfg.strict_event_map
            )
            if intent is not None:
                self._hass.async_create_task(
                    self.async_dispatch_intent(cfg, intent, level=level)
                )

        try:
            unsub = await mqtt.async_subscribe(
                self._hass, subscribe_topic, _handle_mqtt_message
            )
            self._unsubs.append(unsub)
        except (HomeAssistantError, RuntimeError, ValueError):
            _LOGGER.warning(
                "Failed to subscribe to MQTT topic '%s' for switch '%s'",
                cfg.mqtt_topic,
                cfg.switch_id,
                exc_info=True,
            )

    async def async_dispatch_intent(
        self,
        cfg: SwitchConfig,
        intent: InputIntent,
        *,
        level: int | None = None,
    ) -> None:
        """Route an abstract InputIntent to the bound RoomController or Proxy Light."""
        room = self._rooms.get(cfg.room_id)
        if room is None:
            _LOGGER.warning(
                "Switch '%s' targets unknown room '%s'", cfg.switch_id, cfg.room_id
            )
            return

        if self._trace is not None:
            self._trace.record(
                "switch",
                "intent",
                switch_id=cfg.switch_id,
                room_id=cfg.room_id,
                intent=str(intent),
                target_light=cfg.target_light_entity_id,
                level=level,
            )

        if intent == InputIntent.TOGGLE:
            if cfg.target_light_entity_id and self._toggle_light_callback is not None:
                await self._toggle_light_callback(cfg.target_light_entity_id)
            else:
                await room.async_toggle_room()
        elif intent == InputIntent.TURN_ON:
            if cfg.target_light_entity_id:
                await room.async_turn_on_light(cfg.target_light_entity_id)
            else:
                await room.async_turn_on_room()
        elif intent == InputIntent.TURN_OFF:
            if cfg.target_light_entity_id:
                await room.async_turn_off_light(cfg.target_light_entity_id)
            else:
                await room.async_turn_off_room()
        elif intent == InputIntent.NEXT_PHASE:
            await room.async_next_phase()
        elif intent == InputIntent.PREV_PHASE:
            await room.async_prev_phase()
        elif intent == InputIntent.FORCE_DAY:
            await room.async_force_day_phase(turn_on_lights=True)
        elif intent == InputIntent.RESET_OVERRIDE:
            await room.async_reset_override()
        elif intent == InputIntent.BRIGHTEN:
            await room.async_step_brightness(
                DEFAULT_DIM_STEP_PCT,
                target_light_entity_id=cfg.target_light_entity_id,
            )
        elif intent == InputIntent.DIM:
            await room.async_step_brightness(
                -DEFAULT_DIM_STEP_PCT,
                target_light_entity_id=cfg.target_light_entity_id,
            )
        elif intent == InputIntent.DIM_UP_START:
            await room.async_start_dimming(
                +1,
                target_light_entity_id=cfg.target_light_entity_id,
            )
        elif intent == InputIntent.DIM_DOWN_START:
            await room.async_start_dimming(
                -1,
                target_light_entity_id=cfg.target_light_entity_id,
            )
        elif intent in (InputIntent.DIM_TOGGLE_START, InputIntent.DIM_START):
            await room.async_start_dimming_toggle(
                target_light_entity_id=cfg.target_light_entity_id,
            )
        elif intent == InputIntent.DIM_STOP:
            room.async_stop_dimming()
        elif intent == InputIntent.SET_BRIGHTNESS and level is not None:
            await room.async_set_brightness(
                level,
                target_light_entity_id=cfg.target_light_entity_id,
            )

    def async_unload(self) -> None:
        """Unsubscribe all physical switch listeners."""
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
