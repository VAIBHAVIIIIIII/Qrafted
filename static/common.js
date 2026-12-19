'use strict';
// Shared helpers for the app and the print page.

// Light or dark: the saved choice wins, otherwise the system preference. This runs before the
// screens paint, so the page never flashes the wrong theme.
const THEME_KEY = 'qrafted-theme';
function preferredTheme() {
  try {
    const saved = localStorage.getItem(THEME_KEY);
    if (saved === 'light' || saved === 'dark') return saved;
  } catch (e) { /* storage blocked */ }
  return window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
}
function setTheme(mode) {
  document.documentElement.dataset.theme = mode;
  try { localStorage.setItem(THEME_KEY, mode); } catch (e) { /* storage blocked */ }
}
document.documentElement.dataset.theme = document.documentElement.dataset.theme || preferredTheme();

const QTYPE = { mcq_single: 'Single correct', mcq_multi: 'Multiple correct', integer: 'Integer type', numerical: 'Numerical value',
  matrix: 'Matrix match', assertion_reason: 'Assertion and reason', subjective: 'Descriptive (theory)' };
// What a paper section can be: a question type, or whole paragraphs with their questions.
const SECTION_TYPE = Object.assign({}, QTYPE, { comprehension: 'Paragraph questions' });
const PASSAGE_TYPES = ['mcq_single', 'mcq_multi', 'integer', 'numerical', 'subjective']; // what a question inside a paragraph can be
const NO_OPTIONS = ['integer', 'numerical', 'matrix', 'subjective'];  // types without four options
const NATURE = { '': 'Not said', numerical: 'Numerical (to solve)', theory: 'Factual or theory' };
const LEVEL = { 1: 'Easy', 2: 'Medium', 3: 'Hard' };
const STATUS = { fresh: 'Fresh', used: 'Used', set_aside: 'Set aside' };

// A button that sends something to the server can't be pressed again while its request runs, and once the request
// has worked it reads "✓ ..." and stays off until something near it changes (or a few seconds pass), so nobody
// sends the same thing twice. Buttons whose own code already sets their text or state are left to that code.
// Nothing here delays a click: the button only turns off once its request has started.
let pressedBtn = null;
document.addEventListener('click', (event) => {
  const btn = event.target.closest && event.target.closest('button');
  if (!btn || btn.dataset.repeat != null) return;
  pressedBtn = btn;  // requests sent in the next few seconds (a handler may read a file first) belong to it
  setTimeout(() => { if (pressedBtn === btn) pressedBtn = null; }, 3000);
}, true);
const DONE_MS = 8000;
function btnWorkStart() {
  const btn = pressedBtn;
  if (!btn || !btn.isConnected) return null;
  const w = btn._work || (btn._work = { count: 0, label: btn.textContent, wasDisabled: btn.disabled });
  if (!w.count) { w.label = btn.textContent; w.wasDisabled = false; }
  w.count += 1;
  btn.disabled = true;
  btn.classList.add('is-busy');
  btn.setAttribute('aria-busy', 'true');
  return btn;
}
function btnWorkEnd(btn, ok) {
  if (!btn || !btn._work) return;
  const w = btn._work;
  w.count = Math.max(0, w.count - 1);
  // A handler may send several requests in a row: wait a moment before calling the work finished.
  setTimeout(() => {
    if (w.count) return;
    btn.classList.remove('is-busy');
    btn.removeAttribute('aria-busy');
    const untouched = btn.textContent === w.label;
    delete btn._work;
    if (!btn.isConnected) return;
    if (!ok || !untouched) { if (untouched) btn.disabled = false; return; }
    btn.textContent = '\u2713 ' + w.label;
    btn.classList.add('is-done');
    const box = btn.closest('.rv, dialog, form, article, .card') || document.body;
    const undo = () => {
      box.removeEventListener('input', undo, true); box.removeEventListener('change', undo, true);
      clearTimeout(timer);
      if (!btn.classList.contains('is-done')) return;
      btn.classList.remove('is-done');
      if (btn.textContent === '\u2713 ' + w.label) btn.textContent = w.label;
      btn.disabled = false;
    };
    const timer = setTimeout(undo, DONE_MS);
    box.addEventListener('input', undo, true); box.addEventListener('change', undo, true);
  }, 50);
}

