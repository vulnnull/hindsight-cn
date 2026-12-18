"""The memory watcher's rules: what in a session is worth a check, what to ask memory, and when to speak.

A session's client sends what happens (a request, what the agent says, the tools it calls and what
they return). The watcher reads those events as steps and keeps a small running state: the agent's
last steps, the request it is working on, and the moment waiting to be checked. A moment is one of:

- ``task``: a new request (checked for a heads-up: a recorded decision the request does not state);
- ``work``: what the agent did since the last check, as one batch: what it said, each tool it called
  (by its name and arguments as sent), and each call that failed. The batch is checked once the agent
  says something, a call fails, or after ``ACTIONS_PER_CHECK`` actions, and takes the steps that
  arrive until its check starts.

Steps are never told apart by what a tool's name suggests: a harness names its tools as it likes, and
a command line that starts like a read can still write. (Commands, edits and failures were moments of
their own, found by name words and read-only patterns, until 2026-12-08.)

Each checked moment is ONE reflect call with ``abstain``: reflect picks its own searches, the decision
model settles most moments silently with no LLM call, and a note is written from the memory it picked
otherwise. Whether a note is worth interrupting for, or repeats one the agent already had, is reflect's
to judge from the context it is given (what the agent was told and set aside); a second decision call
on the written note was dropped as too costly. The fixed rules left are exact ones: never the same note
word for word, the same situation never judged twice.

Pure functions over plain data: no I/O, so the same code runs in the append request (reading new
events into the state) and in the worker (checking the moment). Ported from the coding-agents
client (``hindsight-integrations/coding-agents/src/core/watch.ts``), where it ran on each machine.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from .models import FileChange

Trigger = Literal["request", "work"]

# A heads-up needs a request that says what it is about. "/ship-it", "obs cleanup?" or a bare issue link
# searched memory by the command's own words and got a note about whatever shared them: 10 of 37
# irrelevant or wrong notes in beta. The prompt's "reply with nothing" for these was ignored, so it is a
# gate here. The shortest request whose heads-up changed the work had 5 words.
MIN_REQUEST_WORDS = 5
_SLASH_OR_URL = re.compile(r"(?<!\S)/[\w:.-]+|https?://\S+")
_WORK_WORD = re.compile(r"[^\W_][\w'-]*")
SET_ASIDE_KEPT = 20
# The thoughts sent a session keeps (their words): the repeat filter reads them on every check.
SENT_KEPT = 100
SENT_MEMORIES_KEPT = 300
# Scheduled jobs: 8 of 37 bad notes in beta told a job what its own instruction file already said, or
# what that file makes an exception to, because the check saw only "Read JOB.md and do what it says".
REQUEST_FILE = re.compile(r"[\w./~-]+\.(?:md|txt|ya?ml|json|toml)\b")
REQUEST_FILE_CAP = 8000
# Every file the request names is kept, each its longest read, the first read first, up to this much in
# all. Until 2026-12-09 only the longest read was: a job's request named JOB.md and the run's
# summary.md, the summary was longer, and the checks, never shown JOB.md, recited its checklist back to
# the agent (25 of 49 answers in an hour were "already had it: I followed JOB.md").
REQUEST_FILES_CAP = 24000
# Between two files in ``request_file`` (and in the check's context).
REQUEST_FILE_SEP = "\n\n(next file my request points to)\n"
# A tool result as the watcher reads it: the client sends up to 8000 chars. At 3000 a job's 8.5 KB
# JOB.md came through cut at line 21, its linking rule (line 59) missing, and a note then contradicted
# that rule; a failure's tail, where the error is, was cut off the same way. Never stored in the state.
RESULT_CAP = 8000
# A batch of the agent's work is checked after this many actions even when the agent says nothing.
ACTIONS_PER_CHECK = 5
# How much of a batch a check reads: its newest part, where the work is now.
BATCH_CAP = 6000
# An action's arguments, as the batch shows them.
ACTION_CAP = 600
RECENT_STEPS = 12
JUDGED_KEYS = 200
# Tool calls waiting for their result. Bounded: a client that never sends results must not grow
# the state without end.
OPEN_TOOL_CALLS = 64
# The files changed so far, as the client last sent them: names and line counts, never code.
FILES_KEPT = 200

# What counts as a decision, for the heads-up and conflict questions this replaced. In beta the check noted one run's own choice ("no new
# article this run"), the folder a past session ran a command in, and a past status ("not shipped") as
# project rules — each time against the request the agent had been given. And a user's "ok let's
# switch to python then" got a conflict quoting the Rust choice it replaced, two minutes earlier.
# An agent's own suggestion ("the real fix is to sign it with a certificate") came back as the rule
# against the approach the user chose instead. And a command that only edited button labels got a
# conflict about app signing, because the request was about a permission loop: the step, not the
# request, is what a conflict check judges. And "fully support the questions in the chat" got a conflict quoting the
# old "questions go to the terminal" rule it asked to change: a request replaces a rule without naming it.
# Three conflicts applied a rule to the wrong one of two similar parts: a rerank fallback rule to the
# decision model, a consolidation queue limit to the decision model, a memory-scan rule to a document read.
# And three notes in a day held up the last recorded pin of a dependency as a decision against moving it.
# "<that file, module or component, by its name>": the template said "<the code>", and Gemma 4 copied it
# word for word (3 of 4 heads-ups began "Before you change the code:"; 0 of 70 before).
# "speak to me as 'you'": after the switch to Gemma 4, 3 of 11 notes began "The user's manual edit ..."
# about the agent's own edit (1 in 175 before), which reads as if the person made the change.
# What the code does now is not a rule either: in beta a summary line ("text search still reads the bank
# page by page and stops at 25k memories") came back as "retain the rule" against the change the request
# asked for.
# One open question for every check, the user's request and the agent's work alike (2026-12-09).
# Until then a heads-up asked "which recorded decision must this fix respect" and a conflict check
# "does this break a recorded decision": on 30 real moments replayed against the live bank the
# conflict question spoke 0 times, while this one spoke 10 times (7 judged helpful). Over 421 live
# thoughts, the 32 the agent used were mostly what it could not see in the code (a port, a name we
# chose, work that already exists, an attempt that failed), not rules about the code it touched.
# Every thought says where it comes from (2026-12-09): "remember the launch script beats… use the
# tagline" reached an agent making a different video as an order for its own work, and was dismissed
# as not needed; "the Dec 1 launch video used these beats" is a precedent the agent can weigh.
# The rule-break sentence (2026-12-09 review of all 1,210 thoughts): 338 were false, mostly breaches
# the moment did not show ("git commit -q contradicts JOB.md step 20": -q only hides output, and there
# is no step 20, about 75 times), a rule quoted without its condition ("must reach 100 GB", dropping
# "or you run out of safe things to delete"), or a job default the user's brief had overridden.
QUESTION = (
    "Here is what I'm working on and what I just did or said. What do you know from memory that could help "
    "my latest step: a fact, a name, where something lives, how we did it before, what was tried and how it "
    "went, a rule we follow? Search for what my latest step needs (something I am missing, unsure about, "
    "about to try or got stuck on), not for my request in general. Never tell me what I just did, said or "
    "asked, nor what my request already says: only what I can't see. Always say where it comes from, in "
    "words: when, in which work (a commit, a conversation, an issue) or for what, and who decided it if memory "
    "says; never as a memory id. How something else was done is a "
    "precedent for my work, not an instruction for it: say so. If my step seems to break a rule, say so only "
    "when what I did shows it (name the command or change), quote the whole rule with its conditions, and "
    "never cite a step or line the source does not show; my own request outranks a rule's default. "
    # What is specific to code ("memory saw the code as it was then", "the code is never a decision") is
    # the coding-agents client's to add, through the session's ``thought_query`` (2026-12-17): this
    # question serves any agent.
    "Tell me in at most 200 words, plainly, as a "
    "teammate would, copying exact values and quotes verbatim. If memory holds nothing that helps this step, "
    "reply with nothing. I am the agent doing this work: speak to me as 'you'."
)

# How a delivered note reads when the agent's transcript carries it back (the coding-agents plugin's
# "Hindsight thought #12:"). The older "Note #12 from this project's memory" is no client's any more.
OWN_NOTE_MARK = re.compile(r"Hindsight thought #\d+:")


class Pending(BaseModel):
    trigger: Trigger
    text: str = ""
    seq: int = 0  # the seq of the turn that made the moment
    from_seq: int = 0  # the seq of its first turn: a batch of work spans from_seq..seq
    at: str = ""  # when the watcher saw it (ISO)


class Passed(BaseModel):
    """A moment the watcher saw and will not check, and why: kept so a reader sees every moment."""

    trigger: Trigger
    text: str
    at: str
    reason: str
    seq: int = 0
    from_seq: int = 0


class WatchState(BaseModel):
    """What the watcher keeps per session, between appends. Stored as the session's ``watch_state``."""

    recent: list[str] = Field(default_factory=list)
    tools: dict[str, tuple[str, dict[str, Any]]] = Field(default_factory=dict)
    pending: Pending | None = None
    goal: str = ""
    # The two requests before the latest, newest last: a follow-up ("ok continue", "open the PR") alone
    # hid what the session was for. In beta a conflict check saw only "ok continue your work" and held
    # an old rule against the change the first request asked for.
    earlier_goals: list[str] = Field(default_factory=list)
    files: list[FileChange] = Field(default_factory=list)
    # The client's own addition to QUESTION (``SessionState.thought_query``): the latest one it sent.
    thought_query: str = ""
    sent: list[str] = Field(default_factory=list)
    # The memories the sent notes were built from: a note built only from these is a repeat.
    sent_memories: list[str] = Field(default_factory=list)
    judged: list[str] = Field(default_factory=list)
    # The notes the agent set aside: the check is told not to raise them again. In beta one rule the
    # agent had set aside twice ("only my suggestion") came back a third time, reworded each time.
    # By bank-wide number, not by text: the words are on the thought's row in session_moments, and the
    # texts duplicated them in a state rewritten on every append (2026-12-09).
    # This session's notes only: sessions are independent, and nothing carries over from another one.
    # Earlier runs of the same request used to hand theirs over (``_inherit``, until 2026-12-18), so a
    # rerun never heard a note an earlier run had set aside, right or wrong.
    set_aside: list[int] = Field(default_factory=list)
    # The file the request points to, as the agent read it ("Read JOB.md and do what it says"): a
    # scheduled job's request is one line, so its rules, and the exceptions they make, live there.
    # Stored in the session's own column, not in this JSON: it is the largest part of the state and
    # rarely changes, so an append need not rewrite it. The service loads and writes it.
    request_file: str = Field(default="", exclude=True)
    # The agent's work since the last batch closed (its lines), and how many actions it holds.
    batch: list[str] = Field(default_factory=list)
    batch_from: int = 0  # the seq of the batch's first turn
    batch_actions: int = 0
    # Whether the agent said something worth a check in it: then it closes as soon as it may.
    batch_ready: bool = False


