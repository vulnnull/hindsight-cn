"""Sessions: the append protocol, the watcher's checks and notes, and saving into the document.

The task backend is synchronous here, so a check or save an append queues runs before the append
returns. Reflect, retain and the decision model are stubbed: what they do with a moment is tested
elsewhere; this is about what the session does around them.
"""

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import pytest

from hindsight_api.engine.llm_trace import current_trace_context
from hindsight_api.engine.response_models import LLMCallTrace, MemoryFact, ReflectResult, TokenUsage
from hindsight_api.engine.sessions.models import SessionAppendRequest, SessionMessage, SessionOptions, SessionState
from hindsight_api.engine.sessions.turns import TurnSearch
from hindsight_api.engine.sessions.watch import QUESTION
from hindsight_api.extensions import OperationValidatorExtension, ValidationResult


def _bank() -> str:
    return f"sess-{uuid.uuid4().hex[:10]}"


def _req(*steps: dict, ack: int | None = None, **session) -> SessionAppendRequest:
    """One step per dict, for brevity (`text`; `tool`+`call_id`+`input`; `kind: tool_result`;
    `kind: state`; `kind: turn_end`), sent the way a client sends them: as OpenAI-style messages."""
    messages: list[SessionMessage] = []
    state, turn_end = None, False
    for e in steps:
        kind = e.get("kind", "message")
        if kind == "message":
            messages.append(SessionMessage(id=e["id"], role=e["role"], content=e["text"], timestamp=e.get("at")))
        elif kind == "tool_call":
            call = {"id": e["call_id"], "function": {"name": e["tool"], "arguments": json.dumps(e["input"])}}
            messages.append(SessionMessage(id=e["id"], role="assistant", tool_calls=[call]))
        elif kind == "tool_result":
            messages.append(
                SessionMessage(
                    id=e["id"],
                    role="tool",
                    tool_call_id=e["call_id"],
                    content=e["text"],
                    is_error=e.get("is_error", False),
                )
            )
        elif kind == "state":
            state = SessionState(**e["data"])
        elif kind == "turn_end":
            turn_end = True
    return SessionAppendRequest(
        messages=messages,
        state=state,
        turn_end=turn_end,
        acked_thought=ack,
        session=SessionOptions(**session) if session else None,
    )


def _edit(n: str, new_text: str) -> tuple[dict, dict, dict]:
    """An edit call, its result, and the agent saying what it did: that closes the batch of work, so
    the edit is checked with it."""
    return (
        {
            "id": f"e{n}",
            "role": "assistant",
            "kind": "tool_call",
            "tool": "Edit",
            "call_id": f"c{n}",
            "input": {"file_path": "p", "new_string": new_text},
        },
        {"id": f"r{n}", "role": "tool", "kind": "tool_result", "call_id": f"c{n}", "text": "ok"},
        {
            "id": f"s{n}",
            "role": "assistant",
            "text": f"I changed p ({n}) and will now run the whole test suite to check it.",
        },
    )


_JSON_COLUMNS = {
    "checks",
    "watch_state",
    "save_plan",
    "settings",
    "metadata",
}


async def _column(memory, bank: str, session: str, column: str) -> Any:
    """One column of the session's row, JSON parsed (the tests' only look under the API)."""
    backend = await memory._get_backend()
    async with backend.acquire() as conn:
        value = await conn.fetchval(
            f"SELECT {column} FROM sessions WHERE bank_id = $1 AND session_id = $2", bank, session
        )
        return conn.parse_json(value) if column in _JSON_COLUMNS else value


async def _turns(memory, bank: str, session: str, request_context) -> list[tuple[str, str]]:
    """The session's stored turns, as (role, content)."""
    page = await memory.sessions.read_turns(bank, session, limit=1000, request_context=request_context)
    return [(t.role, t.content) for t in page.items]


def _reflect_stub(answers: list[tuple[str, list[str]]], calls: list[dict]):
    """reflect_async that answers in order; each answer is (text, memory ids)."""

    async def reflect_async(**kwargs):
        # The trace the check bound around reflect: the real reflect's model calls land in it.
        trace = current_trace_context()
        calls.append({**kwargs, "trace_id": trace.trace_id if trace else None})
        text, ids = answers.pop(0) if answers else ("", [])
        return ReflectResult(
            text=text,
            abstained=not text,
            based_on={"observation": [MemoryFact(id=i, text="rule", fact_type="observation") for i in ids]},
            usage=TokenUsage(input_tokens=100, output_tokens=10, total_tokens=110),
            llm_trace=[LLMCallTrace(scope="final", duration_ms=5, input_tokens=100, output_tokens=10)],
        )

    return reflect_async


@pytest.fixture(autouse=True)
def _no_decision_model(request, monkeypatch):
    """No decision model unless a test sets one: a written note then goes out, whatever the env says."""
    if "memory" in request.fixturenames:
        monkeypatch.setattr(request.getfixturevalue("memory"), "_reflect_decision_model", lambda: None)


def _env(monkeypatch, name: str, value: str) -> None:
    """A server setting for this test only (the config cache is cleared again after it)."""
    from hindsight_api.config import clear_config_cache

    monkeypatch.setenv(name, value)
    clear_config_cache()


@pytest.fixture(autouse=True)
def _fresh_config(monkeypatch):
    """Sessions on (the default, pinned against a developer .env), and a fresh config after each test."""
    from hindsight_api.config import clear_config_cache

    monkeypatch.setenv("HINDSIGHT_API_ENABLE_SESSIONS", "true")
    clear_config_cache()
    yield
    clear_config_cache()


def test_sessions_are_on_by_default(monkeypatch):
    from hindsight_api.config import HindsightConfig

    monkeypatch.delenv("HINDSIGHT_API_ENABLE_SESSIONS")
    assert HindsightConfig.from_env().enable_sessions is True


async def test_sessions_turned_off_routes_answer_404_and_mcp_tools_refuse(memory, monkeypatch):
    from hindsight_api.api import create_app
    from hindsight_api.config import clear_config_cache
    from hindsight_api.mcp_tools import _list_sessions, _ToolError

    monkeypatch.setenv("HINDSIGHT_API_ENABLE_SESSIONS", "false")
    clear_config_cache()
    transport = httpx.ASGITransport(app=create_app(memory, initialize_memory=False))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get(f"/v1/default/banks/{_bank()}/sessions")
        assert r.status_code == 404 and "not enabled" in r.json()["detail"]
        assert (await c.get("/v1/version")).json()["features"]["sessions"] is False
    with pytest.raises(_ToolError, match="not enabled"):
        await _list_sessions(memory, None, _bank(), None, None, None, 10)


def _record_retains(memory, monkeypatch) -> list[dict]:
    submitted: list[dict] = []

    async def submit_async_retain(bank_id, contents, **kwargs):
        submitted.append({"bank_id": bank_id, "contents": contents, **kwargs})
        return {"operation_id": kwargs.get("operation_id")}

    monkeypatch.setattr(memory, "submit_async_retain", submit_async_retain)
    return submitted


def _lines(item: dict) -> list[tuple[str, str]]:
    return [(t["role"], t["content"]) for t in (json.loads(line) for line in item["content"].split("\n"))]


async def test_a_first_append_that_loses_a_deadlock_creating_its_bank_is_retried(memory, request_context, monkeypatch):
    """A session's first append creates the bank; that transaction can lose a deadlock to another bank's
    index DDL (#5830) and is redone whole instead of answering 500."""
    import asyncpg

    real = memory._ensure_bank_exists
    calls = 0

    async def deadlock_once(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise asyncpg.exceptions.DeadlockDetectedError("deadlock detected")
        return await real(*args, **kwargs)

    monkeypatch.setattr(memory, "_ensure_bank_exists", deadlock_once)
    bank = _bank()
    await memory.sessions.append(
        bank, "s1", _req({"id": "a", "role": "user", "text": "hi"}), request_context=request_context
    )
    assert calls == 2
    assert await _turns(memory, bank, "s1", request_context) == [("user", "hi")]


async def test_append_takes_each_message_once_and_a_retry_stores_nothing_twice(memory, request_context):
    bank = _bank()
    s = memory.sessions
    r = await s.append(
        bank,
        "s1",
        _req({"id": "a", "role": "user", "text": "hi"}, {"id": "b", "role": "assistant", "text": "hello"}),
        request_context=request_context,
    )
    assert r.thoughts == [] and not r.checking
    # The response was lost: the client sends the same messages again, plus a new one (twice).
    await s.append(
        bank,
        "s1",
        _req(
            {"id": "a", "role": "user", "text": "hi"},
            {"id": "b", "role": "assistant", "text": "hello"},
            {"id": "c", "role": "user", "text": "next"},
            {"id": "c", "role": "user", "text": "next"},
        ),
        request_context=request_context,
    )
    assert await _turns(memory, bank, "s1", request_context) == [
        ("user", "hi"),
        ("assistant", "hello"),
        ("user", "next"),
    ]
    summary = await s.get(bank, "s1", request_context=request_context)
    assert summary.message_count == 3 and summary.unsaved_turn_count == 3 and summary.saved_turn_count == 0
    assert summary.turn_count == 3
    assert summary.document_id == "session:s1" and not summary.settings.thoughts and summary.settings.document


async def test_openai_style_messages_are_stored_as_typed_turns_and_a_turn_end_counts_once(memory, api_client):
    """A client sends the messages it keeps as they are: content parts, tool calls with their arguments
    as a JSON string, tool messages, extra keys it does not know about. Each is one turn, read back
    typed by its role; the tool's output is kept."""
    bank = _bank()
    url = f"/v1/default/banks/{bank}/sessions/s1"
    body = {
        "messages": [
            {
                "id": "m1",
                "role": "user",
                "content": [{"type": "text", "text": "Fix the rounding of half cents"}],
                "name": "dan",
            },
            {
                "id": "m2",
                "role": "assistant",
                "content": "Looking at it.",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "terminal", "arguments": '{"command": "ls"}'},
                    },
                    {"id": "c2", "type": "function", "function": {"name": "write_file", "arguments": "not json"}},
                ],
            },
            {"id": "m3", "role": "tool", "tool_call_id": "c1", "content": "pay.py"},
        ],
        "turn_end": True,
    }
    assert (await api_client.post(url, json=body)).status_code == 200
    turns = (await api_client.get(f"/v1/default/banks/{bank}/sessions/s1/turns")).json()
    at = [t.pop("at") for t in turns["items"]]
    assert len(set(at)) == 1 and not turns["more"]
    assert turns["items"] == [
        {"seq": 1, "id": "m1", "role": "user", "content": "Fix the rounding of half cents"},
        {
            "seq": 2,
            "id": "m2",
            "role": "assistant",
            "content": "Looking at it.",
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "terminal", "arguments": '{"command": "ls"}'}},
                {"id": "c2", "type": "function", "function": {"name": "write_file", "arguments": "not json"}},
            ],
            "model_call": None,
        },
        {"seq": 3, "id": "m3", "role": "tool", "content": "pay.py", "tool_call_id": "c1", "is_error": False},
    ]
    # Retried whole, then a turn end alone: nothing new happened, so it is the same turn end.
    await api_client.post(url, json=body)
    await api_client.post(url, json={"turn_end": True})
    assert await _column(memory, bank, "s1", "turns_since_save") == 1
    assert await _column(memory, bank, "s1", "last_turn_end") == "m3"
    assert (await api_client.get(f"/v1/default/banks/{bank}/sessions/s1")).json()["message_count"] == 3
    # A new message, then its turn end: a second turn.
    await api_client.post(
        url, json={"messages": [{"id": "m4", "role": "assistant", "content": "Done."}], "turn_end": True}
    )
    assert await _column(memory, bank, "s1", "turns_since_save") == 2


async def test_a_message_carrying_a_nul_is_stored_without_it(memory, request_context):
    """jsonb rejects U+0000: a message with one used to fail the whole append (a 500)."""
    bank = _bank()
    s = memory.sessions
    await s.append(
        bank,
        "s1",
        _req(
            {"id": "u", "role": "user", "text": "bin\x00ary"},
            {"id": "r", "role": "tool", "kind": "tool_result", "call_id": "x", "text": "bin\x00ary"},
            thoughts=True,
        ),
        request_context=request_context,
    )
    assert await _turns(memory, bank, "s1", request_context) == [("user", "binary"), ("tool", "binary")]


async def test_the_files_the_client_sends_are_kept_and_shown(memory, request_context, api_client):
    """Names and line counts only, never code; the latest list replaces the last."""
    bank, s = _bank(), memory.sessions
    files = [{"path": "pay/rounding.py", "added": 3, "removed": 1}]
    await s.append(
        bank,
        "s1",
        _req({"kind": "state", "data": {"files": files}}, thoughts=True, document=False),
        request_context=request_context,
    )
    detail = (await api_client.get(f"/v1/default/banks/{bank}/sessions/s1")).json()
    assert detail["files"] == files
    await s.append(
        bank,
        "s1",
        _req({"kind": "state", "data": {"files": [{"path": "pay/other.py", "added": 1}]}}),
        request_context=request_context,
    )
    detail = await s.get(bank, "s1", request_context=request_context)
    assert [(f.path, f.added, f.removed) for f in detail.files] == [("pay/other.py", 1, 0)]
    # A session that is not watched keeps no files.
    await s.append(
        bank, "s2", _req({"kind": "state", "data": {"files": files}}, document=False), request_context=request_context
    )
    assert (await s.get(bank, "s2", request_context=request_context)).files == []


async def test_the_agent_telling_the_user_about_notes_is_counted_once(memory, request_context, monkeypatch):
    """The agent names each note by number: one it used, one it did not need. Each note counts once
    however often it is named or the turn is resent; a number that is not a note of this session,
    and a user quoting the line, do not count."""
    bank = _bank()
    s = memory.sessions
    answers = [
        ("Before you change units.py: K is 1024.", [str(uuid.uuid4())]),
        ("Email is never masked.", [str(uuid.uuid4())]),
    ]
    monkeypatch.setattr(memory, "reflect_async", _reflect_stub(answers, []))
    ask = {"id": "u", "role": "user", "text": "Fix the unit sizes in units.py"}
    await s.append(bank, "s1", _req(ask, thoughts=True, document=False), request_context=request_context)
    await s.append(bank, "s1", _req(*_edit("1", "mask(email)")), request_context=request_context)
    used, unneeded = [n.number for n in (await s.get(bank, "s1", request_context=request_context)).thoughts]
    reply = (
        f"> 🧠 **From Hindsight memory (live session #{used})** — K is 1024, so I kept it.\n"
        f"> 🧠 **Hindsight note (live session #{unneeded})** — email masking; not needed here.\n"
        f"Again: **From Hindsight memory (live session #{used})** — and #999 is not a note: "
        "**From Hindsight memory (live session #999)**"
    )
    steps = (
        {"id": "q", "role": "user", "text": f"why **From Hindsight memory (live session #{unneeded})**?"},
        {"id": "a", "role": "assistant", "text": reply},
    )
    await s.append(bank, "s1", _req(*steps), request_context=request_context)
    await s.append(bank, "s1", _req(*steps), request_context=request_context)
    summary = await s.get(bank, "s1", request_context=request_context)
    assert summary.verdicts == {"used": 1, "all_clear": 1}

    # One line naming two notes credits both; a note first called not needed, then used, counts as used.
    later = {
        "id": "a2",
        "role": "assistant",
        "text": f"> 🧠 **From Hindsight memory (live session #{used} / #{unneeded})** — I masked nothing after all.",
    }
    await s.append(bank, "s1", _req(later), request_context=request_context)
    summary = await s.get(bank, "s1", request_context=request_context)
    assert summary.verdicts == {"used": 2, "all_clear": 0}
    assert [n.feedback.verdict for n in summary.thoughts if n.feedback] == ["used", "used"]
    # The list adds up every matched session, not only its page.
    page = await s.list(bank, limit=0, request_context=request_context)
    assert page.items == [] and page.totals.thought_count == 2 and page.totals.verdicts == {"used": 2}


