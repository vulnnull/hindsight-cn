"""Request and response shapes of the sessions API."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, field_validator

MessageRole = Literal["user", "assistant", "tool", "system"]

MAX_MESSAGES_PER_APPEND = 500
MAX_EVENT_TEXT = 100_000


class ToolCallFunction(BaseModel):
    # Its own title: the Rust client names types by title, and "Name" was already a bank-search
    # trace's enum, so the CLI rejected every tool name ("unknown variant `edit_file`").
    name: str = Field(max_length=256, title="ToolName")
    arguments: str | dict[str, Any] = Field(
        description="The tool's arguments: a JSON object, or the JSON string OpenAI sends."
    )


class ToolCall(BaseModel):
    id: str = Field(min_length=1, max_length=256, description="Matched by the `tool` message that answers it.")
    type: Literal["function"] = "function"
    function: ToolCallFunction


class ModelCall(BaseModel):
    """The model call that wrote an assistant message, as the client's transcript records it. One call
    can be several messages (its text, then each tool call): they share its ``id`` and its usage, which
    is counted once."""

    model_config = {"title": "SessionModelCall"}

    id: str | None = Field(default=None, max_length=256, description="The call's id, shared by its messages.")
    model: str | None = Field(default=None, max_length=256)
    input_tokens: int = Field(default=0, ge=0, description="Prompt tokens not read from the cache.")
    output_tokens: int = Field(default=0, ge=0)
    cache_read_tokens: int = Field(default=0, ge=0, description="Prompt tokens read from the cache.")
    cache_write_tokens: int = Field(default=0, ge=0, description="Prompt tokens written to the cache.")


class ContentPart(BaseModel):
    """A part of a message's content, as in the OpenAI format. Only text parts are read."""

    type: str
    text: str | None = None


class SessionMessage(BaseModel):
    """One message of the conversation, in the OpenAI chat format most agents already keep, plus the
    client's own `id`. Unknown keys (a name, reasoning, ...) are ignored, so a client can send the
    messages it already has as they are."""

    id: str = Field(
        min_length=1,
        max_length=256,
        description="The client's id for this message, unique in the session. Sending it again is a no-op: "
        "an append that is retried after a lost response stores nothing twice.",
    )
    role: MessageRole
    content: str | list[ContentPart] | None = Field(
        default=None, description="What was said: a string, or a list of parts whose text parts are read."
    )
    tool_calls: list[ToolCall] | None = Field(default=None, description="The tools an assistant message calls.")
    tool_call_id: str | None = Field(
        default=None, max_length=256, description="On a `tool` message: the call it answers."
    )
    is_error: bool = Field(default=False, description="On a `tool` message: the tool failed.")
    model_call: ModelCall | None = Field(
        default=None, description="On an `assistant` message: the model call that wrote it, with its token usage."
    )
    timestamp: datetime | None = Field(
        default=None,
        description="When it was said, by the client's clock. Without it the turn is stamped when the server "
        "received it: a client that sends a tool call and its output in one append would show the tool as "
        "taking no time. A time after the server's own is taken as the server's.",
    )

    @field_validator("timestamp")
    @classmethod
    def _aware(cls, v: datetime | None) -> datetime | None:
        return v.replace(tzinfo=timezone.utc) if v is not None and v.tzinfo is None else v


