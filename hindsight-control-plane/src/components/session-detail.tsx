"use client";

import { Fragment, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useLocale, useTranslations } from "next-intl";
import {
  AlertTriangle,
  ArrowLeft,
  Ban,
  Check,
  CheckCheck,
  ChevronRight,
  CircleStop,
  Sparkle,
  Minus,
  Repeat,
  Search,
  SkipForward,
  Wrench,
} from "lucide-react";
import { FEATURE_ICONS } from "@/lib/feature-icons";
import {
  client,
  type SessionMomentRecord,
  type SessionDetail as Session,
  type SessionFlags,
  type SessionThoughtLog,
  type SessionSearchResponse,
  type SessionTurn,
} from "@/lib/api";
import { useBank } from "@/lib/bank-context";
import {
  firstRange,
  mergeTurns,
  momentContext,
  pipelineCounts,
  reachedStart,
  relativeTime,
  busiestColumn,
  sessionFlow,
  checkSummary,
  readableMoment,
  cycleOf,
  workflowTotals,
  CYCLE_STAGES,
  STAGE_EXITS,
  type CycleStage,
  type StopTone,
  thoughtSummary,
  toolChip,
  MOMENT_AFTER,
  MOMENT_BEFORE,
  type FlowKey,
  type FlowTone,
  type LoadedRange,
  type PipelineCounts,
} from "@/lib/sessions";
import { ResponsiveContainer, Sankey, Tooltip } from "recharts";
import type { TooltipContentProps } from "recharts";
import { resolveHarnessLogo } from "@/lib/harness-logo";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/spinner";
import { Switch } from "@/components/ui/switch";
import { HarnessLogo } from "@/components/ui/harness-logo";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { UnderlineTabs } from "@/components/ui/underline-tabs";
import { useRouter } from "next/navigation";
import { bankRoute } from "@/lib/bank-url";
import { cn } from "@/lib/utils";
import { HitRow, SessionStatusDot, sessionHarness } from "./sessions-view";
import { SessionsRidgeline } from "./sessions-ridgeline";
import { ThoughtsOff } from "./session-thoughts-off";
import { SessionTrace, type TraceMark } from "./session-trace";
import { Input } from "@/components/ui/input";
import { CompactMarkdown } from "@/components/compact-markdown";

// The detail is one GET (summary, notes, the latest checks); turns are read by seq, and a
// re-read only asks for the turns that arrived since. It replaced a page that downloaded the
// full event log before showing anything, then one that re-read the newest 200 transcript
// lines on every refresh.
const REFRESH_MS = 5000;
// A session whose client went quiet this long stops being polled (unless a check is still
// running): it is almost surely over, and a forgotten tab should not poll forever.
const FOLLOW_WINDOW_MS = 10 * 60 * 1000;
const PAGE_SIZE = 100;
// Tool output shown before "show all": most outputs fit, a long log would bury the page.
const OUTPUT_CAP = 2000;

type Translate = ReturnType<typeof useTranslations<"sessionsView">>;
// One tab per feature: the session's own trace, what Hindsight did alongside it, its settings.
type PageTab = "trace" | "thoughts" | "settings";

const TRIGGERS = new Set(["request", "work"]);
const OUTCOMES = new Set(["thought", "silent", "repeat", "skipped", "error"]);
type Outcome = "thought" | "silent" | "repeat" | "skipped" | "error" | "notChecked";
// Reflect's model calls that have a plain-words name; any other kind is shown as is.
const STEP_KINDS = new Set([
  "decision_prune",
  "decision_evidence_sufficiency",
  "reflect",
  "reflect_tool_call",
  "reflect_structured",
  "final_rewrite",
  "closing_done",
  "round_query",
  "decision_rank",
  "decision_pick",
  "abstain_answer",
]);
type StepKind =
  | "decision_prune"
  | "decision_evidence_sufficiency"
  | "reflect"
  | "reflect_tool_call"
  | "reflect_structured"
  | "final_rewrite"
  | "closing_done"
  | "round_query"
  | "decision_rank"
  | "decision_pick"
  | "abstain_answer";

function triggerLabel(t: Translate, trigger: string) {
  return TRIGGERS.has(trigger) ? t(`trigger.${trigger as "request" | "work"}`) : trigger;
}

function outcomeHead(outcome: string): Outcome | null {
  const head = outcome.split(":")[0].trim();
  // "not checked: <why>": a moment set aside before any check.
  if (head === "not checked") return "notChecked";
  return OUTCOMES.has(head) ? (head as Outcome) : null;
}

