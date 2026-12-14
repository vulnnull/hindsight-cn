import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mkdtempSync, rmSync } from "fs";
import { tmpdir } from "os";
import { join } from "path";
import registerPlugin, { readResetWindow, type TranscriptPageReader } from "./index.js";
import type { MoltbotPluginAPI, PluginHookAgentContext, ServiceConfig } from "./types.js";

// #4622: `/new` and `/reset` keep the OpenClaw session id and only write a boundary
// into the same transcript. Retains kept appending to one document per session, and
// a window of N turns reached back past the boundary into the old conversation.

/** A session transcript as OpenClaw's reset-window reader sees it. */
class FakeTranscript {
  private entries: { entryId: string; message: unknown }[] = [];
  private resetAt = 0;
  private nextId = 1;

  append(...messages: unknown[]): void {
    for (const message of messages) this.entries.push({ entryId: `e${this.nextId++}`, message });
  }

  reset(): void {
    this.resetAt = this.entries.length;
  }

  read: TranscriptPageReader = async ({ start, maxMessages }) => {
    const from = start === "reset-window" ? this.resetAt : 0;
    const window = this.entries.slice(from);
    return {
      kind: "page",
      entries: window.slice(0, maxMessages),
      hasMore: window.length > maxMessages,
    };
  };
}

let transcript = new FakeTranscript();
vi.mock("openclaw/plugin-sdk/context-engine-transcript-runtime", () => ({
  readSessionTranscriptVisibleMessageDelta: (params: Parameters<TranscriptPageReader>[0]) =>
    transcript.read(params),
}));

const dirs: string[] = [];
let service: ServiceConfig | undefined;

beforeEach(() => {
  transcript = new FakeTranscript();
});

afterEach(async () => {
  await service?.stop();
  service = undefined;
  vi.unstubAllGlobals();
  for (const dir of dirs.splice(0)) rmSync(dir, { recursive: true, force: true });
});

type Handler = (event: unknown, ctx?: PluginHookAgentContext) => unknown;
type Retained = { content: string; document_id: string };

async function loadPlugin(extraConfig: Record<string, unknown> = {}) {
  const dir = mkdtempSync(join(tmpdir(), "hindsight-reset-"));
  dirs.push(dir);
  const retained: Retained[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
      const request = input instanceof Request ? input : new Request(input, init);
      if (request.url.endsWith("/version")) {
        return Response.json({ api_version: "1.1.0", features: { store_document_text: true } });
      }
      if (request.method === "POST" && request.url.includes("/memories")) {
        const body = (await request.json()) as { items: Retained[] };
        retained.push(...body.items);
        return Response.json({ success: true, bank_id: "b", items_count: 1, async: true });
      }
      return Response.json({});
    })
  );
  const hooks = new Map<string, Handler>();
  const api: MoltbotPluginAPI = {
    config: {
      plugins: {
        entries: {
          "hindsight-openclaw": {
            config: {
              hindsightApiUrl: "https://hindsight.test",
              retainQueuePath: join(dir, "queue.jsonl"),
              dynamicBankId: false,
              bankId: "b",
              autoRecall: false,
              logLevel: "off",
              ...extraConfig,
            },
          },
        },
      },
    },
    registerService: (registered) => {
      service = registered;
    },
    on: (name, handler) => {
      hooks.set(name, handler as Handler);
    },
    logger: { info: () => {}, warn: () => {}, error: () => {} },
  };
  registerPlugin(api);
  await service!.start();
  return { hooks, retained };
}

const ctx = {
  agentId: "main",
  sessionKey: "agent:main:discord:direct:u1",
  sessionId: "s1",
  messageProvider: "discord",
  channelId: "direct:u1",
  senderId: "u1",
} as PluginHookAgentContext;
const sessionDoc = "openclaw:agent:main:discord:direct:u1";

const turn = (n: string) => [
  { role: "user", content: `question ${n}` },
  { role: "assistant", content: `answer ${n}` },
];

