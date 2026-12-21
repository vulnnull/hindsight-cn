/** Small rules shared by the Sessions list and a session's page (tests/lib/sessions.test.ts). */
import type {
  SessionMomentRecord,
  SessionDetail,
  SessionThoughtLog,
  SessionSummary,
  SessionTurn,
} from "@/lib/api";

/**
 * The bank's defaults for new sessions, edited in the bank config's Sessions section, each
 * with its message-key prefix (`${key}Label`, `${key}Description`). Tri-state like the
 * recall fields: null inherits the server default, true/false overrides it for this bank. A
 * session's own flags (set on its first append, or changed on its page) win over them.
 */
export const SESSION_CONFIG_FIELDS = [
  ["session_document", "sessionDocument"],
  ["session_thoughts", "sessionThoughts"],
  ["session_drop_saved_turns", "sessionDropSavedTurns"],
  ["session_index_tool_output", "sessionIndexToolOutput"],
] as const;

/**
 * How many days the bank's session turns, checks and thoughts are kept (0 = forever). Not a
 * session flag: it is the bank's own, read by the retention sweep.
 */
export const SESSION_RETENTION_FIELD = "session_retention_days";

export type SessionConfigEdits = Record<
  (typeof SESSION_CONFIG_FIELDS)[number][0],
  boolean | null
> & {
  session_retention_days: number | null;
};

/** The bank's own session overrides; a field it does not override is null (inherit). */
export function sessionConfigSlice(overrides: Record<string, unknown>): SessionConfigEdits {
  const edits = {} as SessionConfigEdits;
  for (const [field] of SESSION_CONFIG_FIELDS) {
    const value = overrides[field];
    edits[field] = typeof value === "boolean" ? value : null;
  }
  const days = overrides[SESSION_RETENTION_FIELD];
  edits.session_retention_days =
    typeof days === "number" && Number.isInteger(days) && days >= 0 ? days : null;
  return edits;
}

/** The retention input's text as the value to save: a whole number of days >= 0, else null. */
export function parseRetentionDays(text: string): number | null {
  if (!/^\d+$/.test(text.trim())) return null;
  return parseInt(text.trim(), 10);
}

/**
 * A session is "live" (green, pulsing) while its client wrote within this window, otherwise
 * idle. There is no "closed": a session that stopped is idle, and the server saves its
 * last turns once it has been idle a while (HINDSIGHT_API_SESSION_IDLE_MS).
 */
const ACTIVE_WINDOW_MS = 2 * 60 * 1000;

export function isActive(session: Pick<SessionSummary, "last_event_at">, now: number) {
  if (!session.last_event_at) return false;
  return now - Date.parse(session.last_event_at) < ACTIVE_WINDOW_MS;
}

/** "3 minutes ago" in the page's locale. */
export function relativeTime(dateStr: string, locale: string, now = Date.now()): string {
  const sec = Math.round((Date.parse(dateStr) - now) / 1000);
  const rtf = new Intl.RelativeTimeFormat(locale, { numeric: "auto" });
  const abs = Math.abs(sec);
  if (abs < 60) return rtf.format(sec, "second");
  if (abs < 3600) return rtf.format(Math.round(sec / 60), "minute");
  if (abs < 86_400) return rtf.format(Math.round(sec / 3600), "hour");
  return rtf.format(Math.round(sec / 86_400), "day");
}

/** Merge a page of turns into the loaded ones, newest first, one per `seq` (turns never change). */
export function mergeTurns(turns: SessionTurn[], page: SessionTurn[]): SessionTurn[] {
  const bySeq = new Map(turns.map((t) => [t.seq, t]));
  for (const t of page) bySeq.set(t.seq, t);
  return [...bySeq.values()].sort((a, b) => b.seq - a.seq);
}

/**
 * The first turns a session page reads: the newest page, or, when a search hit opened it, a
 * page with `focus` in the middle (so the turns before and after the hit both show).
 */
export function firstRange(turnCount: number, pageSize: number, focus: number | null) {
  if (focus === null || focus > turnCount) {
    return { from: Math.max(1, turnCount - pageSize + 1), to: turnCount };
  }
  const from = Math.max(1, focus - Math.floor(pageSize / 2));
  return { from, to: Math.min(turnCount, from + pageSize - 1) };
}

/**
 * Whether a page read from `from` reached the session's first kept turn. Saves with
 * `drop_saved_turns` delete the oldest turns (always a prefix), so a page that starts later
 * than asked, or comes back empty, means nothing older is left to read.
 */