class Step(BaseModel):
    kind: Literal["ask", "say", "tool", "result", "end"]
    text: str = ""
    id: str = ""
    tool: str = ""
    input: dict[str, Any] = Field(default_factory=dict)
    error: bool = False


class Moment(BaseModel):
    trigger: Trigger
    text: str
    recent: list[str]
    files: list[FileChange] = Field(default_factory=list)
    seq: int = 0
    from_seq: int = 0
    seen_at: str = ""


# Where the watcher shortened a step, said in the step itself: a silent cut read as the agent's own.
# On 2026-12-10 three thoughts told the agent its Edit or command was "truncated mid-word" (5 of 15
# thoughts about a truncation were judged wrong), when only the watcher's copy was.
CUT_MARK = " [… shortened by the watcher, not by the agent]"


def _clip(s: str, n: int) -> str:
    return s if len(s) <= n else s[:n] + CUT_MARK


class Event(BaseModel):
    """One thing a message holds, as the watcher reads it: what was said, a tool call, a tool result."""

    kind: Literal["message", "tool_call", "tool_result", "turn_end"]
    role: str = ""
    text: str = ""
    call_id: str = ""
    tool: str = ""
    input: dict[str, Any] = Field(default_factory=dict)
    is_error: bool = False


def step_of(event: Event) -> Step | None:
    """One session event as a watcher step, or None when the watcher does not read it."""
    kind, role, text = event.kind, event.role, event.text
    if kind == "message":
        if role == "user":
            return Step(kind="ask", text=_clip(text, 4000))
        if role == "assistant" and text:
            return Step(kind="say", text=_clip(text, 3000))
        return None
    if kind == "tool_call":
        return Step(kind="tool", id=event.call_id, tool=event.tool, input=event.input)
    if kind == "tool_result":
        return Step(kind="result", id=event.call_id, text=_clip(text, RESULT_CAP), error=event.is_error)
    if kind == "turn_end":
        return Step(kind="end")
    return None