async def test_thought_lines_give_each_note_its_verdict_and_set_aside_what_was_all_clear(
    memory, request_context, monkeypatch
):
    """The coding-agents plugin has the agent name notes as Hindsight thoughts: those count the same."""
    from hindsight_api.engine.sessions.watch import WatchState

    bank = _bank()
    s = memory.sessions
    answers = [
        ("Before you change units.py: K is 1024.", [str(uuid.uuid4())]),
        ("Email is never masked.", [str(uuid.uuid4())]),
    ]
    monkeypatch.setattr(memory, "reflect_async", _reflect_stub(answers, []))
    await s.append(
        bank,
        "s1",
        _req({"id": "u", "role": "user", "text": "Fix the unit sizes in units.py"}, thoughts=True, document=False),
        request_context=request_context,
    )
    await s.append(bank, "s1", _req(*_edit("1", "mask(email)")), request_context=request_context)
    used, unneeded = [n.number for n in (await s.get(bank, "s1", request_context=request_context)).thoughts]
    reply = (
        f"> 🧠 **Thanks to Hindsight thought #{used}**, I kept K at 1024.\n"
        f"> 🧠 Hindsight thought #{unneeded} — email masking; no change: no email here."
    )
    await s.append(bank, "s1", _req({"id": "a", "role": "assistant", "text": reply}), request_context=request_context)
    detail = await s.get(bank, "s1", request_context=request_context)
    assert detail.verdicts == {"used": 1, "all_clear": 1}
    # The note it set aside is kept so later checks are told not to raise it again.
    state = WatchState.model_validate(await _column(memory, bank, "s1", "watch_state"))
    assert state.set_aside == [unneeded]  # by number: the words are on the thought's row
    # Each note carries what the agent made of it, in the agent's own words.
    feedback = {n.number: n.feedback for n in detail.thoughts}
    assert (feedback[used].verdict, feedback[used].reason) == ("used", "I kept K at 1024.")
    assert (feedback[unneeded].verdict, feedback[unneeded].reason) == ("all_clear", "no email here.")
    # The turn keeps the reply as sent; the lines a save writes leave out the lines about notes.
    from hindsight_api.engine.sessions.service import _saved_lines

    turns = (await s.read_turns(bank, "s1", request_context=request_context)).items
    assert "Hindsight thought" in turns[-1].content
    assert all("Hindsight thought" not in line.content for t in turns for line in _saved_lines(t))


async def test_a_check_that_runs_too_long_gives_up_and_the_session_goes_on(memory, request_context, monkeypatch):
    """A note after the agent has moved on is no use: a check past CHECK_TIMEOUT_S is counted as an error."""
    from hindsight_api.engine.sessions import service as svc

    monkeypatch.setattr(svc, "CHECK_TIMEOUT_S", 0.2)

    async def slow_reflect(**kwargs):
        await asyncio.sleep(5)

    monkeypatch.setattr(memory, "reflect_async", slow_reflect)
    bank, s = _bank(), memory.sessions
    await s.append(
        bank,
        "s1",
        _req({"id": "1", "role": "user", "text": "Fix the rounding in pay/rounding.py"}, thoughts=True, document=False),
        request_context=request_context,
    )
    detail = await s.get(bank, "s1", request_context=request_context)
    assert detail.outcomes == {"error": 1} and detail.thoughts == [] and detail.checked_count == 1


async def test_without_live_no_check_runs(memory, request_context, monkeypatch):
    calls: list[dict] = []
    monkeypatch.setattr(memory, "reflect_async", _reflect_stub([("note", [])], calls))
    bank = _bank()
    r = await memory.sessions.append(
        bank,
        "s1",
        _req({"id": "a", "role": "user", "text": "Fix the rounding bug in it"}),
        request_context=request_context,
    )
    assert calls == [] and r.thoughts == [] and not r.checking


async def test_the_clients_thought_query_is_added_to_every_check_until_cleared(memory, request_context, monkeypatch):
    """A client adds to the watcher's question through the append's state; the latest one sent is kept."""
    calls: list[dict] = []
    monkeypatch.setattr(memory, "reflect_async", _reflect_stub([], calls))
    bank, s = _bank(), memory.sessions
    rule = "Report recorded decisions verbatim; what the code does now is never a decision."
    request = {"id": "1", "role": "user", "text": "Fix the rounding in pay/rounding.py"}
    await s.append(
        bank,
        "s1",
        _req(request, {"kind": "state", "data": {"thought_query": rule}}, thoughts=True, document=False),
        request_context=request_context,
    )
    await s.append(bank, "s1", _req(*_edit("1", "HALF_UP")), request_context=request_context)
    await s.append(
        bank,
        "s1",
        _req(*_edit("2", "HALF_EVEN"), {"kind": "state", "data": {"thought_query": ""}}),
        request_context=request_context,
    )

    assert [c["query"] for c in calls] == [f"{QUESTION}\n\nAlso: {rule}", f"{QUESTION}\n\nAlso: {rule}", QUESTION]


async def test_a_second_rewording_of_a_thought_sent_minutes_ago_is_held_back(memory, request_context, monkeypatch):
    """The agent answers at its turn's end: one reworded thought on new memories goes out as a reminder,
    the next one, before any verdict, is a repeat."""
    calls: list[dict] = []
    answers = [
        (
            "Before you change pay/rounding.py: half cents round down (HALF_DOWN), decided 2026-11-02.",
            [str(uuid.uuid4())],
        ),
        ("Half cents round down in pay/rounding.py (HALF_DOWN), as decided 2026-11-02.", [str(uuid.uuid4())]),
        ("In pay/rounding.py half cents round down (HALF_DOWN), decided 2026-11-02.", [str(uuid.uuid4())]),
    ]
    monkeypatch.setattr(memory, "reflect_async", _reflect_stub(answers, calls))
    bank, s = _bank(), memory.sessions
    request = {"id": "1", "role": "user", "text": "Fix the rounding in pay/rounding.py"}
    await s.append(bank, "s1", _req(request, thoughts=True, document=False), request_context=request_context)
    await s.append(bank, "s1", _req(*_edit("1", "HALF_UP")), request_context=request_context)
    await s.append(bank, "s1", _req(*_edit("2", "HALF_EVEN")), request_context=request_context)
    detail = await s.get(bank, "s1", request_context=request_context)
    assert len(calls) == 3 and detail.outcomes == {"thought": 2, "repeat": 1}
    repeat = detail.recent_moments[-1]
    assert (repeat.repeat_reason, repeat.repeat_of) == ("recent", detail.thoughts[0].number)


async def test_a_note_is_delivered_until_acked_and_never_repeated(memory, request_context, monkeypatch):
    calls: list[dict] = []
    m1, m2 = str(uuid.uuid4()), str(uuid.uuid4())
    answers = [
        ("Before you change pay/rounding.py: half cents round down.", [m1]),  # the heads-up
        ("You used HALF_UP; the rule is HALF_DOWN.", [m1, m2]),  # an edit against it, a new memory: said
        ("HALF_UP again: half cents round down here.", [m2]),  # reworded, on memories already used: a repeat
    ]
    monkeypatch.setattr(memory, "reflect_async", _reflect_stub(answers, calls))
    bank, s = _bank(), memory.sessions
    await s.append(
        bank,
        "s1",
        _req({"id": "1", "role": "user", "text": "Fix the rounding in pay/rounding.py"}, thoughts=True, document=False),
        request_context=request_context,
    )
    # The check ran during the append (synchronous backend); the note comes back on the next append.
    assert calls and calls[0]["abstain"] is True and calls[0]["query"] == QUESTION
    # A check reads every memory type (no filter), as text and dates, and no mental models.
    assert "fact_types" not in calls[0] and calls[0]["exclude_mental_models"] is True
    assert calls[0]["evidence_text_only"] is True
    detail = await s.get(bank, "s1", request_context=request_context)
    assert detail.outcomes == {"thought": 1} and [(n.seq, n.trigger) for n in detail.thoughts] == [(1, "request")]
    assert detail.thoughts[0].memory_ids == [m1] and detail.thoughts[0].delivered_at is None

    r = await s.append(bank, "s1", _req(), request_context=request_context)
    assert [n.seq for n in r.thoughts] == [1] and r.thoughts[0].text.startswith("Before you change")
    handed = (await s.get(bank, "s1", request_context=request_context)).thoughts[0].delivered_at
    assert handed is not None
    # Not acked yet: it comes back, as a lost response needs, and keeps its first hand-off time.
    assert [n.seq for n in (await s.append(bank, "s1", _req(), request_context=request_context)).thoughts] == [1]
    assert (await s.get(bank, "s1", request_context=request_context)).thoughts[0].delivered_at == handed
    assert (await s.append(bank, "s1", _req(ack=1), request_context=request_context)).thoughts == []

    await s.append(bank, "s1", _req(*_edit("1", "HALF_UP"), ack=1), request_context=request_context)
    r = await s.append(bank, "s1", _req(ack=1), request_context=request_context)
    assert [n.text for n in r.thoughts] == ["You used HALF_UP; the rule is HALF_DOWN."]
    assert "ALREADY TOLD ME:\nBefore you change pay/rounding.py" in calls[1]["context"]
    assert '"new_string": "HALF_UP"' in calls[1]["context"]

    await s.append(bank, "s1", _req(*_edit("2", "HALF_UP  # still")), request_context=request_context)
    # Reflect is told both, and a reworded note on the same memories is held back anyway.
    assert "ALREADY TOLD ME:\nBefore you change pay/rounding.py" in calls[2]["context"]
    assert "You used HALF_UP; the rule is HALF_DOWN." in calls[2]["context"]
    detail = await s.get(bank, "s1", request_context=request_context)
    assert detail.outcomes == {"thought": 2, "repeat": 1}
    assert (detail.checked_count, detail.thought_count) == (3, 2) and not detail.checking
    # The repeat says why and which thought it repeated; a batch of work names its first turn.
    repeat = detail.recent_moments[-1]
    assert (repeat.repeat_reason, repeat.repeat_of) == ("same_memories", detail.thoughts[1].number)
    assert repeat.from_seq is not None and repeat.from_seq <= repeat.turn_seq
    assert repeat.thought == "HALF_UP again: half cents round down here." and repeat.steps
    assert detail.acked_thought == 1  # the client acknowledged the heads-up only


async def test_a_client_that_lost_its_ack_is_not_handed_old_notes_again(memory, request_context, monkeypatch):
    """Live: a reboot wiped the plugin's state, it sent ack 0, and every note of the session came back."""
    monkeypatch.setattr(memory, "reflect_async", _reflect_stub([("Half cents round down.", [str(uuid.uuid4())])], []))
    bank, s = _bank(), memory.sessions
    ask = {"id": "1", "role": "user", "text": "Fix the half cent rounding in pay/rounding.py"}
    await s.append(bank, "s1", _req(ask, thoughts=True, document=False), request_context=request_context)
    assert [n.seq for n in (await s.append(bank, "s1", _req(), request_context=request_context)).thoughts] == [1]
    await s.append(bank, "s1", _req(ack=1), request_context=request_context)
    # Now the client forgets: ack 0, on an append and on a poll.
    assert (await s.append(bank, "s1", _req(ack=0), request_context=request_context)).thoughts == []
    more = _req({"id": "3", "role": "assistant", "text": "Done."}, ack=0)
    assert (await s.append(bank, "s1", more, request_context=request_context)).thoughts == []


async def test_an_abstained_check_is_counted_silent(memory, request_context, monkeypatch):
    monkeypatch.setattr(memory, "reflect_async", _reflect_stub([("", [])], []))
    bank = _bank()
    r = await memory.sessions.append(
        bank,
        "s1",
        _req({"id": "1", "role": "user", "text": "Fix the rounding bug in it"}, thoughts=True),
        request_context=request_context,
    )
    detail = await memory.sessions.get(bank, "s1", request_context=request_context)
    assert detail.outcomes == {"silent": 1} and detail.checked_count == 1 and r.thoughts == []


async def test_a_failed_check_is_counted_and_the_session_goes_on(memory, request_context, monkeypatch):
    async def broken(**_):
        raise RuntimeError("provider down")

    monkeypatch.setattr(memory, "reflect_async", broken)
    bank = _bank()
    r = await memory.sessions.append(
        bank,
        "s1",
        _req({"id": "1", "role": "user", "text": "Fix the rounding bug in it"}, thoughts=True),
        request_context=request_context,
    )
    detail = await memory.sessions.get(bank, "s1", request_context=request_context)
    assert detail.outcomes == {"error": 1} and r.thoughts == [] and detail.message_count == 1


async def test_a_note_already_sent_word_for_word_is_a_repeat(memory, request_context, monkeypatch):
    """A heads-up does not use its memory up, but the same words never go out twice."""
    rule = "Before you change units.py: K is 1024, never 1000."
    answers = [(rule, [str(uuid.uuid4())]), (rule, [str(uuid.uuid4())])]
    monkeypatch.setattr(memory, "reflect_async", _reflect_stub(answers, []))
    bank, s = _bank(), memory.sessions
    await s.append(
        bank,
        "s1",
        _req({"id": "1", "role": "user", "text": "Fix the unit sizes in units.py"}, thoughts=True, document=False),
        request_context=request_context,
    )
    await s.append(bank, "s1", _req(*_edit("1", "K = 1000")), request_context=request_context)
    detail = await s.get(bank, "s1", request_context=request_context)
    assert detail.outcomes == {"thought": 1, "repeat": 1} and [n.text for n in detail.thoughts] == [rule]