function stepLabel(t: Translate, kind: string, detail: string) {
  if (STEP_KINDS.has(kind)) return t(`stepKind.${kind as StepKind}`);
  // The server writes a search's detail as "<query> -> <n> found" (sessions/service.py).
  if (/ -> \d+ found$/.test(detail)) return t("traceSearched");
  // A kind with no name yet reads as words, never as "some_step".
  const words = kind.replace(/_/g, " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

const seconds = (ms: number) => `${(ms / 1000).toFixed(1)} s`;

const OUTCOME_COLOR: Record<Outcome, string> = {
  thought: "bg-primary",
  silent: "bg-muted-foreground/40",
  repeat: "bg-amber-500",
  skipped: "bg-muted-foreground/20",
  notChecked: "bg-muted-foreground/20",
  error: "bg-red-500",
};

/**
 * One session, read as a story: what was said turn by turn, and, with thoughts on, how
 * Hindsight followed along (each check and each thought, and how every thought was made).
 * `focusSeq` (a search hit) opens it around that turn and marks it.
 */
export function SessionDetail({
  sessionId,
  focusSeq,
  onBack,
}: {
  sessionId: string;
  focusSeq: number | null;
  onBack: () => void;
}) {
  const t = useTranslations("sessionsView");
  const locale = useLocale();
  const { currentBank } = useBank();
  const [session, setSession] = useState<Session | null>(null);
  const [notFound, setNotFound] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const router = useRouter();
  // The Documents tab's own dialog (text, chunks, tags, history), not a reduced copy of it.
  // It used to open a chunk-viewer dialog here, which showed only the text.
  const openDocument = (id: string) =>
    currentBank &&
    router.push(bankRoute(currentBank, `?view=documents&document=${encodeURIComponent(id)}`));
  const [opened, setOpened] = useState<Opened | null>(null);
  const [tab, setTab] = useState<PageTab>("trace");
  // The turn to open the page around and mark: the search hit the page was opened at, then the
  // last hit picked in the trace's own search.
  const [focus, setFocus] = useState<number | null>(focusSeq);
  const [turns, setTurns] = useState<SessionTurn[]>([]);
  const [range, setRange] = useState<LoadedRange | null>(null);
  const [turnsError, setTurnsError] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState<"older" | "newer" | null>(null);
  // The newest request wins: a slow response must not overwrite a newer one.
  const requestRef = useRef(0);
  // The range as of now, for reads that started before the last change to it.
  const rangeRef = useRef<LoadedRange | null>(null);
  const updateRange = (f: (r: LoadedRange | null) => LoadedRange | null) => {
    rangeRef.current = f(rangeRef.current);
    setRange(rangeRef.current);
  };

  const load = useCallback(async () => {
    if (!currentBank) return;
    const req = ++requestRef.current;
    let detail: Session;
    try {
      detail = await client.getSession(currentBank, sessionId);
    } catch (e) {
      if (req !== requestRef.current) return;
      if ((e as { status?: number }).status === 404) setNotFound(true);
      else setError(errorText(e));
      return;
    }
    if (req !== requestRef.current) return;
    setSession(detail);
    setError(null);
    setNow(Date.now());
    // First read: the newest page, or the page around the hit. Later reads: only the turns
    // that arrived since, and only while the newest turns are the ones shown.
    const r = rangeRef.current;
    const count = detail.turn_count;
    let from: number;
    let to: number;
    if (!r) ({ from, to } = firstRange(count, PAGE_SIZE, focus));
    else if (r.end && count > r.hi) {
      from = r.hi + 1;
      to = Math.min(count, r.hi + PAGE_SIZE);
    } else return;
    if (to < from) {
      updateRange(() => ({ lo: 1, hi: 0, start: true, end: true }));
      return;
    }
    try {
      const page = await client.getSessionTurns(currentBank, sessionId, {
        fromSeq: from,
        toSeq: to,
        limit: to - from + 1,
      });
      if (req !== requestRef.current) return;
      setTurns((prev) => mergeTurns(prev, page.items));
      updateRange((cur) =>
        cur
          ? { ...cur, hi: Math.max(cur.hi, to), end: to >= count }
          : { lo: from, hi: to, start: reachedStart(from, page.items), end: to >= count }
      );
      setTurnsError(null);
    } catch (e) {
      if (req === requestRef.current) setTurnsError(errorText(e));
    }
  }, [currentBank, sessionId, focus]);

  const loadMore = async (dir: "older" | "newer") => {
    const r = rangeRef.current;
    if (!currentBank || !session || !r || loadingMore) return;
    const from = dir === "older" ? Math.max(1, r.lo - PAGE_SIZE) : r.hi + 1;
    const to = dir === "older" ? r.lo - 1 : Math.min(session.turn_count, r.hi + PAGE_SIZE);
    if (to < from) return;
    setLoadingMore(dir);
    try {
      const page = await client.getSessionTurns(currentBank, sessionId, {
        fromSeq: from,
        toSeq: to,
        limit: to - from + 1,
      });
      setTurns((prev) => mergeTurns(prev, page.items));
      updateRange((cur) =>
        !cur
          ? cur
          : dir === "older"
            ? { ...cur, lo: Math.min(cur.lo, from), start: reachedStart(from, page.items) }
            : { ...cur, hi: Math.max(cur.hi, to), end: to >= session.turn_count }
      );
    } catch (e) {
      setTurnsError(errorText(e));
    } finally {
      setLoadingMore(null);
    }
  };
  // The scroll watcher below keeps one observer; it calls the newest loadMore through this.
  const loadMoreRef = useRef(loadMore);
  loadMoreRef.current = loadMore;

  useEffect(() => {
    load();
  }, [load]);

  // The agent is in a turn now: one left open by a client that stopped (crashed) is not running.
  const running =
    !!session?.turn_open &&
    !!session.last_event_at &&
    now - Date.parse(session.last_event_at) < FOLLOW_WINDOW_MS;
  // Re-read only while the tab is visible and the session can still change.
  const follow =
    !!session &&
    (session.checking ||
      (!!session.last_event_at && now - Date.parse(session.last_event_at) < FOLLOW_WINDOW_MS));
  useEffect(() => {
    if (!follow) return;
    const id = window.setInterval(() => {
      if (document.visibilityState === "visible") load();
    }, REFRESH_MS);
    const onVisible = () => document.visibilityState === "visible" && load();
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.clearInterval(id);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [follow, load]);

  const canLoadOlder = !!range && !range.start;

  // Opened from a search hit: scroll to that turn once it is on the page. The narrow and the
  // wide layouts both render it, so the visible copy is the one to scroll to.
  const scrolledRef = useRef(false);
  useEffect(() => {
    if (focus === null || scrolledRef.current || tab !== "trace") return;
    const el = [...document.querySelectorAll<HTMLElement>(`[data-seq="${focus}"]`)].find(
      (e) => e.offsetParent !== null
    );
    if (el) {
      el.scrollIntoView({ block: "center" });
      scrolledRef.current = true;
    }
  }, [focus, turns, tab]);

  // A hit of the trace's search: scroll to it when it is loaded, else read the page around it.
  const jumpTo = (seq: number) => {
    scrolledRef.current = false;
    const r = rangeRef.current;
    if (!r || seq < r.lo || seq > r.hi) {
      updateRange(() => null);
      setTurns([]);
    }
    setFocus(seq);
  };

  const back = (
    <button
      type="button"
      onClick={onBack}
      className="mb-3 inline-flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"
    >
      <ArrowLeft className="h-4 w-4" />
      {t("backToSessions")}
    </button>
  );

  if (notFound || (!session && error)) {
    return (
      <div>
        {back}
        <div className="rounded-xl border border-dashed border-border py-16 text-center text-sm text-muted-foreground">
          {notFound ? t("notFound") : error}
        </div>
      </div>
    );
  }
  if (!session) {
    return (
      <div className="flex justify-center py-16">
        <Spinner size="lg" />
      </div>
    );
  }

  const harness = sessionHarness(session);
  const harnessLabel = resolveHarnessLogo(harness)?.label;
  return (
    <div>
      {back}

      {/* Header */}
      <div className="mb-4 flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 flex-wrap items-center gap-2.5">
            <SessionStatusDot session={session} now={now} className="shrink-0" />
            <HarnessLogo harness={harness} size={22} />
            <h1 className="min-w-0 break-all font-mono text-lg font-semibold text-foreground">
              {session.session_id}
            </h1>
            {session.checking && (
              <span className="rounded-full bg-primary/10 px-2.5 py-0.5 text-xs font-medium text-primary">
                {t("checking")}
              </span>
            )}
          </div>
          <div className="mt-1.5 flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground">
            {harnessLabel && <span>{harnessLabel}</span>}
            <span>{t("turnCount", { count: session.turn_count })}</span>
            <span title={new Date(session.created_at).toLocaleString(locale)}>
              {t("startedAt", { when: relativeTime(session.created_at, locale, now) })}
            </span>
            {session.last_event_at && (
              <span title={new Date(session.last_event_at).toLocaleString(locale)}>
                {t("lastActivityAt", {
                  when: relativeTime(session.last_event_at, locale, now),
                })}
              </span>
            )}
          </div>
        </div>
        {session.saved_turn_count > 0 && (
          <Button
            variant="outline"
            size="sm"
            className="self-start"
            onClick={() => openDocument(session.document_id)}
          >
            <FEATURE_ICONS.documents />
            {t("openDocument")}
          </Button>
        )}
      </div>

      {error && (
        <div className="mb-3 text-xs text-amber-700 dark:text-amber-400">
          {t("pollError", { message: error })}
        </div>
      )}

      {currentBank && (
        <SessionsRidgeline
          bankId={currentBank}
          sessionId={sessionId}
          refreshKey={session.turn_count}
        />
      )}

      <UnderlineTabs
        tabs={[
          { id: "trace" as const, label: t("tabTrace") },
          { id: "thoughts" as const, label: t("tabThoughts"), off: !session.settings.thoughts },
          { id: "settings" as const, label: t("tabSettings") },
        ]}
        value={tab}
        onChange={setTab}
        className="mb-4"
      />

      {tab === "trace" && (
        <div className="space-y-3">
          <TurnSearch sessionId={sessionId} locale={locale} t={t} onPick={jumpTo} />
          {turnsError && (
            <div className="rounded-lg border border-dashed border-border px-3 py-2 text-xs text-muted-foreground">
              {t("turnsError", { message: turnsError })}
            </div>
          )}
          {!range ? (
            <Spinner size="sm" />
          ) : (
            <SessionTrace
              turns={turns}
              focusSeq={focus}
              canLoadOlder={canLoadOlder}
              canLoadNewer={!range.end}
              loading={loadingMore}
              onLoad={loadMore}
              request={session.request}
              running={running}
              t={t}
              locale={locale}
            />
          )}
        </div>
      )}

      {tab === "thoughts" &&
        // Off with nothing sent yet: what it would add. Off after some were sent: those stay readable.
        (!session.settings.thoughts && session.thoughts.length === 0 && currentBank ? (
          <ThoughtsOff
            bankId={currentBank}
            sessionId={session.session_id}
            onEnabled={(summary) => setSession((s) => (s ? { ...s, ...summary } : s))}
            onSettings={() => setTab("settings")}
          />
        ) : (
          <div className="space-y-4">
            <Pipeline
              session={session}
              t={t}
              locale={locale}
              onOpen={setOpened}
              onJumpToTimeline={() =>
                document.getElementById("session-cycles")?.scrollIntoView({ behavior: "smooth" })
              }
            />
            <Cycles
              session={session}
              trace={{
                turns,
                focusSeq: null,
                canLoadOlder,
                canLoadNewer: !!range && !range.end,
                loading: loadingMore,
                onLoad: loadMore,
                request: session.request,
                running,
              }}
              t={t}
              locale={locale}
              onOpen={setOpened}
            />
          </div>
        ))}

      {tab === "settings" && (
        <div className="space-y-4">
          <FlagsPanel
            session={session}
            t={t}
            onChanged={(summary) => setSession((s) => (s ? { ...s, ...summary } : s))}
          />
          <MetadataPanel metadata={session.metadata} t={t} />
        </div>
      )}

      <ItemDialog
        sessionId={sessionId}
        opened={opened}
        notes={session.thoughts}
        moments={session.recent_moments ?? []}
        t={t}
        locale={locale}
        onOpen={setOpened}
        onClose={() => setOpened(null)}
        onOpenDocument={openDocument}
      />
    </div>
  );
}

// The flags in the order shown, with their message keys.
const FLAGS = [
  ["document", "document"],
  ["thoughts", "thoughts"],
  ["drop_saved_turns", "dropSavedTurns"],
  ["index_tool_output", "indexToolOutput"],
] as const;

/** The session's four flags, each a switch with one line on what it does; a change saves at once. */
function FlagsPanel({
  session,
  t,
  onChanged,
}: {
  session: Session;
  t: Translate;
  onChanged: (summary: Partial<Session>) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const { currentBank } = useBank();
  const untilSave =
    session.save_every_turns !== undefined && session.turns_since_save !== undefined
      ? Math.max(session.save_every_turns - session.turns_since_save, 0)
      : null;
  const set = async (flag: keyof SessionFlags, value: boolean) => {
    if (!currentBank) return;
    setBusy(true);
    setError(null);
    try {
      onChanged(await client.updateSession(currentBank, session.session_id, { [flag]: value }));
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Section title={t("flagsTitle")}>
      <ul className="divide-y divide-border/60">
        {FLAGS.map(([flag, key]) => (
          <li key={flag} className="flex items-start justify-between gap-4 py-3 first:pt-0">
            <div className="min-w-0">
              <label htmlFor={`flag-${flag}`} className="text-sm font-medium">
                {t(`flag.${key}.label`)}
              </label>
              <p className="text-xs text-muted-foreground">{t(`flag.${key}.hint`)}</p>
              {flag === "document" && session.settings.document && (
                <p className="mt-1 text-xs text-muted-foreground">
                  {t("savedTurns", {
                    saved: session.saved_turn_count,
                    unsaved: session.unsaved_turn_count,
                  })}
                  {untilSave !== null && ` · ${t("nextSave", { count: untilSave })}`}
                </p>
              )}
            </div>
            <Switch
              id={`flag-${flag}`}
              checked={session.settings[flag]}
              disabled={busy}
              onCheckedChange={(v) => set(flag, v)}
            />
          </li>
        ))}
      </ul>
      {error && (
        <p className="mt-2 text-xs text-red-600 dark:text-red-400">
          {t("flagsError", { message: error })}
        </p>
      )}
    </Section>
  );
}

/** Search inside this session: the bank's session search with this session's id as the filter.
 *  A hit scrolls the trace to its turn. */
function TurnSearch({
  sessionId,
  locale,
  t,
  onPick,
}: {
  sessionId: string;
  locale: string;
  t: Translate;
  onPick: (seq: number) => void;
}) {
  const { currentBank } = useBank();
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<SessionSearchResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    const q = query.trim();
    if (!currentBank || !q) {
      setHits(null);
      return;
    }
    let live = true;
    const id = window.setTimeout(() => {
      client.searchSessions(currentBank, q, { sessionIds: [sessionId], limit: 25 }).then(
        (r) => {
          if (!live) return;
          setHits(r);
          setError(null);
        },
        (e) => live && setError(errorText(e))
      );
    }, 250);
    return () => {
      live = false;
      window.clearTimeout(id);
    };
  }, [currentBank, sessionId, query]);
  return (
    <div>
      <div className="relative w-full sm:w-96">
        <Search className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
        <Input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder={t("traceSearchPlaceholder")}
          aria-label={t("traceSearchPlaceholder")}
          className="pl-8"
        />
      </div>
      {error && <p className="mt-2 text-xs text-red-600 dark:text-red-400">{error}</p>}
      {hits &&
        (hits.hits.length === 0 ? (
          <p className="mt-2 text-xs text-muted-foreground">{t("emptySearch")}</p>
        ) : (
          <ul className="mt-2 max-h-80 space-y-1.5 overflow-y-auto pr-1">
            {hits.hits.map((hit) => (
              <li key={hit.seq}>
                <HitRow
                  hit={hit}
                  query={query.trim()}
                  locale={locale}
                  inSession
                  onOpen={(_, seq) => seq !== undefined && onPick(seq)}
                />
              </li>
            ))}
          </ul>
        ))}
    </div>
  );
}

/** What the client sent with the session (harness, branch, ...), as it was sent. */
function MetadataPanel({ metadata, t }: { metadata: Record<string, unknown>; t: Translate }) {
  const entries = Object.entries(metadata ?? {});
  return (
    <Section title={t("metadataTitle")}>
      {entries.length === 0 ? (
        <p className="text-xs text-muted-foreground">{t("metadataEmpty")}</p>
      ) : (
        <dl className="grid grid-cols-[minmax(0,auto)_minmax(0,1fr)] gap-x-4 gap-y-1.5 text-sm">
          {entries.map(([k, v]) => (
            <Fragment key={k}>
              <dt className="truncate text-muted-foreground">{k}</dt>
              <dd className="break-all font-mono text-xs leading-5">
                {typeof v === "string" ? v : JSON.stringify(v)}
              </dd>
            </Fragment>
          ))}
        </dl>
      )}
    </Section>
  );
}

function errorText(e: unknown) {
  return e instanceof Error ? e.message : String(e);
}

// Two moments of one append share a time, trigger and moment text: the turn tells them apart.
function checkKey(check: SessionMomentRecord) {
  return `${check.at}-${check.turn_seq ?? ""}-${check.trigger}-${check.moment}-${check.outcome}`;
}

function Section({ title, id, children }: { title: string; id?: string; children: ReactNode }) {
  return (
    <section id={id} className="min-w-0 scroll-mt-4 rounded-xl border border-border/60 bg-card p-4">
      <h2 className="mb-3 text-xs font-medium uppercase tracking-wider text-muted-foreground">
        {title}
      </h2>
      {children}
    </section>
  );
}

const TONE_COLOR: Record<FlowTone, string> = {
  flow: "var(--primary)",
  good: "#10b981",
  warn: "#f59e0b",
  bad: "var(--destructive)",
  quiet: "var(--muted-foreground)",
};

type FlowNodeData = { key: FlowKey; tone: FlowTone; name: string; caption: string };
// The parts of the props recharts passes a custom Sankey node and band that are read here
// (recharts does not export its own NodeProps/LinkProps from the package root).
type NodeProps = {
  x: number;
  y: number;
  width: number;
  height: number;
  // A SankeyNode, carrying the fields of the node it was built from.
  payload: object;
};
type LinkProps = {
  sourceX: number;
  sourceY: number;
  sourceControlX: number;
  targetX: number;
  targetY: number;
  targetControlX: number;
  linkWidth: number;
  payload: { source: object; target: object };
};

/** How Hindsight followed the session, as a flow chart. */
function Pipeline({
  session,
  t,
  locale,
  onOpen,
  onJumpToTimeline,
}: {
  session: Session;
  t: Translate;
  locale: string;
  onOpen: (item: Opened) => void;
  onJumpToTimeline: () => void;
}) {
  const [hover, setHover] = useState<FlowKey | null>(null);
  const [selected, setSelected] = useState<(FlowNodeData & { value: number }) | null>(null);
  const [chartWidth, setChartWidth] = useState(0);
  const c = pipelineCounts(session);
  const flow = sessionFlow(c);
  const captions: Record<FlowKey, string> = {
    messages: t("flowHint.messages"),
    notMoment: t("flowHint.notMoment"),
    checked: t("flowHint.checked"),
    looked: t("flowHint.looked"),
    wrote: t("flowHint.wrote"),
    skipped: t("flowHint.skipped"),
    notChecked: t("flowHint.notChecked"),
    silent: t("flowHint.silent"),
    failed: t("flowHint.failed"),
    repeat: t("flowHint.repeat"),
    sent: t("flowHint.sent"),
    used: t("flowHint.used"),
    known: t("flowHint.known"),
    allClear: t("flowHint.allClear"),
    outdated: t("flowHint.outdated"),
    noAnswer: t("flowHint.noAnswer"),
  };
  const data = {
    nodes: flow.nodes.map(
      (n): FlowNodeData => ({ ...n, name: t(`flow.${n.key}`), caption: captions[n.key] })
    ),
    links: flow.links,
  };
  // Each stage needs room for its label chip, so the fullest column sets the height.
  const height = Math.max(240, busiestColumn(flow.nodes) * (CHIP_HEIGHT + NODE_PADDING) + 100);

  return (
    <>
      <Section title={t("pipelineTitle")}>
        {c.skippedTotal > 0 && (
          <details className="mb-2 text-xs text-muted-foreground">
            <summary className="cursor-pointer">
              {t("stageSkipped", { count: c.skippedTotal })}
            </summary>
            <SkippedList skipped={c.skipped} t={t} />
          </details>
        )}
        <WorkflowTotals counts={c} t={t} locale={locale} />
        {data.links.length === 0 ? (
          <p className="text-sm text-muted-foreground">{t("activityEmpty")}</p>
        ) : (
          // Narrower than 560px the chart scrolls inside its own frame, never the page.
          <div className="max-w-full overflow-x-auto">
            <div className="min-w-[560px]" style={{ height }}>
              <ResponsiveContainer
                width="100%"
                height="100%"
                onResize={(width) => setChartWidth(width)}
              >
                <Sankey
                  data={data}
                  align="left"
                  verticalAlign="top"
                  // Keep the data order: sessionFlow orders each column so bands don't cross.
                  sort={false}
                  nodeWidth={NODE_WIDTH}
                  nodePadding={NODE_PADDING}
                  margin={{ top: 20, right: 130, bottom: 20, left: 4 }}
                  node={(p: NodeProps) => (
                    <FlowNode
                      {...p}
                      hover={hover}
                      onHover={setHover}
                      onSelect={setSelected}
                      chartWidth={chartWidth}
                    />
                  )}
                  link={(p: LinkProps) => <FlowLink {...p} hover={hover} />}
                >
                  <Tooltip content={<FlowTooltip skipped={c.skipped} t={t} />} />
                </Sankey>
              </ResponsiveContainer>
            </div>
          </div>
        )}
      </Section>
      <NodeDialog
        node={selected}
        session={session}
        t={t}
        locale={locale}
        onClose={() => setSelected(null)}
        onOpen={(item) => {
          setSelected(null);
          onOpen(item);
        }}
        onJumpToTimeline={() => {
          setSelected(null);
          onJumpToTimeline();
        }}
      />
    </>
  );
}

function SkippedList({ skipped, t }: { skipped: PipelineCounts["skipped"]; t: Translate }) {
  return (
    <ul className="mt-1 max-w-xs space-y-0.5">
      {skipped.map((s) => (
        <li key={s.reason} className="flex justify-between gap-3">
          <span className="min-w-0 break-words">{s.reason || t("outcome.skipped")}</span>
          <span className="tabular-nums">{s.count}</span>
        </li>
      ))}
    </ul>
  );
}

const NODE_WIDTH = 10;
// A bar never thinner than this, so a tiny flow still has a bar its label attaches to.
const MIN_NODE_HEIGHT = 10;
const CHIP_HEIGHT = 30;
// At least a chip apart, so two chips on thin neighbouring bars never overlap.
const NODE_PADDING = CHIP_HEIGHT + 8;

/**
 * A stage: its bar, and a label chip just right of it (left of it when the chip would run
 * off the chart). The chip has a solid background and a border in the stage's color, so it
 * reads as attached to its bar even where it sits over the bands.
 */
function FlowNode({
  x,
  y,
  width,
  height,
  payload,
  hover,
  onHover,
  onSelect,
  chartWidth,
}: NodeProps & {
  hover: FlowKey | null;
  onHover: (key: FlowKey | null) => void;
  onSelect: (node: FlowNodeData & { value: number }) => void;
  chartWidth: number;
}) {
  const node = payload as FlowNodeData & { value: number };
  const color = TONE_COLOR[node.tone];
  const barHeight = Math.max(height, MIN_NODE_HEIGHT);
  const mid = y + height / 2;
  const count = node.value.toLocaleString();
  // ponytail: chip width estimated from the character count (no text measuring); an 11px
  // character is about 6.5px wide in the app's font.
  const chipWidth = Math.max(node.name.length, count.length) * 6.5 + 16;
  const right = x + width + 4;
  const chipX = chartWidth && right + chipWidth > chartWidth ? x - 4 - chipWidth : right;
  const dim = hover !== null && hover !== node.key;
  return (
    <g
      opacity={dim ? 0.5 : 1}
      role="button"
      tabIndex={0}
      aria-label={`${node.name} ${count}`}
      style={{ cursor: "pointer", outline: "none" }}
      onMouseEnter={() => onHover(node.key)}
      onMouseLeave={() => onHover(null)}
      onFocus={() => onHover(node.key)}
      onBlur={() => onHover(null)}
      onClick={() => onSelect(node)}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          onSelect(node);
        }
      }}
    >
      <rect x={x} y={mid - barHeight / 2} width={width} height={barHeight} fill={color} rx={2} />
      <rect
        x={chipX}
        y={mid - CHIP_HEIGHT / 2}
        width={chipWidth}
        height={CHIP_HEIGHT}
        rx={4}
        fill="var(--card)"
        stroke="var(--border)"
      />
      <rect
        x={chipX}
        y={mid - CHIP_HEIGHT / 2}
        width={3}
        height={CHIP_HEIGHT}
        rx={1}
        fill={color}
      />
      <text x={chipX + 9} y={mid - 3} fontSize={11} fill="var(--muted-foreground)">
        {node.name}
      </text>
      <text x={chipX + 9} y={mid + 10} fontSize={11} fontWeight={600} fill="var(--foreground)">
        {count}
      </text>
    </g>
  );
}

