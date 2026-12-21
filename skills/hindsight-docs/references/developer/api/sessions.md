
# Sessions

A **session** is one conversation that your client streams into a bank while it happens: a coding
agent's run, a support chat, an assistant's day. Hindsight keeps every turn of it (messages, tool
calls and tool outputs), so you can read it back and search it with no LLM; saves it into memory in
batches; and, with `thoughts` on, follows it and sends **thoughts** back when memory holds something
that helps the agent's next step. For how and why it works this way, see [Sessions](../sessions.md).

> **📝 Note**
>
Sessions are on by default. With `HINDSIGHT_API_ENABLE_SESSIONS=false` every endpoint on this page answers
404 and the session MCP tools are hidden.
<ThemedImage
  alt="An agent appends messages to session chat-42; a retried message is stored once. Every 10 turn ends, and when the session goes quiet for 10 minutes, the new turns are appended to the document session:chat-42, without tool output, where memories are extracted like any retain."
  sources={{ light: useBaseUrl("/img/blog/sessions-flow.svg"), dark: useBaseUrl("/img/blog/sessions-flow-dark.svg") }}
/>

{/* Import raw source files */}

> **💡 Prerequisites**
>
Make sure you've completed the [Quick Start](./quickstart.md) to install the client and start the server.
## How it works

Your client does one thing: after something happens, it sends the new messages.

- **Append.** `POST /v1/default/banks/{bank_id}/sessions/{session_id}` with the messages since
  your last append. The first append that carries messages creates the session (an empty append
  only polls). Each message is stored as a **turn**, numbered by `seq` (1, 2, 3, ...) in the session,
  tool outputs included; `system` messages make no turn. The append returns at once, never waiting
  for memory, and carries any thoughts waiting for you.
- **Follow.** With `thoughts` on, each **moment** (a user's request, or a batch of the agent's work,
  closed when the agent says something, a tool call fails, or after 5 actions) is checked against memory in the
  background. Your append never waits for it. A check runs one [reflect](./reflect.md) with `abstain`
  and at most three LLM calls (one writes the search, one a follow-up search when the first found too little, one the answer): most moments end silently, and a
  thought is sent only when memory holds something the agent cannot see and has not been told already
  in this session. Sessions are independent: what the agent set aside in one never mutes a thought in
  another, even for the same request.
- **Save.** With `document` on, every 10 turn ends (`HINDSIGHT_API_SESSION_SAVE_EVERY_TURNS`; a turn
  end is an append with `turn_end: true`), once 600 turns wait unsaved inside a turn that keeps going,
  and when the session goes idle, the new
  turns are appended to the session's document, and memories are extracted from it like from any
  [retained](./retain.md) document. Thoughts do not need the document: they read the bank's memories.
  There is no "close": a session is idle once it has been quiet for a while (10 minutes by default),
  so a client that finishes and a client that crashes mid-turn end the same way, with nothing lost.
- **Read.** `GET .../sessions/{session_id}` returns the session: its counts, the request and files
  the checks read, how its moments ended, and every thought with what the agent said it did with it.
  `GET .../sessions/{session_id}/turns` reads its turns, and `GET .../sessions/search` finds turns
  across the bank's sessions by their words. The control plane's **Sessions** view shows the same.
- **Keep.** Turns, moments and thoughts are deleted after `HINDSIGHT_API_SESSION_RETENTION_DAYS` (7 by
  default). A turn not saved yet is never removed, but a session with `document` off saves nothing,
  so its turns go after a week: set `0` to keep every turn.

### Safe to retry, any server

The protocol is plain request and response, so any server instance can take any request, and every
call is safe to repeat:

- Each message carries **your own id**, unique in the session. An append that is retried after a lost
  response stores nothing twice. (A turn removed by `drop_saved_turns`, beyond the last 200 ids it
  keeps, or by retention, is stored again if resent.)
- **Thoughts are delivered until you acknowledge them.** Send `acked_thought` = the `seq` of the last thought
  you handed to your agent; the response carries only the thoughts after it.
- Checks and saves are queued jobs. A server that dies in the middle of one leaves it to the next
  worker (a check that fails is recorded, not retried), and a save that is retried writes the same
  turns once.

## Sending messages

### Python

