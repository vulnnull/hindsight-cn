import React, {type PointerEvent, type ReactNode, useEffect, useRef, useState} from 'react';
import clsx from 'clsx';
import styles from './ChangelogTimeline.module.css';

const DAY = 86_400_000;

// Dates are plain YYYY-MM-DD release days: read and print them in UTC so no
// timezone moves a release onto the day before.
const parse = (date: string) => new Date(`${date}T00:00:00Z`);
const fmt = (d: Date, opts: Intl.DateTimeFormatOptions) =>
  d.toLocaleDateString('en-US', {timeZone: 'UTC', ...opts});

/** The release day under a version heading; the timeline reads it from the page. */
export function Released({date}: {date: string}): ReactNode {
  return (
    <div className={styles.released} data-release-date={date}>
      {fmt(parse(date), {month: 'short', day: 'numeric', year: 'numeric'})}
    </div>
  );
}

interface Release {
  version: string;
  date: Date;
  heading: HTMLElement;
}

/**
 * A ruler across the year: one tick per week, a coloured tick per release.
 * It sticks under the navbar and marks the release you are reading. Hovering
 * shows the nearest release; dragging scrubs the page through releases,
 * snapping to the nearest one.
 */
export default function ChangelogTimeline(): ReactNode {
  const [releases, setReleases] = useState<Release[]>([]);
  const [active, setActive] = useState(0);
  // Index of the release under the pointer, and whether the button is held.
  const [pointed, setPointed] = useState<number | null>(null);
  const dragging = useRef(false);
  // Where the handle is while dragged (0–1 across the ruler); it snaps to a release on release.
  const [dragAt, setDragAt] = useState<number | null>(null);

  useEffect(() => {
    const found: Release[] = [];
    document.querySelectorAll<HTMLElement>('[data-release-date]').forEach((el) => {
      const heading = el.previousElementSibling;
      if (heading instanceof HTMLElement && heading.tagName === 'H2') {
        // The heading's anchor link adds a zero-width space to its text.
        found.push({version: (heading.textContent ?? '').replace(/\u200B/g, '').trim(), date: parse(el.dataset.releaseDate!), heading});
      }
    });
    setReleases(found);

    const onScroll = () => {
      // The release being read is the last one whose heading has passed under the ruler.
      const line = window.innerHeight * 0.3;
      let idx = 0;
      found.forEach((r, i) => {
        if (r.heading.getBoundingClientRect().top <= line) idx = i;
      });
      setActive(idx);
    };
    onScroll();
    window.addEventListener('scroll', onScroll, {passive: true});
    return () => window.removeEventListener('scroll', onScroll);
  }, []);

  if (releases.length === 0) return null;

  const dates = releases.map((r) => r.date.getTime());
  const first = new Date(Math.min(...dates));
  const last = new Date(Math.max(...dates));
  const start = Date.UTC(first.getUTCFullYear(), first.getUTCMonth(), 1);
  const end = Date.UTC(last.getUTCFullYear(), last.getUTCMonth() + 1, 1);
  const pos = (t: number) => `${((t - start) / (end - start)) * 100}%`;

  const weeks: number[] = [];
  for (let t = start; t < end; t += 7 * DAY) weeks.push(t);
  const months: Date[] = [];
  for (let d = new Date(start); d.getTime() < end; d = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 1))) {
    months.push(d);
  }

  const current = releases[active];
  // Always smooth: the first press also eases the timeline into its sticky spot.
  const jump = (r: Release) =>
    window.scrollTo({top: r.heading.getBoundingClientRect().top + window.scrollY - window.innerHeight * 0.25, behavior: 'smooth'});

  const fraction = (e: PointerEvent<HTMLDivElement>) => {
    const box = e.currentTarget.getBoundingClientRect();
    return Math.min(1, Math.max(0, (e.clientX - box.left) / box.width));
  };
  const nearest = (e: PointerEvent<HTMLDivElement>) => {
    const t = start + fraction(e) * (end - start);
    let best = 0;
    dates.forEach((d, i) => {
      if (Math.abs(d - t) < Math.abs(dates[best] - t)) best = i;
    });
    return best;
  };
  const onDown = (e: PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    dragging.current = true;
    setDragAt(fraction(e));
    const i = nearest(e);
    setPointed(i);
    jump(releases[i]);
  };
  const onMove = (e: PointerEvent<HTMLDivElement>) => {
    if (dragging.current) setDragAt(fraction(e));
    const i = nearest(e);
    if (i === pointed) return;
    setPointed(i);
    if (dragging.current) jump(releases[i]);
  };
  const onUp = () => {
    // Re-aim at the chosen release, in case a scroll started mid-drag was cut short.
    if (dragging.current && pointed !== null) jump(releases[pointed]);
    dragging.current = false;
    setDragAt(null);
  };
  const tip = pointed === null ? null : releases[pointed];

  return (
    <div className={styles.timeline}>
      <div className={styles.caption}>
        Shipped in <strong>{fmt(current.date, {month: 'long', year: 'numeric'})}</strong>
        <span className={styles.version}>v{current.version}</span>
      </div>
      <div
        className={styles.ruler}
        onPointerDown={onDown}
        onPointerMove={onMove}
        onPointerUp={onUp}
        onPointerCancel={onUp}
        onPointerLeave={() => !dragging.current && setPointed(null)}>
        {weeks.map((t) => (
          <span key={t} className={styles.week} style={{left: pos(t)}} />
        ))}
        {months.map((m) => (
          <span key={m.getTime()} className={styles.month} style={{left: pos(m.getTime())}}>
            <span className={styles.monthLabel}>
              {m.getUTCMonth() === 0 ? m.getUTCFullYear() : fmt(m, {month: 'short'})}
            </span>
          </span>
        ))}
        {releases.map((r, i) => (
          <button
            key={r.version}
            type="button"
            className={clsx(styles.release, i === active && styles.active)}
            style={{left: pos(r.date.getTime())}}
            aria-label={`Jump to v${r.version}`}
            // Keyboard only: a pointer press is handled by the ruler.
            onClick={(e) => e.detail === 0 && jump(r)}
          />
        ))}
        <span
          className={clsx(styles.handle, dragAt !== null && styles.dragging)}
          style={{left: dragAt !== null ? `${dragAt * 100}%` : pos(current.date.getTime())}}
        />
        {tip && (
          <div className={styles.tip} style={{left: pos(tip.date.getTime())}}>
            <strong>v{tip.version}</strong>
            {fmt(tip.date, {month: 'short', day: 'numeric', year: 'numeric'})}
          </div>
        )}
      </div>
    </div>
  );
}
