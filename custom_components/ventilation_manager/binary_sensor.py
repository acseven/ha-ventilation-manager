"""Binary sensors: a peak per wet room (on the room's device), and house humid."""

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import VentConfigEntry
from .const import CONF_ROOM, SUB_WET_ROOM
from .engine.model import BoostKind
from .entity import VentEntity
from .entry_config import room_key


async def async_setup_entry(
    hass: HomeAssistant, entry: VentConfigEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    add([HouseHumid(entry, "house_humid")])
    for sid, sub in entry.subentries.items():
        if sub.subentry_type == SUB_WET_ROOM:
            room = room_key(sub.data[CONF_ROOM])
            add([Peak(entry, "peak", sid, sub.title, room)], config_subentry_id=sid)


class HouseHumid(VentEntity, BinarySensorEntity):
    @property
    def is_on(self) -> bool:
        s = self.controller.state
        return s.house_high or s.boost_kind is BoostKind.HOUSE


class Peak(VentEntity, BinarySensorEntity):
    def __init__(self, entry: VentConfigEntry, key: str, sid: str, name: str, room: str) -> None:
        super().__init__(entry, key, sid, name)
        self._room = room

    @property
    def is_on(self) -> bool:
        return self._room in self.controller.state.peak_on
