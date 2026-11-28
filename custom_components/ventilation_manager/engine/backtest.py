"""Backtest: replay recorded history through the engine and compare with what the unit ran.

Offline tool, stdlib only, no Home Assistant imports. Input: a folder of CSV files
`time_utc,value` (raw state changes, values may be "unavailable" / "unknown"), mapped to
engine inputs by file name. The engine steps every `step` (default 1 min); at each step every
signal gives its last value and the time of that row as `seen`, so the stale rule acts on
real gaps. The state is carried between steps.

The history is shaped by today's automations, which react to the same signals: the
comparison measures parity, not "better".

Usage:
    python -m custom_components.ventilation_manager.engine.backtest HISTORY_DIR \
        [--baseline house|dry] [--tz Europe/Lisbon] [--max-age-min N] [--follow] [--out FILE]
"""

import argparse
import bisect
import csv
import re
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .decide import decide
from .model import (
    Baseline,
    BoostKind,
    Climate,
    Config,
    Decision,
    Inputs,
    Priority,
    Reading,
    Speed,
    State,
)

# File stem -> engine input. "rooms.<name>" is one room; "<climate>.rh|temp" one half of it.
DEFAULT_MAP: Mapping[str, str] = {
    "unit_fan_mode": "unit_speed",
    "unit_state": "unit_state",  # only its unavailable/unknown rows matter: the unit goes silent
    "wc_rh": "rooms.wc",
    "kitchen_rh": "rooms.kitchen",
    "bedroom1_rh": "rooms.bedroom_1",
    "bedroom2_rh": "rooms.bedroom_2",
    "living_rh": "rooms.living",
    "dryzone_mean_rh": "dry_zone",
    "unit_indoor_temp": "indoor_temp",
    "unit_outdoor_rh": "outdoor_unit.rh",
    "unit_outdoor_temp": "outdoor_unit.temp",
    "weather_outdoor_rh": "outdoor_weather.rh",
    "weather_outdoor_temp": "outdoor_weather.temp",
}
# Live helper binaries, compared with the engine's own flags (parity of thresholds).
LIVE_MAP: Mapping[str, str] = {"wc_peak": "wc", "kitchen_peak": "kitchen", "house_high": "house"}

_MISSING = frozenset({"unavailable", "unknown", "none", ""})


def parse_speed(text: str | None) -> Speed | None:
    """ramses_cc fan_mode text: "speed 1, low" .. "speed 3, high"; "speed 3 temporary override"
    is a timer boost (the unit's real max: BOOST). The plain speed names are a fallback."""
    t = (text or "").strip().lower()
    if t in _MISSING:
        return None
    if "boost" in t or "override" in t or "speed 4" in t or "max" in t:
        return Speed.BOOST
    for word, speed in (("speed 1", Speed.LOW), ("speed 2", Speed.MEDIUM), ("speed 3", Speed.HIGH)):
        if t.startswith(word):
            return speed
    for speed in Speed:
        if speed.value in t:
            return speed
    return None


