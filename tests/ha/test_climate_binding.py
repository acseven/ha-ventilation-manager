"""The climate subentry: the units and the power meter reach the K-1 engine, and the shadow
sensor shows its decision. No command to any climate entity. Entity ids are made up."""

from datetime import timedelta
from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.ventilation_manager import runtime
from custom_components.ventilation_manager.const import DOMAIN

CLIMATE = "climate.vent_unit_1"
UNIT_A, UNIT_B = "climate.split_a", "climate.split_b"
POWER = "sensor.hvac_power"
DRY = ["sensor.room_a_rh", "sensor.room_b_rh", "sensor.room_c_rh"]
WC = "sensor.wc_rh"
NOON = "2026-01-15 20:00:00+00:00"


def _sub(kind: str, data: dict) -> dict:
    return {"subentry_type": kind, "data": data, "title": kind, "unique_id": None}


def _entry(hass: HomeAssistant, climate: dict[str, Any] | None) -> MockConfigEntry:
    wet = {"room": "WC", "humidity_sensor": WC, "on_above": 10.0, "off_below": 6.0}
    subs = [_sub("wet_room", wet), _sub("house", {"room_sensors": DRY})]
    if climate is not None:
        subs.append(_sub("climate", climate))
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Unit",
        unique_id=CLIMATE,
        data={"climate_entity": CLIMATE},
        subentries_data=subs,
    )
    entry.add_to_hass(hass)
    return entry


def _states(hass: HomeAssistant) -> None:
    hass.states.async_set(CLIMATE, "fan_only", {"fan_mode": "speed 2, medium"})
    for s in (WC, *DRY):
        hass.states.async_set(s, "50")


def _unit(hass: HomeAssistant, entity: str, mode: str, target: float, **attrs: Any) -> None:
    hass.states.async_set(
        entity, mode, {"temperature": target, "current_temperature": 21.5, **attrs}
    )


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


def _sensor(hass: HomeAssistant, entry: MockConfigEntry, unit: str):
    sub = next(s for s in entry.subentries.values() if s.subentry_type == "climate")
    reg = er.async_get(hass)
    eid = reg.async_get_entity_id("sensor", DOMAIN, f"{sub.subentry_id}_hvac_cap_{unit}")
    assert eid, "no sensor for the unit"
    return hass.states.get(eid)


def _entity_count(hass: HomeAssistant, entry: MockConfigEntry) -> int:
    return len(er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id))


@pytest.mark.freeze_time(NOON)
async def test_over_cap_then_within(hass: HomeAssistant) -> None:
    calls = async_mock_service(hass, "climate", "set_temperature")
    calls += async_mock_service(hass, "climate", "set_hvac_mode")
    calls += async_mock_service(hass, "climate", "turn_off")
    _states(hass)
    _unit(hass, UNIT_A, "heat", 26, hvac_action="heating")
    hass.states.async_set(POWER, "900", {"unit_of_measurement": "W"})
    entry = _entry(hass, {"hvac_units": [UNIT_A], "hvac_power_sensor": POWER, "hvac_cap": 24.0})
    await _setup(hass, entry)
    s = _sensor(hass, entry, UNIT_A)
    assert s.state == "over_cap"
    assert s.attributes["cap"] == 24.0
    assert s.attributes["would_set"] == 24.0
    assert s.attributes["current_temperature"] == 21.5
    assert s.attributes["heating_active"] is True
    assert "above the cap" in s.attributes["detail"]
    _unit(hass, UNIT_A, "heat", 22, hvac_action="heating")
    await hass.async_block_till_done()
    s = _sensor(hass, entry, UNIT_A)
    assert (s.state, s.attributes["would_set"]) == ("within_cap", None)
    assert calls == []  # shadow: no climate service call, ever


@pytest.mark.freeze_time(NOON)
async def test_kw_power_and_not_heating(hass: HomeAssistant) -> None:
    _states(hass)
    _unit(hass, UNIT_A, "cool", 30)
    hass.states.async_set(POWER, "0.9", {"unit_of_measurement": "kW"})
    entry = _entry(hass, {"hvac_units": [UNIT_A], "hvac_power_sensor": POWER})
    await _setup(hass, entry)
    s = _sensor(hass, entry, UNIT_A)
    assert s.state == "hold"  # not heating: no cap check
    assert s.attributes["heating_active"] is False  # 900 W, but no unit in a heat mode


@pytest.mark.freeze_time(NOON)
async def test_two_units_each_with_a_sensor(hass: HomeAssistant) -> None:
    _states(hass)
    _unit(hass, UNIT_A, "heat", 26)
    _unit(hass, UNIT_B, "heat", 20)
    entry = _entry(hass, {"hvac_units": [UNIT_A, UNIT_B]})
    await _setup(hass, entry)
    assert _sensor(hass, entry, UNIT_A).state == "over_cap"
    assert _sensor(hass, entry, UNIT_B).state == "within_cap"


