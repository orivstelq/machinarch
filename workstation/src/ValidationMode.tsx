import { useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import type { components } from './api.generated';
import { dict, detectorName, displayName, number, short } from './format';
import LegacyComparisons, { metric } from './Evaluation';
import { Empty, PageTitle, Panel, Table, Values, useReport } from './ui';

const ROOT = '/api/v1/equipment/benchmarks';
type Benchmark = components['schemas']['Benchmark'];
type ReportLabel = components['schemas']['ReportLabel'];
const dataList = (value: unknown) => Array.isArray(value) ? value.map(dict) : [];
const ratio = (value: unknown) => typeof value === 'number' ? number(100 * value, 1) + '%' : 'Unavailable';

function Tradeoff({ data, cutoff, cycle }: { data: unknown; cutoff: unknown; cycle: boolean }) {
  const points = dataList(data).flatMap(row => {
    const x = cycle ? row.threshold : row.incidents_per_observed_day;
    const y = cycle ? row.exceedances_per_100_cycles : row.event_recall;
    return typeof x === 'number' && typeof y === 'number' ? [{ x, y, selected: row.threshold === cutoff }] : [];
  });
  const xMax = Math.max(1, ...points.map(p => p.x)), yMax = Math.max(1, ...points.map(p => p.y));
  return <Panel title={cycle ? 'Validation cycle cutoff' : 'Validation operating curve'}>
    {points.length ? <svg viewBox="0 0 470 174" className="science-svg" role="img"
      aria-label={cycle ? 'Threshold versus exceedances per 100 validation cycles' : 'Validation incident frequency versus event recall'}>
      <path d="M65 16 V135 H449 M65 76 H449" fill="none" stroke="var(--border-hairline)" />
      <path d={points.map(({ x, y }, i) => `${i ? 'L' : 'M'}${65 + x / xMax * 382} ${135 - y / yMax * 118}`).join(' ')}
        stroke="var(--trace-primary)" fill="none" />
      {points.map((point, i) => <circle key={i} cx={65 + point.x / xMax * 382} cy={135 - point.y / yMax * 118}
        r={point.selected ? 5 : 3} fill={point.selected ? 'var(--state-warning)' : 'var(--trace-primary)'}>
        <title>{`${number(point.x, 4)} / ${number(point.y, 4)}${point.selected ? ' · frozen operating point' : ''}`}</title></circle>)}
      <text x="58" y="21" textAnchor="end">{cycle ? number(yMax, 2) : '100%'}</text>
      <text x="58" y="80" textAnchor="end">{cycle ? number(yMax / 2, 2) : '50%'}</text>
      <text x="58" y="135" textAnchor="end">{cycle ? '0' : '0%'}</text>
      <text x="13" y="76" textAnchor="middle" transform="rotate(-90 13 76)">{cycle ? 'Exceedances / 100 cycles' : 'Event recall (%)'}</text>
      <text x="65" y="150">0</text><text x="448" y="150" textAnchor="end">{number(xMax, 2)}</text>
      <text x="255" y="166" textAnchor="middle">{cycle ? 'Cutoff (model score)' : 'Incidents per scored operating day'}</text>
    </svg> : <Empty>No points with both compatible validation metrics.</Empty>}
    <p className="note">{cutoff == null ? 'Calibration disabled alarms or exceedance classification.' : `Frozen cutoff ${number(cutoff, 6)}. Ochre marks the selected candidate.`}
      {cycle ? ' Vertical axis: exceedances per 100 scored validation cycles.' : ' Vertical axis: recall on the validation annotations.'}</p>
  </Panel>;
}

function EventStrip({ traces, clocks, dataset, partition, disabled }: {
  disabled: boolean;
  traces: Record<string, unknown>[]; clocks: Record<string, number>; dataset: string; partition: string;
}) {
  const events = traces.flatMap(trace => dataList(trace.events));
  const max = Math.max(1, ...events.map(item => typeof item.delay_seconds === 'number' ? item.delay_seconds : 0));
  return <Panel title="Event confirmation offsets" extra={<span className="count">{events.length} annotated intervals</span>}>
    {!!events.length ? <div className="event-strip">
      {events.slice(0, 32).map((event, i) => {
        const name = String(event.event), delay = typeof event.delay_seconds === 'number' ? event.delay_seconds : null;
        const clock = clocks[name];
        return <div key={i}><span title={name}>{displayName(name.split('/').at(-1) ?? name)}
            <small className="mono">{number(event.scored_rows, 0)} / {number(event.observed_rows, 0)} scored</small></span>
          <span className="event-track" aria-hidden="true">{delay !== null && <i style={{ left: `${Math.min(99, 100 * delay / max)}%` }} />}</span>
          <span className={delay === null ? 'busy' : 'mono'}>{delay !== null ? `+${number(delay, 0)} s` : disabled ? 'Alarms disabled' : event.scored_rows === 0 ? 'Unscorable' : 'Missed'}</span>
          {clock != null && <Link to={`/workstation?asset=${dataset}&partition=${partition}&clock=${clock}`}>Inspect</Link>}
        </div>;
      })}</div> : <Empty>No annotated onset times for this evaluation.</Empty>}
    <p className="note">Zero marks annotated onset. Positive values measure confirmation delay. Counts show score availability within each interval.</p>
    {events.length > 32 && <p className="note">Showing the first 32 annotated intervals.</p>}
    {Object.keys(clocks).length > 0 && <p className="note">Inspect opens the source observations using a saved replay detector.</p>}
  </Panel>;
}

function Benchmarks() {
  const inventory = useReport<ReportLabel[]>(ROOT);
  const [dataset, setDataset] = useState('synthetic');
  const [part, choose] = useState('test');
  const [selected, select] = useState('tcn-autoencoder');
  const [common, restrict] = useState(false);
  const active = inventory.value?.find(item => item.id === dataset) ?? inventory.value?.[0];
  const report = useReport<Benchmark>(active ? `${ROOT}/${active.id}` : null);
  const clockSource = active?.id === 'metropt3' || active?.id === 'synthetic' ? active.id : null;
  const anchors = useReport<Record<string, number>>(clockSource && part !== 'fresh' ? `/api/v1/equipment/event-clocks/${clockSource}` : null,
    { partition: part === 'validation' ? 'validation' : 'test' });
  const models = dict(report.value?.fit.models);
  const heldout = dict(dict(report.value?.scores)[part]);
  const cycle = active?.id === 'fd002' || active?.id === 'fd004';
  const rows = Object.keys(models).map(key => {
    const value = part === 'validation' ? dict(dict(models[key]).validation) : dict(heldout[key]);
    return { key, value, comparison: part !== 'validation' && common ? dict(value.common_coverage) : value, fit: dict(models[key]) };
  });
  const focus = rows.find(item => item.key === selected) ?? rows[0];
  const traces = dataList(focus?.value.traces);
  const rates = dict(focus?.fit.calibration);
  return <>
    <div className="toolbar"><label>Benchmark dataset<select value={active?.id ?? ''} onChange={event => { setDataset(event.currentTarget.value); choose('test'); }}>
      {!active && <option value="">No local benchmark bundles</option>}
      {inventory.value?.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
      <label>Partition<select value={part} onChange={event => choose(event.currentTarget.value)} disabled={!active}>
        <option value="validation">Validation</option><option value="test">Held-out test</option>{active?.id === 'synthetic' && <option value="fresh">Seed 91027 holdout</option>}
      </select></label>
      <label className="check-row"><input type="checkbox" checked={common && part !== 'validation'} disabled={part === 'validation' || !report.value}
        onChange={e => restrict(e.currentTarget.checked)} /> Common scoring coverage</label>
      <span className="tag warn">Dynamic TCN · experimental · not promoted</span>
    </div>
    {inventory.loading || report.loading ? <p className="notice" role="status">Loading and verifying benchmark artifacts…</p> : inventory.error || report.error
      ? <p className="notice" role="alert">The local benchmark could not be verified.</p> : !report.value || !active
        ? <Panel title="Equipment benchmark evidence"><Empty>No local equipment benchmark bundle is registered. Accepted comparisons remain available in this mode.</Empty></Panel>
        : <>
          <Panel title="Detector comparison" extra={<span className="mono count">{short(report.value.fit.source_sha256)}</span>}>
            <Table label="Detector validation matrix" headers={cycle ? ['Detector', 'Coverage', 'Exceedances / 100 scored cycles', 'Median inference (1 / 256)']
              : ['Detector', 'Coverage', 'Event recall', 'Event precision', 'Affiliation P / R', 'Full VUS-PR', active.id === 'metropt3' ? 'Unverified / day' : 'False alarms / day', 'Median delay', 'Inference (1 / 256)']}>
              {rows.map(({ key, comparison: value, fit }) => {
                const latency = dict(fit.latency);
                return <tr key={key} className={key === focus?.key ? 'selected' : ''}>
                  <td><button className="table-link" aria-pressed={key === focus?.key} onClick={() => select(key)}>
                    {key === 'tcn-autoencoder' ? 'Dynamic TCN · candidate' : detectorName(key)}</button></td>
                  <td className="mono">{ratio(value.score_coverage)}
                    <small>{number(value.scored ?? value.scored_cycles, 0)} / {number(value.rows ?? value.cycles, 0)}</small>
                    {dict(fit.calibration).threshold == null && <small>{cycle ? 'Cutoff disabled' : 'Alarms disabled'}</small>}</td>
                  {cycle ? <td>{metric(value.threshold_exceedances_per_100_scored_cycles, 'Validation cutoff unavailable')}</td> : <>
                    <td className="mono">{value.event_recall == null ? 'Unavailable' : `${value.confirmations} / ${value.events}`}</td>
                    <td>{metric(value.event_precision, 'Authoritative event precision unavailable')}</td>
                    <td>{value.affiliation_precision == null && value.affiliation_recall == null ? 'Unavailable' : `${number(value.affiliation_precision, 3)} / ${number(value.affiliation_recall, 3)}`}</td>
                    <td>{metric(value.full_vus_pr, 'Requires regular trace and complete labels')}</td>
                    <td>{metric(active.id === 'metropt3' ? value.unverified_alarms_per_observed_day : value.known_false_alarms_per_observed_day, 'False-alarm truth unavailable')}</td>
                    <td>{value.median_confirmation_delay_seconds == null ? 'Unavailable' : `${number(value.median_confirmation_delay_seconds, 0)} s`}</td>
                  </>}
                  <td className="mono">{number(latency.median_batch_1_ms, 3)} / {number(latency.median_batch_256_ms, 3)} ms</td>
                </tr>;
              })}
            </Table>
            <p className="note">{common && part !== 'validation'
              ? 'The comparison matrix uses common coverage. Event and regime panels retain each detector’s original coverage.'
              : 'Coverage shows scored / observed. Scored subsets can differ across detectors.'}</p>
            <p className="note">{cycle ? 'Engine-cycle exceedances. There are no supplied onset times, event truth or elapsed-time alarm labels.'
              : active.id === 'metropt3' ? 'Conditional civil-clock matches. Unmatched alarms have unknown truth.'
                : active.id === 'skab' ? 'SKAB timing is irregular; affiliation and full-series VUS-PR are withheld.'
                  : 'Full-series VUS-PR places abstentions below finite scores. This is separate from the accepted frozen-slice metric.'}</p>
          </Panel>
          {focus && <>
            <div className="secondary-grid">
              <Tradeoff data={focus.fit.validation_curve ?? rates.candidates} cutoff={rates.threshold} cycle={cycle} />
              {cycle ? <Panel title="Engine-cycle score behavior"><Values data={dict(focus.value.early_cycles_1_to_40)} />
                <details><summary>Cycles after 40</summary><Values data={dict(focus.value.later_cycles)} /></details>
                <Table label="Engine cycle results" headers={['Engine', 'Scored cycles', 'First exceedance']}>
                  {dataList(focus.value.engines).map((item, i) => <tr key={i}><td>{String(item.engine)}</td><td>{number(item.scored_cycles, 0)}</td><td>{number(item.first_exceedance_cycle, 0)}</td></tr>)}
                </Table></Panel> : <EventStrip disabled={rates.threshold == null} traces={traces} clocks={anchors.value ?? {}} dataset={clockSource ?? ''} partition={part} />}
            </div>
            <Panel title="Per-regime coverage & alarm distribution">
              <Table label="Regime evaluation coverage" headers={['Regime', 'Observations', 'Scored', cycle ? 'Exceedances' : 'Alarms']}>
                {Object.entries(dict(focus.value.regimes)).map(([key, item]) => {
                  const r = dict(item);
                  return <tr key={key}><td>{displayName(key)}</td><td>{number(r.rows ?? r.cycles, 0)}</td>
                    <td>{number(cycle ? r.scored_cycles : r.scored ?? 0, 0)}</td>
                    <td>{number(cycle ? r.exceedances : r.alarms ?? 0, 0)}</td></tr>;
                })}
              </Table>
              <details><summary>Score exclusions</summary><Values data={dict(focus.value.exclusions)} /></details>
            </Panel>
          </>}
        </>}
  </>;
}

export default function ValidationMode() {
  const [params, set] = useSearchParams();
  const accepted = params.get('view') === 'accepted';
  return <main id="main"><PageTitle title="Validation" detail="Frozen operating points, score coverage and annotated event evidence">
    <div className="tabs" aria-label="Evaluation family"><button aria-pressed={!accepted} onClick={() => set({})}>Equipment experiment</button>
      <button aria-pressed={accepted} onClick={() => set({ view: 'accepted' })}>Accepted comparisons</button></div>
  </PageTitle>{accepted ? <LegacyComparisons /> : <Benchmarks />}</main>;
}
