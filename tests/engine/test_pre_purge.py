"""Pre-purge on the last away day (plan 7.4): MEDIUM in the window while away, Δ above the house
hold value, at most 2 h a local day. The boosts, safety and an arrival latch win."""

from dataclasses import replace
from datetime import date, datetime, time, timedelta

import pytest

from custom_components.ventilation_manager.engine.model import (
    BoostKind,
    Config,
    Inputs,
    Occupancy,
    Priority,
    Reading,
    Speed,
    State,
)
from tests.engine.helpers import DAY, at, inputs, run

LAST = DAY.date()


def pp(
    now: datetime, *, delta: float = 1.0, last: date | None = LAST, occ=Occupancy.AWAY, **kw
) -> Inputs:
    """Away inputs; house is `delta` g/m³ above outside (outside 9.0)."""
    arrival = kw.pop("arrival", None)
    kw.setdefault("unit", Speed.HIGH)
    return replace(
        inputs(now, house_ah=9.0 + delta, **kw),
        occupancy=occ,
        last_away_day=last,
        arrival_at=arrival,
    )


def minutes(start: datetime, n: int, **kw) -> list[Inputs]:
    return [pp(start + timedelta(minutes=i), **kw) for i in range(n)]


def test_runs_in_window() -> None:
    d, state = run([pp(at(10, 0))])
    assert (d.target, d.priority) == (Speed.MEDIUM, Priority.SCHEDULE)
    assert d.reason.startswith("pre-purge: Δ 1.0 g/m³, 120 min left today")
    assert state.pre_purge_day == LAST


def test_counts_down_by_decision_intervals() -> None:
    d, state = run(minutes(at(10, 0), 31))
    assert d.reason.startswith("pre-purge: Δ 1.0 g/m³, 90 min left today")
    assert state.pre_purge_used_s == 1800


@pytest.mark.parametrize(
    "kw",
    [
        {"last": DAY.date() + timedelta(days=1)},  # not the last day
        {"last": None},
        {"occ": Occupancy.NORMAL},
        {"occ": Occupancy.PARTY},
        {"delta": 0.7},  # Δ must exceed the hold value
        {"delta": 0.5},
    ],
)
def test_no_run(kw) -> None:
    d, state = run([pp(at(10, 0), **kw)])
    assert not d.reason.startswith("pre-purge")
    assert state.pre_purge_used_s == 0


def test_outside_window() -> None:
    for hh, mm in ((8, 59), (12, 0)):
        d, _ = run([pp(at(hh, mm))])
        assert not d.reason.startswith("pre-purge")


def test_starts_later_when_delta_rises() -> None:
    steps = [pp(at(9, 0), delta=0.5), pp(at(9, 1), delta=0.5), pp(at(9, 2), delta=1.2)]
    d, state = run(steps)
    assert d.reason.startswith("pre-purge: Δ 1.2 g/m³, 120 min left")
    assert state.pre_purge_used_s == 0  # the dry minutes did not count


def test_stops_at_window_end() -> None:
    d, state = run([*minutes(at(11, 58), 2), pp(at(12, 0))])
    assert not d.reason.startswith("pre-purge")
    assert state.pre_purge_last is None


def test_stops_after_two_hours_across_two_runs() -> None:
    cfg = Config(pre_purge_end=time(23, 0))
    first = minutes(at(9, 0), 61)  # 60 min counted, plus the interval before the dry step
    gap = pp(at(10, 5), delta=0.0)  # a dry spell: not counted
    second = minutes(at(10, 10), 61)  # 60 min more: spent
    d, state = run([*first, gap, *second[:-2]], cfg=cfg)
    assert d.reason.startswith("pre-purge: Δ 1.0 g/m³, 1 min left")
    d, state = run([*first, gap, *second], cfg=cfg)
    assert not d.reason.startswith("pre-purge")
    assert state.pre_purge_used_s == 7200
    d, _ = run([*first, gap, *second, pp(at(11, 30))], cfg=cfg)
    assert not d.reason.startswith("pre-purge")


def test_restart_gap_counts_one_interval() -> None:
    d, state = run([pp(at(10, 0)), pp(at(10, 30))])
    assert state.pre_purge_used_s == 60
    assert d.reason.startswith("pre-purge: Δ 1.0 g/m³, 119 min left")


def test_new_day_resets_the_budget() -> None:
    nxt = DAY + timedelta(days=1)
    _, state = run([pp(at(10, 0)), pp(at(10, 1))])
    d, state = decide_next(state, pp(nxt.replace(hour=10), last=nxt.date()))
    assert d.reason.startswith("pre-purge: Δ 1.0 g/m³, 120 min left")


def decide_next(state: State, inp: Inputs):
    from custom_components.ventilation_manager.engine.decide import decide

    return decide(Config(), inp, state)


