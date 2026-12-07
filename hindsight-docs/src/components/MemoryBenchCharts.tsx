import React, {useEffect, useRef} from 'react';
import styles from './MemoryBenchCharts.module.css';
import {drawInto} from './MemoryBenchDraw';

/**
 * Figures for "The bitter lesson of the bitter lesson for agent memory". The drawing code
 * lives in MemoryBenchDraw.js, taken from the review artifact (its header lists the changes);
 * every number comes from the runs in agent-memory-benchmark, studies/hindsight-vs-rawlog.
 * Each figure draws at the column's width and redraws on resize and on theme change; none
 * scrolls sideways.
 *
 * Charts with side-by-side panels. When the column is narrower than the chart needs, the
 * chart is drawn wide enough that each panel gets the column's width, and the panels are
 * shown one under another, each cropped out of that drawing.
 * `split(W)` gives each panel's [x, width] in a drawing W wide; `widthFor(C)` gives the
 * drawing width at which the widest panel is C wide. Both mirror the layout in the draw code.
 */
type Stack = {min: number; split: (W: number) => [number, number][]; widthFor: (C: number) => number};
const equal = (n: number, gap: number, min: number): Stack => ({
  min,
  split: (W) => {
    const pw = (W - gap * (n - 1)) / n;
    return Array.from({length: n}, (_, k) => [k * (pw + gap), pw]);
  },
  widthFor: (C) => n * C + gap * (n - 1),
});
const STACKS: Record<string, Stack> = {
  trade: equal(3, 34, 900),
  'card-int': equal(3, 28, 860),
  'card-cl': equal(3, 28, 860),
  'card-tri': equal(3, 28, 860),
  clstage: equal(2, 60, 760),
  tricost: {
    min: 860,
    split: (W) => {
      const p1 = (W - 50) * 0.58;
      return [[0, p1], [p1 + 50, W - p1 - 50]];
    },
    widthFor: (C) => C / 0.58 + 50,
  },
  proj: {
    min: 940,
    split: (W) => {
      const w1 = W * 0.24, pw = (W - w1 - 80) / 2;
      return [[0, w1], [w1 + 40, pw], [w1 + 80 + pw, pw]];
    },
    widthFor: (C) => (2 * C + 80) / 0.76,
  },
};
const SVG = 'http://www.w3.org/2000/svg';
const PANEL_GAP = 24;
const PAD = 12; // room for a tick label centred on a panel's edge

// Labels the draw code lets run past the edge: widen the view to hold them and scale to fit.
function fitText(svg: SVGSVGElement, x0: number, w: number, H: number) {
  let lo = x0, hi = x0 + w;
  svg.querySelectorAll('text').forEach((t) => {
    const b = t.getBBox();
    if (b.width && b.x + b.width > x0 && b.x < x0 + w) {
      lo = Math.min(lo, b.x);
      hi = Math.max(hi, b.x + b.width);
    }
  });
  svg.setAttribute('viewBox', `${lo} 0 ${hi - lo} ${H}`);
  return w / (hi - lo);
}

function Fig({name, height}: {name: string; height: number}) {
  const ref = useRef<HTMLDivElement>(null);
  const stack = STACKS[name];
  useEffect(() => {
    const box = ref.current;
    if (!box) return;
    const render = () => {
      const C = box.clientWidth;
      if (!C) return;
      const full = document.createElementNS(SVG, 'svg');
      if (!stack || C >= stack.min) {
        box.replaceChildren(full);
        drawInto(name, box, full, C, height);
        const s = fitText(full, 0, C, height);
        full.setAttribute('style', `height:${height * s}px`);
        box.style.height = `${height * s}px`;
        return;
      }
      const W = stack.widthFor(C - 2 * PAD);
      drawInto(name, box, full, W, height);
      let top = 0;
      const panels = stack.split(W).map(([x, w]) => {
        const p = document.createElementNS(SVG, 'svg');
        p.innerHTML = full.innerHTML;
        box.appendChild(p);
        const shrink = Math.min(1, C / (w + 2 * PAD));
        const s = fitText(p, x - PAD, w + 2 * PAD, height) * shrink;
        p.setAttribute('style', `top:${top}px;width:${(w + 2 * PAD) * shrink}px;height:${height * s}px`);
        top += height * s + PANEL_GAP;
        return p;
      });
      box.style.height = `${top - PANEL_GAP}px`;
      box.replaceChildren(...panels);
    };
    const ro = new ResizeObserver(() => requestAnimationFrame(render));
    ro.observe(box);
    const mo = new MutationObserver(render);
    mo.observe(document.documentElement, {attributes: true, attributeFilter: ['data-theme']});
    return () => {
      ro.disconnect();
      mo.disconnect();
      box.replaceChildren();
    };
  }, [name, height, stack]);
  return <div ref={ref} className={styles.fig} style={{height}} />;
}

