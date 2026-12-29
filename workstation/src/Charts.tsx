import { useEffect, useMemo, useRef, useState } from 'react';
import type { PointerEvent } from 'react';
import type { Channel, Incident } from './api';
import type { ChartRow } from './chart-data';
import { useTheme } from './design';
import { channelName, clockLabel, displayName, number } from './format';

export type TraceOverlay = { label: string; rows: ChartRow[]; sameScoreScale: boolean };
type Domain = [number, number];
type Lane = { label: string; read(row: ChartRow): number | null; index: number; digital?: boolean };
type Selection = { first: number; last: number; left: number };
const EMPTY_OVERLAYS: TraceOverlay[] = [];
const EMPTY_INCIDENTS: Incident[] = [];
const LEFT = 74, RIGHT = 15, TOP = 5, RIBBON = 16;

function extent(rows: ChartRow[]): Domain | null {
  if (!rows.length) return null;
  let lo = rows[0]!.clock, hi = lo;
  for (const row of rows) { lo = Math.min(lo, row.clock); hi = Math.max(hi, row.clock); }
  return lo === hi ? [lo - .5, hi + .5] : [lo, hi];
}

function nearest(rows: ChartRow[], clock: number): ChartRow | undefined {
  let lo = 0, hi = rows.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (rows[mid]!.clock < clock) lo = mid + 1; else hi = mid;
  }
  const a = rows[lo - 1], b = rows[lo];
  return !a || (b && b.clock - clock < clock - a.clock) ? b : a;
}

function ink(style: CSSStyleDeclaration, name: string) {
  return style.getPropertyValue(name).trim();
}

function hatched(ctx: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, color: string) {
  if (w <= 0 || h <= 0) return;
  ctx.save();
  ctx.beginPath(); ctx.rect(x, y, w, h); ctx.clip();
  ctx.strokeStyle = color; ctx.globalAlpha = .33;
  ctx.beginPath();
  for (let start = x - h; start < x + w; start += 5) {
    ctx.moveTo(start, y + h); ctx.lineTo(start + h, y);
  }
  ctx.stroke(); ctx.restore();
}

