"""Controller and entities: decisions, no command sent, restore after restart. Made-up ids."""

import json
from dataclasses import replace
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_CALL_SERVICE, EVENT_HOMEASSISTANT_FINAL_WRITE
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)

from custom_components.ventilation_manager import runtime
from custom_components.ventilation_manager.const import DOMAIN
from custom_components.ventilation_manager.engine.model import (
    Bypass,
    BypassDecision,
    Decision,
    Inputs,
    Occupancy,
    Priority,
    Reading,
    ScheduleSlot,
    Speed,
    Window,
)
from custom_components.ventilation_manager.sensor import BypassSensor, ReasonSensor

CLIMATE = "climate.vent_unit_1"
REMOTE = "remote.vent_unit_1"
DRY = ["sensor.room_a_rh", "sensor.room_b_rh", "sensor.room_c_rh"]
WC = "sensor.wc_rh"
NOON = "2026-01-15 20:00:00+00:00"  # 12:00 in the test zone (US/Pacific): no night window


INDOOR, OUTDOOR, POSITION = "sensor.unit_temp", "sensor.unit_out_temp", "binary_sensor.bypass"
BYPASS = [
    {
        "subentry_type": "outside",
        "data": {"outdoor_temp_sensor": OUTDOOR},
        "title": "outside",
        "unique_id": None,
    },
    {
        "subentry_type": "bypass",
        "data": {
            "bypass_position_sensor": POSITION,
            "setpoint": 24.0,
            "margin": 2.0,
            "min_outdoor": 14.0,
            "daily_release": True,
            "open_command": "cmd_open",
        },
        "title": "bypass",
        "unique_id": None,
    },
]


def _warm(hass: HomeAssistant, position: str = "off") -> None:
    """Warm inside, cooler outside: the bypass rule wants open."""
    hass.states.async_set(INDOOR, "25.0", {"unit_of_measurement": "°C"})
    hass.states.async_set(OUTDOOR, "18.0", {"unit_of_measurement": "°C"})
    hass.states.async_set(POSITION, position)


def _entry(
    hass: HomeAssistant,
    room: str = "WC",
    climate: str = CLIMATE,
    extra: list[dict] | None = None,
    **unit: Any,
) -> MockConfigEntry:
    wet = {"room": room, "humidity_sensor": WC, "on_above": 10.0, "off_below": 6.0}
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Unit",
        unique_id=climate,
        data={"climate_entity": climate, **unit},
        subentries_data=[
            {"subentry_type": "wet_room", "data": wet, "title": room, "unique_id": None},
            {
                "subentry_type": "house",
                "data": {"room_sensors": DRY},
                "title": "house",
                "unique_id": None,
            },
            *(extra or []),
        ],
    )
    entry.add_to_hass(hass)
    return entry


def _states(hass: HomeAssistant, wc: float = 75.0, speed: str | None = "speed 2, medium") -> None:
    hass.states.async_set(CLIMATE, "fan_only", {"fan_mode": speed})
    for s in DRY:
        hass.states.async_set(s, "50")
    hass.states.async_set(WC, str(wc))


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


async def _tick(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    minutes: int,
    report: bool = True,
    wc: float = 75.0,
) -> None:
    for _ in range(minutes):
        freezer.tick(timedelta(minutes=1))
        if report:
            _states(hass, wc)  # the sensors keep reporting
        async_fire_time_changed(hass)
        await hass.async_block_till_done()


def _ids(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, str]:
    reg = er.async_get(hass)
    return {
        e.translation_key: e.entity_id
        for e in er.async_entries_for_config_entry(reg, entry.entry_id)
    }


