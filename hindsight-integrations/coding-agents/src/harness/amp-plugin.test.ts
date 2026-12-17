import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { z } from "zod";
import { describe, expect, it, vi } from "vitest";
import type { ToolSpec } from "../core/page-tools";
import {
  type AmpPluginAPI,
  type AmpThread,
  createAmpHooks,
  createAmpPlugin,
  readAmpThread,
  SEED_WAIT_MS,
  toAmpTool,
} from "./amp-plugin";

/** A thread whose `messages` serves pages the way Amp does: at most 20, from the start. */
function threadOf(id: string, count: number): AmpThread & { calls: unknown[] } {
  const msgs = Array.from({ length: count }, (_, i) => ({
    role: i % 2 ? "assistant" : "user",
    id: i,
    content: [{ type: "text", text: `message ${i}` }],
  }));
  const calls: unknown[] = [];
  return {
    id,
    calls,
    async messages(o = {}) {
      calls.push(o);
      const offset = o.offset ?? 0;
      return msgs.slice(offset, offset + Math.min(o.limit ?? 10, 20));
    },
  };
}

function fakeCore() {
  return {
    onPrompt: vi.fn(async () => {}),
    getInjection: vi.fn((): string | undefined => "<hindsight_memories>m</hindsight_memories>"),
    onTranscript: vi.fn(async () => {}),
    flush: vi.fn(async () => {}),
  };
}

describe("readAmpThread", () => {
  it("reads the whole thread, past Amp's 20-message page, compacted messages included", async () => {
    const thread = threadOf("T-1", 45);
    const all = await readAmpThread(thread);
    expect(all).toHaveLength(45);
    expect(thread.calls).toEqual([
      { full: true, from: "start", offset: 0, limit: 20 },
      { full: true, from: "start", offset: 20, limit: 20 },
      { full: true, from: "start", offset: 40, limit: 20 },
    ]);
  });
});

describe("amp hooks", () => {
  it("recalls on each prompt and returns the injection as a hidden message", async () => {
    const core = fakeCore();
    const hooks = createAmpHooks(core as never, "amp");
    const result = await hooks.agentStart({ thread: { id: "T-1" }, message: "  plan it  " });
    expect(core.onPrompt).toHaveBeenCalledWith("T-1", "plan it");
    expect(result).toEqual({
      message: { content: "<hindsight_memories>m</hindsight_memories>", display: false },
    });
  });

  it("waits for a slow seed only briefly before recalling", async () => {
    vi.useFakeTimers();
    try {
      const core = fakeCore();
      const hooks = createAmpHooks(core as never, "amp", new Promise<void>(() => {}));
      const result = hooks.agentStart({ thread: { id: "T-1" }, message: "hi" });
      await vi.advanceTimersByTimeAsync(SEED_WAIT_MS - 1);
      expect(core.onPrompt).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(1);
      expect(core.onPrompt).toHaveBeenCalledWith("T-1", "hi");
      await result;
    } finally {
      vi.useRealTimers();
    }
  });

  it("injects nothing when there is nothing to inject", async () => {
    const core = fakeCore();
    core.getInjection.mockReturnValue(undefined);
    const hooks = createAmpHooks(core as never, "amp");
    expect(await hooks.agentStart({ thread: { id: "T-1" }, message: "hi" })).toBeUndefined();
  });

  it("writes back the WHOLE thread when a turn finishes, not just the event's turn", async () => {
    const core = fakeCore();
    const hooks = createAmpHooks(core as never, "amp");
    await hooks.agentEnd({ thread: { id: "T-1" }, status: "done" }, threadOf("T-1", 30));
    expect(core.onTranscript).toHaveBeenCalledOnce();
    const [session, turns, complete] = core.onTranscript.mock.calls[0] as unknown as [
      string,
      unknown[],
      boolean,
    ];
    expect(session).toBe("T-1");
    expect(turns).toHaveLength(30);
    expect(complete).toBe(true);
  });

  it("skips errored and cancelled turns", async () => {
    const core = fakeCore();
    const hooks = createAmpHooks(core as never, "amp");
    await hooks.agentEnd({ thread: { id: "T-1" }, status: "error" }, threadOf("T-1", 4));
    await hooks.agentEnd({ thread: { id: "T-1" }, status: "cancelled" }, threadOf("T-1", 4));
    expect(core.onTranscript).not.toHaveBeenCalled();
  });

  it("writes nothing when the thread cannot be read, rather than a partial session", async () => {
    const core = fakeCore();
    const hooks = createAmpHooks(core as never, "amp");
    const broken = { id: "T-1", messages: vi.fn(async () => Promise.reject(new Error("rpc"))) };
    await hooks.agentEnd({ thread: { id: "T-1" }, status: "done" }, broken);
    expect(core.onTranscript).not.toHaveBeenCalled();
  });

  it("keeps a thread's write-backs in order, so a slow read cannot land last", async () => {
    const core = fakeCore();
    const hooks = createAmpHooks(core as never, "amp");
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const slow = threadOf("T-1", 2);
    const read = slow.messages.bind(slow);
    slow.messages = async (o) => {
      await gate;
      return read(o);
    };
    const first = hooks.agentEnd({ thread: { id: "T-1" }, status: "done" }, slow);
    const second = hooks.agentEnd({ thread: { id: "T-1" }, status: "done" }, threadOf("T-1", 4));
    release();
    await Promise.all([first, second]);
    const lengths = core.onTranscript.mock.calls.map((c) => (c as unknown[])[1] as unknown[]);
    expect(lengths.map((t) => t.length)).toEqual([2, 4]);
  });
});