def parse_float(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None


def parse_bool(text: str) -> bool | None:
    return {"on": True, "off": False}.get(text.strip().lower())


@dataclass(slots=True)
class Series[T]:
    """Rows of one signal, sorted by time. A `None` value is an unavailable/unknown row."""

    times: list[datetime] = field(default_factory=list)
    values: list[T | None] = field(default_factory=list)

    def at(self, t: datetime) -> Reading[T]:
        i = bisect.bisect_right(self.times, t) - 1
        return Reading() if i < 0 else Reading(self.values[i], self.times[i])


def read_csv[T](path: Path, parse: Callable[[str], T | None]) -> Series[T]:
    rows = []
    with path.open(newline="") as f:
        for row in csv.DictReader(f):
            t = datetime.fromisoformat(row["time_utc"])
            rows.append((t if t.tzinfo else t.replace(tzinfo=UTC), parse(row["value"])))
    rows.sort(key=lambda r: r[0])
    return Series([t for t, _ in rows], [v for _, v in rows])


def load(folder: Path, mapping: Mapping[str, str] = DEFAULT_MAP) -> dict[str, Series]:
    """Read every mapped file that exists; key = engine input path."""
    out: dict[str, Series] = {}
    for stem, target in mapping.items():
        path = folder / f"{stem}.csv"
        if not path.exists():
            continue
        if target == "unit_state":
            out[target] = read_csv(path, lambda v: None if v.strip().lower() in _MISSING else v)
        elif target == "unit_speed":
            out[target] = read_csv(path, parse_speed)
        else:
            out[target] = read_csv(path, parse_float)
    if "unit_state" in out and "unit_speed" in out:
        out["unit_speed"] = _merge_unit_silence(out["unit_speed"], out.pop("unit_state"))
    return out


def _merge_unit_silence(speed: Series, unit_state: Series) -> Series:
    """An unavailable/unknown unit_state row makes the unit speed unknown until it reports."""
    rows = list(zip(speed.times, speed.values, strict=True))
    rows += [
        (t, None) for t, v in zip(unit_state.times, unit_state.values, strict=True) if v is None
    ]
    rows.sort(key=lambda r: r[0])
    return Series([t for t, _ in rows], [v for _, v in rows])


def load_live(folder: Path) -> dict[str, Series[bool]]:
    return {
        name: read_csv(folder / f"{stem}.csv", parse_bool)
        for stem, name in LIVE_MAP.items()
        if (folder / f"{stem}.csv").exists()
    }


def _changes(speed: Series[Speed]) -> Series[datetime]:
    """Time of the last speed change (rows that repeat the same speed are reports, not changes)."""
    out: Series[datetime] = Series()
    last = None
    for t, v in zip(speed.times, speed.values, strict=True):
        if v is not None and v != last:
            out.times.append(t)
            out.values.append(t)
            last = v
    return out


def inputs_at(series: Mapping[str, Series], changes: Series[datetime], now: datetime) -> Inputs:
    """Inputs at `now`: each signal's last row, with its row time as `seen`."""
    rooms = {k.split(".", 1)[1]: s.at(now) for k, s in series.items() if k.startswith("rooms.")}

    def get(key: str) -> Reading:
        s = series.get(key)
        return s.at(now) if s else Reading()

    return Inputs(
        now=now,
        unit_speed=get("unit_speed"),
        unit_speed_changed_at=changes.at(now).value,
        unit_fault=Reading(False, now),  # ponytail: no fault signal in the export
        rooms=rooms,
        dry_zone=get("dry_zone"),
        indoor_temp=get("indoor_temp"),
        outdoor_unit=Climate(get("outdoor_unit.rh"), get("outdoor_unit.temp")),
        outdoor_weather=Climate(get("outdoor_weather.rh"), get("outdoor_weather.temp")),
    )


@dataclass(frozen=True, slots=True)
class Step:
    now: datetime
    decision: Decision
    state: State
    actual: Speed | None  # the speed the unit last reported (history), even when stale


def span(series: Mapping[str, Series]) -> tuple[datetime, datetime]:
    """From the first unit report to the last row of any signal, on whole minutes."""
    start = series["unit_speed"].times[0].replace(second=0, microsecond=0) + timedelta(minutes=1)
    end = max(s.times[-1] for s in series.values() if s.times)
    return start, end


def replay(
    series: Mapping[str, Series],
    cfg: Config,
    start: datetime,
    end: datetime,
    step: timedelta = timedelta(minutes=1),
    follow: bool = False,
) -> Iterator[Step]:
    """Step the engine from `start` to `end` (UTC times, real minutes).

    `follow=False`: the unit speed is the recorded history (what the unit really ran), so
    every change the automations made looks external to the engine. `follow=True`: a fresh
    unit is assumed to obey the engine at once (closed loop); availability stays real.
    """
    cfg.check_rooms([k.split(".", 1)[1] for k in series if k.startswith("rooms.")])
    changes = _changes(series["unit_speed"])
    state = State()
    now = start.astimezone(UTC)
    while now <= end:
        inp = inputs_at(series, changes, now)
        actual = series["unit_speed"].at(now)
        if follow and inp.unit_speed.fresh(now, cfg.max_age) is not None:
            reported = state.last_command or actual.value
            inp = replace(inp, unit_speed=Reading(reported, now), unit_speed_changed_at=None)
        decision, state = decide(cfg, inp, state)
        yield Step(now, decision, state, _last_known(series["unit_speed"], now))
        now += step


def _last_known(s: Series[Speed], t: datetime) -> Speed | None:
    i = bisect.bisect_right(s.times, t) - 1
    while i >= 0 and s.values[i] is None:
        i -= 1
    return s.values[i] if i >= 0 else None


# --- summary ---------------------------------------------------------------------------


@dataclass(slots=True)
class Summary:
    minutes: int = 0
    engine_speed: Counter[str] = field(default_factory=Counter)  # target, "held" when None
    actual_speed: Counter[str] = field(default_factory=Counter)
    boosts: Counter[str] = field(default_factory=Counter)  # engine boost starts per kind
    boost_max_minutes: int = 0
    peaks_with_boost_max: int = 0
    history_high_starts: int = 0  # unit goes to high or boost from a lower speed
    manual_holds: int = 0
    manual_minutes: int = 0
    stale_minutes: Counter[str] = field(default_factory=Counter)  # hold kind -> minutes
    house_skip: Counter[str] = field(default_factory=Counter)  # cause -> minutes (overlap)
    disagree: Counter[str] = field(default_factory=Counter)  # engine branch vs history
    per_day: dict[str, Counter[str]] = field(default_factory=dict)  # agree/differ/held
    parity: Counter[str] = field(default_factory=Counter)  # "<flag> agree|differ"
    parity_minutes: int = 0


_HOUSE_GAPS = re.compile(r"house: input unavailable \(([^)]*)\)")
_RANK = {Speed.LOW: 0, Speed.MEDIUM: 1, Speed.HIGH: 2, Speed.BOOST: 3}


def summarise(
    steps: Iterator[Step],
    cfg: Config,
    live: Mapping[str, Series[bool]] | None = None,
    step: timedelta = timedelta(minutes=1),
) -> Summary:
    live = live or {}
    per = int(step.total_seconds() // 60) or 1
    sm = Summary()
    prev: Step | None = None
    for s in steps:
        d, st = s.decision, s.state
        sm.minutes += per
        target = str(d.target) if d.target else "held"
        actual = str(s.actual) if s.actual else "unknown"
        sm.engine_speed[target] += per
        sm.actual_speed[actual] += per
        day = sm.per_day.setdefault(f"{s.now.astimezone(cfg.tz):%Y-%m-%d}", Counter())

        if d.target is None:
            day["held"] += per
        elif d.target == s.actual:
            day["agree"] += per
        else:
            day["differ"] += per
            sm.disagree[f"engine {d.priority.name.lower()} {target} / history {actual}"] += per

        if d.priority is Priority.MANUAL:
            sm.manual_minutes += per
            if prev is None or prev.decision.priority is not Priority.MANUAL:
                sm.manual_holds += 1
        elif d.target is None and d.priority is not Priority.SAFETY:
            sm.stale_minutes[f"{d.priority.name.lower()} input stale"] += per
        if d.target is not None and d.speed is None and d.reason.startswith("hold: unit"):
            sm.stale_minutes["unit unavailable"] += per
        # Stale inputs that do not hold the speed: the branch is skipped, a lower one decides.
        if m := _HOUSE_GAPS.search(d.reason):
            sm.stale_minutes["house branch skipped"] += per
            for cause in m.group(1).split(", "):  # causes overlap: minutes add up to more
                sm.house_skip[cause] += per
        if "peak: no decision for" in d.reason:
            sm.stale_minutes["peak branch skipped"] += per

        if st.boost_kind and st.boost_started == s.now:
            sm.boosts[st.boost_kind.value] += 1
            if st.boost_kind is BoostKind.PEAK and d.target is Speed.BOOST:
                sm.peaks_with_boost_max += 1
        if d.target is Speed.BOOST:
            sm.boost_max_minutes += per
        if prev and s.actual and prev.actual and _RANK[s.actual] >= 2 > _RANK[prev.actual]:
            sm.history_high_starts += 1

        flags = {r: r in st.peak_on for r in ("wc", "kitchen")} | {"house": st.house_high}
        seen = {n: ser.at(s.now).value for n, ser in live.items()}
        if seen and all(v is not None for v in seen.values()):
            sm.parity_minutes += per
            for name, value in seen.items():
                sm.parity[f"{name} {'agree' if flags[name] == value else 'differ'}"] += per
        prev = s
    return sm


def render(title: str, sm: Summary, per_day: bool = True) -> str:
    def pct(n: int, total: int) -> str:
        return f"{n} min ({100 * n / total:.1f} %)" if total else f"{n} min"

    out = [f"## {title}", "", f"Replayed: {sm.minutes} min ({sm.minutes / 1440:.1f} days)", ""]
    out += ["| speed | engine target | history |", "|---|---|---|"]
    for k in ("low", "medium", "high", "boost", "held", "unknown"):
        if sm.engine_speed[k] or sm.actual_speed[k]:
            out.append(
                f"| {k} | {pct(sm.engine_speed[k], sm.minutes)} | "
                f"{pct(sm.actual_speed[k], sm.minutes)} |"
            )
    agree = sum(c["agree"] for c in sm.per_day.values())
    differ = sum(c["differ"] for c in sm.per_day.values())
    held = sum(c["held"] for c in sm.per_day.values())
    out += [
        "",
        f"- Agree {pct(agree, sm.minutes)}, differ {pct(differ, sm.minutes)}, "
        f"engine held {pct(held, sm.minutes)}.",
        f"- Engine boosts started: peak {sm.boosts['peak']}, house {sm.boosts['house']}; "
        f"history: {sm.history_high_starts} rises to high or boost.",
        f"- boost(max): {sm.peaks_with_boost_max} peak boosts, {sm.boost_max_minutes} min in "
        "total.",
        f"- Manual holds: {sm.manual_holds} ({sm.manual_minutes} min).",
        "- Stale inputs: "
        + (", ".join(f"{k} {v} min" for k, v in sm.stale_minutes.most_common()) or "none")
        + ".",
        "- House branch skipped, by cause (a minute can have several): "
        + (", ".join(f"{k} {v} min" for k, v in sm.house_skip.most_common()) or "none")
        + ".",
        "",
        "Main disagreements (minutes):",
        "",
    ]
    out += [f"- {k}: {v}" for k, v in sm.disagree.most_common(10)] or ["- none"]
    if sm.parity_minutes:
        out += [
            "",
            f"Parity with the live binaries ({sm.parity_minutes} min with all three known):",
        ]
        out += [f"- {k}: {v} min" for k, v in sorted(sm.parity.items())]
    if per_day:
        out += ["", "| day | agree | differ | held |", "|---|---|---|---|"]
        for day, c in sorted(sm.per_day.items()):
            out.append(f"| {day} | {c['agree']} | {c['differ']} | {c['held']} |")
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("history", type=Path)
    ap.add_argument("--baseline", choices=("house", "dry"), default="house")
    ap.add_argument("--tz", default="Europe/Lisbon")
    ap.add_argument(
        "--max-age-min",
        type=int,
        help="default max_age (rooms and inputs with their own limit keep it)",
    )
    ap.add_argument("--step-min", type=int, default=1)
    ap.add_argument("--follow", action="store_true", help="assume the unit obeys the engine")
    ap.add_argument("--no-days", action="store_true", help="leave out the per-day table")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)

    baseline = Baseline.DRY_ZONE if a.baseline == "dry" else Baseline.HOUSE_MEAN
    cfg = Config(tz=ZoneInfo(a.tz), baseline=baseline)
    if a.max_age_min is not None:
        cfg = replace(cfg, max_age=timedelta(minutes=a.max_age_min))
    series = load(a.history)
    start, end = span(series)
    if baseline is Baseline.DRY_ZONE:
        start = max(start, series["dry_zone"].times[0])
    step = timedelta(minutes=a.step_min)
    steps = replay(series, cfg, start, end, step, a.follow)
    sm = summarise(steps, cfg, load_live(a.history), step)
    loop = "unit follows engine" if a.follow else "unit = history"
    title = f"{baseline}, max_age {cfg.max_age.total_seconds() / 60:.0f} min, {loop}"
    text = render(title, sm, per_day=not a.no_days)
    if a.out:
        a.out.write_text(text)
    else:
        print(text)


if __name__ == "__main__":
    main()
