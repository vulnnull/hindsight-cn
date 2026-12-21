/**
 * The opencode2 adapter's hook wiring, driven against a fake plugin context.
 *
 * The shapes here are the ones a live opencode2 (0.0.0-beta-18743) actually hands a plugin, so
 * these tests fail if the v2 contract we mapped onto RuntimeCore drifts under us: v2 offers no
 * "your hook never fired" signal, so a silently mis-wired hook is otherwise indistinguishable from
 * an agent with no memory.
 */
import { isAbsolute } from "node:path";
import { describe, expect, it, vi } from "vitest";
import type { RuntimeCore } from "../core/runtime";
import type { ToolSpec } from "../core/page-tools";
import { wireOpencode2Runtime } from "./opencode2";

type PromptHook = (input: { sessionID: string; prompt?: { text?: string } }) => Promise<void>;
type ToolDraft = { add(tool: Record<string, unknown>): void };

/**
 * A fake ctx that records what the adapter registers and lets a test drive each hook.
 *
 * Events are pushed by the test through `emit`, never queued up front: the write-back is gated on
 * ids the prompt hook admitted, so a test that cannot say "these hooks ran, THEN this event
 * arrived" would be asserting on a race rather than on the guard.
 */
function fakeContext() {
  const hooks: Record<string, unknown> = {};
  const tools: Record<string, any>[] = [];
  const skills: Record<string, any>[] = [];
  let subscribeSignal: AbortSignal | undefined;
  const contextCalls: string[] = [];
  const synthetics: Record<string, unknown>[] = [];
  const pending: unknown[] = [];
  let waiting: (() => void) | undefined;
  /** Where the host says each session lives; a session missing here makes `session.get` fail. */
  const sessionDirs: Record<string, string> = {};
  const getCalls: string[] = [];
  return {
    sessionDirs,
    getCalls,
    tools,
    skills,
    contextCalls,
    synthetics,
    hooks,
    prompt: () => hooks.prompt as PromptHook,
    /** Deliver events to the adapter's subscription, then let its loop drain. */
    async emit(...events: unknown[]) {
      for (const e of events) {
        pending.push(e);
        waiting?.();
      }
      // Two macrotask hops: one to hand each event to the loop, one for its handler to run.
      await new Promise((r) => setTimeout(r, 0));
      await new Promise((r) => setTimeout(r, 0));
    },
    get subscribeSignal() {
      return subscribeSignal;
    },
    ctx: {
      location: { directory: "/proj" },
      session: {
        get: async ({ sessionID }: { sessionID: string }) => {
          getCalls.push(sessionID);
          const directory = sessionDirs[sessionID];
          if (!directory) throw new Error(`no session ${sessionID}`);
          return { id: sessionID, location: { directory } };
        },
        hook: async (name: string, cb: unknown) => {
          hooks[name] = cb;
          return { dispose: async () => {} };
        },
        context: async ({ sessionID }: { sessionID: string }) => {
          contextCalls.push(sessionID);
          return [{ type: "user", text: "hi" }];
        },
        synthetic: async (input: Record<string, unknown>) => {
          synthetics.push(input);
          return { id: "msg_synthetic", type: "synthetic" };
        },
      },
      tool: {
        transform: async (cb: (draft: ToolDraft) => void) => {
          cb({ add: (t) => tools.push(t as Record<string, any>) });
          return { dispose: async () => {} };
        },
      },
      skill: {
        transform: async (cb: (draft: { add(skill: Record<string, any>): void }) => void) => {
          cb({ add: (s) => skills.push(s) });
          return { dispose: async () => {} };
        },
      },
      event: {
        subscribe: (opts?: { signal?: AbortSignal }) => {
          subscribeSignal = opts?.signal;
          return (async function* () {
            while (!opts?.signal?.aborted) {
              if (!pending.length) await new Promise<void>((r) => (waiting = r));
              while (pending.length) yield pending.shift();
            }
          })();
        },
      },
    } as never,
  };
}

