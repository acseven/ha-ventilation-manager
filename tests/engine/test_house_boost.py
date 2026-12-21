"""House-humidity boost: absolute-humidity hysteresis, quiet hours, outdoor source priority."""

from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from custom_components.ventilation_manager.engine.model import (
    BoostKind,
    Config,
    Inputs,
    Occupancy,
    Priority,
    Reading,
    Speed,
    State,
    Window,
)
from tests.engine.helpers import DRY_ROOMS, at, inputs, run

RUNNING = State(
    boost_kind=BoostKind.HOUSE,
    boost_started=at(12, 0),
    house_high=True,
    house_high_since=at(11, 0),
    outdoor_source="unit",
    last_command=Speed.HIGH,
)


def away(now: datetime, arrival: datetime | None = None, **kw) -> Inputs:
    """`inputs()` with occupancy AWAY and the arrival flag, as in test_arrival.py."""
    return replace(inputs(now, **kw), occupancy=Occupancy.AWAY, arrival_at=arrival)


def test_start_above_2_after_30_min_not_before() -> None:
    d, s = run([inputs(at(12, 0), house_ah=12.5, outside=10.2)])  # Δ 2.3
    assert s.boost_kind is None
    assert d.reason.startswith("base; waiting: Δ 2.3 g/m³ > 2.0 since 12:00")

    d, s = run([inputs(at(12, 29), house_ah=12.5, outside=10.2)], s)
    assert s.boost_kind is None

    d, s = run([inputs(at(12, 30), house_ah=12.5, outside=10.2)], s)
    assert s.boost_kind is BoostKind.HOUSE
    assert (d.speed, d.priority) == (Speed.HIGH, Priority.HOUSE)
    assert d.reason.startswith("start: Δ 2.3 g/m³ > 2.0 for 30 min")


def test_dip_below_start_restarts_confirmation() -> None:
    _, s = run([inputs(at(12, 0), house_ah=12.5, outside=10.2)])
    _, s = run([inputs(at(12, 20), house_ah=11.9, outside=10.2)], s)  # Δ 1.7
    _, s = run([inputs(at(12, 40), house_ah=12.5, outside=10.2)], s)
    assert s.house_above_since == at(12, 40)
    assert s.boost_kind is None


def test_no_start_at_1_8() -> None:
    steps = [inputs(at(12, m), house_ah=12.6, outside=10.8) for m in range(0, 60, 10)]
    d, s = run(steps)
    assert s.boost_kind is None
    assert (d.speed, d.target) == (None, Speed.MEDIUM)
    assert "no start: Δ 1.8 g/m³ ≤ 2.0" in d.reason


def test_hold_at_1_8() -> None:
    d, s = run([inputs(at(13, 0), unit=Speed.HIGH, house_ah=12.6, outside=10.8)], RUNNING)
    assert s.boost_kind is BoostKind.HOUSE
    assert d.target is Speed.HIGH
    assert d.reason == ("hold: Δ 1.8 g/m³ > 0.7 (outside 10.8 < inside 12.6), outdoor source: unit")


def test_stop_at_0_7_exactly() -> None:
    d, s = run([inputs(at(13, 0), unit=Speed.HIGH, house_ah=11.5, outside=10.8)], RUNNING)
    assert s.boost_kind is None
    assert d.speed is Speed.MEDIUM
    assert "stop: Δ 0.7 g/m³ ≤ 0.7" in d.reason


def test_stop_below_0_7() -> None:
    _, s = run([inputs(at(13, 0), unit=Speed.HIGH, house_ah=11.0, outside=10.8)], RUNNING)
    assert s.boost_kind is None


def test_quiet_hours_block_start() -> None:
    steps = [inputs(at(22, m), house_ah=13.0, outside=10.0) for m in (0, 30, 59)]
    d, s = run(steps)
    assert s.boost_kind is None
    assert "quiet hours: house boost blocked" in d.reason


def test_quiet_hours_stop_running_house_boost_at_22() -> None:
    d, s = run([inputs(at(22, 0), unit=Speed.HIGH, house_ah=13.0, outside=10.0)], RUNNING)
    assert s.boost_kind is None
    assert d.speed is Speed.MEDIUM
    assert d.reason.startswith("base; quiet hours: house boost stopped")


