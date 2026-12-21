import { afterEach, describe, expect, it, vi } from "vitest";
import { retainLiveSession, type TransportTurn } from "./chat";
import { resolveConfig } from "./config";
import { memoryCursorStore } from "./retain-cursor";
import { RuntimeCore } from "./runtime";
import type { SessionAppend } from "./session-events";
import { syncTurnSession, turnMessages, turnSessionOptions } from "./session-turns";
import { setRetainActions } from "./transcript-util";

const turns = (...pairs: [string, string][]): TransportTurn[] =>
  pairs.map(([role, content]) => ({ role, content }));

/** A sessions endpoint that keeps what it was sent, first copy of an id wins, like the server. */
const sessionsServer = (supported = true) => {
  const appends: SessionAppend[] = [];
  const stored = new Map<string, string>();
  const appendSession = vi.fn(async (_id: string, body: SessionAppend) => {
    if (!supported) return { supported: false as const };
    appends.push(body);
    for (const m of body.messages) if (!stored.has(m.id)) stored.set(m.id, m.content ?? "");
    return { supported: true as const, thoughts: [] };
  });
  return { appends, stored, appendSession };
};

const options = turnSessionOptions(resolveConfig({}), "s1", "cursor-cli", undefined);

afterEach(() => setRetainActions(true));

describe("turnMessages", () => {
  it("gives a turn the same id however much of the transcript is read", () => {
    const all = turns(["user", "hi"], ["assistant", "hello"], ["user", "hi"], ["assistant", "ok"]);
    const ids = turnMessages(all).map((m) => m.id);
    expect(new Set(ids).size).toBe(4); // the repeated "hi" is a second message, not the first again
    expect(turnMessages(all, 2).map((m) => m.id)).toEqual(ids.slice(2));
    // A reply the Stop hook added with a read-time timestamp keeps its id once the host writes it.
    const stamped = all.map((t, i) => ({ ...t, timestamp: `2026-12-21T10:0${i}:00Z` }));
    expect(turnMessages(stamped).map((m) => m.id)).toEqual(ids);
  });

  it("sends an action line as a tool call the server rebuilds the same line from", () => {
    const [call] = turnMessages(turns(["action", "Edit src/pay.py"]));
    expect(call.role).toBe("assistant");
    expect(call.tool_calls?.[0].function).toEqual({
      name: "Edit",
      arguments: JSON.stringify({ command: "src/pay.py" }),
    });
  });

  it("keeps a memory note an action carries below its line, as the agent's message", () => {
    const [call, note] = turnMessages(
      turns(["action", "Bash echo lesson >> memory/notes.md\nround half to even, always"])
    );
    expect(call.tool_calls?.[0].function.name).toBe("Bash");
    expect(note).toMatchObject({ role: "assistant", content: "round half to even, always" });
    expect(note.id).toBe(`${call.id}:note`);
  });

  it("leaves action lines out with retainActions off, and system turns always", () => {
    setRetainActions(false);
    const roles = turnMessages(
      turns(["system", "REF-ID: x"], ["user", "a"], ["action", "Bash ls"], ["assistant", "b"])
    ).map((m) => m.role);
    expect(roles).toEqual(["user", "assistant"]);
  });
});

describe("syncTurnSession", () => {
  it("sends only the new turns, ending the turn, with the session's options every time", async () => {
    const server = sessionsServer();
    const cursors = memoryCursorStore();
    const client = { appendSession: server.appendSession, bank: "b" };
    const first = turns(["user", "use zod"], ["assistant", "ok"]);
    await syncTurnSession({
      client,
      sessionId: "s1",
      turns: first,
      options,
      cursors,
      turnEnd: true,
    });
    const second = [...first, ...turns(["user", "and vitest"], ["assistant", "noted"])];
    await syncTurnSession({
      client,
      sessionId: "s1",
      turns: second,
      options,
      cursors,
      turnEnd: true,
    });

    expect(server.appends.map((a) => a.messages.map((m) => m.content))).toEqual([
      ["use zod", "ok"],
      ["and vitest", "noted"],
    ]);
    expect(server.appends.every((a) => a.turn_end === true && a.session === options)).toBe(true);
    expect(cursors.read("s1")?.session?.sent).toBe(4);
    expect(cursors.read("s1")?.dirty).toBeUndefined();
  });

  it("sends a compacted transcript whole, and the ids keep what the server has from repeating", async () => {
    const server = sessionsServer();
    const cursors = memoryCursorStore();
    const client = { appendSession: server.appendSession, bank: "b" };
    const full = turns(["user", "a"], ["assistant", "b"], ["user", "c"], ["assistant", "d"]);
    await syncTurnSession({
      client,
      sessionId: "s1",
      turns: full,
      options,
      cursors,
      turnEnd: true,
    });
    // The host dropped the first exchange and added a summary.
    const compacted = [...turns(["user", "summary of a/b"]), ...full.slice(2)];
    await syncTurnSession({
      client,
      sessionId: "s1",
      turns: compacted,
      options,
      cursors,
      turnEnd: true,
    });

    expect([...server.stored.values()]).toEqual(["a", "b", "c", "d", "summary of a/b"]);
  });

  it("leaves the turns owed when the append fails, so the next sync sends them again", async () => {
    const cursors = memoryCursorStore();
    const failing = {
      appendSession: vi.fn().mockRejectedValue(new Error("fetch failed")),
      bank: "b",
    };
    const t = turns(["user", "a"], ["assistant", "b"]);
    await expect(
      syncTurnSession({
        client: failing,
        sessionId: "s1",
        turns: t,
        options,
        cursors,
        turnEnd: true,
      })
    ).rejects.toThrow();
    expect(cursors.read("s1")).toMatchObject({ dirty: true, session: { sent: 0 } });

    const server = sessionsServer();
    const ok = { appendSession: server.appendSession, bank: "b" };
    await syncTurnSession({
      client: ok,
      sessionId: "s1",
      turns: t,
      options,
      cursors,
      turnEnd: true,
    });
    expect(server.appends[0].messages.map((m) => m.content)).toEqual(["a", "b"]);
  });
});

