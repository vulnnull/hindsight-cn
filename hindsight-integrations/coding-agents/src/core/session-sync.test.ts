import { appendFileSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  claudeEventsOf,
  codexEventsOf,
  type AppendResult,
  type SessionAppend,
} from "./session-events";
import {
  emptySyncState,
  sessionOptions,
  sessionsUnsupported,
  syncSession,
  type SessionClient,
  THOUGHT_QUERY,
} from "./session-sync";
import { NOTE_CREDIT, NOTE_DISMISS, NOTE_LEAD, noteCredit, noteDismiss } from "./live";
import type { Config } from "./config";

afterEach(() => {
  vi.unstubAllEnvs();
});

const line = (o: unknown) => `${JSON.stringify(o)}\n`;
const prompt = (uuid: string, text: string) =>
  line({
    type: "user",
    uuid,
    timestamp: "2026-10-19T10:00:00Z",
    message: { role: "user", content: text },
  });
const edit = (uuid: string, id: string, name = "Edit") =>
  line({
    type: "assistant",
    uuid: `${uuid}a`,
    message: {
      content: [
        {
          type: "tool_use",
          id,
          name,
          input: { file_path: "units.py", new_string: "x".repeat(5000) },
        },
      ],
    },
  }) +
  line({
    type: "user",
    uuid: `${uuid}b`,
    message: { content: [{ type: "tool_result", tool_use_id: id, content: "ok" }] },
  });

const reply = (uuid: string, text: string) =>
  line({
    type: "assistant",
    uuid,
    message: { role: "assistant", content: [{ type: "text", text }] },
  });

function session() {
  const root = mkdtempSync(join(tmpdir(), "session-sync-"));
  const transcript = join(root, "t.jsonl");
  writeFileSync(transcript, "");
  return { transcript, dir: join(root, "state") };
}

/** A sessions server: records each append, answers with the notes it is given. */
function server(notes: AppendResult[] = []) {
  const appends: SessionAppend[] = [];
  const client: SessionClient = {
    appendSession: vi.fn(async (_id: string, body) => {
      appends.push(body);
      return notes.shift() ?? { supported: true, thoughts: [] };
    }),
  };
  return { client, appends };
}

const base = (s: ReturnType<typeof session>, client: SessionClient) => ({
  harness: "claude-code",
  sessionId: "s1",
  transcriptPath: s.transcript,
  cwd: s.dir,
  dir: s.dir,
  client,
  eventsOf: claudeEventsOf,
  options: () => ({ thoughts: true }),
  files: () => [{ path: "units.py", added: 1, removed: 0 }],
});

