"use client";

import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ArrowDownUp, ChevronRight } from "lucide-react";
import type { SessionTurn } from "@/lib/api";
import {
  buildTrace,
  tokenTotal,
  type TraceGroup,
  type TraceStep,
  type TraceTokens,
} from "@/lib/sessions";
import { CompactMarkdown } from "@/components/compact-markdown";
import { JsonViewer } from "@/components/ui/json-viewer";
import { Spinner } from "@/components/ui/spinner";
import { cn } from "@/lib/utils";

type Translate = (key: string, values?: Record<string, string | number>) => string;

/** Output past this is shown on request: a long one would make the detail pane scroll forever. */
const OUTPUT_CAP = 4000;
/** How close to an edge (px) counts as being at it. */
const EDGE_PX = 80;

// One colour per kind of step: its dot on the rail and its bar on the waterfall.
const KIND_BAR: Record<TraceStep["kind"] | "error", string> = {
  user: "bg-amber-500",
  assistant: "bg-sky-500",
  tool: "bg-violet-500",
  error: "bg-red-500",
};
const toneOf = (step: TraceStep) => (step.error ? "error" : step.kind);

function duration(ms: number) {
  // No time at all is a step stamped on arrival with the one before it (turns sent before clients
  // sent the time they were said), not one that took no time.
  if (ms <= 0) return "—";
  if (ms < 1000) return `${ms}ms`;
  const s = ms / 1000;
  if (s < 60) return `${s.toFixed(s < 10 ? 2 : 1)}s`;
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
    hour: "numeric",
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

/** A short line of facts, dot-separated: when, how long, how many tools and tokens. */
function MetaLine({ items, className }: { items: (string | false | null)[]; className?: string }) {
  return (
    <span
      className={cn(
        "flex min-w-0 flex-wrap items-center gap-x-1.5 text-[11px] tabular-nums text-muted-foreground",
        className
      )}
    >
      {items.filter(Boolean).map((x, i) => (
        <span key={i} className="inline-flex items-center gap-1.5">
          {i > 0 && <span className="h-0.5 w-0.5 rounded-full bg-muted-foreground/50" />}
          {x}
        </span>
      ))}
    </span>
  );
}

/** A turn's steps at a glance: one thin strip, each step a coloured stretch where it ran. */
function TurnStrip({ group }: { group: TraceGroup }) {
  const span = Math.max(group.end - group.start, 1);
  return (
    <span className="relative block h-1 w-full overflow-hidden rounded-full bg-muted/70">
      {group.steps
        .filter((s) => s.kind !== "user")
        .map((s) => {
          const left = Math.min(99, Math.max(0, ((s.start - group.start) / span) * 100));
          const width = Math.max(0.8, Math.min(100 - left, ((s.end - s.start) / span) * 100));
          return (
            <span
              key={s.key}
              className={cn("absolute inset-y-0 rounded-full opacity-80", KIND_BAR[toneOf(s)])}
              style={{ left: `${left}%`, width: `${width}%` }}
            />
          );
        })}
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

  // One quiet button, like the order switch: it names the view it switches to.
  const rawToggle = (on: boolean, set: (v: boolean) => void, className?: string) => (
    <button
      type="button"
      onClick={() => set(!on)}
      className={cn(
        "inline-flex shrink-0 items-center rounded-md px-1.5 py-0.5 text-xs text-muted-foreground hover:bg-muted hover:text-foreground",
        className
      )}
    >
      {on ? t("traceFormatted") : t("traceRaw")}
    </button>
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
        <div className="flex items-center justify-between gap-2 border-b border-border/60 px-3 py-2.5 text-xs text-muted-foreground">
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
          className="max-h-[75vh] min-w-0 overflow-y-auto px-2 pb-2"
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
            <ol className="space-y-1">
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

      <div className="min-w-0 self-start rounded-xl border border-border/60 bg-card p-5 md:sticky md:top-4 md:max-h-[calc(75vh+2.5rem)] md:overflow-y-auto">
        {rawToggle(raw, setRaw, "float-right relative z-[1] ml-2")}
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
            onPick={(step) => setPicked({ group: currentGroup.key, step })}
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
          // Opaque in every state: pinned on top, the steps scroll under it unseen.
          "group flex min-w-0 items-start gap-1 rounded-lg transition-colors",
          open && "sticky top-0 z-10",
          picked === "turn" ? "bg-muted" : "bg-card hover:bg-muted"
        )}
      >
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={open}
          aria-label={t("traceToggle")}
          className="mt-2.5 shrink-0 rounded p-0.5 text-muted-foreground/70 hover:text-foreground"
        >
          <ChevronRight className={cn("h-3.5 w-3.5 transition-transform", open && "rotate-90")} />
        </button>
        <button
          type="button"
          onClick={() => {
            onPick(null);
            if (!open) onToggle();
          }}
          className="flex min-w-0 flex-1 py-2 pr-2 text-left"
        >
          <span className="min-w-0 flex-1 space-y-1">
            <span className="flex min-w-0 items-center gap-1.5">
              {failed && (
                <span
                  className="h-1.5 w-1.5 shrink-0 rounded-full bg-red-500"
                  title={t("traceError")}
                />
              )}
              <span className="min-w-0 flex-1 truncate text-[13px] font-medium leading-5">
                {title ?? t("traceNoPrompt")}
              </span>
              {marksOf && <Marks marks={marksOf(group.prompt?.seq)} />}
              {running && <RunningPill t={t} />}
            </span>
            <MetaLine
              items={[
                timeOf(group.start, locale),
                duration(group.end - group.start),
                tools > 0 && t("traceToolCount", { count: tools }),
                group.tokens && t("traceTokCount", { count: tokens(tokenTotal(group.tokens)) }),
              ]}
            />
            {group.steps.length > 0 && <TurnStrip group={group} />}
          </span>
        </button>
      </div>
      {open && group.steps.length > 0 && (
        // The turn's steps on a rail: each a dot in its kind's colour.
        <ol className="relative mb-2 ml-[22px] mt-0.5 before:absolute before:bottom-3 before:left-[5px] before:top-3 before:w-px before:bg-border">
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

/** Where a step fell in its turn, as left and width percentages of a waterfall track. */
function place(step: TraceStep, start: number, span: number) {
  const left = Math.min(98, Math.max(0, ((step.start - start) / span) * 100));
  const width = Math.max(1.5, Math.min(100 - left, ((step.end - step.start) / span) * 100));
  return { left: `${left}%`, width: `${width}%` };
}

/** One step on the rail: its dot, name and summary, how long it took, and where it fell. */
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
  return (
    <button
      type="button"
      data-seq={step.outputSeq ?? step.seq}
      onClick={onClick}
      className={cn(
        "group/step flex w-full scroll-my-16 items-start gap-2.5 rounded-md py-1.5 pr-2 text-left transition-colors",
        selected ? "bg-muted" : "hover:bg-muted/50"
      )}
    >
      <span
        className={cn(
          "relative z-[1] mt-[5px] h-[11px] w-[11px] shrink-0 rounded-full ring-[3px] ring-card",
          KIND_BAR[toneOf(step)],
          selected && "ring-muted"
        )}
      />
      <span className="min-w-0 flex-1 space-y-1">
        <span className="flex min-w-0 items-baseline gap-2">
          <span
            className={cn(
              "shrink-0 text-xs font-medium",
              step.error && "text-red-600 dark:text-red-400"
            )}
          >
            {stepName(step, t)}
          </span>
          {summary && (
            <span
              className={cn(
                "min-w-0 flex-1 truncate text-[11px] text-muted-foreground",
                step.kind === "tool" && "font-mono"
              )}
            >
              {summary}
            </span>
          )}
          <Marks marks={marks} />
          <span className="ml-auto shrink-0 text-[11px] tabular-nums text-muted-foreground">
            {duration(step.end - step.start)}
            {step.tokens && (
              <span className="ml-1.5 text-muted-foreground/70">
                {tokens(tokenTotal(step.tokens))}
              </span>
            )}
          </span>
        </span>
        {/* A waterfall: when the step ran in its turn, and for how long. */}
        <span className="relative block h-[3px] rounded-full bg-muted/60">
          <span
            className={cn("absolute inset-y-0 rounded-full", KIND_BAR[toneOf(step)])}
            style={place(step, start, span)}
          />
        </span>
      </span>
    </button>
  );
}

/** A detail pane's head: a name, and a quiet line of when, how long, how much. */
function DetailHead({
  name,
  meta,
  badge,
}: {
  name: string;
  meta: (string | false | null | undefined)[];
  badge?: ReactNode;
}) {
  return (
    <div className="space-y-1 pr-28">
      <div className="flex min-w-0 items-center gap-2">
        <h3 className="min-w-0 flex-1 truncate text-[15px] font-semibold">{name}</h3>
        {badge}
      </div>
      <MetaLine items={meta.map((m) => m || null)} className="text-xs" />
    </div>
  );
}

function Section({ label, children }: { label: string; children: ReactNode }) {
  return (
    <section>
      <h4 className="mb-2 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
        {label}
      </h4>
      {children}
    </section>
  );
}

function stamp(ms: number, locale: string) {
  const d = new Date(ms);
  return `${d.toLocaleDateString(locale, { month: "short", day: "numeric" })}, ${d.toLocaleTimeString(locale, { hour12: false })}.${String(d.getMilliseconds()).padStart(3, "0")}`;
}

/** What someone said, as markdown, on a plain panel: the label says who. */
function Prose({ label, text, tone }: { label: string; text: string; tone?: "user" }) {
  return (
    <Section label={label}>
      <div
        className={cn(
          // A long request stays short, so the turn's timeline below it stays in view.
          "overflow-y-auto break-words rounded-lg px-3.5 py-3",
          "bg-muted/50",
          tone === "user" ? "max-h-[220px]" : "max-h-[420px]"
        )}
      >
        <CompactMarkdown>{text}</CompactMarkdown>
      </div>
    </Section>
  );
}

/** A whole turn: what it took, each step on one timeline, what the user asked and the reply. */
function TurnDetail({
  group,
  title,
  running,
  onPick,
  t,
  locale,
}: {
  group: TraceGroup;
  title: string;
  running: boolean;
  onPick: (step: string) => void;
  t: Translate;
  locale: string;
}) {
  const calls = group.steps.filter((s) => s.kind === "assistant");
  const tools = group.steps.filter((s) => s.kind === "tool").length;
  const reply = calls.findLast((s) => s.text.trim())?.text;
  const span = Math.max(group.end - group.start, 1);
  const steps = group.steps.filter((s) => s.kind !== "user");
  return (
    <div className="space-y-5">
      <DetailHead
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
      {title && <Prose label={t("roleUser")} text={title} tone="user" />}
      {steps.length > 0 && (
        <Section label={t("traceTimeline")}>
          {/* Every step of the turn where it ran: a click opens it. */}
          <div className="-mx-2 max-h-[280px] space-y-0.5 overflow-y-auto">
            {steps.map((s) => (
              <button
                key={s.key}
                type="button"
                onClick={() => onPick(s.key)}
                className="grid w-full grid-cols-[minmax(0,9rem)_1fr_3.5rem] items-center gap-3 rounded-md px-2 py-1 text-left hover:bg-muted/60"
              >
                <span className="flex min-w-0 items-center gap-1.5 text-[11px]">
                  <span className={cn("h-2 w-2 shrink-0 rounded-full", KIND_BAR[toneOf(s)])} />
                  <span className="truncate">{stepName(s, t)}</span>
                </span>
                <span className="relative h-2 rounded-full bg-muted/60">
                  <span
                    className={cn("absolute inset-y-0 rounded-full", KIND_BAR[toneOf(s)])}
                    style={place(s, group.start, span)}
                  />
                </span>
                <span className="text-right text-[11px] tabular-nums text-muted-foreground">
                  {duration(s.end - s.start)}
                </span>
              </button>
            ))}
          </div>
        </Section>
      )}
      {group.tokens && <TokenBreakdown value={group.tokens} t={t} locale={locale} />}
      {reply && <Prose label={t("traceReply")} text={reply} />}
    </div>
  );
}

/** Where the tokens went, as one stacked bar and its four parts. */
function TokenBreakdown({
  value,
  t,
  locale,
}: {
  value: TraceTokens;
  t: Translate;
  locale: string;
}) {
  const parts = [
    ["traceTokensInput", value.input, "bg-slate-400"],
    ["traceTokensOutput", value.output, "bg-sky-500"],
    ["traceTokensCacheRead", value.cacheRead, "bg-violet-400"],
    ["traceTokensCacheWrite", value.cacheWrite, "bg-amber-400"],
  ] as const;
  const total = Math.max(
    1,
    parts.reduce((a, [, n]) => a + n, 0)
  );
  return (
    <Section label={t("traceTokens")}>
      <div className="flex h-2 w-full gap-px overflow-hidden rounded-full bg-muted/60">
        {parts.map(([key, n, bar]) =>
          n > 0 ? (
            <span
              key={key}
              className={cn("h-full min-w-[3px]", bar)}
              style={{ width: `${(100 * n) / total}%` }}
            />
          ) : null
        )}
      </div>
      <div className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 sm:grid-cols-4">
        {parts.map(([key, n, bar]) => (
          <span key={key} className="flex items-center gap-1.5 text-[11px]">
            <span className={cn("h-2 w-2 rounded-[3px]", bar)} />
            <span className="text-muted-foreground">{t(key)}</span>
            <span className="ml-auto font-medium tabular-nums" title={n.toLocaleString(locale)}>
              {tokens(n)}
            </span>
          </span>
        ))}
      </div>
    </Section>
  );
}

/** A step's input or output, as a code panel. */
function CodePanel({ value, tone }: { value: unknown; tone?: "error" }) {
  return (
    <JsonViewer
      value={value}
      className={cn(
        "max-h-[420px] overflow-y-auto rounded-lg",
        tone === "error"
          ? "bg-red-50 text-red-800 dark:bg-red-900/20 dark:text-red-300"
          : "bg-muted/50"
      )}
    />
  );
}

/** The picked step in full: head, tokens, then what went in and what came out. */
function StepDetail({ step, t, locale }: { step: TraceStep; t: Translate; locale: string }) {
  const [all, setAll] = useState(false);
  const output = step.output ?? "";
  const long = output.length > OUTPUT_CAP;
  const answered = step.outputSeq !== undefined;
  return (
    <div className="space-y-5">
      <DetailHead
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
            <Section label={t("traceInput")}>
              <CodePanel value={step.args} />
            </Section>
          )}
          <Section label={t("traceOutput")}>
            {!answered ? (
              <p className="text-xs text-muted-foreground">{t("traceNoOutput")}</p>
            ) : (
              <>
                <CodePanel
                  value={
                    output
                      ? long && !all
                        ? `${output.slice(0, OUTPUT_CAP)}…`
                        : output
                      : t("noOutput")
                  }
                  tone={step.error ? "error" : undefined}
                />
                {long && !all && (
                  <button
                    type="button"
                    onClick={() => setAll(true)}
                    className="mt-1.5 text-xs text-primary hover:underline"
                  >
                    {t("showAll", { count: output.length })}
                  </button>
                )}
              </>
            )}
          </Section>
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