function draw(
  canvas: HTMLCanvasElement, width: number, height: number, domain: Domain,
  lanes: Lane[], rows: ChartRow[], overlays: TraceOverlay[], incidents: Incident[],
  scoring: boolean, vertical: number, relative: boolean,
) {
  const dpr = Math.min(3, window.devicePixelRatio || 1);
  canvas.width = Math.round(width * dpr); canvas.height = Math.round(height * dpr);
  const context = canvas.getContext('2d');
  if (!context) return;
  const ctx = context;
  ctx.scale(dpr, dpr);
  const style = getComputedStyle(canvas);
  const color = (name: string) => ink(style, name);
  const muted = color('--ink-muted'), uncertain = color('--state-uncertain');
  const fault = color('--state-fault'), border = color('--border-hairline');
  const palette = ['--trace-primary', '--trace-secondary', '--trace-tertiary', '--trace-fourth'].map(color);
  const span = domain[1] - domain[0];
  const plotWidth = Math.max(1, width - LEFT - RIGHT);
  const x = (clock: number) => LEFT + (clock - domain[0]) * plotWidth / span;
  const laneHeight = (height - 26 - 2 * RIBBON) / Math.max(1, lanes.length);
  const visible = rows.filter(row => row.clock >= domain[0] && row.clock <= domain[1]);
  const visibleOverlays = overlays.map(overlay => overlay.rows.filter(row => row.clock >= domain[0] && row.clock <= domain[1]));
  const startAxis = TOP + lanes.length * laneHeight;
  ctx.fillStyle = color('--bg-plot'); ctx.fillRect(0, 0, width, height);
  ctx.font = '11px "IBM Plex Mono", monospace';
  ctx.textBaseline = 'middle';
  const ticks = Math.max(2, Math.min(8, Math.floor(plotWidth / 99)));
  for (let i = 0; i <= ticks; i++) {
    const time = domain[0] + span * i / ticks, px = x(time);
    ctx.strokeStyle = color('--gridline'); ctx.beginPath(); ctx.moveTo(px, TOP); ctx.lineTo(px, startAxis + 2 * RIBBON); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(px, startAxis + 2 * RIBBON); ctx.lineTo(px, startAxis + 2 * RIBBON + 4);
    ctx.strokeStyle = border; ctx.stroke();
    ctx.fillStyle = muted; ctx.textAlign = i === 0 ? 'left' : i === ticks ? 'right' : 'center';
    ctx.fillText(relative ? `${time > 0 ? '+' : ''}${number(time, 0)} s` : new Date(time * 1000).toISOString().slice(span >= 86400 ? 5 : 11, span >= 86400 ? 16 : 19), px, height - 8);
  }
  if (relative && domain[0] <= 0 && domain[1] >= 0) {
    ctx.save();
    ctx.setLineDash([3, 3]);
    ctx.strokeStyle = color('--ink-primary');
    ctx.beginPath(); ctx.moveTo(x(0), TOP); ctx.lineTo(x(0), startAxis); ctx.stroke();
    ctx.restore();
  }
  const threshold = visible.find(row => row.threshold != null)?.threshold;
  for (const lane of lanes) {
    const top = TOP + lane.index * laneHeight, bottom = top + laneHeight;
    const tall = Math.max(1, laneHeight - 24);
    const score = scoring && lane.index === 0;
    const comparable = (overlay: TraceOverlay) => !score || overlay.sameScoreScale;
    let min = Infinity, max = -Infinity;
    for (const row of [...visible, ...visibleOverlays.flatMap((data, i) => comparable(overlays[i]!) ? data : [])]) {
      const value = lane.read(row);
      if (value != null) { min = Math.min(min, value); max = Math.max(max, value); }
    }
    if (score && threshold != null) { min = Math.min(min, threshold); max = Math.max(max, threshold); }
    if (!Number.isFinite(min) || !Number.isFinite(max)) { min = 0; max = 1; }
    if (lane.digital) { min = 0; max = 1; }
    else {
      const center = (min + max) / 2, margin = Math.max(0.001, (max - min) * .56, Math.abs(center) * 1e-6) * vertical;
      min = center - margin; max = center + margin;
    }
    const y = (value: number) => top + 19 + tall * (max - value) / (max - min);
    ctx.textAlign = 'left'; ctx.fillStyle = color('--ink-primary'); ctx.fillText(lane.label, LEFT + 5, top + 10, plotWidth - 10);
    ctx.textAlign = 'right'; ctx.fillStyle = muted;
    for (const v of [min, max]) {
      ctx.fillText(Number(v.toPrecision(5)).toString(), LEFT - 6, y(v), LEFT - 8);
      ctx.strokeStyle = color('--gridline'); ctx.beginPath(); ctx.moveTo(LEFT, y(v)); ctx.lineTo(width - RIGHT, y(v)); ctx.stroke();
    }
    ctx.strokeStyle = border; ctx.beginPath(); ctx.moveTo(0, bottom); ctx.lineTo(width, bottom); ctx.stroke();
    ctx.save(); ctx.beginPath(); ctx.rect(LEFT, top + 17, plotWidth, laneHeight - 17); ctx.clip();
    if (score) {
      for (const event of incidents) {
        ctx.globalAlpha = .125; ctx.fillStyle = fault;
        ctx.fillRect(x(event.start), top + 17, Math.max(2, x(event.end) - x(event.start)), laneHeight - 17);
      }
      ctx.globalAlpha = 1;
      for (let i = 0; i < rows.length - 1; i++) {
        const row = rows[i]!, next = rows[i + 1]!;
        if (row.score == null && !next.gap && next.clock > row.clock) {
          const a = Math.max(LEFT, x(row.clock)), b = Math.min(width - RIGHT, x(next.clock));
          hatched(ctx, a, top + 17, b - a, laneHeight - 17, uncertain);
        }
      }
      if (threshold != null) {
        ctx.setLineDash([4, 3]); ctx.strokeStyle = color('--state-warning'); ctx.beginPath();
        ctx.moveTo(LEFT, y(threshold)); ctx.lineTo(width - RIGHT, y(threshold)); ctx.stroke(); ctx.setLineDash([]);
      }
    }
    const line = (data: ChartRow[], stroke: string, pattern: number[]) => {
      ctx.strokeStyle = stroke; ctx.lineWidth = 1.5; ctx.setLineDash(pattern); ctx.beginPath();
      let prev: ChartRow | undefined, lastY: number | null = null;
      for (const row of data) {
        const value = lane.read(row), px = x(row.clock);
        if (value == null) { prev = row; lastY = null; continue; }
        const py = y(value);
        if (!prev || lastY == null || row.gap || row.clock <= prev.clock) {
          ctx.moveTo(px, py); ctx.lineTo(px + .8, py);
        } else {
          if (lane.digital) ctx.lineTo(px, lastY);
          ctx.lineTo(px, py);
        }
        prev = row; lastY = py;
      }
      ctx.stroke();
    };
    overlays.forEach((overlay, i) => {
      if (comparable(overlay)) line(overlay.rows, palette[(i + 1) % palette.length]!, [3 + i, 4]);
    });
    line(rows, palette[lane.index % palette.length]!, []);
    ctx.setLineDash([2, 3]); ctx.strokeStyle = uncertain; ctx.lineWidth = 1;
    ctx.beginPath();
    for (const row of visible) if (row.gap) { ctx.moveTo(x(row.clock), top + 18); ctx.lineTo(x(row.clock), bottom); }
    ctx.stroke(); ctx.restore();
  }
  ctx.textAlign = 'right'; ctx.fillStyle = muted;
  ctx.fillText('Regime', LEFT - 6, startAxis + 8);
  ctx.fillText('Quality', LEFT - 6, startAxis + 24);
  ctx.save(); ctx.beginPath(); ctx.rect(LEFT, startAxis, plotWidth, 2 * RIBBON); ctx.clip();
  for (let i = 0; i < rows.length; i++) {
    const row = rows[i]!, next = rows[i + 1];
    const a = Math.max(LEFT, x(row.clock));
    const b = Math.min(width - RIGHT, next && !next.gap ? x(next.clock) : x(row.clock) + 2);
    if (b <= a || next?.clock === row.clock) continue;
    ctx.fillStyle = color(row.regime === 'loaded' ? '--ribbon-loaded' : '--ribbon-offloaded');
    ctx.fillRect(a, startAxis + 2, b - a, RIBBON - 4);
    if (row.regime === 'unknown' || row.regime === 'transition') hatched(ctx, a, startAxis + 2, b - a, RIBBON - 4, uncertain);
    const bad = Object.values(row.codes).some(code => code > 0);
    ctx.fillStyle = color(bad ? '--state-fault' : row.flag || row.gap ? '--state-warning' : '--ribbon-offloaded');
    ctx.fillRect(a, startAxis + 18, b - a, RIBBON - 4);
  }
  ctx.restore();
}

