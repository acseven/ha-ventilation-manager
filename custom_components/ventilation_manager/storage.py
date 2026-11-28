"""Engine `State` <-> JSON for `helpers.storage.Store`. No Home Assistant imports."""

from dataclasses import fields
from enum import Enum
from types import UnionType
from typing import Any, Union, get_args, get_origin, get_type_hints

from .engine.model import State

_HINTS = get_type_hints(State)


def _enc(v: Any) -> Any:
    if hasattr(v, "isoformat"):  # datetime (duck-typed: freezegun swaps the class in tests)
        return v.isoformat()
    if isinstance(v, frozenset):
        return sorted(v)
    if isinstance(v, Enum):
        return v.value
    return v


def _dec(hint: Any, v: Any) -> Any:
    if v is None:
        return None
    if get_origin(hint) in (Union, UnionType):
        (hint,) = [a for a in get_args(hint) if a is not type(None)]
    if get_origin(hint) is frozenset:
        return frozenset(v)
    if isinstance(hint, type) and issubclass(hint, Enum):
        return hint(v)
    if hasattr(hint, "fromisoformat"):  # datetime
        return hint.fromisoformat(v)
    return v


def dump_state(state: State) -> dict[str, Any]:
    return {f.name: _enc(getattr(state, f.name)) for f in fields(State)}


def load_state(data: dict[str, Any]) -> State:
    """Unknown keys are dropped, missing keys take the default (a field added later)."""
    names = {f.name for f in fields(State)}
    return State(**{k: _dec(_HINTS[k], v) for k, v in data.items() if k in names})