function FlowLink({
  sourceX,
  sourceY,
  sourceControlX,
  targetX,
  targetY,
  targetControlX,
  linkWidth,
  payload,
  hover,
}: LinkProps & { hover: FlowKey | null }) {
  const source = payload.source as FlowNodeData;
  const target = payload.target as FlowNodeData;
  const lit = hover === null || hover === source.key || hover === target.key;
  return (
    <path
      d={`M${sourceX},${sourceY} C${sourceControlX},${sourceY} ${targetControlX},${targetY} ${targetX},${targetY}`}
      fill="none"
      stroke={TONE_COLOR[target.tone]}
      strokeOpacity={hover === null ? 0.35 : lit ? 0.6 : 0.08}
      strokeWidth={Math.max(linkWidth, 1)}
    />
  );
}

// Which kept check records a stage of the chart holds.
const NODE_RECORDS: Partial<Record<FlowKey, (outcome: string) => boolean>> = {
  checked: () => true,
  looked: (o) => !o.startsWith("skipped") && !o.startsWith("not checked"),
  wrote: (o) => o === "thought" || o === "repeat",
  silent: (o) => o === "silent",
  failed: (o) => o === "error",
  skipped: (o) => o.startsWith("skipped"),
  notChecked: (o) => o.startsWith("not checked"),
  repeat: (o) => o === "repeat",
  sent: (o) => o === "thought",
};