function fakeCore(overrides: Partial<Record<string, unknown>> = {}) {
  const spec: ToolSpec = {
    name: "hindsight_recall",
    description: "recall",
    inputSchema: {},
    annotations: {
      readOnlyHint: true,
      destructiveHint: false,
      idempotentHint: true,
      openWorldHint: false,
    },
    handler: async () => ({ content: [{ type: "text", text: "ok" }] }),
  };
  const core = {
    harness: "opencode2",
    toolSpecs: () => [spec],
    setTranscriptSource: vi.fn(),
    onPrompt: vi.fn(async () => {}),
    getInjection: vi.fn(() => "<hindsight_memories>remember</hindsight_memories>"),
    onSessionIdle: vi.fn(async () => {}),
    onCompacted: vi.fn(),
    flush: vi.fn(async () => {}),
    ...overrides,
  };
  return core as unknown as RuntimeCore & typeof core;
}

describe("opencode2 adapter", () => {
  it("registers every hindsight tool with codemode disabled", async () => {
    // NOT decoration: a v2 tool left on the default is only reachable through the host's `execute`
    // code-execution tool, so a model calling it by name — which is what the skill and the injected
    // preamble tell it to do — gets "Unknown tool: hindsight_recall".
    const fake = fakeContext();
    await wireOpencode2Runtime(fakeCore(), fake.ctx);
    expect(fake.tools).toHaveLength(1);
    expect(fake.tools[0].name).toBe("hindsight_recall");
    expect(fake.tools[0].options).toEqual({ codemode: false });
    // v2 wants a whole schema, not v1's raw Zod shape.
    expect(typeof fake.tools[0].input?.parse).toBe("function");
  });

  it("registers both packaged companion skills in the host's registry", async () => {
    // opencode2 owns no skills DIRECTORY (core/skill-dirs.ts), so the installer has nowhere to drop
    // a copy: without this registration an opencode2-only user gets the tools and no skill (#4352).
    const fake = fakeContext();
    await wireOpencode2Runtime(fakeCore(), fake.ctx);
    expect(fake.skills.map((s) => s.id)).toEqual([
      "hindsight-coding-agent",
      "hindsight-coding-agent-setup",
    ]);
    for (const skill of fake.skills) {
      expect(skill.name).toBe(skill.id);
      expect(skill.path).toMatch(new RegExp(`skill[\\\\/]${skill.id}[\\\\/]SKILL\\.md$`));
      // opencode v2 requires an absolute `path`; a draft without one disables the plugin (#4732).
      expect(isAbsolute(skill.path)).toBe(true);
      expect(skill.description).toContain("Hindsight");
      expect(skill.content).toContain("Hindsight Coding-Agent Memory");
      // Frontmatter is split out, not handed to the host as part of the body.
      expect(skill.content.startsWith("---")).toBe(false);
    }
  });

  it("keeps the session wired when the host rejects the skill", async () => {
    // Fail-open like every other seam here: losing the skill must never cost the memory.
    const fake = fakeContext();
    (fake.ctx as unknown as { skill: unknown }).skill = {
      transform: async () => {
        throw new Error("no skill domain");
      },
    };
    const core = fakeCore();
    await wireOpencode2Runtime(core, fake.ctx);
    await fake.prompt()({ sessionID: "ses_1", prompt: { text: "still recalls" } });
    expect(core.onPrompt).toHaveBeenCalledWith("ses_1", "still recalls");
  });

  it("surfaces a tool's MCP-shaped result as v2 text content", async () => {
    const fake = fakeContext();
    await wireOpencode2Runtime(fakeCore(), fake.ctx);
    await expect(fake.tools[0].execute({})).resolves.toEqual({ content: "ok" });
  });

  it("recalls on the user's prompt text", async () => {
    const fake = fakeContext();
    const core = fakeCore();
    await wireOpencode2Runtime(core, fake.ctx);
    await fake.prompt()({ sessionID: "ses_1", prompt: { text: "why do we retry?" } });
    expect(core.onPrompt).toHaveBeenCalledWith("ses_1", "why do we retry?");
  });

  it("adds this turn's injection as a synthetic message, never to the system prompt", async () => {
    // The block changes between turns, so a system prompt carrying it broke the provider's prefix
    // cache (#5914). No `context` hook means nothing of ours can reach the system prompt.
    const fake = fakeContext();
    const core = fakeCore();
    await wireOpencode2Runtime(core, fake.ctx);
    await fake.prompt()({ sessionID: "ses_1", prompt: { text: "why do we retry?" } });
    expect(core.getInjection).toHaveBeenCalledWith("ses_1");
    expect(fake.synthetics).toEqual([
      {
        sessionID: "ses_1",
        text: "<hindsight_memories>remember</hindsight_memories>",
        description: "Hindsight memory",
        resume: false,
      },
    ]);
    expect(fake.hooks.context).toBeUndefined();
  });

  it("adds no message when there is nothing to inject", async () => {
    const fake = fakeContext();
    await wireOpencode2Runtime(fakeCore({ getInjection: () => undefined }), fake.ctx);
    await fake.prompt()({ sessionID: "ses_1", prompt: { text: "hi" } });
    expect(fake.synthetics).toEqual([]);
  });

  it("keeps the prompt going when the host rejects the synthetic message", async () => {
    const fake = fakeContext();
    (fake.ctx as unknown as { session: { synthetic: unknown } }).session.synthetic = async () => {
      throw new Error("no synthetic");
    };
    await wireOpencode2Runtime(fakeCore(), fake.ctx);
    await expect(
      fake.prompt()({ sessionID: "ses_1", prompt: { text: "hi" } })
    ).resolves.toBeUndefined();
  });

  it("writes back on BOTH idle signals and ignores everything else", async () => {
    // The interactive TUI settles on session.idle; a one-shot `opencode2 run` exits before that
    // ever fires and only emits session.execution.succeeded. Missing either one loses a session's
    // final exchange — the exact gap `onSessionIdle` exists to close.
    const fake = fakeContext();
    const core = fakeCore();
    await wireOpencode2Runtime(core, fake.ctx);
    // Both ids have to be admitted by our own prompt hook first — see the isolation test below.
    await fake.prompt()({ sessionID: "ses_run", prompt: { text: "a" } });
    await fake.prompt()({ sessionID: "ses_tui", prompt: { text: "b" } });
    await fake.emit(
      { type: "session.text.delta", data: { sessionID: "ses_run" } },
      { type: "session.execution.succeeded", data: { sessionID: "ses_run" } },
      { type: "session.idle", data: { sessionID: "ses_tui" } },
      { type: "session.idle", data: {} } // no session id: skipped, must not throw
    );
    expect(core.onSessionIdle.mock.calls).toEqual([["ses_run"], ["ses_tui"]]);
  });

  it("resets its own sessions when a compaction ends, and no one else's (#6527)", async () => {
    const fake = fakeContext();
    const core = fakeCore();
    await wireOpencode2Runtime(core, fake.ctx);
    await fake.prompt()({ sessionID: "ses_mine", prompt: { text: "a" } });
    await fake.emit(
      { type: "session.compaction.started", data: { sessionID: "ses_mine" } },
      { type: "session.compaction.ended", data: { sessionID: "ses_mine" } },
      { type: "session.compaction.ended", data: { sessionID: "ses_other_project" } }
    );
    expect(core.onCompacted.mock.calls).toEqual([["ses_mine"]]);
    expect(core.onSessionIdle).not.toHaveBeenCalled();
  });

  it("never writes back a session another project's plugin instance owns", async () => {
    // Bank isolation, not tidiness. v2's background service hosts every open project at once and
    // `event.subscribe()` is GLOBAL — a plugin loaded for project A really does receive
    // session.idle for project B's sessions, with no location on the envelope to tell them apart
    // (verified against 0.0.0-beta-18743). The session hooks, by contrast, only ever fire for this
    // instance's own location. Retaining an unadmitted id would pull another project's transcript
    // into THIS project's bank.
    const fake = fakeContext();
    const core = fakeCore();
    await wireOpencode2Runtime(core, fake.ctx);
    fake.sessionDirs.ses_other_project = "/other";
    await fake.prompt()({ sessionID: "ses_mine", prompt: { text: "only this one is ours" } });
    await fake.emit(
      { type: "session.idle", data: { sessionID: "ses_mine" } },
      { type: "session.idle", data: { sessionID: "ses_other_project" } }
    );
    expect(core.onSessionIdle.mock.calls).toEqual([["ses_mine"]]);
  });

  it("reads the transcript back through session.context", async () => {
    const fake = fakeContext();
    const core = fakeCore();
    await wireOpencode2Runtime(core, fake.ctx);
    const source = core.setTranscriptSource.mock.calls[0][0] as (s: string) => Promise<unknown>;
    await expect(source("ses_1")).resolves.toEqual([{ role: "user", content: "hi" }]);
    expect(fake.contextCalls).toEqual(["ses_1"]);
  });

  it("aborts the event subscription on teardown", async () => {
    const fake = fakeContext();
    const core = fakeCore();
    const cleanup = await wireOpencode2Runtime(core, fake.ctx);
    expect(fake.subscribeSignal?.aborted).toBe(false);
    await cleanup();
    expect(fake.subscribeSignal?.aborted).toBe(true);
    expect(core.flush).toHaveBeenCalledOnce();
  });
});

