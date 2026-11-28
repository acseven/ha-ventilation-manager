"""Synthetic inputs for engine tests. Values and times only; room names are generic."""

import math
from datetime import UTC, datetime

from custom_components.ventilation_manager.engine.decide import decide
from custom_components.ventilation_manager.engine.model import (
    Climate,
    Config,
    Decision,
    Inputs,
    Reading,
    Speed,
    State,
)

DAY = datetime(2026, 1, 15, tzinfo=UTC)
INSIDE_C = 19.0
OUTSIDE_C = 14.0
DRY_ROOMS = ("bedroom_1", "bedroom_2", "living")


def at(hh: int, mm: int = 0) -> datetime:
    return DAY.replace(hour=hh, minute=mm)


def rh_for(ah: float, temp_c: float) -> float:
    """Inverse of `absolute_humidity`: RH (%) giving `ah` g/m³ at `temp_c`."""
    sat = 6.112 * math.exp(17.67 * temp_c / (temp_c + 243.5))
    return ah * (temp_c + 273.15) / 216.74 / sat * 100


def climate(ah: float | None, temp_c: float, now: datetime) -> Climate:
    if ah is None:
        return Climate()
    return Climate(Reading(rh_for(ah, temp_c), now), Reading(temp_c, now))


def inputs(
    now: datetime,
    *,
    unit: Speed | None = Speed.MEDIUM,
    wc_up: float | None = 0.0,
    kitchen_up: float | None = 0.0,
    house_ah: float = 9.0,
    indoor_temp: float | None = INSIDE_C,
    outside: float | None = 9.0,
    weather: float | None = None,
    dry_zone: float | None = None,
    fault: bool = False,
    changed_at: datetime | None = None,
) -> Inputs:
    """Build inputs.

    `house_ah` sets the house mean RH so that, at `INSIDE_C`, inside is `house_ah` g/m³.
    `wc_up` / `kitchen_up` put that room this many points above the dry rooms (None: silent).
    `dry_zone` is the dry-zone mean RH input (None: unavailable).
    `outside` (unit sensors) and `weather` are absolute humidity in g/m³.
    """
    mean = rh_for(house_ah, INSIDE_C)
    dry = mean - ((wc_up or 0.0) + (kitchen_up or 0.0)) / 5
    rooms = {name: Reading(dry, now) for name in DRY_ROOMS}
    rooms["wc"] = Reading(None if wc_up is None else dry + wc_up, now)
    rooms["kitchen"] = Reading(None if kitchen_up is None else dry + kitchen_up, now)
    return Inputs(
        now=now,
        unit_speed=Reading(unit, now),
        unit_speed_changed_at=changed_at,
        unit_fault=Reading(fault, now),
        rooms=rooms,
        dry_zone=Reading(dry_zone, now),
        indoor_temp=Reading(indoor_temp, now),
        outdoor_unit=climate(outside, OUTSIDE_C, now),
        outdoor_weather=climate(weather, OUTSIDE_C, now),
    )


def run(
    steps: list[Inputs], state: State | None = None, cfg: Config | None = None
) -> tuple[Decision, State]:
    """Feed `steps` in order; return the last decision and state."""
    state = state or State()
    cfg = cfg or Config()
    decision = None
    for inp in steps:
        decision, state = decide(cfg, inp, state)
    assert decision is not None
    return decision, state
