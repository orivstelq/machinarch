import { mkdir, mkdtemp, readFile, readdir, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { chromium, expect, test } from '@playwright/test';
import type { Page } from '@playwright/test';

const output = process.env.M5_VISUAL_DIR!;
type Mode = 'Workstation' | 'Cases' | 'Validation' | 'Registry';
test.use({ actionTimeout: 10_000 });

async function authorize() {
  const root = join(process.env.M5_E2E_DIRECTORY!, 'credentials');
  const [session] = await readdir(root);
  const token = (await readFile(join(root, session!, 'credential'), 'ascii')).trim();
  return { token, headers: { Authorization: 'Bearer ' + token, 'X-Machinarch-Intent': 'control' } };
}

async function connect(page: Page, token: string) {
  await page.goto('/workstation');
  await page.getByLabel('Local bearer credential').fill(token);
  await page.getByRole('button', { name: 'Connect', exact: true }).click();
  await expect(page.getByRole('heading', { level: 1, name: 'Workstation' })).toBeVisible();
}

async function layout(page: Page, width: number, height: number) {
  await page.setViewportSize({ width, height });
  await page.evaluate(() => document.fonts.ready.then(() => undefined));
  await expect.poll(() => page.evaluate(() =>
    document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
}

test('Chrome engineering workflows and both theme captures', async ({ page, request }) => {
  test.setTimeout(240_000);
  await mkdir(output, { recursive: true });
  const violations: string[] = [];
  const external: string[] = [];
  page.on('pageerror', e => violations.push(e.message));
  page.on('console', event => { if (/Content Security Policy/.test(event.text())) violations.push(event.text()); });
  page.on('request', event => { if (/^https?:/.test(event.url()) && !event.url().startsWith('http://127.0.0.1:')) external.push(event.url()); });
  const { token, headers } = await authorize();
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await connect(page, token);
  await page.getByRole('combobox', { name: 'Dataset', exact: true }).selectOption('synthetic');
  await expect(page.getByText(/Validation default: PCA/)).toBeVisible();
  const model = page.getByRole('combobox', { name: 'Saved detector', exact: true });
  const tcn = model.locator('option').filter({ hasText: /^TCN autoencoder.*1749/ }).first();
  await expect(tcn).toBeAttached();
  await model.selectOption({ value: (await tcn.getAttribute('value'))! });
  await page.getByRole('combobox', { name: 'Gap delivery', exact: true }).selectOption('compress');
  await page.getByRole('button', { name: 'Open replay' }).click();
  await expect(page.getByRole('button', { name: 'Step', exact: true })).toBeEnabled();
  await page.getByLabel('Replay position').fill('570');
  const seekStart = performance.now();
  await page.getByRole('button', { name: 'Seek', exact: true }).click();
  await expect(page.getByText('Position 570 · generation 2')).toBeVisible();
  const seekMs = performance.now() - seekStart;
  const backend = (await (await request.get('/api/v1/replay/sessions', { headers })).json()).session;
  const path = '/api/v1/replay/sessions/' + backend.id;
  const current = async () => (await (await request.get(path, { headers })).json());
  await page.locator('body').click({ position: { x: 1, y: 56 } });
  await page.keyboard.press('Space');
  await expect.poll(async () => (await current()).position, { timeout: 25_000 }).toBeGreaterThan(665);
  await page.getByRole('button', { name: 'Pause', exact: true }).click();
  const cursorStart = performance.now();
  await page.locator('canvas').first().click({ position: { x: 218, y: 48 } });
  await expect(page.getByRole('button', { name: 'Unlock cursor' })).toBeVisible();
  const cursorMs = performance.now() - cursorStart;
  await writeFile(join(output, 'interaction.json'), JSON.stringify({ seekMs, cursorMs }) + '\n');
  const divider = page.getByRole('separator', { name: 'Resize inspector' });
  await divider.focus();
  await page.keyboard.press('ArrowLeft');
  await expect(divider).toBeFocused();
  await expect(divider).toHaveCSS('outline-style', 'solid');
  await expect(divider).toHaveAttribute('aria-valuenow', '304');
  await page.keyboard.press('Control+k');
  await expect(page.getByRole('dialog')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog')).not.toBeVisible();
  await page.getByRole('button', { name: 'Quality', exact: true }).click();
  await expect(page.getByRole('table', { name: 'Quality at cursor' })).toBeVisible();
  await page.getByRole('button', { name: 'Attribution', exact: true }).click();
  await expect(page.locator('meter').first()).toBeVisible();
  await page.getByRole('button', { name: 'Drift', exact: true }).click();
  await expect(page.getByRole('table', { name: 'Train-referenced PSI' })).toBeVisible();
  await page.getByRole('button', { name: 'Model', exact: true }).click();
  await expect(page.getByRole('link', { name: 'Open model provenance' })).toBeVisible();
  await page.getByRole('button', { name: /XY correlation/ }).click();
  await expect(page.getByRole('img', { name: /scatter/ })).toBeVisible();
  await page.getByRole('combobox', { name: 'Y axis' }).selectOption('motor_current');
  await page.getByRole('button', { name: /XY correlation/ }).click();
  await page.getByRole('button', { name: 'Quality', exact: true }).click();

  const captured: string[] = [];
  async function screenshot(mode: Mode) {
    await expect(page.getByRole('heading', { level: 1, name: mode, exact: true })).toBeVisible();
    for (const theme of ['alabaster', 'control-room']) {
      const currentTheme = await page.locator('html').getAttribute('data-theme');
      if (currentTheme !== theme) await page.getByRole('button', { name: 'Switch theme' }).click();
      await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
      await layout(page, 1280, 800);
      await layout(page, 1440, 900);
      // Capture the entire layout without the headed browser cropping its scrollbar gutter.
      const height = await page.evaluate(() => document.documentElement.scrollHeight);
      if (height > 900) await layout(page, 1440, height + 1);
      if (mode === 'Workstation' || mode === 'Cases') {
        const pixel = () => page.locator('canvas').first().evaluate(canvas =>
          Array.from((canvas as HTMLCanvasElement).getContext('2d')!.getImageData(0, 0, 1, 1).data));
        await expect.poll(pixel).toEqual(theme === 'alabaster' ? [250, 251, 253, 255] : [24, 28, 33, 255]);
      }
      const name = mode.toLowerCase() + '-' + theme + '.png';
      await page.screenshot({ path: join(output, name), animations: 'disabled' });
      captured.push(name);
    }
  }
  await screenshot('Workstation');
  expect((await request.post(path + '/control', { headers, data: { action: 'resume', speed: 'unpaced' } })).ok()).toBe(true);
  await expect.poll(async () => (await current()).status, { timeout: 35_000 }).toBe('completed');
  const incidentPage = await (await request.get(path + '/incidents', { headers })).json();
  expect(incidentPage.items.length).toBeGreaterThanOrEqual(2);
  const ids: string[] = [];
  for (const incident of incidentPage.items.slice(0, 2)) {
    await expect.poll(async () => {
      const result = await request.post(`${path}/incidents/${incident.id}/export?generation=2`, { headers });
      if (result.status() === 429) return false;
      expect(result.ok(), await result.text()).toBe(true);
      ids.push((await result.json()).bundle);
      return true;
    }).toBe(true);
  }
  await page.getByRole('link', { name: 'Cases', exact: true }).click();
  await page.locator('.case-queue button').filter({ hasText: ids[0]!.slice(0, 12) }).click();
  await expect(page.getByRole('table', { name: 'Observed deviations by signal' })).toBeVisible();
  await page.getByText(/Compare historical incidents at t = 0/).click();
  await page.getByLabel(new RegExp(ids[1]!.slice(0, 12))).check();
  await expect(page.getByText('1 · Dashed')).toBeVisible();
  await page.getByRole('button', { name: 'Inspect detector confirmation' }).click();
  await expect(page.locator('.chart-foot span')).toContainText(/^0 s ·/);
  await screenshot('Cases');

  await page.getByRole('link', { name: 'Validation', exact: true }).click();
  await expect(page.getByRole('table', { name: 'Detector validation matrix' })).toBeVisible();
  await page.getByRole('button', { name: 'Dynamic TCN · candidate' }).click();
  await expect(page.getByText('Dynamic TCN · experimental · not promoted')).toBeVisible();
  await expect(page.getByText('0 / 60 scored', { exact: true })).toBeVisible();
  await expect(page.getByText('18 / 100 scored', { exact: true })).toBeVisible();
  await screenshot('Validation');
  await page.getByLabel('Common scoring coverage').check();
  await expect(page.getByText(/comparison matrix uses common coverage/)).toBeVisible();
  await page.getByRole('combobox', { name: 'Partition', exact: true }).selectOption('validation');
  const anchor = page.getByRole('link', { name: 'Inspect', exact: true }).first();
  await expect(anchor).toHaveAttribute('href', /partition=validation&clock=/);
  await anchor.click();
  await expect(page.getByRole('combobox', { name: 'Partition', exact: true })).toHaveValue('validation');
  await page.getByRole('button', { name: 'Switch replay' }).click();
  await expect.poll(async () => {
    const { session } = await (await request.get('/api/v1/replay/sessions', { headers })).json();
    return session?.partition === 'validation' ? session.frame?.clock_s : null;
  }).toBe(Number(new URL(page.url()).searchParams.get('clock')));

  await page.getByRole('link', { name: 'Validation', exact: true }).click();
  for (const dataset of ['skab', 'fd002', 'fd004', 'metropt3']) {
    await page.getByRole('combobox', { name: 'Benchmark dataset' }).selectOption(dataset);
    await expect(page.getByRole('table', { name: 'Detector validation matrix' })).toBeVisible();
    if (dataset === 'skab') {
      await expect(page.locator('.event-strip')).toContainText('Alarms disabled');
      await expect(page.locator('.event-strip')).not.toContainText('Missed');
    }
    if (dataset.startsWith('fd')) await expect(page.getByRole('table', { name: 'Engine cycle results' })).toBeVisible();
  }
  await page.getByRole('link', { name: 'Registry', exact: true }).click();
  await expect(page.getByRole('table', { name: 'Equipment channels' })).toBeVisible();
  await page.getByRole('button', { name: 'Verify local artifact' }).click();
  await expect(page.getByText(/Logical digest verified over/)).toBeVisible();
  await screenshot('Registry');
  await page.getByRole('button', { name: 'Model runs & diff' }).click();
  const runOptions = page.getByRole('checkbox');
  await runOptions.nth(0).check();
  await runOptions.nth(1).check();
  await expect(page.getByRole('table', { name: 'Model provenance comparison' }).getByRole('columnheader')).toHaveCount(3);
  await page.getByRole('button', { name: 'Assets & schemas' }).click();
  for (const [name, content] of [
    ['MetroPT-3 preset', /MetroPT-3/], ['Synthetic preset', /Synthetic/], ['Copy selected profile', /Bench pump/],
  ] as const) {
    await page.getByRole('button', { name, exact: true }).click();
    await expect(page.getByLabel('Equipment profile JSON')).toHaveValue(content);
  }
  await page.getByRole('link', { name: 'MetroPT-3', exact: false }).click();
  await page.getByLabel('Source start, inclusive').fill('2020-07-01T00:00');
  await page.getByLabel('Source end, exclusive').fill('2020-07-02T00:00');
  await page.getByRole('button', { name: 'Query telemetry', exact: true }).click();
  const records = page.getByRole('table', { name: 'Historical telemetry records' });
  await expect(records).toBeVisible({ timeout: 20_000 });
  const first = records.getByRole('row').nth(1).getByRole('button');
  const ordinal = await first.innerText();
  await first.click();
  await page.getByRole('button', { name: 'Next page', exact: true }).click();
  await expect(page.getByText('Page 2', { exact: true })).toBeVisible();
  await expect(first).not.toHaveText(ordinal);
  await page.getByRole('button', { name: 'Previous', exact: true }).click();
  await expect(first).toHaveText(ordinal);
  await page.getByRole('link', { name: 'Registry', exact: true }).click();

  const profile = await mkdtemp(join(process.env.M5_E2E_DIRECTORY!, 'chrome-zoom-'));
  const zoomContext = await chromium.launchPersistentContext(profile, {
    channel: 'chrome', headless: process.env.M4_HEADED !== '1', viewport: { width: 1440, height: 900 },
  });
  try {
    const rendered = await zoomContext.newPage();
    await rendered.goto(page.url());
    await rendered.getByLabel('Local bearer credential').fill(token);
    await rendered.getByRole('button', { name: 'Connect', exact: true }).click();
    await expect(rendered.getByRole('table', { name: 'Equipment channels' })).toBeVisible();
    const settings = await zoomContext.newPage();
    await settings.goto('chrome://settings/appearance');
    const zoom = settings.getByRole('combobox', { name: 'Page zoom' });
    const dpi = await rendered.evaluate(() => devicePixelRatio);
    await zoom.selectOption({ label: '110%' });
    await expect.poll(() => rendered.evaluate(() => devicePixelRatio)).toBeGreaterThan(dpi);
    await expect.poll(() => rendered.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(1);
    await zoom.selectOption({ label: '100%' });
    await expect.poll(() => rendered.evaluate(() => devicePixelRatio)).toBe(dpi);
  } finally {
    await zoomContext.close();
  }
  expect(violations).toEqual([]);
  expect(external).toEqual([]);
  await writeFile(join(output, 'verification.json'), JSON.stringify({
    captured, viewports: ['1280×800', '1440×900'], browserZoom: ['100%', '110%'],
    agent: await page.evaluate(() => navigator.userAgent), external, violations,
  }, null, 2) + '\n');
});

test('measures the full accepted unpaced MetroPT-3 replay in Chrome', async ({ browser, page, request }) => {
  test.setTimeout(240_000);
  const { token, headers } = await authorize();
  const before = performance.now();
  await connect(page, token);
  const authAndLoadMs = performance.now() - before;
  await page.getByRole('combobox', { name: 'Dataset', exact: true }).selectOption('metropt3');
  await expect(page.getByText(/Validation default: TCN autoencoder/)).toBeVisible();
  await page.getByRole('combobox', { name: 'Partition', exact: true }).selectOption('test');
  await page.getByRole('combobox', { name: 'Playback speed', exact: true }).selectOption('unpaced');
  await page.getByRole('combobox', { name: 'Gap delivery', exact: true }).selectOption('compress');
  await page.getByRole('button', { name: 'Switch replay' }).or(page.getByRole('button', { name: 'Open replay' })).click();
  await expect(page.getByRole('button', { name: 'Start', exact: true })).toBeEnabled({ timeout: 45_000 });
  const { session } = await (await request.get('/api/v1/replay/sessions', { headers })).json();
  expect(session).toMatchObject({ dataset: 'metropt3', partition: 'test', detector: 'tcn-autoencoder' });
  const path = '/api/v1/replay/sessions/' + session.id;
  const cdp = await page.context().newCDPSession(page);
  await cdp.send('Performance.enable');
  await page.getByRole('button', { name: 'Start', exact: true }).click();
  const started = performance.now();
  const samples: { elapsed_ms: number; position: number; heap_bytes?: number }[] = [];
  await expect.poll(async () => {
    const current = await (await request.get(path, { headers })).json();
    const stats = await cdp.send('Performance.getMetrics');
    samples.push({ elapsed_ms: performance.now() - started, position: current.position,
      heap_bytes: stats.metrics.find(item => item.name === 'JSHeapUsedSize')?.value });
    return [current.status, current.position];
  }, { timeout: 150_000, intervals: [3000] }).toEqual(['completed', 660116]);
  await expect(page.getByText('Position 660,116 · generation 1')).toBeVisible();
  const retainedCount = Number(await page.locator('[data-retained]').getAttribute('data-retained'));
  expect(retainedCount).toBeGreaterThan(0);
  expect(retainedCount).toBeLessThanOrEqual(2048);
  await writeFile(join(output, 'performance.json'), JSON.stringify({
    browser: browser.version(), authAndLoadMs, retainedCount, duration_ms: performance.now() - started, samples,
  }, null, 2) + '\n');
});