async function api(method, url, body) {
  if (method === 'GET') return apiCall(method, url, body);
  const btn = btnWorkStart();
  let ok = false;
  try { const out = await apiCall(method, url, body); ok = true; return out; } finally { btnWorkEnd(btn, ok); }
}

async function apiCall(method, url, body) {
  const opts = { method, credentials: 'same-origin', headers: {}, cache: 'no-store' };  // data is always fresh
  if (method !== 'GET') {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body === undefined ? {} : body);
  }
  const res = await fetch(url, opts);
  let data = {};
  try { data = await res.json(); } catch (e) { /* empty body */ }
  if (!res.ok) {
    const err = new Error(data.error || 'Something went wrong.');
    err.status = res.status;
    err.code = data.code;
    throw err;
  }
  return data;
}

// Send a file as the raw request body. The custom header is what the server checks to know the
// upload came from these screens.
// Read a picked file into memory before it is sent. On Android a file chosen from Downloads, Drive or
// WhatsApp can be a link the browser has not opened yet: sent as it is, it may go up with no length
// and reach the server empty. Reading it first gives a fixed-size body, and a file that really has
// nothing in it on this device is caught here with a clear message.
async function readPicked(blob) {
  const name = blob.name ? '"' + blob.name + '"' : 'This file';
  let bytes;
  try { bytes = await blob.arrayBuffer(); } catch (e) {
    throw new Error(name + ' could not be opened on this device. Save it to your phone\'s Downloads, then choose it again from Files > Downloads.');
  }
  if (!bytes.byteLength) {
    throw new Error(name + ' is empty on this device (0 bytes). If it came from Drive, WhatsApp or a download that had not finished, open it once or save a copy to Downloads, then choose it again.');
  }
  return bytes;
}

async function uploadFile(url, blob) {
  const btn = btnWorkStart();
  let ok = false;
  try { const out = await uploadCall(url, blob); ok = true; return out; } finally { btnWorkEnd(btn, ok); }
}

async function uploadCall(url, blob) {
  const bytes = await readPicked(blob);
  const res = await fetch(url, { method: 'POST', credentials: 'same-origin',
    headers: { 'X-Qrafted': '1', 'Content-Type': blob.type || 'application/octet-stream' }, body: bytes });
  let data = {};
  try { data = await res.json(); } catch (e) { /* empty body */ }
  if (!res.ok) {
    const err = new Error(data.error || 'The upload failed.');
    err.status = res.status;
    err.code = data.code;
    throw err;
  }
  return data;
}

// Phone photos are several MB. Shrink to 1800 px on the long side before upload: plenty to read maths,
// quick on mobile data, and well inside the free Gemini limits.
async function shrinkPhoto(file, maxSide = 1800) {
  let bitmap;
  try { bitmap = await createImageBitmap(file); } catch (e) {
    throw new Error('"' + (file.name || 'This picture') + '" could not be read. Use a JPEG or PNG photo.');
  }
  const scale = Math.min(1, maxSide / Math.max(bitmap.width, bitmap.height));
  const canvas = document.createElement('canvas');
  canvas.width = Math.round(bitmap.width * scale);
  canvas.height = Math.round(bitmap.height * scale);
  const g = canvas.getContext('2d');
  g.fillStyle = '#fff'; // JPEG has no transparency, so transparent areas must start white
  g.fillRect(0, 0, canvas.width, canvas.height);
  g.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  if (bitmap.close) bitmap.close();
  return new Promise((resolve, reject) => canvas.toBlob(
    (b) => (b ? resolve(b) : reject(new Error('Could not prepare the photo.'))), 'image/jpeg', 0.85));
}

// A diagram is uploaded as it is when it is a PNG of reasonable size (lossless: thin lines and subscripts stay sharp);
// anything else is shrunk to 2000 px. The server keeps drawings as PNG and photos as JPEG.
async function shrinkFigure(file) {
  if ((file.type === 'image/png' || file.type === 'image/webp') && file.size < 5 * 1024 * 1024) return file;
  return shrinkPhoto(file, 2000);
}