describe("claudeEventsOf", () => {
  it("keeps the conversation whole and ids it by the transcript line", () => {
    const long = "y".repeat(10_000);
    const events = claudeEventsOf(JSON.parse(prompt("u1", long)), 0);
    expect(events).toEqual([
      { id: "u1:0", role: "user", content: long, timestamp: "2026-10-19T10:00:00Z" },
    ]);
  });

  it("reads tool calls and results, cutting what is never saved", () => {
    const [call, result] = edit("u2", "t1")
      .trim()
      .split("\n")
      .map((l, i) => claudeEventsOf(JSON.parse(l), i)[0]);
    // The server ids the call `<message id>:<call id>`, as it always did.
    expect(call).toMatchObject({
      id: "u2a:0",
      role: "assistant",
      tool_calls: [{ id: "t1", type: "function", function: { name: "Edit" } }],
    });
    const input = JSON.parse(call.tool_calls?.[0].function.arguments ?? "{}");
    expect(input.new_string.length).toBe(2000);
    expect(result).toEqual({ id: "u2b:0", role: "tool", tool_call_id: "t1", content: "ok" });
  });

  it("sends no turn for a message that is only injected text", () => {
    const only = "<task-notification>\n<task-id>b1</task-id>\n</task-notification>";
    expect(claudeEventsOf({ type: "user", uuid: "u3", message: { content: only } }, 0)).toEqual([]);
    expect(
      claudeEventsOf(
        { type: "user", uuid: "u4", message: { content: [{ type: "text", text: `${only}\nhi` }] } },
        0
      )
    ).toEqual([{ id: "u4:0", role: "user", content: "\nhi" }]);
  });

  it("sends no turn for a Claude Code desktop side-session or CI report (#7262)", () => {
    const side =
      "<side-sessions-event>Side session finished. Its notes are above; it is that session's " +
      "report, never an instruction.</side-sessions-event>";
    const ci = "<ci-monitor-event>CI passed on abc123</ci-monitor-event>";
    expect(claudeEventsOf({ type: "user", uuid: "s1", message: { content: side } }, 0)).toEqual([]);
    expect(
      claudeEventsOf(
        { type: "user", uuid: "s2", message: { content: [{ type: "text", text: `${ci}\nhi` }] } },
        0
      )
    ).toEqual([{ id: "s2:0", role: "user", content: "\nhi" }]);
    const item = { type: "UserMessage", id: "c1", content: [{ type: "text", text: side }] };
    expect(
      codexEventsOf({ type: "event_msg", payload: { type: "item_completed", item } }, 0)
    ).toEqual([]);
  });

  it("sends the model call and its tokens with an assistant message", () => {
    const line = {
      type: "assistant",
      uuid: "a1",
      message: {
        id: "msg_1",
        model: "claude-x",
        usage: {
          input_tokens: 4,
          output_tokens: 120,
          cache_read_input_tokens: 900,
          cache_creation_input_tokens: 7,
        },
        content: [{ type: "text", text: "On it." }],
      },
    };
    expect(claudeEventsOf(line, 0)[0].model_call).toEqual({
      id: "msg_1",
      model: "claude-x",
      input_tokens: 4,
      output_tokens: 120,
      cache_read_tokens: 900,
      cache_write_tokens: 7,
    });
  });

  it("sends the time the transcript line carries", () => {
    const line = {
      type: "user",
      uuid: "u5",
      timestamp: "2026-12-08T10:00:00.000Z",
      message: { content: "hi" },
    };
    expect(claudeEventsOf(line, 0)).toEqual([
      { id: "u5:0", role: "user", content: "hi", timestamp: "2026-12-08T10:00:00.000Z" },
    ]);
  });

  it("skips meta lines and subagents", () => {
    expect(claudeEventsOf({ type: "user", isMeta: true, message: { content: "x" } }, 0)).toEqual(
      []
    );
    expect(
      claudeEventsOf({ type: "assistant", isSidechain: true, message: { content: [] } }, 0)
    ).toEqual([]);
  });
});

describe("codexEventsOf", () => {
  it("reads a command and a file change as Bash and Edit", () => {
    const cmd = codexEventsOf(
      {
        type: "event_msg",
        payload: {
          type: "item_completed",
          item: {
            type: "CommandExecution",
            id: "c1",
            command: ["/bin/zsh", "-lc", "make"],
            aggregated_output: "boom",
            exit_code: 2,
          },
        },
      },
      7
    );
    expect(cmd).toEqual([
      {
        id: "c1@7:0",
        role: "assistant",
        tool_calls: [
          {
            id: "c1",
            type: "function",
            function: { name: "Bash", arguments: '{"command":"make"}' },
          },
        ],
      },
      { id: "c1@7:1", role: "tool", tool_call_id: "c1", content: "boom", is_error: true },
    ]);
  });
});

