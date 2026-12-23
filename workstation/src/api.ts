import type { components, paths } from './api.generated';

type Schemas = components['schemas'];
export type ReviewPage = Schemas['ReviewPage'];
export type SavedReview = Schemas['SavedReview'];
export type Frame = Schemas['TelemetryFrame'];
export type Session = Schemas['SessionState'];
export type SessionOpen = paths['/api/v1/replay/sessions']['post']['requestBody']['content']['application/json'];
export type Control = Schemas['Control'];
export type Incident = Schemas['IncidentRecord'];
export type IncidentPage = Schemas['IncidentPage'];
export type Receipt = Schemas['ExportReceipt'];
export type Dataset = Schemas['DatasetInfo'];
export type Model = Schemas['ModelSummary'];
export type Channel = Schemas['ChannelInfo'];
export type Run = Schemas['RunSummary'];
export type RunMetadata = Schemas['RunMetadata'];
export type Engine = Schemas['EngineInfo'];
export type EventEnvelope = Schemas['EventEnvelope'];
export type RecordValue = Record<string, unknown>;

export const object = (value: unknown): value is RecordValue =>
  typeof value === 'object' && value !== null && !Array.isArray(value);
export const finite = (value: unknown): value is number =>
  typeof value === 'number' && Number.isFinite(value);
export const integer = (value: unknown): value is number =>
  typeof value === 'number' && Number.isSafeInteger(value);
export const identity = (value: unknown): value is string =>
  typeof value === 'string' && /^[a-f0-9]{32}$/.test(value);

const labels: Record<string, string> = {
  authentication_required: 'Enter the current local credential.',
  engine_unavailable: 'The local engine is unavailable. Check that Machinarch is serving.',
  review_revision_conflict: 'A newer review was saved. Load it before editing again.',
  review_evidence_changed: 'The evidence manifest has changed. This review cannot be saved against it.',
  review_storage_full: 'The local review store is full.',
  review_store_unavailable: 'The local review store could not be opened.',
  incompatible_api: 'The workstation and local API versions differ.',
  operation_rate_limited: 'The engine is busy. Try again shortly.',
  local_artifact_or_operation_failed: 'The operation failed. Check the verified local dataset and saved model.',
  session_not_found: 'The replay session no longer exists.',
  session_capacity_exceeded: 'The engine already has an active replay. Reconnect to inspect it.',
  seek_out_of_bounds: 'The requested position is outside this replay.',
  seek_cancelled_or_expired: 'Reconstruction stopped. The previous position was preserved.',
  export_row_limit_exceeded: 'This incident exceeds the 512-row evidence limit.',
  export_byte_limit_exceeded: 'This incident exceeds the 1 MiB evidence limit.',
  export_storage_exhausted: 'The local evidence directory is full.',
  incident_generation_changed: 'The replay generation changed. Select an incident from the current generation.',
  invalid_request: 'The engine rejected this request. Check the input and its bounds.',
  invalid_equipment_profile: 'Check the dataset identifier, source provenance, and profile JSON against a Registry preset.',
  invalid_equipment_upload: 'Choose a nonempty CSV or Parquet file and keep the profile within the upload limit.',
  bundle_not_found: 'This saved evidence bundle is no longer available locally.',
  timeout: 'The engine did not respond before the request deadline.',
  invalid_response: 'The engine returned an invalid or unsupported response.',
};

export class ApiError extends Error {
  constructor(readonly code: string, readonly status = 0) {
    super(labels[code] ?? (status ? 'The local engine rejected the request (' + status + ').' : labels.invalid_response));
  }
}

export const sleep = (ms: number, signal?: AbortSignal) => new Promise<void>((resolve, reject) => {
  if (signal?.aborted) { reject(signal.reason); return; }
  function abort() { clearTimeout(timer); reject(signal?.reason); }
  const timer = setTimeout(() => {
    signal?.removeEventListener('abort', abort);
    resolve();
  }, ms);
  signal?.addEventListener('abort', abort, { once: true });
});

export function sessionPath(id: string): string {
  if (!identity(id)) throw new ApiError('invalid_response');
  return '/api/v1/replay/sessions/' + id;
}

function url(path: string, query?: Record<string, string | number | boolean | undefined>): string {
  if (!path.startsWith('/api/v1/') || path.startsWith('//')) throw new ApiError('invalid_request');
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query ?? {})) {
    if (value !== undefined) params.set(key, String(value));
  }
  return path + (params.size ? '?' + params.toString() : '');
}

async function rejectResponse(response: Response): Promise<never> {
  let code = response.status === 401 ? 'authentication_required' : 'http_error';
  try {
    const data: unknown = await response.json();
    if (object(data) && object(data.error) &&
      typeof data.error.code === 'string' && /^[a-z_]{1,64}$/.test(data.error.code)) code = data.error.code;
  } catch { /* Preserve the HTTP status when the transport returns no JSON. */ }
  throw new ApiError(code, response.status);
}

type RequestOptions = { signal?: AbortSignal; timeout?: number; method?: 'POST' | 'DELETE'; body?: unknown };