export function reachedStart(from: number, page: SessionTurn[]): boolean {
  return from <= 1 || page.length === 0 || page[0].seq > from;
}

/** Which turns are loaded: `lo`..`hi` by seq, and whether nothing is older / newer. */
export interface LoadedRange {
  lo: number;
  hi: number;
  /** Nothing older than `lo` is left to read. */
  start: boolean;
  /** `hi` is the session's newest turn. */
  end: boolean;
}

/** The counts the "How Hindsight followed this session" chart shows, from the detail. */
export function pipelineCounts(session: SessionDetail) {
  const skipped: Array<{ reason: string; count: number }> = [];
  let notChecked = 0;
  for (const [outcome, count] of Object.entries(session.outcomes)) {
    if (outcome.startsWith("skipped")) {
      skipped.push({ reason: outcome.slice("skipped".length).replace(/^:\s*/, ""), count });
    } else if (outcome.startsWith("not checked")) {
      notChecked += count;
    }
  }
  return {
    messages: session.message_count,
    checked: session.checked_count,
    silent: session.outcomes.silent ?? 0,
    errors: session.outcomes.error ?? 0,
    skipped: skipped.sort((a, b) => b.count - a.count),
    skippedTotal: skipped.reduce((sum, s) => sum + s.count, 0),
    // Moments set aside before any check: not in checked_count, like the skipped ones.
    notChecked,
    repeat: session.outcomes.repeat ?? 0,
    sent: session.outcomes.thought ?? 0,
    // Counted by the server, once per thought: the thoughts list loses old ones to retention.
    used: session.verdicts.used ?? 0,
    known: session.verdicts.known ?? 0,
    allClear: session.verdicts.all_clear ?? 0,
    outdated: session.verdicts.outdated ?? 0,
  };
}

export type PipelineCounts = ReturnType<typeof pipelineCounts>;

export type FlowKey =
  | "messages"
  | "notMoment"
  | "checked"
  | "looked"
  | "wrote"
  | "skipped"
  | "notChecked"
  | "silent"
  | "failed"
  | "repeat"
  | "sent"
  | "used"
  | "known"
  | "allClear"
  | "outdated"
  | "noAnswer";

/** What a stage means, for its color: the main flow, a good end, a held one, a bad one, nothing. */
export type FlowTone = "flow" | "good" | "warn" | "bad" | "quiet";

const TONE: Record<FlowKey, FlowTone> = {
  messages: "flow",
  notMoment: "quiet",
  checked: "flow",
  looked: "flow",
  wrote: "flow",
  skipped: "quiet",
  notChecked: "quiet",
  silent: "quiet",
  failed: "bad",
  repeat: "quiet",
  sent: "flow",
  used: "good",
  known: "flow",
  // "All clear" is memory confirming the work, and an outdated thought is set aside: neither is a
  // failure the chart should paint amber or red (2026-12-14).
  allClear: "quiet",
  outdated: "warn",
  noAnswer: "quiet",
};

/**
 * The session as a flow, for a Sankey chart: each link's width is a count. A live session's
 * counters can disagree (they mix in history from before some were kept, e.g. fewer notes
 * than checks that ended "thought"), so every value is clamped at 0, the remainders ("not a
 * moment", "no answer yet") never go negative, and links and nodes with nothing are left out
 * (the chart cannot draw a zero-width band). The chart sizes a node by the larger of what
 * flows in and out, so a mismatch makes a node taller, never breaks it.
 */
export function sessionFlow(c: PipelineCounts) {
  const pos = (n: number) => Math.max(0, Number.isFinite(n) ? n : 0);
  const moments = c.checked + c.skippedTotal + c.notChecked;
  // The order is the drawing order (the chart keeps it): within each column the node that
  // carries the flow onward comes first, so no band crosses another.
  // One column per decision: before the check (checked, not checked, skipped), the check (wrote a
  // thought, nothing to add, failed), after it (sent, or the same words already sent), and the
  // agent's answer.
  const edges: Array<[FlowKey, FlowKey, number]> = [
    ["messages", "checked", moments],
    ["messages", "notMoment", c.messages - moments],
    ["checked", "looked", c.checked],
    ["checked", "notChecked", c.notChecked],
    ["checked", "skipped", c.skippedTotal],
    ["looked", "wrote", c.sent + c.repeat],
    ["looked", "silent", c.silent],
    ["looked", "failed", c.errors],
    ["wrote", "sent", c.sent],
    ["wrote", "repeat", c.repeat],
    ["sent", "used", c.used],
    ["sent", "known", c.known],
    ["sent", "allClear", c.allClear],
    ["sent", "outdated", c.outdated],
    ["sent", "noAnswer", c.sent - c.used - c.known - c.allClear - c.outdated],
  ];
  const kept = edges.map(([a, b, v]) => [a, b, pos(v)] as const).filter(([, , v]) => v > 0);
  const keys: FlowKey[] = [];
  const at = (k: FlowKey) => (keys.includes(k) ? keys.indexOf(k) : keys.push(k) - 1);
  const links = kept.map(([a, b, value]) => ({ source: at(a), target: at(b), value }));
  return { nodes: keys.map((key) => ({ key, tone: TONE[key] })), links };
}

