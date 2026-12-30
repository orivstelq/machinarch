import { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import type { components } from './api.generated';
import { ApiError, sleep } from './api';
import type { Channel, RecordValue, RunMetadata } from './api';
import { Charts } from './Charts';
import type { ChartRow } from './chart-data';
import { EngineeringSplit } from './design';
import { detectorName, dict, displayName, number, short } from './format';
import { workbench } from './store';
import { Details, Empty, PageTitle, Panel, Table, Values, useReport, useWorkbench } from './ui';

type Asset = components['schemas']['LocalAsset'];
type AssetPage = components['schemas']['LocalAssetPage'];
type DevicePage = components['schemas']['DevicePage'];
type Monitor = components['schemas']['MonitorStatus'];
const BASE = '/api/v1/equipment/assets';

function definitions(asset: Asset): Channel[] {
  return [...asset.profile.channels.map(item => ({ name: item.name, source: item.name, unit: item.unit, kind: item.kind })),
    ...(asset.profile.derived ?? []).map(item => ({ name: item.name, source: item.name, unit: item.unit, kind: 'analog' as const }))];
}

function ImportPanel({ done, template }: { done(asset: Asset): void; template?: Asset }) {
  const [draft, setDraft] = useState('');
  const [file, setFile] = useState<File | null>(null);
  const [id, setID] = useState('');
  const [origin, setOrigin] = useState('');
  const [attribution, credit] = useState('');
  const [busy, setBusy] = useState(false);
  const [message, report] = useState('');
  const [failed, setFailed] = useState(false);
  const cancel = useRef<AbortController | null>(null);
  useEffect(() => () => cancel.current?.abort(), []);
  const extension = file?.name.split('.').at(-1)?.toLowerCase();
  async function loadPreset(key: string) {
    try { setDraft(JSON.stringify(await workbench.api.read(`/api/v1/equipment/presets/${key}`), null, 2)); }
    catch (error) { workbench.report(error); }
  }
  async function importData() {
    if (!file || (extension !== 'csv' && extension !== 'parquet')) return;
    const control = new AbortController(); cancel.current = control;
    setBusy(true); report(''); setFailed(false);
    try {
      const profile: unknown = JSON.parse(draft);
      const asset = await workbench.api.uploadEquipment<Asset>(
        { id, profile, origin, format: extension, attribution: attribution.trim() || null }, file, control.signal,
      );
      if (!control.signal.aborted) { done(asset); report(`Verified ${asset.rows.toLocaleString()} observations.`); }
    } catch (error) {
      if (!control.signal.aborted) {
        setFailed(true);
        report(error instanceof SyntaxError ? 'Profile JSON is malformed. Start from a preset and check commas, quotes, and braces.'
          : error instanceof ApiError && error.status === 409
            ? 'Import failed. Check that the identifier is unused and the file headers, timestamp format, and clock basis match the profile.'
            : error instanceof Error ? error.message : 'Import failed.');
      }
    } finally { if (!control.signal.aborted) setBusy(false); }
  }
  return <Panel title="Import CSV / Parquet">
    <form className="compact-form" onSubmit={e => { e.preventDefault(); void importData(); }}>
      <label>Dataset identifier<input value={id} onChange={e => setID(e.currentTarget.value)} required pattern="[a-z][a-z0-9]*([._\\-][a-z0-9]+)*" maxLength={64} /></label>
      <label>Source provenance<input value={origin} onChange={e => setOrigin(e.currentTarget.value)} required maxLength={512} /></label>
      <label>Attribution or source terms<input value={attribution} onChange={e => credit(e.currentTarget.value)} maxLength={512} /></label>
      <label className="drop-field" onDragOver={e => e.preventDefault()} onDrop={e => { e.preventDefault(); if (!busy) setFile(e.dataTransfer.files[0] ?? null); }}>
        Drop or choose local telemetry<input type="file" accept=".csv,.parquet" disabled={busy} onChange={e => setFile(e.currentTarget.files?.[0] ?? null)} />
        {file && <span className="mono">{file.name} · {file.size.toLocaleString()} bytes</span>}
      </label>
      <div className="inline"><button type="button" onClick={() => void loadPreset('metropt3')}>MetroPT-3 preset</button>
        <button type="button" onClick={() => void loadPreset('synthetic')}>Synthetic preset</button>
        {template && <button type="button" onClick={() => setDraft(JSON.stringify(template.profile, null, 2))}>Copy selected profile</button>}</div>
      <label>Equipment profile JSON<textarea value={draft} required rows={6} onChange={e => setDraft(e.currentTarget.value)} /></label>
      <p className="muted">Start with a preset or copy a profile. Match file column names and the timestamp basis exactly. Use a new identifier for each import (256 MiB maximum).</p>
      <button className="primary" disabled={busy || !file || !['csv', 'parquet'].includes(extension ?? '') || file.size > 256 * 1024 ** 2}>
        {busy ? 'Importing and verifying…' : 'Import and verify'}
      </button>
      {message && <p role={failed ? 'alert' : 'status'}>{message}</p>}
    </form>
  </Panel>;
}

function Assets() {
  const state = useWorkbench();
  const [offset, page] = useState(0), [revision, refresh] = useState(0);
  const [selected, select] = useState<string | null>(null);
  const [imported, add] = useState<Asset | null>(null);
  const [result, report] = useState('');
  const [verifying, verifyingNow] = useState(false);
  const list = useReport<AssetPage>(BASE, { offset, revision });
  const asset = imported?.id === selected ? imported : list.value?.items.find(item => item.id === selected) ?? list.value?.items[0];
  async function verify() {
    if (!asset) return;
    verifyingNow(true); report('');
    try {
      const info = await workbench.api.mutate<Asset>(`${BASE}/${asset.id}/verify`, 'POST');
      report(`Logical digest verified over ${info.rows.toLocaleString()} rows.`);
    } catch (error) { report(error instanceof Error ? error.message : 'Verification failed.'); }
    finally { verifyingNow(false); }
  }
  return <EngineeringSplit left={<div className="stack">
    <Panel title="Dataset inventory">
      {state.datasets.map(item => <Link className="queue-entry" key={item.id} to={item.id === 'metropt3' ? '/workstation?source=history' : '/workstation?asset=synthetic'}>
        <strong>{item.id === 'metropt3' ? 'MetroPT-3' : 'Synthetic compressor'}</strong><small>{item.available ? displayName(item.clock_basis ?? 'available') : 'Unavailable locally'}</small>
      </Link>)}
      {(list.value?.items ?? []).map(item => <button className="queue-entry" key={item.id} aria-pressed={item.id === asset?.id} onClick={() => { select(item.id); report(''); }}>
        <strong>{item.profile.display_name}</strong><small className="mono">{item.id} · {item.rows.toLocaleString()} rows</small>
      </button>)}
      {list.loading && <p className="note" role="status">Reading local inventory…</p>}
      {list.error && <p className="note" role="alert">{list.error}</p>}
      {!!list.value?.unavailable.length && <p className="note" role="alert">{list.value.unavailable.length} unreadable registrations</p>}
      {(offset > 0 || (list.value?.total ?? 0) > 8) && <div className="pager"><button disabled={!offset || list.loading} onClick={() => page(offset - 8)}>Previous</button>
        <button disabled={!list.value || offset + 8 >= list.value.total} onClick={() => page(offset + 8)}>Next</button></div>}
    </Panel>
  </div>} right={<ImportPanel template={asset} done={item => { add(item); select(item.id); refresh(v => v + 1); }} />}>
    {asset ? <>
      <Panel title={asset.profile.display_name} extra={<Link to={`/workstation?source=history&asset=${asset.id}`}>Open historical range</Link>}>
        <Values data={{ equipment: asset.profile.equipment_id, observations: asset.rows, nominal_cadence_s: asset.profile.cadence_s,
          source_start: asset.first_timestamp, source_end: asset.last_timestamp,
          ...(asset.profile.clock.timezone ? { timezone: asset.profile.clock.timezone, ambiguity: asset.profile.clock.ambiguity } : {}),
          clock_basis: asset.profile.clock.basis, origin: asset.origin, attribution: asset.attribution }} />
        <details><summary>Provenance and digests</summary><Values data={{ source_sha256: asset.source_sha256, logical_sha256: asset.logical_sha256 }} /></details>
        <div className="panel-actions"><button disabled={verifying} onClick={() => void verify()}>Verify local artifact</button>{result && <span role="status">{result}</span>}</div>
      </Panel>
      <Panel title="Registered signal schema">
        <Table label="Equipment channels" headers={['Channel', 'Unit', 'Kind', 'Model input']}>
          {definitions(asset).map(c => <tr key={c.name}><td>{c.name}</td><td>{c.unit}</td><td>{c.kind}</td><td>{asset.profile.model_inputs.includes(c.name) ? `Input ${asset.profile.model_inputs.indexOf(c.name) + 1}` : 'Excluded'}</td></tr>)}
        </Table>
        <details><summary>Profile contract and quality summary</summary><Details data={asset.profile} /><Details data={asset.quality} /></details>
      </Panel>
    </> : <Panel title="Registered equipment"><Empty>Import a CSV or Parquet file with a validated equipment profile to open its history.</Empty></Panel>}
  </EngineeringSplit>;
}

export function LocalHistory({ asset }: { asset: string | null }) {
  const [, setParams] = useSearchParams();
  const list = useReport<AssetPage>(BASE);
  const detail = useReport<Asset>(asset ? `${BASE}/${encodeURIComponent(asset)}` : null);
  const selected = detail.value ?? list.value?.items.find(x => x.id === asset);
  return <><div className="toolbar"><label>Historical dataset<select value={asset ?? ''}
    onChange={e => { const id = e.currentTarget.value; setParams({ source: 'history', ...(id ? { asset: id } : {}) }); }}>
    <option value="">MetroPT-3</option>
    {asset && !list.value?.items.some(item => item.id === asset) && <option value={asset}>{selected?.profile.display_name ?? asset}</option>}
    {list.value?.items.map(item => <option key={item.id} value={item.id}>{item.profile.display_name}</option>)}</select></label>
    {list.value && list.value.total > list.value.items.length && <Link to="/registry">Browse remaining assets in Registry</Link>}
    {detail.loading && !selected && <span role="status">Reading local profile…</span>}
    {detail.error && <span role="alert">{detail.error}</span>}
  </div>{selected && <LocalRange key={selected.id} asset={selected} />}</>;
}

function LocalRange({ asset }: { asset: Asset }) {
  const [start, setStart] = useState(asset.first_timestamp ?? '');
  const [end, setEnd] = useState(asset.suggested_end ?? '');
  const [query, setQuery] = useState<{ start: string; end: string; serial: number } | null>(null);
  const [keys, setKeys] = useState(asset.profile.model_inputs.slice(0, 3));
  const report = useReport<{items: RecordValue[]}>(query ? `${BASE}/${asset.id}/samples` : null, query ?? undefined);
  const rows = useMemo<ChartRow[]>(() => (report.value?.items ?? []).map(item => ({
    position: Number(item.source_row), clock: Number(item.clock_us) / 1e6, label: String(item.source_timestamp),
    signals: dict(item.values) as ChartRow['signals'], codes: dict(item.quality) as ChartRow['codes'],
    gap: Boolean(item.gap_us || item.clock_regression), flag: Boolean(item.flatline_mask) || Object.values(dict(item.quality)).some(v => v !== 0),
    regime: String(item.regime), score: null, threshold: null,
  })), [report.value]);
  const channels = useMemo(() => definitions(asset).filter(c => keys.includes(c.name)), [asset, keys]);
  return <div className="stack"><Panel title={asset.profile.display_name}>
    <form className="toolbar" onSubmit={e => { e.preventDefault(); setQuery({ start, end, serial: (query?.serial ?? 0) + 1 }); }}>
      <label>Source start<input className="timestamp-input mono" value={start} onChange={e => setStart(e.currentTarget.value)} required /></label>
      <label>Source end<input className="timestamp-input mono" value={end} onChange={e => setEnd(e.currentTarget.value)} required /></label>
      <button className="primary" disabled={report.loading}>Query local telemetry</button>
      <span className="muted">At most 512 observations · {asset.profile.clock.timezone ?? asset.profile.clock.basis} clock · end exclusive</span>
    </form>
    {(!start || !end) && <p className="note">Enter explicit bounds resolvable under the profile’s clock and ambiguity policy.</p>}
    {asset.profile.clock.timezone && <p className="note">Query bounds and source readings use {asset.profile.clock.timezone}. Plot ticks use UTC.</p>}
    <div className="toolbar">{definitions(asset).map(c => <label className="check-row" key={c.name}><input type="checkbox" checked={keys.includes(c.name)}
      disabled={!keys.includes(c.name) && keys.length >= 6} onChange={() => setKeys(keys.includes(c.name) ? keys.filter(k => k !== c.name) : [...keys, c.name])} />{c.name} [{c.unit}]</label>)}</div>
  </Panel>{report.loading ? <p role="status" className="note">Verifying and reading telemetry…</p> : report.error ? <p role="alert" className="notice">{report.error}</p>
    : query && <Charts rows={rows} channels={channels} />}{rows.length >= 512 && <p className="note">Result limit reached. Narrow the source interval to continue.</p>}</div>;
}

function Collectors() {
  const state = useWorkbench(), navigate = useNavigate();
  const [revision, refresh] = useState(0), [id, select] = useState(''), [choice, choose] = useState('');
  const [message, report] = useState(''), [busy, setBusy] = useState(false);
  const pendingBind = useRef<AbortController | null>(null);
  useEffect(() => () => pendingBind.current?.abort(), []);
  const inventory = useReport<DevicePage>('/api/v1/intake/devices', { revision });
  const monitor = useReport<Monitor | null>('/api/v1/intake/monitor', { revision });
  const active = inventory.value?.items.find(item => item.profile.id === id) ?? inventory.value?.items[0];
  const picked = state.models.find(item => `${item.id}/${item.detector}` === choice);
  async function bind() {
    if (!active || !picked) return;
    setBusy(true); report('');
    const binding = { device: active.profile.id, dataset: picked.dataset, run: picked.id, detector: picked.detector };
    const abort = new AbortController();
    pendingBind.current = abort;
    try {
      try {
        await workbench.api.mutate('/api/v1/intake/monitor', 'POST', binding, 195_000, abort.signal);
      } catch (error) {
        if (!(error instanceof ApiError) || error.code !== 'operation_rate_limited') throw error;
        await sleep(400, abort.signal);
        await workbench.api.mutate('/api/v1/intake/monitor', 'POST', binding, 195_000, abort.signal);
      }
      if (!abort.signal.aborted) navigate(`/workstation?source=live&device=${active.profile.id}`);
    } catch (error) {
      if (!abort.signal.aborted) report(error instanceof Error ? error.message : 'Attachment failed.');
    } finally {
      if (!abort.signal.aborted) setBusy(false);
    }
  }
  return <div className="secondary-grid">
    <Panel title="Local HTTP collectors" extra={<button onClick={() => refresh(r => r + 1)}>Refresh</button>}>
      {inventory.loading ? <p className="note" role="status">Checking collector inventory…</p> :
        inventory.error ? <p className="note" role="alert">{inventory.error}</p> : !active ? <Empty>No registered collector devices.</Empty> : <>
        <div className="toolbar"><label>Device<select disabled={busy} value={active.profile.id} onChange={e => { select(e.currentTarget.value); report(''); }}>
          {inventory.value?.items.map(item => <option key={item.profile.id}>{item.profile.id}</option>)}</select></label>
          <Link to={`/workstation?source=live&device=${active.profile.id}`}>Open live telemetry</Link></div>
        <Values data={{ source: active.profile.source, cadence_ms: active.profile.cadence_ms, pending: active.pending, finalized: active.finalized,
          watermark_utc: active.watermark_ms != null ? new Date(active.watermark_ms).toISOString() : null,
          watermark_lag_ms: active.high_ms != null && active.watermark_ms != null ? active.high_ms - active.watermark_ms : null }} />
        <details><summary>Registered schema</summary><Details data={active.profile.signals} /></details>
      </>}
    </Panel>
    <Panel title="Live analysis binding">
      <Values data={{ device: monitor.value?.binding?.device, model: monitor.value?.binding?.detector,
        status: monitor.value?.status, problem: monitor.value?.problem, threshold: monitor.value?.threshold }} />
      {monitor.error && <p className="note" role="alert">{monitor.error}</p>}
      <div className="toolbar"><label>Saved detector<select value={choice} onChange={e => choose(e.currentTarget.value)} disabled={!active || busy}>
        <option value="">Choose model</option>{state.models.map(model => <option key={model.id + model.detector} value={`${model.id}/${model.detector}`}>
          {displayName(model.dataset)} · {detectorName(model.detector)} · {model.id.slice(0, 6)}
        </option>)}</select></label>
        <button className="primary" disabled={!active || !picked || busy} onClick={() => void bind()}>{busy ? 'Attaching…' : 'Attach detector & open'}</button>
      </div>
      <p className="note">The engine checks registered compressor inputs, units and training cadence before replacing the active binding.</p>
      {message && <p role="alert" className="notice">{message}</p>}
    </Panel>
  </div>;
}

function Runs({ initial }: { initial: string | null }) {
  const { models, loadingInventory } = useWorkbench();
  const ids = [...new Set(models.map(model => model.id))];
  const [runs, choose] = useState<string[]>(initial ? [initial] : []);
  const a = useReport<RunMetadata>(runs[0] ? `/api/v1/runs/${runs[0]}` : null);
  const b = useReport<RunMetadata>(runs[1] ? `/api/v1/runs/${runs[1]}` : null);
  const cols = [a.value, b.value].filter((item): item is RunMetadata => Boolean(item));
  const detectors = [...new Set(cols.flatMap(item => Object.keys(item.models)))];
  return <EngineeringSplit left={<Panel title="Saved experiment runs">
    {loadingInventory && <p className="note" role="status">Reading verified run inventory…</p>}
    {!loadingInventory && !ids.length && <Empty>No saved experiments in this run registry.</Empty>}
    {ids.map(id => <label key={id} className="queue-entry check-row"><input type="checkbox" checked={runs.includes(id)} disabled={runs.length === 2 && !runs.includes(id)}
      onChange={() => choose(runs.includes(id) ? runs.filter(item => item !== id) : [...runs, id])} /><span>{short(id)}<small> · {models.find(m => m.id === id)?.dataset}</small></span></label>)}
  </Panel>}>
    <Panel title="Run comparison" extra={<span className="tag">Immutable run metadata</span>}>
      {a.loading || b.loading ? <p className="note" role="status">Verifying models…</p> : a.error || b.error ? <p className="notice" role="alert">Run integrity could not be verified.</p>
        : !cols.length ? <Empty>Select up to two saved runs for a side-by-side comparison.</Empty>
          : <Table label="Model provenance comparison" headers={['Property', ...cols.map(item => short(item.id))]}>
            {['dataset', 'dataset_sha256', 'protocol_sha256', 'feature_schema_sha256', 'training_seed', 'commit_sha'].map(key =>
              <tr key={key}><th scope="row">{displayName(key)}</th>{cols.map(item => <td key={item.id} className="mono long-id">{String(dict(item)[key] ?? 'Unavailable')}</td>)}</tr>)}
          </Table>}
    </Panel>
    {!!cols.length && <Panel title="Validation operating points">
      <Table label="Saved detector calibration comparison" headers={['Detector / metric', ...cols.map(item => short(item.id))]}>
        {detectors.flatMap(kind => [['threshold', 'Frozen threshold'], ['validation_incidents_per_day', 'Incidents per observed day'],
          ['observed_days', 'Observed validation days']].map(([field, label]) =>
          <tr key={`${kind}/${field}`}><th scope="row">{detectorName(kind)}<small>{label}</small></th>
            {cols.map(item => {
              const model = dict(item.models[kind]);
              const setting = field === 'threshold' ? model.threshold : dict(model.calibration)[field!];
              return <td key={item.id} className="mono">{field === 'threshold' && setting === null ? 'Disabled' : number(setting, 5)}</td>;
            })}</tr>))}
      </Table>
    </Panel>}
    <div className="detail-grid">{cols.map(item => <Panel key={item.id} title={short(item.id)}>
      <Values data={{ dataset: item.dataset, feature_count: item.feature_names.length, validation_rows: item.validation.rows }} />
      <details open><summary>Detector state &amp; calibration</summary><Details data={item.models} /></details>
      <details><summary>Training and validation partitions</summary><Details data={item.training} /><Details data={item.validation} /></details>
      <details><summary>Runtime &amp; feature order</summary><Details data={item.environment} /><p className="note mono">{item.feature_names.join(' · ')}</p></details>
    </Panel>)}</div>
  </EngineeringSplit>;
}

export default function RegistryMode() {
  const [params, set] = useSearchParams();
  const tab = params.get('tab') ?? 'assets';
  return <main id="main">
    <PageTitle title="Registry" detail="Local equipment contracts, collectors and immutable model runs" />
    <div className="toolbar" aria-label="Registry sections">
      {[['assets', 'Assets & schemas'], ['collectors', 'Collectors'], ['models', 'Model runs & diff']].map(([key, label]) =>
        <button key={key} aria-pressed={tab === key} onClick={() => set({ tab: key! })}>{label}</button>)}
      <Link to="/validation">Experimental model evidence</Link>
    </div>
    {tab === 'collectors' ? <Collectors /> : tab === 'models' ? <Runs key={params.get('run')} initial={params.get('run')} /> : <Assets />}
  </main>;
}
