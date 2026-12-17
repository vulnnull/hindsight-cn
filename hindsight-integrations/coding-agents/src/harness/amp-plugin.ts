/**
 * Adapter for Amp's plugin API (`amp`, npm `@sourcegraph/amp`; types in `@ampcode/plugin`).
 *
 * Amp runs each plugin file in `~/.config/amp/plugins/` as a long-lived Bun process and calls its
 * default export with the plugin API. That process serves every thread of ONE workspace — Amp
 * reloads plugins when the workspace changes — so one RuntimeCore per process, resolved from the
 * workspace root, is the whole bank story. The process's own cwd says nothing about the repository.
 *
 *  - `agent.start` → recall, and the injection returned as a hidden message on the user's turn.
 *  - `agent.end` (status `done`) → the WHOLE thread, read from Amp, written back. The event holds
 *    only the latest turn, and the write-back replaces the session's document with what it is
 *    given (#4963), so writing the event's messages alone would drop every earlier turn.
 *  - `registerTool` → the shared `hindsight_*` tools; `registerSkill` → the companion skills.
 *
 * Amp owns the plugin's stdout, so nothing here writes to it: diagnostics go through `diag`, and
 * user-facing notices through Amp's own notice line.
 */
import { isAbsolute, join } from "node:path";
import { z } from "zod";
import { diag } from "../core/diag";
import { resolveHostMemory } from "../core/host-client";
import type { ToolSpec } from "../core/page-tools";
import { RuntimeCore } from "../core/runtime";
import { readPackagedSkills, replaceSkillDir } from "../core/skill-sync";
import { type AmpMessage, readAmpMessages } from "../core/transcript-amp";

// ── Structural subset of the Amp plugin API ─────────────────────────────────────────────────────
// Declared locally so this package takes no dependency on Amp's nightly-versioned SDK; the real
// host passes a compatible object at load time.

interface AmpMessagesOptions {
  full?: boolean;
  from?: "start" | "end";
  offset?: number;
  limit?: number;
}

export interface AmpThread {
  id: string;
  messages(options?: AmpMessagesOptions): Promise<AmpMessage[]>;
}

interface AmpEventContext {
  thread: AmpThread;
}

interface AmpToolContext {
  thread: AmpThread;
  signal?: AbortSignal;
}

interface AmpToolDefinition {
  name: string;
  description: string;
  defer?: boolean;
  inputSchema: { type: "object"; [key: string]: unknown };
  execute(input: Record<string, unknown>, ctx: AmpToolContext): Promise<string>;
}

interface AgentStartEvent {
  thread: { id: string };
  message: string;
}

interface AgentEndEvent {
  thread: { id: string };
  status: "done" | "error" | "cancelled";
}

export interface AmpPluginAPI {
  logger: { log(...args: unknown[]): void };
  system: { workspaceRoot: unknown; cacheDirectory: string };
  helpers: { filePathFromURI(uri: unknown): string };
  ui?: { notify(message: string): Promise<void> };
  on(
    event: "agent.start",
    handler: (
      event: AgentStartEvent,
      ctx: AmpEventContext
    ) => Promise<{ message?: { content: string; display?: boolean } } | void>
  ): unknown;
  on(
    event: "agent.end",
    handler: (event: AgentEndEvent, ctx: AmpEventContext) => Promise<void>
  ): unknown;
  registerTool(definition: AmpToolDefinition): unknown;
  registerSkill?(definition: { path: string }): Promise<unknown>;
  threads?: { get(threadId: string): AmpThread };
  onDispose?(callback: () => Promise<void> | void): unknown;
}

/** How long the first prompt waits for the plugin-load seed before recalling without it. */
export const SEED_WAIT_MS = 2_000;

/** Amp clamps one read to 20 messages. */
const PAGE = 20;
/** A bound on the pages one read takes, so a host that ignores `offset` cannot loop forever:
 *  10,000 messages is far past any thread worth retaining whole. */
const MAX_PAGES = 500;