/** The column each stage sits in, left to right. */
const FLOW_COLUMN: Record<FlowKey, number> = {
  messages: 0,
  checked: 1,
  notMoment: 1,
  looked: 2,
  notChecked: 2,
  skipped: 2,
  wrote: 3,
  silent: 3,
  failed: 3,
  sent: 4,
  repeat: 4,
  used: 5,
  known: 5,
  allClear: 5,
  outdated: 5,
  noAnswer: 5,
};

/** How many stages the fullest column holds: the chart's height grows with it. */
export function busiestColumn(nodes: Array<{ key: FlowKey }>): number {
  const counts = new Map<number, number>();
  for (const n of nodes) counts.set(FLOW_COLUMN[n.key], (counts.get(FLOW_COLUMN[n.key]) ?? 0) + 1);
  return Math.max(0, ...counts.values());
}

/** How many turns a thought or check dialog reads before and after its moment. */
export const MOMENT_BEFORE = 8;
export const MOMENT_AFTER = 6;

/**
 * A thought's or check's moment among the turns read around it (oldest first): the turn that
 * made it (`turn_seq`), where the thought reached the agent (the first turn after it was
 * handed over), and what the agent said next. No moment for records from before `turn_seq`
 * was kept: the dialog then shows the moment's text alone.
 */
export function momentContext(
  turns: SessionTurn[],
  turnSeq: number | null | undefined,
  deliveredAt?: string | null
) {
  const moment = turnSeq == null ? null : (turns.find((t) => t.seq === turnSeq) ?? null);
  const delivered = deliveredAt ? Date.parse(deliveredAt) : null;
  const arrives =
    delivered === null
      ? null
      : (turns.find((t) => Date.parse(t.at) > delivered && (!moment || t.seq > moment.seq))?.seq ??
        null);
  const agentAfter =
    delivered === null
      ? []
      : turns
          .filter(
            (t) =>
              t.role === "assistant" &&
              t.content.trim() !== "" &&
              Date.parse(t.at) > delivered &&
              (!moment || t.seq > moment.seq)
          )
          .slice(0, 2);
  return { moment, arrives, agentAfter };
}

// The argument that says what a tool call acts on, most telling first.
const TARGET_KEYS = ["file_path", "path", "command", "pattern", "url", "query", "description"];

/** One tool call as a chip: the tool, and what it acts on (a file, a command, a query). */
export function toolChip(call: { function: { name: string; arguments: string | object } }) {
  let args: unknown = call.function.arguments;
  if (typeof args === "string") {
    try {
      args = JSON.parse(args);
    } catch {
      // Not JSON (some clients send plain text): the text itself is the target.
    }
  }
  let target: string | null = null;
  if (typeof args === "string") target = args;
  else if (args && typeof args === "object") {
    const rec = args as Record<string, unknown>;
    const key =
      TARGET_KEYS.find((k) => typeof rec[k] === "string" && rec[k]) ??
      Object.keys(rec).find((k) => typeof rec[k] === "string" && rec[k]);
    if (key) target = rec[key] as string;
  }
  return { tool: call.function.name, target: target ? clip(target, 60) : null };
}

/**
 * A search snippet split into plain and matched parts, so the matched words can be marked.
 * The server's text search stems words ("runs" finds "running"), so a word that starts with
 * a query word counts as matched. Words shorter than 2 letters are not marked.
 */
