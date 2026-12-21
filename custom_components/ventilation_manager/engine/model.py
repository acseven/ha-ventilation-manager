"""Engine data model: config, inputs, persisted state and decision. No Home Assistant imports.

Time contract: every datetime is timezone-aware. The engine computes durations in UTC and
evaluates daily windows (quiet hours, schedule) in `Config.tz`.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from enum import IntEnum, StrEnum

TICK = timedelta(minutes=1)  # decision interval of the HA layer; caps a counted run gap


class Speed(StrEnum):
    """Fan speeds. `BOOST` is the unit's boost(max); the engine sends it only if configured."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    BOOST = "boost"


_RANK = {Speed.LOW: 0, Speed.MEDIUM: 1, Speed.HIGH: 2, Speed.BOOST: 3}


def at_least(speed: Speed, floor: Speed) -> Speed:
    """The higher of the two speeds (a raise rule never runs below the base)."""
    return speed if _RANK[speed] >= _RANK[floor] else floor


class Priority(IntEnum):
    """Decision priority; lower value wins."""

    MANUAL = 1
    SAFETY = 2
    PEAK = 3
    HOUSE = 4
    SCHEDULE = 5
    BASE = 6


class Bypass(StrEnum):
    """Bypass target. The engine opens it or leaves it to the unit's own logic (Auto); it
    never forces it closed."""

    OPEN = "open"
    AUTO = "auto"


class Baseline(StrEnum):
    """What a wet room's excess is measured against."""

    HOUSE_MEAN = "house mean"  # mean of all rooms, wet rooms included (today's logic)
    DRY_ZONE = "dry-zone mean"  # separate input: mean of the dry rooms only


class BoostKind(StrEnum):
    """What started the running boost."""

    PEAK = "peak"
    HOUSE = "house"


class Occupancy(StrEnum):
    """Who is home, resolved by the HA layer (helpers, calendar, presence)."""

    NORMAL = "normal"
    AWAY = "away"
    PARTY = "party"


@dataclass(frozen=True, slots=True)
class Reading[T]:
    """One input value and when it was last seen. `value=None` means unknown or unavailable."""

    value: T | None = None
    seen: datetime | None = None

    def fresh(self, now: datetime, max_age: timedelta) -> T | None:
        """Return the value, or None when it is unknown or older than `max_age`."""
        if self.value is None or self.seen is None or now - self.seen > max_age:
            return None
        return self.value


@dataclass(frozen=True, slots=True)
class Climate:
    """Relative humidity (%) and temperature (°C) of one place."""

    rh: Reading[float] = Reading()
    temp: Reading[float] = Reading()


@dataclass(frozen=True, slots=True)
class Window:
    """Daily local-time window [start, end); may cross midnight."""

    start: time
    end: time

    def contains(self, t: time) -> bool:
        if self.start <= self.end:
            return self.start <= t < self.end
        return t >= self.start or t < self.end


@dataclass(frozen=True, slots=True)
class ScheduleSlot:
    """A named window with its speed (night, 11h slowdown, ...)."""

    name: str
    window: Window
    speed: Speed


@dataclass(frozen=True, slots=True)
class PeakRule:
    """Wet-room peak hysteresis on the excess over the baseline RH (percentage points)."""

    on_above: float
    off_below: float


def _default_wet_rooms() -> dict[str, PeakRule]:
    return {"wc": PeakRule(10.0, 6.0), "kitchen": PeakRule(8.0, 4.0)}


@dataclass(frozen=True, slots=True)
class BypassConfig:
    """Free cooling. Open when, for `confirm`: indoor ≥ `setpoint`, indoor −
    outdoor ≥ `margin`, and outdoor ≥ `min_outdoor`. Release to Auto when indoor ≤ setpoint
    − `hysteresis`, Δ < margin − hysteresis, or outdoor < min_outdoor − hysteresis. With
    `daily_release`, a bypass opened before `release_at` goes back to Auto at that time."""

    setpoint: float = 24.0
    margin: float = 2.0
    min_outdoor: float = 14.0
    hysteresis: float = 1.0
    confirm: timedelta = timedelta(minutes=15)
    daily_release: bool = True
    release_at: time = time(7, 0)


_LIVING = timedelta(hours=5)
_AGED_INPUTS = frozenset(
    {
        "unit_speed",
        "unit_fault",
        "dry_zone",
        "indoor_temp",
        "outdoor_unit",
        "outdoor_weather",
        "co2",
    }
)


