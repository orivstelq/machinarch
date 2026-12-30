import { collectorSelection, matchesSelection, replaySelection } from './case-links';
import { useEffect, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import type { components } from './api.generated';
import type { Channel, Incident, Receipt, ReviewPage, SavedReview } from './api';
import { Charts } from './Charts';
import type { TraceOverlay } from './Charts';
import type { ChartRow } from './chart-data';
import { EngineeringSplit } from './design';
import { channelName, clockText, detectorName, displayName, number, quality, short } from './format';
import { ReportDownload, ReviewEditor } from './Reviews';
import { workbench } from './store';
import { Empty, PageTitle, Panel, Table, Values, useReport, useWorkbench } from './ui';

type Context = components['schemas']['CaseContext'];
type Monitor = components['schemas']['MonitorStatus'];
type LiveHistory = components['schemas']['History'];
const REVIEWS = '/api/v1/incident-reviews';
const CASES = '/api/v1/cases';
const RECONSTRUCTION_TIMEOUT = 195_000;
const INITIAL = ['tp3', 'motor_current', 'oil_temperature'];

function samples(context: Context): ChartRow[] {
  return context.rows.map(row => ({
    position: row.position, clock: row.clock_s - context.onset, label: row.source_timestamp,
    signals: row.measurements, codes: row.quality_codes, score: row.score, scoreReason: row.score_unavailable_reason, threshold: row.threshold,
    flag: Boolean(row.flatline_mask || Object.values(row.quality_codes).some(code => code)), regime: row.regime, gap: row.gap,
  }));
}

function Deviations({ rows, channels, context }: { rows: ChartRow[]; channels: Channel[]; context: Context | null }) {
  const onset = rows.find(row => row.clock === 0);
  const rank = Object.entries(context?.rows.find(row => row.clock_s === context.onset)?.attribution ?? {}).sort((a, b) => b[1] - a[1]);
  function signed(value: number | null) { return value == null ? 'Unavailable' : `${value > 0 ? '+' : ''}${number(value, 5)}`; }
  return <Panel title="Evidence & deviation matrix">
    <Table label="Observed deviations by signal" headers={['Channel [unit]', 'Pre-confirmation median / IQR', 'At confirmation', 'Peak signed deviation', 'Quality', 'Contribution rank']}>
      {channels.map(channel => {
        const key = channel.name;
        const baseline = rows.flatMap(row => row.clock < 0 && !row.codes[key] && row.signals[key] != null ? [row.signals[key]!] : []).sort((a, b) => a - b);
        const median = baseline.length ? (baseline[Math.floor((baseline.length - 1) / 2)]! + baseline[Math.floor(baseline.length / 2)]!) / 2 : null;
        const iqr = baseline.length > 1 ? baseline[Math.floor((baseline.length - 1) * .75)]! - baseline[Math.floor((baseline.length - 1) * .25)]! : null;
        const observed = onset && !onset.codes[key] ? onset.signals[key] ?? null : null;
        const span = (context?.end ?? 0) - (context?.onset ?? 0);
        const deltas = median == null ? [] : rows.flatMap(row => row.clock >= 0 && row.clock <= span &&
          !row.codes[key] && row.signals[key] != null ? [row.signals[key]! - median] : []);
        const peak = deltas.reduce<number | null>((best, v) => best == null || Math.abs(v) > Math.abs(best) ? v : best, null);
        const position = rank.findIndex(([name]) => name === key);
        return <tr key={key}><td>{channelName(channel)} [{channel.unit}]</td>
          <td className="mono">{number(median)} / {number(iqr)}<small>{baseline.length} valid observations</small></td>
          <td className="mono">{number(observed)}</td><td className="mono">{signed(peak)}</td>
          <td>{onset?.codes[key] == null ? 'Unreported' : quality[onset.codes[key]!]}</td>
          <td>{position >= 0 ? position + 1 : 'Unavailable'}</td></tr>;
      })}
    </Table>
    <p className="note">Signed excursions use valid readings before detector confirmation in this window. Those readings may already include an abnormal condition. Contribution ranks describe the score only.</p>
  </Panel>;
}

function LiveContext({ incident, monitor }: { incident: NonNullable<Monitor['incidents']>[number]; monitor: Monitor }) {
  const state = useWorkbench();
  const [left, setLeft] = useState(300);
  const inventory = useReport<LiveHistory>(monitor.binding ? `/api/v1/intake/devices/${monitor.binding.device}/samples` : null,
    { after_ms: (incident.start - left) * 1000 - 1, around_ms: incident.start * 1000, limit: 128 });
  const rows = useMemo<ChartRow[]>(() => {
    const scores = new Map(monitor.items?.map(row => [row.event_ms, row]));
    return (inventory.value?.items ?? []).map(row => ({
      position: row.event_ms, clock: row.event_ms / 1000 - incident.start, label: new Date(row.event_ms).toISOString(),
      signals: Object.fromEntries(Object.entries(row.readings).map(([key, item]) => [key, item.value])),
      codes: Object.fromEntries(Object.entries(row.readings).map(([key, item]) => [key, { valid: 0, missing: 1, invalid_digital: 4, out_of_range: 5 }[item.status]])),
      scoreReason: scores.get(row.event_ms)?.reason ?? 'outside_retained_score_history',
      score: scores.get(row.event_ms)?.score ?? null, threshold: monitor.threshold ?? null,
      regime: scores.get(row.event_ms)?.regime ?? 'unknown', gap: row.gap_ms !== null,
      flag: Object.values(row.readings).some(reading => reading.status !== 'valid' || reading.flatline),
    }));
  }, [inventory.value, incident.start, monitor]);
  return <div className="stack">
    <Panel title={`Collector incident ${incident.id}`}>
      <div className="toolbar"><label>Context before confirmation<select value={left} onChange={e => setLeft(Number(e.currentTarget.value))}>
        <option value="0">None</option><option value="60">1 minute</option><option value="300">5 minutes</option>
      </select></label><Link to={`/workstation?source=live&device=${monitor.binding?.device ?? ''}`}>Open live source</Link></div>
      <Values data={{ device: monitor.binding?.device, detector: monitor.binding?.detector,
        confirmation_utc: clockText(incident.start, true), frozen_threshold: monitor.threshold,
        before_confirmation: rows.filter(row => row.clock < 0).length,
        at_or_after: rows.filter(row => row.clock >= 0).length, scored: rows.filter(row => row.score != null).length }} />
      <p className="note">Zero marks detector confirmation. Up to 64 earlier samples and 128 total. Scores outside the retained monitor window are unavailable.</p>
    </Panel>
    {inventory.loading ? <p className="note" role="status">Reading collector history…</p> : inventory.error ? <p role="alert">{inventory.error}</p>
      : !rows.some(row => row.clock === 0) ? <p role="alert">Confirmation is missing from the finalized log. Refresh evidence.</p>
      : <Charts title="Collector incident context" rows={rows} relative channels={state.engine?.channels.filter(c => INITIAL.includes(c.name) &&
        rows.some(row => c.name in row.signals)) ?? []} scoring
        incidents={[{ ...incident, start: 0, end: incident.end - incident.start }]} />}
  </div>;
}

export default function CasesMode() {
  const { session, incidents, busy, engine } = useWorkbench();
  const [params, set] = useSearchParams();
  const [revision, refresh] = useState(0), [page, nextPage] = useState(0);
  const [filter, setFilter] = useState('all');
  const [before, beforeSpan] = useState(1800), [after, afterSpan] = useState(900);
  const [comparison, compare] = useState<string[]>([]);
  const [overlays, setOverlays] = useState<TraceOverlay[]>([]);
  const [overlayStatus, comparisonStatus] = useState('');
  const [visible, show] = useState(INITIAL);
  const [receipt, setReceipt] = useState<Receipt | null>(null);
  const [note, setNote] = useState('');
  const bundle = params.get('bundle');
  const liveId = params.get('live');
  const inventory = useReport<ReviewPage>(REVIEWS, { offset: page, limit: 8, revision });
  const monitor = useReport<Monitor | null>('/api/v1/intake/monitor', { revision });
  const binding = monitor.value?.binding;
  const activeLive = binding && monitor.value?.incidents?.find(item =>
    matchesSelection(params, collectorSelection(binding, item)));
  const incidentId = params.get('incident');
  const current = incidentId ? incidents.find(item =>
    session && matchesSelection(params, replaySelection(session, item.id))) : incidents[0];
  const saved = useReport<SavedReview>(bundle ? `${REVIEWS}/${bundle}` : null, { revision });
  const contextPath = bundle ? `${CASES}/saved/${bundle}` : !liveId && session && current ? `${CASES}/replay/${session.id}/${current.id}` : null;
  const context = useReport<Context>(contextPath, { before, after, revision,
    ...(bundle ? {} : { generation: session?.generation ?? 1 }) }, RECONSTRUCTION_TIMEOUT);
  const asset = context.value?.dataset;
  const run = context.value?.run;
  const detector = context.value?.detector;
  const onset = context.value?.onset;
  const end = context.value?.end;
  const choices = inventory.value?.items.filter(item => item.bundle !== bundle &&
    (asset === 'metropt3' ? item.source_clock === 'source_local' : item.source_clock === 'synthetic_utc')) ?? [];
  useEffect(() => {
    const abort = new AbortController();
    setOverlays([]); comparisonStatus('');
    if (!comparison.length || !asset) return;
    comparisonStatus('Verifying comparison traces…');
    async function loadComparisons() {
      const verified: TraceOverlay[] = [];
      for (const id of comparison) {
        if (abort.signal.aborted) return;
        try {
          const item = await workbench.api.read<Context>(`${CASES}/saved/${id}`, { before, after }, abort.signal, RECONSTRUCTION_TIMEOUT);
          if (item.dataset === asset) verified.push({
            label: short(id), rows: samples(item), sameScoreScale: item.run === run && item.detector === detector,
          });
        } catch {
          // Other verified traces are still useful if one artifact cannot be read.
        }
      }
      if (abort.signal.aborted) return;
      setOverlays(verified);
      comparisonStatus(verified.length === comparison.length ? '' : 'One or more comparison traces were unavailable or used a different dataset.');
    }
    void loadComparisons();
    return () => abort.abort();
  }, [asset, run, detector, comparison, before, after, revision]);
  const rows = useMemo(() => context.value ? samples(context.value) : [], [context.value]);
  const channels = useMemo(() => engine?.channels.filter(c => visible.includes(c.name) && rows.some(row => c.name in row.signals)) ?? [], [engine, visible, rows]);
  const spans = useMemo<Incident[]>(() => onset != null && end != null ? [{
    id: 0, state: 'finalized', start: 0, end: end - onset, segment: 0, first_row: 0, last_row: 0,
  }] : [], [onset, end]);
  function select(to: Record<string, string>) { set(to); compare([]); setNote(''); }
  async function exportCurrent() {
    if (!current || !session) return;
    const result = await workbench.export(current, session.generation);
    if (result) { setReceipt(result); select({ bundle: result.bundle }); refresh(v => v + 1); }
  }
  const replayList = incidents.filter(item => filter === 'all' || (filter === 'active' && item.state !== 'finalized') || (filter === 'needs_review'));
  const savedList = inventory.value?.items.filter(item => filter === 'all' || (filter === 'needs_review' && item.state !== 'reviewed') || item.classification === filter) ?? [];
  const liveList = (filter === 'all' || filter === 'active')
    ? (monitor.value?.incidents ?? []).filter(item => filter !== 'active' || item.state !== 'finalized') : [];
  return <main id="main">
    <PageTitle title="Cases" detail="Replay and collector incidents · confirmation-aligned evidence and engineering review">
      <button onClick={() => refresh(v => v + 1)}>Refresh evidence</button>
    </PageTitle>
    <EngineeringSplit left={<div className="stack">
      <Panel title="Incident queue">
        <div className="toolbar"><label>Filter<select value={filter} onChange={e => setFilter(e.currentTarget.value)}>
          {[['all', 'All cases'], ['active', 'Active'], ['needs_review', 'Needs review'], ['mechanical_fault', 'Mechanical fault'],
            ['process_upset', 'Process upset'], ['sensor_fault', 'Sensor fault'], ['false_alarm', 'False alarm']].map(([key, label]) =>
            <option key={key} value={key}>{label}</option>)}</select></label></div>
        <div className="case-queue">
          {!!replayList.length && <p className="note section-label">Replay · Generation {session?.generation}</p>}
          {replayList.map(item => <button className="queue-entry" key={item.id} aria-pressed={!bundle && !liveId && item.id === current?.id}
            onClick={() => session && select(replaySelection(session, item.id))}><strong>#{item.id} · {displayName(item.state)}</strong>
            <small className="mono">{clockText(item.start, session?.dataset === 'synthetic')}</small><small>{number(item.end - item.start, 0)} s observed</small></button>)}
          {liveList.map(item =>
            <button className="queue-entry" key={item.id} aria-pressed={activeLive?.id === item.id} onClick={() => binding && select(collectorSelection(binding, item))}>
              <strong>Collector #{item.id} · {displayName(item.state)}</strong><small>{monitor.value?.binding?.device}</small><small className="mono">{clockText(item.start, true)}</small>
            </button>)}
          {!!savedList.length && <p className="note section-label">Verified saved cases</p>}
          {savedList.map(item => <button className="queue-entry" key={item.bundle} aria-pressed={bundle === item.bundle}
            onClick={() => select({ bundle: item.bundle })}><strong>#{item.incident.id} · {displayName(item.state)}</strong>
            <small className="mono">{clockText(item.incident.start, item.source_clock === 'synthetic_utc')}</small><small className="mono">{short(item.bundle)}</small></button>)}
          <div className="pager">{page > 0 && <button onClick={() => nextPage(page - 8)}>Previous bundles</button>}
            {page + 8 < (inventory.value?.total ?? 0) && <button onClick={() => nextPage(page + 8)}>Next bundles</button>}</div>
          {inventory.loading && <p className="note" role="status">Verifying bundle inventory…</p>}
          {inventory.error && <p className="note" role="alert">{inventory.error}</p>}
          {!!inventory.value?.unavailable.length && <p role="alert" className="note">Some saved bundles did not verify.</p>}
          {monitor.error && <p className="note" role="alert">Collector incidents could not be refreshed.</p>}
          {!replayList.length && !savedList.length && !liveList.length && !inventory.loading && !monitor.loading && <Empty>No cases on this page match the filter.</Empty>}
        </div>
      </Panel>
    </div>} right={<Panel title="Engineering review">
      {saved.loading && <p className="note" role="status">Verifying saved evidence…</p>}
      {saved.error && <p className="note" role="alert">{saved.error}</p>}
      {saved.value ? <>
        <div className="panel-content"><strong>Saved review</strong>{note && <p role="status">{note}</p>}</div>
        <ReviewEditor key={`${saved.value.bundle}:${saved.value.revision}`} item={saved.value}
          onSave={() => { setNote('Review saved.'); refresh(v => v + 1); }} reload={() => refresh(v => v + 1)} />
        <ReportDownload key={saved.value.bundle} bundle={saved.value.bundle} />
        <details><summary>Review history · {saved.value.history?.length ?? 0}</summary>
          {saved.value.history?.map(entry => <div key={entry.revision} className="note">
            <span className="mono">{entry.stamp}</span><p>{displayName(entry.classification)} · {entry.confidence}{entry.subsystem && ` · ${entry.subsystem}`}</p>{entry.note && <p>{entry.note}</p>}
          </div>)}
        </details>
        <details><summary>Evidence identity</summary><Values data={{ bundle, 'Manifest SHA-256': saved.value.manifest_sha256,
          incident: saved.value.incident.id, session: saved.value.session, generation: saved.value.generation,
          verified_rows: saved.value.rows, format: saved.value.version, revision: saved.value.revision }} /></details>
      </> : !liveId && current && !bundle ? <>
        <Values data={{ observed_duration_s: current.end - current.start, source_rows: `${current.first_row} – ${current.last_row}`,
          model: session && detectorName(session.detector), state: current.state }} />
        <div className="panel-actions"><button className="primary" disabled={Boolean(busy)} onClick={() => void exportCurrent()}>Export evidence</button></div>
        <p className="note">Save and verify the bounded evidence bundle before recording a persistent review.</p>
      </> : <Empty>Saved replay evidence is required for persistent triage.</Empty>}
      {receipt && bundle === receipt.bundle && <div className="receipt" role="status"><strong>Evidence exported</strong><p className="mono">{receipt.bundle}</p></div>}
    </Panel>}>
      {liveId ? activeLive && monitor.value ? <LiveContext key={activeLive.id} incident={activeLive} monitor={monitor.value} />
        : <Panel title="Collector incident">{monitor.loading ? <p className="note" role="status">Reading collector incidents…</p>
          : <Empty>The collector binding or confirmation is no longer available. Select an incident from the current queue.</Empty>}</Panel> : <>
        <Panel title="Incident context · confirmation at t = 0">
          {context.value && <p className="note mono">Confirmed {clockText(context.value.onset, asset === 'synthetic')} · {asset === 'metropt3' ? 'civil source clock' : 'Synthetic UTC'} · {detectorName(context.value.detector)} · {short(run)} · {rows.filter(item => item.score != null).length} / {rows.length} scored</p>}
          <div className="toolbar">
            <label>Before confirmation<select value={before} onChange={e => beforeSpan(Number(e.currentTarget.value))}>
              <option value="300">5 min</option><option value="900">15 min</option><option value="1800">30 min</option></select></label>
            <label>After confirmation<select value={after} onChange={e => afterSpan(Number(e.currentTarget.value))}>
              <option value="300">5 min</option><option value="900">15 min</option><option value="1800">30 min</option></select></label>
            {context.value && <span className="tag">{context.value.basis === 'verified_bundle' ? 'Verified bundle · no pre-confirmation samples' : 'Verified run reconstruction'}</span>}
          </div>
          {context.value && <div className="toolbar">{engine?.channels.filter(c => rows.some(row => c.name in row.signals)).map(channel =>
            <label key={channel.name} className="check-row"><input type="checkbox" checked={visible.includes(channel.name)}
              disabled={visible.length >= 6 && !visible.includes(channel.name)} onChange={() => show(visible.includes(channel.name) ? visible.filter(v => v !== channel.name) : [...visible, channel.name])} />{channelName(channel)}</label>)}</div>}
          {!!choices.length && asset && <details><summary>Compare historical incidents at t = 0 · {comparison.length} / 4</summary>
            <div className="toolbar">{choices.map(item => <label className="check-row" key={item.bundle}><input type="checkbox"
              checked={comparison.includes(item.bundle)} disabled={comparison.length >= 4 && !comparison.includes(item.bundle)}
              onChange={() => compare(comparison.includes(item.bundle) ? comparison.filter(id => id !== item.bundle) : [...comparison, item.bundle])} />
              {short(item.bundle)} · {clockText(item.incident.start, item.source_clock === 'synthetic_utc')}</label>)}</div>
          </details>}
          {overlayStatus && <p className="note" role="status">{overlayStatus}</p>}
        </Panel>
        {context.loading ? <p className="notice" role="status">Reading observations around confirmation…</p>
          : context.error ? <p className="notice" role="alert">{context.error}</p> : rows.length
            ? <><Charts key={`${contextPath}:${before}:${after}`} title="Confirmation-aligned signals" rows={rows}
              relative scoring channels={channels} incidents={spans} overlays={overlays} compact />
              {context.value?.truncated && <p className="note">The observation cap clipped this interval. Choose a shorter context window.</p>}
              <Deviations rows={rows} channels={channels} context={context.value} /></>
            : <Empty>{incidentId ? 'This incident is unavailable in the current replay generation. Select it again from the queue.' : 'Select a retained incident or a verified saved case.'}</Empty>}
      </>}
    </EngineeringSplit>
  </main>;
}
