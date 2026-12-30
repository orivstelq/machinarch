import type { Incident, Session } from './api';
import type { components } from './api.generated';

type Binding = components['schemas']['Binding'];

export function replaySelection(session: Pick<Session, 'id' | 'generation'>, id: number) {
  return { incident: String(id), session: session.id, generation: String(session.generation) };
}

export function collectorSelection(binding: Binding, alarm: Pick<Incident, 'id' | 'start'>) {
  return {
    live: String(alarm.id), device: binding.device, model: binding.model_sha256,
    manifest: binding.run_manifest_sha256, confirmation: String(alarm.start),
  };
}

export function matchesSelection(params: URLSearchParams, expected: Record<string, string>) {
  return Object.entries(expected).every(([name, value]) => params.get(name) === value);
}
