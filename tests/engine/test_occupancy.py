"""Occupancy: away or party replaces the schedule and base; safety and the boosts still win."""

from dataclasses import replace
from datetime import datetime, time

import pytest

from custom_components.ventilation_manager.engine.decide import decide
from custom_components.ventilation_manager.engine.model import (
    BoostKind,
    Config,
    Inputs,
    Occupancy,
    Priority,
    Reading,
    ScheduleSlot,
    Speed,
    State,
    Window,
)
from tests.engine.helpers import at, inputs, run

NIGHT = Config(schedule=(ScheduleSlot("night", Window(time(23, 0), time(7, 0)), Speed.LOW),))


def occupied(occupancy: Occupancy, source: str = "helper", **kw) -> Inputs:
    """`helpers.inputs(**kw)` with an occupancy. `unit=Speed.HIGH` makes LOW and MEDIUM targets
    commands too (`d.speed == d.target`)."""
    return replace(inputs(**kw), occupancy=occupancy, occupancy_source=source)


def test_default_is_normal() -> None:
    assert Inputs(now=at(12, 0)).occupancy is Occupancy.NORMAL
    assert Config().away_speed is Speed.LOW
    assert Config().party_speed is Speed.MEDIUM


def test_away_is_low() -> None:
    d, _ = run([occupied(Occupancy.AWAY, now=at(12, 0), unit=Speed.HIGH)])
    assert (d.speed, d.priority) == (Speed.LOW, Priority.SCHEDULE)
    assert d.reason.startswith("away (helper)")


def test_away_without_source() -> None:
    d, _ = run([occupied(Occupancy.AWAY, source="", now=at(12, 0), unit=Speed.HIGH)])
    assert d.reason.startswith("away")
    assert "(" not in d.reason.split(";")[0]


def test_away_ignores_schedule() -> None:
    day = Config(schedule=(ScheduleSlot("day", Window(time(11, 0), time(13, 0)), Speed.HIGH),))
    d, _ = run([occupied(Occupancy.AWAY, now=at(12, 0), unit=Speed.HIGH)], cfg=day)
    assert d.target is Speed.LOW


def test_party_is_medium() -> None:
    d, _ = run([occupied(Occupancy.PARTY, now=at(12, 0), unit=Speed.LOW)])
    assert (d.speed, d.priority) == (Speed.MEDIUM, Priority.SCHEDULE)
    assert d.reason.startswith("party (helper)")


def test_party_ignores_night_slot() -> None:
    d, _ = run([occupied(Occupancy.PARTY, now=at(23, 30), unit=Speed.HIGH)], cfg=NIGHT)
    assert d.target is Speed.MEDIUM


def test_house_boost_beats_away() -> None:
    state = State(
        boost_kind=BoostKind.HOUSE, boost_started=at(20, 0), house_high=True, outdoor_source="unit"
    )
    d, _ = run([occupied(Occupancy.AWAY, now=at(21, 0), house_ah=12.6, outside=10.8)], state, NIGHT)
    assert (d.speed, d.priority) == (Speed.HIGH, Priority.HOUSE)


def test_safety_beats_party() -> None:
    d, _ = run([occupied(Occupancy.PARTY, now=at(12, 0), fault=True)])
    assert d.priority is Priority.SAFETY


def test_normal_unchanged() -> None:
    d, _ = run([inputs(at(12, 0))])
    assert d.priority is Priority.BASE
    assert d.reason.startswith("base")


def test_co2_naive_time_rejected() -> None:
    naive = Reading(800.0, datetime(2026, 1, 15, 12, 0))
    with pytest.raises(ValueError, match="co2.seen"):
        decide(Config(), Inputs(now=at(12, 0), co2=naive), State())


def test_away_keeps_low_with_base_high() -> None:
    d, _ = run(
        [occupied(Occupancy.AWAY, now=at(12, 0), unit=Speed.HIGH)],
        cfg=Config(base_speed=Speed.HIGH),
    )
    assert (d.speed, d.priority) == (Speed.LOW, Priority.SCHEDULE)