@pytest.mark.freeze_time(NOON)
async def test_peak_is_shown_and_no_command_is_sent(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    calls: list[Event] = []

    @callback
    def record(event: Event) -> None:
        calls.append(event)

    hass.bus.async_listen(EVENT_CALL_SERVICE, record)
    entry = _entry(hass, remote_entity=REMOTE)
    _states(hass)
    await _setup(hass, entry)
    await _tick(hass, freezer, 6)  # past the restart guard (set_settle 5 min)
    ids = _ids(hass, entry)
    assert set(ids) == {"mode", "reason", "house_humid", "peak", "unit"}
    reason = hass.states.get(ids["reason"])
    assert reason.state == "peak"
    assert reason.attributes["detail"].startswith("would send high: "), reason.attributes
    assert reason.attributes["would_send"] == "high" and "priority" not in reason.attributes
    assert ReasonSensor._Entity__combined_unrecorded_attributes >= {"detail"}
    assert BypassSensor._Entity__combined_unrecorded_attributes >= {"reason"}
    assert reason.attributes["options"] == ["manual", "safety", "peak", "house", "schedule", "base"]
    assert hass.states.get(ids["peak"]).state == "on"
    assert hass.states.get(ids["house_humid"]).state == "off"
    fan = hass.states.get(ids["unit"])
    assert (fan.state, fan.attributes["preset_mode"]) == ("on", "medium")
    assert hass.states.get(ids["mode"]).state == "auto"
    # The peak device is the wet room's own device.
    peak = er.async_get(hass).async_get(ids["peak"])
    assert peak.config_subentry_id is not None
    # Commands are off: no service call at all, and the engine does not think it sent.
    await _tick(hass, freezer, 30)
    assert calls == []
    assert entry.runtime_data.controller.state.last_command is None
    assert hass.states.get(ids["reason"]).attributes["detail"].startswith("would send high: ")

    # The fan is read only. Only the test's own calls go out.
    unit = {"entity_id": ids["unit"]}
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "fan", "set_preset_mode", {**unit, "preset_mode": "high"}, blocking=True
        )
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("fan", "turn_on", unit, blocking=True)
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "fan", "set_percentage", {**unit, "percentage": 100}, blocking=True
        )
    await hass.async_block_till_done()
    assert [(c.data["domain"], c.data["service"]) for c in calls] == [
        ("fan", "set_preset_mode"),
        ("fan", "turn_on"),
        ("fan", "set_percentage"),
    ]


