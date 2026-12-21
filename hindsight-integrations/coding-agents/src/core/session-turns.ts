/**
 * The conversation as a Hindsight session, for every harness whose transcript the plugin does not
 * read line by line (all but Claude Code and Codex, see core/session-sync.ts): the same normalized
 * turns the per-turn write-back sends (core/chat.ts) go to `POST .../sessions/{id}` instead, and the
 * server saves them into the same `conversation:<session>` document, several turns at a time.
 *
 * Each message's id comes from its role, its text and how many times that same text came before it
 * in the transcript — not its position, and not its timestamp. A host can drop the oldest turns when
 * it compacts, and some readers stamp a turn with the time they read it (the Stop hook adds the
 * final reply before the host has written it), so both would give one message a new id on the next
 * read and the session would store it twice. The server keeps the first message with an id.
 *
 * Tool activity arrives here already compacted into `role:"action"` lines (`Edit pay.py`). Each goes
 * as a tool call whose name is the line's first word and whose `command` is the rest: the server
 * rebuilds exactly that line when it saves the turn (`_action_line`: same target keys, same cap).
 * The server keeps only that first line, so what an action carries below it — the text of a memory
 * note the agent wrote (transcript-util's memoryNoteText) — goes as the agent's own message right
 * after the call; the per-turn write-back keeps it in the action line, and dropping it lost notes.
 */
import { createHash } from "node:crypto";
import { conversationDocument, type TransportTurn } from "./chat";
import type { Config } from "./config";
import { resolveRetainScopes, type HindsightClient } from "./hindsight";
import { fingerprintTurns, type RetainCursorStore } from "./retain-cursor";
import type { RetainStamp } from "./retain-stamp";
import type { SessionMessage, SessionOptions } from "./session-events";
import { sendable } from "./transcript-util";

/** Messages per append; the server takes at most 500. */
const BATCH = 200;
const APPEND_TIMEOUT_MS = 15_000;

/** How the session is set up: filed exactly like the per-turn write-back's document, so a bank
 *  reads the same whichever wrote it. No thoughts: those need a harness's tool hook (session-sync). */
export function turnSessionOptions(
  cfg: Pick<Config, "observationScopes">,
  sessionId: string,
  harness: string,
  stamp: RetainStamp | undefined
): SessionOptions {
  const doc = conversationDocument(sessionId, harness, stamp);
  return {
    document_id: doc.documentId,
    thoughts: false,
    document: true,
    tags: doc.tags,
    metadata: doc.metadata,
    context: doc.context,
    strategy: "conversation",
    observation_scopes: resolveRetainScopes(doc.tags, cfg.observationScopes),
  };
}

/** The turns from `from` on as session messages, ids as in the module doc: counted over the whole
 *  transcript, so a turn gets the same id whichever sync sends it. Action lines are left out with
 *  `retainActions` off (`sendable`), like the per-turn write-back leaves them out. */
export function turnMessages(turns: TransportTurn[], from = 0): SessionMessage[] {
  const kept = new Set(sendable(turns));
  const seen = new Map<string, number>();
  const out: SessionMessage[] = [];
  for (const [i, t] of turns.entries()) {
    const key = createHash("sha1").update(`${t.role}\n${t.content}`).digest("hex").slice(0, 24);
    const n = seen.get(key) ?? 0;
    seen.set(key, n + 1);
    if (i < from || !kept.has(t)) continue;
    const id = `t:${key}:${n}`;
    const timestamp = t.timestamp ? { timestamp: t.timestamp } : {};
    if (t.role === "action") {
      const line = t.content.split("\n")[0].trim();
      const space = line.indexOf(" ");
      const name = (space < 0 ? line : line.slice(0, space)) || "tool";
      const target = space < 0 ? "" : line.slice(space + 1);
      out.push({
        id,
        role: "assistant",
        tool_calls: [
          {
            id,
            type: "function",
            function: { name, arguments: JSON.stringify(target ? { command: target } : {}) },
          },
        ],
        ...timestamp,
      });
      const note = t.content.split("\n").slice(1).join("\n").trim();
      if (note) out.push({ id: `${id}:note`, role: "assistant", content: note, ...timestamp });
    } else if (t.role === "user" || t.role === "assistant") {
      out.push({ id, role: t.role, content: t.content, ...timestamp });
    }
  }
  return out;
}

export type TurnSyncResult = "sent" | "unsupported";

/**
 * Send the turns not sent yet into the session, ending the turn when the agent has finished it.
 * Progress is kept on the session's retain cursor (`session`): only turns past it go, unless the
 * transcript changed under it (a compaction), and then all of it goes and the ids keep what the
 * server already has from being stored twice.
 *
 * A failed append leaves the cursor `dirty` with its progress unchanged, so the next write-back,
 * or another session's replay of it (retain-hook's replayOrphanedSessions), sends the same turns
 * again. Throws on that failure, like the per-turn write-back.
 */
export async function syncTurnSession(args: {
  client: Pick<HindsightClient, "appendSession" | "bank">;
  sessionId: string;
  turns: TransportTurn[];
  options: SessionOptions;
  cursors?: RetainCursorStore;
  stamp?: RetainStamp;
  turnEnd: boolean;
}): Promise<TurnSyncResult> {
  const { client, sessionId, turns, cursors } = args;
  const cursor = cursors?.read(sessionId);
  const prev = cursor?.session;
  // A transcript shorter than what went, or different under it, was compacted or replaced.
  const from =
    prev && prev.sent <= turns.length && fingerprintTurns(turns, prev.sent) === prev.fingerprint
      ? prev.sent
      : 0;
  const messages = turnMessages(turns, from);
  const at = (sent: number) => ({
    // `turns` stays 0: it counts what the per-turn write-back put in the document, and a session
    // that has a cursor with turns in it and no `session` keeps writing per turn (see chat.ts).
    turns: 0,
    fingerprint: "",
    bank: client.bank,
    ...(args.stamp ? { stamp: args.stamp } : {}),
    session: { sent, fingerprint: fingerprintTurns(turns, sent) },
  });
  // Owed until the append is confirmed: a host that exits mid-request leaves it for a replay.
  cursors?.write(sessionId, { ...at(from), dirty: true });
  for (let i = 0; i === 0 || i < messages.length; i += BATCH) {
    const last = i + BATCH >= messages.length;
    const r = await client.appendSession(
      sessionId,
      {
        messages: messages.slice(i, i + BATCH),
        ...(last && args.turnEnd ? { turn_end: true } : {}),
        acked_thought: 0,
        // Merged over what the session has, so sending it every time costs nothing and needs no
        // "opened" bookkeeping across processes.
        session: args.options,
      },
      APPEND_TIMEOUT_MS
    );
    // Nothing was stored: the caller writes the turns back per turn, and that write-back's cursor
    // (no `session`) keeps the rest of this session on that path.
    if (!r.supported) return "unsupported";
  }
  cursors?.write(sessionId, at(turns.length));
  return "sent";
}
