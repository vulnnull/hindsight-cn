import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { MemoryProviderRuntime } from "./memory-provider.js";
import type { MoltbotPluginAPI, ServiceConfig } from "./types.js";

// OpenClaw re-evaluates the plugin module for each plugin registry it loads, but
// only calls service.start() on the first. The hooks that run belong to the newest
// copy, which was never started. Retain must work there just like recall. (#4828)

let directory: string;
const ctx = {
  agentId: "main",
  sessionKey: "agent:main:telegram:direct:test-user",
  messageProvider: "telegram",
  channelId: "test-user",
  senderId: "test-user",
};
const turn = {
  messages: [
    { role: "user", content: "My favourite fruit is the persimmon." },
    { role: "assistant", content: "Noted, persimmons it is." },
  ],
};

interface PluginCopy {
  service: ServiceConfig;
  agentEnd: Parameters<MoltbotPluginAPI["on"]>[1];
  retain: ReturnType<typeof vi.fn>;
  recall: ReturnType<typeof vi.fn>;
  memory: MemoryProviderRuntime;
}

/** Evaluate a fresh copy of the plugin module, as a new OpenClaw registry does. */
async function loadCopy(): Promise<PluginCopy> {
  vi.resetModules();
  const Client = (await import("@vectorize-io/hindsight-client")).HindsightClient;
  const retain = vi.fn().mockResolvedValue({ success: true });
  vi.spyOn(Client.prototype, "retain").mockImplementation(retain);
  const recall = vi.fn().mockResolvedValue({ results: [{ id: "m1", text: "Likes persimmons" }] });
  vi.spyOn(Client.prototype, "recall").mockImplementation(recall);
  const plugin = (await import("./index.js")).default;
  const copy = {} as PluginCopy;
  copy.retain = retain;
  copy.recall = recall;
  plugin({
    config: {
      plugins: {
        entries: {
          "hindsight-openclaw": {
            config: {
              hindsightApiUrl: "http://localhost:8888",
              dynamicBankGranularity: ["agent"],
              autoRecall: false,
              autoRetain: true,
              retainQueuePath: join(directory, "queue.jsonl"),
              logLevel: "error",
            },
          },
        },
      },
    },
    registerService: (registered) => {
      copy.service = registered;
    },
    on: (name, handler) => {
      if (name === "agent_end") copy.agentEnd = handler;
    },
    registerMemoryCapability: (capability) => {
      copy.memory = capability.providerRuntime;
    },
    logger: { info: () => {}, warn: () => {}, error: () => {} },
  } as MoltbotPluginAPI);
  return copy;
}

beforeEach(() => {
  directory = mkdtempSync(join(tmpdir(), "hindsight-registry-reload-"));
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(JSON.stringify({ api_version: "0.10.0", features: {} }), {
          headers: { "Content-Type": "application/json" },
        })
    )
  );
});
afterEach(() => {
  // A copy left ready here would keep the handle in the next test.
  delete (globalThis as { __hindsightClient?: unknown }).__hindsightClient;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  rmSync(directory, { recursive: true, force: true });
});

interface ClientHandle {
  isReady(): boolean;
  waitForReady(): Promise<void>;
  getClient(): unknown;
}
const handle = () =>
  (globalThis as unknown as { __hindsightClient: ClientHandle }).__hindsightClient;

it("routes a reloaded, never-started copy's hooks through the started copy (#7392)", async () => {
  const started = await loadCopy();
  await started.service.start();
  await handle().waitForReady();
  const startedHandle = handle();
  expect(startedHandle.isReady()).toBe(true);

  const reloaded = await loadCopy();
  // The new copy must not take the handle from a copy that already has a client.
  expect(handle()).toBe(startedHandle);

  await reloaded.agentEnd(turn, ctx);

  // Both copies share the client class (and its spy); the started copy's client
  // instance is what tells them apart.
  await vi.waitFor(() => expect(reloaded.retain).toHaveBeenCalledTimes(1));
  expect(reloaded.retain.mock.calls[0][1]).toContain("persimmon");
  expect(reloaded.retain.mock.contexts[0]).toBe(startedHandle.getClient());
  await started.service.stop();
});

it("serves OpenClaw's memory search on a reloaded copy through the started copy", async () => {
  const started = await loadCopy();
  await started.service.start();
  await handle().waitForReady();
  const startedHandle = handle();
  const reloaded = await loadCopy();

  const { provider } = await reloaded.memory.open({
    agentId: "main",
    context: { authority: { kind: "operator" }, assertCurrent: () => {} },
  });
  const { hits } = await provider!.search({ query: "fruit" });

  expect(hits.map((h) => h.excerpt)).toEqual(["Likes persimmons"]);
  expect(reloaded.recall.mock.contexts[0]).toBe(startedHandle.getClient());
  await started.service.stop();
});

it("reconnects through the stopped copy's handle when later copies still use it", async () => {
  const started = await loadCopy();
  await started.service.start();
  await handle().waitForReady();
  const startedHandle = handle();
  const reloaded = await loadCopy();
  await started.service.stop();
  expect(handle()).toBe(startedHandle);

  await reloaded.agentEnd(turn, ctx);

  await vi.waitFor(() => expect(reloaded.retain).toHaveBeenCalledTimes(1));
  expect(reloaded.retain.mock.contexts[0]).toBe(startedHandle.getClient());
});

it("retains through a never-started copy when no copy is ready", async () => {
  const reloaded = await loadCopy();

  await reloaded.agentEnd(turn, ctx);

  await vi.waitFor(() => expect(reloaded.retain).toHaveBeenCalledTimes(1));
  expect(reloaded.retain.mock.calls[0][1]).toContain("persimmon");
});

it("gives every concurrent caller the client while lazy init is running (#7023)", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => {
      await new Promise((resolve) => setTimeout(resolve, 100));
      return new Response(JSON.stringify({ api_version: "0.10.0", features: {} }), {
        headers: { "Content-Type": "application/json" },
      });
    })
  );
  await loadCopy();

  const first = handle().waitForReady();
  await handle().waitForReady();

  expect(handle().getClient()).not.toBeNull();
  await first;
});

it("queues a failed retain from a never-started copy instead of dropping it", async () => {
  const reloaded = await loadCopy();
  reloaded.retain.mockRejectedValue(new Error("connect ECONNREFUSED"));

  await reloaded.agentEnd(turn, ctx);

  await vi.waitFor(() => expect(reloaded.retain).toHaveBeenCalledTimes(1));
  const queue = join(directory, "queue.jsonl");
  await vi.waitFor(() =>
    expect(existsSync(queue) && readFileSync(queue, "utf-8")).toContain("persimmon")
  );
});

it("does not retain after the copy is explicitly stopped", async () => {
  const copy = await loadCopy();
  await copy.service.start();
  await copy.service.stop();

  await copy.agentEnd(turn, ctx);

  expect(copy.retain).not.toHaveBeenCalled();
});