@pytest.mark.freeze_time(NOON)
async def test_the_switch_is_the_only_command_path(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    climate = async_mock_service(hass, "climate", "set_fan_mode")
    ramses = async_mock_service(hass, "ramses_cc", "send_command")
    entry = _entry(hass, remote_entity=REMOTE, send_commands=True)
    _states(hass)
    await _setup(hass, entry)
    await _tick(hass, freezer, 6)
    assert [c.data for c in ramses] == [{"entity_id": REMOTE, "command": "high"}]
    assert climate == []


@pytest.mark.freeze_time(NOON)
async def test_shadow_by_default_sends_nothing(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    climate = async_mock_service(hass, "climate", "set_fan_mode")
    ramses = async_mock_service(hass, "ramses_cc", "send_command")
    entry = _entry(hass, remote_entity=REMOTE)
    _states(hass)
    await _setup(hass, entry)
    await _tick(hass, freezer, 6)
    assert ramses == [] and climate == []
    reason = hass.states.get(_ids(hass, entry)["reason"])
    assert reason.attributes["detail"].startswith("would send high: ")


@pytest.mark.freeze_time(NOON)
async def test_active_detail_says_send(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    ramses = async_mock_service(hass, "ramses_cc", "send_command")
    entry = _entry(hass, remote_entity=REMOTE, send_commands=True)
    _states(hass)
    await _setup(hass, entry)
    # The detail says "send" while the command goes out; then the engine waits for the unit.
    detail = hass.states.get(_ids(hass, entry)["reason"]).attributes["detail"]
    assert detail.startswith("send high: ")
    await _tick(hass, freezer, 6)
    assert [c.data for c in ramses] == [{"entity_id": REMOTE, "command": "high"}]
    detail = hass.states.get(_ids(hass, entry)["reason"]).attributes["detail"]
    assert "waiting for the unit" in detail and not detail.startswith("would send")


@pytest.mark.freeze_time(NOON)
async def test_the_send_switch_toggles_on_reconfigure(hass: HomeAssistant) -> None:
    """Cut-over and rollback: the reconfigured entry reloads with the new gate."""
    ramses = async_mock_service(hass, "ramses_cc", "send_command")
    entry = _entry(hass, remote_entity=REMOTE)
    _states(hass)
    await _setup(hass, entry)

    async def set_send(value: bool) -> None:
        r = await entry.start_reconfigure_flow(hass)
        r = await hass.config_entries.flow.async_configure(
            r["flow_id"],
            {"climate_entity": CLIMATE, "remote_entity": REMOTE, "send_commands": value},
        )
        await hass.async_block_till_done()
        assert (r["type"], r["reason"]) == (FlowResultType.ABORT, "reconfigure_successful")

    await set_send(True)  # cut-over: the pending decision goes out at once
    assert entry.runtime_data.bindings.send
    assert [c.data for c in ramses] == [{"entity_id": REMOTE, "command": "high"}]
    await set_send(False)  # rollback: shadow again, nothing more goes out
    assert not entry.runtime_data.bindings.send and len(ramses) == 1


@pytest.mark.parametrize(
    ("fan_mode", "preset"),
    [
        ("speed 1, low", "low"),
        ("speed 3, high", "high"),
        ("speed 3 temporary override", "boost"),
        ("medium", "medium"),
        (None, None),
    ],
)
async def test_the_unit_speed_text_is_parsed(
    hass: HomeAssistant, fan_mode: str | None, preset: str | None
) -> None:
    entry = _entry(hass)
    _states(hass, speed=fan_mode)
    await _setup(hass, entry)
    assert hass.states.get(_ids(hass, entry)["unit"]).attributes["preset_mode"] == preset


@pytest.mark.freeze_time(NOON)
async def test_only_a_real_speed_change_moves_the_change_time(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass)
    _states(hass)
    await _setup(hass, entry)
    controller = entry.runtime_data.controller
    assert controller._unit_changed_at is None  # the first reading is not a change
    for speed in (None, "speed 2, medium"):  # a gap, then the same speed
        freezer.tick(timedelta(minutes=1))
        hass.states.async_set(CLIMATE, "fan_only", {"fan_mode": speed})
        await hass.async_block_till_done()
    assert controller._unit_changed_at is None
    for speed in (None, "speed 1, low"):  # a gap, then a new speed: a change
        freezer.tick(timedelta(minutes=1))
        hass.states.async_set(CLIMATE, "fan_only", {"fan_mode": speed})
        await hass.async_block_till_done()
    assert controller._unit_changed_at == dt_util.utcnow()


@pytest.mark.freeze_time(NOON)
async def test_temperatures_are_converted_to_celsius(hass: HomeAssistant) -> None:
    entry = _entry(hass, indoor_temp_sensor="sensor.unit_temp_f")
    hass.states.async_set("sensor.unit_temp_f", "68", {"unit_of_measurement": "°F"})
    _states(hass)
    await _setup(hass, entry)
    inputs = entry.runtime_data.controller._inputs(dt_util.utcnow())
    assert inputs.indoor_temp.value == pytest.approx(20.0)


@pytest.mark.freeze_time(NOON)
async def test_log_has_occupancy_and_co2(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = _entry(hass)
    _states(hass)
    await _setup(hass, entry)
    controller = entry.runtime_data.controller
    real = controller._inputs
    values = {"occupancy": Occupancy.PARTY, "co2": 1000.0}

    def fake(now: datetime) -> Inputs:
        return replace(
            real(now),
            occupancy=values["occupancy"],
            occupancy_source="helper",
            co2=Reading(values["co2"], now),
        )

    monkeypatch.setattr(controller, "_inputs", fake)
    controller.evaluate()
    assert controller.log[-1]["occupancy"] == "party"
    assert controller.log[-1]["occupancy_source"] == "helper"
    assert controller.log[-1]["co2"] == 1000.0
    n = len(controller.log)

    values["co2"] = 1100.0  # data, not key: no new entry
    controller.evaluate()
    assert len(controller.log) == n and controller.log[-1]["co2"] == 1000.0

    values["occupancy"] = Occupancy.AWAY  # part of the key: one new entry
    controller.evaluate()
    assert len(controller.log) == n + 1 and controller.log[-1]["occupancy"] == "away"


async def _peak_off(hass: HomeAssistant, freezer: FrozenDateTimeFactory, entry) -> None:
    """Peak boost on, then the wet room drops below its off level: the end debounce runs."""
    _states(hass)
    await _setup(hass, entry)
    await _tick(hass, freezer, 6)
    await _tick(hass, freezer, 1, wc=52.0)
    assert entry.runtime_data.controller.state.peak_off_since is not None


@pytest.mark.freeze_time(NOON)
async def test_a_pause_restarts_the_timers(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass)
    await _peak_off(hass, freezer, entry)
    controller = entry.runtime_data.controller
    controller.set_mode("manual")
    await _tick(hass, freezer, 20, wc=52.0)  # longer than the 10-min end debounce
    controller.set_mode("auto")
    # The old boost and its debounce are dropped: no "peak cleared", no spent room.
    assert controller.state.peak_off_since is None and controller.state.boost_kind is None
    assert controller.state.peak_spent == frozenset()


@pytest.mark.freeze_time(NOON)
async def test_a_stale_store_restarts_the_timers(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass)
    await _peak_off(hass, freezer, entry)
    assert await hass.config_entries.async_unload(entry.entry_id)
    freezer.tick(timedelta(minutes=50))  # longer than max_age
    _states(hass, wc=52.0)
    await _setup(hass, entry)
    assert entry.runtime_data.controller.state.peak_off_since == dt_util.utcnow()


async def test_a_bad_store_starts_fresh(hass: HomeAssistant, hass_storage: dict) -> None:
    entry = _entry(hass)
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}",
        "data": {"state": {"boost_kind": "nonsense"}, "mode": "manual"},
    }
    _states(hass)
    await _setup(hass, entry)
    controller = entry.runtime_data.controller
    assert controller.state.boost_kind is None and controller.mode == "manual"


async def test_removing_the_entry_deletes_the_store(
    hass: HomeAssistant, hass_storage: dict
) -> None:
    entry = _entry(hass)
    _states(hass)
    await _setup(hass, entry)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert f"{DOMAIN}.{entry.entry_id}" in hass_storage
    await hass.config_entries.async_remove(entry.entry_id)
    assert f"{DOMAIN}.{entry.entry_id}" not in hass_storage


@pytest.mark.freeze_time(NOON)
async def test_unit_unavailable_sends_nothing(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass)
    _states(hass)
    await _setup(hass, entry)
    await _tick(hass, freezer, 6)
    hass.states.async_set(CLIMATE, "unavailable")
    await hass.async_block_till_done()
    reason = hass.states.get(_ids(hass, entry)["reason"])
    assert reason.attributes["detail"].startswith("hold: unit unavailable, wants high"), reason
    assert reason.attributes["would_send"] is None
    assert hass.states.get(_ids(hass, entry)["unit"]).state == "unknown"


@pytest.mark.freeze_time(NOON)
async def test_the_timer_sees_a_silent_unit(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass)
    _states(hass)
    await _setup(hass, entry)
    await _tick(hass, freezer, 6)
    await _tick(hass, freezer, 61, report=False)  # no state change: only the 1-min timer runs
    reason = hass.states.get(_ids(hass, entry)["reason"]).attributes["detail"]
    assert reason.startswith("hold: unit unavailable"), reason


@pytest.mark.freeze_time(NOON)
async def test_state_and_mode_survive_a_restart(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass)
    _states(hass)
    await _setup(hass, entry)
    await _tick(hass, freezer, 6)
    ids = _ids(hass, entry)
    started = entry.runtime_data.controller.state.boost_started
    assert started is not None
    await hass.services.async_call(
        "select", "select_option", {"entity_id": ids["mode"], "option": "manual"}, blocking=True
    )
    assert hass.states.get(ids["reason"]).attributes["detail"] == "mode manual"

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    controller = entry.runtime_data.controller
    assert controller.mode == "manual" and controller.state.boost_started == started
    assert hass.states.get(ids["mode"]).state == "manual"
    assert hass.states.get(ids["peak"]).state == "on"


async def test_idle_entry_has_no_entities(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, title="Unit", unique_id=CLIMATE, data={"climate_entity": CLIMATE}
    )
    entry.add_to_hass(hass)
    await _setup(hass, entry)
    assert _ids(hass, entry) == {}
    unload = AsyncMock(return_value=False)
    with patch.object(hass.config_entries, "async_unload_platforms", unload):
        assert await hass.config_entries.async_unload(entry.entry_id)
    unload.assert_not_called()


async def _select(hass: HomeAssistant, entry: MockConfigEntry, mode: str) -> None:
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": _ids(hass, entry)["mode"], "option": mode},
        blocking=True,
    )


@pytest.mark.freeze_time(NOON)
async def test_holiday_runs_a_low_base_and_keeps_the_peaks(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass)
    _states(hass, wc=50.0)  # no peak
    await _setup(hass, entry)
    await _select(hass, entry, "holiday")
    await _tick(hass, freezer, 6, wc=50.0)
    d = entry.runtime_data.controller.decision
    assert (d.speed, d.target) == ("low", "low") and d.reason.startswith("holiday: base"), d
    await _tick(hass, freezer, 1)  # the wet room goes up: the peak boost still runs
    d = entry.runtime_data.controller.decision
    assert (d.speed, d.priority.name) == ("high", "PEAK"), d
    assert hass.states.get(_ids(hass, entry)["peak"]).state == "on"

    await _select(hass, entry, "manual")
    d = entry.runtime_data.controller.decision
    assert (d.speed, d.target, d.reason) == (None, None, "mode manual")
    await _select(hass, entry, "auto")
    assert entry.runtime_data.controller.decision.reason.startswith("peak")


@pytest.mark.freeze_time(NOON)
async def test_holiday_keeps_low_with_base_high(hass: HomeAssistant) -> None:
    entry = _entry(
        hass,
        extra=[
            {
                "subentry_type": "schedule",
                "data": {"base_speed": "high"},
                "title": "schedule",
                "unique_id": None,
            }
        ],
    )
    _states(hass, wc=50.0)
    await _setup(hass, entry)
    controller = entry.runtime_data.controller
    assert controller.config.base_speed is Speed.HIGH
    await _select(hass, entry, "holiday")
    d = controller.decision
    assert (d.speed, d.target) == ("low", "low") and d.reason.startswith("holiday: base"), d


async def _act(hass: HomeAssistant, service: str, **data) -> dict | None:
    return await hass.services.async_call(
        DOMAIN, service, data, blocking=True, return_response=service == "get_decisions"
    )


@pytest.mark.freeze_time(NOON)
async def test_the_manual_hold_and_the_decision_log(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass)
    _states(hass)
    await _setup(hass, entry)
    await _tick(hass, freezer, 6)
    controller = entry.runtime_data.controller
    await _act(hass, "set_manual", config_entry_id=entry.entry_id, minutes=30)
    assert controller.state.manual_until == dt_util.utcnow() + timedelta(minutes=30)
    assert controller.decision.priority.name == "MANUAL"
    assert controller.decision.reason.startswith("manual until"), controller.decision
    await _act(hass, "clear_manual", config_entry_id=entry.entry_id)
    assert controller.state.manual_until is None
    assert controller.decision.speed == "high"

    await _tick(hass, freezer, 5)  # the same decision: no new entries
    log = (await _act(hass, "get_decisions", config_entry_id=entry.entry_id))["decisions"]
    assert log[-1]["speed"] == "high" and log[-2]["reason"].startswith("manual until")
    keys = [(e["speed"], e["target"], e["reason"]) for e in log]
    assert all(a != b for a, b in zip(keys, keys[1:], strict=False))
    # The log survives a restart.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.controller.log[: len(log)] == log


async def test_the_actions_need_a_running_entry(hass: HomeAssistant) -> None:
    with pytest.raises(ServiceValidationError):
        await _act(hass, "get_decisions", config_entry_id="no_such_entry")
    idle = MockConfigEntry(
        domain=DOMAIN, title="Unit", unique_id=CLIMATE, data={"climate_entity": CLIMATE}
    )
    idle.add_to_hass(hass)
    await _setup(hass, idle)
    with pytest.raises(ServiceValidationError):
        await _act(hass, "set_manual", config_entry_id=idle.entry_id, minutes=10)


@pytest.mark.freeze_time(NOON)
async def test_diagnostics_hide_the_entity_ids_and_names(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, hass_client
) -> None:
    entry = _entry(hass, room="Guest Bath", remote_entity=REMOTE)
    _states(hass)
    await _setup(hass, entry)
    await _tick(hass, freezer, 6)
    diag = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    text = json.dumps(diag)
    for private in [CLIMATE, REMOTE, WC, *DRY, "Guest Bath", "guest_bath", '"Unit"']:
        assert private not in text, private
    assert diag["decision"]["reason"].startswith("peak: room_1 over"), diag["decision"]
    assert diag["mode"] == "auto" and diag["log"]
    assert "entity_1" in text and "room_1" in diag["state"]["peak_on"]


@pytest.mark.freeze_time(NOON)
async def test_holiday_skips_the_schedule_slots(hass: HomeAssistant) -> None:
    entry = _entry(hass)
    _states(hass, wc=50.0)
    await _setup(hass, entry)
    controller = entry.runtime_data.controller
    all_day = ScheduleSlot("day", Window(time(0), time(23, 59)), Speed.HIGH)
    controller.config = replace(controller.config, schedule=(all_day,))
    controller.evaluate()
    assert controller.decision.target == "high"  # auto: the slot applies
    await _select(hass, entry, "holiday")
    assert controller.decision.target == "low", controller.decision


@pytest.mark.freeze_time(NOON)
async def test_leaving_manual_drops_an_old_boost(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass)
    _states(hass)
    await _setup(hass, entry)
    await _tick(hass, freezer, 6)
    controller = entry.runtime_data.controller
    assert controller.state.boost_kind is not None
    await _select(hass, entry, "manual")
    await _tick(hass, freezer, 130)  # past the 2-h boost limit
    await _select(hass, entry, "auto")
    await _tick(hass, freezer, 1)
    # Without the clear, the old boost ends on its limit and the room counts as spent.
    assert controller.decision.speed == "high", controller.decision
    assert controller.state.peak_spent == frozenset()


async def test_the_log_key_ignores_the_reason_text(hass: HomeAssistant) -> None:
    entry = _entry(hass)
    _states(hass)
    await _setup(hass, entry)
    controller = entry.runtime_data.controller
    n = len(controller.log)
    for text in ("peak off since 12:01", "peak off since 12:02"):
        now = dt_util.utcnow()
        decision = Decision(None, Speed.HIGH, text, Priority.PEAK)
        controller._log(now, decision, controller._inputs(now))
    assert len(controller.log) == n + 1 and controller.log[-1]["reason"].endswith("12:01")


async def test_bad_log_entries_are_dropped(hass: HomeAssistant, hass_storage: dict) -> None:
    entry = _entry(hass)
    good = {"at": "2026-01-15T20:00:00+00:00", "speed": None, "target": None, "priority": "base"}
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}",
        "data": {"state": {}, "mode": "auto", "log": [1, "x", good]},
    }
    _states(hass)
    await _setup(hass, entry)
    assert entry.runtime_data.controller.log[0] == good