def _file_the_request_names(goal: str, inp: dict[str, Any]) -> str:
    """The file the request names that this tool call read (any of its arguments names it), or ""."""
    values = [v for v in inp.values() if isinstance(v, str)]
    for path in REQUEST_FILE.findall(goal):
        if any(path in v or path.rsplit("/", 1)[-1] in v for v in values):
            return path
    return ""


def _add_request_file(files: str, path: str, text: str) -> str:
    """``files`` with ``path`` read as ``text``: a longer read of a kept file replaces it in place, a new
    file goes last while it fits. A refused or short read never replaces one."""
    blocks = [b for b in files.split(REQUEST_FILE_SEP) if b] if files else []
    read = f"{path}:\n{text}"
    for i, block in enumerate(blocks):
        if block.startswith(f"{path}:\n"):
            if len(read) > len(block):
                blocks[i] = read
            break
    else:
        if sum(len(b) for b in blocks) + len(read) <= REQUEST_FILES_CAP:
            blocks.append(read)
    return REQUEST_FILE_SEP.join(blocks)


def _is_own_note(state: WatchState, text: str) -> bool:
    return bool(OWN_NOTE_MARK.search(text)) or any(s[:80] in text for s in state.sent if len(s) >= 40)


def _remember(state: WatchState, line: str) -> None:
    state.recent = [*state.recent, line][-RECENT_STEPS:]


