"""Runs the engine for one entry: reads the bound entities, calls `decide()` on each input
change and every minute, keeps the engine `State` across restarts, and feeds the entities."""

import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from homeassistant.const import UnitOfTemperature
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.core import State as HaState
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import DOMAIN, MODE_AUTO, MODE_HOLIDAY, MODE_MANUAL, MODES
from .engine.backtest import parse_speed
from .engine.bypass import decide_bypass
from .engine.decide import decide
from .engine.model import (
    Bypass,
    BypassDecision,
    Climate,
    Config,
    Decision,
    Inputs,
    Priority,
    Reading,
    Speed,
    State,
)
from .entry_config import Bindings
from .storage import dump_state, load_state

# While nothing is sent, the engine must not believe it sent: keep these State fields.
_COMMAND_FIELDS = ("last_command", "last_command_at", "prev_command")
# Timers that only run while the engine runs: cleared after a pause or a stale restore, so a
# confirm or debounce restarts instead of counting the time the engine did not see.
_SINCE_FIELDS = dict.fromkeys(
    (
        "house_above_since",
        "house_high_since",
        "house_high_off_since",
        "peak_off_since",
        "bypass_since",
    )
)

STORE_VERSION = 1
SAVE_DELAY = 10  # seconds
TICK = timedelta(minutes=1)
SHADOW_SAVE = 10  # counted shadow minutes between store writes
LOG_SIZE = 100  # decision log entries kept (one per change of the log key, see `_log`)
_SHADOW_COUNTS = ("agree", "disagree", "bypass_agree", "bypass_disagree")

_LOGGER = logging.getLogger(__name__)


class _Store(Store[dict[str, Any]]):
    async def _async_migrate_func(self, old_major: int, old_minor: int, old_data: dict) -> dict:
        # ponytail: version 1 only; a later version maps the old data here. Unknown: start fresh.
        return {}


def silence_issue_id(entry_id: str) -> str:
    return f"unit_silent_{entry_id}"


def store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    return _Store(hass, STORE_VERSION, f"{DOMAIN}.{entry_id}")


def _float(value: Any) -> float | None:
    try:
        return float(value)
    except TypeError, ValueError:
        return None


def _seen(s: HaState | None, value: Any) -> Reading:
    """A reading of `value`, last seen when the entity last reported (None: unknown)."""
    return Reading() if s is None or value is None else Reading(value, s.last_reported)


