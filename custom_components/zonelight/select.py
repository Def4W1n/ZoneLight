"""Home Assistant Select platform: Per-room circadian phase selector."""

from __future__ import annotations

from collections.abc import Callable

from homeassistant.components.select import SelectEntity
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
    """Set up one phase SelectEntity per ZoneLight Room."""
    del hass
    entities = [
        ZoneLightRoomPhaseSelect(entry.entry_id, room)
        for room in entry.runtime_data.rooms.values()
    ]
    async_add_entities(entities)


class ZoneLightRoomPhaseSelect(SelectEntity):
    """Select entity displaying and overriding a Room's active circadian phase."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_name = "Phase"

    def __init__(self, entry_id: str, room: RoomController) -> None:
        self._room = room
        self._unsub: Callable[[], None] | None = None
        self._attr_unique_id = f"{entry_id}_room_{room.room_id}_phase"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry_id}_room_{room.room_id}")},
            name=f"ZoneLight {room.name}",
            manufacturer="ZoneLight",
            model="Circadian Room Controller",
        )

    @property
    def options(self) -> list[str]:
        """Dynamically derived from PhaseRegistry (never hardcoded)."""
        return self._room.registry.phase_ids

    @property
    def current_option(self) -> str | None:
        return self._room.current_phase_id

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

    async def async_select_option(self, option: str) -> None:
        """Manually select a phase, placing the room into PHASE_OVERRIDE."""
        await self._room.async_set_phase(option)
