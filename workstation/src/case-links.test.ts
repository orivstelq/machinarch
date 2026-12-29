import { describe, expect, it } from 'vitest';
import { collectorSelection, matchesSelection, replaySelection } from './case-links';

describe('incident scope', () => {
  it('requires the original session and generation even when the number recurs', () => {
    const session = { id: 'a'.repeat(32), generation: 4 };
    const link = new URLSearchParams(replaySelection(session, 1));
    expect(matchesSelection(link, replaySelection(session, 1))).toBe(true);
    expect(matchesSelection(link, replaySelection({ ...session, generation: 5 }, 1))).toBe(false);
    expect(matchesSelection(link, replaySelection({ ...session, id: 'b'.repeat(32) }, 1))).toBe(false);
    expect(matchesSelection(new URLSearchParams('incident=1'), replaySelection(session, 1))).toBe(false);
  });

  it('rejects reused collector IDs after a binding or confirmation change', () => {
    const device = { device: 'a', dataset: 'synthetic' as const, model_sha256: 'a'.repeat(64), run_manifest_sha256: 'b'.repeat(64) };
    const alarm = { id: 2, start: 1700000000 };
    const link = new URLSearchParams(collectorSelection(device, alarm));
    expect(matchesSelection(link, collectorSelection(device, alarm))).toBe(true);
    for (const change of [{ device: 'b' }, { model_sha256: 'c'.repeat(64) }, { run_manifest_sha256: 'd'.repeat(64) }]) {
      expect(matchesSelection(link, collectorSelection({ ...device, ...change }, alarm))).toBe(false);
    }
    expect(matchesSelection(link, collectorSelection(device, { ...alarm, start: alarm.start + 1 }))).toBe(false);
  });
});
