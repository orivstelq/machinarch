import { useEffect, useState, useSyncExternalStore } from 'react';
import type { ReactNode } from 'react';
import { workbench } from './store';
import { displayName, value } from './format';
import { object } from './api';

export const useWorkbench = () => useSyncExternalStore(workbench.subscribe, workbench.snapshot);

export function PageTitle({ title, detail, children }: { title: string; detail: string; children?: ReactNode }) {
  return <div className="page-title"><div><h1>{title}</h1><p>{detail}</p></div>{children}</div>;
}

export function Panel({ title, extra, children }: { title: string; extra?: ReactNode; children: ReactNode }) {
  return <section className="panel"><div className="panel-head"><h2>{title}</h2>{extra}</div>{children}</section>;
}

export function Values({ data }: { data: Record<string, unknown> }) {
  return <dl className="values">{Object.entries(data).map(([key, item]) =>
    <div key={key}><dt>{displayName(key)}</dt><dd className="mono">{value(item)}</dd></div>)}</dl>;
}

export function Table({ headers, children, label }: {
  headers: string[]; children: ReactNode; label: string;
}) {
  return <div className="table-scroll" tabIndex={0} role="region" aria-label={label}>
    <table aria-label={label}><thead><tr>{headers.map(name => <th key={name} scope="col">{name}</th>)}</tr></thead>
      <tbody>{children}</tbody></table>
  </div>;
}

export function Empty({ children }: {children: ReactNode}) {
  return <p className="empty">{children}</p>;
}

export function Details({ data, depth = 0 }: { data: unknown; depth?: number }) {
  if (depth >= 4 || !object(data)) return <span>{value(data)}</span>;
  return <div className="stack detail-tree">
    {Object.entries(data).map(([key, item]) =>
      object(item) ? <details key={key}><summary>{displayName(key)}</summary><Details data={item} depth={depth + 1} /></details>
        : <div className="detail-row" key={key}><span>{displayName(key)}</span><strong className="mono">{value(item)}</strong></div>)}
  </div>;
}

export type Load<T> = { value: T | null; loading: boolean; error: string | null };
export function useReport<T>(path: string | null, query?: Record<string, string | number | boolean>, timeout?: number): Load<T> {
  const queryKey = JSON.stringify(query ?? {});
  const key = JSON.stringify([path, queryKey]);
  const [result, update] = useState<{ key: string; load: Load<T> } | null>(null);
  useEffect(() => {
    if (!path) return;
    const request = new AbortController();
    void workbench.api.read<T>(path, JSON.parse(queryKey) as Record<string, string>, request.signal, timeout).then(value => {
      if (!request.signal.aborted) update({ key, load: { value, loading: false, error: null } });
    }).catch((error: unknown) => {
      if (!request.signal.aborted) {
        workbench.report(error);
        update({ key, load: { value: null, loading: false, error: 'The saved local response could not be loaded.' } });
      }
    });
    return () => request.abort();
  }, [key, path, queryKey, timeout]);
  return result?.key === key ? result.load : { value: null, loading: Boolean(path), error: null };
}