// replaceChildren / append turn a null argument into the text "null", so null and false are dropped here.
function put(el, ...nodes) { el.replaceChildren(...nodes.flat(Infinity).filter((n) => n != null && n !== false)); }
// Like el.append, but skips null and false: a bare append writes them out as the words "null" and "false".
function addTo(el, ...nodes) { el.append(...nodes.flat(Infinity).filter((n) => n != null && n !== false)); }

// Build DOM without innerHTML so question text can never inject markup.
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false || k === 'value') continue;
    if (k === 'class') el.className = v;
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (v === true) el.setAttribute(k, '');
    else el.setAttribute(k, v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  if (attrs && attrs.value != null) el.value = attrs.value;
  return el;
}

const MATH_DELIMS = [
  { left: '$$', right: '$$', display: true },
  { left: '\\[', right: '\\]', display: true },
  { left: '\\(', right: '\\)', display: false },
  { left: '$', right: '$', display: false },
];

function typeset(el) {
  if (!window.renderMathInElement || !el) return;
  try { window.renderMathInElement(el, { delimiters: MATH_DELIMS, throwOnError: false }); } catch (e) { /* show raw text */ }
}

// A figure inside the text: [[fig:12]] or [[fig:12|40]] (40 = percent of the text width; 50 when left out).
const FIG_TOKEN = /\[\[fig:(\d+)(?:\|(\d{1,3}))?\]\]/g;
let FIGURE_BASE = '/api/figures/';  // the print page and the app read figures from the same place

// A figure sized as a share of the text width, so it keeps its place and proportions on any screen: a phone, a
// laptop or a large computer-based-test monitor. The height follows the picture's own shape.
function figureImg(src, widthPct, alt, extraClass) {
  const w = Math.max(10, Math.min(100, Number(widthPct) || 60));
  return h('img', { class: 'fig ' + (extraClass || ''), src, alt: alt || 'Figure', loading: 'lazy', style: `--w:${w}` });
}

// A question printed as a picture (its text and diagram, as NTA papers print them): the picture alone, across the
// full width of the page, the column or the test screen, so the question is not shown twice. The typed text stays
// with the question for search and tagging, and is the picture's description for screen readers.
function wholeQuestionImg(src, text) {
  const words = String(text || '').replace(FIG_TOKEN, ' ').replace(/\s+/g, ' ').trim();
  FIG_TOKEN.lastIndex = 0;
  return figureImg(src, 100, words ? 'Question: ' + words.slice(0, 600) : 'The question as printed', 'whole-q');
}

