"""Subentry data -> engine `Config` and entity bindings. No Home Assistant imports.

Subentry data is plain JSON: durations in minutes, times as "HH:MM:SS". The defaults come
from the engine `Config` defaults.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import time, timedelta, tzinfo
from typing import Any

from .const import (
    CONF_ARRIVAL,
    CONF_AUTO_CMD,
    CONF_AWAY_HELPER,
    CONF_BASE_SPEED,
    CONF_BYPASS_POSITION,
    CONF_CLIMATE,
    CONF_CO2,
    CONF_CO2_MAX_AGE,
    CONF_CONFIRM,
    CONF_DAILY_RELEASE,
    CONF_FAMILY_CAL,
    CONF_HOLD_DELTA,
    CONF_HVAC_CAP,
    CONF_HVAC_POWER,
    CONF_HVAC_UNITS,
    CONF_INDOOR_TEMP,
    CONF_MARGIN,
    CONF_MAX_AGE,
    CONF_MIN_OUTDOOR,
    CONF_MIN_ROOMS,
    CONF_NIGHT_END,
    CONF_NIGHT_SPEED,
    CONF_NIGHT_START,
    CONF_OFF_BELOW,
    CONF_ON_ABOVE,
    CONF_OPEN_CMD,
    CONF_OUT_RH,
    CONF_OUT_TEMP,
    CONF_PARTY_HELPER,
    CONF_PARTY_WORDS,
    CONF_QUIET_END,
    CONF_QUIET_START,
    CONF_REMOTE,
    CONF_ROOM,
    CONF_ROOMS,
    CONF_SEND,
    CONF_SENSOR,
    CONF_SETPOINT,
    CONF_SILENCE,
    CONF_SLOW_MAX_AGE,
    CONF_SLOW_ROOMS,
    CONF_START_DELTA,
    CONF_TRACKER_AGE,
    CONF_TRACKERS_COMPANION,
    CONF_TRACKERS_OTHER,
    CONF_TRACKERS_OWNTRACKS,
    CONF_TRAVEL_CAL,
    CONF_WEATHER,
    CONF_WEATHER_MAX_AGE,
    SINGLE,
    SUB_BYPASS,
    SUB_CLIMATE,
    SUB_HOUSE,
    SUB_OCCUPANCY,
    SUB_OUTSIDE,
    SUB_SCHEDULE,
    SUB_WET_ROOM,
)
from .engine.hvac import HvacConfig
from .engine.model import BypassConfig, Config, PeakRule, Speed, Window
from .engine.presence import DEFAULT_TRACKER_AGE, TrackerKind

_D = Config()
_B = BypassConfig()
_H = HvacConfig()


def _min(td: timedelta) -> int:
    return int(td.total_seconds() // 60)


def _hms(t: time) -> str:
    return t.strftime("%H:%M:%S")


# Unit silence: no report for this long raises a repair issue. The p99 report gap
# is 110 min.
SILENCE_DEFAULT = 120

# Form defaults per subentry type (the engine defaults; the PR #5 stale limits).
DEFAULTS: Mapping[str, Mapping[str, Any]] = {
    SUB_WET_ROOM: {
        CONF_ON_ABOVE: _D.wet_rooms["wc"].on_above,
        CONF_OFF_BELOW: _D.wet_rooms["wc"].off_below,
        CONF_MAX_AGE: _min(_D.max_age),
    },
    SUB_HOUSE: {
        CONF_SLOW_ROOMS: [],
        CONF_SLOW_MAX_AGE: _min(_D.room_max_age["living"]),
        CONF_MAX_AGE: _min(_D.max_age),
        CONF_MIN_ROOMS: _D.min_rooms,
        CONF_START_DELTA: _D.house_start_delta,
        CONF_HOLD_DELTA: _D.house_hold_delta,
        CONF_CONFIRM: _min(_D.house_confirm),
    },
    SUB_OUTSIDE: {
        CONF_MAX_AGE: _min(_D.max_age),
        CONF_WEATHER_MAX_AGE: _min(_D.input_max_age["outdoor_weather"]),
    },
    SUB_SCHEDULE: {
        CONF_QUIET_START: _hms(_D.quiet_hours.start),
        CONF_QUIET_END: _hms(_D.quiet_hours.end),
        CONF_NIGHT_START: _hms(_D.peak_night.start),
        CONF_NIGHT_END: _hms(_D.peak_night.end),
        CONF_NIGHT_SPEED: str(_D.peak_night_speed),
        CONF_BASE_SPEED: str(_D.base_speed),
    },
    SUB_BYPASS: {
        CONF_SETPOINT: _B.setpoint,
        CONF_MARGIN: _B.margin,
        CONF_MIN_OUTDOOR: _B.min_outdoor,
        CONF_DAILY_RELEASE: _B.daily_release,
    },
    SUB_OCCUPANCY: {
        CONF_TRACKER_AGE: _min(DEFAULT_TRACKER_AGE),
        CONF_CO2_MAX_AGE: _min(_D.max_age),
        CONF_PARTY_WORDS: "",
    },
    SUB_CLIMATE: {CONF_HVAC_CAP: _H.cap},
}


@dataclass(frozen=True, slots=True)
class Bindings:
    """Which entity feeds which engine input. Room keys are the engine room names."""

    climate: str
    remote: str | None
    indoor_temp: str | None
    rooms: Mapping[str, str]  # room -> humidity sensor
    outdoor_rh: str | None
    outdoor_temp: str | None
    weather: str | None
    silence: timedelta = timedelta(minutes=SILENCE_DEFAULT)
    send: bool = False
    bypass_position: str | None = None
    bypass_open: str | None = None  # remote command names
    bypass_auto: str | None = None
    away_helper: str | None = None
    party_helper: str | None = None
    arrival: str | None = None
    travel_calendar: str | None = None
    family_calendar: str | None = None
    party_keywords: tuple[str, ...] = ()
    trackers: tuple[tuple[str, TrackerKind], ...] = ()  # (entity, kind)
    tracker_max_age: timedelta = DEFAULT_TRACKER_AGE
    co2: str | None = None
    hvac_units: tuple[str, ...] = ()  # climate entities of the split units (shadow only)
    hvac_power: str | None = None
    hvac_cap: float = 24.0  # °C


def room_key(name: str) -> str:
    """Engine room name of a wet room: its name, lower case, spaces as `_`."""
    return "_".join(name.lower().split())


def _get(data: Mapping[str, Any], kind: str, key: str) -> Any:
    return data.get(key, DEFAULTS[kind].get(key))


def _minutes(data: Mapping[str, Any], kind: str, key: str) -> timedelta:
    return timedelta(minutes=float(_get(data, kind, key)))


def _time(data: Mapping[str, Any], kind: str, key: str) -> time:
    return time.fromisoformat(_get(data, kind, key))


class Incomplete(ValueError):
    """The config is valid so far but not complete: no house subentry, or fewer rooms than
    `min_rooms`. Setup stays idle until more subentries are added."""


def build(
    unit: Mapping[str, Any], subentries: Iterable[tuple[str, Mapping[str, Any]]], tz: tzinfo
) -> tuple[Config, Bindings]:
    """Build the engine config and the bindings from the entry data (`unit`) and the
    subentries. Raise `Incomplete` (see there), or ValueError on a config the engine cannot
    run: a repeated room or sensor, or a `Config` error.
    """
    single: dict[str, Mapping[str, Any]] = {}
    wet: list[Mapping[str, Any]] = []
    for kind, data in subentries:
        if kind == SUB_WET_ROOM:
            wet.append(data)
        elif kind in SINGLE:
            if kind in single:
                raise ValueError(f"more than one {kind} subentry")
            single[kind] = data
    house = single.get(SUB_HOUSE, {})
    outside = single.get(SUB_OUTSIDE, {})
    sched = single.get(SUB_SCHEDULE, {})
    bypass = single.get(SUB_BYPASS)
    occ = single.get(SUB_OCCUPANCY, {})
    hvac = single.get(SUB_CLIMATE, {})

    rooms: dict[str, str] = {}
    room_max_age: dict[str, timedelta] = {}
    rules: dict[str, PeakRule] = {}
    for w in wet:
        key = room_key(w[CONF_ROOM])
        if key in rooms:
            raise ValueError(f"room {key!r} configured twice")
        if w[CONF_SENSOR] in rooms.values():
            raise ValueError(f"sensor {w[CONF_SENSOR]} configured twice")
        rooms[key] = w[CONF_SENSOR]
        rules[key] = PeakRule(float(w[CONF_ON_ABOVE]), float(w[CONF_OFF_BELOW]))
        room_max_age[key] = _minutes(w, SUB_WET_ROOM, CONF_MAX_AGE)
    # Dry rooms are keyed by their sensor's entity id; a slow sensor gets the slow limit.
    slow = set(_get(house, SUB_HOUSE, CONF_SLOW_ROOMS))
    for sensor in dict.fromkeys([*house.get(CONF_ROOMS, []), *slow]):
        if sensor in rooms.values():
            raise ValueError(f"sensor {sensor} configured twice")
        rooms[sensor] = sensor
        key = CONF_SLOW_MAX_AGE if sensor in slow else CONF_MAX_AGE
        room_max_age[sensor] = _minutes(house, SUB_HOUSE, key)
    # Every tracker with its kind, in the form's order; the same entity twice is an error.
    trackers: list[tuple[str, TrackerKind]] = []
    for key, kind in (
        (CONF_TRACKERS_OWNTRACKS, TrackerKind.OWNTRACKS),
        (CONF_TRACKERS_COMPANION, TrackerKind.COMPANION),
        (CONF_TRACKERS_OTHER, TrackerKind.OTHER),
    ):
        for entity in occ.get(key) or []:
            if any(entity == e for e, _ in trackers):
                raise ValueError(f"tracker {entity} configured twice")
            trackers.append((entity, kind))

    cfg = Config(
        tz=tz,
        wet_rooms=rules,
        house_start_delta=float(_get(house, SUB_HOUSE, CONF_START_DELTA)),
        house_hold_delta=float(_get(house, SUB_HOUSE, CONF_HOLD_DELTA)),
        house_confirm=_minutes(house, SUB_HOUSE, CONF_CONFIRM),
        quiet_hours=Window(
            _time(sched, SUB_SCHEDULE, CONF_QUIET_START), _time(sched, SUB_SCHEDULE, CONF_QUIET_END)
        ),
        peak_night=Window(
            _time(sched, SUB_SCHEDULE, CONF_NIGHT_START), _time(sched, SUB_SCHEDULE, CONF_NIGHT_END)
        ),
        peak_night_speed=Speed(_get(sched, SUB_SCHEDULE, CONF_NIGHT_SPEED)),
        base_speed=Speed(_get(sched, SUB_SCHEDULE, CONF_BASE_SPEED)),
        room_max_age=room_max_age,
        input_max_age={
            **_D.input_max_age,
            "outdoor_unit": _minutes(outside, SUB_OUTSIDE, CONF_MAX_AGE),
            "outdoor_weather": _minutes(outside, SUB_OUTSIDE, CONF_WEATHER_MAX_AGE),
            "co2": _minutes(occ, SUB_OCCUPANCY, CONF_CO2_MAX_AGE),
        },
        min_rooms=int(_get(house, SUB_HOUSE, CONF_MIN_ROOMS)),
        bypass=None
        if bypass is None
        else BypassConfig(
            setpoint=float(_get(bypass, SUB_BYPASS, CONF_SETPOINT)),
            margin=float(_get(bypass, SUB_BYPASS, CONF_MARGIN)),
            min_outdoor=float(_get(bypass, SUB_BYPASS, CONF_MIN_OUTDOOR)),
            daily_release=bool(_get(bypass, SUB_BYPASS, CONF_DAILY_RELEASE)),
        ),
    )
    if SUB_HOUSE not in single:
        raise Incomplete("no house configured")
    try:
        cfg.check_rooms(rooms)  # room_max_age and wet rooms are rooms: only min_rooms fails
    except ValueError as err:
        raise Incomplete(str(err)) from err
    return cfg, Bindings(
        climate=unit[CONF_CLIMATE],
        remote=unit.get(CONF_REMOTE),
        indoor_temp=unit.get(CONF_INDOOR_TEMP),
        rooms=rooms,
        outdoor_rh=outside.get(CONF_OUT_RH),
        outdoor_temp=outside.get(CONF_OUT_TEMP),
        weather=outside.get(CONF_WEATHER),
        silence=timedelta(minutes=float(unit.get(CONF_SILENCE, SILENCE_DEFAULT))),
        send=bool(unit.get(CONF_SEND, False)),
        bypass_position=(bypass or {}).get(CONF_BYPASS_POSITION),
        bypass_open=(bypass or {}).get(CONF_OPEN_CMD),
        bypass_auto=(bypass or {}).get(CONF_AUTO_CMD),
        away_helper=occ.get(CONF_AWAY_HELPER),
        party_helper=occ.get(CONF_PARTY_HELPER),
        arrival=occ.get(CONF_ARRIVAL),
        travel_calendar=occ.get(CONF_TRAVEL_CAL),
        family_calendar=occ.get(CONF_FAMILY_CAL),
        party_keywords=tuple(
            w.strip()
            for w in str(_get(occ, SUB_OCCUPANCY, CONF_PARTY_WORDS)).split(",")
            if w.strip()
        ),
        trackers=tuple(trackers),
        tracker_max_age=_minutes(occ, SUB_OCCUPANCY, CONF_TRACKER_AGE),
        co2=occ.get(CONF_CO2),
        hvac_units=tuple(dict.fromkeys(hvac.get(CONF_HVAC_UNITS) or [])),
        hvac_power=hvac.get(CONF_HVAC_POWER),
        hvac_cap=float(_get(hvac, SUB_CLIMATE, CONF_HVAC_CAP)),
    )


def validate(kind: str, data: Mapping[str, Any]) -> str | None:
    """Form check of one subentry on its own. Returns an error key or None."""
    if kind == SUB_WET_ROOM:
        if not room_key(data.get(CONF_ROOM, "")):
            return "invalid_room"
        if float(data[CONF_OFF_BELOW]) > float(data[CONF_ON_ABOVE]):
            return "off_above_on"
    # min_rooms against the room count needs the wet rooms too: the setup check reports it.
    if kind == SUB_HOUSE and float(_get(data, kind, CONF_HOLD_DELTA)) > float(
        _get(data, kind, CONF_START_DELTA)
    ):
        return "hold_above_start"
    return None
