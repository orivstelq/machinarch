import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdir, mkdtemp, readFile, readdir, writeFile } from 'node:fs/promises';
import { createServer } from 'node:net';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { expect, test } from '@playwright/test';
import type { Page } from '@playwright/test';

async function portNumber() {
  const probe = createServer();
  probe.listen(0, '127.0.0.1');
  await once(probe, 'listening');
  const address = probe.address();
  if (!address || typeof address === 'string') throw new Error('No local fixture port');
  await new Promise<void>((done, fail) => probe.close(error => error ? fail(error) : done()));
  return address.port;
}

async function start(root: string, port: number) {
  const env = { ...process.env };
  delete env.M5_ACCEPTED_CHECKOUT;
  const child = spawn(process.env.M5_TEST_PYTHON ?? '../.venv/bin/python',
    ['e2e/serve_fixture.py', root, String(port)], { env, stdio: 'ignore' });
  const url = 'http://127.0.0.1:' + port;
  const stop = async () => {
    if (child.exitCode !== null || child.signalCode !== null) return;
    const ended = once(child, 'exit');
    child.kill('SIGTERM');
    await ended;
  };
  try {
    await expect.poll(async () => {
      if (child.exitCode !== null) throw new Error('Fixture exited');
      try { return (await fetch(url + '/healthz', { signal: AbortSignal.timeout(1000) })).ok; }
      catch { return false; }
    }, { timeout: 90_000 }).toBe(true);
    const [directory] = await readdir(join(root, 'credentials'));
    const key = (await readFile(join(root, 'credentials', directory!, 'credential'), 'ascii')).trim();
    return { url, key, stop };
  } catch (error) { await stop(); throw error; }
}

async function login(page: Page, server: { url: string; key: string }, route: string) {
  await page.goto(server.url + route);
  await page.getByLabel('Local bearer credential').fill(server.key);
  await page.getByRole('button', { name: 'Connect', exact: true }).click();
}

