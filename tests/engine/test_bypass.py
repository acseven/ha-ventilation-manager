"""Bypass decision (proposal R19 section 4, founder Q37). Synthetic temperatures only."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.ventilation_manager.engine.bypass import decide_bypass
from custom_components.ventilation_manager.engine.model import (
    Bypass,
    BypassConfig,
    Climate,
    Config,
    Inputs,
    Reading,
    Speed,
    State,
)

CFG = Config(bypass=BypassConfig())
T0 = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)  # UTC zone: the daily release is at 07:00 UTC


def inp(
    now: datetime,
    t_in: float | None = 25.0,
    out: float | None = 18.0,
    weather: float | None = None,
    unit: bool = True,
) -> Inputs:
    def r(v):
        return Reading(v, now) if v is not None else Reading()

    return Inputs(
        now=now,
        unit_speed=r(Speed.MEDIUM if unit else None),
        indoor_temp=r(t_in),
        outdoor_unit=Climate(temp=r(out)),
        outdoor_weather=Climate(temp=r(weather)),
    )


def run(state: State, start: datetime, minutes: int, **kw):
    """One decision per minute from `start`; returns the decisions and the last state."""
    out = []
    for m in range(minutes + 1):
        d, state = decide_bypass(CFG, inp(start + timedelta(minutes=m), **kw), state)
        out.append(d)
    return out, state


def opened(start: datetime = T0) -> State:
    ds, state = run(State(), start, 15)
    assert ds[-1].command is Bypass.OPEN
    return state


def test_opens_after_15_min_and_sends_once() -> None:
    ds, state = run(State(), T0, 16)
    assert [d.command for d in ds[:15]] == [None] * 15
    assert ds[15].command is Bypass.OPEN and ds[16].command is None
    assert ds[16].target is Bypass.OPEN and state.bypass_open
    assert ds[15].reason == "bypass open: in 25.0 ≥ 24.0, out 18.0 (unit, Δ 7.0 ≥ 2.0), out ≥ 14.0"
    assert "needs 15 min" in ds[3].reason


@pytest.mark.parametrize(
    ("t_in", "out", "why"),
    [
        (23.9, 18.0, "in 23.9 < 24.0"),  # not warm
        (25.0, 23.5, "Δ 1.5 < 2.0"),  # outside not cool enough
        (25.0, 13.5, "out 13.5 < 14.0"),  # winter guard
    ],
)
def test_no_open(t_in: float, out: float, why: str) -> None:
    ds, state = run(State(), T0, 40, t_in=t_in, out=out)
    assert all(d.command is None and d.target is Bypass.AUTO for d in ds)
    assert ds[-1].reason.startswith(f"bypass auto: {why}")
    assert not state.bypass_open


def test_a_gap_restarts_the_confirmation() -> None:
    _, state = run(State(), T0, 10)
    d, state = decide_bypass(CFG, inp(T0 + timedelta(minutes=11), t_in=None), state)
    assert (d.target, d.command) == (None, None) and "no indoor T" in d.reason
    ds, _ = run(state, T0 + timedelta(minutes=12), 14)
    assert all(d.command is None for d in ds)  # 15 more minutes needed


@pytest.mark.parametrize(
    ("kw", "why"),
    [
        ({"t_in": None}, "no indoor T"),
        ({"out": None}, "no outdoor T"),
        ({"unit": False}, "unit unavailable"),
    ],
)
def test_stale_input_holds_and_sends_nothing(kw: dict, why: str) -> None:
    state = opened()
    d, after = decide_bypass(CFG, inp(T0 + timedelta(hours=2), **kw), state)
    assert (d.command, d.target) == (None, None)
    assert d.reason == f"bypass hold: {why}, nothing sent"
    assert after.bypass_open  # the target is kept


def test_weather_is_the_fallback() -> None:
    ds, _ = run(State(), T0, 15, out=None, weather=18.0)
    assert ds[-1].command is Bypass.OPEN and "(weather, Δ 7.0" in ds[-1].reason


@pytest.mark.parametrize(
    ("t_in", "out", "why"),
    [
        (23.0, 18.0, "in 23.0 ≤ 23.0"),
        (25.0, 24.1, "Δ 0.9 < 1.0"),
        (25.0, 12.9, "out 12.9 < 13.0"),
    ],
)
def test_release_to_auto(t_in: float, out: float, why: str) -> None:
    state = opened()
    later = T0 + timedelta(minutes=60)
    d, state = decide_bypass(CFG, inp(later, t_in=t_in, out=out), state)
    assert (d.command, d.target) == (Bypass.AUTO, Bypass.AUTO)
    assert d.reason.startswith(f"bypass auto: {why}")
    assert not state.bypass_open


def test_hysteresis_holds_between_open_and_release() -> None:
    state = opened()
    # Below the open levels, above the release levels: stay open.
    ds, state = run(state, T0 + timedelta(minutes=60), 30, t_in=23.5, out=22.0)
    assert all(d.target is Bypass.OPEN and d.command is None for d in ds)
    assert ds[-1].reason.startswith("bypass open: hold")


def test_at_most_one_change_in_30_min() -> None:
    state = opened()  # opened at T0 + 15
    d, state = decide_bypass(CFG, inp(T0 + timedelta(minutes=30), t_in=22.0), state)
    assert d.command is None and d.target is Bypass.OPEN and "waits 30 min" in d.reason
    d, state = decide_bypass(CFG, inp(T0 + timedelta(minutes=45), t_in=22.0), state)
    assert d.command is Bypass.AUTO


def test_a_source_switch_does_not_release_by_itself() -> None:
    state = opened()
    later = T0 + timedelta(minutes=60)
    # The unit's outdoor sensor drops out; the weather source alone would release.
    ds, state = run(state, later, 14, out=None, weather=24.5)  # Δ 0.5 < 1.0
    assert all(d.target is Bypass.OPEN and d.command is None for d in ds)
    assert "outdoor source switch" in ds[0].reason
    d, _ = decide_bypass(CFG, inp(later + timedelta(minutes=15), out=None, weather=24.5), state)
    assert d.command is Bypass.AUTO  # the release is confirmed after the grace


def test_a_source_switch_restarts_the_open_confirmation() -> None:
    _, state = run(State(), T0, 10)
    ds, _ = run(state, T0 + timedelta(minutes=11), 14, out=None, weather=18.0)
    assert all(d.command is None for d in ds)


def test_daily_release_at_07() -> None:
    evening = T0.replace(hour=20)
    state = opened(evening)
    morning = T0 + timedelta(days=1)
    # Stale temperatures all night: the target holds open.
    d, state = decide_bypass(CFG, inp(morning.replace(hour=6, minute=59), t_in=None), state)
    assert d.target is None and state.bypass_open
    d, state = decide_bypass(CFG, inp(morning.replace(hour=7), t_in=None), state)
    assert (d.command, d.reason) == (Bypass.AUTO, "bypass auto: daily release at 07:00")
    # The conditions still hold: it opens again after the confirmation, not before.
    ds, state = run(state, morning.replace(hour=7, minute=1), 30)
    assert [d.command for d in ds].count(Bypass.OPEN) == 1


def test_daily_release_needs_a_fresh_unit_and_the_option() -> None:
    state = opened(T0.replace(hour=20))
    seven = T0.replace(hour=7) + timedelta(days=1)
    d, state = decide_bypass(CFG, inp(seven, unit=False), state)
    assert d.target is None and state.bypass_open  # waits for the unit
    d, _ = decide_bypass(CFG, inp(seven + timedelta(minutes=5)), state)
    assert d.command is Bypass.AUTO
    off = replace(CFG, bypass=BypassConfig(daily_release=False))
    d, _ = decide_bypass(off, inp(seven + timedelta(minutes=5)), state)
    assert d.command is None and d.target is Bypass.OPEN


def test_a_bypass_opened_after_07_is_not_released_that_day() -> None:
    state = opened(T0.replace(hour=8))
    d, _ = decide_bypass(CFG, inp(T0.replace(hour=9)), state)
    assert d.command is None and d.target is Bypass.OPEN


def test_manual_hold_pauses_the_bypass() -> None:
    state = replace(State(), manual_until=T0 + timedelta(hours=1))
    ds, state = run(state, T0, 30)
    assert all(d.target is None and d.command is None for d in ds)
    assert ds[0].reason == "bypass: manual until 13:00"


def test_the_daily_release_keeps_the_30_min_limit() -> None:
    state = opened(T0.replace(hour=6, minute=44))  # opened at 06:59
    d, state = decide_bypass(CFG, inp(T0.replace(hour=7), t_in=None), state)
    assert d.command is None and state.bypass_open
    d, state = decide_bypass(CFG, inp(T0.replace(hour=7, minute=29), t_in=None), state)
    assert d.command is Bypass.AUTO and d.reason == "bypass auto: daily release at 07:00"


def test_the_daily_release_uses_the_local_time() -> None:
    lisbon = replace(CFG, tz=ZoneInfo("Europe/Lisbon"))  # summer: UTC+1
    state = State()
    for m in range(16):
        _, state = decide_bypass(lisbon, inp(T0.replace(hour=20) + timedelta(minutes=m)), state)
    assert state.bypass_open
    six = T0.replace(hour=6) + timedelta(days=1)  # 06:00 UTC = 07:00 in Lisbon
    d, _ = decide_bypass(lisbon, inp(six - timedelta(minutes=1), t_in=None), state)
    assert d.command is None
    d, _ = decide_bypass(lisbon, inp(six, t_in=None), state)
    assert d.command is Bypass.AUTO
