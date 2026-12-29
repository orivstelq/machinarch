import { readFile, readdir } from 'node:fs/promises';
import { join } from 'node:path';
import { expect, test } from '@playwright/test';
import type { components } from '../src/api.generated';

test('inspect event-time finalized collector data and follow new samples', async ({ page, request }) => {
  const root = join(process.env.M5_E2E_DIRECTORY!, 'credentials');
  const [location] = await readdir(root);
  if (!location) throw new Error('Missing isolated collector test credential');
  const token = (await readFile(join(root, location, 'credential'), 'ascii')).trim();
  const headers = { Authorization: 'Bearer ' + token, 'X-Machinarch-Intent': 'control' };
  const prefix = '/api/v1/intake/devices';
  const device = 'press-fixture';
  const endpoint = `${prefix}/${device}`;
  const first = 1700000000000;
  const profile = { id: device, source: 'synthetic', cadence_ms: 1000, lateness_ms: 1500,
    flatline_after: 2, signals: { tp3: { unit: 'bar', minimum: 0, maximum: 20 } } };
  expect((await request.post(prefix, { headers, data: profile })).status()).toBe(201);
  const rows = [3, 0, 1, 2].map(n => ({ event_id: 'e' + n, event_ms: first + 1000 * n,
    values: { tp3: n === 3 ? null : 8 } }));
  expect((await request.post(endpoint + '/samples', { headers, data: { items: rows } })).ok()).toBe(true);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/workstation?source=live');
  await page.getByLabel('Local bearer credential').fill(token);
  await page.getByRole('button', { name: 'Connect', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Incoming telemetry' })).toBeVisible();
  await expect(page.getByLabel('Device')).toHaveValue(device);
  const table = page.getByRole('table', { name: 'Finalized incoming telemetry' });
  await expect(table.getByText('Valid · Flatline suspected', { exact: true })).toBeVisible();
  await expect(table.getByText('Missing', { exact: true })).toHaveCount(0);
  await page.getByRole('checkbox', { name: 'Follow samples' }).check();
  const newer = { event_id: 'e7', event_ms: first + 7000, values: { tp3: 99 } };
  const receipt = await request.post(endpoint + '/samples', { headers, data: { items: [newer] } });
  expect(receipt.ok()).toBe(true);
  const update = await receipt.json();
  expect((await request.post(endpoint + '/flush', { headers, data: { expected_revision: update.revision } })).ok()).toBe(true);
  await expect(table.getByText('Missing', { exact: true })).toBeVisible();
  await expect(table.getByText('Out of range', { exact: true })).toBeVisible();
  await expect(table.getByText('Gap · 4 s', { exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  const screenshot = process.env.MACHINARCH_INTAKE_SCREENSHOT;
  if (screenshot) {
    await page.setViewportSize({ width: 1320, height: 1060 });
    await page.screenshot({ path: screenshot, animations: 'disabled' });
  }
});

test('follow a scored collector through a finalized incident', async ({ page, request }) => {
  const root = join(process.env.M5_E2E_DIRECTORY!, 'credentials');
  const [location] = await readdir(root);
  if (!location) throw new Error('Missing isolated collector test credential');
  const token = (await readFile(join(root, location, 'credential'), 'ascii')).trim();
  const headers = { Authorization: 'Bearer ' + token, 'X-Machinarch-Intent': 'control' };
  // A preceding page can still occupy the shared 250 ms inventory read window.
  const inventory = () => request.get('/api/v1/runs', { headers });
  let response = await inventory();
  for (let retry = 1; response.status() === 429 && retry <= 3; retry++) {
    expect(await response.json()).toMatchObject({ error: { code: 'operation_rate_limited' } });
    await response.dispose();
    await new Promise(resolve => setTimeout(resolve, 400 * retry));
    response = await inventory();
  }
  expect(response.status()).toBe(200);
  const runs: components['schemas']['RunPage'] = await response.json();
  const run = runs.items.find(item => item.dataset === 'synthetic' && item.detectors.includes('pca'));
  if (!run) throw new Error('Missing Synthetic PCA fixture');
  const device = 'scored-fixture';
  const intake = '/api/v1/intake';
  const monitor = intake + '/monitor';
  const devicePath = `${intake}/devices/${device}`;
  const values = { tp2: 60, tp3: 75, h1: 35, dv_pressure: 0.15, reservoirs: 40,
    oil_temperature: 57, motor_current: 8, comp: 0, dv_electric: 1 };
  const units = { oil_temperature: 'degC', motor_current: 'A', comp: '1', dv_electric: '1' } as Record<string, string>;
  const signals = Object.fromEntries(Object.keys(values).map(name => [name, { unit: units[name] ?? 'bar' }]));
  expect((await request.post(intake + '/devices', { headers, data: {
    id: device, source: 'synthetic', cadence_ms: 10000, lateness_ms: 0, signals,
  } })).status()).toBe(201);
  expect((await request.get(monitor)).status()).toBe(401);
  const binding = { device, dataset: 'synthetic', detector: 'pca', run: run.id };
  expect((await request.post(monitor, { headers: { Authorization: 'Bearer ' + token }, data: binding })).status()).toBe(403);
  try {
    await page.goto('/registry?tab=collectors');
    await page.getByLabel('Local bearer credential').fill(token);
    await page.getByRole('button', { name: 'Connect', exact: true }).click();
    await page.getByLabel('Device').selectOption(device);
    await page.getByRole('combobox', { name: 'Saved detector', exact: true }).selectOption(`${run.id}/pca`);
    await page.getByRole('button', { name: 'Attach detector & open' }).click();
    await expect(page).toHaveURL(`/workstation?source=live&device=${device}`);
    expect(await (await request.get(monitor, { headers })).json()).toMatchObject({ binding });
    for (const start of [0, 16]) {
      const items = Array.from({ length: 16 }, (_, index) => {
        const n = start + index;
        return { event_id: 'e' + n, event_ms: 1700000000000 + 10000 * n, values: n < 31 ? values : {} };
      });
      expect((await request.post(devicePath + '/samples', { headers, data: { items } })).ok()).toBe(true);
    }
    await page.getByRole('checkbox', { name: 'Follow samples' }).check();
    await expect(page.getByRole('table', { name: 'Collector incidents' })).toContainText('Finalized');
    const state: components['schemas']['MonitorStatus'] = await (await request.get(monitor, { headers })).json();
    expect(state.scored).toBeGreaterThan(0);
    expect(state.items?.at(-1)).toMatchObject({ score: null, reason: 'missing_measurement' });
    await expect(page.getByRole('group', { name: 'Selected numerical values' })).toContainText('Score unavailable · Missing measurement');
    const stale = { ...state, items: state.items?.slice(0, -1) };
    await page.route('**/api/v1/intake/monitor', route => route.fulfill({ json: stale }));
    await page.getByRole('button', { name: 'Refresh', exact: true }).click();
    await expect(page.getByText(/newest finalized reading has no matching score/)).toBeVisible();
    await page.unroute('**/api/v1/intake/monitor');
    await page.getByRole('button', { name: 'Refresh', exact: true }).click();
    await expect(page.getByText(/newest finalized reading has no matching score/)).toHaveCount(0);
    await page.getByRole('link', { name: /Inspect collector incident/ }).click();
    await expect(page).toHaveURL(/confirmation=\d+/);
    await expect(page.getByRole('heading', { name: 'Collector incident context' })).toBeVisible();
    await expect(page.getByRole('group', { name: 'Selected numerical values' })).toContainText('Anomaly score');
    await expect(page.locator('.chart-foot span')).toContainText(/^0 s ·/);
    await page.getByLabel('Context before confirmation').selectOption('60');
    await expect(page.getByRole('heading', { name: 'Collector incident context' })).toBeVisible();
    await page.getByRole('link', { name: 'Open live source' }).click();
    await expect(page.getByLabel('Device')).toHaveValue(device);
  } finally {
    await expect.poll(async () => (await request.delete(monitor, { headers })).status()).toBe(204);
  }
});
