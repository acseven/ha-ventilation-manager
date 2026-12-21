"""Config flow: one entry per unit (entry data); subentries wet_room, house, outside, schedule,
bypass, occupancy, climate."""

from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_NAME
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TimeSelector,
)
from homeassistant.util import dt as dt_util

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
    DOMAIN,
    SINGLE,
    SUB_BYPASS,
    SUB_CLIMATE,
    SUB_HOUSE,
    SUB_OCCUPANCY,
    SUB_OUTSIDE,
    SUB_SCHEDULE,
    SUB_WET_ROOM,
)
from .engine.model import Speed
from .entry_config import DEFAULTS, SILENCE_DEFAULT, Incomplete, build, room_key, validate


def _entity(domain: str, device_class: str | None = None, multiple: bool = False):
    cfg = EntitySelectorConfig(domain=domain, multiple=multiple)
    if device_class:
        cfg["device_class"] = device_class
    return EntitySelector(cfg)


def _number(lo: float, hi: float, step: float, unit: str) -> NumberSelector:
    return NumberSelector(
        NumberSelectorConfig(
            min=lo, max=hi, step=step, unit_of_measurement=unit, mode=NumberSelectorMode.BOX
        )
    )


_MINUTES = _number(1, 1440, 1, "min")
_PP = _number(0, 50, 0.5, "%")
_GM3 = _number(0, 10, 0.1, "g/m³")
_HUMIDITY = _entity("sensor", "humidity")
_TEMP = _entity("sensor", "temperature")


def _unit_fields() -> dict:
    return {
        vol.Required(CONF_CLIMATE): _entity("climate"),
        vol.Optional(CONF_REMOTE): _entity("remote"),
        vol.Optional(CONF_INDOOR_TEMP): _TEMP,
        # At least the unit's 60-min stale limit: the issue text says the engine holds.
        vol.Required(CONF_SILENCE, default=SILENCE_DEFAULT): _number(60, 1440, 1, "min"),
        vol.Required(CONF_SEND, default=False): BooleanSelector(),
    }