export class Client {
  #token = '';
  #epoch = new AbortController();
  #reads = new Map<string, Promise<unknown>>();

  authenticate(token: string) {
    this.clear();
    this.#token = token;
  }

  clear() {
    this.#epoch.abort();
    this.#epoch = new AbortController();
    this.#reads.clear();
    this.#token = '';
  }

  async #fetch(path: string, options: RequestOptions, signal: AbortSignal, extra?: HeadersInit) {
    if (!this.#token) throw new ApiError('authentication_required', 401);
    const headers = new Headers(extra);
    headers.set('Authorization', 'Bearer ' + this.#token);
    if (options.method) headers.set('X-Machinarch-Intent', 'control');
    if (options.body !== undefined) headers.set('Content-Type', 'application/json');
    try {
      return await fetch(path, {
        method: options.method, body: options.body === undefined ? undefined : JSON.stringify(options.body),
        headers, signal, mode: 'same-origin', credentials: 'omit', redirect: 'error', cache: 'no-store',
      });
    } catch (failure) {
      if (signal.aborted) throw signal.reason;
      if (failure instanceof TypeError) throw new ApiError('engine_unavailable');
      throw failure;
    }
  }

  async #json(path: string, options: RequestOptions): Promise<unknown> {
    const timeout = AbortSignal.timeout(options.timeout ?? 15_000);
    const signal = AbortSignal.any([timeout, this.#epoch.signal, ...(options.signal ? [options.signal] : [])]);
    try {
      for (let attempt = 0; ; attempt++) {
        const response = await this.#fetch(path, options, signal);
        if (response.ok) return await response.json();
        if (response.status !== 429 || options.method || attempt >= 3) return await rejectResponse(response);
        await response.body?.cancel();
        await sleep(400 * (attempt + 1), signal);
      }
    } catch (failure) {
      if (timeout.aborted) throw new ApiError('timeout');
      if (failure instanceof SyntaxError) throw new ApiError('invalid_response');
      throw failure;
    }
  }

  read<T>(path: string, query?: Parameters<typeof url>[1], signal?: AbortSignal, timeout?: number): Promise<T> {
    const key = url(path, query);
    if (signal || timeout !== undefined) return this.#json(key, { signal, timeout }) as Promise<T>;
    const existing = this.#reads.get(key);
    if (existing) return existing as Promise<T>;
    const request = this.#json(key, {});
    this.#reads.set(key, request);
    void request.finally(() => {
      if (this.#reads.get(key) === request) this.#reads.delete(key);
    }).catch(() => undefined);
    return request as Promise<T>;
  }

  mutate<T>(path: string, method: 'POST' | 'DELETE', body?: unknown, timeout = 195_000, signal?: AbortSignal) {
    return this.#json(url(path), { method, body, timeout, signal }) as Promise<T>;
  }

  async report(bundle: string, abort: AbortSignal): Promise<Blob> {
    if (!identity(bundle)) throw new ApiError('invalid_request');
    const signal = AbortSignal.any([abort, this.#epoch.signal, AbortSignal.timeout(15_000)]);
    const response = await this.#fetch(`/api/v1/incident-reviews/${bundle}/report`, {}, signal);
    if (!response.ok) return await rejectResponse(response);
    if (!response.headers.get('content-type')?.startsWith('text/html;')) throw new ApiError('invalid_response');
    return await response.blob();
  }

  async uploadEquipment<T>(metadata: unknown, file: File, abort: AbortSignal): Promise<T> {
    if (!this.#token) throw new ApiError('authentication_required', 401);
    const bytes = new TextEncoder().encode(JSON.stringify(metadata));
    const header = new DataView(new ArrayBuffer(4));
    header.setUint32(0, bytes.length);
    const response = await fetch('/api/v1/equipment/import', {
      method: 'POST', headers: {
        Authorization: 'Bearer ' + this.#token, 'X-Machinarch-Intent': 'control',
        'Content-Type': 'application/octet-stream',
      },
      body: new Blob([header.buffer, bytes, file]),
      mode: 'same-origin', credentials: 'omit', redirect: 'error', cache: 'no-store',
      signal: AbortSignal.any([this.#epoch.signal, abort, AbortSignal.timeout(600_000)]),
    });
    if (!response.ok) return await rejectResponse(response);
    return await response.json() as T;
  }

  async events(id: string, after: number, signal: AbortSignal): Promise<ReadableStream<Uint8Array>> {
    const request = new AbortController();
    const combined = AbortSignal.any([signal, request.signal, this.#epoch.signal]);
    const timer = setTimeout(() => request.abort(new ApiError('timeout')), 12_000);
    try {
      const response = await this.#fetch(sessionPath(id) + '/events', {}, combined, {
        'Last-Event-ID': String(after), Accept: 'text/event-stream',
      });
      if (!response.ok) return await rejectResponse(response);
      if (!response.body || !response.headers.get('Content-Type')?.startsWith('text/event-stream')) {
        await response.body?.cancel();
        throw new ApiError('invalid_response');
      }
      return response.body;
    } finally {
      clearTimeout(timer);
    }
  }
}
