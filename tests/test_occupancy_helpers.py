"""The occupancy helpers of the HA layer (no Home Assistant needed)."""

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest

from custom_components.ventilation_manager.engine.model import Occupancy
from custom_components.ventilation_manager.engine.presence import CalEvent
from custom_components.ventilation_manager.occupancy import (
    epoch_signal,
    parse_arrival,
    parse_events,
    resolve,
)

LISBON = ZoneInfo("Europe/Lisbon")


def test_parse_events_all_day_and_timed() -> None:
    raw = [
        {"start": "2026-10-24", "end": "2026-10-26", "summary": "Trip"},
        {
            "start": "2026-10-24T18:00:00+01:00",
            "end": "2026-10-24T20:00:00+01:00",
            "summary": "Dinner",
        },
        {"start": "2026-10-24T18:00:00", "end": "2026-10-24T20:00:00"},  # naive: gets the zone
    ]
    assert parse_events(raw, LISBON) == [
        CalEvent(date(2026, 10, 24), date(2026, 10, 26), "Trip"),
        CalEvent(
            datetime(2026, 10, 24, 17, 0, tzinfo=UTC),
            datetime(2026, 10, 24, 19, 0, tzinfo=UTC),
            "Dinner",
        ),
        CalEvent(
            datetime(2026, 10, 24, 18, 0, tzinfo=LISBON),
            datetime(2026, 10, 24, 20, 0, tzinfo=LISBON),
            "",
        ),
    ]


def test_parse_events_skips_bad_items() -> None:
    raw = [
        {"start": "2026-10-24", "end": "2026-10-25T18:00:00"},  # a date with a datetime
        {"start": "2026-10-24"},  # no end
        {"start": "junk", "end": "2026-10-26"},
        {"start": "2026-10-24", "end": "2026-10-26", "summary": "Trip"},
        {"start": "2026-10-24T18:00:00+00:00", "end": "2026-10-24T20:00:00+00:00"},  # no summary
    ]
    assert parse_events(raw, LISBON) == [
        CalEvent(date(2026, 10, 24), date(2026, 10, 26), "Trip"),
        CalEvent(
            datetime(2026, 10, 24, 18, 0, tzinfo=UTC), datetime(2026, 10, 24, 20, 0, tzinfo=UTC), ""
        ),
    ]


def test_epoch_signal() -> None:
    at = datetime(2026, 1, 15, 20, 0, tzinfo=UTC)
    stamp = at.timestamp()
    assert epoch_signal(stamp) == at  # epoch seconds
    assert epoch_signal(str(int(stamp))) == at  # epoch seconds as text
    assert epoch_signal(at) == at  # an aware datetime, as HA keeps it: returned as is
    assert epoch_signal(datetime(2026, 1, 15, 20, 0)) is None  # naive
    # an ISO string with an offset, as after a restore
    assert epoch_signal("2026-01-15T12:00:00+00:00") == datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
    assert epoch_signal(None) is None
    assert epoch_signal("x") is None
    assert epoch_signal(True) is None
    assert epoch_signal(1e30) is None


def test_parse_arrival_attaches_the_zone() -> None:
    """The flag is local time without a zone: the autumn clock change of 2026 in Lisbon."""
    summer = parse_arrival("2026-10-25 00:30:00", LISBON).astimezone(UTC)
    assert summer.replace(tzinfo=None) == datetime(2026, 10, 24, 23, 30)  # +1
    winter = parse_arrival("2026-10-25 03:00:00", LISBON).astimezone(UTC)
    assert winter.replace(tzinfo=None) == datetime(2026, 10, 25, 3, 0)  # +0
    for bad in ("unknown", "unavailable", "", None, "abc"):
        assert parse_arrival(bad, LISBON) is None


@pytest.mark.parametrize(
    ("party", "away", "calendar", "presence", "expected"),
    [
        # the party helper wins over everything
        (True, True, Occupancy.AWAY, True, (Occupancy.PARTY, "helper")),
        (True, True, Occupancy.PARTY, True, (Occupancy.PARTY, "helper")),
        (True, False, None, False, (Occupancy.PARTY, "helper")),
        # a calendar party over the away helper
        (False, True, Occupancy.PARTY, True, (Occupancy.PARTY, "calendar")),
        # the away helper over a calendar away
        (False, True, Occupancy.AWAY, True, (Occupancy.AWAY, "helper")),
        (False, True, None, False, (Occupancy.AWAY, "helper")),
        # a calendar away over presence
        (False, False, Occupancy.AWAY, True, (Occupancy.AWAY, "calendar")),
        (False, False, Occupancy.AWAY, False, (Occupancy.AWAY, "calendar")),
        # presence alone
        (False, False, None, True, (Occupancy.AWAY, "presence")),
        # nothing
        (False, False, None, False, (Occupancy.NORMAL, "")),
    ],
)
def test_resolve_table(party, away, calendar, presence, expected) -> None:
    assert resolve(party, away, calendar, presence) == expected
