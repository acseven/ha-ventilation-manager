"""Diagnostics: config, engine state and decision log. Entity ids, room names and titles are
replaced by labels (`entity_1`, `room_1`), also inside the engine's reason text."""

import re
from dataclasses import asdict
from typing import Any

from homeassistant.core import HomeAssistant

from . import VentConfigEntry
from .const import CONF_ROOM, SUB_WET_ROOM
from .entry_config import room_key
from .storage import dump_state

SHADOW_LAST = 10  # disagreements shown in the shadow summary
_ENTITY_ID = re.compile(r"\b[a-z_]+\.[a-z0-9_]+\b")


def _private(entry: VentConfigEntry) -> dict[str, str]:
    """Private string -> label. Room names and keys, then every entity id in the config."""
    subs: dict[str, str] = {}
    rooms = [s for s in entry.subentries.values() if s.subentry_type == SUB_WET_ROOM]
    for i, sub in enumerate(rooms, 1):
        room = sub.data.get(CONF_ROOM, "")
        for name in (sub.title, room, room_key(room)):
            if name:
                subs[name] = f"room_{i}"
    found: list[str] = []
    for data in (entry.data, *(s.data for s in entry.subentries.values())):
        for value in data.values():
            for v in value if isinstance(value, list) else [value]:
                if isinstance(v, str) and _ENTITY_ID.fullmatch(v):
                    found.append(v)
    for i, eid in enumerate(dict.fromkeys(found), 1):
        subs[eid] = f"entity_{i}"
    return subs


def _scrub(obj: Any, pattern: re.Pattern[str] | None, subs: dict[str, str]) -> Any:
    if isinstance(obj, str):
        return pattern.sub(lambda m: subs[m.group(0)], obj) if pattern else obj
    if isinstance(obj, dict):
        return {_scrub(k, pattern, subs): _scrub(v, pattern, subs) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [_scrub(v, pattern, subs) for v in obj]
    return obj


def _rate(agree: int, disagree: int) -> tuple[int, float | None]:
    minutes = agree + disagree
    return minutes, round(agree / minutes, 3) if minutes else None


def _shadow(counts: dict[str, Any], log: list[dict[str, Any]]) -> dict[str, Any]:
    """Agreement of the engine's target with the unit's speed, per minute, and the last
    disagreements in the decision log. The bypass has its own rate (open targets only)."""
    minutes, agreement = _rate(counts["agree"], counts["disagree"])
    b_minutes, b_agreement = _rate(counts["bypass_agree"], counts["bypass_disagree"])
    return {
        "since": counts["since"],
        "minutes": minutes,
        "agreement": agreement,
        "disagreements": [e for e in log if e.get("agree") is False][-SHADOW_LAST:],
        "bypass": {
            "minutes": b_minutes,
            "agreement": b_agreement,
            "disagreements": [e for e in log if e.get("bypass_agree") is False][-SHADOW_LAST:],
        },
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: VentConfigEntry
) -> dict[str, Any]:
    subs = _private(entry)
    # Longest first, whole words only, so a room key does not cut into a longer word.
    keys = sorted(subs, key=len, reverse=True)
    pattern = (
        re.compile(r"(?<![\w.])(" + "|".join(map(re.escape, keys)) + r")(?![\w])") if keys else None
    )
    controller = entry.runtime_data.controller
    data: dict[str, Any] = {
        "entry": {"data": dict(entry.data), "title": "**REDACTED**"},
        "subentries": [
            {"type": s.subentry_type, "title": s.title, "data": dict(s.data)}
            for s in entry.subentries.values()
        ],
        "running": controller is not None,
    }
    if controller is not None:
        d = controller.decision
        data |= {
            "mode": controller.mode,
            "unit_speed": controller.unit_speed,
            "decision": None
            if d is None
            else {**asdict(d), "until": d.until and d.until.isoformat()},
            "bypass": controller.bypass and asdict(controller.bypass),
            "state": dump_state(controller.state),
            "log": controller.log,
            "shadow": _shadow(controller.shadow, controller.log),
        }
    return _scrub(data, pattern, subs)
