"""Decision engine: one function picks the fan speed with explicit priorities.

Priorities, highest first: manual > safety > wet-room peak boost > house-humidity boost >
schedule > base. An away or party occupancy replaces the schedule and base (same priority as
the schedule). Pure function of (config, inputs, state); time comes only from `inputs.now`.
All datetimes must be timezone-aware; durations are computed in UTC, daily windows in
`Config.tz`.
"""

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from statistics import fmean

from .model import (
    TICK,
    Baseline,
    BoostKind,
    Climate,
    Config,
    Decision,
    Inputs,
    Occupancy,
    Priority,
    Reading,
    Speed,
    State,
    at_least,
)
from .psychro import absolute_humidity


@dataclass(frozen=True, slots=True)
class _Note:
    text: str = ""
    stale: bool = False  # the branch holds on unavailable input: send nothing


def decide(cfg: Config, inp: Inputs, state: State) -> tuple[Decision, State]:
    """Return the decision for `inp.now` and the new state to persist."""
    inp, state = _inputs_utc(inp), _state_utc(state)
    now = inp.now
    unit = inp.unit_speed.fresh(now, cfg.age("unit_speed"))
    fault = bool(inp.unit_fault.fresh(now, cfg.age("unit_fault")))
    manual = _manual_hold(cfg, inp, state, unit)
    held = (
        None if manual is None and not fault and unit is not None else "unit unavailable or manual"
    )

    mean, excess, fresh = _rooms(cfg, inp)
    state, settle, settling = _settle(cfg, now, state, fresh)
    state, peak = _update_peak(cfg, now, state, excess, held, settling, settle)
    # Before house: an arrival ends the away quiet-hours exemption at once (R30).
    state = _update_arrival(cfg, inp, state)
    state, house = _update_house(cfg, inp, state, mean, held or settle)
    state, party = _update_party(cfg, inp, state)
    state, pre = _update_pre_purge(
        cfg, inp, state, mean, manual is None and not fault, unit, held or settle
    )
    if house.text and (missing := set(inp.rooms) - fresh):
        n = len(fresh)
        what = f"house mean of {n} rooms" if mean is not None else f"{n} rooms fresh"
        house = replace(house, text=f"{house.text}; {what}, {_names(missing)} missing")
    decision = _choose(
        cfg, now, state, manual, fault, peak, house, party, pre, inp.occupancy, inp.occupancy_source
    )
    return _command(cfg, now, unit, state, decision)


# --- time contract -------------------------------------------------------------------


def _utc[D: (datetime, datetime | None)](dt: D, name: str) -> D:
    if dt is None:
        return dt
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime, got naive {dt!r}")
    return dt.astimezone(UTC)


def _reading_utc[T](r: Reading[T], name: str) -> Reading[T]:
    return replace(r, seen=_utc(r.seen, f"{name}.seen"))


def _climate_utc(c: Climate, name: str) -> Climate:
    return Climate(_reading_utc(c.rh, f"{name}.rh"), _reading_utc(c.temp, f"{name}.temp"))


def _inputs_utc(inp: Inputs) -> Inputs:
    return replace(
        inp,
        now=_utc(inp.now, "now"),
        unit_speed=_reading_utc(inp.unit_speed, "unit_speed"),
        unit_speed_changed_at=_utc(inp.unit_speed_changed_at, "unit_speed_changed_at"),
        unit_fault=_reading_utc(inp.unit_fault, "unit_fault"),
        rooms={n: _reading_utc(r, f"rooms[{n}]") for n, r in inp.rooms.items()},
        dry_zone=_reading_utc(inp.dry_zone, "dry_zone"),
        indoor_temp=_reading_utc(inp.indoor_temp, "indoor_temp"),
        outdoor_unit=_climate_utc(inp.outdoor_unit, "outdoor_unit"),
        outdoor_weather=_climate_utc(inp.outdoor_weather, "outdoor_weather"),
        co2=_reading_utc(inp.co2, "co2"),
        arrival_at=_utc(inp.arrival_at, "arrival_at"),
    )