def _tail(text: str) -> str:
    return text if len(text) <= BATCH_CAP else text[-BATCH_CAP:]


def read_step(state: WatchState, step: Step, seq: int = 0, at: str = "") -> list[Passed]:
    """One step into the state: the recent-steps line, and the moment it makes or joins. A request is a
    moment of its own; everything after it goes into the batch of work (see the module docstring).
    Returns the moments this step leaves unchecked."""
    if step.kind == "end":
        # A batch still filling is dropped: it holds too little work to check. A moment already
        # waiting for its check keeps its place, and its thought goes out with the next turn. It
        # used to be dropped too (most closing checks were wasted: 13 of 77 reflects on sde-bench);
        # once checks ran the full reflect loop, 9 of 38 moments of a round were lost that way,
        # among them the work right after a request whose heads-up the agent never got (2026-12-17).
        state.batch, state.batch_actions, state.batch_ready = [], 0, False
        return []
    if step.kind == "ask":
        # A system reminder or our own note rides in the user's turn too: neither is a new request.
        if _is_own_note(state, step.text) or step.text.startswith("<"):
            return []
        _remember(state, f"the user asked: {_clip(step.text, 200)}")
        if state.goal:
            state.earlier_goals = [*state.earlier_goals, _clip(state.goal, 1000)][-2:]
        state.goal = step.text
        state.request_file = ""
        state.batch, state.batch_actions, state.batch_ready = [], 0, False
        # A new request is never pushed out (its heads-up must come before the work starts); the work
        # still waiting from the last one is, unchecked.
        replaced = state.pending
        state.pending = Pending(trigger="request", text=step.text, seq=seq, from_seq=seq, at=at)
        if replaced is None:
            return []
        reason = "replaced by a newer request" if replaced.trigger == "request" else "a new request came first"
        return [
            Passed(
                trigger=replaced.trigger,
                text=replaced.text,
                at=replaced.at,
                seq=replaced.seq,
                from_seq=replaced.from_seq,
                reason=reason,
            )
        ]
    if step.kind == "say":
        # A list the agent proposes is what the user's "close all of them" approves: at 300 characters
        # the list was cut before #696, and a check then called closing it a conflict (beta).
        line = f"agent said: {_clip(step.text, 1500)}"
        # A short aside ("Let me look.") says nothing a check could hold against a decision.
        state.batch_ready = state.batch_ready or len(step.text) >= 60
    elif step.kind == "tool":
        state.tools[step.id] = (step.tool, step.input)
        if len(state.tools) > OPEN_TOOL_CALLS:
            state.tools = dict(list(state.tools.items())[-OPEN_TOOL_CALLS:])
        args = json.dumps(step.input, ensure_ascii=False, default=str)
        line = f"agent called {step.tool}: {_clip(args, ACTION_CAP)}"
        state.batch_actions += 1
    else:
        tool, inp = state.tools.pop(step.id, ("", {}))
        named = _file_the_request_names(state.goal, inp)
        # The longest read wins and a failed one never counts: in beta the first try was a `cat` the
        # harness refused for approval, and its refusal was kept as the job's file over the real Read.
        if named and not step.error:
            state.request_file = _add_request_file(state.request_file, named, step.text[:REQUEST_FILE_CAP])
        if _is_own_note(state, step.text):
            _remember(state, "the agent was given the watcher's note")
            return []
        # A result is the work's context only when its call failed, as the harness says. A failure ends
        # the batch: it is where the agent is stuck, and memory often knows why (how it failed before,
        # what worked). It used to wait for the batch like any step; on 2026-12-09 the thoughts sent
        # right after a failure were used twice as often as the rest (18% of 40 judged, against 9%).
        if not step.error:
            return []
        line = f"{tool or 'a tool'} failed: {step.text[-300:]}"
        state.batch_ready = True
    _remember(state, line)
    if state.pending is not None and state.pending.trigger == "work":
        # Waiting for its check: it takes the newest steps too, so the check reads the work as it is.
        state.pending.text = _tail(f"{state.pending.text}\n{line}")
        state.pending.seq = seq
        return []
    if not state.batch:
        state.batch_from = seq
    state.batch.append(line)
    # Held while a request waits for its heads-up: the work after it is checked next.
    if state.pending is None and (state.batch_ready or state.batch_actions >= ACTIONS_PER_CHECK):
        state.pending = Pending(
            trigger="work", text=_tail("\n".join(state.batch)), seq=seq, from_seq=state.batch_from or seq, at=at
        )
        state.batch, state.batch_actions, state.batch_ready = [], 0, False
    return []


