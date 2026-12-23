import { cp, mkdir, readFile, readdir, rename, rm, writeFile } from 'node:fs/promises';
import { basename, resolve } from 'node:path';
import { buildPresentation } from './presentation.mjs';

const target = resolve('../src/machinarch/workstation_dist');
const staging = target + '.stage';
const names = (await readdir('dist')).filter(name => name !== 'index.html').sort();
const asset = /^[A-Za-z0-9_-]+-[A-Za-z0-9_-]{8,}\.(js|css|woff2|svg)$/;
if (!names.length || names.length > 64 || names.some(name => !asset.test(name))) {
  throw new Error('Unexpected workstation output');
}
await rm(staging, { recursive: true, force: true });
await mkdir(staging);
await mkdir(staging + '/assets');
for (const name of names) await cp('dist/' + name, staging + '/assets/' + name);
await cp('dist/index.html', staging + '/index.html');
await writeFile(staging + '/manifest.json', JSON.stringify(names) + '\n');
await mkdir(staging + '/licenses');
const lock = JSON.parse(await readFile('package-lock.json', 'utf8'));
const notices = [];
for (const [directory, entry] of Object.entries(lock.packages).sort(([a], [b]) => a.localeCompare(b, 'en'))) {
  if (!directory || entry.dev) continue;
  const metadata = JSON.parse(await readFile(directory + '/package.json', 'utf8'));
  if (metadata.version !== entry.version || typeof metadata.license !== 'string') {
    throw new Error('Unexpected installed runtime package metadata: ' + directory);
  }
  const files = (await readdir(directory)).filter(name =>
    /^(license|licence|notice|copying|copyright)([._-]|$)/i.test(name)
  ).sort();
  if (!files.some(name => /^(license|licence|copying)/i.test(name))) {
    throw new Error('Missing redistribution license: ' + metadata.name);
  }
  notices.push(metadata.name + ' ' + metadata.version + ' (' + metadata.license + ')');
  for (const name of files) {
    const text = await readFile(directory + '/' + name, 'utf8');
    notices.push(name + '\n\n' + text.trim());
  }
  if (metadata.name.startsWith('@fontsource/')) {
    await cp(directory + '/LICENSE', staging + '/licenses/' + basename(directory) + '.txt');
  }
}
await writeFile(staging + '/licenses/frontend-notices.txt', notices.join('\n\n') + '\n');
await buildPresentation(staging + '/presentation', '/workstation');
await rm(target, { recursive: true, force: true });
await rename(staging, target);
