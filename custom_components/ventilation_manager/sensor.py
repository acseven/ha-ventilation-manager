"""Reason sensor: why the engine wants this speed (and what it would send). Bypass sensor:
the bypass target (open / auto / hold), when the bypass subentry is configured."""

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import VentConfigEntry
from .entity import VentEntity

_MAX = 255  # HA state length limit


async def async_setup_entry(
    hass: HomeAssistant, entry: VentConfigEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    add([ReasonSensor(entry, "reason")])
    if entry.runtime_data.config is not None and entry.runtime_data.config.bypass is not None:
        add([BypassSensor(entry, "bypass")])


class ReasonSensor(VentEntity, SensorEntity):
    @property
    def native_value(self) -> str | None:
        d = self.controller.decision
        if d is None:
            return None
        text = f"would send {d.speed}: {d.reason}" if d.speed else d.reason
        return text if len(text) <= _MAX else text[: _MAX - 1] + "…"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        d = self.controller.decision
        if d is None:
            return {}
        return {
            "priority": d.priority.name.lower(),
            "target": d.target,
            "would_send": d.speed,
            "until": d.until.isoformat() if d.until else None,
        }


class BypassSensor(VentEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["open", "auto", "hold"]

    @property
    def native_value(self) -> str | None:
        b = self.controller.bypass
        if b is None:
            return None
        return "hold" if b.target is None else str(b.target)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        b = self.controller.bypass
        if b is None:
            return {}
        return {"reason": b.reason, "would_send": b.command, "position": self.controller.position}
