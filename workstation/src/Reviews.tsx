import { useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { ApiError } from './api';
import type { SavedReview } from './api';
import { displayName } from './format';
import { workbench } from './store';

const path = '/api/v1/incident-reviews';

export function ReportDownload({ bundle }: { bundle: string }) {
  const request = useRef<AbortController | null>(null);
  const [pending, busy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => () => request.current?.abort(), []);
  async function download() {
    const controller = new AbortController();
    request.current = controller;
    busy(true); setError('');
    try {
      const blob = await workbench.api.report(bundle, controller.signal);
      if (controller.signal.aborted) return;
      const objectURL = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = objectURL;
      link.download = `machinarch-${bundle}.html`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(objectURL), 1000);
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Report download failed.');
    } finally {
      if (!controller.signal.aborted) busy(false);
    }
  }
  return <div className="panel-actions">
    <button disabled={pending} onClick={() => void download()}>{pending ? 'Verifying evidence…' : 'Download printable HTML'}</button>
    {error && <p role="alert">{error}</p>}
  </div>;
}

export function ReviewEditor({ item, onSave, reload }: { item: SavedReview; onSave(): void; reload(): void }) {
  const [state, setState] = useState(item.state);
  const [note, setNote] = useState(item.note);
  const [classification, classify] = useState(item.classification ?? 'under_investigation');
  const [subsystem, tag] = useState(item.subsystem ?? '');
  const [confidence, certainty] = useState(item.confidence ?? 'low');
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState('');
  const [conflict, setConflict] = useState(false);
  const cancel = useRef<AbortController | null>(null);
  useEffect(() => () => cancel.current?.abort(), []);
  async function save(event: FormEvent) {
    event.preventDefault();
    if (pending || conflict) return;
    const controller = new AbortController();
    cancel.current = controller;
    setPending(true);
    setMessage('');
    try {
      await workbench.api.mutate<SavedReview>(path + '/' + item.bundle, 'POST', {
        expected_revision: item.revision, manifest_sha256: item.manifest_sha256, state, note, classification, subsystem, confidence,
      }, 15_000, controller.signal);
      if (!controller.signal.aborted) onSave();
    } catch (error) {
      if (controller.signal.aborted) return;
      setConflict(error instanceof ApiError && ['review_revision_conflict', 'review_evidence_changed'].includes(error.code));
      setMessage(error instanceof Error ? error.message : 'The review could not be saved.');
      workbench.report(error);
    } finally {
      if (!controller.signal.aborted) setPending(false);
    }
  }
  return <form onSubmit={event => void save(event)} className="review-form">
    <label>Review state<select value={state} disabled={pending || conflict} onChange={event => setState(event.target.value as SavedReview['state'])}>
      <option value="unreviewed">Unreviewed</option><option value="investigating">Investigating</option><option value="reviewed">Reviewed</option>
    </select></label>
    <label>Classification<select value={classification} disabled={pending || conflict} onChange={e => classify(e.currentTarget.value as typeof classification)}>
      {['under_investigation', 'mechanical_fault', 'process_upset', 'sensor_fault', 'false_alarm'].map(name => <option key={name} value={name}>{displayName(name)}</option>)}
    </select></label>
    <label>Suspected subsystem<input value={subsystem} maxLength={80} disabled={pending || conflict} onChange={e => tag(e.currentTarget.value)} /></label>
    <label>Confidence<select value={confidence} disabled={pending || conflict} onChange={e => certainty(e.currentTarget.value as typeof confidence)}>
      <option value="low">Low</option><option value="medium">Medium</option><option value="high">High</option>
    </select></label>
    <label>Operator note<textarea maxLength={500} rows={3} value={note} disabled={pending || conflict}
      onChange={event => setNote(event.target.value)} /></label>
    <div className="panel-actions">
      <button className="primary" disabled={pending || conflict ||
        (state === item.state && note === item.note && classification === item.classification && subsystem === item.subsystem && confidence === item.confidence)}>Save review</button>
      <span className="count">Revision {item.revision} · {note.length} / 500</span>
    </div>
    {message && <p role="alert">{message}</p>}
    {conflict && <button type="button" onClick={reload}>Discard draft and load latest review</button>}
  </form>;
}
