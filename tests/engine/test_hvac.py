"""HVAC engine: the cap notice per unit, the heating-active check and the time check.
Units are synthetic role names; values and times are made up."""

from dataclasses import replace
from datetime import datetime

import pytest

from custom_components.ventilation_manager.engine.hvac import (
    HvacConfig,
    HvacDecision,
    HvacInputs,
    HvacState,
    HvacUnit,
    HvacUnitDecision,
    decide_hvac,
)
from custom_components.ventilation_manager.engine.model import Reading
from tests.engine.helpers import DAY, at

NOON = at(12, 0)
NAIVE = DAY.replace(tzinfo=None)
OVER = "unit_1: target 25 °C above the cap 24 °C"
WITHIN = HvacUnitDecision("unit_2", False, None, False, "unit_2: target within the cap")
NOT_HEATING = HvacUnitDecision("unit_1", None, None, False, "unit_1: not heating")


def unit(
    name: str = "unit_1",
    *,
    mode: str | None = "heat",
    target: float | None = 25.0,
    action: str | None = None,
    seen: datetime = NOON,
) -> HvacUnit:
    """A unit whose readings were all seen at `seen`; None: unknown (no value)."""
    return HvacUnit(name, Reading(mode, seen), Reading(action, seen), Reading(target, seen))


def run(
    units: tuple[HvacUnit, ...] = (),
    state: HvacState | None = None,
    now: datetime = NOON,
    power: Reading[float] | None = None,
    cfg: HvacConfig | None = None,
) -> tuple[HvacDecision, HvacState]:
    """`decide_hvac` with the default config."""
    return decide_hvac(
        cfg or HvacConfig(), HvacInputs(units, power or Reading()), state or HvacState(), now
    )


# --- cap notice ---------------------------------------------------------------------


def test_over_cap_notifies_once_and_keeps_the_entry() -> None:
    d, s = run((unit(),))
    assert d.units == (HvacUnitDecision("unit_1", True, 24.0, True, OVER),)
    assert d.heating_active is None  # no action, no meter
    assert d.text == OVER
    assert s.notified == {"unit_1": NOON}


def test_target_equal_to_the_cap_is_within() -> None:
    d, s = run((unit(target=24.0),))
    assert d.units[0].over_cap is False
    assert d.units[0].notify is False
    assert s.notified == {}


def test_target_within_the_cap() -> None:
    d, s = run((unit(target=22.0),))
    assert d.units[0] == HvacUnitDecision(
        "unit_1", False, None, False, "unit_1: target within the cap"
    )
    assert s.notified == {}


def test_over_cap_again_one_hour_later_does_not_notify() -> None:
    _, s = run((unit(),))
    later = at(13, 0)
    d, s2 = run((unit(seen=later),), s, later)
    assert d.units[0].over_cap is True
    assert d.units[0].shadow_target == 24.0
    assert d.units[0].notify is False
    assert s2.notified == {"unit_1": NOON}


def test_renotify_after_six_hours_exactly() -> None:
    _, s = run((unit(),))
    soon = at(17, 59)
    d, s2 = run((unit(seen=soon),), s, soon)
    assert d.units[0].notify is False
    assert s2.notified == {"unit_1": NOON}
    due = at(18, 0)
    d, s3 = run((unit(seen=due),), s2, due)
    assert d.units[0].notify is True
    assert s3.notified == {"unit_1": due}


def test_target_back_within_the_cap_ends_the_episode() -> None:
    _, s = run((unit(),))
    d, s2 = run((unit(target=23.0),), s)
    assert d.units[0].over_cap is False
    assert s2.notified == {}
    d, _ = run((unit(),), s2)
    assert d.units[0].notify is True


def test_cool_mode_is_not_heating() -> None:
    _, s = run((unit(),))
    d, s2 = run((unit(mode="cool", target=30.0),), s)
    assert d.units == (NOT_HEATING,)
    assert s2.notified == {}


def test_off_mode_is_not_heating() -> None:
    _, s = run((unit(),))
    d, s2 = run((unit(mode="off", target=30.0),), s)
    assert d.units == (NOT_HEATING,)
    assert s2.notified == {}