def test_exception_texts_use_the_message_format() -> None:
    folder = Path(runtime.__file__).parent / "translations"
    for lang in ("en", "pt"):
        exceptions = json.loads((folder / f"{lang}.json").read_text())["exceptions"]
        assert all(set(v) == {"message"} for v in exceptions.values()), lang


@pytest.mark.freeze_time(NOON)
async def test_diagnostics_with_a_room_named_like_a_reason_word(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, hass_client
) -> None:
    entry = _entry(hass, room="Peak")
    _states(hass)
    await _setup(hass, entry)
    await _tick(hass, freezer, 6)
    diag = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert "Peak" not in json.dumps(diag)
    # Over-redaction of the word in the reason is fine; the keys stay readable.
    assert "peak_on" in diag["state"] and diag["state"]["peak_on"] == ["room_1"]


@pytest.mark.freeze_time(NOON)
async def test_a_silent_unit_raises_a_repair_issue(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass, silence_minutes=60)
    _states(hass)
    await _setup(hass, entry)
    issue_id = f"unit_silent_{entry.entry_id}"
    reg = ir.async_get(hass)
    await _tick(hass, freezer, 10, report=False)
    # The gateway drops the unit: "unavailable" is a state change, not a report.
    hass.states.async_set(CLIMATE, "unavailable")
    await _tick(hass, freezer, 50, report=False)
    assert reg.async_get_issue(DOMAIN, issue_id) is None  # not longer than 60 min yet
    await _tick(hass, freezer, 1, report=False)
    issue = reg.async_get_issue(DOMAIN, issue_id)
    assert issue.translation_key == "unit_silent"
    assert issue.translation_placeholders == {"name": "Unit", "minutes": "60"}
    _states(hass)  # the unit reports again: the issue clears itself
    await hass.async_block_till_done()
    assert reg.async_get_issue(DOMAIN, issue_id) is None

    await _tick(hass, freezer, 61, report=False)  # silent again, then the entry is removed
    assert reg.async_get_issue(DOMAIN, issue_id) is not None
    await hass.config_entries.async_remove(entry.entry_id)
    assert reg.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.freeze_time(NOON)
