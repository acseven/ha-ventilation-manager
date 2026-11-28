"""Backtest replay on a synthetic history folder (tests/fixtures/history).

The fixture runs 22:45-03:00 UTC across the 2026-10-25 DST change (Lisbon). It has a wc peak
from 23:30 (night: medium), a 60-min kitchen gap with an "unavailable" row, the unit
unavailable 02:00-02:10, and live helper binaries for parity.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from custom_components.ventilation_manager.engine.backtest import (
    load,
    load_live,
    main,
    parse_speed,
    replay,
    span,
    summarise,
)
from custom_components.ventilation_manager.engine.model import Config, Speed

HISTORY = Path(__file__).parent.parent / "fixtures" / "history"
LISBON = ZoneInfo("Europe/Lisbon")
CFG = Config(tz=LISBON)


def z(h: int, m: int, day: int = 25) -> datetime:
    return datetime(2026, 10, day, h, m, tzinfo=UTC)


def test_parse_speed() -> None:
    assert parse_speed("speed 1, low") is Speed.LOW
    assert parse_speed("speed 2, medium") is Speed.MEDIUM
    assert parse_speed("speed 3, high") is Speed.HIGH
    assert parse_speed("speed 3 temporary override") is Speed.BOOST  # a timer boost
    assert parse_speed("medium") is Speed.MEDIUM  # plain names: fallback
    assert parse_speed(None) is None
    assert parse_speed("boost") is Speed.BOOST
    assert parse_speed("unavailable") is None
    assert parse_speed("unknown") is None


def test_unavailable_rows_and_gap() -> None:
    s = load(HISTORY)
    kitchen = s["rooms.kitchen"]
    assert kitchen.at(z(23, 50, 24)).value is None  # "unavailable" row
    r = kitchen.at(z(0, 40))  # gap: last row is the unavailable one
    assert (r.value, r.seen) == (None, z(23, 45, 24))
    old = kitchen.at(z(2, 20))  # gap after a value: value kept, seen is old
    assert (old.value, old.seen) == (55.0, z(1, 30))
    assert old.fresh(z(2, 20), CFG.max_age) is None
    # unit_state "unavailable" makes the unit speed unknown until the next report
    assert s["unit_speed"].at(z(2, 5)).value is None
    assert s["unit_speed"].at(z(2, 10)).value is Speed.MEDIUM


def test_steps_are_real_minutes_across_dst() -> None:
    s = load(HISTORY)
    start, end = span(s)
    steps = list(replay(s, CFG, start, end))
    assert len(steps) == (end - start) // timedelta(minutes=1) + 1 == 255
    local_one = [st for st in steps if st.now.astimezone(LISBON).hour == 1]
    assert len(local_one) == 120  # 01:00-01:59 runs twice on the DST night


def test_summary_on_fixture() -> None:
    s = load(HISTORY)
    start, end = span(s)
    sm = summarise(replay(s, CFG, start, end), CFG, load_live(HISTORY))
    assert sm.minutes == 255
    assert sm.boosts["peak"] == 1 and sm.boosts["house"] == 0
    # The peak runs at night (local 00:30): medium, as the unit already runs.
    assert sm.boost_max_minutes == sm.peaks_with_boost_max == 0
    # The kitchen gap leaves 4 of 5 rooms: the mean and the wc peak go on.
    assert sm.engine_speed == {"medium": 255} and sm.actual_speed["medium"] == 255
    assert not sm.disagree
    assert sm.stale_minutes["unit unavailable"] == 10
    assert sm.stale_minutes["house branch skipped"] == 0 and not sm.house_skip
    assert sm.manual_holds == 0
    assert set(sm.per_day) == {"2026-10-24", "2026-10-25"}  # local dates
    assert sum(sum(c.values()) for c in sm.per_day.values()) == 255
    assert sm.parity["kitchen agree"] == sm.parity["house agree"] == sm.parity_minutes
    assert sm.parity["wc differ"] > 0  # live wc_peak lags the engine by one minute and more


def test_follow_mode_has_no_manual_holds() -> None:
    s = load(HISTORY)
    start, end = span(s)
    sm = summarise(replay(s, CFG, start, end, follow=True), CFG)
    assert sm.manual_holds == 0
    assert sm.stale_minutes["unit unavailable"] == 10  # availability stays real


def test_cli_writes_report(tmp_path: Path) -> None:
    out = tmp_path / "report.md"
    main([str(HISTORY), "--out", str(out)])
    text = out.read_text()
    assert "Replayed: 255 min" in text and "| 2026-10-25 |" in text