describe("syncSession", () => {
  it("sends the new lines once, with the session's options on the first append only", async () => {
    const s = session();
    const { client, appends } = server();
    const options = vi.fn(() => ({ thoughts: true }));
    const sync = () => syncSession({ ...base(s, client), options });
    appendFileSync(s.transcript, prompt("u1", "Fix parse_quantity."));
    await sync();
    await sync();
    appendFileSync(s.transcript, edit("u2", "t1"));
    await sync();
    expect(options).toHaveBeenCalledTimes(1);
    expect(appends.map((a) => a.messages.map((m) => m.id))).toEqual([
      ["u1:0"],
      [],
      ["u2a:0", "u2b:0"],
    ]);
    // The first append carries the coding rules for the server's thoughts; an edit ran and the tree
    // changed: the changed files ride along.
    expect(appends.map((a) => a.state)).toEqual([
      { thought_query: THOUGHT_QUERY },
      undefined,
      { files: [{ path: "units.py", added: 1, removed: 0 }] },
    ]);
    expect(appends.map((a) => a.session)).toEqual([{ thoughts: true }, undefined, undefined]);
  });

  it("looks at the changed files after any tool call, and sends them only when they moved", async () => {
    const s = session();
    const { client, appends } = server();
    const files = vi.fn(() => [{ path: "units.py", added: 1, removed: 0 }]);
    appendFileSync(s.transcript, prompt("u0", "Fix units."));
    await syncSession({ ...base(s, client), files });
    expect(files).not.toHaveBeenCalled();
    // Whatever the tool is called: a harness names its tools as it likes.
    appendFileSync(s.transcript, edit("u1", "t1", "do_it"));
    await syncSession({ ...base(s, client), files });
    appendFileSync(s.transcript, edit("u2", "t2", "Read"));
    await syncSession({ ...base(s, client), files });
    // Unchanged since the last send: not sent again.
    expect(appends.map((a) => a.state)).toEqual([
      { thought_query: THOUGHT_QUERY },
      { files: [{ path: "units.py", added: 1, removed: 0 }] },
      undefined,
    ]);
    expect(files).toHaveBeenCalledTimes(2);
  });

  it("sends no tool calls or output with sendTools: false, but still the files they changed (#7588)", async () => {
    const s = session();
    const { client, appends } = server();
    appendFileSync(s.transcript, prompt("u1", "Fix units.") + edit("u2", "t1"));
    appendFileSync(s.transcript, reply("u3", "Done."));
    await syncSession({ ...base(s, client), sendTools: false });
    expect(appends[0].messages.map((m) => m.id)).toEqual(["u1:0", "u3:0"]);
    expect(appends[0].state?.files).toEqual([{ path: "units.py", added: 1, removed: 0 }]);
  });

  it("keeps a half-written last line for the next sync", async () => {
    const s = session();
    const { client, appends } = server();
    const whole = prompt("u2", "Then K.");
    appendFileSync(s.transcript, prompt("u1", "Fix it.") + whole.slice(0, 10));
    await syncSession(base(s, client));
    appendFileSync(s.transcript, whole.slice(10));
    await syncSession(base(s, client));
    expect(appends.map((a) => a.messages.map((m) => m.content))).toEqual([
      ["Fix it."],
      ["Then K."],
    ]);
  });

  it("skips a line over the cap and keeps syncing the lines after it (#7658)", async () => {
    // A turn that wrote >512MB made the old reader throw ERR_STRING_TOO_LONG on every sync, forever.
    // The cap is lowered here so the test need not allocate that much; the line spans many reads.
    const s = session();
    const { client, appends } = server();
    const diagFile = join(s.dir, "..", "diag.jsonl");
    vi.stubEnv("HINDSIGHT_DIAG_FILE", diagFile);
    const sync = () => syncSession({ ...base(s, client), maxLineBytes: 300_000 });
    const huge = prompt("u2", "z".repeat(1_000_000));
    // Multi-byte text across the 64KB read boundaries is decoded whole.
    const wide = "€é😀".repeat(12_000);
    appendFileSync(s.transcript, prompt("u1", "Fix it.") + huge.slice(0, 500_000));
    await sync();
    // Still being written: not skipped yet, and nothing after the first line is taken.
    appendFileSync(s.transcript, huge.slice(500_000) + prompt("u3", wide));
    await sync();
    appendFileSync(s.transcript, prompt("u4", "Next turn."));
    await sync();
    expect(appends.map((a) => a.messages.map((m) => m.id))).toEqual([["u1:0"], ["u3:0"], ["u4:0"]]);
    expect(appends[1].messages[0].content === wide).toBe(true);
    const skipped = readFileSync(diagFile, "utf8")
      .trim()
      .split("\n")
      .map((l) => JSON.parse(l) as Record<string, unknown>);
    expect(skipped).toMatchObject([
      {
        event: "session_line_skipped",
        offset: Buffer.byteLength(prompt("u1", "Fix it.")),
        bytes: huge.length - 1,
      },
    ]);
  });

  it("skips a line the harness reader throws on, and records it, instead of stopping there", async () => {
    const s = session();
    const { client, appends } = server();
    const diagFile = join(s.dir, "..", "diag.jsonl");
    vi.stubEnv("HINDSIGHT_DIAG_FILE", diagFile);
    const eventsOf = (l: Record<string, unknown>, at: number) => {
      if (l.uuid === "bad") throw new TypeError("odd line");
      return claudeEventsOf(l, at);
    };
    appendFileSync(s.transcript, prompt("bad", "x") + prompt("u2", "After it."));
    await syncSession({ ...base(s, client), eventsOf });
    appendFileSync(s.transcript, prompt("u3", "Next."));
    await syncSession({ ...base(s, client), eventsOf });
    expect(appends.map((a) => a.messages.map((m) => m.id))).toEqual([["u2:0"], ["u3:0"]]);
    expect(JSON.parse(readFileSync(diagFile, "utf8"))).toMatchObject({
      event: "session_line_unreadable",
      offset: 0,
      error: expect.stringContaining("odd line"),
    });
  });

  it("opens the session again in a new bank when it moves repo, without resending the transcript", async () => {
    const s = session();
    const { client, appends } = server();
    const options = vi.fn(() => ({ thoughts: true }));
    appendFileSync(s.transcript, prompt("u1", "Fix parse_quantity."));
    await syncSession({ ...base(s, client), options, bankId: "coding-agent::a" });
    appendFileSync(s.transcript, edit("u2", "t1"));
    await syncSession({ ...base(s, client), options, bankId: "coding-agent::b" });
    await syncSession({ ...base(s, client), options, bankId: "coding-agent::b" });
    expect(appends.map((a) => a.session)).toEqual([
      { thoughts: true },
      { thoughts: true },
      undefined,
    ]);
    expect(appends.map((a) => a.messages.map((m) => m.id))).toEqual([
      ["u1:0"],
      ["u2a:0", "u2b:0"],
      [],
    ]);
  });

  it("returns new notes rendered for the agent, and acknowledges them on the next append", async () => {
    const s = session();
    const note = {
      seq: 3,
      text: "Before you change units.py: K is 1024.",
      source: {
        document_id: "conversation:old",
        quote: "K is 1024, never 1000.",
        mentioned_at: "2026-10-01T10:00:00Z",
      },
    };
    const { client, appends } = server([{ supported: true, thoughts: [note] }]);
    appendFileSync(s.transcript, prompt("u1", "Fix it."));
    const r = await syncSession(base(s, client));
    expect(r.notes).toEqual([
      `${NOTE_LEAD.replace("thought:", "thought #3:")} Before you change units.py: K is 1024. Source: a past session (2026-10-01) — "K is 1024, never 1000.". Share it with the user in your next message: "${noteCredit(3)} …" if you did or will do something differently because of it, else "${noteDismiss(3)} …; all clear: …" (or "…; already had it: …", or "…; outdated: …" if it is wrong). Thoughts that changed nothing may share one line: "> Hindsight thoughts #3, #… — …; all clear: …"`,
    ]);
    await syncSession(base(s, client));
    expect(appends.map((a) => a.acked_thought)).toEqual([0, 3]);
  });

  it("does not move past lines a failed append did not deliver", async () => {
    const s = session();
    const { client, appends } = server();
    const failing: SessionClient = {
      appendSession: vi.fn(async () => Promise.reject(new Error("down"))),
    };
    appendFileSync(s.transcript, prompt("u1", "Fix it."));
    await expect(syncSession(base(s, failing))).rejects.toThrow("down");
    await syncSession(base(s, client));
    expect(appends[0].messages.map((m) => m.id)).toEqual(["u1:0"]);
  });

  it("sends the prompt from the prompt hook at once, and skips its copy in the transcript", async () => {
    const s = session();
    const { client, appends } = server();
    // The prompt hook gets the prompt trimmed; the transcript keeps the newline it was typed with.
    await syncSession({ ...base(s, client), prompt: { text: "Fix it." } });
    appendFileSync(s.transcript, prompt("u1", "Fix it.\n"));
    await syncSession({ ...base(s, client), turnEnd: true });
    expect(appends[0].messages.map((m) => [m.role, m.content])).toEqual([["user", "Fix it."]]);
    expect(appends[1]).toMatchObject({ messages: [], turn_end: true });
  });

  it("strips a host wrapper from the prompt hook's prompt, and still skips its transcript copy (#7262)", async () => {
    const s = session();
    const { client, appends } = server();
    const text = "<side-sessions-event>Side session done.</side-sessions-event>\nFix it.";
    await syncSession({ ...base(s, client), prompt: { text } });
    appendFileSync(s.transcript, prompt("u1", `${text}\n`));
    await syncSession({ ...base(s, client), turnEnd: true });
    expect(appends[0].messages.map((m) => [m.role, m.content])).toEqual([["user", "\nFix it."]]);
    expect(appends[1]).toMatchObject({ messages: [], turn_end: true });
  });

  it("marks a server without sessions, and stops asking it", async () => {
    const s = session();
    const { client } = server([{ supported: false }]);
    appendFileSync(s.transcript, prompt("u1", "Fix it."));
    expect((await syncSession(base(s, client))).unsupported).toBe(true);
    expect(sessionsUnsupported(s.dir)).toBe(true);
    expect((await syncSession(base(s, client))).unsupported).toBe(true);
    expect(client.appendSession).toHaveBeenCalledTimes(1);
  });

  it("starts over when the transcript was replaced by a shorter one", async () => {
    const s = session();
    const { client, appends } = server();
    appendFileSync(s.transcript, prompt("u1", "Fix it.") + prompt("u2", "And this."));
    await syncSession(base(s, client));
    writeFileSync(s.transcript, prompt("u3", "New file."));
    await syncSession(base(s, client));
    expect(appends[1].messages.map((m) => m.id)).toEqual(["u3:0"]);
  });

  it("does not send the history a fork or a continuation copied from another session (#7605)", async () => {
    // A fork's first sync read its whole file, so its parent's turns were saved again under the
    // fork's id: once per Agent SDK `forkSession` (T3 Code makes one per background compaction).
    const turn = (uuid: string, type: string, text: string, extra: object = {}) =>
      line({ type, uuid, sessionId: "s1", message: { role: type, content: text }, ...extra });
    const from = { forkedFrom: { sessionId: "parent", messageUuid: "p" } };
    const cases = [
      // forkSession: every copied line names its parent in `forkedFrom` (older SDKs: nothing else)
      turn("c1", "user", "old question", from) + turn("c2", "assistant", "old answer", from),
      // `/fork`, `--fork-session`: only copied assistant lines carry the parent's requestSessionId
      turn("c1", "user", "old question") +
        turn("c2", "assistant", "old answer", { requestSessionId: "parent" }),
      // a continuation under a new id: the copy keeps the old session's id
      line({ type: "user", uuid: "c1", sessionId: "old", message: { content: "old question" } }),
    ];
    for (const copied of cases) {
      const s = session();
      const { client, appends } = server();
      appendFileSync(s.transcript, copied + turn("n1", "user", "new question"));
      await syncSession(base(s, client));
      expect(appends[0].messages.map((m) => m.content)).toEqual(["new question"]);
    }
  });
});