async def test_a_reload_while_silent_clears_the_issue(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass, silence_minutes=60)
    _states(hass)
    await _setup(hass, entry)
    issue_id = f"unit_silent_{entry.entry_id}"
    reg = ir.async_get(hass)
    await _tick(hass, freezer, 61, report=False)
    assert reg.async_get_issue(DOMAIN, issue_id) is not None
    assert await hass.config_entries.async_reload(entry.entry_id)  # e.g. a room edit
    await hass.async_block_till_done()
    assert reg.async_get_issue(DOMAIN, issue_id) is None
    _states(hass)  # the unit reports: no stale issue is left behind
    await _tick(hass, freezer, 1)
    assert reg.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.freeze_time(NOON)
async def test_only_the_silent_unit_gets_the_issue(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    other = "climate.vent_unit_2"
    silent, talking = _entry(hass), _entry(hass, climate=other)
    _states(hass)
    hass.states.async_set(other, "fan_only", {"fan_mode": "speed 1, low"})
    await _setup(hass, silent)  # the domain setup loads both entries
    assert talking.state is ConfigEntryState.LOADED
    for minute in range(121):
        freezer.tick(timedelta(minutes=1))
        hass.states.async_set(other, "fan_only", {"fan_mode": f"speed {1 + minute % 2}"})
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    reg = ir.async_get(hass)
    assert reg.async_get_issue(DOMAIN, f"unit_silent_{silent.entry_id}") is not None
    assert reg.async_get_issue(DOMAIN, f"unit_silent_{talking.entry_id}") is None


@pytest.mark.freeze_time(NOON)
async def test_an_old_entry_without_the_field_uses_120_minutes(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass)  # no silence_minutes: a 4b entry
    _states(hass)
    await _setup(hass, entry)
    issue_id = f"unit_silent_{entry.entry_id}"
    reg = ir.async_get(hass)
    await _tick(hass, freezer, 120, report=False)
    assert reg.async_get_issue(DOMAIN, issue_id) is None
    await _tick(hass, freezer, 1, report=False)
    assert reg.async_get_issue(DOMAIN, issue_id).translation_placeholders["minutes"] == "120"


@pytest.mark.freeze_time(NOON)
async def test_same_state_reports_keep_the_issue_away(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass, silence_minutes=60)
    _states(hass)
    await _setup(hass, entry)
    await _tick(hass, freezer, 90)  # the same state every minute: last_reported only
    assert hass.states.get(CLIMATE).last_updated < dt_util.utcnow() - timedelta(minutes=60)
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"unit_silent_{entry.entry_id}") is None