class SessionOptions(BaseModel):
    """How the session is set up. Applied when an append creates the session; later appends that
    carry options update the fields they set."""

    document_id: str | None = Field(
        default=None,
        max_length=512,
        description="The document the conversation is saved into. Defaults to `session:<session_id>`. "
        "Fixed once the session exists.",
    )
    document: bool | None = Field(
        default=None,
        description="Save the conversation into its document, where memories are extracted from it: every few "
        "turns (the server's `HINDSIGHT_API_SESSION_SAVE_EVERY_TURNS`, 10 by default) and when the session goes "
        "idle. The bank's `session_document` when unset (on by default).",
    )
    thoughts: bool | None = Field(
        default=None,
        description="Hindsight follows the session live and may send thoughts back when memory records a decision "
        "the work goes against. Works without `document`: it reads the bank's memories, not this session's. The "
        "bank's `session_thoughts` when unset (off by default).",
    )
    drop_saved_turns: bool | None = Field(
        default=None,
        description="Delete the session's turns once they are saved into the document, for a client that only "
        "wants the memories. The bank's `session_drop_saved_turns` when unset (off by default).",
    )
    index_tool_output: bool | None = Field(
        default=None,
        description="Make tool outputs searchable. Off, they are still stored and read back, only not searched. "
        "The bank's `session_index_tool_output` when unset (on by default).",
    )
    tags: list[str] | None = Field(default=None, description="Tags the saved document gets.")
    context: str | None = Field(
        default=None,
        max_length=2000,
        description="How extraction should read the saved conversation (who is speaking). A generic "
        "user/assistant description by default.",
    )
    strategy: str | None = Field(default=None, max_length=256, description="The retain strategy saves use.")
    observation_scopes: Literal["per_tag", "combined", "all_combinations", "shared"] | list[list[str]] | None = Field(
        default=None,
        description="How observations built from the saved conversation are scoped, as on retain. The bank's "
        "default when unset.",
    )
    metadata: dict[str, str] | None = Field(
        default=None,
        description="Free-form labels, merged across appends and copied onto the saved document. "
        "`harness` names the client (e.g. `claude-code`): the UI shows its logo.",
    )


class FileChange(BaseModel):
    """One file the work changed, by name and size of change: never its code."""

    path: str = Field(min_length=1, max_length=1024)
    added: int = Field(default=0, ge=0, description="Lines added.")
    removed: int = Field(default=0, ge=0, description="Lines removed.")


class SessionState(BaseModel):
    files: list[FileChange] | None = Field(
        default=None,
        max_length=500,
        description="For a coding agent: the files it changed so far, with lines added and removed (as "
        "`git diff --numstat` prints them). Names and counts only, no code: a check reads which files the "
        "work touches.",
    )
    thought_query: str | None = Field(
        default=None,
        max_length=1000,
        description="What the client wants memory to look for, added to the watcher's own question at every "
        "check from now on (e.g. a harness's rules, or what the agent is about to do). The latest one sent is "
        "kept; an empty string clears it.",
    )


class SessionAppendRequest(BaseModel):
    messages: list[SessionMessage] = Field(default_factory=list, max_length=MAX_MESSAGES_PER_APPEND)
    state: SessionState | None = Field(
        default=None,
        description="What the work looks like after these messages, said by no one. Never saved into memory.",
    )
    turn_end: bool = Field(
        default=False,
        description="The assistant finished its turn after these messages: the turn is saved into memory "
        "(with `document` on). Sent again with nothing new in between, it is the same turn end.",
    )
    acked_thought: int | None = Field(
        default=None,
        ge=0,
        description="The `seq` of the last thought this client delivered. The response carries the thoughts after "
        "it. Omit it to get every thought the session has not had acknowledged.",
    )
    session: SessionOptions | None = None


class SessionThoughtSource(BaseModel):
    """Where a thought comes from, so the agent can check it before acting on it."""

    document_id: str
    quote: str = Field(default="", description="The source's own sentence closest to the thought, verbatim.")
    mentioned_at: datetime | None = None


class SessionThought(BaseModel):
    """A thought for the agent."""

    seq: int = Field(
        description="Its position among the session's thoughts: acknowledge it by sending it back as `acked_thought`."
    )
    number: int = Field(
        description="Its number in the bank: what the agent is shown and names in its reply, and what "
        "finds the session again."
    )
    text: str
    source: SessionThoughtSource | None = None


class SessionAppendResponse(BaseModel):
    thoughts: list[SessionThought] = Field(description="Thoughts after `acked_thought`, oldest first.")
    checking: bool = Field(description="A check is queued or running: another thought may still come.")