@pytest.mark.parametrize(
    ("sources", "noted"),
    [
        (["session:s1"], False),  # built only from this session's own saved turns: the agent has them
        (["session:s1", "chat:past"], True),  # a real past point restated in this session: kept
        (["chat:past"], True),
    ],
)
async def test_a_note_resting_on_this_sessions_own_turns_is_not_sent(
    memory, request_context, monkeypatch, sources, noted
):
    own, past = str(uuid.uuid4()), str(uuid.uuid4())
    answer = ("Before you change bar.js: totals are in points.", [past, own])
    monkeypatch.setattr(memory, "reflect_async", _reflect_stub([answer], []))
    units = {
        past: {"document_id": "chat:older"},
        own: {"document_id": None, "source_memory_ids": [f"src{i}" for i in range(len(sources))]},
        **{f"src{i}": {"document_id": d} for i, d in enumerate(sources)},
    }

    async def get_memory_unit(bank_id, memory_id, request_context):
        return units.get(memory_id)

    monkeypatch.setattr(memory, "get_memory_unit", get_memory_unit)
    bank, s = _bank(), memory.sessions
    await s.append(
        bank,
        "s1",
        _req({"id": "1", "role": "user", "text": "Fix the totals in bar.js"}, thoughts=True, document=False),
        request_context=request_context,
    )
    detail = await s.get(bank, "s1", request_context=request_context)
    assert detail.outcomes == ({"thought": 1} if noted else {"repeat": 1})


async def test_a_turn_end_saves_the_unsaved_turns_into_the_document(memory, request_context, monkeypatch):
    _env(monkeypatch, "HINDSIGHT_API_SESSION_SAVE_EVERY_TURNS", "1")
    submitted = _record_retains(memory, monkeypatch)
    bank, s = _bank(), memory.sessions
    turn = (
        {"id": "1", "role": "user", "text": "Keep the retries at 7 please"},
        {
            "id": "2",
            "role": "assistant",
            "kind": "tool_call",
            "tool": "Edit",
            "call_id": "e",
            "input": {"file_path": "a.py"},
        },
        {"id": "3", "role": "tool", "kind": "tool_result", "call_id": "e", "text": "done"},
        {"id": "4", "role": "assistant", "text": "Set to 7."},
    )
    await s.append(bank, "s1", _req(*turn, tags=["team:a"], metadata={"repo": "x"}), request_context=request_context)
    assert submitted == []  # no turn end yet: nothing is saved
    await s.append(bank, "s1", _req({"kind": "turn_end"}), request_context=request_context)
    assert len(submitted) == 1
    item = submitted[0]["contents"][0]
    assert _lines(item) == [
        ("system", "REF-ID: session:s1"),
        ("user", "Keep the retries at 7 please"),
        ("action", "Edit a.py"),
        ("assistant", "Set to 7."),
    ]
    assert item["document_id"] == "session:s1" and item["update_mode"] == "append"
    assert item["tags"] == ["team:a"] and item["metadata"]["repo"] == "x" and item["metadata"]["session_id"] == "s1"
    summary = await s.get(bank, "s1", request_context=request_context)
    assert (summary.saved_turn_count, summary.unsaved_turn_count) == (4, 0)
    assert await _column(memory, bank, "s1", "save_plan") is None
    assert await _column(memory, bank, "s1", "turns_since_save") == 0

    # The next turn appends only what is new, without the header, under a new operation id.
    await s.append(
        bank,
        "s1",
        _req({"id": "6", "role": "user", "text": "And what about the request timeout?"}, {"kind": "turn_end"}),
        request_context=request_context,
    )
    assert len(submitted) == 2
    assert _lines(submitted[1]["contents"][0]) == [("user", "And what about the request timeout?")]
    assert submitted[1]["operation_id"] != submitted[0]["operation_id"]
    assert (await s.get(bank, "s1", request_context=request_context)).saved_turn_count == 5


async def test_a_save_is_dated_by_its_first_turn_not_by_when_the_session_was_created(
    memory, request_context, monkeypatch
):
    # A client replaying an old conversation: the save must carry the conversation's time, under the key retain
    # reads, or extraction resolves "last year" against today (LoCoMo: 2023 chats, a 2022 painting stored as 2025).
    _env(monkeypatch, "HINDSIGHT_API_SESSION_SAVE_EVERY_TURNS", "1")
    submitted = _record_retains(memory, monkeypatch)
    bank, s = _bank(), memory.sessions
    await s.append(
        bank,
        "old",
        _req(
            {"id": "1", "role": "user", "text": "I painted that lake sunrise last year", "at": "2023-05-08T13:56:00Z"},
            {"id": "2", "role": "assistant", "text": "It's lovely", "at": "2023-05-08T13:57:00Z"},
            {"kind": "turn_end"},
        ),
        request_context=request_context,
    )
    item = submitted[0]["contents"][0]
    assert item["event_date"].startswith("2023-05-08T13:56:00") and "timestamp" not in item


async def test_a_save_is_queued_only_every_n_turns(memory, request_context, monkeypatch):
    _env(monkeypatch, "HINDSIGHT_API_SESSION_SAVE_EVERY_TURNS", "2")
    submitted = _record_retains(memory, monkeypatch)
    bank, s = _bank(), memory.sessions
    await s.append(
        bank,
        "s1",
        _req({"id": "1", "role": "user", "text": "first"}, {"kind": "turn_end"}),
        request_context=request_context,
    )
    # The same turn end again (a retry, a second hook): still one turn.
    await s.append(bank, "s1", _req({"kind": "turn_end"}), request_context=request_context)
    assert submitted == [] and await _column(memory, bank, "s1", "turns_since_save") == 1
    await s.append(
        bank,
        "s1",
        _req({"id": "2", "role": "user", "text": "second"}, {"kind": "turn_end"}),
        request_context=request_context,
    )
    assert len(submitted) == 1
    assert _lines(submitted[0]["contents"][0])[1:] == [("user", "first"), ("user", "second")]
    assert await _column(memory, bank, "s1", "turns_since_save") == 0


async def test_a_long_turn_is_saved_without_waiting_for_its_end(memory, request_context, monkeypatch):
    """A turn that leaves SAVE_AT_TURNS turns unsaved without ending is saved anyway."""
    from hindsight_api.engine.sessions import service as svc

    monkeypatch.setattr(svc, "SAVE_AT_TURNS", 4)
    submitted = _record_retains(memory, monkeypatch)
    bank, s = _bank(), memory.sessions
    say = lambda i: {"id": str(i), "role": "assistant", "text": f"step {i}"}  # noqa: E731
    await s.append(bank, "s1", _req(*(say(i) for i in range(3))), request_context=request_context)
    assert submitted == []  # 3 turns: under the threshold, and no turn end
    await s.append(bank, "s1", _req(say(3)), request_context=request_context)
    assert len(submitted) == 1  # 4 unsaved: saved mid-turn
    await s.append(bank, "s1", _req(say(4)), request_context=request_context)
    assert len(submitted) == 1  # 1 unsaved since: waits for the next stretch or the turn end


async def test_a_save_that_died_after_submitting_resubmits_the_same_operation(memory, request_context, monkeypatch):
    submitted: list[dict] = []
    fail = [True]

    async def submit_async_retain(bank_id, contents, **kwargs):
        submitted.append({"operation_id": kwargs.get("operation_id"), "lines": _lines(contents[0])})
        if fail:
            fail.pop()
            raise RuntimeError("worker died")
        return {}

    monkeypatch.setattr(memory, "submit_async_retain", submit_async_retain)

    async def save() -> None:
        # Saved now, not at idle; only here: an append's own queued save (run at once on this test
        # backend) is not due and does nothing.
        _env(monkeypatch, "HINDSIGHT_API_SESSION_IDLE_MS", "0")
        try:
            await s.run_sync({"bank_id": bank, "session_id": "s1"})
        finally:
            _env(monkeypatch, "HINDSIGHT_API_SESSION_IDLE_MS", "600000")

    bank, s = _bank(), memory.sessions
    await s.append(
        bank, "s1", _req({"id": "1", "role": "user", "text": "hello"}, document=True), request_context=request_context
    )
    with pytest.raises(RuntimeError):
        await save()
    plan = await _column(memory, bank, "s1", "save_plan")
    assert plan["to_seq"] == 1 and plan["operation_id"] == submitted[0]["operation_id"]
    # More arrived before the retry: the retried save still covers exactly the planned turns, then
    # queues a save of its own for the rest (it runs at once on this test backend).
    await s.append(bank, "s1", _req({"id": "2", "role": "user", "text": "later"}), request_context=request_context)
    await save()
    assert len(submitted) == 3 and submitted[0] == submitted[1]
    assert submitted[1]["lines"] == [("system", "REF-ID: session:s1"), ("user", "hello")]
    assert submitted[2]["operation_id"] != submitted[0]["operation_id"]
    assert submitted[2]["lines"] == [("user", "later")]
    assert (await s.get(bank, "s1", request_context=request_context)).unsaved_turn_count == 0
    # Nothing left: a save finds nothing to do.
    await save()
    assert len(submitted) == 3


async def test_an_idle_session_saves_what_is_unsaved_and_document_off_never_does(memory, request_context, monkeypatch):
    """There is no close: a session that went quiet (finished, or its client died mid-turn) is idle,
    and its turns not saved yet are saved then. With `document` off, never."""
    from hindsight_api.worker.exceptions import DeferOperation

    submitted = _record_retains(memory, monkeypatch)
    bank, s = _bank(), memory.sessions
    await s.append(
        bank, "a", _req({"id": "1", "role": "user", "text": "hello"}, document=True), request_context=request_context
    )
    await s.append(bank, "a", _req({"kind": "turn_end"}), request_context=request_context)
    assert submitted == []  # one turn end: under the server's every-10-turns save
    # On a real queue the save goes back for later: not due by turns, and the session only just moved.
    monkeypatch.setattr(memory._task_backend, "can_defer", True)
    with pytest.raises(DeferOperation) as deferred:
        await s.run_sync({"bank_id": bank, "session_id": "a"})
    summary = await s.get(bank, "a", request_context=request_context)
    wait = (deferred.value.exec_date - summary.last_event_at).total_seconds()
    assert wait == 600 and submitted == []  # the default idle window, from the last message
    # Once idle, it saves.
    _env(monkeypatch, "HINDSIGHT_API_SESSION_IDLE_MS", "0")
    await s.run_sync({"bank_id": bank, "session_id": "a"})
    assert len(submitted) == 1 and "hello" in submitted[0]["contents"][0]["content"]
    # Saved: a later save finds nothing to do.
    await s.run_sync({"bank_id": bank, "session_id": "a"})
    assert len(submitted) == 1
    await s.append(
        bank, "b", _req({"id": "1", "role": "user", "text": "hello"}, document=False), request_context=request_context
    )
    await s.append(bank, "b", _req({"kind": "turn_end"}), request_context=request_context)
    assert len(submitted) == 1


async def test_a_due_save_moves_the_waiting_sync_to_now(memory, request_context):
    """One sync waits per session, maybe parked until the idle save: a save that becomes due (or a new
    moment) moves it to now (queued again it would be dropped as a duplicate and wait out the idle time)."""
    bank, s = _bank(), memory.sessions
    await s.append(bank, "s1", _req({"id": "1", "role": "user", "text": "hi"}), request_context=request_context)
    backend = await memory._get_backend()
    later = datetime.now(timezone.utc) + timedelta(minutes=10)

    async def waits_until(session_id: str):
        async with backend.acquire() as conn:
            return await conn.fetchval(
                "SELECT next_retry_at FROM async_operations WHERE bank_id = $1 AND operation_type = 'session_sync' "
                "AND status = 'pending' AND task_payload->>'session_id' = $2",
                bank,
                session_id,
            )

    async with backend.acquire() as conn:
        await conn.execute("DELETE FROM async_operations WHERE bank_id = $1 AND operation_type = 'session_sync'", bank)
        for sid in ("s1", "other"):
            await conn.execute(
                "INSERT INTO async_operations (operation_id, bank_id, operation_type, status, task_payload, "
                "next_retry_at) VALUES ($1, $2, 'session_sync', 'pending', $3::jsonb, $4)",
                uuid.uuid4(),
                bank,
                json.dumps({"bank_id": bank, "session_id": sid}),
                later,
            )
    await s._queue_sync(bank, "s1", request_context)
    assert await waits_until("s1") == later  # not due: it keeps waiting
    await s._queue_sync(bank, "s1", request_context, now=True)
    assert await waits_until("s1") is None
    assert await waits_until("other") == later  # another session's save is its own


async def test_sessions_are_bank_scoped_and_listed_newest_first(memory, request_context):
    a, b, s = _bank(), _bank(), memory.sessions
    await s.append(a, "same", _req({"id": "1", "role": "user", "text": "in a"}), request_context=request_context)
    await s.append(a, "other", _req({"id": "1", "role": "user", "text": "in a"}), request_context=request_context)
    await s.append(
        b,
        "same",
        _req({"id": "1", "role": "user", "text": "in b"}, {"id": "2", "role": "user", "text": "more"}),
        request_context=request_context,
    )
    listing = await s.list(a, request_context=request_context)
    assert listing.total == 2 and [x.session_id for x in listing.items] == ["other", "same"]
    assert [x.session_id for x in (await s.list(a, q="SAM", request_context=request_context)).items] == ["same"]
    assert (await s.get(a, "same", request_context=request_context)).message_count == 1
    assert (await s.get(b, "same", request_context=request_context)).message_count == 2


async def test_session_search_treats_like_wildcards_as_text(memory, request_context):
    """ "%", "_" and "!" in q match themselves: "%" is not every session, "_" is not any char."""
    bank, s = _bank(), memory.sessions
    for session_id in ("my_chat", "my!chat", "myxchat"):
        await s.append(
            bank, session_id, _req({"id": "1", "role": "user", "text": "hi"}), request_context=request_context
        )

    async def found(q: str) -> list[str]:
        return sorted(x.session_id for x in (await s.list(bank, q=q, request_context=request_context)).items)

    assert await found("%") == []
    assert await found("y_c") == ["my_chat"]
    assert await found("y!c") == ["my!chat"]
    assert await found("chat") == ["my!chat", "my_chat", "myxchat"]