@pytest.mark.parametrize("mode", ["auto", "holiday", "manual"])
@pytest.mark.freeze_time(NOON)
async def test_shadow_sends_nothing_in_any_mode(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, mode: str
) -> None:
    calls: list[Event] = []

    @callback
    def record(event: Event) -> None:
        calls.append(event)

    hass.bus.async_listen(EVENT_CALL_SERVICE, record)
    # Mocked, so a send with the gate on is a recorded call and not a teardown error.
    async_mock_service(hass, "ramses_cc", "send_command")
    async_mock_service(hass, "climate", "set_fan_mode")
    entry = _entry(hass, extra=BYPASS, remote_entity=REMOTE, indoor_temp_sensor=INDOOR)
    _states(hass)
    _warm(hass)
    await _setup(hass, entry)
    entry.runtime_data.controller.set_mode(mode)
    await _tick(hass, freezer, 30)  # a peak: the engine wants high; the bypass wants open
    assert calls == [], [c.data for c in calls]
    controller = entry.runtime_data.controller
    if mode != "manual":
        assert controller.decision.target == "high"
        assert controller.bypass.target == "open" and controller.state.bypass_open
    else:
        assert controller.bypass.target is None and not controller.state.bypass_open


@pytest.mark.freeze_time(NOON)
async def test_the_sender_needs_a_fresh_available_unit(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass, remote_entity=REMOTE, send_commands=True)
    _states(hass, wc=50.0)
    await _setup(hass, entry)
    ramses = async_mock_service(hass, "ramses_cc", "send_command")
    controller = entry.runtime_data.controller
    freezer.tick(timedelta(minutes=61))  # the unit's last report is older than 60 min
    controller._send(Speed.HIGH)
    _states(hass, wc=50.0)
    hass.states.async_set(CLIMATE, "unavailable")
    controller._send(Speed.HIGH)
    await hass.async_block_till_done()
    assert ramses == []
    _states(hass, wc=50.0)  # fresh and available: the gate is the only thing left
    controller._send(Speed.HIGH)
    await hass.async_block_till_done()
    assert [c.data for c in ramses] == [{"entity_id": REMOTE, "command": "high"}]


