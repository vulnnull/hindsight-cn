"""Sessions: a live conversation a client streams in, and the memory watcher's side of it.

The protocol is plain request/response, so any server instance can take any request:

- **append** (``POST .../sessions/{id}``): the client sends what happened since its last
  append, each message with its own id. One transaction updates the session's row and stores the new
  messages (a retried one is found by its id and skipped) as turns, numbered by ``seq``, in the turn
  store (``turns.py``); with ``thoughts`` on they also go into the watcher's state. The response
  carries the notes the client has not acknowledged. When the messages make a moment worth checking,
  or leave turns to save, the session's ``session_sync`` operation is queued (one waits per session,
  one runs at a time); the append never waits for it. The sync checks first, then saves.
- **check** (the sync's first step): once the session has settled, takes its pending moment and asks
  reflect with ``abstain``, observations only; what reflect writes is filtered (no recap, no repeat,
  nothing built from this session's own turns) and goes out as a note. New moments that came during
  the check are taken too.
- **save** (the sync's second step): with ``document`` on, appends the turns after ``saved_seq`` to the session's
  document every ``session_save_every_turns`` turns and when the session goes idle, as lines of what
  was said and one line per tool call (tool output is left out). Memories are extracted from the
  document as from any retained one. With ``drop_saved_turns`` the saved turns are then deleted.
  A save that is not due yet parks the sync until the session has been quiet for ``session_idle_ms``,
  and an append that makes it due (or brings a moment) moves it to now. There is no "close": a client
  that stops sending (finished, or crashed mid-turn) is the same thing, and its last turns are saved
  either way. The idle wait used to be its own operation (``session_idle``) that queued a save: two
  operations per save, and a bank's queue showed a timer next to every session.

The session row keeps no log: the turns are in their own table, and a check only counts its outcome.
A per-event log in the row came first; in beta it grew to 1.4 GB in six weeks, two thirds of it diff
snapshots nothing but the UI read, and the UI could no longer load a long session. Then the row
buffered only the lines its next save would write, and the conversation could be read back only from
the document; the turn table replaced that buffer, so a session can be read and searched by turn.
Everything a request needs is still in the database: no server remembers a session between
requests, and a check that dies mid-way is retried by the next worker that claims its operation.

Check, save and idle are async operations run by the worker (``_submit_async_operation``), never
threads inside the API process.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, get_args

from pydantic import BaseModel, TypeAdapter

from ...config import get_config
from ...extensions import (
    BankReadOperation,
    BankWriteOperation,
    OperationValidationError,
    SessionSearchResult,
    SessionTurnsAppended,
)
from ...worker.exceptions import DeferOperation
from ..db_utils import acquire_with_retry, escape_like
from ..llm_trace import new_trace_context, reset_trace_context, set_trace_context
from ..llm_wrapper import sanitize_value
from ..schema import fq_table
from ..token_encoding import count_tokens
from . import watch as W
from .models import (
    MAX_EVENT_TEXT,
    AssistantTurn,
    ContentPart,
    FileChange,
    MomentRecord,
    SavedTurn,
    SessionActivity,
    SessionAppendRequest,
    SessionAppendResponse,
    SessionDetail,
    SessionListResponse,
    SessionMessage,
    SessionOptions,
    SessionSearchResponse,
    SessionSettings,
    SessionSummary,
    SessionThought,
    SessionThoughtSource,
    SessionTotals,
    SessionTurn,
    SessionTurnsResponse,
    SessionUpdateRequest,
    ThoughtCount,
    ThoughtFeedback,
    ThoughtLog,
    ThoughtTrace,
    TraceMemory,
    TraceStep,
    Verdict,
)
from .turns import PostgresTurnStore, RoutedTurnStore, TurnSearch, TurnStore, epoch_bucket_sql
from .watch import RepeatReason

if TYPE_CHECKING:
    from ...models import RequestContext
    from ..memory_engine import MemoryEngine

logger = logging.getLogger(__name__)
_TURN: TypeAdapter[SessionTurn] = TypeAdapter(SessionTurn)

# One operation keeps a session in step with memory: its checks, then its save. There were two
# (session_check and session_save), each with its own dedupe and serialization key, so a check and a
# save of one session ran side by side and contended for its row (2026-12-09).
SYNC_TASK = "session_sync"
# Moments one check takes before it hands over: a session that keeps producing moments still gets
# its notes written, and the next queued check carries on.
MAX_ROUNDS = 4
# A check that started longer ago than this is taken for dead (its worker crashed): the session no
# longer reports itself as checking. The operation itself is retried by the worker poller.
CHECKING_STALE_S = 300
REFLECT_MAX_TOKENS = 600
# A check's whole LLM spend: one call writes the search query, at most one writes a follow-up search
# when the decision model judges the first round not enough, and one writes the answer. Budget.LOW
# alone allowed 5 iterations. Two calls (no follow-up) were tried first: replayed on the first checks
# of 182 sde-bench sessions, 128 stated the task's rule in full against 143 with the follow-up allowed,
# which a quarter of checks used (2.25 calls on average). Without a decision model the first call
# names one search (observations, the first forced layer) and the second may reach the raw facts.
CHECK_MAX_LLM_CALLS = 3
# A check that has not answered by then gives up: its note would reach an agent that has long moved
# on. Reflect's own limit is 300 s; in beta checks on a loaded machine took p90 97 s, p99 209 s, and
# four ran the full 300 s. 60 s until 2026-12-17: once a check ran the full reflect loop, 4 of 50
# checks of a seven-task sde-bench round hit it, each a thought lost.
CHECK_TIMEOUT_S = 120
# The operation a check is to the validator hooks (ReflectContext.operation): its own, not "reflect".
SESSION_CHECK_OPERATION = "session_check"
# A source sentence backing a note this weakly (W.quote_score) is not quoted: see _source_of.
MIN_QUOTE_SCORE = 3
# A turn that leaves this many turns unsaved without ending is saved anyway: in beta an agent working
# for hours in one turn saved nothing until it ended (and the idle timer never fires while messages
# keep coming), so a crash lost it all and the eventual save was one huge retain. Counted in stored
# turns since the turn table: about two per tool call (the call and its output); it was 300 saved
# lines, one per tool call.
SAVE_AT_TURNS = 600
# Saved turns whose ids drop_saved_turns keeps (content dropped), so a resent batch is still found by its ids.
RESEND_TURNS_KEPT = 200
# The most turns one save writes; a save that leaves more queues the next one.
SAVE_MAX_TURNS = 2000
# The moments a session keeps a short record of (checked or set aside, how each ended), newest last.
RECENT_CHECKS = 200
# How the agent tells the user about a note (the clients ask for these exact lines, naming the note
# by its number): one it used, and one it did not need. Read from the assistant messages the client
# streams in, so every client that asks for the same lines is counted the same way.
# One line can name several notes ("live session #10 / #21"): in beta reading only the first left
# the other counted as not needed.
# The coding-agents plugin has the agent name notes as thoughts: "**Thanks to Hindsight thought #12**"
# only when it changed the work, else one plain "Hindsight thought #12 — ..." with its verdict.
CREDIT_RE = re.compile(
    r"From Hindsight memory \(live session (#\d+[^)]*)\)|Hindsight thought (#\d+(?:\s*(?:/|,|and)\s*#\d+)*)\*\*"
)
DISMISS_RE = re.compile(
    # "Hindsight note (live session #N)" is older Hermes plugins' line (it now asks for the thought
    # lines below), still read for sessions they run; the older ", set aside" and
    # ", already done" endings are no client's any more (dropped 2026-12-09).
    r"Hindsight note \(live session (#\d+[^)]*)\)"
    # Agents drift from the asked "#N — ...; no change:": beta also had "#N: ... . No change:", and
    # live "#N said <it>. Wrong: <why>" with nothing after the number, which matched nothing: 26 lines
    # over two weeks lost their verdict, wrong ones among them (2026-11-13). Any 🧠 line naming a
    # thought counts; a credit line is read above and wins.
    # "thoughts #12, #14 — ...": the thoughts that changed nothing share one line (2026-12-09: a turn
    # that got nine thoughts ended in nine lines about them).
    r"|🧠 Hindsight thoughts? (#\d+(?:\s*(?:/|,|and)\s*#\d+)*)(?!\d)\s*[—–:-]?"
    # Without the 🧠 (dropped 2026-12-14) the line must start with the thought (after a quote mark or
    # a list bullet) and go on with a dash or colon, so a sentence that mentions a thought ("Hindsight
    # thought #7 flagged K; I changed it") is not read as a verdict.
    r"|^\s*>?\s*(?:[-*]\s+|\d+\.\s+)?Hindsight thoughts? (#\d+(?:\s*(?:/|,|and)\s*#\d+)*)(?!\d)\s*[—–:-]"
)
NOTE_NUMBER_RE = re.compile(r"#(\d+)")
NOTE_SEARCH_RE = re.compile(r"#?(\d+)")
# The verdict after a not-needed line's "<what it said>;": "outdated:" when the agent found the note
# false or outdated, else not needed ("all clear:"). The user reads these lines, so they say what the
# check gave them (2026-12-14): "all clear" is memory confirming nothing needs changing, where "no
# change" read as Hindsight having failed; "wrong" became "outdated". The old words are still read:
# agents keep them from sessions started before the change.
_WRONG_RE = re.compile(r"[;.]\s*(?:outdated|wrong):\s*", re.I)
_NO_CHANGE_RE = re.compile(r"[;.]\s*(?:all clear|no change):\s*", re.I)
# "already had it:": right and on the work, but the agent had it already. Split from "no change"
# (2026-12-09): that one answer held confirmations, off-topic notes and recaps alike, so a reading of
# 139 thoughts found 37 useful or better where the agent's verdicts showed 10 used.
_KNOWN_RE = re.compile(r"[;.]\s*already had it:\s*", re.I)
MAX_FEEDBACK_REASON = 500


def thought_feedback(text: str) -> dict[int, ThoughtFeedback]:
    """The verdict and reason an agent's message gives each note it names, by note number.

    Bound to the lines the agent is asked to write (coding-agents ``live.ts``): "**Thanks to
    Hindsight thought #N**, <what changed>" is used; "Hindsight thought #N — <what it said>; all
    clear: <why>" is all clear, "...; already had it: <how>" is known, and "...; outdated: <why>" is
    outdated (the older "no change:" and "wrong:" are read the same). Used wins within one message.
    """
    out: dict[int, ThoughtFeedback] = {}
    for line in text.splitlines():
        for m in CREDIT_RE.finditer(line):
            reason = line[m.end() :].strip(" ,—:*-")
            for n in NOTE_NUMBER_RE.findall(next(g for g in m.groups() if g)):
                out[int(n)] = ThoughtFeedback(verdict="used", reason=reason[:MAX_FEEDBACK_REASON])
        for m in DISMISS_RE.finditer(line):
            rest = line[m.end() :]
            wrong = _WRONG_RE.search(rest)
            no_change = _NO_CHANGE_RE.search(rest)
            known = _KNOWN_RE.search(rest)
            if wrong:
                fb = ThoughtFeedback(verdict="outdated", reason=rest[wrong.end() :].strip()[:MAX_FEEDBACK_REASON])
            elif known:
                fb = ThoughtFeedback(verdict="known", reason=rest[known.end() :].strip()[:MAX_FEEDBACK_REASON])
            else:
                why = rest[no_change.end() :] if no_change else rest
                fb = ThoughtFeedback(verdict="all_clear", reason=why.strip(" ,—:*-")[:MAX_FEEDBACK_REASON])
            for n in NOTE_NUMBER_RE.findall(next(g for g in m.groups() if g)):
                if int(n) not in out:
                    out[int(n)] = fb
    return out


# How the saved conversation reads to extraction when the client does not say: who is speaking.
DEFAULT_SAVE_CONTEXT = (
    "conversation between a user and an assistant: user turns are the user's words and decisions, "
    "assistant turns are the assistant's. When an assistant turn says something is done or works, "
    "record it as the assistant's claim, not as an established fact."
)
# A tool call saved as one compact line (the tool and its main target), as the coding-agents plugin
# has always saved its transcripts: tool output is mechanical noise for extraction.
_ACTION_TARGET_KEYS = ("file_path", "path", "notebook_path", "command", "cmd", "pattern", "query", "url", "name", "id")
_ACTION_TARGET_CAP = 100


def _text_of(content: str | list[ContentPart] | None) -> str:
    if isinstance(content, list):
        content = "\n".join(p.text for p in content if p.type == "text" and p.text)
    return (content or "")[:MAX_EVENT_TEXT]


def _arguments(raw: str | dict[str, Any]) -> dict[str, Any]:
    """OpenAI sends a tool's arguments as a JSON string; anything that is not an object is kept whole."""
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = None
    return parsed if isinstance(parsed, dict) else {"arguments": raw[:MAX_EVENT_TEXT]}


