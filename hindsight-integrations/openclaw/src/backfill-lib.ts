import { homedir } from "os";
import { dirname, join, resolve } from "path";
import { readFileSync, existsSync, mkdirSync, writeFileSync, readdirSync } from "fs";
import {
  deriveBankId,
  getIdentitySkipReason,
  isOperationalSessionKey,
  prepareRetentionTranscript,
  resolveSessionIdentity,
  withoutPluginSteering,
} from "./index.js";
import { compileSessionPatterns, matchesSessionPattern } from "./session-patterns.js";
import type { PluginConfig, PluginHookAgentContext } from "./types.js";
import { parseSessionFile } from "./session-file.js";
import type { ParsedSessionFile, SessionMessage } from "./session-file.js";

// Re-exported: these used to live here and callers import them from this module.
export { parseSessionFile };
export type { ParsedSessionFile, SessionMessage };

export interface BackfillCliOptions {
  openclawRoot: string;
  includeArchive: boolean;
  selectedAgents?: Set<string>;
  limit?: number;
  bankStrategy: "mirror-config" | "agent" | "fixed";
  fixedBank?: string;
}

export interface BackfillPlanEntry {
  filePath: string;
  agentId: string;
  sessionId: string;
  startedAt?: string;
  bankId: string;
  documentId: string;
  transcript: string;
  messageCount: number;
}

export interface BackfillCheckpointEntry {
  status: "enqueued" | "completed" | "failed";
  bankId: string;
  filePath: string;
  sessionId: string;
  updatedAt: string;
  error?: string;
}

export interface BackfillCheckpoint {
  version: 1;
  entries: Record<string, BackfillCheckpointEntry>;
}

interface RawBackfillCheckpointEntry extends Omit<BackfillCheckpointEntry, "status"> {
  status: BackfillCheckpointEntry["status"] | "queued";
}

interface RawBackfillCheckpoint {
  version: 1;
  entries: Record<string, RawBackfillCheckpointEntry>;
}

interface SessionDirectory {
  agentId: string;
  path: string;
}

const DEFAULT_PLUGIN_CONFIG: PluginConfig = {
  dynamicBankId: true,
  retainRoles: ["user", "assistant"],
};

export function defaultOpenClawRoot(): string {
  return resolve(join(homedir(), ".openclaw"));
}

export function defaultCheckpointPath(openclawRoot: string): string {
  return join(openclawRoot, "data", "hindsight-backfill-checkpoint.json");
}

export function loadPluginConfigFromOpenClawRoot(openclawRoot: string): PluginConfig {
  const configPath = join(openclawRoot, "openclaw.json");
  const raw = JSON.parse(readFileSync(configPath, "utf8")) as {
    plugins?: { entries?: Record<string, { config?: PluginConfig }> };
  };
  return {
    ...DEFAULT_PLUGIN_CONFIG,
    ...(raw.plugins?.entries?.["hindsight-openclaw"]?.config || {}),
  };
}

function sessionDirectories(openclawRoot: string, includeArchive: boolean): SessionDirectory[] {
  const agentsRoot = join(openclawRoot, "agents");
  if (!existsSync(agentsRoot)) {
    return [];
  }
  const result: SessionDirectory[] = [];
  for (const entry of readdirSync(agentsRoot, { withFileTypes: true })) {
    if (!entry.isDirectory()) continue;
    const agentId = entry.name;
    const sessionsDir = join(agentsRoot, agentId, "sessions");
    if (existsSync(sessionsDir)) {
      result.push({ agentId, path: sessionsDir });
    }
    if (includeArchive) {
      const archiveDir = join(agentsRoot, agentId, "sessions-archive-from-migration_backup");
      if (existsSync(archiveDir)) {
        result.push({ agentId, path: archiveDir });
      }
    }
  }
  return result.sort((a, b) => a.agentId.localeCompare(b.agentId) || a.path.localeCompare(b.path));
}