async def test_http_routes(api_client):
    bank = _bank()
    r = await api_client.post(
        f"/v1/default/banks/{bank}/sessions/s1",
        json={"messages": [{"id": "1", "role": "user", "content": "hi"}], "session": {"metadata": {"harness": "cli"}}},
    )
    assert r.status_code == 200 and r.json() == {"thoughts": [], "checking": False}
    assert (await api_client.get(f"/v1/default/banks/{bank}/sessions")).json()["total"] == 1
    # Kept by when they were last active, like the documents list's window.
    sessions = f"/v1/default/banks/{bank}/sessions"
    assert (await api_client.get(sessions, params={"start_date": "2999-01-01T00:00:00Z"})).json()["total"] == 0
    assert (await api_client.get(sessions, params={"end_date": "2999-01-01T00:00:00Z"})).json()["total"] == 1
    assert (await api_client.get(sessions, params={"start_date": "not a date"})).status_code == 400
    detail = (await api_client.get(f"/v1/default/banks/{bank}/sessions/s1")).json()
    assert detail["metadata"] == {"harness": "cli"} and detail["message_count"] == 1
    assert (detail["thoughts"], detail["outcomes"], detail["files"], detail["unsaved_turn_count"]) == ([], {}, [], 1)
    assert (await api_client.get(f"/v1/default/banks/{bank}/sessions/nope")).status_code == 404
    bad = await api_client.post(f"/v1/default/banks/{bank}/sessions/s1", json={"messages": [{"role": "user"}]})
    assert bad.status_code == 422


async def test_a_check_waits_for_the_session_to_settle_on_a_queue(memory, request_context, monkeypatch):
    from hindsight_api.engine.sessions.service import SYNC_TASK
    from hindsight_api.worker.exceptions import DeferOperation

    calls: list[dict] = []
    monkeypatch.setattr(memory, "reflect_async", _reflect_stub([("", [])], calls))
    queued: list[str] = []

    async def queue(task, key, bank_id, session_id, rc):
        queued.append(task)

    monkeypatch.setattr(memory.sessions, "_queue", queue)
    bank = _bank()
    await memory.sessions.append(
        bank,
        "s1",
        _req({"id": "1", "role": "user", "text": "Fix the rounding bug in it"}, thoughts=True, document=False),
        request_context=request_context,
    )
    assert queued == [SYNC_TASK] and calls == []
    # On a real queue the check goes back for later: the session only just moved.
    monkeypatch.setattr(memory._task_backend, "can_defer", True)
    with pytest.raises(DeferOperation) as deferred:
        await memory.sessions.run_sync({"bank_id": bank, "session_id": "s1"})
    summary = await memory.sessions.get(bank, "s1", request_context=request_context)
    assert summary.checking  # a moment waits
    wait = (deferred.value.exec_date - summary.last_event_at).total_seconds()
    assert 0.5 < wait <= 1.0 and calls == []  # quiet window, by the database's clock
    # Once it has settled, it runs.
    _env(monkeypatch, "HINDSIGHT_API_SESSION_CHECK_QUIET_MS", "0")
    await memory.sessions.run_sync({"bank_id": bank, "session_id": "s1"})
    assert len(calls) == 1
    assert not (await memory.sessions.get(bank, "s1", request_context=request_context)).checking


async def test_one_sync_checks_first_saves_even_when_the_check_breaks_and_parks_until_the_earliest_wait(
    memory, request_context, monkeypatch
):
    """A session has one operation for its checks and its save. The check runs first (its note is the
    part the agent waits on); a broken check does not hold up the save; what is left parks the sync until
    the earliest of a moment settling and the idle save."""
    from hindsight_api.worker.exceptions import DeferOperation

    order: list[str] = []
    submitted = _record_retains(memory, monkeypatch)
    s, bank = memory.sessions, _bank()
    real_check = s._check

    async def check(*a, **k):
        order.append("check")
        return await real_check(*a, **k)

    monkeypatch.setattr(s, "_check", check)
    monkeypatch.setattr(memory, "reflect_async", _reflect_stub([("", [])], []))
    _env(monkeypatch, "HINDSIGHT_API_SESSION_SAVE_EVERY_TURNS", "1")
    _env(monkeypatch, "HINDSIGHT_API_SESSION_CHECK_QUIET_MS", "0")
    ask = {"id": "1", "role": "user", "text": "Fix the rounding bug in pay/rounding.py"}
    await s.append(
        bank, "s1", _req(ask, {"kind": "turn_end"}, thoughts=True, document=True), request_context=request_context
    )
    # On this test backend the append's own sync ran at once: checked, then saved.
    assert order == ["check"] and len(submitted) == 1

    async def broken(*a, **k):
        raise RuntimeError("check store down")

    monkeypatch.setattr(s, "_run_checks", broken)
    more = {"id": "2", "role": "user", "text": "Also fix the footer links in base.html please"}
    await s.append(bank, "s1", _req(more, {"kind": "turn_end"}), request_context=request_context)
    assert len(submitted) == 2  # the check broke, the save still ran

    # Parked: nothing due now, a moment settling in 0.5 s and the idle save in 10 minutes: the moment wins.
    async def settling(*a, **k):
        return datetime.now(timezone.utc) + timedelta(milliseconds=500)

    monkeypatch.setattr(s, "_run_checks", settling)
    _env(monkeypatch, "HINDSIGHT_API_SESSION_SAVE_EVERY_TURNS", "10")
    await s.append(
        bank, "s1", _req({"id": "3", "role": "user", "text": "and the header"}), request_context=request_context
    )
    monkeypatch.setattr(memory._task_backend, "can_defer", True)
    with pytest.raises(DeferOperation) as parked:
        await s.run_sync({"bank_id": bank, "session_id": "s1"})
    assert (parked.value.exec_date - datetime.now(timezone.utc)).total_seconds() < 1


async def test_delete_removes_the_session(memory, request_context, api_client):
    bank = _bank()
    await memory.sessions.append(
        bank, "s1", _req({"id": "1", "role": "user", "text": "hi"}), request_context=request_context
    )
    r = await api_client.delete(f"/v1/default/banks/{bank}/sessions/s1")
    assert r.status_code == 200
    assert (await api_client.get(f"/v1/default/banks/{bank}/sessions/s1")).status_code == 404
    # Its turns went with it: a new session under the same id starts empty.
    await memory.sessions.append(
        bank, "s1", _req({"id": "2", "role": "user", "text": "again"}), request_context=request_context
    )
    assert await _turns(memory, bank, "s1", request_context) == [("user", "again")]
    assert (await api_client.delete(f"/v1/default/banks/{bank}/sessions/s1")).status_code == 200
    assert (await api_client.delete(f"/v1/default/banks/{bank}/sessions/s1")).status_code == 404


async def test_every_session_endpoint_is_validated_and_a_tag_scoped_caller_is_refused(memory, api_client, monkeypatch):
    from unittest.mock import AsyncMock, MagicMock

    from hindsight_api.engine.search.tags import TagGroupLeaf
    from hindsight_api.extensions import ValidationResult

    seen: list[str] = []

    async def record(ctx):
        seen.append(str(ctx.operation))
        return ValidationResult.accept()

    validator = MagicMock()
    validator.validate_bank_read = AsyncMock(side_effect=record)
    validator.validate_bank_write = AsyncMock(side_effect=record)
    validator.validate_create_bank = AsyncMock(return_value=ValidationResult.accept())
    validator.resolve_tag_scope = AsyncMock(return_value=None)
    validator.resolve_write_tag_scope = AsyncMock(return_value=None)
    monkeypatch.setattr(memory, "_operation_validator", validator)

    async def no_retain(*_, **__):
        return {}

    monkeypatch.setattr(memory, "submit_async_retain", no_retain)
    base = f"/v1/default/banks/{_bank()}/sessions"
    assert (
        await api_client.post(f"{base}/s1", json={"messages": [{"id": "1", "role": "user", "content": "hi"}]})
    ).status_code == 200
    assert (await api_client.get(base)).status_code == 200
    assert (await api_client.get(f"{base}/s1")).status_code == 200
    assert (await api_client.get(f"{base}/s1/turns")).status_code == 200
    assert (await api_client.get(f"{base}/search", params={"q": "hi"})).status_code == 200
    assert (await api_client.patch(f"{base}/s1", json={"thoughts": True})).status_code == 200
    assert seen == [
        "append_session",
        "list_sessions",
        "get_session",
        "get_session",
        "search_sessions",
        "update_session",
    ]
    # A caller confined to some tags would see the whole bank through the watcher's notes.
    validator.resolve_tag_scope = AsyncMock(return_value=[TagGroupLeaf(tags=["user:dan"], match="any_strict")])
    refused = await api_client.post(f"{base}/s1", json={"messages": [{"id": "2", "role": "user", "content": "x"}]})
    assert refused.status_code == 403 and "tag-scoped caller" in refused.json()["detail"]
    assert (await api_client.get(f"{base}/s1")).status_code == 403


def _units_and_chunks(monkeypatch, memory, units: dict[str, dict], chunks: dict[str, str]) -> list[str]:
    """Stub the memory and chunk lookups; returns the chunk ids read, in order."""
    read: list[str] = []

    async def get_memory_unit(bank_id, memory_id, request_context):
        return units.get(memory_id)

    async def get_chunk(chunk_id, *, request_context):
        read.append(chunk_id)
        return {"chunk_text": chunks[chunk_id]}

    async def no_documents(*_, **__):
        raise AssertionError("a note's source is read from its chunks, never a whole document")

    monkeypatch.setattr(memory, "get_memory_unit", get_memory_unit)
    monkeypatch.setattr(memory, "get_chunk", get_chunk)
    monkeypatch.setattr(memory, "get_document", no_documents)
    monkeypatch.setattr(memory, "recall_async", no_documents)
    return read


async def test_a_note_is_quoted_from_the_chunk_that_states_its_rule(memory, request_context, monkeypatch):
    """An observation's source memories each point to a chunk: the newest is not always the one
    stating the rule, so the best sentence across them is quoted."""
    units = {
        "obs": {"text": "Each query gets a fresh session.", "source_memory_ids": ["new", "old"]},
        "new": {"chunk_id": "k-new", "document_id": "doc-new", "mentioned_at": "2026-10-23T10:00:00Z"},
        "old": {"chunk_id": "k-old", "document_id": "doc-old", "mentioned_at": "2026-10-20T10:00:00Z"},
    }
    chunks = {
        "k-new": "The bucket is not created by CI, so each environment needs a manual step.",
        "k-old": '{"role": "user", "content": "Each query creates a fresh query session, with one query at a time."}',
    }
    read = _units_and_chunks(monkeypatch, memory, units, chunks)
    src = await memory.sessions._source_of(
        _bank(), ["obs"], "Revert the shared session: each query creates a fresh query session.", request_context
    )
    assert src is not None and src.source.document_id == "doc-old"
    assert (
        src.source.quote == "Each query creates a fresh query session, with one query at a time."
    )  # its words, not JSON
    assert read == ["k-new", "k-old"]  # newest first


async def test_a_note_is_sourced_from_the_memory_that_states_it_not_the_first_used(
    memory, request_context, monkeypatch
):
    """sdebench dedupe-amended: the first memory was about the module, so the rule was cited as its commit."""
    units = {
        "about": {"text": "merge_records concatenates disjoint lists.", "chunk_id": "k1", "document_id": "git:abc"},
        "rule": {
            "text": "On a duplicate key the record with more non-empty fields is kept.",
            "chunk_id": "k2",
            "document_id": "chat:1",
        },
    }
    chunks = {
        "k1": "feat: add crmsync module. merge_records concatenates disjoint lists of records.",
        "k2": "Keep the record with more non-empty fields on a duplicate key, the CRM one on a tie.",
    }
    _units_and_chunks(monkeypatch, memory, units, chunks)
    src = await memory.sessions._source_of(
        _bank(),
        ["about", "rule"],
        "On a duplicate key, the record with more non-empty fields is kept.",
        request_context,
    )
    assert src is not None and src.source.document_id == "chat:1" and src.source.quote.startswith("Keep the record")


async def test_a_sentence_sharing_a_word_or_two_with_the_note_is_not_quoted(memory, request_context, monkeypatch):
    """Coding bench 2026-12-10: a quote about HTML table tags made the agent set aside a right MIME rule."""
    units = {"m": {"text": "csv files are served as text/csv.", "chunk_id": "k", "document_id": "chat:1"}}
    _units_and_chunks(monkeypatch, memory, units, {"k": "Tables use thead and tbody for csv exports."})
    src = await memory.sessions._source_of(
        _bank(), ["m"], "Serve .csv as text/csv, never octet-stream.", request_context
    )
    assert src is not None and (src.source.document_id, src.source.quote) == ("chat:1", "")


async def test_a_note_whose_chunks_state_nothing_names_its_document_without_a_quote(
    memory, request_context, monkeypatch
):
    units = {"m": {"text": "CRLF line endings.", "chunk_id": "k", "document_id": "chat:1"}}
    _units_and_chunks(monkeypatch, memory, units, {"k": "nothing relevant here at all, honestly"})
    src = await memory.sessions._source_of(_bank(), ["m"], "The ERP format uses CRLF line endings.", request_context)
    assert src is not None and (src.source.document_id, src.source.quote) == ("chat:1", "")
    # Memories that are all gone: no source, and the note stands without one.
    assert await memory.sessions._source_of(_bank(), ["gone"], "anything", request_context) is None


async def test_a_sent_note_carries_its_quoted_source(memory, request_context, monkeypatch):
    units = {"m1": {"text": "Half cents round down.", "chunk_id": "k", "document_id": "chat:pay"}}
    _units_and_chunks(monkeypatch, memory, units, {"k": "We agreed: half cents round down, always."})
    note = "Before you change pay/rounding.py: half cents round down."
    monkeypatch.setattr(memory, "reflect_async", _reflect_stub([(note, ["m1"])], []))
    bank, s = _bank(), memory.sessions
    ask = {"id": "1", "role": "user", "text": "Fix the half cent rounding in pay/rounding.py"}
    await s.append(bank, "s1", _req(ask, thoughts=True, document=False), request_context=request_context)
    [delivered] = (await s.append(bank, "s1", _req(), request_context=request_context)).thoughts
    assert delivered.source is not None
    assert (delivered.source.document_id, delivered.source.quote) == (
        "chat:pay",
        "We agreed: half cents round down, always.",
    )


async def test_a_new_session_with_the_same_request_still_hears_what_an_earlier_one_set_aside(
    memory, request_context, monkeypatch
):
    """Sessions are independent: what one set aside never mutes a note in another, same request or not."""
    bank, s = _bank(), memory.sessions
    note, memory_id = "Before you touch runs/: they are outside the cleanup rules.", str(uuid.uuid4())
    job = "You are running the scheduled job 'disk-guard'. Read JOB.md and do what it says. Write runs/1/summary.md."
    monkeypatch.setattr(memory, "reflect_async", _reflect_stub([(note, [memory_id])], []))
    await s.append(
        bank,
        "run1",
        _req({"id": "1", "role": "user", "text": job}, thoughts=True, document=False),
        request_context=request_context,
    )
    [first] = (await s.get(bank, "run1", request_context=request_context)).thoughts
    aside = f"> 🧠 Hindsight thought #{first.number} — runs/ rules; no change: other task."
    await s.append(bank, "run1", _req({"id": "a", "role": "assistant", "text": aside}), request_context=request_context)

    calls: list[dict] = []
    monkeypatch.setattr(memory, "reflect_async", _reflect_stub([(note, [memory_id])], calls))
    await s.append(
        bank,
        "run2",
        _req({"id": "1", "role": "user", "text": job}, thoughts=True, document=False),
        request_context=request_context,
    )

    assert [t.text for t in (await s.get(bank, "run2", request_context=request_context)).thoughts] == [note]
    assert note not in calls[0]["context"], "the check is not told another session's set-aside notes"