_STATE_TIMES = (
    "boost_started",
    "peak_off_since",
    "house_high_since",
    "house_high_off_since",
    "house_above_since",
    "source_switched_at",
    "manual_until",
    "last_command_at",
    "mean_rooms_changed_at",
    "bypass_since",
    "bypass_changed_at",
    "bypass_switched_at",
    "away_since",
    "arrival_latched_at",
    "pre_purge_last",
)


def _state_utc(state: State) -> State:
    return replace(state, **{f: _utc(getattr(state, f), f"state.{f}") for f in _STATE_TIMES})


def _hm(cfg: Config, dt: datetime) -> str:
    return f"{dt.astimezone(cfg.tz):%H:%M}"


def _minutes(td: timedelta) -> int:
    return int(td.total_seconds() // 60)


# --- manual and recent external change -----------------------------------------------


def _manual_hold(cfg: Config, inp: Inputs, state: State, unit: Speed | None) -> Decision | None:
    now = inp.now
    if state.manual_until and now < state.manual_until:
        reason = f"manual until {_hm(cfg, state.manual_until)}"
        return Decision(None, None, reason, Priority.MANUAL, state.manual_until)
    changed = inp.unit_speed_changed_at
    if (
        unit is not None
        and state.last_command is not None
        and unit != state.last_command
        and changed is not None
        # A report that still shows the old speed (radio lag) changed before our command.
        and (state.last_command_at is None or changed > state.last_command_at)
        and now - changed < cfg.recent_change
        and not _late_ack(cfg, now, state, unit)
    ):
        reason = f"hold: speed changed outside the engine at {_hm(cfg, changed)}"
        return Decision(None, None, reason, Priority.MANUAL, changed + cfg.recent_change)
    return None


def _late_ack(cfg: Config, now: datetime, state: State, unit: Speed) -> bool:
    """A late report of our previous command, while the latest one is still settling."""
    sent = state.last_command_at
    return unit == state.prev_command and sent is not None and now - sent < cfg.command_settle


# --- rooms: house mean and wet-room excess -------------------------------------------


def _settle(
    cfg: Config, now: datetime, state: State, fresh: frozenset[str]
) -> tuple[State, str | None, frozenset[str]]:
    """Restart guard. When the set of rooms in the house mean changes, the mean jumps:
    for `set_settle` no house boost starts, and on the house-mean baseline the wet rooms
    that did not join or leave neither latch on nor start (their baseline moved). A room
    that joined or left keeps its own decision. Returns the state, the house hold text,
    and the wet rooms held.
    """
    changed_at, changed = state.mean_rooms_changed_at, state.mean_rooms_changed
    if state.mean_rooms is not None and fresh != state.mean_rooms:
        still = changed_at is not None and now - changed_at < cfg.set_settle
        changed = (changed if still else frozenset()) | (fresh ^ state.mean_rooms)
        changed_at = now
    state = replace(
        state, mean_rooms=fresh, mean_rooms_changed_at=changed_at, mean_rooms_changed=changed
    )
    if changed_at is None or now - changed_at >= cfg.set_settle:
        return state, None, frozenset()
    text = f"room set changed at {_hm(cfg, changed_at)}, settling {_minutes(cfg.set_settle)} min"
    if cfg.baseline is not Baseline.HOUSE_MEAN:
        return state, text, frozenset()
    return state, text, frozenset(cfg.wet_rooms) - changed


def _rooms(
    cfg: Config, inp: Inputs
) -> tuple[float | None, dict[str, float | None], frozenset[str]]:
    """House mean RH, each wet room's excess over the baseline (pp), and the fresh rooms.

    The house mean uses the fresh rooms, at least `min_rooms`; below that there is no mean,
    and no house or house-mean peak decision. A silent wet room makes no peak decision
    itself; the other rooms still work.
    """
    rh = {n: r.fresh(inp.now, cfg.room_age(n)) for n, r in inp.rooms.items()}
    values = [v for v in rh.values() if v is not None]
    house = fmean(values) if len(values) >= cfg.min_rooms else None
    # A stale dry-zone input never falls back to the house mean: no peak decision.
    base = (
        house
        if cfg.baseline is Baseline.HOUSE_MEAN
        else inp.dry_zone.fresh(inp.now, cfg.age("dry_zone"))
    )
    excess: dict[str, float | None] = {}
    for room in cfg.wet_rooms:
        value = rh.get(room)
        excess[room] = None if value is None or base is None else round(value - base, 1)
    return house, excess, frozenset(n for n, v in rh.items() if v is not None)


# --- wet-room peak boost -------------------------------------------------------------


def _night(cfg: Config, now: datetime) -> bool:
    return cfg.peak_night.contains(now.astimezone(cfg.tz).time())


def peak_speed(cfg: Config, now: datetime, started: datetime) -> Speed:
    """Speed of a running peak boost: high, the night speed inside the night
    window, and boost(max) first for `boost_max_for` when that option is on.
    The speed follows the clock, so a peak that crosses a window edge steps within its cap.
    """
    if _night(cfg, now):
        return cfg.peak_night_speed
    return Speed.BOOST if now - started < cfg.boost_max_for else Speed.HIGH


def _next_edge(cfg: Config, now: datetime) -> datetime:
    """The next start or end of the night window after `now` (local wall clock)."""
    local = now.astimezone(cfg.tz)
    edges = (
        datetime.combine(local.date() + timedelta(days=d), t, tzinfo=cfg.tz)
        for d in (0, 1)
        for t in (cfg.peak_night.start, cfg.peak_night.end)
    )
    return min((e for e in edges if e > local), default=now + timedelta(days=1))


def _names(rooms: set[str] | frozenset[str]) -> str:
    return ", ".join(sorted(rooms))


def _update_peak(
    cfg: Config,
    now: datetime,
    state: State,
    excess: dict[str, float | None],
    held: str | None,
    settling: frozenset[str] = frozenset(),
    settle: str | None = None,
) -> tuple[State, _Note]:
    # A room dropped from the config must not leave a phantom peak in the persisted state.
    rooms = frozenset(cfg.wet_rooms)
    state = replace(
        state,
        peak_on=state.peak_on & rooms,
        peak_rooms=state.peak_rooms & rooms,
        peak_spent=state.peak_spent & rooms,
    )
    on = set(state.peak_on)
    waiting = set()  # over the on threshold, but its baseline is settling
    for room, rule in cfg.wet_rooms.items():
        x = excess[room]
        if x is not None and x > rule.on_above:
            if room in settling:
                waiting.add(room)
            else:
                on.add(room)
        elif x is not None and x < rule.off_below:
            on.discard(room)
    unknown = {r for r, x in excess.items() if x is None}
    fresh_on = on - unknown
    fresh_off = set(cfg.wet_rooms) - on - unknown
    # A spent room is released only when it is seen off: a radio gap cannot reset the cap,
    # and a silent room stays spent without blocking the other rooms.
    spent = state.peak_spent - fresh_off
    state = replace(state, peak_on=frozenset(on), peak_spent=frozenset(spent))

    over = f"over {cfg.baseline}"

    if state.boost_kind is BoostKind.PEAK:
        assert state.boost_started is not None
        session = state.peak_rooms | (fresh_on - spent - settling)
        ended = replace(
            state, boost_kind=None, boost_started=None, peak_rooms=frozenset(), peak_off_since=None
        )
        if now - state.boost_started >= cfg.boost_total_for:
            ended = replace(ended, peak_spent=frozenset(spent | (session - fresh_off)))
            return ended, _Note(f"peak boost ended: {_minutes(cfg.boost_total_for)} min limit")
        state = replace(state, peak_rooms=frozenset(session))
        if session & fresh_on:
            return replace(state, peak_off_since=None), _Note(
                f"peak: {_names(session & fresh_on)} {over}"
            )
        if session & unknown:
            # The end debounce needs the rooms seen off; a gap restarts it.
            text = f"hold: wet-room or {cfg.baseline} input unavailable, peak boost kept"
            return replace(state, peak_off_since=None), _Note(text, stale=True)
        off_since = state.peak_off_since or now
        if now - off_since >= cfg.peak_end_after:
            return ended, _Note("peak cleared")
        text = (
            f"peak off since {_hm(cfg, off_since)}, ends after {_minutes(cfg.peak_end_after)} min"
        )
        return replace(state, peak_off_since=off_since), _Note(text)

    startable = fresh_on - spent - settling
    if startable and held is None:
        started = replace(
            state,
            boost_kind=BoostKind.PEAK,
            boost_started=now,
            peak_rooms=frozenset(startable),
            peak_off_since=None,
        )
        return started, _Note(f"peak: {_names(startable)} {over}")
    if startable:
        return state, _Note(f"peak: {_names(startable)}, start held ({held})")
    if (waiting or fresh_on & settling) and settle:
        return state, _Note(
            f"peak: {_names(waiting | (fresh_on & settling))}, start held ({settle})"
        )
    if fresh_on - settling:
        return state, _Note(
            f"peak: {_names(fresh_on - settling)}, boost limit reached, waiting for it to clear"
        )
    if unknown:
        return state, _Note(
            f"peak: no decision for {_names(unknown)}, {cfg.baseline} or room unavailable"
        )
    return state, _Note()


# --- house-humidity boost ------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Abs:
    inside: float
    outside: float
    source: str

    @property
    def delta(self) -> float:
        # ponytail: 0.01 g/m³ resolution, far below sensor accuracy; makes thresholds exact.
        return round(self.inside - self.outside, 2)

    def text(self) -> str:
        cmp = "<" if self.delta > 0 else "≥"
        return (
            f"(outside {self.outside:.1f} {cmp} inside {self.inside:.1f}), "
            f"outdoor source: {self.source}"
        )


def _abs(cfg: Config, now: datetime, place: Climate, name: str) -> float | None:
    age = cfg.age(name)
    rh, temp = place.rh.fresh(now, age), place.temp.fresh(now, age)
    return None if rh is None or temp is None else absolute_humidity(rh, temp)


def _house_gaps(
    cfg: Config, inp: Inputs, mean: float | None, outside: float | None, quiet: bool
) -> str:
    """Why the house branch has no Δ: the missing inputs, and quiet hours."""
    now, places = (
        inp.now,
        (("outdoor_unit", inp.outdoor_unit), ("outdoor_weather", inp.outdoor_weather)),
    )
    rh = any(c.rh.fresh(now, cfg.age(n)) is not None for n, c in places)
    temp = any(c.temp.fresh(now, cfg.age(n)) is not None for n, c in places)
    gaps = [
        "no house mean" if mean is None else "",
        "no outdoor RH" if not rh else "",
        "no outdoor T" if not temp else "",
        "no outdoor RH and T on one source" if rh and temp and outside is None else "",
        "no indoor T" if inp.indoor_temp.fresh(now, cfg.age("indoor_temp")) is None else "",
        "quiet hours" if quiet else "",
    ]
    return ", ".join(g for g in gaps if g)


def _update_house(
    cfg: Config, inp: Inputs, state: State, mean: float | None, held: str | None
) -> tuple[State, _Note]:
    """House boost start, hold and stop. Quiet hours do not apply while away (R30)."""
    now = inp.now

    # House high: hysteresis on the house mean RH. A gap restarts the "high since" timer.
    high, since, off_since = state.house_high, state.house_high_since, state.house_high_off_since
    if mean is None:
        since = None
    else:
        if mean > cfg.house_high_on_above:
            high = True
        elif mean < cfg.house_high_off_below:
            high = False
        since, off_since = ((since or now), None) if high else (None, (off_since or now))

    temp = inp.indoor_temp.fresh(now, cfg.age("indoor_temp"))
    inside = None if mean is None or temp is None else absolute_humidity(mean, temp)
    outside, source = _abs(cfg, now, inp.outdoor_unit, "outdoor_unit"), "unit"
    if outside is None:
        outside, source = _abs(cfg, now, inp.outdoor_weather, "outdoor_weather"), "weather"

    # A source switch restarts the start confirmation and opens a grace period for stops.
    above, switched_at = state.house_above_since, state.source_switched_at
    if outside is not None and state.outdoor_source not in (None, source):
        switched_at, above = now, None
    ah = None if inside is None or outside is None else _Abs(inside, outside, source)
    # Δ > start must hold continuously; a gap (unavailable input) restarts the timer.
    above = None if ah is None or ah.delta <= cfg.house_start_delta else (above or now)

    state = replace(
        state,
        house_high=high,
        house_high_since=since,
        house_high_off_since=off_since,
        house_above_since=above,
        outdoor_source=source if outside is not None else state.outdoor_source,
        source_switched_at=switched_at,
    )

    away = inp.occupancy is Occupancy.AWAY and state.arrival_latched_at is None
    quiet = not away and cfg.quiet_hours.contains(now.astimezone(cfg.tz).time())
    stop = replace(state, boost_kind=None, boost_started=None)
    hold_d, start_d = f"{cfg.house_hold_delta:.1f}", f"{cfg.house_start_delta:.1f}"

    if state.boost_kind is BoostKind.HOUSE:
        if quiet:
            delta = f", Δ {ah.delta:.1f} g/m³ {ah.text()}" if ah else ""
            return stop, _Note(f"quiet hours: house boost stopped{delta}")
        if ah is None:
            text = "hold: house or outdoor input unavailable, house boost kept, nothing sent"
            return state, _Note(text, stale=True)
        if not high and off_since and now - off_since >= cfg.house_end_after:
            return stop, _Note(
                f"stop: house humidity below {cfg.house_high_off_below:.0f} % for "
                f"{_minutes(cfg.house_end_after)} min, Δ {ah.delta:.1f} g/m³ {ah.text()}"
            )
        if ah.delta > cfg.house_hold_delta:
            text = f"hold: Δ {ah.delta:.1f} g/m³ > {hold_d} {ah.text()}"
            if not high and off_since:
                text += (
                    f"; house humidity not high since {_hm(cfg, off_since)}, "
                    f"ends after {_minutes(cfg.house_end_after)} min"
                )
            return state, _Note(text)
        if switched_at and now - switched_at < cfg.house_confirm:
            return state, _Note(
                f"hold: Δ {ah.delta:.1f} g/m³ ≤ {hold_d} after outdoor source switch at "
                f"{_hm(cfg, switched_at)}, not yet confirmed {ah.text()}"
            )
        return stop, _Note(f"stop: Δ {ah.delta:.1f} g/m³ ≤ {hold_d} {ah.text()}")

    if ah is None:
        return state, _Note(
            f"house: input unavailable ({_house_gaps(cfg, inp, mean, outside, quiet)})"
        )
    if above is None:
        return state, _Note(f"no start: Δ {ah.delta:.1f} g/m³ ≤ {start_d} {ah.text()}")
    confirm = _minutes(cfg.house_confirm)
    if now - above < cfg.house_confirm:
        return state, _Note(
            f"waiting: Δ {ah.delta:.1f} g/m³ > {start_d} since {_hm(cfg, above)}, "
            f"needs {confirm} min {ah.text()}"
        )
    if since is None:
        return state, _Note(
            f"no start: house humidity {mean:.1f} % not high "
            f"(on above {cfg.house_high_on_above:.0f} %), Δ {ah.delta:.1f} g/m³ {ah.text()}"
        )
    if now - since < cfg.house_confirm:
        return state, _Note(
            f"waiting: house humidity high since {_hm(cfg, since)}, needs {confirm} min, "
            f"Δ {ah.delta:.1f} g/m³ {ah.text()}"
        )
    if quiet:
        return state, _Note(f"quiet hours: house boost blocked, Δ {ah.delta:.1f} g/m³ {ah.text()}")
    if state.boost_kind is BoostKind.PEAK:
        return state, _Note(f"house would start, peak boost runs, Δ {ah.delta:.1f} g/m³")
    if held is not None:
        return state, _Note(f"house would start, start held ({held})")
    started = replace(state, boost_kind=BoostKind.HOUSE, boost_started=now)
    return started, _Note(f"start: Δ {ah.delta:.1f} g/m³ > {start_d} for {confirm} min {ah.text()}")


# --- party CO2 guard ----------------------------------------------------------------


def _update_party(cfg: Config, inp: Inputs, state: State) -> tuple[State, _Note]:
    """Party CO2 guard: on above `co2_on`, off below `co2_off`; off at night and outside party."""
    if inp.occupancy is not Occupancy.PARTY or _night(cfg, inp.now):
        return replace(state, party_high=False), _Note()
    co2 = inp.co2.fresh(inp.now, cfg.age("co2"))
    if co2 is None:
        return state, _Note("co2 unavailable", stale=state.party_high)
    high = co2 > cfg.co2_on or (state.party_high and co2 >= cfg.co2_off)
    text = f"co2 {co2:.0f} ppm"
    if high:
        above = co2 > cfg.co2_on
        text += f" > {cfg.co2_on:.0f}, high" if above else f", high until < {cfg.co2_off:.0f}"
    return replace(state, party_high=high), _Note(text)


# --- arrival: away episode and latch ------------------------------------------------


def _update_arrival(cfg: Config, inp: Inputs, state: State) -> State:
    """Track the away episode and latch the first arrival in it."""
    now = inp.now
    away = inp.occupancy is Occupancy.AWAY
    if away and not state.away_active:
        state = replace(state, away_active=True, away_since=now, arrival_latched_at=None)
    elif not away and state.away_active:
        state = replace(state, away_active=False)
    at = inp.arrival_at
    if (
        state.arrival_latched_at is None
        and at is not None
        and state.away_since is not None
        and state.away_since <= at <= now
    ):
        state = replace(state, arrival_latched_at=at)
    return state


# --- pre-purge on the last away day ---------------------------------------------------


def _update_pre_purge(
    cfg: Config,
    inp: Inputs,
    state: State,
    mean: float | None,
    free: bool,
    unit: Speed | None,
    settle: str | None,
) -> tuple[State, _Note]:
    """Run the pre-purge while away on the last away day, in its window, with Δ above the
    house hold value, within the daily budget. `free`: no manual hold or safety. A boost,
    an arrival latch, a stale input or an unavailable unit stops it. Run time counts the
    interval up to each decision that follows a running one (capped at `TICK`), except
    while the unit is unavailable (nothing was sent). `settle` holds a start, not a run."""
    now = inp.now
    local = now.astimezone(cfg.tz)
    used, last = state.pre_purge_used_s, state.pre_purge_last
    if state.pre_purge_day != local.date():
        used, last = 0.0, None
    running = last is not None
    if last is not None and unit is not None:
        used += min(now - last, TICK).total_seconds()
    state = replace(state, pre_purge_day=local.date(), pre_purge_used_s=used, pre_purge_last=None)
    if (
        not free
        or unit is None
        or state.boost_kind is not None
        or inp.occupancy is not Occupancy.AWAY
        or state.arrival_latched_at is not None
        or inp.last_away_day != local.date()
        or not cfg.pre_purge_start <= local.time() < cfg.pre_purge_end
        or (settle and not running)
    ):
        return state, _Note()
    temp = inp.indoor_temp.fresh(now, cfg.age("indoor_temp"))
    outside = _abs(cfg, now, inp.outdoor_unit, "outdoor_unit")
    if outside is None:
        outside = _abs(cfg, now, inp.outdoor_weather, "outdoor_weather")
    if mean is None or temp is None or outside is None:
        return state, _Note()
    delta = round(absolute_humidity(mean, temp) - outside, 2)
    left = cfg.pre_purge_for.total_seconds() - used
    if delta <= cfg.house_hold_delta or left <= 0:
        return state, _Note()
    text = f"pre-purge: Δ {delta:.1f} g/m³, {int(left // 60)} min left today"
    return replace(state, pre_purge_last=now), _Note(text)


# --- priority choice and command -----------------------------------------------------


def _choose(
    cfg: Config,
    now: datetime,
    state: State,
    manual: Decision | None,
    fault: bool,
    peak: _Note,
    house: _Note,
    party: _Note,
    pre: _Note,
    occupancy: Occupancy,
    source: str,
) -> Decision:
    if manual is not None:
        return replace(manual, reason=manual.reason + _underneath(cfg, now, state))
    if fault:
        return Decision(None, None, "safety: unit reports defrost or fault", Priority.SAFETY)

    if state.boost_kind is BoostKind.PEAK:
        assert state.boost_started is not None
        raw = peak_speed(cfg, now, state.boost_started)
        speed = at_least(raw, cfg.base_speed)
        end = state.boost_started + cfg.boost_total_for
        if raw is Speed.BOOST:
            end = state.boost_started + cfg.boost_max_for
        end = min(end, _next_edge(cfg, now)).astimezone(UTC)
        text = f"{peak.text}; night: {speed}" if _night(cfg, now) else peak.text
        if peak.stale:
            # The speed steps are time-based: they apply during the hold too. `_command`
            # sends nothing when the unit already runs it, and retries a lost step.
            return Decision(speed, speed, f"{text}, speed {speed}", Priority.PEAK, end)
        return Decision(speed, speed, text, Priority.PEAK, end)
    if state.boost_kind is BoostKind.HOUSE:
        if house.stale:
            return Decision(None, None, house.text, Priority.HOUSE)
        speed = at_least(cfg.house_speed, cfg.base_speed)
        return Decision(speed, speed, house.text, Priority.HOUSE)

    notes = "; ".join(n.text for n in (peak, house) if n.text)
    suffix = f"; {notes}" if notes else ""
    if pre.text:
        speed = at_least(cfg.pre_purge_speed, cfg.base_speed)
        return Decision(speed, speed, pre.text + suffix, Priority.SCHEDULE)
    local = now.astimezone(cfg.tz).time()
    arrived = state.arrival_latched_at
    if arrived is not None and occupancy is not Occupancy.PARTY:
        end = arrived + cfg.arrival_purge_for
        if now < end:
            left = _minutes(end - now)
            reason = f"arrival: purge {left} min left (flag {_hm(cfg, arrived)}){suffix}"
            speed = at_least(cfg.arrival_purge_speed, cfg.base_speed)
            return Decision(speed, speed, reason, Priority.SCHEDULE)
        if occupancy is Occupancy.AWAY:
            occupancy = Occupancy.NORMAL  # arrived: away no longer lowers the base
    if occupancy is not Occupancy.NORMAL:
        what = f"{occupancy.value} ({source})" if source else occupancy.value
        if occupancy is Occupancy.PARTY:
            if party.stale:
                return Decision(None, None, f"{what}: {party.text}; hold", Priority.SCHEDULE)
            speed = cfg.party_high_speed if state.party_high else cfg.party_speed
            note = f": {party.text}" if party.text else ""
            return Decision(speed, speed, f"{what}{note}{suffix}", Priority.SCHEDULE)
        speed = cfg.away_speed
        return Decision(speed, speed, f"{what}{suffix}", Priority.SCHEDULE)
    for slot in cfg.schedule:
        if slot.window.contains(local):
            reason = f"schedule: {slot.name}{suffix}"
            return Decision(slot.speed, slot.speed, reason, Priority.SCHEDULE)
    return Decision(cfg.base_speed, cfg.base_speed, f"base{suffix}", Priority.BASE)


def _underneath(cfg: Config, now: datetime, state: State) -> str:
    """Say what a manual hold overrides, so lost boost time is visible in the reason."""
    if state.boost_kind is BoostKind.PEAK:
        assert state.boost_started is not None
        if peak_speed(cfg, now, state.boost_started) is Speed.BOOST:
            end = _hm(cfg, state.boost_started + cfg.boost_max_for)
            return f"; peak boost runs underneath, its boost(max) phase ends {end}"
        end = _hm(cfg, state.boost_started + cfg.boost_total_for)
        return f"; peak boost runs underneath until {end}"
    if state.boost_kind is BoostKind.HOUSE:
        return "; house boost runs underneath"
    return ""


def _command(
    cfg: Config, now: datetime, unit: Speed | None, state: State, d: Decision
) -> tuple[Decision, State]:
    """Turn the wanted speed into a command. Never command on stale or unavailable state."""
    if d.target is None:
        return d, state
    if unit is None:
        reason = f"hold: unit unavailable, wants {d.target} ({d.reason})"
        return replace(d, speed=None, reason=reason), state
    sent = state.last_command_at
    if unit == d.target:
        if state.last_command not in (None, d.target) and sent and now - sent < cfg.command_settle:
            # The target moved back to the unit's speed before it confirmed our last
            # command: keep that command, so a late report of it is not a manual change
            # and the engine sends the target again when it arrives.
            return replace(d, speed=None), state
        return replace(d, speed=None), replace(state, last_command=d.target)
    if state.last_command == d.target and sent and now - sent < cfg.command_settle:
        reason = f"{d.reason}; sent {d.target} at {_hm(cfg, sent)}, waiting for the unit"
        return replace(d, speed=None, reason=reason), state
    return d, replace(
        state,
        last_command=d.target,
        last_command_at=now,
        prev_command=state.last_command,
    )