export function Figure({name, height, children}: {name: string; height: number; children: React.ReactNode}) {
  return (
    <figure className={styles.chart}>
      <Fig name={name} height={height} />
      <div className={styles.note}>{children}</div>
    </figure>
  );
}

export function AgentKinds() {
  return (
    <div className={styles.cards}>
      <div><b>Interactive</b>Support agents, assistants, voice. They need to answer fast, handle a large volume of chats and be correct. A user is waiting and sees every mistake.</div>
      <div><b>Deep work</b>Coding, research. They can take their time, usually run on frontier models, have fewer sessions in total and can verify their own work.</div>
      <div><b>Background</b>Autonomous agents that work repeatedly on similar tasks, accumulate feedback and steer themselves toward a KPI. They usually run on mid-tier models, have a high volume of runs, and must learn from feedback.</div>
    </div>
  );
}

export function Requirements({children}: {children: React.ReactNode}) {
  const rows = [
    ['Time budget', 'Seconds; voice under 1 s', 'Minutes to hours', 'Nobody waiting'],
    ['Volume', 'Many runs; cost matters', 'Few; cost matters little', 'Thousands; cost matters most'],
    ['Model', 'Mid-tier', 'Frontier', 'Cheap'],
    ['Repetition', 'Often, same user', 'Sometimes', 'Constantly'],
    ['A wrong memory', 'The user sees it', 'The agent can check', 'Repeats silently, at scale'],
  ];
  return (
    <figure className={styles.chart}>
      <div className={styles.reqs}>
        <Fig name="radar" height={360} />
        <div className={`${styles.scroll} ${styles.table}`}>
          <table>
            <thead><tr><th>Requirement</th><th>Interactive</th><th>Deep work</th><th>Background</th></tr></thead>
            <tbody>{rows.map(([a, ...r]) => <tr key={a}><td>{a}</td>{r.map((c) => <td key={c}>{c}</td>)}</tr>)}</tbody>
          </table>
        </div>
      </div>
      <div className={styles.note}>{children}</div>
    </figure>
  );
}

export function ClExample() {
  return (
    <div className={`${styles.scroll} ${styles.table}`}>
      <table>
        <thead><tr><th></th><th>Raw log</th><th>Hindsight</th></tr></thead>
        <tbody>
          <tr>
            <td>Question 2, before the change: median price of electronics, in dollars</td>
            <td>Takes the median of <code>prc_usd</code>: 20.92. Wrong; the answer is 21.99.</td>
            <td>Same column, same 20.92. Same correction.</td>
          </tr>
          <tr>
            <td>Question 21, after the change: median list price of electronics with a catalog image</td>
            <td>Searches its log seven times and rereads its own question-2 session, correction included.</td>
            <td>Gets back, before it asks: <i>"The electronics table stores prc in cents."</i> <i>"To calculate 'listed price in dollars' for items_g2, use AVG(prc)/100 where prc &gt; 0."</i></td>
          </tr>
          <tr>
            <td>Its answer</td>
            <td className={styles.raww}>Reuses <code>prc_usd</code>: 20.95. Wrong; the answer is 22.09.</td>
            <td className={styles.hsw}>Uses <code>prc/100</code>: 21.99. Correct: CL Bench accepts answers within 1% of 22.09.</td>
          </tr>
        </tbody>
      </table>
    </div>
  );
}

export function Callout({children}: {children: React.ReactNode}) {
  return <div className={styles.callout}>{children}</div>;
}
