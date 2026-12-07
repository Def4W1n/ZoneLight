"""Home Assistant Switch platform: Per-room manual override status switch."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant, callback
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
    """Set up one manual-override SwitchEntity per ZoneLight Room."""
    del hass
    entities = [
        ZoneLightRoomOverrideSwitch(entry.entry_id, room)
        for room in entry.runtime_data.rooms.values()
    ]
    async_add_entities(entities)


class ZoneLightRoomOverrideSwitch(SwitchEntity):
    """Switch reflecting and controlling whether a Room is in PHASE_OVERRIDE."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_name = "Manual Override"

    def __init__(self, entry_id: str, room: RoomController) -> None:
        self._room = room
        self._unsub: Callable[[], None] | None = None
        self._attr_unique_id = f"{entry_id}_room_{room.room_id}_override"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry_id}_room_{room.room_id}")},
            name=f"ZoneLight {room.name}",
            manufacturer="ZoneLight",
            model="Circadian Room Controller",
        )

    @property
    def is_on(self) -> bool:
        return self._room.is_override_active

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()

        @callback
        def _on_room_update() -> None:
            self.async_write_ha_state()

        self._unsub = self._room.add_listener(_on_room_update)

    async def async_will_remove_from_hass(self) -> None:
        if self._unsub is not None:
            self._unsub()
            self._unsub = None
        await super().async_will_remove_from_hass()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Lock the room's current phase into PHASE_OVERRIDE."""
        del kwargs
        await self._room.async_set_phase(self._room.current_phase_id)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Clear manual override and return the room to AUTO mode."""
        del kwargs
        await self._room.async_reset_override()