describe("retainLiveSession with a session", () => {
  const client = (server: ReturnType<typeof sessionsServer>) => {
    const retain = vi.fn().mockResolvedValue(undefined);
    return {
      retain,
      c: {
        appendSession: server.appendSession,
        retain,
        bank: "b",
        supportsAppendRetain: async () => false,
      } as never,
    };
  };
  const t = turns(["user", "a"], ["assistant", "b"]);

  it("goes to the session and writes nothing back", async () => {
    const server = sessionsServer();
    const { retain, c } = client(server);
    await retainLiveSession(c, "s1", t, "2026-12-21T00:00:00Z", "kilo", {
      cursors: memoryCursorStore(),
      session: options,
    });
    expect(server.appends).toHaveLength(1);
    expect(retain).not.toHaveBeenCalled();
  });

  it("writes back per turn on a server without sessions, and stays there for the session", async () => {
    const cursors = memoryCursorStore();
    const without = client(sessionsServer(false));
    await retainLiveSession(without.c, "s1", t, "2026-12-21T00:00:00Z", "kilo", {
      cursors,
      session: options,
    });
    expect(without.retain).toHaveBeenCalledTimes(1);

    // The server gained sessions mid-session: the document already has these turns, so a session
    // saving them again would double them. The session keeps writing back per turn.
    const server = sessionsServer();
    const withSessions = client(server);
    const more = [...t, ...turns(["user", "c"], ["assistant", "d"])];
    await retainLiveSession(withSessions.c, "s1", more, "2026-12-21T00:00:00Z", "kilo", {
      cursors,
      session: options,
    });
    expect(server.appends).toHaveLength(0);
    expect(withSessions.retain).toHaveBeenCalledTimes(1);
  });
});

describe("RuntimeCore with sessionsApi (the default)", () => {
  it("sends the idle transcript to the session with the turn's end", async () => {
    const server = sessionsServer();
    const retain = vi.fn();
    const client = {
      appendSession: server.appendSession,
      retain,
      bank: "bank-1",
      supportsAppendRetain: async () => true,
    } as never;
    const core = new RuntimeCore(client, "bank-1", resolveConfig({ autoSeed: false }), "kilo");
    const id = `rt-${Date.now()}-${Math.random()}`;
    core.setTranscriptSource(async () =>
      turns(["user", "ship on tuesdays"], ["assistant", "noted"])
    );
    await core.onSessionIdle(id);
    await core.flush();

    expect(retain).not.toHaveBeenCalled();
    expect(server.appends).toHaveLength(1);
    expect(server.appends[0]).toMatchObject({ turn_end: true });
    expect(server.appends[0].session?.tags).toContain("harness:kilo");
    expect(server.appends[0].session?.document_id).toBe(`conversation:${id}`);
  });
});

describe("replay of a session whose last append failed", () => {
  it("finishes it through the session, not the per-turn write-back", async () => {
    const { replayOrphanedSessions } = await import("./retain-hook");
    const server = sessionsServer();
    const retain = vi.fn();
    const cursors = memoryCursorStore();
    const cursor = {
      turns: 0,
      fingerprint: "",
      bank: "b",
      dirty: true,
      session: { sent: 0, fingerprint: "" },
    };
    await replayOrphanedSessions({
      harness: "kilo",
      currentSessionId: "other",
      // A token: cloud with none is the disabled setup.
      cfg: resolveConfig({ apiToken: "t" }),
      orphans: [{ sessionId: "lost", cursor }],
      cursors,
      fetchTurns: async () => turns(["user", "a"], ["assistant", "b"]),
      makeClient: () =>
        ({
          appendSession: server.appendSession,
          retain,
          bank: "b",
          supportsAppendRetain: async () => true,
        }) as never,
      deadline: Date.now() + 60_000,
    });
    expect(retain).not.toHaveBeenCalled();
    expect(server.appends[0].messages.map((m) => m.content)).toEqual(["a", "b"]);
    expect(cursors.read("lost")?.dirty).toBeUndefined();
  });
});
