"use client";

import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  AlertTriangle,
  ArrowDownUp,
  ChevronRight,
  Coins,
  MessagesSquare,
  MessageSquareText,
  User,
  Wrench,
} from "lucide-react";
import type { SessionTurn } from "@/lib/api";
import {
  buildTrace,
  tokenTotal,
  type TraceGroup,
  type TraceStep,
  type TraceTokens,
} from "@/lib/sessions";
import { JsonViewer } from "@/components/ui/json-viewer";
import { Spinner } from "@/components/ui/spinner";
import { cn } from "@/lib/utils";

type Translate = (key: string, values?: Record<string, string | number>) => string;

/** Output past this is shown on request: a long one would make the detail pane scroll forever. */
const OUTPUT_CAP = 4000;
/** How close to an edge (px) counts as being at it. */
const EDGE_PX = 80;

// One colour per kind of step, as a small icon tile the way trace viewers mark span types.
const KIND_TILE: Record<TraceStep["kind"] | "error", string> = {
  user: "bg-amber-500/15 text-amber-600 dark:text-amber-400",
  assistant: "bg-sky-500/15 text-sky-600 dark:text-sky-400",
  tool: "bg-violet-500/15 text-violet-600 dark:text-violet-400",
  error: "bg-red-500/15 text-red-600 dark:text-red-400",
};

function duration(ms: number) {
  // No time at all is a step stamped on arrival with the one before it (turns sent before clients
  // sent the time they were said), not one that took no time.
  if (ms <= 0) return "—";
  if (ms < 1000) return `${ms}ms`;
  const s = ms / 1000;
  if (s < 60) return `${s.toFixed(2)}s`;
  const m = Math.floor(s / 60);
  return `${m}m ${Math.round(s % 60)}s`;
}

/** Tokens as the model-call trace writes them: 1.2k, 3.4M. */
function tokens(n: number) {
  if (n < 1000) return String(n);
  if (n < 1_000_000) return `${(n / 1000).toFixed(n < 10_000 ? 1 : 0)}k`;
  return `${(n / 1_000_000).toFixed(1)}M`;
}