@pytest.mark.freeze_time(NOON)
async def test_unavailable_and_missing_unit_hold(hass: HomeAssistant) -> None:
    _states(hass)
    hass.states.async_set(UNIT_A, "unavailable")  # UNIT_B has no state at all
    entry = _entry(hass, {"hvac_units": [UNIT_A, UNIT_B]})
    await _setup(hass, entry)
    for unit in (UNIT_A, UNIT_B):
        s = _sensor(hass, entry, unit)
        assert s.state == "hold"
        assert "unit unknown" in s.attributes["detail"]


@pytest.mark.freeze_time(NOON)
async def test_stale_unit_holds(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    _states(hass)
    _unit(hass, UNIT_A, "heat", 26)
    entry = _entry(hass, {"hvac_units": [UNIT_A]})
    await _setup(hass, entry)
    assert _sensor(hass, entry, UNIT_A).state == "over_cap"
    for _ in range(61):  # the unit never reports again; the other inputs do
        freezer.tick(timedelta(minutes=1))
        _states(hass)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    s = _sensor(hass, entry, UNIT_A)
    assert (s.state, "unit unknown" in s.attributes["detail"]) == ("hold", True)


@pytest.mark.freeze_time(NOON)
@pytest.mark.parametrize("climate", [None, {}, {"hvac_power_sensor": POWER}])
async def test_no_units_no_work_no_new_entities(hass: HomeAssistant, climate: Any) -> None:
    _states(hass)
    _unit(hass, UNIT_A, "heat", 26)
    entry = _entry(hass, climate)
    await _setup(hass, entry)
    assert entry.runtime_data.controller.hvac is None
    base = _entity_count(hass, entry)
    assert not any(
        "hvac_cap" in e.unique_id
        for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    )
    assert base == 5  # reason, mode, fan, house humid, peak (WC): the same as before K-2


@pytest.mark.freeze_time(NOON)
async def test_removed_unit_loses_its_entity(hass: HomeAssistant) -> None:
    _states(hass)
    _unit(hass, UNIT_A, "heat", 26)
    _unit(hass, UNIT_B, "heat", 20)
    entry = _entry(hass, {"hvac_units": [UNIT_A, UNIT_B]})
    await _setup(hass, entry)
    assert _sensor(hass, entry, UNIT_B) is not None
    (sub,) = [s for s in entry.subentries.values() if s.subentry_type == "climate"]
    hass.config_entries.async_update_subentry(entry, sub, data={"hvac_units": [UNIT_A]})
    await hass.async_block_till_done()
    assert _sensor(hass, entry, UNIT_A).state == "over_cap"
    reg = er.async_get(hass)
    assert reg.async_get_entity_id("sensor", DOMAIN, f"{sub.subentry_id}_hvac_cap_{UNIT_B}") is None


@pytest.mark.freeze_time(NOON)
async def test_climate_failure_does_not_stop_the_ventilation_update(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    _states(hass)
    _unit(hass, UNIT_A, "heat", 26)
    entry = _entry(hass, {"hvac_units": [UNIT_A]})
    await _setup(hass, entry)
    c = entry.runtime_data.controller
    assert c.hvac is not None
    heard = []
    c.add_listener(lambda: heard.append(1))
    log_before = len(c.log)

    def boom(*args: Any) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(runtime, "decide_hvac", boom)
    hass.states.async_set(WC, "80")  # a peak: the ventilation decision changes
    await hass.async_block_till_done()
    assert c.hvac is None
    assert heard  # listeners still ran
    assert len(c.log) > log_before  # the ventilation log still ran
    assert c.decision is not None


@pytest.mark.freeze_time(NOON)
@pytest.mark.parametrize(
    ("attrs", "expected"),
    [
        ({"unit_of_measurement": "W"}, True),
        ({"unit_of_measurement": "kW"}, True),
        ({"unit_of_measurement": "BTU/h"}, None),
        ({}, None),
    ],
)
async def test_power_unit_is_w_or_kw_only(
    hass: HomeAssistant, attrs: dict, expected: bool | None
) -> None:
    _states(hass)
    _unit(hass, UNIT_A, "heat", 22)  # no action: the meter decides
    hass.states.async_set(
        POWER, "900" if attrs.get("unit_of_measurement") != "kW" else "0.9", attrs
    )
    entry = _entry(hass, {"hvac_units": [UNIT_A], "hvac_power_sensor": POWER})
    await _setup(hass, entry)
    assert _sensor(hass, entry, UNIT_A).attributes["heating_active"] is expected


@pytest.mark.freeze_time(NOON)
async def test_sensor_name_uses_the_registry_name(hass: HomeAssistant) -> None:
    reg = er.async_get(hass)
    reg.async_get_or_create(
        "climate", "test", "a", suggested_object_id="split_a", original_name="Registry A"
    )
    _states(hass)
    _unit(hass, UNIT_A, "heat", 26, friendly_name="State A")
    entry = _entry(hass, {"hvac_units": [UNIT_A]})
    await _setup(hass, entry)
    assert _sensor(hass, entry, UNIT_A).name.endswith("Heating cap Registry A")