class SessionSettings(BaseModel):
    """What a session keeps of its options (the `settings` column): the bank's defaults when it was
    created, later appends' options and PATCHes merged over it."""

    document: bool = True
    thoughts: bool = False
    drop_saved_turns: bool = False
    index_tool_output: bool = True
    tags: list[str] | None = None
    context: str | None = None
    strategy: str | None = None
    observation_scopes: Literal["per_tag", "combined", "all_combinations", "shared"] | list[list[str]] | None = None


class SessionSummary(BaseModel):
    session_id: str
    document_id: str
    settings: SessionSettings = Field(
        description="Its flags: `document` (saved into its document), `thoughts` (Hindsight follows it and may "
        "send thoughts back), `drop_saved_turns`, `index_tool_output`, and how its saves are retained."
    )
    message_count: int = Field(description="Messages the client sent.")
    checked_count: int = Field(description="Moments the watcher checked against memory.")
    thought_count: int = Field(description="Thoughts Hindsight sent the agent.")
    verdicts: dict[str, int] = Field(
        default_factory=dict,
        description="The agent's answer about each thought, counted once per thought, by verdict: `used` "
        "(`**Thanks to Hindsight thought #N**`), `known`, `all_clear` and `outdated` (`Hindsight thought #N — "
        "...; already had it / all clear / outdated: ...`).",
    )
    turn_count: int = Field(description="Turns the session has stored, by `seq`: the last turn's `seq`.")
    saved_turn_count: int = Field(
        description="Turns saved into its document so far: the last saved turn's `seq` (turns, not document lines)."
    )
    unsaved_turn_count: int = Field(description="Turns after the last saved one, waiting for the next save.")
    acked_thought: int = Field(description="The `seq` of the last thought the client delivered.")
    checking: bool
    created_at: datetime
    last_event_at: datetime | None = Field(default=None, description="When the client last sent something.")
    metadata: dict[str, Any] = Field(default_factory=dict)


class SessionTotals(BaseModel):
    """What every session the list matches (not only this page) adds up to."""

    thought_count: int = Field(description="Thoughts sent to the agent.")
    verdicts: dict[str, int] = Field(
        default_factory=dict,
        description="How the agent answered them: `used`, `known` (already had it), `all_clear`, `outdated`.",
    )


class SessionListResponse(BaseModel):
    items: list[SessionSummary]
    total: int
    limit: int
    offset: int
    totals: SessionTotals


class SavedTurn(BaseModel):
    """One line of the transcript a save writes into the session's document."""

    role: str
    content: str
    timestamp: str


Verdict = Literal["used", "known", "all_clear", "outdated"]


class ThoughtFeedback(BaseModel):
    """What the agent said a thought did for its work, read from the line it writes about it."""

    verdict: Verdict = Field(
        description="used: it changed the work; known: right and on the work, but the agent already had "
        "it; all_clear: it does not apply, or only repeats what the agent did or said; outdated: its source "
        "does not say it, or it no longer holds"
    )
    reason: str = Field(default="", description="The agent's own words: what it did, or why not")


class TraceStep(BaseModel):
    """One step reflect took for the check: a search it ran, or a model call and what it decided."""

    kind: str = Field(description="search, or the model call's scope (e.g. round_query, final).")
    ms: int
    detail: str = Field(default="", description="For a search: its query and how many memories it found.")
    input_tokens: int | None = Field(
        default=None,
        description="For an LLM call: the input tokens it billed. Null for a search, a decision-model call or "
        "a failed turn: their usage is on the check's llm_requests rows (trace_id).",
    )
    output_tokens: int | None = Field(
        default=None,
        description="For an LLM call: the output tokens it billed. Null for a search, a decision-model call or "
        "a failed turn.",
    )


class TraceMemory(BaseModel):
    id: str
    text: str


