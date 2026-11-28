"""Actions: hold the engine for a while (manual), clear the hold, read the decision log."""

from datetime import timedelta

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import service
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .runtime import Controller

ATTR_ENTRY = "config_entry_id"
ATTR_MINUTES = "minutes"

_ENTRY = vol.Schema({vol.Required(ATTR_ENTRY): cv.string})
_MANUAL = _ENTRY.extend(
    {vol.Required(ATTR_MINUTES): vol.All(vol.Coerce(int), vol.Range(min=1, max=1440))}
)


def _controller(call: ServiceCall) -> Controller:
    # Not found, other domain, not loaded: HA's own errors.
    entry = service.async_get_config_entry(call.hass, DOMAIN, call.data[ATTR_ENTRY])
    if entry.runtime_data.controller is None:  # loaded but idle (not configured yet)
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="not_running")
    return entry.runtime_data.controller


async def _set_manual(call: ServiceCall) -> None:
    until = dt_util.utcnow() + timedelta(minutes=call.data[ATTR_MINUTES])
    _controller(call).set_manual_until(until)


async def _clear_manual(call: ServiceCall) -> None:
    _controller(call).set_manual_until(None)


async def _get_decisions(call: ServiceCall) -> ServiceResponse:
    return {"decisions": list(_controller(call).log)}


def async_setup_services(hass: HomeAssistant) -> None:
    hass.services.async_register(DOMAIN, "set_manual", _set_manual, _MANUAL)
    hass.services.async_register(DOMAIN, "clear_manual", _clear_manual, _ENTRY)
    hass.services.async_register(
        DOMAIN, "get_decisions", _get_decisions, _ENTRY, supports_response=SupportsResponse.ONLY
    )