def _events_of(m: SessionMessage) -> list[W.Event]:
    """A message as the watcher reads it: what was said, each tool call, each tool result."""
    text = _text_of(m.content)
    if m.role == "tool":
        return [
            W.Event(kind="tool_result", role="tool", call_id=m.tool_call_id or "", text=text, is_error=bool(m.is_error))
        ]
    out: list[W.Event] = []
    if text.strip():
        out.append(W.Event(kind="message", role=m.role, text=text))
    for c in m.tool_calls or []:
        out.append(
            W.Event(
                kind="tool_call",
                role="assistant",
                tool=c.function.name,
                call_id=c.id,
                input=_arguments(c.function.arguments),
            )
        )
    return out


def default_document_id(session_id: str) -> str:
    return f"session:{session_id}"


_SETTING_FIELDS = (
    "document",
    "thoughts",
    "drop_saved_turns",
    "index_tool_output",
    "tags",
    "context",
    "strategy",
    "observation_scopes",
)


def _settings_of(
    opts: SessionOptions | SessionUpdateRequest | None, stored: Any = None, defaults: SessionSettings | None = None
) -> SessionSettings:
    """The session's settings: what is stored (the `settings` column, parsed; the bank's defaults for a
    new session), with the options an append or a PATCH carries merged over it."""
    current = SessionSettings.model_validate(stored) if stored else (defaults or SessionSettings())
    if opts is None:
        return current
    update = {k: v for k in _SETTING_FIELDS if (v := getattr(opts, k, None)) is not None}
    return current.model_copy(update=update)


def _oracle(conn: Any) -> bool:
    return getattr(conn, "backend_type", "postgresql") == "oracle"


VERDICTS: tuple[str, ...] = get_args(Verdict)


def _json_part(conn: Any, column: str, key: str) -> str:
    """SQL for one key of a JSON column, as JSON (PG ``col->'key'``). The sessions SQL runs on
    Postgres and Oracle 23ai alike; the Oracle rewriter knows ``->>`` but not ``->``."""
    if _oracle(conn):
        return f"JSON_QUERY({column}, '$.{key}' RETURNING CLOB)"
    return f"{column}->'{key}'"


def _json_text(conn: Any, column: str, key: str) -> str:
    """SQL for one key of a JSON column, as text (PG ``col->>'key'``). On Oracle a CLOB: the
    rewriter's JSON_VALUE returns at most 4000 bytes, and a request can be longer."""
    if _oracle(conn):
        return f"JSON_VALUE({column}, '$.{key}' RETURNING CLOB)"
    return f"{column}->>'{key}'"


def _save_due(turns_since_save: int, unsaved: int) -> bool:
    """Saved now rather than at idle: enough turns ended since the last save, or many turns wait."""
    return turns_since_save >= get_config().session_save_every_turns or unsaved >= SAVE_AT_TURNS


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _checking(pending: bool, checking_since: datetime | None) -> bool:
    if pending:
        return True
    if checking_since is None:
        return False
    # Oracle returns its TIMESTAMP WITH TIME ZONE columns naive, in UTC.
    if checking_since.tzinfo is None:
        checking_since = checking_since.replace(tzinfo=timezone.utc)
    return (_now() - checking_since).total_seconds() < CHECKING_STALE_S


def _action_line(tool: str, data: dict[str, Any]) -> str:
    target = ""
    for key in _ACTION_TARGET_KEYS:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            target = value.strip().split("\n")[0]
            break
    if len(target) > _ACTION_TARGET_CAP:
        target = f"{target[:_ACTION_TARGET_CAP]}…"
    return f"{tool} {target}".strip()


def _without_note_lines(text: str) -> str:
    """The agent's reply without the lines where it tells the user about a note. Saved, they came back
    as rules: "cleanup must leave ~/.cache/huggingface untouched, as required by Hindsight note #129" was
    an observation built from the agent repeating a note, and it then wrote the next note (beta)."""
    if "Hindsight" not in text:
        return text
    return "\n".join(line for line in text.split("\n") if not (CREDIT_RE.search(line) or DISMISS_RE.search(line)))


def _turn_of(m: SessionMessage, seq: int, at: datetime) -> SessionTurn | None:
    """A message as the turn store keeps it, or None for a system message (not part of the
    conversation). Tool output can carry a NUL (or a lone surrogate), which jsonb rejects: one such
    message failed the whole append, and the client resent it on every append after."""
    if m.role == "system":
        return None
    # The client's time when it sent one (the transcript's), never later than the server's.
    when = min(m.timestamp, at) if m.timestamp else at
    raw: dict[str, Any] = {"role": m.role, "seq": seq, "id": m.id, "at": when, "content": _text_of(m.content)}
    if m.role == "assistant" and m.tool_calls:
        raw["tool_calls"] = [c.model_dump() for c in m.tool_calls]
    if m.role == "assistant" and m.model_call:
        raw["model_call"] = m.model_call.model_dump()
    if m.role == "tool":
        raw["tool_call_id"] = m.tool_call_id or ""
        raw["is_error"] = m.is_error
    return _TURN.validate_python(sanitize_value(raw))


def _stored_tokens(t: SessionTurn) -> int:
    """What a turn keeps, in tokens: its text, and each tool call's name and arguments (the
    ``on_session_turns_appended`` figure)."""
    n = count_tokens(t.content) if t.content else 0
    for c in t.tool_calls if isinstance(t, AssistantTurn) else []:
        args = c.function.arguments
        n += count_tokens(c.function.name + (args if isinstance(args, str) else json.dumps(args)))
    return n


def _saved_lines(t: SessionTurn) -> list[SavedTurn]:
    """A turn as the lines a save writes into the document: what was said, and one compact line per
    tool call. Tool output is left out: mechanical noise for extraction."""
    at = t.at.isoformat()
    if t.role == "tool":
        return []
    text = _without_note_lines(t.content) if t.role == "assistant" else t.content
    out = [SavedTurn(role=t.role, content=text, timestamp=at)] if text.strip() else []
    if t.role == "assistant":
        for c in t.tool_calls:
            out.append(
                SavedTurn(
                    role="action", content=_action_line(c.function.name, _arguments(c.function.arguments)), timestamp=at
                )
            )
    return out


def _seen_at(m: W.Moment) -> datetime | None:
    return datetime.fromisoformat(m.seen_at) if m.seen_at else None


def _thoughts_after(notes: list[ThoughtLog], after: int) -> list[SessionThought]:
    return [SessionThought(seq=n.seq, number=n.number, text=n.text, source=n.source) for n in notes if n.seq > after]


def _json_of(item: BaseModel) -> str:
    return item.model_dump_json(exclude_none=True)


# The session's moments and thoughts are rows of session_moments: one row per moment (checked or set
# aside), the thought on the rows that wrote one. They were two arrays in the session row (notes,
# recent_moments) that every check and every verdict rewrote whole: up to 151 KB per write on a long
# session (2026-12-09). The rows are kept HINDSIGHT_API_SESSION_RETENTION_DAYS (the maintenance sweep).


async def _add_moments(
    conn: Any, bank_id: str, session_id: str, records: list[MomentRecord], note: ThoughtLog | None = None
) -> None:
    """Moments as rows, numbered on from the session's last one; ``note`` goes on the last of them.
    Needs the session row locked (it serializes the numbering)."""
    if not records:
        return
    last = await conn.fetchval(
        f"SELECT MAX(seq) FROM {fq_table('session_moments')} WHERE bank_id = $1 AND session_id = $2",
        bank_id,
        session_id,
    )
    for i, record in enumerate(records):
        n = note if i == len(records) - 1 else None
        await conn.execute(
            f"""
            INSERT INTO {fq_table("session_moments")}
                (bank_id, session_id, seq, at, thought_seq, thought_number, record, thought)
            VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb, $8::jsonb)
            """,
            bank_id,
            session_id,
            int(last or 0) + i + 1,
            record.at,
            n.seq if n else None,
            n.number if n else None,
            _json_of(record),
            _json_of(n) if n else None,
        )