@pytest.mark.freeze_time(NOON)
async def test_shadow_compares_the_target_with_the_unit(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, hass_client
) -> None:
    entry = _entry(hass)
    _states(hass)  # the unit runs medium; the WC peak wants high
    await _setup(hass, entry)
    await _tick(hass, freezer, 10)
    controller = entry.runtime_data.controller
    assert controller.decision.target == "high"
    for _ in range(5):  # the existing automation follows: the unit reports high
        freezer.tick(timedelta(minutes=1))
        _states(hass, speed="speed 3, high")
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    diag = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    shadow = diag["shadow"]
    agree, disagree = controller.shadow["agree"], controller.shadow["disagree"]
    assert agree == 5 and disagree > 0 and shadow["minutes"] == agree + disagree
    assert shadow["agreement"] == round(agree / (agree + disagree), 3)
    last = shadow["disagreements"][-1]
    assert (last["target"], last["unit"], last["agree"]) == ("high", "medium", False)
    assert last["reason"]  # the reason is kept, redacted like the log
    assert "WC" not in json.dumps(diag) and "wc" not in json.dumps(shadow)
    assert controller.log[-1]["agree"] is True and controller.log[-1]["unit"] == "high"

    # The counts survive a reload; a bad stored value starts fresh.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.controller.shadow["agree"] == 5


@pytest.mark.parametrize(
    "shadow",
    [
        {"agree": "x", "disagree": 1},
        {"agree": True, "disagree": 1},
        {"agree": -1, "disagree": 1},
        {"agree": 1, "disagree": 1, "since": 5},
    ],
)
async def test_a_bad_stored_shadow_starts_fresh(
    hass: HomeAssistant, hass_storage: dict, shadow: dict
) -> None:
    entry = _entry(hass)
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}",
        "data": {"state": {}, "mode": "auto", "shadow": shadow},
    }
    _states(hass)
    await _setup(hass, entry)
    assert entry.runtime_data.controller.shadow == {
        "since": None,
        "agree": 0,
        "disagree": 0,
        "bypass_agree": 0,
        "bypass_disagree": 0,
    }


