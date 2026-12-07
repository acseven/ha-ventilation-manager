"""The occupancy subentry bound to entities: helpers, calendars, presence, CO2 and the arrival
flag reach the engine. Entity ids are made up."""

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.ventilation_manager import runtime
from custom_components.ventilation_manager.const import DOMAIN
from custom_components.ventilation_manager.engine.model import Speed
from custom_components.ventilation_manager.engine.presence import TrackerKind

CLIMATE = "climate.vent_unit_1"
DRY = ["sensor.room_a_rh", "sensor.room_b_rh", "sensor.room_c_rh"]
WC = "sensor.wc_rh"
NOON = "2026-01-15 20:00:00+00:00"  # 12:00 in the test zone (US/Pacific): no night window
AWAY, PARTY = "input_boolean.away_switch", "input_boolean.party_switch"
ARRIVAL = "input_datetime.arrival_time"
TRAVEL, FAMILY = "calendar.travel_cal", "calendar.family_cal"
OWNTRACKS, COMPANION = "device_tracker.own_a", "device_tracker.comp_b"
CO2 = "sensor.hall_co2"
TODAY, TOMORROW = "2026-01-15", "2026-01-16"  # the local dates of the frozen noon


def _entry(hass: HomeAssistant, **occupancy: Any) -> MockConfigEntry:
    """An entry with a wet room, a house and an occupancy subentry holding `occupancy`."""
    wet = {"room": "WC", "humidity_sensor": WC, "on_above": 10.0, "off_below": 6.0}
    subs = [
        {"subentry_type": "wet_room", "data": wet, "title": "WC", "unique_id": None},
        {
            "subentry_type": "house",
            "data": {"room_sensors": DRY},
            "title": "house",
            "unique_id": None,
        },
        {"subentry_type": "occupancy", "data": occupancy, "title": "occupancy", "unique_id": None},
    ]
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
    """A dry house (no peak, no house boost): the occupancy alone sets the speed."""
    hass.states.async_set(CLIMATE, "fan_only", {"fan_mode": "speed 2, medium"})
    for s in (WC, *DRY):
        hass.states.async_set(s, "50")


def _tracker(hass: HomeAssistant, entity_id: str, state: str = "not_home") -> None:
    """A tracker reporting now: OwnTracks carries its fix time (an aware datetime, as HA
    keeps it), the others a new report."""
    attrs = {"update_timestamp": dt_util.utcnow()} if entity_id == OWNTRACKS else {}
    hass.states.async_set(entity_id, state, attrs)


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


async def _tick(hass: HomeAssistant, freezer: FrozenDateTimeFactory, minutes: int) -> None:
    """Advance `minutes` one by one; the sensors keep reporting."""
    for _ in range(minutes):
        freezer.tick(timedelta(minutes=1))
        _states(hass)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()


def _all_day(start: str, end: str, summary: str = "") -> dict:
    return {"start": start, "end": end, "summary": summary}


async def _calendar(hass: HomeAssistant, events: dict[str, list[dict]]) -> list:
    """The calendar service answers with `events` (calendar entity -> its events)."""
    response = {entity: {"events": items} for entity, items in events.items()}
    return async_mock_service(
        hass, "calendar", "get_events", response=response, supports_response=SupportsResponse.ONLY
    )


def _result(entry: MockConfigEntry) -> tuple[Speed | None, str]:
    """(target speed, occupancy source) of the latest decision."""
    controller = entry.runtime_data.controller
    return controller.decision.target, controller.log[-1]["occupancy_source"]