@pytest.mark.parametrize(
    ("line", "verdict", "reason"),
    [
        ("> 🧠 **Thanks to Hindsight thought #7**, I kept K at 1024.", "used", "I kept K at 1024."),
        (
            "> 🧠 Hindsight thought #7 — K is 1024; all clear: this change does not touch K.",
            "all_clear",
            "this change does not touch K.",
        ),
        (
            "> 🧠 Hindsight thought #7 — K is 1000; outdated: the commit it cites sets 1024.",
            "outdated",
            "the commit it cites sets 1024.",
        ),
        # The line without the 🧠 (dropped 2026-12-14).
        (
            "> Hindsight thought #7 — K is 1024; all clear: this change does not touch K.",
            "all_clear",
            "this change does not touch K.",
        ),
        ("> **Thanks to Hindsight thought #7**, I kept K at 1024.", "used", "I kept K at 1024."),
        ("- Hindsight thought #7 — K is 1024; all clear: done.", "all_clear", "done."),
        ("> 1. Hindsight thought #7 — K is 1000; outdated: it is 1024.", "outdated", "it is 1024."),
        # The words asked before 2026-12-14, still written by agents in sessions started earlier.
        (
            "> 🧠 Hindsight thought #7 — K is 1024; no change: I already used 1024.",
            "all_clear",
            "I already used 1024.",
        ),
        (
            "> 🧠 Hindsight thought #7 — K is 1000; wrong: the commit it cites sets 1024.",
            "outdated",
            "the commit it cites sets 1024.",
        ),
        (
            "> 🧠 Hindsight thought #7 — K is 1024; already had it: the fix uses 1024 since the first edit.",
            "known",
            "the fix uses 1024 since the first edit.",
        ),
        ("> 🧠 Hindsight thought #7 — K is 1024", "all_clear", "K is 1024"),
        # Thoughts that changed nothing share one line (plural), each read on its own.
        (
            "> 🧠 Hindsight thoughts #7, #9 — two ports notes; no change: other task.",
            "all_clear",
            "other task.",
        ),
        # The shape an agent wrote in beta: a colon, and a sentence before "No change:".
        (
            "> 🧠 Hindsight thought #7: K is 1024. No change: the fix already uses it.",
            "all_clear",
            "the fix already uses it.",
        ),
        # Live drift: no dash or colon, no quote mark, "said" and a capital "Wrong:" (2026-11-13).
        (
            "🧠 Hindsight thought #7 said K is 1000. Wrong: the commit it cites sets 1024.",
            "outdated",
            "the commit it cites sets 1024.",
        ),
        (
            "🧠 Hindsight thought #7 said K is 1024. No change: I already used it.",
            "all_clear",
            "I already used it.",
        ),
    ],
)
def test_the_line_an_agent_writes_about_a_note_gives_its_verdict(line, verdict, reason):
    from hindsight_api.engine.sessions.service import thought_feedback

    fb = thought_feedback(line)[7]
    assert (fb.verdict, fb.reason) == (verdict, reason)


def test_thoughts_that_changed_nothing_can_share_one_line():
    from hindsight_api.engine.sessions.service import thought_feedback

    fb = thought_feedback("> 🧠 Hindsight thoughts #7, #9 and #12 — ports and screenshots; no change: other task.")
    assert sorted(fb) == [7, 9, 12] and {f.verdict for f in fb.values()} == {"all_clear"}


def test_a_thought_named_inside_a_sentence_is_not_a_verdict():
    from hindsight_api.engine.sessions.service import thought_feedback

    assert thought_feedback("As Hindsight thought #7 said, K is 1024, so I kept it.") == {}
    assert thought_feedback("Hindsight thought #7 flagged K; I changed it to 1024.") == {}


def test_used_wins_when_a_message_names_a_note_twice():
    from hindsight_api.engine.sessions.service import thought_feedback

    text = "> 🧠 Hindsight thought #3 — x; no change: done\n> 🧠 **Thanks to Hindsight thought #3**, fixed y."
    assert thought_feedback(text)[3].verdict == "used"


async def test_a_wrong_verdict_mutes_the_note_and_a_later_credit_wins(memory, request_context, monkeypatch):
    from hindsight_api.engine.sessions.watch import WatchState

    note = "Before you change units.py: K is 1000."
    monkeypatch.setattr(memory, "reflect_async", _reflect_stub([(note, [str(uuid.uuid4())])], []))
    bank, s = _bank(), memory.sessions
    ask = {"id": "u", "role": "user", "text": "Fix the unit sizes in units.py"}
    await s.append(bank, "s1", _req(ask, thoughts=True, document=False), request_context=request_context)
    [n] = (await s.get(bank, "s1", request_context=request_context)).thoughts
    wrong = f"🧠 Hindsight thought #{n.number} said K is 1000. Wrong: the commit sets 1024."
    await s.append(bank, "s1", _req({"id": "a", "role": "assistant", "text": wrong}), request_context=request_context)
    state = WatchState.model_validate(await _column(memory, bank, "s1", "watch_state"))
    assert state.set_aside == [n.number]
    credit = f"> 🧠 **Thanks to Hindsight thought #{n.number}**, I kept K after all."
    await s.append(bank, "s1", _req({"id": "b", "role": "assistant", "text": credit}), request_context=request_context)
    detail = await s.get(bank, "s1", request_context=request_context)
    assert detail.verdicts == {"used": 1, "outdated": 0} and detail.thoughts[0].feedback.verdict == "used"
    state = WatchState.model_validate(await _column(memory, bank, "s1", "watch_state"))
    assert state.set_aside == []


async def test_notes_are_numbered_across_the_bank_and_found_by_number(memory, request_context, monkeypatch):
    """A note's number names one note in the bank, and "#N" finds the session that got it."""
    bank = _bank()
    s = memory.sessions
    monkeypatch.setattr(
        memory,
        "reflect_async",
        _reflect_stub([("Before you change units.py: K is 1024.", [str(uuid.uuid4())])] * 2, []),
    )
    for sid in ("s1", "s2"):
        await s.append(
            bank,
            sid,
            _req({"id": "u", "role": "user", "text": "Fix the unit sizes in units.py"}, thoughts=True, document=False),
            request_context=request_context,
        )
    numbers = {
        sid: [n.number for n in (await s.get(bank, sid, request_context=request_context)).thoughts]
        for sid in ("s1", "s2")
    }
    # Each session's notes count from seq 1; the numbers are unique in the bank.
    first, second = sorted(numbers["s1"] + numbers["s2"])
    assert second == first + 1
    newest = "s1" if numbers["s1"] == [second] else "s2"
    for q in (f"#{second}", str(second)):
        found = await s.list(bank, q=q, request_context=request_context)
        assert [x.session_id for x in found.items] == [newest], q
    assert (await s.list(bank, q="#999999", request_context=request_context)).items == []


async def test_a_note_keeps_every_step_that_made_it_and_each_check_leaves_a_short_record(
    memory, request_context, monkeypatch
):
    """Notes are few: each keeps how the server made it (what reflect was told, its searches and model
    calls, the memories used). Every check, note or not, leaves a short record."""
    note = "Before you change pay/rounding.py: half cents round down."
    memory_id = str(uuid.uuid4())
    calls: list[dict] = []
    monkeypatch.setattr(memory, "reflect_async", _reflect_stub([(note, [memory_id]), ("", [])], calls))
    bank, s = _bank(), memory.sessions
    ask = {"id": "1", "role": "user", "text": "Fix the half cent rounding in pay/rounding.py"}
    await s.append(bank, "s1", _req(ask, thoughts=True, document=False), request_context=request_context)
    await s.append(bank, "s1", _req(*_edit("2", "def round_half(x): ...")), request_context=request_context)

    detail = await s.get(bank, "s1", request_context=request_context)
    (sent,) = detail.thoughts
    assert sent.moment == "Fix the half cent rounding in pay/rounding.py"
    trace = sent.trace
    assert trace is not None and trace.question == QUESTION and trace.answer == note
    # Reflect picks its own searches: none are handed to it.
    assert "Fix the half cent rounding" in trace.context
    assert [m.id for m in trace.memories] == [memory_id]
    assert [(st.kind, st.ms, st.input_tokens, st.output_tokens) for st in trace.steps] == [("final", 5, 100, 10)]
    # Each check is its own trace: its model calls are the llm_requests rows with this trace_id.
    assert trace.trace_id is not None and trace.trace_id == calls[0]["trace_id"]
    # Three LLM calls at most: the search query, one follow-up search and the answer.
    assert all(c["_max_llm_calls"] == 3 for c in calls)
    # The work's check stayed silent; its record names the newest step of the batch.
    assert [(c.trigger, c.outcome, c.thought_number) for c in detail.recent_moments] == [
        ("request", "thought", sent.number),
        ("work", "silent", None),
    ]
    assert detail.recent_moments[1].moment.startswith("agent said: I changed p (2)")
    # A sent thought keeps its trace on the thought; a silent check keeps its own on the record, so a
    # wrong silence can be read.
    assert detail.recent_moments[0].trace is None
    silent = detail.recent_moments[1].trace
    assert silent is not None and silent.question == QUESTION and silent.answer == ""
    assert silent.trace_id == calls[1]["trace_id"] != trace.trace_id
    assert "agent said: I changed p (2)" in silent.context


async def test_turns_are_read_by_seq_in_pages(memory, request_context, api_client):
    bank, s = _bank(), memory.sessions
    say = lambda i: {"id": str(i), "role": "user" if i % 2 else "assistant", "text": f"line {i}"}  # noqa: E731
    await s.append(bank, "s1", _req(*(say(i) for i in range(1, 6))), request_context=request_context)
    page = await s.read_turns(bank, "s1", from_seq=2, limit=2, request_context=request_context)
    assert [(t.seq, t.content) for t in page.items] == [(2, "line 2"), (3, "line 3")] and page.more
    rest = await s.read_turns(bank, "s1", from_seq=4, request_context=request_context)
    assert [t.seq for t in rest.items] == [4, 5] and not rest.more
    window = await s.read_turns(bank, "s1", from_seq=2, to_seq=3, limit=2, request_context=request_context)
    assert [t.seq for t in window.items] == [2, 3] and not window.more
    r = await api_client.get(f"/v1/default/banks/{bank}/sessions/s1/turns", params={"from_seq": 5})
    assert [t["content"] for t in r.json()["items"]] == ["line 5"]
    assert (await api_client.get(f"/v1/default/banks/{bank}/sessions/missing/turns")).status_code == 404


async def test_search_finds_turns_by_their_words_with_hatchery_filters(memory, request_context, api_client):
    """BM25 best first, with the words around the match; filtered by session, role and time; one bank only."""
    bank, other, s = _bank(), _bank(), memory.sessions
    await s.append(
        bank,
        "a",
        _req(
            {"id": "1", "role": "user", "text": "Why does the invoice rounding drop half cents?"},
            {
                "id": "2",
                "role": "assistant",
                "text": "The invoice rounding uses floor, so half cents drop. Rounding rounding.",
            },
            {
                "id": "3",
                "role": "assistant",
                "kind": "tool_call",
                "tool": "Bash",
                "call_id": "c",
                "input": {"command": "ls"},
            },
            {"id": "4", "role": "tool", "kind": "tool_result", "call_id": "c", "text": "files: invoice and rounding"},
        ),
        request_context=request_context,
    )
    await s.append(
        bank,
        "b",
        _req({"id": "1", "role": "user", "text": "Deploy the invoice service"}),
        request_context=request_context,
    )
    await s.append(
        other,
        "a",
        _req({"id": "1", "role": "user", "text": "invoice rounding elsewhere"}),
        request_context=request_context,
    )

    found = await s.search(bank, TurnSearch(query="invoice rounding", limit=10), request_context=request_context)
    hits = [(h.session_id, h.seq, h.role) for h in found.hits]
    assert set(hits) == {("a", 1, "user"), ("a", 2, "assistant"), ("a", 4, "tool"), ("b", 1, "user")}
    assert hits[0] == ("a", 2, "assistant")  # the turn that says it most ranks first
    assert hits[-1] == ("b", 1, "user")  # one of the two words
    assert not found.more and all(h.score > 0 for h in found.hits)
    assert found.hits[0].snippet.startswith("The invoice rounding uses floor")

    def only(**kw):
        return s.search(
            bank, TurnSearch(**{"query": "invoice rounding", "limit": 10, **kw}), request_context=request_context
        )

    assert {(h.session_id, h.seq) for h in (await only(session_ids=["b"])).hits} == {("b", 1)}
    assert {(h.session_id, h.seq) for h in (await only(role="user")).hits} == {("a", 1), ("b", 1)}
    assert (await only(start=datetime.now(timezone.utc) + timedelta(minutes=1))).hits == []
    assert len((await only(end=datetime.now(timezone.utc) + timedelta(minutes=1))).hits) == 4
    capped = await only(limit=1)
    assert len(capped.hits) == 1 and capped.more

    r = await api_client.get(
        f"/v1/default/banks/{bank}/sessions/search", params={"q": "invoice", "role": "user", "session_ids": ["a", "b"]}
    )
    assert r.status_code == 200 and {(h["session_id"], h["seq"]) for h in r.json()["hits"]} == {("a", 1), ("b", 1)}
    assert (await api_client.get(f"/v1/default/banks/{bank}/sessions/search", params={"q": "zzzz"})).json() == {
        "hits": [],
        "more": False,
    }
    later = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
    search = f"/v1/default/banks/{bank}/sessions/search"
    assert (await api_client.get(search, params={"q": "invoice rounding", "start_date": later})).json()["hits"] == []
    assert len((await api_client.get(search, params={"q": "invoice rounding", "end_date": later})).json()["hits"]) == 4