```python
# Send the messages since the last append, in the OpenAI chat format your agent likely
# keeps already, each with your own id: sending one again (a retry after a lost response)
# stores nothing twice. The first append creates the session.
r = await client.sessions.append_session(
    "my-bank",
    session_id,
    SessionAppendRequest.from_dict({
        "session": {"thoughts": True, "document": True},
        "messages": [
            {"id": "1", "role": "user", "content": "Half cents round the wrong way."},
            {"id": "2", "role": "assistant", "tool_calls": [{
                "id": "t1", "type": "function",
                "function": {"name": "edit_file", "arguments": '{"path": "pay/rounding.py"}'},
            }]},
            {"id": "3", "role": "tool", "tool_call_id": "t1", "content": "updated"},
        ],
    }),
)
print(r.thoughts, r.checking)
```

### Node.js

```javascript
// Send the messages since the last append, in the OpenAI chat format your agent likely
// keeps already, each with your own id: sending one again (a retry after a lost response)
// stores nothing twice. The first append creates the session.
const { data: appended } = await sdk.appendSession({
    client: apiClient,
    path: { bank_id: 'my-bank', session_id: sessionId },
    body: {
        session: { thoughts: true, document: true },
        messages: [
            { id: '1', role: 'user', content: 'Half cents round the wrong way.' },
            {
                id: '2',
                role: 'assistant',
                tool_calls: [{ id: 't1', type: 'function', function: { name: 'edit_file', arguments: '{"path": "pay/rounding.py"}' } }],
            },
            { id: '3', role: 'tool', tool_call_id: 't1', content: 'updated' },
        ],
    },
});
console.log(appended.thoughts, appended.checking);
```

### CLI

```bash
# One message from the flags; --id makes a retry store nothing twice. The first append creates the session.
hindsight session append my-bank "$SESSION_ID" --id 1 --role user --text "Half cents round the wrong way." \
  --thoughts true

# Several messages at once (tool calls too), from a JSON array of OpenAI-style messages.
hindsight session append my-bank "$SESSION_ID" --messages-file "$MESSAGES_FILE"
```

### Go

```go
// Send the messages since the last append, in the OpenAI chat format your agent likely
// keeps already, each with your own id: sending one again (a retry after a lost response)
// stores nothing twice. The first append creates the session.
opts := hindsight.NewSessionOptions()
opts.SetThoughts(true)
opts.SetDocument(true)

text := func(s string) hindsight.Content1 { return hindsight.Content1{String: &s} }
ask := hindsight.NewSessionMessage("1", "user")
ask.SetContent(text("Half cents round the wrong way."))
args := `{"path": "pay/rounding.py"}`
call := hindsight.NewSessionMessage("2", "assistant")
call.SetToolCalls([]hindsight.ToolCall{*hindsight.NewToolCall("t1",
	*hindsight.NewToolCallFunction("edit_file", hindsight.Arguments{String: &args}))})
result := hindsight.NewSessionMessage("3", "tool")
result.SetToolCallId("t1")
result.SetContent(text("updated"))

req := hindsight.NewSessionAppendRequest()
req.SetSession(*opts)
req.SetMessages([]hindsight.SessionMessage{*ask, *call, *result})
appended, _, err := client.SessionsAPI.AppendSession(ctx, "my-bank", sessionID).
	SessionAppendRequest(*req).Execute()
if err != nil {
	log.Fatalf("append: %v", err)
}
fmt.Println(appended.Thoughts, appended.Checking)
```

Messages are in the OpenAI chat format most agents already keep, plus your own `id` per message
(unknown keys are ignored, so you can send the messages you have as they are):

| Message | Fields |
|---|---|
| Something said | `role` (`user`, `assistant`, `system`), `content` (a string, or a list of parts whose text parts are read). A `system` message makes no turn |
| The assistant calling tools | `role: assistant`, `tool_calls`: `[{id, type: "function", function: {name, arguments}}]` (`arguments` a JSON string or object) |
| What a tool returned | `role: tool`, `tool_call_id`, `content`, `is_error` |
| Token usage (optional) | on an assistant message, `model_call`: `{id, model, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens}` |

Any message can carry a `timestamp` (ISO 8601): when it was said, by your clock. Send it when you
have it. Without it a turn is stamped when the server receives it, so a tool call sent in the same
append as its output shows the tool as taking no time. A time later than the server's own is taken
as the server's.

Up to 500 messages per append, and up to 100,000 characters of text per message. Two more fields of the append:

