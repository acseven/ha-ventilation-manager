"""Pure helpers for the occupancy sources: calendar events, tracker signal, arrival, resolution."""

from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime, tzinfo
from typing import Any

from .engine.model import Occupancy
from .engine.presence import CalEvent


def _cal_time(value: Any, tz: tzinfo) -> date | None:
    """A 10-character string is a date (`YYYY-MM-DD`); anything else a datetime, and a naive
    one gets `tz`. None when the value is not a string or not parseable."""
    if not isinstance(value, str):
        return None
    try:
        if len(value) == 10:
            return date.fromisoformat(value)
        at = datetime.fromisoformat(value)
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=tz)


def parse_events(raw: Iterable[Mapping[str, Any]], tz: tzinfo) -> list[CalEvent]:
    """The events of one calendar as the calendar service returns them (`start`, `end`,
    `summary`). Both times must be dates (all-day) or both datetimes; an item with a missing
    key, an unparseable value or mixed kinds is skipped, not raised."""
    out: list[CalEvent] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        start, end = _cal_time(item.get("start"), tz), _cal_time(item.get("end"), tz)
        if start is None or end is None or isinstance(start, datetime) != isinstance(end, datetime):
            continue
        summary = item.get("summary")
        out.append(CalEvent(start, end, summary if isinstance(summary, str) else ""))
    return out


def epoch_signal(value: Any) -> datetime | None:
    """OwnTracks `update_timestamp` as an aware datetime. HA keeps it as an aware datetime
    (it is an ISO string after a restore); epoch seconds (number or numeric string) also work.
    Anything else, a naive datetime, a bool, out of range: None."""
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else None
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        return datetime.fromtimestamp(float(value), UTC)
    except OverflowError, OSError, ValueError:
        pass
    if isinstance(value, str):
        try:
            at = datetime.fromisoformat(value)
        except ValueError:
            return None
        return at if at.tzinfo is not None else None
    return None


def parse_arrival(value: str | None, tz: tzinfo) -> datetime | None:
    """The arrival flag: the state of an `input_datetime` (date and time), local time without
    a zone, gets `tz`. Empty, `unknown`, `unavailable` or not parseable: None."""
    if not value or value in ("unknown", "unavailable"):
        return None
    try:
        at = datetime.fromisoformat(value)
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=tz)


def resolve(
    party_helper: bool, away_helper: bool, calendar: Occupancy | None, presence_away: bool
) -> tuple[Occupancy, str]:
    """The one occupancy for the engine and its source label. Party wins over away (helper,
    then calendar); away comes from the helper, the calendar, or presence, in that order.
    Presence never gives party and never ends an away another source set."""
    if party_helper:
        return Occupancy.PARTY, "helper"
    if calendar is Occupancy.PARTY:
        return Occupancy.PARTY, "calendar"
    if away_helper:
        return Occupancy.AWAY, "helper"
    if calendar is Occupancy.AWAY:
        return Occupancy.AWAY, "calendar"
    if presence_away:
        return Occupancy.AWAY, "presence"
    return Occupancy.NORMAL, ""
