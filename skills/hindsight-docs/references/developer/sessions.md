

# Sessions: Memory That Speaks Up

Retain, recall and reflect all wait to be called. A **session** turns that around: your client streams
a conversation into Hindsight while it happens. Hindsight keeps it as a log of turns you can read and
search, saves it into memory, and, with `thoughts` on, follows it and speaks up when memory holds
something the agent should hear right now.

> **📝 Note**
>
Sessions are on by default. Start the server with `HINDSIGHT_API_ENABLE_SESSIONS=false` to turn them off;
the sessions endpoints then answer 404.
Three flags, set per session with a bank-level default, decide what a session does:

| Flag | What it does | Default |
|---|---|---|
| `document` | Save the conversation into its document, where memories are extracted | on |
| `thoughts` | Follow the work and send notes back (the watcher) | off |
| `drop_saved_turns` | Delete the turns once saved, for a client that only wants the memories | off |

A fourth, `index_tool_output`, decides whether tool outputs are searchable (on by default).

This page explains how a session works and why it is built this way. For the endpoints and code,
see the [Sessions API](./api/sessions.md).

**Figure: Session Lifecycle.** An animated diagram on the docs site; its narration, step by step:

- **Append & notes**
  1. The agent sends its new messages (user, assistant, tool calls and results), each with its own id. The first append creates the session.
  2. Hindsight keeps one row per session: the request, the turns not saved yet, the notes. A message id it already has is skipped, so a retried append stores nothing twice. Tool output is never stored.
  3. The reply comes back right away: the notes the agent has not acknowledged yet, and whether a check is still running. The agent never waits.
  4. Anyone can read the session: its counts, the request and files the checks read, and every note with the agent's verdict. The control plane's Sessions view shows it.
- **Watch check**
  1. With watch on, some moments are worth a look: a new request, or a batch of the agent's work.
  2. The append queues a check and returns at once. The check waits until the session is quiet (1 s, or 3 s at most), so a plan and the command after it are one check.
  3. A check is one reflect over observations, with search queries and permission to abstain. A decision model settles most moments with no LLM call.
  4. Memory holds a decision this edit goes against.
  5. A decision model judges whether the note is worth interrupting for; if so it is stored on the session. Most checks end silent and are only counted. At most three notes per request, never the same memory twice.
  6. The agent gets the note in the reply to its next append, and hands it over.
  7. Then it sends ack = the note's seq (its position among the session's notes), so the note is not sent again.
- **Save**
  1. The agent says its turn is over.
  2. With retain: turns (the default), every 10 turn ends (HINDSIGHT_API_SESSION_SAVE_EVERY_TURNS) queue a save.
  3. The save appends the new turns to the session's document. Tool output and file lists are left out. Memories are extracted as from any retained document.
  4. An append that leaves turns unsaved queues a save too, one per session. Not due yet, it waits until the session has been quiet for 10 minutes; an append that makes it due moves it to now.
  5. There is no close: a session that finished and one that crashed end the same way. With document off, nothing is saved.

---

## Why: memory that answers, and memory that advises

Memory does two different jobs for an agent.

- **Answering.** The agent's goal is the memory itself: "what did this customer say about the
  deadline?" The need is stated, so the agent knows to ask. Recall and reflect cover this well.
- **Advising.** The agent's goal is something else: fix a bug, sort a ticket, run a job. Memory only
  helps along the way: "the team decided to keep the old wrapper", "tickets from this customer go to
  billing since the October move". Nobody states this need. The agent does not know there is
  anything to remember, so it never asks, and search cannot help because nothing starts the search.

Advising needs memory to act first. That is what a session does: it watches the work, not the
questions, and decides on its own when something it knows matters.

The hard part is not speaking, it is **staying quiet**. Every note costs the agent attention and
tokens, and a wrong one is worse than none, because a note that arrives on its own sounds more
certain than a search result. So almost everything below is about deciding *not* to speak.

---

## How a session works

### 1. The client sends what happened

