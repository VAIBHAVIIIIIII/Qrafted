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

const QTYPE = { mcq_single: 'Single correct', mcq_multi: 'Multiple correct', numerical: 'Numerical', matrix: 'Matrix match' };
// What a paper section can be: a question type, or whole paragraphs with their questions.
const SECTION_TYPE = Object.assign({}, QTYPE, { comprehension: 'Paragraph questions' });
const PASSAGE_TYPES = ['mcq_single', 'mcq_multi', 'numerical']; // what a question inside a paragraph can be
const LEVEL = { 1: 'Easy', 2: 'Medium', 3: 'Hard' };
const STATUS = { fresh: 'Fresh', used: 'Used', set_aside: 'Set aside' };

async function api(method, url, body) {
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
async function uploadFile(url, blob) {
  const res = await fetch(url, { method: 'POST', credentials: 'same-origin',
    headers: { 'X-Qrafted': '1', 'Content-Type': blob.type || 'application/octet-stream' }, body: blob });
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

// replaceChildren / append turn a null argument into the text "null", so null and false are dropped here.
function put(el, ...nodes) { el.replaceChildren(...nodes.flat(Infinity).filter((n) => n != null && n !== false)); }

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

// Text that may contain LaTeX between $...$
function mathText(text, tag = 'div', cls = '') {
  const el = h(tag, { class: ('math ' + cls).trim() });
  el.textContent = wrapBareTex(String(text == null ? '' : text));
  typeset(el);
  return el;
}

// KaTeX is loaded with defer, so it is ready by the load event: typeset everything that was waiting.
function typesetAll() { document.querySelectorAll('.math').forEach(typeset); }
window.addEventListener('load', typesetAll);

function fmtDate(ts) {
  if (!ts) return '';
  return new Date(ts * 1000).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
}

/* ---------- paper patterns: presets, subjects and sections on/off (the same rules as patterns.py) ---------- */
const PATTERN_KEYS = ['name', 'qtype', 'count', 'marks', 'negative', 'partial', 'instructions', 'per_unit'];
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
      count: sec.items.length, marks: sec.items.length * sec.marks });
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