/**
 * #7671: a one-shot `opencode2 run` unloads the plugin right after its last idle event, while that
 * event's write-back is still reading the transcript back. The teardown has to hold the exit until
 * the retain lands, or the run loses its final exchange.
 */
describe("opencode2 teardown waits for the last write-back (#7671)", () => {
  it("does not resolve until the idle event's retain has been sent and settled", async () => {
    const { RuntimeCore } = await import("../core/runtime");
    const { resolveConfig } = await import("../core/config");
    let landed = false;
    let releaseRetain: (() => void) | undefined;
    const client = {
      bank: "bank-1",
      supportsAppendRetain: async () => true,
      listDocumentIds: async () => new Set(["git:seeded"]),
      listPages: async () => ({ items: [] }),
      reflect: async () => "",
      retain: vi.fn(
        () =>
          new Promise<void>((r) => {
            releaseRetain = () => {
              landed = true;
              r();
            };
          })
      ),
    };
    const core = new RuntimeCore(
      client as never,
      "bank-1",
      resolveConfig({ sessionsApi: false }),
      "opencode2"
    );
    const fake = fakeContext();
    // The host is still answering the transcript read when the run starts to exit.
    let answer: ((m: unknown[]) => void) | undefined;
    (fake.ctx as unknown as { session: { context: unknown } }).session.context = () =>
      new Promise((r) => (answer = r));
    const cleanup = await wireOpencode2Runtime(core, fake.ctx);
    await fake.prompt()({ sessionID: "ses_1", prompt: { text: "hi" } });
    await fake.emit({ type: "session.execution.succeeded", data: { sessionID: "ses_1" } });

    let done = false;
    const exiting = cleanup().then(() => (done = true));
    await new Promise((r) => setTimeout(r, 10));
    expect(done).toBe(false); // still fetching: nothing sent yet, but the exit is held

    answer?.([
      { type: "user", text: "hi" },
      { type: "assistant", content: [{ type: "text", text: "the final answer" }] },
    ]);
    await vi.waitFor(() => expect(client.retain).toHaveBeenCalledOnce());
    expect(done).toBe(false); // sent, not yet acknowledged
    releaseRetain?.();
    await exiting;
    expect(landed).toBe(true);
  });
});