/** One agent turn: the host saves it, then fires agent_end with the full history. */
async function runTurn(hooks: Map<string, Handler>, history: unknown[], n: string) {
  const messages = turn(n);
  transcript.append(...messages);
  history.push(...messages);
  await hooks.get("agent_end")!({ success: true, messages: [...history] }, ctx);
}

describe("retain after /new or /reset (#4622)", () => {
  it("keeps the session document until the first reset, then starts a new one per reset", async () => {
    const { hooks, retained } = await loadPlugin();
    const history: unknown[] = [];
    await runTurn(hooks, history, "1");
    transcript.reset();
    await runTurn(hooks, history, "2");
    await runTurn(hooks, history, "3");
    transcript.reset();
    await runTurn(hooks, history, "4");

    expect(retained.map((r) => r.document_id)).toEqual([
      sessionDoc,
      `${sessionDoc}:reset:e3`,
      `${sessionDoc}:reset:e3`,
      `${sessionDoc}:reset:e7`,
    ]);
  });

  it("never takes turns from before the reset into a window", async () => {
    const { hooks, retained } = await loadPlugin({ retainEveryNTurns: 2, retainOverlapTurns: 1 });
    const history: unknown[] = [];
    await runTurn(hooks, history, "1");
    await runTurn(hooks, history, "2");
    transcript.reset();
    await runTurn(hooks, history, "3");
    await runTurn(hooks, history, "4");

    expect(retained).toHaveLength(2);
    expect(retained[1].document_id).toBe(`${sessionDoc}:reset:e5`);
    expect(retained[1].content).toContain("question 3");
    expect(retained[1].content).toContain("question 4");
    expect(retained[1].content).not.toContain("question 2");
  });

  it("flushes the turns before a reset into the document they belong to", async () => {
    const { hooks, retained } = await loadPlugin({ retainEveryNTurns: 3 });
    const history: unknown[] = [];
    await runTurn(hooks, history, "1");
    transcript.reset();
    await runTurn(hooks, history, "2");
    await runTurn(hooks, history, "3");
    await runTurn(hooks, history, "4");
    await runTurn(hooks, history, "5");
    // /new: the host writes the next boundary, then closes the window that ended.
    transcript.reset();
    await hooks.get("session_end")!(
      { sessionId: "s1", sessionKey: ctx.sessionKey, reason: "new", messages: turn("5") },
      ctx
    );

    expect(retained.map((r) => r.document_id)).toEqual([
      `${sessionDoc}:reset:e3`,
      `${sessionDoc}:reset:e3`,
    ]);
    expect(retained[1].content).toContain("question 5");
  });
});

describe("readResetWindow", () => {
  const load = async () => transcript.read;

  it("names no reset while the session was never reset", async () => {
    transcript.append(...turn("1"));
    expect(await readResetWindow(ctx, 10, load)).toEqual({ resetId: undefined, messageCount: 2 });
  });

  it("counts the window only when it read all of it", async () => {
    transcript.append(...turn("1"));
    transcript.reset();
    transcript.append(...turn("2"), ...turn("3"));
    expect(await readResetWindow(ctx, 10, load)).toEqual({ resetId: "e3", messageCount: 4 });
    expect(await readResetWindow(ctx, 2, load)).toEqual({ resetId: "e3", messageCount: undefined });
  });

  it("gives up, keeping the old behaviour, when it cannot place the reset", async () => {
    transcript.append(...turn("1"));
    transcript.reset();
    // Nothing after the boundary yet.
    expect(await readResetWindow(ctx, 10, load)).toBeUndefined();
    // Host without the reader, or a context without a session id.
    expect(await readResetWindow(ctx, 10, async () => undefined)).toBeUndefined();
    expect(await readResetWindow({ ...ctx, sessionId: undefined }, 10, load)).toBeUndefined();
    const failing: TranscriptPageReader = async () => {
      throw new Error("storage unavailable");
    };
    expect(await readResetWindow(ctx, 10, async () => failing)).toBeUndefined();
    const rebuilding: TranscriptPageReader = async () => ({ kind: "unavailable" });
    expect(await readResetWindow(ctx, 10, async () => rebuilding)).toBeUndefined();
  });
});