class Controller:
    """One engine per config entry."""

    def __init__(
        self, hass: HomeAssistant, entry_id: str, config: Config, bindings: Bindings, name: str
    ) -> None:
        self.hass = hass
        self.name = name
        self.issue_id = silence_issue_id(entry_id)
        self._heard_at = dt_util.utcnow()  # last report of the unit (start: now)
        self._silent = False
        self.config = config
        self.bindings = bindings
        self.store = store(hass, entry_id)
        self.state = State()
        self.mode = MODE_AUTO
        self.decision: Decision | None = None
        self.log: list[dict[str, Any]] = []
        # Shadow comparison: minutes where the engine's target and the unit agree (speed, and
        # bypass open against the position sensor).
        self.shadow: dict[str, Any] = {"since": None, **dict.fromkeys(_SHADOW_COUNTS, 0)}
        self.bypass: BypassDecision | None = None
        self.position: bool | None = None  # the bypass position sensor (None: unknown)
        self._position_fresh: bool | None = None
        self.unit_speed: Speed | None = None
        self._unit_fresh: Speed | None = None  # the unit speed within the unit max age
        self._unit_changed_at: datetime | None = None
        self._last_speed: Speed | None = None  # last speed that was not None
        self._listeners: list[Callable[[], None]] = []
        self._unsubs: list[Callable[[], None]] = []

    # --- lifecycle -------------------------------------------------------------------

    async def async_start(self) -> None:
        if data := await self.store.async_load():
            try:
                self.state = load_state(data.get("state", {}))
                saved_at = datetime.fromisoformat(data["saved_at"])
            except (AttributeError, KeyError, TypeError, ValueError) as err:
                _LOGGER.warning("Stored engine state not readable, starting fresh: %r", err)
                self.state, saved_at = State(), None
            if saved_at is None or dt_util.utcnow() - saved_at > self.config.max_age:
                self.state = replace(self.state, **_SINCE_FIELDS)
            if data.get("mode") in MODES:
                self.mode = data["mode"]
            if isinstance(data.get("log"), list):
                self.log = [e for e in data["log"] if isinstance(e, dict)][-LOG_SIZE:]
            shadow = data.get("shadow")
            if isinstance(shadow, dict):
                # A store from before the bypass has no bypass counts: they start at 0.
                counts = {k: shadow.get(k, 0) for k in _SHADOW_COUNTS}
                if all(type(v) is int and v >= 0 for v in counts.values()) and isinstance(
                    shadow.get("since"), str | None
                ):
                    self.shadow = {"since": shadow.get("since"), **counts}
        b = self.bindings
        watched = [
            e
            for e in (
                b.climate,
                b.indoor_temp,
                b.outdoor_rh,
                b.outdoor_temp,
                b.weather,
                b.bypass_position,
            )
            if e
        ] + list(b.rooms.values())
        self._unsubs = [
            async_track_state_change_event(self.hass, watched, self._on_change),
            async_track_time_interval(self.hass, self._on_tick, TICK),
        ]
        self.evaluate()

    async def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        # A reload starts a new controller that does not know the issue: it would never clear.
        ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
        await self.store.async_save(self._data())

    # --- entities --------------------------------------------------------------------

    @callback
    def add_listener(self, cb: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(cb)
        return lambda: self._listeners.remove(cb)

    @callback
    def set_mode(self, mode: str) -> None:
        if self.mode == MODE_MANUAL and mode != MODE_MANUAL:
            # A boost from before the pause would end at once and mark its rooms spent.
            self.state = replace(
                self.state,
                **_SINCE_FIELDS,
                boost_kind=None,
                boost_started=None,
                peak_rooms=frozenset(),
            )
        self.mode = mode
        self._save()
        self.evaluate()

    @callback
    def set_manual_until(self, until: datetime | None) -> None:
        """Hold the engine until `until` (None: clear the hold)."""
        self.state = replace(self.state, manual_until=until)
        self._save()
        self.evaluate()

    # --- evaluation ------------------------------------------------------------------

    @callback
    def _on_change(self, event: Event) -> None:
        self.evaluate()

    @callback
    def _on_tick(self, now: datetime) -> None:
        self.evaluate()
        self._compare()

    def _compare(self) -> None:
        """Count one minute of shadow comparison (only when the target and a fresh unit speed
        are known). Saved every `SHADOW_SAVE` counted minutes and with any other store write.
        ponytail: HA stop does not unload the entry; a restart or crash loses up to
        `SHADOW_SAVE` minutes (a reload saves on stop)."""
        before = sum(self.shadow[k] for k in _SHADOW_COUNTS)
        target = self.decision and self.decision.target
        if target is not None and self._unit_fresh is not None:
            self.shadow["agree" if target == self._unit_fresh else "disagree"] += 1
        if (agree := self._bypass_agree()) is not None:
            self.shadow["bypass_agree" if agree else "bypass_disagree"] += 1
        after = sum(self.shadow[k] for k in _SHADOW_COUNTS)
        if after == before:
            return
        self.shadow["since"] = self.shadow["since"] or dt_util.utcnow().isoformat()
        # A tick can count 2 minutes (speed and bypass): save when a multiple is crossed.
        if after // SHADOW_SAVE != before // SHADOW_SAVE:
            self._save()

    def _bypass_agree(self) -> bool | None:
        """Only an open target is compared: the engine cannot know what Auto does."""
        target = self.bypass and self.bypass.target
        if target is not Bypass.OPEN or self._position_fresh is None:
            return None
        return self._position_fresh

    @callback
    def evaluate(self) -> None:
        inputs = self._inputs(dt_util.utcnow())
        self.unit_speed = inputs.unit_speed.value
        self._unit_fresh = inputs.unit_speed.fresh(inputs.now, self.config.age("unit_speed"))
        position = self._position()
        self.position = position.value
        self._position_fresh = position.fresh(inputs.now, self.config.age("unit_speed"))
        bypass = None
        if self.mode == MODE_MANUAL:
            decision = Decision(None, None, "mode manual", Priority.MANUAL)
            if self.config.bypass is not None:
                bypass = BypassDecision(None, None, "bypass: mode manual")
        else:
            # Holiday: low base, no schedule slots; peaks, house boost and safety still run.
            cfg = self.config
            if self.mode == MODE_HOLIDAY:
                cfg = replace(cfg, base_speed=Speed.LOW, schedule=())
            decision, state = decide(cfg, inputs, self.state)
            if self.mode == MODE_HOLIDAY:
                decision = replace(decision, reason=f"holiday: {decision.reason}")
            if not self.bindings.send:
                state = replace(state, **{k: getattr(self.state, k) for k in _COMMAND_FIELDS})
            self._send(decision.speed)
            if cfg.bypass is not None:
                # Holiday runs the bypass rule as usual (`cfg` keeps the bypass config).
                bypass, state = decide_bypass(cfg, inputs, state)
                b = self.bindings
                names = {Bypass.OPEN: b.bypass_open, Bypass.AUTO: b.bypass_auto}
                if bypass.command is not None:
                    self._send(names[bypass.command], what=f"bypass {bypass.command}")
            if state != self.state:
                self.state = state
                self._save()
        self.decision = decision
        self.bypass = bypass
        self._log(inputs.now, decision, inputs)
        self._check_silence(inputs.now)
        for cb in list(self._listeners):
            cb()

    def _send(self, command: str | None, what: str | None = None) -> None:
        """The only command path: a remote command (a speed, or a bypass command name). Off
        while the entry's `send_commands` is off (shadow). Besides the engine's own check, it
        sends only while the unit is available and its last report is fresh."""
        if not self.bindings.send:
            return
        speed = what or command  # for the log lines
        if command is None:
            if what:
                _LOGGER.warning("No remote command name set for %s: not sent", what)
            return
        climate = self._get(self.bindings.climate)
        if (
            climate is None
            or climate.state in ("unavailable", "unknown")
            or dt_util.utcnow() - climate.last_reported > self.config.age("unit_speed")
        ):
            _LOGGER.debug("Unit unavailable or stale: %s not sent", speed)
            return
        if self.bindings.remote is None:
            _LOGGER.warning("No remote entity bound: cannot send %s", speed)
            return
        self.hass.async_create_task(
            self.hass.services.async_call(
                "ramses_cc",
                "send_command",
                {"entity_id": self.bindings.remote, "command": str(command)},
            )
        )

    def _check_silence(self, now: datetime) -> None:
        """A repair issue while the unit has not reported for `bindings.silence`."""
        climate = self._get(self.bindings.climate)
        if climate is not None and climate.state not in ("unavailable", "unknown"):
            self._heard_at = max(self._heard_at, climate.last_reported)
        silent = now - self._heard_at > self.bindings.silence
        if silent == self._silent:
            return
        self._silent = silent
        if not silent:
            ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            self.issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="unit_silent",
            translation_placeholders={
                "name": self.name,
                "minutes": str(int(self.bindings.silence.total_seconds() // 60)),
            },
        )

    def _log(self, now: datetime, d: Decision, inputs: Inputs) -> None:
        # The reason has live numbers: it is data, not part of the change key.
        # The CO2 value is data too.
        bypass = self.bypass
        # An entry stored before the occupancy key has no "occupancy": the first decision
        # after the upgrade adds one entry (accepted).
        key = {
            "speed": d.speed,
            "target": d.target,
            "priority": d.priority.name.lower(),
            "occupancy": inputs.occupancy.value,
            "unit": self.unit_speed,
            "bypass_target": bypass and bypass.target,
            "bypass_unit": self.position,
        }
        if self.log and {k: self.log[-1].get(k) for k in key} == key:
            return
        unit = self._unit_fresh  # a stale unit speed neither agrees nor disagrees
        agree = None if d.target is None or unit is None else d.target == unit
        self.log = [
            *self.log[-(LOG_SIZE - 1) :],
            {
                "at": now.isoformat(),
                **key,
                "agree": agree,
                "bypass_agree": self._bypass_agree(),
                "reason": d.reason,
                "bypass_reason": bypass and bypass.reason,
                "occupancy_source": inputs.occupancy_source,
                "co2": inputs.co2.fresh(inputs.now, self.config.age("co2")),
            },
        ]
        self._save()

    def _save(self) -> None:
        self.store.async_delay_save(self._data, SAVE_DELAY)

    def _data(self) -> dict[str, Any]:
        return {
            "state": dump_state(self.state),
            "mode": self.mode,
            "log": self.log,
            "shadow": self.shadow,
            "saved_at": dt_util.utcnow().isoformat(),
        }

    # --- inputs ----------------------------------------------------------------------

    def _position(self) -> Reading[bool]:
        s = self._get(self.bindings.bypass_position)
        return _seen(s, {"on": True, "off": False}.get(s.state) if s else None)

    def _get(self, entity_id: str | None) -> HaState | None:
        return self.hass.states.get(entity_id) if entity_id else None

    def _number(self, entity_id: str | None) -> Reading[float]:
        s = self._get(entity_id)
        return _seen(s, s and _float(s.state))

    def _celsius(self, entity_id: str | None) -> Reading[float]:
        s = self._get(entity_id)
        value = s and _float(s.state)
        unit = s and s.attributes.get("unit_of_measurement")
        if value is not None and unit in TemperatureConverter.VALID_UNITS:
            value = TemperatureConverter.convert(value, unit, UnitOfTemperature.CELSIUS)
        return _seen(s, value)

    def _inputs(self, now: datetime) -> Inputs:
        b = self.bindings
        climate = self._get(b.climate)
        speed = climate and parse_speed(climate.attributes.get("fan_mode"))
        if speed is not None:
            # A gap (None) is not a change, and nor is the first reading after a restart.
            # ponytail: the change time lives in memory; a restart forgets a manual change.
            if self._last_speed is not None and speed != self._last_speed:
                self._unit_changed_at = climate.last_updated
            self._last_speed = speed
        weather = self._get(b.weather)
        w_temp = None
        if weather is not None and (t := _float(weather.attributes.get("temperature"))) is not None:
            unit = weather.attributes.get("temperature_unit", UnitOfTemperature.CELSIUS)
            w_temp = TemperatureConverter.convert(t, unit, UnitOfTemperature.CELSIUS)
        return Inputs(
            now=now,
            unit_speed=_seen(climate, speed),
            unit_speed_changed_at=self._unit_changed_at,
            # ponytail: no fault input is bound yet (the unit's fault entity is unknown).
            rooms={room: self._number(sensor) for room, sensor in b.rooms.items()},
            indoor_temp=self._celsius(b.indoor_temp),
            outdoor_unit=Climate(self._number(b.outdoor_rh), self._celsius(b.outdoor_temp)),
            outdoor_weather=Climate(
                _seen(weather, weather and _float(weather.attributes.get("humidity"))),
                _seen(weather, w_temp),
            ),
        )