/**
 * #6314 end to end: the real RuntimeCore behind the adapter, fed the transcript shape opencode2's
 * `session.context` returns. After a compaction that route starts at the `compaction` record, so the
 * session's transcript comes back far shorter than what was already written. Write-back used to stop
 * there for the life of the plugin, silently, while recall kept working.
 */
describe("opencode2 write-back across a compaction (#6314)", () => {
  it("keeps writing back every turn after the transcript shrinks", async () => {
    const { RuntimeCore } = await import("../core/runtime");
    const { resolveConfig } = await import("../core/config");
    const sent: { mode: string; content: string }[] = [];
    const client = {
      bank: "bank-1",
      supportsAppendRetain: async () => true,
      listDocumentIds: async () => new Set(["git:seeded"]),
      listPages: async () => ({ items: [] }),
      reflect: async () => "",
      retain: vi.fn(async (content: string, ...rest: unknown[]) => {
        sent.push({ mode: (rest[4] as { updateMode?: string }).updateMode ?? "replace", content });
      }),
    };
    const core = new RuntimeCore(
      client as never,
      "bank-1",
      resolveConfig({ sessionsApi: false }),
      "opencode2"
    );

    const user = (text: string) => ({ type: "user", text });
    const assistant = (text: string) => ({ type: "assistant", content: [{ type: "text", text }] });
    const long = Array.from({ length: 12 }, (_, i) => (i % 2 ? assistant : user)(`old ${i}`));
    let messages: unknown[] = long;

    const fake = fakeContext();
    (fake.ctx as unknown as { session: { context: unknown } }).session.context = async () =>
      messages;
    await wireOpencode2Runtime(core, fake.ctx);
    await fake.prompt()({ sessionID: "ses_long", prompt: { text: "old 0" } });
    const idle = async () => {
      await fake.emit({ type: "session.idle", data: { sessionID: "ses_long" } });
      await core.flush();
    };

    await idle();
    expect(sent.map((s) => s.mode)).toEqual(["replace"]);

    // The compaction: the summary record (which the reader drops) and a short tail.
    messages = [
      { type: "compaction", summary: "what happened before" },
      user("old 10"),
      assistant("old 11"),
    ];
    await idle();
    await idle(); // a repeat idle on the same compacted transcript writes nothing
    expect(sent.map((s) => s.mode)).toEqual(["replace", "replace"]);

    messages = [...messages, user("after compaction"), assistant("still remembered")];
    await idle();
    expect(sent.map((s) => s.mode)).toEqual(["replace", "replace", "append"]);
    expect(sent[2].content).toContain("after compaction");
    expect(sent[2].content).toContain("still remembered");
  });
});

