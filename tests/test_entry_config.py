"""Subentry data -> engine Config (no Home Assistant needed)."""

from datetime import UTC, time, timedelta

import pytest

from custom_components.ventilation_manager.engine.model import (
    BypassConfig,
    PeakRule,
    Speed,
    Window,
)
from custom_components.ventilation_manager.engine.presence import TrackerKind
from custom_components.ventilation_manager.entry_config import Incomplete, build, validate

UNIT = {"climate_entity": "climate.vent_unit_1"}  # entry data
DRY = ["sensor.room_a_rh", "sensor.room_b_rh", "sensor.room_c_rh"]


def wet(name: str, on: float = 10.0, off: float = 6.0, **kw) -> tuple[str, dict]:
    d = {"room": name, "humidity_sensor": f"sensor.{name.lower()}_rh"}
    return ("wet_room", d | {"on_above": on, "off_below": off} | kw)


def test_defaults_match_the_engine() -> None:
    house = ("house", {"room_sensors": DRY[:2], "slow_room_sensors": DRY[2:]})
    cfg, b = build(UNIT, [wet("WC"), wet("Kitchen", 8.0, 4.0), house], UTC)
    assert cfg.wet_rooms == {"wc": PeakRule(10.0, 6.0), "kitchen": PeakRule(8.0, 4.0)}
    assert cfg.peak_night == Window(time(22), time(8)) and cfg.peak_night_speed is Speed.MEDIUM
    assert cfg.quiet_hours == Window(time(22), time(7))
    assert cfg.max_age == timedelta(minutes=45) and cfg.min_rooms == 4
    assert cfg.room_max_age == {
        "wc": timedelta(minutes=45),
        "kitchen": timedelta(minutes=45),
        **{d: timedelta(minutes=45) for d in DRY[:2]},
        "sensor.room_c_rh": timedelta(hours=5),
    }
    assert cfg.input_max_age["outdoor_weather"] == timedelta(minutes=60)
    assert (cfg.house_start_delta, cfg.house_hold_delta) == (2.0, 0.7)
    assert cfg.house_confirm == timedelta(minutes=30)
    assert b.rooms == {"wc": "sensor.wc_rh", "kitchen": "sensor.kitchen_rh"} | {d: d for d in DRY}
    assert b.climate == "climate.vent_unit_1" and b.weather is None


def test_bypass_defaults_match_the_engine() -> None:
    house = ("house", {"room_sensors": DRY})
    cfg, b = build(UNIT, [wet("WC"), house], UTC)
    assert cfg.bypass is None and b.bypass_position is None
    bypass = ("bypass", {"bypass_position_sensor": "binary_sensor.bypass", "open_command": "x"})
    cfg, b = build(UNIT, [wet("WC"), house, bypass], UTC)
    assert cfg.bypass == BypassConfig()
    assert (b.bypass_position, b.bypass_open, b.bypass_auto) == ("binary_sensor.bypass", "x", None)


def test_schedule_and_outside_values() -> None:
    sched = ("schedule", {"quiet_start": "23:00:00", "peak_night_speed": "low"})
    outside = ("outside", {"weather_entity": "weather.home_a", "weather_max_age": 90})
    house = ("house", {"room_sensors": DRY, "min_rooms": 3})
    cfg, b = build(UNIT, [sched, outside, house], UTC)
    assert cfg.quiet_hours == Window(time(23), time(7)) and cfg.peak_night_speed is Speed.LOW
    assert cfg.input_max_age["outdoor_weather"] == timedelta(minutes=90)
    assert b.weather == "weather.home_a"


def test_base_speed_default_without_the_key_or_the_subentry() -> None:
    house = ("house", {"room_sensors": DRY})
    cfg, _ = build(UNIT, [wet("WC"), house], UTC)  # no schedule subentry
    assert cfg.base_speed is Speed.MEDIUM
    cfg, _ = build(UNIT, [wet("WC"), ("schedule", {"quiet_start": "23:00:00"}), house], UTC)
    assert cfg.base_speed is Speed.MEDIUM  # no base_speed key: the default


def test_base_speed_from_the_schedule_subentry() -> None:
    house = ("house", {"room_sensors": DRY})
    cfg, _ = build(UNIT, [wet("WC"), ("schedule", {"base_speed": "low"}), house], UTC)
    assert cfg.base_speed is Speed.LOW


def test_house_max_age_is_for_room_sensors_only() -> None:
    house = ("house", {"room_sensors": DRY, "max_age": 20})
    cfg, _ = build(UNIT, [wet("WC"), house], UTC)
    assert all(cfg.room_max_age[d] == timedelta(minutes=20) for d in DRY)
    # The unit inputs keep the engine default.
    assert cfg.age("unit_speed") == timedelta(minutes=60)
    assert cfg.age("unit_fault") == timedelta(minutes=45)
    assert cfg.age("indoor_temp") == timedelta(minutes=45)


