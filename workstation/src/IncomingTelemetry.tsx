import { collectorSelection } from './case-links';
import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import type { components } from './api.generated';
import type { ChartRow } from './chart-data';
import { Charts } from './Charts';
import { displayName, number } from './format';
import { workbench } from './store';
import { Empty, Panel, Table, Values, useWorkbench } from './ui';

type DevicePage = components['schemas']['DevicePage'];
type History = components['schemas']['History'];
type MonitorStatus = components['schemas']['MonitorStatus'];

function clock(ms: number | null | undefined) {
  return ms == null ? 'Unavailable' : new Date(ms).toISOString();
}

export function IncomingTelemetry({ initialDevice = '' }: { initialDevice?: string }) {
  const state = useWorkbench();
  const [selected, select] = useState(initialDevice);
  const [channel, chooseChannel] = useState('');
  const [inventory, setInventory] = useState<DevicePage | null>(null);
  const [history, setHistory] = useState<History | null>(null);
  const [monitor, setMonitor] = useState<MonitorStatus | null>(null);
  const [failure, setFailure] = useState('');
  const [follow, setFollow] = useState(false);
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    const abort = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let refreshing = false;
    async function poll() {
      if (refreshing || abort.signal.aborted) return;
      refreshing = true;
      try {
        const devices = await workbench.api.read<DevicePage>('/api/v1/intake/devices', undefined, abort.signal);
        const active = selected ? devices.items.find(item => item.profile.id === selected) : devices.items[0];
        if (abort.signal.aborted) return;
        setInventory(devices);
        if (!active) {
          setFailure('');
          setHistory(null);
          setMonitor(null);
          return;
        }
        const [data, scoring] = await Promise.all([
          workbench.api.read<History>(
            '/api/v1/intake/devices/' + encodeURIComponent(active.profile.id) + '/samples',
            { limit: 48 }, abort.signal,
          ),
          workbench.api.read<MonitorStatus | null>('/api/v1/intake/monitor', undefined, abort.signal),
        ]);
        if (abort.signal.aborted) return;
        setHistory(data);
        setMonitor(scoring);
        setFailure('');
      } catch (error) {
        if (!abort.signal.aborted) {
          workbench.report(error);
          setFailure('Refresh failed. Displayed observations and scores are from the last successful refresh.');
        }
      } finally {
        refreshing = false;
        if (follow && !abort.signal.aborted) timer = setTimeout(() => void poll(), 2000);
      }
    }
    void poll();
    return () => { if (timer) clearTimeout(timer); abort.abort(); };
  }, [selected, refresh, follow]);

  const active = !selected || history?.device.profile.id === selected ? history?.device : undefined;
  const scoring = monitor?.binding?.device === active?.profile.id ? monitor : null;
  const lastProjection = scoring?.items?.at(-1);
  const latestScore = scoring?.items?.find(item => item.event_ms === active?.last_ms);
  const unmatched = active?.last_ms != null && scoring && !latestScore;
  const channelNames = Object.keys(active?.profile.signals ?? {});
  const picked = channelNames.includes(channel) ? channel : channelNames[0] ?? "";
  const definitions = useMemo(() => state.engine?.channels.filter(item => item.name === picked ||
    (active?.profile.signals[item.name] && ['tp3', 'motor_current', 'oil_temperature'].includes(item.name))) ?? [], [active, picked, state.engine]);
  const rows: ChartRow[] = useMemo(() => {
    const scores = new Map(scoring?.items?.map(item => [item.event_ms, item]));
    return (active ? history?.items ?? [] : []).map(item => {
      const result = scores.get(item.event_ms);
      return {
        position: item.event_ms, clock: item.event_ms / 1000, label: clock(item.event_ms),
        gap: item.gap_ms != null, flag: Object.values(item.readings).some(reading => reading.status !== 'valid' || reading.flatline),
        regime: result?.regime ?? 'unknown', signals: Object.fromEntries(Object.entries(item.readings).map(([key, r]) => [key, r.value])),
        codes: Object.fromEntries(Object.entries(item.readings).map(([key, r]) => [key, { valid: 0, missing: 1, invalid_digital: 4, out_of_range: 5 }[r.status]])),
        scoreReason: result?.reason ?? 'no_matching_score_projection',
        score: result?.score ?? null, threshold: scoring?.threshold ?? null,
      };
    });
  }, [active, history, scoring]);

  return <div className="stack">
    <Panel title="Incoming telemetry" extra={<div className="panel-actions">
      <button type="button" onClick={() => setRefresh(value => value + 1)}>Refresh</button>
      <label className="check-row"><input type="checkbox" checked={follow} onChange={e => setFollow(e.currentTarget.checked)} /> Follow samples</label>
    </div>}>
      {failure && <p role="alert">{failure}</p>}
      {inventory == null ? !failure && <p className="note" role="status">Checking the local collector inventory…</p>
        : !inventory.items.length ? <Empty>No collectors are registered. Send the synthetic collector example or register a local device through the intake API.</Empty>
        : <>
          <div className="query-row">
            <label>Device<select value={selected || inventory.items[0]?.profile.id}
              onChange={e => { select(e.currentTarget.value); setHistory(null); }}>
              {selected && !inventory.items.some(item => item.profile.id === selected) && <option value={selected} disabled>{selected} · Unavailable</option>}
              {inventory.items.map(item => <option key={item.profile.id} value={item.profile.id}>{item.profile.id}</option>)}
            </select></label>
            {active && <label>Signal<select value={picked} onChange={e => chooseChannel(e.currentTarget.value)}>
              {channelNames.map(name => <option key={name} value={name}>{name} [{active.profile.signals[name]?.unit ?? ""}]</option>)}
            </select></label>}
          </div>
          {!active && !failure && <p className="note" role="status">{selected && !inventory.items.some(item => item.profile.id === selected)
            ? 'The requested device is not registered. Select an available collector.' : 'Reading finalized observations…'}</p>}
          {active && <Values data={{
            source: active.profile.source === 'synthetic' ? 'Synthetic collector' : 'Operator collector',
            finalized_samples: active.finalized, pending_reorder: active.pending,
            watermark_utc: clock(active.watermark_ms), last_finalized_utc: clock(active.last_ms),
          }} />}
        </>}
      <p className="note">Shows up to 48 finalized observations in UTC. Incoming samples are checked for data quality before inclusion.</p>
      {scoring && <>
        {unmatched && <p role="status" className="notice">The newest finalized reading has no matching score projection. Last processed time {clock(lastProjection?.event_ms)}.</p>}
        <Values data={{
          scoring: displayName(scoring.status),
          model: scoring.binding?.detector, run: scoring.binding?.run,
          processed_rows: scoring.position, scored_rows: scoring.scored, unscorable_rows: scoring.unscorable,
          score_time_utc: clock(latestScore?.event_ms), score: latestScore?.score,
          threshold: scoring.threshold, regime: latestScore?.regime,
          unavailable_reason: scoring.problem ?? (unmatched ? 'No matching projection' : latestScore?.reason),
        }} />
      </>}
      {monitor?.problem && !monitor.binding && <p role="alert">The collector monitor could not be recovered.</p>}
    </Panel>
    {rows.length > 0 && <Charts title="Finalized collector signals" key={(active?.profile.id ?? "") + picked}
      rows={rows} channels={definitions} scoring={Boolean(scoring)} />}
    {scoring?.binding && Boolean(scoring.incidents?.length) && <Panel title="Collector incidents">
      <Table label="Collector incidents" headers={['Incident', 'State', 'Start UTC', 'Last observation UTC']}>
        {[...(scoring?.incidents ?? [])].reverse().map(item => <tr key={item.id}>
          <td><Link aria-label={`Inspect collector incident ${item.id}`} to={'/cases?' + new URLSearchParams(collectorSelection(scoring.binding!, item))}>{item.id}</Link></td><td>{displayName(item.state)}</td>
          <td className="mono">{clock(item.start * 1000)}</td>
          <td className="mono">{clock(item.end * 1000)}</td>
        </tr>)}
      </Table>
    </Panel>}
    {active && history && history.items.length > 0 && <Panel title="Finalized samples">
      <Table label="Finalized incoming telemetry" headers={['Event time UTC', 'Observed interval', 'Reading', 'Quality']}>
        {[...history.items].reverse().map(item => {
          const reading = item.readings[picked];
          return <tr key={item.event_id}>
            <td className="mono">{clock(item.event_ms)}</td>
            <td>{item.gap_ms == null ? 'No gap flagged' : `Gap · ${item.gap_ms / 1000} s`}</td>
            <td className="mono">{number(reading?.value)}</td>
            <td>{reading ? displayName(reading.status) : 'Unavailable'}{reading?.flatline ? ' · Flatline suspected' : ''}</td>
          </tr>;
        })}
      </Table>
    </Panel>}
  </div>;
}