@dataclass(frozen=True, slots=True)
class Config:
    """Engine settings (default values)."""

    tz: tzinfo = UTC  # local zone for daily windows; the HA layer passes the HA zone
    # Wet rooms (names must also appear in `Inputs.rooms`) and their peak rules.
    wet_rooms: Mapping[str, PeakRule] = field(default_factory=_default_wet_rooms)
    baseline: Baseline = Baseline.HOUSE_MEAN
    peak_end_after: timedelta = timedelta(minutes=10)
    # Peak boost: high for `boost_total_for` in total. Optional boost(max) first for
    # `boost_max_for` (default off: the unit takes no boost command from HA).
    boost_max_for: timedelta = timedelta(0)
    boost_total_for: timedelta = timedelta(hours=2)
    # At night a peak runs at `peak_night_speed`; crossing the window edge steps the speed.
    peak_night: Window = Window(time(22, 0), time(8, 0))
    peak_night_speed: Speed = Speed.MEDIUM
    # House high: hysteresis on the house mean RH (%).
    house_high_on_above: float = 72.0
    house_high_off_below: float = 67.0
    house_end_after: timedelta = timedelta(minutes=15)
    # House boost hysteresis on Δ = inside − outside absolute humidity (g/m³).
    house_start_delta: float = 2.0
    house_hold_delta: float = 0.7
    house_confirm: timedelta = timedelta(minutes=30)  # for house high and for Δ start
    house_speed: Speed = Speed.HIGH
    quiet_hours: Window = Window(time(22, 0), time(7, 0))
    schedule: tuple[ScheduleSlot, ...] = ()
    base_speed: Speed = Speed.MEDIUM
    # away / party base (the HA layer sets the occupancy)
    away_speed: Speed = Speed.LOW
    party_speed: Speed = Speed.MEDIUM
    party_high_speed: Speed = Speed.HIGH
    co2_on: float = 970.0  # ppm: the party guard starts above
    co2_off: float = 800.0  # ppm: the party guard ends below
    # purge after arrival (plan 7.1)
    arrival_purge_for: timedelta = timedelta(hours=2)
    arrival_purge_speed: Speed = Speed.MEDIUM
    # pre-purge on the last away day (plan 7.4): window [start, end), at most `for` a day,
    # while inside minus outside absolute humidity exceeds `house_hold_delta`
    pre_purge_start: time = time(9, 0)
    pre_purge_end: time = time(12, 0)
    pre_purge_for: timedelta = timedelta(hours=2)
    pre_purge_speed: Speed = Speed.MEDIUM
    # A speed change made outside the engine is respected for this long.
    recent_change: timedelta = timedelta(minutes=30)
    # Inputs older than their max age count as unavailable. `max_age` is the default;
    # `room_max_age` (room name) and `input_max_age` (an `Inputs` field name) override it.
    max_age: timedelta = timedelta(minutes=45)
    # The living room sensor reports only on change.
    room_max_age: Mapping[str, timedelta] = field(default_factory=lambda: {"living": _LIVING})
    # The dry-zone mean follows its slowest input (the living room). The weather source
    # reports on change: 60 min covers its p90 gap (RH 40 min, temperature 20 min). The unit's
    # fan mode: 60 min covers its p95 gap (median 10, p90 36, p95 50 min).
    input_max_age: Mapping[str, timedelta] = field(
        default_factory=lambda: {
            "dry_zone": _LIVING,
            "outdoor_weather": timedelta(minutes=60),
            "unit_speed": timedelta(minutes=60),
        }
    )
    # The house mean uses the fresh rooms, at least `min_rooms` of them. When the set of
    # rooms in it changes, no new peak or house boost starts for `set_settle`.
    min_rooms: int = 4
    set_settle: timedelta = timedelta(minutes=5)
    # After a command, wait this long for the unit to report it before sending it again.
    command_settle: timedelta = timedelta(minutes=25)
    # Bypass control (None: the engine does not decide the bypass).
    bypass: BypassConfig | None = None

    def __post_init__(self) -> None:
        if self.boost_max_for > self.boost_total_for:
            raise ValueError("boost_max_for must not exceed boost_total_for")
        if self.house_hold_delta > self.house_start_delta:
            raise ValueError("house_hold_delta must not exceed house_start_delta")
        if self.house_high_off_below > self.house_high_on_above:
            raise ValueError("house_high_off_below must not exceed house_high_on_above")
        if self.co2_off > self.co2_on:
            raise ValueError("co2_off must not exceed co2_on")
        if self.arrival_purge_for <= timedelta(0):
            raise ValueError("arrival_purge_for must be positive")
        if self.pre_purge_start >= self.pre_purge_end:
            raise ValueError("pre_purge_start must be before pre_purge_end")
        if self.pre_purge_for <= timedelta(0):
            raise ValueError("pre_purge_for must be positive")
        if self.min_rooms < 1:
            raise ValueError("min_rooms must be at least 1")
        if unknown := set(self.input_max_age) - _AGED_INPUTS:
            raise ValueError(f"input_max_age: unknown inputs {sorted(unknown)}")
        for name, rule in self.wet_rooms.items():
            if rule.off_below > rule.on_above:
                raise ValueError(f"peak rule for {name}: off_below must not exceed on_above")

    def check_rooms(self, rooms: Collection[str]) -> None:
        """Check the config against the configured house rooms (known only where the
        rooms are bound: the backtest mapping, the integration setup)."""
        if self.min_rooms > len(rooms):
            raise ValueError(f"min_rooms {self.min_rooms} > {len(rooms)} configured rooms")
        if unknown := (set(self.room_max_age) | set(self.wet_rooms)) - set(rooms):
            raise ValueError(f"unknown rooms {sorted(unknown)}")

    def age(self, name: str) -> timedelta:
        """Max age of a non-room input (an `Inputs` field name)."""
        return self.input_max_age.get(name, self.max_age)

    def room_age(self, room: str) -> timedelta:
        return self.room_max_age.get(room, self.max_age)


