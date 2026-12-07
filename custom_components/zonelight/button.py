"""Home Assistant Button platform: Per-room Next Phase and Previous Phase buttons."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .models import ZoneLightConfigEntry
from .rooms import RoomController


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ZoneLightConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Next Phase and Previous Phase buttons for each ZoneLight Room."""
    del hass
    entities: list[ZoneLightRoomPhaseButton] = []
    for room in entry.runtime_data.rooms.values():
        entities.append(ZoneLightRoomPhaseButton(entry.entry_id, room, direction=1))
        entities.append(ZoneLightRoomPhaseButton(entry.entry_id, room, direction=-1))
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
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry_id}_room_{room.room_id}")},
            name=f"ZoneLight {room.name}",
            manufacturer="ZoneLight",
            model="Circadian Room Controller",
        )

    async def async_press(self) -> None:
        """Cycle the room's phase using modulo wrap-around in PhaseRegistry."""
        if self._direction > 0:
            await self._room.async_next_phase()
        else:
            await self._room.async_prev_phase()