export function discoverSessionFiles(
  openclawRoot: string,
  includeArchive: boolean
): Array<{ agentId: string; filePath: string }> {
  const sessions: Array<{ agentId: string; filePath: string }> = [];
  for (const dir of sessionDirectories(openclawRoot, includeArchive)) {
    for (const entry of readdirSync(dir.path, { withFileTypes: true })) {
      if (!entry.isFile() || !entry.name.endsWith(".jsonl")) continue;
      sessions.push({
        agentId: dir.agentId,
        filePath: join(dir.path, entry.name),
      });
    }
  }
  return sessions.sort(
    (a, b) => a.agentId.localeCompare(b.agentId) || a.filePath.localeCompare(b.filePath)
  );
}

/** A session the plan leaves out because live saving would not have saved it. */
export interface BackfillSkip {
  agentId: string;
  sessionId: string;
  reason: string;
}

type TargetBank = { bankId: string } | { skipReason: string };

/**
 * Pick the bank live saving would have used for this session, through the same
 * identity checks the live hooks run, or say why live saving would have skipped
 * it. The context used to carry no provider or sender, so with a bank keyed by
 * user every session landed in an `anonymous` bank nothing recalls (#6892).
 */
function mirrorConfigBank(session: ParsedSessionFile, pluginConfig: PluginConfig): TargetBank {
  const ctx: PluginHookAgentContext = {
    agentId: session.agentId,
    sessionKey: session.sessionKey,
    messageProvider: session.messageProvider,
    senderId: session.senderId,
  };
  const { resolvedCtx, reason } = getIdentitySkipReason(ctx, pluginConfig);
  if (reason) {
    return { skipReason: reason.detail };
  }
  const provider = resolvedCtx?.messageProvider;
  if (provider && pluginConfig.excludeProviders?.includes(provider)) {
    return { skipReason: `excluded provider ${provider}` };
  }
  const bankId = deriveBankId(resolvedCtx, pluginConfig);
  // Live saving falls back to a per-agent sender only when a run really had none.
  // History that doesn't say who sent it can't tell the two apart, so when the
  // bank depends on the sender, skip rather than guess.
  const senderRecovered = session.senderKnown || !!resolveSessionIdentity(ctx)?.senderId;
  const bankDependsOnSender =
    deriveBankId({ ...resolvedCtx, senderId: undefined }, pluginConfig) !== bankId;
  if (!senderRecovered && bankDependsOnSender) {
    return {
      skipReason:
        "the bank depends on the sender, which this session's history does not record (use --bank-strategy agent or fixed to import it)",
    };
  }
  return { bankId };
}

function deriveTargetBank(
  session: ParsedSessionFile,
  pluginConfig: PluginConfig,
  bankStrategy: BackfillCliOptions["bankStrategy"],
  fixedBank?: string
): TargetBank {
  if (bankStrategy === "agent") {
    return { bankId: session.agentId };
  }
  if (bankStrategy === "fixed") {
    if (!fixedBank) {
      throw new Error("fixed bank strategy requires --fixed-bank");
    }
    return { bankId: fixedBank };
  }
  return mirrorConfigBank(session, pluginConfig);
}

export function stableDocumentId(session: ParsedSessionFile, bankId: string): string {
  return `backfill::${bankId}::${session.agentId}::${session.sessionId}`;
}

/** Calls one OpenClaw Gateway method and returns its JSON result. */
export type GatewayCall = (method: string, params: Record<string, unknown>) => Promise<unknown>;

interface GatewaySessionRow {
  key?: string;
  agentId?: string;
  sessionId?: string;
  /** Epoch milliseconds. */
  startedAt?: number;
}

interface GatewayHistoryMessage {
  role?: string;
  provenance?: { kind?: string } | null;
  __openclaw?: { seq?: number; transport?: { clients?: Array<{ id?: string }> } };
}

interface GatewayHistoryPage {
  messages?: GatewayHistoryMessage[];
  hasMore?: boolean | null;
  nextOffset?: number | null;
}

// OpenClaw runs a `chat.send` turn on the "webchat" surface and hands the agent
// the connecting client's id as sender, except for its own operator UIs, which
// pass none (`resolveChatSendCallerContext`, OpenClaw 2026.11). Each user message
// keeps that client id, so history can name the bank the live hooks used.
const CHAT_SEND_PROVIDER = "webchat";
const OPERATOR_UI_CLIENTS = new Set([
  "openclaw-control-ui",
  "openclaw-browser-copilot",
  "openclaw-tui",
]);

