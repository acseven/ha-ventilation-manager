"""Arrival flag: the away episode latches the first arrival in it; MEDIUM for 2 h from the flag,
no early end, then the normal base. Party skips the purge; the boosts and safety still win."""

from dataclasses import replace
from datetime import datetime, time, timedelta

import pytest

from custom_components.ventilation_manager.engine.decide import decide
from custom_components.ventilation_manager.engine.model import (
    BoostKind,
    Config,
    Inputs,
    Occupancy,
    Priority,
    ScheduleSlot,
    Speed,
    State,
    Window,
)
from tests.engine.helpers import at, inputs, run

NIGHT = Config(schedule=(ScheduleSlot("night", Window(time(23, 0), time(7, 0)), Speed.LOW),))


def away(
    now: datetime, arrival: datetime | None = None, occ: Occupancy = Occupancy.AWAY, **kw
) -> Inputs:
    """`helpers.inputs(**kw)` with an occupancy and the arrival flag. `unit=Speed.HIGH` makes
    LOW and MEDIUM targets commands too (`d.speed == d.target`)."""
    return replace(
        inputs(now, unit=Speed.HIGH, **kw),
        occupancy=occ,
        occupancy_source="helper",
        arrival_at=arrival,
    )


def test_away_episode_starts() -> None:
    d, state = run([away(at(12, 0))])
    assert (d.target, d.priority) == (Speed.LOW, Priority.SCHEDULE)
    assert state.away_active is True
    assert state.away_since == at(12, 0)
    assert state.arrival_latched_at is None


def test_arrival_starts_purge() -> None:
    d, state = run([away(at(12, 0)), away(at(12, 10), arrival=at(12, 10))])
    assert (d.target, d.priority) == (Speed.MEDIUM, Priority.SCHEDULE)
    assert d.reason.split(";")[0] == "arrival: purge 120 min left (flag 12:10)"
    assert state.arrival_latched_at == at(12, 10)


def test_purge_counts_down_and_ends() -> None:
    flag = at(12, 10)
    steps = [away(at(12, 0)), away(at(12, 10), arrival=flag)]
    d, _ = run([*steps, away(at(12, 50), arrival=flag)])
    assert d.reason.startswith("arrival: purge 80 min left")
    d, _ = run([*steps, away(at(14, 9), arrival=flag)])
    assert d.reason.startswith("arrival: purge 1 min left")
    d, _ = run([*steps, away(at(14, 10), arrival=flag)])
    assert (d.target, d.priority) == (Speed.MEDIUM, Priority.BASE)
    assert d.reason.startswith("base")


def test_latch_survives_missing_flag() -> None:
    steps = [away(at(12, 0)), away(at(12, 10), arrival=at(12, 10))]
    d, _ = run([*steps, away(at(13, 0))])
    assert d.reason.startswith("arrival: purge 70 min left")
    d, _ = run([*steps, away(at(14, 30))])
    assert (d.target, d.priority) == (Speed.MEDIUM, Priority.BASE)


def test_old_flag_ignored() -> None:
    d, state = run([away(at(12, 0), arrival=at(11, 0))])
    assert d.target is Speed.LOW
    assert state.arrival_latched_at is None


def test_future_flag_ignored() -> None:
    flag = at(12, 30)
    d, state = run([away(at(12, 0), arrival=flag)])
    assert (d.target, state.arrival_latched_at) == (Speed.LOW, None)
    d, state = run([away(at(12, 0), arrival=flag), away(at(12, 30), arrival=flag)])
    assert state.arrival_latched_at == flag
    assert d.reason.startswith("arrival: purge 120 min left")


def test_first_flag_wins() -> None:
    d, state = run(
        [
            away(at(12, 0)),
            away(at(12, 10), arrival=at(12, 10)),
            away(at(12, 20), arrival=at(12, 20)),
        ]
    )
    assert state.arrival_latched_at == at(12, 10)
    assert d.reason.split(";")[0] == "arrival: purge 110 min left (flag 12:10)"


def test_purge_after_away_ends() -> None:
    flag = at(12, 10)
    steps = [away(at(12, 0)), away(at(12, 10), arrival=flag)]
    d, _ = run([*steps, away(at(12, 11), arrival=flag, occ=Occupancy.NORMAL)])
    assert d.reason.startswith("arrival: purge")
    d, _ = run([*steps, away(at(14, 11), arrival=flag, occ=Occupancy.NORMAL)])
    assert d.priority is Priority.BASE


def test_normal_without_episode() -> None:
    d, state = run([away(at(12, 0), arrival=at(11, 0), occ=Occupancy.NORMAL)])
    assert d.priority is Priority.BASE
    assert state.away_since is None


def test_party_skips_purge() -> None:
    flag = at(12, 10)
    d, _ = run(
        [
            away(at(12, 0)),
            away(at(12, 10), arrival=flag),
            away(at(12, 20), arrival=flag, occ=Occupancy.PARTY),
        ]
    )
    assert (d.target, d.priority) == (Speed.MEDIUM, Priority.SCHEDULE)
    assert d.reason.startswith("party (helper)")
    assert "arrival" not in d.reason


def test_new_episode_clears_latch() -> None:
    flag = at(12, 10)
    d, state = run(
        [
            away(at(12, 0)),
            away(at(12, 10), arrival=flag),
            away(at(12, 20), arrival=flag, occ=Occupancy.NORMAL),
            away(at(12, 30), arrival=flag),
        ]
    )
    assert d.target is Speed.LOW
    assert state.arrival_latched_at is None
    assert state.away_since == at(12, 30)


def test_house_boost_beats_purge() -> None:
    state = State(
        boost_kind=BoostKind.HOUSE,
        boost_started=at(20, 0),
        house_high=True,
        outdoor_source="unit",
        away_active=True,
        away_since=at(19, 0),
        arrival_latched_at=at(20, 30),
    )
    d, _ = run([away(at(21, 0), arrival=at(20, 30), house_ah=12.6, outside=10.8)], state, NIGHT)
    assert (d.target, d.priority) == (Speed.HIGH, Priority.HOUSE)


def test_safety_beats_purge() -> None:
    d, state = run([away(at(12, 0), arrival=at(12, 0), fault=True)])
    assert d.priority is Priority.SAFETY
    assert state.arrival_latched_at == at(12, 0)


def test_naive_arrival_rejected() -> None:
    naive = datetime(2026, 1, 15, 12, 0)
    with pytest.raises(ValueError, match="arrival_at"):
        decide(Config(), replace(inputs(at(12, 0)), arrival_at=naive), State())


def test_config_rejects_zero_purge() -> None:
    with pytest.raises(ValueError, match="arrival_purge_for"):
        Config(arrival_purge_for=timedelta(0))


def test_arrival_purge_runs_high_with_base_high() -> None:
    d, _ = run(
        [away(at(12, 0)), away(at(12, 10), arrival=at(12, 10))],
        cfg=Config(base_speed=Speed.HIGH),
    )
    assert (d.target, d.priority) == (Speed.HIGH, Priority.SCHEDULE)
    assert d.reason.split(";")[0] == "arrival: purge 120 min left (flag 12:10)"