describe("toAmpTool", () => {
  const spec = (result: { content: { type: "text"; text: string }[]; isError?: boolean }) =>
    ({
      name: "hindsight_recall",
      description: "Recall",
      inputSchema: { query: z.string() },
      annotations: {},
      handler: vi.fn(async () => result),
    }) as unknown as ToolSpec;

  it("exposes the spec as a JSON-Schema tool the model sees directly", async () => {
    const tool = toAmpTool(
      spec({
        content: [
          { type: "text", text: "a" },
          { type: "text", text: "b" },
        ],
      })
    );
    expect(tool.defer).toBe(false);
    expect(tool.inputSchema.type).toBe("object");
    expect(tool.inputSchema).not.toHaveProperty("$schema");
    expect((tool.inputSchema.properties as Record<string, unknown>).query).toBeDefined();
    expect(await tool.execute({ query: "q" }, { thread: threadOf("T-1", 0) })).toBe("a\nb");
  });

  it("throws a failed result, since Amp only reports thrown errors as failures", async () => {
    const tool = toAmpTool(
      spec({ content: [{ type: "text", text: "bank missing" }], isError: true })
    );
    await expect(tool.execute({ query: "q" }, { thread: threadOf("T-1", 0) })).rejects.toThrow(
      "bank missing"
    );
  });

  it("does not run a cancelled call", async () => {
    const s = spec({ content: [] });
    const signal = AbortSignal.abort();
    await expect(
      toAmpTool(s).execute({}, { thread: threadOf("T-1", 0), signal })
    ).rejects.toThrow();
    expect(s.handler).not.toHaveBeenCalled();
  });
});

describe("createAmpPlugin", () => {
  function fakeAmp(workspaceRoot: unknown) {
    const handlers: Record<string, (...a: never[]) => unknown> = {};
    const api = {
      logger: { log: vi.fn() },
      system: { workspaceRoot, cacheDirectory: "/nonexistent-cache" },
      helpers: { filePathFromURI: (u: unknown) => String(u).replace("file://", "") },
      on: vi.fn((name: string, h: (...a: never[]) => unknown) => (handlers[name] = h)),
      registerTool: vi.fn(),
      onDispose: vi.fn(),
      threads: { get: vi.fn((id: string) => threadOf(id, 3)) },
    };
    return { api: api as unknown as AmpPluginAPI, handlers, raw: api };
  }

  it("resolves the bank from Amp's workspace root, not the process cwd", async () => {
    const makeRuntime = vi.fn(() => undefined);
    const { api } = fakeAmp("file:///repos/app");
    await createAmpPlugin("amp", makeRuntime)(api);
    expect(makeRuntime).toHaveBeenCalledWith("amp", "/repos/app");
  });

  it("loads without waiting for Amp to accept the skills", async () => {
    const core = {
      ...fakeCore(),
      setNotifier: vi.fn(),
      setPastSessionSource: vi.fn(),
      seedIfCold: vi.fn(async () => {}),
      toolSpecs: vi.fn(() => []),
    };
    const { api, raw } = fakeAmp("file:///repos/app");
    const cache = mkdtempSync(join(tmpdir(), "amp-cache-"));
    try {
      const registerSkill = vi.fn(() => new Promise<never>(() => {})); // Amp never answers
      Object.assign(raw, { registerSkill, system: { ...raw.system, cacheDirectory: cache } });
      await createAmpPlugin("amp", () => core as never)(api);
      expect(registerSkill).toHaveBeenCalled();
    } finally {
      rmSync(cache, { recursive: true, force: true });
    }
  });

  it("stays off when Amp has no workspace folder", async () => {
    const makeRuntime = vi.fn();
    const { api, raw } = fakeAmp(null);
    await createAmpPlugin("amp", makeRuntime)(api);
    expect(makeRuntime).not.toHaveBeenCalled();
    expect(raw.on).not.toHaveBeenCalled();
  });

  it("wires the events, tools and disposal when memory is on", async () => {
    const core = {
      ...fakeCore(),
      setNotifier: vi.fn(),
      setPastSessionSource: vi.fn(),
      seedIfCold: vi.fn(async () => {}),
      toolSpecs: vi.fn(() => [
        {
          name: "hindsight_reflect",
          description: "d",
          inputSchema: {},
          annotations: {},
          handler: async () => ({ content: [] }),
        },
      ]),
    };
    const { api, handlers, raw } = fakeAmp("file:///repos/app");
    await createAmpPlugin("amp", () => core as never)(api);
    // The seed starts after load returns, so it never holds Amp's plugin startup.
    expect(core.seedIfCold).not.toHaveBeenCalled();
    await new Promise((r) => setTimeout(r, 0));
    expect(core.seedIfCold).toHaveBeenCalledWith("/repos/app");
    expect(raw.registerTool).toHaveBeenCalledOnce();
    expect(Object.keys(handlers).sort()).toEqual(["agent.end", "agent.start"]);
    expect(raw.onDispose).toHaveBeenCalledOnce();
    // A failed write-back is replayed later by reading the thread back by id.
    const source = core.setPastSessionSource.mock.calls[0][0] as (id: string) => Promise<unknown[]>;
    expect(await source("T-old")).toHaveLength(3);
    expect(raw.threads.get).toHaveBeenCalledWith("T-old");
    await handlers["agent.start"]({ thread: { id: "T-9" }, message: "hello" } as never);
    expect(core.onPrompt).toHaveBeenCalledWith("T-9", "hello");
  });
});