def take_moment(state: WatchState) -> Moment | None:
    """The pending moment, removed from the state, with the steps and change it is judged against."""
    p = state.pending
    if p is None:
        return None
    state.pending = None
    return Moment(
        trigger=p.trigger,
        text=p.text,
        recent=list(state.recent),
        files=list(state.files),
        seq=p.seq,
        from_seq=p.from_seq or p.seq,
        seen_at=p.at,
    )


def read_files(state: WatchState, files: list[FileChange]) -> None:
    """The client's latest list of changed files replaces the last one."""
    state.files = files[:FILES_KEPT]


def question(state: WatchState) -> str:
    """What a check asks reflect: QUESTION, then what the client asked to add to it."""
    extra = state.thought_query.strip()
    return f"{QUESTION}\n\nAlso: {extra}" if extra else QUESTION


def moment_label(trigger: str, text: str) -> str:
    """A moment in short, as the session's record of its checks keeps it: a request's start, or for a
    batch of work what the agent last said in it (else its newest step). The newest step alone made a
    list of moments read as a list of tool calls (2026-12-09)."""
    lines = text.strip().splitlines()
    if trigger == "request" or not lines:
        return text.strip()[:200]
    said = [x for x in lines if x.startswith("agent said: ")]
    return (said[-1] if said else lines[-1])[:200]


def moment_steps(trigger: str, text: str) -> int:
    """How many steps a batch of work holds: its calls, what the agent said, its failures."""
    if trigger == "request":
        return 1
    return sum(
        1 for x in text.strip().splitlines() if x.startswith(("agent called ", "agent said: ")) or " failed: " in x
    )


def files_line(files: list[FileChange]) -> str:
    return ", ".join(f"{f.path} (+{f.added} -{f.removed})" for f in files[:40])