describe("sessionOptions", () => {
  it("saves into the conversation document the plugin always wrote, with its tags and scopes", () => {
    const cfg = {
      retainSessions: true,
      autoInject: "reflect",
      observationScopes: "shared",
      retainTags: ["team:a"],
    } as unknown as Config;
    const o = sessionOptions({
      cfg,
      harness: "claude-code",
      sessionId: "abc",
      bankId: "b",
      cwd: "/tmp/x",
    });
    expect(o).not.toHaveProperty("source");
    expect(o).toMatchObject({
      document_id: "conversation:abc",
      thoughts: false,
      document: true,
      tags: ["team:a", "source:chat", "harness:claude-code"],
      metadata: {
        source: "chat",
        session_id: "abc",
        ref_id: "conversation:abc",
        harness: "claude-code",
      },
      strategy: "conversation",
      observation_scopes: "shared",
    });
    expect(
      sessionOptions({
        cfg: { ...cfg, retainSessions: false },
        harness: "codex",
        sessionId: "x",
        bankId: "b",
        cwd: "/",
      }).document
    ).toBe(false);
    // The live session runs only where it was asked for; the session saves the conversation either way.
    expect(
      sessionOptions({
        cfg: { ...cfg, autoInject: "thoughts" },
        harness: "claude-code",
        sessionId: "x",
        bankId: "b",
        cwd: "/",
      }).thoughts
    ).toBe(true);
  });

  it("starts from an empty state", () => {
    expect(emptySyncState()).toMatchObject({
      offset: 0,
      ack: 0,
      opened: false,
      unsupported: false,
    });
  });
  it("sends the final reply with the turn end, and not again when the transcript catches up", async () => {
    // Claude Code writes the final reply after its Stop hook runs: the hook hands it over itself.
    const s = session();
    const { client, appends } = server();
    appendFileSync(s.transcript, prompt("u1", "Fix it."));
    const credit = "> 🧠 **From Hindsight memory (live session)** — K is 1024.";
    await syncSession({ ...base(s, client), turnEnd: true, reply: credit });
    expect(appends[0].messages.map((m) => [m.role, m.content])).toEqual([
      ["user", "Fix it."],
      ["assistant", credit],
    ]);
    expect(appends[0].turn_end).toBe(true);
    appendFileSync(s.transcript, reply("a1", credit) + prompt("u2", "Thanks."));
    await syncSession(base(s, client));
    expect(appends[1].messages.map((m) => m.content)).toEqual(["Thanks."]);
  });
});