def test_stale_target_holds_and_keeps_the_entry() -> None:
    _, s = run((unit(),))
    stale = replace(unit(), target=Reading(25.0, at(10, 59)))  # 61 min old
    d, s2 = run((stale,), s)
    assert d.units == (HvacUnitDecision("unit_1", None, None, False, "unit_1: target unknown"),)
    assert s2.notified == {"unit_1": NOON}
    edge = replace(unit(), target=Reading(25.0, at(11, 0)))  # exactly 60 min: fresh
    d, _ = run((edge,), s)
    assert d.units[0].over_cap is True


def test_stale_mode_holds_and_keeps_the_entry() -> None:
    _, s = run((unit(),))
    stale = replace(unit(), mode=Reading("heat", at(10, 59)))
    d, s2 = run((stale,), s)
    assert d.units == (HvacUnitDecision("unit_1", None, None, False, "unit_1: unit unknown"),)
    assert s2.notified == {"unit_1": NOON}


def test_empty_mode_reading_holds() -> None:
    d, _ = run((replace(unit(), mode=Reading()),))
    assert d.units == (HvacUnitDecision("unit_1", None, None, False, "unit_1: unit unknown"),)


def test_cap_off() -> None:
    s = HvacState({"unit_1": NOON})
    d, s2 = run((unit(),), s, cfg=HvacConfig(cap=None))
    assert d.units == (HvacUnitDecision("unit_1", None, None, False, "unit_1: cap off"),)
    assert s2.notified == {"unit_1": NOON}


def test_two_units_decide_independently() -> None:
    d, s = run((unit(), unit("unit_2", target=22.0)))
    assert d.units == (HvacUnitDecision("unit_1", True, 24.0, True, OVER), WITHIN)
    assert s.notified == {"unit_1": NOON}


# --- heating active -----------------------------------------------------------------


def test_heating_active_when_a_unit_reports_heating() -> None:
    d, _ = run((unit(action="heating"), unit("unit_2", action="idle")))
    assert d.heating_active is True
    assert d.text.endswith("; heating on")


def test_heating_off_when_every_unit_reports_an_action() -> None:
    d, _ = run((unit(action="idle"),), power=Reading(500.0, NOON))
    assert d.heating_active is False  # the meter does not override a reported action
    assert d.text.endswith("; heating off")


def test_meter_above_the_limit_with_a_heat_mode_is_heating() -> None:
    d, _ = run((unit(),), power=Reading(200.0, NOON))
    assert d.heating_active is True


def test_meter_below_the_limit_is_not_heating() -> None:
    d, _ = run((unit(),), power=Reading(40.0, NOON))
    assert d.heating_active is False
    assert d.text.endswith("; heating off")


def test_meter_above_the_limit_without_a_heat_mode_is_not_heating() -> None:
    d, _ = run((unit(mode="cool"),), power=Reading(200.0, NOON))
    assert d.heating_active is False


def test_heating_unknown_without_actions_or_meter() -> None:
    d, _ = run((unit(),))
    assert d.heating_active is None
    assert "; heating" not in d.text
    d, _ = run(())
    assert d.units == ()
    assert d.heating_active is None
    assert d.text == "no units"


def test_stale_meter_leaves_heating_unknown() -> None:
    d, _ = run((unit(),), power=Reading(200.0, at(10, 59)))
    assert d.heating_active is None


# --- time contract ------------------------------------------------------------------


def test_naive_time_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        run((unit(),), now=NAIVE)
    with pytest.raises(ValueError, match="timezone-aware"):
        run((replace(unit(), target=Reading(25.0, NAIVE)),))
    with pytest.raises(ValueError, match="timezone-aware"):
        run((unit(),), power=Reading(200.0, NAIVE))


def test_input_state_is_not_changed_and_the_overall_text() -> None:
    state = HvacState({"unit_1": at(5, 0)})  # 7 h old: notifies again
    d, s = run((unit(), unit("unit_2", target=22.0, action="heating")), state)
    assert state.notified == {"unit_1": at(5, 0)}
    assert s.notified == {"unit_1": NOON}
    assert (
        d.text
        == "unit_1: target 25 °C above the cap 24 °C; unit_2: target within the cap; heating on"
    )