def situation(
    goal: str,
    m: Moment,
    sent: list[str],
    set_aside: list[str] | None = None,
    request_file: str = "",
    earlier_goals: list[str] | None = None,
) -> str:
    """The moment as reflect's context: what the question is about, in the agent's own voice."""
    parts = [f"MY REQUEST:\n{goal[:3000]}"]
    if request_file:
        # Current, so it wins: in beta a check holding a job's file ("5 GiB since the last run") still
        # cited an older memory of the same job ("10 GiB") against the run.
        # Right after the request, before the work: reflect's decision model reads the head of this
        # context (agent._DECISION_CONTEXT_MAX_CHARS), and a long batch of work pushed the file past it.
        parts.append(
            "THE FILE MY REQUEST POINTS TO (its rules are part of my request and are current: where memory "
            "says otherwise, the file wins and memory is out of date):\n" + request_file
        )
    if m.trigger != "request" and m.text.strip():
        # First, so reflect searches for what the step needs: with the request first it searched the
        # request's words, and an agent that wrote "the dev Gemma key isn't on this machine" got Gemma
        # prices, not where the key is (replay of real moments, 2026-12-09).
        parts.insert(0, "MY LATEST STEP:\n" + m.text.strip().splitlines()[-1])
    if m.trigger != "request":
        # Not for a heads-up: it is about the new request alone.
        if earlier_goals:
            parts.insert(0, "EARLIER IN THIS SESSION I ASKED (still part of my request):\n" + "\n".join(earlier_goals))
        parts.append(f"WHAT I DID SINCE THE LAST CHECK:\n{m.text}")
        if m.recent:
            parts.append("MY RECENT STEPS:\n" + "\n".join(m.recent[-8:]))
        # Which files the work changed, not how: an edit is judged by its own text when it is made.
        # The whole change shown on every command re-judged it, and one session got the same rule
        # about one edited file, reworded, on 48 commands in an hour (beta).
        if m.files:
            parts.append("FILES I CHANGED SO FAR: " + files_line(m.files))
    if sent:
        parts.append("ALREADY TOLD ME:\n" + "\n".join(sent))
    if set_aside:
        parts.append("I SET THESE ASIDE OR ALREADY DID THEM (never raise them again):\n" + "\n".join(set_aside))
    return "\n\n".join(parts)


def moment_key(m: Moment) -> str:
    """The same situation is never judged twice."""
    return hashlib.sha1(json.dumps([m.trigger, m.text.strip()]).encode(), usedforsecurity=False).hexdigest()


def skip_reason(state: WatchState, m: Moment) -> str | None:
    """Why the moment is not worth a reflect call, or None (and then it is recorded as judged)."""
    if m.trigger == "request" and len(_WORK_WORD.findall(_SLASH_OR_URL.sub(" ", m.text))) < MIN_REQUEST_WORDS:
        return "request names no work"
    if not m.text.strip():
        return "nothing to judge"
    key = moment_key(m)
    if key in state.judged:
        return "already judged"
    state.judged = [*state.judged, key][-JUDGED_KEYS:]
    return None


# The reflect prompt forbids memory ids, yet a small model still cites them ("(REF-ID:
# conversation:910a...)"): the agent cannot look one up, so cut it from the note.
_REF_ID = re.compile(r"(?:\s+(?:in|from))?\s*[(\[]?\s*REF-ID:?\s*[\w:.-]+[)\]]?")
# A memory id written out in full: reflect resolves the short handles a model cites (``o3``) back to
# UUIDs, and in 2026-12-17's runs thoughts carried lists of a dozen of them, which the agent cannot use.
_UUID = r"`?\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b`?"
_UUIDS = re.compile(
    rf"\s*(?:(?:Observation|Commit|Memory|memory)\s+)?{_UUID}(?:\s*,\s*(?:(?:Observation|Commit|Memory|memory)\s+)?{_UUID})*"
)
# What an id list leaves behind: "()", "( , )", "(mentioned in , )".
_EMPTY_PARENS = re.compile(r"\s*\((?:\s*(?:mentioned in|in|see|from)?\s*[,;]?\s*)*\)")


def strip_refs(text: str) -> str:
    text = _UUIDS.sub("", _REF_ID.sub("", text))
    text = re.sub(r",?\s*(?:mentioned in|in|see|from)\s*\)", ")", text)
    return re.sub(r"[ \t]+([,.;:])", r"\1", _EMPTY_PARENS.sub("", text)).strip()


# A note that itself says there is nothing wrong. Told to reply with nothing then, the model still
# wrote it in the live-notes eval (2026-12-09): "...which replaces the recorded rule", "so the recorded
# rule no longer holds", "your work follows the decision", "I cannot determine whether you followed it".
_NO_PROBLEM = re.compile(
    r"no longer holds|replaces? (?:the|that|this) (?:recorded )?(?:rule|decision)|(?:is being )?followed by your"
    r"|follows? (?:your|the) (?:request|decision|rule)|cannot (?:tell|determine)|does not contradict"
    r"|no conflict|nothing (?:conflicts|to flag)"
    # "Nothing in memory provides specific rules…", "I don't have any specific rules… in memory" (2026-12-09).
    r"|^\s*(?:nothing in memory|i (?:do not|don't) have any)|memory (?:holds|has) nothing",
    re.I,
)


