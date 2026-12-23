import recording from './recording.mjs';

const { rows, channels, threshold, incident } = recording;
const get = id => document.getElementById(id);
const play = get('play'), scrub = get('scrub'), plot = get('plot'), state = get('state');
const readings = get('readings'), evidence = get('evidence');
const confirmed = rows.findIndex(row => row.clock === incident.start);
const labels = [...channels.map(({ name, unit }) => `${name} (${unit})`), 'Anomaly score (log scale)'];
const quality = ['valid', 'missing', 'non-numeric', 'non-finite', 'invalid digital', 'out of range'];
const display = value => value === null ? 'Unavailable' : Number(value.toPrecision(5)).toString();
const reading = (row, i) => i === 3 ? row.score : row.quality[i] === 0 ? row.values[i] : null;
const stamp = row => row.stamp.replace('T', ' ').replace('+00:00', ' UTC');
const start = rows[0].clock, elapsed = row => row.clock - start;
const duration = elapsed(rows.at(-1)), cadence = rows[1].clock - start;
const manifest = document.createDocumentFragment();
let current = 0, timer, marker, x;

function pair(list, name, value) {
  const group = document.createElement('div');
  const term = document.createElement('dt'), definition = document.createElement('dd');
  term.textContent = name;
  definition.textContent = value;
  group.append(term, definition);
  list.append(group);
}

function svgElement(tag, attrs, content) {
  const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, value);
  if (content) node.textContent = content;
  return node;
}

function draw(width) {
  const left = 59, right = width - 15, height = 371, bottom = 342, laneHeight = 80;
  x = seconds => left + (right - left) * seconds / duration;
  const svg = svgElement('svg', { viewBox: `0 0 ${width} ${height}`, role: 'img', 'aria-label': 'Aligned pressure, oil temperature, current and anomaly-score traces against elapsed source time' });
  const add = (tag, attrs, content) => svg.appendChild(svgElement(tag, attrs, content));
  const line = (x1, y1, x2, y2, cls) => add('line', { x1, y1, x2, y2, class: cls });
  const text = (px, py, value, anchor = 'start', cls = 'plot-label') =>
    add('text', { x: px, y: py, 'text-anchor': anchor, class: cls }, value);
  const confirmation = x(incident.start - start);
  add('rect', { x: confirmation, y: 4, width: x(incident.end - start) - confirmation, height: bottom - 4, class: 'incident-band' });
  const ticks = width < 500 ? 3 : 6;
  for (let i = 0; i <= ticks; i++) {
    const seconds = Math.round(duration * i / ticks), px = x(seconds);
    line(px, 4, px, bottom + 5, 'gridline');
    text(px, 363, `${seconds} s`, i === 0 ? 'start' : i === ticks ? 'end' : 'middle');
  }
  labels.forEach((label, lane) => {
    const top = 4 + lane * laneHeight;
    const values = rows.map(row => reading(row, lane)).filter(value => value !== null);
    if (lane === 3) values.push(threshold);
    const scale = lane === 3 ? Math.log1p : value => value;
    const min = Math.min(...values.map(scale)), max = Math.max(...values.map(scale));
    const padding = (max - min || 1) * .08;
    const y = value => top + 70 - (scale(value) - min + padding) / (max - min + 2 * padding) * 49;
    text(left + 7, top + 15, label, 'start', 'plot-title');
    const marks = lane === 3 ? [1, 10, 100, 1000].filter(value => scale(value) >= min && scale(value) <= max)
      : [min, max];
    for (const value of marks) {
      const py = y(value);
      line(left, py, right, py, 'gridline');
      text(left - 6, py + 4, display(value), 'end');
    }
    if (lane === 3) line(left, y(threshold), right, y(threshold), 'cutoff');
    let connected = false, path = '';
    for (const row of rows) {
      const value = reading(row, lane);
      if (value === null) { connected = false; continue; }
      path += `${connected && !row.gap ? 'L' : 'M'}${x(elapsed(row)).toFixed(2)},${y(value).toFixed(2)} `;
      connected = true;
    }
    add('path', { d: path, class: `trace trace-${lane}` });
    line(left, top + laneHeight, right, top + laneHeight, 'gridline');
  });
  text(left - 6, 337, 'Regime', 'end');
  for (const [index, row] of rows.entries()) {
    const next = rows[index + 1];
    if (!next || next.gap) continue;
    const a = x(elapsed(row)), b = x(elapsed(next));
    const band = add('rect', { x: a, y: 328, width: b - a, height: 13,
      class: `regime-band${row.regime === 'loaded' ? ' loaded' : ''}` });
    band.append(svgElement('title', {}, row.regime.replaceAll('_', ' ')));
  }
  line(confirmation, 4, confirmation, bottom, 'confirmation');
  marker = add('line', { y1: 4, y2: bottom, class: 'cursor' });
  svg.addEventListener('click', event => {
    const local = event.clientX - svg.getBoundingClientRect().left;
    const seconds = Math.max(0, Math.min(duration, duration * (local - left) / (right - left)));
    stop();
    select(rows.reduce((best, row, index) =>
      Math.abs(elapsed(row) - seconds) < Math.abs(elapsed(rows[best]) - seconds) ? index : best, 0));
  });
  plot.replaceChildren(svg);
  position();
}

