"""Base entity: one service device per entry (and one per wet room), fed by the controller."""

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity

from . import VentConfigEntry
from .const import DOMAIN
from .runtime import Controller


class VentEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self, entry: VentConfigEntry, key: str, subentry_id: str | None = None, name: str = ""
    ) -> None:
        controller = entry.runtime_data.controller
        assert controller is not None  # platforms are set up only with a controller
        self.controller: Controller = controller
        self._attr_translation_key = key
        owner = subentry_id or entry.entry_id
        self._attr_unique_id = f"{owner}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, owner)},
            name=name or entry.title,
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.controller.add_listener(self.async_write_ha_state))