def _schema(kind: str) -> vol.Schema:
    d = DEFAULTS[kind]
    if kind == SUB_WET_ROOM:
        fields = {
            vol.Required(CONF_ROOM): TextSelector(),
            vol.Required(CONF_SENSOR): _HUMIDITY,
            vol.Required(CONF_ON_ABOVE, default=d[CONF_ON_ABOVE]): _PP,
            vol.Required(CONF_OFF_BELOW, default=d[CONF_OFF_BELOW]): _PP,
            vol.Required(CONF_MAX_AGE, default=d[CONF_MAX_AGE]): _MINUTES,
        }
    elif kind == SUB_HOUSE:
        fields = {
            vol.Required(CONF_ROOMS): _entity("sensor", "humidity", multiple=True),
            vol.Optional(CONF_SLOW_ROOMS, default=d[CONF_SLOW_ROOMS]): _entity(
                "sensor", "humidity", multiple=True
            ),
            vol.Required(CONF_MAX_AGE, default=d[CONF_MAX_AGE]): _MINUTES,
            vol.Required(CONF_SLOW_MAX_AGE, default=d[CONF_SLOW_MAX_AGE]): _MINUTES,
            vol.Required(CONF_MIN_ROOMS, default=d[CONF_MIN_ROOMS]): _number(1, 20, 1, "rooms"),
            vol.Required(CONF_START_DELTA, default=d[CONF_START_DELTA]): _GM3,
            vol.Required(CONF_HOLD_DELTA, default=d[CONF_HOLD_DELTA]): _GM3,
            vol.Required(CONF_CONFIRM, default=d[CONF_CONFIRM]): _MINUTES,
        }
    elif kind == SUB_OUTSIDE:
        fields = {
            vol.Optional(CONF_OUT_RH): _HUMIDITY,
            vol.Optional(CONF_OUT_TEMP): _TEMP,
            vol.Required(CONF_MAX_AGE, default=d[CONF_MAX_AGE]): _MINUTES,
            vol.Optional(CONF_WEATHER): _entity("weather"),
            vol.Required(CONF_WEATHER_MAX_AGE, default=d[CONF_WEATHER_MAX_AGE]): _MINUTES,
        }
    elif kind == SUB_BYPASS:
        celsius = _number(-10, 40, 0.5, "°C")
        fields = {
            vol.Optional(CONF_BYPASS_POSITION): _entity("binary_sensor"),
            vol.Required(CONF_SETPOINT, default=d[CONF_SETPOINT]): celsius,
            vol.Required(CONF_MARGIN, default=d[CONF_MARGIN]): _number(
                1.5, 10, 0.5, "K"
            ),  # above the 1 K release hysteresis
            vol.Required(CONF_MIN_OUTDOOR, default=d[CONF_MIN_OUTDOOR]): celsius,
            vol.Optional(CONF_OPEN_CMD): TextSelector(),
            vol.Optional(CONF_AUTO_CMD): TextSelector(),
            vol.Required(CONF_DAILY_RELEASE, default=d[CONF_DAILY_RELEASE]): BooleanSelector(),
        }
    elif kind == SUB_OCCUPANCY:
        trackers = _entity("device_tracker", multiple=True)
        fields = {
            vol.Optional(CONF_AWAY_HELPER): _entity("input_boolean"),
            vol.Optional(CONF_PARTY_HELPER): _entity("input_boolean"),
            vol.Optional(CONF_ARRIVAL): _entity("input_datetime"),
            vol.Optional(CONF_TRAVEL_CAL): _entity("calendar"),
            vol.Optional(CONF_FAMILY_CAL): _entity("calendar"),
            vol.Optional(CONF_PARTY_WORDS, default=d[CONF_PARTY_WORDS]): TextSelector(),
            vol.Optional(CONF_TRACKERS_OWNTRACKS): trackers,
            vol.Optional(CONF_TRACKERS_COMPANION): trackers,
            vol.Optional(CONF_TRACKERS_OTHER): trackers,
            vol.Required(CONF_TRACKER_AGE, default=d[CONF_TRACKER_AGE]): _number(
                30, 1440, 1, "min"
            ),
            vol.Optional(CONF_CO2): _entity("sensor", "carbon_dioxide"),
            vol.Required(CONF_CO2_MAX_AGE, default=d[CONF_CO2_MAX_AGE]): _MINUTES,
        }
    elif kind == SUB_CLIMATE:
        fields = {
            vol.Optional(CONF_HVAC_UNITS): _entity("climate", multiple=True),
            vol.Optional(CONF_HVAC_POWER): _entity("sensor", "power"),
            vol.Required(CONF_HVAC_CAP, default=d[CONF_HVAC_CAP]): _number(10, 35, 0.5, "°C"),
        }
    else:  # SUB_SCHEDULE
        speeds = SelectSelector(
            SelectSelectorConfig(
                options=[Speed.LOW, Speed.MEDIUM, Speed.HIGH], translation_key="speed"
            )
        )
        fields = {
            vol.Required(CONF_BASE_SPEED, default=d[CONF_BASE_SPEED]): speeds,
            vol.Required(CONF_QUIET_START, default=d[CONF_QUIET_START]): TimeSelector(),
            vol.Required(CONF_QUIET_END, default=d[CONF_QUIET_END]): TimeSelector(),
            vol.Required(CONF_NIGHT_START, default=d[CONF_NIGHT_START]): TimeSelector(),
            vol.Required(CONF_NIGHT_END, default=d[CONF_NIGHT_END]): TimeSelector(),
            vol.Required(CONF_NIGHT_SPEED, default=d[CONF_NIGHT_SPEED]): speeds,
        }
    return vol.Schema(fields)


