"""Presence inputs of the occupancy modes: tracker freshness (the stale rule), the away clock,
calendar mode and the last away day. Pure Python, no Home Assistant imports: the HA layer reads
the entities and builds these objects. Time contract as in the engine: every datetime is
timezone-aware; daily rules use the given zone.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
from enum import StrEnum

from .model import Occupancy


class TrackerKind(StrEnum):
    """Where a presence tracker's freshness signal comes from."""

    OWNTRACKS = "owntracks"
    COMPANION = "companion"
    OTHER = "other"


class TrackerState(StrEnum):
    """A tracker is trusted only while it is fresh: stale, unknown and unavailable are all
    `UNKNOWN`, so a silent phone neither keeps the home nor helps to set away."""

    HOME = "home"
    NOT_HOME = "not_home"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class Tracker:
    kind: TrackerKind
    state: str | None  # the entity state; None: no entity
    signal: datetime | None  # freshness signal: OwnTracks fix time, else the last report


DEFAULT_TRACKER_AGE = timedelta(hours=4)
PRESENCE_DELAY = timedelta(hours=6)


def _aware(dt: datetime, name: str) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime, got naive {dt!r}")
    return dt


def tracker_state(
    t: Tracker, now: datetime, max_age: Mapping[TrackerKind, timedelta] | None = None
) -> TrackerState:
    """Fresh `home` / `not_home`, else `UNKNOWN`: no entity, `unknown` / `unavailable`, no
    freshness signal, or a signal older than the max age of its kind."""
    _aware(now, "now")
    if t.signal is not None:
        _aware(t.signal, "t.signal")
    if t.state in (None, "unknown", "unavailable") or t.signal is None:
        return TrackerState.UNKNOWN
    age = now - t.signal  # a signal later than now (clock skew) counts as age 0
    if age > (max_age or {}).get(t.kind, DEFAULT_TRACKER_AGE):
        return TrackerState.UNKNOWN
    return TrackerState.HOME if t.state == "home" else TrackerState.NOT_HOME


def presence_away(
    trackers: Sequence[Tracker],
    now: datetime,
    out_since: datetime | None,
    max_age: Mapping[TrackerKind, timedelta] | None = None,
    delay: timedelta = PRESENCE_DELAY,
) -> tuple[bool, datetime | None]:
    """`(away, out_since)`: away once every tracker is fresh `not_home` for `delay`, counted
    from `out_since` (set to `now` on the first such call). Anything else (a tracker home or
    unknown, no trackers) is not away and restarts the clock: `(False, None)`."""
    _aware(now, "now")
    if out_since is not None:
        _aware(out_since, "out_since")
    if not trackers or any(
        tracker_state(t, now, max_age) is not TrackerState.NOT_HOME for t in trackers
    ):
        return False, None
    since = out_since or now
    return now - since >= delay, since


@dataclass(frozen=True, slots=True)
class CalEvent:
    start: date | datetime
    end: date | datetime  # all-day: exclusive end (the day AFTER the last day)
    summary: str = ""


def event_active(ev: CalEvent, now: datetime, tz: tzinfo) -> bool:
    """All-day event (two dates): `start <= local date < end`. Timed event (two aware
    datetimes): `start <= now < end`. A date with a datetime is a `ValueError`."""
    _aware(now, "now")
    if isinstance(ev.start, datetime) != isinstance(ev.end, datetime):  # datetime is a date
        raise ValueError("event start and end must be both dates or both datetimes")
    if isinstance(ev.start, datetime):
        return _aware(ev.start, "start") <= now < _aware(ev.end, "end")
    return ev.start <= now.astimezone(tz).date() < ev.end


def calendar_mode(
    travel: Sequence[CalEvent],
    family: Sequence[CalEvent],
    now: datetime,
    tz: tzinfo,
    party_keywords: Sequence[str],
) -> Occupancy | None:
    """`PARTY` when an active family event's summary contains a party keyword
    (case-insensitive; an empty keyword is ignored), else `AWAY` when a travel event is
    active, else `None`. Party wins over away."""
    words = [w.casefold() for w in party_keywords if w]
    if any(
        event_active(ev, now, tz) and any(w in ev.summary.casefold() for w in words)
        for ev in family
    ):
        return Occupancy.PARTY
    if any(event_active(ev, now, tz) for ev in travel):
        return Occupancy.AWAY
    return None


def last_away_day(travel: Sequence[CalEvent], now: datetime, tz: tzinfo) -> date | None:
    """The latest last day among the active travel events, each on its own (no merging):
    an all-day event ends the day before its exclusive `end`; a timed event on the local
    date of its end, the day before when it ends exactly at 00:00 local. `None` when no
    travel event is active."""
    days: list[date] = []
    for ev in travel:
        if not event_active(ev, now, tz):
            continue
        if isinstance(ev.end, datetime):
            end = _aware(ev.end, "end").astimezone(tz)
            last = end.date()
            if end.time() == time(0, 0):
                last -= timedelta(days=1)
            days.append(last)
        else:
            days.append(ev.end - timedelta(days=1))
    return max(days, default=None)
