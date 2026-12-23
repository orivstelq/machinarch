import { useMemo, useState } from 'react';
import { finite, integer } from './api';
import type { RecordValue } from './api';
import type { ChartRow } from './chart-data';
import { Charts } from './Charts';
import { channelName, clockLabel, clockText, displayName, number, quality } from './format';
import { Empty, Panel, Table, Values, useReport, useWorkbench } from './ui';

const PAGE = 256;
const INITIAL = ['tp3', 'oil_temperature', 'motor_current', 'comp', 'dv_electric'];
type Cursor = { after_clock: number; after_row: number };
type Query = { start: string; end: string; channels: string; limit: number };

// Native datetime-local fields omit seconds when they are zero.
const sourceClock = (value: string) => value.length === 16 ? value + ':00' : value;

export function historyRows(items: RecordValue[], channels: string[]): ChartRow[] {
  return items.flatMap(item => {
    if (!integer(item.source_row) || !integer(item.clock_s) || typeof item.source_timestamp !== 'string') return [];
    const signals = {}, codes = {};
    for (const channel of channels) {
      const signal = item[channel];
      const code = item[channel + '_quality'];
      Object.assign(signals, { [channel]: finite(signal) ? signal : null });
      if (integer(code)) Object.assign(codes, { [channel]: code });
    }
    return [{
      position: item.source_row, clock: item.clock_s, label: item.source_timestamp,
      gap: finite(item.gap_seconds) && item.gap_seconds > 0,
      flag: Boolean(item.flatline_mask) || Object.values(codes).some(code => code !== 0),
      regime: String(item.regime), score: null, threshold: null, signals, codes,
    }];
  });
}

