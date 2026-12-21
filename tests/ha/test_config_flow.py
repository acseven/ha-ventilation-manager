"""Config flow, subentry flows, setup check and reload. Entity ids are made up."""

import pytest
from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ventilation_manager.const import DOMAIN
from custom_components.ventilation_manager.engine.model import Speed

CLIMATE = "climate.vent_unit_1"
DRY = ["sensor.room_a_rh", "sensor.room_b_rh", "sensor.room_c_rh"]


def _sub(kind: str, data: dict, title: str | None = None) -> dict:
    return {"subentry_type": kind, "data": data, "title": title or kind, "unique_id": None}


def _wet_data(name: str, sensor: str | None = None) -> dict:
    sensor = sensor or f"sensor.{name.lower()}_rh"
    return {"room": name, "humidity_sensor": sensor, "on_above": 10.0, "off_below": 6.0}


def _wet(name: str) -> dict:
    return _sub("wet_room", _wet_data(name) | {"max_age": 45}, name)


HOUSE = _sub("house", {"room_sensors": DRY})


async def _entry(
    hass: HomeAssistant, *subs: dict, climate: str = CLIMATE, state=ConfigEntryState.LOADED
) -> MockConfigEntry:
    """An entry set up from `subs` (default: complete, so it is LOADED with an engine)."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Unit",
        unique_id=climate,
        data={"climate_entity": climate},
        subentries_data=list(subs) if subs else [_wet("WC"), HOUSE],
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is state
    return entry


async def _add(hass: HomeAssistant, entry: MockConfigEntry, kind: str, data: dict) -> dict:
    r = await hass.config_entries.subentries.async_init(
        (entry.entry_id, kind), context={"source": SOURCE_USER}
    )
    r = await hass.config_entries.subentries.async_configure(r["flow_id"], data)
    await hass.async_block_till_done()
    return r


async def _edit(hass: HomeAssistant, entry: MockConfigEntry, kind: str, data: dict) -> dict:
    (sub,) = [s for s in entry.subentries.values() if s.subentry_type == kind]
    r = await hass.config_entries.subentries.async_init(
        (entry.entry_id, kind),
        context={"source": SOURCE_RECONFIGURE, "subentry_id": sub.subentry_id},
    )
    assert r["type"] is FlowResultType.FORM
    r = await hass.config_entries.subentries.async_configure(r["flow_id"], data)
    await hass.async_block_till_done()
    return r


async def test_fresh_entry_is_idle_then_rooms_load_the_engine(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert r["type"] is FlowResultType.FORM
    r = await hass.config_entries.flow.async_configure(
        r["flow_id"], {"name": "Unit", "climate_entity": CLIMATE}
    )
    assert r["type"] is FlowResultType.CREATE_ENTRY
    entry = r["result"]
    # the form defaults
    assert (dict(entry.data), entry.unique_id, entry.subentries) == (
        {"climate_entity": CLIMATE, "silence_minutes": 120, "send_commands": False},
        CLIMATE,
        {},
    )
    # Incomplete is not a setup error: LOADED, idle, one warning.
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.config is None
    assert "not configured yet" in caplog.text

    assert (await _add(hass, entry, "wet_room", _wet_data("WC") | {"max_age": 45}))[
        "type"
    ] is FlowResultType.CREATE_ENTRY
    assert entry.runtime_data.config is None  # still no house
    assert (await _add(hass, entry, "house", {"room_sensors": DRY}))[
        "type"
    ] is FlowResultType.CREATE_ENTRY
    assert entry.state is ConfigEntryState.LOADED
    cfg = entry.runtime_data.config
    assert set(cfg.wet_rooms) == {"wc"} and cfg.min_rooms == 4
    assert entry.runtime_data.bindings.climate == CLIMATE

    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    r = await hass.config_entries.flow.async_configure(
        r["flow_id"], {"name": "Again", "climate_entity": CLIMATE}
    )
    assert (r["type"], r["reason"]) == (FlowResultType.ABORT, "already_configured")


async def test_invalid_entry_is_a_setup_error(hass: HomeAssistant) -> None:
    wet = _sub("wet_room", _wet_data("Bath", DRY[0]))  # a house sensor again
    entry = await _entry(hass, wet, HOUSE, state=ConfigEntryState.SETUP_ERROR)
    assert "sensor.room_a_rh configured twice" in entry.reason


async def test_adding_a_subentry_reloads(hass: HomeAssistant) -> None:
    entry = await _entry(hass)
    r = await _add(
        hass, entry, "wet_room", _wet_data("Kitchen") | {"on_above": 8.0, "off_below": 4.0}
    )
    assert r["type"] is FlowResultType.CREATE_ENTRY
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.config.wet_rooms["kitchen"].on_above == 8.0  # reloaded


async def test_wet_room_errors(hass: HomeAssistant) -> None:
    entry = await _entry(hass)
    for data, error in [
        (_wet_data("wc", "sensor.other_rh"), "room_exists"),
        (_wet_data("Bath") | {"on_above": 5.0}, "off_above_on"),
    ]:
        r = await _add(hass, entry, "wet_room", data)
        assert (r["type"], r["errors"]) == (FlowResultType.FORM, {"base": error})


async def test_forms_check_the_whole_entry(hass: HomeAssistant) -> None:
    entry = await _entry(hass)
    cases = [
        # one sensor in two wet rooms
        (_add, "wet_room", _wet_data("Bath", "sensor.wc_rh"), "sensor.wc_rh configured twice"),
        # min_rooms above the room count (3 dry + 1 wet)
        (_edit, "house", {"room_sensors": DRY, "min_rooms": 5}, "min_rooms 5 > 4"),
    ]
    for step, kind, data, detail in cases:
        r = await step(hass, entry, kind, data)
        assert (r["type"], r["errors"]) == (FlowResultType.FORM, {"base": "invalid_config"})
        assert detail in r["description_placeholders"]["error"]
    assert len(entry.subentries) == 2 and entry.runtime_data.config.min_rooms == 4


async def test_wet_sensor_in_the_house_is_a_clear_error(hass: HomeAssistant) -> None:
    entry = await _entry(hass)
    hass.states.async_set("sensor.wc_rh", "50", {"friendly_name": "WC humidity"})
    # house side: the name when the state exists
    r = await _edit(hass, entry, "house", {"room_sensors": [*DRY, "sensor.wc_rh"]})
    assert (r["type"], r["errors"]) == (FlowResultType.FORM, {"base": "sensor_in_wet_room"})
    assert r["description_placeholders"]["error"] == "WC humidity"
    # wet-room side: the id when there is no state
    r = await _add(hass, entry, "wet_room", _wet_data("Bath", DRY[0]))
    assert (r["type"], r["errors"]) == (FlowResultType.FORM, {"base": "sensor_in_wet_room"})
    assert r["description_placeholders"]["error"] == DRY[0]
    # a valid setup still passes
    r = await _add(hass, entry, "wet_room", _wet_data("Bath"))
    assert r["type"] is FlowResultType.CREATE_ENTRY


async def test_single_subentry_types_allow_one(hass: HomeAssistant) -> None:
    entry = await _entry(hass)
    r = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "house"), context={"source": SOURCE_USER}
    )
    assert (r["type"], r["reason"]) == (FlowResultType.ABORT, "already_configured")
    assert (await _add(hass, entry, "schedule", {}))["type"] is FlowResultType.CREATE_ENTRY
    (sched,) = [s for s in entry.subentries.values() if s.subentry_type == "schedule"]
    assert sched.data["peak_night_start"] == "22:00:00"
    assert sched.data["peak_night_end"] == "08:00:00"
    assert sched.data["quiet_end"] == "07:00:00"


async def test_bypass_subentry_uses_the_defaults_and_loads(hass: HomeAssistant) -> None:
    entry = await _entry(hass)
    assert entry.runtime_data.config.bypass is None
    r = await _add(hass, entry, "bypass", {})
    assert r["type"] is FlowResultType.CREATE_ENTRY
    (sub,) = [s for s in entry.subentries.values() if s.subentry_type == "bypass"]
    assert sub.data == {"setpoint": 24.0, "margin": 2.0, "min_outdoor": 14.0, "daily_release": True}
    assert entry.runtime_data.config.bypass is not None
    r = await _edit(hass, entry, "bypass", {"setpoint": 25.0, "open_command": "cmd_open"})
    assert (r["type"], r["reason"]) == (FlowResultType.ABORT, "reconfigure_successful")
    assert entry.runtime_data.config.bypass.setpoint == 25.0
    assert entry.runtime_data.bindings.bypass_open == "cmd_open"


async def test_occupancy_subentry_uses_the_defaults_and_loads(hass: HomeAssistant) -> None:
    entry = await _entry(hass)
    assert entry.runtime_data.bindings.co2 is None
    r = await _add(hass, entry, "occupancy", {})
    assert r["type"] is FlowResultType.CREATE_ENTRY
    (sub,) = [s for s in entry.subentries.values() if s.subentry_type == "occupancy"]
    assert sub.data == {"party_keywords": "", "tracker_max_age": 240, "co2_max_age": 45}
    assert entry.runtime_data.config.age("co2").total_seconds() == 45 * 60
    r = await _edit(hass, entry, "occupancy", {"co2_sensor": "sensor.hall_co2"})
    assert (r["type"], r["reason"]) == (FlowResultType.ABORT, "reconfigure_successful")
    assert entry.runtime_data.bindings.co2 == "sensor.hall_co2"
    r = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "occupancy"), context={"source": SOURCE_USER}
    )
    assert (r["type"], r["reason"]) == (FlowResultType.ABORT, "already_configured")


async def test_climate_subentry_uses_the_defaults_and_loads(hass: HomeAssistant) -> None:
    entry = await _entry(hass)
    assert entry.runtime_data.bindings.hvac_units == ()
    r = await _add(hass, entry, "climate", {})
    assert r["type"] is FlowResultType.CREATE_ENTRY
    (sub,) = [s for s in entry.subentries.values() if s.subentry_type == "climate"]
    assert sub.data == {"hvac_cap": 24.0}
    data = {"hvac_units": ["climate.split_a"], "hvac_power_sensor": "sensor.hvac_power"}
    r = await _edit(hass, entry, "climate", data | {"hvac_cap": 23.0})
    assert (r["type"], r["reason"]) == (FlowResultType.ABORT, "reconfigure_successful")
    b = entry.runtime_data.bindings
    assert (b.hvac_units, b.hvac_power, b.hvac_cap) == (
        ("climate.split_a",),
        "sensor.hvac_power",
        23.0,
    )
    r = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "climate"), context={"source": SOURCE_USER}
    )
    assert (r["type"], r["reason"]) == (FlowResultType.ABORT, "already_configured")


async def test_reconfigure_house_updates_and_reloads(hass: HomeAssistant) -> None:
    entry = await _entry(hass)
    r = await _edit(hass, entry, "house", {"room_sensors": DRY, "min_rooms": 3})
    assert (r["type"], r["reason"]) == (FlowResultType.ABORT, "reconfigure_successful")
    assert entry.runtime_data.config.min_rooms == 3


async def test_reconfigure_unit_moves_the_unique_id(hass: HomeAssistant) -> None:
    other = await _entry(hass, climate="climate.vent_unit_2")
    entry = await _entry(hass)

    async def reconfigure(climate: str) -> dict:
        r = await entry.start_reconfigure_flow(hass)
        assert r["type"] is FlowResultType.FORM
        r = await hass.config_entries.flow.async_configure(
            r["flow_id"], {"climate_entity": climate}
        )
        await hass.async_block_till_done()
        return r

    r = await reconfigure(other.unique_id)
    assert (r["type"], r["reason"]) == (FlowResultType.ABORT, "already_configured")
    assert entry.unique_id == CLIMATE

    r = await reconfigure("climate.vent_unit_3")
    assert (r["type"], r["reason"]) == (FlowResultType.ABORT, "reconfigure_successful")
    assert entry.unique_id == entry.data["climate_entity"] == "climate.vent_unit_3"
    assert entry.runtime_data.bindings.climate == "climate.vent_unit_3"  # reloaded


async def test_unit_silence_is_at_least_60_minutes(hass: HomeAssistant) -> None:
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    data = {"name": "Unit", "climate_entity": CLIMATE}
    with pytest.raises(InvalidData):
        await hass.config_entries.flow.async_configure(r["flow_id"], data | {"silence_minutes": 59})
    r = await hass.config_entries.flow.async_configure(r["flow_id"], data | {"silence_minutes": 60})
    assert r["type"] is FlowResultType.CREATE_ENTRY


async def test_schedule_subentry_base_speed(hass: HomeAssistant) -> None:
    entry = await _entry(hass)
    r = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "schedule"), context={"source": SOURCE_USER}
    )
    assert r["type"] is FlowResultType.FORM
    fields = {k.schema: k for k in r["data_schema"].schema}
    assert next(iter(fields)) == "base_speed"  # the first field
    assert fields["base_speed"].default() == "medium"
    assert (await _add(hass, entry, "schedule", {"base_speed": "low"}))[
        "type"
    ] is FlowResultType.CREATE_ENTRY
    (sched,) = [s for s in entry.subentries.values() if s.subentry_type == "schedule"]
    assert sched.data["base_speed"] == "low"
    r = await _edit(hass, entry, "schedule", {"base_speed": "low"})
    assert (r["type"], r["reason"]) == (FlowResultType.ABORT, "reconfigure_successful")
    assert entry.subentries[sched.subentry_id].data["base_speed"] == "low"
    assert entry.runtime_data.config.base_speed is Speed.LOW
