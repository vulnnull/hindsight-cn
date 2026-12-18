/**
 * The live session's hook (`autoInject: "thoughts"`, see core/session-sync.ts), for every harness
 * with a PostToolUse hook that hands `additionalContext` to the model (Claude Code, Codex;
 * SESSION_HARNESSES in core/session-events.ts names each one's entry file and how to read its
 * transcript). A hook in two halves, so the agent never waits on memory:
 *
 *  - the hook itself (milliseconds): hand over a note an earlier sync left, as `additionalContext`
 *    next to this tool result, then start this step's sync in a detached background process;
 *  - the background process (`--work`): send the transcript's new lines to the session and stash
 *    the notes it returns (the live session itself runs in Hindsight); the next tool call (or prompt, or
 *    Stop) hands them over. A server without sessions has no live session: the hook stays silent.
 *
 * Claude Code's own background hooks were tried and do not fit: an `async` hook's context arrives
 * only with the user's next message (never mid-task in `claude -p`), and an `asyncRewake` one is
 * shown to the agent as "PostToolUse hook blocking error" — the framing under which an agent read a
 * real decision as an injection and refused it. A plain hook's `additionalContext` is the channel
 * the sde-bench watcher measured.
 */
import { spawn } from "node:child_process";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { deriveBankIdOrSkip } from "./bank";
import { applyBankConfig, loadConfig, isLive, type Config, asksForThoughts } from "./config";
import { DAEMON_WAIT_RETAIN_MS, ensureDaemon } from "./daemon";
import { diag, readHookEvent } from "./diag";
import { HindsightClient } from "./hindsight";
import { describeError } from "./log";
import { sessionRootDir, stashPendingContext, takePendingContext } from "./session-cache";
import { SESSION_HARNESSES } from "./session-events";
import { sessionOptions, sessionsUnsupported, syncSession, type SyncResult } from "./session-sync";
import { commandHeaders } from "./header-command";

const EVENT_ENV = "HINDSIGHT_LIVE_EVENT";

/** Where a session's sync state lives (the Stop hook reads it too). */
export const sessionStateDir = (sessionId: string): string =>
  join(tmpdir(), "hindsight-live", sessionId.replace(/[^\w-]/g, "_"));

/** The pending-context slot the live session's notes wait in until a hook hands them over. */
export const notesKey = (harness: string): string => `${harness}-live`;

interface LiveEvent {
  session_id?: string;
  transcript_path?: string;
  cwd?: string;
  /** The prompt being submitted, when the prompt hook started this sync. */
  prompt?: string;
  /** The turn's final reply, when the Stop hook started this sync. */
  reply?: string;
  /** The turn ended (a Stop hook's sync handed over to the background). */
  turn_end?: boolean;
  /** Retry a failed sync until this time (ms since epoch): a Stop whose sync failed hands it over. */
  retry_until?: number;
}

/** How long a failed sync waits before it tries again, while it may retry. */
const RETRY_EVERY_MS = 15_000;

/** Start a sync without waiting for it: the sync outlives the hook. The prompt hook starts one
 *  too, so the heads-up check starts while the agent reads its first files, not at its first tool
 *  call. */
export function startSync(harness: string, ev: LiveEvent): void {
  const entry = SESSION_HARNESSES[harness]?.entry;
  if (!entry || !ev.session_id) return;
  try {
    const self = join(dirname(fileURLToPath(import.meta.url)), entry);
    const child = spawn(process.execPath, [self, "--work"], {
      detached: true,
      stdio: "ignore",
      windowsHide: true,
      env: { ...process.env, [EVENT_ENV]: JSON.stringify(ev) },
    });
    child.on("error", () => {});
    child.unref();
  } catch {
    /* best-effort: a failed spawn must not touch the agent */
  }
}

/** The config this repo's session runs with, or null when it is not live: the per-bank and
 *  per-path overrides apply, as in session start and the prompt hook, so a repo set to "reflect"
 *  (or outside `optInOnly`) gets neither the notes nor a detached sync per tool call. */
export function liveConfig(harness: string, cwd: string): { cfg: Config; bankId: string } | null {
  const base = loadConfig({ harness });
  // The hook runs on every tool call of every Claude Code and Codex session, live or not. Nothing
  // asks for "thoughts" anywhere (globally, per bank or per path): exit before working out the
  // bank, which can run git, so a default install pays only for loading its config.
  if (!asksForThoughts(base)) return null;
  const derived = deriveBankIdOrSkip(base, cwd, harness);
  if (derived === null) return null;
  const resolved = applyBankConfig(base, derived, cwd);
  return resolved.cfg.disabled || !isLive(resolved.cfg, harness) ? null : resolved;
}