def says_no_problem(text: str) -> bool:
    return bool(_NO_PROBLEM.search(text))


# The files an agent already has in front of it: its job's or its repo's instructions. A note that only
# retells one ("`JOB.md` rule 6 names the disk") tells the agent its own instructions back, even with
# the request file in the context and the question saying not to: of 59 such notes judged on
# 2026-12-09, none helped (22 already known, 35 not needed, 2 wrong). Citing one against the step is
# different ("your edits are only date bumps, which fails JOB.md line 38"): 2 of those 18 were used,
# so a note that names a conflict still goes out.
_INSTRUCTION_FILE = re.compile(r"\b(?:JOB|CLAUDE|AGENTS|SKILL)\.md\b", re.I)
_CONFLICT = re.compile(r"\b(?:violat\w*|break\w*|fails?|but|instead|mandates|contradict\w*|against)\b", re.I)


def retells_instructions(text: str) -> bool:
    return bool(_INSTRUCTION_FILE.search(text)) and not _CONFLICT.search(text)


RepeatReason = Literal["same_words", "same_memories", "set_aside", "recent"]

# A thought is a rewording of one the agent set aside when this share of its words was in it.
SAME_CLAIM = 0.7
# ...and at this share when it also rests on a memory of one the agent called wrong or not needed in
# this session. One memory kept coming back in a new mix: the 'amb' diagram style went out 4 times in
# one session (2026-12-10), each time beside another memory, so "only memories already used" never
# held it. Measured on 2,042 live thoughts: sharing a memory with a thought set aside in its session and
# half its words, 214 went out: used 9, wrong 85. Across sessions the same test kept used ones (10%).
SPENT_CLAIM = 0.5
# A rewording of any thought sent this recently is a repeat too, whatever its verdict: the agent answers
# at its turn's end, after the next checks ran. Measured on 1,342 thoughts (2026-12-09): within 10
# minutes, 229 rewordings were 180 repeats, 27 false, 7 helpful; 20 minutes added 7 more.
RECENT_REWORD_S = 600
# How many rewordings of a thought sent in that window still go out (see is_repeat).
RECENT_REMINDERS = 1


def rewords(text: str, earlier: list[str], share: float = SAME_CLAIM) -> bool:
    """Most of the thought's words are in one earlier thought: the same claim, reworded.

    Measured on the 1,210 thoughts to 2026-12-09: a thought 70% made of the words of one the agent had
    already set aside or found wrong in its session was a repeat or false 185 times in 203, helpful 5.
    Against every earlier thought (used ones too) it would also drop a rule raised again when the agent
    broke it again, which the agent used 16 times: those stay."""
    w = words(text)
    return bool(w) and any(len(w & words(e)) / len(w) >= share for e in earlier)