def test_stale_humidity_no_start() -> None:
    stale = replace(pp(at(10, 0)), outdoor_unit=inputs(at(10, 0), outside=None).outdoor_unit)
    d, _ = run([stale])
    assert not d.reason.startswith("pre-purge")
    old = pp(at(10, 0))
    old = replace(old, indoor_temp=Reading(19.0, at(8, 0)))
    d, _ = run([old])
    assert not d.reason.startswith("pre-purge")


def test_arrival_latched_beats_it() -> None:
    d, state = run([pp(at(9, 0), delta=0.0), pp(at(10, 0), arrival=at(10, 0))])
    assert state.arrival_latched_at == at(10, 0)
    assert d.reason.startswith("arrival: purge")


def test_party_and_normal_never() -> None:
    for occ in (Occupancy.PARTY, Occupancy.NORMAL):
        d, _ = run([pp(at(10, 0), occ=occ)])
        assert not d.reason.startswith("pre-purge")


def test_peak_and_house_boost_beat_it() -> None:
    d, _ = run([pp(at(10, 0), wc_up=15.0)])
    assert (d.priority, d.target) == (Priority.PEAK, Speed.HIGH)
    house = State(boost_kind=BoostKind.HOUSE, boost_started=at(9, 0))
    d, state = run([pp(at(10, 0), delta=3.0)], state=house)
    assert d.priority is Priority.HOUSE
    assert state.pre_purge_used_s == 0


def test_safety_beats_it() -> None:
    d, _ = run([pp(at(10, 0), fault=True)])
    assert d.priority is Priority.SAFETY


def test_quiet_hours_do_not_apply() -> None:
    cfg = Config(quiet_hours=replace(Config().quiet_hours, start=time(8, 0), end=time(13, 0)))
    d, _ = run([pp(at(10, 0))], cfg=cfg)
    assert d.reason.startswith("pre-purge")


def test_config_validation() -> None:
    with pytest.raises(ValueError, match="pre_purge_start"):
        Config(pre_purge_start=time(12, 0), pre_purge_end=time(9, 0))
    with pytest.raises(ValueError, match="pre_purge_start"):
        Config(pre_purge_start=time(9, 0), pre_purge_end=time(9, 0))
    with pytest.raises(ValueError, match="pre_purge_for"):
        Config(pre_purge_for=timedelta(0))


def test_naive_last_away_day_input_is_a_date_not_a_time() -> None:
    naive = replace(pp(at(10, 0)), now=datetime(2026, 1, 15, 10, 0))
    with pytest.raises(ValueError, match="timezone-aware"):
        run([naive])


def test_flapping_delta_cannot_exceed_the_cap() -> None:
    cfg = Config(pre_purge_end=time(23, 0))
    steps = [
        pp(at(9, 0) + timedelta(minutes=i), delta=1.0 if i % 2 == 0 else 0.0) for i in range(600)
    ]
    _, state = run(steps, cfg=cfg)
    assert state.pre_purge_used_s == 7200  # the last interval before each stop counts too


def test_last_interval_before_a_stop_counts() -> None:
    _, state = run([pp(at(10, 0)), pp(at(10, 1)), pp(at(10, 2), delta=0.0)])
    assert state.pre_purge_used_s == 120
    _, state = run([pp(at(10, 0)), pp(at(10, 1), arrival=at(10, 1))])
    assert state.pre_purge_used_s == 60


def test_unit_unavailable_does_not_count() -> None:
    _, state = run([pp(at(10, 0)), pp(at(10, 1), unit=None), pp(at(10, 2), unit=None)])
    assert state.pre_purge_used_s == 0
    d, state = run([pp(at(10, 0)), pp(at(10, 1), unit=None)])
    assert not d.reason.startswith("pre-purge")
    assert state.pre_purge_last is None


def test_settle_holds_the_start_not_the_run() -> None:
    def short(now: datetime) -> Inputs:  # a room goes silent: the room set changes
        i = pp(now)
        return replace(i, rooms={**i.rooms, "bedroom_1": Reading(None, now)})

    d, _ = run([pp(at(10, 0)), short(at(10, 1))])
    assert d.reason.startswith("pre-purge")  # already running: continues
    d, _ = run([pp(at(9, 0), delta=0.0), short(at(9, 1))])
    assert not d.reason.startswith("pre-purge")
    d, _ = run([pp(at(9, 0), delta=0.0), short(at(9, 1)), short(at(9, 6))])
    assert d.reason.startswith("pre-purge")


def test_pre_purge_runs_high_with_base_high() -> None:
    d, _ = run([pp(at(10, 0))], cfg=Config(base_speed=Speed.HIGH))
    assert (d.target, d.priority) == (Speed.HIGH, Priority.SCHEDULE)
    assert d.reason.startswith("pre-purge: Δ 1.0 g/m³, 120 min left today")
