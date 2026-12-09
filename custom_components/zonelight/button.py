"""Home Assistant Button platform: Per-room Next Phase, Previous Phase, and Force Day Phase buttons."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .models import ZoneLightConfigEntry, build_room_device_info
from .rooms import RoomController


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ZoneLightConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Next Phase, Previous Phase, and Force Day Phase buttons for each Room."""
    del hass
    entities: list[ButtonEntity] = []
    for room in entry.runtime_data.rooms.values():
        entities.append(ZoneLightRoomPhaseButton(entry.entry_id, room, direction=1))
        entities.append(ZoneLightRoomPhaseButton(entry.entry_id, room, direction=-1))
        entities.append(ZoneLightForceDayButton(entry.entry_id, room))
    async_add_entities(entities)


class ZoneLightRoomPhaseButton(ButtonEntity):
    """Button cycling a ZoneLight room forward or backward through PhaseRegistry."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, entry_id: str, room: RoomController, *, direction: int) -> None:
        self._room = room
        self._direction = direction
        suffix = "next_phase" if direction > 0 else "prev_phase"
        self._attr_unique_id = f"{entry_id}_room_{room.room_id}_{suffix}"
        self._attr_name = "Next Phase" if direction > 0 else "Previous Phase"
        self._attr_device_info = build_room_device_info(
            entry_id, room.room_id, room.name
        )

    async def async_press(self) -> None:
        """Cycle the room's phase using modulo wrap-around in PhaseRegistry."""
        if self._direction > 0:
            await self._room.async_next_phase()
        else:
            await self._room.async_prev_phase()


class ZoneLightForceDayButton(ButtonEntity):
    """Emergency / nursery button forcing 'day' phase and turning on room lights at full brightness."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_name = "Force Day Phase"
    _attr_icon = "mdi:weather-sunny-alert"

    def __init__(self, entry_id: str, room: RoomController) -> None:
        self._room = room
        self._attr_unique_id = f"{entry_id}_room_{room.room_id}_force_day_phase"
        self._attr_device_info = build_room_device_info(
            entry_id, room.room_id, room.name
        )

    async def async_press(self) -> None:
        """Force the room into 'day' phase override and turn on room lights."""
        await self._room.async_force_day_phase(turn_on_lights=True)
