import { mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { expect, test } from '@playwright/test';
import type { Page } from '@playwright/test';

const staticDemo = process.env.PRESENTATION_STATIC === '1';
const captures = process.env.PRESENTATION_SCREENSHOTS;

async function screenshot(page: Page, file: string, fullPage = true) {
  if (captures) {
    await mkdir(captures, { recursive: true });
    await page.evaluate(() => document.fonts.ready);
    await page.screenshot({ path: join(captures, file), fullPage });
  }
}

test('public presentation and recorded demo are isolated and usable', async ({ page, request }) => {
  const errors: string[] = [];
  const loaded: string[] = [];
  page.on('request', r => loaded.push(r.url()));
  page.on('pageerror', error => errors.push(error.message));
  page.on('console', m => { if (/Content Security Policy/.test(m.text())) errors.push(m.text()); });
  await page.goto('/');
  const origin = new URL(page.url()).origin;
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Industrial intelligence, grounded in machine data.');
  await expect(page.getByRole('navigation').getByRole('link', { name: 'Open Workstation' }))
    .toHaveAttribute('href', staticDemo ? 'http://127.0.0.1:8765/workstation' : '/workstation');
  await page.getByRole('navigation').getByRole('link', { name: 'Documentation' }).click();
  await expect(page).toHaveURL(/#documentation$/);
  await expect(page.getByRole('heading', { name: 'Run Machinarch locally' })).toBeVisible();
  await page.goto('/');
  await page.setViewportSize({ width: 1440, height: 900 });
  await screenshot(page, 'opening-page.png');
  for (const width of [1280, 390, 320]) {
    await page.setViewportSize({ width, height: 800 });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth -
      document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  }
  await page.setViewportSize({ width: 390, height: 844 });
  await screenshot(page, 'opening-mobile.png', false);
  await page.setViewportSize({ width: 1440, height: 900 });

  await page.getByRole('link', { name: /Explore Demonstration/ }).click();
  await expect(page).toHaveURL(/\/demo\/$/);
  await expect(page.getByRole('status').filter({ hasText: 'Normal operation' })).toBeVisible();
  await expect(page.getByRole('img', { name: /Aligned pressure/ })).toBeVisible();
  const scrub = page.getByRole('slider', { name: 'Recorded time' });
  await expect(scrub).toHaveValue('0');
  await expect(scrub).toHaveAttribute('aria-valuetext', /^0 source seconds/);
  await screenshot(page, 'demo-initial.png');

  await scrub.focus();
  await page.keyboard.press('ArrowRight');
  await expect(scrub).toHaveValue('1');
  await expect(scrub).toHaveAttribute('aria-valuetext', /^10 source seconds/);
  await page.clock.install();
  await page.getByRole('button', { name: 'Play', exact: true }).click();
  await page.clock.runFor(1100);
  await expect.poll(async () => Number(await scrub.inputValue())).toBeGreaterThan(1);
  await page.getByRole('button', { name: 'Pause', exact: true }).click();
  const paused = await scrub.inputValue();
  await page.clock.runFor(1100);
  await expect(scrub).toHaveValue(paused);
  await page.getByRole('button', { name: 'Restart', exact: true }).click();
  await expect(scrub).toHaveValue('0');
  await page.getByRole('button', { name: /Inspect incident/ }).click();
  await expect(state(page)).toHaveText('Confirmed incident');
  await expect(scrub).toHaveValue('25');
  await expect(page.getByRole('table', { name: 'Observed changes at confirmation' })).toBeVisible();
  await expect(page.locator('#clock')).toHaveText('2025-01-03 07:08:20 UTC');
  const theme = page.getByRole('button', { name: 'Switch color theme' });
  await theme.click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  await screenshot(page, 'demo-incident.png');
  for (const width of [1280, 390, 320]) {
    await page.setViewportSize({ width, height: 800 });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth -
      document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  }
  await theme.click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
  await page.getByRole('navigation').getByRole('link', { name: 'Overview' }).click();
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Industrial intelligence, grounded in machine data.');
  expect(errors).toEqual([]);
  expect(loaded.every(url => {
    const parsed = new URL(url);
    return parsed.origin === origin && (parsed.pathname === '/' || parsed.pathname === '/demo/' || parsed.pathname.startsWith('/presentation-assets/'));
  })).toBe(true);

  expect((await request.get('/api/v1/info')).status()).toBe(staticDemo ? 404 : 401);
  expect((await request.get('/api/v1/intake/devices')).status()).toBe(staticDemo ? 404 : 401);
  expect((await request.get('/presentation-assets/manifest.json')).status()).toBe(404);
  if (!staticDemo) {
    const demo = await request.get('/demo/');
    expect(demo.headers()['content-security-policy']).toContain("connect-src 'none'");
    expect((await request.post('/demo/', { data: {} })).status()).toBe(401);
    expect((await request.get('/demo/', { headers: { Origin: 'https://example.test' } })).status()).toBe(403);
    expect((await request.get('/demo/', { headers: { Host: 'example.test' } })).status()).toBe(421);
    await page.getByRole('navigation').getByRole('link', { name: 'Open Workstation' }).click();
    await expect(page).toHaveURL(/\/workstation$/);
    await expect(page.getByLabel('Local bearer credential')).toBeVisible();
  }
});

function state(page: Page) {
  return page.locator('#state');
}