@pytest.mark.freeze_time(NOON)
async def test_away_helper_on_gives_away_low(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    hass.states.async_set(AWAY, "on")
    entry = _entry(hass, away_helper=AWAY)
    _states(hass)
    await _setup(hass, entry)
    await _tick(hass, freezer, 6)
    assert _result(entry) == (Speed.LOW, "helper")
    assert entry.runtime_data.controller.decision.reason.startswith("away (helper)")
    hass.states.async_set(AWAY, "off")  # a switch, not a sensor: off is not away
    await hass.async_block_till_done()
    assert _result(entry) == (Speed.MEDIUM, "")


@pytest.mark.freeze_time(NOON)
async def test_party_helper_beats_away_helper(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    hass.states.async_set(AWAY, "on")
    hass.states.async_set(PARTY, "on")
    entry = _entry(hass, away_helper=AWAY, party_helper=PARTY)
    _states(hass)
    await _setup(hass, entry)
    await _tick(hass, freezer, 6)
    assert _result(entry) == (Speed.MEDIUM, "helper")
    assert entry.runtime_data.controller.decision.reason.startswith("party (helper)")


@pytest.mark.freeze_time(NOON)
async def test_calendar_travel_event_gives_away(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    calls = await _calendar(hass, {TRAVEL: [_all_day(TODAY, TOMORROW, "Trip")]})
    entry = _entry(hass, travel_calendar=TRAVEL)
    _states(hass)
    await _setup(hass, entry)
    await _tick(hass, freezer, 6)
    assert _result(entry) == (Speed.LOW, "calendar")
    assert entry.runtime_data.controller.decision.reason.startswith("away (calendar)")
    assert [(c.data["entity_id"], c.data["duration"]) for c in calls] == [([TRAVEL], {"days": 1})]
    # An event that ended yesterday (the end is exclusive): normal. The tick reads the
    # calendar again once the cache is 15 minutes old.
    await _calendar(hass, {TRAVEL: [_all_day("2026-01-13", TODAY, "Trip")]})
    await _tick(hass, freezer, 12)
    assert _result(entry) == (Speed.MEDIUM, "")


@pytest.mark.freeze_time(NOON)
async def test_travel_calendar_gives_the_last_away_day(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    # An all-day trip ends the day before its exclusive end: the last away day is today.
    await _calendar(hass, {TRAVEL: [_all_day(TODAY, TOMORROW, "Trip")]})
    entry = _entry(hass, travel_calendar=TRAVEL)
    _states(hass)
    await _setup(hass, entry)
    controller = entry.runtime_data.controller
    assert controller._inputs(dt_util.utcnow()).last_away_day == date(2026, 1, 15)
    # No active travel event: none.
    await _calendar(hass, {TRAVEL: []})
    await _tick(hass, freezer, 16)
    assert controller._inputs(dt_util.utcnow()).last_away_day is None


@pytest.mark.freeze_time(NOON)
async def test_calendar_party_keyword_beats_travel(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    await _calendar(
        hass,
        {
            TRAVEL: [_all_day(TODAY, TOMORROW, "Trip")],
            FAMILY: [_all_day(TODAY, TOMORROW, "Party at home")],
        },
    )
    entry = _entry(hass, travel_calendar=TRAVEL, family_calendar=FAMILY, party_keywords="party")
    _states(hass)
    await _setup(hass, entry)
    await _tick(hass, freezer, 6)
    assert _result(entry) == (Speed.MEDIUM, "calendar")
    assert entry.runtime_data.controller.decision.reason.startswith("party (calendar)")


@pytest.mark.freeze_time(NOON)
async def test_calendar_error_keeps_the_cache_then_drops_it(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    await _calendar(hass, {TRAVEL: [_all_day(TODAY, TOMORROW, "Trip")]})
    entry = _entry(hass, travel_calendar=TRAVEL)
    _states(hass)
    await _setup(hass, entry)
    assert _result(entry) == (Speed.LOW, "calendar")
    # The service fails from now on: the old cache is kept, as no events after 3 hours.
    calls = async_mock_service(
        hass,
        "calendar",
        "get_events",
        raise_exception=HomeAssistantError("calendar down"),
        supports_response=SupportsResponse.ONLY,
    )
    await _tick(hass, freezer, 179)  # 2 h 59 min
    assert _result(entry) == (Speed.LOW, "calendar")
    await _tick(hass, freezer, 2)  # 3 h 01 min
    assert _result(entry) == (Speed.MEDIUM, "")
    assert calls  # the tick kept trying (every 15 minutes from the cache time)


@pytest.mark.freeze_time(NOON)
async def test_a_slow_calendar_read_does_not_block_the_start(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A calendar that does not answer in time is skipped: the entry loads and decides."""
    async_mock_service(
        hass,
        "calendar",
        "get_events",
        raise_exception=TimeoutError("calendar slow"),
        supports_response=SupportsResponse.ONLY,
    )
    entry = _entry(hass, travel_calendar=TRAVEL)
    _states(hass)
    await _setup(hass, entry)
    await _tick(hass, freezer, 6)
    assert _result(entry) == (Speed.MEDIUM, "")


@pytest.mark.freeze_time(NOON)
async def test_a_failed_calendar_read_is_retried_after_15_minutes(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    calls = async_mock_service(
        hass,
        "calendar",
        "get_events",
        raise_exception=HomeAssistantError("calendar down"),
        supports_response=SupportsResponse.ONLY,
    )
    entry = _entry(hass, travel_calendar=TRAVEL)
    _states(hass)
    await _setup(hass, entry)
    assert len(calls) == 1  # the start call
    await _tick(hass, freezer, 14)
    assert len(calls) == 1
    await _tick(hass, freezer, 2)  # +16 min: one retry, not one per tick
    assert len(calls) == 2


@pytest.mark.freeze_time(NOON)
async def test_presence_waits_six_hours(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass, trackers_owntracks=[OWNTRACKS])
    _states(hass)
    await _setup(hass, entry)
    _tracker(hass, OWNTRACKS)
    await hass.async_block_till_done()
    assert _result(entry) == (Speed.MEDIUM, "")  # normal at once
    for _ in range(5):  # 5 h, the fix time stays fresh
        await _tick(hass, freezer, 60)
        _tracker(hass, OWNTRACKS)
    await _tick(hass, freezer, 59)
    assert _result(entry) == (Speed.MEDIUM, "")  # 5 h 59 min
    await _tick(hass, freezer, 2)
    assert _result(entry) == (Speed.LOW, "presence")  # 6 h 01 min
    assert entry.runtime_data.controller.decision.reason.startswith("away (presence)")


@pytest.mark.freeze_time(NOON)
async def test_stale_tracker_blocks_presence(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass, trackers_owntracks=[OWNTRACKS], trackers_companion=[COMPANION])
    _states(hass)
    await _setup(hass, entry)
    hass.states.async_set(COMPANION, "not_home")
    await hass.async_block_till_done()
    await _tick(hass, freezer, 6 * 60 + 1)  # one report: older than the 4 h limit
    assert _result(entry) == (Speed.MEDIUM, "")
    # One tracker home and one not home, both fresh: not away.
    hass.states.async_set(OWNTRACKS, "home")
    await hass.async_block_till_done()
    for _ in range(6):
        await _tick(hass, freezer, 60)
        hass.states.async_set(COMPANION, "not_home")
        _tracker(hass, OWNTRACKS, "home")
    await _tick(hass, freezer, 1)
    assert _result(entry) == (Speed.MEDIUM, "")


@pytest.mark.freeze_time(NOON)
async def test_presence_does_not_end_a_helper_away(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    hass.states.async_set(AWAY, "on")
    entry = _entry(hass, away_helper=AWAY, trackers_owntracks=[OWNTRACKS])
    _states(hass)
    await _setup(hass, entry)
    _tracker(hass, OWNTRACKS, "home")
    await _tick(hass, freezer, 6)
    assert _result(entry) == (Speed.LOW, "helper")


@pytest.mark.freeze_time(NOON)
async def test_out_since_survives_a_restart(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass, trackers_owntracks=[OWNTRACKS])
    _states(hass)
    await _setup(hass, entry)
    _tracker(hass, OWNTRACKS)
    await hass.async_block_till_done()
    controller = entry.runtime_data.controller
    assert controller._out_since == dt_util.utcnow()
    for _ in range(3):  # 3 h out
        await _tick(hass, freezer, 60)
        _tracker(hass, OWNTRACKS)
    assert _result(entry) == (Speed.MEDIUM, "")
    assert await hass.config_entries.async_unload(entry.entry_id)
    await _setup(hass, entry)
    controller = entry.runtime_data.controller
    assert controller._out_since == dt_util.utcnow() - timedelta(hours=3)  # not restarted
    await _tick(hass, freezer, 120)
    _tracker(hass, OWNTRACKS)
    await _tick(hass, freezer, 59)
    assert _result(entry) == (Speed.MEDIUM, "")  # 5 h 59 min after the first "out"
    await _tick(hass, freezer, 2)  # 6 h 01 min: not 6 h after the restart
    assert _result(entry) == (Speed.LOW, "presence")


async def _restart(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """A Home Assistant restart: the entry stops, every tracker is written again (same state
    and attributes, but a new last_reported), the entry starts."""
    assert await hass.config_entries.async_unload(entry.entry_id)
    for entity in (OWNTRACKS, COMPANION):
        if (s := hass.states.get(entity)) is not None:
            hass.states.async_remove(entity)
            hass.states.async_set(entity, s.state, s.attributes)
    await _setup(hass, entry)


def _signal(entry: MockConfigEntry, hass: HomeAssistant) -> datetime | None:
    controller = entry.runtime_data.controller
    return controller._signal(TrackerKind.COMPANION, hass.states.get(COMPANION))


@pytest.mark.freeze_time(NOON)
async def test_restart_does_not_refresh_a_stuck_companion_tracker(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass, trackers_owntracks=[OWNTRACKS], trackers_companion=[COMPANION])
    _states(hass)
    hass.states.async_set(COMPANION, "not_home")
    await _setup(hass, entry)
    await _tick(hass, freezer, 1)
    hass.states.async_set(COMPANION, "not_home")  # its last report
    await hass.async_block_till_done()
    reported = dt_util.utcnow()
    await _tick(hass, freezer, 5 * 60)  # then silent for 5 h
    await _restart(hass, entry)
    _tracker(hass, OWNTRACKS)
    await hass.async_block_till_done()
    assert hass.states.get(COMPANION).last_reported == dt_util.utcnow()  # the restart write
    assert _signal(entry, hass) == reported  # not the restart: stale
    assert entry.runtime_data.controller._out_since is None  # the away clock does not start


@pytest.mark.freeze_time(NOON)
async def test_live_companion_tracker_stays_fresh_across_a_restart(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass, trackers_owntracks=[OWNTRACKS], trackers_companion=[COMPANION])
    _states(hass)
    hass.states.async_set(COMPANION, "not_home")
    await _setup(hass, entry)
    await _tick(hass, freezer, 1)
    hass.states.async_set(COMPANION, "not_home")
    await hass.async_block_till_done()
    reported = dt_util.utcnow()
    await _tick(hass, freezer, 10)
    await _restart(hass, entry)
    _tracker(hass, OWNTRACKS)
    await hass.async_block_till_done()
    assert _signal(entry, hass) == reported  # the saved report: still fresh
    assert entry.runtime_data.controller._out_since == dt_util.utcnow()  # the clock starts
    await _tick(hass, freezer, 1)
    hass.states.async_set(COMPANION, "not_home")  # a new report after the restart
    await hass.async_block_till_done()
    assert _signal(entry, hass) == dt_util.utcnow()


@pytest.mark.freeze_time(NOON)
async def test_companion_tracker_without_a_saved_report_is_unknown(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(hass, trackers_owntracks=[OWNTRACKS], trackers_companion=[COMPANION])
    _states(hass)
    hass.states.async_set(COMPANION, "not_home")  # there before the first start
    await _setup(hass, entry)
    _tracker(hass, OWNTRACKS)
    await hass.async_block_till_done()
    assert _signal(entry, hass) is None  # no report seen yet: unknown
    assert entry.runtime_data.controller._out_since is None
    await _tick(hass, freezer, 1)
    hass.states.async_set(COMPANION, "not_home")
    await hass.async_block_till_done()
    assert _signal(entry, hass) == dt_util.utcnow()
    await _tick(hass, freezer, 1)  # a same-state report is seen on the next tick
    assert entry.runtime_data.controller._out_since is not None


@pytest.mark.freeze_time(NOON)
async def test_unavailable_restore_then_old_state_stays_stale(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """After a restart HA can restore the tracker as `unavailable` before its integration adds
    it with its old state: neither write is a report."""
    entry = _entry(hass, trackers_owntracks=[OWNTRACKS], trackers_companion=[COMPANION])
    _states(hass)
    hass.states.async_set(COMPANION, "not_home")
    await _setup(hass, entry)
    await _tick(hass, freezer, 1)
    hass.states.async_set(COMPANION, "not_home")  # its last report
    await hass.async_block_till_done()
    reported = dt_util.utcnow()
    await _tick(hass, freezer, 5 * 60)
    assert await hass.config_entries.async_unload(entry.entry_id)
    hass.states.async_remove(COMPANION)
    hass.states.async_set(COMPANION, "unavailable")  # restored before the integration adds it
    await _setup(hass, entry)
    await _tick(hass, freezer, 1)
    hass.states.async_set(COMPANION, "not_home")  # the integration adds it: its old state
    _tracker(hass, OWNTRACKS)
    await hass.async_block_till_done()
    await _tick(hass, freezer, 1)
    assert _signal(entry, hass) == reported  # still the report before the restart: stale
    assert entry.runtime_data.controller._out_since is None


@pytest.mark.freeze_time(NOON)
async def test_saved_reports_of_unbound_naive_or_future_times_are_dropped(
    hass: HomeAssistant, hass_storage: dict
) -> None:
    entry = _entry(hass, trackers_owntracks=[OWNTRACKS], trackers_companion=[COMPANION])
    key = f"{DOMAIN}.{entry.entry_id}"
    good = (dt_util.utcnow() - timedelta(minutes=5)).isoformat()
    cases = {
        "device_tracker.removed_c": good,  # renamed or removed: no longer bound
        COMPANION: "2026-01-15T19:55:00",  # naive
    }
    hass_storage[key] = {"version": 1, "minor_version": 1, "key": key, "data": {}}
    hass_storage[key]["data"] = {"saved_at": dt_util.utcnow().isoformat(), "tracker_seen": cases}
    _states(hass)
    await _setup(hass, entry)
    assert entry.runtime_data.controller._tracker_seen == {}
    assert await hass.config_entries.async_unload(entry.entry_id)
    future = (dt_util.utcnow() + timedelta(hours=1)).isoformat()
    hass_storage[key]["data"] = {
        "saved_at": dt_util.utcnow().isoformat(),
        "tracker_seen": {COMPANION: future},
    }
    await _setup(hass, entry)
    assert entry.runtime_data.controller._tracker_seen == {}
    assert await hass.config_entries.async_unload(entry.entry_id)
    hass_storage[key]["data"] = {
        "saved_at": dt_util.utcnow().isoformat(),
        "tracker_seen": {COMPANION: good},
    }
    await _setup(hass, entry)
    saved = entry.runtime_data.controller._tracker_seen
    assert saved == {COMPANION: datetime.fromisoformat(good)}  # a good one is kept


@pytest.mark.freeze_time(NOON)
async def test_co2_input_reaches_the_engine(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    hass.states.async_set(PARTY, "on")
    entry = _entry(hass, party_helper=PARTY, co2_sensor=CO2)
    _states(hass)
    await _setup(hass, entry)
    hass.states.async_set(CO2, "1000")
    await hass.async_block_till_done()
    controller = entry.runtime_data.controller
    assert controller.decision.target is Speed.HIGH  # the party guard, by day
    assert controller.decision.reason.startswith("party (helper): co2 1000 ppm > 970, high")
    assert controller.log[-1]["co2"] == 1000.0
    await _tick(hass, freezer, 46)  # no new reading: older than its 45 min max age
    assert (controller.decision.speed, controller.decision.target) == (None, None)
    assert controller.decision.reason == "party (helper): co2 unavailable; hold"


@pytest.mark.freeze_time(NOON)
async def test_arrival_helper_uses_the_ha_zone(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    hass.states.async_set(AWAY, "on")
    hass.states.async_set(ARRIVAL, "unknown")
    entry = _entry(hass, away_helper=AWAY, arrival_entity=ARRIVAL)
    _states(hass)
    await _setup(hass, entry)
    await _tick(hass, freezer, 11)
    controller = entry.runtime_data.controller
    assert (_result(entry), controller.state.arrival_latched_at) == ((Speed.LOW, "helper"), None)
    # The flag is local time without a zone: 12:05 in the test zone is 20:05 UTC.
    flag = dt_util.utcnow() - timedelta(minutes=6)
    hass.states.async_set(
        ARRIVAL, flag.astimezone(dt_util.get_default_time_zone()).strftime("%Y-%m-%d %H:%M:%S")
    )
    await hass.async_block_till_done()
    assert controller.decision.target is Speed.MEDIUM  # the arrival purge
    assert controller.decision.reason.startswith("arrival: purge 114 min left (flag 12:05)")
    assert controller.state.arrival_latched_at == datetime(2026, 1, 15, 20, 5, tzinfo=UTC)


@pytest.mark.freeze_time(NOON)
async def test_unloading_during_the_calendar_read_decides_nothing(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, hass_storage: dict
) -> None:
    """A read that ends after the unload makes no late decision, store write or command."""
    await _calendar(hass, {TRAVEL: []})
    entry = _entry(hass, travel_calendar=TRAVEL)
    _states(hass)
    await _setup(hass, entry)
    controller = entry.runtime_data.controller
    logged = len(controller.log)

    async def read(call) -> dict:
        await hass.config_entries.async_unload(entry.entry_id)
        return {TRAVEL: {"events": [_all_day(TODAY, TOMORROW, "Trip")]}}

    hass.services.async_register(
        "calendar", "get_events", read, supports_response=SupportsResponse.ONLY
    )
    hass.states.async_set(TRAVEL, TODAY)  # the calendar changed: it is read again
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert len(controller.log) == logged  # no late "away" decision
    await hass.config_entries.async_remove(entry.entry_id)
    freezer.tick(timedelta(seconds=runtime.SAVE_DELAY + 1))  # a late save would land here
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert f"{DOMAIN}.{entry.entry_id}" not in hass_storage
