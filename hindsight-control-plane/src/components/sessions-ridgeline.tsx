"use client";

import { type ReactNode, useEffect, useMemo, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import { client, type SessionActivity } from "@/lib/api";
import { Spinner } from "@/components/ui/spinner";
import { cn } from "@/lib/utils";

// A "day" runs 4am to 4am, so a late night stays on the row it started on.
const DAY_START_HOUR = 4;

/** How finely time is cut: minutes per bin, smoothing and the hover card's window, in bins. */
interface Resolution {
  binMin: number;
  bins: number; // per day
  sigma: number;
  tipHalf: number;
}
// A bank's days: 5-minute bins smoothed over 20 minutes, the card counting ±15 minutes.
const DAYS_RES: Resolution = { binMin: 5, bins: 288, sigma: 4, tipHalf: 3 };
// One session, usually under an hour: minute bins smoothed over 2 minutes, the card ±2 minutes.
const SESSION_RES: Resolution = { binMin: 1, bins: 1440, sigma: 2, tipHalf: 2 };
// The quiet hours, shaded: before 7am and after 10pm.
const QUIET_BEFORE = 7;
const QUIET_AFTER = 22;

// Bottom to top, the same colors as the thought totals bar.
const FILLS = [
  { key: "used", color: "#10b981" },
  { key: "known", color: "#0ea5e9" },
  { key: "outdated", color: "#f59e0b" },
] as const;
type FillKey = (typeof FILLS)[number]["key"];

interface Series {
  prompts: number[];
  fills: Record<FillKey, number[]>;
}
interface Day {
  start: number; // ms, 4am local
  /** The days the row adds up: 1, or a week's or a month's. */
  span: RowSpan;
  raw: Series;
  smooth: Series;
}
type RowSpan = "day" | "week" | "month";

/** One row per day up to a month, then per week, then per month: the chart never outgrows the page. */
function spanFor(days: number): RowSpan {
  return days <= 31 ? "day" : days <= 26 * 7 ? "week" : "month";
}

/** The rows: each the days of its week (from Monday) or month added up, bin by bin. */
function groupDays(days: Day[], span: RowSpan): Day[] {
  if (span === "day") return days;
  const keyOf = (ms: number) => {
    const d = new Date(ms);
    if (span === "month")
      return new Date(d.getFullYear(), d.getMonth(), 1, DAY_START_HOUR).getTime();
    d.setDate(d.getDate() - ((d.getDay() + 6) % 7));
    return d.getTime();
  };
  const add = (a: number[], b: number[]) => a.map((v, i) => v + b[i]);
  const addSeries = (a: Series, b: Series): Series => ({
    prompts: add(a.prompts, b.prompts),
    fills: {
      used: add(a.fills.used, b.fills.used),
      known: add(a.fills.known, b.fills.known),
      outdated: add(a.fills.outdated, b.fills.outdated),
    },
  });
  const rows = new Map<number, Day>();
  for (const d of days) {
    const key = keyOf(d.start);
    const row = rows.get(key);
    rows.set(
      key,
      row
        ? { ...row, raw: addSeries(row.raw, d.raw), smooth: addSeries(row.smooth, d.smooth) }
        : { ...d, start: key, span }
    );
  }
  return [...rows.values()];
}

function dayStart(ms: number): number {
  const d = new Date(ms - DAY_START_HOUR * 3600_000);
  d.setHours(DAY_START_HOUR, 0, 0, 0);
  return d.getTime();
}

/** Gaussian smoothing, so a burst of prompts reads as a hill, not a spike. */
function smooth(xs: number[], sigma: number): number[] {
  const r = sigma * 3;
  const kernel = Array.from({ length: r * 2 + 1 }, (_, i) =>
    Math.exp(-((i - r) ** 2) / (2 * sigma * sigma))
  );
  return xs.map((_, i) => {
    let s = 0;
    for (let j = -r; j <= r; j++) s += (xs[i + j] ?? 0) * kernel[j + r];
    return s;
  });
}

const zeros = (n: number) => new Array<number>(n).fill(0);
const mapSeries = (s: Series, f: (xs: number[]) => number[]): Series => ({
  prompts: f(s.prompts),
  fills: { used: f(s.fills.used), known: f(s.fills.known), outdated: f(s.fills.outdated) },
});

/** One row per day. The series are smoothed end to end, so a hill crossing 4am flows on. */
function buildDays(activity: SessionActivity, res: Resolution): Day[] {
  const { bins, binMin } = res;
  const prompts = activity.turns.map((b) => ({ at: Date.parse(b.at), count: b.count }));
  const thoughts = activity.thoughts.flatMap((b) =>
    b.verdict === "used" || b.verdict === "known" || b.verdict === "outdated"
      ? [{ at: Date.parse(b.at), verdict: b.verdict as FillKey, count: b.count }]
      : []
  );
  // Both lists come oldest first: the ends are their first and last buckets, no spread of a big list.
  const ends = [prompts[0], prompts.at(-1), thoughts[0], thoughts.at(-1)].flatMap((b) =>
    b ? [b.at] : []
  );
  if (!ends.length) return [];
  const starts: number[] = [];
  const last = Math.max(...ends);
  for (let t = dayStart(Math.min(...ends)); t <= last; t = dayStart(t + 30 * 3600_000))
    starts.push(t);
  const index = new Map(starts.map((s, i) => [s, i]));
  const n = starts.length * bins;
  const raw: Series = {
    prompts: zeros(n),
    fills: { used: zeros(n), known: zeros(n), outdated: zeros(n) },
  };
  const at = (ms: number) => {
    const s = dayStart(ms);
    return index.get(s)! * bins + Math.min(bins - 1, Math.floor((ms - s) / (binMin * 60_000)));
  };
  for (const b of prompts) raw.prompts[at(b.at)] += b.count;
  for (const b of thoughts) raw.fills[b.verdict][at(b.at)] += b.count;
  const sm = mapSeries(raw, (xs) => smooth(xs, res.sigma));
  return starts.map((start, d) => {
    const cut = (xs: number[]) => xs.slice(d * bins, (d + 1) * bins);
    return { start, span: "day" as const, raw: mapSeries(raw, cut), smooth: mapSeries(sm, cut) };
  });
}

type Pt = [number, number];
/** A smooth curve on from the first point (Catmull-Rom as cubic Béziers), never dipping under `floor`. */
function curve(pts: Pt[], floor: number): string {
  let d = "";
  for (let i = 0; i < pts.length - 1; i++) {
    const p1 = pts[i];
    const p2 = pts[i + 1];
    // A flat stretch is a straight line; a curve's handles never reach across one, which would
    // overshoot sideways and leave a stub at the foot of the next hill.
    if (p1[1] >= floor - 0.5 && p2[1] >= floor - 0.5) {
      d += ` L${p2[0]},${p2[1]}`;
      continue;
    }
    const gap = (p2[0] - p1[0]) * 2;
    const p0 = pts[i - 1] && p1[0] - pts[i - 1][0] <= gap ? pts[i - 1] : p1;
    const p3 = pts[i + 2] && pts[i + 2][0] - p2[0] <= gap ? pts[i + 2] : p2;
    const c1y = Math.min(floor, p1[1] + (p2[1] - p0[1]) / 6);
    const c2y = Math.min(floor, p2[1] - (p3[1] - p1[1]) / 6);
    d += ` C${p1[0] + (p2[0] - p0[0]) / 6},${c1y} ${p2[0] - (p3[0] - p1[0]) / 6},${c2y} ${p2[0]},${p2[1]}`;
  }
  return d;
}

/** The runs of bins where `ys` rises above `eps`, each widened by a bin so it starts and ends flat. */
function islands(ys: number[], from: number, to: number, eps: number): Array<[number, number]> {
  const runs: Array<[number, number]> = [];
  for (let i = from; i <= to; i++) {
    if (ys[i] <= eps) continue;
    let j = i;
    while (j < to && ys[j + 1] > eps) j++;
    runs.push([Math.max(from, i - 1), Math.min(to, j + 1)]);
    i = j;
  }
  return runs;
}

/** The bins worth drawing: inside a flat run at the baseline only its ends, so a quiet night is one
 *  segment, not two hundred. */
function thin(ys: number[], from: number, to: number, eps: number): number[] {
  const flat = (j: number) => j < from || j > to || ys[j] <= eps;
  const keep: number[] = [];
  for (let i = from; i <= to; i++) {
    if (i === from || i === to || !(flat(i) && flat(i - 1) && flat(i + 1))) keep.push(i);
  }
  return keep;
}

const W = 1200;
const LEFT = 84;
const RIGHT = 20;
const BOTTOM = 30;

/**
 * One row per day, hours across. The line's height is how many prompts were sent; the color under
 * it, the thoughts Hindsight sent then, by what the agent said of them. With `sessionId`, one
 * session's days, zoomed to the hours it ran.
 */
export function SessionsRidgeline({
  bankId,
  sessionId,
  window: win = {},
  refreshKey,
  footer,
}: {
  bankId: string;
  sessionId?: string;
  window?: { start_date?: string; end_date?: string };
  /** Changes when there is more to draw (a live session's turn count): the chart reads again. */
  refreshKey?: number;
  /** Shown under the chart in the same card, and alone when there is nothing to draw. */
  footer?: ReactNode;
}) {
  const t = useTranslations("sessionsView");
  const locale = useLocale();
  const [activity, setActivity] = useState<SessionActivity | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [hover, setHover] = useState<{
    row: number;
    bin: number;
    x: number;
    y: number;
    w: number;
  } | null>(null);
  const [shown, setShown] = useState(false);

  useEffect(() => {
    let cancelled = false;
    client
      .getSessionActivity(bankId, {
        sessionId,
        // One session reads every turn by the minute; the bank, its prompts by five minutes.
        role: sessionId ? "any" : "user",
        bucketMinutes: sessionId ? 1 : 5,
        ...win,
      })
      .then((a) => {
        if (cancelled) return;
        setActivity(a);
        setError(null);
      })
      .catch((e) => !cancelled && setError(e instanceof Error ? e.message : String(e)));
    return () => {
      cancelled = true;
    };
  }, [bankId, sessionId, win.start_date, win.end_date, refreshKey]); // eslint-disable-line react-hooks/exhaustive-deps

  // Minute detail suits a session of a few hours; a longer one reads like the bank's days.
  const res = useMemo(() => {
    const times = activity?.turns ?? [];
    const hours = times.length
      ? (Date.parse(times[times.length - 1].at) - Date.parse(times[0].at)) / 3600_000
      : 0;
    return sessionId && hours <= 6 ? SESSION_RES : DAYS_RES;
  }, [activity, sessionId]);
  const { bins, binMin } = res;
  const days = useMemo(() => {
    if (!activity) return null;
    const all = buildDays(activity, res);
    return sessionId ? all : groupDays(all, spanFor(all.length));
  }, [activity, res, sessionId]);
  const span: RowSpan = days?.[0]?.span ?? "day";
  // Sessions with thoughts off: just the hills, no thought colors to explain.
  const anyThoughts = (activity?.thoughts.length ?? 0) > 0;

  // Rows rise into place once drawn.
  useEffect(() => {
    if (!days?.length) return;
    const id = requestAnimationFrame(() => setShown(true));
    return () => cancelAnimationFrame(id);
  }, [days]);

  const layout = useMemo(() => {
    if (!days?.length) return null;
    // A session shows the hours it ran; the bank shows the whole day.
    let b0 = 0;
    let b1 = bins - 1;
    if (sessionId) {
      // The minutes it ran, padded so its first and last hills land whole, at least half an hour.
      const used = days.flatMap((d) => d.raw.prompts.flatMap((v, i) => (v ? [i] : [])));
      if (used.length) {
        const lo = Math.min(...used);
        const hi = Math.max(...used);
        const pad = Math.max(res.sigma * 4, Math.round((hi - lo) * 0.08));
        b0 = Math.max(0, lo - pad);
        b1 = Math.min(bins - 1, Math.max(hi + pad, b0 + 30 / binMin));
      }
    }
    // About 300px of rows whatever the range: few rows get room, many rows pack tight.
    const rowH = Math.max(7, Math.min(26, 300 / days.length));
    const amp = Math.min(72, Math.max(40, rowH * 3));
    // Scale to a busy hour, not the busiest: one frantic afternoon must not flatten every other day.
    const peaks = days.map((d) => Math.max(...d.smooth.prompts)).sort((a, b) => a - b);
    // With few rows there is no "typical" busy hour to pick: the busiest one sets the scale.
    const peak = Math.max(
      1e-6,
      peaks.length >= 10 ? peaks[Math.floor((peaks.length - 1) * 0.95)] : peaks[peaks.length - 1]
    );
    // Past a busy hour, height keeps growing but eases toward 1.6x: the busiest peak stays round,
    // never capped flat, and never towers over the chart.
    const lift = (v: number) =>
      v <= peak ? v / peak : 1 + 0.6 * (1 - Math.exp(-Math.log(v / peak) / 0.6));
    const top = amp * lift(peaks[peaks.length - 1]) + 8;
    const plotW = W - LEFT - RIGHT;
    const x = (bin: number) => LEFT + ((bin - b0) / (b1 - b0)) * plotW;
    const y = (v: number) => lift(v) * amp;
    return { b0, b1, rowH, top, x, y, peak, height: top + rowH * (days.length - 1) + BOTTOM };
  }, [days, sessionId, res, bins, binMin]);

  const rows = useMemo(() => {
    if (!days || !layout) return [];
    const { b0, b1, rowH, top, x, y, peak } = layout;
    const eps = peak * 0.004;
    return days.map((d, r) => {
      const base = top + r * rowH;
      const p = d.smooth.prompts;
      const keep = thin(p, b0, b1, eps);
      const line = curve(
        keep.map((i): Pt => [x(i), base - y(p[i])]),
        base
      );
      // The color fills the share of the hill the thoughts make up, split by verdict: as many
      // thoughts as prompts (or more) colors the whole hill.
      const f = d.smooth.fills;
      const share = p.map((v, i) => {
        const total = f.used[i] + f.known[i] + f.outdated[i];
        return total > eps ? v / Math.max(v, total) : 0;
      });
      let lower = zeros(bins);
      // One session has far more turns than thoughts: its thoughts are dots, not bands.
      const bands = sessionId
        ? []
        : FILLS.flatMap((fill) => {
            const upper = lower.map((v, i) => v + f[fill.key][i] * share[i]);
            const width = upper.map((v, i) => v - lower[i]);
            const below = lower;
            lower = upper;
            // Each run where the band shows is its own shape, so nothing threads between hills.
            return islands(width, b0, b1, eps * 3).map(([from, to]) => {
              const idx = Array.from({ length: to - from + 1 }, (_, j) => from + j);
              const up = idx.map((i): Pt => [x(i), base - y(upper[i])]);
              const down = idx.map((i): Pt => [x(i), base - y(below[i])]).reverse();
              return {
                key: `${fill.key}-${from}`,
                color: fill.color,
                d: `M${up[0][0]},${up[0][1]}${curve(up, base)} L${down[0][0]},${down[0][1]}${curve(down, base)} Z`,
              };
            });
          });
      // Each bucket's thoughts, a dot on the line in the middle of its bucket, by verdict.
      const half = ((activity?.bucket_minutes ?? 1) * 60_000) / 2;
      const dots = !sessionId
        ? []
        : (activity?.thoughts ?? []).flatMap((th, n) => {
            const ms = Date.parse(th.at) + half;
            if (dayStart(ms) !== d.start) return [];
            const at = (ms - d.start) / (binMin * 60_000);
            const i = Math.min(bins - 2, Math.floor(at));
            const v = p[i] + (p[i + 1] - p[i]) * (at - i);
            const fill = FILLS.find((f) => f.key === th.verdict);
            return [{ key: n, cx: x(at), cy: base - y(v), color: fill?.color ?? null }];
          });
      return {
        start: d.start,
        base,
        dots,
        area: `M${x(b0)},${base} L${x(b0)},${base - y(p[b0])}${line} L${x(b1)},${base} Z`,
        stroke: `M${LEFT - 6},${base} L${x(b0)},${base} L${x(b0)},${base - y(p[b0])}${line}${p[b1] > eps ? "" : ` L${W - RIGHT + 6},${base}`}`,
        bands,
      };
    });
  }, [days, layout, bins, binMin, sessionId, activity]);

  const card = (body: ReactNode) => (
    <div className="mb-4 rounded-xl border border-border bg-card p-4">
      {body}
      {footer && (
        <div className={body ? "mt-4 border-t border-border pt-4" : undefined}>{footer}</div>
      )}
    </div>
  );
  // A chart that could not load says so, rather than leaving a gap; the totals still show.
  if (error && !activity)
    return card(
      <p className="py-6 text-center text-sm text-muted-foreground">{t("ridgeline.error")}</p>
    );
  if (days && !layout) return footer ? card(null) : null;
  if (!days || !layout) {
    return card(
      <div className="flex h-24 items-center justify-center gap-2 text-sm text-muted-foreground">
        <Spinner className="h-4 w-4" /> {t("ridgeline.loading")}
      </div>
    );
  }
  const { b0, b1, rowH, top, x, height } = layout;

  const binOfHour = (h: number) => (((h - DAY_START_HOUR + 24) % 24) * 60) / binMin;
  const spanMin = (b1 - b0) * binMin;
  // The roundest step that leaves at most eight ticks.
  const stepMin = [5, 10, 15, 30, 60, 120, 240].find((m) => spanMin / m <= 8) ?? 240;
  const tickStep = stepMin / binMin;
  const ticks: number[] = [];
  for (let b = Math.ceil(b0 / tickStep) * tickStep; b <= b1; b += tickStep) ticks.push(b);

  const dateFmt = new Intl.DateTimeFormat(locale, { month: "short", day: "numeric" });
  const monthFmt = new Intl.DateTimeFormat(locale, { month: "short", year: "numeric" });
  const timeFmt = new Intl.DateTimeFormat(locale, { hour: "numeric", minute: "2-digit" });
  const hourFmt = new Intl.DateTimeFormat(locale, { hour: "numeric" });
  const longDateFmt = new Intl.DateTimeFormat(locale, {
    weekday: "long",
    month: "short",
    day: "numeric",
  });
  const labelEvery = Math.ceil(16 / rowH);
  // The first row of each row's month.
  const monthOf = (ms: number) => new Date(ms).getFullYear() * 12 + new Date(ms).getMonth();
  const manyMonths = monthOf(days[0].start) !== monthOf(days[days.length - 1].start);
  const monthRow = days.map((d) => days.findIndex((e) => monthOf(e.start) === monthOf(d.start)));
  const axisBottom = height - BOTTOM + 6;

  const hd = hover ? days[hover.row] : null;
  let tip = null;
  if (hover && hd) {
    const from = Math.max(0, hover.bin - res.tipHalf);
    const to = Math.min(bins - 1, hover.bin + res.tipHalf);
    const sum = (xs: number[]) => xs.slice(from, to + 1).reduce((a, b) => a + b, 0);
    tip = {
      from: hd.start + from * binMin * 60_000,
      to: hd.start + (to + 1) * binMin * 60_000,
      prompts: sum(hd.raw.prompts),
      fills: FILLS.map((f) => ({ ...f, n: sum(hd.raw.fills[f.key]) })),
    };
  }

  return card(
    <>
      <div className="mb-3 flex flex-wrap items-center gap-x-5 gap-y-1 text-xs text-muted-foreground">
        <span className="mr-1 text-sm font-medium text-foreground">
          {sessionId ? t("ridgeline.sessionTitle") : t("ridgeline.title")}
          {span !== "day" && (
            <span className="ml-1.5 font-normal text-muted-foreground">
              · {t(`ridgeline.per.${span}`)}
            </span>
          )}
        </span>
        <span className="inline-flex items-center gap-1.5">
          <svg width="20" height="10" aria-hidden>
            <path
              d="M0,9.5 C6,9.5 6,1 10,1 C14,1 14,9.5 20,9.5"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.2"
            />
          </svg>
          {sessionId ? t("ridgeline.sessionHeight") : t("ridgeline.height")}
        </span>
        {anyThoughts &&
          FILLS.map((f) => (
            <span key={f.key} className="inline-flex items-center gap-1.5">
              <span
                className={cn("h-2.5 w-2.5", sessionId ? "rounded-full" : "rounded-[3px]")}
                style={{ background: f.color }}
              />
              {t(`ridgeline.fill.${f.key}`)}
            </span>
          ))}
        {sessionId && anyThoughts && (
          <span className="inline-flex items-center gap-1.5">
            <span className="h-2.5 w-2.5 rounded-full bg-muted-foreground/60" />
            {t("ridgeline.fill.other")}
          </span>
        )}
      </div>
      <div className="relative">
        <svg
          viewBox={`0 0 ${W} ${height}`}
          className="block h-auto w-full select-none"
          role="img"
          aria-label={sessionId ? t("ridgeline.sessionTitle") : t("ridgeline.title")}
          onMouseLeave={() => setHover(null)}
          onMouseMove={(e) => {
            const r = e.currentTarget.getBoundingClientRect();
            const px = ((e.clientX - r.left) / r.width) * W;
            const py = ((e.clientY - r.top) / r.height) * height;
            if (px < LEFT || px > W - RIGHT) return setHover(null);
            // The row is the baseline just under the pointer: a hill belongs to the row it rises from.
            const row = Math.min(days.length - 1, Math.max(0, Math.ceil((py - top) / rowH - 0.15)));
            const bin = Math.round(b0 + ((px - LEFT) / (W - LEFT - RIGHT)) * (b1 - b0));
            setHover({ row, bin, x: e.clientX - r.left, y: e.clientY - r.top, w: r.width });
          }}
        >
          {!sessionId && (
            <g className="fill-muted-foreground/[0.07]">
              <rect
                x={x(b0)}
                y={0}
                width={x(binOfHour(QUIET_BEFORE)) - x(b0)}
                height={axisBottom}
              />
              <rect
                x={x(binOfHour(QUIET_AFTER))}
                y={0}
                width={x(b1) - x(binOfHour(QUIET_AFTER))}
                height={axisBottom}
              />
            </g>
          )}
          {ticks.map((b) => (
            <line
              key={b}
              x1={x(b)}
              x2={x(b)}
              y1={0}
              y2={axisBottom}
              className="stroke-border"
              strokeDasharray="1 4"
            />
          ))}
          {rows.map((row, r) => {
            const active = hover?.row === r;
            const delay = Math.min(r * 18, 600);
            return (
              <g
                key={row.start}
                style={{
                  transformBox: "view-box",
                  transformOrigin: `0 ${row.base}px`,
                  transform: shown ? "scaleY(1)" : "scaleY(0)",
                  opacity: shown ? 1 : 0,
                  transition: `transform 900ms cubic-bezier(.16,1,.3,1) ${delay}ms, opacity 400ms ease ${delay}ms`,
                }}
              >
                <path d={row.area} className="fill-card" />
                {/* Only the ink fades on hover: the hill stays opaque, so rows behind never show through. */}
                <g
                  style={{
                    opacity: hover && !active ? 0.35 : 1,
                    transition: "opacity 200ms ease",
                  }}
                >
                  {row.bands.map((b) => (
                    <path key={b.key} d={b.d} fill={b.color} fillOpacity={0.9} />
                  ))}
                  {row.dots.map((dot) => (
                    <line
                      key={`stem-${dot.key}`}
                      x1={dot.cx}
                      x2={dot.cx}
                      y1={row.base}
                      y2={dot.cy}
                      stroke={dot.color ?? "currentColor"}
                      className={dot.color ? undefined : "text-muted-foreground"}
                      strokeOpacity={0.45}
                      strokeDasharray="2 2"
                      vectorEffect="non-scaling-stroke"
                    />
                  ))}
                  <path
                    d={row.stroke}
                    fill="none"
                    className={active ? "stroke-primary" : "stroke-foreground/55"}
                    strokeWidth={active ? 1.75 : 1}
                    strokeLinejoin="round"
                    strokeLinecap="round"
                    vectorEffect="non-scaling-stroke"
                  />
                  {row.dots.map((dot) => (
                    <circle
                      key={dot.key}
                      cx={dot.cx}
                      cy={dot.cy}
                      r={5}
                      fill={dot.color ?? "currentColor"}
                      className={cn("stroke-card", !dot.color && "text-muted-foreground/60")}
                      strokeWidth={2}
                    />
                  ))}
                </g>
              </g>
            );
          })}
          {rows.map((row, r) => {
            const newMonth =
              span === "month" ||
              r === 0 ||
              new Date(row.start).getMonth() !== new Date(days[r - 1].start).getMonth();
            const active = hover?.row === r;
            // Day labels count from their month's label and stop short of the next one.
            const next = monthRow.findIndex((m, i) => i > r && m === i);
            const roomy = next < 0 || next - r >= labelEvery;
            if (!active && !newMonth && ((r - monthRow[r]) % labelEvery !== 0 || !roomy))
              return null;
            return (
              <text
                key={row.start}
                x={LEFT - 12}
                y={row.base}
                textAnchor="end"
                dominantBaseline="middle"
                className={cn(
                  "text-[11px]",
                  active
                    ? "fill-primary font-medium"
                    : newMonth && manyMonths
                      ? "fill-foreground font-medium"
                      : "fill-muted-foreground"
                )}
              >
                {span === "month" || (newMonth && !active && manyMonths)
                  ? monthFmt.format(row.start)
                  : dateFmt.format(row.start)}
              </text>
            );
          })}
          {ticks.map((b) => (
            <text
              key={b}
              x={x(b)}
              y={height - 8}
              textAnchor="middle"
              className="fill-muted-foreground text-[11px]"
            >
              {(stepMin < 60 ? timeFmt : hourFmt).format(
                new Date(2000, 0, 1, DAY_START_HOUR, b * binMin)
              )}
            </text>
          ))}
          {hover && (
            <line
              x1={x(hover.bin)}
              x2={x(hover.bin)}
              y1={0}
              y2={axisBottom}
              className="stroke-primary/50"
              vectorEffect="non-scaling-stroke"
            />
          )}
        </svg>
        {tip && hover && hd && (
          <div
            className="pointer-events-none absolute z-10 w-56 rounded-lg border border-border bg-popover/95 px-3 py-2 text-xs shadow-lg backdrop-blur"
            style={{
              left: Math.max(0, Math.min(hover.x + 14, hover.w - 232)),
              top: hover.y + 14,
            }}
          >
            <div className="font-medium text-foreground">
              {hd.span === "day"
                ? longDateFmt.format(hd.start)
                : hd.span === "week"
                  ? t("ridgeline.weekOf", { day: dateFmt.format(hd.start) })
                  : new Intl.DateTimeFormat(locale, { month: "long", year: "numeric" }).format(
                      hd.start
                    )}
            </div>
            <div className="mb-1.5 text-muted-foreground">
              {timeFmt.format(tip.from)} – {timeFmt.format(tip.to)}
            </div>
            <div className="flex justify-between">
              <span className="text-muted-foreground">
                {sessionId ? t("ridgeline.turns") : t("ridgeline.prompts")}
              </span>
              <span className="font-medium tabular-nums text-foreground">{tip.prompts}</span>
            </div>
            {anyThoughts &&
              tip.fills.map((f) => (
                <div key={f.key} className="flex items-center justify-between">
                  <span className="inline-flex items-center gap-1.5 text-muted-foreground">
                    <span className="h-2 w-2 rounded-[2px]" style={{ background: f.color }} />
                    {t(`ridgeline.fill.${f.key}`)}
                  </span>
                  <span className="font-medium tabular-nums text-foreground">{f.n}</span>
                </div>
              ))}
          </div>
        )}
      </div>
    </>
  );
}
