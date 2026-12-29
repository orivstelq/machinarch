import { replaySelection } from './case-links';
import { useEffect, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import type { Channel, Control, Frame, RunMetadata, Session, SessionOpen } from './api';
import { Charts } from './Charts';
import type { ChartRow } from './chart-data';
import { fromFrame } from './chart-data';
import { EngineeringSplit, keyboardTarget } from './design';
import { channelName, clockLabel, detectorName, dict, displayName, number, quality } from './format';
import { IncomingTelemetry } from './IncomingTelemetry';
import Telemetry from './Telemetry';
import { LocalHistory } from './RegistryMode';
import { workbench } from './store';
import { Empty, PageTitle, Panel, Table, Values, useReport, useWorkbench } from './ui';

const SIGNALS = ['tp3', 'oil_temperature', 'motor_current'];
const SPEEDS: Session['speed'][] = ['1x', '10x', '100x', 'unpaced'];
const tabs = ['Attribution', 'Quality', 'Drift', 'Model'] as const;
type InspectorTab = (typeof tabs)[number];
type Recommendation = { run: string; detector: string; observed_days: number; incidents_per_day: number; threshold: number };

export function SignalTree({ channels, selected, choose, row, rows }: {
  channels: Channel[]; selected: string[]; choose(signal: string): void; row?: ChartRow; rows: ChartRow[];
}) {
  const groups = new Map<string, Channel[]>();
  for (const channel of channels) {
    const name = channel.kind === 'digital' ? 'Discrete state' : channel.unit === 'bar' ? 'Pressure' :
      channel.unit === 'degC' ? 'Thermal' : channel.unit === 'A' ? 'Electrical' : 'Process signals';
    groups.set(name, [...groups.get(name) ?? [], channel]);
  }
  return <Panel title="Signals" extra={<span className="count mono">{selected.length} / 6 lanes</span>}>
    {[...groups].map(([group, signals]) => <div className="signal-group" key={group}>
      <h3 className="section-label">{group}</h3>
      {signals.map(channel => {
        const checked = selected.includes(channel.name);
        const code = row?.codes[channel.name], reading = row?.signals[channel.name];
        const values = rows.slice(-24).map(item => item.codes[channel.name] ? null : item.signals[channel.name] ?? null);
        const numbers = values.filter((x): x is number => x !== null);
        const lo = Math.min(...numbers), hi = Math.max(...numbers);
        let path = '', continuous = false;
        values.forEach((value, i) => {
          if (value === null) { continuous = false; return; }
          if (rows.at(i - values.length)?.gap) continuous = false;
          const x = i * 34 / Math.max(1, values.length - 1), y = 10 - (value - lo) * 8 / (hi - lo || 1);
          path += `${continuous ? 'L' : 'M'}${x.toFixed(1)} ${y.toFixed(1)} `; continuous = true;
        });
        return <label className="signal-row" key={channel.name}>
          <input type="checkbox" checked={checked} onChange={() => choose(channel.name)} disabled={!checked && selected.length >= 6} />
          <span>{channelName(channel)} <small>{channel.unit}</small></span>
          <span><output data-quality={code == null || code === 0 ? undefined : 'bad'}
            title={code == null ? 'Not reported' : quality[code]}>{code ? '× ' : ''}{number(reading, 4)}</output>
            {checked && path && <svg width="36" height="12" viewBox="0 0 36 12" aria-hidden="true"><path d={path} fill="none" stroke="var(--trace-primary)" /></svg>}</span>
        </label>;
      })}
    </div>)}
  </Panel>;
}

export function XYPlot({ rows, channels }: { rows: ChartRow[]; channels: Channel[] }) {
  const [a, setA] = useState(''), [b, setB] = useState('');
  const x = channels.find(c => c.name === a) ?? channels[0];
  const y = channels.find(c => c.name === b) ?? channels[1];
  if (!x || !y) return <Empty>Select at least two plotted signals for XY inspection.</Empty>;
  const paired = rows.flatMap(row => {
    const u = row.signals[x.name], v = row.signals[y.name];
    return u == null || v == null || row.codes[x.name] || row.codes[y.name] ? [] : [{ u, v, row }];
  });
  const one = paired.map(p => p.u), two = paired.map(p => p.v);
  const lo = Math.min(...one), bottom = Math.min(...two), hi = Math.max(...one), top = Math.max(...two);
  return <Panel title="XY correlation" extra={<span className="mono count">{paired.length} valid pairs</span>}>
    <div className="toolbar"><label>X axis<select value={x.name} onChange={e => setA(e.currentTarget.value)}>
      {channels.map(channel => <option key={channel.name} value={channel.name}>{channelName(channel)}</option>)}</select></label>
    <label>Y axis<select value={y.name} onChange={e => setB(e.currentTarget.value)}>
      {channels.map(channel => <option key={channel.name} value={channel.name}>{channelName(channel)}</option>)}</select></label>
      <span className="note">Red: score above the frozen threshold.</span></div>
    {!paired.length ? <Empty>No simultaneous valid readings.</Empty> :
      <svg className="science-svg" viewBox="0 0 560 186" role="img" aria-label={`${channelName(x)} versus ${channelName(y)} scatter`}>
        <path d="M62 15 V148 H540" stroke="var(--border-hairline)" fill="none" />
        {paired.map(({ u, v, row }) => <circle key={row.position}
          cx={62 + 473 * (u - lo) / (hi - lo || 1)} cy={148 - 125 * (v - bottom) / (top - bottom || 1)} r="2"
          fill={row.score != null && row.threshold != null && row.score > row.threshold ? 'var(--state-fault)' : 'var(--trace-secondary)'} opacity=".55">
          <title>{`${row.label}: ${u} ${x.unit}, ${v} ${y.unit}`}</title></circle>)}
        <text x="4" y="20">{number(top, 4)}</text><text x="4" y="148">{number(bottom, 4)}</text>
        <text x="62" y="163">{number(lo, 4)}</text><text x="535" y="163" textAnchor="end">{number(hi, 4)}</text>
        <text x="298" y="180" textAnchor="middle">{channelName(x)} [{x.unit}]</text>
        <text x="67" y="13">{channelName(y)} [{y.unit}]</text>
      </svg>}
  </Panel>;
}

function Inspector({ frame, tab, change, session, drift }: {
  frame: Frame | undefined; tab: InspectorTab; change(tab: InspectorTab): void;
  session: Session | null; drift: unknown;
}) {
  const diagnostics = dict(session?.diagnostics);
  const recent = dict(dict(drift).quality_window);
  const window = Number(recent.last_position ?? -1) > Number(session?.quality_window?.last_position ?? -1)
    ? recent : dict(session?.quality_window);
  const distribution = dict(dict(drift ?? diagnostics.drift).by_regime);
  const contributions = Object.entries(frame?.attribution ?? {}).sort((a, b) => b[1] - a[1]).slice(0, 10);
  const max = Math.max(1e-12, ...contributions.map(item => item[1]));
  return <div className="stack">
    <Panel title="Inspector" extra={<span className="count mono">{frame ? `#${frame.source_row}` : 'No cursor'}</span>}>
      <div className="tabs panel-content" aria-label="Inspector views">{tabs.map(name =>
        <button className="compact" key={name} aria-pressed={tab === name} onClick={() => change(name)}>{name}</button>)}</div>
      {tab === 'Attribution' && (contributions.length ? <>
        <div className="residuals">{contributions.map(([key, value]) => <div key={key}>
          <span>{displayName(key)}</span><output>{number(value, 5)}</output>
          <meter value={value / max} aria-label={`${key} relative score contribution`} />
        </div>)}</div><p className="note">Unsigned terms in the accepted detector score. They do not establish a cause or physical deviation.</p>
      </> : <Empty>{frame?.score_unavailable_reason ? displayName(frame.score_unavailable_reason) : 'No attribution for this observation and detector.'}</Empty>)}
      {tab === 'Quality' && <>
        <Values data={{ source_row: frame?.source_row, clock: frame?.source_timestamp, regime: frame?.regime,
          score_availability: frame?.score_unavailable_reason ?? (frame?.score != null ? 'Scored' : 'Unavailable'),
          acquisition_gap: frame?.gap, flatline_mask: frame?.flatline_mask }} />
        {frame && <Table label="Quality at cursor" headers={['Signal', 'Validity']}>
          {Object.entries(frame.quality_codes).map(([key, code]) =>
            <tr key={key}><td>{displayName(key)}</td><td className={code ? 'alert' : ''}>{quality[code]}</td></tr>)}
        </Table>}
        <details><summary>Recent coverage at replay head</summary><Values data={{
          observed_rows: window.observed_rows, scored_rows: window.scored_rows, gap_boundaries: window.gap_boundaries,
        }} /><Table label="Channel quality counts" headers={['Signal', 'Valid', 'Missing', 'Invalid', 'Unreported']}>
          {Object.entries(dict(window.channels)).map(([key, item]) => {
            const c = dict(item);
            return <tr key={key}><td>{displayName(key)}</td>{['valid_rows', 'missing_rows', 'invalid_rows', 'unreported_rows'].map(k => <td key={k}>{number(c[k], 0)}</td>)}</tr>;
          })}
        </Table></details>
      </>}
      {tab === 'Drift' && (Object.keys(distribution).length ? <>
        <Table label="Train-referenced PSI" headers={['Regime / series', 'PSI', 'Freshness']}>
          {Object.entries(distribution).flatMap(([regime, record]) => Object.entries({ ...dict(dict(record).inputs), score: dict(record).score }).map(([key, value]) => {
            const sample = dict(value), psi = sample.psi;
            return <tr key={regime + key}><td>{displayName(regime)}<small>{displayName(key)}</small></td>
              <td className={typeof psi === 'number' && psi >= .25 ? 'alert' : typeof psi === 'number' && psi >= .1 ? 'busy' : ''}>{number(psi, 2)}</td>
              <td>{displayName(String(sample.freshness ?? 'unavailable'))}</td></tr>;
          }))}
        </Table><p className="note">At replay head, by regime. PSI below 0.10, 0.10–0.25, and above 0.25 marks increasing distribution change.</p>
        <details><summary>Observed regime mix</summary><Values data={dict(window.regime_rows)} /></details>
      </> : <Empty>Train-referenced drift appears with enough observations in a supported regime.</Empty>)}
      {tab === 'Model' && <><Values data={{ detector: session && detectorName(session.detector), model_run: session?.run,
        artifact_sha256: frame?.model_artifact_sha256, device: session?.device, frozen_threshold: frame?.threshold,
        ...dict(diagnostics.alarm_policy) }} />{session && <Link className="note" to={`/registry?tab=models&run=${session.run}`}>Open model provenance</Link>}</>}
    </Panel>
    <details className="panel"><summary>Engine health</summary><Values data={{
      processing_rows_per_second: diagnostics.processing_rows_per_second, inference_failures: diagnostics.inference_failures,
      journal_high_water: diagnostics.journal_peak, last_seek_seconds: diagnostics.last_seek_seconds,
    }} /></details>
  </div>;
}

function Replay({ suggested, clock, requestedPartition }: {
  suggested: string | null; clock: number | null; requestedPartition: SessionOpen['partition'] | null;
}) {
  const state = useWorkbench(), active = state.session;
  const [selectedDataset, setDataset] = useState<SessionOpen['dataset'] | null>(null);
  const [modelKey, setModel] = useState('');
  const [device, setDevice] = useState<SessionOpen['device']>(active?.device ?? 'cpu');
  const [partition, setPartition] = useState<SessionOpen['partition']>(requestedPartition ?? active?.partition ?? 'test');
  const [speed, setSpeed] = useState<Session['speed']>(active?.speed ?? '100x');
  const [gap, setGap] = useState<SessionOpen['gap_policy']>(active?.gap_policy ?? 'preserve');
  const [seek, setSeek] = useState('');
  const [selected, choose] = useState<{ session: string; generation: number; position: number } | null>(null);
  const [signals, setSignals] = useState(SIGNALS);
  const [tab, inspector] = useState<InspectorTab>('Attribution');
  const [left, toggleLeft] = useState(true), [right, toggleRight] = useState(true);
  const [xy, toggleXY] = useState(false), [reset, resetZoom] = useState(0);
  const dataset = selectedDataset ?? (suggested === 'metropt3' || suggested === 'synthetic' ? suggested : null)
    ?? active?.dataset ?? (state.datasets.some(item => item.id === 'metropt3' && item.available) ? 'metropt3' : 'synthetic');
  const recommendation = useReport<Recommendation>(`/api/v1/equipment/recommendation/${dataset}`);
  const models = state.models.filter(model => model.dataset === dataset);
  const recommended = recommendation.value;
  const resolved = models.find(m => `${m.id}/${m.detector}` === modelKey)
    ?? models.find(m => m.id === active?.run && m.detector === active.detector)
    ?? models.find(m => m.id === recommended?.run && m.detector === recommended.detector);
  const metadata = useReport<RunMetadata>(active ? `/api/v1/runs/${active.run}` : null);
  const thresholds = dict(metadata.value?.models[active?.detector ?? '']);
  const available = state.datasets.find(item => item.id === dataset);
  const channels = useMemo(() => state.engine?.channels.filter(c => signals.includes(c.name)) ?? [], [signals, state.engine]);
  const rows = useMemo(() => state.frames.map(fromFrame), [state.frames]);
  const picked = selected?.session === active?.id && selected?.generation === active?.generation ? selected?.position : undefined;
  const frame = state.frames.find(item => item.position === picked) ?? active?.frame ?? state.frames.at(-1);
  const row = rows.find(item => item.position === frame?.position) ?? rows.at(-1);
  const disabled = !active || Boolean(state.busy) || state.connection !== 'connected';
  const clockSession = active?.dataset === (suggested ?? dataset) && (!requestedPartition || active?.partition === requestedPartition) &&
    !active?.scenario;
  const pending = !active || active.run !== resolved?.id || active.detector !== resolved?.detector ||
    active.dataset !== dataset || active.partition !== partition || active.device !== device || active.gap_policy !== gap;
  const first = rows[0]?.position ?? 0, last = rows.at(-1)?.position ?? first, extent = Math.max(1, last - first);
  const checkpoints = dict(active?.diagnostics).checkpoint_positions;
  const marks = [
    ...(Array.isArray(checkpoints) ? checkpoints.filter((x): x is number => typeof x === 'number').map(value => ({ value, kind: 'checkpoint' })) : []),
    ...rows.filter(item => item.gap).map(item => ({ value: item.position, kind: 'gap' })),
    ...state.incidents.flatMap(item => {
      const hit = state.frames.find(f => f.source_row === item.first_row && f.clock_s === item.start);
      return hit ? [{ value: hit.position, kind: 'incident' }] : [];
    }),
  ].filter(item => item.value >= first && item.value <= last);
  const currentCase = state.incidents.find(item => frame && item.start <= frame.clock_s && frame.clock_s <= item.end);
  function action(name: Control['action']) { return workbench.control({ action: name, speed }); }
  async function reconstruct(target: Pick<Control, 'position' | 'clock_s'>) {
    const prior = workbench.snapshot().session;
    if (!prior || workbench.snapshot().busy) return;
    await workbench.control({ action: 'seek', ...target });
    const next = workbench.snapshot().session;
    if (next && next.generation !== prior.generation) await workbench.control({ action: 'step' });
  }
  async function open() {
    if (!resolved) return;
    await workbench.open({ dataset, run: resolved.id, detector: resolved.detector as SessionOpen['detector'], device, partition, speed, gap_policy: gap });
    const next = workbench.snapshot().session;
    if (clock !== null && (!suggested || suggested === dataset) && (!requestedPartition || requestedPartition === partition) &&
      next?.dataset === dataset && next.run === resolved.id && next.partition === partition) await reconstruct({ clock_s: clock });
  }
  function inspect(item: ChartRow) { if (active) choose({ session: active.id, generation: active.generation, position: item.position }); }
  useEffect(() => {
    function keys(event: KeyboardEvent) {
      if (event.metaKey || event.ctrlKey || event.altKey || keyboardTarget(event.target)) return;
      const key = event.key.toLowerCase();
      if (![' ', 'arrowleft', 'arrowright', '[', ']', 'r', 'x', 'e', 'b', 'i'].includes(key)) return;
      if (key === 'x') { event.preventDefault(); toggleXY(value => !value); }
      if (key === 'r') { event.preventDefault(); resetZoom(value => value + 1); }
      if (key === 'b') { event.preventDefault(); toggleLeft(value => !value); }
      if (key === 'i') { event.preventDefault(); toggleRight(value => !value); }
      if (key === 'e' && currentCase) { event.preventDefault(); document.querySelector<HTMLAnchorElement>('#cursor-case')?.click(); }
      if (!active || disabled) return;
      if (key === ' ') {
        event.preventDefault();
        if (active.status === 'running') void action('pause');
        else if (active.status === 'paused') void action(active.position ? 'resume' : 'start');
      }
      if (key === 'arrowleft' || key === 'arrowright') {
        event.preventDefault();
        const target = (row?.position ?? active.position) + (key === 'arrowright' ? 1 : -1) * (event.shiftKey ? 10 : 1);
        const found = rows.find(item => item.position === target);
        if (found) inspect(found);
        else if (target === active.position + 1 && active.status === 'paused') void action('step');
        else if (target > 0 && active.status !== 'running') void reconstruct({ position: target - 1 });
      }
      if (key === '[' || key === ']') {
        event.preventDefault();
        const sorted = [...state.incidents].sort((a, b) => a.start - b.start);
        const here = frame?.clock_s ?? active.clock_s ?? 0;
        const target = key === '[' ? sorted.reverse().find(a => a.start < here) : sorted.find(a => a.start > here);
        if (target) {
          const retained = state.frames.find(f => f.clock_s === target.start && f.source_row === target.first_row);
          if (retained) choose({ session: active.id, generation: active.generation, position: retained.position });
          else void reconstruct({ clock_s: target.start });
        }
      }
    }
    window.addEventListener('keydown', keys);
    return () => window.removeEventListener('keydown', keys);
  });
  return <>
    <Panel title="Replay transport" extra={<div className="inline">
      <span className="tag" role="status">{state.connection !== 'connected' ? 'Disconnected' :
        active ? displayName(active.status) : 'No replay session'}</span>
      <button className="compact" aria-pressed={left} onClick={() => toggleLeft(!left)}>Signals · B</button>
      <button className="compact" aria-pressed={right} onClick={() => toggleRight(!right)}>Inspector · I</button>
      {active && <button className="compact" disabled={Boolean(state.busy)} onClick={() => void workbench.close()}>Close session</button>}
    </div>}>
      <div className="setup-grid">
        <label>Dataset<select value={dataset} onChange={e => { setDataset(e.currentTarget.value as SessionOpen['dataset']); setModel(''); setDevice('cpu'); }}>
          <option value="synthetic">Synthetic process</option><option value="metropt3">MetroPT-3</option>
        </select></label>
        <label>Saved detector<select value={resolved ? `${resolved.id}/${resolved.detector}` : ''} onChange={e => { setModel(e.currentTarget.value); setDevice('cpu'); }}>
          <option value="" disabled>{recommendation.loading ? 'Checking validation…' : 'Select a saved detector'}</option>
          {models.map(model => <option key={model.id + model.detector} value={`${model.id}/${model.detector}`}>
            {detectorName(model.detector)}{model.seed == null ? '' : ` · seed ${model.seed}`} · {model.id.slice(0, 6)}
          </option>)}
        </select></label>
        <label>Partition<select value={partition} onChange={e => setPartition(e.currentTarget.value as SessionOpen['partition'])}>
          <option value="test">Test</option><option value="validation">Validation</option><option value="train">Training</option>
        </select></label>
        <label>Device<select value={device} onChange={e => setDevice(e.currentTarget.value as SessionOpen['device'])}>
          <option value="cpu">CPU</option>{resolved?.detector === 'tcn-autoencoder' && state.engine?.devices.includes('mps') && <option value="mps">Apple MPS</option>}
        </select></label>
        <label>Gap delivery<select value={gap} onChange={e => setGap(e.currentTarget.value as SessionOpen['gap_policy'])}>
          <option value="preserve">Preserve</option><option value="compress">Compress playback</option>
        </select></label>
        <button className="primary" disabled={!available?.available || !resolved || Boolean(state.busy) || !pending} onClick={() => void open()}>
          {active ? 'Switch replay' : 'Open replay'}
        </button>
        {!available?.available && !state.loadingInventory && <span className="busy">Dataset unavailable</span>}
        {recommended && <span className="transport-note">Validation default: {detectorName(recommended.detector)} · {number(recommended.incidents_per_day, 2)} alarms/observed day</span>}
      </div>
      <div className="transport">
        <div className="inline">
          <button disabled={disabled || active?.status !== 'paused'} onClick={() => void action(active?.position ? 'resume' : 'start')}>{active?.position ? 'Resume' : 'Start'}</button>
          <button disabled={disabled || active?.status !== 'running'} onClick={() => void action('pause')}>Pause</button>
          <button disabled={disabled || active?.status !== 'paused'} onClick={() => void action('step')}>Step</button>
          <button disabled={disabled || active?.status === 'stopped'} onClick={() => void action('stop')}>Stop</button>
          <button disabled={disabled} onClick={() => void action('restart')}>Restart</button>
        </div>
        <label>Playback speed<select disabled={Boolean(state.busy)} value={speed} onChange={e => {
          const next = e.currentTarget.value as Session['speed']; setSpeed(next);
          if (active?.status === 'running' && !disabled) void workbench.control({ action: 'resume', speed: next });
        }}>{SPEEDS.map(item => <option key={item}>{item}</option>)}</select></label>
        <form className="seek-form" onSubmit={event => { event.preventDefault(); void workbench.control({ action: 'seek', position: Number(seek) }); }}>
          <label>Replay position<input value={seek} onChange={e => setSeek(e.currentTarget.value)} type="number" min="0" max="2000000" required disabled={disabled} /></label>
          <button disabled={disabled}>Seek</button>
        </form>
        {clock !== null && <button disabled={disabled || !clockSession} onClick={() => void reconstruct({ clock_s: clock })}>Inspect requested clock</button>}
        {state.busy && <span className="busy" role="status">{state.busy}</span>}
      </div>
      {clock !== null && !clockSession && <p className="note">Open {requestedPartition ?? 'a'} replay for the requested source clock.</p>}
      {rows.length > 1 && <div className="timeline"><label>Replay timeline<input type="range" min={first} max={last} value={row?.position ?? last}
        onChange={e => { const hit = rows.find(item => item.position >= Number(e.currentTarget.value)); if (hit) inspect(hit); }} />
        <output>{row ? clockLabel(row.label) : 'Unavailable'}</output></label>
        <div className="ticks" aria-label={`${marks.filter(m => m.kind === 'checkpoint').length} checkpoints and retained gaps and incidents`}>
          {marks.map((mark, i) => <i key={i} className={mark.kind} title={`${mark.kind}, observation ${mark.value}`} style={{ left: `${(mark.value - first) / extent * 100}%` }} />)}
        </div></div>}
    </Panel>
    <div className="readouts">
      <div><span>Source clock</span><strong className="mono">{frame ? clockLabel(frame.source_timestamp) : 'Awaiting replay'}</strong><small>{active?.dataset === 'metropt3' ? 'Civil source clock · timezone unresolved' : active ? 'Synthetic UTC' : 'No replay session'}</small></div>
      <div><span>Regime {frame ? '· cursor ' + number(frame.position, 0) : '/ observation'}</span><strong>{frame ? displayName(frame.regime) : 'Unavailable'}</strong><small>{active ? `Position ${number(active.position, 0)} · generation ${active.generation}` : 'Open a saved replay'}</small></div>
      <div><span>Anomaly score</span><strong className="mono">{number(frame?.score, 4)}</strong><small>{frame?.score_unavailable_reason ? displayName(frame.score_unavailable_reason) : `Frozen threshold ${number(frame?.threshold ?? thresholds.threshold, 4)}`}</small></div>
      <div><span>Incident state</span><strong className={frame?.incident_state === 'confirmed' ? 'alert' : ''}>{frame ? displayName(frame.incident_state) : 'Unavailable'}</strong>
        {currentCase && active ? <Link id="cursor-case" to={'/cases?' + new URLSearchParams(replaySelection(active, currentCase.id))}>Open incident case · E</Link> : <small>{state.incidents.length} retained in generation {active?.generation ?? '—'}</small>}</div>
    </div>
    {state.historyBreak && <p className="notice">{state.historyBreak}</p>}
    <EngineeringSplit left={left && <SignalTree channels={state.engine?.channels ?? []} selected={signals} row={row} rows={rows}
      choose={key => setSignals(all => all.includes(key) ? all.filter(item => item !== key) : [...all, key].slice(0, 6))} />}
      right={right && <Inspector frame={frame ?? undefined} tab={tab} change={inspector} session={active} drift={state.drift} />}>
      <Charts key={active?.id + ':' + active?.generation} rows={rows} channels={channels} incidents={state.incidents}
        scoring inspect={inspect} selectedPosition={picked} reset={reset} />
      <div className="toolbar"><button className="compact" aria-pressed={xy} onClick={() => toggleXY(!xy)}>XY correlation · X</button>
        <span className="ribbon-key"><i /> Loaded</span><span className="ribbon-key"><i className="off" /> Offloaded / normal</span>
        <span className="muted">Hatch: unknown / unavailable · Alt+wheel: time · Shift+wheel: scale</span></div>
      {xy && <XYPlot rows={rows} channels={channels} />}
    </EngineeringSplit>
  </>;
}

export default function WorkstationMode() {
  const [params, setParams] = useSearchParams();
  const source = params.get('source') ?? 'replay', asset = params.get('asset');
  const raw = params.get('clock'), parsed = raw !== null && /^-?\d+$/.test(raw) ? Number(raw) : NaN;
  const clock = Number.isSafeInteger(parsed) && Math.abs(parsed) <= 8.64e12 ? parsed : null;
  const phase = params.get('partition');
  const partition = phase === 'validation' || phase === 'test' || phase === 'train' ? phase : null;
  return <main id="main">
    <PageTitle title="Workstation" detail="Acquired signals, replay transport and cursor diagnostics">
      <div className="tabs" aria-label="Signal source">
        {[['replay', 'Replay'], ['live', 'Live collector'], ['history', 'Historical range']].map(([key, label]) =>
          <button key={key} aria-pressed={source === key} onClick={() => setParams(key === 'replay' ? {} : { source: key! })}>{label}</button>)}
      </div>
    </PageTitle>
    {source === 'live' ? <IncomingTelemetry key={params.get('device')} initialDevice={params.get('device') ?? ''} />
      : source === 'history' ? <><LocalHistory asset={asset} />{!asset && <Telemetry />}</>
        : <Replay key={`${asset}:${partition}:${clock}`} suggested={asset} clock={clock} requestedPartition={partition} />}
  </main>;
}
