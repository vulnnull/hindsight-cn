

# Sessions

A **session** is one conversation that your client streams into a bank while it happens: a coding
agent's run, a support chat, an assistant's day. Hindsight keeps every turn of it (what was said,
every tool call with its arguments, every tool output), lets you read it back and search it, and
saves it into the bank's memory in batches. With `thoughts` on, it also follows the work and sends
the agent notes when memory holds something it should know.

Storing and searching a session run no LLM. Learning from it is a flag on the same stream.

> **📝 Note**
>
Sessions are on by default. Start the server with `HINDSIGHT_API_ENABLE_SESSIONS=false` to turn them off:
the sessions endpoints then answer 404 and the session MCP tools are hidden.
<ThemedImage
  alt="How Hindsight works. Agents append messages, tool calls and outputs to sessions and search them, with no LLM. Sessions write batches of turns into documents, alongside the files, pages and notes agents retain. An LLM extracts facts, entities and links from every document, consolidates them into observations and refreshes mental models. Agents read that memory with recall (semantic, BM25, graph and temporal retrieval, fused and reranked, no LLM) and reflect (an LLM agent loop)."
  sources={{ light: useBaseUrl("/img/blog/sessions-layers.svg"), dark: useBaseUrl("/img/blog/sessions-layers-dark.svg") }}
/>

