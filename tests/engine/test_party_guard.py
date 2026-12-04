"""Party CO2 guard: HIGH above 970 ppm and back to MEDIUM below 800, by day only; the boosts
and safety still win; stale CO2 while HIGH holds."""

from dataclasses import replace
from datetime import datetime, time, timedelta

import pytest

from custom_components.ventilation_manager.engine.model import (
    BoostKind,
    Config,
    Decision,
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


def party(now: datetime, co2: float | None, seen: datetime | None = None, **kw) -> Inputs:
    """`helpers.inputs(**kw)` in party mode with a CO2 reading (None: unavailable)."""
    return replace(
        inputs(now, unit=Speed.LOW, **kw),
        occupancy=Occupancy.PARTY,
        occupancy_source="helper",
        co2=Reading(co2, seen or now),
    )


def test_below_on_is_medium() -> None:
    d, state = run([party(at(12, 0), 900.0)])
    assert d.target is Speed.MEDIUM
    assert state.party_high is False
    assert d.reason.startswith("party (helper): co2 900 ppm")


def test_on_above_970() -> None:
    d, state = run([party(at(12, 0), 971.0)])
    assert (d.target, state.party_high) == (Speed.HIGH, True)
    assert d.reason.startswith("party (helper): co2 971 ppm > 970, high")
    d, state = run([party(at(12, 0), 970.0)])
    assert (d.target, state.party_high) == (Speed.MEDIUM, False)


def test_hysteresis() -> None:
    steps = [party(at(12, 5 * i), co2) for i, co2 in enumerate((1000.0, 900.0, 800.0, 799.0))]
    for n, target in enumerate((Speed.HIGH, Speed.HIGH, Speed.HIGH, Speed.MEDIUM), 1):
        d, state = run(steps[:n])
        assert d.target is target
        assert state.party_high is (target is Speed.HIGH)
        if n == 2:
            assert d.reason.startswith("party (helper): co2 900 ppm, high until < 800")


def test_night_cap() -> None:
    d, state = run([party(at(23, 0), 1500.0)])
    assert (d.target, state.party_high) == (Speed.MEDIUM, False)
    d, state = run([party(at(22, 0), 1500.0)], State(party_high=True))
    assert (d.target, state.party_high) == (Speed.MEDIUM, False)
    d, _ = run([party(at(8, 0), 1500.0)])
    assert d.target is Speed.HIGH


def test_co2_none_not_high_is_medium() -> None:
    d, _ = run([party(at(12, 0), None)])
    assert (d.speed, d.target) == (Speed.MEDIUM, Speed.MEDIUM)
    assert "co2 unavailable" in d.reason


def test_stale_co2_while_high_holds() -> None:
    d, state = run([party(at(12, 0), 1000.0), party(at(12, 50), 1000.0, seen=at(12, 0))])
    assert (d.speed, d.target) == (None, None)
    assert d.reason == "party (helper): co2 unavailable; hold"
    assert state.party_high is True


def test_stale_limit() -> None:
    def aged(minutes: int, cfg: Config | None = None) -> Decision:
        seen = at(12, 0) - timedelta(minutes=minutes)
        return run([party(at(12, 0), 1500.0, seen=seen)], cfg=cfg)[0]

    assert aged(44).target is Speed.HIGH
    assert aged(46).target is Speed.MEDIUM
    assert aged(15, Config(input_max_age={"co2": timedelta(minutes=10)})).target is Speed.MEDIUM


def test_normal_ignores_co2() -> None:
    d, state = run([replace(inputs(at(12, 0)), co2=Reading(2000.0, at(12, 0)))])
    assert d.priority is Priority.BASE
    assert state.party_high is False


def test_house_boost_beats_party_guard() -> None:
    state = State(
        boost_kind=BoostKind.HOUSE, boost_started=at(20, 0), house_high=True, outdoor_source="unit"
    )
    d, _ = run([party(at(21, 0), 1000.0, house_ah=12.6, outside=10.8)], state, NIGHT)
    assert (d.speed, d.priority) == (Speed.HIGH, Priority.HOUSE)


def test_safety_beats_party_guard() -> None:
    d, _ = run([party(at(12, 0), 1000.0, fault=True)])
    assert d.priority is Priority.SAFETY


def test_config_rejects_co2_off_over_on() -> None:
    with pytest.raises(ValueError, match="co2_off"):
        Config(co2_on=800.0, co2_off=900.0)
    Config(input_max_age={"co2": timedelta(minutes=10)})
