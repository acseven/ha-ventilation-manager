"""Reason sensor: which priority decided (an enum state: manual, safety, peak, house, schedule,
base). The full text (`send X: reason`, or `would send X: reason` in shadow) is the `detail`
attribute, which the recorder skips, so changing numbers do not flood the logbook. Bypass
sensor: the bypass target (open / auto / hold), when the bypass subentry is configured.
Heating cap sensor: one per unit of the climate subentry (shadow only)."""

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import VentConfigEntry
from .const import SUB_CLIMATE
from .engine.model import Priority
from .entity import VentEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: VentConfigEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    add([ReasonSensor(entry, "reason")])
    if entry.runtime_data.config is not None and entry.runtime_data.config.bypass is not None:
        add([BypassSensor(entry, "bypass")])
    controller = entry.runtime_data.controller
    sub = next((s for s in entry.subentries.values() if s.subentry_type == SUB_CLIMATE), None)
    if controller is None or sub is None:
        return
    units = controller.bindings.hvac_units
    # A unit removed from the subentry leaves its registry entry: drop it.
    reg = er.async_get(hass)
    prefix = f"{sub.subentry_id}_hvac_cap_"
    for e in er.async_entries_for_config_entry(reg, entry.entry_id):
        if (
            e.domain == "sensor"
            and e.unique_id.startswith(prefix)
            and e.unique_id[len(prefix) :] not in units
        ):
            reg.async_remove(e.entity_id)
    if units:
        add(
            [HvacCapSensor(entry, sub.subentry_id, u) for u in units],
            config_subentry_id=sub.subentry_id,
        )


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


class HvacCapSensor(VentEntity, SensorEntity):
    """Shadow sensor of the heating cap for one bound unit: over the cap, within it, or hold
    (not known, not heating, or cap off). Nothing is sent to the unit."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["over_cap", "within_cap", "hold"]
    _unrecorded_attributes = frozenset({"detail"})

    def __init__(self, entry: VentConfigEntry, subentry_id: str, unit: str) -> None:
        super().__init__(entry, "hvac_cap", subentry_id, "Climate")
        self.unit = unit
        self._attr_unique_id = f"{subentry_id}_hvac_cap_{unit}"
        hass = self.controller.hass
        reg = er.async_get(hass).async_get(unit)
        state = hass.states.get(unit)
        name = (reg and (reg.name or reg.original_name)) or (state and state.name) or unit
        self._attr_translation_placeholders = {"unit": name}

    def _decision(self):
        d = self.controller.hvac
        return next((u for u in d.units if u.name == self.unit), None) if d else None

    @property
    def native_value(self) -> str | None:
        u = self._decision()
        if u is None:
            return None
        return "hold" if u.over_cap is None else "over_cap" if u.over_cap else "within_cap"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        u, c = self._decision(), self.controller
        if u is None or c.hvac is None:
            return {}
        return {
            "cap": c.bindings.hvac_cap,
            "would_set": u.shadow_target,  # shown only: nothing is sent
            "current_temperature": c.hvac_current.get(self.unit),
            "heating_active": c.hvac.heating_active,
            "detail": u.text,
        }
