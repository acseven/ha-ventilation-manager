"""State round trip through JSON (no Home Assistant needed)."""

import json
from datetime import UTC, datetime

from custom_components.ventilation_manager.engine.model import BoostKind, Speed, State
from custom_components.ventilation_manager.storage import dump_state, load_state


def test_state_round_trip() -> None:
    t = datetime(2026, 1, 2, 3, 4, tzinfo=UTC)
    state = State(
        boost_kind=BoostKind.PEAK,
        boost_started=t,
        peak_on=frozenset({"wc", "bath"}),
        house_high=True,
        party_high=True,
        away_active=True,
        away_since=t,
        arrival_latched_at=t,
        last_command=Speed.HIGH,
        last_command_at=t,
        mean_rooms=frozenset(),
    )
    assert load_state(json.loads(json.dumps(dump_state(state)))) == state
    assert load_state({}) == State()
    assert load_state({"gone_field": 1, "house_high": True}) == State(house_high=True)