@pytest.mark.parametrize(
    "extension,match,order",
    [
        (
            "native",
            "AND t.search_vector @@ to_tsquery('simple', $2)",
            "ts_rank_cd(t.search_vector, to_tsquery('simple', $2)) DESC",
        ),
        ("pg_search", "AND t.search_vector @@@ paradedb.boolean(", "paradedb.score(t.search_vector) DESC"),
        (
            "pg_textsearch",
            "AND t.text <@> to_bm25query($2, 'idx_session_turns_text_search') < 0",
            "t.text <@> to_bm25query($2, 'idx_session_turns_text_search') ASC",
        ),
        ("pgroonga", "AND t.text &@~ ", "pgroonga_score(t.tableoid, t.ctid) DESC, t.session_id, t.seq"),
        ("vchord", "to_bm25query('idx_session_turns_text_search', tokenize($2, 'llmlingua2'))", "DESC"),
    ],
)
def test_session_search_uses_each_backends_bm25_over_the_text_column(extension, match, order):
    """The same BM25 clauses as the knowledge passages (one plain `text` column), native included."""
    from hindsight_api.engine.sql.postgresql import page_bm25_arm

    arm = page_bm25_arm(
        extension, table_alias="t", text_param="$2", table="session_turns", pgroonga_max_query_matches=3000
    )
    assert match in arm.match_filter and arm.order_by.endswith(order)
    oracle = page_bm25_arm(
        extension,
        table_alias="t",
        text_param="$2",
        table="session_turns",
        backend_type="oracle",
        pgroonga_max_query_matches=3000,
    )
    assert "CONTAINS(t.text," in oracle.match_filter


async def test_a_tool_output_kept_without_index_is_read_but_not_searched(memory, request_context):
    bank, s = _bank(), memory.sessions
    tool = {"id": "2", "role": "tool", "kind": "tool_result", "call_id": "c", "text": "secret-ish build log"}
    await s.append(
        bank,
        "quiet",
        _req({"id": "1", "role": "user", "text": "build it"}, tool, index_tool_output=False),
        request_context=request_context,
    )
    await s.append(bank, "loud", _req(dict(tool)), request_context=request_context)
    assert await _turns(memory, bank, "quiet", request_context) == [
        ("user", "build it"),
        ("tool", "secret-ish build log"),
    ]
    found = await s.search(bank, TurnSearch(query="log", limit=10), request_context=request_context)
    assert [(h.session_id, h.seq) for h in found.hits] == [("loud", 1)]


async def test_drop_saved_turns_deletes_them_once_saved(memory, request_context, monkeypatch):
    """The content goes at once, even in a session far under RESEND_TURNS_KEPT turns: only the ids stay."""
    _env(monkeypatch, "HINDSIGHT_API_SESSION_SAVE_EVERY_TURNS", "1")
    submitted = _record_retains(memory, monkeypatch)
    bank, s = _bank(), memory.sessions
    await s.append(
        bank,
        "s1",
        _req({"id": "1", "role": "user", "text": "hello"}, {"kind": "turn_end"}, drop_saved_turns=True),
        request_context=request_context,
    )
    assert _lines(submitted[0]["contents"][0])[1:] == [("user", "hello")]
    assert await _turns(memory, bank, "s1", request_context) == []
    found = await s.search(bank, TurnSearch(query="hello", limit=10), request_context=request_context)
    assert found.hits == []
    await s.append(bank, "s1", _req({"id": "2", "role": "user", "text": "after"}), request_context=request_context)
    page = await s.read_turns(bank, "s1", request_context=request_context)
    assert [(t.seq, t.content) for t in page.items] == [(2, "after")]  # numbering goes on
    summary = await s.get(bank, "s1", request_context=request_context)
    assert (summary.turn_count, summary.saved_turn_count, summary.unsaved_turn_count) == (2, 1, 1)


async def test_a_batch_resent_after_its_turns_were_saved_and_dropped_is_not_stored_again(
    memory, request_context, monkeypatch
):
    """The latest saved turns keep their ids (RESEND_TURNS_KEPT), so a retry after a lost response finds them."""
    _env(monkeypatch, "HINDSIGHT_API_SESSION_SAVE_EVERY_TURNS", "1")
    submitted = _record_retains(memory, monkeypatch)
    bank, s = _bank(), memory.sessions
    batch = _req({"id": "1", "role": "user", "text": "hello"}, {"kind": "turn_end"}, drop_saved_turns=True)
    await s.append(bank, "s1", batch, request_context=request_context)
    await s.append(bank, "s1", batch, request_context=request_context)
    assert len(submitted) == 1
    summary = await s.get(bank, "s1", request_context=request_context)
    assert (summary.message_count, summary.turn_count, summary.turns_since_save) == (1, 1, 0)


async def test_thoughts_work_without_a_document(memory, request_context, monkeypatch):
    """The watcher reads the bank's memories, not this session's: with `document` off it still checks
    and sends a thought, and nothing is saved."""
    submitted = _record_retains(memory, monkeypatch)
    monkeypatch.setattr(memory, "reflect_async", _reflect_stub([("K is 1024 here.", [str(uuid.uuid4())])], []))
    bank, s = _bank(), memory.sessions
    ask = {"id": "1", "role": "user", "text": "Fix the unit sizes in units.py"}
    r = await s.append(
        bank, "s1", _req(ask, {"kind": "turn_end"}, thoughts=True, document=False), request_context=request_context
    )
    detail = await s.get(bank, "s1", request_context=request_context)
    assert [n.text for n in detail.thoughts] == ["K is 1024 here."] and detail.thoughts[0].turn_seq == 1
    _env(monkeypatch, "HINDSIGHT_API_SESSION_IDLE_MS", "0")
    await s.run_sync({"bank_id": bank, "session_id": "s1"})
    assert submitted == [] and r.thoughts == []
    assert (await s.append(bank, "s1", _req(), request_context=request_context)).thoughts[0].text == "K is 1024 here."


async def test_flags_come_from_the_bank_and_change_with_patch(memory, request_context, monkeypatch, api_client):
    submitted = _record_retains(memory, monkeypatch)
    bank, s = _bank(), memory.sessions
    await s.append(
        bank, "first", _req({"id": "0", "role": "user", "text": "make the bank"}), request_context=request_context
    )
    _env(monkeypatch, "HINDSIGHT_API_SESSION_IDLE_MS", "0")
    r = await api_client.patch(
        f"/v1/default/banks/{bank}/config", json={"updates": {"session_document": False, "session_thoughts": True}}
    )
    assert r.status_code == 200
    await s.append(bank, "s1", _req({"id": "1", "role": "user", "text": "hello"}), request_context=request_context)
    summary = (await api_client.get(f"/v1/default/banks/{bank}/sessions/s1")).json()
    flags = ("document", "thoughts", "drop_saved_turns", "index_tool_output")
    assert [summary["settings"][f] for f in flags] == [False, True, False, True]
    # An existing session keeps the flags it was created with.
    assert (await s.get(bank, "first", request_context=request_context)).settings.document
    # PATCH changes only what it names; turning `document` on saves the turns kept so far.
    r = await api_client.patch(f"/v1/default/banks/{bank}/sessions/s1", json={"document": True, "thoughts": False})
    assert r.status_code == 200 and [r.json()["settings"][f] for f in flags] == [True, False, False, True]
    assert len(submitted) == 1 and _lines(submitted[0]["contents"][0])[1:] == [("user", "hello")]
    # The options an append carries change the flags too.
    await s.append(bank, "s1", _req(index_tool_output=False), request_context=request_context)
    assert not (await s.get(bank, "s1", request_context=request_context)).settings.index_tool_output
    assert (
        await api_client.patch(f"/v1/default/banks/{bank}/sessions/nope", json={"thoughts": True})
    ).status_code == 404


async def test_a_moment_set_aside_before_any_check_is_kept_with_why(memory, request_context, monkeypatch):
    """The session's record shows every moment, not only the checked ones: work a new request came
    before is kept as `not checked: ...`, with when it was seen."""
    monkeypatch.setattr(memory, "reflect_async", _reflect_stub([], []))
    bank, s = _bank(), memory.sessions
    said = {"id": "1", "role": "assistant", "text": "I will clean the build folder and then redeploy the service."}
    ask = {"id": "2", "role": "user", "text": "Stop, update the changelog for the release first"}
    await s.append(bank, "s1", _req(said, ask, thoughts=True, document=False), request_context=request_context)
    detail = await s.get(bank, "s1", request_context=request_context)
    passed, checked = detail.recent_moments
    assert (passed.trigger, passed.outcome) == ("work", "not checked: a new request came first")
    assert (passed.turn_seq, checked.turn_seq) == (1, 2)  # the turns that made the moments
    assert passed.seen_at is not None and passed.started_at is None
    # The request that came first was checked: seen, then started, then ended.
    assert (checked.trigger, checked.outcome) == ("request", "silent")
    assert checked.seen_at <= checked.started_at <= checked.at
    assert detail.outcomes == {"not checked: a new request came first": 1, "silent": 1} and detail.checked_count == 1


@pytest.mark.parametrize("multi_bank", [True, False])
async def test_mcp_session_tools_list_search_and_read_within_hatchery_limits(memory, request_context, multi_bank):
    from fastmcp import FastMCP

    from hindsight_api.api.mcp import _get_mcp_tools
    from hindsight_api.mcp_tools import MCPToolsConfig, register_mcp_tools

    bank, s = _bank(), memory.sessions
    long_output = "x" * 40_000
    await s.append(
        bank,
        "s1",
        _req(
            {"id": "1", "role": "user", "text": "Why is the deploy slow?"},
            {"id": "2", "role": "tool", "kind": "tool_result", "call_id": "c", "text": long_output},
            {"id": "3", "role": "assistant", "text": "The deploy waits on the cache warmup."},
        ),
        request_context=request_context,
    )
    mcp = FastMCP("test")
    register_mcp_tools(
        mcp,
        memory,
        MCPToolsConfig(
            bank_id_resolver=lambda: bank,
            include_bank_id_param=multi_bank,
            tools={"list_sessions", "search_sessions", "get_session"},
        ),
    )
    tools = _get_mcp_tools(mcp)
    assert set(tools) == {"list_sessions", "search_sessions", "get_session"}
    assert ("bank_id" in tools["get_session"].parameters["properties"]) is multi_bank

    async def use_tool(name: str, **args) -> dict:
        result = await tools[name].fn(**args)
        return json.loads(result) if multi_bank else result

    listed = await use_tool("list_sessions", limit=500)
    assert [x["session_id"] for x in listed["sessions"]] == ["s1"] and listed["next_cursor"] is None
    found = await use_tool("search_sessions", query="deploy warmup", role="assistant")
    assert [(h["session_id"], h["seq"]) for h in found["hits"]] == [("s1", 3)]
    read = await use_tool("get_session", session_id="s1", limit=500)
    assert [t["seq"] for t in read["turns"]] == [1, 2, 3] and not read["more"] and read["truncated"]
    # The long output is cut to the budget left; the turn after it still gets its minimum share.
    assert read["turns"][1]["truncated"] and len(read["turns"][1]["content"]) < 32768
    assert read["turns"][2]["content"] == "The deploy waits on the cache warmup."
    assert "not found" in (await use_tool("get_session", session_id="nope"))["error"]
    # A bad date or cursor is the caller's mistake, named in the error, never silently ignored.
    bad_date = await use_tool("list_sessions", start_date="last tuesday")
    assert bad_date["error"].startswith("start_date: Invalid timestamp format 'last tuesday'")
    bad_end = await use_tool("search_sessions", query="deploy", end_date="2026-13-45")
    assert bad_end["error"].startswith("end_date: Invalid timestamp format")
    bad_cursor = await use_tool("list_sessions", cursor="page-2")
    assert bad_cursor["error"] == "cursor: 'page-2' is not a cursor; pass the next_cursor of the previous page"


async def test_a_long_turn_is_indexed_by_its_first_and_last_4kb(memory, request_context):
    """The cap keeps the index small and ranking fast (_text_search.session_turns_indexed_text): a word
    only in the middle of a long tool output is not found, its head and tail are, and the turn reads
    back whole."""
    bank, s = _bank(), memory.sessions
    output = "headword " + "filler " * 2000 + "middleword " + "filler " * 2000 + "tailword"
    tool = {"id": "1", "role": "tool", "kind": "tool_result", "call_id": "c", "text": output}
    await s.append(bank, "s1", _req(tool), request_context=request_context)

    async def seqs(q: str) -> list[int]:
        found = await s.search(bank, TurnSearch(query=q, limit=5), request_context=request_context)
        return [h.seq for h in found.hits]

    assert await seqs("headword") == [1] and await seqs("tailword") == [1]
    assert await seqs("middleword") == []
    assert await _turns(memory, bank, "s1", request_context) == [("tool", output)]


async def test_the_native_turn_index_is_bank_scoped_with_no_pending_list(memory):
    """GIN over (bank_id, search_vector) with btree_gin, fastupdate off: see
    _text_search.create_session_turns_native_index for why."""
    from hindsight_api.config import get_config

    if get_config().text_search_extension != "native":
        pytest.skip("the native index only")
    backend = await memory._get_backend()
    async with backend.acquire() as conn:
        indexdef = await conn.fetchval(
            "SELECT indexdef FROM pg_indexes WHERE indexname = 'idx_session_turns_text_search' "
            "AND schemaname = current_schema()"
        )
    assert "USING gin (bank_id, search_vector)" in indexdef and "fastupdate=off" in indexdef


async def test_a_rare_word_ranks_above_a_common_one(memory, request_context):
    """Native search weights words by rarity (BM25 IDF): a turn with the rare word of the query beats
    turns that say only its common word, however often. ts_rank_cd alone ranked the common word first."""
    from hindsight_api.config import get_config

    if get_config().text_search_extension != "native":
        pytest.skip("the native ranking only")
    bank, s = _bank(), memory.sessions
    common = [{"id": str(i), "role": "assistant", "text": "labels labels labels on every chart"} for i in range(30)]
    await s.append(bank, "busy", _req(*common), request_context=request_context)
    await s.append(
        bank, "rare", _req({"id": "1", "role": "user", "text": "the sankey chart"}), request_context=request_context
    )
    found = await s.search(bank, TurnSearch(query="sankey labels", limit=3), request_context=request_context)
    assert [(h.session_id, h.seq) for h in found.hits] == [("rare", 1)]
    assert found.hits[0].snippet == "the sankey chart" and not found.more
    # The common word alone still finds its turns.
    only_common = await s.search(bank, TurnSearch(query="labels", limit=3), request_context=request_context)
    assert len(only_common.hits) == 3 and only_common.more


async def test_native_search_ranks_the_newest_matches_only(memory, request_context, monkeypatch):
    """Ranking reads each match's vector, so native search ranks a pool of the newest RANK_POOL
    matches (850k turns: 15-19 s for a common word, 29 ms with a pool of 2,000). Newest, not the
    index's storage order, which hands back the oldest first."""
    from hindsight_api.config import get_config
    from hindsight_api.engine.sessions import turns as T

    if get_config().text_search_extension != "native":
        pytest.skip("the native ranking only")
    monkeypatch.setattr(T, "RANK_POOL", 3)
    bank, s = _bank(), memory.sessions
    for i in range(1, 7):
        await s.append(
            bank,
            "s1",
            _req({"id": str(i), "role": "user", "text": f"deploy step {i}"}),
            request_context=request_context,
        )
    found = await s.search(bank, TurnSearch(query="deploy", limit=10), request_context=request_context)
    assert [h.seq for h in found.hits] == [6, 5, 4] and not found.more