/**
 * The provider and sender the live hooks saw, when every user turn of the
 * session came through `chat.send` from the same kind of client. Anything else
 * (CLI runs, channel messages, a mix) records nothing here.
 */
function chatSendIdentity(
  messages: GatewayHistoryMessage[]
): Pick<ParsedSessionFile, "messageProvider" | "senderId" | "senderKnown"> {
  const senders = new Set<string | undefined>();
  for (const message of messages) {
    // Turns OpenClaw injects itself (goal resumes, cron prompts) carry no client.
    const kind = message.provenance?.kind;
    if (message.role !== "user" || (kind && kind !== "external_user")) continue;
    const client = message.__openclaw?.transport?.clients?.[0]?.id;
    if (typeof client !== "string") return {};
    senders.add(OPERATOR_UI_CLIENTS.has(client) ? undefined : client);
  }
  if (senders.size !== 1) return {};
  return { messageProvider: CHAT_SEND_PROVIDER, senderId: [...senders][0], senderKnown: true };
}

// chat.history refuses a limit above 1000.
const HISTORY_PAGE = 1000;
const SESSIONS_PAGE = 200;

/**
 * Read every session through the Gateway (`sessions.list` + `chat.history`).
 *
 * OpenClaw 2026.10+ keeps transcripts in its own database (SQLite by default,
 * PostgreSQL when configured), so `sessions/*.jsonl` is empty there and the file
 * reader found nothing (#5569). These Gateway calls are OpenClaw's documented,
 * store-agnostic way to read them. History comes in the same message shape the
 * live `agent_end` hook gets, so it goes through the same transcript builder.
 */
export async function readGatewaySessions(
  call: GatewayCall,
  selectedAgents?: Set<string>
): Promise<ParsedSessionFile[]> {
  const rows: GatewaySessionRow[] = [];
  for (let offset = 0; ; ) {
    const page = (await call("sessions.list", { limit: SESSIONS_PAGE, offset })) as {
      sessions?: GatewaySessionRow[];
      hasMore?: boolean;
      nextOffset?: number | null;
    };
    rows.push(...(page.sessions ?? []));
    if (!page.hasMore || typeof page.nextOffset !== "number") break;
    offset = page.nextOffset;
  }

  const wanted = rows.filter(
    (row): row is GatewaySessionRow & { key: string; agentId: string } =>
      !!row.key && !!row.agentId && (!selectedAgents || selectedAgents.has(row.agentId))
  );
  const readOne = async (row: { key: string; agentId: string } & GatewaySessionRow) => {
    // Pages run newest first; seq puts the whole history back in order.
    const messages: GatewayHistoryMessage[] = [];
    for (let offset = 0; ; ) {
      const page = (await call("chat.history", {
        sessionKey: row.key,
        limit: HISTORY_PAGE,
        offset,
      })) as GatewayHistoryPage;
      messages.push(...(page.messages ?? []));
      if (!page.hasMore || typeof page.nextOffset !== "number") break;
      offset = page.nextOffset;
    }
    messages.sort((a, b) => (a.__openclaw?.seq ?? 0) - (b.__openclaw?.seq ?? 0));
    return {
      filePath: `gateway:${row.key}`,
      agentId: row.agentId,
      sessionId: row.sessionId || row.key,
      sessionKey: row.key,
      startedAt:
        typeof row.startedAt === "number" ? new Date(row.startedAt).toISOString() : undefined,
      messages: messages as unknown as SessionMessage[],
      ...chatSendIdentity(messages),
    };
  };
  // Each call spawns the openclaw CLI (seconds each), so read a few at once.
  // ponytail: fixed batches of 4; a worker pool only if big gateways need it.
  const sessions: ParsedSessionFile[] = [];
  for (let i = 0; i < wanted.length; i += 4) {
    sessions.push(...(await Promise.all(wanted.slice(i, i + 4).map(readOne))));
  }
  return sessions;
}

