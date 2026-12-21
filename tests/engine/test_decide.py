"""Priorities, peak boost, time contract, stale inputs and the recent-change rule."""

from dataclasses import replace
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.ventilation_manager.engine.decide import decide
from custom_components.ventilation_manager.engine.model import (
    Baseline,
    BoostKind,
    Config,
    Inputs,
    PeakRule,
    Priority,
    Reading,
    ScheduleSlot,
    Speed,
    State,
    Window,
    at_least,
)
from tests.engine.helpers import at, inputs, run

NIGHT = Config(schedule=(ScheduleSlot("night", Window(time(23, 0), time(7, 0)), Speed.LOW),))

# helpers.inputs: a wet room `up` points above the dry rooms has an excess of 0.8 * up
# over the house mean (5 rooms, the room itself included).
WC_ON, WC_BAND, WC_OFF = 15.0, 10.0, 5.0  # excess 12 / 8 / 4 against on > 10, off < 6
K_ON, K_BAND, K_OFF = 12.0, 7.0, 4.0  # excess 9.6 / 5.6 / 3.2 against on > 8, off < 4
# Option: boost(max) first. Off by default.
BOOST_CFG = Config(boost_max_for=timedelta(minutes=45))


def test_reading_freshness() -> None:
    r = Reading(50.0, at(12, 0))
    assert r.fresh(at(12, 20), timedelta(minutes=20)) == 50.0
    assert r.fresh(at(12, 21), timedelta(minutes=20)) is None
    assert Reading().fresh(at(12, 0), timedelta(minutes=20)) is None


def test_window_crosses_midnight() -> None:
    w = Window(time(22, 0), time(7, 0))
    assert w.contains(time(23, 0)) and w.contains(time(6, 59))
    assert not w.contains(time(7, 0)) and not w.contains(time(21, 59))


def test_config_rejects_boost_max_over_total() -> None:
    with pytest.raises(ValueError, match="boost_max_for"):
        Config(boost_max_for=timedelta(hours=3))
    with pytest.raises(ValueError, match="house_hold_delta"):
        Config(house_hold_delta=2.5)
    with pytest.raises(ValueError, match="house_high_off_below"):
        Config(house_high_off_below=75.0)
    with pytest.raises(ValueError, match="peak rule"):
        Config(wet_rooms={"wc": PeakRule(5.0, 6.0)})


# --- one test per priority ---------------------------------------------------------


def test_base() -> None:
    d, _ = run([inputs(at(12, 0), unit=Speed.LOW)])
    assert (d.speed, d.priority) == (Speed.MEDIUM, Priority.BASE)
    assert d.reason.startswith("base; no start: Δ 0.0 g/m³ ≤ 2.0 (outside 9.0 ≥ inside 9.0)")


def test_schedule_over_base() -> None:
    d, _ = run([inputs(at(23, 30))], cfg=NIGHT)
    assert (d.speed, d.priority) == (Speed.LOW, Priority.SCHEDULE)
    assert d.reason.startswith("schedule: night; ")


def test_house_over_schedule() -> None:
    state = State(
        boost_kind=BoostKind.HOUSE, boost_started=at(20, 0), house_high=True, outdoor_source="unit"
    )
    d, _ = run([inputs(at(21, 0), house_ah=12.6, outside=10.8)], state, NIGHT)
    assert (d.speed, d.priority) == (Speed.HIGH, Priority.HOUSE)


def test_peak_over_house() -> None:
    state = State(
        boost_kind=BoostKind.HOUSE, boost_started=at(12, 0), house_high=True, outdoor_source="unit"
    )
    d, s = run(
        [inputs(at(12, 10), unit=Speed.HIGH, kitchen_up=K_ON, house_ah=13.0, outside=10)], state
    )
    assert s.boost_kind is BoostKind.PEAK
    assert (d.target, d.priority, d.reason) == (
        Speed.HIGH,
        Priority.PEAK,
        "peak: kitchen over house mean",
    )


def test_safety_over_peak() -> None:
    d, _ = run([inputs(at(12, 0), wc_up=WC_ON, fault=True)])
    assert (d.speed, d.target, d.priority) == (None, None, Priority.SAFETY)


def test_manual_over_safety() -> None:
    d, _ = run([inputs(at(12, 0), wc_up=WC_ON, fault=True)], State(manual_until=at(13, 0)))
    assert (d.speed, d.priority, d.until) == (None, Priority.MANUAL, at(13, 0))


def test_manual_lock_expires() -> None:
    d, _ = run([inputs(at(13, 0), unit=Speed.LOW)], State(manual_until=at(13, 0)))
    assert (d.speed, d.priority) == (Speed.MEDIUM, Priority.BASE)