def test_house_boost_starts_after_quiet_hours_end() -> None:
    steps = [inputs(at(h, m), house_ah=13.0, outside=10.0) for h, m in ((6, 0), (6, 45), (7, 0))]
    _, s = run(steps)
    assert s.boost_kind is BoostKind.HOUSE


def test_away_house_boost_starts_in_quiet_hours() -> None:
    steps = [away(at(22, m), house_ah=13.0, outside=10.0) for m in (0, 30, 59)]
    d, s = run(steps)
    assert s.boost_kind is BoostKind.HOUSE
    assert (d.speed, d.target) == (Speed.HIGH, Speed.HIGH)


def test_away_running_house_boost_not_stopped_at_22() -> None:
    d, s = run([away(at(22, 0), unit=Speed.HIGH, house_ah=13.0, outside=10.0)], RUNNING)
    assert s.boost_kind is BoostKind.HOUSE
    assert d.target is Speed.HIGH
    assert d.reason.startswith("hold:")


def test_arrival_restores_quiet_hours() -> None:
    hot = {"house_ah": 13.0, "outside": 10.0}
    flag = at(12, 10)
    arrived = [away(at(12, 0), **hot), away(at(12, 10), arrival=flag, **hot)]  # latches the flag
    d, s = run([*arrived, *(away(at(22, m), arrival=flag, **hot) for m in (0, 30, 59))])
    assert s.boost_kind is None
    assert "quiet hours: house boost blocked" in d.reason
    d, s = run([*arrived, away(at(22, 0), arrival=flag, unit=Speed.HIGH, **hot)], RUNNING)
    assert s.boost_kind is None
    assert "quiet hours: house boost stopped" in d.reason


def test_arrival_in_quiet_hours_stops_house_boost_same_tick() -> None:
    state = replace(RUNNING, away_active=True, away_since=at(20, 0))
    hot = {"house_ah": 13.0, "outside": 10.0, "unit": Speed.HIGH}
    d, s = run([away(at(22, 30), arrival=at(22, 25), **hot)], state)
    assert s.arrival_latched_at == at(22, 25)
    assert s.boost_kind is None
    assert "quiet hours: house boost stopped" in d.reason


def test_peak_fires_during_quiet_hours() -> None:
    d, s = run([inputs(at(3, 0), unit=Speed.LOW, wc_up=20.0)])
    assert s.boost_kind is BoostKind.PEAK
    assert (d.speed, d.priority) == (Speed.MEDIUM, Priority.PEAK)  # night peak speed


def test_custom_thresholds_and_window() -> None:
    cfg = Config(
        house_start_delta=1.5,
        house_hold_delta=1.0,
        house_confirm=timedelta(minutes=10),
        quiet_hours=Window(time(23, 0), time(6, 0)),
    )
    steps = [inputs(at(22, m), house_ah=12.6, outside=10.8) for m in (20, 30)]  # Δ 1.8
    _, s = run(steps, cfg=cfg)
    assert s.boost_kind is BoostKind.HOUSE
    _, s = run([inputs(at(22, 40), unit=Speed.HIGH, house_ah=12.0, outside=10.8)], s, cfg)
    assert s.boost_kind is BoostKind.HOUSE  # Δ 1.2 > 1.0
    _, s = run([inputs(at(22, 50), unit=Speed.HIGH, house_ah=11.8, outside=10.8)], s, cfg)
    assert s.boost_kind is None  # Δ 1.0 ≤ 1.0


def test_stale_house_input_holds_running_boost_and_sends_nothing() -> None:
    # The unit reports another speed: a stale hold must not re-command high.
    d, s = run([inputs(at(13, 0), unit=Speed.MEDIUM, indoor_temp=None)], RUNNING)
    assert s.boost_kind is BoostKind.HOUSE
    assert (d.speed, d.target) == (None, None)
    assert d.reason.startswith("hold: house or outdoor input unavailable")


def test_gap_restarts_start_confirmation() -> None:
    d, s = run(
        [
            inputs(at(12, 0), house_ah=12.5, outside=10.2),
            inputs(at(12, 15), house_ah=12.5, outside=None),  # outdoor unavailable
            inputs(at(12, 30), house_ah=12.5, outside=10.2),
        ]
    )
    assert s.boost_kind is None
    assert "waiting: Δ 2.3 g/m³ > 2.0 since 12:30" in d.reason
    _, s = run([inputs(at(13, 0), house_ah=12.5, outside=10.2)], s)
    assert s.boost_kind is BoostKind.HOUSE


