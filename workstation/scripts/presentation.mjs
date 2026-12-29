import { copyFile, mkdir, readFile, readdir, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const product = '../assets/brand-v2/';
const photos = Object.fromEntries(
  ['workstation', 'cases', 'validation', 'registry'].flatMap(mode =>
    ['alabaster', 'control-room'].map(theme => {
      const file = `${mode}-${theme}.png`;
      return [file, `../docs/images/${file}`];
    })),
);
const assets = {
  ...photos,
  'favicon.svg': product + 'favicon.svg',
  'wordmark.svg': product + 'wordmark.svg',
  'wordmark-dark.svg': product + 'wordmark-dark.svg',
  'plex-400.woff2': 'node_modules/@fontsource/ibm-plex-sans/files/ibm-plex-sans-latin-400-normal.woff2',
  'plex-600.woff2': 'node_modules/@fontsource/ibm-plex-sans/files/ibm-plex-sans-latin-600-normal.woff2',
  'plex-mono.woff2': 'node_modules/@fontsource/ibm-plex-mono/files/ibm-plex-mono-latin-400-normal.woff2',
  'plex-sans-license.txt': 'node_modules/@fontsource/ibm-plex-sans/LICENSE',
  'plex-mono-license.txt': 'node_modules/@fontsource/ibm-plex-mono/LICENSE',
  'product.css': 'presentation/product.css',
  'theme.mjs': 'presentation/theme.mjs',
  'demo.mjs': 'presentation/demo.mjs',
  'recording.mjs': 'presentation/recording.mjs',
};

const github = 'https://github.com/orivstelq/machinarch';
function nav(demo) {
  return `<header><div class="wrap nav">
    <a class="brand" href="/" aria-label="Machinarch home">
      <img class="light-logo" src="/presentation-assets/wordmark.svg" alt="" width="150" height="30">
      <img class="dark-logo" src="/presentation-assets/wordmark-dark.svg" alt="" width="150" height="30">
    </a>
    <nav aria-label="Product navigation">
      <a href="/"${demo ? '' : ' aria-current="page"'}>Overview</a>
      <a href="/demo/"${demo ? ' aria-current="page"' : ''}>Demonstration</a>
      <a href="/#documentation">Documentation</a>
      <a href="${github}">GitHub</a>
      <a class="button" href="__WORKSTATION_URL__">Open Workstation</a>
    </nav>
    <button type="button" id="theme" aria-label="Switch color theme" aria-pressed="false">Control-Room Dark</button>
  </div></header>`;
}
const footer = `<footer><div class="wrap footer-links">
  <span>Machinarch v1.1.0 · Local-first industrial telemetry</span>
  <a href="/#documentation">Documentation</a>
  <a href="${github}">Source code</a>
  <a href="__WORKSTATION_URL__">Open Workstation</a>
</div></footer>`;

async function prepare(folder, allowed) {
  await mkdir(folder, { recursive: true });
  for (const entry of await readdir(folder, { withFileTypes: true })) {
    if (!allowed.includes(entry.name) || entry.isSymbolicLink()) {
      throw new Error(`Unexpected presentation output entry: ${folder}/${entry.name}`);
    }
  }
}

export async function buildPresentation(target, workstationURL, pages = false) {
  const assetDir = resolve(target, 'presentation-assets');
  const demoDir = resolve(target, 'demo');
  await prepare(target, ['index.html', 'demo', 'presentation-assets']);
  await prepare(assetDir, Object.keys(assets));
  await prepare(demoDir, ['index.html']);
  await Promise.all(Object.entries(assets).map(([name, source]) => copyFile(source, resolve(assetDir, name))));
  for (const [template, folder, demo] of [['index', target, false], ['demo', demoDir, true]]) {
    const html = await readFile(`presentation/${template}.html`, 'utf8');
    const rendered = html
      .replace('<!-- NAVIGATION -->', nav(demo))
      .replace('<!-- FOOTER -->', footer)
      .replaceAll('__WORKSTATION_URL__', workstationURL);
    const home = demo ? '../' : './';
    const output = pages ? rendered
      .replaceAll('"/presentation-assets/', `"${home}presentation-assets/`)
      .replaceAll('"/demo/"', `"${home}demo/"`)
      .replaceAll('"/#documentation"', `"${home}#documentation"`)
      .replaceAll('href="/"', `href="${home}"`)
      .replaceAll('>Open Workstation', '>Install &amp; Open Workstation') : rendered;
    await writeFile(resolve(folder, 'index.html'), output);
  }
}

if (import.meta.url === pathToFileURL(process.argv[1]).href) {
  const pages = process.argv.includes('--pages');
  const output = pages ? '../artifacts/presentation-pages' : '../artifacts/presentation-static';
  const workstation = pages ? `${github}/blob/v1.1.0/docs/install.md` : 'http://127.0.0.1:8765/workstation';
  await buildPresentation(resolve(output), workstation, pages);
}