Four flags, set per session with a bank-level default (the bank's `session_*` [config](./configuration.md#sessions)),
decide what a session does:

| Flag | What it does | Default |
|---|---|---|
| `document` | Save the conversation into its document, where memories are extracted | on |
| `thoughts` | Follow the work and send the agent notes (thoughts) | off |
| `drop_saved_turns` | Delete the turns once saved, for a client that only wants the memories | off |
| `index_tool_output` | Make tool outputs searchable (off: stored and read back, not searched) | on |

This page explains how a session works and why it is built this way. For the endpoints and code,
see the [Sessions API](./api/sessions.md).

---

## Why sessions

Almost every agent ends up with some kind of conversation storage: a table for messages, another
for tool calls, an API to load a past conversation, a search index, and some logic to decide what
the agent should remember. A session is that, on the server:

- **Your agent crashes.** Read the session back from its last stored turn and pick up from there.
- **A user opens another device.** Load the conversation by its session id.
- **You want to know why an agent did something three days ago.** Search the actual tool calls and
  their outputs, then read the turns around the match.
- **A user switches agents.** The history is in the bank, not in one agent's local files.

Sessions also replace appending to a document by hand. With [retain](./retain.md)'s append, the client
keeps the messages in order, retries without sending them twice and decides when to save, and the
document's last chunk is extracted again on every append. A session does the ordering, the
deduplication and the batching on the server.

## Sessions, documents and memory

A session does not replace documents: it sits on top of one.

- **The session** keeps the conversation as it happened, one turn per message. It is the log: you
  read it back and search it, and nothing is summarized or extracted.
- **The document** (`session:<id>` unless you name it) is the conversation as text: what the user
  and the agent said, and one short line per tool call (the tool and its target). Tool outputs stay
  in the session's turns and never go into the document, so they never reach memory. It is a normal
  document: it shows in the documents list, and you can delete or re-retain it like any other.
- **The memories** are extracted from the document by [retain](./retain.md), exactly as from any other
  document: facts, entities and links, then [observations](./observations.md) and mental models.

Retain is still the way in for anything that is not a conversation: a file, a page, a ticket, a
note. Sessions are for content that arrives turn by turn.

---

## How a session works

### 1. The client sends what happened

After something happens (the user asks, the agent answers, a tool runs), the client sends the new
messages in the OpenAI chat format most agents already keep, each with its own `id`, and
`turn_end: true` when the agent finishes its turn. The first append that carries messages creates
the session (an empty append, a poll, never does).

The append returns at once and never waits for memory: saving and checking are queued and run in
the background. With `thoughts` on, a coding agent also sends **which files it changed**, with lines
added and removed (names and counts, never contents).

Every message is stored as a **turn**, numbered by `seq` in the session, tool outputs included.
`system` messages make no turn. A message whose `id` the session already has is skipped, so a
retried append stores nothing twice.

### 2. The turns are kept, and searchable

The turns live in a **turn store** of their own. The default is one Postgres table, `session_turns`,
one row per message:

- fixed columns: bank, session, `seq`, role, time, and your `message_id`;
- `text`: the searchable words (what was said, or a tool's output), indexed on the server's
  [text-search backend](./configuration.md) exactly like the knowledge-bank passages (native
  `tsvector`, pg_search, pg_textsearch, pgroonga or VectorChord; Oracle Text on Oracle). A long turn
  is indexed by its first and last 4 KB;
- `data`: the rest of the message (the tool calls, the call a tool output answers). A tool output
  with `index_tool_output` off is kept here instead of in `text`, so it is read back but in no index.

Reading is by `seq`, in pages (`GET .../sessions/{id}/turns`). Search (`GET .../sessions/search`)
ranks the bank's turns by BM25, filtered by session, time and role (`user` or `assistant`), and
returns the words around each match. Agents get the same through the [MCP server](./mcp-server.md):
`list_sessions`, `search_sessions` and `get_session`, all read-only.

### 3. The conversation is saved in batches

With `document` on, the new turns are appended to the session's document:

- every **10 turn ends** (`HINDSIGHT_API_SESSION_SAVE_EVERY_TURNS`; a turn end is an append with
  `turn_end: true`, and a repeated one counts once);
- when the session goes **quiet for 10 minutes** (`HINDSIGHT_API_SESSION_IDLE_MS`);
- and, for an agent working for hours inside one turn, once **600 turns** are waiting unsaved.

Each save writes one line per user and agent message and one short line per tool call, never a
tool's output. The document is then extracted like any retained document.

Waiting is usually fine: the turns of the current session are already in the agent's context, its
working memory, so memory only needs them for the sessions that come after. Fewer, larger saves also
mean fewer extraction calls than appending every message.

There is no "close" call. A client that finishes and a client that crashes mid-turn look the same:
the session goes quiet, and its last turns are saved.

With `drop_saved_turns`, the saved turns are then deleted from the log; the ids of the last 200 are
kept, so a resent batch is still recognized. Turning `document` on later for an existing session
saves every turn it still holds.

### 4. How long turns are kept

> **⚠️ Turns are kept 7 days by default**
>
Turns, and a session's checks and thoughts, are deleted after `HINDSIGHT_API_SESSION_RETENTION_DAYS`
days, **7 by default**, by the same maintenance sweep as the LLM request log. A turn not yet saved
into the document is never removed, but a session with `document` off has nothing that saves its
turns: after a week they are gone. If storing history is why you use sessions, set
`HINDSIGHT_API_SESSION_RETENTION_DAYS=0` to keep every turn. A bank can set its own window with
`session_retention_days`, which the Control Plane sets as **Keep turns for (days)** (`0` keeps them
forever). The session itself and its counts stay.
---

## Searching or learning

The two ways to use what an agent has been through pay at different times.

**Searching** pays nothing at write time and pays on every read: the turns go in as they are, and
everything a search returns goes into the agent's main model, usually the most expensive one. It
finds what was said, word for word, but it does not learn: if a fact changed halfway through, the
agent gets both versions and has to work out which one holds, every time.

**Learning** moves that work to write time, onto smaller models. Hindsight extracts facts, links
them, and updates its observations when something changes, so a read gets the current picture.
Which side wins depends on how many reads each write serves and how long the agent can wait.

For an agent that mostly looks facts up, search over the session log is often enough. In our
benchmarks with the same agent and model, session search matched a local full-text log on a user
assistant and a help desk, and learning pulled ahead where the agent had to improve from its own
attempts. See the Sessions launch post and
the bitter lesson post for the numbers and the
three kinds of agents behind them.

To start with search only, set `document` off (per session, for a bank with `session_document`, or
for the server with `HINDSIGHT_API_SESSION_DOCUMENT=false`) and set the retention above. Turn it on
where the agent has to improve.

---

## Thoughts: memory that speaks up

Retain, recall and reflect all wait to be called. With `thoughts` on, a session turns that around:
it follows the work and decides on its own when something memory holds matters now.

Memory does two jobs for an agent. **Answering**: the agent's goal is the memory itself ("what did
this customer say about the deadline?"), the need is stated, and recall and reflect cover it.
**Advising**: the goal is something else (fix a bug, sort a ticket), and memory only helps along the
way ("the team decided to keep the old wrapper"). Nobody states that need, so nothing starts a
search. Thoughts cover advising.

The hard part is staying quiet. Every note costs the agent attention and tokens, and a wrong one is
worse than none, because a note that arrives on its own sounds more certain than a search result.
Thoughts read the bank's memories, not this session's own document, so they work with `document` off.

### Moments

Hindsight keeps a small picture of the session: the current request and earlier ones, the agent's
last steps, the files changed. It checks two kinds of **moment**:

| Moment | When |
|---|---|
| **Request** | every user message (except ones that start with `<` or carry Hindsight's own notes) |
| **Work** | the agent says something (at least 60 characters), or after 5 actions, or right after a failed tool call |

Work is one batch: what the agent said, and every tool it called with its arguments (each argument
cut to 600 characters). Hindsight never guesses what a tool does from its name: a command that
starts like a read can still write. A failed call is part of the batch, never a moment of its own,
and closes the batch at once.

A moment waits for the session to settle before it is checked: 1 second of quiet, or 3 seconds at
most (`HINDSIGHT_API_SESSION_CHECK_QUIET_MS`, `..._MAX_WAIT_MS`), so a plan and the command right
after it are one moment. A batch waiting for its check keeps taking the agent's newest steps. A new
request always comes first: work still waiting from the last one is not checked. When the turn
ends, a batch still filling up is dropped, but a moment already waiting is still checked, and its
thought goes out with the agent's next turn.

### One check: one reflect call

Each check runs in the background as one [reflect](./reflect.md) call with **abstain**, at a low
budget, with a 120-second limit. Every check asks the same open question: what does memory hold
that could help the agent's latest step (a fact, a name, where something lives, how it was done
before, what was tried), only what the agent can't see, and always where it comes from. A client
can add to that question with the append's `state.thought_query`; the coding-agents plugin adds its
rules for code that way.

Reflect is given the requests, the agent's recent steps, and for a work moment the batch and the
files changed so far, plus the notes already sent (the last 100) and set aside (the last 20). It
searches observations, facts and the text they came from, not mental models. When it finds nothing
the agent needs, the check ends silently; that is how most checks end.

A check makes at most three LLM calls: one writes the search, one a follow-up search when the
decision model judges the first found too little, and one the answer. The decision model's own
calls, which rank and trim what the searches found, don't count toward that. With
`HINDSIGHT_API_LLM_TRACE_ENABLED`, every model call a check made is listed by its `trace_id`.

### What gets through

A note that comes back is still held back when it would not be new to the agent:

- the same words as a note already sent, or the same situation judged before (the last 200);
- most of its words shared with a note the agent set aside, or with a recent note resting on the
  same memories, or a second rewording within 10 minutes;
- a note that only says there is no problem, retells the instruction files the agent already has,
  or rests on a memory built only from this session's own document;
- a heads-up for a request too short to name any work (fewer than 5 words).

### Every note shows its source

A note carries the document it comes from and, when one matches well enough, the sentence of that
memory's source text closest to it, quoted word for word. The agent is asked to check it before
acting: a note is a claim with evidence, not an order.

### The agent says what it did with it

The client asks the agent to answer each note in one line, in front of the user, naming it by its
number (numbers run across the whole bank): it **used** it, it **already had it**, it was **all
clear** (memory checked the work and found nothing to change), or it was **outdated**. Hindsight
reads those lines from the agent's next messages and stores the verdict on the note. A note that was
used changed what the agent did; that is the measure of the feature.

A note with any other verdict is set aside for the rest of the session, and later notes too close to
it are held back. Sessions are independent: nothing carries over to another one, even for the same
request.

---

## What a session stores

Besides its turns, a session is a row in `sessions` and its moments in `session_moments`:

- **the session row**: its flags, where the save is (the last turn stored, `last_seq`, and the last
  one saved, `saved_seq`), the watcher's picture of the work, the file the request names (when the
  request names an instruction file the agent then reads, its text goes into every check as the
  current rules), the latest `thought_query`, the highest thought the client acknowledged, and
  counters: messages, checks and how each ended, thoughts and their verdicts;
- **`session_moments`**: one row per moment, with when it ended, what it was, the turns it spans,
  how it ended (a thought, silent, a repeat and why, an error, skipped or not checked) and how long
  it took. A thought is stored on its moment, with its verdict and the steps that made it: the
  searches reflect ran and the memories it read. `GET .../sessions/{id}` returns the latest 200.

An earlier design kept every event, diffs included, in one table: it grew to 1.4 GB in six weeks on
one machine, two thirds of it snapshots of code changes that only the UI read. The turn table keeps
each message once, with no diffs.

---

## Built to be safe under failure

- **Any server, any time.** Nothing lives in a server's memory between calls. An append can go to
  one server and its check run on another worker; a check whose worker dies is picked up by the next
  one (a check that fails is recorded, not retried).
- **Retries are free.** Each message carries the client's own id, and a message the session already
  holds is skipped. (After `drop_saved_turns` beyond the last 200 ids, or after retention removes a
  turn, a resent message is stored again.) The client acknowledges the last thought it delivered,
  and the server keeps the highest acknowledgement it ever got, so a client that lost its state is
  not handed every old thought again.
- **A save never writes a turn twice.** Before saving, the session records the last turn the save
  covers and the operation id it will use; a retried save reuses both, and the server turns a
  repeated operation id into a no-op. One save writes at most 2000 turns and queues the next.
- **Background work is queued, never threaded.** Checks and saves run as one queued operation per
  session, at most one waiting and one running. A save that is not due yet waits in the queue until
  the session goes idle; an append that makes it due moves it to now.

---

## Access

A session's check searches the whole bank, so API keys scoped to tags are refused on the sessions
endpoints.

## Clients that use sessions

- **[Coding agents](../sdks/integrations/coding-agents.md)** (0.10.1 and later): every supported harness saves
  its sessions through the Sessions API, on by default (`sessionsApi`). Thoughts are opt-in, with
  `autoInject: "thoughts"`.
- **[Hermes](../sdks/integrations/hermes.md)** (2.1.0 and later): saves its conversations through sessions by
  default (`sessions_api`). Thoughts are opt-in (`HINDSIGHT_THOUGHTS`).

Any other client uses the [Sessions API](./api/sessions.md) directly.