class ThoughtTrace(BaseModel):
    """How the server made a thought, step by step. Kept for thoughts only: they are few."""

    question: str = Field(description="The question reflect was asked.")
    context: str = Field(description="What reflect was told about the work, as sent (cut at 4000 characters).")
    steps: list[TraceStep] = Field(description="Reflect's searches and model calls, in order.")
    memories: list[TraceMemory] = Field(description="The memories the thought was written from.")
    answer: str = Field(description="What reflect wrote, before the thought went out.")
    quote_score: float | None = Field(default=None, description="How well the source sentence matches the thought.")
    reflect_ms: int
    trace_id: str | None = Field(
        default=None,
        description="The check's run: GET .../llm-requests?trace_id=<this> lists every model call it made "
        "(prompt, reply, tokens, duration), when the server records them (HINDSIGHT_API_LLM_TRACE_ENABLED). "
        "Kept for a check that failed or timed out too; null on traces written before it was kept.",
    )


class ThoughtLog(BaseModel):
    """A thought as the session keeps it (the ``thought`` column of its moment's row)."""

    seq: int = Field(description="Its position among the session's thoughts, from 1.")
    number: int = Field(description="Its number in the bank.")
    text: str
    trigger: str = Field(
        description="What it answered: request (a user's request) or work (a batch of the agent's work)."
    )
    moment: str = Field(default="", description="The moment the check judged, in short (never code).")
    turn_seq: int | None = Field(default=None, description="The `seq` of the turn that made the moment it judged.")
    from_seq: int | None = Field(
        default=None, description="The `seq` of the moment's first turn: a batch of work spans `from_seq`..`turn_seq`."
    )
    memory_ids: list[str]
    source: SessionThoughtSource | None = None
    trace: ThoughtTrace | None = None
    created_at: datetime
    delivered_at: datetime | None = Field(default=None, description="When it first went back to the client.")
    # Set once the agent writes its line about the thought (see sessions.service.thought_feedback).
    feedback: ThoughtFeedback | None = None


class MomentRecord(BaseModel):
    """One moment the watcher saw, as the session keeps its latest ones (``recent_moments``): checked or
    not, and how it ended. Enough to see why a moment got a thought or not, never what memory said."""

    at: datetime = Field(description="When it ended: the check's answer, or when the moment was set aside.")
    seen_at: datetime | None = Field(default=None, description="When the watcher saw the moment.")
    started_at: datetime | None = Field(default=None, description="When the check began (after the settle wait).")
    trigger: str
    moment: str = Field(description="The moment in short: the request or command, or the file an edit touched.")
    turn_seq: int | None = Field(default=None, description="The `seq` of the turn that made the moment.")
    from_seq: int | None = Field(
        default=None, description="The `seq` of the moment's first turn: a batch of work spans `from_seq`..`turn_seq`."
    )
    outcome: str = Field(
        description="thought, silent, repeat (already sent, or built from this session's own turns), error, `skipped: <why>` (taken but not checked), or "
        "`not checked: <why>` (set aside before a check: replaced by a newer moment, or the turn ended first)."
    )
    ms: int | None = Field(default=None, description="How long the check took.")
    thought_number: int | None = None
    repeat_reason: Literal["same_words", "same_memories", "own_session", "set_aside", "recent"] | None = Field(
        default=None,
        description="Why a `repeat` was not sent: the same words, only memories an earlier thought used, a "
        "memory built only from this session's own turns, or the same claim, reworded, as a thought the agent "
        "set aside or called outdated, or as one sent in the last 10 minutes.",
    )
    repeat_of: int | None = Field(default=None, description="The number of the thought a `repeat` repeated.")
    thought: str | None = Field(default=None, description="What a `repeat` would have said: it is not in `thoughts`.")
    trace: ThoughtTrace | None = Field(
        default=None,
        description="For a check that sent no thought (silent, a repeat, an error): what it asked, searched and "
        "answered. A sent thought keeps its trace with the thought.",
    )
    steps: int | None = Field(default=None, description="How many steps the moment holds: 1 for a request.")