/**
 * Build the import plan. `sessions` are the ones read from the Gateway; without
 * them, the `*.jsonl` files under the OpenClaw root are read instead.
 */
export function buildBackfillPlan(
  pluginConfig: PluginConfig,
  opts: BackfillCliOptions,
  sessions?: ParsedSessionFile[]
): {
  entries: BackfillPlanEntry[];
  discoveredSessions: number;
  skippedEmpty: number;
  skippedFiltered: number;
  skippedNoBank: BackfillSkip[];
} {
  const entries: BackfillPlanEntry[] = [];
  const skippedNoBank: BackfillSkip[] = [];
  let discoveredSessions = 0;
  let skippedEmpty = 0;
  let skippedFiltered = 0;
  // The live hooks skip these sessions, so backfill does too: without this it
  // imported every cron, heartbeat and subagent run (#5569). Stateless sessions
  // recall but never retain, so they are left out too.
  const skipOperational = pluginConfig.skipOperationalSessions !== false;
  const ignorePatterns = compileSessionPatterns([
    ...(pluginConfig.ignoreSessionPatterns ?? []),
    ...(pluginConfig.statelessSessionPatterns ?? []),
  ]);
  const candidates =
    sessions ??
    discoverSessionFiles(opts.openclawRoot, opts.includeArchive)
      .filter((c) => !opts.selectedAgents || opts.selectedAgents.has(c.agentId))
      .map((c) => parseSessionFile(c.filePath, c.agentId));

  for (const parsed of candidates) {
    discoveredSessions += 1;
    const key = parsed.sessionKey;
    if (
      key &&
      ((skipOperational && isOperationalSessionKey(key)) ||
        matchesSessionPattern(key, ignorePatterns))
    ) {
      skippedFiltered += 1;
      continue;
    }
    const retention = prepareRetentionTranscript(
      withoutPluginSteering(parsed.messages),
      pluginConfig,
      true
    );
    if (!retention) {
      skippedEmpty += 1;
      continue;
    }
    const target = deriveTargetBank(parsed, pluginConfig, opts.bankStrategy, opts.fixedBank);
    if ("skipReason" in target) {
      skippedNoBank.push({
        agentId: parsed.agentId,
        sessionId: parsed.sessionId,
        reason: target.skipReason,
      });
      continue;
    }
    const { bankId } = target;
    entries.push({
      filePath: parsed.filePath,
      agentId: parsed.agentId,
      sessionId: parsed.sessionId,
      startedAt: parsed.startedAt,
      bankId,
      documentId: stableDocumentId(parsed, bankId),
      transcript: retention.transcript,
      messageCount: retention.messageCount,
    });
    if (opts.limit && entries.length >= opts.limit) {
      break;
    }
  }

  return { entries, discoveredSessions, skippedEmpty, skippedFiltered, skippedNoBank };
}

export function loadCheckpoint(checkpointPath: string): BackfillCheckpoint {
  if (!existsSync(checkpointPath)) {
    return { version: 1, entries: {} };
  }
  const raw = JSON.parse(readFileSync(checkpointPath, "utf8")) as RawBackfillCheckpoint;
  if (raw.version !== 1 || !raw.entries || typeof raw.entries !== "object") {
    return { version: 1, entries: {} };
  }
  return {
    version: 1,
    entries: Object.fromEntries(
      Object.entries(raw.entries).map(([key, entry]) => [
        key,
        {
          ...entry,
          status: entry.status === "queued" ? "enqueued" : entry.status,
        },
      ])
    ) as Record<string, BackfillCheckpointEntry>,
  };
}

export function saveCheckpoint(checkpointPath: string, checkpoint: BackfillCheckpoint): void {
  mkdirSync(dirname(checkpointPath), { recursive: true });
  writeFileSync(checkpointPath, JSON.stringify(checkpoint, null, 2) + "\n", "utf8");
}

export function checkpointKey(entry: Pick<BackfillPlanEntry, "bankId" | "documentId">): string {
  return `${entry.bankId}::${entry.documentId}`;
}
