"""Control mode select: auto / manual / holiday (kept across restarts by the controller)."""

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import VentConfigEntry
from .const import MODES
from .entity import VentEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: VentConfigEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    add([ModeSelect(entry, "mode")])


class ModeSelect(VentEntity, SelectEntity):
    _attr_options = MODES

    @property
    def current_option(self) -> str:
        return self.controller.mode

    async def async_select_option(self, option: str) -> None:
        self.controller.set_mode(option)