// Which thoughts an answer stage holds.
const NODE_VERDICT: Partial<Record<FlowKey, string | null>> = {
  used: "used",
  known: "known",
  allClear: "all_clear",
  outdated: "outdated",
  noAnswer: null,
};

/** What one stage of the chart holds: its kept checks, its thoughts, or why there is no list. */
function NodeDialog({
  node,
  session,
  t,
  locale,
  onClose,
  onOpen,
  onJumpToTimeline,
}: {
  node: (FlowNodeData & { value: number }) | null;
  session: Session;
  t: Translate;
  locale: string;
  onClose: () => void;
  onOpen: (item: Opened) => void;
  onJumpToTimeline: () => void;
}) {
  let body: ReactNode = null;
  if (node) {
    const match = NODE_RECORDS[node.key];
    if (node.key === "wrote" || node.key === "repeat") {
      // What was written is thoughts: the ones sent (in the notes) and the ones held back as
      // repeats (kept on their check), newest first.
      const held = (session.recent_moments ?? []).filter((c) => c.outcome === "repeat");
      const rows: Array<{ at: string; node: ReactNode }> = [
        ...(node.key === "wrote"
          ? session.thoughts.map((n) => ({
              at: n.created_at,
              node: <NoteRow note={n} t={t} onOpen={onOpen} />,
            }))
          : []),
        ...held.map((c) => ({
          at: c.at,
          node: <HeldRow check={c} t={t} locale={locale} onOpen={onOpen} />,
        })),
      ].sort((a, b) => Date.parse(b.at) - Date.parse(a.at));
      body =
        rows.length === 0 ? (
          <p className="text-sm text-muted-foreground">{t("activityEmpty")}</p>
        ) : (
          <ul className="min-w-0 space-y-1.5 overflow-y-auto pr-1">
            {rows.map((r, i) => (
              <li key={i}>{r.node}</li>
            ))}
          </ul>
        );
    } else if (node.key === "sent" || node.key in NODE_VERDICT) {
      // What went to the agent is a thought: list the thoughts, not the moments behind them.
      const verdict = NODE_VERDICT[node.key];
      const notes = session.thoughts
        .filter((n) => node.key === "sent" || (n.feedback?.verdict ?? null) === verdict)
        .reverse();
      body =
        notes.length === 0 ? (
          <p className="text-sm text-muted-foreground">{t("activityEmpty")}</p>
        ) : (
          <ul className="min-w-0 space-y-1.5 overflow-y-auto pr-1">
            {notes.map((n) => (
              <li key={n.seq}>
                <NoteRow note={n} t={t} onOpen={onOpen} />
              </li>
            ))}
          </ul>
        );
    } else if (match) {
      const byNumber = new Map(session.thoughts.map((n) => [n.number, n]));
      const records = (session.recent_moments ?? []).filter((c) => match(c.outcome)).reverse();
      body = (
        <>
          <p className="text-xs text-muted-foreground">
            {t("nodeRecords", { shown: records.length, total: node.value })}
          </p>
          {records.length === 0 ? (
            <p className="text-sm text-muted-foreground">{t("activityEmpty")}</p>
          ) : (
            <ul className="min-w-0 space-y-1 overflow-y-auto pr-1">
              {records.map((c) => (
                <li key={checkKey(c)}>
                  <MomentRow check={c} thoughts={byNumber} t={t} locale={locale} onOpen={onOpen} />
                </li>
              ))}
            </ul>
          )}
        </>
      );
    } else {
      body = (
        <>
          <p className="text-sm text-muted-foreground">{t("nodeMessages")}</p>
          <div>
            <Button variant="outline" size="sm" onClick={onJumpToTimeline}>
              {t("jumpTimeline")}
            </Button>
          </div>
        </>
      );
    }
  }
  return (
    <Dialog open={!!node} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="flex max-h-[85dvh] w-[calc(100vw-1rem)] flex-col gap-3 overflow-hidden p-4 sm:max-w-2xl sm:p-6">
        <DialogHeader>
          <DialogTitle>
            {node?.name} · {node?.value.toLocaleString()}
          </DialogTitle>
          <DialogDescription>{node?.caption}</DialogDescription>
        </DialogHeader>
        {body}
      </DialogContent>
    </Dialog>
  );
}

function FlowTooltip({
  active,
  payload,
  skipped,
  t,
}: Partial<TooltipContentProps<number, string>> & {
  skipped: PipelineCounts["skipped"];
  t: Translate;
}) {
  const entry = payload?.[0];
  if (!active || !entry) return null;
  // A node's tooltip carries the node; a band's carries its source and target nodes.
  const item = (entry.payload as { payload?: unknown })?.payload ?? entry.payload;
  const node = item as Partial<FlowNodeData> & {
    value?: number;
    source?: FlowNodeData;
    target?: FlowNodeData;
  };
  return (
    <div className="max-w-xs rounded-lg border border-border/60 bg-popover/95 px-3 py-2 text-xs shadow-md backdrop-blur-sm">
      {node.key ? (
        <>
          <div className="font-medium text-foreground">
            {node.name} · {node.value?.toLocaleString()}
          </div>
          <div className="mt-0.5 text-muted-foreground">{node.caption}</div>
          {node.key === "skipped" && <SkippedList skipped={skipped} t={t} />}
        </>
      ) : (
        <div className="font-medium text-foreground">
          {node.source?.name} → {node.target?.name}: {entry.value?.toLocaleString()}
        </div>
      )}
    </div>
  );
}

/** What a click on the timeline opens in the dialog. */
const STOP_STYLE: Record<StopTone, string> = {
  done: "border-primary/50 bg-primary/10 text-primary",
  good: "border-emerald-500/50 bg-emerald-500/10 text-emerald-600 dark:text-emerald-400",
  muted: "border-muted-foreground/40 bg-muted text-foreground",
  warn: "border-amber-500/50 bg-amber-500/10 text-amber-700 dark:text-amber-400",
  bad: "border-red-500/50 bg-red-500/10 text-red-600 dark:text-red-400",
};

/** The workflow with the whole session's numbers: how many moments got through each stage (and
 *  what share of all moments that is), and how many left it by each way out. */