# --- peak boost: high, 2 h in total ---------------------------------------------------


def test_peak_high_and_2h_limit() -> None:
    d, s = run([inputs(at(12, 0), wc_up=WC_ON)])
    assert (d.speed, d.until) == (Speed.HIGH, at(14, 0))

    d, s = run([inputs(at(12, 44), unit=Speed.HIGH, wc_up=WC_ON)], s)
    assert (d.target, d.speed) == (Speed.HIGH, None)  # already at high: no command

    d, s = run([inputs(at(14, 0), unit=Speed.HIGH, wc_up=WC_ON)], s)
    assert s.boost_kind is None and s.peak_spent == {"wc"}
    assert d.speed is Speed.MEDIUM
    assert "peak boost ended: 120 min limit" in d.reason

    d, s = run([inputs(at(14, 15), wc_up=WC_ON)], s)
    assert s.boost_kind is None  # still peaking: no restart loop
    assert "boost limit reached" in d.reason

    _, s = run([inputs(at(14, 30), wc_up=0.0)], s)
    assert not s.peak_spent
    d, s = run([inputs(at(15, 0), wc_up=WC_ON)], s)
    assert (s.boost_kind, d.speed) == (BoostKind.PEAK, Speed.HIGH)


def test_boost_max_option_phases() -> None:
    d, s = run([inputs(at(12, 0), wc_up=WC_ON)], cfg=BOOST_CFG)
    assert (d.speed, d.until) == (Speed.BOOST, at(12, 45))
    d, s = run([inputs(at(12, 44), unit=Speed.BOOST, wc_up=WC_ON)], s, BOOST_CFG)
    assert (d.target, d.speed) == (Speed.BOOST, None)
    d, s = run([inputs(at(12, 45), unit=Speed.BOOST, wc_up=WC_ON)], s, BOOST_CFG)
    assert (d.speed, d.until) == (Speed.HIGH, at(14, 0))