export default function Telemetry() {
  const state = useWorkbench();
  const metro = state.datasets.find(item => item.id === 'metropt3');
  const [start, setStart] = useState<string | null>(null);
  const [end, setEnd] = useState<string | null>(null);
  const [channels, setChannels] = useState(INITIAL);
  const [query, setQuery] = useState<(Query & { revision: number }) | null>(null);
  const [positions, setPositions] = useState<Cursor[]>([]);
  const [problem, setProblem] = useState('');
  const [selected, setSelected] = useState<number | null>(null);
  const first = start ?? (metro?.first_clock_s != null ? clockText(metro.first_clock_s).replace(' ', 'T') : '');
  const last = end ?? (metro?.first_clock_s != null ? clockText(metro.first_clock_s + 420).replace(' ', 'T') : '');
  const cursor = positions.at(-1);
  const report = useReport<{ items: RecordValue[] }>(query ? '/api/v1/telemetry' : null,
    query ? { ...query, ...cursor } : undefined);
  const names = query?.channels.split(',') ?? channels;
  const definitions = useMemo(() => state.engine?.channels.filter(channel => names.includes(channel.name)) ?? [], [state.engine, names]);
  const rows = useMemo(() => historyRows(report.value?.items ?? [], names), [report.value, names]);
  const focused = report.value?.items.find(row => row.source_row === selected);
  const lastRow = rows.at(-1);
  const toggle = (channel: string) => setChannels(current => current.includes(channel)
    ? current.filter(key => key !== channel) : [...current, channel]);

  return <>
    <Panel title="Historical query">
      <form onSubmit={event => {
        event.preventDefault();
        const duration = Date.parse(last + 'Z') - Date.parse(first + 'Z');
        if (!Number.isFinite(duration) || duration <= 0 || duration > 31 * 86400_000 || !channels.length) {
          setProblem('Choose at least one channel and an increasing interval of at most 31 days.'); return;
        }
        setProblem(''); setPositions([]); setSelected(null);
        setQuery({ start: sourceClock(first), end: sourceClock(last), channels: channels.join(','), limit: PAGE,
          revision: (query?.revision ?? 0) + 1 });
      }}>
        <div className="query-row">
          <label>Source start, inclusive<input type="datetime-local" step="1" required value={first} onChange={e => setStart(e.currentTarget.value)} /></label>
          <label>Source end, exclusive<input type="datetime-local" step="1" required value={last} onChange={e => setEnd(e.currentTarget.value)} /></label>
          <button className="primary" disabled={!metro?.available || report.loading}>Query telemetry</button>
          <span className="muted">31 days · 256 rows per page</span>
        </div>
        <fieldset className="channels"><legend>Registered channels</legend>
          {state.engine?.channels.map(channel => <label key={channel.name}>
            <input type="checkbox" checked={channels.includes(channel.name)} onChange={() => toggle(channel.name)} />
            {channelName(channel)} <small className="mono">{channel.unit}</small>
          </label>)}
        </fieldset>
      </form>
      {problem && <p role="alert" className="notice">{problem}</p>}
    </Panel>
    {!metro?.available && <p className="notice">MetroPT-3 history requires its verified local registry. Synthetic telemetry is available in replay.</p>}
    <div className="secondary-grid">
      <Panel title="Artifact identity"><Values data={{ raw_sha256: metro?.raw_sha256, normalized_sha256: metro?.sha256,
        observations: metro?.rows, source_clock: metro?.clock_basis, license: metro?.license }} /></Panel>
      <Panel title="Quality interpretation"><p className="note">Validity codes identify missing or invalid measurements. Suspected analog flatlines preserve valid readings and do not confirm sensor faults. Times are displayed in the source clock domain.</p>
        {focused && <Values data={{ source_row: focused.source_row, time: focused.source_timestamp, regime: focused.regime,
          gap_seconds: focused.gap_seconds, flatline_mask: focused.flatline_mask, conflicting_duplicate: focused.conflicting_duplicate }} />}
      </Panel>
    </div>
    {query && <div className="stack">
      {report.loading ? <p className="notice" role="status">Loading bounded telemetry</p>
        : report.error ? <p className="notice">Telemetry query failed. Check the source interval and dataset state.</p>
        : !rows.length ? <p className="notice">No observations matched this interval.</p>
        : <>
           <Charts key={`${query.revision}:${positions.length}`} rows={rows} channels={definitions.slice(0, 6)}
             inspect={row => setSelected(row.position)} selectedPosition={selected ?? undefined} />
          {definitions.length > 6 && <p className="note">The chart shows the first six selected channels. The table contains all selected channels.</p>}
          <Panel title="Observation table" extra={<span className="mono count">Page {positions.length + 1}</span>}>
            <Table label="Historical telemetry records" headers={['Source row', 'Source time', 'Regime', 'Quality', ...definitions.map(c => channelName(c) + ' [' + c.unit + ']')]}>
              {rows.map(row => <tr key={row.position} className={selected === row.position ? 'selected' : undefined}>
                <td><button className="table-link mono" onClick={() => setSelected(row.position)}>{number(row.position, 0)}</button></td>
                <td className="mono">{clockLabel(row.label)}</td><td>{displayName(row.regime)}</td>
                <td>{row.gap ? 'Gap' : row.flag ? 'Flagged' : 'Valid'}</td>
                {definitions.map(channel => <td key={channel.name} className="mono" title={quality[row.codes[channel.name] ?? -1]}>
                  {number(row.signals[channel.name])}{(row.codes[channel.name] ?? 0) > 0 && <small> · {quality[row.codes[channel.name]!]}</small>}
                </td>)}</tr>)}
            </Table>
            <div className="pager">
              <button disabled={!positions.length} onClick={() => setPositions(old => old.slice(0, -1))}>Previous</button>
              <button disabled={rows.length !== PAGE || !lastRow || positions.length >= 31}
                onClick={() => lastRow && setPositions(old => [...old, { after_clock: lastRow.clock, after_row: lastRow.position }])}>Next page</button>
              <span className="muted">{rows.length} observations in this page{positions.length >= 31 ? ' · Narrow the interval for more pages' : ''}</span>
            </div>
          </Panel>
        </>}
    </div>}
    {!query && <Empty>Select channels and query an interval to inspect observations.</Empty>}
  </>;
}