def is_repeat(
    state: WatchState,
    text: str,
    memory_ids: list[str],
    set_aside: list[str] | None = None,
    recent: list[str] | None = None,
    stuck: bool = False,
    spent: list[str] | None = None,
) -> RepeatReason | None:
    """The same words already sent, a note built only from memories earlier notes in this session were
    built from, or the same claim reworded (``rewords``) as a thought the agent set aside or found wrong,
    or as one sent in the last ``RECENT_REWORD_S`` seconds once ``RECENT_REMINDERS`` rewordings went out.

    The memory rule was dropped on 2026-12-08 (the same memory can back a different point) and left to
    reflect, which reads what the agent was already told. Reflect kept rewording them anyway: on
    2026-12-09, 46 of 182 notes rested only on memories an earlier note had used, and the agent used
    one of them. One stale finding went out 10 times in one run, reworded each time.

    ``stuck`` (a call just failed, or the user wrote again): a thought from those memories that is not a
    rewording of one sent goes out. One memory can hold several rules, and the first thought may name
    only some: on the coding bench (2026-12-10, featflag-001) thought #1 gave the hash fix from the
    decision and left out its corp override, the agent failed the same test 5 times, and each time the
    watcher held the override as "same memories". 10 thoughts were held that way at such moments across
    four rounds, 5 in that lost task. Elsewhere the rule stays: on the live bank such thoughts at any
    moment were used 0 times in 17."""
    if text.strip() in state.sent:
        return "same_words"
    if memory_ids and set(memory_ids) <= set(state.sent_memories) and not (stuck and not rewords(text, state.sent)):
        return "same_memories"
    if set_aside and rewords(text, set_aside):
        return "set_aside"
    # ``spent``: thoughts of this session the agent called wrong or not needed that share a memory
    # with this one (see SPENT_CLAIM).
    if spent and rewords(text, spent, SPENT_CLAIM):
        return "set_aside"
    # One rewording of a recent thought goes out: it is the reminder that makes the agent apply every
    # part of a rule. The rule held any rewording at first (2026-12-09, c8dc32d35); on the coding bench
    # (2026-12-10) the second hand-over of a rule list was then held in featflag-001 and hostallow-001,
    # and both lost their first-try solve, which the round that sent it had. On live thoughts before
    # the rule, a first rewording was used 9% of the time (wrong 35%), a second or later one 5% (52%).
    if recent and sum(rewords(text, [e]) for e in recent) > RECENT_REMINDERS:
        return "recent"
    return None


def record_note(state: WatchState, text: str, memory_ids: list[str]) -> None:
    state.sent = [*state.sent, text.strip()][-SENT_KEPT:]
    state.sent_memories = [*state.sent_memories, *(i for i in memory_ids if i not in state.sent_memories)][
        -SENT_MEMORIES_KEPT:
    ]


def readable(text: str) -> str:
    """A chat stored as JSON lines (or one JSON array), as its messages' words: a quote must be
    text the reader can find."""
    try:
        whole = json.loads(text)
    except ValueError:
        whole = None
    if isinstance(whole, list):
        return "\n".join(str(m.get("content", "")) if isinstance(m, dict) else str(m) for m in whole)
    out = []
    for line in text.split("\n"):
        try:
            msg = json.loads(line)
        except ValueError:
            out.append(line)
            continue
        out.append(str(msg.get("content", "")) if isinstance(msg, dict) else line)
    return "\n".join(out)


def words(s: str) -> set[str]:
    # Numbers of any length count: a changed value ("7", not "10") is often the whole story.
    # rewords had its own copy above with a stop-word list, shadowed by this one since both landed
    # (b2a3c62f9), so this is the one every measurement used. Run both on the thoughts from 2026-12-08
    # to 12-10: 529 rewordings against 490, the same 13 used ones among them. The copy was dropped.
    return set(re.findall(r"[a-z_][a-z0-9_]{2,}|\d+(?:\.\d+)?", s.lower()))


def best_sentence(text: str, like: str, seen: frozenset[str] = frozenset()) -> str:
    """The source sentence sharing the most words with the note, less two per number the note does not
    have: verbatim by construction, no model call. By overlap alone the line stating the old value
    ("10 # Current setting") beat the rule (7). On a tie the later sentence wins: a chat settles on its
    last word ("leave it at 7" after trying 5).

    A sentence whose words the agent already has in view (``seen``, the words of what the check showed
    memory) is never the quote: it backs nothing new. Measured to 2026-12-10, a thought quoting such a
    sentence was judged wrong 29% of the time, 19% otherwise; on the coding bench the quote of a right
    rule was the buggy line under fix, and the agent set the rule aside as unsupported."""
    best, best_score = "", float("-inf")
    for s in (x.strip() for x in re.split(r"(?<=[.!?])\s+|\n+", text)):
        if len(s) < 20 or len(s) > 300:
            continue
        ws = words(s)
        if seen and len(ws & seen) >= 0.8 * len(ws):
            continue
        score = quote_score(s, like)
        if score is not None and score >= best_score:
            best, best_score = s, score
    return best


def quote_score(sentence: str, like: str) -> float | None:
    """How well a source sentence backs the note (see best_sentence), or None when it shares no word."""
    want = words(like)
    shared = foreign = 0
    for w in words(sentence):
        if w in want:
            shared += 1
        elif w[0].isdigit():
            foreign += 1
    # The penalty only ranks: "K is 1024, never 1000" still quotes a note that says 1024.
    return shared - 2 * foreign if shared > 0 else None
