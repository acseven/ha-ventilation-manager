"""Fan: the unit's speed, as reported by its climate entity. Read only in this version."""

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import VentConfigEntry
from .const import DOMAIN
from .engine.model import Speed
from .entity import VentEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: VentConfigEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    add([UnitFan(entry, "unit")])


class UnitFan(VentEntity, FanEntity):
    _attr_supported_features = FanEntityFeature.PRESET_MODE
    _attr_preset_modes = list(Speed)

    @property
    def is_on(self) -> bool | None:
        return None if self.controller.unit_speed is None else True

    @property
    def preset_mode(self) -> str | None:
        return self.controller.unit_speed

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        # ponytail: no command path in this version (a later change adds it).
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="read_only")