export function highlightParts(snippet: string, query: string) {
  const words = query
    .toLowerCase()
    .split(/[^\p{L}\p{N}_]+/u)
    .filter((w) => w.length >= 2)
    .map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  if (!words.length) return [{ text: snippet, hit: false }];
  // One capturing group: split() puts each match at an odd index.
  const re = new RegExp(`(?<![\\p{L}\\p{N}_])((?:${words.join("|")})[\\p{L}\\p{N}_]*)`, "iu");
  return snippet
    .split(re)
    .map((text, i) => ({ text, hit: i % 2 === 1 }))
    .filter((p) => p.text !== "");
}

/**
 * A moment's line as people read it. The server keeps a batch of work as the watcher's own lines
 * ("agent called Read: {\"file_path\": …}", "agent said: …", "Bash failed: …"), which read as raw
 * JSON in a list: a call becomes its tool and what it acts on, the rest loses its prefix.
 */
export function readableMoment(line: string): { tool: string | null; text: string } {
  const call = /^agent called ([^:]+): ([\s\S]*)$/.exec(line);
  if (call) {
    const chip = toolChip({ function: { name: call[1], arguments: call[2] } });
    // The stored line is cut at 200 characters, so its JSON often does not parse: then the first
    // target-like field is read straight from the text.
    const cut = chip.target?.startsWith("{")
      ? new RegExp(`"(?:${TARGET_KEYS.join("|")})":\\s*"((?:[^"\\\\]|\\\\.)*)`).exec(call[2])
      : null;
    return {
      tool: chip.tool,
      text: cut ? (clip(cut[1].replace(/\\n/g, " "), 60) ?? "") : (chip.target ?? ""),
    };
  }
  const said = /^agent said: ([\s\S]*)$/.exec(line);
  if (said) return { tool: null, text: said[1] };
  const failed = /^(.+?) failed: ([\s\S]*)$/.exec(line);
  if (failed) return { tool: failed[1], text: failed[2] };
  return { tool: null, text: line };
}

type MomentKind = "request" | "work" | "other";
const MOMENT_KINDS = new Set(["request", "work"]);

function clip(text: string, max: number): string | null {
  const one = text.replace(/\s+/g, " ").trim();
  if (!one) return null;
  return one.length > max ? `${one.slice(0, max - 1).trimEnd()}…` : one;
}

// The sentence around a reason ends it, so the reason's own full stop would double it.
const stripEnd = (text: string) => text.trim().replace(/[.。!！]+$/, "");

/**
 * The pieces of a thought's one-sentence summary: what the moment was ("You asked: …"), and
 * what the agent made of the thought. The dialog turns them into words in the page's language.
 */
export function thoughtSummary(
  note: Pick<SessionThoughtLog, "trigger" | "moment" | "feedback">,
  momentLine: string | null
) {
  return {
    kind: (MOMENT_KINDS.has(note.trigger) ? note.trigger : "other") as MomentKind,
    text: clip(readableMoment(note.moment || momentLine || "").text, 90),
    verdict: note.feedback?.verdict ?? ("none" as const),
    reason: clip(stripEnd(note.feedback?.reason ?? ""), 140),
  };
}

type CheckResult = "thought" | "silent" | "repeat" | "error" | "skipped" | "notChecked";

/** The pieces of a check's one-sentence summary: the moment, and how the check ended (and why). */
export function checkSummary(check: Pick<SessionMomentRecord, "trigger" | "moment" | "outcome">) {
  const colon = check.outcome.indexOf(":");
  const head = (colon === -1 ? check.outcome : check.outcome.slice(0, colon)).trim();
  const result: CheckResult =
    head === "not checked"
      ? "notChecked"
      : ((["thought", "silent", "repeat", "error", "skipped"] as const).find((r) => r === head) ??
        "silent");
  return {
    kind: (MOMENT_KINDS.has(check.trigger) ? check.trigger : "other") as MomentKind,
    text: clip(readableMoment(check.moment).text, 90),
    result,
    reason: colon === -1 ? null : clip(stripEnd(check.outcome.slice(colon + 1)), 140),
  };
}

// The stages one check goes through, one per decision, with the main path's name for each: a
// check either takes the main path through a stage or leaves the workflow there by one of its
// other outcomes. The agent's answer has no main path: it is one of four.
export const CYCLE_STAGES = ["seen", "checked", "wrote", "sent", "verdict"] as const;
export type CycleStage = (typeof CYCLE_STAGES)[number];
export const STAGE_EXITS: Record<CycleStage, FlowKey[]> = {
  seen: [],
  checked: ["notChecked", "skipped"],
  wrote: ["silent", "failed"],
  sent: ["repeat"],
  verdict: ["used", "known", "allClear", "outdated"],
};
export type StopTone = "done" | "muted" | "warn" | "bad" | "good";

