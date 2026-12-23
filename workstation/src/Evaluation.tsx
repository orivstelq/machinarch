import { useState } from 'react';
import { dict, detectorName, displayName, clockText, number, short } from './format';
import { Details, Empty, Panel, Table, Values, useReport } from './ui';
import type { RunMetadata } from './api';

const CASES = [
  { id: 'metropt3-original', name: 'MetroPT-3', comparison: '037be710afe14479a353cd0a47294f11', case: 'original' },
  { id: 'synthetic-original', name: 'Original synthetic', comparison: 'efb0cfa3ffd14c7daf216478ea6429c2', case: 'original' },
  { id: 'synthetic-process-v1-seed-91027', name: 'Fresh synthetic holdout', comparison: 'efb0cfa3ffd14c7daf216478ea6429c2', case: 'fresh' },
] as const;

export const CLOCK_ASSUMPTION = 'metropt3-same-source-civil-clock-inclusive-end-minute-v1';
export function metric(x: unknown, reason: string) {
  return typeof x === 'number' && Number.isFinite(x)
    ? <span className="mono">{number(x, 4)}</span>
    : <span className="muted" title={reason} aria-label={"Unavailable. " + reason}>Unavailable</span>;
}

export default function Evaluation() {
  const [tab, setTab] = useState(0);
  const [detector, setDetector] = useState<string | null>(null);
  const current = CASES[tab] ?? CASES[0];
  const reports = useReport<{ comparison_ids: string[] }>('/api/v1/benchmarks', { limit: 32 });
  const found = reports.value?.comparison_ids.includes(current.comparison) ?? false;
  const saved = useReport<{ report: unknown }>(found ? '/api/v1/benchmarks' : null, { comparison: current.comparison });
  const report = dict(saved.value?.report);
  const result = dict(dict(report.cases)[current.case]);
  const detectors = dict(result.detectors);
  const names = Object.keys(detectors);
  const selected = detector && names.includes(detector) ? detector : names[0];
  const row = dict(detectors[selected ?? '']);
  const real = tab === 0;
  const events = dict(real ? row.conditional_source_local : row.synthetic_metrics);
  const modelRun = selected?.startsWith('tcn-autoencoder-')
    ? dict(report.neural_runs)[selected.slice(-4)] : report.classical_run;
  const metadata = useReport<RunMetadata>(typeof modelRun === 'string' && /^[a-f0-9]{32}$/.test(modelRun)
    ? '/api/v1/runs/' + modelRun : null);
  const model = dict(metadata.value?.models[selected?.startsWith('tcn-autoencoder-') ? 'tcn-autoencoder' : (selected ?? '')]);
  const annotations = typeof events.assumption === 'string' ? events.assumption : CLOCK_ASSUMPTION;
  const unavailable = real ? 'Authoritative labels are unavailable for MetroPT-3.' : 'This metric is unavailable in the verified saved report.';
  const reason = real ? 'The source clock and interval endpoints are unresolved.' : 'VUS-PR is evaluated only on the frozen contiguous slice.';

  return <>
    <div className="toolbar"><h2>Accepted frozen comparisons</h2>
      <span className="tag">{real ? 'Industrial benchmark' : 'Synthetic process'}</span>
    </div>
    <div className="tabs" aria-label="Benchmark">
      {CASES.map((item, index) => <button key={item.id} aria-pressed={index === tab} onClick={() => { setTab(index); setDetector(null); }}>{item.name}</button>)}
    </div>
    <p className="notice">{real
      ? 'MetroPT-3 authoritative event accuracy is unavailable. Exploratory event matches assume compatible civil clocks and an inclusive end minute.'
      : tab === 1 ? 'Original synthetic benchmark with known generator labels. This benchmark was previously examined.'
        : 'Fresh synthetic holdout with seed 91027. Results describe this generator realization.'}
      {real && <span className="mono assumption">{annotations}</span>}
    </p>
    <Panel title={current.name + ' comparison'} extra={names.length ? <span className="count mono">{names.length} detectors</span> : null}>
      {reports.loading || saved.loading ? <Empty>Loading the verified comparison.</Empty>
        : !names.length ? <Empty>{reports.error || saved.error ? 'The verified comparison could not be read.' : 'No accepted comparison is available in this local registry.'}</Empty>
        : <Table label="Detector comparison" headers={['Detector', 'Scored / total', 'Incidents', 'Incidents/day', 'Average precision', 'Trapezoidal PR-AUC', 'VUS-PR slice', real ? 'Conditional confirmations' : 'New confirmations']}>
          {names.map(name => {
            const line = dict(detectors[name]), metrics = dict(real ? line.conditional_source_local : line.synthetic_metrics);
            return <tr key={name} className={selected === name ? 'selected' : undefined}>
              <td><button className="table-link" aria-pressed={selected === name} onClick={() => setDetector(name)}>{detectorName(name)}</button></td>
              <td className="mono">{number(line.scored_rows, 0)} / {number(result.test_rows, 0)}</td>
              <td className="mono">{number(line.alarms, 0)}</td><td className="mono">{number(line.alarms_per_observed_day)}</td>
              <td>{metric(metrics.average_precision, unavailable)}</td>
              <td>{metric(metrics.trapezoidal_pr_auc, unavailable)}</td>
              <td>{metric(metrics.vus_pr_frozen_slice, reason)}</td>
              <td>{metric(metrics.new_post_onset_confirmations, unavailable)}</td>
            </tr>;
          })}
        </Table>}
    </Panel>
    {selected && <div className="secondary-grid">
      <Panel title={detectorName(selected) + ' · regime results'}>
        <Table label="Operating regime metrics" headers={['Regime', 'Scored observations', 'Incidents']}>
          {Object.entries(dict(row.by_regime)).map(([name, data]) =>
            <tr key={name}><td>{displayName(name)}</td>
              <td className="mono">{number(dict(data).scored, 0)}</td>
              <td className="mono">{number(dict(data).incidents, 0)}</td></tr>)}
        </Table>
        <Details data={dict(row.common_coverage)} />
      </Panel>
      <Panel title="Saved execution measurements">
        {!metadata.value ? <Empty>{metadata.loading ? 'Loading selected run measurements.' : 'Run measurements are unavailable.'}</Empty>
          : <Values data={{ run: short(metadata.value.id), seed: metadata.value.training_seed, artifact_bytes: model.bytes,
            training_seconds: model.fit_seconds ?? dict(metadata.value.training).training_seconds ?? dict(metadata.value.training).seconds,
            validation_rows_per_second: dict(metadata.value.validation).rows_per_second,
            single_window_ms: dict(model.latency_ms).single_window_median_ms,
            full_batch_ms: dict(model.latency_ms).full_batch_median_ms }} />}
      </Panel>
    </div>}
    {selected && <Panel title={real ? 'Conditional source-local event results' : 'Event results'} extra={<span className="tag">{real ? 'Exploratory' : 'Synthetic truth'}</span>}>
      {Array.isArray(events.events) && events.events.length ? <Table label="Saved event outcomes" headers={['Event', 'Start', 'Status', 'Scored rows', 'First new confirmation (s)']}>
        {events.events.map((item: unknown, i: number) => {
          const event = dict(item);
          return <tr key={i}><td>{displayName(String(event.event))}</td>
            <td className="mono">{clockText(typeof event.start_clock_s === 'number' ? event.start_clock_s : null, !real)}</td>
            <td>{displayName(String(event.status))}</td><td className="mono">{number(event.scored_rows, 0)}</td>
            <td className="mono">{number(event.first_new_confirmation_seconds)}</td></tr>;
        })}
      </Table> : <Empty>{unavailable}</Empty>}
      <Values data={{ scorable_events: events.scorable_events, new_confirmations: events.new_post_onset_confirmations,
        preexisting_overlap: events.preexisting_overlapping_alarms, event_recall: events.new_confirmation_event_recall }} />
    </Panel>}
    <Panel title="Metric definitions">
      <ul className="definitions">
        <li>Average precision weights precision by recall increments. Trapezoidal PR-AUC integrates between curve points and can assign a different value to tied scores.</li>
        <li>Frozen-slice VUS-PR describes one contiguous labeled slice. It does not characterize the full replay.</li>
        <li>Ranking metrics describe score separation. Operational detection uses frozen thresholds, persistence, and incident timing.</li>
        <li>Observed alarms count incidents per eligible observed day. Alarms outside documented MetroPT-3 intervals lack verified false-alarm labels.</li>
        <li>The fresh synthetic holdout uses a separate generator seed. It does not change the original industrial or synthetic benchmark.</li>
      </ul>
    </Panel>
  </>;
}
