"""Reason sensor: which priority decided (an enum state: manual, safety, peak, house, schedule,
base). The full text (`send X: reason`, or `would send X: reason` in shadow) is the `detail`
attribute, which the recorder skips, so changing numbers do not flood the logbook. Bypass
sensor: the bypass target (open / auto / hold), when the bypass subentry is configured."""

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import VentConfigEntry
from .engine.model import Priority
from .entity import VentEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: VentConfigEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    add([ReasonSensor(entry, "reason")])
    if entry.runtime_data.config is not None and entry.runtime_data.config.bypass is not None:
        add([BypassSensor(entry, "bypass")])


class ReasonSensor(VentEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [p.name.lower() for p in Priority]
    _unrecorded_attributes = frozenset({"detail"})

    @property
    def native_value(self) -> str | None:
        d = self.controller.decision
        return None if d is None else d.priority.name.lower()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        d = self.controller.decision
        if d is None:
            return {}
        verb = "send" if self.controller.bindings.send else "would send"
        return {
            "target": d.target,
            "would_send": d.speed,
            "until": d.until.isoformat() if d.until else None,
            "detail": f"{verb} {d.speed}: {d.reason}" if d.speed else d.reason,
        }


class BypassSensor(VentEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["open", "auto", "hold"]
    _unrecorded_attributes = frozenset({"reason"})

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