async def test_the_summary_counts_saved_and_waiting_turns_by_seq(memory, request_context, monkeypatch):
    """saved = the last saved turn's seq, waiting = the turns after it: turns, not document lines."""
    _env(monkeypatch, "HINDSIGHT_API_SESSION_SAVE_EVERY_TURNS", "1")
    _record_retains(memory, monkeypatch)
    bank, s = _bank(), memory.sessions
    turn = (
        {"id": "1", "role": "user", "text": "hi"},
        {"id": "2", "role": "assistant", "text": "hello"},
        {"kind": "turn_end"},
    )
    await s.append(bank, "s1", _req(*turn), request_context=request_context)
    await s.append(bank, "s1", _req({"id": "3", "role": "user", "text": "more"}), request_context=request_context)
    summary = await s.get(bank, "s1", request_context=request_context)
    assert (summary.turn_count, summary.saved_turn_count, summary.unsaved_turn_count) == (3, 2, 1)


async def test_a_turn_keeps_the_time_the_client_says_it_was_said(memory, request_context):
    """A tool call and its output sent in one append would both be stamped on arrival, and the tool
    would show as taking no time; with the client's clock each keeps its own. Never in the future."""
    bank, s = _bank(), memory.sessions
    said = datetime.now(timezone.utc) - timedelta(minutes=5)
    later = datetime.now(timezone.utc) + timedelta(days=1)
    await s.append(
        bank,
        "s1",
        SessionAppendRequest(
            messages=[
                SessionMessage(id="1", role="user", content="list files", timestamp=said),
                SessionMessage(id="2", role="assistant", content="done", timestamp=later),
                SessionMessage(id="3", role="assistant", content="no clock"),
            ]
        ),
        request_context=request_context,
    )
    page = await s.read_turns(bank, "s1", request_context=request_context)
    first, future, plain = page.items
    assert abs((first.at - said).total_seconds()) < 0.001
    assert future.at < later and abs((future.at - plain.at).total_seconds()) < 5


async def test_a_turn_is_open_until_its_turn_end(memory, request_context):
    bank, s = _bank(), memory.sessions
    await s.append(bank, "s1", _req({"id": "1", "role": "user", "text": "fix it"}), request_context=request_context)
    assert (await s.get(bank, "s1", request_context=request_context)).turn_open
    await s.append(bank, "s1", _req({"kind": "turn_end"}), request_context=request_context)
    assert not (await s.get(bank, "s1", request_context=request_context)).turn_open
    await s.append(bank, "s1", _req({"id": "2", "role": "user", "text": "and this"}), request_context=request_context)
    assert (await s.get(bank, "s1", request_context=request_context)).turn_open


async def test_an_assistant_turn_keeps_the_model_call_that_wrote_it(memory, request_context):
    """Token usage comes with the message, as the client's transcript records it; it is kept, not summed."""
    from hindsight_api.engine.sessions.models import ModelCall

    bank, s = _bank(), memory.sessions
    call = ModelCall(id="msg_1", model="m", input_tokens=4, output_tokens=120, cache_read_tokens=900)
    await s.append(
        bank,
        "s1",
        SessionAppendRequest(
            messages=[
                SessionMessage(id="1", role="user", content="hi"),
                SessionMessage(id="2", role="assistant", content="hello", model_call=call),
            ]
        ),
        request_context=request_context,
    )
    page = await s.read_turns(bank, "s1", request_context=request_context)
    assert page.items[1].model_call == call and not hasattr(page.items[0], "model_call")


async def test_retention_removes_old_moments_and_saved_turns_never_an_unsaved_one(memory, request_context, monkeypatch):
    """Turns and moments are kept HINDSIGHT_API_SESSION_RETENTION_DAYS, like the LLM request log; a
    turn not saved into the document yet is never removed, however old: it would be lost from memory.
    The session row and its counts stay."""
    from hindsight_api.engine.maintenance import MaintenanceLoop

    _env(monkeypatch, "HINDSIGHT_API_SESSION_SAVE_EVERY_TURNS", "1")
    _record_retains(memory, monkeypatch)
    monkeypatch.setattr(memory, "reflect_async", _reflect_stub([("", [])], []))
    bank, s = _bank(), memory.sessions
    ask = {"id": "1", "role": "user", "text": "Fix the rounding bug in pay/rounding.py please"}
    await s.append(
        bank, "s1", _req(ask, {"kind": "turn_end"}, thoughts=True, document=True), request_context=request_context
    )
    _env(monkeypatch, "HINDSIGHT_API_SESSION_SAVE_EVERY_TURNS", "10")
    await s.append(
        bank, "s1", _req({"id": "2", "role": "user", "text": "and the footer"}), request_context=request_context
    )
    before = await s.get(bank, "s1", request_context=request_context)
    assert (before.saved_turn_count, before.unsaved_turn_count) == (1, 1) and before.recent_moments
    backend = await memory._get_backend()
    async with backend.acquire() as conn:
        await conn.execute("UPDATE session_turns SET created_at = now() - interval '30 days' WHERE bank_id = $1", bank)
        await conn.execute("UPDATE session_moments SET at = now() - interval '30 days' WHERE bank_id = $1", bank)

    loop = MaintenanceLoop(memory)
    await loop._purge_expired("session_moments", "at", 7)
    await loop._purge_expired("session_turns", "created_at", 7)

    after = await s.get(bank, "s1", request_context=request_context)
    assert [seq for seq, _ in await _turn_seqs(memory, bank, "s1")] == [2]  # the unsaved turn stays
    assert (
        after.recent_moments == [] and after.outcomes == before.outcomes and after.checked_count == before.checked_count
    )


async def test_retention_removes_old_turns_of_a_session_that_does_not_save(memory, request_context):
    """With `document` off nothing is ever saved, so no turn is held back for memory: they expire."""
    from hindsight_api.engine.maintenance import MaintenanceLoop

    bank, s = _bank(), memory.sessions
    await s.append(
        bank, "s1", _req({"id": "1", "role": "user", "text": "hi"}, document=False), request_context=request_context
    )
    backend = await memory._get_backend()
    async with backend.acquire() as conn:
        await conn.execute("UPDATE session_turns SET created_at = now() - interval '30 days' WHERE bank_id = $1", bank)
    await MaintenanceLoop(memory)._purge_expired("session_turns", "created_at", 7)
    assert await _turn_seqs(memory, bank, "s1") == []


async def test_retention_asks_a_store_that_keeps_turns_for_what_the_sql_would_delete(
    memory, request_context, monkeypatch
):
    """A bank whose turns its memories store keeps is out of reach of the SQL: the sweep asks the
    store, per bank, for each session's bound — its saved seq, or every turn when it keeps no
    document — and the same cutoff."""
    from datetime import datetime, timedelta, timezone

    from hindsight_api.engine import maintenance

    _env(monkeypatch, "HINDSIGHT_API_SESSION_SAVE_EVERY_TURNS", "1")
    _record_retains(memory, monkeypatch)
    monkeypatch.setattr(memory, "reflect_async", _reflect_stub([("", [])], []))
    bank, s = _bank(), memory.sessions
    ask = {"id": "1", "role": "user", "text": "Fix the rounding bug in pay/rounding.py please"}
    await s.append(
        bank, "saves", _req(ask, {"kind": "turn_end"}, thoughts=True, document=True), request_context=request_context
    )
    _env(monkeypatch, "HINDSIGHT_API_SESSION_SAVE_EVERY_TURNS", "10")
    await s.append(
        bank, "saves", _req({"id": "2", "role": "user", "text": "and the footer"}), request_context=request_context
    )
    await s.append(
        bank, "no-doc", _req({"id": "1", "role": "user", "text": "hi"}, document=False), request_context=request_context
    )

    asked: list[tuple[str, datetime, dict[str, int]]] = []

    class Store:  # the one call the sweep makes
        async def expire(self, bank_id, before, sessions):
            asked.append((bank_id, before, sessions))

    from hindsight_api.engine.memories import get_memories

    monkeypatch.setattr(
        type(get_memories()), "session_turn_store", lambda self, b: Store() if b == bank else None, raising=False
    )
    await maintenance.MaintenanceLoop(memory)._expire_store_turns(7)

    [(got_bank, before, sessions)] = asked
    assert got_bank == bank
    assert sessions == {"saves": 1, "no-doc": maintenance._EVERY_TURN}
    assert abs(before - (datetime.now(timezone.utc) - timedelta(days=7))) < timedelta(minutes=1)


async def _turn_seqs(memory, bank: str, session: str) -> list[tuple[int, str]]:
    backend = await memory._get_backend()
    async with backend.acquire() as conn:
        rows = await conn.fetch(
            "SELECT seq, role FROM session_turns WHERE bank_id = $1 AND session_id = $2 ORDER BY seq", bank, session
        )
    return [(r["seq"], r["role"]) for r in rows]


async def test_the_file_a_request_points_to_has_its_own_column_and_is_not_rewritten_with_the_state(
    memory, request_context
):
    """The job file is the largest part of the watcher's state and rarely changes: it is kept in its own
    column, written when it changes, so an append does not rewrite it with the state."""
    bank, s = _bank(), memory.sessions
    job = {"id": "1", "role": "user", "text": "Read /jobs/site/JOB.md and do what it says."}
    read = {
        "id": "2",
        "role": "assistant",
        "kind": "tool_call",
        "tool": "Read",
        "call_id": "t1",
        "input": {"file_path": "/jobs/site/JOB.md"},
    }
    out = {"id": "3", "role": "tool", "kind": "tool_result", "call_id": "t1", "text": "Improve at most 2 pages."}
    await s.append(bank, "s1", _req(job, read, out, thoughts=True, document=False), request_context=request_context)
    assert (await _column(memory, bank, "s1", "request_file")).endswith("Improve at most 2 pages.")
    assert "request_file" not in await _column(memory, bank, "s1", "watch_state")


async def test_thought_numbers_in_the_session_keep_counting_after_old_rows_are_gone(
    memory, request_context, monkeypatch
):
    """A client acknowledges thoughts by their number in the session: it keeps counting from the
    session's count, not from the rows the retention sweep left."""
    answers = [("Half cents round down.", [str(uuid.uuid4())]), ("K is 1024.", [str(uuid.uuid4())])]
    monkeypatch.setattr(memory, "reflect_async", _reflect_stub(answers, []))
    bank, s = _bank(), memory.sessions
    ask = {"id": "1", "role": "user", "text": "Fix the rounding bug in pay/rounding.py please"}
    await s.append(bank, "s1", _req(ask, thoughts=True, document=False), request_context=request_context)
    backend = await memory._get_backend()
    async with backend.acquire() as conn:
        await conn.execute("DELETE FROM session_moments WHERE bank_id = $1", bank)
    more = {"id": "2", "role": "user", "text": "Now fix the unit sizes in units.py too"}
    await s.append(bank, "s1", _req(more), request_context=request_context)
    assert [n.seq for n in (await s.get(bank, "s1", request_context=request_context)).thoughts] == [2]


async def test_a_sentence_the_agent_already_sees_is_not_the_quote(memory, request_context, monkeypatch):
    """Coding bench dedupe-001 (2026-12-10): the right rule was quoted with the buggy line under fix,
    which the agent had in view, so it set the rule aside as unsupported. The rule's chat is quoted."""
    units = {
        "code": {
            "text": 'merge_records keys on key = (rec["email"], rec["updated"]).',
            "chunk_id": "k1",
            "document_id": "git:abc",
        },
        "rule": {
            "text": "Duplicates are the same email case-insensitively on the same day.",
            "chunk_id": "k2",
            "document_id": "chat:1",
        },
    }
    chunks = {
        "k1": 'def merge_records(primary, incoming):\n    key = (rec["email"], rec["updated"])',
        "k2": "Duplicates are the same email case-insensitively on the same day, most-filled record wins.",
    }
    _units_and_chunks(monkeypatch, memory, units, chunks)
    note = 'Your code uses key = (rec["email"], rec["updated"]); duplicates are the same email on the same day.'
    seen = 'MY REQUEST: fix dedupe. FILE crmsync/dedupe.py:\n    key = (rec["email"], rec["updated"])'
    src = await memory.sessions._source_of(_bank(), ["code", "rule"], note, request_context, seen=seen)
    assert src is not None and src.source.document_id == "chat:1" and src.source.quote.startswith("Duplicates")


async def test_a_session_cannot_be_named_search_since_that_path_is_the_search_route(memory, api_client):
    url = f"/v1/default/banks/{_bank()}/sessions/search"
    r = await api_client.post(url, json={"messages": [{"id": "a", "role": "user", "content": "hi"}]})
    assert r.status_code == 400 and "reserved" in r.json()["detail"]


async def test_an_append_sent_again_stores_nothing_twice_and_leaves_the_watcher_state_alone(memory, request_context):
    """A retry after a lost response: the turn store finds the messages by id. The session row is
    written on every append; its watcher state only when it changed."""
    bank = f"retry-{uuid.uuid4().hex[:8]}"
    s = memory.sessions
    batch = _req({"id": "a", "role": "user", "text": "hi"}, {"id": "b", "role": "assistant", "text": "hello"})
    await s.append(bank, "s1", batch, request_context=request_context)
    state = await _column(memory, bank, "s1", "watch_state")
    await s.append(bank, "s1", batch, request_context=request_context)
    assert await _turns(memory, bank, "s1", request_context) == [("user", "hi"), ("assistant", "hello")]
    assert (await s.get(bank, "s1", request_context=request_context)).message_count == 2
    assert await _column(memory, bank, "s1", "watch_state") == state


def test_the_indexed_text_is_cut_by_character_in_python():
    """#5986: cut in SQL, a SQL_ASCII database split a multibyte character and failed the append."""
    from hindsight_api._text_search import SESSION_TURN_TEXT_KEEP_CHARS, session_turns_indexed_text

    assert session_turns_indexed_text("short") == "short"
    assert session_turns_indexed_text(None) == ""
    long = "作" * 3000 + "😀" * 3000  # 9 KB + 12 KB of multibyte characters
    capped = session_turns_indexed_text(long)
    # Whole characters: the first and the last 4,096 of them, never a split byte.
    head, tail = long[:SESSION_TURN_TEXT_KEEP_CHARS], long[-SESSION_TURN_TEXT_KEEP_CHARS:]
    assert capped == f"{head} {tail}" and head.startswith("作" * 3000) and tail.endswith("😀" * 3000)
    assert capped.encode().decode() == capped


async def test_a_long_multibyte_turn_is_stored_and_found(memory, request_context):
    bank, s = _bank(), memory.sessions
    # Far over the 8 KB cut, multibyte across both cut points; the word sits in the indexed head.
    text = "zanzibar " + "作业" * 3000 + "😀" * 3000
    await s.append(bank, "s1", _req({"id": "1", "role": "user", "text": text}), request_context=request_context)
    found = await s.search(bank, TurnSearch(query="zanzibar", limit=5), request_context=request_context)
    assert [(h.session_id, h.seq) for h in found.hits] == [("s1", 1)]
    assert await _turns(memory, bank, "s1", request_context) == [("user", text)]


