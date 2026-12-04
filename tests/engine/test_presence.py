"""Presence: the stale tracker rule, the away clock, calendar mode and the last away day.
Trackers and events are synthetic; no real names or entity ids."""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.ventilation_manager.engine.model import Occupancy
from custom_components.ventilation_manager.engine.presence import (
    CalEvent,
    Tracker,
    TrackerKind,
    TrackerState,
    calendar_mode,
    event_active,
    last_away_day,
    presence_away,
    tracker_state,
)
from tests.engine.helpers import DAY, at

LONDON = ZoneInfo("Europe/London")  # January fixtures: London = UTC
OWN, COMPANION = TrackerKind.OWNTRACKS, TrackerKind.COMPANION
HOME, OUT, UNKNOWN = TrackerState.HOME, TrackerState.NOT_HOME, TrackerState.UNKNOWN
TRIP = CalEvent(date(2026, 1, 15), date(2026, 1, 18))  # all day: 15th to the 17th
THE_16TH = DAY + timedelta(days=1)
THE_18TH = DAY + timedelta(days=3)


def out(signal: datetime, kind: TrackerKind = OWN) -> Tracker:
    """A tracker that reports `not_home`, fresh as of `signal`."""
    return Tracker(kind, "not_home", signal)


# --- tracker state: the stale rule ---------------------------------------------------


def test_tracker_fresh_states() -> None:
    now = at(12, 0)
    assert tracker_state(Tracker(OWN, "home", at(11, 0)), now) is HOME
    assert tracker_state(Tracker(COMPANION, "not_home", at(11, 0)), now) is OUT
    assert tracker_state(Tracker(OWN, "work", at(11, 0)), now) is OUT  # a zone name


def test_tracker_stale_is_unknown_whatever_the_state() -> None:
    now = at(12, 0)
    assert tracker_state(Tracker(OWN, "home", at(7, 0)), now) is UNKNOWN  # 5 h old
    assert tracker_state(Tracker(OWN, "not_home", at(7, 0)), now) is UNKNOWN
    assert tracker_state(Tracker(OWN, "home", at(8, 0)), now) is HOME  # exactly 4 h: fresh
    # A signal later than now (clock skew) counts as age 0.
    assert tracker_state(Tracker(OWN, "home", at(13, 0)), now) is HOME


def test_tracker_unknown_entity_state_or_no_signal() -> None:
    now = at(12, 0)
    for state in ("unavailable", "unknown", None):
        assert tracker_state(Tracker(OWN, state, at(11, 0)), now) is UNKNOWN
    assert tracker_state(Tracker(OWN, "home", None), now) is UNKNOWN


def test_tracker_max_age_per_kind() -> None:
    now = at(12, 0)
    ages = {COMPANION: timedelta(hours=1)}
    assert tracker_state(out(at(10, 0), COMPANION), now, ages) is UNKNOWN  # 2 h: stale
    assert tracker_state(out(at(10, 0), OWN), now, ages) is OUT  # 2 h: fresh
    assert tracker_state(out(at(10, 0), COMPANION), now) is OUT  # default 4 h


def test_tracker_naive_time_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        tracker_state(Tracker(OWN, "home", at(11, 0)), datetime(2026, 1, 15, 12, 0))
    with pytest.raises(ValueError, match="timezone-aware"):
        tracker_state(Tracker(OWN, "home", datetime(2026, 1, 15, 11, 0)), at(12, 0))


# --- presence clock: away after all out for 6 h --------------------------------------


def test_presence_away_after_six_hours_all_out() -> None:
    since = at(12, 0)
    assert presence_away([out(since), out(since, COMPANION)], since, None) == (False, since)
    later = at(17, 59)
    assert presence_away([out(later), out(later, COMPANION)], later, since) == (False, since)
    later = at(18, 0)
    assert presence_away([out(later), out(later, COMPANION)], later, since) == (True, since)


def test_presence_not_away_when_home_unknown_or_no_tracker() -> None:
    now = at(12, 0)
    since = at(9, 0)
    assert presence_away([Tracker(OWN, "home", now)], now, since) == (False, None)
    assert presence_away([out(now), Tracker(COMPANION, "home", now)], now, since) == (False, None)
    assert presence_away([out(now), Tracker(COMPANION, None, now)], now, since) == (False, None)
    assert presence_away([], now, since) == (False, None)


def test_presence_clock_restarts_after_a_stale_tracker() -> None:
    first = at(12, 0)
    assert presence_away([out(first), out(first, COMPANION)], first, None) == (False, first)
    # At 17:00 the OwnTracks tracker is 5 h old: unknown, so the clock stops.
    stale = at(17, 0)
    trackers = [out(first), out(stale, COMPANION)]
    assert presence_away(trackers, stale, first) == (False, None)
    # All fresh again at 23:00: the clock restarts from now, not from the first call.
    fresh = at(23, 0)
    assert presence_away([out(fresh), out(fresh, COMPANION)], fresh, None) == (False, fresh)
    later = fresh + timedelta(hours=6)
    trackers = [out(later), out(later, COMPANION)]
    assert presence_away(trackers, later, fresh) == (True, fresh)


def test_presence_naive_time_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        presence_away([], at(12, 0), datetime(2026, 1, 15, 9, 0))
    with pytest.raises(ValueError, match="timezone-aware"):
        presence_away([], datetime(2026, 1, 15, 12, 0), None)


# --- calendar events -----------------------------------------------------------------