class SessionDetail(SessionSummary):
    """One session: its summary, what the agent is working on, and every thought with the agent's verdict."""

    request: str = Field(default="", description="The user's latest request, as the watcher reads it.")
    turn_open: bool = Field(
        default=False,
        description="The agent is mid-turn: messages came after the last turn end. A client that stopped "
        "mid-turn (crashed) leaves it open; read it with `last_event_at`.",
    )
    files: list[FileChange] = Field(default_factory=list, description="The files the work changed so far.")
    outcomes: dict[str, int] = Field(
        default_factory=dict,
        description="How the moments ended, by outcome: `thought` (sent), `silent` (memory had nothing), `repeat` "
        "(held back), `error`, `skipped: <why>` and `not checked: <why>`.",
    )
    thoughts: list[ThoughtLog] = Field(description="Oldest first.")
    recent_moments: list[MomentRecord] = Field(description="The latest moments, oldest first.")
    turns_since_save: int = Field(description="Turns ended since the last save.")
    save_every_turns: int = Field(description="The save comes once this many turns have ended (with `document`).")


class SessionUpdateRequest(BaseModel):
    """The session's flags to change; the ones left out stay as they are."""

    document: bool | None = None
    thoughts: bool | None = None
    drop_saved_turns: bool | None = None
    index_tool_output: bool | None = None


# Each turn type names its role as a required one-value enum, not a defaulted const: the generated
# Python client tells the three apart by validating `role`, and it skips a const (every turn matched
# all three types, and reading turns failed with "multiple matches").
class _TurnBase(BaseModel):
    seq: int = Field(description="Its position in the session, from 1.")
    id: str = Field(description="The client's id for the message.")
    at: datetime = Field(description="When the server received it.")
    content: str = Field(default="", description="What was said, or the tool's output.")


class UserTurn(_TurnBase):
    role: Literal["user"] = Field(json_schema_extra={"enum": ["user"]})


class AssistantTurn(_TurnBase):
    role: Literal["assistant"] = Field(json_schema_extra={"enum": ["assistant"]})
    tool_calls: list[ToolCall] = Field(default_factory=list)
    model_call: ModelCall | None = Field(
        default=None, description="The model call that wrote it, when the client said."
    )


class ToolTurn(_TurnBase):
    role: Literal["tool"] = Field(json_schema_extra={"enum": ["tool"]})
    tool_call_id: str = Field(default="", description="The call it answers.")
    is_error: bool = False


SessionTurn = Annotated[UserTurn | AssistantTurn | ToolTurn, Field(discriminator="role")]


class SessionTurnsResponse(BaseModel):
    """A page of the session's turns, in `seq` order."""

    items: list[SessionTurn]
    more: bool = Field(description="More turns follow in the range: read on from the last `seq` + 1.")


class SessionSearchHit(BaseModel):
    session_id: str
    seq: int = Field(description="The turn's `seq`: read the turns around it.")
    role: Literal["user", "assistant", "tool"]
    at: datetime
    snippet: str = Field(description="The words around the match.")
    score: float = Field(description="Higher is better; comparable within one search only.")


class TurnCount(BaseModel):
    at: datetime = Field(description="The bucket's start (UTC).")
    count: int = Field(description="Turns said in the bucket.")


class ThoughtCount(BaseModel):
    at: datetime = Field(description="The bucket's start (UTC).")
    verdict: Verdict | None = Field(description="What the agent said of these thoughts; null until it answers.")
    count: int = Field(description="Thoughts written in the bucket with this verdict.")


class SessionActivity(BaseModel):
    """When things happened, counted per time bucket, for a chart of the bank's (or one session's) days.
    Only buckets with something in them are listed, so the size follows the activity, not the range."""

    bucket_minutes: int = Field(description="Each bucket's length.")
    turns: list[TurnCount] = Field(
        description="Turns per bucket (only the asked role's, by default the user's prompts), oldest first."
    )
    thoughts: list[ThoughtCount] = Field(description="Thoughts per bucket and verdict, oldest first.")


class SessionSearchResponse(BaseModel):
    hits: list[SessionSearchHit] = Field(description="Best first.")
    more: bool = Field(description="More turns matched than `limit`.")