@dataclass(frozen=True, slots=True)
class Inputs:
    """Everything the engine reads for one decision. `now` is the only clock."""

    now: datetime
    unit_speed: Reading[Speed] = Reading()
    unit_speed_changed_at: datetime | None = None
    unit_fault: Reading[bool] = Reading()  # defrost or fault reported by the unit
    rooms: Mapping[str, Reading[float]] = field(default_factory=dict)  # RH of every room
    dry_zone: Reading[float] = Reading()  # dry-zone mean RH; used with Baseline.DRY_ZONE
    indoor_temp: Reading[float] = Reading()  # indoor temperature reported by the unit
    outdoor_unit: Climate = Climate()  # the unit's own outdoor sensors (preferred)
    outdoor_weather: Climate = Climate()  # weather source (fallback)
    occupancy: Occupancy = Occupancy.NORMAL
    occupancy_source: str = ""  # for the reason text: "helper", "calendar", "presence"
    co2: Reading[float] = Reading()  # ppm of the one CO2 sensor
    arrival_at: datetime | None = None  # HA arrival flag; aware; None = none or unavailable
    last_away_day: date | None = None  # local last day of the away trip (presence.last_away_day)


@dataclass(frozen=True, slots=True)
class State:
    """Engine memory between decisions; the HA layer persists it."""

    boost_kind: BoostKind | None = None
    boost_started: datetime | None = None
    peak_on: frozenset[str] = frozenset()  # hysteresis flag per wet room
    peak_rooms: frozenset[str] = frozenset()  # rooms in the running peak boost
    peak_spent: frozenset[str] = frozenset()  # hit the total limit; blocked until seen off
    peak_off_since: datetime | None = None
    house_high: bool = False
    party_high: bool = False  # the party CO2 guard is on
    away_active: bool = False  # the last decision had occupancy AWAY
    away_since: datetime | None = None  # start of the current or last away episode
    arrival_latched_at: datetime | None = None  # the arrival of that episode
    pre_purge_day: date | None = None  # local day of `pre_purge_used_s`
    pre_purge_used_s: float = 0.0  # seconds of pre-purge run on that day
    pre_purge_last: datetime | None = None  # last decision that ran it (None: not running)
    house_high_since: datetime | None = None  # continuously seen high since (gap resets)
    house_high_off_since: datetime | None = None
    house_above_since: datetime | None = None  # Δ > start, continuously since (gap resets)
    outdoor_source: str | None = None
    source_switched_at: datetime | None = None
    manual_until: datetime | None = None
    last_command: Speed | None = None
    last_command_at: datetime | None = None
    prev_command: Speed | None = None  # a late report of it is not a manual change
    mean_rooms: frozenset[str] | None = None  # fresh rooms at the last decision
    mean_rooms_changed_at: datetime | None = None
    mean_rooms_changed: frozenset[str] = frozenset()  # rooms that joined or left the mean
    bypass_open: bool = False  # the bypass target is open (else Auto)
    bypass_since: datetime | None = None  # open conditions true continuously since
    bypass_changed_at: datetime | None = None  # last change of the bypass target
    bypass_source: str | None = None  # outdoor temperature source of the last decision
    bypass_switched_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class Decision:
    """Result of one evaluation.

    `speed` is the command to send now (None: send nothing). `target` is the speed the
    engine wants (None when it defers to manual or safety, or holds on stale input).
    """

    speed: Speed | None
    target: Speed | None
    reason: str
    priority: Priority
    until: datetime | None = None


@dataclass(frozen=True, slots=True)
class BypassDecision:
    """The bypass output. `command` is what to send now (None: nothing). `target` is what the
    engine wants (None: hold on stale input or manual)."""

    command: Bypass | None
    target: Bypass | None
    reason: str