/** How far one check went: the stage it stopped at, how it left there (null: it is past the stage
 *  and waits on the next, the agent's answer), and how that reads. */
export function cycleOf(
  check: Pick<SessionMomentRecord, "trigger" | "moment" | "outcome">,
  note: Pick<SessionThoughtLog, "feedback"> | undefined
) {
  const head = checkSummary(check).result;
  const stop = (stage: CycleStage, exit: FlowKey | null, tone: StopTone) => ({ stage, exit, tone });
  if (head === "notChecked") return stop("checked", "notChecked", "muted");
  if (head === "skipped") return stop("checked", "skipped", "muted");
  if (head === "error") return stop("wrote", "failed", "bad");
  if (head === "silent") return stop("wrote", "silent", "muted");
  if (head === "repeat") return stop("sent", head, "warn");
  const verdict = note?.feedback?.verdict;
  if (verdict === "used") return stop("verdict", "used", "good");
  if (verdict === "outdated") return stop("verdict", "outdated", "bad");
  if (verdict === "known") return stop("verdict", "known", "done");
  if (verdict === "all_clear") return stop("verdict", "allClear", "muted");
  return stop("sent", null, "done");
}

/** The whole session on the same workflow one check goes through: how many moments got through
 *  each stage, and how many left it by each of its other outcomes. */
export function workflowTotals(c: PipelineCounts): Array<{
  stage: CycleStage;
  count: number;
  exits: Array<{ key: FlowKey; count: number }>;
}> {
  const pos = (n: number) => Math.max(0, Number.isFinite(n) ? n : 0);
  const exit = (key: FlowKey, count: number) => ({ key, count: pos(count) });
  return [
    { stage: "seen", count: pos(c.checked + c.skippedTotal + c.notChecked), exits: [] },
    {
      stage: "checked",
      count: pos(c.checked),
      exits: [exit("notChecked", c.notChecked), exit("skipped", c.skippedTotal)],
    },
    {
      stage: "wrote",
      count: pos(c.sent + c.repeat),
      exits: [exit("silent", c.silent), exit("failed", c.errors)],
    },
    {
      stage: "sent",
      count: pos(c.sent),
      exits: [exit("repeat", c.repeat)],
    },
    {
      stage: "verdict",
      count: pos(c.used + c.known + c.allClear + c.outdated),
      exits: [
        exit("used", c.used),
        exit("known", c.known),
        exit("allClear", c.allClear),
        exit("outdated", c.outdated),
        exit("noAnswer", c.sent - c.used - c.known - c.allClear - c.outdated),
      ],
    },
  ];
}

/** A tool call's arguments as an object when they are JSON, else the text as sent. */
function toolArgs(raw: string | object): Record<string, unknown> | string {
  if (typeof raw !== "string") return raw as Record<string, unknown>;
  try {
    const parsed: unknown = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? (parsed as Record<string, unknown>) : raw;
  } catch {
    return raw;
  }
}

/** Tokens of one model call, or of a turn's calls added up. */
export interface TraceTokens {
  input: number;
  output: number;
  cacheRead: number;
  cacheWrite: number;
}

/** All the prompt tokens a call read (fresh, from the cache, written to it) plus what it wrote. */
export function tokenTotal(t: TraceTokens) {
  return t.input + t.output + t.cacheRead + t.cacheWrite;
}

/** One step of a conversational turn in the trace: what the user said, one model call (its text
 *  and the tools it called come after it), or one tool call with its result. */
export interface TraceStep {
  key: string;
  kind: "user" | "assistant" | "tool";
  /** The turn the step was said or called in (a model call: its first turn). */
  seq: number;
  /** The turn that carries the tool's output, when it came. */
  outputSeq?: number;
  /** A model call: from the step before it (when the model started) to its last turn. A tool call:
   *  from the call to its output. What the user said: when it was said. */
  start: number;
  end: number;
  text: string;
  tool?: string;
  args?: Record<string, unknown> | string;
  output?: string;
  error?: boolean;
  /** A model call that said: the model, and its tokens. */
  model?: string;
  callId?: string;
  tokens?: TraceTokens;
}