/**
 * #7463: the prompt hook is not the only way a session of this project shows up. A plugin the host
 * loads again starts with no admitted sessions, and child sessions or turns started by a synthetic
 * message never run the hook at all. The host is asked where such a session lives.
 */
describe("opencode2 admits this project's sessions the prompt hook never saw (#7463)", () => {
  it("still writes back a session it admitted before the plugin was loaded again", async () => {
    const first = fakeContext();
    const unload = await wireOpencode2Runtime(fakeCore(), first.ctx);
    await first.prompt()({ sessionID: "ses_1", prompt: { text: "a" } });
    await unload();
    // The host loads the plugin again; the session goes on without a new prompt.
    const second = fakeContext();
    second.sessionDirs.ses_1 = "/proj";
    const core = fakeCore();
    await wireOpencode2Runtime(core, second.ctx);
    await second.emit(
      { type: "session.execution.succeeded", data: { sessionID: "ses_1" } },
      { type: "session.compaction.ended", data: { sessionID: "ses_1" } },
      { type: "session.idle", data: { sessionID: "ses_1" } }
    );
    expect(core.onSessionIdle.mock.calls).toEqual([["ses_1"], ["ses_1"]]);
    expect(core.onCompacted.mock.calls).toEqual([["ses_1"]]);
    expect(second.getCalls).toEqual(["ses_1"]);
  });

  it("keeps another project's session out and asks the host about it only once", async () => {
    const fake = fakeContext();
    fake.sessionDirs.ses_other = "/other";
    const core = fakeCore();
    await wireOpencode2Runtime(core, fake.ctx);
    await fake.emit({ type: "session.idle", data: { sessionID: "ses_other" } });
    await fake.emit({ type: "session.idle", data: { sessionID: "ses_other" } });
    expect(core.onSessionIdle).not.toHaveBeenCalled();
    expect(fake.getCalls).toEqual(["ses_other"]);
  });

  it("does not ask the host about events it would not act on", async () => {
    const fake = fakeContext();
    await wireOpencode2Runtime(fakeCore(), fake.ctx);
    await fake.emit({ type: "session.text.delta", data: { sessionID: "ses_1" } });
    expect(fake.getCalls).toEqual([]);
  });

  it("fails closed when the host cannot describe a session, and asks again next time", async () => {
    const fake = fakeContext();
    const core = fakeCore();
    await wireOpencode2Runtime(core, fake.ctx);
    await fake.emit({ type: "session.idle", data: { sessionID: "ses_1" } });
    expect(core.onSessionIdle).not.toHaveBeenCalled();
    fake.sessionDirs.ses_1 = "/proj";
    await fake.emit({ type: "session.idle", data: { sessionID: "ses_1" } });
    expect(core.onSessionIdle.mock.calls).toEqual([["ses_1"]]);
    expect(fake.getCalls).toEqual(["ses_1", "ses_1"]);
  });

  it("trusts only the prompt hook on a host without session.get", async () => {
    const fake = fakeContext();
    delete (fake.ctx as unknown as { session: { get?: unknown } }).session.get;
    const core = fakeCore();
    await wireOpencode2Runtime(core, fake.ctx);
    await fake.emit({ type: "session.idle", data: { sessionID: "ses_1" } });
    expect(core.onSessionIdle).not.toHaveBeenCalled();
  });
});
