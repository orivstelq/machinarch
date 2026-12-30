import type { Frame } from './api';

export interface ChartRow {
  position: number;
  clock: number;
  label: string;
  gap: boolean;
  flag: boolean;
  regime: string;
  score: number | null;
  scoreReason?: string | null;
  threshold: number | null;
  signals: Record<string, number | null>;
  codes: Record<string, number>;
}

export function fromFrame(frame: Frame): ChartRow {
  return {
    position: frame.position, clock: frame.clock_s, label: frame.source_timestamp,
    gap: frame.gap || frame.acquisition_clock_regression,
    flag: Boolean(frame.measurement_reason || frame.flatline_mask ||
      Object.values(frame.quality_codes).some(code => code !== 0)),
    regime: frame.regime, score: frame.score, scoreReason: frame.score_unavailable_reason, threshold: frame.threshold,
    signals: frame.measurements, codes: frame.quality_codes,
  };
}

export function reduceRows(rows: ChartRow[], channels: string[], target = 640): ChartRow[] {
  if (rows.length <= target) return rows;
  const keep = new Set<number>([0, rows.length - 1]);
  for (let i = 1; i < rows.length; i++) {
    const a = rows[i - 1]!, b = rows[i]!;
    const exceeds = (row: ChartRow) => row.score !== null && row.threshold !== null && row.score > row.threshold;
    if (b.gap || b.clock <= a.clock || b.position !== a.position + 1 ||
      a.flag !== b.flag || a.regime !== b.regime || exceeds(a) !== exceeds(b) ||
      (a.score === null) !== (b.score === null) ||
      channels.some(key => (a.signals[key] == null) !== (b.signals[key] == null))) {
      keep.add(i - 1); keep.add(i);
    }
  }
  const metrics = [(row: ChartRow) => row.score, ...channels.map(key => (row: ChartRow) => row.signals[key])];
  const buckets = Math.max(1, Math.floor(target / (2 * metrics.length)));
  for (let part = 0; part < buckets; part++) {
    const start = Math.floor(part * rows.length / buckets);
    const end = Math.floor((part + 1) * rows.length / buckets);
    for (const metric of metrics) {
      let min = Infinity, max = -Infinity, lo = start, hi = start;
      for (let i = start; i < end; i++) {
        const candidate = metric(rows[i]!);
        if (candidate == null) continue;
        if (candidate < min) { min = candidate; lo = i; }
        if (candidate > max) { max = candidate; hi = i; }
      }
      keep.add(lo); keep.add(hi);
    }
  }
  return [...keep].sort((a, b) => a - b).map(i => rows[i]!);
}

export function chartSlots(rows: ChartRow[]): (ChartRow | null)[] {
  const result: (ChartRow | null)[] = [];
  let previous: ChartRow | undefined;
  for (const row of rows) {
    if (previous && (row.gap || row.clock <= previous.clock)) result.push(null);
    result.push(row);
    previous = row;
  }
  return result;
}
