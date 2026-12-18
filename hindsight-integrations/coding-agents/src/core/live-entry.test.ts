import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// CONFIG_PATH is read when config.ts loads, so each test points HINDSIGHT_CONFIG at its own file
// and imports a fresh copy.
let root: string;

beforeEach(() => {
  root = mkdtempSync(join(tmpdir(), "hs-live-entry-"));
  vi.resetModules();
});

afterEach(() => {
  delete process.env.HINDSIGHT_CONFIG;
  rmSync(root, { recursive: true, force: true });
});

async function liveConfigWith(config: object) {
  process.env.HINDSIGHT_CONFIG = join(root, "coding-agent.json");
  // A local server: with the default Cloud URL and no key, memory is off before liveness is decided.
  writeFileSync(
    process.env.HINDSIGHT_CONFIG,
    JSON.stringify({ apiUrl: "http://localhost:8888", ...config })
  );
  const { liveConfig } = await import("./live-entry");
  return liveConfig("claude-code", root);
}

describe("liveConfig: the per-repo override decides whether this session is live", () => {
  it("is not live by default on Claude Code: live is opt-in", async () => {
    expect(await liveConfigWith({ bankId: "b1" })).toBeNull();
  });

  it("a repo set to reflect is not live, though the global setting is live", async () => {
    expect(
      await liveConfigWith({
        bankId: "b1",
        autoInject: "thoughts",
        banks: { b1: { autoInject: "reflect" } },
      })
    ).toBeNull();
  });

  it("a repo set to live is live, though the global setting is reflect", async () => {
    const got = await liveConfigWith({
      bankId: "b1",
      autoInject: "reflect",
      banks: { b1: { autoInject: "thoughts" } },
    });
    expect(got?.cfg.autoInject).toBe("thoughts");
  });

  it("a disabled repo is not live", async () => {
    expect(
      await liveConfigWith({
        bankId: "b1",
        autoInject: "thoughts",
        banks: { b1: { disabled: true } },
      })
    ).toBeNull();
  });
});

describe("every live harness is wired to its session", () => {
  it("has a PostToolUse live hook and a Stop hook that ends the session's turn", async () => {
    const { LIVE_HARNESSES } = await import("./config");
    const { SESSION_HARNESSES } = await import("./session-events");
    const { HOOK_HARNESSES } = await import("../harness/hook-lifecycle");
    for (const harness of LIVE_HARNESSES) {
      const spec = HOOK_HARNESSES[harness as keyof typeof HOOK_HARNESSES];
      expect(spec, harness).toBeDefined();
      expect(
        spec.additionalHooks?.map((h) => h.entry),
        harness
      ).toContain(SESSION_HARNESSES[harness].entry);
      // Without it the Stop hook writes the transcript itself next to the session's own save.
      expect(spec.retain?.harness, harness).toBe(harness);
    }
  });
});

describe("retrying", () => {
  it("tries again until it works, and gives up once the deadline is past", async () => {
    let calls = 0;
    const flaky = async () => {
      if (++calls < 3) throw new Error("down");
      return "ok";
    };
    const { retrying } = await import("./live-entry");
    expect(await retrying(flaky, Date.now() + 1_000, 1)).toBe("ok");
    expect(calls).toBe(3);
    await expect(retrying(async () => Promise.reject(new Error("down")), 0, 1)).rejects.toThrow(
      "down"
    );
  });
});

describe("syncHarnessSession: retainActions (#7588)", () => {
  /** The message roles one Stop sync sends for a prompt, a tool call and its result. */
  async function sentRoles(cfg: { retainActions: boolean; autoInject?: string }) {
    const { HindsightClient } = await import("./hindsight");
    const { resolveConfig } = await import("./config");
    const { sessionStateDir, syncHarnessSession } = await import("./live-entry");
    const sessionId = `s-${Math.random().toString(36).slice(2)}`;
    const bodies: { messages: { role: string }[] }[] = [];
    vi.spyOn(HindsightClient.prototype, "appendSession").mockImplementation(async (_id, body) => {
      bodies.push(body as (typeof bodies)[number]);
      return { supported: true, thoughts: [] };
    });
    const transcript = join(root, "t.jsonl");
    const line = (o: unknown) => `${JSON.stringify(o)}\n`;
    writeFileSync(
      transcript,
      line({ type: "user", uuid: "u1", message: { content: "fix it" } }) +
        line({
          type: "assistant",
          uuid: "a1",
          message: {
            content: [{ type: "tool_use", id: "t1", name: "Bash", input: { command: "ls" } }],
          },
        }) +
        line({
          type: "user",
          uuid: "r1",
          message: { content: [{ type: "tool_result", tool_use_id: "t1", content: "ok" }] },
        })
    );
    await syncHarnessSession(
      "claude-code",
      { session_id: sessionId, transcript_path: transcript, cwd: root },
      { cfg: resolveConfig({ apiUrl: "http://localhost:8888", ...cfg } as never), bankId: "b" },
      true
    );
    vi.restoreAllMocks();
    rmSync(sessionStateDir(sessionId), { recursive: true, force: true });
    return bodies.flatMap((b) => b.messages.map((m) => m.role));
  }

  it("sends tool calls by default, none with retainActions false, and all again for the live session", async () => {
    expect(await sentRoles({ retainActions: true })).toEqual(["user", "assistant", "tool"]);
    expect(await sentRoles({ retainActions: false })).toEqual(["user"]);
    expect(await sentRoles({ retainActions: false, autoInject: "thoughts" })).toEqual([
      "user",
      "assistant",
      "tool",
    ]);
  });
});