/** A conversational turn: from one thing the user said to the next, with every step in between. */
export interface TraceGroup {
  key: string;
  prompt: TraceStep | null;
  steps: TraceStep[];
  start: number;
  end: number;
  /** Its model calls' tokens added up; null when no call said. */
  tokens: TraceTokens | null;
}

/**
 * The trace: the loaded turns as conversational turns (a user message and what followed it), oldest
 * first. An agent turn is a model call; the turns one call wrote (its text, then each tool call,
 * sharing the call's id) are one step, so its tokens count once. A model call takes the time from
 * the step before it to its last turn; a tool call, from the call to its output (matched by call
 * id). A user turn with no words is left out, as on the timeline; an output whose call is not
 * loaded is a step of its own.
 */
export function buildTrace(turns: SessionTurn[]): TraceGroup[] {
  const byCall = new Map<string, Extract<SessionTurn, { role: "tool" }>>();
  for (const turn of turns)
    if (turn.role === "tool" && turn.tool_call_id) byCall.set(turn.tool_call_id, turn);
  const used = new Set<number>();
  const groups: TraceGroup[] = [];
  let current: TraceGroup | null = null;
  let call: TraceStep | null = null;
  const open = (at: number, seq: number, prompt: TraceStep | null): TraceGroup => {
    const g: TraceGroup = { key: `g${seq}`, prompt, steps: [], start: at, end: at, tokens: null };
    groups.push(g);
    return g;
  };
  const add = (step: TraceStep) => {
    current ??= open(step.start, step.seq, null);
    current.steps.push(step);
    current.end = Math.max(current.end, step.end);
  };
  const lastEnd = (at: number) => {
    const g = current;
    if (!g) return at;
    const prev = g.steps.at(-1) ?? g.prompt;
    return Math.min(prev ? prev.end : g.start, at);
  };
  for (const turn of [...turns].sort((a, b) => a.seq - b.seq)) {
    const at = Date.parse(turn.at);
    if (turn.role === "user") {
      if (!turn.content.trim()) continue;
      const prompt: TraceStep = {
        key: `u${turn.seq}`,
        kind: "user",
        seq: turn.seq,
        start: at,
        end: at,
        text: turn.content,
      };
      current = open(at, turn.seq, prompt);
      call = null;
    } else if (turn.role === "assistant") {
      const mc = turn.model_call ?? null;
      if (call && mc?.id && call.callId === mc.id) {
        // The same model call, written over more turns: one step, ending at its last turn.
        call.end = Math.max(call.end, at);
        if (turn.content.trim())
          call.text = call.text ? `${call.text}\n\n${turn.content}` : turn.content;
        if (current) current.end = Math.max(current.end, at);
      } else {
        const tokens = mc
          ? {
              input: mc.input_tokens,
              output: mc.output_tokens,
              cacheRead: mc.cache_read_tokens,
              cacheWrite: mc.cache_write_tokens,
            }
          : undefined;
        call = {
          key: `a${turn.seq}`,
          kind: "assistant",
          seq: turn.seq,
          start: lastEnd(at),
          end: at,
          text: turn.content,
          model: mc?.model ?? undefined,
          callId: mc?.id ?? undefined,
          tokens,
        };
        add(call);
        if (tokens && current) {
          const sum: TraceTokens = current.tokens ?? {
            input: 0,
            output: 0,
            cacheRead: 0,
            cacheWrite: 0,
          };
          current.tokens = {
            input: sum.input + tokens.input,
            output: sum.output + tokens.output,
            cacheRead: sum.cacheRead + tokens.cacheRead,
            cacheWrite: sum.cacheWrite + tokens.cacheWrite,
          };
        }
      }
      for (const tc of turn.tool_calls ?? []) {
        const out = byCall.get(tc.id);
        if (out) used.add(out.seq);
        add({
          key: `c${turn.seq}:${tc.id}`,
          kind: "tool",
          seq: turn.seq,
          outputSeq: out?.seq,
          start: at,
          end: out ? Math.max(at, Date.parse(out.at)) : at,
          text: toolChip(tc).target ?? "",
          tool: tc.function.name,
          args: toolArgs(tc.function.arguments),
          output: out?.content,
          error: out?.is_error,
        });
      }
    } else if (!used.has(turn.seq)) {
      add({
        key: `t${turn.seq}`,
        kind: "tool",
        seq: turn.seq,
        outputSeq: turn.seq,
        start: at,
        end: at,
        text: "",
        output: turn.content,
        error: turn.is_error,
      });
    }
  }
  return groups;
}