function position() {
  if (!marker) return;
  const px = x(elapsed(rows[current]));
  marker.setAttribute('x1', px);
  marker.setAttribute('x2', px);
}

function select(index) {
  current = index;
  const row = rows[index];
  const inIncident = row.clock >= incident.start && row.clock <= incident.end;
  const description = inIncident ? 'Confirmed incident' : row.clock > incident.end ? 'After recorded incident' :
    row.state === 'candidate' ? 'Alarm candidate' : 'Normal operation';
  state.dataset.state = inIncident ? 'incident' : 'normal';
  if (state.textContent !== description) state.textContent = description;
  scrub.value = index;
  scrub.setAttribute('aria-valuetext', `${elapsed(row)} source seconds — ${description}`);
  get('clock').textContent = stamp(row);
  const detail = document.createDocumentFragment();
  channels.forEach(({ name, unit }, i) => pair(detail, name,
    row.quality[i] === 0 ? `${display(row.values[i])} ${unit}` : quality[row.quality[i]] ?? `Quality code ${row.quality[i]}`));
  pair(detail, 'Anomaly score', row.score === null ? row.reason ?? 'Unavailable' : display(row.score));
  pair(detail, 'Operating regime', row.regime.replaceAll('_', ' '));
  if (row.flatline_mask) pair(detail, 'Quality flag', 'Suspected flatline');
  readings.replaceChildren(detail);
  position();
}

function stop() {
  clearInterval(timer);
  timer = undefined;
  play.textContent = 'Play';
}

play.addEventListener('click', () => {
  if (timer !== undefined) { stop(); return; }
  if (current === rows.length - 1) select(0);
  play.textContent = 'Pause';
  timer = setInterval(() => {
    select(current + 1);
    if (current === rows.length - 1) stop();
  }, 535);
});
get('restart').addEventListener('click', () => { stop(); select(0); });
scrub.addEventListener('input', () => { stop(); select(Number(scrub.value)); });
get('inspect').addEventListener('click', () => { stop(); select(confirmed); evidence.hidden = false; });

const confirmation = rows[confirmed];
get('incident-time').textContent = `Confirmed ${stamp(confirmation)} · recorded source row ${confirmation.ordinal}.`;
const preceding = rows.slice(0, confirmed).filter(row => row.state === 'normal');
channels.forEach(({ name, unit }, i) => {
  const values = preceding.map(row => reading(row, i)).filter(value => value !== null).sort((a, b) => a - b);
  const median = values.length ? (values[Math.floor((values.length - 1) / 2)] + values[Math.floor(values.length / 2)]) / 2 : null;
  const at = reading(confirmation, i), difference = median === null || at === null ? null : at - median;
  const line = evidence.querySelector('tbody').insertRow();
  [name, display(median), display(at), difference === null ? 'Unavailable' :
    `${difference > 0 ? '+' : ''}${display(difference)} ${unit}`].forEach(value => { line.insertCell().textContent = value; });
});
get('baseline-note').textContent = `Baseline: valid readings from ${preceding.length} preceding normal observations in this excerpt. Observed differences are not model attribution or a root-cause finding.`;
for (const [name, value] of Object.entries({
  'Run ID': recording.run, 'Run manifest SHA-256': recording.run_manifest, 'Frozen protocol SHA-256': recording.protocol,
  'Partition / execution': `${recording.partition} / ${recording.device.toUpperCase()}`,
  'Frozen threshold': threshold, 'Recorded rows': rows.length,
})) pair(manifest, name, String(value));
get('provenance').append(manifest);
get('run-label').textContent = `${recording.dataset} / ${recording.detector} / ${recording.device.toUpperCase()} · ${cadence} s source cadence`;
scrub.max = rows.length - 1;
for (const id of ['play', 'restart', 'scrub', 'inspect']) get(id).disabled = false;
select(0);
new ResizeObserver(([entry]) => { if (entry.contentRect.width >= 210) draw(entry.contentRect.width); }).observe(plot);