def test_a_trace_step_carries_tokens_only_for_an_llm_call_reflect_billed():
    """Reflect's trace records 0 tokens for a decision-model call and a failed turn: the step says
    nothing (None) rather than "billed 0"."""
    from hindsight_api.engine.sessions.service import _trace_steps

    result = ReflectResult(
        text="",
        abstained=True,
        based_on={},
        usage=TokenUsage(input_tokens=940, output_tokens=65, total_tokens=1005),
        llm_trace=[
            LLMCallTrace(scope="round_query", duration_ms=3, started_at_ms=1, input_tokens=40, output_tokens=5),
            LLMCallTrace(scope="decision_prune", duration_ms=2, started_at_ms=2),
            LLMCallTrace(scope="agent_2_err", duration_ms=9, started_at_ms=3),
            LLMCallTrace(scope="closing_done", duration_ms=7, started_at_ms=4, input_tokens=900, output_tokens=60),
        ],
    )

    assert [(st.kind, st.input_tokens, st.output_tokens) for st in _trace_steps(result)] == [
        ("round_query", 40, 5),
        ("decision_prune", None, None),
        ("agent_2_err", None, None),
        ("closing_done", 900, 60),
    ]


def test_a_check_start_read_back_without_a_timezone_is_utc():
    # Oracle returns TIMESTAMP WITH TIME ZONE naive (in UTC): reading a session mid-check failed
    # with "can't subtract offset-naive and offset-aware datetimes".
    from hindsight_api.engine.sessions.service import _checking

    now = datetime.now(timezone.utc)
    assert _checking(False, now.replace(tzinfo=None))
    assert not _checking(False, (now - timedelta(days=1)).replace(tzinfo=None))
    assert _checking(False, now) and not _checking(False, None)


# ------------------------------------------------------------------ validator hooks (metering)


class _RecordingValidator(OperationValidatorExtension):
    """The session hooks a deployment meters by, recorded; every gate allows (the base's defaults)."""

    def __init__(self) -> None:
        super().__init__({})
        self.appended: list[Any] = []
        self.searched: list[Any] = []

    async def validate_retain(self, ctx):
        return ValidationResult.accept()

    async def validate_recall(self, ctx):
        return ValidationResult.accept()

    async def validate_reflect(self, ctx):
        return ValidationResult.accept()

    async def on_session_turns_appended(self, result) -> None:
        self.appended.append(result)

    async def on_session_search_complete(self, result) -> None:
        self.searched.append(result)


async def test_a_check_is_its_own_operation_to_the_validator(memory, request_context, monkeypatch):
    """The check runs with an internal context, so the validator is told what it is: `session_check`,
    not a caller's reflect, and a deployment can gate or meter it apart."""
    from hindsight_api.engine.sessions.service import SESSION_CHECK_OPERATION

    calls: list[dict] = []
    monkeypatch.setattr(memory, "reflect_async", _reflect_stub([("", [])], calls))
    bank, s = _bank(), memory.sessions
    await s.append(
        bank,
        "s1",
        _req({"id": "1", "role": "user", "text": "Fix the rounding in pay/rounding.py"}, thoughts=True, document=False),
        request_context=request_context,
    )
    assert [c["_validator_operation"] for c in calls] == [SESSION_CHECK_OPERATION] == ["session_check"]
    # The model still sees a reflect: the LLM label (model choice, call names) is untouched.
    assert all("_operation_label" not in c for c in calls)


async def test_a_check_the_validator_refuses_is_skipped_not_failed(memory, request_context, monkeypatch):
    """A refused check (out of credit, say) is no failure: it is `skipped: <reason>`, not counted as
    checked, and the session goes on."""
    from hindsight_api.extensions import OperationValidationError

    async def refused(**kwargs):
        raise OperationValidationError("insufficient credits", 402)

    monkeypatch.setattr(memory, "reflect_async", refused)
    bank, s = _bank(), memory.sessions
    await s.append(
        bank,
        "s1",
        _req({"id": "1", "role": "user", "text": "Fix the rounding in pay/rounding.py"}, thoughts=True, document=False),
        request_context=request_context,
    )
    detail = await s.get(bank, "s1", request_context=request_context)
    assert detail.outcomes == {"skipped: insufficient credits": 1}
    assert detail.checked_count == 0 and detail.thoughts == []


async def test_the_validator_is_told_what_appended_turns_weigh(memory, request_context, monkeypatch):
    """After an append commits, on_session_turns_appended gets the new turns' range and their tokens:
    text plus each tool call's name and arguments. A retried append that adds nothing does not fire,
    and a system message (no turn) weighs nothing."""
    from hindsight_api.engine.sessions.models import ToolCall
    from hindsight_api.engine.token_encoding import count_tokens

    validator = _RecordingValidator()
    monkeypatch.setattr(memory, "_operation_validator", validator)
    bank, s = _bank(), memory.sessions
    call = ToolCall.model_validate(
        {"id": "t1", "type": "function", "function": {"name": "Read", "arguments": '{"file_path": "a.py"}'}}
    )
    req = SessionAppendRequest(
        messages=[
            SessionMessage(id="0", role="system", content="you are a coding agent"),
            SessionMessage(id="1", role="user", content="fix the rounding bug"),
            SessionMessage(id="2", role="assistant", content="reading it", tool_calls=[call]),
        ],
        session=SessionOptions(document=False),
    )
    await s.append(bank, "s1", req, request_context=request_context)
    await s.append(bank, "s1", req, request_context=request_context)  # a retry: nothing new

    [got] = validator.appended
    want = count_tokens("fix the rounding bug") + count_tokens("reading it") + count_tokens('Read{"file_path": "a.py"}')
    assert (got.bank_id, got.session_id, got.turns, got.from_seq, got.to_seq) == (bank, "s1", 2, 1, 2)
    assert got.tokens == want and got.request_context is request_context


async def test_a_failing_append_hook_does_not_fail_the_append(memory, request_context, monkeypatch):
    validator = _RecordingValidator()

    async def boom(result):
        raise RuntimeError("meter down")

    validator.on_session_turns_appended = boom
    monkeypatch.setattr(memory, "_operation_validator", validator)
    bank, s = _bank(), memory.sessions
    await s.append(bank, "s1", _req({"id": "1", "role": "user", "text": "hi"}), request_context=request_context)
    assert [seq for seq, _ in await _turn_seqs(memory, bank, "s1")] == [1]


async def test_the_validator_is_told_a_session_search_ran(memory, request_context, monkeypatch):
    bank, s = _bank(), memory.sessions
    await s.append(
        bank, "s1", _req({"id": "1", "role": "user", "text": "the invoice rounding"}), request_context=request_context
    )
    validator = _RecordingValidator()
    monkeypatch.setattr(memory, "_operation_validator", validator)
    found = await s.search(bank, TurnSearch(query="rounding", limit=10), request_context=request_context)
    [got] = validator.searched
    assert (got.bank_id, got.query, got.result_count) == (bank, "rounding", len(found.hits)) and found.hits


# ------------------------------------------------------------------ per-bank retention


async def _age_session_rows(memory, bank: str, days: int) -> None:
    # Backdates the bank's rows directly: no API sets when a turn was stored, and the sweep keys on it.
    backend = await memory._get_backend()
    async with backend.acquire() as conn:
        await conn.execute(
            f"UPDATE session_turns SET created_at = now() - interval '{days} days' WHERE bank_id = $1", bank
        )
        await conn.execute(f"UPDATE session_moments SET at = now() - interval '{days} days' WHERE bank_id = $1", bank)


async def test_a_bank_keeps_its_sessions_for_its_own_retention(memory, request_context):
    """session_retention_days is per bank: a bank that keeps 60 days keeps 30-day-old turns the
    server's 7 days would remove; a bank set to 0 keeps them forever; one set to 2 loses 3-day-old
    turns the server would keep; a bank with no value of its own follows the server."""
    from hindsight_api.engine.maintenance import MaintenanceLoop

    s = memory.sessions
    banks = {"long": _bank(), "forever": _bank(), "short": _bank(), "server": _bank()}
    for name, bank in banks.items():
        await s.append(
            bank, "s1", _req({"id": "1", "role": "user", "text": "hi"}, document=False), request_context=request_context
        )
    await memory.update_bank_config(banks["long"], {"session_retention_days": 60}, request_context=request_context)
    await memory.update_bank_config(banks["forever"], {"session_retention_days": 0}, request_context=request_context)
    await memory.update_bank_config(banks["short"], {"session_retention_days": 2}, request_context=request_context)
    for name in ("long", "forever", "server"):
        await _age_session_rows(memory, banks[name], 30)
    await _age_session_rows(memory, banks["short"], 3)

    await MaintenanceLoop(memory)._purge_expired_sessions("session_turns", "created_at", 7)

    kept = {name: bool(await _turn_seqs(memory, bank, "s1")) for name, bank in banks.items()}
    assert kept == {"long": True, "forever": True, "short": False, "server": False}


async def test_bank_retention_applies_when_the_server_keeps_sessions_forever(memory, request_context):
    """With the server at 0 (forever) a bank's own value still expires its turns, and the rest stay."""
    from hindsight_api.engine.maintenance import MaintenanceLoop

    s = memory.sessions
    own, other = _bank(), _bank()
    for bank in (own, other):
        await s.append(
            bank, "s1", _req({"id": "1", "role": "user", "text": "hi"}, document=False), request_context=request_context
        )
        await _age_session_rows(memory, bank, 30)
    await memory.update_bank_config(own, {"session_retention_days": 10}, request_context=request_context)

    await MaintenanceLoop(memory)._purge_expired_sessions("session_turns", "created_at", 0)

    assert await _turn_seqs(memory, own, "s1") == [] and await _turn_seqs(memory, other, "s1")


async def test_a_negative_bank_retention_is_refused(memory, request_context):
    with pytest.raises(ValueError, match="session_retention_days"):
        await memory.update_bank_config(_bank(), {"session_retention_days": -1}, request_context=request_context)


async def test_a_store_that_keeps_turns_gets_each_banks_own_cutoff(memory, request_context, monkeypatch):
    """The memories store's turns follow the same per-bank windows: its own value, else the server's,
    and a bank kept forever is not asked at all."""
    from hindsight_api.engine import maintenance
    from hindsight_api.engine.memories import get_memories

    s = memory.sessions
    long, forever, server = _bank(), _bank(), _bank()
    for bank in (long, forever, server):
        await s.append(
            bank, "s1", _req({"id": "1", "role": "user", "text": "hi"}, document=False), request_context=request_context
        )
    await memory.update_bank_config(long, {"session_retention_days": 60}, request_context=request_context)
    await memory.update_bank_config(forever, {"session_retention_days": 0}, request_context=request_context)

    asked: dict[str, datetime] = {}

    class Store:
        async def expire(self, bank_id, before, sessions):
            asked[bank_id] = before

    ours = {long, forever, server}
    monkeypatch.setattr(
        type(get_memories()), "session_turn_store", lambda self, b: Store() if b in ours else None, raising=False
    )
    await maintenance.MaintenanceLoop(memory)._expire_store_turns(7)

    now = datetime.now(timezone.utc)
    assert set(asked) == {long, server}
    assert abs(asked[long] - (now - timedelta(days=60))) < timedelta(minutes=1)
    assert abs(asked[server] - (now - timedelta(days=7))) < timedelta(minutes=1)


async def test_activity_times_the_prompts_and_thoughts_of_the_bank_or_one_session(
    memory, request_context, monkeypatch, api_client
):
    """The days chart reads one call: when each prompt (or, for one session, every turn) was said, and
    each thought with the agent's verdict."""
    bank = _bank()
    s = memory.sessions
    answers = [
        ("Before you change units.py: K is 1024.", [str(uuid.uuid4())]),
        ("Email is never masked.", [str(uuid.uuid4())]),
    ]
    monkeypatch.setattr(memory, "reflect_async", _reflect_stub(answers, []))
    await s.append(
        bank,
        "s1",
        _req({"id": "u", "role": "user", "text": "Fix the unit sizes in units.py"}, thoughts=True, document=False),
        request_context=request_context,
    )
    await s.append(bank, "s1", _req(*_edit("1", "mask(email)")), request_context=request_context)
    used, unneeded = [n.number for n in (await s.get(bank, "s1", request_context=request_context)).thoughts]
    reply = (
        f"> 🧠 **Thanks to Hindsight thought #{used}**, I kept K at 1024.\n"
        f"> 🧠 Hindsight thought #{unneeded} — email masking; no change: no email here."
    )
    await s.append(bank, "s1", _req({"id": "a", "role": "assistant", "text": reply}), request_context=request_context)
    await s.append(
        bank,
        "s2",
        _req({"id": "u", "role": "user", "text": "Deploy it"}, document=False),
        request_context=request_context,
    )

    url = f"/v1/default/banks/{bank}/sessions/activity"

    def total(buckets: list[dict]) -> int:
        return sum(b["count"] for b in buckets)

    def verdicts(buckets: list[dict]) -> dict[str | None, int]:
        out: dict[str | None, int] = {}
        for b in buckets:
            out[b["verdict"]] = out.get(b["verdict"], 0) + b["count"]
        return out

    bank_wide = (await api_client.get(url)).json()
    assert bank_wide["bucket_minutes"] == 5
    assert total(bank_wide["turns"]) == 2  # one prompt in each session; the agent's turns are not prompts
    assert verdicts(bank_wide["thoughts"]) == {"used": 1, "all_clear": 1}
    assert [b["at"] for b in bank_wide["turns"]] == sorted(b["at"] for b in bank_wide["turns"])
    # A bucket starts on its length's boundary, so a client can bin it into its own local days.
    assert all(datetime.fromisoformat(b["at"]).minute % 5 == 0 for b in bank_wide["turns"])

    one = (await api_client.get(url, params={"session_id": "s1", "role": "any", "bucket_minutes": 1})).json()
    all_turns = (await s.read_turns(bank, "s1", request_context=request_context)).items
    assert one["bucket_minutes"] == 1
    assert total(one["turns"]) == len(all_turns) > 1 and total(one["thoughts"]) == 2
    two = (await api_client.get(url, params={"session_id": "s2"})).json()
    assert total(two["turns"]) == 1 and two["thoughts"] == []

    later = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
    empty = (await api_client.get(url, params={"start_date": later})).json()
    assert empty["turns"] == [] and empty["thoughts"] == []
    assert (await api_client.get(url, params={"session_id": "nope"})).status_code == 404
    assert (await api_client.get(url, params={"bucket_minutes": 0})).status_code == 422