async def _thoughts(
    conn: Any, bank_id: str, session_id: str, *, after: int = 0, lock: bool = False
) -> list[ThoughtLog]:
    """The session's thoughts after note ``after`` (by their seq in the session), oldest first."""
    rows = await conn.fetch(
        f"""
        SELECT thought FROM {fq_table("session_moments")}
        WHERE bank_id = $1 AND session_id = $2 AND thought_seq > $3 ORDER BY thought_seq{" FOR UPDATE" if lock else ""}
        """,
        bank_id,
        session_id,
        after,
    )
    return [ThoughtLog.model_validate(conn.parse_json(r["thought"])) for r in rows]


async def _recent_thoughts(conn: Any, bank_id: str, session_id: str, since: datetime) -> list[ThoughtLog]:
    """The session's thoughts sent since ``since``: the agent answers at its turn's end, so a thought
    written minutes ago may not have its verdict yet."""
    rows = await conn.fetch(
        f"""
        SELECT thought FROM {fq_table("session_moments")}
        WHERE bank_id = $1 AND session_id = $2 AND thought_seq IS NOT NULL AND at >= $3 ORDER BY thought_seq
        """,
        bank_id,
        session_id,
        since,
    )
    return [ThoughtLog.model_validate(conn.parse_json(r["thought"])) for r in rows]


async def _thoughts_numbered(conn: Any, bank_id: str, numbers: list[int], session_id: str) -> list[ThoughtLog]:
    """The session's thoughts by their bank-wide number. Never another session's: sessions are independent."""
    if not numbers:
        return []
    marks = ", ".join(f"${i + 3}" for i in range(len(numbers)))
    rows = await conn.fetch(
        f"SELECT thought FROM {fq_table('session_moments')}"
        f" WHERE bank_id = $1 AND session_id = $2 AND thought_number IN ({marks})",
        bank_id,
        session_id,
        *numbers,
    )
    return [ThoughtLog.model_validate(conn.parse_json(r["thought"])) for r in rows]


async def _save_thoughts(conn: Any, bank_id: str, session_id: str, notes: list[ThoughtLog]) -> None:
    for n in notes:
        await conn.execute(
            f"""
            UPDATE {fq_table("session_moments")} SET thought = $4::jsonb
            WHERE bank_id = $1 AND session_id = $2 AND thought_seq = $3
            """,
            bank_id,
            session_id,
            n.seq,
            _json_of(n),
        )


async def _recent_moments(conn: Any, bank_id: str, session_id: str) -> list[MomentRecord]:
    """The session's latest RECENT_CHECKS moments, oldest first."""
    rows = await conn.fetch(
        f"""
        SELECT record FROM {fq_table("session_moments")}
        WHERE bank_id = $1 AND session_id = $2 ORDER BY seq DESC LIMIT {RECENT_CHECKS}
        """,
        bank_id,
        session_id,
    )
    return [MomentRecord.model_validate(conn.parse_json(r["record"])) for r in reversed(rows)]


def _checked(outcomes: dict[str, int]) -> int:
    """How many moments were checked (the rest were skipped or set aside before a check)."""
    return sum(v for k, v in outcomes.items() if not k.startswith(("skipped", "not checked")))


class SourcePick(BaseModel):
    """A note's source and how well its quote matches the note (None: no sentence matched)."""

    source: SessionThoughtSource
    score: float | None = None


def _trace_steps(result: Any) -> list[TraceStep]:
    """Reflect's searches and model calls, in the order they started."""
    steps: list[tuple[int, TraceStep]] = []
    for t in result.tool_trace:
        found = sum(len(v) for v in (t.output or {}).values() if isinstance(v, list))
        query = str((t.input or {}).get("query") or "")[:200]
        steps.append((t.started_at_ms, TraceStep(kind=t.tool, ms=t.duration_ms, detail=f"{query} -> {found} found")))
    for c in result.llm_trace:
        # Reflect's trace carries no tokens for a decision-model call or a failed turn (it records 0):
        # None, not "billed 0". Their usage is on the check's llm_requests rows (``trace_id``).
        billed = not c.scope.startswith("decision") and not c.scope.endswith("_err")
        steps.append(
            (
                c.started_at_ms,
                TraceStep(
                    kind=c.scope,
                    ms=c.duration_ms,
                    input_tokens=c.input_tokens if billed else None,
                    output_tokens=c.output_tokens if billed else None,
                ),
            )
        )
    return [step for _, step in sorted(steps, key=lambda x: x[0])]


class SavePlan(BaseModel):
    """A save in flight: the last turn it covers and the retain operation it submits."""

    to_seq: int
    operation_id: str


@dataclass
class _Appended:
    """What an append's transaction leaves for the work after its commit."""

    fresh: list[SessionMessage]
    turns: list[SessionTurn]
    settings: SessionSettings
    state: W.WatchState
    last_seq: int
    saved_seq: int
    turns_since_save: int
    out: list[SessionThought]
    checking: bool


class SessionNotFoundError(LookupError):
    pass