class VentilationConfigFlow(ConfigFlow, domain=DOMAIN):
    """One entry per ventilation unit (keyed by its climate entity)."""

    VERSION = 1

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        return _FLOWS

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            await self.async_set_unique_id(user_input[CONF_CLIMATE])
            self._abort_if_unique_id_configured()
            name = user_input.pop(CONF_NAME)
            return self.async_create_entry(title=name, data=user_input)
        schema = vol.Schema({vol.Required(CONF_NAME): TextSelector(), **_unit_fields()})
        return self.async_show_form(step_id="user", data_schema=schema)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the unit entities. The climate entity is the unique id: both move together
        in one update (plain `async_update_and_abort`; the update listener reloads)."""
        entry = self._get_reconfigure_entry()
        if user_input is not None:
            climate = user_input[CONF_CLIMATE]
            if any(
                e.unique_id == climate and e.entry_id != entry.entry_id
                for e in self._async_current_entries(include_ignore=False)
            ):
                return self.async_abort(reason="already_configured")
            return self.async_update_and_abort(entry, unique_id=climate, data=user_input)
        schema = self.add_suggested_values_to_schema(vol.Schema(_unit_fields()), entry.data)
        return self.async_show_form(step_id="reconfigure", data_schema=schema)


def _house_sensors(data: Mapping[str, Any]) -> list[str]:
    return [*data.get(CONF_ROOMS, []), *data.get(CONF_SLOW_ROOMS, [])]


class _SubentryFlow(ConfigSubentryFlow):
    """Add or reconfigure one subentry. Plain `async_update_and_abort`: the entry's update
    listener reloads it (never the reload helpers together with the listener)."""

    kind: str

    def _check(self, data: Mapping[str, Any], current: str | None) -> tuple[str, str] | None:
        """Return (error key, detail) or None. Checks the form alone, then the whole entry
        with this subentry in it (`build`)."""
        if error := validate(self.kind, data):
            return error, ""
        entry = self._get_entry()
        others = [
            (s.subentry_type, s.data) for sid, s in entry.subentries.items() if sid != current
        ]
        if self.kind == SUB_WET_ROOM and room_key(data[CONF_ROOM]) in {
            room_key(d[CONF_ROOM]) for kind, d in others if kind == SUB_WET_ROOM
        }:
            return "room_exists", ""
        if clash := self._wet_room_clash(data, others):
            return "sensor_in_wet_room", clash
        subs = [*others, (self.kind, data)]
        try:
            build(entry.data, subs, dt_util.get_default_time_zone())
        except Incomplete as err:
            # Too few rooms is the house form's error (min_rooms is set there); a wet room
            # added to an incomplete entry only brings it closer.
            if self.kind == SUB_HOUSE:
                return "invalid_config", str(err)
        except ValueError as err:
            return "invalid_config", str(err)
        return None

    def _wet_room_clash(
        self, data: Mapping[str, Any], others: list[tuple[str, Mapping[str, Any]]]
    ) -> str | None:
        """Name of a sensor that would be both a wet-room sensor and a house room sensor
        (from either side), else None. The friendly name if the state exists, else the id."""
        wet = {d[CONF_SENSOR] for kind, d in others if kind == SUB_WET_ROOM}
        house = {s for kind, d in others if kind == SUB_HOUSE for s in _house_sensors(d)}
        if self.kind == SUB_WET_ROOM:
            wet = {data[CONF_SENSOR]}
        elif self.kind == SUB_HOUSE:
            house = set(_house_sensors(data))
        for sensor in sorted(wet & house):
            state = self.hass.states.get(sensor)
            return state.name if state else sensor
        return None

    def _title(self, data: Mapping[str, Any]) -> str | None:
        return data[CONF_ROOM] if self.kind == SUB_WET_ROOM else None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        entry = self._get_entry()
        if self.kind in SINGLE and any(
            s.subentry_type == self.kind for s in entry.subentries.values()
        ):
            return self.async_abort(reason="already_configured")
        errors: dict[str, str] = {}
        detail = ""
        if user_input is not None:
            if not (error := self._check(user_input, None)):
                title = self._title(user_input) or self.kind
                return self.async_create_entry(title=title, data=user_input)
            errors["base"], detail = error
        schema = _schema(self.kind)
        if user_input is not None:
            schema = self.add_suggested_values_to_schema(schema, user_input)
        return self.async_show_form(
            step_id="user",
            data_schema=schema,
            errors=errors,
            description_placeholders={"error": detail},
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        sub = self._get_reconfigure_subentry()
        errors: dict[str, str] = {}
        detail = ""
        if user_input is not None:
            if not (error := self._check(user_input, sub.subentry_id)):
                return self.async_update_and_abort(
                    self._get_entry(),
                    sub,
                    data=user_input,
                    title=self._title(user_input) or sub.title,
                )
            errors["base"], detail = error
        schema = self.add_suggested_values_to_schema(_schema(self.kind), user_input or sub.data)
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=schema,
            errors=errors,
            description_placeholders={"error": detail},
        )


_FLOWS: dict[str, type[ConfigSubentryFlow]] = {
    kind: type(f"{kind}SubentryFlow", (_SubentryFlow,), {"kind": kind})
    for kind in (
        SUB_WET_ROOM,
        SUB_HOUSE,
        SUB_OUTSIDE,
        SUB_SCHEDULE,
        SUB_BYPASS,
        SUB_OCCUPANCY,
        SUB_CLIMATE,
    )
}