def test_start_needs_house_high_for_30_min() -> None:
    d, s = run(
        [
            inputs(at(12, 0), house_ah=11.5, outside=9.0),  # Δ 2.5, house mean in the band
            inputs(at(12, 20), house_ah=12.5, outside=10.2),  # house high from 12:20
            inputs(at(12, 30), house_ah=12.5, outside=10.2),
        ]
    )
    assert s.boost_kind is None
    assert "waiting: house humidity high since 12:20" in d.reason
    _, s = run([inputs(at(12, 50), house_ah=12.5, outside=10.2)], s)
    assert s.boost_kind is BoostKind.HOUSE


def test_house_boost_ends_15_min_after_house_high_off() -> None:
    # House mean ~65 % (< 67): house high off, Δ 1.6 still above hold.
    d, s = run([inputs(at(13, 0), unit=Speed.HIGH, house_ah=10.6, outside=9.0)], RUNNING)
    assert s.boost_kind is BoostKind.HOUSE
    assert "house humidity not high since 13:00, ends after 15 min" in d.reason
    _, s = run([inputs(at(13, 14), unit=Speed.HIGH, house_ah=10.6, outside=9.0)], s)
    assert s.boost_kind is BoostKind.HOUSE
    d, s = run([inputs(at(13, 15), unit=Speed.HIGH, house_ah=10.6, outside=9.0)], s)
    assert s.boost_kind is None
    assert d.speed is Speed.MEDIUM


def test_quiet_hours_use_local_time() -> None:
    london = ZoneInfo("Europe/London")
    confirmed = State(
        house_high=True,
        house_high_since=at(19, 0),
        house_above_since=at(19, 0),
        outdoor_source="unit",
    )
    summer = datetime(2026, 7, 15, 21, 30, tzinfo=UTC)  # 22:30 in London (WEST)
    d, s = run([inputs(summer, house_ah=13.0, outside=10.0)], confirmed, Config(tz=london))
    assert s.boost_kind is None
    assert "quiet hours: house boost blocked" in d.reason
    earlier = summer - timedelta(hours=1)  # 21:30 local
    _, s = run([inputs(earlier, house_ah=13.0, outside=10.0)], confirmed, Config(tz=london))
    assert s.boost_kind is BoostKind.HOUSE


# --- outdoor source priority -------------------------------------------------------


def test_unit_outdoor_sensor_preferred() -> None:
    d, _ = run([inputs(at(12, 0), house_ah=12.6, outside=10.8, weather=8.0)])
    assert "outdoor source: unit" in d.reason
    assert "Δ 1.8" in d.reason


def test_weather_fallback_when_unit_sensor_unavailable() -> None:
    d, s = run([inputs(at(12, 0), house_ah=12.6, outside=None, weather=10.8)])
    assert "outdoor source: weather" in d.reason
    assert s.outdoor_source == "weather"


def test_source_switch_does_not_stop_running_boost() -> None:
    # Unit sensor goes unknown (ramses reload); weather says Δ 0.5.
    d, s = run(
        [inputs(at(13, 0), unit=Speed.HIGH, house_ah=12.6, outside=None, weather=12.1)], RUNNING
    )
    assert s.boost_kind is BoostKind.HOUSE
    assert "after outdoor source switch at 13:00" in d.reason
    # Back to the unit sensor: still no stop from the switch alone.
    _, s = run([inputs(at(13, 10), unit=Speed.HIGH, house_ah=12.6, outside=12.1)], s)
    assert s.boost_kind is BoostKind.HOUSE
    # Low Δ confirmed on one source for the full 30 min: stop.
    _, s = run([inputs(at(13, 40), unit=Speed.HIGH, house_ah=12.6, outside=12.1)], s)
    assert s.boost_kind is None


