"""Heating cap notice and heating-active check: the climate part of the engine (stage S1).

Pure Python, no Home Assistant imports: the HA layer reads the entities and builds these
objects, and sends the notices. The cap is notify only: nothing here asks for a command to a
unit (stage S2 is gated). Time contract as in the engine: every datetime is timezone-aware.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .model import Reading

HEAT_MODES = frozenset({"heat"})  # unit modes that count as heating
POWER_LIMIT_W = 50.0  # above this, the HVAC meter means "running"
HVAC_MAX_AGE = timedelta(minutes=60)  # age limit of every input
RENOTIFY = timedelta(hours=6)  # a second notice for the same unit


@dataclass(frozen=True, slots=True)
class HvacConfig:
    """Settings of the cap notice."""

    cap: float | None = 24.0  # °C; None switches the cap check off
    heat_modes: frozenset[str] = HEAT_MODES
    power_limit_w: float = POWER_LIMIT_W
    max_age: timedelta = HVAC_MAX_AGE
    renotify: timedelta = RENOTIFY


@dataclass(frozen=True, slots=True)
class HvacUnit:
    """One HVAC unit, known by its role name."""

    name: str  # a role name, for the reason text
    mode: Reading[str] = Reading()  # the unit's hvac mode: "heat", "cool", "off", ...
    action: Reading[str] = (
        Reading()
    )  # the unit's hvac action: "heating", "idle", ... (often empty today)
    target: Reading[float] = Reading()  # the target temperature, °C


@dataclass(frozen=True, slots=True)
class HvacInputs:
    """What the engine reads for one decision."""

    units: tuple[HvacUnit, ...] = ()
    power_w: Reading[float] = Reading()  # the HVAC power meter, W (one meter for all units)


@dataclass(frozen=True, slots=True)
class HvacState:
    """Engine memory between decisions."""

    notified: Mapping[str, datetime] = field(
        default_factory=dict
    )  # unit name -> time of its last notice


@dataclass(frozen=True, slots=True)
class HvacUnitDecision:
    """The cap notice for one unit. `shadow_target` is shown only; nothing is sent."""

    name: str
    over_cap: bool | None  # None: not known (stale or not heating)
    shadow_target: float | None  # the cap, when over_cap; else None
    notify: bool  # send a notice for this unit now
    text: str


@dataclass(frozen=True, slots=True)
class HvacDecision:
    """Result of one evaluation: a decision per unit, and whether heating runs."""

    units: tuple[HvacUnitDecision, ...]
    heating_active: bool | None  # None: not known
    text: str


def decide_hvac(
    cfg: HvacConfig, inp: HvacInputs, state: HvacState, now: datetime
) -> tuple[HvacDecision, HvacState]:
    """Return the decision for `now` and the new state (a new object; `state` is not changed)."""
    _aware(now, "now")
    _aware(inp.power_w.seen, "power_w.seen")
    for u in inp.units:
        for what, r in (("mode", u.mode), ("action", u.action), ("target", u.target)):
            _aware(r.seen, f"{u.name}.{what}.seen")
    notified = dict(state.notified)  # the old mapping is never changed
    units = tuple(_unit(cfg, u, notified, now) for u in inp.units)
    heating = _heating_active(cfg, inp, now)
    text = "; ".join(d.text for d in units) or "no units"
    if heating is not None:
        text += "; heating on" if heating else "; heating off"
    return HvacDecision(units, heating, text), HvacState(notified)


def _aware(dt: datetime | None, name: str) -> None:
    if dt is not None and (dt.tzinfo is None or dt.utcoffset() is None):
        raise ValueError(f"{name} must be a timezone-aware datetime, got naive {dt!r}")


def _unit(
    cfg: HvacConfig, u: HvacUnit, notified: dict[str, datetime], now: datetime
) -> HvacUnitDecision:
    """The cap rule for one unit. It updates `notified` (the copy) in place."""
    n = u.name
    mode = u.mode.fresh(now, cfg.max_age)
    if mode is None:
        return _hold(n, "unit unknown")
    if cfg.cap is None:
        return _hold(n, "cap off")
    if mode not in cfg.heat_modes:
        notified.pop(n, None)  # the episode ended
        return _hold(n, "not heating")
    target = u.target.fresh(now, cfg.max_age)
    if target is None:
        return _hold(n, "target unknown")
    if target <= cfg.cap:
        notified.pop(n, None)
        return HvacUnitDecision(n, False, None, False, f"{n}: target within the cap")
    last = notified.get(n)
    notify = last is None or now - last >= cfg.renotify
    if notify:
        notified[n] = now
    return HvacUnitDecision(
        n, True, cfg.cap, notify, f"{n}: target {target:g} °C above the cap {cfg.cap:g} °C"
    )


def _hold(name: str, why: str) -> HvacUnitDecision:
    return HvacUnitDecision(name, None, None, False, f"{name}: {why}")


def _heating_active(cfg: HvacConfig, inp: HvacInputs, now: datetime) -> bool | None:
    """True: a unit reports `heating`, or the meter runs while a unit is in a heat mode.
    False: every unit reports an action and none is `heating`, or the fresh meter says off.
    None: not known (no action, no fresh meter). The meter is one for all units: an
    approximation, used because the action attribute is empty today."""
    actions = [u.action.fresh(now, cfg.max_age) for u in inp.units]
    if "heating" in actions:
        return True
    if inp.units and all(a is not None for a in actions):
        return False
    power = inp.power_w.fresh(now, cfg.max_age)
    if power is None:
        return None
    return power > cfg.power_limit_w and any(
        u.mode.fresh(now, cfg.max_age) in cfg.heat_modes for u in inp.units
    )