test('operator reviews a verified synthetic incident across replay and service restart', async ({ page, request }) => {
  test.setTimeout(180_000);
  const root = await mkdtemp(join(process.env.M5_E2E_DIRECTORY!, 'review-'));
  const port = await portNumber();
  let service = await start(root, port);
  const errors: string[] = [];
  const outside: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('request', item => { if (!item.url().startsWith(service.url + '/')) outside.push(item.url()); });
  try {
    await login(page, service, '/operations');
    await page.getByRole('combobox', { name: 'Dataset', exact: true }).selectOption('synthetic');
    const model = page.getByRole('combobox', { name: 'Saved detector', exact: true });
    const pca = model.locator('option').filter({ hasText: /^PCA/ }).first();
    await expect(pca).toBeAttached();
    await model.selectOption({ label: await pca.textContent() ?? '' });
    await page.getByRole('combobox', { name: 'Playback speed', exact: true }).selectOption('unpaced');
    await page.getByRole('button', { name: 'Open replay' }).click();
    await page.getByRole('button', { name: 'Start', exact: true }).click();
    await expect(page.getByText('Position 4,800 · generation 1')).toBeVisible({ timeout: 60_000 });
    await page.getByRole('link', { name: 'Cases', exact: true }).click();
    await page.getByRole('button', { name: 'Export evidence' }).click();
    await expect(page.getByText('Evidence exported', { exact: true })).toBeVisible();
    const bundle = await page.locator('.receipt p.mono').innerText();
    const state = page.getByLabel('Review state');
    const note = page.getByLabel('Operator note');
    await expect(state).toHaveValue('unreviewed');
    await state.selectOption('investigating');
    await page.getByLabel('Classification').selectOption('process_upset');
    await page.getByLabel('Suspected subsystem').fill('Pneumatics');
    await page.getByLabel('Confidence').selectOption('medium');
    await note.fill('Compare confirmation row with the next synthetic replay.');
    await page.getByRole('button', { name: 'Save review' }).click();
    await expect(page.getByText('Review saved.', { exact: true })).toBeVisible();
    await expect(page.getByText(/Revision 1 ·/)).toBeVisible();
    // Simulate another operator tab saving first. The stale draft must not overwrite it.
    const endpoint = service.url + '/api/v1/incident-reviews/' + bundle;
    const headers = { Authorization: 'Bearer ' + service.key, 'X-Machinarch-Intent': 'control' };
    const saved = await (await request.get(endpoint, { headers })).json();
    expect(saved.history).toMatchObject([{ revision: 1, classification: 'process_upset', subsystem: 'Pneumatics', confidence: 'medium' }]);
    expect((await request.post(endpoint, { headers, data: { expected_revision: 1,
      manifest_sha256: saved.manifest_sha256, state: 'reviewed', note: 'Handoff complete.' } })).status()).toBe(200);
    await note.fill('Stale draft');
    await page.getByRole('button', { name: 'Save review' }).click();
    await expect(page.getByRole('button', { name: 'Discard draft and load latest review' })).toBeVisible();
    await page.getByRole('button', { name: 'Discard draft and load latest review' }).click();
    await expect(note).toHaveValue('Handoff complete.');

    await page.getByRole('link', { name: 'Workstation', exact: true }).click();
    await page.getByLabel('Replay position').fill('50');
    await page.getByRole('button', { name: 'Seek', exact: true }).click();
    await expect(page.getByText('Position 50 · generation 2')).toBeVisible();
    await page.getByRole('link', { name: 'Cases', exact: true }).click();
    await page.locator('.case-queue button').filter({ hasText: bundle.slice(0, 12) }).click();
    await expect(note).toHaveValue('Handoff complete.');
    await service.stop();
    service = await start(root, port);
    await page.setViewportSize({ width: 320, height: 844 });
    await login(page, service, '/incidents');
    const entry = page.locator('.case-queue button').filter({ hasText: bundle.slice(0, 12) });
    await entry.focus();
    await page.keyboard.press('Enter');
    await expect(state).toHaveValue('reviewed');
    await expect(note).toHaveValue('Handoff complete.');
    await expect(page.getByLabel('Classification')).toHaveValue('process_upset');
    await page.getByText('Review history · 2', { exact: true }).click();
    await expect(page.getByText('Process upset · medium · Pneumatics')).toHaveCount(2);
    const identity = page.getByText('Evidence identity', { exact: true });
    await identity.focus();
    await page.keyboard.press('Enter');
    await expect(page.getByText(saved.manifest_sha256, { exact: true })).toBeVisible();
    await expect(page.getByText(/Revision 2 ·/)).toBeVisible();
    const download = page.waitForEvent('download');
    await page.getByRole('button', { name: 'Download printable HTML' }).click();
    const report = await download;
    expect(report.suggestedFilename()).toBe(`machinarch-${bundle}.html`);
    const file = join(root, report.suggestedFilename());
    await report.saveAs(file);
    const print = await page.context().newPage();
    await print.goto(pathToFileURL(file).href);
    await print.emulateMedia({ media: 'print' });
    await expect(print.getByRole('heading', { name: 'Machinarch engineering report' })).toBeVisible();
    await expect(print.getByText(saved.manifest_sha256, { exact: true })).toBeVisible();
    await expect(print.getByText('Handoff complete.', { exact: true })).toBeVisible();
    await print.close();
    if (process.env.MACHINARCH_REVIEW_SCREENSHOTS) await mkdir(process.env.MACHINARCH_REVIEW_SCREENSHOTS, { recursive: true });
    for (const width of [320, 1440]) {
      await page.setViewportSize({ width, height: width === 320 ? 844 : 1000 });
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      if (process.env.MACHINARCH_REVIEW_AXE) {
        await page.evaluate(await readFile(process.env.MACHINARCH_REVIEW_AXE, 'utf8'));
        const scan = await page.evaluate(async () => {
          type Scan = { testEngine: { version: string }; violations: { id: string }[]; incomplete: { id: string }[] };
          const axe = (window as unknown as { axe: { run(options: unknown): Promise<Scan> } }).axe;
          const { testEngine, violations, incomplete } = await axe.run({ runOnly: { type: 'tag',
            values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'] } });
          return { version: testEngine.version, violations: violations.map(item => item.id), incomplete: incomplete.map(item => item.id) };
        });
        if (process.env.MACHINARCH_REVIEW_SCREENSHOTS) await writeFile(
          join(process.env.MACHINARCH_REVIEW_SCREENSHOTS, 'accessibility-' + width + '.json'), JSON.stringify(scan) + '\n');
        expect(scan.violations).toEqual([]);
      }
      if (process.env.MACHINARCH_REVIEW_SCREENSHOTS) {
        await page.screenshot({ path: resolve(process.env.MACHINARCH_REVIEW_SCREENSHOTS, 'verified-review-' + width + '.png'), fullPage: true });
      }
    }
    expect(outside).toEqual([]);
    expect(errors).toEqual([]);
  } finally { await service.stop(); }
});