def test_engine_never_sends_boost_by_default() -> None:
    d, s = run([inputs(at(12, 0), wc_up=WC_ON)])
    for m in range(0, 120, 5):
        d, s = run([inputs(at(12 + m // 60, m % 60), unit=Speed.HIGH, wc_up=WC_ON)], s)
        assert Speed.BOOST not in (d.speed, d.target)


def test_unsent_boost_report_is_manual() -> None:
    _, s = run([inputs(at(12, 0), wc_up=WC_ON)])  # engine sends high
    d, _ = run([inputs(at(12, 30), unit=Speed.BOOST, wc_up=WC_ON, changed_at=at(12, 28))], s)
    assert (d.priority, d.speed) == (Priority.MANUAL, None)
    assert d.reason.startswith("hold: speed changed outside the engine at 12:28")


def test_kitchen_on_above_8() -> None:
    _, s = run([inputs(at(12, 0), kitchen_up=10.0)])  # excess 8.0: not above 8
    assert s.boost_kind is None
    _, s = run([inputs(at(12, 10), kitchen_up=10.25)], s)  # excess 8.2
    assert s.peak_rooms == {"kitchen"}


# --- peaks at night: medium 22:00-08:00 --------------------------------


def test_night_peak_runs_at_medium_and_sends_nothing_at_medium() -> None:
    d, s = run([inputs(at(23, 0), wc_up=WC_ON)])
    assert (s.boost_kind, d.target, d.speed) == (BoostKind.PEAK, Speed.MEDIUM, None)
    assert d.reason == "peak: wc over house mean; night: medium"
    d, _ = run([inputs(at(23, 0), unit=Speed.LOW, wc_up=WC_ON)])
    assert d.speed is Speed.MEDIUM


def test_night_peak_steps_up_at_8() -> None:
    _, s = run([inputs(at(7, 0), wc_up=WC_ON)])
    d, s = run([inputs(at(7, 59), wc_up=WC_ON)], s)
    assert (d.target, d.speed) == (Speed.MEDIUM, None)
    d, s = run([inputs(at(8, 0), wc_up=WC_ON)], s)
    assert (d.speed, d.until) == (Speed.HIGH, at(9, 0))  # same 2 h cap
    _, s = run([inputs(at(9, 0), unit=Speed.HIGH, wc_up=WC_ON)], s)
    assert s.boost_kind is None


def test_peak_steps_down_at_22() -> None:
    _, s = run([inputs(at(21, 0), wc_up=WC_ON)])
    d, s = run([inputs(at(22, 0), unit=Speed.HIGH, wc_up=WC_ON)], s)
    assert (d.speed, d.priority) == (Speed.MEDIUM, Priority.PEAK)
    assert "night: medium" in d.reason


def test_stale_peak_hold_still_steps_at_8() -> None:
    _, s = run([inputs(at(7, 30), wc_up=WC_ON)])
    d, s = run([inputs(at(7, 50), wc_up=None)], s)
    assert (d.speed, d.target) == (None, Speed.MEDIUM)  # the unit runs it: nothing sent
    d, s = run([inputs(at(8, 0), wc_up=None)], s)
    assert (d.speed, d.priority) == (Speed.HIGH, Priority.PEAK)
    assert "peak boost kept, speed high" in d.reason


def test_night_window_is_configurable() -> None:
    cfg = Config(peak_night=Window(time(0, 0), time(6, 0)))
    d, _ = run([inputs(at(23, 0), wc_up=WC_ON)], cfg=cfg)
    assert d.speed is Speed.HIGH


def test_peak_end_debounce_10_min() -> None:
    _, s = run([inputs(at(12, 0), wc_up=WC_ON)])
    d, s = run([inputs(at(12, 20), unit=Speed.HIGH, wc_up=WC_OFF)], s)
    assert s.boost_kind is BoostKind.PEAK
    assert d.reason == "peak off since 12:20, ends after 10 min"
    _, s = run([inputs(at(12, 25), unit=Speed.HIGH, wc_up=WC_ON)], s)  # back on: reset
    assert s.peak_off_since is None
    _, s = run([inputs(at(12, 30), unit=Speed.HIGH, wc_up=WC_OFF)], s)
    _, s = run([inputs(at(12, 39), unit=Speed.HIGH, wc_up=WC_OFF)], s)
    assert s.boost_kind is BoostKind.PEAK
    d, s = run([inputs(at(12, 40), unit=Speed.HIGH, wc_up=WC_OFF)], s)
    assert s.boost_kind is None
    assert d.speed is Speed.MEDIUM
    assert d.reason.startswith("base; peak cleared; ")


def test_wc_hysteresis_band() -> None:
    d, s = run([inputs(at(12, 0), wc_up=WC_BAND)])
    assert s.boost_kind is None  # excess 8 inside the band: no start
    _, s = run([inputs(at(12, 10), wc_up=WC_ON)], s)
    d, s = run([inputs(at(12, 20), unit=Speed.HIGH, wc_up=WC_BAND)], s)
    assert (s.boost_kind, d.reason) == (
        BoostKind.PEAK,
        "peak: wc over house mean",
    )  # band keeps it on
    _, s = run([inputs(at(12, 30), unit=Speed.HIGH, wc_up=WC_OFF)], s)
    assert s.peak_off_since == at(12, 30)


def test_kitchen_hysteresis_band() -> None:
    _, s = run([inputs(at(12, 0), kitchen_up=K_BAND)])
    assert s.boost_kind is None
    _, s = run([inputs(at(12, 10), kitchen_up=K_ON)], s)
    assert s.peak_rooms == {"kitchen"}
    d, s = run([inputs(at(12, 20), unit=Speed.HIGH, kitchen_up=K_BAND)], s)
    assert d.reason == "peak: kitchen over house mean"
    _, s = run([inputs(at(12, 30), unit=Speed.HIGH, kitchen_up=K_OFF)], s)
    assert s.peak_off_since == at(12, 30)


DRY = Config(baseline=Baseline.DRY_ZONE)


def test_dry_zone_baseline() -> None:
    # wc 11.25 points above the dry rooms: 9.0 over the house mean, 11.25 over the dry zone.
    inp = inputs(at(12, 0), wc_up=11.25)
    _, s = run([inp])
    assert s.boost_kind is None
    dry_rh = inp.rooms["bedroom_1"].value
    d, s = run([replace(inp, dry_zone=Reading(dry_rh, at(12, 0)))], cfg=DRY)
    assert s.boost_kind is BoostKind.PEAK
    assert d.reason == "peak: wc over dry-zone mean"


def test_stale_dry_zone_never_falls_back_to_house_mean() -> None:
    d, s = run([inputs(at(12, 0), wc_up=30.0, dry_zone=None)], cfg=DRY)
    assert s.boost_kind is None  # 24 over the house mean, but no peak decision
    assert "peak: no decision for kitchen, wc, dry-zone mean or room unavailable" in d.reason
    _, s = run([inputs(at(12, 10), wc_up=30.0, dry_zone=50.0)], s, DRY)
    assert s.boost_kind is BoostKind.PEAK
    d, s = run([inputs(at(12, 20), unit=Speed.MEDIUM, wc_up=30.0, dry_zone=None)], s, DRY)
    assert s.boost_kind is BoostKind.PEAK
    assert (d.speed, d.target) == (None, Speed.HIGH)  # hold; high sent at 12:10, settling
    assert d.reason.startswith("hold: wet-room or dry-zone mean input unavailable")


def test_per_room_peak_rule() -> None:
    cfg = Config(wet_rooms={"kitchen": PeakRule(20.0, 10.0)})
    _, s = run([inputs(at(12, 0), kitchen_up=15.0)], cfg=cfg)
    assert s.boost_kind is None


def test_custom_peak_durations() -> None:
    cfg = Config(boost_max_for=timedelta(minutes=10), boost_total_for=timedelta(minutes=30))
    _, s = run([inputs(at(12, 0), wc_up=WC_ON)], cfg=cfg)
    d, s = run([inputs(at(12, 10), unit=Speed.BOOST, wc_up=WC_ON)], s, cfg)
    assert d.speed is Speed.HIGH
    _, s = run([inputs(at(12, 30), unit=Speed.HIGH, wc_up=WC_ON)], s, cfg)
    assert s.boost_kind is None


def test_stale_wet_room_holds_peak_and_keeps_its_speed() -> None:
    _, s = run([inputs(at(12, 0), wc_up=WC_ON)])
    d, s = run([inputs(at(12, 10), unit=Speed.HIGH, wc_up=None)], s)
    assert s.boost_kind is BoostKind.PEAK
    assert (d.speed, d.target) == (None, Speed.HIGH)  # the unit runs it: nothing sent
    assert d.reason == "hold: wet-room or house mean input unavailable, peak boost kept, speed high"


def test_lost_stale_step_is_sent_again() -> None:
    # the stale hold sends the 22:00 step, the command is lost.
    _, s = run([inputs(at(21, 0), wc_up=WC_ON)])
    _, s = run([inputs(at(21, 30), unit=Speed.HIGH, wc_up=WC_ON)], s)
    d, s = run([inputs(at(22, 0), unit=Speed.HIGH, wc_up=None)], s)
    assert d.speed is Speed.MEDIUM
    d, s = run([inputs(at(22, 10), unit=Speed.HIGH, wc_up=None)], s)
    assert d.speed is None  # settling
    d, s = run([inputs(at(22, 30), unit=Speed.HIGH, wc_up=None)], s)
    assert d.speed is Speed.MEDIUM  # not confirmed after command_settle: sent again


def test_cap_holds_across_a_radio_gap() -> None:
    _, s = run([inputs(at(12, 0), wc_up=WC_ON)])
    d, s = run([inputs(at(14, 0), unit=Speed.HIGH, wc_up=None)], s)  # silent at the limit
    assert s.boost_kind is None and s.peak_spent == {"wc"}
    _, s = run([inputs(at(14, 10), wc_up=WC_ON)], s)
    assert s.boost_kind is None  # heard again, still peaking: no restart


def _dry(now: datetime, **kw: float | None) -> Inputs:
    """Inputs on the dry-zone baseline: a wet room's excess is its `up` value."""
    inp = inputs(now, **kw)  # type: ignore[arg-type]
    return replace(inp, dry_zone=Reading(inp.rooms["bedroom_1"].value, now))


def test_dead_kitchen_does_not_block_wc() -> None:
    # On the dry-zone baseline a silent wet room blocks only itself.
    state = State(peak_spent=frozenset({"kitchen"}))
    d, s = run([_dry(at(12, 0), wc_up=WC_ON, kitchen_up=None)], state, DRY)
    assert (s.boost_kind, d.reason) == (BoostKind.PEAK, "peak: wc over dry-zone mean")
    _, s = run([_dry(at(12, 20), wc_up=WC_OFF, kitchen_up=None)], s, DRY)
    d, s = run([_dry(at(12, 30), wc_up=WC_OFF, kitchen_up=None)], s, DRY)
    assert s.boost_kind is None
    assert "peak cleared" in d.reason
    assert s.peak_spent == {"kitchen"}  # released only when seen off


def test_silent_wet_room_with_no_peak_blocks_only_that_room() -> None:
    d, s = run([_dry(at(12, 0), wc_up=None, kitchen_up=K_BAND)], cfg=DRY)
    assert s.boost_kind is None
    assert "peak: no decision for wc" in d.reason and d.priority is Priority.BASE
    _, s = run([_dry(at(12, 10), wc_up=None, kitchen_up=K_ON)], s, DRY)
    assert s.peak_rooms == {"kitchen"}


def test_three_of_five_fresh_gives_no_mean() -> None:
    inp = inputs(at(12, 0), wc_up=WC_ON)
    rooms = dict(inp.rooms, bedroom_2=Reading(None, at(12, 0)), living=Reading(None, at(12, 0)))
    d, s = run([replace(inp, rooms=rooms)])
    assert s.boost_kind is None
    assert "peak: no decision for kitchen, wc, house mean or room unavailable" in d.reason
    assert "house: input unavailable" in d.reason


def test_silent_wc_for_2h_kitchen_peak_still_starts() -> None:
    # House-mean baseline: 4 of 5 fresh rooms still give a mean.
    _, s = run([inputs(at(11, 0))])
    d, s = run([inputs(at(11, 10), wc_up=None, kitchen_up=K_ON)], s)  # wc drops out
    assert s.boost_kind is None
    assert "start held (room set changed at 11:10, settling 5 min)" in d.reason
    steps = [inputs(at(11 + m // 60, m % 60), wc_up=None) for m in range(20, 130, 30)]
    _, s = run(steps, s)
    d, s = run([inputs(at(13, 10), wc_up=None, kitchen_up=K_ON)], s)
    assert (s.boost_kind, s.peak_rooms) == (BoostKind.PEAK, {"kitchen"})
    assert d.reason == "peak: kitchen over house mean"


# --- stale limits per input ----------------------------------------------


def test_room_max_age_defaults() -> None:
    inp = inputs(at(12, 0), wc_up=WC_ON)
    old = {n: replace(r, seen=at(11, 14)) for n, r in inp.rooms.items()}  # 46 min old
    _, s = run([replace(inp, rooms=old)])
    assert s.boost_kind is None
    old = dict(inp.rooms, living=replace(inp.rooms["living"], seen=at(7, 0)))  # 5 h old
    _, s = run([replace(inp, rooms=old)])
    assert s.boost_kind is BoostKind.PEAK
    old["living"] = replace(inp.rooms["living"], seen=at(6, 59))
    _, s = run([replace(inp, rooms=old)])
    assert s.mean_rooms is not None and "living" not in s.mean_rooms


def test_input_max_age_is_configurable() -> None:
    cfg = Config(input_max_age={"unit_speed": timedelta(minutes=5)})
    inp = replace(inputs(at(12, 0)), unit_speed=Reading(Speed.LOW, at(11, 50)))
    d, _ = decide(cfg, inp, State())
    assert d.reason.startswith("hold: unit unavailable")
    d, _ = decide(Config(), inp, State())
    assert d.speed is Speed.MEDIUM
    with pytest.raises(ValueError, match="input_max_age"):
        Config(input_max_age={"rooms": timedelta(hours=1)})


# --- time contract -------------------------------------------------------------------


def test_naive_datetime_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        decide(Config(), Inputs(now=datetime(2026, 1, 15, 12, 0)), State())
    with pytest.raises(ValueError, match="state.boost_started"):
        decide(Config(), inputs(at(12, 0)), State(boost_started=datetime(2026, 1, 15, 11, 0)))


def test_peak_limit_is_real_time_across_dst_fall_back() -> None:
    london = ZoneInfo("Europe/London")
    cfg = Config(tz=london)
    start = datetime(2026, 10, 25, 1, 30, tzinfo=london)  # summer time, 00:30 UTC
    _, s = run([inputs(start, wc_up=WC_ON)], cfg=cfg)
    # Clocks go back at 02:00 summer time. Local 02:29 (winter) is 1 h 59 min later.
    d, s = run([inputs(datetime(2026, 10, 25, 2, 29, tzinfo=london), wc_up=WC_ON)], s, cfg)
    assert (s.boost_kind, d.target) == (BoostKind.PEAK, Speed.MEDIUM)  # night, local time
    d, s = run([inputs(datetime(2026, 10, 25, 2, 30, tzinfo=london), wc_up=WC_ON)], s, cfg)
    assert s.boost_kind is None
    assert "120 min limit" in d.reason


# --- never command on stale or unavailable state -----------------------------------


def test_boost_end_while_unit_unavailable_sends_nothing() -> None:
    _, s = run([inputs(at(12, 0), wc_up=WC_ON)])
    d, s = run([inputs(at(14, 0), unit=None, wc_up=0.0)], s)
    assert s.boost_kind is None
    assert d.speed is None
    assert d.reason.startswith("hold: unit unavailable, wants medium")
    d, _ = run([inputs(at(14, 20), unit=Speed.HIGH, wc_up=0.0)], s)
    assert d.speed is Speed.MEDIUM  # unit heard again: the change goes out now


def test_stale_unit_reading_sends_nothing() -> None:
    inp = inputs(at(14, 0))
    old = Reading(Speed.LOW, at(12, 50))  # 70 min old, beyond the unit's 60-min max age
    d, _ = decide(Config(), replace(inp, unit_speed=old), State())
    assert (d.speed, d.target) == (None, Speed.MEDIUM)


def test_peak_start_rechecked_when_unit_returns() -> None:
    d, s = run([inputs(at(12, 0), unit=None, wc_up=WC_ON)])
    assert s.boost_kind is None
    assert "start held" in d.reason
    d, s = run([inputs(at(12, 10), wc_up=WC_ON)], s)
    assert (s.boost_kind, d.speed) == (BoostKind.PEAK, Speed.HIGH)


# --- commands and the recent-change rule ---------------------------------------------


def test_radio_lag_is_not_manual_and_command_waits_to_settle() -> None:
    _, s = run([inputs(at(12, 0), wc_up=WC_ON)])
    assert (s.last_command, s.last_command_at) == (Speed.HIGH, at(12, 0))
    # The unit still reports the old speed, last changed before our command.
    d, s = run([inputs(at(12, 5), wc_up=WC_ON, changed_at=at(11, 50))], s)
    assert d.priority is Priority.PEAK
    assert (d.target, d.speed) == (Speed.HIGH, None)
    assert "sent high at 12:00, waiting for the unit" in d.reason
    d, s = run([inputs(at(12, 25), wc_up=WC_ON, changed_at=at(11, 50))], s)
    assert d.speed is Speed.HIGH  # not confirmed after command_settle: send again
    assert s.last_command_at == at(12, 25)


def test_recent_external_change_is_respected_for_30_min() -> None:
    state = State(last_command=Speed.MEDIUM, last_command_at=at(11, 0))
    d, s = run([inputs(at(12, 10), unit=Speed.HIGH, wc_up=WC_ON, changed_at=at(12, 0))], state)
    assert (d.speed, d.priority, d.until) == (None, Priority.MANUAL, at(12, 30))
    assert s.boost_kind is None  # no peak start under the hold
    d, s = run([inputs(at(12, 30), unit=Speed.HIGH, wc_up=WC_ON, changed_at=at(12, 0))], s)
    assert (s.boost_kind, d.target) == (BoostKind.PEAK, Speed.HIGH)  # re-checked after it


def test_manual_hold_reason_shows_peak_underneath() -> None:
    _, s = run([inputs(at(12, 0), wc_up=WC_ON)])
    d, s = run([inputs(at(12, 10), unit=Speed.LOW, wc_up=WC_ON, changed_at=at(12, 8))], s)
    assert d.priority is Priority.MANUAL
    assert d.reason == (
        "hold: speed changed outside the engine at 12:08; peak boost runs underneath until 14:00"
    )
    _, s = run([inputs(at(12, 0), wc_up=WC_ON)], cfg=BOOST_CFG)
    d, s = run(
        [inputs(at(12, 10), unit=Speed.LOW, wc_up=WC_ON, changed_at=at(12, 8))], s, BOOST_CFG
    )
    assert d.reason.endswith("its boost(max) phase ends 12:45")


def test_engine_own_change_is_not_external() -> None:
    state = State(last_command=Speed.HIGH, last_command_at=at(12, 0))
    d, _ = run([inputs(at(12, 10), unit=Speed.HIGH, changed_at=at(12, 5))], state)
    assert d.priority is Priority.BASE


def test_late_ack_of_previous_command_is_not_manual() -> None:
    _, s = run([inputs(at(12, 0), unit=Speed.LOW)])  # engine sends medium
    _, s = run([inputs(at(12, 1), unit=Speed.LOW, wc_up=WC_ON)], s)  # peak: engine sends high
    assert (s.prev_command, s.last_command) == (Speed.MEDIUM, Speed.HIGH)
    late = at(12, 1).replace(second=30)
    d, s = run([inputs(late, unit=Speed.MEDIUM, wc_up=WC_ON, changed_at=late)], s)
    assert d.priority is Priority.PEAK
    assert (d.target, d.speed) == (Speed.HIGH, None)  # high already sent, settling


def test_late_ack_on_boost_to_high_step_is_not_manual() -> None:
    B, c = Speed.BOOST, BOOST_CFG
    _, s = run([inputs(at(12, 0), wc_up=WC_ON)], cfg=c)
    d, s = run([inputs(at(12, 45), unit=B, wc_up=WC_ON)], s, c)
    assert d.speed is Speed.HIGH
    late = at(12, 46)
    d, s = run([inputs(late, unit=B, wc_up=WC_ON, changed_at=late)], s, c)
    assert (d.priority, d.target) == (Priority.PEAK, Speed.HIGH)


def test_stale_peak_hold_still_steps_down_to_high() -> None:
    B, c = Speed.BOOST, BOOST_CFG
    _, s = run([inputs(at(12, 0), wc_up=WC_ON)], cfg=c)
    d, s = run([inputs(at(12, 30), unit=B, wc_up=None)], s, c)
    assert (d.speed, d.target) == (None, B)
    d, s = run([inputs(at(12, 46), unit=B, wc_up=None)], s, c)
    assert (d.speed, d.target) == (Speed.HIGH, Speed.HIGH)
    assert s.boost_kind is BoostKind.PEAK


def test_room_dropped_from_config_leaves_no_phantom_peak() -> None:
    state = State(
        boost_kind=BoostKind.PEAK,
        boost_started=at(12, 0),
        peak_on=frozenset({"bath"}),
        peak_rooms=frozenset({"bath"}),
        peak_spent=frozenset({"bath"}),
    )
    _, s = run([inputs(at(12, 10), unit=Speed.HIGH)], state)
    assert not (s.peak_on | s.peak_rooms | s.peak_spent)
    _, s = run([inputs(at(12, 20), unit=Speed.HIGH)], s)
    assert s.boost_kind is None  # cleared after the 10-min end debounce


def test_peak_end_debounce_restarts_after_a_gap() -> None:
    _, s = run([inputs(at(12, 0), wc_up=WC_ON)])
    _, s = run([inputs(at(12, 20), unit=Speed.HIGH, wc_up=WC_OFF)], s)
    _, s = run([inputs(at(12, 25), unit=Speed.HIGH, wc_up=None)], s)
    assert s.peak_off_since is None
    _, s = run([inputs(at(12, 30), unit=Speed.HIGH, wc_up=WC_OFF)], s)
    assert (s.boost_kind, s.peak_off_since) == (BoostKind.PEAK, at(12, 30))


def _over_dry(now: datetime, wc_up: float) -> Inputs:
    """Inputs whose wc excess over the dry-zone baseline is exactly `wc_up`."""
    return _dry(now, wc_up=wc_up)


def test_peak_thresholds_are_strict() -> None:
    _, s = run([_over_dry(at(12, 0), 10.0)], cfg=DRY)
    assert s.boost_kind is None  # 10.0 is not above 10
    _, s = run([_over_dry(at(12, 10), 10.1)], s, DRY)
    assert s.boost_kind is BoostKind.PEAK
    _, s = run([_over_dry(at(12, 20), 6.0)], s, DRY)
    assert s.peak_on == {"wc"}  # 6.0 is not below 6
    _, s = run([_over_dry(at(12, 30), 5.9)], s, DRY)
    assert not s.peak_on and s.peak_off_since == at(12, 30)


# --- review round 3 ---------------------------------------------------------------------


def test_late_ack_after_target_returns_to_unit_speed() -> None:
    # high sent 21:58, night step to medium at 22:00 (the unit still medium),
    # the unit reports high at 22:01: a late ack, not a manual change.
    _, s = run([inputs(at(21, 58), wc_up=WC_ON)])
    d, s = run([inputs(at(22, 0), wc_up=WC_ON)], s)
    assert (d.target, d.speed) == (Speed.MEDIUM, None)
    d, s = run([inputs(at(22, 2), unit=Speed.HIGH, wc_up=WC_ON, changed_at=at(22, 1))], s)
    assert (d.priority, d.speed) == (Priority.PEAK, Speed.MEDIUM)


def test_peak_until_is_the_next_night_edge() -> None:
    d, _ = run([inputs(at(21, 0), wc_up=WC_ON)])
    assert d.until == at(22, 0)
    d, _ = run([inputs(at(7, 30), wc_up=WC_ON)])
    assert d.until == at(8, 0)
    d, _ = run([inputs(at(12, 0), wc_up=WC_ON)])
    assert d.until == at(14, 0)


def _five(now: datetime, wc: float | None, kitchen: float) -> Inputs:
    inp = inputs(now)
    rooms = {n: Reading(60.0, now) for n in ("bedroom_1", "bedroom_2", "living")}
    return replace(inp, rooms=dict(rooms, wc=Reading(wc, now), kitchen=Reading(kitchen, now)))


def test_settle_does_not_latch_other_rooms_on_a_jumped_baseline() -> None:
    # wc 75, kitchen 72, dry rooms 60. The wc drops out: kitchen excess 9.
    _, s = run([_five(at(12, 0), 75.0, 72.0)])
    d, s = run([_five(at(12, 1), None, 72.0)], s)
    assert "kitchen" not in s.peak_on
    assert "peak: kitchen, start held (room set changed at 12:01, settling 5 min)" in d.reason
    _, s = run([_five(at(12, 3), 75.0, 72.0)], s)  # back: kitchen excess 6.6, in the band
    _, s = run([_five(at(12, 8), 75.0, 72.0)], s)
    assert s.boost_kind is None and not s.peak_on


def test_room_that_rejoins_keeps_its_own_peak_decision() -> None:
    # a silent wc reports again because of a shower: it starts at once.
    _, s = run([inputs(at(12, 0))])
    _, s = run([inputs(at(12, 10), wc_up=None)], s)
    d, s = run([inputs(at(12, 51), wc_up=WC_ON)], s)
    assert (s.boost_kind, s.peak_rooms) == (BoostKind.PEAK, {"wc"})


def test_settle_holds_only_the_house_branch_on_dry_zone() -> None:
    _, s = run([_dry(at(12, 0))], cfg=DRY)
    d, s = run([_dry(at(12, 10), wc_up=None, kitchen_up=K_ON)], s, DRY)
    assert s.peak_rooms == {"kitchen"}


def test_house_reason_names_missing_rooms() -> None:
    d, _ = run([inputs(at(12, 0), house_ah=12.6, outside=10.8, wc_up=None)])
    assert d.reason.endswith("; house mean of 4 rooms, wc missing")
    d, _ = run([inputs(at(12, 0), wc_up=None, kitchen_up=None)])
    assert d.reason.endswith("; 3 rooms fresh, kitchen, wc missing")


def test_check_rooms() -> None:
    rooms = ("bedroom_1", "bedroom_2", "living", "wc", "kitchen")
    Config().check_rooms(rooms)
    with pytest.raises(ValueError, match="min_rooms 4 > 3"):
        Config().check_rooms(("living", "wc", "kitchen"))
    with pytest.raises(ValueError, match="unknown rooms \\['living_room'\\]"):
        Config(room_max_age={"living_room": timedelta(hours=5)}).check_rooms(rooms)


# --- base speed option -----------------------------------------------------------------


@pytest.mark.parametrize("speed", [Speed.LOW, Speed.MEDIUM, Speed.HIGH])
def test_base_speed_is_the_target(speed: Speed) -> None:
    d, _ = run([inputs(at(12, 0))], cfg=Config(base_speed=speed))
    assert (d.target, d.priority) == (speed, Priority.BASE)


def test_base_low_keeps_the_day_peak_at_high() -> None:
    d, s = run([inputs(at(12, 0), wc_up=WC_ON)], cfg=Config(base_speed=Speed.LOW))
    assert (s.boost_kind, d.speed, d.priority) == (BoostKind.PEAK, Speed.HIGH, Priority.PEAK)


def test_base_low_night_peak_stays_at_the_night_speed() -> None:
    d, _ = run([inputs(at(23, 0), wc_up=WC_ON)], cfg=Config(base_speed=Speed.LOW))
    assert (d.target, d.reason) == (Speed.MEDIUM, "peak: wc over house mean; night: medium")


def test_base_high_floors_the_night_peak() -> None:
    d, _ = run([inputs(at(23, 0), wc_up=WC_ON)], cfg=Config(base_speed=Speed.HIGH))
    assert (d.speed, d.priority) == (Speed.HIGH, Priority.PEAK)
    assert "night: high" in d.reason


def test_base_low_holds_an_external_change_then_returns() -> None:
    # The unit was set to high outside the engine: a 30 min hold, then the base (low).
    cfg = Config(base_speed=Speed.LOW)
    state = State(last_command=Speed.MEDIUM, last_command_at=at(11, 0))
    d, s = run([inputs(at(12, 10), unit=Speed.HIGH, changed_at=at(12, 0))], state, cfg)
    assert (d.speed, d.priority, d.until) == (None, Priority.MANUAL, at(12, 30))
    d, _ = run([inputs(at(12, 30), unit=Speed.HIGH, changed_at=at(12, 0))], s, cfg)
    assert (d.speed, d.priority) == (Speed.LOW, Priority.BASE)


@pytest.mark.parametrize(
    ("speed", "floor"),
    [(speed, floor) for speed in Speed for floor in Speed],
)
def test_at_least_all_pairs(speed: Speed, floor: Speed) -> None:
    rank = {Speed.LOW: 0, Speed.MEDIUM: 1, Speed.HIGH: 2, Speed.BOOST: 3}
    assert at_least(speed, floor) == (speed if rank[speed] >= rank[floor] else floor)