class SessionService:
    def __init__(self, engine: MemoryEngine, turns: TurnStore | None = None) -> None:
        self._engine = engine
        self.turns = turns or RoutedTurnStore(PostgresTurnStore(engine._get_backend))

    async def _defaults(self, bank_id: str, request_context: RequestContext) -> SessionSettings:
        """A new session's flags: the bank's (hierarchical) session_* config."""
        cfg = await self._engine._config_resolver.resolve_full_config(bank_id, request_context)
        return SessionSettings(
            document=cfg.session_document,
            thoughts=cfg.session_thoughts,
            drop_saved_turns=cfg.session_drop_saved_turns,
            index_tool_output=cfg.session_index_tool_output,
        )

    async def _authorize(
        self,
        bank_id: str,
        request_context: RequestContext,
        *,
        read: BankReadOperation | None = None,
        write: BankWriteOperation | None = None,
    ) -> None:
        """Tenant, then the operation validator's read or write hook, then refuse a tag-scoped caller.

        Refused rather than narrowed: the watcher's reflect searches the whole bank, so a note could
        carry a memory outside the caller's tags, and the log holds whatever the client sent.
        """
        engine = self._engine
        await engine._authenticate_tenant(request_context)
        validator = engine._operation_validator
        if validator is not None and read is not None:
            from ...extensions import BankReadContext

            ctx = BankReadContext(bank_id=bank_id, operation=read, request_context=request_context)
            await engine._validate_operation(validator.validate_bank_read(ctx))
        if validator is not None and write is not None:
            from ...extensions import BankWriteContext

            wctx = BankWriteContext(bank_id=bank_id, operation=write, request_context=request_context)
            await engine._validate_operation(validator.validate_bank_write(wctx))
        await engine._refuse_bank_wide_if_scoped(bank_id, request_context, "use sessions")

    # ------------------------------------------------------------------ append

    async def append(
        self,
        bank_id: str,
        session_id: str,
        request: SessionAppendRequest,
        *,
        request_context: RequestContext,
    ) -> SessionAppendResponse:
        engine = self._engine
        await self._authorize(bank_id, request_context, write=BankWriteOperation.APPEND_SESSION)
        opts = request.session
        if not request.messages and not request.turn_end and opts is None and request.state is None:
            return await self._poll(bank_id, session_id, request.acked_thought)
        defaults = await self._defaults(bank_id, request_context)

        async def _write(conn: Any) -> _Appended:
            # Create on first sight, then lock: concurrent first appends both insert-or-skip,
            # and the row lock serializes everything after (the turns' seq, the watcher state).
            await conn.execute(
                f"""
                INSERT INTO {fq_table("sessions")}
                    (bank_id, session_id, document_id, settings, metadata)
                VALUES ($1, $2, $3, $4::jsonb, $5::jsonb)
                ON CONFLICT DO NOTHING
                """,
                bank_id,
                session_id,
                (opts.document_id if opts and opts.document_id else default_document_id(session_id)),
                _settings_of(opts, None, defaults).model_dump_json(),
                json.dumps(opts.metadata if opts and opts.metadata else {}),
            )
            row = await conn.fetchrow(
                f"""
                SELECT settings, metadata, watch_state, request_file, verdicts, acked_thought, checking_since,
                       last_turn_end, turns_since_save, last_seq, saved_seq
                FROM {fq_table("sessions")}
                WHERE bank_id = $1 AND session_id = $2
                FOR UPDATE
                """,
                bank_id,
                session_id,
            )
            settings = _settings_of(opts, conn.parse_json(row["settings"]))
            metadata = {
                **(conn.parse_json(row["metadata"]) or {}),
                **(opts.metadata if opts and opts.metadata else {}),
            }
            state = W.WatchState.model_validate(conn.parse_json(row["watch_state"]) or {})
            state.request_file = row["request_file"] or ""
            request_file = state.request_file
            loaded_state = state.model_dump_json()
            last_seq = int(row["last_seq"])
            at = _now()

            # A retried append resends messages already taken: the turn store finds them by id. A system
            # message makes no turn, so a resent one is read again; the watcher skips system messages.
            seen = await self.turns.stored_ids(conn, bank_id, session_id, [m.id for m in request.messages])
            fresh: list[SessionMessage] = []
            for m in request.messages:
                if m.id not in seen:
                    seen.add(m.id)
                    fresh.append(m)
            feedback: dict[int, ThoughtFeedback] = {}
            passed: list[W.Passed] = []
            turns: list[SessionTurn] = []
            for m in fresh:
                if (turn := _turn_of(m, last_seq + 1, at)) is not None:
                    last_seq += 1
                    turns.append(turn)
                for raw_event in _events_of(m):
                    event = W.Event.model_validate(sanitize_value(raw_event.model_dump()))
                    if settings.thoughts and (step := W.step_of(event)) is not None:
                        passed += W.read_step(state, step, seq=last_seq, at=at.isoformat())
                    if event.kind == "message" and event.role == "assistant":
                        for n, fb in thought_feedback(event.text).items():
                            if n not in feedback or fb.verdict == "used":
                                feedback[n] = fb
            await self.turns.append(conn, bank_id, session_id, turns, index_tool_output=settings.index_tool_output)
            if settings.thoughts and request.state is not None and request.state.files is not None:
                W.read_files(state, request.state.files)
            if settings.thoughts and request.state is not None and request.state.thought_query is not None:
                state.thought_query = request.state.thought_query
            # A turn end is named after the last message it ends, so one sent again with nothing new
            # in between (a retry, two hooks at the end of one turn) counts once.
            turns_since_save = int(row["turns_since_save"])
            last_turn_end = row["last_turn_end"]
            if request.turn_end:
                ended = (
                    request.messages[-1].id
                    if request.messages
                    # A turn gone from the store was saved, so it had ended: the same turn end.
                    else (await self.turns.message_id_at(conn, bank_id, session_id, last_seq)) or last_turn_end
                )
                if ended != last_turn_end:
                    last_turn_end = ended
                    turns_since_save += 1
                    if settings.thoughts:
                        passed += W.read_step(state, W.Step(kind="end"), seq=last_seq, at=at.isoformat())
            judged = await _thoughts_numbered(conn, bank_id, list(feedback), session_id)
            verdicts: dict[str, int] = conn.parse_json(row["verdicts"]) or {}
            self._apply_feedback(state, verdicts, judged, feedback)
            await _save_thoughts(conn, bank_id, session_id, judged)
            acked = max(int(row["acked_thought"]), request.acked_thought or 0)
            # After the highest ack ever sent, not the one in this request: a client whose state
            # was wiped (a reboot clears the temp dir it lives in) sends 0 and was handed every
            # note of the session again (live, 2026-11-18). A lost response loses nothing: its
            # ack never reached the server, so the note is still after `acked`.
            waiting = await _thoughts(conn, bank_id, session_id, after=acked)
            out = _thoughts_after(waiting, acked)
            handed = [n for n in waiting if n.delivered_at is None]
            for n in handed:
                n.delivered_at = at
            await _save_thoughts(conn, bank_id, session_id, handed)
            await conn.execute(
                f"""
                UPDATE {fq_table("sessions")}
                SET watch_state = CASE WHEN $7 = 1 THEN $3::jsonb ELSE watch_state END,
                    settings = $4::jsonb, metadata = $5::jsonb, last_seq = $6,
                    message_count = message_count + $8, acked_thought = $9,
                    verdicts = $10::jsonb, turns_since_save = $11, last_turn_end = $12,
                    last_event_at = CASE WHEN $8 > 0 THEN now() ELSE last_event_at END,
                    pending_since = CASE WHEN $13 = 1 THEN COALESCE(pending_since, now()) ELSE NULL END,
                    updated_at = now()
                WHERE bank_id = $1 AND session_id = $2
                """,
                bank_id,
                session_id,
                state.model_dump_json(),
                settings.model_dump_json(),
                json.dumps(metadata),
                last_seq,
                # The watcher's state and the request file are written only when they changed: the
                # row is updated on every append, and an unchanged value keeps its stored copy. The
                # ids of the latest 2000 messages used to be rewritten here too (~80 KB an append);
                # the turn store now finds a resent message by its id.
                1 if state.model_dump_json() != loaded_state else 0,
                len(fresh),
                acked,
                json.dumps(verdicts),
                turns_since_save,
                last_turn_end,
                # An int compared to 1, not a bare bool bind: Oracle's CASE WHEN takes a condition.
                1 if state.pending is not None else 0,
            )
            if state.request_file != request_file:
                # Its own statement, not a CASE in the one above: Oracle types a CASE from a text
                # bind and then refuses the CLOB column in the other branch (ORA-00932, #7718).
                await conn.execute(
                    f"UPDATE {fq_table('sessions')} SET request_file = $3 WHERE bank_id = $1 AND session_id = $2",
                    bank_id,
                    session_id,
                    state.request_file or None,
                )
            if passed:
                await self._record(
                    conn,
                    bank_id,
                    session_id,
                    [
                        MomentRecord(
                            at=at,
                            seen_at=datetime.fromisoformat(p.at) if p.at else at,
                            trigger=p.trigger,
                            moment=W.moment_label(p.trigger, p.text),
                            steps=W.moment_steps(p.trigger, p.text),
                            turn_seq=p.seq or None,
                            from_seq=p.from_seq or None,
                            outcome=f"not checked: {p.reason}",
                        )
                        for p in passed
                    ],
                )
            checking = settings.thoughts and _checking(state.pending is not None, row["checking_since"])
            return _Appended(
                fresh=fresh,
                turns=turns,
                settings=settings,
                state=state,
                last_seq=last_seq,
                saved_seq=int(row["saved_seq"]),
                turns_since_save=turns_since_save,
                out=out,
                checking=checking,
            )

        # Through _write_in_bank: a session's first append may create the bank, and that transaction
        # is retried whole when the new bank's index DDL loses a deadlock (#5830).
        done = await engine._write_in_bank(bank_id, request_context, _write)
        fresh, turns, settings, state = done.fresh, done.turns, done.settings, done.state
        if turns:
            await self._turns_appended(bank_id, session_id, turns, request_context)
        last_seq, turns_since_save, out, checking = done.last_seq, done.turns_since_save, done.out, done.checking
        # Only when this append brought something: a new moment to check, or turns to save. Either one
        # that cannot wait (a moment, a save due by turns) wakes a sync parked until the idle save.
        moment = bool(fresh) and settings.thoughts and state.pending is not None
        unsaved = last_seq - done.saved_seq
        due = _save_due(turns_since_save, unsaved)
        if moment or (settings.document and unsaved and (turns or due)):
            await self._queue_sync(bank_id, session_id, request_context, now=moment or (settings.document and due))
        return SessionAppendResponse(thoughts=out, checking=checking)

    async def _turns_appended(
        self, bank_id: str, session_id: str, turns: list[SessionTurn], request_context: RequestContext
    ) -> None:
        """Tell the validator what the committed turns weigh (``on_session_turns_appended``)."""
        validator = self._engine._operation_validator
        if validator is None:
            return
        try:
            await validator.on_session_turns_appended(
                SessionTurnsAppended(
                    bank_id=bank_id,
                    session_id=session_id,
                    request_context=request_context,
                    turns=len(turns),
                    tokens=sum(_stored_tokens(t) for t in turns),
                    from_seq=turns[0].seq,
                    to_seq=turns[-1].seq,
                )
            )
        except Exception as e:  # the turns are committed: a hook that fails must not fail the append
            logger.warning(f"Post-append session hook error (non-fatal): {e}")

    @staticmethod
    def _apply_feedback(
        state: W.WatchState, verdicts: dict[str, int], notes: list[ThoughtLog], feedback: dict[int, ThoughtFeedback]
    ) -> None:
        """The agent's verdicts onto its thoughts (by number), and into the session's count per verdict.

        The verdict and reason go onto the thought itself, so the session shows each thought with what
        the agent made of it. A thought counts once, under its latest verdict. Used wins: in beta an
        agent first called a note not needed, then worked by it and credited it. A thought once used
        keeps that verdict.
        """
        by_number = {n.number: n for n in notes}
        for number, fb in feedback.items():
            note = by_number.get(number)
            if note is None:  # another session's note, or one from before this session kept notes
                continue
            if note.feedback is not None and note.feedback.verdict == "used":
                continue
            before = note.feedback
            note.feedback = fb
            if before is not None:
                verdicts[before.verdict] = max(0, verdicts.get(before.verdict, 0) - 1)
            verdicts[fb.verdict] = verdicts.get(fb.verdict, 0) + 1
            if fb.verdict == "used":
                state.set_aside = [x for x in state.set_aside if x != note.number]
                continue
            if before is None:
                state.set_aside = [*state.set_aside, note.number][-W.SET_ASIDE_KEPT :]

    async def _poll(self, bank_id: str, session_id: str, ack: int | None) -> SessionAppendResponse:
        """An append with nothing in it: what a client sends to fetch notes. No lock unless a note goes
        out for the first time or the ack moves, and a session that does not exist yet is not created."""
        backend = await self._engine._get_backend()
        async with acquire_with_retry(backend) as conn:
            row = await conn.fetchrow(
                f"""
                SELECT acked_thought, settings, {_json_part(conn, "watch_state", "pending")} AS pending,
                       checking_since
                FROM {fq_table("sessions")} WHERE bank_id = $1 AND session_id = $2
                """,
                bank_id,
                session_id,
            )
            if row is None:
                return SessionAppendResponse(thoughts=[], checking=False)
            acked = max(int(row["acked_thought"]), ack or 0)  # the highest ack: see append
            notes = await _thoughts(conn, bank_id, session_id, after=acked)
            if acked != int(row["acked_thought"]) or any(n.delivered_at is None for n in notes):
                async with conn.transaction():
                    notes = await _thoughts(conn, bank_id, session_id, after=acked, lock=True)
                    handed = [n for n in notes if n.delivered_at is None]
                    at = _now()
                    for n in handed:
                        n.delivered_at = at
                    await _save_thoughts(conn, bank_id, session_id, handed)
                    await conn.execute(
                        f"""
                        UPDATE {fq_table("sessions")} SET acked_thought = GREATEST(acked_thought, $3)
                        WHERE bank_id = $1 AND session_id = $2
                        """,
                        bank_id,
                        session_id,
                        acked,
                    )
            settings = _settings_of(None, conn.parse_json(row["settings"]))
            pending = conn.parse_json(row["pending"]) is not None
            return SessionAppendResponse(
                thoughts=_thoughts_after(notes, acked),
                checking=settings.thoughts and _checking(pending, row["checking_since"]),
            )

    async def _queue(self, task: str, key: str, bank_id: str, session_id: str, request_context: RequestContext) -> None:
        payload: dict[str, Any] = {"session_id": session_id}
        if request_context.tenant_id:
            payload["_tenant_id"] = request_context.tenant_id
        if request_context.api_key_id:
            payload["_api_key_id"] = request_context.api_key_id
        # An async operation the worker runs, at most one waiting per session (a waiting one reads the
        # session when it runs, so it covers everything since it was queued), and one running at a time.
        #
        # A failure here does not fail the request: what the client sent is already stored, and the
        # work is queued again by the session's next append (a pending moment, or turns not yet saved,
        # stay in the session until a check or save takes them).
        try:
            await self._engine._submit_async_operation(
                bank_id=bank_id,
                operation_type=task,
                task_type=task,
                task_payload=payload,
                dedupe_in_flight_payload_key="session_id",
                dedupe_in_flight_includes_processing=False,
                serialization_key=f"{key}:{session_id}",
            )
        except Exception as e:
            logger.warning(f"could not queue {task} for {bank_id}/{session_id}: {e}")

    async def _queue_sync(
        self, bank_id: str, session_id: str, request_context: RequestContext, *, now: bool = False
    ) -> None:
        """Queue the session's sync; it decides when it runs what is due (see ``run_sync``).

        One sync waits per session (dedupe), and it may be parked until the idle save already. ``now``
        (a moment to check, or a save due by turns) moves a waiting one to now: queued again it would
        be dropped as a duplicate and wait out the idle time."""
        await self._queue(SYNC_TASK, "session", bank_id, session_id, request_context)
        if not now:
            return
        backend = await self._engine._get_backend()
        async with acquire_with_retry(backend) as conn:
            await conn.execute(
                f"""
                UPDATE {fq_table("async_operations")} SET next_retry_at = NULL
                WHERE bank_id = $1 AND operation_type = '{SYNC_TASK}' AND status = 'pending'
                  AND task_payload->>'session_id' = $2 AND next_retry_at IS NOT NULL
                """,
                bank_id,
                session_id,
            )

    @staticmethod
    def _task_context(task: dict[str, Any]) -> RequestContext:
        from ...models import RequestContext

        return RequestContext(
            internal=True,
            tenant_id=task.get("_tenant_id"),
            api_key_id=task.get("_api_key_id"),
            retry_count=task.get("_retry_count", 0),
        )

    # ------------------------------------------------------------------ sync (worker)

    async def run_sync(self, task: dict[str, Any]) -> None:
        """Keep the session in step with memory: check its settled moments, then save it when due.

        The check comes first: its note has to reach the agent before the agent moves on, and a save
        only submits a retain (the extraction is that retain's own operation), so it never makes a
        check wait long. A check that fails is recorded in the session and the save still runs; a save
        that fails raises, and the operation is retried. What is left (a moment still settling, an idle
        save) parks this operation until the earliest of them, by the database's clock.
        """
        bank_id: str = task["bank_id"]
        session_id: str = task["session_id"]
        rc = self._task_context(task)
        try:
            settle = await self._run_checks(bank_id, session_id, rc)
        except Exception as e:  # notes are best-effort: a broken check must not hold up the save
            logger.warning(f"session checks failed for {bank_id}/{session_id}: {e}")
            settle = None
        wake = [w for w in (settle, await self._save(bank_id, session_id, rc)) if w]
        if wake and self._engine._task_backend.can_defer:
            raise DeferOperation(exec_date=min(wake), reason="waiting for the session to settle or go idle")

    async def _run_checks(self, bank_id: str, session_id: str, rc: RequestContext) -> datetime | None:
        """Check the session's pending moments, one at a time. Returns when a moment that has not
        settled yet may be checked, or None."""
        backend = await self._engine._get_backend()
        for _ in range(MAX_ROUNDS):
            # Take the moment under the session's lock; the slow part runs without it.
            async with acquire_with_retry(backend) as conn:
                async with conn.transaction():
                    row = await conn.fetchrow(
                        f"""
                        SELECT watch_state, request_file, pending_since, last_event_at, now() AS db_now
                        FROM {fq_table("sessions")}
                        WHERE bank_id = $1 AND session_id = $2 FOR UPDATE
                        """,
                        bank_id,
                        session_id,
                    )
                    if row is None:
                        return
                    state = W.WatchState.model_validate(conn.parse_json(row["watch_state"]) or {})
                    state.request_file = row["request_file"] or ""
                    settle = self._settle_at(row)
                    if state.pending is not None and settle is not None and self._engine._task_backend.can_defer:
                        # Not yet: the sync comes back once the session settles. A deferral is not a
                        # failed attempt, and appends meanwhile fold into this same operation.
                        return settle
                    moment = W.take_moment(state)
                    skip = W.skip_reason(state, moment) if moment else None
                    await conn.execute(
                        f"""
                        UPDATE {fq_table("sessions")}
                        SET watch_state = $3::jsonb, checking_since = $4, pending_since = NULL
                        WHERE bank_id = $1 AND session_id = $2
                        """,
                        bank_id,
                        session_id,
                        state.model_dump_json(),
                        _now() if moment and not skip else None,
                    )
                    if moment and skip:
                        await self._record(
                            conn,
                            bank_id,
                            session_id,
                            [
                                MomentRecord(
                                    at=_now(),
                                    seen_at=_seen_at(moment),
                                    trigger=moment.trigger,
                                    moment=W.moment_label(moment.trigger, moment.text),
                                    steps=W.moment_steps(moment.trigger, moment.text),
                                    turn_seq=moment.seq or None,
                                    from_seq=moment.from_seq or None,
                                    outcome=f"skipped: {skip}",
                                )
                            ],
                        )
            if moment is None:
                return None
            if skip:
                continue
            await self._check(bank_id, session_id, moment, state, rc)
        return None

    @staticmethod
    def _settle_at(row: Any) -> datetime | None:
        """When the pending moment may be checked, by the database's clock, or None when it may be now:
        once the session has been quiet for a while, and at the latest a while after the moment
        appeared. Database time because the append and the check may run on different machines."""
        cfg = get_config()
        if row["pending_since"] is None or row["last_event_at"] is None:
            return None
        at = min(
            row["last_event_at"] + timedelta(milliseconds=cfg.session_check_quiet_ms),
            row["pending_since"] + timedelta(milliseconds=cfg.session_check_max_wait_ms),
        )
        return at if at > row["db_now"] else None

    @staticmethod
    async def _record(
        conn: Any, bank_id: str, session_id: str, records: list[MomentRecord], note: ThoughtLog | None = None
    ) -> None:
        """Moments into the session: each outcome's count in the session row, and one row each in
        session_moments (``note`` on the last). Needs the session row locked."""
        # Read, change, write back on the locked row, in Python: it was one UPDATE merging the counts
        # with jsonb_each_text / jsonb_object_agg, which only Postgres has.
        raw = await conn.fetchval(
            f"SELECT outcomes FROM {fq_table('sessions')} WHERE bank_id = $1 AND session_id = $2",
            bank_id,
            session_id,
        )
        outcomes: dict[str, int] = conn.parse_json(raw) or {}
        for r in records:
            outcomes[r.outcome] = outcomes.get(r.outcome, 0) + 1
        await conn.execute(
            f"UPDATE {fq_table('sessions')} SET outcomes = $3::jsonb WHERE bank_id = $1 AND session_id = $2",
            bank_id,
            session_id,
            json.dumps(outcomes),
        )
        await _add_moments(conn, bank_id, session_id, records, note)

    async def _check(
        self,
        bank_id: str,
        session_id: str,
        m: W.Moment,
        state: W.WatchState,
        rc: RequestContext,
    ) -> None:
        from ..memory_engine import Budget

        goal = state.goal or m.text
        # What the agent set aside in this session, by thought number: the words come from the thoughts' rows.
        async with acquire_with_retry(await self._engine._get_backend()) as conn:
            aside_notes = await _thoughts_numbered(conn, bank_id, list(state.set_aside), session_id)
            spent_notes = [
                n for n in aside_notes if n.feedback is not None and n.feedback.verdict in ("outdated", "all_clear")
            ]
            recent_notes = await _recent_thoughts(
                conn, bank_id, session_id, datetime.now(timezone.utc) - timedelta(seconds=W.RECENT_REWORD_S)
            )
        aside = [n.text for n in aside_notes]
        context = W.situation(goal, m, list(state.sent), aside, state.request_file, list(state.earlier_goals))
        asked = W.question(state)
        text, error = "", None
        refused: str | None = None
        memories: list[TraceMemory] = []
        steps: list[TraceStep] = []
        # The check's own trace, bound around reflect: reflect joins a bound run of its own operation
        # and bank (``operation_trace_context``), so every model call it makes, decision calls included,
        # is an llm_requests row with this trace_id. Minted here, not read off the result, so a check that
        # timed out or failed still points at the calls it made.
        run = new_trace_context(bank_id, "reflect")
        started_at = _now()
        t0 = time.monotonic()
        trace_token = set_trace_context(run)
        try:
            # What reflect reads, mental models aside: observations, facts and source documents, each
            # memory as its text and dates. It read observations only until 2026-12-17; replayed on
            # seven sde-bench regressions, those alone missed decisions that sat only in the raw facts
            # and source documents (listmerge). Mental models stay out: a coding bank's pages are long
            # project summaries that held none of those rules, pasted whole into every answer call.
            result = await asyncio.wait_for(
                self._engine.reflect_async(
                    bank_id=bank_id,
                    query=asked,
                    context=context,
                    budget=Budget.LOW,
                    max_tokens=REFLECT_MAX_TOKENS,
                    abstain=True,
                    exclude_mental_models=True,
                    evidence_text_only=True,
                    _max_llm_calls=CHECK_MAX_LLM_CALLS,
                    # Its own operation to the validator: a deployment can gate or meter checks apart
                    # from the reflects callers ask for, though the check runs with an internal context.
                    _validator_operation=SESSION_CHECK_OPERATION,
                    # Reflect's own bar for every check: a stricter one for requests (0.5, from beta's
                    # rule-only heads-ups) was dropped with the open question, which should lean to speaking.
                    request_context=rc,
                ),
                timeout=CHECK_TIMEOUT_S,
            )
            text = W.strip_refs(result.text or "")
            memories = [
                TraceMemory(id=str(f.id), text=str(getattr(f, "text", "") or "")[:500])
                for kind, facts in result.based_on.items()
                if kind not in ("directives", "mental-models")
                for f in facts
            ]
            steps = _trace_steps(result)
        except TimeoutError:
            logger.warning(f"session check timed out for {bank_id}/{session_id} after {CHECK_TIMEOUT_S}s")
            error = "timeout"
        except OperationValidationError as e:  # the validator refused the check: not a failure
            logger.info(f"session check refused for {bank_id}/{session_id}: {e.reason}")
            refused = e.reason or "not allowed"
        except Exception as e:  # a failed check is counted and the session goes on: notes are best-effort
            logger.warning(f"session check failed for {bank_id}/{session_id}: {e}")
            error = "failed"
        finally:
            reset_trace_context(trace_token)
        reflect_ms = int((time.monotonic() - t0) * 1000)
        memory_ids = [x.id for x in memories]

        # Reflect wrote a note only when the decision model did not settle that nothing applies, and
        # it was told what the agent already had: what it writes goes out. A second decision call on
        # the written note ("worth interrupting for?") was dropped as too costly (2026-12-08), and so
        # was the credential filter: memory defense keeps secrets out of the bank in the first place.
        # A refused check was taken but not checked: `skipped`, which no count of checks includes.
        outcome = f"skipped: {refused}" if refused else "error" if error else "silent"
        source: SourcePick | None = None
        repeat: RepeatReason | None = None
        if text and not error:
            if W.says_no_problem(text) or W.retells_instructions(text):
                text = ""
            elif repeat := (
                W.is_repeat(
                    state,
                    text,
                    memory_ids,
                    aside,
                    [n.text for n in recent_notes],
                    stuck=m.trigger == "request" or " failed: " in m.text,
                    spent=[n.text for n in spent_notes if set(n.memory_ids) & set(memory_ids)],
                )
                or ("own_session" if await self._from_this_session(bank_id, session_id, memory_ids, rc) else None)
            ):
                outcome = "repeat"
            else:
                source = await self._source_of(bank_id, memory_ids, text, rc, seen=context)
                outcome = "thought"
        record = MomentRecord(
            at=_now(),
            seen_at=_seen_at(m),
            started_at=started_at,
            trigger=m.trigger,
            moment=W.moment_label(m.trigger, m.text),
            steps=W.moment_steps(m.trigger, m.text),
            turn_seq=m.seq or None,
            from_seq=m.from_seq or None,
            outcome=outcome,
            repeat_reason=repeat,
            # A held-back thought is not in the notes: its words are kept here, so it can be read.
            thought=text[:1000] if repeat else None,
            ms=int((time.monotonic() - t0) * 1000),
            # A check that sent nothing keeps its steps too: a silence that should have spoken (the
            # first check of a request, 2026-12-17) could not be read without them.
            trace=None
            if outcome == "thought"
            else ThoughtTrace(
                question=asked,
                context=context[:4000],
                steps=steps,
                memories=memories,
                answer=text,
                reflect_ms=reflect_ms,
                trace_id=run.trace_id,
            ),
        )

        backend = await self._engine._get_backend()
        async with acquire_with_retry(backend) as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    f"""
                    SELECT watch_state, thought_count FROM {fq_table("sessions")}
                    WHERE bank_id = $1 AND session_id = $2 FOR UPDATE
                    """,
                    bank_id,
                    session_id,
                )
                if row is None:
                    return
                state = W.WatchState.model_validate(conn.parse_json(row["watch_state"]) or {})
                notes = await _thoughts(conn, bank_id, session_id) if repeat in ("same_words", "same_memories") else []
                number = 0
                note: ThoughtLog | None = None
                # Which thought this one repeated, so a reader can open it.
                if repeat == "same_words":
                    record.repeat_of = next((n.number for n in reversed(notes) if n.text == text.strip()), None)
                elif repeat == "same_memories":
                    record.repeat_of = next(
                        (n.number for n in reversed(notes) if set(n.memory_ids) & set(memory_ids)), None
                    )
                elif repeat in ("set_aside", "recent"):
                    pool = aside_notes if repeat == "set_aside" else recent_notes
                    record.repeat_of = next((n.number for n in pool if W.rewords(text, [n.text])), None) or next(
                        (n.number for n in spent_notes if W.rewords(text, [n.text], W.SPENT_CLAIM)), None
                    )
                if outcome == "thought":
                    W.record_note(state, text, memory_ids)
                    # A note's number counts the bank's notes, so "#123" names one note in the bank.
                    # The bank row lock keeps two sessions from taking the same number at once.
                    # ponytail: deleting the session that holds the highest number lets it be given
                    # again; keep a counter on the bank if numbers must never repeat.
                    await conn.fetchval(
                        f"SELECT bank_id FROM {fq_table('banks')} WHERE bank_id = $1 FOR UPDATE", bank_id
                    )
                    number = int(
                        await conn.fetchval(
                            f"SELECT COALESCE(MAX(last_thought_number), 0) + 1 FROM {fq_table('sessions')} WHERE bank_id = $1",
                            bank_id,
                        )
                    )
                    record.thought_number = number
                    # Numbered on from the session's count: rows past the retention period are gone,
                    # and a client acknowledges notes by this number.
                    note = ThoughtLog(
                        seq=int(row["thought_count"]) + 1,
                        number=number,
                        text=text,
                        trigger=m.trigger,
                        moment=record.moment,
                        turn_seq=record.turn_seq,
                        from_seq=record.from_seq,
                        memory_ids=memory_ids,
                        source=source.source if source else None,
                        # Every step that made the note, so a reader can follow it (notes are few).
                        trace=ThoughtTrace(
                            question=asked,
                            context=context[:4000],
                            steps=steps,
                            memories=memories,
                            answer=text,
                            quote_score=source.score if source else None,
                            reflect_ms=reflect_ms,
                            trace_id=run.trace_id,
                        ),
                        created_at=_now(),
                    )
                await conn.execute(
                    f"""
                    UPDATE {fq_table("sessions")}
                    SET watch_state = $3::jsonb, checking_since = NULL,
                        thought_count = thought_count + $4, last_thought_number = GREATEST(last_thought_number, $5),
                        updated_at = now()
                    WHERE bank_id = $1 AND session_id = $2
                    """,
                    bank_id,
                    session_id,
                    state.model_dump_json(),
                    1 if number else 0,
                    number,
                )
                await self._record(conn, bank_id, session_id, [record], note)

    async def _from_this_session(
        self, bank_id: str, session_id: str, memory_ids: list[str], rc: RequestContext
    ) -> bool:
        """Whether the note rests on a memory built only from this session's own saved turns.

        A live session saves as it goes, so its own turns come back from memory: the agent's last step,
        its own finding, the user's request, read back as a past decision. Added on 2026-10-21 (a note
        built ONLY from such memories), lost when the watcher moved to batches (2026-12-08), back on
        2026-12-09 for a note with ANY such memory: 28 of 182 notes that day, 3 of them used (each a
        long session's own earlier step, past what the agent still had in view). A memory with a
        source outside this session is a real past one. Unknown -> False: the note stands.
        """
        if not memory_ids:
            return False
        try:
            backend = await self._engine._get_backend()
            async with acquire_with_retry(backend) as conn:
                own = await conn.fetchval(
                    f"SELECT document_id FROM {fq_table('sessions')} WHERE bank_id = $1 AND session_id = $2",
                    bank_id,
                    session_id,
                )
            if not own:
                return False
            for mid in memory_ids:
                unit = await self._engine.get_memory_unit(bank_id, mid, request_context=rc)
                if not unit:
                    continue
                sources = unit.get("source_memory_ids") or []
                docs = {unit.get("document_id")} if not sources else set()
                for sid in sources:
                    src = await self._engine.get_memory_unit(bank_id, sid, request_context=rc)
                    docs.add((src or {}).get("document_id"))
                if docs == {own}:
                    return True
        except Exception as e:  # unknown: the note stands
            logger.warning(f"session own-source check failed for {bank_id}: {e}")
        return False

    async def _source_of(
        self, bank_id: str, memory_ids: list[str], note: str, rc: RequestContext, seen: str = ""
    ) -> SourcePick | None:
        """Where the note comes from, so the reader can check it: the sentence that backs the note best
        (verbatim) among the chunks the note's memories were extracted from; the newest on a tie.

        Read from those chunks only. It used to load each source's whole document (up to ~20 per note,
        a session's own document runs to megabytes) and, when no sentence matched well, search the bank
        again for the note; the chunk a memory points to holds the words it was extracted from.
        """
        if not memory_ids:
            return None
        try:
            used = [
                m for m in [await self._engine.get_memory_unit(bank_id, i, request_context=rc) for i in memory_ids] if m
            ]

            def backing(m: dict[str, Any]) -> float:
                score = W.quote_score(str(m.get("text") or ""), note)
                return float("-inf") if score is None else score

            # The memory whose words back the note best, not the first one used: on sdebench
            # dedupe-amended (2026-11-23) the first was "merge_records concatenates disjoint lists", so a
            # rule from a past chat was cited as the commit that added the module. The next best ones are
            # tried when its chunks hold nothing the agent does not already see (best_sentence's seen).
            ranked = sorted(used, key=backing, reverse=True)[:3]
            if not ranked:
                return None
            seen_words = frozenset(W.words(seen)) if seen else frozenset()
            best: SourcePick | None = None
            top_units: list[dict[str, Any]] = []
            for memory in ranked:
                # An observation has no chunk of its own: its source memories do (up to 12, one per chunk).
                units = [memory]
                for sid in (memory.get("source_memory_ids") or [])[:12]:
                    unit = await self._engine.get_memory_unit(bank_id, sid, request_context=rc)
                    if unit and unit.get("chunk_id") and all(u.get("chunk_id") != unit["chunk_id"] for u in units):
                        units.append(unit)
                units.sort(key=lambda u: str(u.get("mentioned_at") or ""), reverse=True)
                top_units = top_units or units
                for unit in units:
                    if not unit.get("chunk_id") or not unit.get("document_id"):
                        continue
                    chunk = await self._engine.get_chunk(unit["chunk_id"], request_context=rc)
                    quote = W.best_sentence(W.readable((chunk or {}).get("chunk_text") or ""), note, seen_words)
                    score = W.quote_score(quote, note) if quote else None
                    if score is not None and (best is None or best.score is None or score > best.score):
                        best = SourcePick(
                            source=SessionThoughtSource(
                                document_id=unit["document_id"], quote=quote, mentioned_at=unit.get("mentioned_at")
                            ),
                            score=score,
                        )
                if best and best.score is not None and best.score >= MIN_QUOTE_SCORE:
                    break
            if best:
                # A sentence sharing a word or two with the note backs nothing, and the agent reads it as
                # the note's evidence: on the coding bench (2026-12-10) a quote about HTML table tags made
                # the agent set aside a right MIME-type rule. Below 3, 7 of 21 live notes were judged
                # wrong (8% at 10 and above): name the document, quote nothing.
                if best.score is not None and best.score < MIN_QUOTE_SCORE:
                    best.source.quote = ""
                return best
            first = next((u for u in top_units if u.get("document_id")), None)
            if first:
                return SourcePick(
                    source=SessionThoughtSource(
                        document_id=first["document_id"], mentioned_at=first.get("mentioned_at")
                    )
                )
        except Exception as e:  # the note stands without its source
            logger.warning(f"session note source lookup failed for {bank_id}: {e}")
        return None

    # ------------------------------------------------------------------ save (worker)

    async def _save(self, bank_id: str, session_id: str, rc: RequestContext) -> datetime | None:
        """Append the turns after ``saved_seq`` to the session's document, when due. Returns when the
        sync should come back for the rest (the idle time, or now for turns left over), or None.

        Three steps, each safe to repeat. (1) Under the session lock, plan the save: the last turn it
        covers and the retain operation id it will use, stored in ``save_plan``. A plan already there
        (an earlier attempt that died) is reused as is. (2) Read those turns from the turn store and
        submit the retain as an append to the document, with that operation id: the server turns a
        resubmission of a known id into a no-op, so a retried save never writes a turn twice. (3) Move
        ``saved_seq`` past them and clear the plan; with ``drop_saved_turns``, delete them from the
        store. The delete comes last: a save that dies before it still has its turns to resubmit.

        The turns used to be buffered in the session row as the lines the save would write, and dropped
        from it once saved; now the save reads them from the turn store by ``seq``.
        """
        backend = await self._engine._get_backend()
        async with acquire_with_retry(backend) as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    f"""
                    SELECT document_id, settings, metadata, created_at, saved_seq, last_seq, save_plan,
                           turns_since_save, last_event_at, now() AS db_now
                    FROM {fq_table("sessions")} WHERE bank_id = $1 AND session_id = $2 FOR UPDATE
                    """,
                    bank_id,
                    session_id,
                )
                if row is None:
                    return None
                settings = _settings_of(None, conn.parse_json(row["settings"]))
                saved_seq = int(row["saved_seq"])
                stored = conn.parse_json(row["save_plan"])
                if stored:
                    plan = SavePlan.model_validate(stored)
                else:
                    unsaved = int(row["last_seq"]) - saved_seq
                    if not settings.document or unsaved <= 0:
                        return None
                    # Not due by turns: wait until the session has been quiet for the idle time, by the
                    # database's clock (like the check's settle wait). An append that makes it due
                    # moves this wait to now.
                    if not _save_due(int(row["turns_since_save"]), unsaved) and row["last_event_at"] is not None:
                        idle_at = row["last_event_at"] + timedelta(milliseconds=get_config().session_idle_ms)
                        if idle_at > row["db_now"]:
                            return idle_at
                    plan = SavePlan(
                        to_seq=min(int(row["last_seq"]), saved_seq + SAVE_MAX_TURNS), operation_id=str(uuid.uuid4())
                    )
                    await conn.execute(
                        f"UPDATE {fq_table('sessions')} SET save_plan = $3::jsonb WHERE bank_id = $1 AND session_id = $2",
                        bank_id,
                        session_id,
                        plan.model_dump_json(),
                    )
            metadata = conn.parse_json(row["metadata"]) or {}
        turns = await self.turns.read(
            bank_id, session_id, from_seq=saved_seq + 1, to_seq=plan.to_seq, limit=SAVE_MAX_TURNS
        )
        lines = [line for t in turns for line in _saved_lines(t)]
        document_id: str = row["document_id"]
        if lines:
            # Nothing saved yet (saved_seq 0): the header goes first, written once.
            if saved_seq == 0:
                # The document names itself, as the coding-agents transcripts always have: a reader of
                # a memory's source can find the session it came from.
                lines.insert(
                    0, SavedTurn(role="system", content=f"REF-ID: {document_id}", timestamp=lines[0].timestamp)
                )
            item: dict[str, Any] = {
                "content": "\n".join(json.dumps(t.model_dump(), ensure_ascii=False) for t in lines),
                "context": settings.context or DEFAULT_SAVE_CONTEXT,
                "document_id": document_id,
                # The conversation's own time, under the key retain reads (`event_date`; `timestamp` is only the
                # HTTP field's name, renamed in api/http.py). This used to send "timestamp": the session row's
                # created_at, which nothing read, so every save was dated now: a replayed or imported conversation
                # had "last year" resolved against today (LoCoMo: 2023 chats, a 2022 painting stored as 2025).
                "event_date": lines[0].timestamp,
                "update_mode": "append",
                # The session's own metadata, as the client set it, plus which session wrote it.
                "metadata": {**{k: str(v) for k, v in metadata.items()}, "session_id": session_id},
            }
            if settings.tags:
                item["tags"] = settings.tags
            if settings.observation_scopes is not None:
                item["observation_scopes"] = settings.observation_scopes
            await self._engine.submit_async_retain(
                bank_id,
                [item],
                request_context=rc,
                strategy=settings.strategy,
                operation_id=plan.operation_id,
            )
        async with acquire_with_retry(backend) as conn:
            async with conn.transaction():
                current = await conn.fetchrow(
                    f"""
                    SELECT save_plan, last_seq, settings FROM {fq_table("sessions")}
                    WHERE bank_id = $1 AND session_id = $2 FOR UPDATE
                    """,
                    bank_id,
                    session_id,
                )
                stored = conn.parse_json(current["save_plan"]) if current else None
                if not stored or SavePlan.model_validate(stored).operation_id != plan.operation_id:
                    return None
                await conn.execute(
                    f"""
                    UPDATE {fq_table("sessions")}
                    SET saved_seq = $3, turns_since_save = 0, save_plan = NULL
                    WHERE bank_id = $1 AND session_id = $2
                    """,
                    bank_id,
                    session_id,
                    plan.to_seq,
                )
                # Turns left after the plan (a save capped at SAVE_MAX_TURNS, or turns that came during
                # it): the sync comes back at once and decides again whether they are due or wait for idle.
                left = int(current["last_seq"]) > plan.to_seq
            # Read again: a PATCH may have turned it on or off while the retain was submitted.
            drop = _settings_of(None, conn.parse_json(current["settings"])).drop_saved_turns
        if drop:
            # The latest saved turns keep their message ids, with no content: a client resends its
            # last unacknowledged batch (the coding-agents plugin: at most 200 messages), and the
            # turn store finds a resent message by its id. Deleted, it would be stored and saved a
            # second time. Keeping the whole turns instead (as at first) left drop_saved_turns
            # dropping nothing in any session under 200 turns.
            await self.turns.drop_up_to(bank_id, session_id, plan.to_seq, ids_kept=RESEND_TURNS_KEPT)
        return _now() if left else None

    # ------------------------------------------------------------------ reads

    # The list reads only small columns: the watcher state stays on disk.
    @staticmethod
    def _summary_columns(conn: Any) -> str:
        return (
            "session_id, document_id, settings, metadata, "
            f"{_json_part(conn, 'watch_state', 'pending')} AS pending, message_count, "
            "outcomes, thought_count, verdicts, last_seq, saved_seq, "
            "acked_thought, checking_since, created_at, last_event_at"
        )

    def _summary(self, conn: Any, r: Any) -> SessionSummary:
        settings = _settings_of(None, conn.parse_json(r["settings"]))
        return SessionSummary(
            session_id=r["session_id"],
            document_id=r["document_id"],
            settings=settings,
            message_count=int(r["message_count"]),
            checked_count=_checked(conn.parse_json(r["outcomes"]) or {}),
            thought_count=int(r["thought_count"]),
            verdicts=conn.parse_json(r["verdicts"]) or {},
            turn_count=int(r["last_seq"]),
            saved_turn_count=int(r["saved_seq"]),
            unsaved_turn_count=int(r["last_seq"]) - int(r["saved_seq"]),
            acked_thought=int(r["acked_thought"]),
            checking=settings.thoughts and _checking(conn.parse_json(r["pending"]) is not None, r["checking_since"]),
            created_at=r["created_at"],
            last_event_at=r["last_event_at"],
            metadata=conn.parse_json(r["metadata"]) or {},
        )

    async def get(self, bank_id: str, session_id: str, *, request_context: RequestContext) -> SessionDetail:
        await self._authorize(bank_id, request_context, read=BankReadOperation.GET_SESSION)
        backend = await self._engine._get_backend()
        async with acquire_with_retry(backend) as conn:
            r = await conn.fetchrow(
                f"""
                SELECT {self._summary_columns(conn)}, {_json_text(conn, "watch_state", "goal")} AS goal,
                       {_json_part(conn, "watch_state", "files")} AS files,
                       turns_since_save, last_turn_end,
                       (SELECT t.message_id FROM {fq_table("session_turns")} t
                        WHERE t.bank_id = $1 AND t.session_id = $2 AND t.seq = s.last_seq) AS last_id
                FROM {fq_table("sessions")} s WHERE bank_id = $1 AND session_id = $2
                """,
                bank_id,
                session_id,
            )
            if r is None:
                raise SessionNotFoundError(session_id)
            return SessionDetail(
                **self._summary(conn, r).model_dump(),
                request=r["goal"] or "",
                files=[FileChange.model_validate(f) for f in (conn.parse_json(r["files"]) or [])],
                outcomes=conn.parse_json(r["outcomes"]) or {},
                thoughts=await _thoughts(conn, bank_id, session_id),
                recent_moments=await _recent_moments(conn, bank_id, session_id),
                turns_since_save=int(r["turns_since_save"]),
                save_every_turns=get_config().session_save_every_turns,
                # A turn end is named after the last message it ends: a newer last message is a turn
                # still going. A dropped last turn (drop_saved_turns) was saved, so it had ended.
                turn_open=r["last_id"] is not None and r["last_id"] != r["last_turn_end"],
            )

    async def _require(self, bank_id: str, session_id: str) -> None:
        backend = await self._engine._get_backend()
        async with acquire_with_retry(backend) as conn:
            found = await conn.fetchval(
                f"SELECT 1 FROM {fq_table('sessions')} WHERE bank_id = $1 AND session_id = $2", bank_id, session_id
            )
        if found is None:
            raise SessionNotFoundError(session_id)

    async def read_turns(
        self,
        bank_id: str,
        session_id: str,
        *,
        from_seq: int = 1,
        to_seq: int | None = None,
        limit: int = 100,
        request_context: RequestContext,
    ) -> SessionTurnsResponse:
        """The session's turns in ``seq`` order, from the turn store. Turns a save dropped
        (``drop_saved_turns``) are gone: the range starts at the first one kept."""
        await self._authorize(bank_id, request_context, read=BankReadOperation.GET_SESSION)
        await self._require(bank_id, session_id)
        turns = await self.turns.read(bank_id, session_id, from_seq=from_seq, to_seq=to_seq, limit=limit + 1)
        return SessionTurnsResponse(items=turns[:limit], more=len(turns) > limit)

    async def search(
        self, bank_id: str, search: TurnSearch, *, request_context: RequestContext
    ) -> SessionSearchResponse:
        """The bank's session turns matching ``search.query``, best first (the configured text-search
        backend's BM25, the same index code as the memories and the knowledge passages)."""
        await self._authorize(bank_id, request_context, read=BankReadOperation.SEARCH_SESSIONS)
        await self._engine._require_bank_exists(bank_id)
        found = await self.turns.search(bank_id, search)
        validator = self._engine._operation_validator
        if validator is not None:
            try:
                await validator.on_session_search_complete(
                    SessionSearchResult(
                        bank_id=bank_id,
                        query=search.query,
                        request_context=request_context,
                        result_count=len(found.hits),
                    )
                )
            except Exception as e:  # metering is the extension's concern: the search already ran
                logger.warning(f"Post-session-search hook error (non-fatal): {e}")
        return SessionSearchResponse(hits=found.hits, more=found.more)

    async def activity(
        self,
        bank_id: str,
        *,
        session_id: str | None = None,
        role: str | None = "user",
        start: datetime | None = None,
        end: datetime | None = None,
        bucket_minutes: int = 5,
        request_context: RequestContext,
    ) -> SessionActivity:
        """The bank's (or one session's) turns, only ``role``'s when set (the prompts, by default), and
        thoughts by verdict, counted per ``bucket_minutes`` bucket in ``[start, end)``: what a chart of
        the days needs, in one read instead of every turn. A thought's time is its moment's (``at``):
        when the check ended and the thought was written."""
        await self._authorize(bank_id, request_context, read=BankReadOperation.LIST_SESSIONS)
        await self._engine._require_bank_exists(bank_id)
        if session_id is not None:
            await self._require(bank_id, session_id)
        backend = await self._engine._get_backend()

        async def all_sessions() -> list[str]:
            # Only a turn store that reads session by session asks for the list.
            async with acquire_with_retry(backend) as conn:
                rows = await conn.fetch(f"SELECT session_id FROM {fq_table('sessions')} WHERE bank_id = $1", bank_id)
            return [r["session_id"] for r in rows]

        async with acquire_with_retry(backend) as conn:
            verdict = (
                "JSON_VALUE(thought, '$.feedback.verdict')" if _oracle(conn) else "thought->'feedback'->>'verdict'"
            )
            bucket = epoch_bucket_sql(conn, "at", bucket_minutes * 60)
            where = "bank_id = $1 AND thought_seq IS NOT NULL"
            args: list[Any] = [bank_id]
            for column, op, value in (("session_id", "=", session_id), ("at", ">=", start), ("at", "<", end)):
                if value is not None:
                    args.append(value)
                    where += f" AND {column} {op} ${len(args)}"
            rows = await conn.fetch(
                f"""
                SELECT {bucket} AS bucket, {verdict} AS verdict, COUNT(*) AS n FROM {fq_table("session_moments")}
                WHERE {where} GROUP BY {bucket}, {verdict} ORDER BY {bucket}
                """,
                *args,
            )
        turns = await self.turns.turn_counts(
            bank_id,
            session_id,
            all_sessions=all_sessions,
            role=role,
            start=start,
            end=end,
            bucket_minutes=bucket_minutes,
        )
        size = timedelta(minutes=bucket_minutes)
        epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
        return SessionActivity(
            bucket_minutes=bucket_minutes,
            turns=turns,
            thoughts=[
                ThoughtCount(
                    at=epoch + size * int(r["bucket"]),
                    verdict=r["verdict"] if r["verdict"] in VERDICTS else None,
                    count=int(r["n"]),
                )
                for r in rows
            ],
        )

    async def update(
        self, bank_id: str, session_id: str, request: SessionUpdateRequest, *, request_context: RequestContext
    ) -> SessionSummary:
        """Change the session's flags. Turning ``document`` on later saves every turn the store still
        has after ``saved_seq``; ``index_tool_output`` applies to the turns that come after."""
        await self._authorize(bank_id, request_context, write=BankWriteOperation.UPDATE_SESSION)
        backend = await self._engine._get_backend()
        async with acquire_with_retry(backend) as conn:
            async with conn.transaction():
                raw = await conn.fetchval(
                    f"SELECT settings FROM {fq_table('sessions')} WHERE bank_id = $1 AND session_id = $2 FOR UPDATE",
                    bank_id,
                    session_id,
                )
                if raw is None:
                    raise SessionNotFoundError(session_id)
                settings = _settings_of(request, conn.parse_json(raw))
                await conn.execute(
                    f"""
                    UPDATE {fq_table("sessions")} SET settings = $3::jsonb, updated_at = now()
                    WHERE bank_id = $1 AND session_id = $2
                    """,
                    bank_id,
                    session_id,
                    settings.model_dump_json(),
                )
            r = await conn.fetchrow(
                f"SELECT {self._summary_columns(conn)} FROM {fq_table('sessions')} WHERE bank_id = $1 AND session_id = $2",
                bank_id,
                session_id,
            )
            summary = self._summary(conn, r)
        if settings.document and summary.unsaved_turn_count:
            await self._queue_sync(bank_id, session_id, request_context)
        return summary

    async def list(
        self,
        bank_id: str,
        *,
        limit: int = 50,
        offset: int = 0,
        q: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        request_context: RequestContext,
    ) -> SessionListResponse:
        """The bank's sessions, most recently updated first (new messages, a finished check, a settings
        change). ``start`` / ``end`` keep the ones last updated in that window."""
        engine = self._engine
        await self._authorize(bank_id, request_context, read=BankReadOperation.LIST_SESSIONS)
        await engine._require_bank_exists(bank_id)  # 404, not an empty page, like the other bank reads
        backend = await engine._get_backend()
        where = "bank_id = $1"
        args: list[Any] = [bank_id]
        if q:
            # % and _ in the text are matched as themselves, not as wildcards.
            args.append(f"%{escape_like(q.lower())}%")
            where += f" AND (LOWER(session_id) LIKE ${len(args)} ESCAPE '!'"
            # "#123" (or "123") also finds the session that got note 123: a note the agent showed
            # the user leads back to its conversation.
            if number := NOTE_SEARCH_RE.fullmatch(q.strip()):
                args.append(int(number.group(1)))
                where += (
                    f" OR EXISTS (SELECT 1 FROM {fq_table('session_moments')} c WHERE c.bank_id = $1"
                    f" AND c.session_id = {fq_table('sessions')}.session_id AND c.thought_number = ${len(args)})"
                )
            where += ")"
        if start is not None:
            args.append(start)
            where += f" AND updated_at >= ${len(args)}"
        if end is not None:
            args.append(end)
            where += f" AND updated_at < ${len(args)}"
        async with acquire_with_retry(backend) as conn:
            # One pass over the matched sessions: their count and what their thoughts add up to.
            verdict = (
                (lambda v: f"COALESCE(SUM(JSON_VALUE(verdicts, '$.{v}' RETURNING NUMBER)), 0)")
                if _oracle(conn)
                else (lambda v: f"COALESCE(SUM((verdicts->>'{v}')::int), 0)")
            )
            agg = await conn.fetchrow(
                "SELECT COUNT(*) AS n, COALESCE(SUM(thought_count), 0) AS thoughts, "
                + ", ".join(f"{verdict(v)} AS {v}" for v in VERDICTS)
                + f" FROM {fq_table('sessions')} WHERE {where}",
                *args,
            )
            total = int(agg["n"])
            totals = SessionTotals(
                thought_count=int(agg["thoughts"]), verdicts={v: int(agg[v]) for v in VERDICTS if int(agg[v])}
            )
            rows = await conn.fetch(
                f"""
                SELECT {self._summary_columns(conn)} FROM {fq_table("sessions")} WHERE {where}
                ORDER BY updated_at DESC LIMIT ${len(args) + 1} OFFSET ${len(args) + 2}
                """,
                *args,
                limit,
                offset,
            )
            return SessionListResponse(
                items=[self._summary(conn, r) for r in rows], total=total, limit=limit, offset=offset, totals=totals
            )

    async def delete(self, bank_id: str, session_id: str, *, request_context: RequestContext) -> None:
        """Delete the session: its moments, its thoughts and its turns. The document it saved stays: that is memory
        now, and is deleted as a document. A check or save still queued for it finds no session and
        does nothing."""
        engine = self._engine
        await self._authorize(bank_id, request_context, write=BankWriteOperation.DELETE_SESSION)
        backend = await engine._get_backend()
        # One transaction: an append landing between separate deletes recreated the session at seq 1
        # over its old turns (a key clash), and the turn delete after it wiped the new ones. Turns
        # left without a session row are deleted too, before the 404.
        async with acquire_with_retry(backend) as conn:
            async with conn.transaction():
                status = await conn.execute(
                    f"DELETE FROM {fq_table('sessions')} WHERE bank_id = $1 AND session_id = $2", bank_id, session_id
                )
                await conn.execute(
                    f"DELETE FROM {fq_table('session_moments')} WHERE bank_id = $1 AND session_id = $2",
                    bank_id,
                    session_id,
                )
                await self.turns.delete_session(conn, bank_id, session_id)
        if status.endswith(" 0"):
            raise SessionNotFoundError(session_id)