- `state`: a snapshot of the work, said by no one: `{"files": [{"path", "added", "removed"}]}`, the
  files a coding agent changed so far with lines added and removed (as `git diff --numstat` prints
  them). Names and counts only, never code. `state.thought_query` (up to 1,000 characters) is added
  to the question every check asks, from then on: what this client wants memory to look for. The
  latest one sent is kept; an empty string clears it. Never saved into memory.
- `turn_end: true`: the assistant finished its turn. Sent again with nothing new in between, it is
  the same turn end.

Hindsight never classifies a tool by its name: every client names its tools as it likes, and a
command that starts like a read can still write. The saved document writes each call as the tool's
name and its main target, the first of `file_path`, `path`, `notebook_path`, `command`, `cmd`,
`pattern`, `query`, `url`, `name` or `id` it finds in the arguments.

### Session options

Sent with an append (`session`), applied when the append creates the session; later appends that
carry options update what they set. The four flags can also be changed later
([below](#changing-a-sessions-flags)); unset, a new session takes the bank's `session_*`
[config](../configuration.md#sessions).

| Option | Meaning | Default |
|---|---|---|
| `document` | Save the conversation into its document, where memories are extracted (every `HINDSIGHT_API_SESSION_SAVE_EVERY_TURNS` turn ends, and when idle) | `true` |
| `thoughts` | Hindsight follows the session and may send thoughts back. Works without `document` | `false` |
| `drop_saved_turns` | Delete the turns once they are saved into the document, for a client that only wants the memories | `false` |
| `index_tool_output` | Make tool outputs searchable. Off, they are still stored and read back, only not searched | `true` |
| `document_id` | The document it is saved into; fixed once the session exists | `session:<session_id>` |
| `metadata` | Labels, copied onto the saved document. `harness` names the client (e.g. `claude-code`) and the Control Plane shows its logo | — |
| `tags`, `context`, `strategy`, `observation_scopes` | Passed to the save's retain, as on [retain](./retain.md) | the bank's |

## Getting thoughts back

### Python

```python
# Thoughts come back with every append. `acked_thought` is the seq of the last thought you delivered:
# the response carries the thoughts after it, so a thought is handed over until you confirm it.
delivered = 0
r = await client.sessions.append_session(
    "my-bank", session_id, SessionAppendRequest(acked_thought=delivered)
)
for thought in r.thoughts:
    source = thought.source.document_id if thought.source else "memory"
    print(f"#{thought.number} {thought.text} (source: {source})")
    delivered = thought.seq
```

### Node.js

```javascript
// Thoughts come back with every append. `acked_thought` is the seq of the last thought you delivered:
// the response carries the thoughts after it, so a thought is handed over until you confirm it.
let delivered = 0;
const { data: polled } = await sdk.appendSession({
    client: apiClient,
    path: { bank_id: 'my-bank', session_id: sessionId },
    body: { acked_thought: delivered },
});
for (const thought of polled.thoughts) {
    console.log(`#${thought.number} ${thought.text} (source: ${thought.source?.document_id ?? 'memory'})`);
    delivered = thought.seq;
}
```

### CLI

```bash
# With no message, an append just fetches the thoughts after --acked-thought (the seq of the last thought you delivered).
hindsight session append my-bank "$SESSION_ID" --acked-thought 0
```

### Go

```go
// Thoughts come back with every append. `acked_thought` is the seq of the last thought you delivered:
// the response carries the thoughts after it, so a thought is handed over until you confirm it.
delivered := int32(0)
poll := hindsight.NewSessionAppendRequest()
poll.SetAckedThought(delivered)
polled, _, err := client.SessionsAPI.AppendSession(ctx, "my-bank", sessionID).
	SessionAppendRequest(*poll).Execute()
if err != nil {
	log.Fatalf("poll: %v", err)
}
for _, thought := range polled.Thoughts {
	fmt.Printf("#%d %s\n", thought.Number, thought.Text)
	delivered = thought.Seq
}
```

Every append answers with just two fields: `thoughts` (the thoughts after your `acked_thought`) and `checking`.
A thought has its `seq` (its position among the session's thoughts: send it back as `acked_thought` once
delivered), its `number` (its number in the bank: what your agent is shown and names), its `text`, and
its `source`: the document it comes from and the sentence of that memory's source text closest to the
thought (`quote`), so your agent can check it. What caused a thought and the memories it used are on
the session ([below](#reading-a-session)).
`checking` is `true` while a check is queued or running: another thought may still come, so a client
at the end of a turn can poll a little longer.

The rules for thoughts: Hindsight waits for the session to settle before checking (a plan and the
command right after it are one moment), never sends a thought built only from memories an earlier
thought of the session used, nor one resting on a memory built only from the session's own saved turns
(the agent already has those), and judges the same moment once. [Sessions](../sessions.md#what-gets-through)
lists every rule.

Ask your agent to tell the user about every thought, in its reply, with one line naming it by its
`number`: `**Thanks to Hindsight thought #12**, <what changed>` for a thought it used, and
`Hindsight thought #12 — <what it said>; already had it: <how>` for one that was right but the
agent already had, `...; all clear: <why>` for one that does not apply (memory checked the work and
found nothing to change), and `...; outdated: <why>` when it is false or out of date. The older
`no change:` and `wrong:` are read the same way. Hindsight reads these lines in the agent's messages as they stream in,
records each thought's verdict and reason, and counts each thought once under its latest verdict, in
the session's `verdicts` (`used`, `known`, `all_clear`, `outdated`).

## Saving into memory

### Python

```python
# The end of a turn saves the conversation into the session's document
# (`session:<id>` unless you named one), where memories are extracted from it.
await client.sessions.append_session(
    "my-bank",
    session_id,
    SessionAppendRequest.from_dict({
        "messages": [{"id": "4", "role": "assistant", "content": "Fixed: half cents round down."}],
        "turn_end": True,
        "acked_thought": delivered,
    }),
)
```

### Node.js

```javascript
// The end of a turn saves the conversation into the session's document
// (`session:<id>` unless you named one), where memories are extracted from it.
await sdk.appendSession({
    client: apiClient,
    path: { bank_id: 'my-bank', session_id: sessionId },
    body: {
        messages: [{ id: '4', role: 'assistant', content: 'Fixed: half cents round down.' }],
        turn_end: true,
        acked_thought: delivered,
    },
});
```

### CLI

```bash
# The end of a turn saves the conversation into the session's document.
hindsight session append my-bank "$SESSION_ID" --id 4 --role assistant --text "Fixed: half cents round down." --turn-end
```

### Go

```go
// The end of a turn saves the conversation into the session's document
// (`session:<id>` unless you named one), where memories are extracted from it.
reply := hindsight.NewSessionMessage("4", "assistant")
reply.SetContent(text("Fixed: half cents round down."))
turn := hindsight.NewSessionAppendRequest()
turn.SetMessages([]hindsight.SessionMessage{*reply})
turn.SetTurnEnd(true)
turn.SetAckedThought(delivered)
if _, _, err := client.SessionsAPI.AppendSession(ctx, "my-bank", sessionID).
	SessionAppendRequest(*turn).Execute(); err != nil {
	log.Fatalf("turn end: %v", err)
}
```

What is saved into the document: what the user and the assistant said, and one short line per tool
call (the tool and its main target, such as `Edit pay/rounding.py`). Tool output and `state`
snapshots stay out of the document (the turns keep tool output). Each save appends the turns after
the last saved one, as JSON lines, so its memories are extracted from the new turns only; one save
writes at most 2000 turns and queues the next. The saved document is dated by the conversation's own
timestamps and gets the session's `metadata` plus its `session_id`.

## Reading a session

### Python

```python
# One session: its counts, what the agent is working on, and every thought with what the agent
# said it did with it (used, already had it, all clear, or outdated).
s = await client.sessions.get_session("my-bank", session_id)
print(s.request, [f"{f.path} +{f.added} -{f.removed}" for f in s.files], s.outcomes, s.verdicts)
for thought in s.thoughts:
    print(f"#{thought.number} [{thought.trigger}] {thought.text}", thought.feedback.verdict if thought.feedback else "-")
```

### Node.js

```javascript
// One session: its counts, what the agent is working on, and every thought with what the agent
// said it did with it (used, already had it, all clear, or outdated).
const { data: s } = await sdk.getSession({
    client: apiClient,
    path: { bank_id: 'my-bank', session_id: sessionId },
});
console.log(s.request, s.files.map((f) => `${f.path} +${f.added} -${f.removed}`), s.outcomes, s.verdicts);
for (const thought of s.thoughts) {
    console.log(`#${thought.number} [${thought.trigger}] ${thought.text}`, thought.feedback?.verdict ?? '-');
}
```

### CLI

```bash
# One session: its counts, the request and files the watcher reads, and every thought with its verdict.
hindsight session get my-bank "$SESSION_ID"
```

### Go

```go
// One session: its counts, what the agent is working on, and every thought with what the agent
// said it did with it (used, already had it, all clear, or outdated).
s, _, err := client.SessionsAPI.GetSession(ctx, "my-bank", sessionID).Execute()
if err != nil {
	log.Fatalf("get: %v", err)
}
fmt.Println(s.GetRequest(), s.GetFiles(), s.GetOutcomes(), s.GetVerdicts())
for _, thought := range s.Thoughts {
	verdict := "-"
	if fb, ok := thought.GetFeedbackOk(); ok && fb != nil {
		verdict = fb.Verdict
	}
	fmt.Printf("#%d [%s] %s %s\n", thought.Number, thought.Trigger, thought.Text, verdict)
}
```

Besides its `settings` (`document`, `thoughts`, `drop_saved_turns`, `index_tool_output`, and how its
saves are retained) and the counts of the list (`message_count`, `checked_count`, `thought_count`,
`verdicts`, `turn_count`, `saved_turn_count`, `unsaved_turn_count`), a session has:

- `request`: the user's latest request, as the checks read it.
- `files`: the files the work changed so far, from your latest `state`.
- `outcomes`: how its moments ended, by outcome: `thought` (sent), `silent` (nothing worth saying),
  `repeat` (held back: already said, built only from memories an earlier thought used, or from this
  session's own turns), `error`, `skipped: <why>` and `not checked: <why>`.
- `thoughts`, oldest first: each thought's `seq`, `number`, `text`, `trigger` (what it answered:
  `request` for a user's request, `work` for a batch of the agent's work), the `turn_seq` of the turn
  that made the moment and the `from_seq` of its first turn, the `memory_ids` it used, its `source`,
  when it was written (`created_at`) and first handed to your client (`delivered_at`), and the agent's
  `feedback`: a `verdict` (`used`, `known`, `all_clear`, `outdated`) and the agent's own `reason`. Each
  thought also has its `moment` (the request, or what the agent said in the batch it answered) and its
  `trace`: the `question` reflect was asked and the `context` sent with it, the `steps` it took (`kind`,
  `ms`, `detail`, and for an LLM call its `input_tokens` and `output_tokens`, null for a decision-model
  call or a failed turn), the `memories` it read
  (`id`, `text`), its `answer`, the `quote_score`, how long reflect took (`reflect_ms`), and its
  `trace_id`: `GET .../llm-requests?trace_id=<trace_id>` lists every model call the check made, with
  its prompt and reply, when the server records them (`HINDSIGHT_API_LLM_TRACE_ENABLED`).
- `recent_moments`, oldest first: the latest 200 moments (kept `HINDSIGHT_API_SESSION_RETENTION_DAYS`,
  7 by default, like the session's turns and thoughts), each with when it ended (`at`), its `trigger`,
  its `moment` and how many `steps` it holds, the turns it spans (`from_seq` to `turn_seq`: read them
  to see what was happening), its `outcome`, how long it took (`ms`), the `thought_number` it sent, if
  any, and for a `repeat` why it was held back (`repeat_reason`), the `thought` it would have said and
  the thought it repeated (`repeat_of`).
- `turns_since_save` and `save_every_turns`: how many ended turns are waiting, and how many make a
  save (with `document` on).
- `turn_open`, `acked_thought` (the `seq` of the last thought your client delivered), `checking`,
  `created_at`, `last_event_at` and the session's `metadata`.

### Turns and why a thought came

`GET .../sessions/{session_id}/turns` returns the session's turns in `seq` order, from `from_seq`
(default 1) to `to_seq`, at most `limit` (default 100, at most 1000); `more` says turns follow. Each
turn has its `seq`, your message `id`, when the server got it (`at`) and its `content`, typed by its
`role`:

| `role` | Also has |
|---|---|
| `user` | — |
| `assistant` | `tool_calls`: `[{id, type, function: {name, arguments}}]`, and `model_call` when you sent it |
| `tool` | `tool_call_id`, `is_error`; `content` is the tool's output |

A moment and a thought carry the `turn_seq` of the turn that made the moment: read the turns around
it to see what was happening. Turns a save deleted (`drop_saved_turns`) or retention removed are not
there.

### Python

```python
# The turns in order, each typed by its role: what was said, the tools the assistant called,
# and each tool's output. Read on from the last seq + 1 while `more` is true.
page = await client.sessions.list_session_turns("my-bank", session_id, from_seq=1, limit=100)
for item in page.items:
    turn = item.actual_instance
    calls = [c.function.name for c in turn.tool_calls or []] if turn.role == "assistant" else []
    print(turn.seq, turn.role, turn.content, calls)

# Why each moment did or did not get a thought: the latest moments (with the seq of the turn that
# made each), and the steps behind each thought.
s = await client.sessions.get_session("my-bank", session_id)
for moment in s.recent_moments:
    print(moment.at, moment.turn_seq, moment.trigger, moment.moment, moment.outcome)
for thought in s.thoughts:
    print(f"#{thought.number} at {thought.moment!r} (turn {thought.turn_seq})")
    for step in thought.trace.steps if thought.trace else []:
        print(f"  {step.kind} ({step.ms}ms): {step.detail}")
```

### Node.js

```javascript
// The turns in order, each typed by its role: what was said, the tools the assistant called,
// and each tool's output. Read on from the last seq + 1 while `more` is true.
const { data: page } = await sdk.listSessionTurns({
    client: apiClient,
    path: { bank_id: 'my-bank', session_id: sessionId },
    query: { from_seq: 1, limit: 100 },
});
for (const turn of page.items) {
    const calls = turn.role === 'assistant' ? (turn.tool_calls ?? []).map((c) => c.function.name) : [];
    console.log(turn.seq, turn.role, turn.content, calls);
}

// Why each moment did or did not get a thought: the latest moments, and the steps behind each thought.
const { data: detail } = await sdk.getSession({
    client: apiClient,
    path: { bank_id: 'my-bank', session_id: sessionId },
});
for (const moment of detail.recent_moments) {
    console.log(moment.at, moment.trigger, moment.moment, moment.outcome);
}
for (const thought of detail.thoughts) {
    console.log(`#${thought.number} at ${thought.moment}`);
    for (const step of thought.trace?.steps ?? []) {
        console.log(`  ${step.kind} (${step.ms}ms): ${step.detail}`);
    }
}
```

### CLI

```bash
# The turns in order: what was said, the tools called, and each tool's output.
hindsight session turns my-bank "$SESSION_ID" --from-seq 1 --limit 100

# The latest moments, and each thought's moment; --trace adds the steps behind each thought.
hindsight session get my-bank "$SESSION_ID" --trace
```

### Go

```go
// The turns in order, each typed by its role: what was said, the tools the assistant called,
// and each tool's output. Read on from the last seq + 1 while More is true.
page, _, err := client.SessionsAPI.ListSessionTurns(ctx, "my-bank", sessionID).
	FromSeq(1).Limit(100).Execute()
if err != nil {
	log.Fatalf("turns: %v", err)
}
for _, item := range page.Items {
	switch {
	case item.UserTurn != nil:
		fmt.Println(item.UserTurn.Seq, "user:", item.UserTurn.GetContent())
	case item.AssistantTurn != nil:
		fmt.Println(item.AssistantTurn.Seq, "assistant:", item.AssistantTurn.GetContent(), len(item.AssistantTurn.ToolCalls), "tool calls")
	case item.ToolTurn != nil:
		fmt.Println(item.ToolTurn.Seq, "tool:", item.ToolTurn.GetContent())
	}
}

// Why each moment did or did not get a thought: the latest moments, and the steps behind each thought.
detail, _, err := client.SessionsAPI.GetSession(ctx, "my-bank", sessionID).Execute()
if err != nil {
	log.Fatalf("get: %v", err)
}
for _, moment := range detail.RecentMoments {
	fmt.Println(moment.At, moment.Trigger, moment.Moment, moment.Outcome)
}
for _, thought := range detail.Thoughts {
	fmt.Printf("#%d at %q\n", thought.Number, thought.GetMoment())
	if trace, ok := thought.GetTraceOk(); ok && trace != nil {
		for _, step := range trace.Steps {
			fmt.Printf("  %s (%dms): %s\n", step.Kind, step.Ms, step.GetDetail())
		}
	}
}
```

## Searching sessions

`GET .../sessions/search?q=...` finds the turns of the bank's sessions whose words match, best
first: BM25 on the server's [text-search backend](../configuration.md), the same index code as
memory recall. Text only, no embeddings. Filters: `session_ids` (repeat it), `start_date` and `end_date` (the
turn's time), `role` (`user` or `assistant`). Each hit has its `session_id`, `seq`, `role`, `at`, a
`snippet` (the words around the match) and a `score` (higher is better, comparable within one search
only); `more` says more turns matched than `limit` (default 25, at most 100). Tool outputs are searched
too, unless the session has `index_tool_output` off. A long turn is indexed by its first and last
4 KB, and on the default Postgres backend the newest 2000 matching turns are the ones ranked.

### Python

```python
# The turns of the bank's sessions whose words match, best first, with the words around each
# match. Filter by session, by time (`start_date` / `end_date`) and by role.
found = await client.sessions.search_sessions("my-bank", q="half cents rounding", role="user", limit=25)
for hit in found.hits:
    print(hit.session_id, hit.seq, hit.role, hit.snippet)
```

### Node.js

```javascript
// The turns of the bank's sessions whose words match, best first, with the words around each
// match. Filter by session, by time (`start_date` / `end_date`) and by role.
const { data: found } = await sdk.searchSessions({
    client: apiClient,
    path: { bank_id: 'my-bank' },
    query: { q: 'half cents rounding', role: 'user', limit: 25 },
});
for (const hit of found.hits) {
    console.log(hit.session_id, hit.seq, hit.role, hit.snippet);
}
```

### CLI

```bash
# The turns of the bank's sessions whose words match, best first (--session, --from, --to, --role filter).
hindsight session search my-bank "half cents rounding" --role user --limit 25
```

### Go

```go
// The turns of the bank's sessions whose words match, best first, with the words around each
// match. Filter by session, by time (From / To) and by role.
found, _, err := client.SessionsAPI.SearchSessions(ctx, "my-bank").
	Q("half cents rounding").Role("user").Limit(25).Execute()
if err != nil {
	log.Fatalf("search: %v", err)
}
for _, hit := range found.Hits {
	fmt.Println(hit.SessionId, hit.Seq, hit.Role, hit.Snippet)
}
```

## Changing a session's flags

`PATCH .../sessions/{session_id}` with any of `document`, `thoughts`, `drop_saved_turns` and
`index_tool_output`; the ones left out stay. It returns the session's summary. Turning `document`
on later saves the turns kept so far; `index_tool_output` applies to the turns that come after.

### Python

```python
# Change a session's flags later: here, stop the thoughts and keep saving the conversation.
s = await client.sessions.update_session("my-bank", session_id, SessionUpdateRequest(thoughts=False))
print(s.settings.document, s.settings.thoughts, s.settings.drop_saved_turns, s.settings.index_tool_output)
```

### Node.js

```javascript
// Change a session's flags later: here, stop the thoughts and keep saving the conversation.
const { data: updated } = await sdk.updateSession({
    client: apiClient,
    path: { bank_id: 'my-bank', session_id: sessionId },
    body: { thoughts: false },
});
console.log(updated.settings.document, updated.settings.thoughts, updated.settings.drop_saved_turns, updated.settings.index_tool_output);
```

### CLI

```bash
# Change a session's flags later: here, stop the thoughts and keep saving the conversation.
hindsight session update my-bank "$SESSION_ID" --thoughts false
```

### Go

```go
// Change a session's flags later: here, stop the thoughts and keep saving the conversation.
flags := hindsight.SessionUpdateRequest{}
flags.SetThoughts(false)
updated, _, err := client.SessionsAPI.UpdateSession(ctx, "my-bank", sessionID).
	SessionUpdateRequest(flags).Execute()
if err != nil {
	log.Fatalf("update: %v", err)
}
fmt.Println(updated.Settings.GetDocument(), updated.Settings.GetThoughts(), updated.Settings.GetDropSavedTurns(), updated.Settings.GetIndexToolOutput())
```

## Listing and deleting

`GET .../sessions` lists the bank's sessions, most recently active first, with their counts and the
bank's totals: `limit` (default 50, at most 500), `offset`, `start_date` and `end_date` (when the
session was last active), and `q`, a case-insensitive match on the session id, where a thought number
(`#123` or `123`) finds the session that got that thought. `DELETE .../sessions/{session_id}` deletes
the session, its turns and its thoughts; the document it saved into memory stays.

### Python

```python
sessions = await client.sessions.list_sessions("my-bank", limit=20)
for s in sessions.items:
    print(s.session_id, s.last_event_at, s.thought_count)
```

### Node.js

```javascript
const { data: sessions } = await sdk.listSessions({
    client: apiClient,
    path: { bank_id: 'my-bank' },
    query: { limit: 20 },
});
for (const s of sessions.items) {
    console.log(s.session_id, s.last_event_at, s.thought_count);
}
```

### CLI

```bash
hindsight session list my-bank
```

### Go

```go
sessions, _, err := client.SessionsAPI.ListSessions(ctx, "my-bank").Limit(20).Execute()
if err != nil {
	log.Fatalf("list: %v", err)
}
for _, s := range sessions.Items {
	fmt.Println(s.SessionId, s.GetLastEventAt(), s.ThoughtCount)
}
```

### Python

```python
# Deletes the session. The document it saved stays: that is memory now.
await client.sessions.delete_session("my-bank", session_id)
```

### Node.js

```javascript
// Deletes the session. The document it saved stays: that is memory now.
await sdk.deleteSession({ client: apiClient, path: { bank_id: 'my-bank', session_id: sessionId } });
```

### CLI

```bash
# Deletes the session. The document it saved stays: that is memory now.
hindsight session delete my-bank "$SESSION_ID" -y
```

### Go

```go
// Deletes the session. The document it saved stays: that is memory now.
if _, _, err := client.SessionsAPI.DeleteSession(ctx, "my-bank", sessionID).Execute(); err != nil {
	log.Fatalf("delete: %v", err)
}
```

## Access

Sessions go through the same extension hooks as other bank reads and writes
(`append_session`, `update_session`, `delete_session`; `list_sessions`, `get_session` (also
for turns), `search_sessions`). A caller confined to a tag scope is refused (`403`): the checks search the
whole bank, so the thoughts could carry memories outside the caller's tags.

## Configuration

| Variable | What it does | Default |
|---|---|---|
| `HINDSIGHT_API_ENABLE_SESSIONS` | The sessions endpoints and MCP tools | `true` |
| `HINDSIGHT_API_SESSION_RETENTION_DAYS` | Days turns, moments and thoughts are kept; `0` keeps them forever. Unsaved turns of a session with `document` on are never removed | `7` |
| `HINDSIGHT_API_SESSION_CHECK_QUIET_MS` | A moment is checked once the session has been quiet this long | `1000` |
| `HINDSIGHT_API_SESSION_CHECK_MAX_WAIT_MS` | ...or at the latest this long after the moment appeared | `3000` |
| `HINDSIGHT_API_SESSION_IDLE_MS` | A session quiet this long is idle: its turns not saved yet are saved | `600000` |
| `HINDSIGHT_API_SESSION_SAVE_EVERY_TURNS` | With `document` on, the conversation is saved once this many turns have ended since the last save | `10` |
| `HINDSIGHT_API_SESSION_DOCUMENT`, `_THOUGHTS`, `_DROP_SAVED_TURNS`, `_INDEX_TOOL_OUTPUT` | A new session's flags when its first append does not set them; per bank as `session_document`, ... | `true`, `false`, `false`, `true` |
| `HINDSIGHT_API_SESSION_RETENTION_DAYS` | How many days the sessions' turns, moments and thoughts are kept; `0` keeps them forever. A turn not saved into the session's document yet is never removed, and the session itself stays, with its counts. Per bank as `session_retention_days` | `7` |

A bank's own values, the four flags and its retention, are set in the bank config
(`PATCH /v1/default/banks/{bank_id}/config`), or in the Control Plane under **Bank Configuration →
Sessions**, where **Keep turns for (days)** is the retention.

The checks use reflect's [decision model](../configuration.md#decision-model) when one is set: it drops
the memories that do not bear on the moment before the answer is written. Without one, the first LLM
call names the first search itself.

The [coding-agents plugin](../../sdks/integrations/coding-agents.md) (0.10.1 and later) streams every
harness's sessions through this API, and [Hermes](../../sdks/integrations/hermes.md) (2.1.0 and later) its
conversations; both have it on by default and thoughts off. Agents can also read sessions through the
[MCP server](../mcp-server.md): `list_sessions` (up to 50), `search_sessions` (up to 25 hits) and
`get_session` (up to 60 turns or 32,768 characters per call), all read-only.