def test_source_switch_does_not_start_boost() -> None:
    _, s = run([inputs(at(12, 0), house_ah=13.0, outside=10.0)])  # Δ 3.0 on unit
    _, s = run([inputs(at(12, 20), house_ah=13.0, outside=None, weather=10.0)], s)
    _, s = run([inputs(at(12, 30), house_ah=13.0, outside=None, weather=10.0)], s)
    assert s.boost_kind is None  # confirmation restarted at the switch
    _, s = run([inputs(at(12, 50), house_ah=13.0, outside=None, weather=10.0)], s)
    assert s.boost_kind is BoostKind.HOUSE


def test_quiet_hours_on_the_dst_night() -> None:
    london = ZoneInfo("Europe/London")
    cfg = Config(tz=london)
    confirmed = State(
        house_high=True,
        house_high_since=datetime(2026, 10, 24, 12, 0, tzinfo=UTC),
        house_above_since=datetime(2026, 10, 24, 12, 0, tzinfo=UTC),
        outdoor_source="unit",
    )
    for local, starts in (
        (datetime(2026, 10, 24, 22, 0, tzinfo=london), False),  # summer time
        (datetime(2026, 10, 25, 6, 59, tzinfo=london), False),  # winter time
        (datetime(2026, 10, 25, 7, 0, tzinfo=london), True),
    ):
        _, s = run([inputs(local, house_ah=13.0, outside=10.0)], confirmed, cfg)
        assert (s.boost_kind is BoostKind.HOUSE) is starts, local


def test_restart_room_set_change_blocks_starts_for_5_min() -> None:
    # Restart: 4 of 5 rooms report, the mean reads 72.1 %, then the 5th returns.
    _, s = run([inputs(at(11, 0))])
    rooms = {n: Reading(72.1, at(12, 0)) for n in DRY_ROOMS + ("kitchen",)}
    rooms["wc"] = Reading(90.0, at(12, 0))  # wc far over the mean
    four = replace(inputs(at(12, 0)), rooms=dict(rooms, living=Reading(None, at(12, 0))))
    d, s = run([four], s)
    assert s.boost_kind is None and s.mean_rooms_changed_at == at(12, 0)
    assert "start held (room set changed at 12:00, settling 5 min)" in d.reason
    five = replace(
        inputs(at(12, 3)), rooms={n: replace(r, seen=at(12, 3)) for n, r in rooms.items()}
    )
    _, s = run([five], s)
    assert s.boost_kind is None and s.mean_rooms_changed_at == at(12, 3)
    _, s = run([replace(five, now=at(12, 7))], s)
    assert s.boost_kind is None
    _, s = run([replace(five, now=at(12, 8))], s)
    assert s.boost_kind is BoostKind.PEAK


def test_running_boost_continues_through_room_set_change() -> None:
    _, s = run([inputs(at(12, 0), wc_up=20.0)])
    d, s = run([inputs(at(12, 10), unit=Speed.HIGH, wc_up=20.0, kitchen_up=None)], s)
    assert (s.boost_kind, d.target) == (BoostKind.PEAK, Speed.HIGH)


def test_house_skip_reason_names_causes() -> None:
    inp = inputs(at(23, 0), outside=None, indoor_temp=None)
    d, _ = run([replace(inp, rooms=dict(inp.rooms, wc=Reading(None, at(23, 0))))])
    assert (
        "house: input unavailable (no outdoor RH, no outdoor T, no indoor T, quiet hours)"
        in d.reason
    )
    d, _ = run([replace(inputs(at(12, 0)), rooms={})])
    assert "house: input unavailable (no house mean)" in d.reason


def test_weather_source_stale_after_60_min() -> None:
    inp = inputs(at(12, 0), house_ah=12.6, outside=None, weather=10.8)
    w = inp.outdoor_weather
    for seen, used in ((at(11, 0), True), (at(10, 59), False)):
        old = replace(w, rh=replace(w.rh, seen=seen), temp=replace(w.temp, seen=seen))
        d, _ = run([replace(inp, outdoor_weather=old)])
        assert ("outdoor source: weather" in d.reason) is used, seen


def test_base_low_keeps_house_boost_high() -> None:
    d, s = run([inputs(at(12, 0), house_ah=12.5, outside=10.2)], cfg=Config(base_speed=Speed.LOW))
    d, s = run([inputs(at(12, 30), house_ah=12.5, outside=10.2)], s, Config(base_speed=Speed.LOW))
    assert (s.boost_kind, d.speed, d.priority) == (BoostKind.HOUSE, Speed.HIGH, Priority.HOUSE)
