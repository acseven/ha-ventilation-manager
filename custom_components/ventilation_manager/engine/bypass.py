"""Bypass decision: the second engine output (plan section 5, founder Q37).

The engine opens the bypass for free cooling and releases it to Auto; it never forces it
closed. Summer and winter come from the temperatures, not the calendar. Pure function of
(config, inputs, state), like `decide`; time comes only from `inputs.now`.
"""

from dataclasses import replace
from datetime import datetime

from .decide import _hm, _inputs_utc, _minutes, _state_utc
from .model import Bypass, BypassConfig, BypassDecision, Config, Inputs, State


def decide_bypass(cfg: Config, inp: Inputs, state: State) -> tuple[BypassDecision, State]:
    """Return the bypass decision for `inp.now` and the new state. `cfg.bypass` must be set."""
    b = cfg.bypass
    assert b is not None
    inp, state = _inputs_utc(inp), _state_utc(state)
    now = inp.now
    current = Bypass.OPEN if state.bypass_open else Bypass.AUTO

    if state.manual_until and now < state.manual_until:
        return BypassDecision(None, None, f"bypass: manual until {_hm(cfg, state.manual_until)}"), (
            replace(state, bypass_since=None)
        )
    # Stale input: hold, send nothing. A gap restarts the open confirmation.
    if inp.unit_speed.fresh(now, cfg.age("unit_speed")) is None:
        return _hold(state, "unit unavailable")

    changed = state.bypass_changed_at
    limited = changed is not None and now - changed < cfg.recent_change
    # Daily safety net: a bypass the engine opened before today's release time goes to Auto,
    # also when the temperatures are stale. The unit must be fresh (checked above), and the
    # 30-min change limit applies (an open at 06:59 is released at 07:29).
    local = now.astimezone(cfg.tz)
    release = datetime.combine(local.date(), b.release_at, tzinfo=cfg.tz)
    opened_before = changed is not None and changed < release <= now
    if b.daily_release and state.bypass_open and opened_before and not limited:
        return _change(state, now, False, f"daily release at {b.release_at:%H:%M}")

    t_in = inp.indoor_temp.fresh(now, cfg.age("indoor_temp"))
    t_out, source = inp.outdoor_unit.temp.fresh(now, cfg.age("outdoor_unit")), "unit"
    if t_out is None:
        t_out, source = inp.outdoor_weather.temp.fresh(now, cfg.age("outdoor_weather")), "weather"
    if t_in is None or t_out is None:
        gaps = ["no indoor T" if t_in is None else "", "no outdoor T" if t_out is None else ""]
        return _hold(state, ", ".join(g for g in gaps if g))

    # A source switch restarts the open confirmation and holds a release that depends on the
    # outdoor value for `confirm` (the same rule as the house boost).
    since, switched_at = state.bypass_since, state.bypass_switched_at
    if state.bypass_source not in (None, source):
        since, switched_at = None, now
    delta = round(t_in - t_out, 1)
    values = f"in {t_in:.1f}, out {t_out:.1f} ({source}, Δ {delta:.1f})"
    opens = t_in >= b.setpoint and delta >= b.margin and t_out >= b.min_outdoor
    since = (since or now) if opens else None
    state = replace(state, bypass_since=since, bypass_source=source, bypass_switched_at=switched_at)
    limit = (
        f", last change at {_hm(cfg, changed)}, waits {_minutes(cfg.recent_change)} min"
        if changed is not None
        else ""
    )

    if not state.bypass_open:
        if not opens:
            return BypassDecision(
                None, current, f"bypass auto: {_why_not(b, t_in, t_out, delta)}, {values}"
            ), state
        assert since is not None
        if now - since < b.confirm:
            wait = f"open since {_hm(cfg, since)}, needs {_minutes(b.confirm)} min"
            text = f"bypass auto: {wait}, {values}"
            return BypassDecision(None, current, text), state
        if limited:
            return BypassDecision(None, current, f"bypass auto: would open{limit}, {values}"), state
        text = (
            f"in {t_in:.1f} ≥ {b.setpoint:.1f}, out {t_out:.1f} ({source}, "
            f"Δ {delta:.1f} ≥ {b.margin:.1f}), out ≥ {b.min_outdoor:.1f}"
        )
        return _change(state, now, True, text)

    h = b.hysteresis
    grace = switched_at is not None and now - switched_at < b.confirm
    releases = [
        f"in {t_in:.1f} ≤ {b.setpoint - h:.1f}" if t_in <= b.setpoint - h else "",
        f"Δ {delta:.1f} < {b.margin - h:.1f}" if not grace and delta < b.margin - h else "",
        f"out {t_out:.1f} < {b.min_outdoor - h:.1f}"
        if not grace and t_out < b.min_outdoor - h
        else "",
    ]
    if not (why := ", ".join(r for r in releases if r)):
        note = (
            f", outdoor source switch at {_hm(cfg, switched_at)}" if grace and switched_at else ""
        )
        return BypassDecision(None, current, f"bypass open: hold, {values}{note}"), state
    if limited:
        return BypassDecision(None, current, f"bypass open: would release ({why}){limit}"), state
    return _change(state, now, False, f"{why}, {values}")


def _why_not(b: BypassConfig, t_in: float, t_out: float, delta: float) -> str:
    if t_in < b.setpoint:
        return f"in {t_in:.1f} < {b.setpoint:.1f}"
    if delta < b.margin:
        return f"Δ {delta:.1f} < {b.margin:.1f}"
    return f"out {t_out:.1f} < {b.min_outdoor:.1f}"


def _hold(state: State, why: str) -> tuple[BypassDecision, State]:
    return BypassDecision(None, None, f"bypass hold: {why}, nothing sent"), replace(
        state, bypass_since=None
    )


def _change(state: State, now: datetime, open_: bool, why: str) -> tuple[BypassDecision, State]:
    """A new target, sent once. ponytail: no retry and no ack check; the position sensor
    shows the result (slice 7 decides if a lost command needs a retry)."""
    target = Bypass.OPEN if open_ else Bypass.AUTO
    state = replace(state, bypass_open=open_, bypass_changed_at=now, bypass_since=None)
    return BypassDecision(target, target, f"bypass {target}: {why}"), state
