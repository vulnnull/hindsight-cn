/**
 * The conversation as a Hindsight session (servers with `POST .../sessions/{id}`): the
 * plugin only streams the conversation and hands notes over. Saving the conversation into memory
 * and, with `autoInject: "thoughts"`, the live session (what a moment is, what the agent was already
 * told, the reflect question) all happen on the server.
 *
 * One sync reads the transcript's new complete lines, sends them as session messages (plus the
 * files the work changed, when a tool that can change them just ran and they moved), and returns the notes the server has
 * not handed out yet. Every step is safe to repeat: messages carry ids from the transcript, so a
 * line sent twice is stored once, and the transcript offset only moves once the server took it.
 *
 * On a server without sessions the first sync answers `unsupported`: the Stop hook then writes the
 * conversation back itself (core/retain-hook.ts), and there is no live session.
 */
import { createHash } from "node:crypto";
import {
  closeSync,
  mkdirSync,
  openSync,
  readFileSync,
  rmSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { join } from "node:path";
import { conversationDocument } from "./chat";
import { isLive, type Config } from "./config";
import { resolveRetainScopes, type HindsightClient } from "./hindsight";
import { buildRetainStamp } from "./retain-stamp";
import type {
  EventsOf,
  FileChange,
  SessionMessage,
  SessionThought,
  SessionOptions,
} from "./session-events";
import { ownSessionLines, stripInjectedMemory } from "./transcript-util";
import { diag } from "./diag";
import { jsonlLines } from "./jsonl";
import { describeError } from "./log";
import { sleep } from "./util";
import { renderNote, sourceFiles } from "./live";

/** A crashed or killed holder leaves its lock behind; past this age anyone may take it. */
const STALE_LOCK_MS = 60_000;
/** How long a sync waits for another one to finish: the prompt and turn end it carries
 *  exist only in this process, so it waits rather than drop them. */
const LOCK_WAIT_MS = 5_000;
const APPEND_TIMEOUT_MS = 10_000;
/** Messages per append: a long transcript read for the first time goes in a few requests. */
const BATCH = 200;
/** What memory must mind in a coding session, added to the server's own question at every check
 *  (`state.thought_query`, kept by the server until changed). The server's question serves any agent;
 *  these are the code-specific rules the published start reflect asks for (`buildReflectQuery`), plus
 *  the two lines the server's question carried until 2026-12-17. The agent's own reflect calls
 *  (`hindsight_reflect`) send the same rules (`withCodingRules`). */
export const THOUGHT_QUERY =
  "This is coding work in a software repository. Report recorded DECISIONS and their rationale, never the " +
  "current implementation: what the code does (a commit's diff, how a function works now) is a state, never " +
  "a decision, and does not supersede a recorded decision however recent; say it departs from the decision. " +
  "When a decided rule bears on my work, reproduce it COMPLETELY and VERBATIM: every condition, value, " +
  "carve-out and exception. Memory saw the code as it was then, not as it is now: never say what a file " +
  "holds now.";

export type SessionClient = Pick<HindsightClient, "appendSession">;

/** What the plugin keeps per session between hooks. */
export interface SessionSyncState {
  /** Bytes of the transcript already sent. */
  offset: number;
  /** The last note handed to the hooks to deliver; sent back as `acked_thought`. */
  ack: number;
  /** The changed files last sent, by hash. */
  filesHash: string;
  /** Whether the session's options were sent (the first append creates the session). */
  opened: boolean;
  /** The bank the session was opened in. A session that moves into another repo continues in that
   *  repo's bank, where it is a new session: its options go again, or it starts there with live off
   *  and no harness (seen in beta: sessions that cd'd between repos had 0 checks in the second). */
  bank?: string;
  /** The server has no sessions: no live session, and the plugin writes the conversation back itself. */
  unsupported: boolean;
  /** Prompts the prompt hook already sent, by hash, so the transcript's copy is not sent again. */
  prompts: string[];
  /** Final replies the Stop hook already sent, by hash, likewise. */
  replies: string[];
}

export const emptySyncState = (): SessionSyncState => ({
  offset: 0,
  ack: 0,
  filesHash: "",
  opened: false,
  unsupported: false,
  prompts: [],
  replies: [],
});

const hash = (s: string): string => createHash("sha1").update(s).digest("hex");
/** A prompt or reply as both its hook and the transcript see it: a hook gets it trimmed, the
 *  transcript keeps its newline. */
const textHash = (s: string): string => hash(s.trim());

function loadState(file: string): SessionSyncState {
  try {
    return {
      ...emptySyncState(),
      ...(JSON.parse(readFileSync(file, "utf8")) as Partial<SessionSyncState>),
    };
  } catch {
    return emptySyncState();
  }
}

/** Whether this session already found the server without sessions (read without the lock). */
export function sessionsUnsupported(dir: string): boolean {
  return loadState(join(dir, "session.json")).unsupported;
}

async function lock(path: string, waitMs: number): Promise<boolean> {
  const deadline = Date.now() + waitMs;
  for (;;) {
    try {
      closeSync(openSync(path, "wx"));
      return true;
    } catch {
      try {
        if (Date.now() - statSync(path).mtimeMs > STALE_LOCK_MS) {
          rmSync(path, { force: true });
          continue;
        }
      } catch {
        continue; // released between our two calls: try again at once
      }
      if (Date.now() >= deadline) return false;
      await sleep(50);
    }
  }
}

/**
 * The transcript's new complete lines as messages; a half-written last line waits for next time.
 *
 * Read and decoded one line at a time (jsonlLines). It used to read the whole delta into one buffer
 * and decode it as one string: a turn that wrote more than ~512MB threw ERR_STRING_TOO_LONG, the
 * offset never moved, and every later sync of that session failed the same way (#7658). A line over
 * the cap, or one the harness's reader throws on, is skipped with a diag line and the offset moves
 * past it, so one bad record can not block the session either.
 */
function readNew(
  transcript: string | undefined,
  state: SessionSyncState,
  eventsOf: EventsOf,
  sessionId: string,
  harness: string,
  maxLineBytes?: number
): { messages: SessionMessage[]; offset: number } {
  if (!transcript) return { messages: [], offset: state.offset };
  let from: number;
  try {
    // A transcript shorter than what was sent was replaced (a new file under the same path): start
    // over; ids from the lines themselves keep the server from storing what it already has.
    from = statSync(transcript).size < state.offset ? 0 : state.offset;
  } catch {
    return { messages: [], offset: state.offset };
  }
  let offset = from;
  // Per line, only what the fork rule below reads and the line's messages: keeping the parsed lines
  // would keep every huge tool output in memory until the read ends.
  const lines: {
    sessionId?: unknown;
    requestSessionId?: unknown;
    forkedFrom?: unknown;
    events: SessionMessage[];
  }[] = [];
  try {
    for (const { text, at, end } of jsonlLines(transcript, { from, maxLineBytes })) {
      offset = end;
      if (text === undefined) {
        diag(harness, "session_line_skipped", { offset: at, bytes: end - at - 1 });
        continue;
      }
      let line: unknown;
      try {
        line = JSON.parse(text);
      } catch {
        continue;
      }
      if (!line || typeof line !== "object") continue;
      const l = line as Record<string, unknown>;
      let events: SessionMessage[];
      try {
        events = eventsOf(l, at);
      } catch (e) {
        diag(harness, "session_line_unreadable", { offset: at, error: describeError(e) });
        continue;
      }
      lines.push({
        sessionId: l.sessionId,
        requestSessionId: l.requestSessionId,
        forkedFrom: l.forkedFrom,
        events,
      });
    }
  } catch (e) {
    // What was read so far stands: the offset is the end of its last full line.
    diag(harness, "session_read_failed", { offset, error: describeError(e) });
  }
  // A fork's or a continuation's copied history is already in its parent's session: skip it, by the
  // same rule as the Stop hook's write-back (#7605). It sits at the top of the file, so in the first read.
  // The session's own id is the hook's, not the file's last one as in the write-back: a first read
  // may hold only a continuation's copied lines, all under the old id. Claude Code names its
  // transcript lines with the same session_id it hands the hook (checked on 2.1.351, forks included).
  const messages: SessionMessage[] = [];
  for (const { events } of ownSessionLines(lines, sessionId)) {
    for (const m of events) {
      // The prompt hook sent this request already, under its own id; the Stop hook this reply.
      const seen =
        m.content === undefined
          ? null
          : m.role === "user"
            ? state.prompts
            : m.role === "assistant"
              ? state.replies
              : null;
      const sent = seen ? seen.indexOf(textHash(m.content ?? "")) : -1;
      if (seen && sent >= 0) {
        seen.splice(sent, 1);
        continue;
      }
      messages.push(m);
    }
  }
  return { messages, offset };
}

export interface SyncResult {
  /** Rendered notes to deliver, oldest first. */
  notes: string[];
  /** The server has no sessions. */
  unsupported: boolean;
  /** The server is still checking the latest moment: a note may follow. */
  checking?: boolean;
}

/**
 * Send the session what happened since the last sync, and take the notes it has for the agent.
 * The prompt being submitted and the turn's end are what this hook knows and the transcript may
 * not have yet (the prompt is also recorded so its transcript copy is skipped).
 */
export async function syncSession(args: {
  /** Names the harness in diag lines. */
  harness: string;
  sessionId: string;
  transcriptPath?: string;
  cwd: string;
  dir: string;
  /** The bank this append goes to (the client's); a change reopens the session there. */
  bankId?: string;
  client: SessionClient;
  eventsOf: EventsOf;
  /** How the session is set up; built only for the append that opens it. */
  options: () => SessionOptions;
  prompt?: { text: string };
  turnEnd?: boolean;
  /** The turn's final reply, from the Stop hook: the transcript may not hold it yet when the turn
   *  ends (Claude Code writes it after Stop runs), and it is the message that credits memory. */
  reply?: string;
  files?: (cwd: string) => FileChange[];
  /** false = tool calls and their output are not sent (`retainActions`, #7588): the server would
   *  save each call as an action line. The files they changed still go as `state`. */
  sendTools?: boolean;
  /** Tests only: a smaller line cap than jsonl's 64MB. */
  maxLineBytes?: number;
}): Promise<SyncResult> {
  const none: SyncResult = { notes: [], unsupported: false };
  mkdirSync(args.dir, { recursive: true });
  const lockFile = join(args.dir, "session.lock");
  const stateFile = join(args.dir, "session.json");
  if (!(await lock(lockFile, LOCK_WAIT_MS))) return none;
  try {
    const state = loadState(stateFile);
    if (state.unsupported) return { ...none, unsupported: true };
    if (args.bankId && state.bank !== args.bankId) {
      // Only what happens from here on goes to the new bank: the offset stays, so the transcript
      // already sent is not sent (and saved, and paid for) a second time.
      if (state.bank) state.opened = false;
      state.bank = args.bankId;
    }
    const read = readNew(
      args.transcriptPath,
      state,
      args.eventsOf,
      args.sessionId,
      args.harness,
      args.maxLineBytes
    );
    const messages = read.messages;
    // Stripped like the transcript's copy (claudeEventsOf): the host's own wrappers in a prompt
    // are not the user's words (#7262), and the hash must match that copy for it to be skipped.
    const said = stripInjectedMemory(args.prompt?.text ?? "");
    if (said.trim()) {
      const h = textHash(said);
      state.prompts = [...state.prompts, h].slice(-20);
      messages.push({
        id: `prompt:${h.slice(0, 16)}:${read.offset}`,
        role: "user",
        content: said,
      });
    }
    // The files changed so far ride along whenever any tool just ran and they moved: the server reads
    // them with the agent's work. Any tool, not the ones whose names say edit or shell (until
    // 2026-12-08): a harness names its tools as it likes, and the hash keeps an unchanged list unsent.
    let filesState: { files: FileChange[] } | undefined;
    if (messages.some((m) => m.tool_calls?.length)) {
      const files = (args.files ?? sourceFiles)(args.cwd);
      const h = hash(JSON.stringify(files));
      if (h !== state.filesHash) {
        filesState = { files };
        state.filesHash = h;
      }
    }
    const reply = args.turnEnd ? args.reply?.trim() : undefined;
    if (reply) {
      const h = textHash(reply);
      const inTranscript = messages.some(
        (m) => m.role === "assistant" && m.content !== undefined && textHash(m.content) === h
      );
      if (!inTranscript) {
        state.replies = [...state.replies, h].slice(-20);
        messages.push({ id: `reply:${h.slice(0, 16)}`, role: "assistant", content: reply });
      }
    }

    const sent =
      args.sendTools === false
        ? messages.filter((m) => m.role !== "tool" && !m.tool_calls?.length)
        : messages;

    const notes: SessionThought[] = [];
    let checking = false;
    // At least one append, even with nothing new: it is also how notes written since are fetched.
    // The files and the turn end go with the last one, after every message they follow.
    for (let i = 0; i === 0 || i < sent.length; i += BATCH) {
      const last = i + BATCH >= sent.length;
      const r = await args.client.appendSession(
        args.sessionId,
        {
          messages: sent.slice(i, i + BATCH),
          // The thought query goes with the session's first append; the server keeps it from then on.
          ...((last && filesState) || !state.opened
            ? {
                state: {
                  ...(last ? filesState : {}),
                  ...(state.opened ? {} : { thought_query: THOUGHT_QUERY }),
                },
              }
            : {}),
          ...(last && args.turnEnd ? { turn_end: true } : {}),
          acked_thought: state.ack,
          ...(state.opened ? {} : { session: args.options() }),
        },
        APPEND_TIMEOUT_MS
      );
      if (!r.supported) {
        state.unsupported = true;
        writeFileSync(stateFile, JSON.stringify(state));
        return { ...none, unsupported: true };
      }
      state.opened = true;
      checking = r.checking === true;
      for (const n of r.thoughts)
        if (n.seq > state.ack && !notes.some((x) => x.seq === n.seq)) notes.push(n);
    }
    // Sent: the transcript is read up to here. Handed over: the notes are this hook's to deliver.
    state.offset = read.offset;
    notes.sort((a, b) => a.seq - b.seq);
    if (notes.length) state.ack = notes[notes.length - 1].seq;
    writeFileSync(stateFile, JSON.stringify(state));
    return { notes: notes.map((n) => renderNote(n, args.cwd)), unsupported: false, checking };
  } finally {
    rmSync(lockFile, { force: true });
  }
}

/**
 * The session as this plugin sets it up: the live session on with `autoInject: "thoughts"`, and the
 * conversation saved at the end of each turn into the document the plugin has always written
 * (`conversation:<session>`), filed exactly as the plugin's own write-back files it — so a bank
 * reads the same whether the plugin or the session wrote it. `retainSessions: false` turns the
 * saving off.
 */
export function sessionOptions(args: {
  cfg: Config;
  harness: string;
  sessionId: string;
  bankId: string;
  cwd: string;
  sessionRoot?: string;
}): SessionOptions {
  const { cfg, harness, sessionId, bankId } = args;
  const doc = conversationDocument(
    sessionId,
    harness,
    buildRetainStamp(cfg, {
      directory: args.cwd,
      sessionRoot: args.sessionRoot,
      harness,
      bankId,
      sessionId,
    })
  );
  return {
    document_id: doc.documentId,
    thoughts: isLive(cfg, harness),
    document: cfg.retainSessions !== false,
    tags: doc.tags,
    metadata: doc.metadata,
    context: doc.context,
    strategy: "conversation",
    observation_scopes: resolveRetainScopes(doc.tags, cfg.observationScopes),
  };
}