After something happens (the user asks, the agent answers, a tool runs), the client sends the new
messages in the OpenAI chat format most agents already keep. The first send creates the session.

The send returns in milliseconds and never waits for memory. Its response carries any notes that are
ready, so the client delivers them on its next step.

A coding agent also sends **which files it changed**, with lines added and removed. Never the code
itself: the session needs to know *where* the work is, not to store it.

Every message is stored as a **turn**, numbered by `seq` in the session (see
[the log](#the-log-every-turn-kept-and-searchable)). The steps 2 to 5 below are the watcher: they
run only with `thoughts` on, and do not need `document`, as they read the bank's memories, not this
session's.

### 2. Hindsight batches the work into moments

Hindsight reads each message and keeps a small picture of the session: the user's current request,
the agent's last steps, the files it changed. There are two kinds of moment:

| Moment | When | The question |
|---|---|---|
| **Request** | the user asks for something new | Is there a recorded decision this request must respect, that it does not say itself? |
| **Work** | the agent says something, or after 5 actions | Does what the agent did since the last check go against a recorded decision? |

Work is one batch: what the agent said, every tool it called with its arguments, and every call that
failed. Hindsight never guesses what a tool does from its name: every client names its tools as it
likes, and a command that starts like a read can still write. A failed call is part of the batch,
never a moment of its own: fixing it is the agent's job.

A batch waiting for its check keeps taking the agent's newest steps, so the check reads the work as
it is when it starts. A new request always comes first: the work still waiting from the last one is
not checked. When the turn ends, a batch still filling up is dropped, but a moment already waiting
for its check is still checked: its thought goes out with the agent's next turn.

### 3. One check: one reflect call

Each check runs in the background as one [reflect](./reflect.md) call with **abstain**. Reflect is
given the request, the batch, the files changed so far, and every note the agent already got or set
aside. It searches as any reflect does, over [observations](./observations.md), facts and the text they
came from (not mental models), and reads each memory as its text and dates. When it finds nothing the
agent needs, the check ends silently; otherwise it writes a note, which is held back when it would
not be new to the agent. A client can add to the question every check asks with the append's
`state.thought_query`, as the coding-agents plugin does with its rules for code.

The rules that stay fixed are exact ones: never the same note twice word for word, never the same
situation judged twice, and no heads-up for a request too short to name any work.

### 4. Every note shows its source

A note carries the sentence it comes from, quoted word for word from the stored text the memory
was extracted from, plus that document's id. The agent is asked to check it before acting, and it
can: a note is a claim with evidence, not an order.

### 5. The agent says what it did with it

The client asks the agent to answer each note in one line, in front of the user: it **used** it, it
**already had it**, it was **all clear** (memory checked the work and found nothing to change), or it
was **outdated** (false or out of date, so Hindsight sets it aside), with a short reason. Hindsight reads those lines from the
agent's next messages and stores the verdict on the note.

Verdicts feed back into the session: a note set aside or called outdated is never raised again in this
session. Sessions are independent: nothing carries over to another one, even for the same request. They are also the measure of the whole
feature. A note that was used changed what the agent did.

### 6. The conversation becomes memory

With `document` on, every few turns (10 by default) and when the session goes quiet (10 minutes by
default), the turns after the last saved one are appended to the session's document as plain lines:
what the user and the agent said, and one short line per tool call (the tool and its target, never
its output). The document is extracted like any [retained](./retain.md) document, and its chunks are
what a note's source quote comes from. From then on, what was decided in this session can advise
the next one. With `drop_saved_turns`, the saved turns are then deleted from the log.

There is no "close" call. A client that finishes and a client that crashes mid-turn look the same:
the session goes quiet, and its last turns are saved either way.

---

## The log: every turn kept, and searchable

Turns are kept for 7 days by default (`HINDSIGHT_API_SESSION_RETENTION_DAYS`, or a bank's own
`session_retention_days`, which the Control Plane sets as **Keep turns for (days)**; `0` keeps them
forever). A turn not saved into the document yet is never removed.

The turns live in a **turn store** of their own, behind a small interface (append, read a range,
search, delete up to a turn, delete a session), so another engine can hold them. The default is one
Postgres table, `session_turns`, one row per message:

- a few fixed columns: bank, session, `seq`, role, time;
- `text`: the searchable words (what was said, or a tool's output), indexed on the server's
  [text-search backend](./configuration.md) exactly like the knowledge-bank passages (native `tsvector`,
  pg_search, pg_textsearch, pgroonga or VectorChord), and switched with them;
- `data`: the rest of the message (your id, the tool calls, the call a tool output answers). A tool
  output with `index_tool_output` off is kept here instead of in `text`, so it is read back but in no
  index. Nothing is stored twice.

Reading is by `seq`: a check or a note carries the `seq` of the turn that made its moment, so the
turns around it show what was happening. Search ranks the bank's turns by BM25, filtered by session,
time and role, and returns the words around each match. Agents reach the same through the
[MCP server](./mcp-server.md): `list_sessions`, `search_sessions`, `get_session`.

## What the session row stores

Besides its turns, a session is **one database row**:

- its flags, and where the save is: the last turn stored (`last_seq`) and the last one saved
  (`saved_seq`). A save reads the turns between the two from the turn store;
- the ids of the latest messages, so a retried send stores nothing twice;
- the watcher's picture of the work (request, last steps, files changed, what it already said);
- the notes, each with the agent's verdict and the steps that made it (the searches reflect ran, the
  memories it read, the decision model's score);
- a short record of the latest 200 checks: when, what for, which turn, how each ended;
- counters: messages, checks and how each ended, notes used and dismissed.

The row keeps no log. An earlier design kept every event, diffs included, in a table: it grew to
1.4 GB in six weeks on one machine, two thirds of it snapshots of code changes that only the UI
read, and the UI could no longer open a long session. Then the row buffered only the lines its next
save would write, and the conversation could be read back only from the document. The turn table
keeps each message once, with no diffs, and replaced that buffer.

---

## Built to be safe under failure

- **Any server, any time.** Nothing lives in a server's memory between calls. A send can go to one
  server, its check run on another worker, and a check that dies is picked up by the next worker.
- **Retries are free.** Each message has the client's own id; a message seen before is skipped. The
  client acknowledges the last note it delivered, and the server keeps the highest acknowledgement it
  ever got, so a client that lost its state is not handed every old note again.
- **A save never writes a turn twice.** Before saving, the session records the last turn the save
  covers and the operation id it will use. A retried save reuses both, and the server turns a repeated
  operation id into a no-op.
- **Background work is queued, never threaded.** Checks and saves are async operations run by the
  worker, at most one waiting and one running per session. A save that is not due yet waits in the
  queue until the session goes idle; an append that makes it due moves it to now.
- **A busy machine waits instead of piling on.** A check needs CPU for its search. When the host is
  overloaded, or three checks are already running, a check waits (up to five minutes) instead of
  timing out and adding to the load.

---

## What it costs

Per check, at most three LLM calls: one writes the search query, one writes a follow-up search when
the decision model judges the first one found too little, and one writes the answer. The decision
model's calls rank and trim what the searches found. A check's model calls are listed by its trace id
(`trace.trace_id` on the moment or thought) in the LLM request log.

Saving costs what retaining the same conversation costs. Saving every few turns instead of every turn
means fewer appends to the document, and each append re-reads the document to chunk it.

---

## Where it fits, and where it doesn't

A session pays off when there is **ongoing work to watch**: a coding agent, an autonomous agent that
runs the same kind of job again and again, a long assistant conversation. The longer the work, the
more moments where a past decision can matter halfway through, which a single lookup at the start
cannot see.

It does not help a one-shot question in a fresh conversation: there is no work to watch. Use
[reflect](./reflect.md) or [recall](./retrieval.md) there. The two combine well: look up what the task needs
at the start, and let the session catch what only shows up later.

Today the coding-agents integration uses sessions on Claude Code and Codex; thoughts are opt-in with
`autoInject: "thoughts"`.
