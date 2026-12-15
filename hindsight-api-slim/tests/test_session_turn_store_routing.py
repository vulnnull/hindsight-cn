"""A memories store that keeps a bank's session turns itself (``MemoriesExtension.session_turn_store``).

The sessions service routes every turn call per bank, and a bank export/import moves that bank's
turns through its store. No database: the store is an in-memory one, the sessions table a stub.
"""

from datetime import datetime, timezone
from typing import Any

import pytest

from hindsight_api.engine import memories as memories_mod
from hindsight_api.engine.sessions.models import AssistantTurn, SessionTurn, ToolTurn, UserTurn
from hindsight_api.engine.sessions.turns import (
    DROPPED_ROLE,
    RoutedTurnStore,
    TurnSearch,
    TurnStore,
    iter_store_turn_rows,
    restore_store_turns,
    turn_snippet,
)

AT = datetime(2026, 12, 1, tzinfo=timezone.utc)


class MemoryTurnStore(TurnStore):
    """Turns in a dict, plus whether each append asked for searchable tool output."""

    def __init__(self) -> None:
        self.turns: dict[tuple[str, str], list[SessionTurn]] = {}
        self.appends: list[bool] = []
        self.calls: list[str] = []

    async def append(self, conn: Any, bank_id: str, session_id: str, turns: list, *, index_tool_output: bool) -> None:
        self.calls.append("append")
        self.appends.append(index_tool_output)
        self.turns.setdefault((bank_id, session_id), []).extend(turns)

    async def read(self, bank_id: str, session_id: str, *, from_seq: int, to_seq: int | None, limit: int) -> list:
        self.calls.append("read")
        got = [t for t in self.turns.get((bank_id, session_id), []) if t.seq >= from_seq]
        return [t for t in got if to_seq is None or t.seq <= to_seq][:limit]

    async def search(self, bank_id: str, search: TurnSearch) -> Any:
        self.calls.append("search")

    async def stored_ids(self, conn: Any, bank_id: str, session_id: str, message_ids: list[str]) -> set[str]:
        self.calls.append("stored_ids")
        return set()

    async def message_id_at(self, conn: Any, bank_id: str, session_id: str, seq: int) -> str | None:
        self.calls.append("message_id_at")
        return None

    async def drop_up_to(self, bank_id: str, session_id: str, seq: int, *, ids_kept: int) -> None:
        self.calls.append("drop_up_to")

    async def delete_session(self, conn: Any, bank_id: str, session_id: str) -> None:
        self.calls.append("delete_session")

    async def bank_deleted(self, bank_id: str) -> None:
        self.calls.append("bank_deleted")


class _Memories:
    """The one method the routing asks: bank "own" keeps its turns in ``own``."""

    def __init__(self, own: TurnStore) -> None:
        self.own = own

    def session_turn_store(self, bank_id: str) -> TurnStore | None:
        return self.own if bank_id == "own" else None


class _SessionsTable:
    """The ``sessions`` rows the export reads a store-kept bank's session list from."""

    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows

    async def fetch(self, sql: str, bank_id: str) -> list[dict]:
        return self.rows


@pytest.fixture
def stores(monkeypatch: pytest.MonkeyPatch) -> tuple[MemoryTurnStore, MemoryTurnStore]:
    own, pg = MemoryTurnStore(), MemoryTurnStore()
    monkeypatch.setattr(memories_mod, "_memories", _Memories(own))
    return own, pg


async def _every_call(store: TurnStore, bank_id: str) -> None:
    await store.append(None, bank_id, "s", [], index_tool_output=True)
    await store.read(bank_id, "s", from_seq=1, to_seq=None, limit=10)
    await store.search(bank_id, TurnSearch(query="q", limit=5))
    await store.stored_ids(None, bank_id, "s", ["m"])
    await store.message_id_at(None, bank_id, "s", 1)
    await store.drop_up_to(bank_id, "s", 1, ids_kept=0)
    await store.delete_session(None, bank_id, "s")
    await store.bank_deleted(bank_id)


EVERY_CALL = ["append", "read", "search", "stored_ids", "message_id_at", "drop_up_to", "delete_session", "bank_deleted"]


async def test_each_call_goes_to_the_store_of_its_bank(stores):
    own, pg = stores
    routed = RoutedTurnStore(pg)

    await _every_call(routed, "own")
    assert own.calls == EVERY_CALL and pg.calls == []

    await _every_call(routed, "other")
    assert pg.calls == EVERY_CALL and own.calls == EVERY_CALL


async def test_an_exported_bank_imports_back_into_its_store_unchanged(stores):
    own, _ = stores
    turns = [
        UserTurn(seq=1, id="m1", at=AT, role="user", content="deploy on friday?"),
        AssistantTurn(seq=2, id="m2", at=AT, role="assistant", content="no, never on friday"),
        ToolTurn(seq=3, id="m3", at=AT, role="tool", content="build ok", tool_call_id="c1"),
    ]
    own.turns[("own", "s1")] = list(turns)
    table = _SessionsTable([{"session_id": "s1", "settings": '{"index_tool_output": false}'}])

    rows = [r async for page in iter_store_turn_rows(own, table, "own") for r in page]
    # A tool output the session kept unsearchable is exported without text, like the table's row.
    assert [r["text"] for r in rows] == ["deploy on friday?", "no, never on friday", None]

    target = MemoryTurnStore()
    dropped = {**rows[0], "seq": 0, "role": DROPPED_ROLE, "text": None, "data": "{}"}
    await restore_store_turns(target, "own", [dropped, *rows])

    assert target.turns[("own", "s1")] == turns
    # The unsearchable tool output is appended unsearchable again; the id-only stub is not restored.
    assert target.appends == [True, False]


def test_the_snippet_is_the_words_around_the_first_match():
    text = " ".join(f"w{i}" for i in range(100)) + " friday " + " ".join(f"x{i}" for i in range(100))
    words = turn_snippet(text, "Friday").split()
    assert "friday" in words
    assert len(words) == 32
    assert words.index("friday") == 16


def test_a_snippet_with_no_match_starts_at_the_beginning():
    assert turn_snippet("one two three", "missing") == "one two three"


async def test_a_store_without_its_own_turn_store_keeps_the_turns_in_postgres(monkeypatch: pytest.MonkeyPatch):
    """A duck-typed memories store (no ``session_turn_store``) routes every bank to Postgres."""
    monkeypatch.setattr(memories_mod, "_memories", object())
    pg = MemoryTurnStore()

    await _every_call(RoutedTurnStore(pg), "own")

    assert pg.calls == EVERY_CALL
