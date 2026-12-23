import { mkdtempSync, realpathSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { resolve } from 'node:path';
import { defineConfig } from '@playwright/test';

const directory = process.env.M5_E2E_DIRECTORY ?? realpathSync(mkdtempSync(resolve(tmpdir(), 'machinarch-browser-')));
process.env.M5_E2E_DIRECTORY = directory;
const port = Number(process.env.M5_E2E_PORT ?? '18765');
const baseURL = 'http://127.0.0.1:' + port;
const python = process.env.M5_TEST_PYTHON ?? '../.venv/bin/python';
const env = { ...process.env, M5_E2E_DIRECTORY: directory } as Record<string, string>;
const staticDemo = process.env.PRESENTATION_STATIC === '1';

export default defineConfig({
  testDir: 'e2e',
  testMatch: staticDemo ? 'presentation.spec.ts' : process.env.M5_VISUAL_DIR ? 'visual.spec.ts'
    : ['workstation.spec.ts', 'review.spec.ts', 'intake.spec.ts', 'presentation.spec.ts'],
  workers: 1,
  timeout: 45_000,
  reporter: 'list',
  outputDir: process.env.M5_VISUAL_DIR ? resolve(process.env.M5_VISUAL_DIR, 'test-results') : undefined,
  use: { baseURL, channel: process.env.M5_BROWSER_CHANNEL, browserName: 'chromium', headless: process.env.M4_HEADED !== '1',
    viewport: { width: 1440, height: 1050 }, trace: 'off', video: 'off' },
  webServer: {
    command: staticDemo
      ? `"${python}" -m http.server ${port} --bind 127.0.0.1 --directory ../artifacts/presentation-static`
      : `"${python}" e2e/serve_fixture.py "${directory}" ${port}`,
    env, url: baseURL + (staticDemo ? '/' : '/healthz'), timeout: 120_000, reuseExistingServer: false,
    gracefulShutdown: { signal: 'SIGTERM', timeout: 6000 },
  },
});