@pytest.mark.freeze_time(NOON)
async def test_a_stale_unit_speed_is_not_compared(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass)
    _states(hass)
    await _setup(hass, entry)
    controller = entry.runtime_data.controller
    for _ in range(70):  # the rooms report, the unit does not
        freezer.tick(timedelta(minutes=1))
        for s in DRY:
            hass.states.async_set(s, "50")
        hass.states.async_set(WC, "75.0")
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    counted = controller.shadow["agree"] + controller.shadow["disagree"]
    assert counted == 60, controller.shadow  # minutes 1-60: the unit speed is fresh
    assert controller.log[-1]["agree"] is None


@pytest.mark.freeze_time(NOON)
async def test_shadow_counts_survive_a_restart(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, hass_storage: dict
) -> None:
    entry = _entry(hass)
    _states(hass, wc=50.0)  # a quiet period: no decision change, no other store write
    await _setup(hass, entry)
    await _tick(hass, freezer, 25, wc=50.0)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)  # HA stop: no unload
    await hass.async_block_till_done()
    stored = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]["shadow"]
    assert stored["agree"] + stored["disagree"] == 20, stored


@pytest.mark.freeze_time(NOON)
async def test_bypass_shadow_sensor_log_and_rate(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, hass_client
) -> None:
    entry = _entry(hass, extra=BYPASS, indoor_temp_sensor=INDOOR)
    _states(hass)
    _warm(hass)
    await _setup(hass, entry)
    await _tick(hass, freezer, 16)
    controller = entry.runtime_data.controller
    assert controller.bypass.target == "open"
    ids = _ids(hass, entry)
    sensor = hass.states.get(ids["bypass"])
    assert sensor.state == "open" and sensor.attributes["position"] is False
    assert sensor.attributes["reason"].startswith("bypass open")
    # Closed so far: each open minute disagrees. Then the unit opens: agree.
    disagree = controller.shadow["bypass_disagree"]
    assert disagree > 0 and controller.shadow["bypass_agree"] == 0
    _warm(hass, position="on")
    await _tick(hass, freezer, 3)
    assert controller.shadow["bypass_agree"] == 3
    last = controller.log[-1]
    assert (last["bypass_target"], last["bypass_unit"], last["bypass_agree"]) == (
        "open",
        True,
        True,
    )
    diag = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    rate = diag["shadow"]["bypass"]
    assert rate["minutes"] == disagree + 3
    assert rate["agreement"] == round(3 / (disagree + 3), 3)
    assert rate["disagreements"][-1]["bypass_unit"] is False
    assert POSITION not in json.dumps(diag)
    # The counts survive a reload.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.controller.shadow["bypass_agree"] == 3


@pytest.mark.freeze_time(NOON)
async def test_bypass_auto_is_not_compared(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass, extra=BYPASS, indoor_temp_sensor=INDOOR)
    _states(hass)
    _warm(hass, position="on")
    hass.states.async_set(INDOOR, "22.0")  # not warm: the target is Auto
    await _setup(hass, entry)
    await _tick(hass, freezer, 10)
    controller = entry.runtime_data.controller
    assert controller.bypass.target == "auto"
    assert controller.shadow["bypass_agree"] == controller.shadow["bypass_disagree"] == 0
    assert hass.states.get(_ids(hass, entry)["bypass"]).state == "auto"


@pytest.mark.freeze_time(NOON)
async def test_the_bypass_sends_its_command_name_when_the_gate_is_on(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    ramses = async_mock_service(hass, "ramses_cc", "send_command")
    entry = _entry(
        hass, extra=BYPASS, remote_entity=REMOTE, indoor_temp_sensor=INDOOR, send_commands=True
    )
    _states(hass)
    _warm(hass)
    await _setup(hass, entry)
    await _tick(hass, freezer, 16)
    assert {"entity_id": REMOTE, "command": "cmd_open"} in [c.data for c in ramses]
    # No Auto command name is set: a release logs a warning and sends nothing.
    hass.states.async_set(INDOOR, "22.0")
    await _tick(hass, freezer, 30)
    assert entry.runtime_data.controller.state.bypass_open is False
    assert "No remote command name set for bypass auto" in caplog.text
    assert [c.data["command"] for c in ramses].count("cmd_open") == 1


async def test_shadow_saves_when_two_counts_a_minute_start_odd(hass: HomeAssistant) -> None:
    entry = _entry(hass)
    _states(hass)
    await _setup(hass, entry)
    controller = entry.runtime_data.controller
    controller.shadow = {**controller.shadow, "agree": 1}  # an odd sum; +2 a minute
    controller.decision = Decision(Speed.HIGH, Speed.HIGH, "x", Priority.PEAK)
    controller._unit_fresh = Speed.HIGH
    controller.bypass = BypassDecision(None, Bypass.OPEN, "x")
    controller._position_fresh = True
    with patch.object(controller, "_save") as save:
        for _ in range(10):
            controller._compare()
    assert save.call_count == 2  # sums 1 -> 21 cross 10 and 20
