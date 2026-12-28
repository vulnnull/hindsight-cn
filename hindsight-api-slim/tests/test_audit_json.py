"""The audit row's JSON encoder."""

import json
import uuid
from datetime import datetime, timezone
from typing import Any

import pytest

from hindsight_api.engine.audit import _safe_json


def _nested(depth: int) -> list[Any]:
    value: list[Any] = []
    for _ in range(depth):
        value = [value]
    return value


# 300 is past pydantic_core's own depth limit, so it covers the stdlib fallback.
@pytest.mark.parametrize("depth", [1, 50, 199, 300])
@pytest.mark.parametrize("width", [1, 64, 1024])
def test_nested_arrays_round_trip(depth: int, width: int) -> None:
    data = {"arguments": [_nested(depth)] * width}
    encoded = _safe_json(data)
    assert encoded is not None
    assert json.loads(encoded) == data


def test_values_json_has_no_type_for() -> None:
    encoded = _safe_json(
        {
            "at": datetime(2026, 1, 1, tzinfo=timezone.utc),
            "id": uuid.UUID(int=1),
            "tags": {"a"},
            "score": float("nan"),
            "wide": 2**70,
            1: "int key",
        }
    )
    assert encoded is not None
    row = json.loads(encoded)
    assert datetime.fromisoformat(row.pop("at")) == datetime(2026, 1, 1, tzinfo=timezone.utc)
    # NaN has to become null: jsonb rejects the bare NaN the stdlib would write.
    assert row == {"id": str(uuid.UUID(int=1)), "tags": ["a"], "score": None, "wide": 2**70, "1": "int key"}


def test_none_is_not_encoded() -> None:
    assert _safe_json(None) is None