function WorkflowTotals({
  counts,
  t,
  locale,
}: {
  counts: PipelineCounts;
  t: Translate;
  locale: string;
}) {
  const totals = workflowTotals(counts);
  const moments = totals[0].count;
  if (moments === 0) return null;
  const n = (v: number) => v.toLocaleString(locale);
  return (
    <div className="mb-4 max-w-full overflow-x-auto">
      <ol className="flex min-w-[560px] items-start">
        {totals.map(({ stage, count, exits }, i) => (
          <li key={stage} className="flex min-w-0 flex-1 items-start">
            {i > 0 && <span className="mt-6 h-0.5 w-4 shrink-0 bg-primary/40" />}
            <div className="min-w-0 flex-1">
              <div className="rounded-lg border border-primary/40 bg-primary/5 px-2.5 py-1.5">
                <div className="truncate text-[11px] text-muted-foreground">
                  {cycleStageName(t, stage)}
                </div>
                <div className="flex items-baseline gap-1.5">
                  <span className="text-lg font-semibold tabular-nums">{n(count)}</span>
                  {i > 0 && (
                    <span className="text-[10px] tabular-nums text-muted-foreground">
                      {Math.round((count / moments) * 100)}%
                    </span>
                  )}
                </div>
              </div>
              {exits.length > 0 && (
                <ul className="mt-1 space-y-px text-[10px] leading-tight text-muted-foreground">
                  {exits.map((x) => (
                    <li
                      key={x.key}
                      className={cn("flex justify-between gap-2", x.count === 0 && "opacity-50")}
                    >
                      <span className="truncate">↳ {t(`flow.${x.key}`)}</span>
                      <span className="tabular-nums">{n(x.count)}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </li>
        ))}
      </ol>
    </div>
  );
}

function cycleStageName(t: Translate, stage: CycleStage) {
  return stage === "seen"
    ? t("flow.checked")
    : stage === "checked"
      ? t("flow.looked")
      : stage === "verdict"
        ? t("cycleAnswer")
        : t(`flow.${stage}`);
}

/** One check on the whole workflow: every stage a moment can go through, lit up to the one this
 *  check reached and marked where it stopped (and how), then what it judged and when. */
function CycleCard({
  check,
  note,
  t,
  locale,
  onOpen,
}: {
  check: SessionMomentRecord;
  note: SessionThoughtLog | undefined;
  t: Translate;
  locale: string;
  onOpen: (item: Opened) => void;
}) {
  const end = cycleOf(check, note);
  const reached = CYCLE_STAGES.indexOf(end.stage);
  const reason = checkSummary(check).reason;
  return (
    <div className="min-w-0 space-y-4">
      {/* The thought itself (or, when there is none, why), opening the thought's own dialog: its
          story, and the conversation around it. */}
      <button
        type="button"
        onClick={() => onOpen(note ? { kind: "thought", note } : { kind: "moment", check })}
        className="block w-full rounded-lg border border-border/60 bg-muted/30 p-3 text-left transition-colors hover:bg-muted/60"
      >
        {note ? (
          <>
            <div className="mb-1.5 flex flex-wrap items-center gap-2 text-sm font-semibold">
              <Sparkle className="h-4 w-4 text-primary" aria-hidden />
              {t("thoughtTitle", { number: note.number })}
              <VerdictBadge note={note} t={t} />
            </div>
            <p className="whitespace-pre-wrap break-words text-sm">{note.text}</p>
          </>
        ) : (
          <p className="text-sm font-medium">{cycleSentence(t, check, reason)}</p>
        )}
        <span className="mt-2 block text-xs text-primary">{t("cycleOpen")}</span>
      </button>
      {/* The workflow: each stage, lit when this check got through it. */}
      <div className="max-w-full overflow-x-auto">
        <ol className="flex min-w-[560px] items-start">
          {CYCLE_STAGES.map((stage, i) => {
            const passed = i < reached || (i === reached && end.exit === null);
            const stopped = i === reached && end.exit !== null;
            // A sent thought the agent has not answered yet waits at the last stage.
            const waiting = stage === "verdict" && end.stage === "sent" && end.exit === null;
            const label = stopped
              ? t(`flow.${end.exit!}`)
              : waiting
                ? t("flow.noAnswer")
                : cycleStageName(t, stage);
            return (
              <li key={stage} className="flex min-w-0 flex-1 items-start">
                {i > 0 && (
                  <span
                    className={cn(
                      "mt-4 h-0.5 w-4 shrink-0",
                      i <= reached ? "bg-primary/60" : "border-t border-dashed border-border"
                    )}
                  />
                )}
                <div className="min-w-0 flex-1">
                  <div
                    className={cn(
                      "flex min-h-8 items-center gap-1.5 rounded-lg border px-2 py-1.5 text-xs font-medium",
                      passed
                        ? STOP_STYLE[i === reached ? end.tone : "done"]
                        : stopped
                          ? cn(
                              STOP_STYLE[end.tone],
                              "shadow-sm ring-2 ring-border ring-offset-1 ring-offset-card"
                            )
                          : "border-dashed border-border text-muted-foreground/70"
                    )}
                  >
                    {passed ? (
                      <Check className="h-3 w-3 shrink-0" aria-hidden />
                    ) : stopped ? (
                      <CircleStop className="h-3 w-3 shrink-0" aria-hidden />
                    ) : null}
                    <span className="min-w-0 break-words">{label}</span>
                  </div>
                  {stopped && stage !== "verdict" && (
                    <div className="mt-1 text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
                      {t("cycleStopped")}
                    </div>
                  )}
                  {/* The ways out of this stage, so the whole workflow reads on one line. */}
                  {STAGE_EXITS[stage].length > 0 && (
                    <div className="mt-1 text-[10px] leading-tight text-muted-foreground/70">
                      {STAGE_EXITS[stage]
                        .filter((x) => !(stopped && x === end.exit))
                        .map((x) => t(`flow.${x}`))
                        .join(" · ")}
                    </div>
                  )}
                </div>
              </li>
            );
          })}
        </ol>
      </div>

      <div className="flex flex-wrap gap-x-3 gap-y-0.5 font-mono text-[11px] text-muted-foreground">
        <span>{new Date(check.seen_at ?? check.at).toLocaleString(locale)}</span>
        {check.ms != null && <span>{seconds(check.ms)}</span>}
        {check.turn_seq != null && <span>#{check.turn_seq}</span>}
      </div>
    </div>
  );
}

// How a check ended, in the order the filters list them.
const OUTCOME_ORDER: Outcome[] = ["thought", "silent", "repeat", "skipped", "notChecked", "error"];

/** A check's mark on the trace: only how it ended (the step it marks already shows what it was). */
function outcomePill(t: Translate, head: Outcome, number: number | null | undefined) {
  if (head === "thought") return t("pillNote", { number: number ?? "?" });
  return t(`flow.${head === "error" ? "failed" : head}`);
}

/** What Hindsight did with one moment, in one sentence. */
function cycleSentence(t: Translate, check: SessionMomentRecord, reason: string | null) {
  const head = outcomeHead(check.outcome) ?? "silent";
  const what = t(check.trigger === "request" ? "cycleWhat.request" : "cycleWhat.work");
  const said = t(`cycleSays.${head}`, {
    what,
    reason: reason ?? "",
    number: check.thought_number ?? "?",
  });
  return check.ms != null ? `${said} (${seconds(check.ms)})` : said;
}

/**
 * Hindsight's checks on the session's own trace: the steps it checked (moments) stand out with how
 * the check ended, the rest fade (or are left out), and picking a moment shows its check on the
 * whole workflow. Replaced the side-by-side lanes, which spread one check over many rows, and then
 * a list of checks that could not show where in the session each one happened.
 */
function Cycles({
  session,
  trace,
  t,
  locale,
  onOpen,
}: {
  session: Session;
  /** The trace tab's own list and loader, so both tabs read the same turns. */
  trace: Omit<
    Parameters<typeof SessionTrace>[0],
    "marks" | "marksOnly" | "detail" | "t" | "locale"
  >;
  t: Translate;
  locale: string;
  onOpen: (item: Opened) => void;
}) {
  const checks = useMemo(() => [...(session.recent_moments ?? [])].reverse(), [session]);
  const [hidden, setHidden] = useState<Set<Outcome>>(() => new Set());
  const [only, setOnly] = useState(false);
  const present = OUTCOME_ORDER.filter((o) => checks.some((c) => outcomeHead(c.outcome) === o));
  const shown = checks.filter((c) => {
    const head = outcomeHead(c.outcome);
    return c.turn_seq != null && !(head && hidden.has(head));
  });
  const marks = new Map<number, TraceMark[]>();
  for (const c of shown) {
    const head = outcomeHead(c.outcome);
    const list = marks.get(c.turn_seq!) ?? [];
    list.push({
      key: checkKey(c),
      dot: head ? OUTCOME_COLOR[head] : "bg-muted-foreground/40",
      label: head ? outcomePill(t, head, c.thought_number) : c.outcome,
    });
    marks.set(c.turn_seq!, list);
  }
  const noteOf = (c: SessionMomentRecord) =>
    c.thought_number != null
      ? session.thoughts.find((n) => n.number === c.thought_number)
      : undefined;
  const flip = (k: Outcome) =>
    setHidden((s) => {
      const next = new Set(s);
      if (next.has(k)) next.delete(k);
      else next.add(k);
      return next;
    });

  return (
    <Section title={t("cycleTitle")} id="session-cycles">
      <p className="mb-3 text-xs text-muted-foreground">{t("cycleHint")}</p>
      <div className="mb-3 flex flex-wrap items-center gap-1.5">
        {([false, true] as const).map((v) => (
          <button
            key={String(v)}
            type="button"
            onClick={() => setOnly(v)}
            className={cn(
              "rounded-full border px-2.5 py-0.5 text-xs",
              only === v
                ? "border-primary/40 bg-primary/10 font-medium text-primary"
                : "border-border text-muted-foreground hover:text-foreground"
            )}
          >
            {v ? t("cycleMomentsOnly") : t("cycleAllSteps")}
          </button>
        ))}
        <span className="mx-1 h-4 w-px bg-border" />
        {present.map((k) => (
          <button
            key={k}
            type="button"
            aria-pressed={!hidden.has(k)}
            onClick={() => flip(k)}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs",
              !hidden.has(k)
                ? "border-border bg-muted font-medium text-foreground"
                : "border-dashed border-border text-muted-foreground line-through"
            )}
          >
            <span className={cn("h-1.5 w-1.5 rounded-full", OUTCOME_COLOR[k])} />
            {k === "thought" ? t("flow.sent") : outcomePill(t, k, null)}
          </button>
        ))}
      </div>
      <SessionTrace
        {...trace}
        focusSeq={trace.focusSeq ?? shown[0]?.turn_seq ?? null}
        marks={marks}
        marksOnly={only}
        t={t}
        locale={locale}
        detail={({ group, step }) => {
          const seqs = step ? [step.seq, step.outputSeq] : [group.prompt?.seq];
          const here = shown.filter((c) => seqs.includes(c.turn_seq ?? undefined));
          if (here.length === 0)
            return (
              <p className="clear-both py-6 text-center text-xs text-muted-foreground">
                {t("cycleNotMoment")}
              </p>
            );
          return (
            <div className="clear-both space-y-6">
              {here.map((c) => (
                <CycleCard
                  key={checkKey(c)}
                  check={c}
                  note={noteOf(c)}
                  t={t}
                  locale={locale}
                  onOpen={onOpen}
                />
              ))}
            </div>
          );
        }}
      />
    </Section>
  );
}

type Opened =
  | { kind: "turn"; turn: SessionTurn }
  | { kind: "moment"; check: SessionMomentRecord }
  | { kind: "thought"; note: SessionThoughtLog };

function timeOf(iso: string, locale: string) {
  return new Date(iso).toLocaleTimeString(locale, {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

const ROW_BUTTON =
  "block w-full min-w-0 text-left focus:outline-none focus-visible:ring-2 focus-visible:ring-primary/50";

/** The tools an agent turn called, one compact chip each: the tool and what it acts on. */
function ToolChips({
  calls,
}: {
  calls: Extract<SessionTurn, { role: "assistant" }>["tool_calls"];
}) {
  if (!calls?.length) return null;
  return (
    <div className="mt-1 flex flex-wrap gap-1">
      {calls.map((call) => {
        const chip = toolChip(call);
        return (
          <span
            key={call.id}
            className="inline-flex min-w-0 max-w-full items-center gap-1 rounded border border-border/60 bg-background px-1.5 py-0.5 text-xs"
          >
            <Wrench className="h-3 w-3 shrink-0 text-muted-foreground" />
            <span className="max-w-[40%] shrink-0 truncate font-medium">{chip.tool}</span>
            {chip.target && (
              <span className="min-w-0 truncate font-mono text-muted-foreground">
                {chip.target}
              </span>
            )}
          </span>
        );
      })}
    </div>
  );
}

/** A tool's output, the first OUTPUT_CAP characters until "show all"; a failure in red. */
function ToolOutput({ text, error, t }: { text: string; error: boolean; t: Translate }) {
  const [all, setAll] = useState(false);
  const long = text.length > OUTPUT_CAP;
  return (
    <div className="mt-1 min-w-0">
      <pre
        className={cn(
          "max-h-96 overflow-auto whitespace-pre-wrap break-words rounded p-2 font-mono text-xs",
          error ? "bg-red-500/10 text-red-700 dark:text-red-400" : "bg-muted/50"
        )}
      >
        {text ? (long && !all ? `${text.slice(0, OUTPUT_CAP)}…` : text) : t("noOutput")}
      </pre>
      {long && !all && (
        <button
          type="button"
          onClick={() => setAll(true)}
          className="mt-1 text-xs text-primary hover:underline"
        >
          {t("showAll", { count: text.length })}
        </button>
      )}
    </div>
  );
}

const OUTCOME_ICON: Record<Outcome, typeof Sparkle> = {
  thought: Sparkle,
  silent: Minus,
  repeat: Repeat,
  skipped: SkipForward,
  notChecked: Ban,
  error: AlertTriangle,
};

const OUTCOME_TEXT: Record<Outcome, string> = {
  thought: "text-primary",
  silent: "text-muted-foreground",
  repeat: "text-amber-500",
  skipped: "text-muted-foreground/60",
  notChecked: "text-muted-foreground/60",
  error: "text-red-500",
};

function OutcomeIcon({ outcome }: { outcome: string }) {
  const head = outcomeHead(outcome);
  const Icon = head ? OUTCOME_ICON[head] : Minus;
  return <Icon className={cn("h-3.5 w-3.5 shrink-0", head && OUTCOME_TEXT[head])} />;
}

const VERDICT_STYLE = {
  used: "bg-emerald-500/10 text-emerald-700 dark:text-emerald-400",
  known: "bg-sky-500/10 text-sky-700 dark:text-sky-400",
  all_clear: "bg-muted text-muted-foreground",
  outdated: "bg-amber-500/10 text-amber-700 dark:text-amber-400",
} as const;

function verdictLabel(t: Translate, verdict: string | undefined) {
  return verdict === "used"
    ? t("noteUsed")
    : verdict === "known"
      ? t("noteKnown")
      : verdict === "all_clear"
        ? t("noteAllClear")
        : verdict === "outdated"
          ? t("noteOutdated")
          : t("noteNoAnswer");
}

function VerdictBadge({ note, t }: { note: SessionThoughtLog; t: Translate }) {
  const verdict = note.feedback?.verdict;
  return (
    <span
      className={cn(
        "inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium",
        verdict ? VERDICT_STYLE[verdict] : "bg-muted text-muted-foreground"
      )}
    >
      {verdict === "used" && <CheckCheck className="h-3 w-3" />}
      {verdictLabel(t, verdict)}
    </span>
  );
}

// The agent's answer as a dot colour, in the dialog.
const VERDICT_DOT: Record<string, string> = {
  used: "bg-emerald-500",
  known: "bg-sky-500",
  all_clear: "bg-muted-foreground/50",
  outdated: "bg-amber-500",
};

function NoteRow({
  note,
  t,
  onOpen,
}: {
  note: SessionThoughtLog;
  t: Translate;
  onOpen: (item: Opened) => void;
}) {
  return (
    <button
      type="button"
      onClick={() => onOpen({ kind: "thought", note })}
      className={cn(
        ROW_BUTTON,
        "rounded-lg border border-primary/30 bg-primary/[0.04] px-3 py-2 hover:border-primary/60"
      )}
    >
      <div className="flex items-center gap-2">
        <Sparkle className="h-3.5 w-3.5 shrink-0 text-primary" />
        <span className="min-w-0 flex-1 truncate text-xs font-semibold text-primary">
          {t("thoughtTitle", { number: note.number })}
        </span>
        <VerdictBadge note={note} t={t} />
      </div>
      <div className="mt-1 line-clamp-2 break-words text-sm">{note.text}</div>
    </button>
  );
}

/** One moment in a list: what kind it was, what it was in words (a tool call reads as its tool and
 *  target, not as the watcher's raw line), how its check ended and when. */
function MomentRow({
  check,
  thoughts,
  t,
  locale,
  onOpen,
}: {
  check: SessionMomentRecord;
  thoughts?: Map<number, SessionThoughtLog>;
  t: Translate;
  locale: string;
  onOpen: (item: Opened) => void;
}) {
  const line = readableMoment(check.moment);
  const head = outcomeHead(check.outcome);
  // The thought the moment wrote, shown in the list: sent (its text) or held back (what it would have said).
  const wrote =
    check.thought_number != null ? thoughts?.get(check.thought_number)?.text : check.thought;
  return (
    <button
      type="button"
      onClick={() => onOpen({ kind: "moment", check })}
      className={cn(
        ROW_BUTTON,
        "grid grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-x-3 rounded-md border border-border/40 px-3 py-2 hover:bg-muted/40"
      )}
    >
      <OutcomeIcon outcome={check.outcome} />
      <span className="min-w-0">
        <span className="block truncate text-xs text-muted-foreground">
          {triggerLabel(t, check.trigger)}
          {check.trigger !== "request" && check.steps != null && (
            <> · {t("momentSteps", { count: check.steps })}</>
          )}
          {line.tool && <span className="font-mono"> · {line.tool}</span>}
        </span>
        <span className="block truncate text-sm">{line.text || check.moment}</span>
        {wrote && (
          <span
            className={cn(
              "mt-0.5 flex min-w-0 items-center gap-1 text-xs",
              check.thought_number != null ? "text-primary" : "italic text-muted-foreground"
            )}
          >
            <Sparkle className="h-3 w-3 shrink-0" />
            <span className="truncate">{wrote}</span>
          </span>
        )}
      </span>
      <span className="text-right text-xs tabular-nums text-muted-foreground">
        <span className="block">{head ? t(`outcome.${head}`) : check.outcome}</span>
        <span className="block">{timeOf(check.at, locale)}</span>
      </span>
    </button>
  );
}

/** A thought Hindsight wrote but held back as a repeat: its words (kept on the check since
 *  2026-12-09; older ones were not kept) and why it was not sent. Opens its moment. */
function HeldRow({
  check,
  t,
  locale,
  onOpen,
}: {
  check: SessionMomentRecord;
  t: Translate;
  locale: string;
  onOpen: (item: Opened) => void;
}) {
  return (
    <button
      type="button"
      onClick={() => onOpen({ kind: "moment", check })}
      className={cn(
        ROW_BUTTON,
        "rounded-lg border border-dashed border-border px-3 py-2 hover:bg-muted/40"
      )}
    >
      <div className="flex items-center gap-2">
        <OutcomeIcon outcome={check.outcome} />
        <span className="min-w-0 flex-1 truncate text-xs font-semibold text-muted-foreground">
          {t("heldBack")}
          {check.repeat_reason && (
            <> · {t(`repeatShort.${check.repeat_reason}`, { number: check.repeat_of ?? "?" })}</>
          )}
        </span>
        <span className="shrink-0 text-xs tabular-nums text-muted-foreground">
          {timeOf(check.at, locale)}
        </span>
      </div>
      <div
        className={cn(
          "mt-1 line-clamp-2 break-words text-sm",
          !check.thought && "italic text-muted-foreground"
        )}
      >
        {check.thought || t("heldBackNotKept")}
      </div>
    </button>
  );
}

/** A dialog section, titled the way the memory and document dialogs title theirs. */
function DialogSection({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="min-w-0">
      <div className="mb-2 text-xs font-bold uppercase text-muted-foreground">{title}</div>
      <div className="space-y-1.5 text-sm">{children}</div>
    </section>
  );
}

/** The details of one timeline item. A check that wrote a thought links to that thought. */
function ItemDialog({
  sessionId,
  opened,
  notes,
  moments,
  t,
  locale,
  onOpen,
  onClose,
  onOpenDocument,
}: {
  sessionId: string;
  opened: Opened | null;
  notes: SessionThoughtLog[];
  moments: SessionMomentRecord[];
  t: Translate;
  locale: string;
  onOpen: (item: Opened) => void;
  onClose: () => void;
  onOpenDocument: (id: string) => void;
}) {
  let body: ReactNode = null;
  if (opened?.kind === "turn") {
    const { turn } = opened;
    body = (
      <>
        <DialogHeader>
          <DialogTitle>{roleLabel(t, turn.role)}</DialogTitle>
          <DialogDescription>
            #{turn.seq} · {new Date(turn.at).toLocaleString(locale)}
          </DialogDescription>
        </DialogHeader>
        {turn.role === "tool" ? (
          <ToolOutput text={turn.content} error={!!turn.is_error} t={t} />
        ) : (
          <div className="max-h-[60dvh] overflow-auto whitespace-pre-wrap break-words text-sm">
            {turn.content}
          </div>
        )}
        {turn.role === "assistant" && <ToolChips calls={turn.tool_calls} />}
      </>
    );
  } else if (opened) {
    // A thought is written by one moment: it opens that moment, on its Thought tab. A moment older
    // than the kept records is rebuilt from what the thought itself says about it.
    const check =
      opened.kind === "moment"
        ? opened.check
        : (moments.find((c) => c.thought_number === opened.note.number) ??
          momentOfThought(opened.note));
    const thought =
      check.thought_number != null
        ? notes.find((n) => n.number === check.thought_number)
        : undefined;
    body = (
      <MomentView
        key={checkKey(check)}
        sessionId={sessionId}
        check={check}
        thought={thought}
        notes={notes}
        t={t}
        locale={locale}
        onOpen={onOpen}
        onOpenDocument={onOpenDocument}
      />
    );
  }
  return (
    <Dialog open={!!opened} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[90dvh] w-[calc(100vw-1rem)] gap-3 overflow-y-auto p-4 sm:max-w-5xl sm:p-6">
        {body}
      </DialogContent>
    </Dialog>
  );
}

function roleLabel(t: Translate, role: string) {
  return role === "user" ? t("roleUser") : role === "tool" ? t("toolOutput") : t("roleAgent");
}

type MomentTurns = { turns: SessionTurn[]; failed: boolean };
// The most turns a moment's dialog reads back from the turn that made it.
const MOMENT_TURNS_MAX = 60;
const NO_MOMENT: MomentTurns = { turns: [], failed: false };

/**
 * The turns around a moment, oldest first, read by seq: MOMENT_BEFORE turns before the turn
 * that made it and MOMENT_AFTER after. It replaced a read by time (the transcript up to two
 * minutes after the thought, then a guess at which line was the moment), which picked the
 * wrong line when turns arrived in bursts. Records from before `turn_seq` was kept read
 * nothing: the dialog shows the moment's text alone.
 */
function useMomentTurns(
  sessionId: string,
  turnSeq: number | null | undefined,
  fromSeq?: number | null
) {
  const { currentBank } = useBank();
  const [data, setData] = useState<MomentTurns | null>(null);
  useEffect(() => {
    if (!currentBank || turnSeq == null) return;
    let live = true;
    // The whole batch (from its first turn) and a few turns around it, capped for a long batch.
    const from = Math.max(
      1,
      turnSeq - MOMENT_TURNS_MAX,
      Math.min(fromSeq ?? turnSeq, turnSeq - MOMENT_BEFORE)
    );
    client
      .getSessionTurns(currentBank, sessionId, {
        fromSeq: from,
        toSeq: turnSeq + MOMENT_AFTER,
        limit: turnSeq + MOMENT_AFTER - from + 1,
      })
      .then(
        (page) => live && setData({ turns: page.items, failed: false }),
        () => live && setData({ turns: [], failed: true })
      );
    return () => {
      live = false;
    };
  }, [currentBank, sessionId, turnSeq, fromSeq]);
  return turnSeq == null ? NO_MOMENT : data;
}

/** One turn inside a dialog, in the page's bubble style. */
function Bubble({
  turn,
  t,
  locale,
  marked,
  dim,
}: {
  turn: SessionTurn;
  t: Translate;
  locale: string;
  marked?: string | null;
  dim?: boolean;
}) {
  return (
    <div
      className={cn(
        "min-w-0 rounded-lg px-3 py-2",
        turn.role === "user" ? "bg-orange-500/10" : turn.role === "tool" ? "" : "bg-muted/40",
        marked && "border-l-4 border-primary bg-primary/10",
        dim && "opacity-60"
      )}
    >
      <div className="flex flex-wrap gap-x-2 text-xs text-muted-foreground">
        <span>{roleLabel(t, turn.role)}</span>
        <span className="tabular-nums">{timeOf(turn.at, locale)}</span>
        {marked && <span className="font-medium text-primary">{marked}</span>}
      </div>
      {turn.content && (
        <div
          className={cn(
            "line-clamp-3 break-words",
            turn.role === "tool" ? "font-mono text-xs" : "text-sm",
            turn.role === "tool" &&
              (turn.is_error ? "text-red-600 dark:text-red-400" : "text-muted-foreground")
          )}
        >
          {turn.content}
        </div>
      )}
      {turn.role === "assistant" && <ToolChips calls={turn.tool_calls} />}
    </div>
  );
}

/** Every turn of the moment, from its first (a batch of work spans several) to the one that made
 *  it, which is marked; before batches were recorded, that turn and the two before it. */
function MomentBox({
  win,
  moment,
  fromSeq,
  fallback,
  t,
  locale,
}: {
  win: MomentTurns | null;
  moment: SessionTurn | null;
  fromSeq?: number | null;
  fallback: string;
  t: Translate;
  locale: string;
}) {
  if (!win) return <Spinner size="sm" />;
  if (!moment) {
    return (
      <p className={cn("text-sm", !fallback && "text-muted-foreground")}>
        {fallback || t("contextUnavailable")}
      </p>
    );
  }
  const first = fromSeq ?? moment.seq - 2;
  return (
    <div className="max-h-[45dvh] space-y-1.5 overflow-y-auto pr-1">
      {win.turns
        .filter((x) => x.seq >= first && x.seq <= moment.seq)
        .map((turn) => (
          <Bubble
            key={turn.seq}
            turn={turn}
            t={t}
            locale={locale}
            marked={turn.seq === moment.seq ? t("theMoment") : null}
          />
        ))}
    </div>
  );
}

/** The turns around the moment in the session's own trace: the moment, and the turn the thought
 *  arrived before, marked on it. It replaced a list of chat bubbles, so the dialog reads the
 *  conversation the way the Trace tab does (steps, tools, timings). */
function ConversationTab({
  win,
  moment,
  fromSeq,
  arrives,
  t,
  locale,
}: {
  win: MomentTurns | null;
  moment: SessionTurn | null;
  fromSeq?: number | null;
  arrives?: number | null;
  t: Translate;
  locale: string;
}) {
  if (!win) return <Spinner size="sm" />;
  if (win.failed || !win.turns.length)
    return <p className="text-sm text-muted-foreground">{t("contextUnavailable")}</p>;
  const marks = new Map<number, TraceMark[]>();
  // A batch of work spans several turns: where it starts is marked too, and where it closes.
  if (moment && fromSeq != null && fromSeq < moment.seq)
    marks.set(fromSeq, [{ key: "starts", dot: "bg-primary/50", label: t("momentStarts") }]);
  if (moment) marks.set(moment.seq, [{ key: "moment", dot: "bg-primary", label: t("theMoment") }]);
  if (arrives != null)
    marks.set(arrives, [
      ...(marks.get(arrives) ?? []),
      { key: "arrives", dot: "bg-amber-500", label: t("thoughtArrives") },
    ]);
  return (
    <SessionTrace
      turns={win.turns}
      focusSeq={moment?.seq ?? null}
      marks={marks}
      canLoadOlder={false}
      canLoadNewer={false}
      loading={null}
      onLoad={() => {}}
      request=""
      running={false}
      t={t}
      locale={locale}
    />
  );
}

function momentSentence(t: Translate, kind: string, text: string | null) {
  return t(`sumMoment.${kind as "request"}`, { text: text ?? "none" });
}

/** A moment the kept records no longer hold, rebuilt from its thought (which keeps its moment). */
function momentOfThought(note: SessionThoughtLog): SessionMomentRecord {
  return {
    at: note.created_at,
    trigger: note.trigger,
    moment: note.moment ?? "",
    outcome: "thought",
    turn_seq: note.turn_seq ?? null,
    from_seq: note.from_seq ?? null,
    thought_number: note.number,
  };
}

/** Everything the server kept about how the thought was made, as it kept it: the question reflect
 *  was asked, the context it was given, each step with its raw detail, and the answer it wrote. */
function FullTrace({ trace, t }: { trace: NonNullable<SessionThoughtLog["trace"]>; t: Translate }) {
  const block = (label: string, text: string) => (
    <div className="space-y-1">
      <p className="text-xs text-muted-foreground">{label}</p>
      <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-muted/50 px-3 py-2 font-mono text-xs">
        {text}
      </pre>
    </div>
  );
  return (
    <details className="group pt-1">
      <summary className="flex cursor-pointer list-none items-center gap-1.5 text-muted-foreground hover:text-foreground">
        <ChevronRight className="h-3.5 w-3.5 transition-transform group-open:rotate-90" />
        {t("dialogFullTrace")}
        <span className="text-xs tabular-nums">· {seconds(trace.reflect_ms)}</span>
      </summary>
      <div className="mt-3 space-y-3">
        {trace.question && block(t("dialogTraceQuestion"), trace.question)}
        {trace.context && block(t("dialogTraceContext"), trace.context)}
        {trace.steps.length > 0 && (
          <div className="space-y-1">
            <p className="text-xs text-muted-foreground">{t("dialogTraceSteps")}</p>
            <ol className="space-y-1 rounded-lg bg-muted/50 px-3 py-2 font-mono text-xs">
              {trace.steps.map((st, i) => (
                <li key={i} className="flex gap-3">
                  <span className="shrink-0 text-muted-foreground">{st.kind}</span>
                  <span className="min-w-0 flex-1 break-words">{st.detail}</span>
                  <span className="shrink-0 tabular-nums text-muted-foreground">
                    {seconds(st.ms)}
                  </span>
                </li>
              ))}
            </ol>
          </div>
        )}
        {trace.answer && block(t("dialogTraceAnswer"), trace.answer)}
      </div>
    </details>
  );
}

/**
 * One moment and everything about it, read top to bottom on one page: what Hindsight said (or would
 * have said), what the agent did with it, why it spoke up, how it got there, and the conversation
 * around it. It was three tabs that opened on the conversation, with the thought itself on the second
 * (2026-12-21); before that, a thought and its moment were two dialogs (2026-12-09).
 */
function MomentView({
  sessionId,
  check,
  thought,
  notes,
  t,
  locale,
  onOpen,
  onOpenDocument,
}: {
  sessionId: string;
  check: SessionMomentRecord;
  thought: SessionThoughtLog | undefined;
  notes: SessionThoughtLog[];
  t: Translate;
  locale: string;
  onOpen: (item: Opened) => void;
  onOpenDocument: (id: string) => void;
}) {
  const tr = thought?.trace ?? null;
  const win = useMomentTurns(sessionId, check.turn_seq, check.from_seq);
  const ctx = momentContext(win?.turns ?? [], check.turn_seq, thought?.delivered_at);
  const sum = checkSummary(check);
  const head = outcomeHead(check.outcome);
  const repeated =
    check.repeat_of != null ? notes.find((n) => n.number === check.repeat_of) : undefined;
  const verdict = thought ? thoughtSummary(thought, ctx.moment?.content ?? null) : null;
  const did = check.repeat_reason
    ? t(`repeatWhy.${check.repeat_reason}`, { number: check.repeat_of ?? "?" })
    : t(`sumCheck.${sum.result}`, { reason: sum.reason ?? "none" });
  const moment = readableMoment(check.moment);
  const turns =
    check.from_seq != null && check.turn_seq != null && check.from_seq < check.turn_seq
      ? t("momentTurns", { from: check.from_seq, to: check.turn_seq })
      : check.turn_seq != null
        ? `#${check.turn_seq}`
        : null;
  const src = thought?.source;

  return (
    <>
      <DialogHeader className="space-y-1">
        <DialogTitle className="flex flex-wrap items-center gap-2 pr-8 text-base">
          {thought
            ? t("thoughtTitle", { number: thought.number })
            : check.thought
              ? t("heldBack")
              : t(check.trigger === "request" ? "momentRequest" : "momentWork")}
          {thought ? (
            <VerdictBadge note={thought} t={t} />
          ) : (
            head && (
              <span className="rounded-full bg-muted px-2 py-0.5 text-xs font-medium text-muted-foreground">
                {t(`outcome.${head}`)}
              </span>
            )
          )}
        </DialogTitle>
        <DialogDescription>
          {[new Date(check.at).toLocaleString(locale), triggerLabel(t, check.trigger), turns]
            .filter(Boolean)
            .join(" · ")}
        </DialogDescription>
      </DialogHeader>

      <div className="min-w-0 space-y-6 pt-2">
        {/* 1. The words: what reached the agent, what was held back, or what Hindsight did. */}
        {thought ? (
          <DialogSection title={t("sectionTold")}>
            <div className="rounded-lg bg-muted/50 px-4 py-3">
              <CompactMarkdown>{thought.text}</CompactMarkdown>
            </div>
          </DialogSection>
        ) : check.thought ? (
          <DialogSection title={t("sectionHeld")}>
            <div className="rounded-lg bg-muted/50 px-4 py-3 text-muted-foreground">
              <CompactMarkdown>{check.thought}</CompactMarkdown>
            </div>
            <p className="text-muted-foreground">{did}</p>
            {repeated && <NoteRow note={repeated} t={t} onOpen={onOpen} />}
          </DialogSection>
        ) : (
          <DialogSection title={t("sectionHindsight")}>
            <p>{did}</p>
          </DialogSection>
        )}

        {/* 2. What the agent made of it. */}
        {thought && verdict && (
          <DialogSection title={t("sectionAnswer")}>
            <p className="flex items-start gap-2">
              <span
                className={cn(
                  "mt-1.5 h-2 w-2 shrink-0 rounded-full",
                  VERDICT_DOT[thought.feedback?.verdict ?? ""] ?? "bg-muted-foreground/30"
                )}
              />
              {t(`sumVerdict.${verdict.verdict}`, { reason: verdict.reason ?? "none" })}
            </p>
          </DialogSection>
        )}

        {/* 3. Why it spoke up: what the agent was doing, and what Hindsight remembered. */}
        <DialogSection title={t("feed.why")}>
          <p className="text-muted-foreground">
            {t(check.trigger === "request" ? "feed.whyRequest" : "feed.whyWork")}
          </p>
          <p className="break-words rounded-lg bg-muted/50 px-4 py-2.5">
            {moment.tool && <span className="mr-1.5 font-mono text-xs">{moment.tool}</span>}
            {moment.text || check.moment || t("contextUnavailable")}
          </p>
          {(tr?.memories.length || src?.quote) && (
            <div className="space-y-2 pt-1">
              <p className="text-muted-foreground">{t("sectionRemembered")}</p>
              {/* Every memory the check read, in full: what the thought rests on. */}
              {tr?.memories.length ? (
                <ol className="space-y-1.5">
                  {tr.memories.map((m, i) => (
                    <li key={m.id} className="flex gap-2.5 rounded-lg bg-muted/50 px-3 py-2">
                      <span className="shrink-0 tabular-nums text-muted-foreground">{i + 1}.</span>
                      <span className="min-w-0 break-words">{m.text}</span>
                    </li>
                  ))}
                </ol>
              ) : null}
              {src?.quote && (
                <div className="space-y-1">
                  <p className="text-xs text-muted-foreground">{t("dialogQuoted")}</p>
                  <blockquote className="border-l-2 border-border pl-3">
                    <CompactMarkdown className="text-muted-foreground">{src.quote}</CompactMarkdown>
                  </blockquote>
                  {src.document_id && (
                    <div className="flex flex-wrap items-center gap-x-2 text-xs text-muted-foreground">
                      <button
                        type="button"
                        className="inline-flex min-w-0 max-w-full items-center gap-1 text-primary hover:underline"
                        onClick={() => onOpenDocument(src.document_id)}
                      >
                        <FEATURE_ICONS.documents className="h-3 w-3 shrink-0" />
                        <span className="truncate">{src.document_id}</span>
                      </button>
                      {src.mentioned_at && (
                        <span>{new Date(src.mentioned_at).toLocaleDateString(locale)}</span>
                      )}
                    </div>
                  )}
                </div>
              )}
              {tr && <FullTrace trace={tr} t={t} />}
            </div>
          )}
        </DialogSection>

        {/* 4. Step by step, with timings. */}
        <DialogSection title={t("feed.how")}>
          <Tracing check={check} thought={thought} t={t} locale={locale} />
        </DialogSection>

        {/* 5. The conversation around it, for whoever wants to go back to it. */}
        <details className="group">
          <summary className="flex cursor-pointer list-none items-center gap-1.5 text-xs font-bold uppercase text-muted-foreground hover:text-foreground">
            <ChevronRight className="h-3.5 w-3.5 transition-transform group-open:rotate-90" />
            {t("feed.conversation")}
          </summary>
          <div className="mt-3">
            <ConversationTab
              win={win}
              moment={ctx.moment}
              fromSeq={check.from_seq}
              arrives={ctx.arrives}
              t={t}
              locale={locale}
            />
          </div>
        </details>
      </div>
    </>
  );
}

type TraceStepView = {
  label: string;
  state: "done" | "stop" | "next";
  time?: string;
  detail?: string;
  steps?: Array<{ label: string; time?: string; detail?: string }>;
};

/** A reflect step's detail as words: a search's "<query> -> 2 found", a decision's "kept 2 of 8". */
function stepDetail(t: Translate, detail: string): string {
  const search = /^(.*) -> (\d+) found$/.exec(detail);
  if (search) return t("traceFound", { query: search[1], count: Number(search[2]) });
  const kept = /kept (\d+) of (\d+)/.exec(detail);
  return kept ? t("traceKept", { kept: Number(kept[1]), total: Number(kept[2]) }) : "";
}

/**
 * How Hindsight handled the moment, step by step, the way the check-by-check cards show the
 * stages: saw it, waited for the session to settle, checked memory (each search and decision of
 * reflect inside it), how it ended, and for a thought when it reached the agent and what the agent
 * said. One type size, times on the right. It was a page of headings, raw step names ("round_query"),
 * ids and a quote score (2026-12-09).
 */
function Tracing({
  check,
  thought,
  t,
  locale,
}: {
  check: SessionMomentRecord;
  thought: SessionThoughtLog | undefined;
  t: Translate;
  locale: string;
}) {
  const tr = thought?.trace ?? null;
  const head = outcomeHead(check.outcome);
  const sum = checkSummary(check);
  const seen = check.seen_at ? Date.parse(check.seen_at) : null;
  const started = check.started_at ? Date.parse(check.started_at) : null;
  const verdict = thought ? thoughtSummary(thought, null) : null;
  const steps: TraceStepView[] = [
    { label: t("traceSeen"), state: "done", time: timeOf(check.seen_at ?? check.at, locale) },
  ];
  if (seen != null && started != null)
    steps.push({ label: t("traceWaited"), state: "done", time: seconds(started - seen) });
  if (head === "notChecked" || head === "skipped") {
    steps.push({ label: t(`flow.${head}`), state: "stop", detail: sum.reason ?? undefined });
  } else {
    steps.push({
      label: t("traceChecked"),
      state: head === "error" ? "stop" : "done",
      time: check.ms != null ? seconds(check.ms) : undefined,
      steps: [
        ...(tr?.steps ?? []).map((st) => ({
          label: stepLabel(t, st.kind, st.detail),
          time: seconds(st.ms),
          detail: stepDetail(t, st.detail) || undefined,
        })),
      ],
    });
    if (head === "repeat")
      steps.push({
        label: t("flow.repeat"),
        state: "stop",
        detail: check.repeat_reason
          ? t(`repeatWhy.${check.repeat_reason}`, { number: check.repeat_of ?? "?" })
          : undefined,
      });
    else if (head === "silent") steps.push({ label: t("flow.silent"), state: "stop" });
    else if (head === "error") steps.push({ label: t("flow.failed"), state: "stop" });
  }
  if (thought) {
    steps.push({
      label: t("flow.sent"),
      state: thought.delivered_at ? "done" : "next",
      time: thought.delivered_at ? timeOf(thought.delivered_at, locale) : undefined,
    });
    steps.push({
      label:
        verdict && verdict.verdict !== "none"
          ? t(`verdictName.${verdict.verdict}`)
          : t("flow.noAnswer"),
      state: verdict && verdict.verdict !== "none" ? "done" : "next",
      detail: verdict?.reason ?? undefined,
    });
  }
  return (
    <div className="min-w-0 space-y-4 text-sm">
      <ol className="space-y-0">
        {steps.map((st, i) => (
          <li key={i} className="relative flex gap-3 pb-4 last:pb-0">
            {i < steps.length - 1 && (
              <span
                className="absolute left-[9px] top-5 h-[calc(100%-1rem)] w-px bg-border"
                aria-hidden
              />
            )}
            <span
              className={cn(
                "relative mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full border",
                st.state === "done" && "border-primary/50 bg-primary/10 text-primary",
                st.state === "stop" &&
                  "border-amber-500/60 bg-amber-500/10 text-amber-600 dark:text-amber-400",
                st.state === "next" && "border-dashed border-border text-muted-foreground"
              )}
            >
              {st.state === "done" ? (
                <Check className="h-3 w-3" aria-hidden />
              ) : st.state === "stop" ? (
                <CircleStop className="h-3 w-3" aria-hidden />
              ) : null}
            </span>
            <div className="min-w-0 flex-1">
              <div className="flex items-baseline justify-between gap-3">
                <span className={cn("font-medium", st.state === "next" && "text-muted-foreground")}>
                  {st.label}
                </span>
                {st.time && (
                  <span className="shrink-0 tabular-nums text-muted-foreground">{st.time}</span>
                )}
              </div>
              {st.detail && <p className="mt-0.5 break-words text-muted-foreground">{st.detail}</p>}
              {st.steps && st.steps.length > 0 && (
                <ul className="mt-2 space-y-1.5 border-l border-border pl-3">
                  {st.steps.map((x, j) => (
                    <li key={j} className="min-w-0">
                      <div className="flex items-baseline justify-between gap-3">
                        <span>{x.label}</span>
                        {x.time && (
                          <span className="shrink-0 tabular-nums text-muted-foreground">
                            {x.time}
                          </span>
                        )}
                      </div>
                      {x.detail && (
                        <p className="line-clamp-2 break-words text-muted-foreground">{x.detail}</p>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </li>
        ))}
      </ol>
    </div>
  );
}