/** The session's sync, or null when the server has no sessions (the plugin then writes back itself). */
export async function syncHarnessSession(
  harness: string,
  ev: LiveEvent,
  resolved: { cfg: Config; bankId: string },
  turnEnd = false
): Promise<SyncResult | null> {
  const eventsOf = SESSION_HARNESSES[harness]?.eventsOf;
  const sessionId = ev.session_id;
  if (!eventsOf || !sessionId) return null;
  const cwd = ev.cwd ?? process.cwd();
  const { cfg, bankId } = resolved;
  const r = await syncSession({
    harness,
    sessionId,
    transcriptPath: ev.transcript_path,
    cwd,
    dir: sessionStateDir(sessionId),
    bankId,
    client: new HindsightClient({
      apiUrl: cfg.apiUrl,
      apiToken: cfg.apiToken,
      headers: cfg.apiHeaders,
      headersProvider: commandHeaders(cfg.apiHeadersCommand),
      bank: bankId,
    }),
    eventsOf,
    options: () =>
      sessionOptions({
        cfg,
        harness,
        sessionId,
        bankId,
        cwd,
        sessionRoot: sessionRootDir(harness, sessionId, cwd),
      }),
    ...(ev.prompt ? { prompt: { text: ev.prompt } } : {}),
    turnEnd,
    ...(ev.reply ? { reply: ev.reply } : {}),
    // The live session follows the tool calls, so "thoughts" keeps sending them.
    sendTools: cfg.retainActions || isLive(cfg, harness),
  });
  return r.unsupported ? null : r;
}

/** Run `fn`, trying again every `everyMs` while it fails and another try still starts before `until`. */
export async function retrying<T>(
  fn: () => Promise<T>,
  until: number,
  everyMs = RETRY_EVERY_MS
): Promise<T> {
  for (;;) {
    try {
      return await fn();
    } catch (e) {
      if (Date.now() + everyMs > until) throw e;
      await new Promise((r) => setTimeout(r, everyMs));
    }
  }
}

/** The background half: send what the session did, and leave its notes for the next tool call. */
async function backgroundSync(harness: string, ev: LiveEvent): Promise<void> {
  if (!ev.session_id) return;
  const resolved = liveConfig(harness, ev.cwd ?? process.cwd());
  if (!resolved) return;
  await ensureDaemon(resolved.cfg, harness, { waitMs: DAEMON_WAIT_RETAIN_MS });
  // A Stop hook whose sync failed (the server restarting) hands it here with a deadline: the turn's
  // last reply carries the agent's verdicts on its thoughts, and with no next prompt in the session it
  // was never sent (live, 2026-12-09: a server restart under load took four minutes and a session
  // that ended in it lost its two "Thanks" lines).
  const synced = await retrying(
    () => syncHarnessSession(harness, ev, resolved, ev.turn_end === true),
    ev.retry_until ?? 0
  );
  if (!synced) return;
  for (const note of synced.notes) stashPendingContext(notesKey(harness), ev.session_id, note);
  if (synced.notes.length) diag(harness, "live_notes", { count: synced.notes.length });
}

async function main(harness: string): Promise<string | null> {
  // Grok Build runs Claude Code's hooks too (its compatibility layer): not this session's agent.
  if (process.env.HINDSIGHT_DISABLE_HOOKS || process.env.GROK_HOOK_EVENT) return null;
  if (process.argv[2] === "--work") {
    await backgroundSync(harness, JSON.parse(process.env[EVENT_ENV] ?? "{}") as LiveEvent);
    return null;
  }
  const ev = readHookEvent(harness) as LiveEvent | null;
  if (!ev?.session_id || !liveConfig(harness, ev.cwd ?? process.cwd())) return null;
  const note = takePendingContext(notesKey(harness), ev.session_id);
  if (note) diag(harness, "live_delivered", { chars: note.length });
  // A server without sessions answered once: no sync per tool call for the rest of the session.
  if (!sessionsUnsupported(sessionStateDir(ev.session_id)))
    startSync(harness, {
      session_id: ev.session_id,
      transcript_path: ev.transcript_path,
      cwd: ev.cwd,
    });
  return note ?? null;
}

export function runLiveHook(harness: string): void {
  main(harness).then(
    (note) => {
      if (note)
        process.stdout.write(
          JSON.stringify({
            hookSpecificOutput: { hookEventName: "PostToolUse", additionalContext: note },
          })
        );
      process.exit(0);
    },
    (e) => {
      // A live-session failure must never reach the agent: stay silent, leave a trail.
      diag(harness, "live_error", { error: describeError(e) });
      process.exit(0);
    }
  );
}