def test_all_day_event_is_half_open_on_local_dates() -> None:
    assert event_active(TRIP, at(0, 0), LONDON)  # the 15th
    assert event_active(TRIP, THE_16TH + timedelta(hours=12), LONDON)
    assert event_active(TRIP, THE_18TH - timedelta(minutes=1), LONDON)  # the 17th
    assert not event_active(TRIP, THE_18TH, LONDON)


def test_timed_event_is_half_open() -> None:
    ev = CalEvent(at(9, 0), at(10, 0))
    assert not event_active(ev, at(8, 59), LONDON)
    assert event_active(ev, at(9, 0), LONDON)
    assert event_active(ev, at(9, 59), LONDON)
    assert not event_active(ev, at(10, 0), LONDON)


def test_mixed_event_rejected() -> None:
    with pytest.raises(ValueError, match="both dates"):
        event_active(CalEvent(date(2026, 1, 15), at(10, 0)), at(9, 0), LONDON)
    with pytest.raises(ValueError, match="both dates"):
        event_active(CalEvent(at(9, 0), date(2026, 1, 15)), at(9, 0), LONDON)


def test_all_day_event_uses_the_local_date() -> None:
    # 14 July 23:30 UTC is already 15 July in London (summer time).
    now = datetime(2026, 7, 14, 23, 30, tzinfo=UTC)
    assert now.astimezone(LONDON).date() == date(2026, 7, 15)
    assert event_active(CalEvent(date(2026, 7, 15), date(2026, 7, 16)), now, LONDON)
    assert not event_active(CalEvent(date(2026, 7, 14), date(2026, 7, 15)), now, LONDON)


def test_naive_timed_event_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        event_active(CalEvent(datetime(2026, 1, 15, 9, 0), at(10, 0)), at(9, 30), LONDON)
    with pytest.raises(ValueError, match="timezone-aware"):
        event_active(CalEvent(at(9, 0), at(10, 0)), datetime(2026, 1, 15, 9, 30), LONDON)


# --- calendar mode -------------------------------------------------------------------


def test_travel_event_is_away() -> None:
    assert calendar_mode([TRIP], [], at(12, 0), LONDON, ["festa"]) is Occupancy.AWAY
    assert calendar_mode([TRIP], [], THE_18TH, LONDON, []) is None  # over
    assert calendar_mode([], [], at(12, 0), LONDON, ["festa"]) is None


def test_family_event_with_a_keyword_is_party() -> None:
    party = CalEvent(at(18, 0), at(23, 0), "Festa na sala")
    assert calendar_mode([], [party], at(20, 0), LONDON, ["festa"]) is Occupancy.PARTY
    assert calendar_mode([], [party], at(20, 0), LONDON, ["FESTA"]) is Occupancy.PARTY
    assert calendar_mode([], [party], at(20, 0), LONDON, ["jantar"]) is None  # no keyword
    assert calendar_mode([], [party], at(20, 0), LONDON, [""]) is None  # empty keyword: ignored
    assert calendar_mode([], [party], at(23, 0), LONDON, ["festa"]) is None  # no longer active
    plain = CalEvent(at(18, 0), at(23, 0))
    assert calendar_mode([], [plain], at(20, 0), LONDON, ["festa"]) is None


def test_party_wins_over_away() -> None:
    party = CalEvent(at(18, 0), at(23, 0), "Festa na sala")
    assert calendar_mode([TRIP], [party], at(20, 0), LONDON, ["festa"]) is Occupancy.PARTY


# --- last away day -------------------------------------------------------------------


def test_last_away_day_of_an_all_day_event() -> None:
    assert last_away_day([TRIP], THE_16TH + timedelta(hours=12), LONDON) == date(2026, 1, 17)
    assert last_away_day([TRIP], THE_18TH, LONDON) is None  # no longer active
    assert last_away_day([], THE_16TH, LONDON) is None


def test_last_away_day_of_a_timed_event() -> None:
    def trip(end: datetime) -> CalEvent:
        return CalEvent(datetime(2026, 1, 16, 9, 0, tzinfo=LONDON), end)

    noon = THE_16TH + timedelta(hours=12)
    assert last_away_day([trip(datetime(2026, 1, 18, 10, 0, tzinfo=LONDON))], noon, LONDON) == (
        date(2026, 1, 18)
    )
    # An end exactly at 00:00 local belongs to the day before.
    assert last_away_day([trip(datetime(2026, 1, 18, 0, 0, tzinfo=LONDON))], noon, LONDON) == (
        date(2026, 1, 17)
    )


def test_last_away_day_uses_the_local_end_time() -> None:
    # 16 July 23:00 UTC is 17 July 00:00 in London (summer time): the last day is the 16th.
    ev = CalEvent(datetime(2026, 7, 14, 9, 0, tzinfo=UTC), datetime(2026, 7, 16, 23, 0, tzinfo=UTC))
    now = datetime(2026, 7, 16, 12, 0, tzinfo=UTC)
    assert last_away_day([ev], now, LONDON) == date(2026, 7, 16)


def test_last_away_day_of_two_active_events_is_the_later() -> None:
    longer = CalEvent(at(10, 0), datetime(2026, 1, 19, 10, 0, tzinfo=LONDON))
    now = THE_16TH + timedelta(hours=12)
    assert last_away_day([TRIP, longer], now, LONDON) == date(2026, 1, 19)
    assert last_away_day([longer, TRIP], now, LONDON) == date(2026, 1, 19)