export function Charts({
  rows, channels, incidents = EMPTY_INCIDENTS, scoring = false, inspect, overlays = EMPTY_OVERLAYS,
  relative = false, selectedPosition, reset = 0, compact = false, title,
}: {
  rows: ChartRow[]; channels: Channel[]; incidents?: Incident[]; scoring?: boolean;
  inspect?: (row: ChartRow) => void; overlays?: TraceOverlay[]; relative?: boolean;
  selectedPosition?: number; reset?: number; compact?: boolean; title?: string;
}) {
  const theme = useTheme();
  const plot = useRef<HTMLCanvasElement>(null);
  const host = useRef<HTMLDivElement>(null);
  const drag = useRef<number | null>(null);
  const [width, resize] = useState(720);
  const [domain, setDomain] = useState<Domain | null>(null);
  const [vertical, setVertical] = useState(1);
  const [cursor, choose] = useState<number | null>(null);
  const [locked, lock] = useState(false);
  const [selection, select] = useState<Selection | null>(null);
  const [brush, useBrush] = useState(false);
  const ordered = useMemo(() => [...rows].sort((a, b) => a.clock - b.clock || a.position - b.position), [rows]);
  const full = useMemo(() => extent([...rows, ...overlays.flatMap(o => o.rows)]), [rows, overlays]);
  const active = domain && full && domain[1] > full[0] && domain[0] < full[1] ? domain : full;
  const lanes = useMemo<Lane[]>(() => [
    ...(scoring ? [{ label: 'Anomaly score', read: (row: ChartRow) => row.score }] : []),
    ...channels.map(channel => ({
      label: channelName(channel) + ` [${channel.unit}]`,
      read: (row: ChartRow) => row.codes[channel.name] ? null : row.signals[channel.name] ?? null,
      digital: channel.kind === 'digital',
    })),
  ].map((lane, index) => ({ ...lane, index })), [channels, scoring]);
  const height = Math.max(172, lanes.length * (compact ? 66 : 78) + 58);
  useEffect(() => {
    if (!host.current) return;
    const view = new ResizeObserver(([entry]) => { if (entry) resize(entry.contentRect.width); });
    view.observe(host.current); return () => view.disconnect();
  }, []);
  useEffect(() => { setDomain(null); setVertical(1); select(null); }, [reset]);
  useEffect(() => {
    if (plot.current && active && width > LEFT + RIGHT && lanes.length) {
      draw(plot.current, width, height, active, lanes, rows, overlays, incidents, scoring, vertical, relative);
    }
  }, [width, height, active, lanes, rows, overlays, incidents, scoring, vertical, relative, theme]);
  useEffect(() => {
    const node = plot.current;
    if (!node || !active || !full) return;
    function wheel(event: WheelEvent) {
      if ((!event.altKey && !event.shiftKey) || !active || !full || !node) return;
      event.preventDefault();
      const scale = event.deltaY > 0 ? 1.22 : .82;
      if (event.shiftKey) { setVertical(v => Math.max(.12, Math.min(8, v * scale))); return; }
      const ratio = Math.max(0, Math.min(1, (event.clientX - node.getBoundingClientRect().left - LEFT) / (width - LEFT - RIGHT)));
      const span = active[1] - active[0];
      const next = Math.max(span * .01, Math.min(full[1] - full[0], span * scale));
      if (next >= full[1] - full[0]) { setDomain(null); return; }
      const start = Math.max(full[0], Math.min(full[1] - next, active[0] + ratio * (span - next)));
      if (start + next > start) setDomain([start, start + next]);
    }
    node.addEventListener('wheel', wheel, { passive: false });
    return () => node.removeEventListener('wheel', wheel);
  }, [active, full, width]);
  const row = rows.find(item => item.position === (selectedPosition ?? cursor)) ??
    (relative ? nearest(ordered, 0) : rows.at(-1));
  const confirmation = relative ? ordered.find(item => item.clock === 0) : undefined;
  const crosshair = row && active ? LEFT + (row.clock - active[0]) / (active[1] - active[0]) * (width - LEFT - RIGHT) : -1;
  const timeAt = (position: number) => active
    ? active[0] + Math.max(0, Math.min(1, (position - LEFT) / (width - LEFT - RIGHT))) * (active[1] - active[0])
    : 0;
  const localX = (e: PointerEvent<HTMLCanvasElement>) => e.clientX - e.currentTarget.getBoundingClientRect().left;
  function pick(item: ChartRow) { choose(item.position); inspect?.(item); }
  function move(event: PointerEvent<HTMLCanvasElement>) {
    const x = localX(event);
    if (drag.current != null) {
      select({ first: timeAt(Math.min(x, drag.current)), last: timeAt(Math.max(x, drag.current)), left: Math.min(x, drag.current) });
    } else if (!locked && x >= LEFT) {
      const item = nearest(ordered, timeAt(x));
      if (item && item.position !== row?.position) pick(item);
    }
  }
  const label = (item: ChartRow) => relative ? `${item.clock > 0 ? '+' : ''}${number(item.clock, 2)} s · ${clockLabel(item.label)}` : clockLabel(item.label);
  return <section className="chart-wrap" aria-label="Synchronized chart panes">
    <div className="panel-head"><h2>{title ?? (scoring ? 'Synchronized replay' : 'Channel plots')}</h2>
      <div className="inline">
        <span className="count mono" data-retained={rows.length} data-plotted={rows.length}>{rows.length.toLocaleString()} observations</span>
        {confirmation && <button className="compact" aria-label="Inspect detector confirmation" onClick={() => {
          pick(confirmation); lock(true); select(null);
          if (domain && (domain[0] > 0 || domain[1] < 0)) setDomain(null);
        }}>t = 0</button>}
        <button className="compact" aria-pressed={locked} disabled={!rows.length} onClick={() => lock(!locked)}>{locked ? 'Unlock cursor' : 'Lock cursor'}</button>
        <button className="compact" aria-pressed={brush} disabled={rows.length < 2} onClick={() => { useBrush(!brush); select(null); }}>Brush</button>
        <button className="compact" disabled={!active} onClick={() => { setDomain(null); setVertical(1); select(null); }}>Reset zoom</button>
      </div></div>
    <div className="plot-area" ref={host}>
      {!active || !lanes.length ? <p className="chart-empty">{active ? 'Select signals to plot.' : 'No observations in this view.'}</p> :
        <canvas className="plot" ref={plot} style={{ height }} role="img" aria-label={lanes.map(lane => lane.label).join(', ')}
          onPointerDown={event => { if (event.button === 0) { drag.current = localX(event); event.currentTarget.setPointerCapture(event.pointerId); } }}
          onPointerMove={move}
          onPointerCancel={() => { drag.current = null; select(null); }}
          onLostPointerCapture={() => { drag.current = null; }}
          onPointerUp={event => {
            const start = drag.current;
            drag.current = null;
            if (start == null) return;
            const stop = localX(event);
            if (Math.abs(start - stop) > 5) {
              if (!brush) {
                const lo = timeAt(Math.min(start, stop)), hi = timeAt(Math.max(start, stop));
                if (hi > lo) setDomain([lo, hi]);
                select(null);
              }
            } else {
              const item = nearest(ordered, timeAt(stop));
              if (item) { pick(item); lock(true); }
              select(null);
            }
          }} />}
      {active && crosshair >= LEFT && crosshair <= width - RIGHT && <i className="plot-cursor" style={{ left: crosshair }} aria-hidden="true" />}
      {active && selection && <i aria-hidden="true" className="plot-selection"
        style={{ left: selection.left, width: (selection.last - selection.first) * (width - LEFT - RIGHT) / (active[1] - active[0]) }} />}
    </div>
    <div className="chart-foot">
      <label>Inspect observation <input type="range" min="0" max={Math.max(0, rows.length - 1)} value={row ? rows.indexOf(row) : 0}
        disabled={!rows.length} onChange={event => { const item = rows[Number(event.currentTarget.value)]; if (item) { pick(item); lock(true); } }} /></label>
      <span className="mono">{row ? label(row) : 'No observation'}</span>
    </div>
    {selection && <p className="note mono">Range {number(selection.last - selection.first, 2)} s</p>}
    {row && <div className="chart-values" role="group" aria-label="Selected numerical values">
      {lanes.map(lane => <span key={lane.index}>{lane.label} <strong>{number(lane.read(row), 5)}</strong></span>)}
      {scoring && row.score == null && <span>Score unavailable · {displayName(row.scoreReason ?? 'reason_unreported')}</span>}
      <span>{displayName(row.regime)} · {row.gap ? 'Clock discontinuity' : row.flag ? 'Quality flagged' : 'No quality flags'}</span>
    </div>}
    {!!overlays.length && <div className="chart-values">{overlays.map((overlay, i) =>
      <span key={overlay.label}><b>{i + 1} · Dashed</b> {overlay.label}{!overlay.sameScoreScale && ' · Signals only'}</span>)}</div>}
  </section>;
}
