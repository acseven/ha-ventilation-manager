"""Ventilation Manager: a humidity-driven control layer on top of the unit's climate entity."""

import logging
from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .const import DOMAIN, PLATFORMS
from .engine.model import Config
from .entry_config import Bindings, Incomplete, build
from .runtime import Controller, silence_issue_id, store
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    async_setup_services(hass)
    return True


@dataclass(slots=True)
class VentRuntime:
    """Per-entry runtime data: the engine config, the entity bindings and the controller.
    All None while the config is incomplete (idle: not configured, no entities)."""

    config: Config | None
    bindings: Bindings | None
    controller: Controller | None = None


type VentConfigEntry = ConfigEntry[VentRuntime]


# ponytail: setup and unload return True. HA 2026.11 prefers None, but still accepts a
# boolean from a custom integration; the 2026.10 test pin needs the boolean.
async def async_setup_entry(hass: HomeAssistant, entry: VentConfigEntry) -> bool:
    # Subentry add / edit / remove does not reload the entry: this listener does. It is
    # registered first, so an idle entry reloads when its rooms are added.
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    subentries = [(s.subentry_type, s.data) for s in entry.subentries.values()]
    try:
        config, bindings = build(entry.data, subentries, dt_util.get_default_time_zone())
    except Incomplete as err:
        _LOGGER.warning("%s: not configured yet, idle (%s)", entry.title, err)
        config = bindings = None
    except ValueError as err:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="invalid_config",
            translation_placeholders={"error": str(err)},
        ) from err
    entry.runtime_data = VentRuntime(config, bindings)
    if config is None or bindings is None:
        return True
    controller = Controller(hass, entry.entry_id, config, bindings, entry.title)
    entry.runtime_data.controller = controller
    await controller.async_start()
    entry.async_on_unload(controller.async_stop)  # stops tracking, flushes the store
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: VentConfigEntry) -> bool:
    if entry.runtime_data.controller is None:  # idle: no platforms were set up
        return True
    # ponytail: async_unload_platforms_or_raise is 2026.11-only; move to it with the pin.
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: VentConfigEntry) -> None:
    await store(hass, entry.entry_id).async_remove()
    ir.async_delete_issue(hass, DOMAIN, silence_issue_id(entry.entry_id))


async def _async_reload(hass: HomeAssistant, entry: VentConfigEntry) -> None:
    hass.config_entries.async_schedule_reload(entry.entry_id)