HOUSE = ("house", {"room_sensors": DRY})


@pytest.mark.parametrize(
    ("subs", "match"),
    [
        ([wet("WC"), wet("wc"), HOUSE], "room 'wc' configured twice"),
        ([HOUSE, HOUSE], "more than one house subentry"),
        ([wet("WC", 5.0, 6.0), HOUSE], "off_below"),
        ([wet("WC"), wet("Bath", humidity_sensor="sensor.wc_rh"), HOUSE], "sensor.wc_rh"),
        ([wet("A", humidity_sensor=DRY[0]), HOUSE], "sensor.room_a_rh configured twice"),
    ],
)
def test_build_errors(subs, match: str) -> None:
    with pytest.raises(ValueError, match=match) as err:
        build(UNIT, subs, UTC)
    assert not isinstance(err.value, Incomplete)


@pytest.mark.parametrize(
    ("subs", "match"),
    [
        ([wet("WC"), wet("Kitchen")], "no house configured"),
        ([wet("WC"), ("house", {"room_sensors": DRY[:2]})], "min_rooms 4 > 3 configured rooms"),
    ],
)
def test_build_incomplete(subs, match: str) -> None:
    with pytest.raises(Incomplete, match=match):
        build(UNIT, subs, UTC)


def test_validate() -> None:
    assert validate("wet_room", wet("WC")[1]) is None
    assert validate("wet_room", wet(" ")[1]) == "invalid_room"
    assert validate("wet_room", wet("WC", 5.0, 6.0)[1]) == "off_above_on"
    assert validate("house", {"start_delta": 0.5}) == "hold_above_start"


def test_translations_en_and_pt_have_the_same_keys() -> None:
    import json
    from pathlib import Path

    def keys(d: dict, prefix: str = "") -> set[str]:
        out = set()
        for k, v in d.items():
            out |= keys(v, f"{prefix}{k}.") if isinstance(v, dict) else {prefix + k}
        return out

    t = Path(__file__).parent.parent / "custom_components/ventilation_manager/translations"
    en, pt = (json.loads((t / f"{n}.json").read_text()) for n in ("en", "pt"))
    assert keys(en) == keys(pt)


def test_occupancy_defaults_and_bindings() -> None:
    cfg, b = build(UNIT, [wet("WC"), HOUSE], UTC)
    assert (b.away_helper, b.party_helper, b.arrival, b.travel_calendar, b.family_calendar) == (
        None,
    ) * 5
    assert (b.party_keywords, b.trackers, b.co2) == ((), (), None)
    assert b.tracker_max_age == timedelta(hours=4)  # the engine default
    assert cfg.age("co2") == timedelta(minutes=45)  # the engine default
    occ = (
        "occupancy",
        {
            "away_helper": "input_boolean.away_switch",
            "party_helper": "input_boolean.party_switch",
            "arrival_entity": "input_datetime.arrival_time",
            "travel_calendar": "calendar.travel_cal",
            "family_calendar": "calendar.family_cal",
            "party_keywords": " party , ,fest ",
            "trackers_owntracks": ["device_tracker.own_a"],
            "trackers_companion": ["device_tracker.comp_b"],
            "trackers_other": ["device_tracker.other_c"],
            "tracker_max_age": 120,
            "co2_sensor": "sensor.hall_co2",
            "co2_max_age": 30,
        },
    )
    cfg, b = build(UNIT, [wet("WC"), HOUSE, occ], UTC)
    assert (b.away_helper, b.party_helper, b.arrival) == (
        "input_boolean.away_switch",
        "input_boolean.party_switch",
        "input_datetime.arrival_time",
    )
    assert (b.travel_calendar, b.family_calendar, b.co2) == (
        "calendar.travel_cal",
        "calendar.family_cal",
        "sensor.hall_co2",
    )
    assert b.party_keywords == ("party", "fest")
    assert b.trackers == (
        ("device_tracker.own_a", TrackerKind.OWNTRACKS),
        ("device_tracker.comp_b", TrackerKind.COMPANION),
        ("device_tracker.other_c", TrackerKind.OTHER),
    )
    assert b.tracker_max_age == timedelta(minutes=120)
    assert cfg.age("co2") == timedelta(minutes=30)


def test_occupancy_tracker_twice_is_an_error() -> None:
    occ = (
        "occupancy",
        {
            "trackers_owntracks": ["device_tracker.own_a"],
            "trackers_other": ["device_tracker.own_a"],
        },
    )
    with pytest.raises(ValueError, match="twice"):
        build(UNIT, [wet("WC"), HOUSE, occ], UTC)
