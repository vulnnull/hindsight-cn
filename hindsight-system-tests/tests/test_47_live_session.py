"""A live session: a client streams a conversation in, Hindsight speaks once, and the turn becomes memory.

Retain, reflect and the worker meet here for the first time as one conversation. The client only
appends what happens; the server decides what is worth a check, runs the check in the background,
keeps the note on the session, hands it back on a later append until the client acknowledges it,
records what the agent said it did with it, and at the end of the turn saves the conversation into
the session's document, where extraction finds it like any retained document. (The suite's server
saves every turn: ``HINDSIGHT_API_SESSION_SAVE_EVERY_TURNS=1``.) The session keeps its turns too:
they read back by ``seq``, typed by role, and a search of the bank's sessions finds them by their words.
Two flag stories follow: a session that drops its turns once saved, and one that has thoughts
but no document. Another replays an old conversation: its memories keep the conversation's date.
The last story runs one request as two sessions: nothing carries over, and each check links to its model calls.
The first story also reads the session back as the days chart does: prompts and thoughts per time bucket.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid

import pytest
from hindsight_client_api.api.llm_traces_api import LLMTracesApi
from hindsight_client_api.exceptions import NotFoundException
from hindsight_client_api.models import (
    FileChange,
    SessionAppendRequest,
    SessionDetail,
    SessionMessage,
    SessionOptions,
    SessionState,
    SessionUpdateRequest,
)

from hindsight_system_tests.payloads import consolidation, extracted, fact, observes
from hindsight_system_tests.reflect import reflect_loop

pytestmark = pytest.mark.asyncio

DECISION = "parse_quantity reads memory suffixes as binary: K is 1024, never 1000"
NOTE = "Memory suffixes are binary: K is 1024, not 1000."
REQUEST = "Fix parse_quantity so pods get the memory their config asks for."


@pytest.fixture
async def decided_bank(client, llm, bank_id, settled) -> str:
    llm.on_step("extract_facts").returns(
        extracted(fact("We decided parse_quantity memory suffixes are binary, K is 1024", entities=["parse_quantity"]))
    )
    llm.on_step("consolidate").answers_with(observes(DECISION))
    await client.aretain(bank_id=bank_id, content="We decided parse_quantity memory suffixes are binary: K is 1024.")
    await settled(bank_id)
    return bank_id


async def _session_once(client, bank: str, session: str, ready, what: str, timeout: float = 30.0) -> SessionDetail:
    """The session once ``ready(session)`` holds: checks and saves run in the background."""
    deadline = time.monotonic() + timeout
    while True:
        s = await client.sessions.get_session(bank, session)
        if ready(s):
            return s
        assert time.monotonic() < deadline, f"no {what} on the session: {s.to_dict()}"
        await asyncio.sleep(0.25)


async def test_a_watched_session_hears_the_decision_once_and_its_turn_is_saved(client, llm, decided_bank, settled):
    # This server has no decision model: the check is reflect's agent loop, which finds the decision,
    # and no gate holds the written note back.
    reflect_loop(llm, answer=NOTE, query="parse_quantity")
    session = f"live-{uuid.uuid4().hex[:8]}"

    r = await client.sessions.append_session(
        decided_bank,
        session,
        SessionAppendRequest(
            session=SessionOptions(thoughts=True, document=True),
            messages=[SessionMessage.from_dict({"id": "1", "role": "user", "content": REQUEST})],
        ),
    )
    assert r.thoughts == [], "the append never waits for the check"

    s = await _session_once(client, decided_bank, session, lambda s: s.thoughts, "note")
    assert [(n.seq, n.trigger, n.text, n.turn_seq) for n in s.thoughts] == [(1, "request", NOTE, 1)]
    assert s.request == REQUEST and s.outcomes.get("thought") == 1
    assert s.thoughts[0].delivered_at is None and s.thoughts[0].feedback is None

    # Handed back on the next append, until acknowledged.
    r = await client.sessions.append_session(decided_bank, session, SessionAppendRequest())
    assert [n.text for n in r.thoughts] == [NOTE]
    note = r.thoughts[0]
    r = await client.sessions.append_session(decided_bank, session, SessionAppendRequest(acked_thought=note.seq))
    assert r.thoughts == []

    # The agent tells the user it used the note, naming it by number.
    reply = (
        f"> 🧠 **Thanks to Hindsight thought #{note.number}**, I read K as binary.\nReading parse_quantity as binary."
    )

    # The same request again is not judged twice; the end of the turn saves the conversation.
    await client.sessions.append_session(
        decided_bank,
        session,
        SessionAppendRequest(
            messages=[
                SessionMessage.from_dict({"id": "1", "role": "user", "content": REQUEST}),  # a retry: stored once
                SessionMessage.from_dict({"id": "2", "role": "assistant", "content": reply}),
            ],
            state=SessionState(files=[FileChange(path="pkg/quantity.py", added=3, removed=1)]),
            turn_end=True,
            acked_thought=note.seq,
        ),
    )
    s = await _session_once(
        client, decided_bank, session, lambda s: s.saved_turn_count and not s.unsaved_turn_count, "save"
    )
    await settled(decided_bank)
    assert s.message_count == 2, "the retried message is stored once"

    doc = await client.documents.get_document(decided_bank, f"session:{session}")
    lines = [json.loads(line) for line in doc.original_text.splitlines()]
    assert [(t["role"], t["content"]) for t in lines] == [
        ("system", f"REF-ID: session:{session}"),
        ("user", REQUEST),
        # The agent's line about the note is left out of the saved turn: saved, it came back from
        # memory as a "past decision" of its own.
        ("assistant", "Reading parse_quantity as binary."),
    ]
    s = await client.sessions.get_session(decided_bank, session)
    assert s.thought_count == 1 and s.acked_thought == note.seq
    # The agent told the user it used the note: counted once, though the turn was sent again, and
    # its own words are kept as the note's verdict.
    assert s.verdicts == {"used": 1}
    [logged] = s.thoughts
    assert logged.delivered_at is not None
    assert logged.feedback.verdict == "used" and logged.feedback.reason == "I read K as binary."
    # The files the work changed, by name and size only.
    assert [(f.path, f.added, f.removed) for f in s.files] == [("pkg/quantity.py", 3, 1)]

    # The days chart reads the same story back in one call, counted per time bucket: the one prompt
    # (its retry stored once), and the thought by what the agent said of it.
    activity = await client.sessions.get_session_activity(decided_bank)
    assert activity.bucket_minutes == 5
    assert sum(b.count for b in activity.turns) == 1
    assert [(b.verdict, b.count) for b in activity.thoughts] == [("used", 1)]
    # One session by the minute, every turn: the prompt and the agent's reply.
    one = await client.sessions.get_session_activity(decided_bank, session_id=session, role="any", bucket_minutes=1)
    assert one.bucket_minutes == 1 and sum(b.count for b in one.turns) == 2
    with pytest.raises(NotFoundException):
        await client.sessions.get_session_activity(decided_bank, session_id="no-such-session")

    # The turns read back in order, typed by who said them, the agent's reply as it was sent.
    turns = await client.sessions.list_session_turns(decided_bank, session)
    assert [(t.actual_instance.seq, t.actual_instance.role, t.actual_instance.content) for t in turns.items] == [
        (1, "user", REQUEST),
        (2, "assistant", reply),
    ]
    assert not turns.more
    later = await client.sessions.list_session_turns(decided_bank, session, from_seq=2)
    assert [t.actual_instance.seq for t in later.items] == [2]

    # A search of the bank's sessions finds the turn that says it, with the words around the match.
    found = await client.sessions.search_sessions(decided_bank, q="binary", role="assistant")
    assert [(h.session_id, h.seq, h.role) for h in found.hits] == [(session, 2, "assistant")]
    assert "binary" in found.hits[0].snippet and not found.more
    assert (await client.sessions.search_sessions(decided_bank, q="binary", role="user")).hits == []

    # The watcher can be turned off later; the session goes on being saved.
    summary = await client.sessions.update_session(decided_bank, session, SessionUpdateRequest(thoughts=False))
    assert (summary.settings.thoughts, summary.settings.document, summary.turn_count) == (False, True, 2)


async def test_saved_turns_are_dropped_from_the_log_and_kept_in_the_document(client, decided_bank, settled):
    """drop_saved_turns: once the turn is saved into the session's document, its turns leave the log.
    Reading them gives nothing and search no longer finds them; the document still holds the words."""
    session = f"drop-{uuid.uuid4().hex[:8]}"
    await client.sessions.append_session(
        decided_bank,
        session,
        SessionAppendRequest(
            session=SessionOptions(document=True, drop_saved_turns=True),
            messages=[
                SessionMessage.from_dict({"id": "1", "role": "user", "content": "Rename the zanzibar flag."}),
                SessionMessage.from_dict({"id": "2", "role": "assistant", "content": "Renamed the zanzibar flag."}),
            ],
            turn_end=True,
        ),
    )
    s = await _session_once(client, decided_bank, session, lambda s: s.saved_turn_count == 2, "save")
    await settled(decided_bank)
    assert (s.turn_count, s.saved_turn_count, s.unsaved_turn_count, s.settings.drop_saved_turns) == (2, 2, 0, True)

    turns = await client.sessions.list_session_turns(decided_bank, session)
    assert turns.items == [] and not turns.more
    assert (await client.sessions.search_sessions(decided_bank, q="zanzibar")).hits == []
    doc = await client.documents.get_document(decided_bank, f"session:{session}")
    assert [(t["role"], t["content"]) for t in map(json.loads, doc.original_text.splitlines())] == [
        ("system", f"REF-ID: session:{session}"),
        ("user", "Rename the zanzibar flag."),
        ("assistant", "Renamed the zanzibar flag."),
    ]

    # The numbering goes on after the dropped turns.
    await client.sessions.append_session(
        decided_bank,
        session,
        SessionAppendRequest(messages=[SessionMessage.from_dict({"id": "3", "role": "user", "content": "Thanks."})]),
    )
    turns = await client.sessions.list_session_turns(decided_bank, session)
    assert [(t.actual_instance.seq, t.actual_instance.content) for t in turns.items] == [(3, "Thanks.")]


async def test_thoughts_without_a_document_check_the_bank_and_save_nothing(client, llm, decided_bank, settled):
    """thoughts on, document off: the watcher still checks the work against the memories the bank
    already has and sends its thought, and the conversation is never saved as a document."""
    reflect_loop(llm, answer=NOTE, query="parse_quantity")
    session = f"nodoc-{uuid.uuid4().hex[:8]}"
    r = await client.sessions.append_session(
        decided_bank,
        session,
        SessionAppendRequest(
            session=SessionOptions(thoughts=True, document=False),
            messages=[SessionMessage.from_dict({"id": "1", "role": "user", "content": REQUEST})],
            turn_end=True,
        ),
    )
    assert r.thoughts == []
    s = await _session_once(client, decided_bank, session, lambda s: s.thoughts, "note")
    assert [(n.trigger, n.text, n.turn_seq) for n in s.thoughts] == [("request", NOTE, 1)]
    r = await client.sessions.append_session(decided_bank, session, SessionAppendRequest())
    assert [n.text for n in r.thoughts] == [NOTE]

    await settled(decided_bank)
    s = await client.sessions.get_session(decided_bank, session)
    assert (s.settings.document, s.settings.thoughts, s.turn_count, s.saved_turn_count, s.unsaved_turn_count) == (
        False,
        True,
        1,
        0,
        1,
    )
    with pytest.raises(NotFoundException):
        await client.documents.get_document(decided_bank, f"session:{session}")
    turns = await client.sessions.list_session_turns(decided_bank, session)
    assert [(t.actual_instance.seq, t.actual_instance.content) for t in turns.items] == [(1, REQUEST)]


async def test_a_replayed_conversation_is_remembered_at_its_own_date(client, llm, bank_id, settled):
    """A conversation sent after the fact (an import, a replay) keeps its own time: the save hands
    retain its first turn's date, so extraction reads "last year" against May 2023, and the memory
    says it was mentioned then, not on the day the session was saved."""
    llm.on_step("extract_facts").returns(
        extracted(fact("Caroline painted a lake sunrise", who="Caroline", entities=["Caroline"]))
    )
    llm.on_step("consolidate").returns(consolidation())
    session = f"replay-{uuid.uuid4().hex[:8]}"
    await client.sessions.append_session(
        bank_id,
        session,
        SessionAppendRequest(
            session=SessionOptions(document=True),
            messages=[
                SessionMessage.from_dict(
                    {
                        "id": "1",
                        "role": "user",
                        "content": "I painted that lake sunrise last year.",
                        "timestamp": "2023-05-08T13:56:00Z",
                    }
                ),
                SessionMessage.from_dict(
                    {"id": "2", "role": "assistant", "content": "It's lovely.", "timestamp": "2023-05-08T13:57:00Z"}
                ),
            ],
            turn_end=True,
        ),
    )
    await _session_once(client, bank_id, session, lambda s: s.saved_turn_count == 2, "save")
    await settled(bank_id)

    [prompt] = llm.prompts_for("extract_facts")
    assert "Event Date: Monday, May 08, 2023 (2023-05-08T13:56:00+00:00)" in prompt
    recalled = await client.arecall(bank_id=bank_id, query="What did Caroline paint?")
    assert [(r.text, r.mentioned_at) for r in recalled.results] == [
        ("Caroline painted a lake sunrise | Involving: Caroline", "2023-05-08T13:56:00+00:00")
    ]


async def test_a_clients_thought_query_is_asked_at_every_check(client, llm, decided_bank, settled):
    """A client adds to the watcher's question through the append's ``state.thought_query``: the check
    asks it (the thought's trace shows the question), and reflect reads it."""
    reflect_loop(llm, answer=NOTE, query="parse_quantity")
    extra = "Report recorded decisions verbatim; what the code does now is never a decision."
    session = f"tq-{uuid.uuid4().hex[:8]}"
    await client.sessions.append_session(
        decided_bank,
        session,
        SessionAppendRequest(
            session=SessionOptions(thoughts=True, document=False),
            messages=[SessionMessage.from_dict({"id": "1", "role": "user", "content": REQUEST})],
            state=SessionState(thought_query=extra),
            turn_end=True,
        ),
    )
    s = await _session_once(client, decided_bank, session, lambda s: s.thoughts, "note")
    (note,) = s.thoughts
    assert note.text == NOTE
    assert note.trace is not None and note.trace.question.endswith(f"\n\nAlso: {extra}")
    assert any(extra in call.all_text for call in llm.calls), "reflect was asked the client's addition"


async def test_sessions_are_independent_and_each_check_links_to_its_model_calls(client, llm, decided_bank, settled):
    """A scheduled job runs as a new session each time, with the same request. What one run set aside
    never mutes the next: nothing carries over between sessions. And a thought's trace names the
    check's run, so the model calls that wrote it read back from the bank's LLM request log."""
    reflect_loop(llm, answer=NOTE, query="parse_quantity")

    async def run(session: str) -> SessionDetail:
        await client.sessions.append_session(
            decided_bank,
            session,
            SessionAppendRequest(
                session=SessionOptions(thoughts=True, document=False),
                messages=[SessionMessage.from_dict({"id": "1", "role": "user", "content": REQUEST})],
            ),
        )
        return await _session_once(client, decided_bank, session, lambda s: s.thoughts, "note")

    first = f"run1-{uuid.uuid4().hex[:8]}"
    (aside,) = (await run(first)).thoughts
    await client.sessions.append_session(
        decided_bank,
        first,
        SessionAppendRequest(
            messages=[
                SessionMessage.from_dict(
                    {
                        "id": "2",
                        "role": "assistant",
                        "content": f"> 🧠 Hindsight thought #{aside.number} — K is binary; no change: other task.",
                    }
                )
            ],
            turn_end=True,
        ),
    )
    s = await client.sessions.get_session(decided_bank, first)
    assert s.verdicts == {"all_clear": 1}

    (again,) = (await run(f"run2-{uuid.uuid4().hex[:8]}")).thoughts
    assert again.text == NOTE and again.number != aside.number
    assert NOTE not in again.trace.context, "the check is not told another session's set-aside thoughts"

    # The check's model calls, all under its trace id: with no decision model, a turn names each
    # search (observations, then the raw facts) and the closing call answers. Three LLM calls, never
    # more; each search's embedding and rerank join the same run.
    traces = LLMTracesApi(client._api_client)
    trace_id = again.trace.trace_id
    assert trace_id and trace_id != aside.trace.trace_id
    for _ in range(50):
        rows = (await traces.list_llm_requests(decided_bank, trace_id=trace_id, limit=500)).items
        if len(rows) >= 7:
            break
        await asyncio.sleep(0.1)
    assert sorted((r.scope, r.operation) for r in rows) == [
        ("embedding_query", "reflect"),
        ("embedding_query", "reflect"),
        ("reflect", "reflect"),
        ("reflect_tool_call", "reflect"),
        ("reflect_tool_call", "reflect"),
        ("rerank", "reflect"),
        ("rerank", "reflect"),
    ]
    # Each model step of the trace carries the tokens its row billed, in the order the calls ran.
    billed = [
        (r.input_tokens, r.output_tokens)
        for r in sorted(rows, key=lambda r: r.started_at)
        if r.scope in ("reflect_tool_call", "reflect")
    ]
    assert [st.kind for st in again.trace.steps] == [
        "agent_1",
        "search_observations",
        "agent_2",
        "recall",
        "closing_done",
    ]
    assert [(st.input_tokens, st.output_tokens) for st in again.trace.steps if st.input_tokens is not None] == billed