/**
 * Every message of the thread, compacted-away ones included, oldest first. Amp serves them 20 at a
 * time from the start of the thread.
 */
export async function readAmpThread(thread: AmpThread): Promise<AmpMessage[]> {
  const all: AmpMessage[] = [];
  for (let page = 0; page < MAX_PAGES; page++) {
    const batch = await thread.messages({
      full: true,
      from: "start",
      offset: page * PAGE,
      limit: PAGE,
    });
    all.push(...batch);
    if (batch.length < PAGE) return all;
  }
  return all;
}

/**
 * A shared ToolSpec as an Amp tool. The spec's Zod shape becomes the JSON Schema Amp sends the
 * model. Amp reports a THROWN error as a failed call and has no error flag on a returned result,
 * so a spec result marked `isError` is thrown, or the model would read the failure as an answer.
 * Not deferred: the injected preamble names these tools, and a deferred tool is only reachable
 * through Amp's tool search, which the model has no reason to run for a name it was just given.
 */
export function toAmpTool(spec: ToolSpec): AmpToolDefinition {
  const { $schema: _drop, ...inputSchema } = z.toJSONSchema(z.object(spec.inputSchema)) as Record<
    string,
    unknown
  >;
  return {
    name: spec.name,
    description: spec.description,
    defer: false,
    inputSchema: { ...inputSchema, type: "object" },
    async execute(input, ctx) {
      if (ctx?.signal?.aborted) throw new Error("cancelled");
      const r = await spec.handler(input);
      const text = r.content?.map((c) => c.text).join("\n") || "";
      if (r.isError) throw new Error(text || `${spec.name} failed`);
      return text;
    },
  };
}

/**
 * The lifecycle half, testable without Amp. Each thread's write-backs run one after another, so a
 * slow read of turn N can never land after turn N+1's and shrink the stored session.
 */
export function createAmpHooks(
  core: Pick<RuntimeCore, "onPrompt" | "getInjection" | "onTranscript" | "flush">,
  harness: string,
  sessionStart?: Promise<void>
) {
  const chains = new Map<string, Promise<void>>();
  return {
    async agentStart(
      event: AgentStartEvent
    ): Promise<{ message: { content: string; display: false } } | undefined> {
      // A brand-new bank skips its first auto-reflect until the seed has looked at it, so the
      // prompt waits for the seed — but only briefly. The seed runs git and can take 20 s on a
      // busy machine, and Amp holds the turn until this returns. Past the wait the turn recalls
      // as on a warm bank (opencode does not wait at all); a cold bank then just answers empty.
      let timer: ReturnType<typeof setTimeout> | undefined;
      await Promise.race([
        sessionStart,
        new Promise<void>((r) => (timer = setTimeout(r, SEED_WAIT_MS))),
      ]);
      clearTimeout(timer);
      const threadId = event.thread.id;
      await core.onPrompt(threadId, typeof event.message === "string" ? event.message.trim() : "");
      const injection = core.getInjection(threadId);
      if (!injection) {
        diag(harness, "inject_empty", { session: threadId });
        return undefined;
      }
      diag(harness, "inject_ok", { session: threadId, chars: injection.length });
      // A hidden message on the user's turn, not the system prompt: the block changes every turn,
      // and a system prompt carrying it would break the provider's prefix cache (#5914).
      return { message: { content: injection, display: false } };
    },
    agentEnd(event: AgentEndEvent, thread: AmpThread): Promise<void> {
      // An errored or cancelled turn has no finished answer to record; the next `done` turn reads
      // the whole thread again, so nothing is lost by skipping it.
      if (event.status !== "done") return Promise.resolve();
      const run = async () => {
        let turns;
        try {
          turns = readAmpMessages(await readAmpThread(thread));
        } catch (e) {
          // Never fall back to the event's messages: they are one turn, and writing them would
          // replace the whole session with it. The next finished turn retries.
          diag(harness, "transcript_read_failed", {
            session: thread.id,
            error: e instanceof Error ? e.name : "unknown",
          });
          return;
        }
        if (turns.length) await core.onTranscript(thread.id, turns, true);
      };
      const next = (chains.get(thread.id) ?? Promise.resolve()).then(run, run);
      chains.set(thread.id, next);
      return next;
    },
    /** Amp is stopping the plugin: give in-flight write-backs their bounded window. */
    dispose: () => core.flush(),
  };
}