function timeOf(ms: number, locale: string) {
  return new Date(ms).toLocaleTimeString(locale, {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

/** The turn a search hit points at, and its step unless the hit is the user's own message. */
function stepAt(groups: TraceGroup[], seq: number | null): Pick | null {
  if (seq === null) return null;
  for (const g of groups) {
    if (g.prompt?.seq === seq) return { group: g.key, step: null };
    const step = g.steps.find((s) => s.seq === seq || s.outputSeq === seq);
    if (step) return { group: g.key, step: step.key };
  }
  return null;
}

/** What is shown on the right: a whole turn (step null) or one of its steps. */
type Pick = { group: string; step: string | null };

function stepName(step: TraceStep, t: Translate) {
  if (step.kind === "user") return t("roleUser");
  if (step.kind === "assistant") return t("traceModelCall");
  return step.tool ?? t("traceToolLabel");
}

function KindIcon({
  kind,
  error,
  size = "sm",
}: {
  kind: TraceStep["kind"] | "turn";
  error?: boolean;
  size?: "sm" | "lg";
}) {
  const Icon = error
    ? AlertTriangle
    : kind === "turn"
      ? MessagesSquare
      : kind === "user"
        ? User
        : kind === "assistant"
          ? MessageSquareText
          : Wrench;
  const tone = error ? "error" : kind === "turn" ? "user" : kind;
  return (
    <span
      className={cn(
        "inline-flex shrink-0 items-center justify-center rounded-md",
        size === "lg" ? "h-7 w-7" : "h-4 w-4 rounded",
        KIND_TILE[tone]
      )}
    >
      <Icon className={size === "lg" ? "h-4 w-4" : "h-2.5 w-2.5"} aria-hidden />
    </span>
  );
}

/** A quiet live marker: a pulsing dot and the word, in place of a loud chip. */
function RunningPill({ t }: { t: Translate }) {
  return (
    <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-emerald-500/10 px-1.5 py-px text-[10px] font-medium text-emerald-600 dark:text-emerald-400">
      <span className="relative flex h-1.5 w-1.5">
        <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-emerald-500 opacity-60" />
        <span className="relative inline-flex h-1.5 w-1.5 rounded-full bg-emerald-500" />
      </span>
      {t("traceRunning")}
    </span>
  );
}

/** A step's marks as one quiet pill: the first one's dot and label, and how many more. */
function Marks({ marks }: { marks: TraceMark[] }) {
  if (marks.length === 0) return null;
  return (
    <span className="ml-auto inline-flex shrink-0 items-center gap-1 rounded-full bg-muted px-1.5 py-px text-[10px] text-foreground">
      <span className={cn("h-1.5 w-1.5 rounded-full", marks[0].dot)} />
      {marks[0].label}
      {marks.length > 1 && <span className="text-muted-foreground">+{marks.length - 1}</span>}
    </span>
  );
}

/** Duration and tokens, in the small mono line under a name. */
function Metrics({
  ms,
  value,
  extra,
}: {
  ms: number;
  value: TraceTokens | null;
  extra?: string[];
}) {
  return (
    <span className="flex min-w-0 flex-wrap gap-x-2 font-mono text-[10px] leading-4 text-muted-foreground">
      {extra?.map((x) => (
        <span key={x}>{x}</span>
      ))}
      <span>{duration(ms)}</span>
      {value && (
        <span className="inline-flex items-center gap-0.5">
          <Coins className="h-2.5 w-2.5" aria-hidden />
          {tokens(tokenTotal(value))}
        </span>
      )}
    </span>
  );
}

/**
 * The session's trace, in the style of the model-call trace: on the left each conversational turn
 * (what the user asked; its time, tools and tokens) and, opened, its steps: each model call and
 * each tool call, with a summary, its duration (and a call's tokens) and a bar for where it falls
 * in its turn; on the right the picked step in full.
 *
 * Turns are newest first by default, with a button to read them oldest first; the steps inside a
 * turn always read in the order they happened (newest-first steps read backwards). Turns are
 * closed but the newest and the picked one, so the list reads turn by turn, and an open turn's
 * header stays on top while its steps scroll under it. More turns load when either end scrolls
 * into view. The newest turn, while the agent is still in it, is marked running.
 */
/** A step the page wants pointed out (on Thoughts: a moment Hindsight checked), by turn seq. */
export type TraceMark = { key: string; dot: string; label: string };

export function SessionTrace({
  turns,
  focusSeq,
  marks,
  marksOnly = false,
  detail,
  canLoadOlder,
  canLoadNewer,
  loading,
  onLoad,
  request,
  running,
  t,
  locale,
}: {
  turns: SessionTurn[];
  focusSeq: number | null;
  /** Marked turns stand out and the rest fade; with marksOnly, the rest are left out. */
  marks?: Map<number, TraceMark[]>;
  marksOnly?: boolean;
  /** What the right side shows for the pick, in place of the step's own details. */
  detail?: (pick: { group: TraceGroup; step: TraceStep | null }) => ReactNode;
  canLoadOlder: boolean;
  canLoadNewer: boolean;
  loading: "older" | "newer" | null;
  onLoad: (dir: "older" | "newer") => void;
  /** The user's latest request as the watcher read it: the newest turn's title when its own
   *  message is older than what is loaded. */
  request: string;
  running: boolean;
  t: Translate;
  locale: string;
}) {
  const [newestFirst, setNewestFirst] = useState(true);
  const chronological = useMemo(() => buildTrace(turns), [turns]);
  const groups = useMemo(
    () => (newestFirst ? [...chronological].reverse() : chronological),
    [chronological, newestFirst]
  );
  const newestKey = chronological.at(-1)?.key ?? null;
  const [picked, setPicked] = useState<Pick | null>(null);
  const [raw, setRaw] = useState(false);
  const [allRaw, setAllRaw] = useState(false);
  const marksOf = (...seqs: (number | undefined)[]) =>
    [...new Set(seqs)].flatMap((q) => (q === undefined ? [] : (marks?.get(q) ?? [])));
  // Turns the reader opened or closed, against the default (open: the newest and the picked one).
  const [flipped, setFlipped] = useState<Set<string>>(new Set());
  const listRef = useRef<HTMLDivElement>(null);
  const nearRef = useRef<HTMLDivElement>(null);
  const farRef = useRef<HTMLDivElement>(null);

  // A search hit picks its turn or step (and opens its turn).
  useEffect(() => {
    const hit = stepAt(chronological, focusSeq);
    if (hit) setPicked(hit);
    // Only when the hit changes or its turns arrive, not on every poll.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focusSeq, chronological.length]);
  // Nothing picked shows the newest turn, so the right side is never empty.
  const currentGroup =
    chronological.find((g) => g.key === picked?.group) ?? chronological.at(-1) ?? null;
  const currentStep =
    (picked?.step && currentGroup?.steps.find((s) => s.key === picked.step)) || null;
  const isOpen = (key: string) =>
    (key === newestKey || key === currentGroup?.key) !== flipped.has(key);
  const toggle = (key: string) =>
    setFlipped((f) => {
      const next = new Set(f);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });

  // Keep the reader's place when turns arrive above what is on screen (newer ones, newest first;
  // older ones, oldest first): the list grows upwards by their height, so it is scrolled down by
  // as much. At the top edge it stays there, so newest first keeps showing the newest. Oldest
  // first opens at the bottom, where the newest is.
  const shape = useRef({ height: 0, top: 0, lo: null as number | null, hi: null as number | null });
  useLayoutEffect(() => {
    const el = listRef.current;
    if (!el) return;
    const was = shape.current;
    const seqs = turns.map((x) => x.seq);
    const lo = seqs.length ? Math.min(...seqs) : null;
    const hi = seqs.length ? Math.max(...seqs) : null;
    if (was.lo === null) {
      if (!newestFirst && focusSeq === null) el.scrollTop = el.scrollHeight;
    } else {
      const above = newestFirst
        ? hi !== null && was.hi !== null && hi > was.hi
        : lo !== null && lo < was.lo;
      if (above && was.top > EDGE_PX) el.scrollTop = was.top + (el.scrollHeight - was.height);
    }
    shape.current = { height: el.scrollHeight, top: el.scrollTop, lo, hi };
  }, [turns, focusSeq, newestFirst]);
  const flip = () => {
    setNewestFirst((v) => !v);
    shape.current.lo = null; // a flipped list starts over at its newest end
  };

  // More turns load when either end of the list scrolls into view: no buttons.
  const loadRef = useRef(onLoad);
  loadRef.current = onLoad;
  useEffect(() => {
    const root = listRef.current;
    if (!root || typeof IntersectionObserver === "undefined") return;
    const watch = (el: HTMLElement | null, dir: "older" | "newer", on: boolean) => {
      if (!el || !on) return null;
      const o = new IntersectionObserver(
        (entries) => entries.some((e) => e.isIntersecting) && loadRef.current(dir),
        { root, rootMargin: "200px 0px" }
      );
      o.observe(el);
      return o;
    };
    const top = newestFirst ? "newer" : "older";
    const bottom = newestFirst ? "older" : "newer";
    const can = { older: canLoadOlder, newer: canLoadNewer };
    const observers = [
      watch(nearRef.current, top, can[top] && !loading),
      watch(farRef.current, bottom, can[bottom] && !loading),
    ];
    return () => observers.forEach((o) => o?.disconnect());
  }, [canLoadOlder, canLoadNewer, loading, newestFirst]);

  const edge = (dir: "older" | "newer") =>
    loading === dir ? (
      <Spinner size="sm" />
    ) : // The session's real start, not the oldest end of a window (a dialog reads a few turns).
    dir === "older" && !canLoadOlder && turns.some((x) => x.seq === 1) ? (
      t("traceStart")
    ) : null;

  const rawToggle = (on: boolean, set: (v: boolean) => void, className?: string) => (
    <div className={cn("inline-flex rounded-md bg-muted/60 p-0.5 text-[11px]", className)}>
      {([false, true] as const).map((v) => (
        <button
          key={String(v)}
          type="button"
          onClick={() => set(v)}
          className={cn(
            "rounded px-2 py-0.5",
            on === v
              ? "bg-background font-medium text-foreground shadow-sm"
              : "text-muted-foreground"
          )}
        >
          {v ? t("traceRaw") : t("traceFormatted")}
        </button>
      ))}
    </div>
  );

  // The whole loaded session as the server stores it, turn by turn, in the list's order.
  if (allRaw) {
    return (
      <div className="min-w-0 rounded-xl border border-border/60 bg-card">
        <div className="flex items-center justify-between gap-2 border-b border-border/60 px-3 py-2 text-xs text-muted-foreground">
          <span>{t("traceRawCount", { count: turns.length })}</span>
          {rawToggle(true, setAllRaw)}
        </div>
        <JsonViewer
          value={[...turns].sort((a, b) => (newestFirst ? b.seq - a.seq : a.seq - b.seq))}
          className="max-h-[75vh] overflow-y-auto rounded-none bg-transparent"
        />
      </div>
    );
  }

  return (
    <div className="grid min-w-0 gap-4 md:grid-cols-[minmax(260px,4fr)_7fr]">
      <div className="flex min-w-0 flex-col overflow-hidden rounded-xl border border-border/60 bg-card">
        <div className="flex items-center justify-between gap-2 border-b border-border/60 px-3 py-2 text-xs text-muted-foreground">
          <span className="min-w-0 flex-1 truncate">
            {t("traceTurns", { count: chronological.length })}
          </span>
          {rawToggle(false, setAllRaw)}
          <button
            type="button"
            onClick={flip}
            className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 hover:bg-muted hover:text-foreground"
          >
            <ArrowDownUp className="h-3 w-3" aria-hidden />
            {newestFirst ? t("traceNewestFirst") : t("traceOldestFirst")}
          </button>
        </div>
        <div
          ref={listRef}
          onScroll={() => listRef.current && (shape.current.top = listRef.current.scrollTop)}
          className="max-h-[75vh] min-w-0 overflow-y-auto px-1.5 pb-2"
        >
          <div
            ref={nearRef}
            className="flex min-h-5 items-center justify-center text-xs text-muted-foreground"
          >
            {edge(newestFirst ? "newer" : "older")}
          </div>
          {groups.length === 0 ? (
            <p className="px-2 py-6 text-center text-xs text-muted-foreground">
              {t("timelineEmpty")}
            </p>
          ) : (
            <ol className="space-y-px">
              {groups
                .filter(
                  (g) =>
                    !marksOnly ||
                    marksOf(g.prompt?.seq).length > 0 ||
                    g.steps.some((x) => marksOf(x.seq, x.outputSeq).length > 0)
                )
                .map((g) => (
                  <GroupRows
                    key={g.key}
                    group={g}
                    marksOf={marks ? marksOf : null}
                    marksOnly={marksOnly}
                    title={g.prompt?.text ?? (g.key === newestKey && request ? request : null)}
                    running={running && g.key === newestKey}
                    open={isOpen(g.key)}
                    onToggle={() => toggle(g.key)}
                    picked={currentGroup?.key === g.key ? (currentStep?.key ?? "turn") : null}
                    onPick={(step) => setPicked({ group: g.key, step })}
                    t={t}
                    locale={locale}
                  />
                ))}
            </ol>
          )}
          <div
            ref={farRef}
            className="flex min-h-5 items-center justify-center text-xs text-muted-foreground"
          >
            {edge(newestFirst ? "older" : "newer")}
          </div>
        </div>
      </div>

      <div className="min-w-0 self-start rounded-xl border border-border/60 bg-card p-4 md:sticky md:top-4 md:max-h-[calc(75vh+2.5rem)] md:overflow-y-auto">
        {rawToggle(raw, setRaw, "float-right ml-2")}
        {raw && currentGroup ? (
          <JsonViewer
            value={rawTurns(turns, currentGroup, currentStep)}
            className="clear-both bg-muted/60 max-h-[70vh] overflow-y-auto"
          />
        ) : detail && currentGroup ? (
          detail({ group: currentGroup, step: currentStep })
        ) : currentStep ? (
          <StepDetail key={currentStep.key} step={currentStep} t={t} locale={locale} />
        ) : currentGroup ? (
          <TurnDetail
            group={currentGroup}
            title={currentGroup.prompt?.text ?? (currentGroup.key === newestKey ? request : "")}
            running={running && currentGroup.key === newestKey}
            t={t}
            locale={locale}
          />
        ) : (
          <p className="py-6 text-center text-xs text-muted-foreground">{t("tracePick")}</p>
        )}
      </div>
    </div>
  );
}

function GroupRows({
  group,
  marksOf,
  marksOnly,
  title,
  running,
  open,
  onToggle,
  picked,
  onPick,
  t,
  locale,
}: {
  group: TraceGroup;
  /** The marks of a turn's seqs, when the page marks any. */
  marksOf: ((...seqs: (number | undefined)[]) => TraceMark[]) | null;
  marksOnly: boolean;
  title: string | null;
  running: boolean;
  open: boolean;
  onToggle: () => void;
  /** The picked step's key in this turn, "turn" for the turn itself, null when elsewhere. */
  picked: string | null;
  onPick: (step: string | null) => void;
  t: Translate;
  locale: string;
}) {
  const tools = group.steps.filter((s) => s.kind === "tool").length;
  const failed = group.steps.some((s) => s.error);
  return (
    <li className="min-w-0">
      {/* The turn: what the user asked, and what it took. Open, it stays on top of its steps. */}
      <div
        data-seq={group.prompt?.seq}
        className={cn(
          "flex min-w-0 items-start gap-1 rounded-md bg-card",
          open && "sticky top-0 z-10",
          picked === "turn" ? "bg-muted" : "hover:bg-muted/50"
        )}
      >
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={open}
          aria-label={t("traceToggle")}
          className="mt-1 shrink-0 rounded p-0.5 text-muted-foreground hover:text-foreground"
        >
          <ChevronRight className={cn("h-3 w-3 transition-transform", open && "rotate-90")} />
        </button>
        <button
          type="button"
          onClick={() => {
            onPick(null);
            if (!open) onToggle();
          }}
          className="min-w-0 flex-1 py-1 pr-1.5 text-left"
        >
          <div className="flex min-w-0 items-center gap-1.5">
            <KindIcon kind="turn" error={failed} />
            <span className="min-w-0 flex-1 truncate text-xs font-medium">
              {title ?? t("traceNoPrompt")}
            </span>
            {marksOf && <Marks marks={marksOf(group.prompt?.seq)} />}
            {running && <RunningPill t={t} />}
          </div>
          <div className="pl-5">
            <Metrics
              ms={group.end - group.start}
              value={group.tokens}
              extra={[
                timeOf(group.start, locale),
                ...(tools > 0 ? [t("traceToolCount", { count: tools })] : []),
              ]}
            />
          </div>
        </button>
      </div>
      {open && group.steps.length > 0 && (
        <ol className="mb-1 ml-[13px] border-l border-border/70">
          {group.steps.map((step, i) => {
            const marked = marksOf ? marksOf(step.seq, step.outputSeq) : [];
            if (marksOnly && marked.length === 0) return null;
            return (
              <li
                key={step.key}
                className={cn(
                  "relative transition-opacity",
                  marksOf && marked.length === 0 && "opacity-40 hover:opacity-100"
                )}
              >
                {/* The tree's elbow into this step. */}
                <span className="absolute left-0 top-3 h-px w-2 bg-border/70" aria-hidden />
                <StepRow
                  step={step}
                  fallback={step.kind === "assistant" ? calledTools(group.steps, i) : ""}
                  marks={marked}
                  start={group.start}
                  span={Math.max(group.end - group.start, 1)}
                  selected={picked === step.key}
                  onClick={() => onPick(step.key)}
                  t={t}
                />
              </li>
            );
          })}
        </ol>
      )}
    </li>
  );
}

/** The turns as the server stores them, behind a turn or one of its steps: what Raw shows. */
function rawTurns(turns: SessionTurn[], group: TraceGroup, step: TraceStep | null) {
  if (step) {
    return turns.filter(
      (x) =>
        x.seq === step.seq ||
        x.seq === step.outputSeq ||
        (step.callId !== undefined && x.role === "assistant" && x.model_call?.id === step.callId)
    );
  }
  const seqs = [group.prompt?.seq, ...group.steps.flatMap((x) => [x.seq, x.outputSeq])].filter(
    (n): n is number => n !== undefined
  );
  const lo = Math.min(...seqs);
  const hi = Math.max(...seqs);
  return turns.filter((x) => x.seq >= lo && x.seq <= hi).sort((a, b) => a.seq - b.seq);
}

/** The tools a model call called: the tool steps after it, up to the next call. A call that wrote
 *  no text (only tool calls; its thinking is not sent) is summed up by them, "→ Bash, Read". */
function calledTools(steps: TraceStep[], i: number) {
  const names: string[] = [];
  for (const s of steps.slice(i + 1)) {
    if (s.kind === "assistant") break;
    if (s.kind === "tool" && s.tool && !names.includes(s.tool)) names.push(s.tool);
  }
  return names.length ? `→ ${names.join(", ")}` : "";
}

/** One step, like a span in a trace tree: its icon and name, a summary, then duration and tokens. */
function StepRow({
  step,
  fallback,
  marks,
  start,
  span,
  selected,
  onClick,
  t,
}: {
  step: TraceStep;
  /** Said when the step has no text of its own: a model call that only called tools. */
  fallback: string;
  marks: TraceMark[];
  /** The turn's start and length: the bar puts the step where it fell in its turn. */
  start: number;
  span: number;
  selected: boolean;
  onClick: () => void;
  t: Translate;
}) {
  const summary = step.text.split("\n").find((l) => l.trim()) ?? fallback;
  const left = Math.min(98, Math.max(0, ((step.start - start) / span) * 100));
  const width = Math.max(2, Math.min(100 - left, ((step.end - step.start) / span) * 100));
  return (
    <button
      type="button"
      data-seq={step.outputSeq ?? step.seq}
      onClick={onClick}
      className={cn(
        "ml-2.5 block w-[calc(100%-0.625rem)] scroll-my-16 rounded-md px-1.5 py-1 text-left",
        selected ? "bg-muted" : "hover:bg-muted/50"
      )}
    >
      <div className="flex min-w-0 items-center gap-1.5">
        <KindIcon kind={step.kind} error={step.error} />
        <span className={cn("shrink-0 text-xs", step.error && "text-red-600 dark:text-red-400")}>
          {stepName(step, t)}
        </span>
        {summary && (
          <span className="min-w-0 flex-1 truncate font-mono text-[11px] text-muted-foreground">
            {summary}
          </span>
        )}
        <Marks marks={marks} />
      </div>
      <div className="flex min-w-0 items-center gap-2 pl-[22px]">
        <span className="w-[92px] shrink-0">
          <Metrics ms={step.end - step.start} value={step.tokens ?? null} />
        </span>
        {/* A waterfall: when the step ran in its turn, and for how long. */}
        <span className="relative h-1.5 min-w-0 flex-1 rounded-full bg-muted/50">
          <span
            className={cn(
              "absolute top-0 h-full rounded-full",
              step.error
                ? "bg-red-500/80"
                : step.kind === "tool"
                  ? "bg-violet-500/70"
                  : "bg-sky-500/70"
            )}
            style={{ left: `${left}%`, width: `${width}%` }}
          />
        </span>
      </div>
    </button>
  );
}

/** A detail pane's head: the kind's icon, a name, and a mono line of when, how long, how much. */
function DetailHead({
  icon,
  name,
  meta,
  badge,
}: {
  icon: React.ReactNode;
  name: string;
  meta: (string | null | false | undefined)[];
  badge?: React.ReactNode;
}) {
  return (
    <div className="space-y-1.5 border-b border-border/60 pb-3">
      <div className="flex min-w-0 items-center gap-2">
        {icon}
        <h3 className="min-w-0 flex-1 truncate text-base font-semibold">{name}</h3>
        {badge}
      </div>
      <div className="flex flex-wrap gap-x-3 gap-y-0.5 font-mono text-xs text-muted-foreground">
        {meta.filter(Boolean).map((m) => (
          <span key={m as string}>{m}</span>
        ))}
      </div>
    </div>
  );
}

function stamp(ms: number, locale: string) {
  const d = new Date(ms);
  return `${d.toLocaleDateString(locale)} ${d.toLocaleTimeString(locale, { hour12: false })}.${String(d.getMilliseconds()).padStart(3, "0")}`;
}

function Prose({ label, text, tone }: { label: string; text: string; tone?: "user" }) {
  return (
    <div>
      <h4 className="mb-1.5 text-xs font-medium text-muted-foreground">{label}</h4>
      <div
        className={cn(
          "max-h-[420px] overflow-y-auto whitespace-pre-wrap break-words rounded-lg px-3 py-2.5 text-sm leading-relaxed",
          tone === "user" ? "bg-amber-500/[0.07]" : "bg-muted/60"
        )}
      >
        {text}
      </div>
    </div>
  );
}

/** A whole turn: what the user asked, what the agent last said, and what it took to get there. */
function TurnDetail({
  group,
  title,
  running,
  t,
  locale,
}: {
  group: TraceGroup;
  title: string;
  running: boolean;
  t: Translate;
  locale: string;
}) {
  const calls = group.steps.filter((s) => s.kind === "assistant");
  const tools = group.steps.filter((s) => s.kind === "tool").length;
  const reply = calls.findLast((s) => s.text.trim())?.text;
  return (
    <div className="space-y-4">
      <DetailHead
        icon={<KindIcon kind="turn" size="lg" />}
        name={`${t("traceTurnSeq")}${group.prompt ? ` #${group.prompt.seq}` : ""}`}
        badge={running && <RunningPill t={t} />}
        meta={[
          stamp(group.start, locale),
          duration(group.end - group.start),
          group.tokens &&
            t("traceTokenCount", { count: tokenTotal(group.tokens).toLocaleString(locale) }),
          calls.length > 0 && t("traceCallCount", { count: calls.length }),
          tools > 0 && t("traceToolCount", { count: tools }),
        ]}
      />
      {group.tokens && <TokenBreakdown value={group.tokens} t={t} locale={locale} />}
      {title && <Prose label={t("roleUser")} text={title} tone="user" />}
      {reply && <Prose label={t("traceReply")} text={reply} />}
    </div>
  );
}

function TokenBreakdown({
  value,
  t,
  locale,
}: {
  value: TraceTokens;
  t: Translate;
  locale: string;
}) {
  return (
    <div className="flex flex-wrap gap-1.5">
      {(
        [
          ["traceTokensInput", value.input],
          ["traceTokensOutput", value.output],
          ["traceTokensCacheRead", value.cacheRead],
          ["traceTokensCacheWrite", value.cacheWrite],
        ] as const
      ).map(([key, n]) => (
        <span
          key={key}
          className="inline-flex items-center gap-1 rounded-md bg-muted/60 px-2 py-0.5 text-[11px]"
        >
          <span className="text-muted-foreground">{t(key)}</span>
          <span className="font-mono">{n.toLocaleString(locale)}</span>
        </span>
      ))}
    </div>
  );
}

/** The picked step in full: head, tokens, then what went in and what came out. */
function StepDetail({ step, t, locale }: { step: TraceStep; t: Translate; locale: string }) {
  const [all, setAll] = useState(false);
  const output = step.output ?? "";
  const long = output.length > OUTPUT_CAP;
  const answered = step.outputSeq !== undefined;
  return (
    <div className="space-y-4">
      <DetailHead
        icon={<KindIcon kind={step.kind} error={step.error} size="lg" />}
        name={stepName(step, t)}
        badge={
          step.error ? (
            <span className="rounded-full bg-red-500/10 px-2 py-px text-[11px] font-medium text-red-600 dark:text-red-400">
              {t("traceError")}
            </span>
          ) : step.kind === "tool" && !answered ? (
            <RunningPill t={t} />
          ) : null
        }
        meta={[
          stamp(step.start, locale),
          (step.kind !== "tool" || answered) && duration(step.end - step.start),
          step.tokens &&
            t("traceTokenCount", { count: tokenTotal(step.tokens).toLocaleString(locale) }),
          step.model,
          `#${step.seq}${answered && step.outputSeq !== step.seq ? ` → #${step.outputSeq}` : ""}`,
        ]}
      />
      {step.tokens && <TokenBreakdown value={step.tokens} t={t} locale={locale} />}

      {step.kind === "tool" ? (
        <>
          {step.args !== undefined && (
            <div>
              <h4 className="mb-1.5 text-xs font-medium text-muted-foreground">
                {t("traceInput")}
              </h4>
              <JsonViewer value={step.args} className="bg-muted/60 max-h-[320px] overflow-y-auto" />
            </div>
          )}
          <div>
            <h4 className="mb-1.5 text-xs font-medium text-muted-foreground">{t("traceOutput")}</h4>
            {!answered ? (
              <p className="text-xs text-muted-foreground">{t("traceNoOutput")}</p>
            ) : (
              <>
                <JsonViewer
                  value={
                    output
                      ? long && !all
                        ? `${output.slice(0, OUTPUT_CAP)}…`
                        : output
                      : t("noOutput")
                  }
                  className={cn(
                    "max-h-[420px] overflow-y-auto",
                    step.error
                      ? "bg-red-50 dark:bg-red-900/20 text-red-800 dark:text-red-300"
                      : "bg-muted/60"
                  )}
                />
                {long && !all && (
                  <button
                    type="button"
                    onClick={() => setAll(true)}
                    className="mt-1 text-xs text-primary hover:underline"
                  >
                    {t("showAll", { count: output.length })}
                  </button>
                )}
              </>
            )}
          </div>
        </>
      ) : step.text ? (
        <Prose
          label={step.kind === "user" ? t("roleUser") : t("traceReply")}
          text={step.text}
          tone={step.kind === "user" ? "user" : undefined}
        />
      ) : (
        <p className="text-xs text-muted-foreground">{t("traceCallsTools")}</p>
      )}
    </div>
  );
}