// LaTeX typed or read without its $...$ (an option saved as \sqrt{2} or \frac{1}{\sqrt{2}}): KaTeX only renders
// what sits between delimiters, so such text showed as code. Text with any delimiter is left as it is. When nothing
// but maths is left (no word of three letters or more outside the commands), the whole text is one formula;
// otherwise each piece with a command or a ^{...} / _{...} is wrapped on its own, joined with its neighbours.
const BARE_TEX = /\\[a-zA-Z]+|[\^_]\{/;
function wrapBareTex(str) {
  if (!str || /\$|\\\(|\\\[/.test(str) || !BARE_TEX.test(str)) return str;
  const words = str.replace(/\\[a-zA-Z]+/g, ' ').replace(/[^A-Za-z]+/g, ' ').trim().split(' ').filter((w) => w.length > 2);
  if (!words.length) {
    const lead = str.match(/^\s*/)[0], tail = str.match(/\s*$/)[0];
    return lead + '$' + str.trim() + '$' + tail;
  }
  // split at spaces outside braces, so \frac{a + b}{2} stays one piece
  const parts = [];
  let depth = 0, cur = '';
  for (const ch of str) {
    if (ch === '{') depth++;
    else if (ch === '}') depth = Math.max(0, depth - 1);
    if (/\s/.test(ch) && depth === 0) { if (cur) parts.push(cur); parts.push(ch); cur = ''; } else cur += ch;
  }
  if (cur) parts.push(cur);
  let out = '', run = '', gap = '';
  const flush = () => { if (run) out += '$' + run + '$'; run = ''; };
  for (const p of parts) {
    if (/^\s$/.test(p)) { if (run) gap += p; else out += p; continue; }
    if (BARE_TEX.test(p)) { run += (run ? gap : '') + p; gap = ''; } else { flush(); out += gap + p; gap = ''; }
  }
  flush();
  return out + gap;
}

// Text that may contain LaTeX between $...$, figures placed inside it with [[fig:ID|width]], and tables written as
// lines between pipes ("| Set 1 | Set 2 |", one row a line; the first row is the heading, a |---| row is skipped).
const TABLE_LINE = /^[ \t]*\|.*\|[ \t]*$/;
function appendInline(el, str) {
  if (!FIG_TOKEN.test(str)) {
    FIG_TOKEN.lastIndex = 0;
    if (str) el.append(document.createTextNode(str));
    return;
  }
  FIG_TOKEN.lastIndex = 0;
  let last = 0, m;
  while ((m = FIG_TOKEN.exec(str))) {
    if (m.index > last) el.append(document.createTextNode(str.slice(last, m.index)));
    el.append(figureImg(FIGURE_BASE + m[1], m[2] || 50, 'Figure', 'inline-fig'));
    last = m.index + m[0].length;
  }
  if (last < str.length) el.append(document.createTextNode(str.slice(last)));
  FIG_TOKEN.lastIndex = 0;
}
function textTable(rows) {
  const cells = (line) => line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => c.trim());
  const body = rows.map(cells).filter((r) => !r.every((c) => /^:?-{2,}:?$/.test(c) || c === ''));
  const width = Math.max(...body.map((r) => r.length));
  const cell = (tag, text) => { const c = h(tag, {}); appendInline(c, wrapBareTex(text)); return c; };
  const row = (r, tag) => h('tr', {}, Array.from({ length: width }, (_, i) => cell(tag, r[i] || '')));
  return h('table', { class: 'qtable' }, body.length > 1 ? h('thead', {}, row(body[0], 'th')) : null,
    h('tbody', {}, body.slice(body.length > 1 ? 1 : 0).map((r) => row(r, 'td'))));
}
function mathText(text, tag = 'div', cls = '') {
  const el = h(tag, { class: ('math ' + cls).trim() });
  const raw = String(text == null ? '' : text);
  const lines = raw.split('\n');
  if (!lines.some((l) => TABLE_LINE.test(l))) {
    appendInline(el, wrapBareTex(raw));
  } else {
    let buf = [], rows = [];
    const flushText = () => { if (buf.length) appendInline(el, wrapBareTex(buf.join('\n'))); buf = []; };
    const flushTable = () => { if (rows.length) el.append(textTable(rows)); rows = []; };
    lines.forEach((line) => {
      if (TABLE_LINE.test(line)) { flushText(); rows.push(line); } else { flushTable(); buf.push(line); }
    });
    flushText(); flushTable();
  }
  typeset(el);
  return el;
}

// Assertion and reason, labelled, above the four options.
function arNode(assertion, reason) {
  return h('div', { class: 'ar' },
    h('div', {}, h('strong', {}, 'Assertion (A): '), mathText(assertion, 'span')),
    h('div', {}, h('strong', {}, 'Reason (R): '), mathText(reason, 'span')));
}

// KaTeX is loaded with defer, so it is ready by the load event: typeset everything that was waiting.
function typesetAll() { document.querySelectorAll('.math').forEach(typeset); }
window.addEventListener('load', typesetAll);

function fmtDate(ts) {
  if (!ts) return '';
  return new Date(ts * 1000).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
}

/* ---------- paper patterns: presets, subjects and sections on/off (the same rules as patterns.py) ---------- */
const PATTERN_KEYS = ['name', 'qtype', 'count', 'marks', 'negative', 'partial', 'instructions', 'per_unit', 'attempt'];
// The marks a section is worth: marks times the questions a student answers (all, or "attempt any N").
function sectionMarks(sec, n) {
  const count = n === undefined ? sec.count * perUnit(sec) : n;
  return sec.marks * (sec.attempt ? Math.min(count, sec.attempt) : count);
}
function perUnit(sec) { return sec.qtype === 'comprehension' ? Number(sec.per_unit) || 2 : 1; }

// Share `total` questions among the sections that are on, in proportion to their usual sizes.
// sections: [usualCount, questionsPerUnit] for a section that is on, null for one that is off. Returns units.
function balanceCounts(sections, total) {
  const on = [];
  sections.forEach((s, i) => { if (s) on.push({ i, c: Math.max(s[0], 1), u: s[1] }); });
  const out = sections.map(() => 0);
  if (!on.length || total <= 0) return out;
  const weight = on.reduce((a, x) => a + x.c * x.u, 0);
  const ideal = {}, units = {};
  on.forEach((x) => { ideal[x.i] = (total * x.c * x.u) / weight; units[x.i] = Math.max(Math.floor(ideal[x.i] / x.u), total >= x.u ? 1 : 0); });
  let left = total - on.reduce((a, x) => a + units[x.i] * x.u, 0);
  while (left < 0) {
    const big = on.reduce((m, x) => (units[x.i] * x.u > units[m.i] * m.u ? x : m), on[0]);
    if (units[big.i] <= 1) break;
    units[big.i] -= 1; left += big.u;
  }
  const order = [...on].sort((a, b) => (ideal[b.i] - units[b.i] * b.u) - (ideal[a.i] - units[a.i] * a.u));
  while (left > 0) {
    let fitted = false;
    for (const x of order) {
      if (x.u <= left) { units[x.i] += 1; left -= x.u; fitted = true; if (left <= 0) break; }
    }
    if (!fitted) break;
  }
  on.forEach((x) => { out[x.i] = units[x.i]; });
  return out;
}

// The sections of a pattern for one subject, preset (index or null) and list of sections that are on (or null).
function resolvePattern(spec, subjectKey, preset, on) {
  const secs = (spec.sections || []).map((sec, idx) => {
    const s = { idx, on: true };
    PATTERN_KEYS.forEach((k) => { if (k in sec) s[k] = sec[k]; });
    return s;
  });
  const subject = ((spec.subjects || {})[subjectKey || ''] || {}).sections || [];
  subject.forEach((ch, i) => { if (secs[i]) PATTERN_KEYS.forEach((k) => { if (k in ch) secs[i][k] = ch[k]; }); });
  const p = preset === null || preset === undefined || preset === '' ? null : (spec.presets || [])[Number(preset)];
  if (p) (p.sections || []).forEach((ch, i) => { if (secs[i]) PATTERN_KEYS.concat(['on']).forEach((k) => { if (k in ch) secs[i][k] = ch[k]; }); });
  const target = secs.reduce((a, s) => a + (s.on ? s.count * perUnit(s) : 0), 0);
  if (on && spec.toggles) {
    const defaults = secs.map((s) => (s.on ? s.count : 0) || spec.sections[s.idx].count);
    secs.forEach((s) => { s.on = on.includes(s.idx); });
    const counts = balanceCounts(secs.map((s, i) => (s.on ? [defaults[i], perUnit(s)] : null)), target);
    secs.forEach((s, i) => { s.count = counts[i]; });
  }
  secs.forEach((s) => { if (!s.on) s.count = 0; });
  return secs;
}

function marksLine(sec) {
  if (sec.qtype === 'subjective') return `${sec.marks} mark${sec.marks === 1 ? '' : 's'} each` + (sec.attempt ? `, attempt any ${sec.attempt}` : '');
  const parts = [`+${sec.marks} for a correct answer`];
  if (sec.partial) parts.push('partial marks for partly correct answers');
  parts.push(sec.negative ? `\u2212${sec.negative} for a wrong answer` : 'no negative marking');
  return parts.join(', ');
}

/* ---------- matrix match: Column I (A, B, C...) against Column II (P, Q, R...) ---------- */
const LEFT_LABELS = 'ABCDEF';
const RIGHT_LABELS = 'PQRSTU';
const MATRIX_HINT = 'Pairs like A-P,Q;B-R;C-S;D-T. Give every Column I row at least one match.';

function splitLines(text) { return String(text || '').split('\n').map((x) => x.trim()).filter(Boolean); }

function matrixNode(left, right) {
  const rows = Math.max(left.length, right.length);
  const cell = (items, labels, i) => (i < items.length
    ? h('td', {}, h('span', { class: 'opt-key' }, '(' + labels[i] + ')'), mathText(items[i], 'span')) : h('td'));
  const body = [];
  for (let i = 0; i < rows; i += 1) body.push(h('tr', {}, cell(left, LEFT_LABELS, i), cell(right, RIGHT_LABELS, i)));
  return h('table', { class: 'matrix' }, h('thead', {}, h('tr', {}, h('th', {}, 'Column I'), h('th', {}, 'Column II'))), h('tbody', {}, body));
}

// Two boxes, one item per line. Labels are added for the teacher.
function matrixEditor(v, onInput) {
  const left = h('textarea', { 'aria-label': 'Column I', value: (v.left || []).join('\n'), placeholder: 'One item per line, 2 to 6 items' });
  const right = h('textarea', { 'aria-label': 'Column II', value: (v.right || []).join('\n'), placeholder: 'One item per line, 2 to 6 items' });
  [left, right].forEach((el) => el.addEventListener('input', () => onInput && onInput()));
  const box = (label, el) => h('div', { class: 'field' }, h('label', {}, label), el);
  return {
    el: h('div', { class: 'grid2' }, box('Column I (labelled A, B, C...)', left), box('Column II (labelled P, Q, R...)', right)),
    left: () => splitLines(left.value), right: () => splitLines(right.value),
    set: (l, r) => { left.value = (l || []).join('\n'); right.value = (r || []).join('\n'); },
    inputs: [left, right],
  };
}

// A paragraph shown above its questions, with the figure if it has one.
// figure: a figure id of the bank, or the URL of a figure (PYQ library figures have their own address)
function passageNode(text, figure) {
  const src = !figure ? null : (String(figure).startsWith('/') ? figure : '/api/figures/' + figure);
  return h('div', { class: 'passage' }, h('div', { class: 'passage-label' }, 'Paragraph'), mathText(text, 'div', 'passage-text'),
    src ? h('img', { class: 'fig', src, alt: 'Figure for the paragraph' }) : null);
}

/* ---------- the printed first page (phase 6): used by the print page and by the admin's preview ---------- */
function longDate(iso) {
  if (!iso) return '';
  const d = new Date(iso + 'T00:00:00Z');
  return isNaN(d) ? iso : d.toLocaleDateString('en-IN', { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC' });
}

function instructionItems(text) {  // one instruction per line; numbering the admin typed is dropped, the list numbers them
  return splitLines(text).map((line) => line.replace(/^\s*(\d+|[ivx]+|[a-z])[.)]\s+/i, ''));
}

// The paper at a glance: each section with its question numbers and marks (subjects first when assembled).
function paperOutline(paper) {
  const rows = [];
  let n = 0;
  for (const sec of paper.sections) {
    if (!sec.items.length) continue;
    const first = n + 1;
    n += sec.items.length;
    rows.push({ subject: sec.subject || '', name: sec.name, range: first === n ? String(n) : `${first} to ${n}`,
      count: sec.items.length, marks: sectionMarks(sec, sec.items.length) });
  }
  return rows;
}

function firstPageNode(tpl, paper, opts = {}) {
  const duration = paper.duration || (paper.exam && paper.exam.duration) || tpl.duration;
  const date = paper.exam_date || (paper.exam && paper.exam.exam_date);
  const fact = (label, value) => h('div', { class: 'fp-fact' }, h('span', { class: 'fp-label' }, label), h('span', { class: 'fp-value' }, value || '______________'));
  const outline = paperOutline(paper);
  const multi = outline.some((r) => r.subject);
  const instr = instructionItems(tpl.instructions);
  return h('header', { class: 'first-page' + (opts.ownPage ? ' own-page' : '') },
    h('div', { class: 'fp-brand' },
      tpl.show_logo && tpl.logo_url ? h('img', { class: 'fp-logo', src: tpl.logo_url, alt: tpl.institute_name ? tpl.institute_name + ' logo' : 'Logo' }) : null,
      tpl.institute_name ? h('div', { class: 'fp-inst' }, tpl.institute_name) : null),
    h('h1', { class: 'fp-exam' }, paper.title),
    h('div', { class: 'fp-facts' },
      fact('Date', longDate(date)), fact('Duration', duration), fact('Maximum marks', String(paper.total_marks)),
      fact('Batch', paper.batch), fact(multi ? 'Subjects' : 'Subject', paper.subject)),
    tpl.extra_lines && tpl.extra_lines.length ? h('div', { class: 'fp-lines' }, tpl.extra_lines.map((line) => h('div', {}, line))) : null,
    opts.ownPage && outline.length ? h('table', { class: 'fp-outline' },
      h('thead', {}, h('tr', {}, (multi ? ['Subject'] : []).concat(['Section', 'Questions', 'Marks']).map((x) => h('th', {}, x)))),
      h('tbody', {}, outline.map((r) => h('tr', {}, multi ? h('td', {}, r.subject) : null, h('td', {}, r.name),
        h('td', {}, `${r.range} (${r.count})`), h('td', {}, String(r.marks))))),
      h('tfoot', {}, h('tr', {}, multi ? h('td') : null, h('td', {}, 'Total'), h('td', {}, String(outline.reduce((s, r) => s + r.count, 0))),
        h('td', {}, String(paper.total_marks))))) : null,
    instr.length ? h('section', { class: 'fp-instr' }, h('h2', {}, 'General instructions'), h('ol', {}, instr.map((x) => h('li', {}, x)))) : null);
}

// Saved first pages (Dec 2026): a photo of the institute's own first page, with boxes filled from the exam.
const FP_FIELDS = {
  exam_name: 'Exam name', test_type: 'Type of test', date: 'Date', batch: 'Batch', duration: 'Duration',
  max_marks: 'Maximum marks', subjects: 'Subjects', instructions: 'Instructions', institute: 'Institute name',
};
// Dec 17: pieces of a page designed from blank. These are the same on every paper, and a page can have many.
const FP_EXTRA = { text: 'Text', logo: 'Logo', line: 'Line' };

// What one box shows on a paper.
function fpBoxValue(b, values, tpl) {
  if (b.field === 'text') return b.text || '';
  if (b.field === 'line') return '';
  if (b.field === 'logo') return tpl && tpl.logo_url ? { logo: tpl.logo_url } : '';
  const v = values[b.field];
  return b.label && !Array.isArray(v) ? b.label + ' ' + (v || '') : v;
}

function firstPageValues(fp, paper, tpl) {
  const exam = paper.exam || {};
  return {
    exam_name: paper.assembled ? paper.title : (exam.name || paper.title),
    test_type: paper.test_type || exam.test_type || '',
    date: longDate(paper.exam_date || exam.exam_date),
    batch: paper.batch || '',
    duration: paper.duration || exam.duration || (tpl && tpl.duration) || '',
    max_marks: paper.total_marks != null ? String(paper.total_marks) : '',
    subjects: paper.subject || '',
    instructions: instructionItems(fp.instructions || ''),
    institute: (tpl && tpl.institute_name) || '',
  };
}

// One box's text. Sizes are points on an A4 page; 595.3 pt is the page width, so cqw keeps them true at any size.
function fpBoxNode(b, value, extra) {
  const style = `left:${b.x * 100}%;top:${b.y * 100}%;width:${b.w * 100}%;height:${b.h * 100}%;` +
    `font-size:${(b.size / 595.3 * 100).toFixed(3)}cqw;text-align:${b.align};font-weight:${b.bold ? 700 : 400}`;
  const content = Array.isArray(value)
    ? h('ol', {}, value.map((x) => h('li', {}, x)))
    : value && value.logo ? h('img', { src: value.logo, alt: 'Logo' })
      : h('span', {}, value);
  const kind = (Array.isArray(value) ? ' list' : '') + (b.field === 'text' ? ' text' : '') + (b.field === 'line' ? ' line' : '') +
    (b.field === 'logo' ? ' logo' : '') + (b.border ? ' border' : '');
  return h('div', Object.assign({ class: 'fp-box' + kind, style }, extra || {}), h('div', { class: 'fp-in' }, content));
}

function photoFirstPageNode(fp, paper, tpl) {
  const values = firstPageValues(fp, paper, tpl);
  return h('header', { class: 'fp-photo' },
    h('img', { src: fp.image_url, alt: '' }),
    fp.boxes.map((b) => fpBoxNode(b, fpBoxValue(b, values, tpl))));
}