/** The workspace's absolute path, or undefined when Amp runs without a file workspace. */
function workspaceDir(amp: AmpPluginAPI): string | undefined {
  try {
    const root = amp.system.workspaceRoot;
    const dir = root ? amp.helpers.filePathFromURI(root) : undefined;
    return dir && isAbsolute(dir) ? dir : undefined;
  } catch {
    return undefined;
  }
}

/**
 * Amp only registers a plugin skill from the plugin's directory or its cache directory, and this
 * plugin is a single file, so the packaged skills are copied into the cache and registered from
 * there — on every load, so an `npm update -g` upgrades them too. Fail-open: an Amp build without
 * skills support loses the skill, never the memory.
 */
async function registerSkills(amp: AmpPluginAPI, harness: string): Promise<void> {
  if (typeof amp.registerSkill !== "function") return;
  for (const skill of readPackagedSkills()) {
    try {
      const dst = join(amp.system.cacheDirectory, "skills", skill.name);
      replaceSkillDir(skill.location, dst);
      await amp.registerSkill({ path: dst });
      diag(harness, "skill_registered", { id: skill.name });
    } catch (e) {
      diag(harness, "skill_register_failed", {
        id: skill.name,
        error: e instanceof Error ? e.message : String(e),
      });
    }
  }
}

function createRuntime(harness: string, repoPath: string): RuntimeCore | undefined {
  const { cfg, bankId, client } = resolveHostMemory(harness, repoPath);
  if (cfg.disabled) return undefined; // global switch, per-bank opt-out or optInOnly
  return new RuntimeCore(client, bankId, cfg, harness, repoPath);
}

/**
 * Build the plugin's default export. `harness` is the name the host is known by ("amp"): it selects
 * the `harnesses.amp` config section, feeds `{harness}` bank templating and is stamped on every
 * retained document.
 */
export function createAmpPlugin(
  harness: string,
  makeRuntime: (harness: string, repoPath: string) => RuntimeCore | undefined = createRuntime
): (amp: AmpPluginAPI) => Promise<void> {
  return async (amp) => {
    const dir = workspaceDir(amp);
    if (!dir) {
      // Without a workspace there is no repository to pick a bank from; guessing one from the
      // process cwd would file memories under the wrong project.
      amp.logger.log("Hindsight memory is off: Amp has no workspace folder open.");
      return;
    }
    const core = makeRuntime(harness, dir);
    if (!core) return;
    core.setNotifier((title, message) => {
      amp.ui?.notify(`${title}: ${message}`).catch(() => {});
    });
    // A thread whose write-back failed before Amp stopped the plugin is read back by id on a
    // later load and replayed (#6559): Amp opens any thread by id, not only the live one.
    const threads = amp.threads;
    if (threads) {
      core.setPastSessionSource(async (id) =>
        readAmpMessages(await readAmpThread(threads.get(id)))
      );
    }
    // Started on the next tick, not here: its synchronous start (and the git it runs) would
    // otherwise hold up plugin load, and Amp waits for every plugin to load.
    const sessionStart = new Promise((r) => setTimeout(r, 0)).then(() => core.seedIfCold(dir));
    const hooks = createAmpHooks(core, harness, sessionStart);
    for (const spec of core.toolSpecs()) amp.registerTool(toAmpTool(spec));
    amp.on("agent.start", (event) => hooks.agentStart(event));
    amp.on("agent.end", (event, ctx) => hooks.agentEnd(event, ctx.thread));
    amp.onDispose?.(() => hooks.dispose());
    // Not awaited: Amp waits for every plugin to load, and its first skill reply was measured at
    // 1.5 s. The skills only need to be there by the time the agent looks for them.
    void registerSkills(amp, harness);
  };
}
