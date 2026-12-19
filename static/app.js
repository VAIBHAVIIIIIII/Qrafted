'use strict';
const app = document.getElementById('app');
const state = { user: null, workspaces: [], templates: [], showAnswers: false,
  institute: null, licence: null, hostInstitute: false, locked: null };
const INSTITUTE_KEY = 'qrafted-institute';

// What /api/me and /api/login say about the institute and its subscription.
function takeSession(data) {
  state.user = data.user || null;
  state.institute = data.institute || null;
  state.licence = data.licence || null;
  state.hostInstitute = !!data.host_institute;
  state.locked = data.locked || null;
}

/* ---------- small helpers ---------- */
function toast(message, bad) {
  const t = h('div', { class: 'toast' + (bad ? ' bad' : ''), role: 'status' }, message);
  document.body.append(t);
  setTimeout(() => t.remove(), bad ? 6500 : 3500);
}

async function attempt(fn) {
  try { return await fn(); } catch (e) {
    if (e.code === 'locked') { state.user = null; state.locked = e.message; render(); } else if (e.status === 401) { state.user = null; render(); } else toast(e.message, true);
  }
}

function openDialog(title, content) {
  const dlg = h('dialog', {},
    h('div', { class: 'row spread', style: 'margin-bottom:1rem' }, h('h2', {}, title),
      h('button', { class: 'btn small', type: 'button', onclick: () => dlg.close() }, 'Close')),
    content);
  dlg.addEventListener('close', () => dlg.remove());
  document.body.append(dlg);
  dlg.showModal();
  return dlg;
}

// ---------- Changing formulas without LaTeX ----------
// Formulas are stored as LaTeX between $...$, but nobody has to read or type it: a tap on a formula in a preview
// opens a visual editor (MathLive, loaded the first time it is needed) and the change goes back into the text.
let mathLiveLoad = null;
function loadMathLive() {
  if (window.MathfieldElement || (window.MathLive && window.MathLive.MathfieldElement)) return Promise.resolve();
  if (!mathLiveLoad) {
    mathLiveLoad = new Promise((resolve, reject) => {
      const s = document.createElement('script');
      s.src = '/vendor/mathlive/mathlive.min.js';
      s.onload = () => {
        const M = window.MathfieldElement || (window.MathLive && window.MathLive.MathfieldElement);
        try { M.fontsDirectory = '/vendor/mathlive/fonts'; M.soundsDirectory = null; } catch (e) { /* defaults */ }
        resolve();
      };
      s.onerror = () => { mathLiveLoad = null; reject(new Error('The formula editor could not load. Check the connection and try again.')); };
      document.head.append(s);
    });
  }
  return mathLiveLoad;
}

// The formula editor: resolves with the new LaTeX, or null when closed without saving.
async function openMathEditor(latex, title) {
  await loadMathLive();
  return new Promise((resolve) => {
    const mf = document.createElement('math-field');
    mf.setAttribute('aria-label', 'Formula');
    mf.style.cssText = 'display:block;width:100%;font-size:1.4rem;padding:.4rem;border:1px solid var(--line-strong);border-radius:.5rem;';
    mf.value = latex || '';
    let done = false;
    const save = h('button', { class: 'btn primary', type: 'button', onclick: () => { done = true; resolve(mf.value); dlg.close(); } }, 'Use this formula');
    const dlg = openDialog(title || 'Change the formula', h('div', { class: 'stack' },
      h('p', { class: 'small muted', style: 'margin:0' }, 'Type as you would write it: / makes a fraction, ^ a power, _ a subscript. On a phone, the keyboard button shows maths keys.'),
      mf, h('div', { class: 'row' }, save, h('button', { class: 'btn', type: 'button', onclick: () => dlg.close() }, 'Cancel'))));
    dlg.style.width = 'min(640px, 96vw)';
    dlg.addEventListener('close', () => { if (!done) resolve(null); });
    setTimeout(() => mf.focus(), 50);
  });
}

// The text as mathText shows it (bare LaTeX wrapped in $...$, table cells one by one), so the formulas found in it
// line up, in order, with the formulas drawn on screen.
function shownSource(raw) {
  const lines = String(raw == null ? '' : raw).split('\n');
  if (!lines.some((l) => TABLE_LINE.test(l))) return wrapBareTex(lines.join('\n'));
  const out = [];
  let buf = [];
  const flush = () => { if (buf.length) out.push(wrapBareTex(buf.join('\n'))); buf = []; };
  lines.forEach((line) => {
    if (!TABLE_LINE.test(line)) { buf.push(line); return; }
    flush();
    const cells = line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => wrapBareTex(c.trim()));
    out.push('| ' + cells.join(' | ') + ' |');
  });
  flush();
  return out.join('\n');
}

// Every formula in the text, in order: {start, end, open, close, latex}.
const MATH_SEG = /\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)|\$([^$]+?)\$/g;
function mathSegments(str) {
  const out = [];
  let m;
  MATH_SEG.lastIndex = 0;
  while ((m = MATH_SEG.exec(str))) {
    const [open, close] = m[1] != null ? ['$$', '$$'] : m[2] != null ? ['\\[', '\\]'] : m[3] != null ? ['\\(', '\\)'] : ['$', '$'];
    out.push({ start: m.index, end: m.index + m[0].length, open, close, latex: m[1] ?? m[2] ?? m[3] ?? m[4] });
  }
  return out;
}

// A preview whose formulas can be tapped and changed; onChange gets the whole new text.
function mathEditable(text, onChange, tag, cls) {
  const el = mathText(text, tag, cls);
  el.classList.add('math-edit');
  el.addEventListener('click', async (event) => {
    const hit = event.target.closest('.katex, .katex-error');
    if (!hit || !el.contains(hit)) return;
    const drawn = [...el.querySelectorAll('.katex, .katex-error')].filter((k) => !k.parentElement.closest('.katex, .katex-error'));
    const source = shownSource(text);
    const segs = mathSegments(source);
    const i = drawn.indexOf(hit.closest('.katex, .katex-error'));
    if (i < 0 || segs.length !== drawn.length) return toast('Change this formula in the text box above.', true);
    try {
      const latex = await openMathEditor(segs[i].latex.trim());
      if (latex == null) return;
      const s = segs[i];
      onChange(source.slice(0, s.start) + s.open + latex + s.close + source.slice(s.end));
    } catch (e) { toast(e.message, true); }
  });
  return el;
}

// "Add a formula": the visual editor, then the formula goes into the text where the cursor was.
function formulaButton(textarea, after) {
  return h('button', { class: 'btn small', type: 'button', 'data-repeat': '', onclick: async () => {
    const at = textarea.selectionStart ?? textarea.value.length, end = textarea.selectionEnd ?? at;
    try {
      const latex = await openMathEditor('', 'Add a formula');
      if (!latex) return;
      textarea.value = textarea.value.slice(0, at) + '$' + latex + '$' + textarea.value.slice(end);
      textarea.dispatchEvent(new Event('input', { bubbles: true }));
      if (after) after();
    } catch (e) { toast(e.message, true); }
  } }, '\u221a Add a formula');
}

function field(label, input, hint) {
  return h('div', { class: 'field' }, h('label', {}, label), input, hint ? h('div', { class: 'hint' }, hint) : null);
}

function chip(text, cls) { return h('span', { class: 'chip ' + (cls || '') }, text); }

async function loadMeta() {
  state.templates = (await api('GET', '/api/templates')).templates;
  state.batches = (await api('GET', '/api/batches')).batches;
  await refreshWorkspaces();
}

// Batches as tick boxes (a paper can be for several). Those of the bank's exam come first.
function batchPicker(ws, selected, onChange, opts) {
  const o = opts || {};
  const chosen = new Set(selected || []);
  const inExam = (b) => tagsOf(b).includes(ws.exam);
  const list = (state.batches || []).slice().sort((a, b) => inExam(b) - inExam(a) || a.name.localeCompare(b.name));
  const box = h('div', { class: 'batch-pick row', role: 'group', 'aria-label': o.label || 'Batches' });
  list.forEach((b) => box.append(h('label', { class: 'chip-check' + (tagsOf(b).length && !inExam(b) ? ' other' : '') },
    h('input', { type: 'checkbox', checked: chosen.has(b.id), onchange: (e) => {
      if (e.target.checked) chosen.add(b.id); else chosen.delete(b.id);
      onChange([...chosen].sort((x, y) => x - y));
    } }), ' ', b.name, tagsOf(b).length && !inExam(b) ? h('span', { class: 'small muted' }, ` (${tagText(b)})`) : null)));
  if (!list.length) box.append(h('span', { class: 'small muted' }, 'No batches yet. An admin adds them in Admin, Banks.'));
  return box;
}
// The batches a screen remembers for a bank (an older bank starts with its own batch).
function bankBatches(ws) {
  state.bankBatches = state.bankBatches || {};
  if (!state.bankBatches[ws.id]) state.bankBatches[ws.id] = ws.batch_id ? [ws.batch_id] : [];
  return state.bankBatches[ws.id];
}
const EXAM_SHORT = { JEE_MAIN: 'JEE Main', JEE_ADV: 'JEE Advanced', MHT_CET: 'MHT CET', NEET: 'NEET', HSC: 'HSC Board', CBSE: 'CBSE Board' };
const PERM_NAMES = { questions: 'Add and delete questions', review_questions: 'Review new questions', review_papers: 'Review papers',
  generate: 'Generate papers', print: 'Print' };
const PERM_SHORT = { questions: 'Add', review_questions: 'Review questions', review_papers: 'Review papers', generate: 'Generate', print: 'Print' };
const VIEW_BANK = ['questions', 'review_questions', 'review_papers', 'generate'];
// The institute's tier (set by Qrafted on the owner page) can leave out features; the server refuses them too.
const feature = (f) => { const l = state.licence; return !l || !Array.isArray(l.features) || l.features.includes(f); };
const FEATURE_OF_PERM = { questions: 'questions', review_questions: 'questions', generate: 'papers', review_papers: 'papers' };
const can = (ws, perm) => !!(ws && ws.perms && ws.perms.includes(perm)) && (!FEATURE_OF_PERM[perm] || feature(FEATURE_OF_PERM[perm]));
const canView = (ws) => VIEW_BANK.some((p) => can(ws, p));
// The institute's logo for the sign-in page and the top bar: the one its admin uploaded (Admin, Printing), else the
// Qrafted logo (static/brand/logo.png). The server picks it.
function brandLogo(cls) {
  const img = h('img', { class: cls, src: '/brand/logo.png', alt: (state.institute && state.institute.name) || 'Logo' });
  img.addEventListener('error', () => { if (!img.src.endsWith('.svg')) img.src = '/brand/logo.svg'; else img.remove(); }, { once: false });
  return img;
}

// The workspace's topics as <optgroup>s by chapter. Only topics that can take questions are offered; `keep` (a
// question's current topic) is listed even when it is no longer offered. Unsorted is listed only when asked for.
function topicOptions(ws, opts) {
  const { keep, unsorted } = opts || {};
  const groups = new Map();
  ws.topics.forEach((t) => {
    if (t.id !== keep && (!t.active || (t.kind === 'unsorted' && !unsorted))) return;
    const label = t.kind === 'unsorted' ? 'Not sorted yet' : (t.chapter || (t.kind === 'custom' ? 'Your own topics' : 'Other'));
    if (!groups.has(label)) groups.set(label, []);
    groups.get(label).push(t);
  });
  return [...groups].map(([label, ts]) => h('optgroup', { label }, ts.map((t) =>
    h('option', { value: t.id }, t.name + (t.active ? '' : ' (not in your exams)')))));
}

function topicName(ws, id) { const t = ws.topics.find((x) => x.id === id); return t ? t.name : ''; }

async function refreshWorkspaces() {
  state.workspaces = (await api('GET', '/api/workspaces')).workspaces;
}

function themeButton() {
  const dark = document.documentElement.dataset.theme === 'dark';
  const label = dark ? 'Switch to light mode' : 'Switch to dark mode';
  return h('button', { class: 'icon-btn', type: 'button', 'aria-label': label, title: label,
    onclick: (ev) => {
      const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
      setTheme(next);
      ev.currentTarget.replaceWith(themeButton());
    } }, dark ? '\u2600' : '\u263e');
}

// Line icons for the side panel and notifications. Fixed markup written here, never text from the server.
const ICONS = {
  monitor: '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/>',
  lock: '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
  eye: '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
  home: '<path d="M3 11 12 4l9 7v9h-6v-6H9v6H3z"/>',
  list: '<path d="M4 6h16M4 12h16M4 18h10"/>',
  check: '<circle cx="12" cy="12" r="9"/><path d="m8.5 12 2.5 2.5 4.5-5"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  book: '<path d="M3 5c3-1 6-1 9 1 3-2 6-2 9-1v14c-3-1-6-1-9 1-3-2-6-2-9-1z"/><path d="M12 6v14"/>',
  paper: '<path d="M6 3h9l4 4v14H6z"/><path d="M14 3v5h5M9 13h6M9 17h4"/>',
  papers: '<path d="M8 7V4h12v13h-3"/><path d="M4 7h13v13H4z"/>',
  print: '<path d="M6 9V3h12v6M6 18H4v-7h16v7h-2M7 14h10v7H7z"/>',
  gear: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9 7 7M17 17l2.1 2.1M4.9 19.1 7 17M17 7l2.1-2.1"/>',
  people: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c.8-3.6 3.3-5.5 6.5-5.5s5.7 1.9 6.5 5.5M16 4.5a3.5 3.5 0 0 1 0 7M18 14.8c1.9.7 3 2.4 3.5 5.2"/>',
  calendar: '<path d="M4 6h16v14H4zM4 10h16M8 3v5M16 3v5"/>',
  tag: '<path d="M3 12V4h8l10 10-8 8z"/><circle cx="7.5" cy="8.5" r="1.3"/>',
  layout: '<path d="M4 4h16v16H4zM4 10h16M10 10v10"/>',
  bell: '<path d="M6 9a6 6 0 1 1 12 0c0 6 2.5 7.5 2.5 7.5h-17S6 15 6 9M10 20a2 2 0 0 0 4 0"/>',
  menu: '<path d="M4 7h16M4 12h16M4 17h16"/>',
  close: '<path d="M6 6l12 12M18 6 6 18"/>',
  undo: '<path d="M9 14 4 9l5-5"/><path d="M4 9h10a6 6 0 0 1 0 12h-3"/>',
  warn: '<path d="M12 3 2 20h20z"/><path d="M12 10v4M12 17v.5"/>',
  atom: '<circle cx="12" cy="12" r="1.6"/><ellipse cx="12" cy="12" rx="9.5" ry="3.8"/><ellipse cx="12" cy="12" rx="9.5" ry="3.8" transform="rotate(60 12 12)"/><ellipse cx="12" cy="12" rx="9.5" ry="3.8" transform="rotate(120 12 12)"/>',
  flask: '<path d="M9 3h6M10 3v6L4.5 18.5A1.8 1.8 0 0 0 6 21h12a1.8 1.8 0 0 0 1.5-2.5L14 9V3"/><path d="M7 15h10"/>',
  sigma: '<path d="M18 5V4H6l7 8-7 8h12v-1"/>',
  leaf: '<path d="M5 19C5 10 10 5 20 4c0 10-5 16-13 16"/><path d="M5 19c3-4 6-7 10-9"/>',
  paw: '<circle cx="5.5" cy="10" r="2"/><circle cx="9.5" cy="5.5" r="2"/><circle cx="14.5" cy="5.5" r="2"/><circle cx="18.5" cy="10" r="2"/><path d="M12 12c-3 0-6 3.5-6 6.2 0 1.6 1.3 2.3 2.8 2.3 1.2 0 2-.7 3.2-.7s2 .7 3.2.7c1.5 0 2.8-.7 2.8-2.3C18 15.5 15 12 12 12z"/>',
  layers: '<path d="m12 3 9 5-9 5-9-5z"/><path d="m3 13 9 5 9-5"/>',
  cap: '<path d="M2 9.5 12 5l10 4.5L12 14z"/><path d="M6 11.5V16c3.5 2.5 8.5 2.5 12 0v-4.5M22 9.5v5"/>',
  panel: '<rect x="3" y="4" width="18" height="16" rx="3"/><path d="M9 4v16"/>',
  chev: '<path d="m9 6 6 6-6 6"/>',
};
function icon(name) {
  const s = h('span', { class: 'ico', 'aria-hidden': 'true' });
  s.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${ICONS[name] || ''}</svg>`;
  return s;
}

// A view may set the section links for the side panel (a bank's sections, the admin pages) before it mounts.
let sideSection = null;
function setSideSection(title, label, items) { sideSection = { title, label, items }; }

function navLink(href, label, iconName, current, badge) {
  return h('a', { class: 'nav', href, title: label, 'aria-current': current ? 'page' : null }, icon(iconName), h('span', { class: 'nav-label' }, label),
    badge ? h('span', { class: 'badge' }, String(badge)) : null);
}
// Questions a reviewer sent back, in the banks where this person adds questions: they belong to their banks, so
// the count sits on Banks and on each bank, not on Add questions.
function returnedIn(banks) { return banks.filter((w) => can(w, 'questions')).reduce((n, w) => n + ((w.counts || {}).returned || 0), 0); }

// The side panel remembers, on this device, whether it is slim (icons only) and whether Settings is folded.
const SIDE_KEY = 'qrafted.side';
function sidePrefs() { try { return JSON.parse(localStorage.getItem(SIDE_KEY)) || {}; } catch (e) { return {}; } }
function setSidePref(key, value) {
  const p = sidePrefs(); p[key] = value;
  try { localStorage.setItem(SIDE_KEY, JSON.stringify(p)); } catch (e) { /* private mode: only this visit */ }
}

// A group of the side panel that folds open and shut. It stays open while one of its pages is open.
function sideFold(key, label, current, links) {
  const prefs = sidePrefs();
  const open = current || prefs[key] !== false;
  const list = h('div', { class: 'side-fold-list', id: 'fold-' + key, hidden: open ? null : '' }, links);
  const btn = h('button', { type: 'button', class: 'side-fold', 'aria-expanded': String(open), 'aria-controls': 'fold-' + key,
    onclick: () => {
      const now = btn.getAttribute('aria-expanded') !== 'true';
      btn.setAttribute('aria-expanded', String(now));
      list.hidden = !now;
      setSidePref(key, now);
    } }, h('span', {}, label), icon('chev'));
  return h('nav', { class: 'side-group', 'aria-label': label }, btn, list);
}

function shell(...content) {
  const u = state.user;
  const section = sideSection;
  sideSection = null;
  if (!u) {
    return [h('div', { class: 'plain-top' }, themeButton()), h('main', {}, content)];
  }
  const hash = location.hash.replace(/^#\/?/, '');
  const instName = state.institute ? state.institute.name : 'Qrafted';
  const role = u.head ? 'Head admin' : u.exam_admin && u.exam_admin.length
    ? `${u.exam_admin.map((e) => EXAM_SHORT[e] || e).join(', ')} admin` : 'Teacher';
  const initials = (u.name || '?').split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0].toUpperCase()).join('');
  const canPrint = u.admin || state.workspaces.some((w) => can(w, 'print'));
  const layout = h('div', { class: 'layout' + (sidePrefs().slim ? ' slim' : '') });
  const close = () => layout.classList.remove('open');
  // Admins have one fixed menu: the dashboard, the day-to-day pages, then the settings. A bank's own sections
  // open under Banks while one is open, so nothing switches between a "home" and an "admin" world.
  const at = (p) => hash === p || hash.startsWith(p + '/');
  const bankMenu = section ? h('nav', { class: 'side-group side-sub', 'aria-label': section.title },
    h('div', { class: 'side-title' }, section.title),
    section.items.map((it) => navLink(it.href, it.label, it.icon, it.current, it.badge))) : null;
  // Banks holds every question bank (and making them); Batches holds the batches and their students.
  const inSettings = at('admin/subjects') || at('admin/formats') || at('admin/print');
  const menu = u.admin ? [
    h('nav', { class: 'side-group', 'aria-label': 'Main' },
      navLink('#/', 'Home', 'home', hash === '' || hash === '/'),
      feature('papers') ? navLink('#/admin/exams', 'Exams', 'calendar', at('admin/exams')) : null,
      workLinks(at),
      feature('cbt') ? navLink('#/admin/tests', 'Online tests', 'check', at('admin/tests')) : null,
      navLink('#/banks', 'Banks', 'layers', at('banks') || hash.startsWith('ws/') || at('admin/banks') || at('admin/workspaces') || hash === 'admin', returnedIn(state.workspaces)),
      bankMenu,
      navLink('#/admin/batches', 'Batches', 'cap', at('admin/batches') || at('admin/students') || at('admin/student') || at('admin/marks')),
      navLink('#/admin/people', 'People', 'people', at('admin/people')),
      navLink('#/printing', 'Printing', 'print', at('printing'))),
    h('div', { class: 'side-rule' }),
    sideFold('settings', 'Settings', inSettings, [
      navLink('#/admin/subjects', 'Subjects and topics', 'tag', at('admin/subjects')),
      navLink('#/admin/formats', 'Paper formats', 'layout', at('admin/formats')),
      navLink('#/admin/print', 'First page', 'paper', at('admin/print'))])]
    : [h('nav', { class: 'side-group', 'aria-label': 'Main' }, navLink('#/', 'Home', 'home', hash === '' || hash === '/'),
        workLinks(at),
        returnedIn(homeBanks()) ? navLink('#/banks', 'Banks', 'layers', at('banks'), returnedIn(homeBanks())) : null,
        (u.review || []).length && feature('analysis') ? navLink('#/students', 'Batches', 'cap', at('students') || at('student') || at('marks')) : null),
      section ? h('nav', { class: 'side-group', 'aria-label': section.title },
        h('div', { class: 'side-label' }, section.label), h('div', { class: 'side-title' }, section.title),
        section.items.map((it) => navLink(it.href, it.label, it.icon, it.current, it.badge))) : null,
      canPrint ? h('div', { class: 'side-rule' }) : null,
      canPrint ? h('nav', { class: 'side-group', 'aria-label': 'Institute' }, navLink('#/printing', 'Printing', 'print', at('printing'))) : null];
  const slimBtn = h('button', { type: 'button', class: 'side-toggle', 'aria-pressed': String(!!sidePrefs().slim),
    'aria-label': 'Slim side panel', title: 'Show only icons in the side panel', onclick: () => {
      const on = layout.classList.toggle('slim');
      slimBtn.setAttribute('aria-pressed', String(on));
      setSidePref('slim', on);
    } }, icon('panel'));
  const side = h('aside', { class: 'side', id: 'side-panel', 'aria-label': 'Main menu' },
    h('div', { class: 'side-top' },
      h('a', { class: 'side-brand', href: '#/', onclick: close }, brandLogo(''),
        h('span', { class: 'side-inst' }, h('strong', {}, instName), h('span', {}, 'Qrafted'))),
      slimBtn),
    menu,
    h('div', { class: 'side-foot' },
      h('div', { class: 'side-who' }, h('span', { class: 'avatar', 'aria-hidden': 'true' }, initials),
        h('div', {}, h('strong', {}, u.name), h('span', {}, role))),
      h('div', { class: 'row' },
        h('button', { type: 'button', onclick: accountDialog }, 'Account'),
        h('button', { type: 'button', onclick: logout }, 'Sign out'),
        themeButton())));
  const unread = u.unread || 0;
  const top = h('header', { class: 'topbar' },
    h('button', { type: 'button', class: 'round-btn menu-btn', 'aria-label': 'Open menu', 'aria-controls': 'side-panel',
      onclick: () => layout.classList.add('open') }, icon('menu')),
    h('a', { class: 'topbar-brand', href: '#/' }, brandLogo(''), h('span', {}, instName)),
    h('button', { type: 'button', class: 'round-btn notes-btn', onclick: notesDialog,
      'aria-label': `Notifications, ${unread} unread`, title: 'Notifications' },
    icon('bell'), unread ? h('span', { class: 'count' }, unread > 99 ? '99+' : String(unread)) : null));
  layout.append(side, h('div', { class: 'side-scrim', onclick: close }),
    h('div', { class: 'page' }, top, h('main', {}, licenceBanner(), content)));
  return [layout];
}

// What kind of message a notification is, from its title: picks its icon and colour.
function noteKind(n) {
  const t = (n.title || '').toLowerCase();
  if (t.startsWith('do not print') || t.includes('returned')) return ['undo', 'red'];
  if (t.includes('print')) return ['print', 'green'];
  if (t.includes('review')) return ['check', ''];
  if (t.startsWith('new exam') || t.includes(' is in for ')) return ['calendar', 'gray'];
  return ['bell', 'gray'];
}

// The notifications drawer: reminders, new exams, submissions, grouped by day. Opening it marks everything read.
async function notesDialog() {
  const res = await attempt(() => api('GET', '/api/notifications'));
  if (!res) return;
  const time = (t) => new Date(t * 1000).toLocaleTimeString('en-IN', { hour: 'numeric', minute: '2-digit' });
  const dayOf = (t) => { const d = new Date(t * 1000); d.setHours(0, 0, 0, 0); return d.getTime(); };
  const today = dayOf(Date.now() / 1000);
  const dayName = (d) => (d === today ? 'Today' : d === today - 86400000 ? 'Yesterday'
    : new Date(d).toLocaleDateString('en-IN', { weekday: 'long', day: 'numeric', month: 'long' }));
  const groups = [];
  res.items.slice().sort((a, b) => b.created_at - a.created_at).forEach((n) => {
    const d = dayOf(n.created_at);
    if (!groups.length || groups[groups.length - 1].day !== d) groups.push({ day: d, items: [] });
    groups[groups.length - 1].items.push(n);
  });
  const dlg = h('dialog', { class: 'drawer', 'aria-labelledby': 'notes-title' });
  const item = (n) => {
    const [ic, tone] = noteKind(n);
    return h('li', { class: 'note' + (n.read_at ? '' : ' unread') },
      h('span', { class: 'note-ico ' + tone, 'aria-hidden': 'true' }, icon(ic)),
      h('div', { class: 'note-main' },
        h('div', { class: 'note-title' }, n.title, n.read_at ? null : h('span', { class: 'visually-hidden' }, ' (new)')),
        n.body ? h('div', { class: 'note-body' }, n.body) : null,
        h('div', { class: 'note-time' }, time(n.created_at)),
        n.link ? h('a', { class: 'btn small', href: n.link, onclick: () => dlg.close() }, 'Open') : null));
  };
  dlg.append(
    h('div', { class: 'drawer-head' }, h('h2', { id: 'notes-title' }, 'Notifications'),
      h('button', { class: 'btn small', type: 'button', onclick: () => dlg.close() }, 'Close')),
    h('div', { class: 'drawer-body' }, groups.length ? groups.map((g) => [
      h('div', { class: 'note-day' }, dayName(g.day)),
      h('ul', { class: 'note-list' }, g.items.map(item))])
      : h('p', { class: 'drawer-empty' }, 'Nothing yet. Exam reminders and submissions appear here.')));
  dlg.addEventListener('close', () => dlg.remove());
  dlg.addEventListener('click', (ev) => { if (ev.target === dlg) dlg.close(); });  // a tap outside the drawer closes it
  document.body.append(dlg);
  dlg.showModal();
  if (res.unread) {
    const r = await attempt(() => api('POST', '/api/notifications/read', {}));
    if (r) { state.user.unread = r.unread; document.querySelectorAll('.notes-btn .count').forEach((c) => c.remove()); }
  }
}

// The server decides what is allowed; this only tells people why and when.
function licenceBanner() {
  const l = state.licence;
  if (!l) return null;
  const who = state.user.head ? 'Please renew' : 'Please ask your institute admin to renew';
  if (l.state === 'read_only') {
    return h('div', { class: 'banner warn licence', role: 'status' },
      `The subscription ended on ${l.valid_until}. Until ${l.read_only_until} you can view and export your questions and papers, `
      + `but not add questions or make papers. ${who}.`);
  }
  const tm = l.tests_month;
  if (l.state === 'active' && tm && tm.cap && tm.near && tm.near.length) {
    const parts = tm.near.map((e) => {
      const left = Math.max(0, tm.cap - (tm.exams[e] || 0));
      return `${EXAM_SHORT[e] || e}: ${left ? `${left} of ${tm.cap} left` : `all ${tm.cap} used`}`;
    });
    const ask = state.user.head ? 'To raise the limit, contact Qrafted.' : 'Your institute admin can ask Qrafted to raise the limit.';
    return h('div', { class: 'banner warn licence', role: 'status' },
      `Finished tests this month: ${parts.join(', ')}. The count starts again on the 1st. ${ask}`);
  }
  if (l.renewal_banner) {
    const when = l.days_left > 1 ? `in ${l.days_left} days` : l.days_left === 1 ? 'tomorrow' : l.days_left === 0 ? 'today' : 'already';
    return h('div', { class: 'banner licence', role: 'status' },
      `The subscription ends ${when} (${l.valid_until}). ${who} to keep making papers.`);
  }
  return null;
}
// A new page opens at the top; the same page drawn again (after a save, an edit or a replaced question) keeps the
// place the person was reading, also when its content arrives a moment later.
let mountedHash = null, keepTicket = 0;
function mount(...nodes) {
  const same = mountedHash === location.hash;
  const y = window.scrollY;
  app.replaceChildren(...nodes.flat());
  mountedHash = location.hash;
  if (!same || !y) { keepTicket += 1; window.scrollTo(0, 0); return; }
  const ticket = ++keepTicket;
  const until = Date.now() + 3000;
  const stay = () => {
    if (ticket !== keepTicket) return;
    window.scrollTo(0, y);
    if (Math.abs(window.scrollY - y) > 2 && Date.now() < until) requestAnimationFrame(stay);
  };
  stay();
  // the person scrolling or a new page stops the restore
  window.addEventListener('wheel', () => { keepTicket += 1; }, { once: true, passive: true });
  window.addEventListener('touchstart', () => { keepTicket += 1; }, { once: true, passive: true });
}

async function logout() {
  await attempt(() => api('POST', '/api/logout'));
  state.user = null; state.licence = null;
  location.hash = '#/';
  render();
}

function passwordDialog() {
  const cur = h('input', { type: 'password', autocomplete: 'current-password' });
  const nw = h('input', { type: 'password', autocomplete: 'new-password' });
  const err = h('div', { class: 'error', role: 'alert' });
  const form = h('form', { onsubmit: async (ev) => {
    ev.preventDefault();
    try {
      await api('POST', '/api/password', { current: cur.value, new: nw.value });
      dlg.close(); toast('Password changed. Other devices are signed out.');
    } catch (e) { err.textContent = e.message; }
  } }, field('Current password', cur), field('New password', nw, 'At least 8 characters.'), err,
  h('button', { class: 'btn primary', type: 'submit' }, 'Change password'));
  const dlg = openDialog('Change password', form);
}

/* ---------- the installable app (phase 7) ---------- */
const pwa = { prompt: null };
const isStandalone = () => window.matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
const isIOS = () => /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);

if ('serviceWorker' in navigator) {
  // the service worker keeps only the app's own files (never questions or papers), so it opens fast and installs
  const hadController = !!navigator.serviceWorker.controller;
  let reloading = false;
  navigator.serviceWorker.addEventListener('controllerchange', () => {  // a new version: show it once
    if (hadController && !reloading) { reloading = true; location.reload(); }
  });
  window.addEventListener('load', () => { navigator.serviceWorker.register('/sw.js').catch(() => { /* works without it */ }); });
}
window.addEventListener('beforeinstallprompt', (e) => { e.preventDefault(); pwa.prompt = e; document.querySelectorAll('.install-btn').forEach((b) => { b.hidden = false; }); });
window.addEventListener('appinstalled', () => { pwa.prompt = null; document.querySelectorAll('.install-btn').forEach((b) => { b.hidden = true; }); });

async function installApp() {
  if (!pwa.prompt) return;
  pwa.prompt.prompt();
  const choice = await pwa.prompt.userChoice.catch(() => null);
  pwa.prompt = null;
  document.querySelectorAll('.install-btn').forEach((b) => { b.hidden = true; });
  if (choice && choice.outcome === 'accepted') toast('Qrafted is on your home screen.');
}

function installNode() {
  if (isStandalone()) return h('p', { class: 'small muted' }, 'You are using the installed app.');
  if (isIOS()) {
    return h('p', { class: 'small' }, 'On iPhone or iPad: tap Share, then "Add to Home Screen". Open Qrafted from the home screen to get reminders.');
  }
  return h('div', { class: 'stack', style: 'gap:.3rem' },
    h('button', { class: 'btn small install-btn', type: 'button', hidden: !pwa.prompt, onclick: installApp }, 'Install the app'),
    h('p', { class: 'small muted' }, pwa.prompt ? 'Adds Qrafted to your home screen, like an app.' : 'In Chrome, use the menu and "Install app" or "Add to Home screen".'));
}

const b64uToBytes = (s) => {
  const raw = atob((s + '==='.slice((s.length + 3) % 4)).replace(/-/g, '+').replace(/_/g, '/'));
  return Uint8Array.from(raw, (c) => c.charCodeAt(0));
};

// Web push on this device. Needs HTTPS (or localhost), and on iPhone the app installed to the home screen.
async function pushNode() {
  const box = h('div', { class: 'stack', style: 'gap:.3rem' });
  const supported = 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;
  if (!supported) {
    put(box, h('p', { class: 'small muted' }, isIOS() && !isStandalone()
      ? 'Install the app to your home screen first; iPhone only sends reminders to installed apps.'
      : 'This browser cannot show reminders as phone notifications. You still get them here and by e-mail.'));
    return box;
  }
  const key = await api('GET', '/api/push/key').catch(() => ({ enabled: false }));
  if (!key.enabled) { put(box, h('p', { class: 'small muted' }, 'Phone notifications are not set up on this server yet. Reminders still appear here and by e-mail.')); return box; }
  const reg = await navigator.serviceWorker.ready;
  async function paint() {
    const sub = await reg.pushManager.getSubscription();
    if (Notification.permission === 'denied') {
      put(box, h('p', { class: 'small' }, 'Notifications are blocked for Qrafted. Allow them in the browser\'s site settings, then come back here.'));
      return;
    }
    put(box, sub
      ? [h('p', { class: 'small' }, 'Reminders come to this device as notifications.'),
        h('button', { class: 'btn small', type: 'button', onclick: async () => {
          await api('POST', '/api/push/unsubscribe', { endpoint: sub.endpoint }).catch(() => null);
          await sub.unsubscribe(); paint();
        } }, 'Turn off on this device')]
      : [h('p', { class: 'small muted' }, 'Get exam reminders on this device even when Qrafted is closed.'),
        h('button', { class: 'btn small primary', type: 'button', onclick: async () => {
          try {
            if (await Notification.requestPermission() !== 'granted') return paint();
            const made = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64uToBytes(key.public_key) });
            await api('POST', '/api/push/subscribe', { subscription: made.toJSON() });
            toast('Notifications are on for this device.');
          } catch (e) { toast(e.message || 'Notifications could not be turned on.', true); }
          paint();
        } }, 'Turn on notifications')]);
  }
  await paint();
  return box;
}

function deviceList(list, onRevoke) {
  const when = (t) => new Date(t * 1000).toLocaleString('en-IN', { dateStyle: 'medium', timeStyle: 'short' });
  if (!list.length) return h('p', { class: 'small muted' }, 'No device is remembered.');
  return h('ul', { class: 'notes' }, list.map((d) => h('li', {},
    h('div', { class: 'row spread' }, h('strong', {}, d.name + (d.this_device ? ' (this one)' : '')),
      h('button', { class: 'btn small', type: 'button', onclick: () => onRevoke(d) }, 'Sign out')),
    h('div', { class: 'small muted' }, `Last used ${when(d.last_used_at)}, since ${when(d.created_at)}`))));
}

async function accountDialog() {
  const devBox = h('div');
  async function paintDevices() {
    const res = await attempt(() => api('GET', '/api/my/devices'));
    if (!res) return;
    put(devBox, deviceList(res.devices, async (d) => {
      if (!await attempt(() => api('DELETE', '/api/my/devices/' + d.id))) return;
      toast(d.this_device ? 'This device will ask for your password when today\'s sign-in ends.' : 'That device is signed out.');
      paintDevices();
    }));
  }
  const pushBox = h('div', {}, h('p', { class: 'small muted' }, 'Checking\u2026'));
  openDialog('Account', h('div', { class: 'stack' },
    h('section', { class: 'stack', style: 'gap:.4rem' }, h('h3', {}, 'App'), installNode()),
    h('section', { class: 'stack', style: 'gap:.4rem' }, h('h3', {}, 'Reminders on this device'), pushBox),
    h('section', { class: 'stack', style: 'gap:.4rem' }, h('h3', {}, 'Devices that stay signed in'),
      h('p', { class: 'small muted', style: 'margin:0' }, 'Devices where you ticked "Keep me signed in". Sign out any you do not recognise; a new password signs out all of them.'),
      devBox),
    h('section', { class: 'stack', style: 'gap:.4rem' }, h('h3', {}, 'Password'),
      h('div', {}, h('button', { class: 'btn small', type: 'button', onclick: passwordDialog }, 'Change password')))));
  paintDevices();
  pushNode().then((n) => put(pushBox, n)).catch(() => put(pushBox, h('p', { class: 'small muted' }, 'Notifications are not available here.')));
}

/* ---------- sign in ---------- */
// The institute comes from its own address (its subdomain), so only the username and password are asked.
// A password box with a show/hide eye and a Caps Lock warning. Used by both sign-in pages.
function passwordBox(input) {
  const caps = h('div', { class: 'caps-note', hidden: true }, 'Caps Lock is on');
  const eye = h('button', { type: 'button', class: 'pw-eye', 'aria-label': 'Show password', title: 'Show password' }, icon('eye'));
  eye.addEventListener('click', () => {
    const show = input.type === 'password';
    input.type = show ? 'text' : 'password';
    eye.classList.toggle('on', show);
    eye.setAttribute('aria-label', show ? 'Hide password' : 'Show password');
    input.focus();
  });
  const capsCheck = (ev) => { if (ev.getModifierState) caps.hidden = !ev.getModifierState('CapsLock'); };
  input.addEventListener('keydown', capsCheck); input.addEventListener('keyup', capsCheck);
  return h('div', {}, h('div', { class: 'pw-wrap' }, input, eye), caps);
}

function greeting() {
  const hr = Number(new Date().toLocaleString('en-IN', { hour: 'numeric', hour12: false, timeZone: 'Asia/Kolkata' }));
  return hr < 5 ? 'Up late?' : hr < 12 ? 'Good morning' : hr < 17 ? 'Good afternoon' : 'Good evening';
}

// The left side of the sign-in page: a paper that puts itself together from the banks, and a line that changes.
function loginStage() {
  const lines = ['A JEE Main paper in about 30 minutes, not an afternoon.', 'Every question checked by a teacher before it reaches a paper.',
    'Print it, or hold it as an online test the same day.', 'Results, ranks and each student\'s growth, all in one place.'];
  const line = h('p', { class: 'stage-line' }, lines[0]);
  let i = 0;
  const timer = setInterval(() => {
    if (!line.isConnected) return clearInterval(timer);
    i = (i + 1) % lines.length;
    line.classList.remove('in'); void line.offsetWidth; line.textContent = lines[i]; line.classList.add('in');
  }, 3800);
  const card = (subj, cls, text, n) => h('div', { class: 'stage-q ' + cls, style: `--n:${n}` },
    h('span', { class: 'stage-subj' }, subj), h('span', { class: 'stage-bar' }), h('span', { class: 'stage-bar short' }),
    h('span', { class: 'stage-txt' }, text));
  const paper = h('div', { class: 'stage-paper', 'aria-hidden': 'true' },
    h('div', { class: 'stage-head' }, h('span', {}, 'Test paper'), h('span', { class: 'stage-tick' }, icon('check'))),
    card('Physics', 'p', 'Q1  A block slides down…', 0),
    card('Chemistry', 'c', 'Q2  The pH of 0.01 M HCl…', 1),
    card('Maths', 'm', 'Q3  ∫ x eˣ dx = ?', 2),
    card('Biology', 'b', 'Q4  Which organelle…', 3));
  const chips = h('div', { class: 'stage-chips', 'aria-hidden': 'true' },
    ['π', 'Δ', '∫', 'H₂O', 'λ', '√2', 'ΣF'].map((t, k) => h('span', { style: `--k:${k};left:${6 + k * 13}%;top:${[8, 62, 24, 84, 40, 6, 70][k]}%` }, t)));
  return h('div', { class: 'login-art stage' }, chips, brandLogo('login-art-logo'),
    h('div', {}, h('h2', {}, state.institute ? state.institute.name : 'Build your papers'), line), paper);
}

function viewLogin() {
  const user = h('input', { type: 'text', autocomplete: 'username', required: true, autocapitalize: 'none', placeholder: 'Your username' });
  const pass = h('input', { type: 'password', autocomplete: 'current-password', required: true, placeholder: 'Your password' });
  const keep = h('input', { type: 'checkbox', checked: isStandalone() });  // the installed app usually stays signed in
  const err = h('div', { class: 'error', role: 'alert' });
  const lockedNote = state.locked ? h('div', { class: 'banner warn', role: 'alert', style: 'margin-bottom:1rem' }, state.locked) : null;
  const hello = h('h1', {}, greeting());
  const go = h('button', { class: 'btn primary', type: 'submit' }, h('span', {}, 'Sign in'), h('span', { class: 'go-arrow' }, '→'));
  user.addEventListener('input', () => {
    const n = user.value.trim();
    hello.textContent = n ? `${greeting()}, ${n.split(/[.@_\s]/)[0]}` : greeting();
  });
  const form = h('form', { class: 'card login', onsubmit: async (ev) => {
    ev.preventDefault();
    err.textContent = '';
    form.classList.remove('shake');
    go.disabled = true; go.classList.add('busy');
    try {
      takeSession(await api('POST', '/api/login', { username: user.value, password: pass.value, keep: keep.checked }));
      form.classList.add('welcome');
      await loadMeta();
      location.hash = '#/';
      render();
    } catch (e) {
      go.disabled = false; go.classList.remove('busy');
      if (e.code === 'locked') { state.locked = e.message; return viewLogin(); }
      err.textContent = e.message;
      void form.offsetWidth; form.classList.add('shake');
    }
  } }, hello,
  h('p', { class: 'muted' }, state.institute ? `Sign in to ${state.institute.name}.` : 'Use the account your institute admin created for you.'),
  lockedNote,
  field('Username', user), field('Password', passwordBox(pass)),
  h('label', { class: 'check', style: 'margin:.2rem 0 .8rem' }, keep, ' Keep me signed in on this device'),
  h('p', { class: 'hint', style: 'margin-top:-.5rem' }, 'Only on your own phone or computer. You stay signed in for up to 60 days of not using it.'),
  err, go,
  h('p', { class: 'hint login-foot' }, 'Students: take your online tests at ', h('a', { href: '/test' }, 'the test page'), '.'));
  mount(shell(h('div', { class: 'login-wrap' }, loginStage(), form)));
  user.focus();
}

/* ---------- router ---------- */
async function render() {
  if (!state.user) return viewLogin();
  const parts = location.hash.replace(/^#\/?/, '').split('/').filter(Boolean);
  try {
    if (parts[0] === 'paper') return await viewPaper(Number(parts[1]));
    if (parts[0] === 'exam') return await viewPaper(null, Number(parts[1]));
    if (parts[0] === 'printing') return await viewPrinting(parts[1]);
    if (parts[0] === 'admin' && state.user.admin) return await viewAdmin(parts[1] || 'banks', parts[2]);
    if (['students', 'student', 'marks'].includes(parts[0]) && (state.user.review || []).length) return await viewReview(parts[0], parts[1]);
    if (parts[0] === 'ws') return await viewWorkspace(Number(parts[1]), parts[2] || 'home', parts[3]);
    if (parts[0] === 'make') return await viewSection('make', parts[1] ? Number(parts[1]) : null, parts[2]);
    if (parts[0] === 'add') return await viewSection('add', parts[1] ? Number(parts[1]) : null, parts[2] === 'review' ? parts[3] : parts[2] === 'all' ? 'all' : null);
    if (parts[0] === 'papers') return await viewAllPapers(parts[1] ? Number(parts[1]) : null);
    if (parts[0] === 'banks') return await viewBanks();
    if (parts[0] === 'uploads') return await viewUploads();
    return viewHome();
  } catch (e) {
    if (e.code === 'locked') { state.user = null; state.locked = e.message; return viewLogin(); }
    if (e.status === 401) { state.user = null; return viewLogin(); }
    mount(shell(h('div', { class: 'card' }, h('h2', {}, 'This page could not load'), h('p', {}, e.message),
      h('a', { class: 'btn', href: '#/' }, 'Back to start'))));
  }
}
window.addEventListener('hashchange', render);

/* ---------- teacher home ---------- */
function examDay(e) {
  return e.days_left > 1 ? `in ${e.days_left} days` : e.days_left === 1 ? 'tomorrow' : e.days_left === 0 ? 'today' : `${-e.days_left} days ago`;
}

// When a subject paper is due (the exam's papers due date; the exam day when none was set).
function dueWhen(s) {
  const n = s.due_days_left == null ? s.days_left : s.due_days_left;
  return n > 1 ? `due in ${n} days` : n === 1 ? 'due tomorrow' : n === 0 ? 'due today' : `late, was due ${-n === 1 ? 'yesterday' : -n + ' days ago'}`;
}

function myExamsCard(sections) {
  if (!sections.length) return null;
  return h('div', { class: 'card stack', style: 'margin-top:1rem' }, h('h2', {}, 'Your exams'),
    h('ul', { class: 'exam-list' }, sections.map((s) => h('li', {},
      h('div', { class: 'grow' }, h('strong', {}, s.exam), h('span', { class: 'muted' }, ` ${s.subject}, ${s.batch}`),
        h('div', { class: 'small muted' }, `Exam ${shortDay(s.exam_date, { weekday: 'short' })} (${examDay(s)}), paper ${s.submitted ? 'in' : dueWhen(s)}, format ${s.template}${s.preset ? ' (' + s.preset + ')' : ''}`)),
      s.submitted ? chip('Submitted', 'final')
        : h('span', { class: 'row' }, chip(s.days_left < 0 ? 'Missed' : 'Not submitted', s.days_left <= 1 ? 'warn' : 'set_aside'),
          s.drafts ? chip(`${s.drafts} draft${s.drafts === 1 ? '' : 's'}`) : null,
          h('a', { class: 'btn small primary', href: `#/make/${s.workspace_id}/${s.id}` }, 'Make paper'))))),
    h('p', { class: 'hint' }, 'Make the paper for an exam here, then send it for review. The reviewer finalizes it.'));
}

// The start page. Teachers (mostly on phones): the next paper to make, what waits for them, their banks.
// Admins (mostly on laptops): this week's exams and who is late, what waits for review, quick actions, the banks.
const isExamAdminOnly = (u) => u.admin && !u.head;
// An exam admin sees only the banks of the exams they run; the head admin sees them all; a teacher sees theirs.
function homeBanks() {
  const u = state.user;
  if (isExamAdminOnly(u)) return state.workspaces.filter((w) => (u.exam_admin || []).includes(w.exam));
  return state.workspaces;
}

function nextPaperCard(sections) {
  const dueIn = (s) => (s.due_days_left == null ? s.days_left : s.due_days_left);
  const open = sections.filter((s) => !s.submitted && s.days_left >= 0).sort((a, b) => dueIn(a) - dueIn(b) || a.days_left - b.days_left);
  if (!open.length) return null;
  const [first, ...rest] = open;
  const make = (s) => `#/make/${s.workspace_id}/${s.id}`;
  return h('div', { class: 'card next-paper' },
    h('div', { class: 'eyebrow' }, 'Next paper to make'),
    h('h2', {}, `${first.exam}: ${first.subject}`),
    h('div', { class: 'muted' }, `${first.batch}, exam on ${shortDay(first.exam_date, { weekday: 'short' })}`),
    h('div', { class: 'row', style: 'margin-top:.4rem' },
      chip(dueWhen(first).replace(/^./, (c) => c.toUpperCase()), (first.due_days_left == null ? first.days_left : first.due_days_left) <= 2 ? 'warn' : 'set_aside'),
      first.drafts ? chip(`${first.drafts} draft${first.drafts === 1 ? '' : 's'} started`) : null),
    h('a', { class: 'btn primary big', href: make(first) }, first.drafts ? 'Continue the paper' : 'Make paper'),
    rest.length ? h('div', { class: 'more-exams' }, h('div', { class: 'small muted' }, `${rest.length} more exam${rest.length === 1 ? '' : 's'}`),
      h('ul', { class: 'plain-rows' }, rest.slice(0, 5).map((s) => h('li', {},
        h('a', { href: make(s) }, h('span', { class: 'grow' }, h('strong', {}, `${s.exam}: ${s.subject}`),
          h('span', { class: 'small muted' }, ` ${s.batch}, ${dueWhen(s)}`)), h('span', { class: 'go' }, '›')))))) : null);
}

// One row per thing waiting, linked to where it is done. Nothing is shown when nothing waits.
function waitingRows(banks) {
  const rows = [];
  banks.forEach((w) => {
    if (can(w, 'review_questions') && w.counts.pending) rows.push([`${w.counts.pending} new question${w.counts.pending === 1 ? '' : 's'} to review`, w.name, `#/ws/${w.id}/check`]);
    if (can(w, 'review_papers') && w.papers_review) rows.push([`${w.papers_review} paper${w.papers_review === 1 ? '' : 's'} to review`, w.name, `#/papers/${w.id}`]);
    if (can(w, 'questions') && w.counts.returned) rows.push([`${w.counts.returned} question${w.counts.returned === 1 ? '' : 's'} returned to you`, w.name, `#/ws/${w.id}/check/returned`]);
  });
  if (!rows.length) return null;
  return h('div', { class: 'card stack' }, h('h2', {}, 'Waiting for you'),
    h('ul', { class: 'plain-rows' }, rows.map(([what, where, href]) => h('li', {},
      h('a', { href }, h('span', { class: 'grow' }, h('strong', {}, what), h('span', { class: 'small muted' }, ' in ' + where)), h('span', { class: 'go' }, '›'))))));
}

function bankRows(banks, showExam) {
  return h('ul', { class: 'plain-rows' }, banks.map((w) => h('li', {},
    h('a', { href: '#/ws/' + w.id }, h('span', { class: 'grow' }, h('strong', {}, w.subject + (w.batch ? ', ' + w.batch : '')),
      showExam && w.exam ? h('span', { class: 'small muted' }, ' ' + (EXAM_SHORT[w.exam] || w.exam)) : null,
      h('div', { class: 'small muted' }, `${w.counts.total} questions, ${w.papers} papers`)),
    w.counts.pending && can(w, 'review_questions') ? chip(`${w.counts.pending} to review`, 'warn') : null,
    returnedIn([w]) ? chip(`${w.counts.returned} sent back to fix`, 'warn') : null,
    h('span', { class: 'go' }, '›')))));
}

// Banks split by exam into tabs (CET, Mains, Advanced, NEET...). The chosen tab is remembered for this visit.
function bankTabs(banks) {
  const order = Object.keys(EXAM_SHORT);
  const rank = (e) => (e ? (order.includes(e) ? order.indexOf(e) : order.length) : order.length + 1);  // "Other" last
  const exams = [...new Set(banks.map((w) => w.exam || ''))].sort((a, b) => rank(a) - rank(b));
  if (!banks.length) return h('div', { class: 'card empty' }, state.user.admin ? 'No banks yet. Make them under Banks.' : 'No banks yet.');
  if (!exams.includes(state.homeExam)) state.homeExam = exams[0];
  const box = h('div');
  const tabs = h('div', { class: 'seg', role: 'tablist' });
  const paint = () => {
    tabs.replaceChildren(...exams.map((e) => h('button', { type: 'button', class: 'seg-btn', role: 'tab', 'aria-pressed': String(e === state.homeExam),
      onclick: () => { state.homeExam = e; paint(); } }, e ? EXAM_SHORT[e] || e : 'Other', ' ', h('span', { class: 'small' }, '(' + banks.filter((w) => (w.exam || '') === e).length + ')'))));
    box.replaceChildren(bankRows(banks.filter((w) => (w.exam || '') === state.homeExam), false));
  };
  paint();
  return h('div', { class: 'stack' }, exams.length > 1 ? tabs : null, box);
}

function printingCard(exams) {
  if (!exams.length) return null;
  return h('div', { class: 'card stack' },
    h('div', { class: 'row spread' }, h('h2', {}, 'Printing'), h('a', { class: 'btn small primary', href: '#/printing' }, 'Open printing')),
    h('ul', { class: 'exam-list' }, exams.slice(0, 4).map((e) => h('li', {},
      h('div', { class: 'grow' }, h('strong', {}, e.name), h('span', { class: 'muted' }, ` ${e.batch}`),
        h('div', { class: 'small muted' }, `${shortDay(e.exam_date, { weekday: 'short' })} (${examDay(e)}), ${e.submitted} of ${e.total} subjects final`)),
      e.full_ready ? chip('Ready to print', 'final') : chip('Waiting', 'set_aside')))));
}

async function viewHome() {
  return state.user.admin ? adminHome() : teacherHome();
}

async function teacherHome() {
  const list = homeBanks();
  const mine = await api('GET', '/api/my/exams').catch(() => ({ sections: [] }));
  const printing = list.some((w) => can(w, 'print')) ? await api('GET', '/api/print/exams').catch(() => ({ exams: [] })) : { exams: [] };
  const showExam = new Set(list.map((w) => w.exam || '')).size > 1;
  const next = nextPaperCard(mine.sections);
  mount(shell(h('div', { class: 'home stack' },
    h('h1', {}, 'Hello, ' + (state.user.name || '').split(/\s+/)[0]),
    next || (list.some((w) => can(w, 'generate')) ? h('div', { class: 'card muted' }, 'No paper to make right now. New exams show up here when your admin schedules them.') : null),
    waitingRows(list),
    printingCard(printing.exams),
    h('div', { class: 'card stack' }, h('h2', {}, 'Your banks'),
      list.length ? bankRows(list, showExam)
        : h('p', { class: 'muted', style: 'margin:0' }, 'You have no permissions yet. Ask your admin to give you a subject and what you may do there.')))));
}

async function adminHome() {
  const u = state.user;
  const banks = homeBanks();
  const [sched, own] = await Promise.all([api('GET', '/api/print/exams').catch(() => ({ exams: [] })),
    api('GET', '/api/my/exams?own=1').catch(() => ({ sections: [] }))]);
  const mineExams = u.head ? null : new Set(u.exam_admin || []);
  const upcoming = sched.exams.filter((e) => e.days_left >= 0 && (!mineExams || mineExams.has(e.domain)));
  const week = upcoming.filter((e) => e.days_left <= 7);
  const notFinal = week.reduce((a, e) => a + (e.total - e.submitted), 0);
  const papersReview = banks.reduce((a, w) => a + (w.papers_review || 0), 0);
  const questionsReview = banks.reduce((a, w) => a + (w.counts.pending || 0), 0);
  const tile = (n, label, warn) => h('div', { class: 'tile' + (warn && n ? ' warn' : '') }, h('strong', {}, String(n)), h('span', {}, label));
  const late = (e) => e.sections.filter((s) => !s.submitted);
  const examRow = (e) => {
    const missing = late(e);
    const urgent = e.days_left <= 2;
    return h('tr', {},
      h('td', {}, h('a', { href: '#/admin/exams/' + e.id }, h('strong', {}, e.name)), h('div', { class: 'small muted' }, e.batch)),
      h('td', {}, e.exam_date, h('div', { class: 'small muted' }, examDay(e))),
      h('td', {}, chip(`${e.submitted} of ${e.total} final`, e.complete ? 'final' : urgent ? 'warn' : 'set_aside')),
      h('td', { class: 'small' }, missing.length ? missing.map((s) => h('div', { class: urgent ? 'late' : 'muted' },
        h('strong', {}, s.subject), ': ', (s.makers || []).length ? s.makers.join(', ') : 'no teacher given yet', s.drafts ? ' (draft started)' : ''))
        : h('span', { class: 'muted' }, 'All in')),
      h('td', { class: 'row', style: 'justify-content:flex-end' }, e.full_ready
        ? h('a', { class: 'btn small primary', href: `/print?exam=${e.id}&key=0`, target: '_blank', rel: 'noopener' }, 'Print')
        : h('a', { class: 'btn small', href: '#/admin/exams/' + e.id }, 'Open')));
  };
  const scope = u.head ? 'Head admin, all exams' : `${(u.exam_admin || []).map((e) => EXAM_SHORT[e] || e).join(', ')} admin`;
  mount(shell(h('div', { class: 'home stack' },
    h('div', {}, h('h1', {}, 'Hello, ' + (u.name || '').split(/\s+/)[0]), h('div', { class: 'muted' }, scope)),
    state.institute && state.institute.pyq_desk && u.head ? deskCard() : null,
    h('div', { class: 'tiles' }, tile(week.length, 'exams this week'), tile(notFinal, 'subjects not final yet', true),
      tile(papersReview, 'papers to review', true), tile(questionsReview, 'questions to review', true)),
    nextPaperCard(own.sections),
    h('div', { class: 'card stack' },
      h('div', { class: 'row spread' }, h('h2', {}, 'Upcoming exams'), h('a', { class: 'btn small', href: '#/admin/exams' }, 'All exams')),
      upcoming.length ? h('div', { class: 'table-wrap' }, h('table', { class: 'exam-table' },
        h('thead', {}, h('tr', {}, ['Exam', 'Date', 'Progress', 'Still to come', ''].map((t) => h('th', {}, t)))),
        h('tbody', {}, upcoming.slice(0, 10).map(examRow))))
        : h('p', { class: 'muted', style: 'margin:0' }, 'No exams scheduled. Schedule one so teachers know which papers to make.')),
    waitingRows(banks.map((w) => Object.assign({}, w, { perms: ['review_questions', 'review_papers'] })).filter((w) => w.counts.pending || w.papers_review)),
    h('div', { class: 'row quick' },
      h('a', { class: 'btn primary', href: '#/admin/exams/new' }, icon('calendar'), 'Schedule an exam'),
      h('a', { class: 'btn', href: '#/admin/people/new' }, icon('people'), 'Add a teacher'),
      h('button', { class: 'btn', type: 'button', onclick: () => uploadPicker(banks) }, icon('plus'), 'Upload questions')),
    h('div', { class: 'card stack' }, h('div', { class: 'row spread' }, h('h2', {}, 'Banks'),
      h('a', { class: 'btn small', href: '#/banks' }, 'All banks')), bankTabs(banks)))));
}

// "Upload questions" from the admin's home: pick the bank, then the Add questions page opens.
function uploadPicker(banks) {
  const usable = banks.filter((w) => can(w, 'questions'));
  if (usable.length === 1) { location.hash = `#/add/${usable[0].id}`; return; }
  const dlg = openDialog('Upload questions to which bank?', h('div', { class: 'stack' },
    usable.length ? h('ul', { class: 'plain-rows' }, usable.map((w) => h('li', {},
      h('a', { href: `#/add/${w.id}`, onclick: () => dlg.close() }, h('span', { class: 'grow' }, h('strong', {}, w.name)),
        h('span', { class: 'go' }, '›'))))) : h('p', { class: 'muted' }, 'No banks yet. Make them under Banks.')));
}

// Banks (admins' menu): every question bank they run, split by exam into tabs, as cards to open, with making a
// bank, the missing banks of an exam and removing an empty one on the same page.
const bankView = { exam: null };
async function viewBanks() {
  if (!state.user.admin) {
    mount(shell(h('h1', {}, 'Banks'), h('div', { class: 'card stack' }, bankTabs(homeBanks()))));
    return;
  }
  const d = await api('GET', '/api/admin/overview');
  const order = Object.keys(EXAM_SHORT);
  const rank = (e) => (e ? (order.includes(e) ? order.indexOf(e) : order.length) : order.length + 1);
  const exams = [...new Set(d.managed.concat(d.workspaces.map((w) => w.exam || '')))].sort((a, b) => rank(a) - rank(b));
  if (!exams.includes(bankView.exam)) bankView.exam = exams.find((e) => d.workspaces.some((w) => (w.exam || '') === e)) ?? exams[0];
  const subjectName = (id) => (d.subjects.find((x) => x.id === id) || {}).name;
  const missing = (ex) => (d.exam_subjects[ex] || []).filter((sid) => d.subjects.find((x) => x.id === sid && x.master)
    && !d.workspaces.some((w) => w.exam === ex && w.subject_id === sid));
  const sum = (f) => d.workspaces.reduce((a, w) => a + f(w), 0);
  const tile = (n, label, ico, warn) => h('div', { class: 'tile tile-ico' + (warn && n ? ' warn' : '') }, h('span', { class: 'tile-mark' }, icon(ico)),
    h('div', {}, h('strong', {}, String(n)), h('span', {}, label)));
  const scope = d.head ? '' : ` (${d.managed.map((e) => EXAM_SHORT[e] || e).join(', ')})`;
  const tabs = h('div', { class: 'seg', role: 'tablist', 'aria-label': 'Exam' });
  const area = h('div', { class: 'stack' });
  const paint = () => {
    put(tabs, exams.map((e) => {
      const n = d.workspaces.filter((w) => (w.exam || '') === e).length;
      return h('button', { type: 'button', class: 'seg-btn', role: 'tab', 'aria-selected': String(e === bankView.exam), 'aria-pressed': String(e === bankView.exam),
        onclick: () => { bankView.exam = e; paint(); } }, e ? EXAM_SHORT[e] || e : 'No exam yet', ' ', h('span', { class: 'small' }, `(${n})`));
    }));
    const ex = bankView.exam;
    const banks = d.workspaces.filter((w) => (w.exam || '') === ex);
    const gaps = ex ? missing(ex) : [];
    put(area,
      gaps.length ? h('div', { class: 'bank-gap' }, icon('plus'),
        h('div', { class: 'grow' }, h('strong', {}, `${EXAM_SHORT[ex] || ex} has no bank yet for ${gaps.map(subjectName).join(', ')}.`),
          h('div', { class: 'small muted' }, 'Make them in one go; you can give people permissions in them under People.')),
        h('button', { class: 'btn small primary', type: 'button', onclick: () => adminCall(() => api('POST', '/api/admin/workspaces/missing', { exam: ex }),
          `Banks made: ${gaps.map(subjectName).join(', ')}.`) }, 'Make them')) : null,
      !ex ? h('div', { class: 'bank-gap' }, h('div', { class: 'grow' }, h('strong', {}, 'These older banks have no exam.'),
        h('div', { class: 'small muted' }, 'Give each its exam so it shows under that exam\'s tab.'))) : null,
      h('div', { class: 'bankcards' }, banks.map((w) => bankCard(d, w)),
        ex ? h('button', { class: 'bankcard bank-new', type: 'button', onclick: () => newBankDialog(d, ex) },
          h('span', { class: 'bank-new-plus', 'aria-hidden': 'true' }, icon('plus')), h('strong', {}, 'New bank'),
          h('span', { class: 'small muted' }, `Another subject for ${EXAM_SHORT[ex] || ex}`)) : null));
  };
  paint();
  mount(shell(
    h('div', { class: 'page-head' }, h('h1', {}, 'Banks' + scope),
      h('p', { class: 'muted', style: 'margin:.2rem 0 0' }, 'A bank is one subject of one exam. Open one to add, review and make papers.')),
    h('div', { class: 'tiles', style: 'margin:1.2rem 0' },
      tile(d.workspaces.length, d.workspaces.length === 1 ? 'bank' : 'banks', 'layers'),
      tile(sum((w) => w.counts.total), 'questions', 'list'),
      tile(sum((w) => w.counts.pending), 'questions to review', 'check', true),
      tile(sum((w) => w.papers), 'papers made', 'paper')),
    h('div', { class: 'stack' }, exams.length > 1 ? tabs : null, area)));
}

// One bank as a card: its subject's mark, its numbers, who works in it, and Open.
function bankCard(d, w) {
  const people = w.people || [];
  const initials = (n) => (n || '?').split(/\s+/).filter(Boolean).slice(0, 2).map((x) => x[0].toUpperCase()).join('');
  const key = w.subject_key || (w.subject || '').toLowerCase();
  const fill = Math.min(100, Math.round((w.counts.total / 500) * 100));
  return h('div', { class: 'bankcard' },
    h('div', { class: 'bank-top' },
      h('span', { class: 'syl-subj-ico bank-ico', 'aria-hidden': 'true' }, icon(SUBJ_ICON[key] || (/math/.test(key) ? 'sigma' : 'book'))),
      h('div', { class: 'grow' }, h('a', { class: 'bank-name', href: '#/ws/' + w.id }, w.subject || w.name),
        h('div', { class: 'small muted' }, w.exam ? EXAM_SHORT[w.exam] || w.exam : 'No exam yet')),
      w.counts.pending ? chip(`${w.counts.pending} to review`, 'warn') : null,
      returnedIn([state.workspaces.find((x) => x.id === w.id) || w]) ? chip(`${w.counts.returned} sent back to fix`, 'warn') : null),
    h('div', { class: 'bank-nums' },
      h('div', {}, h('strong', {}, String(w.counts.total)), h('span', {}, 'questions')),
      h('div', {}, h('strong', {}, String(w.counts.starred || 0)), h('span', {}, 'starred')),
      h('div', {}, h('strong', {}, String(w.papers)), h('span', {}, 'papers'))),
    h('div', { class: 'bank-meter', title: `${w.counts.total} questions` }, h('span', { style: `width:${Math.max(fill, w.counts.total ? 3 : 0)}%` })),
    h('div', { class: 'bank-people' }, people.length
      ? [h('span', { class: 'faces' }, people.slice(0, 4).map((p) => h('span', { class: 'face', title: `${p.name}: ${p.perms.map((x) => PERM_SHORT[x]).join(', ')}` }, initials(p.name)))),
        h('span', { class: 'small muted' }, people.length === 1 ? people[0].name : `${people.length} people`)]
      : h('a', { class: 'small', href: '#/admin/people' }, 'Nobody yet: give permissions under People')),
    h('div', { class: 'row bank-actions' },
      h('a', { class: 'btn small primary', href: '#/ws/' + w.id }, 'Open'),
      !w.exam ? h('button', { class: 'btn small', type: 'button', onclick: () => setBankExamDialog(d, w) }, 'Set exam') : null,
      !w.counts.total && !w.papers ? h('button', { class: 'btn small danger', type: 'button', onclick: () => confirm('Remove the empty bank ' + w.name + '?')
        && adminCall(() => api('DELETE', '/api/admin/workspaces/' + w.id), 'Bank removed.') }, 'Remove') : null));
}

function newBankDialog(d, ex) {
  const exam = h('select', { required: true }, examOptions(d));
  exam.value = ex;
  const s = h('select', { required: true });
  const subjectName = (id) => (d.subjects.find((x) => x.id === id) || {}).name;
  const paintSubjects = () => {
    const ids = (d.exam_subjects[exam.value] || []).filter((sid) => !d.workspaces.some((w) => w.exam === exam.value && w.subject_id === sid));
    put(s, ids.length ? ids.map((id) => h('option', { value: id }, subjectName(id))) : h('option', { value: '' }, 'Every subject has a bank'));
  };
  exam.addEventListener('change', paintSubjects);
  paintSubjects();
  const dlg = openDialog('New bank', h('form', { class: 'stack', onsubmit: async (ev) => {
    ev.preventDefault();
    if (!s.value) return toast('Every subject of this exam already has a bank.', true);
    if (await adminCall(() => api('POST', '/api/admin/workspaces', { exam: exam.value, subject_id: Number(s.value) }), 'Bank made.')) dlg.close();
  } }, field('Exam', exam), field('Subject', s), h('button', { class: 'btn primary', type: 'submit' }, 'Make bank')));
}

/* ---------- a bank ---------- */
async function viewWorkspace(id, tab, extra) {
  const ws = state.workspaces.find((w) => w.id === id);
  if (!ws) {
    return mount(shell(h('div', { class: 'card' }, h('p', {}, 'You have no permission in that question bank.'), h('a', { class: 'btn', href: '#/' }, 'Back'))));
  }
  // Make a paper, Add questions and Papers are sections of their own; links from before still open them.
  const moved = { generate: `#/make/${id}${extra ? '/' + extra : ''}`, add: `#/add/${id}`, review: `#/add/${id}/review/${extra || ''}`, papers: `#/papers/${id}` };
  if (moved[tab]) return location.replace(moved[tab]);
  if (tab === 'bank' && extra === 'returned') return location.replace(`#/ws/${id}/check/returned`);
  const tabs = [['home', 'Bank home', true], ['bank', 'View bank', canView(ws)],
    ['check', 'Review questions', can(ws, 'review_questions') || can(ws, 'questions')],
    ['library', 'PYQ library', can(ws, 'generate') || can(ws, 'questions')]].filter((t) => t[2]);
  const body = h('div');
  const TAB_ICON = { home: 'home', bank: 'list', check: 'check', add: 'plus', library: 'book', generate: 'paper', papers: 'papers' };
  setSideSection(ws.name, 'Question bank', tabs.map(([key, label]) => ({ href: '#/ws/' + id + '/' + key, label, icon: TAB_ICON[key],
    current: key === tab, badge: key === 'check' ? (ws.counts.pending || 0) + returnedIn([ws]) : 0 })));
  const allowed = new Set(tabs.map((t) => t[0]));
  const home = !allowed.has(tab) || tab === 'home';
  mount(shell(
    h('div', { class: 'crumbs' }, h('a', { href: state.user.admin ? '#/banks' : '#/' }, 'Banks'), home ? null : [' › ', h('a', { href: '#/ws/' + id }, ws.name)]),
    home ? null : h('div', { class: 'row spread' }, h('h1', {}, ws.name),
      can(ws, 'questions') ? h('a', { class: 'btn small', href: `/api/ws/${id}/export`, download: '', title: 'Download this bank\'s questions (JSON, CSV and figures)' }, 'Export questions') : null),
    home ? null : h('div', { class: 'perm-line' }, h('span', { class: 'small muted' }, 'You may:'), (ws.perms || []).map((p) => chip(PERM_NAMES[p], 'tiny'))),
    body));
  const views = { home: tabHome, bank: tabBank, check: tabCheck, library: tabLibrary };
  await (allowed.has(tab) ? views[tab] : tabHome)(ws, body, extra);
}

/* ---------- Make a paper, Add questions, Papers: sections of their own, across the banks ---------- */
const LAST_BANK = 'qrafted.lastbank';
function lastBank(kind) { try { return (JSON.parse(localStorage.getItem(LAST_BANK)) || {})[kind] || null; } catch (e) { return null; } }
function rememberBank(kind, id) {
  try { const v = JSON.parse(localStorage.getItem(LAST_BANK)) || {}; v[kind] = id; localStorage.setItem(LAST_BANK, JSON.stringify(v)); } catch (e) { /* private mode */ }
}
const EXAM_ORDER = Object.keys(EXAM_SHORT).concat(['']);
// Banks grouped by exam, in the usual exam order: [[exam, [banks]], ...]
function banksByExam(banks) {
  const groups = new Map();
  banks.slice().sort((a, b) => EXAM_ORDER.indexOf(a.exam || '') - EXAM_ORDER.indexOf(b.exam || '') || a.name.localeCompare(b.name))
    .forEach((w) => { const k = w.exam || ''; if (!groups.has(k)) groups.set(k, []); groups.get(k).push(w); });
  return [...groups];
}
const examLabel = (e) => (e ? EXAM_SHORT[e] || e : 'No exam');
const subjectIcon = (w) => { const k = w.subject_key || (w.subject || '').toLowerCase(); return SUBJ_ICON[k] || (/math/.test(k) ? 'sigma' : 'book'); };

// A bank switch for the top of a section: one list, grouped by exam.
function bankSwitch(banks, current, go, allLabel) {
  const sel = h('select', { 'aria-label': 'Bank', onchange: (e) => go(e.target.value ? Number(e.target.value) : null) },
    allLabel ? h('option', { value: '' }, allLabel) : null,
    banksByExam(banks).map(([exam, ws]) => h('optgroup', { label: examLabel(exam) },
      ws.map((w) => h('option', { value: w.id }, `${w.subject}${w.batch ? ' (' + w.batch + ')' : ''}`)))));
  sel.value = current ? String(current) : '';
  return h('label', { class: 'bank-switch' }, h('span', { class: 'small muted' }, 'Bank'), sel);
}

function workLinks(at) {
  const banks = homeBanks();
  const toReview = banks.filter((w) => can(w, 'review_papers')).reduce((n, w) => n + (w.papers_review || 0), 0);
  return [banks.some((w) => can(w, 'generate')) ? navLink('#/make', 'Make a paper', 'paper', at('make')) : null,
    banks.length ? navLink('#/papers', 'Papers', 'papers', at('papers'), toReview) : null,
    banks.some((w) => can(w, 'questions')) ? navLink('#/add', 'Add questions', 'plus', at('add')) : null,
    banks.some((w) => can(w, 'questions')) ? navLink('#/uploads', 'Uploads', 'list', at('uploads')) : null];
}

const SECTIONS = {
  make: { title: 'Make a paper', perm: 'generate', ico: 'paper', ask: 'Which bank is the paper from?',
    none: 'You do not have the permission to make papers in any bank yet.',
    line: (w) => (w.counts.total ? `${plural(w.counts.total, 'question')}, ${plural(w.papers, 'paper')} made` : 'No questions yet'),
    view: (ws, body, extra) => tabGenerate(ws, body, extra) },
  add: { title: 'Add questions', perm: 'questions', ico: 'plus', ask: 'Which bank do the questions go to?',
    none: 'You do not have the permission to add questions to any bank yet.',
    line: (w) => `${plural(w.counts.total, 'question')}${w.counts.returned ? `, ${w.counts.returned} sent back to fix` : ''}`,
    view: (ws, body, extra) => (extra && extra !== 'all' ? tabReview(ws, body, extra) : tabAdd(ws, body, extra === 'all')) },
};

async function viewSection(kind, wsId, extra) {
  const sec = SECTIONS[kind];
  const banks = homeBanks().filter((w) => can(w, sec.perm));
  if (!wsId && banks.length === 1) return location.replace(`#/${kind}/${banks[0].id}`);
  const ws = wsId ? banks.find((w) => w.id === wsId) : null;
  if (wsId && !ws) {
    return mount(shell(h('h1', {}, sec.title), h('div', { class: 'card stack' }, h('p', { style: 'margin:0' }, `You may not do this in that bank.`),
      h('a', { class: 'btn', href: '#/' + kind }, 'Pick another bank'))));
  }
  if (!ws && kind === 'add' && banks.length) return addChooser(banks);
  if (!ws) {
    const last = lastBank(kind);
    return mount(shell(
      h('div', { class: 'page-head' }, h('h1', {}, sec.title)),
      banks.length ? h('div', { class: 'stack', style: 'gap:1.2rem' }, h('p', { class: 'muted', style: 'margin:0' }, sec.ask),
        banksByExam(banks).map(([exam, ws2]) => h('section', { class: 'stack', style: 'gap:.6rem' },
          h('h2', { class: 'pick-exam' }, examLabel(exam)),
          h('div', { class: 'pick-grid' }, ws2.map((w) => h('a', { class: 'pickcard' + (w.id === last ? ' last' : '') + (w.counts.total ? '' : ' bare'), href: `#/${kind}/${w.id}` },
            h('span', { class: 'syl-subj-ico bank-ico', 'aria-hidden': 'true' }, icon(subjectIcon(w))),
            h('span', { class: 'grow stack', style: 'gap:.1rem' }, h('strong', {}, w.subject + (w.batch ? ` (${w.batch})` : '')),
              h('span', { class: 'small muted' }, sec.line(w))),
            w.id === last ? chip('Last used', 'tiny') : h('span', { class: 'go', 'aria-hidden': 'true' }, '›')))))))
        : h('div', { class: 'card' }, h('p', { style: 'margin:0' }, sec.none))));
  }
  rememberBank(kind, ws.id);
  const body = h('div');
  mount(shell(
    h('div', { class: 'page-head section-head' }, h('h1', {}, sec.title),
      bankSwitch(banks, ws.id, (id) => { location.hash = `#/${kind}/${id}`; }),
      h('a', { class: 'btn small', href: '#/ws/' + ws.id }, 'Bank home')),
    body));
  await sec.view(ws, body, extra);
}

// Add questions starts with the exam, then the subject: one subject's bank, or all subjects at once (each question
// is sent to its own subject's bank).
const addPick = { exam: null };
function addChooser(banks) {
  const groups = banksByExam(banks);
  if (!groups.some(([e]) => e === addPick.exam)) {
    const last = banks.find((w) => w.id === lastBank('add'));
    addPick.exam = last ? last.exam || '' : groups[0][0];
  }
  const seg = h('div', { class: 'seg add-exams', role: 'tablist', 'aria-label': 'Exam' });
  const grid = h('div', { class: 'pick-grid' });
  const paint = () => {
    put(seg, groups.map(([exam, ws2]) => h('button', { type: 'button', class: 'seg-btn', role: 'tab', 'aria-selected': String(exam === addPick.exam),
      'aria-pressed': String(exam === addPick.exam), onclick: () => { addPick.exam = exam; paint(); } }, examLabel(exam), h('span', { class: 'seg-n' }, String(ws2.length)))));
    const ws2 = groups.find(([e]) => e === addPick.exam)[1];
    const shared = ws2.filter((w) => !w.batch);
    put(grid,
      shared.length > 1 ? h('a', { class: 'pickcard add-all', href: `#/add/${shared[0].id}/all` },
        h('span', { class: 'syl-subj-ico bank-ico', 'aria-hidden': 'true' }, icon('layers')),
        h('span', { class: 'grow stack', style: 'gap:.1rem' }, h('strong', {}, 'All subjects'),
          h('span', { class: 'small muted' }, `A full paper: each question goes to its ${shared.map((w) => w.subject).join(', ')} bank`)),
        h('span', { class: 'go', 'aria-hidden': 'true' }, '›')) : null,
      ws2.map((w) => h('a', { class: 'pickcard' + (w.counts.total ? '' : ' bare'), href: `#/add/${w.id}` },
        h('span', { class: 'syl-subj-ico bank-ico', 'aria-hidden': 'true' }, icon(subjectIcon(w))),
        h('span', { class: 'grow stack', style: 'gap:.1rem' }, h('strong', {}, w.subject + (w.batch ? ` (${w.batch})` : '')),
          h('span', { class: 'small muted' }, SECTIONS.add.line(w))),
        h('span', { class: 'go', 'aria-hidden': 'true' }, '›'))));
  };
  paint();
  mount(shell(h('div', { class: 'page-head' }, h('h1', {}, 'Add questions')),
    h('div', { class: 'add-steps' },
      h('section', { class: 'stack', style: 'gap:.5rem' }, h('h2', { class: 'add-step-h' }, h('span', { class: 'step-n' }, '1'), 'Which exam are the questions for?'), seg),
      h('section', { class: 'stack', style: 'gap:.5rem' }, h('h2', { class: 'add-step-h' }, h('span', { class: 'step-n' }, '2'), 'Which subject?'), grid))));
}

// Papers: every paper of the banks the person may open, with what waits for their review first.
const paperView = { show: 'all' };
async function viewAllPapers(wsId) {
  const banks = homeBanks();
  const byId = new Map(state.workspaces.map((w) => [w.id, w]));
  const data = await api('GET', '/api/papers' + (wsId ? '?ws=' + wsId : ''));
  const all = data.papers.filter((p) => byId.has(p.workspace_id));
  const waiting = (p) => p.status === 'draft' && p.review_state === 'pending' && p.can_review;
  const kinds = [['all', 'All', () => true], ['review', 'Waiting for your review', waiting],
    ['draft', 'Drafts', (p) => p.status === 'draft'], ['final', 'Final', (p) => p.status === 'final']];
  if (!kinds.some(([k]) => k === paperView.show)) paperView.show = 'all';
  const seg = h('div', { class: 'seg', role: 'tablist', 'aria-label': 'Which papers' });
  const list = h('div');
  const canMake = banks.some((w) => can(w, 'generate'));
  const paint = () => {
    put(seg, kinds.map(([k, label, f]) => {
      const n = all.filter(f).length;
      return h('button', { type: 'button', class: 'seg-btn', role: 'tab', 'aria-selected': String(k === paperView.show), 'aria-pressed': String(k === paperView.show),
        onclick: () => { paperView.show = k; paint(); } }, label, h('span', { class: 'seg-n' + (k === 'review' && n ? ' hot' : '') }, String(n)));
    }));
    const rows = all.filter(kinds.find(([k]) => k === paperView.show)[2]);
    put(list, rows.length ? h('div', { class: 'card', style: 'overflow-x:auto' }, h('table', { class: 'papers-table' },
      h('thead', {}, h('tr', {}, ['Paper', wsId ? null : 'Bank', 'Batches', 'State', 'Review', 'Questions', 'Made by', 'Made on', ''].filter(Boolean).map((t) => h('th', {}, t)))),
      h('tbody', {}, rows.map((p) => {
        const w = byId.get(p.workspace_id);
        const rv = REVIEW_STATE[p.review_state];
        return h('tr', { class: waiting(p) ? 'row-wait' : '' },
          h('td', {}, h('strong', {}, p.title), p.review_state === 'returned' && p.review_note ? h('div', { class: 'small muted' }, 'Note: ' + p.review_note) : null),
          wsId ? null : h('td', { class: 'small' }, h('a', { href: '#/ws/' + w.id }, w.name)),
          h('td', { class: 'small' }, p.batches || '-'), h('td', {}, chip(p.status === 'final' ? 'Final' : 'Draft', p.status)),
          h('td', {}, rv ? chip(rv[0], rv[1]) : h('span', { class: 'muted small' }, '-')),
          h('td', {}, p.questions), h('td', { class: 'small' }, p.made_by || ''), h('td', { class: 'small' }, fmtDate(p.created_at)),
          h('td', {}, h('a', { class: 'btn small' + (waiting(p) ? ' primary' : ''), href: '#/paper/' + p.id }, waiting(p) ? 'Review' : 'Open')));
      }))))
      : h('div', { class: 'card empty' }, paperView.show === 'review' ? 'Nothing waits for your review.'
        : all.length ? 'No papers here.' : canMake ? 'No papers yet. Use Make a paper to create the first one.' : 'No papers yet.'));
  };
  paint();
  mount(shell(
    h('div', { class: 'page-head section-head' }, h('h1', {}, 'Papers'),
      banks.length > 1 ? bankSwitch(banks, wsId, (id) => { location.hash = id ? '#/papers/' + id : '#/papers'; }, 'All banks') : null,
      canMake ? h('a', { class: 'btn small primary', href: wsId && can(byId.get(wsId) || {}, 'generate') ? '#/make/' + wsId : '#/make' }, icon('plus'), 'Make a paper') : null),
    seg, h('div', { style: 'height:1rem' }), list));
}

// Bank home: what the bank is and who works on it, what waits (first), how well stocked it is, its next exam and
// this week's work on it. The questions themselves load only on "View bank".
const plural = (n, one, many) => `${n} ${n === 1 ? one : (many || one + 's')}`;
const initialsOf = (n) => (n || '?').split(/\s+/).filter(Boolean).slice(0, 2).map((x) => x[0].toUpperCase()).join('');
const STAGES = [['none', 'Not started'], ['draft', 'Draft'], ['review', 'In review'], ['final', 'Final']];

async function tabHome(ws, body) {
  const qs = bankBatches(ws).length ? '?batches=' + bankBatches(ws).join(',') : '';
  const d = await api('GET', `/api/ws/${ws.id}/home${qs}`);
  const c = d.counts;
  const act = d.activity;
  body.append(h('div', { class: 'ws-home' }, bankHero(ws, d), bankTiles(ws, d),
    h('div', { class: 'bh-grid' },
      d.stock ? stockCard(ws, d) : null,
      h('div', { class: 'stack bh-side' }, nextExamCard(ws, d.next_exam), activityCard(ws, act, c)))));
}

function bankHero(ws, d) {
  const key = ws.subject_key || (ws.subject || '').toLowerCase();
  const people = ws.people || [];
  const stat = (n, label, warn) => h('div', { class: 'bh-stat' + (warn ? ' warn' : '') }, h('strong', {}, String(n)), h('span', {}, label));
  const waiting = d.counts.pending + (can(ws, 'review_papers') ? d.activity.papers_review : 0);
  const names = people.slice(0, 2).map((p) => p.name);
  const who = !people.length ? 'Nobody has permissions on this bank yet'
    : `${names.join(people.length === 2 ? ' and ' : ', ')}${people.length > 2 ? ` and ${people.length - 2} more` : ''} work${people.length === 1 ? 's' : ''} on this bank`;
  return h('section', { class: 'batch-hero bank-hero' },
    h('div', { class: 'bh-main' },
      h('span', { class: 'bh-mark', 'aria-hidden': 'true' }, icon(SUBJ_ICON[key] || (/math/.test(key) ? 'sigma' : 'book'))),
      h('div', { class: 'stack grow', style: 'gap:.45rem' },
        h('h1', { style: 'margin:0' }, ws.name),
        h('div', { class: 'row', style: 'gap:.35rem;flex-wrap:wrap' }, chip(ws.exam ? EXAM_SHORT[ws.exam] || ws.exam : 'No exam yet', 'tiny'),
          chip(ws.subject, 'tiny'), ws.batch ? chip(ws.batch, 'tiny') : null),
        h('div', { class: 'row bh-people' },
          people.length ? h('span', { class: 'faces' }, people.slice(0, 5).map((p) => h('span', { class: 'face',
            title: `${p.name}: ${p.perms.map((x) => PERM_SHORT[x] || x).join(', ')}` }, initialsOf(p.name)))) : null,
          h('span', { class: 'small muted' }, who)),
        h('div', { class: 'perm-line', style: 'margin:0' }, h('span', { class: 'small muted' }, 'You may:'), (ws.perms || []).map((p) => chip(PERM_NAMES[p], 'tiny')))),
      can(ws, 'questions') ? h('a', { class: 'btn small bh-export', href: `/api/ws/${ws.id}/export`, download: '', title: 'Download this bank\'s questions (JSON, CSV and figures)' }, 'Export questions') : null),
    h('div', { class: 'bh-stats' },
      stat(d.counts.total, d.counts.total === 1 ? 'question' : 'questions'),
      d.stock ? stat(d.stock.totals.fresh, 'still fresh') : null,
      stat(ws.papers, ws.papers === 1 ? 'paper made' : 'papers made'),
      stat(waiting, 'waiting for review', waiting > 0)));
}

// The bank's tiles, with what waits on someone first.
function bankTiles(ws, d) {
  const c = d.counts;
  const ne = d.next_exam;
  const tiles = [
    can(ws, 'generate') && { href: `#/make/${ws.id}`, ico: 'paper', title: 'Make a paper',
      sub: ne && ne.stage !== 'final' ? `Next: ${ne.name}, ${dueWhen(ne)}` : 'For one or more batches', main: true },
    can(ws, 'review_questions') && { href: `#/ws/${ws.id}/check`, ico: 'check', title: 'Review questions', n: c.pending,
      sub: c.pending ? `${plural(c.pending, 'question')} waiting` : 'Nothing waiting', wait: c.pending },
    can(ws, 'questions') && c.returned && { href: `#/ws/${ws.id}/check/returned`, ico: 'undo', title: 'Sent back to fix', n: c.returned,
      sub: `${plural(c.returned, 'question')} to correct`, wait: c.returned },
    can(ws, 'questions') && { href: `#/add/${ws.id}`, ico: 'plus', title: 'Add questions',
      sub: d.stock && d.stock.thin_count ? `${plural(d.stock.thin_count, 'topic')} running thin` : 'Camera, PDF, Word or typed' },
    canView(ws) && { href: `#/ws/${ws.id}/bank`, ico: 'list', title: 'View bank', n: c.approved,
      sub: `${c.starred} starred` },
    { href: `#/papers/${ws.id}`, ico: 'papers', title: can(ws, 'review_papers') ? 'Papers and reviews' : 'Papers',
      n: can(ws, 'review_papers') && d.activity.papers_review ? d.activity.papers_review : ws.papers,
      sub: can(ws, 'review_papers') && d.activity.papers_review ? `${plural(d.activity.papers_review, 'paper')} waiting for review` : `${ws.papers} made`,
      wait: can(ws, 'review_papers') ? d.activity.papers_review : 0 },
  ].filter(Boolean);
  // what waits goes first, most waiting first; the rest keep their order
  const order = tiles.map((t, i) => [t, i]).sort((a, b) => ((b[0].wait || 0) > 0) - ((a[0].wait || 0) > 0) || (b[0].wait || 0) - (a[0].wait || 0) || a[1] - b[1]).map((x) => x[0]);
  return h('div', { class: 'bank-tiles' }, order.map((t) => h('a', { class: 'btile' + (t.wait ? ' waiting' : '') + (t.main && !order.some((x) => x.wait) ? ' main' : ''), href: t.href },
    h('span', { class: 'tile-mark' }, icon(t.ico)),
    h('span', { class: 'btile-text' }, h('strong', {}, t.title), h('span', {}, t.sub)),
    t.n != null && t.n !== '' ? h('span', { class: 'btile-n' + (t.wait ? ' hot' : '') }, String(t.n)) : null)));
}

// Questions by type and difficulty (light to dark: easy to hard), how many are still fresh, and the thin topics.
function stockCard(ws, d) {
  const st = d.stock;
  const order = Object.keys(SECTION_TYPE).concat(Object.keys(st.types).filter((k) => !(k in SECTION_TYPE)));
  const rows = order.filter((k) => st.types[k]).map((k) => [k, st.types[k]]);
  const usable = (t) => t.levels['1'] + t.levels['2'] + t.levels['3'];
  const max = Math.max(1, ...rows.map(([, t]) => usable(t)));
  const LV = [['1', 'Easy', 'cv1'], ['2', 'Medium', 'cv2'], ['3', 'Hard', 'cv3']];
  const tot = st.totals;
  const all = tot.fresh + tot.used + tot.set_aside;
  const pct = (n) => (all ? (n / all) * 100 : 0);
  const thinPart = h('div', { class: 'stack', style: 'gap:.5rem' },
    h('div', { class: 'row spread' }, h('h3', { class: 'st-h' }, 'Thin topics'),
      h('span', { class: 'small muted' }, st.thin_count ? `${st.thin_count} of ${st.topics} have fewer than ${d.thin}` : `All ${st.topics} have ${d.thin} or more`)),
    st.thin_topics.length ? h('ul', { class: 'thin-list' }, st.thin_topics.map((t) => h('li', {},
      h('span', { class: 'thin-n' + (t.questions ? '' : ' zero') }, String(t.questions)),
      h('span', { class: 'grow' }, h('span', {}, t.name), h('span', { class: 'small muted' }, ' ' + t.chapter)),
      can(ws, 'questions') ? h('a', { class: 'btn small', href: `#/add/${ws.id}` }, 'Add') : null)))
      : h('p', { class: 'small muted', style: 'margin:0' }, 'Every topic is stocked.'),
    st.thin_count > st.thin_topics.length && canView(ws) ? h('a', { class: 'small', href: `#/ws/${ws.id}/bank` }, `See all ${st.thin_count} on View bank`) : null);
  return h('section', { class: 'card stack stock-card' },
    h('div', { class: 'row spread' }, h('h2', { style: 'margin:0' }, 'How well stocked'),
      h('span', { class: 'small muted' }, `${plural(all, 'approved question')}`)),
    h('div', { class: 'stack', style: 'gap:.4rem' },
      h('div', { class: 'row spread small' }, h('span', {}, h('strong', {}, String(tot.fresh)), ' still fresh for your batches'),
        h('span', { class: 'muted' }, `${tot.used} used, ${tot.set_aside} set aside`)),
      h('div', { class: 'fresh-bar', role: 'img', 'aria-label': `${tot.fresh} fresh, ${tot.used} used, ${tot.set_aside} set aside` },
        all ? [['fresh', tot.fresh, 'cv3'], ['used', tot.used, 'cv2'], ['set aside', tot.set_aside, 'cv1']].filter((x) => x[1]).map(([label, n, cls]) =>
          h('span', { class: cls, style: `width:${pct(n)}%`, title: `${n} ${label}` })) : null)),
    rows.length ? h('div', { class: 'stack', style: 'gap:.55rem' },
      h('div', { class: 'row spread' }, h('h3', { class: 'st-h' }, 'By type and difficulty'),
        h('span', { class: 'lv-legend' }, LV.map(([, label, cls]) => h('span', {}, h('i', { class: cls }), label)))),
      h('div', { class: 'type-rows' }, rows.map(([k, t]) => h('div', { class: 'type-row' },
        h('span', { class: 'type-name' }, SECTION_TYPE[k] || k),
        h('span', { class: 'type-bar' }, h('span', { class: 'type-fill', style: `width:${(usable(t) / max) * 100}%` },
          LV.filter(([lv]) => t.levels[lv]).map(([lv, label, cls]) => h('span', { class: cls, style: `flex:${t.levels[lv]}`, title: `${SECTION_TYPE[k] || k}: ${t.levels[lv]} ${label.toLowerCase()}` })))),
        h('span', { class: 'type-n' }, String(usable(t)))))))
      : h('p', { class: 'muted small', style: 'margin:0' }, 'No approved questions yet.'),
    thinPart);
}

function nextExamCard(ws, ne) {
  if (!ne) {
    return can(ws, 'generate') ? h('section', { class: 'card stack next-exam' }, h('div', { class: 'eyebrow' }, 'Next exam'),
      h('p', { class: 'muted small', style: 'margin:0' }, 'No exam needs a paper from this bank right now.')) : null;
  }
  const stage = ne.stage === 'returned' || ne.stage === 'approved' ? 'review' : ne.stage;
  const at = STAGES.findIndex(([k]) => k === stage);
  const big = ne.days_left === 0 ? 'Today' : String(ne.days_left);
  const action = !can(ws, 'generate') || ne.stage === 'final' ? null
    : ne.stage === 'none' ? h('a', { class: 'btn primary', href: `#/make/${ws.id}/${ne.section_id}` }, 'Make it')
      : h('a', { class: 'btn', href: '#/paper/' + ne.paper_id }, ne.stage === 'returned' ? 'Fix the draft' : 'Open the draft');
  return h('section', { class: 'card stack next-exam' + (ne.due_days_left <= 1 && ne.stage !== 'final' ? ' soon' : '') },
    h('div', { class: 'eyebrow' }, 'Next exam'),
    h('div', { class: 'ne-top' },
      h('div', { class: 'ne-count' }, h('strong', {}, big), ne.days_left === 0 ? null : h('span', {}, ne.days_left === 1 ? 'day' : 'days')),
      h('div', { class: 'stack grow', style: 'gap:.15rem' }, h('strong', { class: 'ne-name' }, ne.name),
        h('span', { class: 'small muted' }, [ne.batch, shortDay(ne.exam_date, { weekday: 'short' })].filter(Boolean).join(', ')),
        h('span', { class: 'small' + (ne.due_days_left <= 1 && ne.stage !== 'final' ? ' warn-text' : ' muted') }, ne.stage === 'final' ? 'Paper is in' : 'Paper ' + dueWhen(ne)))),
    h('ol', { class: 'stages', 'aria-label': 'Paper state' }, STAGES.map(([k, label], i) => h('li', {
      class: (i < at ? 'done' : i === at ? 'now' : '') + (i === at && ne.stage === 'returned' ? ' back' : ''),
      'aria-current': i === at ? 'step' : null }, i === at && ne.stage === 'returned' ? 'Sent back' : i === at && ne.stage === 'approved' ? 'Approved' : label))),
    action ? h('div', { class: 'row' }, action) : null);
}

function activityCard(ws, act, c) {
  const when = (t) => new Date(t * 1000).toLocaleDateString('en-IN', { weekday: 'short', day: 'numeric', month: 'short' });
  const STATE = { pending: ['In review', 'warn'], returned: ['Sent back', 'warn'], approved: ['Approved', 'final'] };
  const items = [];
  act.added.forEach((a) => items.push(h('li', {}, h('span', { class: 'act-ico' }, icon('plus')),
    h('span', { class: 'grow' }, a.name ? [h('strong', {}, a.name), ` added ${plural(a.n, 'question')}`] : `${plural(a.n, 'question')} added (no name saved)`))));
  act.papers.forEach((p) => {
    const [label, tone] = p.status === 'final' ? ['Final', 'final'] : STATE[p.review_state] || ['Draft', ''];
    items.push(h('li', {}, h('span', { class: 'act-ico' }, icon('paper')),
      h('span', { class: 'grow' }, h('a', { href: '#/paper/' + p.id }, p.title), h('span', { class: 'small muted' }, ` ${p.by ? 'by ' + p.by + ', ' : ''}${when(p.created_at)}`)),
      chip(label, tone || 'tiny')));
  });
  if (c.returned) {
    items.push(h('li', {}, h('span', { class: 'act-ico warn' }, icon('undo')),
      h('span', { class: 'grow' }, `${plural(c.returned, 'question')} sent back for changes`),
      can(ws, 'questions') ? h('a', { class: 'btn small', href: `#/ws/${ws.id}/check/returned` }, 'See them') : null));
  }
  const sums = [`${plural(act.added_total, 'question')} added`, `${plural(act.papers_total, 'paper')} made`];
  return h('section', { class: 'card stack activity' },
    h('div', { class: 'row spread' }, h('h2', { style: 'margin:0' }, 'This week'), h('span', { class: 'small muted' }, sums.join(', '))),
    items.length ? h('ul', { class: 'act-list' }, items) : h('p', { class: 'muted small', style: 'margin:0' }, 'Nothing happened in this bank in the last 7 days.'),
    h('div', { class: 'row' }, h('button', { class: 'btn small', type: 'button', onclick: notesDialog }, 'See all reminders')));
}

function statCell(t) {
  if (!t) return h('td', { class: 'muted' }, '-');
  return h('td', {}, h('span', { class: 'n fresh', title: 'Fresh' }, t.fresh), ' ',
    h('span', { class: 'n used', title: 'Used' }, t.used), ' ', h('span', { class: 'n set_aside', title: 'Set aside' }, t.set_aside));
}

async function tabBank(ws, body, extra) {
  const batchQs = () => (bankBatches(ws).length ? '?batches=' + bankBatches(ws).join(',') : '');
  let stats = await api('GET', `/api/ws/${ws.id}/stats${batchQs()}`);
  const filters = { topic: '', qtype: '', difficulty: '', q: '',
    source: '', source_ref: '', status: '', starred: '', nature: '', figure: '', solution: '', topic_how: '', difficulty_how: '',
    used_min: '', used_max: '', added_by: '', added_from: '', added_to: '', multi_topic: '', material: '', level: '', error_bank: '' };
  const list = h('div');
  const more = h('button', { class: 'btn', type: 'button', hidden: true }, 'Show more');
  const count = h('span', { class: 'muted' });
  let offset = 0;
  let lastGroup = null; // the paragraph card that the next paragraph question joins
  // Ticked questions, kept across "Show more" and filter changes until deleted or cleared.
  const picked = new Set();
  const canDelete = can(ws, 'questions');
  const pickInfo = h('span', { class: 'small muted' });
  const delBtn = h('button', { class: 'btn small danger', type: 'button', disabled: true, onclick: () => deleteSelected() }, 'Delete selected');
  const boxes = new Map(); // question id -> its checkbox on screen
  function paintPicked() {
    pickInfo.textContent = picked.size ? `${picked.size} selected` : 'None selected';
    delBtn.disabled = !picked.size;
    delBtn.textContent = picked.size ? `Delete ${picked.size} selected` : 'Delete selected';
    boxes.forEach((box, id) => { box.checked = picked.has(id); });
  }
  const sel4 = { has: (id) => picked.has(id), set: (id, on, box) => { if (on) picked.add(id); else picked.delete(id); if (box) boxes.set(id, box); paintPicked(); },
    register: (id, box) => { boxes.set(id, box); box.checked = picked.has(id); } };
  async function selectAll() {
    const qs = new URLSearchParams({ ids_only: 1 });
    Object.entries(filters).forEach(([k, v]) => { if (v) qs.set(k, v); });
    if (bankBatches(ws).length) qs.set('batches', bankBatches(ws).join(','));
    const res = await attempt(() => api('GET', `/api/ws/${ws.id}/questions?${qs}`));
    if (!res) return;
    res.ids.forEach((id) => picked.add(id));
    paintPicked();
    toast(`${res.ids.length} question${res.ids.length === 1 ? '' : 's'} selected.`);
  }
  async function deleteSelected() {
    const ids = [...picked];
    const check = await attempt(() => api('POST', `/api/ws/${ws.id}/questions/delete`, { ids, check: true }));
    if (!check) return;
    const drafts = h('input', { type: 'checkbox' });
    const err = h('div', { class: 'error', role: 'alert' });
    const lines = [h('p', {}, h('strong', {}, `Delete ${check.selected} question${check.selected === 1 ? '' : 's'}?`), ' This cannot be undone.')];
    if (check.in_drafts) {
      lines.push(h('p', { class: 'small' }, `${check.in_drafts} of them ${check.in_drafts === 1 ? 'is' : 'are'} in ${check.draft_papers} draft paper${check.draft_papers === 1 ? '' : 's'}.`),
        h('label', { class: 'row', style: 'gap:.4rem' }, drafts, `Also delete ${check.draft_papers === 1 ? 'that draft paper' : `those ${check.draft_papers} draft papers`}`));
    }
    if (check.in_final) {
      lines.push(h('p', { class: 'small muted' }, `${check.in_final} ${check.in_final === 1 ? 'is' : 'are'} in a finalized paper, so ${check.in_final === 1 ? 'it stays' : 'they stay'} in the bank. Finalized papers are kept in the history.`));
    }
    const go = h('button', { class: 'btn danger', type: 'button' }, 'Delete');
    const paint = () => {
      const n = check.deletable + (drafts.checked ? check.in_drafts : 0);
      go.textContent = n ? `Delete ${n} question${n === 1 ? '' : 's'}` : 'Nothing to delete';
      go.disabled = !n;
    };
    drafts.addEventListener('change', paint);
    paint();
    const dlg = openDialog('Delete selected questions', h('div', { class: 'stack' }, lines, err,
      h('div', { class: 'row' }, go, h('button', { class: 'btn', type: 'button', onclick: () => dlg.close() }, 'Cancel'))));
    go.onclick = async () => {
      go.disabled = true;
      try {
        const res = await api('POST', `/api/ws/${ws.id}/questions/delete`, { ids, with_drafts: drafts.checked });
        dlg.close();
        picked.clear();
        paintPicked();
        const kept = res.selected - res.deleted;
        toast(`${res.deleted} deleted` + (res.papers_deleted ? `, with ${res.papers_deleted} draft paper${res.papers_deleted === 1 ? '' : 's'}` : '')
          + (kept ? `. ${kept} kept because ${kept === 1 ? "it's" : "they're"} in papers.` : '.'));
        await refreshWorkspaces(); await reloadStats(); await load(true);
      } catch (e) { err.textContent = e.message; go.disabled = false; }
    };
  }

  let asked = 0;  // a newer filter wins over an older answer that arrives late
  async function load(reset) {
    const mineNo = ++asked;
    const qs = new URLSearchParams({ limit: 30, offset: reset ? 0 : offset });
    Object.entries(filters).forEach(([k, v]) => { if (v) qs.set(k, v); });
    if (bankBatches(ws).length) qs.set('batches', bankBatches(ws).join(','));
    const data = await attempt(() => api('GET', `/api/ws/${ws.id}/questions?${qs}`));
    if (!data || mineNo !== asked) return;
    if (reset) { offset = 0; lastGroup = null; list.replaceChildren(); boxes.clear(); }
    if (data.filters && data.filters.people) fillPeople(data.filters.people);
    data.questions.forEach((q) => {
      const card = questionCard(ws, q, () => load(true), canDelete ? sel4 : null);
      if (!q.passage_id) {
        lastGroup = null; list.append(card);
        return;
      }
      if (!lastGroup || lastGroup.id !== q.passage_id) {
        lastGroup = passageCard(ws, q, () => load(true)); list.append(lastGroup.el);
      }
      lastGroup.add(card);
    });
    offset += data.questions.length;
    more.hidden = offset >= data.total;
    count.textContent = data.total + (data.total === 1 ? ' question' : ' questions');
    if (!data.total) list.replaceChildren(h('div', { class: 'card empty' }, 'No questions match. Add some on the "Add questions" tab.'));
  }
  more.onclick = () => load(false);

  const statsBox = h('div');
  function paintStats() {
    statsBox.replaceChildren(
      h('div', { class: 'legend', style: 'margin:.7rem 0 .8rem' },
        h('span', {}, h('span', { class: 'n fresh' }, 'n'), ' fresh: can be picked'),
        h('span', {}, h('span', { class: 'n used' }, 'n'), ' used: in a finished paper this round'),
        h('span', {}, h('span', { class: 'n set_aside' }, 'n'), ' set aside: replaced in a paper'),
        h('span', { class: 'small muted' }, bankBatches(ws).length ? 'For the batches chosen below.' : 'Choose batches below to see what they have used.')),
      stats.topics.length ? h('div', { style: 'overflow-x:auto' }, h('table', {},
        h('thead', {}, h('tr', {}, ['Topic'].concat(usedTypes.map((k) => SECTION_TYPE[k])).map((t) => h('th', {}, t)))),
        h('tbody', {}, stats.topics.map((t) => h('tr', {}, h('td', {}, t.topic), usedTypes.map((k) => statCell(t.types[k])))))))
        : h('p', { class: 'muted' }, 'No approved questions yet.'));
  }
  let usedTypes = [];
  const computeTypes = () => {
    const seen = new Set();
    stats.topics.forEach((t) => Object.keys(t.types).forEach((k) => seen.add(k)));
    usedTypes = Object.keys(SECTION_TYPE).filter((k) => seen.has(k));
    if (!usedTypes.length) usedTypes = ['mcq_single', 'numerical'];
  };
  computeTypes();
  paintStats();
  async function reloadStats() {
    stats = await api('GET', `/api/ws/${ws.id}/stats${batchQs()}`);
    computeTypes(); paintStats();
  }

  async function tagAll() {
    const start = tagBtn.textContent;
    tagBtn.disabled = true;
    tagBtn.textContent = 'Setting difficulties\u2026';
    let tagged = 0;
    try {
      for (let round = 0; round < 40; round += 1) {
        const res = await api('POST', `/api/ws/${ws.id}/tag-difficulty`, { limit: 20 });
        tagged += res.tagged;
        if (!res.remaining || !res.tagged) break;
      }
      toast(tagged ? `Difficulty set for ${tagged} question${tagged === 1 ? '' : 's'}.` : 'Every question already has a difficulty.');
    } catch (e) { toast(e.message, true); }
    tagBtn.disabled = false;
    tagBtn.textContent = start;
    await reloadStats();
    await refreshWorkspaces();
    await load(true);
  }

  const tagBtn = h('button', { class: 'btn small', type: 'button', onclick: tagAll, hidden: !can(ws, 'questions'),
    disabled: !(stats.ai && stats.ai.enabled),
    title: stats.ai && stats.ai.enabled ? 'Ask AI to tag the questions it has not tagged yet'
      : 'AI tagging is not switched on for this site yet' },
  'Fill missing difficulties' + (stats.untagged ? ` (${stats.untagged})` : ''));
  const aiNote = stats.ai && stats.ai.enabled ? null
    : h('span', { class: 'small muted' }, 'AI tagging is not switched on for this site yet.');

  const sel = (key, options, label) => h('select', { 'aria-label': label || key, value: filters[key], onchange: (e) => { filters[key] = e.target.value; load(true); } },
    options.map(([v, l]) => h('option', { value: v }, l)));
  const input = (key, attrs, label) => h('input', Object.assign({ 'aria-label': label, value: filters[key],
    onchange: (e) => { filters[key] = e.target.value.trim(); load(true); } }, attrs));
  const people = h('select', { 'aria-label': 'Added by', onchange: (e) => { filters.added_by = e.target.value; load(true); } }, h('option', { value: '' }, 'Anyone'));
  function fillPeople(list) {
    if (people.options.length > 1) return;
    list.forEach((p) => people.append(h('option', { value: p.id }, p.name)));
  }
  const materialFilter = h('select', { 'aria-label': 'Material', onchange: (e) => { filters.material = e.target.value; load(true); } },
    h('option', { value: '' }, 'Any material'));
  materialNames(ws).then((names) => {
    names.filter((m) => m.count).forEach((m) => materialFilter.append(h('option', { value: m.name }, `${m.name} (${m.count})`)));
    materialFilter.append(h('option', { value: '-' }, 'No material given'));
  });
  const topicFilter = h('select', { 'aria-label': 'topic', onchange: (e) => { filters.topic = e.target.value; load(true); } },
    h('option', { value: '' }, 'All topics'), topicOptions(ws));

  let timer;
  const search = h('input', { type: 'search', placeholder: 'Search question text', 'aria-label': 'Search',
    oninput: (e) => { clearTimeout(timer); timer = setTimeout(() => { filters.q = e.target.value; load(true); }, 250); } });

  // Basic filters always show; the advanced ones open from the button at the end.
  const advanced = h('div', { class: 'card adv-filters', hidden: true },
    h('div', { class: 'filter-grid' },
      field('State for the batches', h('div', { class: 'stack', style: 'gap:.4rem' },
        batchPicker(ws, bankBatches(ws), (ids) => { state.bankBatches[ws.id] = ids; reloadStats(); load(true); }, { label: 'Batches for the state' }),
        sel('status', [['', 'Any state'], ['fresh', 'Fresh'], ['used', 'Used'], ['set_aside', 'Set aside']], 'State'))),
      field('Source', sel('source', [['', 'Any source'], ['new', 'Own questions'], ['pyq', 'Past-year papers (PYQ)']], 'Source')),
      field('PYQ year or paper', input('source_ref', { type: 'search', placeholder: 'e.g. 2023 or Jan shift 1' }, 'PYQ reference')),
      field('Starred', sel('starred', [['', 'Any'], ['1', 'Starred only'], ['0', 'Not starred']], 'Starred')),
      field('Single correct kind', sel('nature', Object.entries(NATURE).map(([k, l]) => [k, k ? l : 'Any']), 'Kind')),
      field('Figure', sel('figure', [['', 'Any'], ['1', 'With a figure'], ['0', 'Without a figure']], 'Figure')),
      field('Solution', sel('solution', [['', 'Any'], ['1', 'With a solution'], ['0', 'Without a solution']], 'Solution')),
      field('Several topics', sel('multi_topic', [['', 'Any'], ['1', 'Only questions with several topics']], 'Several topics')),
      field('Exercise level', sel('level', [['', 'Any level']].concat(EX_LEVELS), 'Exercise level')),
      field('Error bank', sel('error_bank', [['', 'Any'], ['1', 'Only the error bank'], ['0', 'Not in the error bank']], 'Error bank')),
      field('Times used (min, max)', h('div', { class: 'row' }, input('used_min', { type: 'number', min: 0, style: 'width:5rem' }, 'Used at least'),
        input('used_max', { type: 'number', min: 0, style: 'width:5rem' }, 'Used at most'))),
      field('Added by', people),
      field('Added between', h('div', { class: 'row' }, input('added_from', { type: 'date' }, 'Added from'), input('added_to', { type: 'date' }, 'Added until')))),
    h('button', { class: 'btn small', type: 'button', onclick: () => {
      Object.keys(filters).forEach((k) => { if (!['topic', 'qtype', 'difficulty', 'review', 'q', 'material'].includes(k)) filters[k] = ''; });
      advanced.querySelectorAll('select, input[type=search], input[type=number], input[type=date]').forEach((el) => { el.value = ''; });
      load(true);
    } }, 'Clear advanced filters'));
  const advBtn = h('button', { class: 'btn small', type: 'button', 'aria-expanded': 'false', onclick: () => {
    advanced.hidden = !advanced.hidden; advBtn.setAttribute('aria-expanded', String(!advanced.hidden));
    advBtn.textContent = advanced.hidden ? 'Advanced filters ▾' : 'Hide advanced filters ▴';
  } }, 'Advanced filters ▾');

  const wc = ws.counts || {};
  const tile = (n, label, tone, onclick) => h(onclick ? 'button' : 'div', Object.assign({ class: 'vb-tile ' + (tone || '') }, onclick ? { type: 'button', onclick } : {}),
    h('span', { class: 'vb-num' }, String(n)), h('span', { class: 'vb-label' }, label));
  addTo(body,
    h('div', { class: 'vb-tiles' },
      tile(wc.approved || 0, 'approved questions', 'good', () => load(true)),
      can(ws, 'review_questions') || can(ws, 'questions') ? tile(wc.pending || 0, 'waiting in Review', wc.pending ? 'warn' : '',
        () => { location.hash = `#/ws/${ws.id}/check`; }) : null,
      tile(wc.starred || 0, 'starred', '', () => { filters.starred = '1'; load(true); })),
    h('details', { class: 'card vb-health' },
      h('summary', {}, h('strong', {}, 'Bank health by topic'), h('span', { class: 'small muted' }, ' fresh, used and set aside, per topic and type')),
      statsBox),
    h('div', { class: 'row spread vb-filters' },
      h('div', { class: 'row' },
        topicFilter,
        sel('qtype', [['', 'All types']].concat(Object.entries(QTYPE), [['comprehension', 'Paragraph questions']]), 'Type'),
        sel('difficulty', [['', 'Any level']].concat(Object.entries(LEVEL)), 'Difficulty'),
        materialFilter,
        advBtn),
      h('div', { class: 'row', style: 'margin-left:auto' }, aiNote, tagBtn)),
    advanced,
    h('div', { class: 'row vb-search', style: 'margin:.8rem 0' }, h('div', { class: 'grow' }, search), h('span', { class: 'chip' }, count)),
    canDelete ? h('div', { class: 'row select-bar' },
      h('button', { class: 'btn small', type: 'button', onclick: selectAll, title: 'Every question the filters show, not only this page' }, 'Select all'),
      h('button', { class: 'btn small', type: 'button', onclick: () => { picked.clear(); paintPicked(); } }, 'Select none'),
      pickInfo, h('span', { class: 'grow' }), delBtn) : null,
    list, h('div', { style: 'margin-top:1rem' }, more));
  paintPicked();
  await load(true);
}

// The answer part of a question: options (with the correct ones marked), or the answer line.
function answerBlock(q) {
  const letters = new Set(String(q.answer || '').split(','));
  if (NO_OPTIONS.includes(q.qtype)) {
    return h('div', { class: 'answer-line' }, (q.qtype === 'subjective' ? 'Model answer: ' : 'Answer: ') + (q.answer || '(none given)'));
  }
  return h('ul', { class: 'opts' }, q.options.map((o, i) => h('li', { class: letters.has('ABCD'[i]) ? 'correct' : '' },
    h('span', { class: 'opt-key' }, 'ABCD'[i] + '.'), mathText(o, 'span'))));
}

// The parts of a question shown above its answer: text, assertion and reason, matrix, figure.
function questionBody(q, figureUrl, figureScale, figureWhole) {
  if (figureUrl && figureWhole) {  // the picture is the question as printed: it alone, full width (matrix columns stay)
    return [wholeQuestionImg(figureUrl, q.text), q.qtype === 'matrix' ? matrixNode(q.left, q.right) : null];
  }
  return [mathText(q.text, 'div', 'q-text'),
    q.qtype === 'assertion_reason' ? arNode(q.assertion, q.reason) : null,
    q.qtype === 'matrix' ? matrixNode(q.left, q.right) : null,
    figureUrl ? figureImg(figureUrl, figureScale, 'Figure for this question') : null];
}

const REVIEW_CHIP = { pending: ['Waiting for review', 'warn'], returned: ['Returned for changes', 'set_aside'] };

function questionCard(ws, q, reload, select) {
  const detail = h('div', { hidden: true }, answerBlock(q),
    solutionNode(q, q.solution_figure_id ? '/api/figures/' + q.solution_figure_id : null));
  const toggle = h('button', { class: 'btn small', type: 'button', onclick: () => {
    detail.hidden = !detail.hidden; toggle.textContent = detail.hidden ? 'Show answer' : 'Hide answer';
  } }, 'Show answer');
  const review = REVIEW_CHIP[q.review];
  const canEdit = can(ws, 'questions') || can(ws, 'review_questions');
  const star = can(ws, 'review_questions') ? h('button', { class: 'btn small star' + (q.starred ? ' on' : ''), type: 'button',
    'aria-pressed': String(!!q.starred), title: 'A starred question always counts as fresh, even after it was used',
    onclick: async () => {
      if (await attempt(() => api('POST', `/api/ws/${ws.id}/star`, { ids: [q.id], starred: !q.starred }))) {
        toast(q.starred ? 'Star removed.' : 'Starred: it stays fresh for future papers.'); await refreshWorkspaces(); reload();
      }
    } }, q.starred ? '\u2605 Starred' : '\u2606 Star') : (q.starred ? chip('\u2605 Starred', 'star') : null);
  let pick = null;
  if (select) {
    pick = h('input', { type: 'checkbox', class: 'q-pick', 'aria-label': 'Select this question' });
    select.register(q.id, pick);
    pick.addEventListener('change', () => select.set(q.id, pick.checked, pick));
  }
  return h('article', { class: 'q' + (q.passage_id ? ' sub' : '') + (q.review !== 'approved' ? ' unreviewed' : '') },
    h('div', { class: 'q-meta' }, pick, q.passage_id ? chip('Question ' + q.passage_pos) : chip(q.topic),
      (q.topics || []).map((t) => chip('+ ' + t.name, 'topic2')),
      chip(QTYPE[q.qtype] || q.qtype), q.nature ? chip(NATURE[q.nature]) : null, chip(LEVEL[q.difficulty]),
      q.material ? chip(q.material, 'material') : null, q.level ? chip('Level ' + q.level) : null,
      q.error_bank ? chip('Error bank' + (q.error_rate != null ? `: ${Math.round(q.error_rate * 100)}% got it wrong` : ''), 'warn') : null,
      review ? chip(review[0], review[1]) : null, chip(STATUS[q.status], q.status),
      q.source === 'pyq' ? chip(q.source_ref ? 'PYQ: ' + q.source_ref : 'PYQ') : null,
      q.marks ? chip(q.marks + ' marks') : null,
      q.times_used ? chip('used ' + q.times_used + 'x') : null,
      q.added_by ? h('span', { class: 'small muted' }, 'by ' + q.added_by) : null,
      q.solution_ai ? unverifiedChip() : null,
      !q.answer && q.qtype !== 'subjective' ? chip('No answer', 'warn') : null),
    q.review === 'returned' && q.review_note ? h('div', { class: 'banner warn small' }, 'Reviewer: ' + q.review_note) : null,
    questionBody(q, q.figure_id ? '/api/figures/' + q.figure_id : null, q.figure_scale, q.figure_whole),
    detail,
    h('div', { class: 'q-actions' }, toggle, star,
      canEdit ? h('button', { class: 'btn small', type: 'button', onclick: () => {
        const dlg = openDialog('Edit question', questionForm(ws, q, async () => { dlg.close(); toast(q.review === 'returned' ? 'Changes saved.' : 'Question updated.'); reload(); }));
      } }, 'Edit') : null,
      q.error_bank && can(ws, 'questions') ? h('button', { class: 'btn small', type: 'button', title: 'It stays in the bank as a normal question',
        onclick: async () => {
          if (await attempt(() => api('POST', `/api/ws/${ws.id}/questions/${q.id}/error-bank`, { on: false }))) { toast('Taken out of the error bank.'); reload(); }
        } }, 'Remove from error bank') : null,
      can(ws, 'questions') ? h('button', { class: 'btn small danger', type: 'button', onclick: async () => {
        if (!confirm(q.passage_id ? 'Delete this question from its paragraph?' : 'Delete this question from the bank?')) return;
        if (await attempt(() => api('DELETE', `/api/ws/${ws.id}/questions/${q.id}`))) { toast('Question deleted.'); await refreshWorkspaces(); reload(); }
      } }, 'Delete') : null));
}

// Review questions: the new ones wait here. The reviewer can fix the question, its answer and its solution (saved
// straight to the bank), then approve it for papers or return it to who added it with a note of its own.
async function tabCheck(ws, body, view = '', page = 0) {
  const returned = view === 'returned';
  const reviewer = can(ws, 'review_questions');
  const pageSize = 60;
  const sortRows = [];
  const list = h('div', { class: 'review-list' });
  const count = h('span', { class: 'review-count' });
  const picked = new Set();
  const note = h('input', { type: 'text', placeholder: 'Note for the picked questions (needed to return)', 'aria-label': 'Note for returning' });
  const pickBtn = h('button', { class: 'btn small', type: 'button', onclick: () => pickAll() }, 'Pick all');
  // Approve or return the picked questions, every one of them: sent in batches of 500, with the count so far.
  async function act(action, ids, why) {
    if (!ids.length) return toast('Tick the questions first.', true);
    const BATCH = 500;
    let done = 0, held = 0;
    for (let start = 0; start < ids.length; start += BATCH) {
      if (ids.length > BATCH) count.textContent = `${action === 'approve' ? 'Approving' : 'Returning'} ${Math.min(start + BATCH, ids.length)} of ${ids.length}\u2026`;
      try {
        const r = await api('POST', `/api/ws/${ws.id}/review`, { ids: ids.slice(start, start + BATCH), action, note: why === undefined ? note.value : why });
        done += r.updated; held += r.skipped_unsorted || 0;
      } catch (e) {
        if (/topic for each unsorted/.test(e.message)) { held += Math.min(BATCH, ids.length - start); continue; }
        toast(`${done ? `${done} done. ` : ''}The rest could not be sent (${e.message}). Pick them again to retry.`, true);
        break;
      }
    }
    if (done || held) {
      toast((action === 'approve' ? `${done} approved: ready for papers.` : `${done} returned with your note.`) +
        (held ? ` ${held} still need a topic before they can be approved.` : ''), !done);
    }
    await refreshWorkspaces(); render();
  }
  // "Pick all": every question waiting for review, on every page, not only the 60 shown.
  async function pickAll() {
    const all = list.querySelectorAll('.q-actions input[type=checkbox]');
    if (picked.size && picked.size >= data.total) {
      picked.clear(); all.forEach((c) => { c.checked = false; });
      pickBtn.textContent = 'Pick all';
      return;
    }
    const res = await attempt(() => api('GET', `/api/ws/${ws.id}/questions?review=pending&ids_only=1`));
    if (!res) return;
    res.ids.forEach((id) => picked.add(id));
    all.forEach((c) => { c.checked = true; });
    pickBtn.textContent = 'Pick none';
    toast(`${picked.size} question${picked.size === 1 ? '' : 's'} picked, on every page.`);
  }
  async function deletePicked() {
    if (!picked.size) return toast('Tick the questions first.', true);
    const ids = [...picked];
    const check = await attempt(() => api('POST', `/api/ws/${ws.id}/questions/delete`, { ids, check: true }));
    if (!check) return;
    if (!check.deletable) return toast('None of the picked questions can be deleted: they are in papers.', true);
    const kept = check.selected - check.deletable;
    if (!confirm(`Delete ${check.deletable} question${check.deletable === 1 ? '' : 's'}? This cannot be undone.` +
      (kept ? ` ${kept} stay because ${kept === 1 ? "it is" : 'they are'} in papers.` : ''))) return;
    const res = await attempt(() => api('POST', `/api/ws/${ws.id}/questions/delete`, { ids, with_drafts: false }));
    if (res) { toast(`${res.deleted} deleted.`); await refreshWorkspaces(); render(); }
  }
  async function starAll() {
    if (!picked.size) return toast('Tick the questions first.', true);
    if (await attempt(() => api('POST', `/api/ws/${ws.id}/star`, { ids: [...picked], starred: true }))) { toast('Starred.'); render(); }
  }
  const [data, uploads] = await Promise.all([
    api('GET', `/api/ws/${ws.id}/questions?review=${returned ? 'returned' : 'pending'}&limit=${pageSize}&offset=${page * pageSize}`),
    !returned && can(ws, 'questions') ? api('GET', `/api/ws/${ws.id}/imports`).catch(() => ({ imports: [] })) : { imports: [] },
  ]);
  count.textContent = data.total ? `${data.total} ${returned ? 'returned' : 'waiting'}` : 'All clear';
  let group = null;
  data.questions.forEach((q, i) => {
    const cb = h('input', { type: 'checkbox', 'aria-label': 'Pick this question', onchange: (e) => { if (e.target.checked) picked.add(q.id); else picked.delete(q.id); } });
    const card = questionCard(ws, q, render);
    card.classList.add('review-card');
    // The reviewer checks the answer and solution too, so they show from the start.
    const detail = card.querySelector('.q-actions').previousElementSibling;
    if (detail && detail.hidden) { detail.hidden = false; const t = card.querySelector('.q-actions .btn'); if (t) t.textContent = 'Hide answer'; }
    const why = h('input', { type: 'text', maxlength: 300, placeholder: 'What should be fixed?', 'aria-label': 'Note for this question' });
    const returnRow = h('div', { class: 'review-return', hidden: true }, why,
      h('button', { class: 'btn small danger', type: 'button', onclick: () => {
        if (!why.value.trim()) { why.focus(); return toast('Write what should be fixed first.', true); }
        act('return', [q.id], why.value.trim());
      } }, 'Return'),
      h('button', { class: 'btn small', type: 'button', onclick: () => { returnRow.hidden = true; } }, 'Cancel'));
    const actions = card.querySelector('.q-actions');
    if (!returned && reviewer) actions.prepend(h('label', { class: 'row', style: 'margin:0;gap:.3rem' }, cb, h('span', { class: 'small muted' }, `#${i + 1}`)));
    if (!returned && reviewer) actions.append(h('span', { class: 'grow' }),
      h('button', { class: 'btn small', type: 'button', onclick: () => { returnRow.hidden = false; why.focus(); } }, 'Return with a note'),
      h('button', { class: 'btn small primary', type: 'button', onclick: () => act('approve', [q.id]) }, icon('check'), 'Approve'));
    if (!returned && reviewer) actions.after(returnRow);
    if (!q.passage_id) {
      group = null; list.append(card);
      if (q.topic_kind === 'unsorted' && (reviewer || can(ws, 'questions'))) sortRows.push(sortRow(ws, q, card, render));
      return;
    }
    if (!group || group.id !== q.passage_id) {
      group = passageCard(ws, q, render); list.append(group.el);
      if (q.topic_kind === 'unsorted' && (reviewer || can(ws, 'questions'))) sortRows.push(sortRow(ws, q, group.el, render, group.el.querySelector('.q-meta')));
    }
    group.add(card);
  });
  if (sortRows.length) {
    api('GET', `/api/ws/${ws.id}/topic-suggestions?ids=${sortRows.map((r) => r.qid).join(',')}`)
      .then((res) => sortRows.forEach((r) => r.fill(res.suggestions[r.qid] || [])))
      .catch(() => sortRows.forEach((r) => r.fill([])));
  }
  const goto = (i) => { body.replaceChildren(); tabCheck(ws, body, view, i).catch((err) => toast(err.message, true)); };
  addTo(body,
    h('div', { class: 'review-hero' },
      h('div', { class: 'grow' }, h('h2', { style: 'margin:0' }, 'Review questions'),
        h('p', { class: 'muted', style: 'margin:.2rem 0 0' }, returned ? 'Edit a returned question to fix the reviewer’s note and send it back for review.' :
          'Questions stay out of View bank until they’re approved and have a topic.')),
      count),
    h('div', { class: 'row', style: 'margin:.8rem 0' },
      h('a', { class: 'btn' + (!returned ? ' primary' : ''), href: `#/ws/${ws.id}/check` }, 'Waiting for review'),
      h('a', { class: 'btn' + (returned ? ' primary' : ''), href: `#/ws/${ws.id}/check/returned` }, 'Returned for changes')),
    uploads.imports.length ? h('div', { class: 'card stack', style: 'margin:1rem 0' },
      h('h3', { style: 'margin:0' }, 'Uploads to check'),
      uploads.imports.map((b) => h('div', { class: 'row spread' },
        h('span', {}, b.name, h('span', { class: 'small muted' }, ` · ${b.pending} to review${b.unread ? `, ${b.unread} unread` : ''}`)),
        h('a', { class: 'btn small', href: `#/add/${ws.id}/review/${b.id}` }, 'Review upload')))) : null,
    data.total && !returned && reviewer ? h('div', { class: 'card row review-bar' },
      pickBtn,
      h('button', { class: 'btn small primary', type: 'button', onclick: () => act('approve', [...picked]) }, 'Approve picked'),
      h('div', { class: 'grow' }, note),
      h('button', { class: 'btn small danger', type: 'button', onclick: () => act('return', [...picked]) }, 'Return picked'),
      h('button', { class: 'btn small', type: 'button', onclick: starAll }, '☆ Star picked'),
      can(ws, 'questions') ? h('button', { class: 'btn small danger', type: 'button', onclick: deletePicked }, 'Delete picked') : null) : null,
    data.total ? list : h('div', { class: 'card empty review-empty' }, icon('check'),
      h('strong', {}, returned ? 'No questions were returned.' : 'Nothing waits for review.')),
    page || data.total > pageSize ? h('div', { class: 'row' },
      h('button', { class: 'btn small', type: 'button', disabled: page === 0, onclick: () => goto(page - 1) }, 'Previous page'),
      h('button', { class: 'btn small', type: 'button', disabled: (page + 1) * pageSize >= data.total, onclick: () => goto(page + 1) }, 'Next page')) : null);
}

// Under an Unsorted question (or paragraph): the likely topics as one-tap buttons, and the full list.
function sortRow(ws, q, cardEl, afterSort, anchor) {
  const ids = [q.id];
  const n = q.passage_id ? null : 1;
  const sugBox = h('div', { class: 'row sug' }, h('span', { class: 'small muted' }, 'Finding likely topics\u2026'));
  const pickSel = h('select', { 'aria-label': 'Topic for this question' }, h('option', { value: '' }, 'Choose a topic'), topicOptions(ws));
  async function move(topicId) {
    if (!topicId) return;
    const res = await attempt(() => api('POST', `/api/ws/${ws.id}/questions/topic`, { ids, topic_id: Number(topicId) }));
    if (res) { toast(`Moved to ${topicName(ws, Number(topicId))}.`); afterSort(cardEl, n || res.moved); }
  }
  const el = h('div', { class: 'sort-row' }, h('strong', { class: 'small' }, 'Choose its topic:'), sugBox,
    h('div', { class: 'row' }, pickSel, h('button', { class: 'btn small primary', type: 'button', onclick: () => move(pickSel.value) }, 'Move')));
  if (anchor) anchor.after(el); else cardEl.querySelector('.q-actions').before(el);
  return {
    qid: q.id,
    fill: (sugs) => sugBox.replaceChildren(...(sugs.length
      ? sugs.map((tid) => h('button', { class: 'btn small sug-btn', type: 'button', onclick: () => move(tid) }, topicName(ws, tid)))
      : [h('span', { class: 'small muted' }, 'No likely topic found. Pick one from the list.')])),
  };
}

// A paragraph and its questions, shown as one block. The questions are added to it as they load.
function passageCard(ws, q, reload) {
  const subs = h('div', { class: 'subs' });
  const head = h('div', { class: 'q-meta' }, chip(q.topic), chip('Paragraph'), q.source === 'pyq' ? chip(q.source_ref ? 'PYQ: ' + q.source_ref : 'PYQ') : null);
  const el = h('article', { class: 'q pcard' }, head, passageNode(q.passage_text, q.passage_figure_id), subs,
    h('div', { class: 'q-actions' },
      h('button', { class: 'btn small', type: 'button', onclick: () => {
        const dlg = openDialog('Edit paragraph', passageEditForm(ws, q, () => { dlg.close(); toast('Paragraph saved.'); reload(); }));
      } }, 'Edit paragraph'),
      h('button', { class: 'btn small danger', type: 'button', onclick: async () => {
        if (!confirm('Delete this paragraph and all its questions?')) return;
        if (await attempt(() => api('DELETE', `/api/ws/${ws.id}/passages/${q.passage_id}`))) { toast('Paragraph deleted.'); await refreshWorkspaces(); reload(); }
      } }, 'Delete paragraph')));
  return { id: q.passage_id, el, add: (card) => subs.append(card) };
}

function passageEditForm(ws, q, onSaved) {
  const topic = h('select', { required: true, value: q.topic_id }, topicOptions(ws, { keep: q.topic_id }));
  const text = h('textarea', { required: true, value: q.passage_text, style: 'min-height:9rem' });
  const fig = figureControl(ws, q.passage_figure_id);
  const err = h('div', { class: 'error', role: 'alert' });
  return h('form', { class: 'stack', onsubmit: async (ev) => {
    ev.preventDefault(); err.textContent = '';
    try {
      await api('PUT', `/api/ws/${ws.id}/passages/${q.passage_id}`, { topic_id: Number(topic.value), text: text.value, figure_id: fig.get() });
      await refreshWorkspaces(); onSaved();
    } catch (e) { err.textContent = e.message; }
  } }, field('Topic', topic), field('Paragraph', text), fig.el, err,
  h('p', { class: 'hint' }, 'Edit the questions of this paragraph one by one with their own Edit buttons.'),
  h('button', { class: 'btn primary', type: 'submit' }, 'Save paragraph'));
}

/* ---------- a picture attached to a question ---------- */
// The teacher takes a photo or picks an image. It is shrunk here (1200 px, JPEG on a white background) and
// compressed again on the server. Nothing is read from the picture: it is shown as it is.
function figureControl(ws, initialId, onChange, opts) {
  const o = Object.assign({ label: 'Figure (optional)', noun: 'figure', alt: 'Figure attached to this question', scale: 0, whole: false, wholeOption: false,
    hint: 'A diagram, graph, circuit or chemical structure. Its width is a share of the text width, so it looks the same on every screen and in print.' }, opts || {});
  let id = initialId || null;
  let scale = o.scale || 60;
  let whole = !!o.whole;  // the picture is the whole question as printed: shown alone, full width, text not repeated
  const box = h('div', { class: 'fig-box' });
  const status = h('div', { class: 'small muted', 'aria-live': 'polite' });
  async function pick(e) {
    const f = e.target.files[0];
    e.target.value = '';
    if (!f) return;
    status.textContent = 'Uploading\u2026';
    try {
      const r = await uploadFile(`/api/ws/${ws.id}/figures`, await shrinkFigure(f));
      if (onChange) await onChange(r.figure_id);
      id = r.figure_id;
      if (scale !== 60) await api('PUT', `/api/figures/${id}/scale`, { scale });
      if (whole) await api('PUT', `/api/figures/${id}/whole`, { whole });
    } catch (err) { toast(err.message, true); }
    status.textContent = '';
    paint();
  }
  const camera = h('input', { type: 'file', accept: 'image/*', capture: 'environment', hidden: true, onchange: pick });
  const picker = h('input', { type: 'file', accept: 'image/*', hidden: true, onchange: pick });
  function paint() {
    const img = id ? figureImg('/api/figures/' + id, whole ? 100 : scale, o.alt) : null;
    const wholeBox = id && o.wholeOption ? h('label', { class: 'row small', style: 'gap:.5rem;margin:0' },
      h('input', { type: 'checkbox', checked: whole, onchange: async (e) => {
        const was = whole;
        whole = e.target.checked;
        try { await api('PUT', `/api/figures/${id}/whole`, { whole }); } catch (err) { whole = was; toast(err.message, true); }
        paint();
      } }),
      'This picture is the whole question (its text and diagram): show only the picture, at full width') : null;
    const width = id && !whole ? h('label', { class: 'row small', style: 'gap:.5rem;margin:0' }, 'Width',
      h('input', { type: 'range', min: 10, max: 100, step: 5, value: scale, 'aria-label': 'Figure width, percent of the text width',
        oninput: (e) => { scale = Number(e.target.value); img.style.setProperty('--w', scale); pct.textContent = scale + '%'; },
        onchange: async () => { try { await api('PUT', `/api/figures/${id}/scale`, { scale }); } catch (err) { toast(err.message, true); } } }),
      h('span', {}, '')) : null;
    const pct = width ? width.lastChild : null;
    if (pct) pct.textContent = scale + '%';
    put(box, img ? h('div', { class: 'fig-frame' }, img) : null, wholeBox, width,
      h('div', { class: 'row' },
        h('button', { class: 'btn small', type: 'button', onclick: () => camera.click() }, id ? 'Retake photo' : 'Take a photo'),
        h('button', { class: 'btn small', type: 'button', onclick: () => picker.click() }, id ? 'Choose another image' : 'Choose an image'),
        id ? h('button', { class: 'btn small danger', type: 'button', onclick: async () => {
          try { if (onChange) await onChange(null); id = null; } catch (err) { toast(err.message, true); }
          paint();
        } }, 'Remove ' + o.noun) : null),
      status, camera, picker);
  }
  paint();
  return {
    el: h('div', { class: 'field' }, h('label', {}, o.label), box, h('div', { class: 'hint' }, o.hint)),
    get: () => id,
    reset: () => { id = null; scale = 60; whole = false; paint(); },
  };
}

/* ---------- a solution: text, an optional picture, and an optional Gemini draft that stays "unverified" ---------- */
// Gemini never fills a solution in by itself. A draft comes only from the button, is labelled "AI draft,
// unverified" in the bank, on papers and on answer keys, until the teacher ticks that they checked it.
let CONFIG = null;
async function appConfig() {
  if (!CONFIG) CONFIG = await api('GET', '/api/config');
  return CONFIG;
}

function unverifiedChip() {
  return h('span', { class: 'chip warn', title: 'Written by AI and not yet checked by the teacher' }, 'AI draft, unverified');
}

function solutionField(ws, v, question, opts) {
  const o = Object.assign({ picture: true, minHeight: null, onPicture: null }, opts || {});
  const text = h('textarea', { value: v.solution || '', 'aria-label': 'Solution',
    placeholder: 'Optional: the worked solution, for the answer key and your own view.', style: o.minHeight ? `min-height:${o.minHeight}` : null });
  let ai = !!v.solution_ai;
  const checked = h('input', { type: 'checkbox' });
  const mark = h('div', { class: 'row', style: 'gap:.6rem' }, unverifiedChip(),
    h('label', { class: 'small' }, checked, ' I checked this solution'));
  const status = h('span', { class: 'small muted', 'aria-live': 'polite' });
  const draft = h('button', { class: 'btn small', type: 'button', title: 'AI writes a draft from the question text. You check it.', onclick: async () => {
    const q = question();
    if (!String(q.text || '').trim()) return toast('Write the question first.', true);
    if (text.value.trim() && !confirm('Replace the solution you have with an AI draft?')) return;
    draft.disabled = true; status.textContent = 'AI is drafting\u2026';
    try {
      const r = await api('POST', `/api/ws/${ws.id}/solution-draft`, q);
      text.value = r.solution; ai = true; checked.checked = false; paint();
      toast('AI draft added. It stays marked unverified until you tick that you checked it.');
    } catch (e) { toast(e.message, true); }
    draft.disabled = false; status.textContent = '';
  } }, 'Draft with AI');
  function paint() { mark.hidden = !ai || !text.value.trim(); }
  text.addEventListener('input', paint);
  paint();
  draft.hidden = true;
  appConfig().then((c) => { draft.hidden = !(c.ai && c.ai.enabled); }).catch(() => {});
  const pic = o.picture ? figureControl(ws, v.solution_figure_id, o.onPicture, { label: 'Solution picture (optional)', noun: 'picture',
    alt: 'Picture in the solution', hint: 'A diagram that is part of the solution. Shown only on answer keys and to you.' }) : null;
  return {
    el: h('div', { class: 'stack', style: 'gap:.4rem' },
      field('Solution', text), h('div', { class: 'row', style: 'gap:.6rem' }, draft, status), mark, pic ? pic.el : null),
    get: () => ({ solution: text.value, solution_ai: ai && !checked.checked && !!text.value.trim(),
      solution_figure_id: pic ? pic.get() : null }),
    reset: () => { text.value = ''; ai = false; checked.checked = false; if (pic) pic.reset(); paint(); },
  };
}

function solutionNode(q, figureUrl) {
  if (!q.solution && !figureUrl) return null;
  return h('div', { class: 'small muted solution', style: 'margin-top:.5rem' },
    h('span', {}, 'Solution: '), q.solution_ai ? unverifiedChip() : null, q.solution ? mathText(q.solution, 'span') : null,
    figureUrl ? h('img', { class: 'fig', src: figureUrl, alt: 'Picture in the solution', loading: 'lazy' }) : null);
}

function answerHint(t) {
  return t === 'mcq_single' || t === 'assertion_reason' ? 'One letter: A, B, C or D.' : t === 'mcq_multi' ? 'One or more letters, like A,C.'
    : t === 'matrix' ? MATRIX_HINT : t === 'integer' ? 'A whole number, like 12 or -3.'
      : t === 'subjective' ? 'Optional: a model answer or the points to look for.' : 'A number, like 12.5';
}

// Extra topics: a question about two topics shows (and is drawn) under each of them.
function extraTopicsField(ws, chosen) {
  const sel = h('select', { multiple: true, size: 5, 'aria-label': 'Other topics' }, topicOptions(ws));
  [...sel.options].forEach((o) => { o.selected = (chosen || []).includes(Number(o.value)); });
  return { el: field('Other topics (optional)', sel, 'Hold Ctrl (or tap on a phone) to pick more than one. The question shows under each.'),
    get: () => [...sel.selectedOptions].map((o) => Number(o.value)) };
}

// Put a picture inside the question text, where the cursor is: [[fig:ID|width]].
function inlineFigureButton(ws, textarea, onDone) {
  const picker = h('input', { type: 'file', accept: 'image/*', hidden: true, onchange: async (e) => {
    const f = e.target.files[0];
    e.target.value = '';
    if (!f) return;
    try {
      const r = await uploadFile(`/api/ws/${ws.id}/figures`, await shrinkFigure(f));
      const width = Math.max(10, Math.min(100, Number(prompt('Width of the picture, as a percentage of the text width (10 to 100):', '50')) || 50));
      const at = textarea.selectionStart != null ? textarea.selectionStart : textarea.value.length;
      const token = `\n[[fig:${r.figure_id}|${width}]]\n`;
      textarea.value = textarea.value.slice(0, at) + token + textarea.value.slice(at);
      if (onDone) onDone();
    } catch (err) { toast(err.message, true); }
  } });
  return h('span', {}, picker, h('button', { class: 'btn small', type: 'button', title: 'Insert a diagram at the cursor, between the text',
    onclick: () => picker.click() }, 'Insert picture in the text'));
}

/* ---------- Dec 17: the material a question came from, and its exercise level ---------- */
// Material is free text (Narayana, MTG, PYQ, a module name...). The names already used are offered while typing,
// so the same book is not split by spelling; the server also reuses an existing spelling.
const materialCache = {};
function materialNames(ws) {
  if (!materialCache[ws.id]) {
    materialCache[ws.id] = api('GET', `/api/ws/${ws.id}/materials`).then((r) => r.materials || []).catch(() => []);
  }
  return materialCache[ws.id];
}
let materialListN = 0;
function materialInput(ws, value, attrs) {
  const id = 'materials-' + (materialListN += 1);
  const list = h('datalist', { id });
  const input = h('input', Object.assign({ type: 'text', maxlength: 60, value: value || '', list: id, autocomplete: 'off',
    placeholder: 'e.g. Narayana, MTG, PYQ' }, attrs || {}));
  materialNames(ws).then((names) => names.forEach((m) => list.append(h('option', { value: m.name }, m.count ? `${m.count} here` : ''))));
  return { el: h('span', { class: 'material-input' }, input, list), input, get: () => input.value.trim() };
}
const EX_LEVELS = [['0', 'No level'], ['1', 'Level 1'], ['2', 'Level 2'], ['3', 'Level 3'], ['4', 'Level 4']];
function exLevelSelect(value, attrs) {
  return h('select', Object.assign({ value: String(value || 0) }, attrs || {}), EX_LEVELS.map(([k, l]) => h('option', { value: k }, l)));
}
const LEVEL_HINT = 'The exercise level in the book. JEE Main papers take levels 1 and 2; JEE Advanced takes levels 2 (easy), 3 (medium) and 4 (hard).';

function questionForm(ws, q, onSaved, formOpts) {
  const inPassage = !!(q && q.passage_id); // a question of a paragraph: same topic as the paragraph, no matrix
  const v = q || { topic_id: '', qtype: 'mcq_single', difficulty: 'auto', text: '', options: ['', '', '', ''], answer: '', solution: '',
    left: [], right: [], assertion: '', reason: '', nature: '', marks: null, topics: [] };
  const topic = h('select', { required: true, value: v.topic_id, disabled: inPassage }, h('option', { value: '' }, 'Choose a topic'),
    topicOptions(ws, { keep: v.topic_id || null }));
  const extra = extraTopicsField(ws, (v.topics || []).map((t) => t.id));
  const material = materialInput(ws, v.material);
  const exLevel = exLevelSelect(v.level);
  const qtype = h('select', { value: v.qtype }, Object.entries(QTYPE).filter(([k]) => !inPassage || PASSAGE_TYPES.includes(k))
    .map(([k, l]) => h('option', { value: k }, l)));
  const nature = h('select', { value: v.nature || '' }, Object.entries(NATURE).map(([k, l]) => h('option', { value: k }, l)));
  const natureField = field('Kind', nature, 'Numerical: has to be solved. Factual or theory: recall or reasoning.');
  const diff = h('select', { value: v.difficulty }, (inPassage ? [] : [['auto', 'Auto']])
    .concat(Object.entries(LEVEL)).map(([k, l]) => h('option', { value: k }, l)));
  const text = h('textarea', { required: true, value: v.text, placeholder: 'Write the question. Formulas between dollar signs, like $v = u + at$. Chemistry like $\\ce{H2SO4}$.' });
  const assertion = h('textarea', { value: v.assertion || '', 'aria-label': 'Assertion', style: 'min-height:3rem' });
  const reason = h('textarea', { value: v.reason || '', 'aria-label': 'Reason', style: 'min-height:3rem' });
  const arBox = h('div', { class: 'stack', style: 'gap:.4rem' }, field('Assertion (A)', assertion), field('Reason (R)', reason),
    h('p', { class: 'hint', style: 'margin:0' }, 'The four standard options are added for you.'));
  const marks = h('input', { type: 'number', min: 0, step: '0.5', value: v.marks == null ? '' : v.marks, style: 'max-width:8rem' });
  const marksField = field('Marks (optional)', marks, 'For a descriptive question. Left empty, the paper\'s section decides.');
  const opts = [0, 1, 2, 3].map((i) => h('input', { type: 'text', value: v.options[i], 'aria-label': 'Option ' + 'ABCD'[i] }));
  const optBox = h('div', { class: 'grid2' }, opts.map((o, i) => field('Option ' + 'ABCD'[i], o)));
  let timer;
  const later = () => { clearTimeout(timer); timer = setTimeout(sync, 200); };
  const mx = matrixEditor(v, later);
  const answer = h('input', { type: 'text', value: v.answer });
  const answerField = field('Correct answer', answer);
  const hintEl = answerField.querySelector('.hint') || answerField.appendChild(h('div', { class: 'hint' }));
  const preview = h('div', { class: 'preview', 'aria-live': 'polite' });
  const err = h('div', { class: 'error', role: 'alert' });

  function sync() {
    const t = qtype.value;
    optBox.hidden = NO_OPTIONS.includes(t) || t === 'assertion_reason';
    mx.el.hidden = t !== 'matrix';
    arBox.hidden = t !== 'assertion_reason';
    natureField.hidden = t !== 'mcq_single';
    marksField.hidden = t !== 'subjective';
    answerField.querySelector('label').textContent = t === 'subjective' ? 'Model answer (optional)' : 'Correct answer (optional)';
    hintEl.textContent = answerHint(t);
    put(preview, text.value ? mathEditable(text.value, (v) => { text.value = v; sync(); }) : mathText('Preview appears here.'),
      t === 'assertion_reason' ? arNode(assertion.value, reason.value) : null,
      t === 'matrix' ? matrixNode(mx.left(), mx.right()) : null,
      NO_OPTIONS.includes(t) || t === 'assertion_reason' ? null : h('ul', { class: 'opts' }, opts.map((o, i) => h('li', {}, h('span', { class: 'opt-key' }, 'ABCD'[i] + '.'),
        mathEditable(o.value, (v) => { o.value = v; sync(); }, 'span')))));
  }
  [qtype, text, assertion, reason, ...opts].forEach((el) => el.addEventListener('input', later));
  qtype.addEventListener('change', sync);
  sync();

  const fig = figureControl(ws, v.figure_id, null, { scale: v.figure_scale, whole: v.figure_whole, wholeOption: true });
  const sol = solutionField(ws, v, () => ({ qtype: qtype.value, text: text.value, options: opts.map((o) => o.value),
    left: mx.left(), right: mx.right(), answer: answer.value }));
  const form = h('form', { class: 'stack', onsubmit: async (ev) => {
    ev.preventDefault();
    err.textContent = '';
    const payload = { topic_id: Number(topic.value), qtype: qtype.value, difficulty: diff.value, text: text.value, nature: nature.value,
      opt_a: opts[0].value, opt_b: opts[1].value, opt_c: opts[2].value, opt_d: opts[3].value, answer: answer.value, figure_id: fig.get(),
      topics: extra.get(), material: material.get(), level: Number(exLevel.value), ...sol.get() };
    if (qtype.value === 'matrix') { payload.left = mx.left(); payload.right = mx.right(); }
    if (qtype.value === 'assertion_reason') { payload.assertion = assertion.value; payload.reason = reason.value; ['opt_a', 'opt_b', 'opt_c', 'opt_d'].forEach((k) => { payload[k] = ''; }); }
    if (qtype.value === 'subjective') payload.marks = marks.value;
    if (formOpts && formOpts.paperId) payload.paper_id = formOpts.paperId;
    try {
      if (q) await api('PUT', `/api/ws/${ws.id}/questions/${q.id}`, payload);
      else await api('POST', `/api/ws/${ws.id}/questions`, payload);
      if (!q) { text.value = ''; assertion.value = ''; reason.value = ''; opts.forEach((o) => { o.value = ''; }); mx.set([], []); answer.value = ''; sol.reset(); fig.reset(); sync(); text.focus(); }
      await refreshWorkspaces();
      onSaved();
    } catch (e) { err.textContent = e.message; }
  } },
  field('Topic', topic), inPassage ? null : extra.el,
  h('div', { class: 'grid2' }, field('Type', qtype), field('Difficulty', diff)), natureField,
  h('div', { class: 'grid2' }, field('Material', material.el, 'The book or source it comes from.'), field('Exercise level', exLevel, LEVEL_HINT)),
  field('Question', text), h('div', { class: 'row', style: 'margin:-.4rem 0 .6rem' }, inlineFigureButton(ws, text, sync), formulaButton(text, sync)),
  arBox, mx.el, optBox, answerField, marksField, fig.el, sol.el, preview, err,
  h('button', { class: 'btn primary', type: 'submit' }, q ? 'Save question' : 'Add question'));
  return form;
}

/* ---------- a paragraph with its questions ---------- */
// One question inside a paragraph: a type (never matrix), a level, the text, options and the answer.
function subQuestionEditor(ws, no, onRemove) {
  const qtype = h('select', { 'aria-label': 'Type' }, PASSAGE_TYPES.map((k) => h('option', { value: k }, QTYPE[k])));
  const diff = h('select', { 'aria-label': 'Difficulty', value: '2' }, Object.entries(LEVEL).map(([k, l]) => h('option', { value: k }, l)));
  const text = h('textarea', { 'aria-label': 'Question', required: true, style: 'min-height:4rem' });
  const opts = [0, 1, 2, 3].map((i) => h('input', { type: 'text', 'aria-label': 'Option ' + 'ABCD'[i] }));
  const optBox = h('div', { class: 'grid2' }, opts.map((o, i) => field('Option ' + 'ABCD'[i], o)));
  const answer = h('input', { type: 'text', 'aria-label': 'Correct answer' });
  const hint = h('div', { class: 'hint' });
  const sol = solutionField(ws, {}, () => ({ qtype: qtype.value, text: text.value, options: opts.map((o) => o.value), answer: answer.value }),
    { minHeight: '3rem' });
  const sync = () => { optBox.hidden = NO_OPTIONS.includes(qtype.value); hint.textContent = answerHint(qtype.value); };
  qtype.addEventListener('change', sync);
  sync();
  const el = h('div', { class: 'card stack sub-editor' },
    h('div', { class: 'row spread' }, h('strong', { class: 'sub-no' }, 'Question ' + no), onRemove ? h('button', { class: 'btn small danger', type: 'button', onclick: onRemove }, 'Remove') : null),
    h('div', { class: 'grid2' }, field('Type', qtype), field('Difficulty', diff)),
    field('Question', text), optBox, h('div', {}, field('Correct answer (optional)', answer), hint), sol.el);
  return {
    el,
    setNo: (n) => { el.querySelector('.sub-no').textContent = 'Question ' + n; },
    get: () => ({ qtype: qtype.value, difficulty: Number(diff.value), text: text.value, opt_a: opts[0].value, opt_b: opts[1].value,
      opt_c: opts[2].value, opt_d: opts[3].value, answer: answer.value, ...sol.get() }),
    clear: () => { [text, answer, ...opts].forEach((i) => { i.value = ''; }); sol.reset(); },
  };
}

function passageForm(ws, onSaved) {
  const topic = h('select', { required: true }, h('option', { value: '' }, 'Choose a topic'), topicOptions(ws));
  const material = materialInput(ws, '');
  const exLevel = exLevelSelect(0);
  const text = h('textarea', { required: true, style: 'min-height:9rem', placeholder: 'Paste or type the paragraph. Put formulas between dollar signs.' });
  const fig = figureControl(ws, null);
  const err = h('div', { class: 'error', role: 'alert' });
  const preview = h('div', { class: 'preview', 'aria-live': 'polite' });
  const list = h('div', { class: 'stack' });
  const subs = [];
  let timer;
  text.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(() => put(preview, text.value ? passageNode(text.value, null) : null), 250); });
  const addBtn = h('button', { class: 'btn small', type: 'button', onclick: () => addSub() }, 'Add another question');
  function renumber() { subs.forEach((s, i) => s.setNo(i + 1)); addBtn.hidden = subs.length >= 6; }
  function addSub() {
    const sub = subQuestionEditor(ws, subs.length + 1, () => {
      if (subs.length <= 1) return;
      subs.splice(subs.indexOf(sub), 1); sub.el.remove(); renumber();
    });
    subs.push(sub); list.append(sub.el); renumber();
  }
  addSub();
  return h('form', { class: 'stack', onsubmit: async (ev) => {
    ev.preventDefault(); err.textContent = '';
    try {
      await api('POST', `/api/ws/${ws.id}/passages`, { topic_id: Number(topic.value), text: text.value, figure_id: fig.get(),
        questions: subs.map((s) => Object.assign(s.get(), { material: material.get(), level: Number(exLevel.value) })) });
      await refreshWorkspaces();
      text.value = ''; put(preview); fig.reset(); subs.splice(1).forEach((s) => s.el.remove()); subs[0].clear(); renumber();
      onSaved();
    } catch (e) { err.textContent = e.message; }
  } },
  field('Topic', topic), h('div', { class: 'grid2' }, field('Material', material.el), field('Exercise level', exLevel, LEVEL_HINT)),
  field('Paragraph', text), fig.el, preview,
  h('h3', {}, 'Questions on this paragraph'),
  h('p', { class: 'hint', style: 'margin-top:.2rem' }, 'Up to 6 questions; they always go into a paper together.'),
  list, addBtn, err, h('button', { class: 'btn primary', type: 'submit' }, 'Save paragraph'));
}

/* ---------- add questions: choose how, then read, review and save ---------- */
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// Past-year papers come from the Qrafted PYQ library, which the platform owner loads; institutes add their own questions.
function sourceFields(ws) {
  const ref = h('input', { type: 'text', maxlength: 200, placeholder: 'Optional, for example Weekly test 12, or the book and chapter' });
  const material = ws ? materialInput(ws, '') : null;
  const exLevel = ws ? exLevelSelect(0) : null;
  return {
    el: h('div', { class: 'stack', style: 'gap:.4rem' },
      material ? h('div', { class: 'grid2' }, field('Material', material.el, 'Every question of this file is tagged with it.'),
        field('Exercise level', exLevel, 'Only for a file with no Level headings. In a combined file, Qrafted reads each Level heading and tags the questions under it.')) : null,
      field('Source note', ref),
      h('p', { class: 'hint', style: 'margin:0' }, 'Past-year papers are already in the PYQ library, provided by Qrafted, so there is no need to upload them here.')),
    values: () => Object.assign({ source: 'new', source_ref: ref.value.trim() },
      material ? { material: material.get(), level: Number(exLevel.value) } : {}),
  };
}

function readProgress() {
  const bar = h('progress', { class: 'read', max: 1, value: 0, hidden: true, 'aria-label': 'Reading progress' });
  const text = h('div', { class: 'small', 'aria-live': 'polite' });
  return {
    el: h('div', { class: 'stack' }, bar, text),
    set: (done, total, message) => { bar.hidden = false; bar.max = total || 1; bar.value = done; text.textContent = message; },
    say: (message) => { text.textContent = message; },
  };
}

// The server reads the page groups in the background: a busy AI is waited out and tried again, page groups that
// still fail are set aside for "Read the rest", and closing this tab does not stop it. This starts the reading
// (when it is not running already) and follows its progress until it stops. Returns the progress at the end.
async function readChunks(batchId, total, done, ui) {
  const p = await api('POST', `/api/imports/${batchId}/read`, {});
  return followReading(batchId, ui, p);
}

function readingLine(p) {
  const read = (p.done || []).length;
  const found = `${p.found} question${p.found === 1 ? '' : 's'} found so far`;
  if (p.running) return `Read ${read} of ${p.chunks} parts, ${found}.` + (p.message ? ' ' + p.message : '') +
    ' You can leave this page: reading goes on, and the upload waits under Unfinished uploads.';
  if (p.state === 'stopped') return p.message || 'Reading stopped. Press Read the rest to go on.';
  return `Finished reading: ${read} of ${p.chunks} parts read, ${p.found} question${p.found === 1 ? '' : 's'} to check.` + (p.message ? ' ' + p.message : '');
}

async function followReading(batchId, ui, p, onTick) {
  let misses = 0;
  for (;;) {
    ui.set((p.done || []).length, p.chunks, readingLine(p));
    if (onTick) onTick(p);
    if (!p.running) return p;
    await sleep(3000);
    try { p = await api('GET', `/api/imports/${batchId}/progress`); misses = 0; } catch (e) {
      if (e.status === 404 || e.status === 401 || misses >= 40) throw e;
      misses += 1; // the server may be restarting: keep asking
    }
  }
}

async function tabAdd(ws, body, all) {
  const [cfg, open] = await Promise.all([api('GET', '/api/config'), api('GET', `/api/ws/${ws.id}/imports`)]);
  const aiOn = cfg.ai && cfg.ai.enabled;
  const panel = h('div', { style: 'margin-top:1.2rem' });
  const siblings = state.workspaces.filter((w) => w.exam === ws.exam && !w.batch && can(w, 'questions'));
  // Which topic: one chosen topic (Qrafted then judges only how hard each question is) or any topic (Qrafted picks).
  const topicSel = all ? null : h('select', { 'aria-label': 'Topic' }, h('option', { value: '' }, 'Any topic: Qrafted picks it for each question'),
    topicOptions(ws, {}));
  const topicHint = h('div', { class: 'hint' });
  const paintHint = () => {
    if (!topicSel) return;
    topicHint.textContent = topicSel.value ? `Every question goes to ${topicName(ws, Number(topicSel.value))}. Qrafted only judges how hard each one is.`
      : 'Qrafted reads each question and picks its topic. You check every one before it is saved.';
  };
  if (topicSel) { topicSel.addEventListener('change', paintHint); paintHint(); }
  const extra = () => (all ? { all_subjects: true } : topicSel && topicSel.value ? { topic_id: Number(topicSel.value) } : {});
  const where = h('div', { class: 'card add-where' },
    h('div', { class: 'add-where-row' },
      h('span', { class: 'step-n' }, '1'), h('span', { class: 'grow' }, h('span', { class: 'small muted' }, 'Exam and subject'),
        h('strong', { style: 'display:block' }, `${examLabel(ws.exam)}: ${all ? 'All subjects' : ws.subject}`)),
      h('a', { class: 'btn small', href: '#/add' }, 'Change')),
    all ? h('div', { class: 'add-where-row' }, h('span', { class: 'step-n' }, '2'),
      h('p', { class: 'grow', style: 'margin:0' }, `Each question is sent to its own subject's bank (${siblings.map((w) => w.subject).join(', ')}) with its topic. You check every one before it is saved.`))
      : h('div', { class: 'add-where-row' }, h('span', { class: 'step-n' }, '2'), h('div', { class: 'grow field', style: 'margin:0' },
        h('label', {}, 'Which topic are these questions from?'), topicSel, topicHint)),
    h('p', { class: 'hint add-honest' }, 'Answers and solutions are copied only when the page prints them. Qrafted never makes them up; you can ask for a drafted solution on a question if you want one.'));
  const aiNote = aiOn ? null : h('div', { class: 'banner', style: 'margin-bottom:1rem' },
    'Reading with AI is not switched on for this site yet. Please ask Qrafted to turn it on.');

  function paintPdf(box) {
    const src = sourceFields(ws);
    const file = h('input', { type: 'file', accept: 'application/pdf,.pdf,.docx,application/vnd.openxmlformats-officedocument.wordprocessingml.document' });
    const ui = readProgress();
    const go = h('button', { class: 'btn primary', type: 'button', onclick: async () => {
      const f = file.files[0];
      if (!f) return toast('Choose a PDF or Word file first.', true);
      const name = (f.name || '').toLowerCase();
      if (name.endsWith('.doc')) return toast('Old .doc files cannot be read. Open it in Word and save it as .docx.', true);
      go.disabled = true;
      try {
        // Phones can hand over a file with no extension in its name, so the first bytes decide:
        // a Word .docx is a zip (PK), a PDF starts with %PDF.
        const bytes = await readPicked(f);
        const head = new Uint8Array(bytes, 0, Math.min(1024, bytes.byteLength));
        const isZip = head[0] === 0x50 && head[1] === 0x4b;
        const isPdf = new TextDecoder('latin1').decode(head).includes('%PDF'); // the header may sit a few bytes in
        if (!isZip && !isPdf) throw new Error('"' + (f.name || 'This file') + '" is not a PDF or a Word .docx file.');
        const kind = isZip ? 'docx' : 'pdf';
        const { batch_id } = await api('POST', `/api/ws/${ws.id}/imports`, Object.assign({ kind, name: f.name, use_ai: aiOn }, src.values(), extra()));
        ui.say(aiOn ? 'Uploading and preparing the pages\u2026'
          : kind === 'docx' ? 'Uploading and reading the Word file\u2026' : 'Uploading the PDF and looking for typed text\u2026');
        const info = await uploadFile(`/api/imports/${batch_id}/file`,
          new Blob([bytes], { type: kind === 'pdf' ? 'application/pdf' : 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' }));
        if (info.reader === 'ai') {
          if (!aiOn) {
            toast('Reading with AI is not switched on for this site yet, so we cannot read this file. The upload is kept under Unfinished uploads.', true);
            go.disabled = false;
            return render();
          }
          if (info.note) ui.say(info.note);
          const p = await readChunks(batch_id, info.chunks, [], ui);
          if (p.state === 'stopped') toast(readingLine(p), true);
        }
        location.hash = `#/add/${ws.id}/review/${batch_id}`;
      } catch (e) { toast(e.message, true); }
      go.disabled = false;
    } }, 'Read this file');
    box.append(h('div', { class: 'card stack' }, h('h2', {}, 'Upload a PDF or Word file'),
      h('p', { class: 'muted' }, 'Up to 40 MB. You check every question before it enters the bank.'),
      src.el, field('PDF or Word file', file), h('div', {}, go), ui.el));
  }

  function paintPhoto(box) {
    const src = sourceFields(ws);
    const shots = [];
    const thumbs = h('div', { class: 'thumbs' });
    const ui = readProgress();
    function paintThumbs() {
      thumbs.replaceChildren(...shots.map((s, i) => h('div', { class: 'thumb' }, h('img', { src: s.url, alt: 'Photo ' + (i + 1) }),
        h('button', { type: 'button', class: 'btn small', 'aria-label': 'Remove photo ' + (i + 1), onclick: () => { URL.revokeObjectURL(s.url); shots.splice(i, 1); paintThumbs(); } }, '\u00d7'))));
    }
    async function take(files) {
      for (const f of files) {
        try {
          const blob = await shrinkPhoto(f);
          shots.push({ blob, url: URL.createObjectURL(blob) });
        } catch (e) { toast(e.message, true); }
      }
      paintThumbs();
    }
    const camera = h('input', { type: 'file', accept: 'image/*', capture: 'environment', hidden: true, onchange: (e) => { take([...e.target.files]); e.target.value = ''; } });
    const picker = h('input', { type: 'file', accept: 'image/*', multiple: true, hidden: true, onchange: (e) => { take([...e.target.files]); e.target.value = ''; } });
    const go = h('button', { class: 'btn primary', type: 'button', disabled: !aiOn, onclick: async () => {
      if (!shots.length) return toast('Add at least one photo first.', true);
      go.disabled = true;
      try {
        const { batch_id } = await api('POST', `/api/ws/${ws.id}/imports`, Object.assign({ kind: 'photos', name: shots.length + ' photo' + (shots.length === 1 ? '' : 's') }, src.values(), extra()));
        for (let i = 0; i < shots.length; i += 1) {
          ui.set(i, shots.length, `Uploading photo ${i + 1} of ${shots.length}\u2026`);
          await uploadFile(`/api/imports/${batch_id}/file`, shots[i].blob);
        }
        await readChunks(batch_id, shots.length, [], ui);
        location.hash = `#/add/${ws.id}/review/${batch_id}`;
      } catch (e) { toast(e.message, true); }
      go.disabled = !aiOn;
    } }, 'Read these photos');
    box.append(h('div', { class: 'card stack' }, h('h2', {}, 'Capture a photo'),
      h('p', { class: 'muted' }, 'One clear, flat photo per page. Diagrams are cut out by AI; review marks each one, and you can recrop any that look off.'),
      aiNote, src.el,
      h('div', { class: 'row' },
        h('button', { class: 'btn', type: 'button', onclick: () => camera.click() }, 'Take a photo'),
        h('button', { class: 'btn', type: 'button', onclick: () => picker.click() }, 'Choose pictures'), camera, picker),
      thumbs, h('div', {}, go), ui.el));
  }

  function paintCsv(box) {
    const src = sourceFields();
    const result = h('div', { class: 'stack', 'aria-live': 'polite' });
    const paste = h('textarea', { style: 'font-family:monospace;min-height:7rem', placeholder: 'Or paste CSV rows here' });
    const file = h('input', { type: 'file', accept: '.csv,text/csv', onchange: async (e) => { const f = e.target.files[0]; if (!f) return; try { paste.value = new TextDecoder().decode(await readPicked(f)); } catch (err) { toast(err.message, true); } } });
    box.append(h('div', { class: 'card stack' }, h('h2', {}, 'Import a CSV file'),
      h('p', { class: 'muted' }, 'Columns: topic, type, question, option_a to option_d, answer, solution, difficulty. Optional: material (like Narayana) and level (1 to 4). See the sample file.'),
      h('a', { href: '/sample_questions.csv', download: 'sample_questions.csv' }, 'Download a sample file'),
      src.el, field('CSV file', file), paste,
      h('div', {}, h('button', { class: 'btn primary', type: 'button', onclick: async () => {
        const res = await attempt(() => api('POST', `/api/ws/${ws.id}/import`, Object.assign({ csv: paste.value }, src.values())));
        if (!res) return;
        await refreshWorkspaces();
        put(result, h('div', { class: 'banner' }, `Added ${res.added} question${res.added === 1 ? '' : 's'}.` +
          (res.skipped ? ` ${res.skipped} duplicate${res.skipped === 1 ? '' : 's'} skipped.` : '') +
          (res.unsorted ? ` ${res.unsorted} had no related topic and need a topic in Review.` : '') +
          (res.errors.length ? ` ${res.errors.length} row${res.errors.length === 1 ? '' : 's'} need attention:` : '')),
        res.unsorted ? h('a', { href: `#/ws/${ws.id}/check` }, 'Open Review questions') : null,
        res.errors.length ? h('ul', {}, res.errors.slice(0, 40).map((e) => h('li', {}, `Row ${e.row}: ${e.error}`))) : null);
      } }, 'Import questions')), result));
  }

  function paintOne(box) {
    box.append(h('div', { class: 'card' }, h('h2', { style: 'margin-bottom:1rem' }, 'Type one question'),
      questionForm(ws, null, () => toast('Question added.'))));
  }

  function paintPara(box) {
    box.append(h('div', { class: 'card' }, h('h2', { style: 'margin-bottom:1rem' }, 'Type a paragraph with its questions'),
      passageForm(ws, () => toast('Paragraph added.'))));
  }

  // An "Export questions" file (.zip) from this or another Qrafted: the questions come back with their figures.
  function paintRestore(box) {
    const file = h('input', { type: 'file', accept: '.zip,application/zip' });
    const out = h('div', { class: 'stack' });
    const go = h('button', { class: 'btn primary', type: 'button', onclick: async () => {
      const f = file.files[0];
      if (!f) return toast('Choose the .zip file first.', true);
      go.disabled = true; put(out, h('p', { class: 'muted' }, 'Importing\u2026'));
      try {
        const r = await uploadFile(`/api/ws/${ws.id}/restore`, f);
        put(out, h('div', { class: 'banner' }, `Added ${r.added} question${r.added === 1 ? '' : 's'} and ${r.paragraphs} paragraph${r.paragraphs === 1 ? '' : 's'}`
          + (r.skipped ? `; ${r.skipped} already in the bank` : '') + (r.unsorted ? `; ${r.unsorted} with a topic this bank does not have went to Unsorted` : '')
          + (r.pending ? '. They wait for review.' : '.')),
        r.errors.length ? h('details', {}, h('summary', {}, `${r.errors.length} could not be added`), h('ul', { class: 'small' }, r.errors.slice(0, 50).map((e) => h('li', {}, e)))) : null);
        await refreshWorkspaces();
      } catch (e) { put(out); toast(e.message, true); }
      go.disabled = false;
    } }, 'Import');
    box.append(h('div', { class: 'card stack' }, h('h2', {}, 'Import an export file'),
      h('p', { class: 'muted' }, 'The .zip from "Export questions" (on this site or on your own computer). Questions, paragraphs, figures, solutions, stars and extra topics come in; ones already in the bank are skipped. If the file holds several subjects, this bank\'s subject is taken.'),
      field('Export file (.zip)', file), h('div', {}, go), out));
  }

  // Many past papers at once: each PDF (or each PDF in a .zip) becomes its own upload, marked as a past paper with
  // the year, date and shift from its file name, and the server reads them one after another. The Uploads page
  // follows them all and saves every clean question in one press.
  function paintBulk(box) {
    const file = h('input', { type: 'file', multiple: true, accept: 'application/pdf,.pdf,application/zip,.zip' });
    const list = h('div', { class: 'stack', style: 'gap:.4rem' });
    const go = h('button', { class: 'btn primary', type: 'button', onclick: async () => {
      const files = [...file.files];
      if (!files.length) return toast('Choose the PDFs, or one .zip of PDFs, first.', true);
      if (!aiOn) return toast('Reading with AI is not switched on for this site yet. Please ask Qrafted to turn it on.', true);
      go.disabled = true;
      list.replaceChildren();
      let made = 0;
      for (const f of files) {
        const row = h('div', { class: 'row small' }, h('strong', {}, f.name), h('span', { class: 'muted' }, ' uploading\u2026'));
        list.append(row);
        try {
          const url = `/api/ws/${ws.id}/imports/bulk?name=${encodeURIComponent(f.name || 'paper.pdf')}${all ? '&all=1' : ''}`;
          const r = await uploadFile(url, f);
          made += r.uploads.length;
          row.replaceChildren(h('strong', {}, f.name), ' ',
            ...r.uploads.map((u) => chip((u.source_ref || u.name) + (u.check.includes('no year') ? ' (no year in the name)' : ''), u.check.length ? 'warn tiny' : 'tiny')),
            ...r.skipped.map((x) => h('span', { class: 'error' }, ` ${x.name}: ${x.why}.`)));
        } catch (e) { row.replaceChildren(h('strong', {}, f.name), h('span', { class: 'error' }, ' ' + e.message)); }
      }
      go.disabled = false;
      if (made) {
        list.append(h('div', { class: 'banner' }, `${made} paper${made === 1 ? '' : 's'} queued. They are read one after another on the server; you can close this page.`,
          ' ', h('a', { class: 'btn small primary', href: '#/uploads' }, 'Follow them on Uploads')));
      }
    } }, 'Upload and read them');
    box.append(h('div', { class: 'card stack' }, h('h2', {}, 'Many past papers at once'),
      h('p', { class: 'muted' }, 'Pick as many PDFs as you like, or one .zip of PDFs (up to 40 MB). Each paper is marked as a past paper, '
        + 'with the year, date and shift taken from its file name (for example "JEE Main 2024 05-04 Shift 2.pdf"). '
        + (all ? 'Each question goes to its own subject\'s bank. ' : '') + 'You review them on the Uploads page.'),
      field('Past papers (PDF or .zip)', file), h('div', {}, go), list));
  }

  const choices = [
    ['pdf', 'Upload a PDF or Word file', all ? 'A full paper, typed or scanned' : 'Papers, chapters, a book, typed or scanned', paintPdf],
    ['bulk', 'Many past papers at once', 'Several PDFs or a .zip, read one after another', paintBulk],
    ['photo', 'Capture a photo', 'Camera or pictures of pages', paintPhoto],
    ['csv', 'Import a CSV', 'A sheet you already have', paintCsv],
    ['one', 'Type one question', 'Single, multiple, numerical or matrix match', paintOne],
    ['para', 'Type a paragraph', 'A comprehension passage with its questions', paintPara],
    ['restore', 'Import an export file', 'The .zip from "Export questions"', paintRestore],
  ];
  if (all) choices.splice(3);  // all subjects: files or photos of full papers; the rest are made in one subject's bank
  const grid = h('div', { class: 'choice-grid', role: 'group', 'aria-label': 'How do you want to add questions?' }, choices.map(([key, title, hint]) =>
    h('button', { type: 'button', class: 'choice', 'data-key': key, 'aria-pressed': 'false', onclick: () => choose(key) }, h('strong', {}, title), h('span', { class: 'small muted' }, hint))));
  function choose(key) {
    grid.querySelectorAll('.choice').forEach((c) => c.setAttribute('aria-pressed', c.dataset.key === key ? 'true' : 'false'));
    panel.replaceChildren();
    choices.find((c) => c[0] === key)[3](panel);
  }

  body.append(where, h('h2', { class: 'add-step-h', style: 'margin:1.2rem 0 .8rem' }, h('span', { class: 'step-n' }, '3'), 'How do you want to add them?'), grid);
  if (open.imports.length) {
    body.append(h('div', { class: 'card stack', style: 'margin-top:1.2rem' }, h('h3', {}, 'Unfinished uploads'),
      ...open.imports.map((b) => h('div', { class: 'row spread' },
        h('span', {}, h('strong', {}, b.name), ' ', h('span', { class: 'muted small' },
          `${b.pending} to review` + (b.unread ? `, ${b.unread} part${b.unread === 1 ? '' : 's'} not read yet` : ''))),
        h('span', { class: 'row' },
          h('a', { class: 'btn small', href: `#/add/${ws.id}/review/${b.id}` }, 'Continue'),
          h('button', { class: 'btn small danger', type: 'button', onclick: async () => {
            if (!confirm('Throw away this upload and its unreviewed questions?')) return;
            if (await attempt(() => api('DELETE', '/api/imports/' + b.id))) render();
          } }, 'Discard'))))));
  }
  body.append(panel);
}

// What reading found: read with code (no AI) or by Gemini, and how many answers came from an answer key.
function readReport(d) {
  const r = d.report || {};
  const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;
  const lines = [];
  if (d.reader === 'text') {
    lines.push(`Read with code, without AI: ${plural(r.questions || 0, 'question')} found` +
      (r.with_answer != null ? `, ${r.with_answer} with an answer, ${r.with_solution} with a solution.` : '.'));
    if (r.answers_from_key || r.solutions_from_key) {
      lines.push(`${plural(r.answers_from_key || 0, 'answer')} and ${plural(r.solutions_from_key || 0, 'solution')} were matched from the answer key or solutions section by question number.`);
    }
    if (r.answers_unmatched || r.solutions_unmatched) {
      lines.push(`${(r.answers_unmatched || 0) + (r.solutions_unmatched || 0)} key entries had no question with that number (or the number was repeated), so they were not used.`);
    }
    if (r.skipped_images) lines.push(`${plural(r.skipped_images, 'picture')} could not be used (Word drawings or unsupported formats). Attach them by hand where needed.`);
    lines.push('AI was asked only for topics the keywords could not settle.');
  } else if (d.reader === 'ai') {
    if (r.note) lines.push(r.note);
    lines.push('Printed answers and solutions are copied, never written by AI.');
  }
  const k = r.answer_key;
  if (k && k.entries) {
    lines.push(`Answer key: ${plural(k.answers_from_key || 0, 'question')} ${k.answers_from_key === 1 ? 'has its' : 'have their'} answer from a key.` +
      (k.unmatched_count ? ` ${k.unmatched_count} key ${k.unmatched_count === 1 ? 'entry' : 'entries'} found no question: ${(k.unmatched || []).join(', ')}${k.unmatched_count > (k.unmatched || []).length ? ' and more' : ''}.` : ''));
  }
  if (!lines.length) return null;
  return h('div', { class: 'banner', style: 'margin:1rem 0' }, lines.map((l) => h('div', {}, l)));
}

// Cropping a diagram by hand, on the exact raster the server will crop (not a separate PDF viewer's page).
// Step 1: a box around the whole question (Qrafted fills in its own guess when it has one). Step 2: a box around the
// diagram (or trace it for an odd shape). Saving keeps the diagram and reads the question's text and options again
// from the question box, with the diagram blanked out, so the typed text matches the page. A diagram in the middle
// of the text (the [[DIAGRAM]] marker) is placed there; a picture can also be cropped for one option (onOption).
function openDiagramLasso(batch, item, onCrop, onText, onOption) {
  const pdf = batch.kind === 'pdf';
  const maxPage = Math.max(1, Number(item.source_pages) || Number(item.source_page) || 1);
  let sourceImage, active = null, points = [], box = null, request = 0, busy = false, mode = onText ? 'question' : 'diagram';
  let pageNumber = Math.max(1, Math.min(maxPage, Number(item.source_page) || 1));
  const page = h('input', { type: 'number', min: 1, max: maxPage, value: pageNumber, 'aria-label': 'Page within this upload part' });
  const zoom = h('input', { type: 'range', min: 100, max: 250, value: 100, step: 10, 'aria-label': 'Zoom source page' });
  let target = '';  // '' the question's diagram, or '0' to '3' for option A to D
  const targetSel = onOption ? h('select', { 'aria-label': 'What you are cropping' },
    h('option', { value: '' }, 'The question\u2019s diagram'),
    [0, 1, 2, 3].map((i) => h('option', { value: String(i) }, 'A picture for option ' + 'ABCD'[i]))) : null;
  if (targetSel && item.picture_options && (!item.has_figure || item.figure_id)) {
    const empty = (item.options || []).findIndex((o) => !String(o || '').trim());
    if (empty >= 0) { target = String(empty); targetSel.value = target; mode = 'diagram'; }
  }
  const modes = [onText ? ['question', '1. Box the question'] : null, ['diagram', onText ? '2. Box the diagram' : 'Box the diagram'],
    ['trace', 'Lasso (draw around it)'], ['pan', 'Move the page']].filter(Boolean);
  const modeBtns = modes.map(([k, label]) => h('button', { type: 'button', class: 'seg-btn', 'aria-pressed': String(k === mode),
    onclick: () => setMode(k) }, label));
  const tools = h('div', { class: 'seg', role: 'group', 'aria-label': 'What you draw' }, modeBtns);
  const status = h('p', { class: 'small', role: 'status', 'aria-live': 'polite' });
  const outcome = h('div', { class: 'stack' });
  const canvas = h('canvas', { class: 'lasso-page', hidden: true, 'aria-label': 'Source page for drawing the boxes' });
  const surface = h('div', { class: 'lasso-surface' }, canvas);
  const reset = h('button', { class: 'btn small', type: 'button', onclick: () => {
    points = []; box = null; setMode(onText ? 'question' : 'diagram'); redraw(); controls();
  } }, 'Start again');
  const save = h('button', { class: 'btn primary', type: 'button', disabled: true, onclick: submit }, 'Save diagram');
  const done = h('button', { class: 'btn', type: 'button', onclick: () => dialog.close() }, 'Back to question');
  const dialog = openDialog(item.number ? 'Crop the diagram of Q. ' + item.number : 'Crop the diagram', h('div', { class: 'stack' },
    h('p', { class: 'muted', style: 'margin:0' }, onText
      ? 'First drag a box around the whole question: its number, text, diagram and all four options. Then drag a box around the diagram only. Qrafted saves the diagram and reads the question again from your box.'
      : 'Drag a box around the diagram only, leaving the text outside it.'),
    h('div', { class: 'row lasso-tools' }, targetSel ? field('Cropping', targetSel) : null,
      pdf && maxPage > 1 ? field('Page in this part (1–' + maxPage + ')', page) : null,
      tools, field('Zoom', zoom), reset),
    h('p', { class: 'small muted', style: 'margin:0' }, 'Use the box for neat diagrams and the lasso for odd shapes or a diagram with text close around it.'),
    surface, status,
    h('div', { class: 'row lasso-actions' }, save, done), outcome));
  dialog.style.width = 'min(900px, 96vw)';
  dialog.addEventListener('cancel', (event) => { if (busy) event.preventDefault(); });

  targetSel?.addEventListener('change', () => {
    target = targetSel.value;
    if (target !== '' && mode === 'question') setMode('diagram');
    modeBtns.forEach((b, i) => { b.hidden = target !== '' && modes[i][0] === 'question'; });
    say(); controls();
  });
  function setMode(k) {
    mode = k;
    modeBtns.forEach((b, i) => b.setAttribute('aria-pressed', String(modes[i][0] === k)));
    canvas.classList.toggle('pan', k === 'pan');
    say();
  }
  function say() {
    if (!sourceImage) return;
    if (mode === 'question') status.textContent = box ? 'Question box set. Drag again to change it, or go on to step 2.' : 'Step 1: drag a box around the whole question.';
    else if (mode === 'pan') status.textContent = 'Move around the page, then pick a step to draw again.';
    else status.textContent = points.length >= 3 ? 'Diagram marked. Save it, or draw again to adjust.'
      : target !== '' ? (mode === 'trace' ? 'Draw around' : 'Drag a box around') + ' the picture of option ' + 'ABCD'[Number(target)] + '.'
      : (onText ? 'Step 2: ' : '') + (mode === 'trace' ? 'draw around the diagram; the outline closes when you let go.' : 'drag a box around the diagram only.');
  }
  function willReRead() { return !!(onText && box && target === ''); }
  function controls() {
    save.disabled = busy || !sourceImage || points.length < 3;
    reset.disabled = busy || !sourceImage;
    page.disabled = busy;
    modeBtns.forEach((b) => { b.disabled = busy || !sourceImage; });
    done.disabled = busy;
    dialog.querySelector('button').disabled = busy;
    save.textContent = busy ? 'Saving…' : target !== '' ? 'Save as option ' + 'ABCD'[Number(target)] + '\u2019s picture'
      : willReRead() ? 'Save diagram and read the question' : 'Save diagram';
  }
  function loadPage() {
    const ticket = ++request;
    sourceImage = null; points = []; box = null; active = null; canvas.hidden = true;
    put(outcome);
    status.textContent = 'Opening source page…';
    controls();
    const img = new Image();
    img.onload = () => {
      if (ticket !== request || !dialog.open) return;
      sourceImage = img;
      canvas.width = img.naturalWidth; canvas.height = img.naturalHeight;
      canvas.hidden = false;
      // Qrafted's own guess of the question's box, when it marked one on this page ([top, left, bottom, right] of 1000).
      const q = item.source_question_box;
      if (onText && Array.isArray(q) && q.length === 4 && String(pageNumber) === String(item.source_page || 1)) {
        box = [q[1] / 1000, q[0] / 1000, q[3] / 1000, q[2] / 1000].map((v) => Math.max(0, Math.min(1, v)));
        setMode('diagram');
        status.textContent = 'Qrafted marked the question with the dashed box (drag again in step 1 if it is wrong). Step 2: drag a box around the diagram only.';
      } else say();
      redraw(); controls();
    };
    img.onerror = () => {
      if (ticket !== request || !dialog.open) return;
      status.textContent = 'Could not open this source page. Try another page, or attach the diagram as a picture on the question.';
    };
    img.src = '/api/imports/' + batch.id + '/diagram-source/' + item.id + '?page=' + pageNumber;
  }
  function redraw() {
    if (!sourceImage) return;
    const ctx = canvas.getContext('2d'), w = canvas.width, hgt = canvas.height;
    ctx.drawImage(sourceImage, 0, 0, w, hgt);
    ctx.lineWidth = Math.max(2, w * .0025);
    if (box) {
      const [x0, y0, x1, y1] = box;
      ctx.strokeStyle = '#126dcc'; ctx.setLineDash([10, 6]);
      ctx.strokeRect(x0 * w, y0 * hgt, (x1 - x0) * w, (y1 - y0) * hgt);
      ctx.setLineDash([]);
    }
    if (points.length) {
      ctx.beginPath();
      points.forEach(([x, y], i) => i ? ctx.lineTo(x * w, y * hgt) : ctx.moveTo(x * w, y * hgt));
      if (points.length >= 3 && (!active || active.mode !== 'trace')) ctx.closePath();
      ctx.fillStyle = '#21a66a38'; ctx.strokeStyle = '#0d7c49';
      if (points.length >= 3) ctx.fill();
      ctx.stroke();
    }
  }
  function coord(event) {
    const { left, top, width, height } = canvas.getBoundingClientRect();
    const bound = (x) => Math.round(Math.max(0, Math.min(1, x)) * 100000) / 100000;
    return [bound((event.clientX - left) / width), bound((event.clientY - top) / height)];
  }
  const rect = (a, b) => [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[0], b[0]), Math.max(a[1], b[1])];
  canvas.addEventListener('pointerdown', (event) => {
    if (busy || !sourceImage || mode === 'pan' || !event.isPrimary || event.button !== 0) return;
    event.preventDefault();
    const start = coord(event);
    active = { id: event.pointerId, mode, start };
    canvas.setPointerCapture(event.pointerId);
    if (mode === 'question') box = null; else points = [start];
    redraw(); controls();
  });
  let frame = 0;
  function updateStroke(event) {
    if (event.pointerId !== active?.id) return;
    const at = coord(event);
    if (active.mode === 'trace') {
      const last = points[points.length - 1];
      if (Math.hypot(at[0] - last[0], at[1] - last[1]) > .002) {
        if (points.length >= 190) points = points.filter((_, i) => i % 2 === 0);
        points.push(at);
      }
    } else if (active.mode === 'diagram') {
      const [x0, y0, x1, y1] = rect(active.start, at);
      points = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]];
    } else {
      box = rect(active.start, at);
    }
    if (!frame) frame = requestAnimationFrame(() => { frame = 0; redraw(); });
  }
  canvas.addEventListener('pointermove', updateStroke);
  canvas.addEventListener('pointerup', (event) => {
    if (event.pointerId !== active?.id) return;
    updateStroke(event);
    const was = active.mode;
    active = null;
    if (box && (box[2] - box[0] < .005 || box[3] - box[1] < .005)) box = null;
    if (was === 'diagram' && points.length === 4 && (points[2][0] - points[0][0] < .005 || points[2][1] - points[0][1] < .005)) points = [];
    if (was === 'question' && box) setMode('diagram'); else say();
    redraw(); controls();
  });
  canvas.addEventListener('pointercancel', () => {
    if (active?.mode === 'question') box = null; else if (active) points = [];
    active = null; redraw(); controls();
  });
  zoom.addEventListener('input', () => { canvas.style.width = zoom.value + '%'; });
  page.addEventListener('change', () => {
    const next = Math.max(1, Math.min(maxPage, Math.round(Number(page.value)) || 1));
    page.value = next;
    if (next !== pageNumber) { pageNumber = next; loadPage(); }
  });

  async function submit() {
    if (save.disabled) return;
    const reread = willReRead();
    busy = true; controls(); put(outcome);
    status.textContent = reread ? 'Saving the diagram and reading the question again…' : 'Saving the diagram…';
    try {
      const r = await api('POST', '/api/imports/' + batch.id + '/diagram-lasso', {
        id: item.id, page: pageNumber, points, question_box: target === '' ? box || undefined : undefined, reparse: reread,
        option: target === '' ? undefined : Number(target),
      });
      if (r.option != null) {
        onOption(r.option, r.option_text, r);
        const next = r.needs_crop && item.picture_options ? (item.options || []).findIndex((o, i) => i !== r.option && !String(o || '').trim()) : -1;
        status.textContent = 'Saved as option ' + 'ABCD'[r.option] + '\u2019s picture.' + (next >= 0 ? ' Now crop option ' + 'ABCD'[next] + '.' : '');
        if (next >= 0 && targetSel) { targetSel.value = String(next); targetSel.dispatchEvent(new Event('change')); }
        points = []; redraw();
        return;
      }
      onCrop(r.figure_id, r);
      if (r.candidate && onText) {
        onText(r.candidate);
        dialog.close();
        toast('Diagram saved, and the question and options were read again from your box. Check them against the page.');
        return;
      }
      status.textContent = (r.warning || 'Diagram saved.') + ' Draw again only to change it.';
      points = []; redraw();  // saved: the button stays off until a new outline is drawn
      put(outcome, h('div', { class: 'lasso-result' }, h('strong', {}, 'Saved diagram'),
        h('img', { src: r.figure_url, alt: 'Cropped diagram' })));
    } catch (error) {
      status.textContent = error.message || 'Could not save this crop. Your question is unchanged.';
    } finally {
      busy = false; controls();
    }
  }
  loadPage();
}


// Why a question in upload review needs a person to look at it. A question with no reasons is clean: Save all clean
// takes it in one press. A missing answer counts (papers flag it); a missing exercise level does not, as many
// sources print none. Kept free of the page so it can be tested on its own.
function reviewConcerns(v) {
  const out = [];
  if (!String(v.text || '').trim()) out.push('no question text');
  if (!v.topic) out.push('no topic');
  else if (v.topicGuessed) out.push('topic guessed');
  if (v.routed && !v.subject) out.push('no subject');
  if (v.needsCrop) out.push('diagram to crop');
  if (v.cropCheck) out.push('AI crop to check');
  const withOptions = !NO_OPTIONS.includes(v.qtype) && v.qtype !== 'subjective';
  if (withOptions && (v.options || []).filter((o) => String(o || '').trim()).length < 4) out.push('options missing');
  if (v.qtype === 'matrix' && (!(v.left || []).length || !(v.right || []).length)) out.push('matching lists missing');
  if (!String(v.answer || '').trim()) out.push('no answer');
  else if (v.answerByAI) out.push('answer worked out by AI');
  if (v.error) out.push('save failed');
  return out;
}

async function tabReview(ws, body, batchId) {
  let d;
  try { d = await api('GET', `/api/imports/${Number(batchId)}`); } catch (e) {
    return body.append(h('div', { class: 'card' }, h('p', {}, e.message), h('a', { class: 'btn', href: `#/add/${ws.id}` }, 'Back')));
  }
  if (d.workspace_id !== ws.id) {
    return body.append(h('div', { class: 'card' }, h('p', {}, 'That upload belongs to another workspace.'), h('a', { class: 'btn', href: `#/add/${ws.id}` }, 'Back')));
  }
  const cards = [];
  const routed = (d.route || []).length > 1;
  const list = h('div', { class: 'stack' });
  const summary = h('div', { class: 'small muted', 'aria-live': 'polite' });
  const ui = readProgress();
  const unread = d.chunks - d.done.length;
  // Reviewers star a question here: it is saved starred, so it always counts as fresh (an important question).
  function starToggle() {
    if (!can(ws, 'review_questions')) return null;
    let on = false;
    const btn = h('button', { class: 'btn small star', type: 'button', 'aria-pressed': 'false',
      title: 'A starred question always counts as fresh, even after it was used', onclick: () => set(!on) }, '\u2606 Star');
    function set(v) { on = v; btn.classList.toggle('on', on); btn.setAttribute('aria-pressed', String(on)); btn.textContent = on ? '\u2605 Starred' : '\u2606 Star'; }
    return { el: btn, on: () => on, set };
  }

  // How the topic of a waiting question was chosen.
  function topicChip(item) {
    if (item.topic_unsorted) return chip(routed ? 'Choose a subject and topic' : 'Choose a topic', 'warn');
    if (item.topic_how === 'nearby') return chip('Topic taken from the questions around it: check it', 'warn');
    if (item.topic_how === 'closest') return chip('Nearest topic guessed: check it', 'warn');
    return item.topic_how === 'keywords' || (item.topic_how === 'ai' && item.topic_confidence != null) ? chip('Closest topic matched') : null;
  }
  // All subjects: each question has a subject; its topics come from that subject's bank.
  function subjectPick(item, topic) {
    if (!routed) return null;
    const banksOf = state.workspaces.filter((w) => d.route.includes(w.id));
    const sel = h('select', { 'aria-label': 'Subject' }, h('option', { value: '' }, 'Choose a subject'),
      banksOf.map((w) => h('option', { value: w.id }, w.subject)));
    sel.value = item.ws_id ? String(item.ws_id) : '';
    const fill = (keep) => {
      const w = banksOf.find((x) => x.id === Number(sel.value));
      put(topic, h('option', { value: '' }, w ? 'Choose a topic' : 'Choose the subject first'), w ? topicOptions(w, { keep: keep || null }) : null);
      topic.value = keep ? String(keep) : '';
    };
    fill(item.topic_id);
    sel.addEventListener('change', () => fill(null));
    return sel;
  }

  function uploadExtraTopics(subject, ids) {
    const bank = () => subject ? state.workspaces.find((w) => w.id === Number(subject.value)) || { topics: [] } : ws;
    let field = extraTopicsField(bank(), ids || []);
    const host = h('div', {}, field.el);
    if (subject) subject.addEventListener('change', () => {
      field = extraTopicsField(bank(), []);
      host.replaceChildren(field.el);
    });
    return { el: host, get: () => field.get() };
  }

  function reviewCard(item, inGroup) {
    const topic = h('select', { 'aria-label': 'Topic', value: item.topic_id || '' }, h('option', { value: '' }, 'Choose a topic'),
      topicOptions(ws, { keep: item.topic_id || null }));
    const subject = inGroup ? null : subjectPick(item, topic);
    const qtype = h('select', { 'aria-label': 'Type', value: item.qtype }, Object.entries(QTYPE).filter(([k]) => !inGroup || PASSAGE_TYPES.includes(k)).map(([k, l]) => h('option', { value: k }, l)));
    const diff = h('select', { 'aria-label': 'Difficulty', value: item.difficulty }, Object.entries(LEVEL).map(([k, l]) => h('option', { value: k }, l)));
    const material = materialInput(ws, item.material, { 'aria-label': 'Material' });
    const exLevel = exLevelSelect(item.level, { 'aria-label': 'Exercise level' });
    // the other topics the question covers: it shows in the bank under each of them
    const extra = inGroup ? null : uploadExtraTopics(subject, item.topics);
    const text = h('textarea', { 'aria-label': 'Question', value: item.text });
    const opts = [0, 1, 2, 3].map((i) => h('input', { type: 'text', value: item.options[i] || '', 'aria-label': 'Option ' + 'ABCD'[i] }));
    const optBox = h('div', { class: 'grid2' }, opts.map((o, i) => field('Option ' + 'ABCD'[i], o)));
    let timer;
    const later = () => { clearTimeout(timer); timer = setTimeout(sync, 200); };
    const mx = matrixEditor(item, later);
    const answer = h('input', { type: 'text', value: item.answer, 'aria-label': 'Correct answer' });
    const answerNote = h('div', { class: 'hint' });
    const preview = h('div', { class: 'preview', 'aria-live': 'polite' });
    const needsCrop = () => !!item.needs_crop || (!item.figure_id && !!item.has_figure);
    const autoCheck = () => !!(item.auto_crop && item.auto_crop.check);
    const pick = inGroup ? null : h('input', { type: 'checkbox', 'aria-label': 'Save this question', checked: !!item.topic_id && (!routed || !!item.ws_id) && !needsCrop() && !autoCheck() });
    const err = h('div', { class: 'error', role: 'alert' });
    const figBox = h('div');
    let fig = null;
    const makeFig = (id, whole) => {
      fig = figureControl(ws, id, (figureId) => api('POST', `/api/imports/${d.id}/figure`, { id: item.id, figure_id: figureId }),
        { scale: item.figure_scale, whole, wholeOption: true });
      put(figBox, fig.el);
    };
    if (!inGroup) makeFig(item.figure_id, item.figure_whole);
    const imageHint = needsCrop() && !inGroup ? h('p', { class: 'hint' },
      (item.picture_options ? 'The options are pictures. Press Crop the diagram and choose each option in turn under Cropping. '
        : 'This question has a diagram. Press Crop the diagram: box the whole question, then box the diagram, and Qrafted reads the text and options again around it. ') +
      (String(item.text || '').includes('[[DIAGRAM]]') ? '[[DIAGRAM]] marks where the diagram sits in the text; your crop goes there.' : '') +
      (item.figure_note ? ' (Diagram: ' + item.figure_note + ')' : '')) : null;
    // A diagram cut from the page comes two ways: the whole question as printed, or the diagram alone with the typed text.
    const cutChoice = !inGroup && item.question_figure_id && item.diagram_figure_id ? h('div', { class: 'seg cut-choice', role: 'group', 'aria-label': 'How the picture shows' },
      [['diagram', 'Typed text with the diagram alone', item.diagram_figure_id, false], ['whole', 'Whole question as one picture', item.question_figure_id, true]].map(([k, label, id, whole]) => {
        const b = h('button', { type: 'button', class: 'seg-btn', 'aria-pressed': String((item.figure_id === id)), onclick: async () => {
          if (!(await attempt(() => api('POST', `/api/imports/${d.id}/figure`, { id: item.id, figure_id: id })))) return;
          item.figure_id = id; item.figure_whole = whole;
          cutChoice.querySelectorAll('.seg-btn').forEach((x) => x.setAttribute('aria-pressed', String(x === b)));
          makeFig(id, whole);
          sync();
        } }, label);
        return b;
      })) : null;
    const card = h('article', { class: (inGroup ? 'rv sub' : 'rv') + (needsCrop() && !inGroup && ['pdf', 'photos'].includes(d.kind) ? ' needs-crop' : '') +
      (autoCheck() && !inGroup ? ' crop-check' : '') });
    // A note from the last save is about the question as it was: any change takes it away (Save checks again).
    const clearErr = () => { if (err.textContent) { err.textContent = ''; card.classList.remove('bad'); } };
    card.addEventListener('input', clearErr);
    card.addEventListener('change', clearErr);
    const sol = solutionField(ws, item, () => ({ qtype: qtype.value, text: text.value, options: opts.map((o) => o.value),
      left: mx.left(), right: mx.right(), answer: answer.value }), { minHeight: '3.5rem',
      onPicture: (figureId) => api('POST', `/api/imports/${d.id}/figure`, { id: item.id, figure_id: figureId, which: 'solution' }) });

    function sync() {
      optBox.hidden = NO_OPTIONS.includes(qtype.value);
      mx.el.hidden = qtype.value !== 'matrix';
      answerNote.textContent = answer.value.trim() ? answerHint(qtype.value) : 'No answer found. Optional, but papers will flag it.';
      answerNote.className = 'hint';
      const asPicture = !inGroup && item.figure_id && item.figure_whole;
      put(preview, asPicture ? h('p', { class: 'hint' }, 'In papers only the picture below shows, not this text. The typed text is kept for search.')
        : mathEditable(text.value || ' ', (v) => { text.value = v; text.dispatchEvent(new Event('input', { bubbles: true })); sync(); }),
        qtype.value === 'matrix' ? matrixNode(mx.left(), mx.right()) : null,
        NO_OPTIONS.includes(qtype.value) ? null : h('ul', { class: 'opts' }, opts.map((o, i) => h('li', {}, h('span', { class: 'opt-key' }, 'ABCD'[i] + '.'),
          mathEditable(o.value, (v) => { o.value = v; o.dispatchEvent(new Event('input', { bubbles: true })); sync(); }, 'span')))));
    }
    [qtype, text, answer, ...opts].forEach((el) => el.addEventListener('input', later));
    qtype.addEventListener('change', sync);
    sync();

    const source = d.kind === 'docx' && d.reader !== 'ai'
      ? h('a', { href: `/api/imports/${d.id}/source/0`, download: d.name }, 'Download the Word file')
      : d.kind === 'photos'
      ? h('a', { href: `/api/imports/${d.id}/source/${item.chunk}`, target: '_blank', rel: 'noopener', class: 'rv-source' },
        h('img', { src: `/api/imports/${d.id}/source/${item.chunk}`, alt: 'Source photo for this question' }))
      : h('a', { href: `/api/imports/${d.id}/source/${item.chunk}`, target: '_blank', rel: 'noopener' }, 'Open the source pages');
    const canCrop = !inGroup && ['pdf', 'photos'].includes(d.kind);
    const canReRead = () => ['mcq_single', 'mcq_multi', 'numerical', 'integer'].includes(qtype.value) && item.qtype === qtype.value;
    const figureStatus = needsCrop() ? chip(canCrop ? 'Crop the diagram' : 'Needs a figure', 'warn') : null;
    const undoBox = h('span');
    const cropDone = (stillNeeded) => {
      item.needs_crop = !!stillNeeded;
      if (item.auto_crop) { item.auto_crop.check = false; card.classList.remove('crop-check'); if (autoChip) { autoChip.textContent = 'Recropped by hand'; autoChip.classList.remove('warn'); } }
      if (stillNeeded) { sync(); count(); return; }
      if (cutChoice) cutChoice.parentElement.hidden = true;
      if (imageHint) imageHint.hidden = true;
      if (figureStatus) { figureStatus.textContent = 'Diagram cropped'; figureStatus.classList.remove('warn'); }
      card.classList.remove('needs-crop');
      crop.classList.remove('primary'); crop.textContent = 'Fix diagram crop';
      if (pick && topic.value) pick.checked = true;
      sync(); count();
    };
    const crop = canCrop ? h('button', { class: 'btn small crop-btn' + (needsCrop() ? ' primary' : ''), type: 'button', onclick: () => openDiagramLasso(d, item, (id, r) => {
      item.has_figure = false;
      if (r && r.inline && r.text) {  // the diagram sits in the middle of the text: it is placed there
        text.value = r.text; item.text = r.text;
      } else {
        item.figure_id = id; item.figure_whole = false; item.figure_scale = 0;
        makeFig(id, false);
      }
      cropDone(r && r.needs_crop);
    }, canReRead() ? (candidate) => {
      const before = { text: text.value, options: opts.map((o) => o.value) };
      text.value = candidate.text;
      candidate.options?.forEach((value, index) => { if (opts[index] && !NO_OPTIONS.includes(qtype.value)) opts[index].value = value; });
      sync();
      put(undoBox, h('button', { class: 'btn small', type: 'button', onclick: () => {
        text.value = before.text; before.options.forEach((v, i) => { opts[i].value = v; }); sync(); undoBox.replaceChildren();
      } }, 'Undo the re-read'));
    } : null, ['mcq_single', 'mcq_multi'].includes(item.qtype) ? (index, value, r) => {
      opts[index].value = value;
      item.options = opts.map((o) => o.value);
      cropDone(r.needs_crop);
    } : null) }, needsCrop() ? 'Crop the diagram' : item.auto_crop ? 'Recrop' : item.figure_id ? 'Fix diagram crop' : 'Crop diagram from source') : null;
    const optionsNote = item.picture_options ? chip('Options are pictures: crop each one', 'warn')
      : item.options_incomplete && !NO_OPTIONS.includes(item.qtype)
      ? chip(`Only ${item.options_incomplete} of 4 options found: check the source`, 'warn') : null;
    // A picture AI cut out: marked, with the reasons to look again when it is shaky, and a way to take it out.
    const auto = item.auto_crop && (item.auto_crop.figures || []).length ? item.auto_crop : null;
    const autoChip = auto && !inGroup ? chip(auto.check ? 'Auto-cropped: check it' + ((auto.flags || []).length ? ' (' + auto.flags.join(', ') + ')' : '')
      : 'Auto-cropped', auto.check ? 'warn' : '') : null;
    const removeAuto = auto && !inGroup ? h('button', { class: 'btn small', type: 'button', title: 'Take out the picture AI cut and crop it by hand',
      onclick: async () => {
        const r = await attempt(() => api('POST', `/api/imports/${d.id}/remove-auto-crop`, { id: item.id }));
        if (!r) return;
        if ((auto.figures || []).includes(item.figure_id)) { item.figure_id = null; makeFig(null, false); }
        text.value = r.text; item.text = r.text;
        r.options.forEach((v, i) => { if (opts[i]) opts[i].value = v; });
        item.options = r.options; item.needs_crop = true; item.has_figure = true; item.auto_crop = null;
        card.classList.remove('crop-check'); card.classList.add('needs-crop');
        if (autoChip) autoChip.remove();
        removeAuto.remove();
        if (crop) { crop.classList.add('primary'); crop.textContent = 'Crop the diagram'; }
        if (pick) pick.checked = false;
        sync(); count();
      } }, 'Remove AI crop') : null;
    const del = inGroup ? null : h('button', { class: 'btn small danger', type: 'button', title: 'Delete this question from the upload',
      onclick: () => { const c = cards.find((x) => x.id === item.id); if (c) deleteOne(c, [item.id], 'question'); } }, 'Delete');
    const star = inGroup ? null : starToggle();
    card.append(...[
      h('div', { class: 'rv-head' }, inGroup ? h('strong', {}, 'Question ' + inGroup) : h('label', { class: 'row', style: 'margin:0;font-weight:600' }, pick, 'Save'),
        star ? star.el : null,
        inGroup ? null : chip(item.label), item.number ? chip('Q. ' + item.number) : null,
        item.answer && item.answer_from === 'key' ? chip('Answer from the answer key') : null,
        item.answer && item.answer_from === 'ai' ? chip('Answer worked out by AI: check it', 'warn') : null,
        item.solution && item.solution_from === 'key' ? chip('Solution from the solutions section') : null,
        figureStatus, optionsNote, autoChip,
        inGroup ? null : topicChip(item),
        crop, removeAuto, undoBox, inGroup ? null : h('span', { class: 'small' }, source), del),
      h('div', { class: 'rv-grid' }, subject ? field('Subject', subject) : null, inGroup ? null : field('Topic', topic), field('Type', qtype), field('Difficulty', diff),
        field('Material', material.el), field('Exercise level', exLevel)),
      extra ? ((item.topics || []).length ? extra.el
        : h('details', { class: 'rv-more-topics' }, h('summary', { class: 'small' }, 'Covers other topics too?'), extra.el)) : null,
      field('Question', text), h('div', { class: 'row', style: 'margin:-.4rem 0 .6rem' }, formulaButton(text, sync)),
      h('div', { class: 'field' }, h('label', {}, 'How it looks (tap a formula to change it, no code needed)'), preview), mx.el, optBox,
      h('div', {}, field('Correct answer (optional)', answer), answerNote),
      cutChoice ? h('div', { class: 'field' }, h('label', {}, 'How the question shows'), cutChoice) : null,
      inGroup ? null : figBox, imageHint, sol.el, err].filter((n) => n != null && n !== false));
    const startTopic = String(item.topic_id || '');
    const startAnswer = String(item.answer || '');
    const concerns = () => reviewConcerns({
      text: text.value, topic: inGroup ? true : topic.value,
      topicGuessed: !inGroup && topic.value === startTopic && (!!item.topic_unsorted || ['nearby', 'closest'].includes(item.topic_how)),
      routed: !inGroup && routed, subject: subject ? subject.value : true,
      needsCrop: !inGroup && needsCrop(), cropCheck: !inGroup && autoCheck(),
      qtype: qtype.value, options: opts.map((o) => o.value), left: qtype.value === 'matrix' ? mx.left() : [], right: qtype.value === 'matrix' ? mx.right() : [],
      answer: answer.value, answerByAI: item.answer_from === 'ai' && answer.value.trim() === startAnswer.trim(),
      error: !!err.textContent });
    return {
      id: item.id, el: card, selected: () => (pick ? pick.checked : true), setError: (m) => { err.textContent = m; card.classList.toggle('bad', !!m); },
      star, concerns,
      get: () => ({ id: item.id, starred: star ? star.on() : false, topic_id: Number(topic.value) || null, ws_id: subject ? Number(subject.value) || null : null,
        qtype: qtype.value, difficulty: Number(diff.value),
        difficulty_ai: item.difficulty_ai && Number(diff.value) === item.difficulty, text: text.value,
        options: opts.map((o) => o.value), left: qtype.value === 'matrix' ? mx.left() : [], right: qtype.value === 'matrix' ? mx.right() : [],
        answer: answer.value, figure_id: fig ? fig.get() : null, material: material.get(), level: Number(exLevel.value),
        ...(extra ? { topics: extra.get() } : {}), ...sol.get() }),
      remove: () => { card.remove(); const i = cards.findIndex((c) => c.id === item.id); if (i >= 0) cards.splice(i, 1); },
    };
  }

  // Questions that share a paragraph are reviewed as one block and saved all together or not at all.
  function groupCard(items) {
    const first = items[0];
    const current = (items.find((i) => i.topic_id) || {}).topic_id || '';
    const topic = h('select', { 'aria-label': 'Topic', value: current }, h('option', { value: '' }, 'Choose a topic'),
      topicOptions(ws, { keep: current || null }));
    const subject = subjectPick(Object.assign({}, first, { topic_id: current || null }), topic);
    const text = h('textarea', { 'aria-label': 'Paragraph', value: first.passage, style: 'min-height:8rem' });
    const preview = h('div', { class: 'preview' });
    let timer;
    const paint = () => put(preview, text.value ? passageNode(text.value, null) : null);
    text.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(paint, 250); });
    paint();
    const groupFigBox = h('div');
    let fig;
    function setGroupFig(id) {
      fig = figureControl(ws, id, (figureId) => api('POST', `/api/imports/${d.id}/figure`, { id: first.id, figure_id: figureId }));
      put(groupFigBox, fig.el);
    }
    setGroupFig(first.figure_id);
    const crop = ['pdf', 'photos'].includes(d.kind) ? h('button', { class: 'btn small', type: 'button',
      onclick: () => openDiagramLasso(d, first, setGroupFig, null) }, 'Crop passage diagram') : null;
    const extra = uploadExtraTopics(subject, [...new Set(items.flatMap((it) => it.topics || []))]);
    const members = items.map((it, i) => reviewCard(it, i + 1));
    const pick = h('input', { type: 'checkbox', 'aria-label': 'Save this paragraph', checked: !!topic.value && items.length <= 6 });
    const err = h('div', { class: 'error', role: 'alert' });
    const star = starToggle();
    const card = h('article', { class: 'rv group', oninput: () => { err.textContent = ''; }, onchange: () => { err.textContent = ''; } },
      h('div', { class: 'rv-head' }, h('label', { class: 'row', style: 'margin:0;font-weight:600' }, pick, 'Save paragraph'), star ? star.el : null,
        chip(first.label), topicChip(first), chip('Paragraph with ' + items.length + ' question' + (items.length === 1 ? '' : 's')),
        first.has_figure ? chip('Needs a figure' + (first.figure_note ? ': ' + first.figure_note : ''), 'warn') : null,
        h('button', { class: 'btn small danger', type: 'button', title: 'Delete this paragraph and its questions from the upload',
          onclick: () => { const c = cards.find((x) => x.id === first.id); if (c) deleteOne(c, c.ids, 'paragraph'); } }, 'Delete paragraph')),
      subject ? field('Subject', subject) : null, field('Topic', topic),
      h('details', { open: extra.get().length > 0 }, h('summary', {}, 'Other topics'), extra.el),
      field('Paragraph', text), crop, groupFigBox, preview, err,
      h('div', { class: 'subs' }, members.map((m) => m.el)));
    const startTopic = String(current || '');
    const concerns = () => {
      const out = reviewConcerns({ text: text.value, topic: topic.value, answer: 'paragraph', qtype: 'subjective',
        topicGuessed: topic.value === startTopic && items.some((i) => i.topic_unsorted || ['nearby', 'closest'].includes(i.topic_how)),
        routed, subject: subject ? subject.value : true, error: !!err.textContent });
      if (first.has_figure && !fig.get()) out.push('needs a figure');
      if (items.length > 6) out.push('long paragraph');
      members.forEach((m, i) => m.concerns().forEach((c) => out.push(`Q${i + 1}: ${c}`)));
      return out;
    };
    return {
      id: first.id, get ids() { return members.map((m) => m.id); }, isGroup: true, el: card, selected: () => pick.checked, concerns,
      drop: (ids) => { for (let i = members.length - 1; i >= 0; i -= 1) {
        if (ids.includes(members[i].id)) { members[i].el.remove(); members.splice(i, 1); }
      } },
      setError: (m) => { err.textContent = m; card.classList.toggle('bad', !!m); }, star,
      get: () => ({ starred: star ? star.on() : false, topic_id: Number(topic.value) || null, ws_id: subject ? Number(subject.value) || null : null, text: text.value, figure_id: fig.get(),
        items: members.map((m) => Object.assign(m.get(), { topic_id: Number(topic.value) || null, topics: extra.get() })) }),
      remove: () => { card.remove(); const i = cards.findIndex((c) => c.id === first.id); if (i >= 0) cards.splice(i, 1); },
    };
  }

  function count() {
    const n = cards.filter((c) => c.selected()).length;
    summary.textContent = `${cards.length} waiting for review, ${n} selected.` + (d.saved ? ` ${d.saved} saved.` : '') +
      (d.duplicates_skipped ? ` ${d.duplicates_skipped} duplicate${d.duplicates_skipped === 1 ? '' : 's'} skipped automatically.` : '');
    const clean = cleanCards();
    const look = cards.length - cards.filter((c) => !c.concerns().length).length;
    summary.textContent += ` ${look} need${look === 1 ? 's' : ''} a look.`;
    saveBtn.textContent = `Save ${n} selected`;
    saveBtn.disabled = !n;
    cleanBtn.textContent = `Save ${clean.length} clean`;
    cleanBtn.disabled = !clean.length;
    lookBtn.textContent = lookOnly ? 'Show all questions' : `Needs a look (${look})`;
    skipBtn.disabled = !n;
    paintCropBar();
    if (!cards.length) {
      list.replaceChildren(h('div', { class: 'card empty' }, d.saved ? `Done. ${d.saved} question${d.saved === 1 ? '' : 's'} saved.` : 'Nothing to review.',
        h('div', { style: 'margin-top:1rem' }, h('a', { class: 'btn primary', href: `#/ws/${ws.id}/bank` }, 'See the question bank'))));
    }
  }

  // Saving goes to the server in batches (it takes at most 200 a time), so Select all then Save saves every one.
  // A batch that fails stops the run; its questions stay ticked, so pressing Save again tries them again.
  const SAVE_BATCH = 100;
  const saveBtn = h('button', { class: 'btn primary', type: 'button', onclick: () => saveCards(cards.filter((c) => c.selected()), saveBtn) }, 'Save selected');
  // Clean questions: nothing for a person to check (see reviewConcerns). One that was unticked by hand stays out.
  const cleanCards = () => cards.filter((c) => c.selected() && !c.concerns().length);
  const cleanBtn = h('button', { class: 'btn', type: 'button', title: 'Save every ticked question that has nothing to check: topic not guessed, all options found, diagram done, answer present and not worked out by AI',
    onclick: async () => {
      const done = await saveCards(cleanCards(), cleanBtn);
      if (done) showLook(true);
    } }, 'Save clean');
  // Needs a look: hide the clean questions. The list is sorted out when pressed (and after a save), not while typing,
  // so a card being fixed does not vanish under the pointer.
  let lookOnly = false;
  function showLook(on) {
    lookOnly = on;
    cards.forEach((c) => { c.el.hidden = on && !c.concerns().length; });
    lookBtn.setAttribute('aria-pressed', String(on));
    count();
  }
  const lookBtn = h('button', { class: 'btn small', type: 'button', 'aria-pressed': 'false', title: 'Show only the questions with something to check',
    onclick: () => showLook(!lookOnly) }, 'Needs a look');
  async function saveCards(all, btn) {
    if (!all.length) return false;
    btn.disabled = true;
    let ok = 0, bad = 0, skipped = 0, failed = 0;
    for (let start = 0; start < all.length; start += SAVE_BATCH) {
      const chosen = all.slice(start, start + SAVE_BATCH);
      if (all.length > SAVE_BATCH) btn.textContent = `Saving ${Math.min(start + chosen.length, all.length)} of ${all.length}\u2026`;
      let res;
      try {
        res = await api('POST', `/api/imports/${d.id}/save`, {
          items: chosen.filter((c) => !c.isGroup).map((c) => c.get()), groups: chosen.filter((c) => c.isGroup).map((c) => c.get()) });
      } catch (e) {
        failed = all.length - start;
        toast(`${ok ? `Saved ${ok}. ` : ''}${failed} could not be saved (${e.message}). They are still ticked: press Save again to try them.`, true);
        break;
      }
      const r = tally(chosen, res);
      ok += r.ok; bad += r.bad; skipped += r.skipped;
    }
    d.saved += ok;
    d.duplicates_skipped = (d.duplicates_skipped || 0) + skipped;
    await refreshWorkspaces();
    if (!failed) toast(`Saved ${ok} question${ok === 1 ? '' : 's'}.` + (skipped ? ` ${skipped} duplicate${skipped === 1 ? '' : 's'} skipped.` : '') + (bad ? ` ${bad} need attention, see the red notes.` : ''), bad > 0 && !ok);
    if (lookOnly) showLook(true); else count();
    return !failed;
  }
  function tally(chosen, res) {
    let ok = 0, bad = 0, skipped = 0;
    const byId = new Map(res.results.map((r) => [r.id, r]));
    chosen.forEach((c) => {
      const ids = c.isGroup ? c.ids : [c.id];
      const rs = ids.map((i) => byId.get(i)).filter(Boolean);
      if (!rs.length) return;
      const failed = rs.find((r) => !r.ok);
      const duplicates = rs.filter((r) => r.skipped === 'duplicate').length;
      skipped += duplicates;
      if (!failed) { ok += rs.length - duplicates; c.remove(); } else { bad += 1; c.setError(failed.error); }
      if (failed && duplicates) {
        // Keep the edits on the failed questions; only remove members the server already skipped.
        if (c.drop) c.drop(rs.filter((r) => r.skipped).map((r) => r.id));
      }
    });
    return { ok, bad, skipped };
  }
  const skipBtn = h('button', { class: 'btn', type: 'button', onclick: async () => {
    const chosen = cards.filter((c) => c.selected());
    if (!chosen.length || !confirm(`Delete ${chosen.length} question${chosen.length === 1 ? '' : 's'} from this upload? They will not be saved.`)) return;
    if (await attempt(() => api('POST', `/api/imports/${d.id}/skip`, { ids: chosen.flatMap((c) => (c.isGroup ? c.ids : [c.id])) }))) { chosen.forEach((c) => c.remove()); count(); }
  } }, 'Delete selected');
  // One question (or paragraph) deleted from the upload: it is not saved.
  async function deleteOne(c, ids, what) {
    if (!confirm(`Delete this ${what} from the upload? It will not be saved.`)) return;
    if (await attempt(() => api('POST', `/api/imports/${d.id}/skip`, { ids }))) { c.remove(); count(); toast(what[0].toUpperCase() + what.slice(1) + ' deleted.'); }
  }
  const setAll = (on) => { cards.forEach((c) => { c.el.querySelector('input[type=checkbox]').checked = on; }); count(); };

  // Reading in the background: show its progress, and offer the new questions once more are read.
  const readBox = h('div');
  const shownAtStart = d.items.length;
  async function follow(p) {
    const btn = h('button', { class: 'btn small', type: 'button', hidden: true, onclick: () => render() }, 'Show the new questions');
    const rest = h('button', { class: 'btn small', type: 'button', hidden: true, onclick: async () => {
      rest.disabled = true;
      try { follow(await api('POST', `/api/imports/${d.id}/read`, {})); } catch (err) { toast(err.message, true); rest.disabled = false; }
    } }, 'Read the rest');
    put(readBox, h('div', { class: 'banner', style: 'margin:1rem 0' }, ui.el, h('div', { class: 'row' }, btn, rest)));
    try {
      p = await followReading(d.id, ui, p, (now) => {
        btn.hidden = now.found <= shownAtStart;
        btn.textContent = now.running ? `Show ${now.found - shownAtStart} new question${now.found - shownAtStart === 1 ? '' : 's'}` : 'Show the new questions';
      });
    } catch (err) { ui.say(err.message); }
    rest.hidden = !p || (p.done || []).length >= p.chunks;
    if (p && !p.running && (p.done || []).length >= p.chunks && p.found <= shownAtStart) readBox.replaceChildren();
  }
  if (unread > 0 && d.reader === 'ai') {
    api('GET', `/api/imports/${d.id}/progress`).then((p) => {
      if (p.running) return follow(p);
      put(readBox, h('div', { class: 'banner', style: 'margin:1rem 0' }, h('div', { class: 'row spread' },
        h('span', {}, (p.state === 'stopped' && p.message ? p.message + ' ' : '') +
          `${unread} part${unread === 1 ? '' : 's'} of this upload ${unread === 1 ? 'has' : 'have'} not been read yet.`),
        h('button', { class: 'btn small', type: 'button', onclick: async (e) => {
          e.target.disabled = true;
          try { follow(await api('POST', `/api/imports/${d.id}/read`, {})); } catch (err) { toast(err.message, true); e.target.disabled = false; }
        } }, 'Read the rest'))));
    }).catch(() => {});
  }
  // A separate answer key (PDF, Word or photo): its answers, hints and solutions are matched to the questions by
  // section and number on the server. The list is not reloaded by itself, so edits made here are not lost.
  const keyBox = h('div');
  const keyInput = h('input', { type: 'file', accept: '.pdf,.docx,image/jpeg,image/png,image/webp', hidden: true, onchange: async () => {
    const f = keyInput.files[0];
    keyInput.value = '';
    if (!f) return;
    keyBtn.disabled = true;
    keyBtn.textContent = 'Reading the answer key\u2026';
    try {
      const r = await uploadCall(`/api/imports/${d.id}/answer-key?name=${encodeURIComponent(f.name)}`, f);
      put(keyBox, h('div', { class: 'banner', style: 'margin:1rem 0' }, h('div', { class: 'row spread' },
        h('span', {}, `Read ${r.added} answer${r.added === 1 ? '' : 's'} from ${f.name}. ${r.answers_from_key || 0} question${r.answers_from_key === 1 ? ' has its' : 's have their'} answer from a key now.` +
          (r.unmatched_count ? ` ${r.unmatched_count} found no question: ${(r.unmatched || []).slice(0, 12).join(', ')}${r.unmatched_count > 12 ? ' and more' : ''}.` : '')),
        h('button', { class: 'btn small primary', type: 'button', title: 'Save or finish your edits first: reloading shows the list as the server has it',
          onclick: () => render() }, 'Show the answers'))));
    } catch (e) { toast(e.message, true); }
    keyBtn.disabled = false;
    keyBtn.textContent = 'Add answer key';
  } });
  const keyBtn = h('button', { class: 'btn small', type: 'button', title: 'A separate answer key, or hints and solutions, as a PDF, Word file or photo',
    onclick: () => keyInput.click() }, 'Add answer key');
  // Questions with a diagram wait for the teacher to crop it.
  const cropBar = h('div', { class: 'banner warn', style: 'margin:1rem 0', hidden: true });
  function paintCropBar() {
    const shaky = [...list.querySelectorAll('.rv.crop-check')];
    const crops = [...list.querySelectorAll('.rv.needs-crop')];
    const waiting = [...shaky, ...crops];  // the shaky AI crops first, as they may be wrong
    cropBar.hidden = !waiting.length;
    if (!waiting.length) return;
    const parts = [];
    if (shaky.length) parts.push(`${shaky.length} picture${shaky.length === 1 ? '' : 's'} cut out by AI ${shaky.length === 1 ? 'looks' : 'look'} shaky: check ${shaky.length === 1 ? 'it' : 'them'} first, and Recrop if needed.`);
    if (crops.length) parts.push(`${crops.length} question${crops.length === 1 ? ' needs its' : 's need their'} diagram cropped by hand.`);
    put(cropBar, h('div', { class: 'row spread' },
      h('span', {}, parts.join(' ')),
      h('button', { class: 'btn small', type: 'button', onclick: () => {
        waiting[0].scrollIntoView({ behavior: 'smooth', block: 'start' });
        const b = waiting[0].querySelector('.crop-btn');
        if (b) b.focus({ preventScroll: true });
      } }, 'Go to the next one')));
  }

  const seenGroups = new Set();
  d.items.forEach((item) => {
    let c;
    if (item.passage_key) {
      if (seenGroups.has(item.passage_key)) return;
      seenGroups.add(item.passage_key);
      c = groupCard(d.items.filter((i) => i.passage_key === item.passage_key));
    } else c = reviewCard(item);
    cards.push(c); list.append(c.el);
  });
  list.addEventListener('change', count);

  body.append(
    h('div', { class: 'row spread' }, h('div', {}, h('h2', {}, 'Review: ' + d.name),
      h('p', { class: 'muted', style: 'margin:.2rem 0 0' }, (d.source === 'pyq' ? 'Past-year paper' : 'Your own questions') + (d.source_ref ? ', ' + d.source_ref : '') + '. Nothing is saved until you press Save.')),
    h('div', { class: 'row' }, keyBtn, keyInput, h('a', { class: 'btn small', href: `#/add/${ws.id}` }, 'Back'))),
    readReport(d), keyBox,
    readBox, cropBar,
    h('div', { class: 'row', style: 'margin:1rem 0' }, saveBtn, cleanBtn, lookBtn, skipBtn,
      can(ws, 'review_questions') ? h('button', { class: 'btn', type: 'button', title: 'Star every selected question before saving',
        onclick: () => { const chosen = cards.filter((c) => c.selected() && c.star); chosen.forEach((c) => c.star.set(true)); toast(chosen.length ? `${chosen.length} starred. Save them to keep the stars.` : 'Select the questions first.', !chosen.length); } },
      '\u2606 Star selected') : null,
      h('button', { class: 'btn small', type: 'button', onclick: () => setAll(true) }, 'Select all'),
      h('button', { class: 'btn small', type: 'button', onclick: () => setAll(false) }, 'Select none'),
      h('span', { style: 'margin-left:auto' }, summary)),
    list);
  count();
}

async function tabGenerate(ws, body, sectionParam) {
  let matHook = null; // repaints the material line when the section counts change
  const chosenBatches = bankBatches(ws);
  const [stats, mine] = await Promise.all([api('GET', `/api/ws/${ws.id}/paper-counts${chosenBatches.length ? '?batches=' + chosenBatches.join(',') : ''}`),
    api('GET', '/api/my/exams').catch(() => ({ sections: [] }))]);
  const open = mine.sections.filter((s) => s.workspace_id === ws.id && !s.submitted && s.days_left >= 0);
  // Every paper is made for a scheduled exam: with none open, there is nothing to make yet.
  if (!open.length) {
    body.append(h('div', { class: 'card stack' }, h('h2', {}, 'Make a paper'),
      h('p', {}, 'No exam needs a paper from this bank right now.'),
      h('p', { class: 'muted' }, 'Papers are made for exams. Your admin schedules them under Admin, Exams; they then appear here and on your start page.'),
      state.user.admin ? h('div', {}, h('a', { class: 'btn primary', href: '#/admin/exams' }, 'Schedule an exam')) : null));
    return;
  }
  const lib = stats.library || { available: false, total: 0, topics: {} };
  const useLib = lib.available && lib.total > 0 && state.useLibrary !== false;
  // Counts per topic and type: the bank, plus the PYQ library when it is switched on.
  const byTopic = Object.fromEntries(stats.topics.map((t) => [t.topic_id, JSON.parse(JSON.stringify(t.types))]));
  if (useLib) {
    Object.entries(lib.topics).forEach(([tid, types]) => {
      const mine = byTopic[tid] || (byTopic[tid] = {});
      Object.entries(types).forEach(([qt, x]) => {
        const m = mine[qt] || (mine[qt] = { fresh: 0, used: 0, set_aside: 0, levels: { 1: 0, 2: 0, 3: 0 } });
        ['fresh', 'used', 'set_aside'].forEach((k) => { m[k] += x[k]; });
        [1, 2, 3].forEach((l) => { m.levels[l] = (m.levels[l] || 0) + (x.levels[l] || 0); });
      });
    });
  }
  const libToggle = lib.available && lib.total > 0 ? h('label', { class: 'lib-toggle' },
    h('input', { type: 'checkbox', checked: useLib, onchange: (e) => { state.useLibrary = e.target.checked; body.replaceChildren(); tabGenerate(ws, body, examSelect.value); } }),
    h('span', {}, h('strong', {}, 'Also use the PYQ library'), h('span', { class: 'small muted' },
      ` ${lib.total} past-year question${lib.total === 1 ? '' : 's'} for your institute's exams. They are not copied into your bank; the paper only points at them, and they follow the same no-repeat rules.`))) : null;
  // Only the formats for this bank's exam (and formats tied to no exam).
  const tplFor = state.templates.filter((t) => fitsExam(t, ws.exam));
  const tplSelect = h('select', {}, (tplFor.length ? tplFor : state.templates).map((t) => h('option', { value: t.id }, t.name)));
  const title = h('input', { type: 'text', value: `${ws.name} test` });
  // The batches the paper is for: none of their used questions is picked, and finalizing counts it for each of them.
  const batchBox = h('div', { class: 'stack', style: 'gap:.3rem' },
    batchPicker(ws, chosenBatches, (ids) => { state.bankBatches[ws.id] = ids; body.replaceChildren(); tabGenerate(ws, body, examSelect.value); },
      { label: 'Batches for this paper' }),
    h('div', { class: 'hint' }, chosenBatches.length ? 'Counts below are for these batches together: a question any of them has had counts as used.'
      : 'Choose one or more batches. Counts below show every question as fresh until you do.'));
  const batchField = field('For batches', batchBox);
  // A paper for an exam uses the exam's format; finalizing it submits it to the admin.
  const examSelect = h('select', {}, open.map((s) => h('option', { value: s.id }, `${s.exam}, ${ws.subject} (${s.exam_date})`)));
  const examNote = h('div', { class: 'hint' });
  // The pattern's preset and the sections that are on (patterns with toggles). An exam fixes both.
  let preset = '';
  let onList = null;
  const examSec = () => open.find((s) => String(s.id) === examSelect.value);
  function applyExam() {
    const sec = examSec();
    tplSelect.disabled = !!sec;
    if (sec) {
      const tt = state.templates.find((t) => t.id === sec.template_id);
      if (tt && ![...tplSelect.options].some((o) => o.value === String(tt.id))) tplSelect.append(h('option', { value: tt.id }, tt.name));
      if (tt) tplSelect.value = String(sec.template_id);
      title.value = `${sec.exam}: ${ws.subject}`;
      preset = sec.layout && sec.layout.preset !== null && sec.layout.preset !== undefined ? String(sec.layout.preset) : '';
      onList = sec.layout && sec.layout.on ? sec.layout.on : null;
    } else if (tplSelect.disabled === false && examSelect.dataset.was) {
      preset = ''; onList = null;  // leaving an exam: back to the plain pattern
    }
    examSelect.dataset.was = sec ? '1' : '';
    examNote.textContent = sec ? `Format ${sec.template}${sec.preset ? ', ' + sec.preset : ''}, batches ${sec.batch}. Send it for review when it is ready.` : '';
    batchField.hidden = !!sec;
  }
  if (sectionParam && open.some((s) => String(s.id) === String(sectionParam))) examSelect.value = String(sectionParam);
  else examSelect.value = sectionParam === '' || !open.length ? '' : String(open[0].id);  // the next exam paper you have to make
  const rowsBox = h('div');
  const availBox = h('div', { class: 'avail' });
  const err = h('div', { class: 'error', role: 'alert' });
  const picks = new Map();
  const prios = new Map();  // topic id -> 1 low, 2 normal, 3 high
  const PRIORITIES = [[1, 'Low'], [2, 'Normal'], [3, 'High']];
  const pickedLine = h('span', { class: 'chip' });
  let rows = [];

  const typeStats = (tid, qtype) => (byTopic[tid] || {})[qtype] || { fresh: 0, used: 0, levels: { 1: 0, 2: 0, 3: 0 } };
  const total = (tid, qtype) => { const t = typeStats(tid, qtype); return t.fresh + t.used; };
  const levelTotal = (tid, qtype, level) => (typeStats(tid, qtype).levels || {})[level] || 0;

  // Topics by chapter (Unsorted and topics outside the institute's exams cannot be used). A chapter box picks
  // all of its topics that have questions; chapters with no questions yet are tucked away below.
  const chapters = new Map();
  ws.topics.filter((t) => t.active && t.kind !== 'unsorted').forEach((t) => {
    const label = t.chapter || (t.kind === 'custom' ? 'Your own topics' : 'Other');
    if (!chapters.has(label)) chapters.set(label, []);
    chapters.get(label).push(t);
  });
  const hasQs = (tid) => Object.values(byTopic[tid] || {}).some((x) => x.fresh + x.used > 0);
  function topicPick(t) {
    const ty = byTopic[t.id] || {};
    const has = hasQs(t.id);
    const s = (k) => (ty[k] ? ty[k].fresh : 0);
    const summary = Object.keys(SECTION_TYPE).filter((k) => s(k)).map((k) => `${s(k)} ${SECTION_TYPE[k].toLowerCase()}`).join(', ');
    const cb = h('input', { type: 'checkbox', disabled: !has, onchange: () => { paintPriorities(); updateAvail(); paintChapters(); } });
    picks.set(t.id, cb);
    const prio = h('div', { class: 'topic-prio', hidden: true }, priorityPicker(t.id));
    prioBoxes.set(t.id, prio);
    return h('div', { class: 'topic-pick' + (has ? '' : ' off') },
      h('label', { class: 'topic-pick-main' }, cb, h('span', { class: 'grow' },
        h('strong', {}, t.name),
        h('div', { class: 'small muted' }, has ? (summary ? summary + ' fresh' : 'everything used this round') : 'no questions yet'))),
      prio);
  }
  const prioBoxes = new Map();  // topic id -> its Low / Normal / High buttons, shown once the topic is picked
  const chapterBoxes = [];
  function chapterBlock(label, ts) {
    const grid = h('div', { class: 'topics-grid' }, ts.map(topicPick));
    const usable = ts.filter((t) => hasQs(t.id)).map((t) => t.id);
    const all = h('input', { type: 'checkbox', disabled: !usable.length, 'aria-label': 'Whole chapter: ' + label, onchange: () => {
      usable.forEach((tid) => { picks.get(tid).checked = all.checked; });
      paintPriorities(); updateAvail(); paintChapters();
    } });
    const fresh = ts.reduce((sum, t) => sum + Object.values(byTopic[t.id] || {}).reduce((a, x) => a + (x.fresh || 0), 0), 0);
    const info = h('span', { class: 'chap-info small muted' });
    const meter = h('span', { class: 'chap-meter' }, h('span', {}));
    chapterBoxes.push({ all, usable, info, meter, total: ts.length });
    const box = h('details', { class: 'chapter-card' },
      h('summary', {}, h('span', { class: 'chap-check', onclick: (e) => e.stopPropagation() }, all),
        h('span', { class: 'chap-name' }, label), info,
        h('span', { class: 'chap-fresh small' }, `${fresh} fresh`), meter),
      grid);
    return box;
  }
  function paintChapters() {
    chapterBoxes.forEach(({ all, usable, info, meter, total }) => {
      const n = usable.filter((tid) => picks.get(tid).checked).length;
      all.checked = !!usable.length && n === usable.length;
      all.indeterminate = n > 0 && n < usable.length;
      info.textContent = n ? `${n} of ${total} topic${total === 1 ? '' : 's'} picked` : `${total} topic${total === 1 ? '' : 's'}`;
      meter.firstChild.style.width = (usable.length ? Math.round((100 * n) / usable.length) : 0) + '%';
      meter.closest('.chapter-card').classList.toggle('picked', n > 0);
    });
  }
  const withQs = [...chapters].filter(([, ts]) => ts.some((t) => hasQs(t.id)));
  const without = [...chapters].filter(([, ts]) => !ts.some((t) => hasQs(t.id)));
  const topicBox = h('div', { class: 'stack' },
    withQs.length ? withQs.map(([label, ts]) => chapterBlock(label, ts)) : h('p', { class: 'muted' }, 'No questions in the bank yet.'),
    without.length ? h('details', {}, h('summary', { class: 'muted' }, `${without.length} chapter${without.length === 1 ? '' : 's'} with no questions yet`),
      h('div', { class: 'stack', style: 'margin-top:.6rem' }, without.map(([label, ts]) => chapterBlock(label, ts)))) : null);

  function spec() {
    const sec = examSec();
    if (sec && sec.template_spec) return sec.template_spec;  // the exam's format, even one no longer offered
    const t = state.templates.find((x) => x.id === Number(tplSelect.value));
    return t ? t.spec : { sections: [] };
  }
  const resolved = () => resolvePattern(spec(), ws.subject_key, preset, onList);
  function selectedTopics() { return [...picks].filter(([, cb]) => cb.checked).map(([id]) => id); }

  function priorityPicker(tid) {
    const current = prios.get(tid) || 2;
    const box = h('div', { class: 'seg', role: 'group', 'aria-label': 'Priority' });
    const buttons = PRIORITIES.map(([value, label]) => h('button', { type: 'button', class: 'seg-btn',
      'aria-pressed': String(value === current),
      onclick: () => {
        prios.set(tid, value);
        buttons.forEach((b, i) => b.setAttribute('aria-pressed', String(PRIORITIES[i][0] === value)));
      } }, label));
    box.append(...buttons);
    return box;
  }
  function paintPriorities() {
    const chosen = new Set(selectedTopics());
    prioBoxes.forEach((el, tid) => { el.hidden = !chosen.has(tid); });
    pickedLine.textContent = chosen.size ? `${chosen.size} topic${chosen.size === 1 ? '' : 's'} picked` : 'No topics picked yet';
  }

  // The format's difficulty mix decides the starting numbers in step 3.
  function splitMix(n, mix) {
    const weights = [1, 2, 3].map((k) => Number((mix || {})[k]) || 0);
    const sum = weights.reduce((a, b) => a + b, 0) || 1;
    const raw = weights.map((w) => (n * w) / sum);
    const base = raw.map(Math.floor);
    let left = n - base.reduce((a, b) => a + b, 0);
    const order = [0, 1, 2].sort((a, b) => (raw[b] - base[b]) - (raw[a] - base[a]));
    for (let i = 0; left > 0 && i < 3; i += 1) { base[order[i]] += 1; left -= 1; }
    return base;
  }

  const layoutBox = h('div', { class: 'stack' });
  function drawLayout() {
    const sp = spec();
    const locked = !!examSec();
    const parts = [];
    if ((sp.presets || []).length) {
      const pick = h('select', { disabled: locked, 'aria-label': 'Paper preset', onchange: () => { preset = pick.value; onList = null; drawSections(); } },
        h('option', { value: '' }, 'All sections (standard)'), sp.presets.map((p, i) => h('option', { value: String(i) }, p.name)));
      pick.value = preset;
      parts.push(field('Preset', pick, 'Fills the sections, counts and marks of that year\'s official paper. Switch sections on or off below.'));
    }
    layoutBox.replaceChildren(...parts);
  }

  function toggleSection(idx, turnOn) {
    const now = resolved().filter((x) => x.on).map((x) => x.idx);
    const next = turnOn ? [...new Set(now.concat([idx]))] : now.filter((i) => i !== idx);
    if (!next.length) { toast('Keep at least one section on.', true); drawSections(); return; }
    onList = next.sort((a, b) => a - b);
    drawSections();
  }

  function drawSections() {
    rows = [];
    const s = spec();
    const secs = resolved();
    const locked = !!examSec();
    const toggles = !!s.toggles;
    const tbody = h('tbody');
    secs.forEach((sec) => {
      const sw = toggles ? h('input', { type: 'checkbox', class: 'switch', role: 'switch', checked: sec.on,
        'aria-label': `${sec.name} on or off`, onchange: (e) => toggleSection(sec.idx, e.target.checked) }) : null;
      if (!sec.on) {
        tbody.append(h('tr', { class: 'sec-off' }, h('td', {}, h('strong', {}, sec.name)),
          h('td', { class: 'small muted' }, SECTION_TYPE[sec.qtype]), h('td', { colspan: 4, class: 'small muted' }, 'Off'),
          h('td', { class: 'small muted' }, marksLine(sec))));
        return;
      }
      const start = splitMix(sec.count, s.difficulty_mix);
      const nums = start.map((value, k) => h('input', { type: 'number', min: 0, max: 200, value,
        'aria-label': `${sec.name}: ${LEVEL[k + 1].toLowerCase()} ${sec.qtype === 'comprehension' ? 'paragraphs' : 'questions'}`, oninput: updateAvail }));
      const totalCell = h('span', { class: 'diff-total' }, start.reduce((a, b) => a + b, 0));
      rows.push({ idx: sec.idx, sec, nums, totalCell });
      tbody.append(h('tr', {}, h('td', {}, h('strong', {}, sec.name)),
        h('td', { class: 'small muted' }, SECTION_TYPE[sec.qtype] + (sec.qtype === 'comprehension' ? ` (about ${perUnit(sec)} questions each)` : '')),
        nums.map((n) => h('td', {}, n)), h('td', {}, totalCell),
        h('td', { class: 'small muted' }, marksLine(sec))));
    });
    const heads = ['Section', 'Type', 'Easy', 'Medium', 'Hard', 'Total', 'Marking'];
    drawLayout();
    const switches = toggles ? h('div', { class: 'sec-switches' }, secs.map((sec) => h('label', { class: 'sec-switch' + (sec.on ? ' on' : '') },
      h('input', { type: 'checkbox', class: 'switch', role: 'switch', checked: sec.on, 'aria-label': `${sec.name} on or off`,
        onchange: (e) => toggleSection(sec.idx, e.target.checked) }),
      h('span', { class: 'grow' }, h('strong', {}, sec.name), h('span', { class: 'small muted' },
        sec.on ? `${SECTION_TYPE[sec.qtype]}, ${sec.count} ${sec.qtype === 'comprehension' ? 'paragraphs' : 'questions'}` : 'Off: its questions go to the sections still on'))))) : null;
    put(rowsBox, layoutBox, switches, h('div', { style: 'overflow-x:auto' }, h('table', {},
      h('thead', {}, h('tr', {}, heads.map((x) => h('th', {}, x)))), tbody)),
    h('p', { class: 'pattern-total' }, totalLine),
    h('p', { class: 'hint' }, 'The paper takes exactly these numbers when the bank has them.'
      + (toggles ? ' Switching a section off moves its questions to the sections still on, so the paper keeps its size.' : '')
      + (secs.some((x) => x.on && x.qtype === 'comprehension') ? ' In a paragraph section the numbers count paragraphs, and each paragraph brings all of its questions.' : '')));
    updateAvail();
  }
  const totalLine = h('span');

  function readRow(i) {
    return rows[i].nums.map((n) => Math.max(0, Math.floor(Number(n.value) || 0)));
  }

  function updateAvail() {
    const chosen = selectedTopics();
    let qs = 0, marks = 0;
    rows.forEach((row, i) => {
      const n = readRow(i).reduce((a, b) => a + b, 0);
      row.totalCell.textContent = n;
      qs += n * perUnit(row.sec);
      marks += sectionMarks(row.sec, n * perUnit(row.sec));
    });
    const about = rows.some((r) => r.sec.qtype === 'comprehension') ? 'about ' : '';
    totalLine.textContent = `Total: ${about}${qs} question${qs === 1 ? '' : 's'}, ${about}${marks} marks.`;
    if (matHook) matHook();
    if (!chosen.length) {
      availBox.replaceChildren(h('div', {}, 'Choose topics to see how many questions the bank can supply.'));
      return;
    }
    availBox.replaceChildren(...rows.map(({ sec }, i) => {
      const counts = readRow(i);
      const want = counts.reduce((a, b) => a + b, 0);
      const cap = chosen.reduce((s, tid) => s + total(tid, sec.qtype), 0);
      const levelCap = [1, 2, 3].map((lv) => chosen.reduce((s, tid) => s + levelTotal(tid, sec.qtype, lv), 0));
      const short = [1, 2, 3].filter((lv) => counts[lv - 1] > levelCap[lv - 1]);
      const unit = sec.qtype === 'comprehension' ? ' paragraph' + (want === 1 ? '' : 's') : '';
      let line = `${sec.name}: ${want}${unit} wanted, ${cap} available`;
      if (want > cap) line += ' \u2014 the paper will be short';
      else if (short.length) line += ` \u2014 not enough ${short.map((lv) => LEVEL[lv].toLowerCase()).join(' or ')} questions`;
      return h('div', { class: short.length || want > cap ? 'bad' : '' }, line + '.');
    }));
  }

  tplSelect.addEventListener('change', () => { preset = ''; onList = null; drawSections(); paintPriorities(); });

  // Step 3: how many questions from each material (5 from Narayana, 5 PYQ...), or the error bank alone.
  const mats = (stats.materials || []).map((m) => Object.assign({}, m));
  if (useLib) {
    const pyq = mats.find((m) => m.name === 'PYQ') || (mats.push({ name: 'PYQ', fresh: 0, used: 0, set_aside: 0 }), mats[mats.length - 1]);
    pyq.library = lib.total;
  }
  const named = mats.filter((m) => m.name);
  const matInputs = new Map();
  const matLine = h('p', { class: 'small' });
  const paintMatLine = () => {
    const asked = [...matInputs.values()].reduce((a, i) => a + Math.max(0, Math.floor(Number(i.value) || 0)), 0);
    const paperTotal = rows.reduce((a, row, i) => a + readRow(i).reduce((x, y) => x + y, 0), 0);
    matLine.className = 'small' + (asked > paperTotal ? ' bad' : '');
    matLine.textContent = !asked ? 'Left empty, the paper takes questions from any material.'
      : asked > paperTotal ? `${asked} asked from materials, but the paper has ${paperTotal} questions. Lower a count.`
        : `${asked} of ${paperTotal} questions by material; the other ${paperTotal - asked} come from any material.`;
  };
  const matTable = named.length ? h('div', { class: 'mat-mix' }, named.map((m) => {
    const inp = h('input', { type: 'number', min: 0, step: 1, inputmode: 'numeric', placeholder: '0', 'aria-label': `Questions from ${m.name}`, oninput: paintMatLine });
    matInputs.set(m.name, inp);
    const have = m.fresh + m.used + (m.library || 0);
    return h('label', { class: 'mat-row' }, h('span', { class: 'grow' }, h('strong', {}, m.name),
      h('span', { class: 'small muted' }, ` ${have} in the bank${m.library ? ' and the PYQ library' : ''}, ${m.fresh + (m.library || 0)} fresh`)), inp);
  })) : h('p', { class: 'muted small' }, 'Tag questions with their material (Narayana, MTG, PYQ...) when you add them, and you can choose how many come from each here.');
  const eb = stats.error_bank || { total: 0, fresh: 0 };
  const ebBox = h('input', { type: 'checkbox', disabled: !eb.total });
  const ebField = h('label', { class: 'lib-toggle' }, ebBox, h('span', {}, h('strong', {}, 'Only questions from the error bank'),
    h('span', { class: 'small muted' }, eb.total ? ` ${eb.total} question${eb.total === 1 ? '' : 's'} that half or more of the students got wrong in an online test. Good for revision before exams. They can also come up in any normal paper.`
      : ' Empty for now. A question goes there when half or more of the students get it wrong in an online test.')));
  ebBox.addEventListener('change', () => { matTable.hidden = ebBox.checked; matLine.hidden = ebBox.checked; });
  paintMatLine();
  matHook = paintMatLine;
  // Taught so far: start with only the chapters every batch of this paper has finished (ticked on Subjects and topics).
  const taughtNote = h('div', { class: 'taught-note', hidden: true });
  function taughtChapters() {
    const sec = examSec();
    const bids = (sec ? sec.batch_ids : chosenBatches) || [];
    const lists = bids.map((b) => (stats.taught || {})[String(b)] || []);
    if (!lists.length || lists.some((l) => !l.length)) return null;
    return lists.reduce((a, l) => a.filter((c) => l.includes(c)));
  }
  function applyTaught(auto) {
    const chs = taughtChapters();
    if (!chs) { taughtNote.hidden = true; return; }
    const ids = ws.topics.filter((t) => t.active && t.kind !== 'unsorted' && chs.includes(t.chapter) && hasQs(t.id)).map((t) => t.id);
    if (auto && selectedTopics().length) return;
    picks.forEach((cb, tid) => { cb.checked = !cb.disabled && ids.includes(tid); });
    paintPriorities(); updateAvail(); paintChapters();
    const sec = examSec();
    put(taughtNote, icon('check'), h('span', { class: 'grow' }, `Started with the ${chs.length} chapter${chs.length === 1 ? '' : 's'} taught so far to ${sec ? sec.batch : 'these batches'}.`,
      ids.length ? '' : ' None of their topics has questions yet.', ' Change the picks freely.'));
    taughtNote.hidden = false;
  }
  const taughtBtn = h('button', { class: 'btn small', type: 'button', onclick: () => applyTaught(false) }, 'Taught so far');
  examSelect.addEventListener('change', () => { applyExam(); drawSections(); paintPriorities(); taughtBtn.hidden = !taughtChapters(); applyTaught(false); });
  applyExam();
  drawSections();
  paintPriorities();
  taughtBtn.hidden = !taughtChapters();
  applyTaught(true);

  body.append(h('form', { class: 'stack', onsubmit: async (ev) => {
    ev.preventDefault();
    err.textContent = '';
    const topic_ids = selectedTopics();
    if (!topic_ids.length) { err.textContent = 'Choose at least one topic in step 1.'; return; }
    const cnt = {}, levels = {};
    rows.forEach((row, i) => {
      const nums = readRow(i);
      levels[row.idx] = { easy: nums[0], medium: nums[1], hard: nums[2] };
      cnt[row.idx] = nums.reduce((a, b) => a + b, 0);
    });
    const layout = { preset: preset === '' ? null : Number(preset), on: spec().toggles ? resolved().filter((x) => x.on).map((x) => x.idx) : null };  // sent with an exam too: the maker may switch sections
    if (!Object.values(cnt).some((n) => n > 0)) { err.textContent = 'Ask for at least one question in step 2.'; return; }
    if (!examSelect.value && !chosenBatches.length) { err.textContent = 'Choose the batch or batches this paper is for.'; return; }
    const priorities = {};
    topic_ids.forEach((tid) => { priorities[tid] = prios.get(tid) || 2; });
    try {
      const r = await api('POST', `/api/ws/${ws.id}/generate`, { template_id: Number(tplSelect.value), topic_ids,
        counts: cnt, levels, layout, priorities, title: title.value, library: useLib,
        batch_ids: chosenBatches, error_bank_only: ebBox.checked,
        materials: ebBox.checked ? {} : Object.fromEntries([...matInputs].map(([k, i]) => [k, Math.max(0, Math.floor(Number(i.value) || 0))]).filter(([, n]) => n)),
        exam_section_id: examSelect.value ? Number(examSelect.value) : null });
      location.hash = '#/paper/' + r.paper_id;
    } catch (e) { err.textContent = e.message; }
  } },
  h('h2', {}, 'Make a paper'),
  h('p', { class: 'muted' }, 'Two steps: the topics and how much each matters, then the sections and how many easy, medium and hard questions you want.'),
  h('div', { class: 'card stack' }, field('Exam paper to make', examSelect, 'Only the exam papers you have to make for this subject.'), examNote),
  batchField,
  h('div', { class: 'grid2' }, field('Paper format', tplSelect, ws.exam ? `Formats for ${EXAM_SHORT[ws.exam] || ws.exam} papers, set up under Paper formats.` : 'Formats are set up by your admin.'), field('Title', title)),
  h('section', { class: 'step' }, h('div', { class: 'step-head' },
    h('span', { class: 'step-no' }, '1'), h('h2', {}, 'Choose topics'), pickedLine,
    h('div', { class: 'row', style: 'margin-left:auto' }, taughtBtn,
      h('button', { class: 'btn small', type: 'button', onclick: () => { picks.forEach((cb) => { if (!cb.disabled) cb.checked = true; }); paintPriorities(); updateAvail(); paintChapters(); } }, 'Select all'),
      h('button', { class: 'btn small', type: 'button', onclick: () => { picks.forEach((cb) => { cb.checked = false; }); paintPriorities(); updateAvail(); paintChapters(); } }, 'Clear'))),
    taughtNote, libToggle,
    h('p', { class: 'small muted' }, 'Open a chapter to pick its topics. A picked topic gets Low, Normal or High: a high one takes more of the paper.'),
    topicBox),
  h('section', { class: 'step' }, h('div', { class: 'step-head' },
    h('span', { class: 'step-no' }, '2'), h('h2', {}, 'Sections and how many easy, medium and hard questions')),
    rowsBox),
  availBox,
  h('section', { class: 'step' }, h('div', { class: 'step-head' },
    h('span', { class: 'step-no' }, '3'), h('h2', {}, 'Where the questions come from'), h('span', { class: 'small muted' }, 'optional')),
    ebField, matTable, matLine,
    /jee/i.test(ws.exam || '') ? h('p', { class: 'hint' }, 'Exercise levels: a JEE Main paper takes levels 1 and 2 only, a JEE Advanced paper all four. Questions with no level can go in either.') : null),
  err,
  h('div', {}, h('button', { class: 'btn primary', type: 'submit' }, 'Make draft paper'))));
}

// The shared PYQ library: read-only, for the institute's exams and this subject's syllabus topics. Questions are
// never copied into the bank; "Make a paper" can draw on them, and each one's state here is this workspace's.
async function tabLibrary(ws, body) {
  const filters = { topic: '', qtype: '', status: '', q: '' };
  const list = h('div');
  const count = h('span', { class: 'muted' });
  const more = h('button', { class: 'btn', type: 'button', hidden: true }, 'Show more');
  let offset = 0;
  let lastPassage = null;
  const examNames = ((state.licence && state.licence.exams) || []).map((e) => EXAM_SHORT[e] || e).join(', ');

  async function load(reset) {
    if (reset) { offset = 0; lastPassage = null; list.replaceChildren(); }
    const qs = new URLSearchParams({ limit: 30, offset });
    Object.entries(filters).forEach(([k, v]) => { if (v) qs.set(k, v); });
    const data = await attempt(() => api('GET', `/api/ws/${ws.id}/library?${qs}`));
    if (!data) return;
    if (!data.available) {
      list.replaceChildren(h('div', { class: 'card empty' }, 'The PYQ library for your exams is on its way: Qrafted adds the past-year questions, and they show here as soon as they are in.'));
      count.textContent = '';
      return;
    }
    data.questions.forEach((q) => {
      if (q.passage_id && lastPassage !== q.passage_id) {
        lastPassage = q.passage_id;
        list.append(h('div', { class: 'q pcard' }, passageNode(q.passage_text, q.passage_figure_url)));
      } else if (!q.passage_id) lastPassage = null;
      list.append(libraryCard(ws, q));
    });
    offset += data.questions.length;
    more.hidden = offset >= data.total;
    count.textContent = data.total + (data.total === 1 ? ' question' : ' questions');
    if (!data.total) list.replaceChildren(h('div', { class: 'card empty' }, 'No library questions match.'));
  }
  more.onclick = () => load(false);
  const sel = (key, label, options) => h('select', { 'aria-label': label, onchange: (e) => { filters[key] = e.target.value; load(true); } },
    options.map(([v, l]) => h('option', { value: v }, l)));
  let timer;
  body.append(
    h('div', { class: 'lib-hero' }, h('span', { class: 'lib-hero-icon' }, icon('book')),
      h('div', { class: 'grow' }, h('h2', { style: 'margin:0' }, 'PYQ library, provided by Qrafted'),
        h('p', { class: 'muted', style: 'margin:.2rem 0 0' }, `Past-year questions of ${examNames || 'your exams'}, added and kept up to date by Qrafted. ` +
          'Nothing to upload: they are ready for your papers. Tick "Also use the PYQ library" on Make a paper to draw on them; ' +
          'what you use is tracked for each batch the same way as your own questions.')),
      count),
    h('div', { class: 'row', style: 'margin:1rem 0 0' },
      h('select', { 'aria-label': 'Topic', onchange: (e) => { filters.topic = e.target.value; load(true); } },
        h('option', { value: '' }, 'All topics'), topicOptions(Object.assign({}, ws, { topics: ws.topics.filter((t) => t.kind === 'master') }))),
      sel('qtype', 'Type', [['', 'All types']].concat(Object.entries(QTYPE), [['comprehension', 'Paragraph questions']])),
      sel('status', 'State', [['', 'Any state'], ['fresh', 'Fresh'], ['used', 'Used'], ['set_aside', 'Set aside']])),
    h('div', { class: 'row', style: 'margin:.8rem 0' }, h('div', { class: 'grow' },
      h('input', { type: 'search', placeholder: 'Search question text', 'aria-label': 'Search',
        oninput: (e) => { clearTimeout(timer); timer = setTimeout(() => { filters.q = e.target.value; load(true); }, 250); } }))),
    list, h('div', { style: 'margin-top:1rem' }, more));
  await load(true);
}

function libraryCard(ws, q) {
  const letters = new Set(q.answer.split(','));
  const detail = h('div', { hidden: true },
    q.qtype === 'numerical' || q.qtype === 'matrix' ? h('div', { class: 'answer-line' }, 'Answer: ' + q.answer)
      : h('ul', { class: 'opts' }, q.options.map((o, i) => h('li', { class: letters.has('ABCD'[i]) ? 'correct' : '' },
        h('span', { class: 'opt-key' }, 'ABCD'[i] + '.'), mathText(o, 'span')))),
    solutionNode(q, q.solution_figure_url));
  const options = q.qtype === 'numerical' || q.qtype === 'matrix' ? null : h('ul', { class: 'opts' }, q.options.map((o, i) =>
    h('li', {}, h('span', { class: 'opt-key' }, 'ABCD'[i] + '.'), mathText(o, 'span'))));
  const toggle = h('button', { class: 'btn small', type: 'button', onclick: () => {
    detail.hidden = !detail.hidden; if (options) options.hidden = !detail.hidden; toggle.textContent = detail.hidden ? 'Show answer' : 'Hide answer';
  } }, 'Show answer');
  return h('article', { class: 'q' + (q.passage_id ? ' sub' : '') },
    h('div', { class: 'q-meta' }, q.passage_id ? chip('Question ' + q.passage_pos) : chip(topicName(ws, q.topic_id) || 'Topic'),
      chip(QTYPE[q.qtype]), chip(LEVEL[q.difficulty]), chip(STATUS[q.status], q.status),
      chip(q.source_ref || q.exams.map((e) => EXAM_SHORT[e] || e).join(', '), 'lib'),
      q.shift && !(q.source_ref || '').toLowerCase().includes(q.shift.toLowerCase()) ? chip(q.shift, 'lib') : null,
      q.times_used ? chip('used ' + q.times_used + 'x') : null),
    q.figure_url && q.figure_whole ? wholeQuestionImg(q.figure_url, q.text) : mathText(q.text, 'div', 'q-text'),
    q.qtype === 'matrix' ? matrixNode(q.left, q.right) : null,
    q.figure_url && !q.figure_whole ? h('img', { class: 'fig', src: q.figure_url, alt: 'Figure for this question', loading: 'lazy' }) : null,
    options, detail, h('div', { class: 'q-actions' }, toggle));
}

const REVIEW_STATE = { pending: ['Waiting for review', 'warn'], returned: ['Returned', 'set_aside'], approved: ['Approved', 'final'] };

/* ---------- a paper ---------- */
async function viewPaper(id, examId) {
  // examId: the admin's assembled exam paper, made from the submitted (finalized) subject papers
  const p = examId ? await api('GET', `/api/exams/${examId}/paper`) : await api('GET', '/api/papers/' + id);
  const perms = new Set(p.perms || (state.user.admin ? ['print'] : []));
  const isTeacher = !examId && (perms.has('generate') || perms.has('review_papers') || perms.has('questions') || perms.has('review_questions'));
  const reviewer = perms.has('review_papers');
  const draft = p.status === 'draft' && (perms.has('generate') || (reviewer && p.review_state === 'pending'));
  const finalizer = !examId && !!p.can_finalize;  // the reviewer, never the paper's own maker
  const printer = examId ? true : !!p.can_print;
  const answersBox = h('input', { type: 'checkbox', checked: state.showAnswers, onchange: (e) => { state.showAnswers = e.target.checked; paintAnswers(); } });
  const sheet = h('div', { class: 'sheet' });
  let n = 0;
  function itemNode(it, number, withReplace) {
    const letters = new Set(it.answer.split(','));
    // the solution is for the teacher's view (and the answer key), never on the question paper itself
    const ans = h('div', { class: 'ans', hidden: true }, h('div', { class: 'answer-line' }, (it.qtype === 'subjective' ? 'Model answer: ' : 'Answer: ') + (it.answer || '-')),
      isTeacher ? solutionNode(it, it.solution_figure_url) : null);
    return h('div', { class: 'pq' + (it.needs_answer ? ' needs-answer' : '') }, h('div', { class: 'pq-no' }, number + '.'),
      h('div', { class: 'pq-body' },
        h('div', { class: 'q-meta' }, it.needs_answer ? chip('Attention needed: no answer', 'warn') : null, chip(it.topic), chip(LEVEL[it.difficulty]), it.part === 'next' ? chip('repeat: topic round restarted', 'set_aside') : null,
          it.source_kind === 'library' ? chip('PYQ library' + (it.source_ref && it.source_ref !== 'PYQ library' ? ': ' + it.source_ref : ''), 'lib') : it.source_ref ? chip('PYQ: ' + it.source_ref) : null),
        questionBody(it, it.figure_url, it.figure_scale, it.figure_whole),
        it.marks ? h('div', { class: 'small muted' }, `[${it.marks} marks]`) : null,
        NO_OPTIONS.includes(it.qtype) ? null : h('ul', { class: 'opts' }, it.options.map((o, i) =>
          h('li', { 'data-letter': 'ABCD'[i], 'data-correct': letters.has('ABCD'[i]) ? '1' : '' }, h('span', { class: 'opt-key' }, 'ABCD'[i] + '.'), mathText(o, 'span')))),
        ans, it.note ? noteNode(it) : null, withReplace ? replaceTools(it, 'Replace') : editOnly(it)));
  }
  // A reviewer's note on one question: the paper maker sees it there and clears it once it is dealt with.
  function noteNode(it) {
    return h('div', { class: 'banner warn pq-note' }, h('strong', {}, 'Note: '), it.note, ' ',
      draft ? h('button', { class: 'btn small', type: 'button', onclick: async () => {
        if (await attempt(() => api('POST', `/api/papers/${id}/items/${it.item_id}/note`, { note: '' }))) viewPaper(id);
      } }, 'Clear') : null);
  }
  const replaced = (r, it) => {
    toast('Replaced. The old ' + (it.passage_id ? 'paragraph' : 'question') + ' is set aside' + (r.topic_changed ? ', and the new one comes from another selected topic.' : '.'));
    viewPaper(id);
  };
  const editBtn = (it) => (it.source_kind === 'own' && it.question_id ? h('button', { class: 'btn small', type: 'button', onclick: () => editFromPaper(it) }, 'Edit') : null);
  const noteBtn = (it) => h('button', { class: 'btn small', type: 'button', onclick: () => noteDialog(it) }, it.note ? 'Change note' : 'Note');
  function editOnly(it) {  // a question inside a paragraph: the paragraph is replaced as a whole, its questions edited one by one
    if (!draft) return null;
    return h('div', { class: 'pq-tools' }, editBtn(it), noteBtn(it));
  }
  function replaceTools(it, label) {
    if (!draft) return null;
    const random = async () => { const r = await attempt(() => api('POST', `/api/papers/${id}/replace`, { item_id: it.item_id })); if (r) replaced(r, it); };
    return h('div', { class: 'pq-tools' },
      it.passage_id ? h('button', { class: 'btn small', type: 'button', onclick: random }, 'Replace this paragraph')
        : [editBtn(it), h('button', { class: 'btn small', type: 'button', onclick: () => pickReplacement(it, random) }, label), noteBtn(it)]);
  }
  async function editFromPaper(it) {
    const r = await attempt(() => api('GET', `/api/papers/${id}/items/${it.item_id}/question`));
    if (!r) return;
    const ws = state.workspaces.find((w) => w.id === r.workspace_id);
    if (!ws) { toast('Open the question bank once, then try again.', true); return; }
    let dlg;
    const form = questionForm(ws, r.question, () => { dlg.close(); toast('Saved to the bank and open drafts. Finalized papers are unchanged.'); viewPaper(id); }, { paperId: id });
    dlg = openDialog('Edit question ' + it._no, h('div', { class: 'stack' },
      h('p', { class: 'small muted', style: 'margin:0' }, 'This updates the bank and any open drafts using this question, but not finalized papers.'), form));
    dlg.style.width = 'min(900px, 96vw)';
  }
  async function pickReplacement(it, random) {
    const r = await attempt(() => api('GET', `/api/papers/${id}/items/${it.item_id}/candidates`));
    if (!r) return;
    let dlg;
    const use = async (c) => {
      const res = await attempt(() => api('POST', `/api/papers/${id}/replace`, { item_id: it.item_id, choose: c.ref }));
      if (res) { dlg.close(); replaced(res, it); }
    };
    const card = (c, i) => h('div', { class: 'card pick-card' },
      h('div', { class: 'row spread' }, h('div', { class: 'q-meta' }, h('strong', {}, 'Option ' + (i + 1)), chip(c.topic), chip(LEVEL[c.difficulty]),
        c.topic_changed ? chip('other topic of this paper', 'set_aside') : null, c.used_before ? chip('replaced in an earlier paper', 'set_aside') : null,
        c.library ? chip('PYQ library', 'lib') : c.source_ref ? chip('PYQ: ' + c.source_ref) : null),
      h('button', { class: 'btn small primary', type: 'button', onclick: () => use(c) }, 'Use this')),
      questionBody(c, c.figure_url, 0, false),
      NO_OPTIONS.includes(c.qtype) ? null : h('ul', { class: 'opts' }, c.options.map((o, k) =>
        h('li', {}, h('span', { class: 'opt-key' }, 'ABCD'[k] + '.'), mathText(o, 'span')))),
      c.answer ? h('div', { class: 'small muted' }, 'Answer: ' + c.answer) : h('div', { class: 'small', style: 'color:var(--danger)' }, 'No answer yet'));
    dlg = openDialog('Replace question ' + it._no, h('div', { class: 'stack' },
      h('div', { class: 'row spread' }, h('p', { class: 'muted', style: 'margin:0' }, r.candidates.length
        ? `${r.candidates.length} question${r.candidates.length === 1 ? '' : 's'} that fit. The one you take out is set aside.`
        : 'No other question of this type is free in the paper\'s topics.'),
      r.candidates.length ? h('button', { class: 'btn small', type: 'button', onclick: () => { dlg.close(); random(); } }, 'Pick for me') : null),
      r.candidates.map(card)));
    dlg.style.width = 'min(900px, 96vw)';
  }
  function noteDialog(it) {
    const box = h('textarea', { maxlength: 300, value: it.note || '', placeholder: 'For example: option C is also correct, or use a harder question here' });
    const dlg = openDialog('Note on question ' + it._no, h('form', { class: 'stack', onsubmit: async (ev) => {
      ev.preventDefault();
      if (await attempt(() => api('POST', `/api/papers/${id}/items/${it.item_id}/note`, { note: box.value }))) { dlg.close(); viewPaper(id); }
    } }, field('Note for the paper maker', box, 'It shows under this question. When you return the paper, the paper maker sees every note.'),
    h('button', { class: 'btn primary', type: 'submit' }, 'Save note')));
    setTimeout(() => box.focus(), 0);
  }
  let subjectHead = null;
  p.sections.forEach((sec) => {
    if (!sec.items.length) return;
    if (sec.subject && sec.subject !== subjectHead) { subjectHead = sec.subject; sheet.append(h('h2', { class: 'subject-head' }, sec.subject)); }
    sheet.append(h('div', { class: 'sec-head' }, h('h2', {}, sec.name + ' (' + SECTION_TYPE[sec.qtype] + ')'),
      h('div', { class: 'small muted' }, marksLine(sec))));
    let group = null, groupId = null;
    sec.items.forEach((it) => {
      n += 1;
      it._no = n;
      if (!it.passage_id) { group = null; groupId = null; sheet.append(itemNode(it, n, true)); return; }
      if (groupId !== it.passage_id) {
        const ps = sec.passages[String(it.passage_id)];
        groupId = it.passage_id;
        group = h('div', { class: 'pgroup' }, passageNode(ps.text, ps.figure_url), replaceTools(it, 'Replace this paragraph'));
        sheet.append(group);
      }
      group.append(itemNode(it, n, false));
    });
  });
  function paintAnswers() {
    sheet.querySelectorAll('.ans').forEach((a) => { a.hidden = !state.showAnswers; });
    sheet.querySelectorAll('li[data-correct="1"]').forEach((li) => li.classList.toggle('correct', state.showAnswers));
  }
  const blockers = p.finalization_issues || [];
  const noAnswer = p.sections.reduce((s, sec) => s + sec.items.filter((it) => it.needs_answer).length, 0);
  const noted = p.sections.reduce((s, sec) => s + sec.items.filter((it) => it.note).length, 0);
  const back = examId ? (state.user.admin ? '#/admin/exams/' + examId : '#/') : '#/papers/' + p.workspace_id;
  const exam = p.exam;
  const examBanner = !exam ? null : h('div', { class: 'banner', style: 'margin:.8rem 0' }, p.status === 'draft'
    ? `Made for the exam ${exam.name} (${exam.exam_date}). Once the reviewer finalizes it, it goes to printing.`
    : exam.submitted_paper === p.id ? `Submitted for the exam ${exam.name} (${exam.exam_date}).`
      : `Made for the exam ${exam.name}, which now has another paper.`);
  mount(shell(
    h('div', { class: 'crumbs' }, h('a', { href: back }, examId ? 'Exam' : 'Papers')),
    h('div', { class: 'row spread' }, h('div', {}, h('h1', {}, p.title),
      h('p', { class: 'muted' }, `${p.subject}, ${p.batch}. ${p.sections.reduce((s, x) => s + x.items.length, 0)} questions, ${p.total_marks} marks.` +
        (p.exam_date ? ` Exam on ${p.exam_date}.` : ''))),
    h('div', { class: 'row' }, REVIEW_STATE[p.review_state] && p.status === 'draft' ? chip(REVIEW_STATE[p.review_state][0], REVIEW_STATE[p.review_state][1]) : null,
      chip(p.status === 'final' ? 'Final' : 'Draft', p.status))),
    p.status === 'draft' && p.review_state === 'returned' && p.review_note ? h('div', { class: 'banner warn', style: 'margin:.8rem 0' }, 'Returned by the reviewer: ' + p.review_note) : null,
    p.notes.length ? h('div', { class: 'banner', style: 'margin:.8rem 0' }, p.notes.join(' ')) : null,
    noted && p.status === 'draft' ? h('div', { class: 'banner warn', style: 'margin:.8rem 0' }, `${noted} question${noted === 1 ? ' has a note' : 's have notes'}. Each note is under its question.`) : null,
    blockers.length ? h('div', { class: 'banner warn', role: 'alert', style: 'margin:.8rem 0' },
      h('strong', {}, 'Not ready to finalize'), h('ul', {}, blockers.map((issue) => h('li', {}, issue)))) : null,
    !blockers.length && noAnswer ? h('div', { class: 'banner warn', style: 'margin:.8rem 0' }, `Attention needed: ${noAnswer} question${noAnswer === 1 ? ' has' : 's have'} no answer. Add ${noAnswer === 1 ? 'it' : 'them'} in the question bank or replace ${noAnswer === 1 ? 'it' : 'them'} before printing the answer key.`) : null,
    examBanner,
    p.library_hidden ? h('div', { class: 'banner', style: 'margin:.8rem 0' }, 'PYQ library questions in this paper are hidden while the institute\'s licence is not active. They come back when it is renewed.') : null,
    draft ? h('div', { class: 'banner', style: 'margin:.8rem 0' }, finalizer
      ? 'This is a draft. Edit, replace or leave a note on any question, then approve it to finalize. It then goes to printing.'
      : 'This is a draft. Edit or replace any question you do not like, then send it for review. The reviewer finalizes it.') : null,
    h('div', { class: 'row', style: 'margin:1rem 0' },
      p.status === 'draft' && finalizer ? h('button', { class: 'btn primary', type: 'button', disabled: blockers.length > 0, onclick: () => finalizeDialog(p) },
        p.review_state === 'pending' ? 'Approve and finalize' : 'Finalize paper') : null,
      p.status === 'draft' && finalizer && p.review_state === 'pending' ? h('button', { class: 'btn', type: 'button', onclick: () => {
        const box = h('textarea', { maxlength: 500, placeholder: 'What should be changed in the paper as a whole?' });
        const dlg = openDialog('Return to the paper maker', h('form', { class: 'stack', onsubmit: async (ev) => {
          ev.preventDefault();
          if (await attempt(() => api('POST', `/api/papers/${id}/review`, { action: 'return', note: box.value }))) { dlg.close(); toast('Returned to the paper maker.'); viewPaper(id); }
        } }, noted ? h('p', { class: 'banner' }, `Your notes on ${noted} question${noted === 1 ? '' : 's'} go back with the paper.`) : null,
        field(noted ? 'Note on the whole paper (optional)' : 'What should be changed?', box), h('button', { class: 'btn primary', type: 'submit' }, 'Return paper')));
        setTimeout(() => box.focus(), 0);
      } }, 'Return with a note') : null,
      p.status === 'draft' && !finalizer && perms.has('generate') && p.review_state !== 'pending' ? h('button', { class: 'btn primary', type: 'button', onclick: async () => {
        if (await attempt(() => api('POST', `/api/papers/${id}/request-review`))) { toast('Sent for review.'); viewPaper(id); }
      } }, 'Send for review') : null,
      p.status === 'draft' && !finalizer && p.review_state === 'pending' ? chip('Sent for review', 'warn') : null,
      // Papers are printed, or held as online tests, from Printing only: nothing is downloaded from here.
      printer && p.status === 'final' ? h('a', { class: 'btn', href: '#/printing' }, 'Open in Printing') : null,
      p.status === 'draft' && perms.has('generate') ? h('button', { class: 'btn danger', type: 'button', onclick: async () => {
        if (!confirm('Discard this draft? Questions you replaced stay set aside.')) return;
        if (await attempt(() => api('DELETE', '/api/papers/' + id))) { toast('Draft discarded.'); location.hash = '#/make/' + p.workspace_id; }
      } }, 'Discard draft') : null,
      h('label', { style: 'margin:0 0 0 auto;display:flex;gap:.4rem;align-items:center;font-weight:400' }, answersBox, 'Show answers')),
    sheet));
  paintAnswers();
}

/* ---------- printing: the schedule's exams, each subject paper and the full paper ---------- */
async function viewPrinting(sub) {
  const crumbs = h('div', { class: 'crumbs' }, h('a', { href: '#/' }, 'Home'), sub ? [' / ', h('a', { href: '#/printing' }, 'Printing')] : null);
  if (sub === 'first-page') {
    const body = h('div');
    mount(shell(crumbs, h('h1', {}, 'First page of printed papers'), body));
    return adminPrint(null, body);
  }
  const [r, fpRes] = await Promise.all([api('GET', '/api/print/exams'), api('GET', '/api/first-pages').catch(() => ({ first_pages: [] }))]);
  const firstPages = fpRes.first_pages || [];
  let adminData = null;  // batches for "Hold it as an online test", loaded when first needed
  const link = (q, key, label, primary) => h('a', { class: 'btn small' + (primary ? ' primary' : ''), href: `/print?${q}&key=${key}`, target: '_blank', rel: 'noopener' }, label);
  // One exam, in three steps: the first page, a look at the whole paper, then print it or hold it as an online test.
  const examCard = (e) => {
    const fps = firstPages.filter((f) => !f.domain || f.domain === e.domain);
    const fpSel = h('select', { 'aria-label': 'First page for ' + e.name, onchange: async () => {
      if (await attempt(() => api('POST', `/api/print/exams/${e.id}/first-page`, { first_page_id: fpSel.value ? Number(fpSel.value) : null }))) {
        e.first_page_id = fpSel.value ? Number(fpSel.value) : null; toast('First page chosen.');
      }
    } }, h('option', { value: '' }, 'Simple first page'), fps.map((f) => h('option', { value: f.id }, f.name)));
    fpSel.value = e.first_page_id ? String(e.first_page_id) : '';
    const ready = e.full_ready;
    const step = (n, title, content, on) => h('div', { class: 'pr-step' + (on ? '' : ' off') },
      h('span', { class: 'pr-no' }, String(n)), h('div', { class: 'grow stack', style: 'gap:.4rem' }, h('strong', {}, title), content));
    const cbtBtn = r.admin && ready ? h('button', { class: 'btn small', type: 'button', onclick: async () => {
      adminData = adminData || await attempt(() => api('GET', '/api/admin/overview'));
      if (adminData) makeTestDialog(adminData, e);
    } }, icon('monitor'), 'Hold as an online test') : null;
    return h('div', { class: 'card stack pr-card' },
      h('div', { class: 'row spread' },
        h('div', {}, h('h2', {}, e.name), h('div', { class: 'small muted' }, `${e.batch}, ${shortDay(e.exam_date, { weekday: 'short' })} (${examDay(e)})${e.duration ? ', ' + e.duration : ''}`)),
        ready ? chip('Ready', 'final') : chip(`${e.submitted} of ${e.total} subjects final`, e.days_left <= 2 && e.days_left >= 0 ? 'warn' : 'set_aside')),
      h('div', { class: 'pr-subjects' }, e.sections.map((s) => h('div', { class: 'pr-subject' + (s.submitted ? ' done' : '') },
        h('strong', {}, s.subject), h('span', { class: 'small muted' }, s.submitted ? 'Final' : s.drafts ? 'Being made' : 'Not started'),
        s.submitted ? h('div', { class: 'row' }, link(`paper=${s.paper_id}`, 0, 'Print'), link(`paper=${s.paper_id}`, 'only', 'Key')) : null))),
      h('div', { class: 'pr-steps' },
        step(1, 'First page', h('div', { class: 'row' }, fpSel, h('a', { class: 'small', href: '#/printing/first-page' }, 'Make or change first pages')), true),
        step(2, 'Look through the whole paper', ready ? h('div', {}, h('a', { class: 'btn small', href: '#/exam/' + e.id }, icon('eye'), 'View the full paper'))
          : h('span', { class: 'small muted' }, 'Opens once every subject is final.'), ready),
        step(3, 'Print it, or hold it online', ready ? h('div', { class: 'row', style: 'flex-wrap:wrap' },
          link(`exam=${e.id}`, 0, 'Print full paper', true), link(`exam=${e.id}`, 1, 'With answer key'), cbtBtn)
          : h('span', { class: 'small muted' }, 'Print each final subject above, or wait for the rest.'), ready)));
  };
  mount(shell(crumbs,
    h('div', { class: 'row spread' }, h('h1', {}, 'Printing'), h('a', { class: 'btn small', href: '#/printing/first-page' }, 'First pages')),
    h('p', { class: 'muted' }, 'Exams by date. For each one: pick its first page, look through the full paper, then print it or hold it as an online test.'),
    r.exams.length ? h('div', { class: 'stack' }, r.exams.map(examCard))
      : h('div', { class: 'card empty' }, 'No exams to print yet. Other finalized papers are on each bank\'s Papers tab.')));
}

function finalizeDialog(p) {
  const count = p.sections.reduce((s, x) => s + x.items.length, 0);
  const dlg = openDialog('Finalize this paper?', h('div', { class: 'stack' },
    h('p', {}, `These ${count} questions will count as used for ${p.batch || 'the paper\'s batches'}, so none of them gets them again until the topic's other questions are used up (starred questions stay fresh). You cannot undo this.`),
    h('p', {}, 'The questions, figures and answer key are locked to this version.'),
    p.exam ? h('p', {}, h('strong', {}, `This submits the paper to your admin for ${p.exam.name}.`)) : null,
    h('div', { class: 'row' },
      h('button', { class: 'btn primary', type: 'button', onclick: async () => {
        const url = p.review_state === 'pending' ? `/api/papers/${p.id}/review` : `/api/papers/${p.id}/finalize`;
        if (await attempt(() => api('POST', url, { action: 'approve' }))) { dlg.close(); toast('Paper finalized.'); await refreshWorkspaces(); viewPaper(p.id); }
      } }, 'Finalize'),
      h('button', { class: 'btn', type: 'button', onclick: () => dlg.close() }, 'Keep editing'))));
}

/* ---------- admin ---------- */
// The head admin sees every exam; an exam admin only theirs. Both give permissions per bank.
async function viewAdmin(tab, extra) {
  // Making banks moved to Banks, and Students into Batches; older links still land on the right page.
  if (!tab || tab === 'banks' || tab === 'workspaces') { location.replace('#/banks'); return; }
  if (tab === 'students') { location.replace('#/admin/batches/' + (extra || 'students')); return; }
  const data = await api('GET', '/api/admin/overview');
  data.extra = extra;
  // One page per menu item: no separate "Admin" area with its own menu (the menu in shell() is always the same).
  const TITLES = { batches: 'Batches', people: 'People and permissions', exams: 'Exams',
    subjects: 'Subjects and topics', formats: 'Paper formats', print: 'First page of printed papers', tests: 'Online tests',
    students: 'Students', student: 'Student profile', marks: 'Paper test marks' };
  const body = h('div');
  const scope = data.head ? '' : ` (${data.managed.map((e) => EXAM_SHORT[e] || e).join(', ')})`;
  data.scope = scope;
  const crumb = tab === 'student' || tab === 'marks' ? h('div', { class: 'crumbs' }, h('a', { href: '#/admin/batches' }, 'Batches')) : null;
  // Batches and Paper formats draw their own heading (the batch's name when one is open).
  mount(shell(crumb, tab === 'batches' || tab === 'formats' ? null : h('h1', {}, (TITLES[tab] || tab) + scope), h('div', { style: 'height:1rem' }), body));
  await ({ exams: adminExams, batches: adminBatches, people: adminPeople, subjects: adminSubjects,
    formats: adminFormats, print: adminPrint, tests: adminTests, student: adminStudentProfile, marks: adminPaperMarks }[tab] || adminBatches)(data, body);
}

const reloadAdmin = () => render();
const adminCall = async (fn, ok) => { const r = await attempt(fn); if (r) { if (ok) toast(ok); reloadAdmin(); } return r; };
const options = (rows, label) => rows.map((r) => h('option', { value: r.id }, label(r)));
const examOptions = (d) => d.managed.map((e) => h('option', { value: e }, EXAM_SHORT[e] || e));

// A batch's exam tags (its main exam first) and how they read.
const tagsOf = (b) => (b.exams && b.exams.length ? b.exams : (b.exam ? [b.exam] : []));
const tagText = (b) => tagsOf(b).map((e) => EXAM_SHORT[e] || e).join(', ');

// Batches: the batch cards (they flip to show students, exams and the last online test), every student in one
// list, and one batch opened with its students. Question banks live on their own page, Banks.
async function adminBatches(d, body) {
  const extra = d.extra || '';
  const res = await api('GET', '/api/admin/batches/cards').catch(() => ({ batches: [] }));
  const cards = res.batches;
  const one = /^\d+$/.test(extra) ? cards.find((b) => b.id === Number(extra)) : null;
  if (one) return batchDetail(d, one, body);
  const all = extra === 'students';
  const sum = (k) => cards.reduce((a, b) => a + (b[k] || 0), 0);
  const tile = (n, label, ico) => h('div', { class: 'tile tile-ico' }, h('span', { class: 'tile-mark' }, icon(ico)),
    h('div', {}, h('strong', {}, String(n)), h('span', {}, label)));
  const seg = (href, label, n, on) => h('a', { class: 'seg-btn', href, 'aria-current': on ? 'page' : null }, label, ' ', h('span', { class: 'small' }, `(${n})`));
  body.append(
    h('div', { class: 'row spread page-head' },
      h('div', {}, h('h1', {}, 'Batches' + (d.scope || '')),
        h('p', { class: 'muted', style: 'margin:.2rem 0 0' }, 'Your batches, their students and how they do in tests.')),
      h('div', { class: 'row' },
        h('button', { class: 'btn', type: 'button', onclick: () => addBatchesDialog(d) }, icon('plus'), 'Add batches'),
        cards.some((b) => b.can_edit) ? h('a', { class: 'btn primary', href: cards.length === 1 ? '#/admin/batches/' + cards[0].id : '#/admin/batches/students',
          onclick: () => { state.openAdd = true; } }, icon('people'), 'Add students') : null)),
    h('div', { class: 'tiles', style: 'margin:1.2rem 0' },
      tile(cards.length, cards.length === 1 ? 'batch' : 'batches', 'cap'),
      tile(sum('students'), 'students', 'people'),
      tile(sum('upcoming'), 'exams coming up', 'calendar'),
      tile(sum('papers'), 'papers made', 'paper')),
    h('nav', { class: 'seg view-switch', 'aria-label': 'Show' },
      seg('#/admin/batches', 'Batch cards', cards.length, !all), seg('#/admin/batches/students', 'All students', sum('students'), all)),
    h('div', { style: 'height:1rem' }));
  if (all) return adminStudents(Object.assign({}, d, { extra: '' }), body);
  body.append(batchSection(d, cards, true));
}

// One batch opened: its name and exams, a few numbers, what to do with it, then its students.
async function batchDetail(d, b, body) {
  const t = b.last_test;
  const tags = h('div', { class: 'row', style: 'gap:.35rem;flex-wrap:wrap' }, tagsOf(b).map((e) => chip(EXAM_SHORT[e] || e, 'tiny')));
  const stat = (n, label) => h('div', { class: 'bh-stat' }, h('strong', {}, n), h('span', {}, label));
  body.append(
    h('div', { class: 'crumbs' }, h('a', { href: '#/admin/batches' }, 'Batches'), ' › ', b.name),
    h('section', { class: 'batch-hero' },
      h('div', { class: 'bh-main' },
        h('span', { class: 'bh-mark', 'aria-hidden': 'true' }, icon('cap')),
        h('div', { class: 'stack', style: 'gap:.4rem' }, h('h1', { style: 'margin:0' }, b.name), tags,
          b.next_exam ? h('div', { class: 'small' }, 'Next exam ', h('strong', {}, b.next_exam.name), ', ',
            shortDay(b.next_exam.date, { weekday: 'short' }), ` (${examDay(b.next_exam)})`) : h('div', { class: 'small muted' }, 'No exams coming up'))),
      h('div', { class: 'bh-stats' },
        stat(String(b.students), b.students === 1 ? 'student' : 'students'),
        stat(String(b.upcoming), 'exams ahead'),
        stat(String(b.papers), 'papers made'),
        stat(t ? `${t.average}/${t.max_marks}` : '—', 'last test average')),
      h('div', { class: 'row bh-actions' },
        b.students && feature('analysis') ? h('a', { class: 'btn small', href: '#/admin/marks/' + b.id }, 'Paper test marks') : null,
        t && feature('analysis') ? h('a', { class: 'btn small', href: '#/admin/tests/' + t.id }, 'Last test results') : null,
        b.can_edit || d.head ? h('button', { class: 'btn small', type: 'button', onclick: () => {
          const dlg = openDialog('Exams ' + b.name + ' sits', h('div', { class: 'stack' }, examTagPicker(d, tagsOf(b), async (codes) => {
            const r = await attempt(() => api('PUT', '/api/admin/batches/' + b.id, { exams: codes }));
            if (r) { b.exams = r.exams; put(tags, tagsOf(b).map((e) => chip(EXAM_SHORT[e] || e, 'tiny'))); toast('Exams saved.'); }
          }), h('button', { class: 'btn primary', type: 'button', onclick: () => dlg.close() }, 'Done')));
        } }, 'Exams it sits') : null,
        b.can_edit ? h('button', { class: 'btn small', type: 'button', onclick: () => renameBatchDialog(b) }, 'Rename') : null)),
    h('div', { style: 'height:1.2rem' }));
  return adminStudents(Object.assign({}, d, { extra: String(b.id), fixed: true }), body);
}

function examTagPicker(d, chosen, onChange) {
  const pick = new Set(chosen);
  const allowed = d.head ? d.exams.map((e) => e.code) : d.managed;
  const codes = [...new Set(d.exams.map((e) => e.code).filter((c) => allowed.includes(c) || pick.has(c)))];
  return h('div', { class: 'row tag-pick', role: 'group', 'aria-label': 'Exams' }, codes.map((c) => h('label', { class: 'chip-check' },
    h('input', { type: 'checkbox', checked: pick.has(c), disabled: !allowed.includes(c), onchange: (e) => {
      if (e.target.checked) pick.add(c); else pick.delete(c);
      onChange(codes.filter((x) => pick.has(x)));
    } }), ' ', EXAM_SHORT[c] || c)));
}

const batchView = { exam: '' };
function batchSection(d, cards, bare) {
  const order = d.exams.map((e) => e.code);
  const present = order.filter((c) => cards.some((b) => tagsOf(b).includes(c)));
  if (batchView.exam && !present.includes(batchView.exam)) batchView.exam = '';
  const grid = h('div', { class: 'bcards' });
  const paint = () => {
    const shown = cards.filter((b) => !batchView.exam || tagsOf(b).includes(batchView.exam))
      .sort((x, y) => (order.indexOf(tagsOf(x)[0]) + 1 || 99) - (order.indexOf(tagsOf(y)[0]) + 1 || 99) || x.name.localeCompare(y.name, undefined, { numeric: true }));
    put(grid, shown.map((b) => batchCard(d, b)));
    filter.querySelectorAll('.seg-btn').forEach((btn) => btn.setAttribute('aria-pressed', String(btn.dataset.exam === batchView.exam)));
  };
  const filter = present.length > 1 ? h('div', { class: 'seg', role: 'group', 'aria-label': 'Which exam' },
    [''].concat(present).map((c) => h('button', { class: 'seg-btn', type: 'button', 'data-exam': c, onclick: () => { batchView.exam = c; paint(); } },
      c ? `${EXAM_SHORT[c] || c} (${cards.filter((b) => tagsOf(b).includes(c)).length})` : `All (${cards.length})`))) : h('div');
  paint();
  if (bare) {
    return h('section', { class: 'stack', style: 'margin-bottom:2rem' },
      h('p', { class: 'muted small', style: 'margin:0' }, 'Tap a card to turn it over. Open a batch for its students.'),
      cards.length ? h('div', { class: 'stack' }, filter, grid) : h('p', { class: 'muted' }, 'No batches yet. Add the batches your students study in.'));
  }
  return h('section', { class: 'stack', style: 'margin-bottom:2rem' },
    h('div', { class: 'row spread' }, h('div', {}, h('h2', {}, 'Batches'),
      h('p', { class: 'muted small', style: 'margin:.2rem 0 0' }, 'Tap a batch to see its students, exams and last online test.')),
    h('button', { class: 'btn primary', type: 'button', onclick: () => addBatchesDialog(d) }, 'Add batches')),
    cards.length ? h('div', { class: 'stack' }, filter, grid) : h('p', { class: 'muted' }, 'No batches yet. Add the batches your students study in.'));
}

function batchCard(d, b) {
  const card = h('div', { class: 'bcard', tabindex: '0', role: 'button', 'aria-pressed': 'false', 'aria-label': b.name + ': tap for details' });
  const flip = () => { const on = card.classList.toggle('flipped'); card.setAttribute('aria-pressed', String(on)); };
  card.addEventListener('click', (e) => { if (!e.target.closest('a, button, input, label')) flip(); });
  card.addEventListener('keydown', (e) => { if ((e.key === 'Enter' || e.key === ' ') && e.target === card) { e.preventDefault(); flip(); } });
  const tags = h('div', { class: 'row', style: 'gap:.3rem;flex-wrap:wrap' }, tagsOf(b).map((e) => chip(EXAM_SHORT[e] || e, 'tiny')));
  const next = b.next_exam
    ? h('div', { class: 'small' }, h('span', { class: 'muted' }, 'Next exam '), h('strong', {}, b.next_exam.name), ', ',
      shortDay(b.next_exam.date, { weekday: 'short' }), ` (${examDay(b.next_exam)})`)
    : h('div', { class: 'small muted' }, 'No exams coming up');
  const front = h('div', { class: 'bface front' },
    h('div', { class: 'bname' }, b.name), tags,
    h('div', { class: 'bstats' },
      h('div', {}, h('strong', {}, String(b.students)), h('span', { class: 'muted small' }, b.students === 1 ? ' student' : ' students')),
      h('div', {}, h('strong', {}, String(b.upcoming)), h('span', { class: 'muted small' }, b.upcoming === 1 ? ' exam ahead' : ' exams ahead'))),
    next, h('div', { class: 'row spread bhint' }, h('span', { class: 'small muted' }, 'Tap for details'),
      h('a', { class: 'btn small', href: '#/admin/batches/' + b.id }, 'Open')));
  const t = b.last_test;
  const back = h('div', { class: 'bface back' },
    h('div', { class: 'row spread' }, h('strong', {}, b.name), h('button', { class: 'btn small', type: 'button', onclick: flip }, 'Back')),
    b.paused ? h('div', { class: 'small muted' }, `${b.paused} student${b.paused === 1 ? '' : 's'} paused`) : null,
    h('div', { class: 'bsec' }, h('div', { class: 'small muted' }, 'Exams it sits'),
      b.can_edit || d.head ? examTagPicker(d, tagsOf(b), async (codes) => {
        const r = await attempt(() => api('PUT', '/api/admin/batches/' + b.id, { exams: codes }));
        if (r) { b.exams = r.exams; put(tags, tagsOf(b).map((e) => chip(EXAM_SHORT[e] || e, 'tiny'))); toast('Exams saved.'); }
      })
        : tags.cloneNode(true)),
    h('div', { class: 'bsec' }, h('div', { class: 'small muted' }, 'Last online test'),
      t ? h('div', { class: 'small' }, h('strong', {}, t.name), `: average ${t.average} of ${t.max_marks}, top ${t.top}. ${t.taken} of ${b.students} took it.`)
        : h('div', { class: 'small muted' }, 'None taken yet.'),
      h('div', { class: 'small muted' }, `${b.papers} paper${b.papers === 1 ? '' : 's'} made, ${b.exams_done} exam${b.exams_done === 1 ? '' : 's'} done`)),
    h('div', { class: 'row', style: 'flex-wrap:wrap;gap:.4rem;margin-top:auto' },
      h('a', { class: 'btn small primary', href: '#/admin/batches/' + b.id }, b.students ? 'Open batch' : 'Add students'),
      t && feature('analysis') ? h('a', { class: 'btn small', href: '#/admin/tests/' + t.id }, 'Results') : null,
      b.students && feature('analysis') ? h('a', { class: 'btn small', href: '#/admin/marks/' + b.id }, 'Paper test marks') : null,
      b.can_edit ? h('button', { class: 'btn small', type: 'button', onclick: () => renameBatchDialog(b) }, 'Rename') : null,
      b.can_edit && !b.students && !b.papers && !b.upcoming && !b.exams_done
        ? h('button', { class: 'btn small danger', type: 'button', onclick: () => confirm('Remove the batch ' + b.name + '?') && adminCall(() => api('DELETE', '/api/admin/batches/' + b.id), 'Batch removed.') }, 'Remove') : null));
  card.append(h('div', { class: 'bcard-in' }, front, back));
  return card;
}

function addBatchesDialog(d) {
  const names = h('textarea', { required: true, style: 'min-height:7rem', placeholder: 'JEE 12th A\nJEE 12th B\nNEET 11th A' });
  let tags = d.managed.length === 1 ? d.managed.slice() : [];
  const form = h('form', { class: 'stack', onsubmit: async (ev) => {
    ev.preventDefault();
    if (!tags.length && !d.head) return toast('Tick the exams these batches sit.', true);
    const r = await attempt(() => api('POST', '/api/admin/batches', { names: names.value, exams: tags }));
    if (!r) return;
    dlg.close();
    toast(`${r.added.length} batch${r.added.length === 1 ? '' : 'es'} added` + (r.skipped.length ? `. Already there: ${r.skipped.join(', ')}.` : '.'));
    reloadAdmin();
  } },
  field('Batch names, one per line', names),
  field('Exams they sit', examTagPicker(d, tags, (c) => { tags = c; }), 'Exam admins of these exams see the batch, and its students get their online tests.'),
  h('button', { class: 'btn primary', type: 'submit' }, 'Add batches'));
  const dlg = openDialog('Add batches', form);
}

function renameBatchDialog(b) {
  const name = h('input', { type: 'text', required: true, value: b.name });
  const dlg = openDialog('Rename ' + b.name, h('form', { class: 'stack', onsubmit: async (ev) => {
    ev.preventDefault();
    if (await adminCall(() => api('PUT', '/api/admin/batches/' + b.id, { name: name.value }), 'Batch renamed.')) dlg.close();
  } }, field('Batch name', name, 'Exams, papers and students keep this batch under its new name.'), h('button', { class: 'btn primary', type: 'submit' }, 'Save')));
}

// Admins open students under #/admin/; people with only the student review permission under #/.
const spath = (p) => (state.user && state.user.admin ? '#/admin/' : '#/') + p;

/* ---------- a student's profile: marks over time, for exam admins and parents meets ---------- */
const perc = (v) => (v == null ? '' : (Math.round(v * 10) / 10) + '%');
const testDay = (sec) => new Date(sec * 1000).toLocaleDateString('en-IN', { day: 'numeric', month: 'short' });
const SVGNS = 'http://www.w3.org/2000/svg';
function sv(tag, attrs, text) {
  const e = document.createElementNS(SVGNS, tag);
  Object.entries(attrs || {}).forEach(([k, v]) => { if (v != null) e.setAttribute(k, v); });
  if (text != null) e.textContent = text;
  return e;
}

// Straight-line fit through the points that exist: the growth line, and how much it climbs per test.
function fitLine(values) {
  const pts = values.map((v, i) => [i, v]).filter((p) => p[1] != null);
  if (pts.length < 3) return null;
  const n = pts.length, mx = pts.reduce((a, p) => a + p[0], 0) / n, my = pts.reduce((a, p) => a + p[1], 0) / n;
  const sxx = pts.reduce((a, p) => a + (p[0] - mx) ** 2, 0);
  if (!sxx) return null;
  const slope = pts.reduce((a, p) => a + (p[0] - mx) * (p[1] - my), 0) / sxx;
  return { slope, at: (i) => my + slope * (i - mx), from: pts[0][0], to: pts[n - 1][0] };
}

// One line chart: a crosshair finds the test, and one tooltip lists every line at that test.
// series: [{ name, values, cls, dash, dots }]; values line up with labels, null leaves a gap.
function lineChart({ labels, series, tip, yMin = 0, yMax = 100, unit = '%', height = 230, fit = null, label }) {
  const W = 640, H = height, L = 40, R = 16, T = 14, B = 30;
  const n = labels.length;
  const x = (i) => (n === 1 ? (L + W - R) / 2 : L + (i * (W - L - R)) / (n - 1));
  const lo = Math.min(yMin, ...series.flatMap((s) => s.values.filter((v) => v != null)));
  const low = lo < 0 ? Math.floor(lo / 25) * 25 : 0;
  const y = (v) => T + (1 - (v - low) / (yMax - low)) * (H - T - B);
  const svg = sv('svg', { viewBox: `0 0 ${W} ${H}`, class: 'vchart-svg', role: 'img', 'aria-label': label || '' });
  const step = yMax - low > 100 ? 50 : 25;
  const ticks = []; for (let v = low; v <= yMax; v += step) ticks.push(v);
  ticks.forEach((v) => svg.append(sv('line', { x1: L, x2: W - R, y1: y(v), y2: y(v), class: v === 0 && low < 0 ? 'vzero' : 'vgrid' }),
    sv('text', { x: L - 8, y: y(v) + 4, class: 'vaxis', 'text-anchor': 'end' }, Math.round(v) + unit)));
  const every = Math.ceil(n / 8);
  labels.forEach((t, i) => { if (i % every === 0 || i === n - 1) svg.append(sv('text', { x: x(i), y: H - 10, class: 'vaxis', 'text-anchor': 'middle' }, t)); });
  if (fit) svg.append(sv('line', { x1: x(fit.from), y1: y(fit.at(fit.from)), x2: x(fit.to), y2: y(fit.at(fit.to)), class: 'vfit' }));
  series.forEach((s) => {
    let d = '', pen = false;
    s.values.forEach((v, i) => { if (v == null) { pen = false; return; } d += (pen ? ' L' : ' M') + x(i).toFixed(1) + ' ' + y(v).toFixed(1); pen = true; });
    if (d) svg.append(sv('path', { d: d.trim(), class: 'vline ' + s.cls + (s.dash ? ' vdash' : '') }));
    if (s.dots) s.values.forEach((v, i) => { if (v != null) svg.append(sv('circle', { cx: x(i), cy: y(v), r: 4.5, class: 'vdot ' + s.cls })); });
    if (s.missing) s.values.forEach((v, i) => { if (v == null) svg.append(sv('text', { x: x(i), y: y(low) - 6, class: 'vaxis vmiss', 'text-anchor': 'middle' }, 'Absent')); });
  });
  const hair = sv('line', { x1: 0, x2: 0, y1: T, y2: H - B, class: 'vhair', visibility: 'hidden' });
  const hit = sv('rect', { x: L - 10, y: 0, width: W - L - R + 20, height: H, class: 'vhit' });
  svg.append(hair, hit);
  const tipBox = h('div', { class: 'vtip', hidden: true, role: 'status' });
  const wrap = h('div', { class: 'vchart' }, svg, tipBox);
  const show = (clientX) => {
    const r = svg.getBoundingClientRect();
    const vx = ((clientX - r.left) / (r.width || 1)) * W;
    const i = Math.max(0, Math.min(n - 1, n === 1 ? 0 : Math.round(((vx - L) / (W - L - R)) * (n - 1))));
    hair.setAttribute('x1', x(i)); hair.setAttribute('x2', x(i)); hair.setAttribute('visibility', 'visible');
    put(tipBox, tip(i));
    tipBox.hidden = false;
    const px = (x(i) / W) * (r.width || W);
    tipBox.style.left = Math.min(Math.max(px - 90, 0), Math.max(0, (r.width || W) - 190)) + 'px';
  };
  const hide = () => { hair.setAttribute('visibility', 'hidden'); tipBox.hidden = true; };
  hit.addEventListener('pointermove', (e) => show(e.clientX));
  hit.addEventListener('pointerdown', (e) => show(e.clientX));
  hit.addEventListener('pointerleave', hide);
  const named = series.filter((s) => s.name);
  const legend = named.length > 1 ? h('div', { class: 'vlegend' }, named.map((s) => h('span', { class: 'vkey ' + s.cls + (s.dash ? ' vdash' : '') }, s.name)),
    fit ? h('span', { class: 'vkey vfitkey' }, 'Growth line') : null) : null;
  return h('div', {}, legend, wrap);
}

const tipRow = (name, value, cls) => h('div', { class: 'vtip-row' }, h('span', { class: 'vsw ' + (cls || '') }), h('strong', {}, value), h('span', { class: 'muted' }, ' ' + name));

// Bars for each subject: the student's share of marks, with a tick at the batch's.
function subjectBars(subjects) {
  return h('div', { class: 'vbars' }, subjects.map((x) => h('div', { class: 'vbar-row', title: `${x.subject}: ${perc(x.percent)}, batch ${perc(x.batch_percent)}` },
    h('span', {}, x.subject),
    h('span', { class: 'vbar' }, h('span', { class: 'vbar-fill', style: `width:${Math.max(1, Math.min(100, x.percent))}%` }),
      x.batch_percent != null ? h('span', { class: 'vbar-tick', style: `left:${Math.max(0, Math.min(100, x.batch_percent))}%` }) : null),
    h('span', { class: 'small' }, h('strong', {}, perc(x.percent)), h('span', { class: 'muted' }, x.batch_percent != null ? ` · batch ${perc(x.batch_percent)}` : '')))));
}

async function adminStudentProfile(d, body) {
  const p = await api('GET', `/api/admin/students/${Number(d.extra)}/profile`);
  const s = p.student;
  const tests = p.tests;
  const done = tests.filter((t) => !t.absent);
  const labels = tests.map((t) => testDay(t.starts_at));
  const growth = fitLine(tests.map((t) => t.percent));
  const latest = done[done.length - 1];
  const print = () => window.print();
  const tipFor = (i) => {
    const t = tests[i];
    return [h('div', { class: 'vtip-head' }, h('strong', {}, t.name), h('span', { class: 'muted' }, ` · ${testDay(t.starts_at)} · ${t.test_type}${t.kind === 'paper' ? ', on paper' : ''}`)),
      t.absent ? h('div', {}, 'Absent') : tipRow(`${t.score} of ${t.max_marks}`, perc(t.percent), 'v-me'),
      t.batch_average_percent != null ? tipRow('batch average', perc(t.batch_average_percent), 'v-avg') : null,
      !t.absent && t.batch_rank ? h('div', { class: 'small muted' }, `Rank ${t.batch_rank} of ${t.batch_taken} in the batch`) : null];
  };
  const section = (title, note, ...kids) => h('section', { class: 'card stack pcard' }, h('div', {}, h('h2', {}, title), note ? h('p', { class: 'muted small' }, note) : null), ...kids);
  const subjNames = p.subjects.map((x) => x.subject).sort();
  const SUBJ_CLS = ['v-s1', 'v-s2', 'v-s3', 'v-s4'];
  const subjCls = (name) => SUBJ_CLS[subjNames.indexOf(name) % SUBJ_CLS.length];
  const strong = p.subjects[0], weak = p.subjects.length > 1 ? p.subjects[p.subjects.length - 1] : null;
  const growthWords = growth ? (growth.slope >= 0.5 ? `Growing by about ${growth.slope.toFixed(1)} points a test`
    : growth.slope <= -0.5 ? `Slipping by about ${Math.abs(growth.slope).toFixed(1)} points a test` : 'Holding steady') : 'Needs three tests to show growth';

  body.append(h('div', { class: 'stack sprofile' },
    h('div', { class: 'row spread no-print', style: 'gap:.5rem;flex-wrap:wrap' },
      h('a', { class: 'btn small', href: spath('students/' + s.batch_id) }, 'All students of ' + s.batch),
      h('div', { class: 'row', style: 'gap:.4rem;flex-wrap:wrap' },
        h('a', { class: 'btn small', href: spath('marks/' + s.batch_id) }, 'Paper test marks'),
        done.length ? h('button', { class: 'btn small primary', type: 'button', onclick: print }, 'Print for the parents meet') : null)),
    h('div', { class: 'card' },
      h('div', { class: 'row', style: 'gap:.6rem;align-items:baseline;flex-wrap:wrap' }, h('h2', { style: 'margin:0' }, s.name), s.paused ? chip('Paused', 'warn') : null),
      h('div', { class: 'muted small' }, `Roll ${s.roll} · ${s.batch} · tests up to ${new Date().toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric' })}`),
      h('div', { class: 'ptiles', style: 'margin-top:.8rem' },
        h('div', {}, h('strong', {}, `${p.taken} of ${p.taken + p.missed}`), h('span', { class: 'muted small' }, 'tests taken')),
        h('div', {}, h('strong', {}, p.average == null ? 'None' : perc(p.average)), h('span', { class: 'muted small' }, 'average')),
        h('div', {}, h('strong', {}, latest ? perc(latest.percent) : 'None'), h('span', { class: 'muted small' }, latest ? `latest, ${latest.name}` : 'latest')),
        h('div', { class: growth ? (growth.slope >= 0.5 ? 'trend-up' : growth.slope <= -0.5 ? 'trend-down' : '') : '' },
          h('strong', {}, growth ? `${growth.slope >= 0 ? '+' : ''}${growth.slope.toFixed(1)}` : 'None'), h('span', { class: 'muted small' }, 'points a test')))),
    !tests.length ? h('p', { class: 'empty' }, 'No tests yet. Marks and graphs show here once this student takes an online test, or once paper test marks go in.') : [
      section('Growth curve', `${growthWords}. Every test, online and on paper, in order, against the batch average.`,
        lineChart({ labels, fit: growth, label: 'Marks in percent, test by test',
          series: [{ name: s.name, values: tests.map((t) => t.percent), cls: 'v-me', dots: true, missing: true },
            { name: 'Batch average', values: tests.map((t) => t.batch_average_percent), cls: 'v-avg', dash: true }],
          tip: tipFor })),
      p.subjects.length ? section('Subjects', weak ? `Strongest in ${strong.subject}, needs the most help in ${weak.subject}. The mark on each bar is the batch average.` : null,
        subjectBars(p.subjects),
        h('div', { class: 'small muted', style: 'margin-top:.4rem' }, 'Each subject, test by test'),
        lineChart({ labels, label: 'Subject marks in percent, test by test',
          series: subjNames.map((name) => ({ name, cls: subjCls(name), dots: true,
            values: tests.map((t) => { const x = (t.subjects || []).find((q) => q.subject === name); return x && x.max ? Math.round(1000 * x.score / x.max) / 10 : null; }) })),
          tip: (i) => { const t = tests[i]; return [h('div', { class: 'vtip-head' }, h('strong', {}, t.name), h('span', { class: 'muted' }, ' · ' + testDay(t.starts_at))),
            t.absent ? h('div', {}, 'Absent') : (t.subjects || []).map((x) => tipRow(`${x.subject} (${x.score} of ${x.max}, batch ${perc((t.batch_subjects || {})[x.subject])})`, perc(x.max ? 100 * x.score / x.max : null), subjCls(x.subject)))]; } })) : null,
      section('Place in the batch', 'How much of the batch scored below this student in each test. Higher is better.',
        lineChart({ labels, label: 'Percentile in the batch, test by test',
          series: [{ name: 'Percentile', values: tests.map((t) => t.percentile), cls: 'v-me', dots: true, missing: true }],
          tip: (i) => { const t = tests[i]; return [h('div', { class: 'vtip-head' }, h('strong', {}, t.name)),
            t.absent ? h('div', {}, 'Absent') : h('div', {}, `Rank ${t.batch_rank} of ${t.batch_taken}, ahead of ${perc(t.percentile)} of the batch`)]; } })),
      section('By type of test', 'Each type of test with its own curve.',
        p.groups.map((g) => h('div', { class: 'pgroup' },
          h('div', { class: 'row spread', style: 'gap:.5rem;flex-wrap:wrap;align-items:baseline' },
            h('strong', {}, (EXAM_SHORT[g.domain] || g.domain || 'Online') + ' · ' + g.test_type),
            h('span', { class: 'small muted' }, `${g.taken} taken${g.missed ? `, ${g.missed} missed` : ''} · average ${perc(g.average) || 'none'} · best ${perc(g.best) || 'none'}`)),
          lineChart({ labels: g.tests.map((t) => testDay(t.starts_at)), height: 170, label: g.test_type + ' marks in percent',
            fit: fitLine(g.tests.map((t) => t.percent)),
            series: [{ name: s.name, values: g.tests.map((t) => t.percent), cls: 'v-me', dots: true, missing: true },
              { name: 'Batch average', values: g.tests.map((t) => t.batch_average_percent), cls: 'v-avg', dash: true }],
            tip: (i) => tipFor(tests.indexOf(g.tests[i])) })))),
      section('Every test', null, h('div', { class: 'table-wrap' }, h('table', {},
        h('thead', {}, h('tr', {}, ['Date', 'Test', 'Marks', 'Rank in batch', 'Batch average', 'Subjects'].map((x) => h('th', {}, x)))),
        h('tbody', {}, tests.slice().reverse().map((t) => h('tr', {},
          h('td', {}, testDay(t.starts_at)), h('td', {}, t.name, h('div', { class: 'small muted' }, t.test_type + (t.kind === 'paper' ? ' · on paper' : ' · online'))),
          h('td', {}, t.absent ? chip('Absent', 'warn') : `${t.score} / ${t.max_marks} (${perc(t.percent)})`),
          h('td', {}, t.absent ? '' : `${t.batch_rank} of ${t.batch_taken}`),
          h('td', {}, t.batch_average == null ? '' : `${t.batch_average} (${perc(t.batch_average_percent)})`),
          h('td', { class: 'small' }, (t.subjects || []).map((x) => `${x.subject} ${x.score}/${x.max}`).join(' · ')))))))),
    ]));
}

/* ---------- students for people with the student review permission (not admins) ---------- */
async function viewReview(tab, extra) {
  const TITLES = { students: 'Batches', student: 'Student profile', marks: 'Paper test marks' };
  const body = h('div');
  mount(shell(h('h1', {}, TITLES[tab]), h('div', { style: 'height:1rem' }), body));
  if (tab === 'student') return adminStudentProfile({ extra }, body);
  if (tab === 'marks') return adminPaperMarks({ extra }, body);
  const r = await api('GET', '/api/review/batches');
  if (!r.batches.length) { body.append(h('p', { class: 'empty' }, 'No batches of your exams yet.')); return; }
  const pick = h('select', { 'aria-label': 'Batch' }, r.batches.map((b) => h('option', { value: b.id }, `${b.name} (${b.students.length})`)));
  pick.value = String(r.batches.some((b) => String(b.id) === String(extra)) ? extra : r.batches[0].id);
  const search = h('input', { type: 'search', placeholder: 'Search by name or roll number', 'aria-label': 'Search students' });
  const list = h('div', { class: 'card table-wrap' });
  const paint = () => {
    const b = r.batches.find((x) => String(x.id) === pick.value);
    const q = search.value.trim().toLowerCase();
    const rows = b.students.filter((st) => !q || st.name.toLowerCase().includes(q) || String(st.roll).toLowerCase().includes(q));
    put(list, rows.length ? h('table', {}, h('thead', {}, h('tr', {}, h('th', {}, 'Roll'), h('th', {}, 'Name'), h('th'))),
      h('tbody', {}, rows.map((st) => h('tr', {}, h('td', {}, st.roll), h('td', {}, st.name, st.paused ? [' ', chip('Paused', 'warn tiny')] : null),
        h('td', {}, feature('analysis') ? h('a', { class: 'btn small primary', href: '#/student/' + st.id }, 'View profile') : null)))))
      : h('p', { class: 'muted' }, b.students.length ? 'Nobody matches.' : 'No students in this batch yet.'));
  };
  pick.addEventListener('change', () => { history.replaceState(null, '', '#/students/' + pick.value); paint(); });
  search.addEventListener('input', paint);
  body.append(h('div', { class: 'row', style: 'gap:.6rem;flex-wrap:wrap;margin-bottom:.8rem' }, pick, search,
    feature('analysis') ? h('a', { class: 'btn small', href: '#/marks/' + pick.value, onclick: (e) => { e.currentTarget.href = '#/marks/' + pick.value; } }, 'Paper test marks') : null), list);
  paint();
}

/* ---------- paper test marks: typed in, or read from a filled sheet ---------- */
function parseCsv(text) {
  const rows = [[]]; let cell = '', q = false;
  text = text.replace(/^﻿/, '');
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (q) { if (ch === '"') { if (text[i + 1] === '"') { cell += '"'; i++; } else q = false; } else cell += ch; }
    else if (ch === '"') q = true;
    else if (ch === ',' || ch === ';' || ch === '\t') { rows[rows.length - 1].push(cell); cell = ''; }
    else if (ch === '\n' || ch === '\r') { if (ch === '\r' && text[i + 1] === '\n') i++; rows[rows.length - 1].push(cell); cell = ''; rows.push([]); }
    else cell += ch;
  }
  rows[rows.length - 1].push(cell);
  return rows.map((r) => r.map((c) => c.trim())).filter((r) => r.some((c) => c));
}
const SUBJ_ALIAS = { maths: 'mathematics', math: 'mathematics', phy: 'physics', chem: 'chemistry', bio: 'biology' };
const MARK_TYPES = ['Weekly test', 'Unit test', 'Chapter test', 'Full mock', 'Part test'];

async function adminPaperMarks(d, body) {
  const bid = Number(d.extra);
  let data = await api('GET', `/api/admin/batches/${bid}/paper-tests`);
  const host = h('div', { class: 'stack' });
  body.append(host);
  const fmtDay = (s) => new Date(s + 'T00:00:00').toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric' });

  function list() {
    const canAdd = data.can_edit.length > 0;
    put(host,
      h('div', { class: 'row spread', style: 'gap:.5rem;flex-wrap:wrap' },
        h('a', { class: 'btn small', href: spath('students/' + bid) }, 'All students of ' + data.batch.name),
        canAdd && data.students.length ? h('button', { class: 'btn small primary', type: 'button', onclick: () => editor(null) }, 'Enter marks of a paper test') : null),
      h('p', { class: 'muted' }, 'Marks of tests written on paper. They join the online tests in each student\'s profile and growth curve.'),
      canAdd && data.exams.length ? h('div', { class: 'card stack' },
        h('strong', {}, 'Paper exams with no marks yet'),
        data.exams.map((e) => h('div', { class: 'row spread', style: 'gap:.5rem;flex-wrap:wrap' },
          h('span', {}, h('strong', {}, e.name), h('span', { class: 'muted small' }, ` · ${fmtDay(e.held_on)}${e.test_type ? ' · ' + e.test_type : ''}`)),
          h('button', { class: 'btn small', type: 'button', onclick: () => editor(null, e) }, 'Enter marks')))) : null,
      !data.students.length ? h('p', { class: 'empty' }, 'Add students to this batch first. Marks go in against each student.') : null,
      data.tests.length ? h('div', { class: 'card table-wrap' }, h('table', {},
        h('thead', {}, h('tr', {}, ['Date', 'Test', 'Out of', 'Marks in', 'Average', 'Top', ''].map((x) => h('th', {}, x)))),
        h('tbody', {}, data.tests.map((t) => h('tr', {},
          h('td', {}, fmtDay(t.held_on)),
          h('td', {}, t.name, h('div', { class: 'small muted' }, (EXAM_SHORT[t.domain] || t.domain) + ' · ' + t.test_type)),
          h('td', {}, t.max_marks), h('td', {}, `${t.entered} of ${data.students.length}`),
          h('td', {}, t.average == null ? '' : t.average), h('td', {}, t.top == null ? '' : t.top),
          h('td', { class: 'row' },
            data.can_edit.includes(t.domain) ? h('button', { class: 'btn small', type: 'button', onclick: async () => {
              const full = await attempt(() => api('GET', '/api/admin/paper-tests/' + t.id));
              if (full) editor(full);
            } }, 'Edit') : null,
            data.can_edit.includes(t.domain) ? h('button', { class: 'btn small danger', type: 'button', onclick: async () => {
              if (!confirm(`Delete the marks of ${t.name}? They leave every student's profile.`)) return;
              const r = await attempt(() => api('DELETE', '/api/admin/paper-tests/' + t.id));
              if (r) { data = r; toast('Marks deleted.'); list(); }
            } }, 'Delete') : null)))))) : (data.students.length ? h('p', { class: 'empty' }, 'No paper test marks yet.') : null));
  }

  function editor(test, fromExam) {
    const src = test || fromExam || {};
    const today = new Date().toISOString().slice(0, 10);
    const domainsAll = data.can_edit;
    const firstDomain = domainsAll.includes(src.domain) ? src.domain : domainsAll[0];
    const examSubs = (e) => ((data.exam_subjects || {})[e] || []).map((x) => ({ subject: x, max: '' }));
    let subjects = test ? test.subjects.map((s) => ({ ...s }))
      : (fromExam && fromExam.subjects.length ? fromExam.subjects.map((s) => ({ subject: s, max: '' }))
        : (examSubs(firstDomain).length ? examSubs(firstDomain) : [{ subject: '', max: '' }]));
    const subjList = h('datalist', { id: 'mark-subjects' }, [...new Set(['Total', ...Object.values(data.exam_subjects || {}).flat()])].map((x) => h('option', { value: x })));
    const marks = {};      // student id -> { subject: text }
    const absent = {};     // student id -> true
    data.students.forEach((s) => {
      const m = test ? test.marks[String(s.id)] : null;
      if (test && !m) absent[s.id] = true;
      marks[s.id] = {};
      if (m) Object.entries(m).forEach(([k, v]) => { marks[s.id][k] = String(v); });
    });
    const name = h('input', { value: src.name || '', maxlength: 120, placeholder: 'Unit test 3', required: true });
    const day = h('input', { type: 'date', value: src.held_on || today, max: today, required: true });
    const types = [...new Set([...MARK_TYPES, ...data.test_types])];
    const type = h('input', { value: src.test_type || '', list: 'mark-types', placeholder: 'Weekly test' });
    const typeList = h('datalist', { id: 'mark-types' }, types.map((t) => h('option', { value: t })));
    const domains = data.can_edit;
    const domain = h('select', { onchange: () => {
      if (!test && !fromExam && !subjects.some((x) => x.max) && examSubs(domain.value).length) { subjects = examSubs(domain.value); paintSubjects(); paintGrid(); }
    } }, domains.map((e) => h('option', { value: e }, EXAM_SHORT[e] || e)));
    domain.value = firstDomain;
    const subjBox = h('div', { class: 'stack', style: 'gap:.4rem' });
    const grid = h('div', { class: 'table-wrap' });
    const note = h('div', { class: 'small muted' });

    const total = (sid) => subjects.reduce((a, s) => a + (Number(marks[sid][s.subject]) || 0), 0);
    function paintSubjects() {
      put(subjBox, subjects.map((s, i) => h('div', { class: 'row', style: 'gap:.4rem;flex-wrap:wrap' },
        h('input', { value: s.subject, placeholder: 'Subject, or Total', 'aria-label': 'Subject', list: 'mark-subjects', style: 'flex:1;min-width:9rem',
          onchange: (e) => { const old = s.subject; s.subject = e.target.value.trim(); data.students.forEach((st) => { if (old in marks[st.id]) { marks[st.id][s.subject] = marks[st.id][old]; delete marks[st.id][old]; } }); paintGrid(); } }),
        h('input', { value: s.max, type: 'number', min: 1, step: 'any', placeholder: 'Out of', 'aria-label': 'Out of', style: 'width:6rem',
          onchange: (e) => { s.max = e.target.value; paintGrid(); } }),
        subjects.length > 1 ? h('button', { class: 'btn small', type: 'button', onclick: () => { subjects.splice(i, 1); paintSubjects(); paintGrid(); } }, 'Remove') : null)),
      h('div', {}, h('button', { class: 'btn small', type: 'button', onclick: () => { subjects.push({ subject: '', max: '' }); paintSubjects(); paintGrid(); } }, 'Add a subject')));
    }
    function paintGrid() {
      const named = subjects.filter((s) => s.subject);
      const totalOut = named.reduce((a, s) => a + (Number(s.max) || 0), 0);
      put(grid, h('table', { class: 'marks-grid' },
        h('thead', {}, h('tr', {}, h('th', {}, 'Roll'), h('th', {}, 'Name'),
          named.map((s) => h('th', {}, s.subject, s.max ? h('div', { class: 'small muted' }, 'out of ' + s.max) : null)),
          named.length > 1 ? h('th', {}, 'Total', totalOut ? h('div', { class: 'small muted' }, 'out of ' + totalOut) : null) : null,
          h('th', {}, 'Absent'))),
        h('tbody', {}, data.students.map((st) => {
          const tot = h('td', { class: 'small' }, absent[st.id] ? '' : String(total(st.id)));
          const inputs = named.map((s) => h('td', {}, h('input', { type: 'number', step: 'any', class: 'mark-in', value: marks[st.id][s.subject] ?? '',
            disabled: !!absent[st.id], 'aria-label': `${s.subject} marks of ${st.name}`,
            oninput: (e) => { marks[st.id][s.subject] = e.target.value; tot.textContent = String(total(st.id)); } })));
          return h('tr', { class: absent[st.id] ? 'is-absent' : '' }, h('td', {}, st.roll), h('td', {}, st.name), inputs,
            named.length > 1 ? tot : null,
            h('td', {}, h('input', { type: 'checkbox', checked: !!absent[st.id], 'aria-label': `${st.name} was absent`,
              onchange: (e) => { if (e.target.checked) absent[st.id] = true; else delete absent[st.id]; paintGrid(); } })));
        }))));
      const filled = data.students.filter((st) => !absent[st.id] && named.every((s) => String(marks[st.id][s.subject] ?? '').trim() !== '')).length;
      note.textContent = `${filled} of ${data.students.length} students have marks, ${Object.keys(absent).length} absent.`;
    }

    const download = () => {
      const named = subjects.filter((s) => s.subject);
      const head = ['Roll', 'Name', ...named.map((s) => s.max ? `${s.subject} (out of ${s.max})` : s.subject), 'Absent'];
      const lines = [head, ...data.students.map((st) => [st.roll, st.name, ...named.map((s) => marks[st.id][s.subject] ?? ''), absent[st.id] ? 'yes' : ''])];
      const blob = new Blob(['﻿' + lines.map((r) => r.map(csvCell).join(',')).join('\r\n')], { type: 'text/csv' });
      const a = h('a', { href: URL.createObjectURL(blob), download: `${data.batch.name} ${name.value.trim() || 'marks'}.csv` });
      document.body.append(a); a.click(); setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
    };
    const upload = h('input', { type: 'file', accept: '.csv,text/csv', hidden: true, onchange: async (e) => {
      const f = e.target.files[0]; e.target.value = '';
      if (!f) return;
      if (/\.xlsx?$/i.test(f.name)) return toast('Save the sheet from Excel as CSV first, then upload that.', true);
      const rows = parseCsv(await f.text());
      if (rows.length < 2) return toast('That sheet has no rows of marks.', true);
      const head = rows[0].map((x) => x.toLowerCase());
      const rollCol = head.findIndex((x) => /roll/.test(x));
      if (rollCol < 0) return toast('The sheet needs a Roll column to match the students.', true);
      const absCol = head.findIndex((x) => /absent/.test(x));
      const skip = new Set([rollCol, absCol, head.findIndex((x) => x === 'name' || /student/.test(x)), head.findIndex((x) => x === 'total')]);
      const cols = rows[0].map((x, i) => ({ i, raw: x })).filter((c) => !skip.has(c.i) && c.raw);
      cols.forEach((c) => {
        const m = c.raw.match(/^(.*?)\s*\((?:out of|max|\/)\s*([\d.]+)\)\s*$/i) || c.raw.match(/^(.*?)\s*\/\s*([\d.]+)\s*$/);
        c.subject = (m ? m[1] : c.raw).trim();
        c.max = m ? m[2] : '';
        const key = (n) => { const k = n.toLowerCase().replace(/[^a-z]/g, ''); return SUBJ_ALIAS[k] || k; };
        let s = subjects.find((x) => key(x.subject) === key(c.subject));
        if (!s) { subjects = subjects.filter((x) => x.subject); s = { subject: c.subject, max: c.max }; subjects.push(s); }
        if (!s.max && c.max) s.max = c.max;
        c.subject = s.subject;
      });
      const byRoll = new Map(data.students.map((st) => [String(st.roll).toLowerCase(), st]));
      let matched = 0; const unknown = [];
      rows.slice(1).forEach((r) => {
        const st = byRoll.get(String(r[rollCol] || '').toLowerCase());
        if (!st) { if (r[rollCol]) unknown.push(r[rollCol]); return; }
        matched++;
        if (absCol >= 0 && /^(y|yes|a|ab|absent|1|true)$/i.test(r[absCol] || '')) { absent[st.id] = true; return; }
        const blank = cols.every((c) => !(r[c.i] || '').trim());
        if (blank) { absent[st.id] = true; return; }
        delete absent[st.id];
        cols.forEach((c) => { marks[st.id][c.subject] = (r[c.i] || '').trim(); });
      });
      paintSubjects(); paintGrid();
      toast(`Read marks for ${matched} student${matched === 1 ? '' : 's'}.` + (unknown.length ? ` ${unknown.length === 1 ? 'One roll number is' : unknown.length + ' roll numbers are'} not in this batch: ${unknown.slice(0, 5).join(', ')}.` : '') + ' Check them, then save.', unknown.length > 0);
    } });

    const save = async () => {
      const named = subjects.filter((s) => s.subject);
      const payload = { name: name.value, held_on: day.value, domain: domain.value, test_type: type.value, exam_id: test ? test.exam_id : (fromExam ? fromExam.id : null),
        subjects: named.map((s) => ({ subject: s.subject, max: s.max })), marks: {} };
      data.students.forEach((st) => {
        if (absent[st.id]) { payload.marks[st.id] = null; return; }
        if (named.every((s) => String(marks[st.id][s.subject] ?? '').trim() === '')) { payload.marks[st.id] = null; return; }
        payload.marks[st.id] = Object.fromEntries(named.map((s) => [s.subject, marks[st.id][s.subject] ?? '']));
      });
      const blankRows = data.students.filter((st) => !absent[st.id] && named.every((s) => String(marks[st.id][s.subject] ?? '').trim() === '')).length;
      if (blankRows && !confirm(`${blankRows} student${blankRows === 1 ? ' has' : 's have'} no marks and will be saved as absent. Save anyway?`)) return;
      const r = await attempt(() => test ? api('PUT', '/api/admin/paper-tests/' + test.id, payload) : api('POST', `/api/admin/batches/${bid}/paper-tests`, payload));
      if (r) { data = r; toast('Marks saved. They show in each student\'s profile.'); list(); }
    };

    put(host,
      h('div', { class: 'row spread', style: 'gap:.5rem;flex-wrap:wrap' },
        h('h2', { style: 'margin:0' }, test ? 'Change the marks of ' + test.name : 'Marks of a paper test'),
        h('button', { class: 'btn small', type: 'button', onclick: list }, 'Back to the list')),
      h('div', { class: 'card stack' },
        h('div', { class: 'grid-2' }, field('Test name', name), field('Held on', day),
          field('Type of test', h('span', {}, type, typeList), 'Each type gets its own curve in the profile.'),
          domains.length > 1 ? field('Exam', domain) : null),
        field('Subjects and their marks', h('div', {}, subjBox, subjList), 'Keep one subject called Total if you only have total marks.')),
      h('div', { class: 'card stack' },
        h('div', { class: 'row spread', style: 'gap:.5rem;flex-wrap:wrap' },
          h('strong', {}, 'Marks'),
          h('div', { class: 'row', style: 'gap:.4rem;flex-wrap:wrap' },
            h('button', { class: 'btn small', type: 'button', onclick: download }, 'Download the sheet'),
            h('button', { class: 'btn small', type: 'button', onclick: () => upload.click() }, 'Upload a filled sheet'), upload)),
        h('p', { class: 'small muted', style: 'margin:0' }, 'Type the marks here, or download the sheet with every student\'s roll number, fill it in Excel, save it as CSV and upload it. Leave a row empty, or write yes under Absent, for a student who missed the test.'),
        grid, note),
      h('div', { class: 'row', style: 'gap:.5rem' },
        h('button', { class: 'btn primary', type: 'button', onclick: save }, 'Save marks'),
        h('button', { class: 'btn', type: 'button', onclick: list }, 'Cancel')));
    paintSubjects(); paintGrid();
    name.focus();
  }

  list();
}

function setBankExamDialog(d, w) {
  const pick = h('select', { required: true }, examOptions(d));
  const dlg = openDialog('Which exam is ' + w.name + ' for?', h('form', { class: 'stack', onsubmit: async (ev) => {
    ev.preventDefault();
    if (await adminCall(() => api('PUT', '/api/admin/workspaces/' + w.id, { exam: pick.value }), 'Bank moved to its exam.')) dlg.close();
  } }, field('Exam', pick), h('button', { class: 'btn primary', type: 'submit' }, 'Save')));
}

async function finalPapersDialog(w) {
  const r = await attempt(() => api('GET', `/api/ws/${w.id}/papers`));
  if (!r) return;
  const dlg = openDialog(w.subject + ', ' + w.batch, r.papers.length
    ? h('ul', {}, r.papers.map((p) => h('li', {}, h('a', { href: '#/paper/' + p.id, onclick: () => dlg.close() }, p.title), ' ', h('span', { class: 'muted small' }, fmtDate(p.finalized_at)))))
    : h('p', { class: 'muted' }, 'No finalized papers yet.'));
}

/* ---------- admin: exams (schedule, progress, the assembled paper) ---------- */
// Dates are YYYY-MM-DD strings in India time; these work on them at noon UTC so no time zone moves a day.
const isoDay = (d) => d.toISOString().slice(0, 10);
const dayOf = (iso) => new Date(iso + 'T12:00:00Z');
const todayIso = () => new Date(Date.now() + 19800000).toISOString().slice(0, 10);
const addDays = (iso, n) => { const d = dayOf(iso); d.setUTCDate(d.getUTCDate() + n); return isoDay(d); };
const mondayOf = (iso) => addDays(iso, -((dayOf(iso).getUTCDay() + 6) % 7));
const shortDay = (iso, opts) => dayOf(iso).toLocaleDateString('en-IN', Object.assign({ day: 'numeric', month: 'short', timeZone: 'UTC' }, opts || {}));
const examView = { tab: 'week', exam: '', month: '' };

function examStatus(e) {
  if (e.sent_to_print_at) return chip('Sent to printing', 'final');
  if (e.complete) return chip('All subjects in', 'final');
  if (e.late && e.late.length) return chip('Late: ' + e.late.join(', '), 'warn');
  return chip(`${e.submitted} of ${e.total} in`, e.days_left <= 2 && e.days_left >= 0 ? 'warn' : 'set_aside');
}

function examRow(e) {
  return h('a', { class: 'exam-row', href: '#/admin/exams/' + e.id },
    h('div', { class: 'exam-when' }, h('span', {}, dayOf(e.exam_date).toLocaleDateString('en-IN', { weekday: 'short', timeZone: 'UTC' })),
      h('strong', {}, String(Number(e.exam_date.slice(8)))),
      h('span', {}, dayOf(e.exam_date).toLocaleDateString('en-IN', { month: 'short', timeZone: 'UTC' }))),
    h('div', { class: 'grow' },
      h('div', { class: 'row', style: 'gap:.4rem' }, h('strong', {}, e.name), e.test_type ? chip(e.test_type, 'tiny') : null,
        EXAM_SHORT[e.domain] ? h('span', { class: 'small muted' }, EXAM_SHORT[e.domain]) : null),
      h('div', { class: 'small muted' }, e.batch, ' · ', e.complete || e.sent_to_print_at ? `${e.total} subjects` :
        `papers due ${shortDay(e.papers_due, { weekday: 'short' })}`),
      h('progress', { class: 'read', max: e.total || 1, value: e.submitted, 'aria-label': `${e.submitted} of ${e.total} subjects in` })),
    examStatus(e));
}

function examMonth(list, box) {
  const month = examView.month || todayIso().slice(0, 7);
  const first = month + '-01';
  const start = mondayOf(first);
  const byDay = new Map();
  list.forEach((e) => { if (!byDay.has(e.exam_date)) byDay.set(e.exam_date, []); byDay.get(e.exam_date).push(e); });
  const shift = (n) => { const d = dayOf(first); d.setUTCMonth(d.getUTCMonth() + n); examView.month = isoDay(d).slice(0, 7); render(); };
  const cells = [];
  for (let i = 0; i < 42; i++) {
    const day = addDays(start, i);
    if (i >= 35 && day.slice(0, 7) !== month) break;
    const items = byDay.get(day) || [];
    cells.push(h('div', { class: 'cal-day' + (day.slice(0, 7) !== month ? ' other' : '') + (day === todayIso() ? ' today' : '') },
      h('div', { class: 'cal-num' }, String(Number(day.slice(8)))),
      items.map((e) => h('a', { class: 'cal-exam' + (e.late && e.late.length ? ' late' : e.complete ? ' done' : ''), href: '#/admin/exams/' + e.id,
        title: `${e.name}, ${e.batch}: ${e.submitted} of ${e.total} in` }, e.name))));
  }
  box.append(h('div', { class: 'card' },
    h('div', { class: 'row spread', style: 'margin-bottom:.75rem' },
      h('button', { class: 'btn small', type: 'button', onclick: () => shift(-1), 'aria-label': 'Previous month' }, '←'),
      h('h2', { style: 'margin:0' }, dayOf(first).toLocaleDateString('en-IN', { month: 'long', year: 'numeric', timeZone: 'UTC' })),
      h('button', { class: 'btn small', type: 'button', onclick: () => shift(1), 'aria-label': 'Next month' }, '→')),
    h('div', { class: 'cal' }, ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].map((d) => h('div', { class: 'cal-head' }, d)), cells)));
}

async function adminExams(d, body) {
  if (d.extra && d.extra !== 'new') return adminExam(d, body, Number(d.extra));
  const res = await api('GET', '/api/admin/exams');
  const domains = [...new Set(res.exams.map((e) => e.domain).filter(Boolean))];
  if (examView.exam && !domains.includes(examView.exam)) examView.exam = '';
  const all = res.exams.filter((e) => !examView.exam || e.domain === examView.exam);
  const groups = {
    week: all.filter((e) => e.days_left >= 0 && e.days_left <= 6).sort((a, b) => a.exam_date.localeCompare(b.exam_date)),
    coming: all.filter((e) => e.days_left > 6).sort((a, b) => a.exam_date.localeCompare(b.exam_date)),
    done: all.filter((e) => e.days_left < 0),
  };
  const late = all.filter((e) => e.days_left >= 0 && e.late && e.late.length).length;
  const tab = (key, label) => h('button', { class: 'seg-btn', type: 'button', 'aria-pressed': String(examView.tab === key),
    onclick: () => { examView.tab = key; render(); } }, label + (groups[key] ? ` (${groups[key].length})` : ''));
  const box = h('div', {});
  body.append(
    h('div', { class: 'row spread', style: 'margin-bottom:1rem;gap:.6rem' },
      h('p', { class: 'muted', style: 'margin:0' }, late ? h('strong', { style: 'color:var(--danger)' }, `${late} exam${late === 1 ? ' has' : 's have'} late papers. `) : null,
        'Plan the month on a sheet and upload it. Upload it again after a change.'),
      h('div', { class: 'row' },
        h('button', { class: 'btn primary', type: 'button', onclick: () => scheduleDialog(d) }, 'Upload schedule'),
        h('button', { class: 'btn', type: 'button', onclick: () => examEditor(d, null) }, 'New exam'))),
    h('div', { class: 'row', style: 'margin-bottom:1rem;gap:.6rem' },
      h('div', { class: 'seg', role: 'group', 'aria-label': 'Which exams' }, tab('week', 'Next 7 days'), tab('coming', 'Later'), tab('done', 'Done'), tab('month', 'Month')),
      domains.length > 1 ? h('div', { class: 'seg', role: 'group', 'aria-label': 'Exam' },
        [''].concat(domains).map((x) => h('button', { class: 'seg-btn', type: 'button', 'aria-pressed': String(examView.exam === x),
          onclick: () => { examView.exam = x; render(); } }, x ? EXAM_SHORT[x] || x : 'All'))) : null),
    box);
  if (examView.tab === 'month') examMonth(all, box);
  else {
    const list = groups[examView.tab];
    if (!list.length) box.append(h('div', { class: 'card empty' }, examView.tab === 'week' ? 'No exams in the next 7 days.'
      : examView.tab === 'coming' ? 'Nothing planned after the next 7 days yet. Upload the schedule sheet.' : 'No past exams yet.'));
    const weeks = new Map();
    list.forEach((e) => { const k = mondayOf(e.exam_date); if (!weeks.has(k)) weeks.set(k, []); weeks.get(k).push(e); });
    [...weeks].forEach(([monday, items]) => box.append(h('div', { class: 'card exam-week' },
      h('h3', {}, monday === mondayOf(todayIso()) ? 'This week' : 'Week of ' + shortDay(monday, { weekday: 'short' })),
      items.map(examRow))));
  }
  if (d.extra === 'new') { history.replaceState(null, '', '#/admin/exams'); examEditor(d, null); }
}

// The schedule sheet (Excel or CSV): one exam per row. It is checked first and shown row by row; nothing is made
// until "Make" is pressed. Uploading the sheet again updates the exams it already made.
function scheduleDialog(d) {
  let source = null;  // { kind: 'file', blob } or { kind: 'text' }
  const paste = h('textarea', { style: 'font-family:monospace;min-height:6rem', placeholder: 'Or paste the rows here, headings first, as CSV' ,
    oninput: () => { source = paste.value.trim() ? { kind: 'text' } : null; put(result); } });
  const file = h('input', { type: 'file', accept: '.xlsx,.csv,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    onchange: (e) => { const f = e.target.files[0]; source = f ? { kind: 'file', blob: f } : null; paste.value = ''; put(result); if (f) send(true); } });
  const result = h('div', { class: 'stack', 'aria-live': 'polite' });
  async function send(check) {
    if (!source) return toast('Choose the sheet first.', true);
    put(result, h('p', { class: 'muted' }, check ? 'Checking the sheet…' : 'Making the exams…'));
    let res;
    try {
      res = source.kind === 'file'
        ? await uploadFile('/api/admin/exams/import-file?check=' + (check ? 1 : 0), source.blob)
        : await api('POST', '/api/admin/exams/import', { csv: paste.value, check });
    } catch (err) { put(result, h('div', { class: 'banner warn' }, err.message)); return; }
    if (!check) {
      dlg.close();
      toast([res.added ? `${res.added} exam${res.added === 1 ? '' : 's'} made` : '', res.updated ? `${res.updated} updated` : '']
        .filter(Boolean).join(', ') + (res.errors.length ? `. ${res.errors.length} row${res.errors.length === 1 ? '' : 's'} left out.` : '.') || 'Nothing to change.');
      render();
      return;
    }
    const n = res.added + res.updated;
    const label = { new: chip('New', 'fresh'), update: chip('Changes', 'set_aside'), same: chip('No change', 'used'), error: chip('Problem', 'warn') };
    put(result,
      h('div', { class: 'banner' + (res.errors.length ? ' warn' : '') },
        [`${res.added} new`, `${res.updated} to update`, `${res.same} unchanged`].join(', ') +
        (res.errors.length ? `. ${res.errors.length} row${res.errors.length === 1 ? ' has a problem' : 's have problems'}: fix ${res.errors.length === 1 ? 'it' : 'them'} in the sheet and upload again, or go ahead without ${res.errors.length === 1 ? 'it' : 'them'}.` : '.')),
      h('div', { class: 'sheet-check' }, h('table', {},
        h('thead', {}, h('tr', {}, ['Row', 'Exam', 'Date', 'Batches', 'Subjects', ''].map((x) => h('th', {}, x)))),
        h('tbody', {}, res.rows.map((r) => [
          h('tr', { class: r.status === 'error' ? 'bad' : '' }, h('td', {}, r.row), h('td', {}, h('strong', {}, r.name || '—')),
            h('td', {}, /^\d{4}-/.test(r.date) ? shortDay(r.date, { weekday: 'short' }) : r.date,
              r.papers_due && r.status !== 'error' ? h('div', { class: 'small muted' }, 'papers due ' + shortDay(r.papers_due)) : null),
            h('td', { class: 'small' }, r.batches.join(', ')), h('td', { class: 'small' }, r.subjects.join(', ')),
            h('td', {}, label[r.status], r.changes.length ? h('div', { class: 'small muted' }, r.changes.join(', ')) : null)),
          r.error ? h('tr', { class: 'bad' }, h('td', {}), h('td', { colspan: 5, class: 'small' }, r.error)) : null])))),
      h('div', { class: 'row' },
        n ? h('button', { class: 'btn primary', type: 'button', onclick: () => send(false) },
          [res.added ? `Make ${res.added} exam${res.added === 1 ? '' : 's'}` : '', res.updated ? `update ${res.updated}` : ''].filter(Boolean).join(' and ').replace(/^u/, 'U'))
          : h('p', { class: 'muted', style: 'margin:0' }, res.errors.length ? 'Nothing can be made until a row is fixed.' : 'Everything in the sheet is already in Qrafted.'),
        h('button', { class: 'btn', type: 'button', onclick: () => { file.value = ''; paste.value = ''; source = null; put(result); } }, 'Choose another sheet')));
  }
  const dlg = openDialog('Upload the exam schedule', h('div', { class: 'stack' },
    h('ol', { class: 'steps small' },
      h('li', {}, h('a', { href: '/api/admin/exams/sheet', download: 'exam_schedule.xlsx' }, 'Download the blank sheet'),
        '. It already lists your batches, paper formats and subjects.'),
      h('li', {}, 'Fill in one row per exam for the month, or further ahead.'),
      h('li', {}, 'Upload it here. You see every row before anything is made. To change exams later, fix the sheet and upload it again.')),
    field('Excel or CSV file', file), h('details', {}, h('summary', { class: 'small' }, 'Paste rows instead'), paste,
      h('button', { class: 'btn small', type: 'button', style: 'margin-top:.4rem', onclick: () => send(true) }, 'Check these rows')),
    result));
  dlg.classList.add('wide');
}

// Create an exam, or change its name, date and sections. Sections are the subject workspaces of one batch, in order.
function examEditor(d, exam) {
  const name = h('input', { type: 'text', required: true, value: exam ? exam.name : '', maxlength: 120, placeholder: 'For example Unit test 3' });
  const day = h('input', { type: 'date', required: true, value: exam ? exam.exam_date : '' });
  // papers due: two days before the exam unless set; it follows the exam date until someone changes it
  const due = h('input', { type: 'date', value: exam ? exam.papers_due : '' });
  let dueTouched = !!(exam && exam.papers_due_set);
  const dueDefault = () => { if (!day.value) return ''; const t = todayIso(), d2 = addDays(day.value, -2); return d2 < t ? (t < day.value ? t : day.value) : d2; };
  const followDay = () => { if (!dueTouched) due.value = dueDefault(); due.max = day.value; };
  day.addEventListener('change', followDay); day.addEventListener('input', followDay);
  due.addEventListener('change', () => { dueTouched = true; });
  if (exam) due.max = exam.exam_date;
  const duration = h('input', { type: 'text', maxlength: 40, value: exam ? exam.duration : '', placeholder: 'For example 3 hours' });
  const testType = h('input', { type: 'text', maxlength: 60, value: exam ? exam.test_type || '' : '', placeholder: 'For example Weekly test', list: 'test-types' });
  const testTypes = h('datalist', { id: 'test-types' }, ['Weekly test', 'Unit test', 'Part test', 'Full mock test', 'Grand test'].map((t) => h('option', { value: t })));
  const fpSel = h('select', {}, h('option', { value: '' }, 'Simple first page'));
  let fpAll = null;
  const paintFirstPages = () => {
    if (!fpAll) return;
    const t = state.templates.find((x) => String(x.id) === String(tpl.value));
    const dom = exam ? exam.domain : (t && t.spec.exam) || '';
    const keep = fpSel.value || (exam && exam.first_page_id ? String(exam.first_page_id) : '');
    const mine = fpAll.filter((f) => !f.domain || f.domain === dom);
    put(fpSel, h('option', { value: '' }, 'Simple first page'), mine.map((f) => h('option', { value: f.id }, f.name)));
    fpSel.value = mine.some((f) => String(f.id) === keep) ? keep : '';
  };
  api('GET', '/api/first-pages').then((r) => { fpAll = r.first_pages; paintFirstPages(); }).catch(() => {});
  let batchIds = exam ? exam.batch_ids.slice() : [];
  const batchBox = h('div', { class: 'row' }, d.batches.map((b) => h('label', { class: 'chip-check' },
    h('input', { type: 'checkbox', checked: batchIds.includes(b.id), disabled: !!exam, onchange: (e) => {
      batchIds = e.target.checked ? batchIds.concat(b.id) : batchIds.filter((x) => x !== b.id); paintFormats(); paintSections();
    } }), ' ', b.name, tagsOf(b).length ? h('span', { class: 'small muted' }, ` (${tagText(b)})`) : null)));
  const tpl = h('select', { required: true, disabled: !!exam, value: exam ? exam.template_id : '' }, h('option', { value: '' }, 'Choose a format'), options(state.templates, (t) => t.name));
  const tplHint = h('div', { class: 'hint' });
  // The formats for the exams the chosen batches sit, grouped by exam; formats tied to no exam come last.
  function paintFormats() {
    if (exam) return;
    const keep = tpl.value;
    const sits = [...new Set(d.batches.filter((b) => batchIds.includes(b.id)).flatMap(tagsOf))];
    const fit = state.templates.filter((t) => !sits.length || sits.some((e) => fitsExam(t, e)));
    const groups = {};
    fit.forEach((t) => { const ex = fmtExams(t); (ex.length ? ex : ['']).forEach((e) => { if (!sits.length || !e || sits.includes(e)) (groups[e] || (groups[e] = [])).push(t); }); });
    const keys = Object.keys(groups).sort((a, b) => (a === '') - (b === '') || (FMT_ORDER.indexOf(a) - FMT_ORDER.indexOf(b)));
    put(tpl, h('option', { value: '' }, 'Choose a format'), keys.map((e) => h('optgroup', { label: e ? EXAM_SHORT[e] || e : 'Any exam' },
      groups[e].map((t) => h('option', { value: t.id }, t.name)))));
    tpl.value = fit.some((t) => String(t.id) === keep) ? keep : '';
    tplHint.textContent = sits.length ? `Formats for ${sits.map((e) => EXAM_SHORT[e] || e).join(', ')}, the exams these batches sit.` : 'Choose batches to see only their exams\' formats.';
    if (tpl.value !== keep) { layout.paint(); paintFirstPages(); }
  }
  let durationTouched = !!(exam && exam.duration);
  duration.addEventListener('input', () => { durationTouched = !!duration.value.trim(); });
  const layout = layoutPicker(() => (state.templates.find((t) => String(t.id) === String(tpl.value)) || {}).spec, exam ? exam.layout : null, !!exam);
  tpl.addEventListener('change', () => {
    layout.paint(); paintSections(); paintFirstPages();
    const t = state.templates.find((x) => String(x.id) === String(tpl.value));
    if (!durationTouched) duration.value = t ? minutesText(t.spec.duration_min) : '';
  });
  const secBox = h('div', { class: 'stack', style: 'gap:.3rem' });
  const err = h('div', { class: 'error', role: 'alert' });
  let order = exam ? exam.sections.map((s) => s.workspace_id) : [];
  const submitted = new Set(exam ? exam.sections.filter((s) => s.submitted).map((s) => s.workspace_id) : []);
  function paintSections() {
    // the banks of the format's exam (an older bank serves only its own batch)
    const t = state.templates.find((x) => String(x.id) === String(tpl.value));
    const domain = exam ? exam.domain : t && t.spec.exam;
    const ws = d.workspaces.filter((w) => (domain ? w.exam === domain : true) && (w.batch_id == null || batchIds.includes(w.batch_id)));
    if (!exam) order = order.filter((id) => ws.some((w) => w.id === id));
    const rows = [...order.map((id) => ws.find((w) => w.id === id)).filter(Boolean), ...ws.filter((w) => !order.includes(w.id))];
    put(secBox, ws.length ? rows.map((w) => {
      const on = order.includes(w.id);
      const i = order.indexOf(w.id);
      const makers = w.people.filter((p) => p.perms.includes('generate')).map((p) => p.name);
      return h('div', { class: 'row sec-pick' },
        h('label', { class: 'grow', style: 'margin:0;font-weight:400' }, h('input', { type: 'checkbox', checked: on, disabled: submitted.has(w.id), onchange: (e) => {
          order = e.target.checked ? order.concat(w.id) : order.filter((x) => x !== w.id); paintSections();
        } }), ` ${w.subject}`, h('span', { class: 'small muted' }, makers.length ? ` (${makers.join(', ')})` : ' (nobody may generate yet)'),
        submitted.has(w.id) ? h('span', { class: 'small muted' }, ' submitted') : null),
        on ? h('button', { class: 'btn small', type: 'button', 'aria-label': 'Move ' + w.subject + ' up', disabled: i === 0, onclick: () => { order.splice(i - 1, 0, order.splice(i, 1)[0]); paintSections(); } }, '\u2191') : null,
        on ? h('button', { class: 'btn small', type: 'button', 'aria-label': 'Move ' + w.subject + ' down', disabled: i === order.length - 1, onclick: () => { order.splice(i + 1, 0, order.splice(i, 1)[0]); paintSections(); } }, '\u2193') : null);
    }) : h('p', { class: 'muted small' }, tpl.value ? 'This exam has no question banks yet. Make them on Banks.' : 'Choose the format first.'));
  }
  paintFormats();
  paintSections();
  const dlg = openDialog(exam ? 'Change exam' : 'New exam', h('form', { class: 'stack', onsubmit: async (ev) => {
    ev.preventDefault(); err.textContent = '';
    try {
      const fpId = fpSel.value ? Number(fpSel.value) : null;
      if (due.value && day.value && due.value > day.value) throw new Error('The papers are due after the exam. Pick a day on or before the exam.');
      if (exam) await api('PUT', '/api/admin/exams/' + exam.id, { name: name.value, exam_date: day.value, duration: duration.value, workspace_ids: order,
        test_type: testType.value, ...(fpAll ? { first_page_id: fpId } : {}), ...(dueTouched || due.value !== exam.papers_due ? { papers_due: due.value } : {}) });
      else {
        const r = await api('POST', '/api/admin/exams', { name: name.value, exam_date: day.value, duration: duration.value, batch_ids: batchIds, template_id: Number(tpl.value), layout: layout.value(), workspace_ids: order,
          test_type: testType.value, first_page_id: fpId, papers_due: due.value });
        location.hash = '#/admin/exams/' + r.id;
      }
      dlg.close(); toast(exam ? 'Exam saved.' : 'Exam created. The paper makers can see it now.'); render();
    } catch (e) { err.textContent = e.message; }
  } }, field('Name', name), h('div', { class: 'grid2' }, field('Exam date', day), field('Papers due by', due, 'Reminders go by this day. Two days before the exam unless you change it.')),
  field('Batches', batchBox, 'One exam can be for several batches.'),
  field('Paper format', tpl, 'Every subject uses this format for its part of the paper.'), tplHint,
  h('div', { class: 'field' }, h('label', {}, 'Sections, in the order they appear in the paper'), secBox),
  h('details', { class: 'more', open: !!(exam && (exam.duration || exam.test_type || exam.first_page_id)) },
    h('summary', {}, 'More: duration, type of test, first page, paper layout'),
    layout.el,
    field('Duration (optional)', duration, 'Printed on the first page. Left empty, the usual duration from Printing is used.'),
    h('div', { class: 'grid2' }, field('Type of test (optional)', h('span', {}, testType, testTypes), 'Printed in the Type of test box.'),
      field('First page', fpSel, h('span', {}, 'Make saved ones under ', h('a', { href: '#/admin/print' }, 'First page'), '.')))),
  err, h('button', { class: 'btn primary', type: 'submit' }, exam ? 'Save exam' : 'Create exam')));
}

async function adminExam(d, body, examId) {
  const e = await api('GET', '/api/admin/exams/' + examId);
  let order = e.sections.map((s) => s.id);
  const saveOrder = h('button', { class: 'btn small', type: 'button', hidden: true, onclick: () => adminCall(() => api('POST', `/api/admin/exams/${e.id}/order`, { section_ids: order }), 'Subject order saved.') }, 'Save this order');
  const list = h('ol', { class: 'exam-sections' });
  function paint() {
    put(list, order.map((sid, i) => {
      const s = e.sections.find((x) => x.id === sid);
      return h('li', {}, h('div', { class: 'grow' }, h('strong', {}, s.subject), h('span', { class: 'muted' }, ' ' + s.teacher),
        h('div', { class: 'small muted' }, s.submitted ? `Submitted: ${s.paper_title}` : s.drafts ? `Working on it (${s.drafts} draft${s.drafts === 1 ? '' : 's'})` : 'Not started')),
      s.submitted ? chip('In', 'final') : chip('Pending', 'set_aside'),
      s.submitted ? h('a', { class: 'btn small', href: '#/paper/' + s.paper_id }, 'View') : null,
      s.submitted ? h('button', { class: 'btn small', type: 'button', onclick: () => {
        const reason = prompt(`Ask ${s.teacher} for a new ${s.subject} paper? Add a note for them (optional):`, '');
        if (reason !== null) adminCall(() => api('POST', `/api/admin/exams/${e.id}/sections/${s.id}/return`, { reason }), 'Returned to the teacher.');
      } }, 'Return') : null,
      h('button', { class: 'btn small', type: 'button', 'aria-label': 'Move ' + s.subject + ' up', disabled: i === 0, onclick: () => { order.splice(i - 1, 0, order.splice(i, 1)[0]); saveOrder.hidden = false; paint(); } }, '\u2191'),
      h('button', { class: 'btn small', type: 'button', 'aria-label': 'Move ' + s.subject + ' down', disabled: i === order.length - 1, onclick: () => { order.splice(i + 1, 0, order.splice(i, 1)[0]); saveOrder.hidden = false; paint(); } }, '\u2193'));
    }));
  }
  paint();
  body.append(h('div', { class: 'crumbs' }, h('a', { href: '#/admin/exams' }, 'All exams')),
    h('div', { class: 'card stack' },
      h('div', { class: 'row spread' }, h('div', {}, h('h2', {}, e.name),
        h('div', { class: 'small muted' }, `${e.batch}, ${shortDay(e.exam_date, { weekday: 'short' })} (${examDay(e)})${e.duration ? ', ' + e.duration : ''}. Format ${e.template}${e.preset ? ' (' + e.preset + ')' : ''}, ${e.marks_per_section} marks per subject.`),
        h('div', { class: 'small' }, `Papers due ${shortDay(e.papers_due, { weekday: 'long' })}`, e.complete ? null
          : e.late.length ? h('strong', { style: 'color:var(--danger)' }, `. Late: ${e.late.join(', ')}.`)
          : e.due_days_left >= 0 ? `, ${e.due_days_left === 0 ? 'today' : e.due_days_left === 1 ? 'tomorrow' : 'in ' + e.due_days_left + ' days'}.` : '.')),
      h('div', { class: 'row' },
        h('button', { class: 'btn small', type: 'button', onclick: () => examEditor(d, e) }, 'Change'),
        h('button', { class: 'btn small danger', type: 'button', onclick: async () => {
          if (!confirm('Delete this exam? Submitted papers stay with the teachers.')) return;
          if (await attempt(() => api('DELETE', '/api/admin/exams/' + e.id))) { location.hash = '#/admin/exams'; }
        } }, 'Delete'))),
      h('div', { class: 'row' }, h('strong', {}, `${e.submitted} of ${e.total} sections in`),
        h('progress', { class: 'read grow', max: e.total || 1, value: e.submitted, 'aria-label': 'Sections submitted' })),
      list, h('div', { class: 'row' }, saveOrder),
      e.complete
        ? h('div', { class: 'banner' }, h('div', { class: 'row spread' }, h('span', {}, e.sent_to_print_at ? 'Every section is in and the full paper went to printing.' : 'Every section is in. The full paper is ready.'),
          h('div', { class: 'row' }, h('a', { class: 'btn', href: '#/exam/' + e.id }, 'Open the full paper'),
            h('button', { class: 'btn', type: 'button', onclick: () => makeTestDialog(d, e) }, 'Make an online test'),
            h('button', { class: 'btn primary', type: 'button', onclick: () => {
              const who = e.printers.length ? e.printers.join(', ') : 'nobody yet (give someone the print permission under People)';
              if (confirm(`Send the full paper to the printing staff (${who})?`)) adminCall(() => api('POST', `/api/admin/exams/${e.id}/send-to-print`), 'Sent to printing.');
            } }, e.sent_to_print_at ? 'Send to printing again' : 'Send to printing'))),
          h('div', { class: 'small', style: 'margin-top:.4rem' }, e.sent_to_print_at
            ? `Sent to printing on ${fmtDate(e.sent_to_print_at)}. Printing staff: ${e.printers.join(', ') || 'none'}.`
            : `Not sent: nobody had the print permission. Printing staff: ${e.printers.join(', ') || 'none yet'}.`))
        : h('p', { class: 'hint' }, 'When the reviewers have finalized every subject, the full paper goes to the printing staff by itself.')));
}

/* ---------- admin: saved first pages (a photo of the institute's own first page, with boxes) ---------- */
const FP_SAMPLE = () => ({ title: 'Unit test 3', assembled: true, test_type: 'Weekly test', batch: 'Batch A', duration: '3 hours',
  exam_date: new Date(Date.now() + 19800000).toISOString().slice(0, 10), total_marks: 300, subject: 'Physics, Chemistry, Mathematics' });
const fpExamName = (dom) => (dom ? EXAM_SHORT[dom] || dom : 'Every exam');

async function savedFirstPages(d, box) {
  const r = await api('GET', '/api/first-pages');
  const domains = (d.head ? [''] : []).concat(r.domains || []);
  const card = (fp) => h('div', { class: 'card fp-card' },
    h('img', { src: fp.image_url, alt: 'First page ' + fp.name }),
    h('strong', {}, fp.name),
    h('div', { class: 'small muted' }, `${fpExamName(fp.domain)}. ${fp.boxes.length} box${fp.boxes.length === 1 ? '' : 'es'}` +
      (fp.used_by ? `, used by ${fp.used_by} exam${fp.used_by === 1 ? '' : 's'}.` : '.')),
    h('div', { class: 'row' }, h('a', { class: 'btn small primary', href: '#/admin/print/' + fp.id }, 'Edit'),
      h('button', { class: 'btn small danger', type: 'button', onclick: async () => {
        const msg = fp.used_by ? `Delete "${fp.name}"? The ${fp.used_by} exam${fp.used_by === 1 ? '' : 's'} using it will print the simple first page instead.` : `Delete "${fp.name}"?`;
        if (confirm(msg) && await attempt(() => api('DELETE', '/api/admin/first-pages/' + fp.id))) { toast('Deleted.'); render(); }
      } }, 'Delete')));
  const groups = domains.map((dom) => [dom, r.first_pages.filter((f) => f.domain === dom)]).filter(([dom, list]) => list.length || dom);
  put(box, h('div', { class: 'card stack' },
    h('div', { class: 'row spread' }, h('div', {}, h('h2', { style: 'margin:0' }, 'Saved first pages'),
      h('p', { class: 'muted small', style: 'margin:.2rem 0 0' }, 'Design your first page once on a blank A4 page, or upload a scan or PDF of the one you print. Each exam fills in its own details. Pick one when you schedule an exam.')),
    h('button', { class: 'btn primary', type: 'button', onclick: () => newFirstPageDialog(domains) }, 'New first page')),
    r.first_pages.length ? groups.map(([dom, list]) => list.length ? h('div', { class: 'stack' },
      h('h3', { style: 'margin:.4rem 0 0' }, fpExamName(dom)), h('div', { class: 'fp-list' }, list.map(card))) : null)
      : h('p', { class: 'muted' }, 'None yet. Until you save one, papers print the simple first page below.')));
}

function newFirstPageDialog(domains) {
  const name = h('input', { type: 'text', required: true, maxlength: 80, placeholder: 'For example Weekly test' });
  const exam = h('select', {}, domains.map((dom) => h('option', { value: dom }, fpExamName(dom))));
  const how = (v, label, hint, checked) => h('label', { class: 'check', style: 'align-items:flex-start' },
    h('input', { type: 'radio', name: 'fp-how', value: v, checked, onchange: () => paint() }), h('span', {}, h('strong', {}, label), h('br'), h('span', { class: 'small muted' }, hint)));
  const blank = how('blank', 'Design it on a blank page', 'Place the logo, the institute name, lines, instructions and the exam\'s details where you want them, like a small Word page.', true);
  const upload = how('upload', 'Upload a scan or PDF', 'A scan, photo or PDF of the first page you print. It is fitted onto A4 without stretching, and boxes cover the old details.', false);
  const file = h('input', { type: 'file', accept: 'image/png,image/jpeg,image/webp,application/pdf' });
  const fileField = field('Scan, photo or PDF of the first page', file, 'A PDF or a straight scan works best. Only the first page of a PDF is used.');
  const err = h('div', { class: 'error', role: 'alert' });
  const go = h('button', { class: 'btn primary', type: 'submit' }, 'Start designing');
  const isBlank = () => blank.querySelector('input').checked;
  const paint = () => { fileField.hidden = isBlank(); go.textContent = isBlank() ? 'Start designing' : 'Upload and mark the boxes'; };
  const dlg = openDialog('New first page', h('form', { class: 'stack', onsubmit: async (ev) => {
    ev.preventDefault(); err.textContent = '';
    const q = `domain=${encodeURIComponent(exam.value)}&name=${encodeURIComponent(name.value)}`;
    if (!isBlank() && !file.files[0]) { err.textContent = 'Choose the scan, photo or PDF first.'; return; }
    const label = go.textContent;
    go.disabled = true; go.textContent = isBlank() ? 'Making the page...' : 'Uploading...';
    try {
      let r;
      if (isBlank()) {
        const res = await fetch(`/api/admin/first-pages?${q}&blank=1`, { method: 'POST', credentials: 'same-origin', headers: { 'X-Qrafted': '1' } });
        r = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(r.error || 'The page could not be made.');
      }
      else {
        const f = file.files[0];
        const pdf = f.type === 'application/pdf' || /\.pdf$/i.test(f.name || '');
        r = await uploadFile(`/api/admin/first-pages?${q}`, pdf ? f : await shrinkPhoto(f, 2000));
      }
      dlg.close(); location.hash = '#/admin/print/' + r.id;
    } catch (e) { err.textContent = e.message; go.disabled = false; go.textContent = label; }
  } }, field('Name', name), domains.length > 1 ? field('Exam', exam) : null,
  h('div', { class: 'stack', style: 'gap:.5rem' }, blank, upload), fileField, err, go));
  paint();
}

async function firstPageEditor(d, body, id) {
  let fp = await api('GET', '/api/first-pages/' + id);
  const tpl = await api('GET', '/api/print/template').catch(() => ({}));
  let boxes = fp.boxes.map((b) => Object.assign({}, b));
  let sel = null, dirty = false;
  const sample = FP_SAMPLE();
  const nameIn = h('input', { type: 'text', maxlength: 80, value: fp.name, oninput: () => { dirty = true; } });
  const instr = h('textarea', { rows: 6, maxlength: 4000, placeholder: 'One instruction per line. They are numbered for you.', oninput: () => { dirty = true; paint(); } }, fp.instructions);
  const img = h('img', { src: fp.image_url, alt: '' });
  const canvas = h('div', { class: 'fp-canvas', 'aria-label': 'The first page with its boxes' }, img);
  const side = h('div', { class: 'card stack' });
  const values = () => firstPageValues({ instructions: instr.value }, sample, tpl);
  const used = () => new Set(boxes.map((b) => b.field));

  function paint() { repaintBoxes(); paintSide(); }
  function repaintBoxes() {
    [...canvas.querySelectorAll('.fp-box')].forEach((n) => n.remove());
    const v = values();
    boxes.forEach((b, i) => {
      const shown = b.field === 'instructions' && !v.instructions.length ? 'Instructions go here'
        : b.field === 'text' && !b.text ? 'Type your text in the panel'
          : b.field === 'logo' && !tpl.logo_url ? 'Add a logo under Print settings' : fpBoxValue(b, v, tpl);
      const node = fpBoxNode(b, shown,
        { onpointerdown: (e) => startDrag(e, i, 'move') });
      if (i === sel) node.classList.add('sel');
      node.append(h('span', { class: 'fp-tag' }, FP_FIELDS[b.field] || FP_EXTRA[b.field]),
        h('span', { class: 'fp-handle', 'aria-hidden': 'true', onpointerdown: (e) => { e.stopPropagation(); startDrag(e, i, 'size'); } }));
      canvas.append(node);
    });
  }

  function startDrag(e, i, mode) {
    e.preventDefault();
    sel = i; paint();
    const rect = canvas.getBoundingClientRect();
    const b = boxes[i], x0 = e.clientX, y0 = e.clientY, start = Object.assign({}, b);
    const move = (ev) => {
      const dx = (ev.clientX - x0) / rect.width, dy = (ev.clientY - y0) / rect.height;
      if (mode === 'move') {
        b.x = Math.min(Math.max(0, start.x + dx), 1 - b.w); b.y = Math.min(Math.max(0, start.y + dy), 1 - b.h);
      } else {
        b.w = Math.min(Math.max(0.03, start.w + dx), 1 - b.x); b.h = Math.min(Math.max(0.012, start.h + dy), 1 - b.y);
      }
      const node = canvas.querySelectorAll('.fp-box')[i];
      Object.assign(node.style, { left: b.x * 100 + '%', top: b.y * 100 + '%', width: b.w * 100 + '%', height: b.h * 100 + '%' });
    };
    const up = () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up); dirty = true; paint(); };
    window.addEventListener('pointermove', move); window.addEventListener('pointerup', up);
  }

  function addBox(field) {
    const big = field === 'instructions';
    const y = 0.1 + 0.05 * (boxes.length % 8);
    const box = field === 'line' ? { field, x: 0.06, y, w: 0.88, h: 0.012, size: 12, align: 'left', bold: false }
      : field === 'logo' ? { field, x: 0.06, y: 0.03, w: 0.16, h: 0.08, size: 12, align: 'center', bold: false }
        : field === 'text' ? { field, x: 0.1, y, w: 0.8, h: 0.05, size: 12, align: 'left', bold: false, text: '' }
          : { field, x: 0.1, y: big ? 0.55 : y, w: big ? 0.8 : 0.45, h: big ? 0.3 : 0.035, size: big ? 11 : 13, align: 'left', bold: field === 'exam_name' };
    boxes.push(box);
    sel = boxes.length - 1; dirty = true; paint();
  }
  // Arrow keys move the chosen box a little; with Shift, they resize it.
  const nudge = (e) => {
    if (sel == null || !canvas.isConnected || /INPUT|TEXTAREA|SELECT/.test((document.activeElement || {}).tagName || '')) return;
    const d = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
    if (!d) return;
    e.preventDefault();
    const b = boxes[sel], step = 0.004;
    if (e.shiftKey) { b.w = Math.min(Math.max(0.03, b.w + d[0] * step), 1 - b.x); b.h = Math.min(Math.max(0.008, b.h + d[1] * step), 1 - b.y); }
    else { b.x = Math.min(Math.max(0, b.x + d[0] * step), 1 - b.w); b.y = Math.min(Math.max(0, b.y + d[1] * step), 1 - b.h); }
    dirty = true; paint();
  };
  document.addEventListener('keydown', nudge);

  function paintSide() {
    const free = Object.keys(FP_FIELDS).filter((f) => !used().has(f));
    const b = sel != null ? boxes[sel] : null;
    const set = (k, v) => { b[k] = v; dirty = true; paint(); };
    put(side,
      h('h2', { style: 'margin:0' }, 'Boxes'),
      h('p', { class: 'small muted', style: 'margin:0' }, 'Add a piece, then drag it where you want it. Drag the orange dot to resize it, or use the arrow keys (Shift to resize). The exam\'s details are filled in for each paper.'),
      h('strong', { class: 'small' }, 'Same on every paper'),
      h('div', { class: 'row', style: 'flex-wrap:wrap;gap:.35rem' }, Object.keys(FP_EXTRA).filter((f) => f !== 'logo' || !used().has('logo'))
        .map((f) => h('button', { class: 'btn small', type: 'button', onclick: () => addBox(f) }, '+ ' + FP_EXTRA[f]))),
      h('strong', { class: 'small' }, 'Filled in for each exam'),
      free.length ? h('div', { class: 'row', style: 'flex-wrap:wrap;gap:.35rem' }, free.map((f) => h('button', { class: 'btn small', type: 'button', onclick: () => addBox(f) }, '+ ' + FP_FIELDS[f])))
        : h('p', { class: 'small muted' }, 'Every detail has a box.'),
      b ? h('div', { class: 'stack', style: 'border-top:1px solid var(--line,#ddd);padding-top:.6rem' },
        h('strong', {}, FP_FIELDS[b.field] || FP_EXTRA[b.field]),
        b.field === 'logo' ? field(tpl.logo_url ? 'Change the logo' : 'Upload the logo', h('input', { type: 'file', accept: 'image/png,image/jpeg,image/webp', onchange: async (e) => {
          const f = e.target.files[0]; if (!f) return;
          try {
            await uploadFile('/api/admin/print/logo', await shrinkPhoto(f, 800));
            Object.assign(tpl, await api('GET', '/api/print/template')); paint(); toast('Logo saved. It prints on every paper.');
          } catch (x) { toast(x.message, true); }
        } }), 'The same logo shows on the simple first page.') : null,
        b.field === 'text' ? field('What it says', h('textarea', { rows: 4, maxlength: 2000, placeholder: 'For example the institute\'s address, or a rule for students', oninput: (e) => { b.text = e.target.value; dirty = true; repaintBoxes(); } }, b.text || '')) : null,
        FP_FIELDS[b.field] && b.field !== 'instructions' ? field('Words before it', h('input', { type: 'text', maxlength: 60, value: b.label || '', placeholder: 'For example Date:', oninput: (e) => { b.label = e.target.value; dirty = true; repaintBoxes(); } })) : null,
        h('div', { class: 'grid2' },
          field('Text size', h('select', { onchange: (e) => set('size', Number(e.target.value)) },
            [8, 9, 10, 11, 12, 13, 14, 16, 18, 20, 24, 28, 32].map((n) => h('option', { value: n, selected: n === b.size }, n + ' pt')))),
          field('Line up', h('select', { onchange: (e) => set('align', e.target.value) },
            [['left', 'Left'], ['center', 'Centre'], ['right', 'Right']].map(([v, t]) => h('option', { value: v, selected: v === b.align }, t))))),
        b.field === 'line' ? null : h('div', { class: 'row', style: 'gap:1rem' },
          h('label', { class: 'check' }, h('input', { type: 'checkbox', checked: b.bold, onchange: (e) => set('bold', e.target.checked) }), ' Bold'),
          h('label', { class: 'check' }, h('input', { type: 'checkbox', checked: !!b.border, onchange: (e) => set('border', e.target.checked) }), ' Border')),
        h('button', { class: 'btn small danger', type: 'button', onclick: () => { boxes.splice(sel, 1); sel = null; dirty = true; paint(); } }, 'Remove this box'))
        : boxes.length ? h('p', { class: 'small muted', style: 'margin:0' }, 'Tap a box to change its size or remove it.') : null,
      field('Name', nameIn),
      used().has('instructions') ? field('Instructions', instr, 'Printed in the Instructions box.') : null);
  }

  const err = h('div', { class: 'error', role: 'alert' });
  const photoIn = h('input', { type: 'file', accept: 'image/png,image/jpeg,image/webp,application/pdf', class: 'visually-hidden', id: 'fp-photo', onchange: async (e) => {
    const f = e.target.files[0]; e.target.value = '';
    if (!f) return;
    const pdf = f.type === 'application/pdf' || /\.pdf$/i.test(f.name || '');
    try { fp = await uploadFile(`/api/admin/first-pages/${fp.id}/image`, pdf ? f : await shrinkPhoto(f, 2000)); img.src = fp.image_url; toast('Background changed. The boxes stay where they were.'); } catch (x) { toast(x.message, true); }
  } });
  const save = async () => {
    err.textContent = '';
    try {
      fp = await api('PUT', '/api/admin/first-pages/' + fp.id, { name: nameIn.value, boxes, instructions: instr.value });
      dirty = false; toast('First page saved.');
    } catch (e) { err.textContent = e.message; }
  };
  const clean = h('label', { class: 'check' }, h('input', { type: 'checkbox', onchange: (e) => canvas.classList.toggle('clean', e.target.checked) }), ' Show as printed');
  window.addEventListener('hashchange', () => document.removeEventListener('keydown', nudge), { once: true });
  body.append(h('div', { class: 'crumbs' }, h('a', { href: '#/admin/print', onclick: (e) => { if (dirty && !confirm('Leave without saving the boxes?')) e.preventDefault(); } }, 'All first pages')),
    h('div', { class: 'row spread', style: 'margin:.4rem 0 .8rem' },
      h('div', { class: 'small muted' }, `${fpExamName(fp.domain)}. The sample details are only for this preview: each exam fills in its own.`),
      h('div', { class: 'row' }, clean, photoIn, h('label', { class: 'btn small', for: 'fp-photo' }, 'Upload a background'),
        h('a', { class: 'btn small', href: '/print?firstpage=' + fp.id, target: '_blank', rel: 'noopener' }, 'Print a test page'),
        h('button', { class: 'btn primary', type: 'button', onclick: save }, 'Save'))),
    err,
    h('div', { class: 'fp-editor' }, h('div', {}, canvas), side));
  paint();
}

/* ---------- admin: the first page of printed papers ---------- */
async function adminPrint(d, body) {
  if (d && d.extra) return firstPageEditor(d, body, Number(d.extra));
  const saved = d ? h('div', { style: 'margin-bottom:1rem' }) : null;
  if (saved) { body.append(saved); await savedFirstPages(d, saved); }
  let tpl = await api('GET', '/api/print/template');
  const f = {
    institute_name: h('input', { type: 'text', maxlength: 120, value: tpl.institute_name }),
    show_logo: h('input', { type: 'checkbox', checked: tpl.show_logo }),
    duration: h('input', { type: 'text', maxlength: 40, value: tpl.duration, placeholder: 'For example 3 hours' }),
    layout: h('select', {}, h('option', { value: 'one', selected: tpl.layout === 'one' }, 'One column, full width'),
      h('option', { value: 'two', selected: tpl.layout === 'two' }, 'Two columns with a rule between')),
    own_page: h('input', { type: 'checkbox', checked: tpl.own_page }),
    instructions: h('textarea', { rows: 7, maxlength: 4000 }, tpl.instructions),
    extra_lines: h('textarea', { rows: 3 }, tpl.extra_lines.join('\n')),
  };
  const value = () => ({ institute_name: f.institute_name.value, show_logo: f.show_logo.checked, duration: f.duration.value,
    layout: f.layout.value, own_page: f.own_page.checked, instructions: f.instructions.value,
    extra_lines: f.extra_lines.value.split('\n').map((x) => x.trim()).filter(Boolean) });
  const preview = h('div', { class: 'fp-preview', 'aria-label': 'Preview of the first page' });
  const sample = { title: 'Unit test 3', batch: 'Batch A', subject: 'Physics, Chemistry, Mathematics', total_marks: 300,
    exam_date: new Date(Date.now() + 19800000).toISOString().slice(0, 10), sections: [
      { subject: 'Physics', name: 'Section A', marks: 4, items: new Array(20) }, { subject: 'Physics', name: 'Section B', marks: 4, items: new Array(5) },
      { subject: 'Chemistry', name: 'Section A', marks: 4, items: new Array(20) }, { subject: 'Chemistry', name: 'Section B', marks: 4, items: new Array(5) },
      { subject: 'Mathematics', name: 'Section A', marks: 4, items: new Array(20) }, { subject: 'Mathematics', name: 'Section B', marks: 4, items: new Array(5) }] };
  const paint = () => put(preview, firstPageNode(Object.assign({}, tpl, value()), sample, { ownPage: f.own_page.checked }));
  Object.values(f).forEach((el) => el.addEventListener('input', paint));
  Object.values(f).forEach((el) => el.addEventListener('change', paint));
  const logoState = h('div', { class: 'row' });
  const logoInput = h('input', { type: 'file', accept: 'image/png,image/jpeg,image/webp', class: 'visually-hidden', id: 'logo-file', onchange: async (e) => {
    const file = e.target.files[0];
    e.target.value = '';
    if (!file) return;
    try { tpl = await uploadFile('/api/admin/print/logo', file); toast('Logo saved.'); paintLogo(); paint(); } catch (err) { toast(err.message, true); }
  } });
  function paintLogo() {
    put(logoState, tpl.logo_url ? h('img', { class: 'logo-thumb', src: tpl.logo_url, alt: 'Current logo' }) : h('span', { class: 'muted small' }, 'No logo yet.'),
      h('label', { class: 'btn small', for: 'logo-file' }, tpl.logo_url ? 'Change logo' : 'Upload logo'),
      tpl.logo_url ? h('button', { class: 'btn small', type: 'button', onclick: async () => {
        tpl = await api('DELETE', '/api/admin/print/logo'); paintLogo(); paint();
      } }, 'Remove') : null);
  }
  paintLogo();
  const err = h('div', { class: 'error', role: 'alert' });
  body.append(h('div', { class: 'print-admin' },
    h('form', { class: 'card stack', onsubmit: async (ev) => {
      ev.preventDefault(); err.textContent = '';
      try { tpl = await api('PUT', '/api/admin/print/template', value()); toast('First page saved. Every paper printed from now on uses it.'); paint(); } catch (e) { err.textContent = e.message; }
    } },
    h('h2', {}, d ? 'Simple first page' : 'First page of every printed paper'),
    d ? h('p', { class: 'muted small', style: 'margin:0' }, 'Used when an exam has no saved first page.') : null,
    h('p', { class: 'muted small', style: 'margin:0' }, 'The exam name, date, batch, subjects and maximum marks come from the paper itself. Maximum marks are added up from its sections.'),
    field('Institute name', f.institute_name),
    h('div', { class: 'field' }, h('label', {}, 'Logo'), logoState, logoInput,
      h('label', { class: 'check' }, f.show_logo, ' Show the logo'), h('div', { class: 'hint' }, 'PNG, JPEG or WebP. It is printed at most 22 mm high.')),
    h('div', { class: 'grid2' }, field('Usual duration', f.duration, 'An exam can set its own.'), field('Usual layout', f.layout, 'You can switch it on the print page.')),
    h('label', { class: 'check' }, f.own_page, ' Put the first page on its own sheet, with the table of sections'),
    field('General instructions', f.instructions, 'One instruction per line. They are numbered for you.'),
    field('Extra lines', f.extra_lines, 'Optional, one per line, at most 8. For example Name: ________ or Roll number: ________.'),
    err, h('div', { class: 'row' }, h('button', { class: 'btn primary', type: 'submit' }, 'Save first page'))),
    h('div', { class: 'stack' }, h('h2', { class: 'small muted', style: 'margin:0' }, 'Preview (a sample three-subject paper)'), preview)));
  paint();
}

// The admin signs out a person's remembered devices (a lost phone, a teacher who left).
async function devicesDialog(u) {
  const box = h('div');
  async function paint() {
    const res = await attempt(() => api('GET', `/api/admin/users/${u.id}/devices`));
    if (!res) return;
    put(box, deviceList(res.devices, async (dv) => {
      if (await attempt(() => api('DELETE', `/api/admin/users/${u.id}/devices/${dv.id}`))) { toast('Signed out.'); paint(); }
    }));
  }
  openDialog(`Devices of ${u.name}`, h('div', { class: 'stack' },
    h('p', { class: 'small muted', style: 'margin:0' }, 'Phones and computers where this person ticked "Keep me signed in". Signing one out ends its session at once.'),
    box,
    h('div', {}, h('button', { class: 'btn small danger', type: 'button', onclick: async () => {
      if (!confirm(`Sign out every device of ${u.name}?`)) return;
      if (await attempt(() => api('DELETE', `/api/admin/users/${u.id}/devices`))) { toast('All devices signed out.'); paint(); render(); }
    } }, 'Sign out all'))));
  paint();
}

// A person's permissions: a grid of the admin's banks (rows) and the five permissions (columns).
function grantsDialog(d, u) {
  const grid = new Map();
  const banks = d.workspaces;
  const rows = banks.map((w) => {
    const have = new Set((u.grants || {})[String(w.id)] || []);
    const boxes = Object.keys(PERM_NAMES).map((p) => {
      const cb = h('input', { type: 'checkbox', checked: have.has(p), 'aria-label': `${PERM_NAMES[p]} in ${w.name}` });
      return [p, cb];
    });
    grid.set(w.id, boxes);
    const all = h('input', { type: 'checkbox', 'aria-label': 'Everything in ' + w.name, checked: boxes.every(([, cb]) => cb.checked),
      onchange: (e) => boxes.forEach(([, cb]) => { cb.checked = e.target.checked; }) });
    return h('tr', {}, h('td', {}, h('strong', {}, w.name)), h('td', {}, all), boxes.map(([, cb]) => h('td', { style: 'text-align:center' }, cb)));
  });
  const err = h('div', { class: 'error', role: 'alert' });
  const dlg = openDialog('Permissions of ' + u.name, h('div', { class: 'stack' },
    u.exam_admin && u.exam_admin.length ? h('p', { class: 'banner' }, `Exam admin of ${u.exam_admin.map((e) => EXAM_SHORT[e] || e).join(', ')}: everything in those banks already.`) : null,
    h('p', { class: 'muted small', style: 'margin:0' }, 'Pick what this person may do in each bank. Their screens show only these.'),
    banks.length ? h('div', { style: 'overflow-x:auto' }, h('table', {},
      h('thead', {}, h('tr', {}, h('th', {}, 'Bank'), h('th', {}, 'All'), Object.values(PERM_NAMES).map((n) => h('th', { class: 'small' }, n)))),
      h('tbody', {}, rows))) : h('p', { class: 'muted' }, 'Make a bank first (Banks).'),
    err,
    h('button', { class: 'btn primary', type: 'button', onclick: async () => {
      const grants = {};
      grid.forEach((boxes, wid) => { grants[wid] = boxes.filter(([, cb]) => cb.checked).map(([p]) => p); });
      try { await api('PUT', `/api/admin/users/${u.id}/grants`, { grants }); dlg.close(); toast('Permissions saved.'); render(); } catch (e) { err.textContent = e.message; }
    } }, 'Save permissions')));
}

function examAdminDialog(d, u) {
  const boxes = d.exams.map((e) => [e.code, h('input', { type: 'checkbox', checked: (u.exam_admin || []).includes(e.code) })]);
  const dlg = openDialog('Exams ' + u.name + ' runs', h('div', { class: 'stack' },
    h('p', { class: 'muted small', style: 'margin:0' }, 'An exam admin can do everything in that exam\'s banks, batches and exams, and gives the permissions there.'),
    boxes.map(([code, cb]) => h('label', { class: 'row', style: 'margin:0' }, cb, ' ', EXAM_SHORT[code] || code)),
    h('button', { class: 'btn primary', type: 'button', onclick: async () => {
      const exam_admin = boxes.filter(([, cb]) => cb.checked).map(([c]) => c);
      if (await attempt(() => api('PUT', '/api/admin/users/' + u.id, { exam_admin }))) { dlg.close(); toast('Saved.'); render(); }
    } }, 'Save')));
}

// People: one plain line per person, a panel per person, jobs instead of ticks (Dec 2026).
// A job is a set of permissions in a bank. The five permissions stay underneath ("Fine-tune").
const JOBS = {
  setter: { name: 'Paper setter', perms: ['generate'], what: 'makes papers' },
  writer: { name: 'Question writer', perms: ['questions'], what: 'adds questions' },
  reviewer: { name: 'Reviewer', perms: ['review_questions', 'review_papers'], what: 'checks new questions and papers' },
  printer: { name: 'Printer', perms: ['print'], what: 'prints papers' },
};
const jobsOf = (perms) => Object.keys(JOBS).filter((j) => JOBS[j].perms.every((p) => perms.includes(p)));
const extraPerms = (perms) => perms.filter((p) => !jobsOf(perms).some((j) => JOBS[j].perms.includes(p)));
const permsOfJobs = (jobs) => [...new Set(jobs.flatMap((j) => JOBS[j].perms))];
const examRank = (e) => { const o = Object.keys(EXAM_SHORT); return e ? (o.includes(e) ? o.indexOf(e) : o.length) : o.length + 1; };
const roleOf = (u) => (u.role === 'admin' ? 'Head admin' : u.exam_admin.length ? `${u.exam_admin.map((e) => EXAM_SHORT[e] || e).join(', ')} admin` : 'Staff');
const bankOf = (d, wid) => d.workspaces.find((x) => String(x.id) === String(wid));

// "Paper setter, Reviewer: Physics (JEE Main, NEET)": banks with the same jobs and subject share one line.
function accessLines(d, u) {
  if (u.role === 'admin') return ['Runs everything'];
  const groups = new Map();
  Object.entries(u.grants || {}).forEach(([wid, ps]) => {
    const w = bankOf(d, wid);
    if (!w || !ps.length) return;
    const label = jobsOf(ps).map((j) => JOBS[j].name).concat(extraPerms(ps).map((p) => PERM_SHORT[p])).join(', ');
    const key = label + '|' + w.subject;
    if (!groups.has(key)) groups.set(key, { label, subject: w.subject, exams: [] });
    groups.get(key).exams.push(w.exam);
  });
  const lines = [...groups.values()].map((g) => `${g.label}: ${g.subject}` + (g.exams.some(Boolean)
    ? ` (${g.exams.sort((a, b) => examRank(a) - examRank(b)).map((e) => (e ? EXAM_SHORT[e] || e : 'other')).join(', ')})` : ''));
  if ((u.review || []).length) lines.push(`Student profiles: ${u.review.map((e) => EXAM_SHORT[e] || e).join(', ')}`);
  if (u.exam_admin.length) lines.unshift(`Runs everything in ${u.exam_admin.map((e) => EXAM_SHORT[e] || e).join(', ')}`);
  return lines;
}

// Pick banks: one row per subject, one column per exam (a tick where that bank exists).
function bankPicker(d, chosen) {
  const banks = d.workspaces;
  const exams = [...new Set(banks.map((w) => w.exam || ''))].sort((a, b) => examRank(a) - examRank(b));
  const subjects = [...new Set(banks.map((w) => w.subject))].sort();
  const boxes = new Map();
  const cell = (s, e) => {
    const here = banks.filter((w) => w.subject === s && (w.exam || '') === e);
    if (!here.length) return h('td', { class: 'muted', style: 'text-align:center' }, '–');
    return h('td', { style: 'text-align:center' }, here.map((w) => {
      const cb = h('input', { type: 'checkbox', checked: chosen.has(w.id), 'aria-label': w.name, title: w.name });
      boxes.set(w.id, cb);
      return here.length > 1 ? h('label', { class: 'small', style: 'display:block;margin:0' }, cb, ' ', w.batch || w.name) : cb;
    }));
  };
  const colAll = (e) => h('input', { type: 'checkbox', 'aria-label': 'All of ' + (EXAM_SHORT[e] || e || 'other'),
    onchange: (ev) => banks.filter((w) => (w.exam || '') === e).forEach((w) => { boxes.get(w.id).checked = ev.target.checked; }) });
  const rowAll = (s) => h('input', { type: 'checkbox', 'aria-label': 'All of ' + s,
    onchange: (ev) => banks.filter((w) => w.subject === s).forEach((w) => { boxes.get(w.id).checked = ev.target.checked; }) });
  const el = banks.length ? h('div', { style: 'overflow-x:auto' }, h('table', { class: 'bank-pick' },
    h('thead', {}, h('tr', {}, h('th', {}, 'Subject'), exams.map((e) => h('th', { class: 'small', style: 'text-align:center' }, e ? EXAM_SHORT[e] || e : 'Other', h('br'), colAll(e))), h('th', { class: 'small' }, 'All'))),
    h('tbody', {}, subjects.map((s) => h('tr', {}, h('td', {}, h('strong', {}, s)), exams.map((e) => cell(s, e)), h('td', {}, rowAll(s)))))))
    : h('p', { class: 'muted' }, 'Make a bank first (Banks).');
  return { el, value: () => [...boxes].filter(([, cb]) => cb.checked).map(([id]) => id) };
}

function jobPicker(start) {
  const boxes = Object.keys(JOBS).map((j) => [j, h('input', { type: 'checkbox', checked: (start || []).includes(j) })]);
  const el = h('div', { class: 'stack', style: 'gap:.35rem' }, boxes.map(([j, cb]) => h('label', { class: 'check', style: 'margin:0' }, cb, ' ',
    h('strong', {}, JOBS[j].name), h('span', { class: 'small muted' }, ' ' + JOBS[j].what))));
  return { el, value: () => boxes.filter(([, cb]) => cb.checked).map(([j]) => j) };
}

// Save, then come back to the same person's panel on the fresh page.
async function peopleSave(dlg, uid, fn, ok) {
  const r = await attempt(fn);
  if (!r) return;
  if (ok) toast(ok);
  dlg.close();
  state.reopenPerson = uid;
  render();
}

function textDialog(title, label, input, hint, save) {
  const err = h('div', { class: 'error', role: 'alert' });
  const dlg = openDialog(title, h('form', { class: 'stack', onsubmit: async (ev) => {
    ev.preventDefault(); err.textContent = '';
    try { await save(input.value); dlg.close(); } catch (e) { err.textContent = e.message; }
  } }, field(label, input, hint), err, h('button', { class: 'btn primary', type: 'submit' }, 'Save')));
  setTimeout(() => input.focus(), 0);
}

function personPanel(d, u) {
  const canManage = u.manageable !== false;
  const staff = u.role !== 'admin';
  const mine = Object.entries(u.grants || {}).map(([wid, ps]) => [bankOf(d, wid), ps]).filter(([w, ps]) => w && ps.length)
    .sort(([a], [b]) => examRank(a.exam) - examRank(b.exam) || a.subject.localeCompare(b.subject));
  let dlg;
  const setBank = (w, perms) => peopleSave(dlg, u.id, () => api('PUT', `/api/admin/users/${u.id}/grants`, { grants: { [w.id]: perms } }), 'Access saved.');
  const accessRow = ([w, ps]) => {
    const jobs = jobsOf(ps);
    const extra = extraPerms(ps);
    return h('tr', {}, h('td', {}, h('strong', {}, w.subject), h('div', { class: 'small muted' }, w.exam ? EXAM_SHORT[w.exam] || w.exam : w.name)),
      Object.keys(JOBS).map((j) => h('td', { style: 'text-align:center' }, h('input', { type: 'checkbox', checked: jobs.includes(j), disabled: !canManage,
        'aria-label': `${JOBS[j].name} in ${w.name}`,
        onchange: (ev) => {
          const keep = ps.filter((p) => !JOBS[j].perms.includes(p));
          setBank(w, ev.target.checked ? [...new Set(keep.concat(JOBS[j].perms))] : keep);
        } }))),
      h('td', { class: 'small muted' }, extra.length ? 'also: ' + extra.map((p) => PERM_SHORT[p]).join(', ') : ''),
      h('td', {}, canManage ? h('button', { class: 'btn small', type: 'button', 'aria-label': 'Remove access to ' + w.name,
        onclick: () => confirm(`Take away ${u.name}'s access to ${w.name}?`) && setBank(w, []) }, 'Remove') : null));
  };
  const jobs = jobPicker(['setter']);
  const pick = bankPicker(d, new Set());
  const give = h('details', { class: 'card', style: 'padding:.9rem' }, h('summary', {}, h('strong', {}, 'Give more access')),
    h('div', { class: 'stack', style: 'margin-top:.8rem' }, h('div', { class: 'field' }, h('label', {}, 'Jobs'), jobs.el),
      h('div', { class: 'field' }, h('label', {}, 'In these banks'), pick.el),
      h('button', { class: 'btn primary', type: 'button', onclick: () => {
        const add = permsOfJobs(jobs.value());
        const ids = pick.value();
        if (!add.length || !ids.length) { toast('Pick at least one job and one bank.', true); return; }
        const grants = {};
        ids.forEach((id) => { grants[id] = [...new Set(((u.grants || {})[String(id)] || []).concat(add))]; });
        peopleSave(dlg, u.id, () => api('PUT', `/api/admin/users/${u.id}/grants`, { grants }), 'Access given.');
      } }, 'Give access')));
  const more = h('div', { class: 'row', style: 'flex-wrap:wrap' },
    canManage ? h('button', { class: 'btn small', type: 'button', onclick: () => {
      const pw = h('input', { type: 'password', autocomplete: 'new-password', minlength: 8, required: true });
      textDialog('New password for ' + u.name, 'New password', pw, 'At least 8 characters. They are signed out everywhere and use this one next.',
        (v) => api('POST', `/api/admin/users/${u.id}/password`, { password: v }).then(() => toast('Password reset.')));
    } }, 'Reset password') : null,
    canManage ? h('button', { class: 'btn small', type: 'button', onclick: () => {
      const em = h('input', { type: 'email', value: u.email || '' });
      textDialog('E-mail for ' + u.name, 'E-mail', em, 'Used when a reminder cannot reach their phone. Leave empty for none.',
        (v) => api('PUT', '/api/admin/users/' + u.id, { email: v }).then(() => { dlg.close(); state.reopenPerson = u.id; render(); toast('E-mail saved.'); }));
    } }, 'E-mail') : null,
    h('button', { class: 'btn small', type: 'button', onclick: () => devicesDialog(u) }, u.devices ? `Devices (${u.devices})` : 'Devices'),
    d.head && staff ? h('button', { class: 'btn small', type: 'button', onclick: () => { dlg.close(); examAdminDialog(d, u); } }, 'Exam admin') : null,
    canManage && u.id !== state.user.id ? h('button', { class: 'btn small', type: 'button', onclick: () => {
      if (!u.paused && !confirm(`Pause ${u.name}? They are signed out and cannot sign in until you turn the account back on. Their questions and papers stay.`)) return;
      peopleSave(dlg, u.id, () => api('PUT', '/api/admin/users/' + u.id, { paused: !u.paused }), u.paused ? 'Account turned back on.' : 'Account paused.');
    } }, u.paused ? 'Turn back on' : 'Pause') : null,
    d.head && u.id !== state.user.id ? h('button', { class: 'btn small danger', type: 'button', onclick: () => {
      if (!confirm(`Delete ${u.name} for good? Pausing keeps the account and can be undone.`)) return;
      attempt(() => api('DELETE', '/api/admin/users/' + u.id)).then((r) => { if (r) { dlg.close(); toast('Account deleted.'); render(); } });
    } }, 'Delete') : null);
  dlg = openDialog(u.name, h('div', { class: 'stack' },
    h('div', { class: 'row', style: 'flex-wrap:wrap' }, chip(roleOf(u)), u.paused ? chip('Paused', 'warn') : null,
      h('span', { class: 'small muted' }, `Signs in as ${u.username}${u.email ? ', ' + u.email : ''}`)),
    !canManage ? h('p', { class: 'banner' }, 'This person also works in another exam, so the head admin manages their account.') : null,
    u.role === 'admin' ? h('p', { class: 'muted' }, 'The head admin can do everything in every bank.') : null,
    u.exam_admin.length ? h('p', { class: 'banner' }, `Runs everything in ${u.exam_admin.map((e) => EXAM_SHORT[e] || e).join(', ')} already. Extra access below is for other exams.`) : null,
    staff ? h('div', { class: 'stack', style: 'gap:.5rem' }, h('h3', {}, 'What they do'),
      mine.length ? h('div', { style: 'overflow-x:auto' }, h('table', { class: 'job-table' },
        h('thead', {}, h('tr', {}, h('th', {}, 'Bank'), Object.values(JOBS).map((j) => h('th', { class: 'small', style: 'text-align:center' }, j.name)), h('th'), h('th'))),
        h('tbody', {}, mine.map(accessRow)))) : h('p', { class: 'muted' }, 'No access yet.'),
      canManage ? give : null,
      canManage && mine.length ? h('button', { class: 'btn small', type: 'button', style: 'align-self:flex-start',
        onclick: () => { dlg.close(); grantsDialog(d, u); } }, 'Fine-tune permission by permission') : null) : null,
    staff ? reviewSection(d, u, () => dlg) : null,
    h('h3', {}, 'Account'), more));
  dlg.style.width = 'min(820px, 96vw)';
  return dlg;
}

// The student review permission: opening student profiles and marks, per exam. The head admin gives it in any
// exam, an exam admin in their own. Exam admins have it in their own exams already.
function reviewSection(d, u, getDlg) {
  const can = d.head ? d.exams.map((e) => e.code) : d.managed;
  const have = new Set(u.review || []);
  const own = new Set(u.exam_admin || []);
  if (!can.length) return null;
  const boxes = can.map((e) => h('label', { class: 'check' }, h('input', { type: 'checkbox', checked: have.has(e) || own.has(e), disabled: own.has(e) || u.manageable === false,
    onchange: (ev) => {
      const next = can.filter((x) => (x === e ? ev.target.checked : have.has(x)));
      peopleSave(getDlg(), u.id, () => api('PUT', `/api/admin/users/${u.id}/review`, { exams: next }),
        ev.target.checked ? `${u.name} can now open ${EXAM_SHORT[e] || e} student profiles.` : 'Permission taken away.');
    } }), ' ', EXAM_SHORT[e] || e, own.has(e) ? h('span', { class: 'small muted' }, ' (runs this exam)') : null));
  return h('div', { class: 'stack', style: 'gap:.4rem' }, h('h3', {}, 'Student profiles'),
    h('p', { class: 'small muted', style: 'margin:0' }, 'Lets them open the students of these exams\' batches, with every student\'s marks, graphs and paper test marks. They can\'t change anything.'),
    h('div', { class: 'row', style: 'gap:.9rem;flex-wrap:wrap' }, boxes));
}

function addPersonDialog(d) {
  const f = { name: h('input', { type: 'text', required: true }), username: h('input', { type: 'text', required: true, autocomplete: 'off' }),
    password: h('input', { type: 'password', required: true, minlength: 8, autocomplete: 'new-password' }), email: h('input', { type: 'email', autocomplete: 'off' }),
    role: h('select', {}, h('option', { value: 'teacher' }, 'Teacher or staff'), d.head ? h('option', { value: 'exam_admin' }, 'Exam admin') : null,
      d.head ? h('option', { value: 'admin' }, 'Head admin') : null) };
  const jobs = jobPicker(['setter']);
  const pick = bankPicker(d, new Set());
  const examBoxes = d.exams.map((e) => [e.code, h('input', { type: 'checkbox' })]);
  const staffPart = h('div', { class: 'stack' }, h('div', { class: 'field' }, h('label', {}, 'Jobs'), jobs.el),
    h('div', { class: 'field' }, h('label', {}, 'In these banks'), pick.el, h('div', { class: 'hint' }, 'You can change this later from their name.')));
  const examPart = h('div', { class: 'field', hidden: true }, h('label', {}, 'Exams they run'),
    h('div', { class: 'row', style: 'flex-wrap:wrap' }, examBoxes.map(([c, cb]) => h('label', { class: 'row', style: 'margin:0' }, cb, ' ', EXAM_SHORT[c] || c))));
  f.role.addEventListener('change', () => { staffPart.hidden = f.role.value !== 'teacher'; examPart.hidden = f.role.value !== 'exam_admin'; });
  const err = h('div', { class: 'error', role: 'alert' });
  const dlg = openDialog('Add a person', h('form', { class: 'stack', onsubmit: async (ev) => {
    ev.preventDefault(); err.textContent = '';
    const add = permsOfJobs(jobs.value());
    const ids = pick.value();
    if (f.role.value === 'teacher' && ids.length && !add.length) { err.textContent = 'Pick at least one job for the banks you ticked.'; return; }
    try {
      const r = await api('POST', '/api/admin/users', { name: f.name.value, username: f.username.value, password: f.password.value, role: f.role.value,
        email: f.email.value, exams: examBoxes.filter(([, cb]) => cb.checked).map(([c]) => c) });
      let note = '';
      if (f.role.value === 'teacher' && add.length && ids.length) {
        const grants = {};
        ids.forEach((id) => { grants[id] = add; });
        try { await api('PUT', `/api/admin/users/${r.id}/grants`, { grants }); } catch (e) { note = ' Their access was not saved: ' + e.message; }
      }
      dlg.close();
      toast(`${f.name.value} can sign in now as ${f.username.value}.` + note, !!note);
      render();
    } catch (e) { err.textContent = e.message; }
  } },
  h('div', { class: 'grid2' }, field('Full name', f.name), field('Username', f.username)),
  h('div', { class: 'grid2' }, field('Starting password', f.password, 'At least 8 characters. They can change it after signing in.'),
    field('E-mail (optional)', f.email, 'For exam reminders when they do not reach the phone.')),
  d.head ? field('Role', f.role) : null, staffPart, examPart, err,
  h('button', { class: 'btn primary', type: 'submit' }, 'Add person')));
  dlg.style.width = 'min(820px, 96vw)';
  setTimeout(() => f.name.focus(), 0);
}

function adminPeople(d, body) {
  const inExam = (u, e) => u.exam_admin.includes(e) || (u.review || []).includes(e) || Object.entries(u.grants || {}).some(([wid, ps]) => ps.length && (bankOf(d, wid) || {}).exam === e);
  const exams = [...new Set(d.workspaces.map((w) => w.exam).filter(Boolean))].sort((a, b) => examRank(a) - examRank(b));
  if (state.peopleExam && !exams.includes(state.peopleExam)) state.peopleExam = '';
  const search = h('input', { type: 'search', placeholder: 'Search by name or username', 'aria-label': 'Search people', value: state.peopleSearch || '' });
  const tabs = h('div', { class: 'seg', role: 'tablist' });
  const list = h('ul', { class: 'plain-rows people-rows' });
  const paint = () => {
    const q = search.value.trim().toLowerCase();
    state.peopleSearch = search.value;
    const ex = state.peopleExam || '';
    tabs.replaceChildren(...[''].concat(exams).map((e) => h('button', { type: 'button', class: 'seg-btn', role: 'tab', 'aria-pressed': String(e === ex),
      onclick: () => { state.peopleExam = e; paint(); } }, e ? EXAM_SHORT[e] || e : 'Everyone')));
    // An exam admin sees the people of their own exams, plus new people with no access yet (to give them some).
    const mineOnly = (u) => d.head || u.id === state.user.id || d.managed.some((e) => inExam(u, e)) || (u.manageable !== false && !Object.values(u.grants || {}).some((ps) => ps.length));
    const shown = d.users.filter((u) => mineOnly(u) && (!ex || inExam(u, ex)) && (!q || u.name.toLowerCase().includes(q) || u.username.toLowerCase().includes(q)));
    list.replaceChildren(...(shown.length ? shown.map((u) => h('li', {}, h('a', { href: '#/admin/people', onclick: (ev) => { ev.preventDefault(); personPanel(d, u); } },
      h('div', { class: 'grow' }, h('div', { class: 'row', style: 'gap:.5rem;flex-wrap:wrap' }, h('strong', {}, u.name), chip(roleOf(u), 'tiny'),
        u.paused ? chip('Paused', 'warn tiny') : null, u.manageable === false ? chip('Head admin manages', 'tiny') : null),
      h('div', { class: 'small muted' }, (() => { const l = accessLines(d, u); return l.length ? l.join(' · ') : 'No access yet'; })())),
      h('span', { class: 'go', 'aria-hidden': 'true' }, '›'))))
      : [h('li', { class: 'muted', style: 'padding:.8rem .2rem' }, 'Nobody matches.')]));
  };
  search.addEventListener('input', paint);
  paint();
  body.append(h('div', { class: 'row spread', style: 'margin-bottom:.8rem;flex-wrap:wrap;gap:.6rem' },
    h('div', { class: 'row', style: 'flex-wrap:wrap;gap:.6rem' }, exams.length > 1 ? tabs : null, search),
    h('button', { class: 'btn primary', type: 'button', onclick: () => addPersonDialog(d) }, icon('people'), 'Add a person')),
  h('div', { class: 'card' }, list),
  h('p', { class: 'small muted', style: 'margin-top:.8rem' }, 'Tap a name to change what they do, reset their password, pause or remove them.'));
  const again = state.reopenPerson && d.users.find((u) => u.id === state.reopenPerson);
  state.reopenPerson = null;
  if (again) personPanel(d, again);
  if (d.extra === 'new') { history.replaceState(null, '', '#/admin/people'); addPersonDialog(d); }
}

// Subjects and topics: an exam, then a subject; chapters as cards under Class 11 and Class 12, each with a strip that
// shows how many questions each topic holds in that exam's bank, a "taught" switch for the chosen batch, the
// institute's own topics, and the questions still waiting for a topic.
const SUBJ_ICON = { physics: 'atom', chemistry: 'flask', mathematics: 'sigma', biology: 'leaf', botany: 'leaf', zoology: 'paw' };
function ring(done, total, label, size) {
  const r = 15.5, c = 2 * Math.PI * r, f = total ? Math.min(1, done / total) : 0;
  const s = h('span', { class: 'ring', role: 'img', 'aria-label': label, title: label, style: size ? `width:${size};height:${size}` : '' });
  s.innerHTML = `<svg viewBox="0 0 36 36"><circle class="ring-bg" cx="18" cy="18" r="${r}"/>` +
    `<circle class="ring-fg" cx="18" cy="18" r="${r}" stroke-dasharray="${(c * f).toFixed(2)} ${c.toFixed(2)}" transform="rotate(-90 18 18)"/></svg>` +
    `<b>${total ? Math.round(100 * f) : 0}%</b>`;
  return s;
}
const stockLevel = (n, d) => (n <= 0 ? 0 : n < d.thin ? 1 : n < d.good ? 2 : 3);
const STOCK_WORDS = ['No questions', 'Thin', 'Building up', 'Well stocked'];

async function adminSubjects(over, body) {
  const d = await api('GET', '/api/admin/syllabus');
  const ORDER = ['JEE_MAIN', 'JEE_ADV', 'MHT_CET', 'NEET', 'HSC', 'CBSE'];
  d.exams.sort((a, b) => (ORDER.indexOf(a) + 1 || 99) - (ORDER.indexOf(b) + 1 || 99));
  const v = state.subjView || (state.subjView = {});
  if (!d.exams.length) { body.append(h('p', { class: 'muted' }, 'Your institute has no exams yet.')); return; }
  if (!d.exams.includes(v.exam)) v.exam = d.exams[0];
  const canEdit = (ex) => d.exams.includes(ex);
  const root = h('div', { class: 'syl' });
  body.append(h('p', { class: 'muted', style: 'margin-top:0' }, 'The official syllabus of each exam, how well each topic is stocked in its question bank, and how far each batch has been taught. Syllabus topics stay as they are; add your own topics when you need them.'), root);

  const qn = (t) => (t.questions[v.exam] || [0, 0])[0];
  const waitN = (t) => (t.questions[v.exam] || [0, 0])[1];
  const inExam = (t) => t.kind === 'unsorted' ? false : t.kind === 'master' ? t.active && t.exams.includes(v.exam) : (!t.exams.length || t.exams.includes(v.exam));
  const subjectsHere = () => d.subjects.filter((s) => s.exams.includes(v.exam) || s.banks[v.exam]);

  function paint() {
    const subs = subjectsHere();
    if (!subs.some((s) => s.id === v.subject)) {  // start on the subject with the most questions in this exam
      const most = subs.slice().sort((a, b) => b.topics.reduce((x, t) => x + qn(t), 0) - a.topics.reduce((x, t) => x + qn(t), 0))[0];
      v.subject = most ? most.id : null;
    }
    const subj = subs.find((s) => s.id === v.subject);
    const batches = d.batches.filter((b) => b.exams.includes(v.exam));
    if (!batches.some((b) => b.id === v.batch)) v.batch = batches.length ? batches[0].id : null;
    put(root,
      h('div', { class: 'tabs syl-exams', role: 'tablist', 'aria-label': 'Exam' }, d.exams.map((e) => h('a', { href: 'javascript:void 0', role: 'tab',
        'aria-current': e === v.exam ? 'page' : null, 'aria-selected': String(e === v.exam), onclick: () => { v.exam = e; paint(); } }, EXAM_SHORT[e] || e))),
      h('div', { class: 'syl-subjects' }, subs.map(subjectCard)),
      subj ? subjectPanel(subj, batches) : h('p', { class: 'muted' }, 'This exam has no subjects yet.'));
  }

  function subjectCard(s) {
    const ts = s.topics.filter(inExam);
    const stocked = ts.filter((t) => qn(t) >= d.thin).length;
    const total = ts.reduce((a, t) => a + qn(t), 0);
    const chapters = new Set(ts.map((t) => t.chapter).filter(Boolean)).size;
    return h('button', { type: 'button', class: 'syl-subj' + (s.id === v.subject ? ' on' : ''), 'aria-pressed': String(s.id === v.subject),
      onclick: () => { v.subject = s.id; paint(); } },
    h('span', { class: 'syl-subj-ico' }, icon(SUBJ_ICON[s.key] || 'book')),
    h('span', { class: 'syl-subj-txt' }, h('strong', {}, s.name), h('span', { class: 'small muted' }, `${ts.length} topics, ${chapters} chapters`),
      h('span', { class: 'small' }, `${total} question${total === 1 ? '' : 's'}`)),
    ring(stocked, ts.length, `${stocked} of ${ts.length} topics have at least ${d.thin} questions`));
  }

  function subjectPanel(s, batches) {
    const bank = s.banks[v.exam];
    const ts = s.topics.filter(inExam);
    const unsorted = s.topics.find((t) => t.kind === 'unsorted');
    const unsortedN = unsorted ? qn(unsorted) + waitN(unsorted) : 0;
    const taughtList = v.batch ? ((d.taught[String(v.batch)] || {})[s.id] || []) : [];
    const canMark = v.batch && d.can_mark.includes(v.batch);
    const chapters = new Map();
    ts.forEach((t) => {
      const name = t.chapter || (t.kind === 'custom' ? 'Your own topics' : 'Other');
      if (!chapters.has(name)) chapters.set(name, { name, cls: t.cls, topics: [], real: !!t.chapter });
      const c = chapters.get(name); c.topics.push(t); if (!c.cls && t.cls) c.cls = t.cls;
    });
    const realChapters = [...chapters.values()].filter((c) => c.real);
    const taughtHere = realChapters.filter((c) => taughtList.includes(c.name)).length;
    const q = (v.search || '').trim().toLowerCase();
    const match = (c) => !q || c.name.toLowerCase().includes(q) || c.topics.some((t) => t.name.toLowerCase().includes(q));
    const groups = [[11, 'Class 11'], [12, 'Class 12'], [0, 'Other chapters']].map(([cls, label]) =>
      [label, [...chapters.values()].filter((c) => (c.cls || 0) === cls && match(c))]).filter(([, cs]) => cs.length);
    const search = h('input', { type: 'search', placeholder: 'Find a chapter or topic', 'aria-label': 'Find a chapter or topic', value: v.search || '',
      oninput: (e) => { v.search = e.target.value; clearTimeout(v.t); v.t = setTimeout(() => { paint(); const x = root.querySelector('.syl-tools input[type=search]'); if (x) { x.focus(); x.setSelectionRange(x.value.length, x.value.length); } }, 200); } });
    const batchSel = batches.length ? h('select', { 'aria-label': 'Batch', onchange: (e) => { v.batch = Number(e.target.value); paint(); } },
      batches.map((b) => h('option', { value: b.id, selected: b.id === v.batch }, b.name))) : null;
    return h('div', { class: 'syl-panel' },
      h('div', { class: 'card syl-tools' },
        h('div', { class: 'syl-taught' },
          ring(taughtHere, realChapters.length, `${taughtHere} of ${realChapters.length} chapters taught`, '3.4rem'),
          h('div', {}, h('div', { class: 'small muted' }, 'Taught so far'),
            batchSel ? h('div', { class: 'row', style: 'gap:.5rem;margin:.15rem 0' }, batchSel) : h('div', { class: 'small' }, 'No batch is tagged with this exam yet.'),
            batchSel ? h('div', { class: 'small' }, `${taughtHere} of ${realChapters.length} chapters done` + (canMark ? '' : ', view only')) : null)),
        h('div', { class: 'syl-legend', 'aria-label': 'Questions in the bank' }, h('span', { class: 'small muted' }, 'Approved questions per topic'),
          h('div', { class: 'row', style: 'gap:.7rem;flex-wrap:wrap' }, [0, 1, 2, 3].map((k) => h('span', { class: 'syl-key' }, h('i', { class: 'cv cv' + k }),
            [`none`, `under ${d.thin}`, `${d.thin} to ${d.good - 1}`, `${d.good} or more`][k])))),
        h('div', { class: 'grow', style: 'min-width:12rem' }, search)),
      unsortedN ? h('div', { class: 'banner syl-unsorted' }, icon('warn'),
        h('span', { class: 'grow' }, `${unsortedN} question${unsortedN === 1 ? ' is' : 's are'} in the ${EXAM_SHORT[v.exam] || v.exam} ${s.name} bank without a topic, so papers can't use ${unsortedN === 1 ? 'it' : 'them'} yet.`),
        bank ? h('button', { class: 'btn small primary', type: 'button', onclick: () => sortDialog(s, bank, unsorted) }, 'Sort them') : null) : null,
      groups.length ? groups.map(([label, cs]) => h('section', { class: 'syl-class' },
        h('div', { class: 'syl-class-head' }, h('h2', {}, label), h('span', { class: 'small muted' },
          `${cs.filter((c) => taughtList.includes(c.name)).length} of ${cs.filter((c) => c.real).length} taught, ${cs.reduce((a, c) => a + c.topics.reduce((x, t) => x + qn(t), 0), 0)} questions`)),
        h('div', { class: 'syl-chapters' }, cs.map((c) => chapterCard(s, c, taughtList.includes(c.name), canMark)))))
        : h('p', { class: 'muted' }, q ? 'Nothing matches.' : 'No topics in this exam yet.'),
      ownTopics(s));
  }

  function chapterCard(s, c, taught, canMark) {
    const total = c.topics.reduce((a, t) => a + qn(t), 0);
    const waiting = c.topics.reduce((a, t) => a + waitN(t), 0);
    const empty = c.topics.filter((t) => qn(t) === 0).length;
    const open = v.open && v.open[s.id + ':' + c.name];
    const toggle = c.real && v.batch ? h('button', { type: 'button', class: 'syl-taught-btn' + (taught ? ' on' : ''), 'aria-pressed': String(taught), disabled: !canMark,
      title: canMark ? (taught ? 'Mark as not taught yet' : 'Mark as taught') : 'Only this batch\'s exam admin can change this',
      onclick: async (e) => {
        e.stopPropagation();
        const r = await attempt(() => api('PUT', `/api/admin/batches/${v.batch}/taught`, { subject_id: s.id, chapter: c.name, done: !taught }));
        if (!r) return;
        const t = d.taught[String(v.batch)] || (d.taught[String(v.batch)] = {});
        t[s.id] = r.taught; paint();
      } }, taught ? '✓ Taught' : 'Not yet') : null;
    return h('div', { class: 'syl-ch' + (taught ? ' taught' : '') + (open ? ' open' : '') },
      h('div', { class: 'syl-ch-head', role: 'button', tabindex: '0', 'aria-expanded': String(!!open),
        onclick: () => { v.open = v.open || {}; v.open[s.id + ':' + c.name] = !open; paint(); },
        onkeydown: (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); e.currentTarget.click(); } } },
      h('div', { class: 'grow' }, h('strong', {}, c.name),
        h('div', { class: 'small muted' }, `${c.topics.length} topic${c.topics.length === 1 ? '' : 's'}, ${total} question${total === 1 ? '' : 's'}` +
          (waiting ? `, ${waiting} waiting for review` : '') + (empty ? `, ${empty} empty` : ''))),
      toggle),
    h('div', { class: 'syl-strip', 'aria-hidden': 'true' }, c.topics.map((t) => h('i', { class: 'cv cv' + stockLevel(qn(t), d), title: `${t.name}: ${qn(t)}` }))),
    open ? h('ul', { class: 'syl-topics' }, c.topics.map((t) => {
      const n = qn(t), max = Math.max(d.good, ...c.topics.map(qn));
      return h('li', {}, h('span', { class: 'grow' }, t.name, t.kind === 'custom' ? h('span', { class: 'chip tiny', style: 'margin-left:.35rem' }, 'Yours') : null),
        h('span', { class: 'syl-bar', title: STOCK_WORDS[stockLevel(n, d)] }, h('i', { class: 'cv' + stockLevel(n, d), style: `width:${n ? Math.max(6, 100 * n / max) : 0}%` })),
        h('span', { class: 'syl-n' }, String(n)), waitN(t) ? h('span', { class: 'small muted' }, `+${waitN(t)}`) : null);
    })) : null);
  }

  function ownTopics(s) {
    const own = s.topics.filter((t) => t.kind === 'custom');
    const chapterNames = [...new Set(s.topics.filter((t) => t.chapter).map((t) => t.chapter))].sort();
    const list = h('datalist', { id: 'own-ch-' + s.id }, chapterNames.map((c) => h('option', { value: c })));
    const names = h('textarea', { placeholder: 'One topic per line', 'aria-label': 'New topics for ' + s.name, rows: 2 });
    const chapter = h('input', { type: 'text', placeholder: 'Chapter (pick one or type a new one)', 'aria-label': 'Chapter', list: 'own-ch-' + s.id });
    const examBoxes = examChecks(s, []);
    return h('div', { class: 'card syl-own' },
      h('div', { class: 'row spread' }, h('h2', {}, `Your own topics in ${s.name}`), h('span', { class: 'small muted' }, own.length ? `${own.length}` : '')),
      own.length ? h('ul', { class: 'syl-own-list' }, own.map((t) => h('li', {},
        h('div', { class: 'grow' }, h('strong', {}, t.name), h('div', { class: 'small muted' },
          (t.chapter || 'No chapter') + ' · ' + (t.exams.length ? t.exams.map((e) => EXAM_SHORT[e] || e).join(', ') : 'every exam') +
          ` · ${Object.values(t.questions).reduce((a, x) => a + x[0] + x[1], 0)} questions`)),
        h('button', { class: 'btn small', type: 'button', onclick: () => editOwn(s, t, chapterNames) }, 'Edit'),
        h('button', { class: 'btn small danger', type: 'button', disabled: Object.values(t.questions).some((x) => x[0] + x[1]),
          title: Object.values(t.questions).some((x) => x[0] + x[1]) ? 'It has questions, so it is kept' : '',
          onclick: async () => { if (confirm(`Remove the topic "${t.name}"?`) && await attempt(() => api('DELETE', '/api/admin/topics/' + t.id))) { toast('Topic removed.'); render(); } } }, 'Remove'))))
        : h('p', { class: 'muted small' }, 'None yet. Add one when the syllabus does not have a topic you teach.'),
      h('details', { class: 'syl-add' }, h('summary', {}, 'Add topics'),
        h('div', { class: 'stack', style: 'gap:.6rem;margin-top:.7rem' }, list, field('Topics', names), field('Chapter', chapter), field('For', examBoxes.el, 'Leave all unticked to use them in every exam.'),
          h('div', {}, h('button', { class: 'btn primary', type: 'button', onclick: async () => {
            const r = await attempt(() => api('POST', '/api/admin/topics', { subject_id: s.id, name: names.value, chapter: chapter.value, exams: examBoxes.value() }));
            if (r) { toast(r.added + (r.added === 1 ? ' topic added' : ' topics added') + (r.skipped.length ? `; already there: ${r.skipped.join(', ')}` : '') + '.'); render(); }
          } }, 'Add')))));
  }

  function examChecks(s, chosen) {
    const ex = d.exams.filter((e) => s.exams.includes(e) || s.banks[e]);
    const boxes = ex.map((e) => h('input', { type: 'checkbox', value: e, checked: chosen.includes(e), disabled: !canEdit(e) }));
    return { el: h('div', { class: 'row', style: 'gap:1rem;flex-wrap:wrap' }, ex.map((e, i) => h('label', { class: 'check' }, boxes[i], ' ' + (EXAM_SHORT[e] || e)))),
      value: () => boxes.filter((b) => b.checked).map((b) => b.value) };
  }

  function editOwn(s, t, chapterNames) {
    const name = h('input', { type: 'text', value: t.name, 'aria-label': 'Topic name' });
    const chapter = h('input', { type: 'text', value: t.chapter, list: 'own-edit-ch', 'aria-label': 'Chapter' });
    const boxes = examChecks(s, t.exams);
    const err = h('div', { class: 'error', role: 'alert' });
    const dlg = openDialog('Edit topic', h('form', { class: 'stack', onsubmit: async (ev) => {
      ev.preventDefault(); err.textContent = '';
      try { await api('PUT', '/api/admin/topics/' + t.id, { name: name.value, chapter: chapter.value, exams: boxes.value() }); dlg.close(); toast('Topic saved.'); render(); }
      catch (e) { err.textContent = e.message; }
    } }, h('datalist', { id: 'own-edit-ch' }, chapterNames.map((c) => h('option', { value: c }))),
    field('Name', name), field('Chapter', chapter, 'Pick a syllabus chapter to show it there, or type your own.'),
    field('For', boxes.el, 'Leave all unticked to use it in every exam.'), err,
    h('button', { class: 'btn primary', type: 'submit' }, 'Save')));
  }

  async function sortDialog(s, bankId, unsorted) {
    if (!state.workspaces.some((w) => w.id === bankId)) await refreshWorkspaces();
    const ws = state.workspaces.find((w) => w.id === bankId);
    if (!ws) { toast('You do not have this bank open to you.', true); return; }
    const list = h('div', { class: 'stack' });
    const note = h('p', { class: 'small muted', style: 'margin:0' });
    let left = 0, changed = false;
    async function load() {
      const data = await attempt(() => api('GET', `/api/ws/${bankId}/questions?topic=${unsorted.id}&limit=30`));
      if (!data) return;
      left = data.total; list.replaceChildren();
      note.textContent = left ? `${left} without a topic. Tap a suggested topic or pick one from the list.` : 'All sorted.';
      const rows = []; let group = null;
      data.questions.forEach((q) => {
        const card = questionCard(ws, q, load, null);
        if (!q.passage_id) { group = null; list.append(card); rows.push(sortRow(ws, q, card, done)); return; }
        if (!group || group.id !== q.passage_id) { group = passageCard(ws, q, load); list.append(group.el); rows.push(sortRow(ws, q, group.el, done, group.el.querySelector('.q-meta'))); }
        group.add(card);
      });
      if (!data.total) list.replaceChildren(h('div', { class: 'card empty' }, 'All sorted.'));
      if (rows.length) api('GET', `/api/ws/${bankId}/topic-suggestions?ids=${rows.map((r) => r.qid).join(',')}`)
        .then((res) => rows.forEach((r) => r.fill(res.suggestions[r.qid] || []))).catch(() => rows.forEach((r) => r.fill([])));
    }
    function done(cardEl, n) {
      changed = true; cardEl.remove(); left = Math.max(0, left - n);
      note.textContent = left ? `${left} without a topic.` : 'All sorted.';
      if (!list.children.length) load();
    }
    const auto = h('button', { class: 'btn small', type: 'button', onclick: async () => {
      auto.disabled = true;
      const r = await attempt(() => api('POST', `/api/ws/${bankId}/sort`, {}));
      auto.disabled = false;
      if (r) { changed = true; toast(`${r.moved || 0} matched to a topic.`); load(); }
    } }, 'Match them automatically');
    const dlg = openDialog(`Sort questions: ${EXAM_SHORT[v.exam] || v.exam} ${s.name}`, h('div', { class: 'stack' },
      h('div', { class: 'row spread' }, note, auto), list));
    dlg.style.width = 'min(900px, 96vw)';
    dlg.addEventListener('close', () => { if (changed) render(); });
    load();
  }

  paint();
}

// Built-in exam patterns come with the institute's package; only Full access adds its own.
// Preset and sections on/off for an exam: every subject's paper follows them.
function layoutPicker(getSpec, start, locked) {
  let preset = start && start.preset !== null && start.preset !== undefined ? String(start.preset) : '';
  let on = start && start.on ? start.on : null;
  const box = h('div', { class: 'stack', style: 'gap:.5rem' });
  function paint() {
    const sp = getSpec();
    if (!sp || (!(sp.presets || []).length && !sp.toggles)) { box.replaceChildren(); return; }
    const secs = resolvePattern(sp, null, preset, on);
    const pick = (sp.presets || []).length ? h('select', { disabled: locked, onchange: () => { preset = pick.value; on = null; paint(); } },
      h('option', { value: '' }, 'All sections (standard)'), sp.presets.map((p, i) => h('option', { value: String(i) }, p.name))) : null;
    if (pick) pick.value = preset;
    const switches = sp.toggles ? secs.map((x) => h('label', { class: 'check' }, h('input', { type: 'checkbox', class: 'switch', role: 'switch', checked: x.on, disabled: locked,
      onchange: (e) => {
        const now = secs.filter((y) => y.on).map((y) => y.idx);
        const next = e.target.checked ? now.concat([x.idx]) : now.filter((i) => i !== x.idx);
        if (!next.length) { toast('Keep at least one section on.', true); paint(); return; }
        on = next.sort((a, b) => a - b); paint();
      } }), ` ${x.name}`, h('span', { class: 'small muted' }, x.on ? ` \u2014 ${x.count} ${x.qtype === 'comprehension' ? 'paragraphs' : 'questions'}, +${x.marks}${x.negative ? '/\u2212' + x.negative : ''}` : ' \u2014 off'))) : [];
    const qs = secs.reduce((a, x) => a + (x.on ? x.count * perUnit(x) : 0), 0);
    const marks = secs.reduce((a, x) => a + (x.on ? x.count * perUnit(x) * x.marks : 0), 0);
    box.replaceChildren(pick ? field('Preset', pick, 'Sections, counts and marks of that year\'s official paper.') : '',
      sp.toggles ? h('div', { class: 'field' }, h('label', {}, 'Sections'), h('div', { class: 'switch-list' }, switches)) : '',
      h('p', { class: 'small muted' }, `Each subject: ${qs} questions, ${marks} marks${sp.subjects ? ' (some subjects differ)' : ''}.`));
  }
  paint();
  return { el: box, paint, value: () => ({ preset: preset === '' ? null : Number(preset), on: (getSpec() || {}).toggles && on ? on : null }) };
}

// ---------- Paper formats ----------
// A format is one subject's part of a paper: its sections, how many questions, the marking and the paper time.
const FMT_ORDER = ['JEE_MAIN', 'JEE_ADV', 'MHT_CET', 'NEET', 'HSC', 'CBSE'];
const fmtExams = (t) => (t.spec.exams && t.spec.exams.length ? t.spec.exams : (t.spec.exam ? [t.spec.exam] : []));
// A format fits an exam when it is that exam's, or is tied to no exam at all.
const fitsExam = (t, exam) => !exam || !fmtExams(t).length || fmtExams(t).includes(exam);
const secQuestions = (s) => (s.on === false ? 0 : (Number(s.count) || 0) * perUnit(s));
const secMarks = (s) => (s.on === false ? 0 : (Number(s.attempt) || secQuestions(s)) * (Number(s.marks) || 0));
const fmtNum = (n) => String(Math.round(n * 100) / 100);
function minutesText(m) {
  m = Number(m) || 0;
  if (!m) return '';
  const hr = Math.floor(m / 60), mn = m % 60;
  return [hr ? `${hr} hour${hr === 1 ? '' : 's'}` : '', mn ? `${mn} minute${mn === 1 ? '' : 's'}` : ''].filter(Boolean).join(' ');
}
function fmtTotals(spec, subjectKey) {
  const secs = resolvePattern(spec, subjectKey || null, null, null);
  return { secs, questions: secs.reduce((a, s) => a + secQuestions(s), 0), marks: secs.reduce((a, s) => a + secMarks(s), 0) };
}
// The marking of a section in a few characters: +4 −1, partial, attempt 8 of 12.
function markChips(s) {
  const out = [h('span', { class: 'mk' }, `+${fmtNum(s.marks)}` + (Number(s.negative) ? ` −${fmtNum(s.negative)}` : ''))];
  if (s.partial) out.push(h('span', { class: 'mk soft' }, 'partial'));
  if (s.attempt) out.push(h('span', { class: 'mk soft' }, `attempt ${s.attempt} of ${secQuestions(s)}`));
  return out;
}
// Sections side by side, each as wide as its share of the marks.
function sectionStrip(secs) {
  const live = secs.filter((s) => secQuestions(s) > 0);
  const total = live.reduce((a, s) => a + secMarks(s), 0) || 1;
  return h('div', { class: 'fmt-strip', role: 'img', 'aria-label': live.map((s) => `${s.name}: ${secQuestions(s)} questions, ${fmtNum(secMarks(s))} marks`).join('; ') },
    live.map((s) => h('div', { class: 'fmt-seg', style: `flex:${Math.max(secMarks(s), total * 0.06)} 1 0`, title: `${s.name}: ${secQuestions(s)} questions, ${fmtNum(secMarks(s))} marks` },
      h('span', { class: 'fmt-bar' }),
      h('span', { class: 'fmt-seg-name' }, s.name.replace(/^Section\s+/i, '')),
      h('span', { class: 'fmt-seg-n' }, `${secQuestions(s)} × ${fmtNum(s.marks)}`))));
}
// The subjects of an exam, as master syllabus keys and names.
function examSubjects(d, exam) {
  const ids = (d.exam_subjects || {})[exam] || [];
  return d.subjects.filter((s) => ids.includes(s.id)).map((s) => ({ key: s.name.toLowerCase(), name: s.name }));
}
const canEditFormat = (d, t) => !t.builtin && fmtExams(t).every((e) => d.head || d.managed.includes(e));

function adminFormats(d, body) {
  const custom = !state.licence || state.licence.custom_patterns !== false;
  const v = state.fmtView || (state.fmtView = { exam: '' });
  const mine = d.exams.map((e) => e.code).sort((a, b) => (FMT_ORDER.indexOf(a) + 1 || 99) - (FMT_ORDER.indexOf(b) + 1 || 99));
  if (v.exam && !mine.includes(v.exam)) v.exam = '';
  const all = state.templates;
  const tile = (n, label, ico) => h('div', { class: 'tile tile-ico' }, h('span', { class: 'tile-mark' }, icon(ico)),
    h('div', {}, h('strong', {}, String(n)), h('span', {}, label)));
  const list = h('div', { class: 'fmtcards' });
  const tabs = h('nav', { class: 'seg view-switch', 'aria-label': 'Exam' });
  function paint() {
    const seg = (code, label) => h('button', { type: 'button', class: 'seg-btn', 'aria-pressed': String(v.exam === code), 'aria-current': v.exam === code ? 'page' : null,
      onclick: () => { v.exam = code; paint(); } }, label, ' ', h('span', { class: 'small' }, `(${all.filter((t) => code ? fmtExams(t).includes(code) : true).length})`));
    put(tabs, seg('', 'All formats'), mine.map((e) => seg(e, EXAM_SHORT[e] || e)));
    const shown = all.filter((t) => !v.exam || fmtExams(t).includes(v.exam));
    put(list, shown.map((t) => formatCard(d, t, custom)),
      custom ? h('button', { type: 'button', class: 'fmtcard fmt-new', onclick: () => formatEditor(d, null, v.exam ? { exams: [v.exam] } : null) },
        h('span', { class: 'bh-mark' }, icon('plus')), h('strong', {}, 'New format'),
        h('span', { class: 'small muted' }, v.exam ? `For ${EXAM_SHORT[v.exam]} papers` : 'Start empty, or make a copy of any format')) : null);
    if (!shown.length && !custom) list.append(h('p', { class: 'muted' }, 'No formats for this exam.'));
  }
  addTo(body,
    h('div', { class: 'row spread page-head' },
      h('div', {}, h('h1', {}, 'Paper formats' + (d.scope || '')),
        h('p', { class: 'muted', style: 'margin:.2rem 0 0' }, 'How each paper is laid out: its sections, marking and time. A format is one subject’s part; the whole paper repeats it for every subject.')),
      custom ? h('button', { class: 'btn primary', type: 'button', onclick: () => formatEditor(d, null, v.exam ? { exams: [v.exam] } : null) }, icon('plus'), 'New format') : null),
    h('div', { class: 'tiles', style: 'margin:1.2rem 0' },
      tile(all.length, all.length === 1 ? 'format' : 'formats', 'layout'),
      tile(all.filter((t) => t.builtin).length, 'official exam patterns', 'check'),
      tile(all.filter((t) => !t.builtin).length, 'your own', 'layers'),
      tile(all.reduce((a, t) => a + (t.used || 0), 0), 'exams use them', 'calendar')),
    tabs, h('div', { style: 'height:1rem' }), list,
    custom ? null : h('div', { class: 'banner', style: 'margin-top:1rem' }, 'Your own formats are part of Full access. Your package includes the official exam patterns above; ask the platform owner to upgrade for your own.'));
  paint();
}

function formatCard(d, t, custom) {
  const tot = fmtTotals(t.spec);
  const exs = fmtExams(t);
  const subs = exs.length === 1 ? examSubjects(d, exs[0]) : [];
  const sumOf = (list) => list.reduce((a, s) => { const x = fmtTotals(t.spec, s.key); return [a[0] + x.questions, a[1] + x.marks]; }, [0, 0]);
  // MHT CET students take Mathematics or Biology, not both: two whole papers, PCM and PCB.
  const either = exs[0] === 'MHT_CET' && subs.some((s) => s.key === 'mathematics') && subs.some((s) => s.key === 'biology');
  const whole = subs.length > 1 && !either ? sumOf(subs) : null;
  const pcm = either ? sumOf(subs.filter((s) => s.key !== 'biology')) : null, pcb = either ? sumOf(subs.filter((s) => s.key !== 'mathematics')) : null;
  const time = minutesText(t.spec.duration_min);
  const editable = canEditFormat(d, t);
  const used = t.used || 0;
  const presets = (t.spec.presets || []).length;
  const big = (n, label) => h('div', { class: 'fmt-big' }, h('strong', {}, n), h('span', {}, label));
  return h('article', { class: 'fmtcard' + (t.builtin ? ' official' : '') },
    h('div', { class: 'fmt-top' },
      h('span', { class: 'bh-mark' }, icon(t.builtin ? 'check' : 'layout')),
      h('div', { class: 'fmt-title' }, h('h2', {}, t.name),
        h('div', { class: 'row', style: 'gap:.3rem;flex-wrap:wrap' },
          exs.length ? exs.map((e) => h('span', { class: 'chip' }, EXAM_SHORT[e] || e)) : h('span', { class: 'chip' }, 'Any exam'),
          h('span', { class: 'chip ' + (t.builtin ? 'fresh' : 'mine') }, t.builtin ? 'Official pattern' : 'Your own')))),
    h('div', { class: 'fmt-bigs' }, big(String(tot.questions), 'questions'), big(fmtNum(tot.marks), 'marks'), time ? big(time.replace(/ hours?/, ' h').replace(/ minutes?/, ' min'), 'paper time') : null),
    h('p', { class: 'small muted', style: 'margin:0' }, 'Per subject' + (t.spec.subjects ? ', and some subjects differ' : '') + '.',
      whole ? ` Whole paper with ${subs.length} subjects: ${whole[0]} questions, ${fmtNum(whole[1])} marks${time ? ', ' + time : ''}.` : '',
      either ? ` Whole paper: PCM ${pcm[0]} questions, ${fmtNum(pcm[1])} marks; PCB ${pcb[0]} questions, ${fmtNum(pcb[1])} marks.` : ''),
    sectionStrip(tot.secs),
    h('ul', { class: 'fmt-secs' }, tot.secs.filter((s) => secQuestions(s) > 0).map((s) => h('li', {},
      h('span', { class: 'fmt-sname' }, s.name), h('span', { class: 'small muted' }, `${s.count} ${s.qtype === 'comprehension' ? 'paragraphs' : (QTYPE[s.qtype] || s.qtype).toLowerCase()}`),
      h('span', { class: 'mks' }, markChips(s))))),
    presets ? h('p', { class: 'small muted', style: 'margin:0' }, `${presets} official papers to pick from, and sections can be switched off.`) : null,
    h('p', { class: 'small fmt-used' + (used ? '' : ' muted') }, icon('calendar'), used ? `Used by ${used} exam${used === 1 ? '' : 's'}` : 'No exam uses it yet'),
    h('div', { class: 'row fmt-actions' },
      h('button', { class: 'btn small', type: 'button', onclick: () => wholePaper(d, t) }, 'Whole paper'),
      custom ? h('button', { class: 'btn small', type: 'button', onclick: () => formatEditor(d, null, copyOfFormat(t)) }, 'Make a copy') : null,
      custom && editable ? h('button', { class: 'btn small', type: 'button', onclick: () => formatEditor(d, t) }, 'Edit') : null,
      custom && editable ? h('button', { class: 'btn small danger', type: 'button', title: used ? 'Exams use this format' : null,
        onclick: () => (used ? attempt(() => api('DELETE', '/api/admin/templates/' + t.id))
          : (confirm(`Delete ${t.name}? Papers made with it keep their layout.`) && attempt(() => api('DELETE', '/api/admin/templates/' + t.id)).then(async (r) => { if (r) { toast('Format deleted.'); await loadMeta(); render(); } }))) }, 'Delete') : null),
    custom && editable && used ? h('p', { class: 'small muted', style: 'margin:0' }, `It can’t be deleted while ${used === 1 ? 'an exam uses' : 'exams use'} it. Delete shows which.`) : null);
}

// A copy of any format, official or own, to change freely.
function copyOfFormat(t) {
  const s = JSON.parse(JSON.stringify(t.spec));
  const sections = resolvePattern(s, null, null, null).map((x) => {
    const o = {};
    ['name', 'qtype', 'count', 'marks', 'negative', 'partial', 'instructions', 'per_unit', 'attempt'].forEach((k) => { if (k in x) o[k] = x[k]; });
    return o;
  });
  return { name: 'Copy of ' + t.name, spec: { difficulty_mix: s.difficulty_mix || { 1: .3, 2: .5, 3: .2 }, sections, subjects: s.subjects,
    exams: fmtExams(t), duration_min: s.duration_min } };
}

// The whole paper: every subject of the exam with this format, and the totals.
function wholePaper(d, t) {
  const exs = fmtExams(t);
  const choices = exs.length ? exs : d.exams.map((e) => e.code);
  let exam = choices[0], preset = '';
  const examSel = choices.length > 1 ? h('select', { onchange: () => { exam = examSel.value; picks = null; paint(); } }, choices.map((e) => h('option', { value: e }, EXAM_SHORT[e] || e))) : null;
  const presetSel = (t.spec.presets || []).length ? h('select', { onchange: () => { preset = presetSel.value; paint(); } },
    h('option', { value: '' }, 'As the format stands'), t.spec.presets.map((p, i) => h('option', { value: i }, p.name))) : null;
  let picks = null;
  const box = h('div');
  function paint() {
    const subs = examSubjects(d, exam);
    if (!picks) picks = subs.map((s) => s.key).filter((k) => !(exam === 'MHT_CET' && k === 'biology' && subs.some((x) => x.key === 'mathematics')));
    const rows = subs.map((s) => {
      const secs = resolvePattern(t.spec, s.key, preset === '' ? null : Number(preset), null);
      return { s, secs, q: secs.reduce((a, x) => a + secQuestions(x), 0), m: secs.reduce((a, x) => a + secMarks(x), 0), on: picks.includes(s.key) };
    });
    const on = rows.filter((r) => r.on);
    const tq = on.reduce((a, r) => a + r.q, 0), tm = on.reduce((a, r) => a + r.m, 0);
    const time = minutesText(t.spec.duration_min);
    put(box,
      h('div', { class: 'fmt-bigs wide' }, h('div', { class: 'fmt-big' }, h('strong', {}, String(tq)), h('span', {}, 'questions')),
        h('div', { class: 'fmt-big' }, h('strong', {}, fmtNum(tm)), h('span', {}, 'marks')),
        h('div', { class: 'fmt-big' }, h('strong', {}, String(on.length)), h('span', {}, on.length === 1 ? 'subject' : 'subjects')),
        time ? h('div', { class: 'fmt-big' }, h('strong', {}, time), h('span', {}, 'time')) : null),
      subs.length ? h('table', { class: 'table fmt-whole' },
        h('thead', {}, h('tr', {}, h('th', {}, 'Subject'), h('th', {}, 'Sections'), h('th', { class: 'num' }, 'Questions'), h('th', { class: 'num' }, 'Marks'))),
        h('tbody', {}, rows.map((r) => h('tr', { class: r.on ? '' : 'off' },
          h('td', {}, h('label', { class: 'row', style: 'gap:.4rem;font-weight:600' }, h('input', { type: 'checkbox', checked: r.on,
            onchange: (ev) => { picks = ev.target.checked ? picks.concat(r.s.key) : picks.filter((k) => k !== r.s.key); paint(); } }),
          icon(SUBJ_ICON[r.s.key] || 'book'), r.s.name)),
          h('td', { class: 'small' }, r.secs.filter((x) => secQuestions(x) > 0).map((x) => `${x.name.replace(/^Section\s+/i, '')} ${secQuestions(x)}`).join(', ')),
          h('td', { class: 'num' }, String(r.q)), h('td', { class: 'num' }, fmtNum(r.m))))),
        h('tfoot', {}, h('tr', {}, h('th', {}, 'Whole paper'), h('th', {}), h('th', { class: 'num' }, String(tq)), h('th', { class: 'num' }, fmtNum(tm)))))
        : h('p', { class: 'muted' }, 'This exam has no subjects yet. Make its banks first.'),
      exam === 'MHT_CET' && subs.length > 3 ? h('p', { class: 'small muted' }, 'MHT CET students take either Mathematics or Biology. Tick Biology and untick Mathematics to see the PCB paper.') : null,
      h('p', { class: 'small muted' }, time ? `Exams made with this format take ${time} unless they set their own time.` : 'This format sets no paper time. Exams set their own.'));
  }
  paint();
  openDialog(`${t.name}: whole paper`, h('div', { class: 'stack' },
    examSel || presetSel ? h('div', { class: 'grid4' }, examSel ? field('Exam', examSel) : null, presetSel ? field('Official paper', presetSel) : null) : null, box)).style.width = 'min(760px, 96vw)';
}

// Make or change one of the institute's own formats. `seed` prefills a new one (a copy, or the exam it is for).
function formatEditor(d, tpl, seed) {
  const base = tpl ? { name: tpl.name, spec: JSON.parse(JSON.stringify(tpl.spec)) } : (seed && seed.spec ? JSON.parse(JSON.stringify(seed))
    : { name: '', spec: { difficulty_mix: { 1: .3, 2: .5, 3: .2 }, exams: (seed && seed.exams) || [], sections: [
      { name: 'Section A', qtype: 'mcq_single', count: 20, marks: 4, negative: 1, partial: false, instructions: '' }] } });
  const spec = base.spec;
  const subjectRules = spec.subjects || null;
  const examChoices = d.head ? d.exams.map((e) => e.code) : d.managed;
  let tied = (spec.exams && spec.exams.length ? spec.exams : (spec.exam ? [spec.exam] : [])).filter((e) => examChoices.includes(e));
  const name = h('input', { type: 'text', required: true, value: base.name, maxlength: 80, oninput: paint });
  const mixPct = [1, 2, 3].map((k) => Number(spec.difficulty_mix && spec.difficulty_mix[k]) || 0);
  const mixSum = mixPct.reduce((a, b) => a + b, 0) || 1;
  let easy = Math.round(mixPct[0] / mixSum * 100), medium = Math.round(mixPct[1] / mixSum * 100);
  const easyIn = h('input', { type: 'range', min: 0, max: 100, step: 5, value: easy, 'aria-label': 'Easy share' });
  const medIn = h('input', { type: 'range', min: 0, max: 100, step: 5, value: medium, 'aria-label': 'Medium share' });
  const mixOut = h('div', { class: 'mix' });
  easyIn.oninput = () => { easy = Number(easyIn.value); if (easy + medium > 100) { medium = 100 - easy; medIn.value = medium; } paint(); };
  medIn.oninput = () => { medium = Math.min(Number(medIn.value), 100 - easy); medIn.value = medium; paint(); };
  const hrs = h('input', { type: 'number', min: 0, max: 10, value: spec.duration_min ? Math.floor(spec.duration_min / 60) : '', placeholder: '3', oninput: paint, 'aria-label': 'Hours' });
  const mins = h('input', { type: 'number', min: 0, max: 59, step: 5, value: spec.duration_min ? spec.duration_min % 60 : '', placeholder: '0', oninput: paint, 'aria-label': 'Minutes' });
  const examBox = h('div', { class: 'row', style: 'gap:.4rem;flex-wrap:wrap' });
  const rows = h('ol', { class: 'fmt-rows' });
  const live = h('div', { class: 'fmt-live' });
  const warnBox = h('div', { class: 'fmt-warn', role: 'status' });
  const err = h('div', { class: 'error', role: 'alert' });
  const save = h('button', { class: 'btn primary', type: 'submit' }, 'Save format');
  let confirmed = false;

  function paintExams() {
    put(examBox, examChoices.map((e) => h('label', { class: 'chip-check' + (tied.includes(e) ? ' on' : '') },
      h('input', { type: 'checkbox', checked: tied.includes(e), onchange: (ev) => { tied = ev.target.checked ? tied.concat(e) : tied.filter((x) => x !== e); paintExams(); paint(); } }),
      EXAM_SHORT[e] || e)));
  }
  function addRow(s, orig) {
    const r = {
      orig,
      name: h('input', { type: 'text', value: s.name || '', 'aria-label': 'Section name', oninput: paint }),
      qtype: h('select', { 'aria-label': 'Question type', onchange: () => { showExtras(); paint(); } }, Object.entries(SECTION_TYPE).map(([k, l]) => h('option', { value: k, selected: k === s.qtype }, l))),
      count: h('input', { type: 'number', min: 0, max: 200, value: s.count, oninput: paint, 'aria-label': 'How many' }),
      marks: h('input', { type: 'number', min: 0, step: 'any', value: s.marks, oninput: paint, 'aria-label': 'Marks each' }),
      negative: h('input', { type: 'number', min: 0, step: 'any', value: s.negative || 0, oninput: paint, 'aria-label': 'Minus marks' }),
      partial: h('input', { type: 'checkbox', checked: !!s.partial, onchange: paint }),
      per_unit: h('input', { type: 'number', min: 1, max: 10, value: s.per_unit || 2, oninput: paint, 'aria-label': 'Questions per paragraph' }),
      attempt: h('input', { type: 'number', min: 0, value: s.attempt || '', placeholder: 'All', oninput: paint, 'aria-label': 'Students attempt' }),
      instructions: h('input', { type: 'text', value: s.instructions || '', placeholder: 'Shown above the section in the paper' }),
    };
    const sum = h('span', { class: 'fmt-rowsum small' });
    const num = h('span', { class: 'fmt-rownum' });
    const partialF = h('label', { class: 'fmt-check' }, r.partial, 'Partial marks');
    const unitF = field('Questions per paragraph', r.per_unit);
    const attemptF = field('Students attempt', r.attempt);
    function showExtras() {
      const t = r.qtype.value;
      partialF.hidden = t !== 'mcq_multi' && !r.partial.checked;
      unitF.hidden = t !== 'comprehension';
      attemptF.hidden = t !== 'subjective' && !r.attempt.value;
    }
    const li = h('li', { class: 'fmt-row' },
      h('div', { class: 'fmt-row-head' }, num, r.name, sum,
        h('div', { class: 'row', style: 'gap:.2rem' },
          h('button', { class: 'btn small icon-btn', type: 'button', title: 'Move up', 'aria-label': 'Move up', onclick: () => { if (li.previousElementSibling) rows.insertBefore(li, li.previousElementSibling); paint(); } }, '↑'),
          h('button', { class: 'btn small icon-btn', type: 'button', title: 'Move down', 'aria-label': 'Move down', onclick: () => { if (li.nextElementSibling) rows.insertBefore(li.nextElementSibling, li); paint(); } }, '↓'),
          h('button', { class: 'btn small icon-btn danger', type: 'button', title: 'Remove section', 'aria-label': 'Remove section', onclick: () => { li.remove(); paint(); } }, '×'))),
      h('div', { class: 'fmt-row-fields' }, field('Question type', r.qtype), field('How many', r.count), field('Marks each', r.marks), field('Minus marks', r.negative),
        unitF, attemptF, partialF),
      field('Instructions', r.instructions));
    li._r = r; li._sum = sum; li._num = num;
    showExtras();
    rows.append(li);
  }
  const read = () => [...rows.children].map((li) => {
    const r = li._r, qtype = r.qtype.value;
    const s = { name: r.name.value.trim(), qtype, count: Number(r.count.value) || 0, marks: Number(r.marks.value) || 0, negative: Number(r.negative.value) || 0,
      partial: r.partial.checked, instructions: r.instructions.value.trim() };
    if (qtype === 'comprehension') s.per_unit = Number(r.per_unit.value) || 2;
    if (Number(r.attempt.value)) s.attempt = Number(r.attempt.value);
    return s;
  });
  function problems(secs) {
    const hard = [], soft = [];
    if (!name.value.trim()) hard.push('Give the format a name.');
    if (!secs.length) hard.push('Add at least one section.');
    if (secs.length > 10) hard.push('A format can have at most 10 sections.');
    const seen = {};
    secs.forEach((s, i) => {
      const label = s.name || `Section ${i + 1}`;
      if (!s.name) hard.push(`Section ${i + 1} needs a name.`);
      else if (seen[s.name.toLowerCase()]) soft.push(`Two sections are called ${s.name}.`);
      seen[s.name.toLowerCase()] = true;
      if (s.count > 200 || s.marks > 50 || s.negative > 50) hard.push(`${label}: counts can go up to 200 and marks up to 50.`);
      if (!s.count) soft.push(`${label} has no questions, so it will be left out of papers.`);
      if (!s.marks) soft.push(`${label} gives no marks for a right answer.`);
      if (s.negative > s.marks && s.marks) soft.push(`${label} takes off more for a wrong answer (${fmtNum(s.negative)}) than it gives for a right one (${fmtNum(s.marks)}).`);
      if (s.negative && s.qtype === 'subjective') soft.push(`${label} is descriptive but has minus marks.`);
      if (s.partial && s.qtype !== 'mcq_multi') soft.push(`${label} allows partial marks, which only multiple-correct questions use.`);
      if (s.attempt && s.attempt > secQuestions(s)) hard.push(`${label}: students cannot attempt ${s.attempt} of ${secQuestions(s)} questions.`);
    });
    if (!tied.length) soft.push('It is not tied to an exam, so every exam will offer it.');
    const m = minutesNow();
    if (m && (m < 10 || m > 600)) hard.push('The paper time must be between 10 minutes and 10 hours.');
    return { hard, soft };
  }
  const minutesNow = () => (Number(hrs.value) || 0) * 60 + (Number(mins.value) || 0);
  function paint() {
    confirmed = false; save.textContent = 'Save format';
    const secs = read();
    [...rows.children].forEach((li, i) => {
      const s = secs[i];
      li._num.textContent = String(i + 1);
      li._sum.textContent = `${secQuestions(s)} questions, ${fmtNum(secMarks(s))} marks`;
      li.querySelector('[aria-label="Move up"]').disabled = i === 0;
      li.querySelector('[aria-label="Move down"]').disabled = i === secs.length - 1;
    });
    const q = secs.reduce((a, s) => a + secQuestions(s), 0), m = secs.reduce((a, s) => a + secMarks(s), 0);
    const time = minutesText(minutesNow());
    put(live, h('div', { class: 'fmt-bigs' }, h('div', { class: 'fmt-big' }, h('strong', {}, String(q)), h('span', {}, 'questions')),
      h('div', { class: 'fmt-big' }, h('strong', {}, fmtNum(m)), h('span', {}, 'marks')),
      h('div', { class: 'fmt-big' }, h('strong', {}, time || '–'), h('span', {}, 'time'))),
    h('p', { class: 'small muted', style: 'margin:0' }, 'Per subject' + (subjectRules ? ', and some subjects keep their own counts' : '') + '.'),
    sectionStrip(secs));
    const hard = 100 - easy - medium;
    put(mixOut, h('div', { class: 'mix-bar', role: 'img', 'aria-label': `Easy ${easy}%, medium ${medium}%, hard ${hard}%` },
      [['easy', easy], ['medium', medium], ['hard', hard]].map(([k, n]) => (n ? h('span', { class: 'mix-' + k, style: `flex:${n} 1 0` }, `${n}%`) : null))),
    h('div', { class: 'mix-legend small' }, h('span', {}, h('i', { class: 'mix-easy' }), `Easy ${easy}%`), h('span', {}, h('i', { class: 'mix-medium' }), `Medium ${medium}%`),
      h('span', {}, h('i', { class: 'mix-hard' }), `Hard ${hard}% (the rest)`)));
    const p = problems(secs);
    put(warnBox, p.hard.length || p.soft.length ? h('ul', {}, p.hard.map((x) => h('li', { class: 'bad' }, icon('warn'), x)), p.soft.map((x) => h('li', {}, icon('warn'), x)))
      : h('p', { class: 'ok small' }, icon('check'), 'Everything adds up.'));
    save.disabled = !!p.hard.length;
  }
  (spec.sections || []).forEach((s, i) => addRow(s, i));
  paintExams();
  const form = h('form', { class: 'stack fmt-editor', onsubmit: async (ev) => {
    ev.preventDefault(); err.textContent = '';
    const secs = read();
    const p = problems(secs);
    if (p.hard.length) return;
    if (p.soft.length && !confirmed) { confirmed = true; save.textContent = 'Save anyway'; warnBox.scrollIntoView({ block: 'nearest' }); return; }
    const out = { difficulty_mix: { 1: easy / 100, 2: medium / 100, 3: (100 - easy - medium) / 100 }, sections: secs, exams: tied };
    if (minutesNow()) out.duration_min = minutesNow();
    if (subjectRules) {  // keep each subject's own counts with its section, wherever the section moved
      const order = [...rows.children].map((li) => li._r.orig);
      const moved = {};
      Object.entries(subjectRules).forEach(([k, v]) => { moved[k] = { sections: order.map((o) => (o === undefined ? {} : ((v.sections || [])[o] || {}))) }; });
      out.subjects = moved;
    }
    const body = { name: name.value.trim(), spec: out };
    try {
      if (tpl) await api('PUT', '/api/admin/templates/' + tpl.id, body); else await api('POST', '/api/admin/templates', body);
      dlg.close(); toast('Format saved.'); await loadMeta(); render();
    } catch (e) { err.textContent = e.message; }
  } },
  h('div', { class: 'fmt-ed-grid' },
    h('div', { class: 'stack' },
      field('Format name', name),
      h('div', { class: 'field' }, h('label', {}, 'For which exams'), examBox, h('p', { class: 'hint' }, 'Make a paper and Exams offer it only for these exams. Leave all unticked to offer it everywhere.')),
      h('div', { class: 'field' }, h('label', {}, 'Paper time'), h('div', { class: 'row', style: 'gap:.4rem' }, hrs, h('span', {}, 'hours'), mins, h('span', {}, 'minutes')),
        h('p', { class: 'hint' }, 'Exams made with this format take this time unless they set their own.')),
      h('div', { class: 'field' }, h('label', {}, 'Difficulty mix'), h('div', { class: 'grid4' }, field('Easy', easyIn), field('Medium', medIn)), mixOut)),
    h('aside', { class: 'fmt-side' }, h('h3', {}, 'Each subject gets'), live, warnBox)),
  h('h3', { style: 'margin:.4rem 0 0' }, 'Sections'),
  h('p', { class: 'hint', style: 'margin:0' }, 'In paper order. For paragraph questions, "How many" counts paragraphs, each bringing its questions.'),
  rows,
  h('button', { class: 'btn small', type: 'button', onclick: () => { addRow({ name: 'Section ' + String.fromCharCode(65 + rows.children.length), qtype: 'mcq_single', count: 5, marks: 4, negative: 1 }); paint(); } }, icon('plus'), 'Add a section'),
  err, h('div', { class: 'row' }, save));
  const dlg = openDialog(tpl ? `Edit ${tpl.name}` : (seed && seed.spec ? 'New format from a copy' : 'New format'), form);
  dlg.style.width = 'min(1040px, 97vw)';
  paint();
}

/* ---------- start ---------- */
(async function boot() {
  try {
    takeSession(await api('GET', '/api/me'));
    if (state.user) await loadMeta();
  } catch (e) { /* show sign-in */ }
  render();
})();


/* ---------- Uploads: every unfinished upload on one page ---------- */
// Many past papers are read one after another on the server. This page follows them all, opens each for review,
// and saves the clean questions of every finished upload in one press (the same rules as Save clean on a review
// screen: topic not guessed, all options found, diagram done, answer present and not worked out by AI).
async function viewUploads() {
  const body = h('div', { class: 'stack' });
  const head = h('div', { class: 'row', style: 'gap:.6rem;flex-wrap:wrap' });
  mount(shell(h('div', { class: 'page-head' }, h('h1', {}, 'Uploads'), h('a', { class: 'btn small', href: '#/add' }, 'Add questions')), head, body));
  let timer = null;
  const ticket = location.hash;
  async function paint() {
    if (location.hash !== ticket) return;
    let data;
    try { data = await api('GET', '/api/imports'); } catch (e) { put(body, h('div', { class: 'card' }, e.message)); return; }
    const rows = data.imports;
    const finished = rows.filter((b) => !b.running && b.clean);
    const cleanN = finished.reduce((n, b) => n + b.clean, 0);
    const lookN = rows.reduce((n, b) => n + b.look, 0);
    const reading = rows.filter((b) => b.running).length;
    const saveAll = h('button', { class: 'btn primary', type: 'button', disabled: !cleanN, onclick: async () => {
      if (!confirm(`Save ${cleanN} clean question${cleanN === 1 ? '' : 's'} from ${finished.length} upload${finished.length === 1 ? '' : 's'}?`)) return;
      const ids = finished.map((b) => b.id);
      let saved = 0, dups = 0;
      for (let i = 0; i < ids.length; i += 20) {
        const r = await attempt(() => api('POST', '/api/imports/save-clean', { ids: ids.slice(i, i + 20) }));
        if (!r) break;
        r.results.forEach((x) => { saved += x.saved; dups += x.duplicates || 0; });
      }
      toast(`${saved} question${saved === 1 ? '' : 's'} saved.` + (dups ? ` ${dups} already in the bank, skipped.` : ''));
      await refreshWorkspaces();
      paint();
    } }, `Save all clean (${cleanN})`);
    put(head, saveAll, h('span', { class: 'small muted' },
      `${rows.length} upload${rows.length === 1 ? '' : 's'}` + (reading ? `, ${reading} being read or waiting their turn` : '') +
      (lookN ? `, ${lookN} question${lookN === 1 ? '' : 's'} need a look` : '') + '. Uploads still being read are saved once they finish.'));
    const status = (b) => {
      if (b.running) return h('span', { class: 'small' }, b.state === 'queued' ? (b.message || 'Waiting for its turn.') : `Reading: ${b.read} of ${b.chunks} parts, ${b.found} found.` + (b.message ? ' ' + b.message : ''));
      if (b.state === 'stopped') return h('span', { class: 'small error' }, b.message || 'Reading stopped. Open it and press Read the rest.');
      if (b.unread) return h('span', { class: 'small' }, `${b.unread} part${b.unread === 1 ? '' : 's'} not read.` + (b.failed ? ' Open it and press Read the rest.' : ''));
      return h('span', { class: 'small muted' }, 'Read');
    };
    put(body, rows.length ? h('div', { class: 'card table-wrap' }, h('table', {},
      h('thead', {}, h('tr', {}, ['Paper', 'Bank', 'Reading', 'Clean', 'Need a look', ''].map((t) => h('th', {}, t)))),
      h('tbody', {}, rows.map((b) => h('tr', {},
        h('td', {}, h('strong', {}, b.name), b.source_ref ? h('div', { class: 'small muted' }, b.source_ref) : null),
        h('td', { class: 'small' }, b.bank),
        h('td', {}, status(b)),
        h('td', {}, String(b.clean)),
        h('td', {}, b.look ? chip(String(b.look), 'warn tiny') : '0'),
        h('td', { class: 'row', style: 'justify-content:flex-end;gap:.4rem' },
          h('a', { class: 'btn small', href: `#/add/${b.ws_id}/review/${b.id}` }, 'Review'),
          h('button', { class: 'btn small danger', type: 'button', onclick: async () => {
            if (!confirm(`Throw away "${b.name}" and its unreviewed questions?`)) return;
            if (await attempt(() => api('DELETE', '/api/imports/' + b.id))) paint();
          } }, 'Discard')))))))
      : h('div', { class: 'card empty' }, 'No unfinished uploads. ', h('a', { href: '#/add' }, 'Add questions'), ' to start one.'));
    clearTimeout(timer);
    if (reading && location.hash === ticket) timer = setTimeout(paint, 6000);
  }
  await paint();
}

/* ---------- The PYQ desk: the owner's workspace for the shared library ---------- */
// Questions approved here reach every institute licensed for their exam once they are published.
function deskCard() {
  const box = h('div', { class: 'card stack desk-card' }, h('h2', {}, 'PYQ library desk'), h('p', { class: 'muted' }, 'Loading\u2026'));
  const paint = (st, result) => {
    const rows = st.banks.filter((b) => b.waiting || b.published || b.unreviewed);
    const publish = h('button', { class: 'btn primary', type: 'button', disabled: !st.waiting, onclick: async () => {
      if (!confirm(`Publish ${st.waiting} question${st.waiting === 1 ? '' : 's'} to the shared PYQ library? Every institute licensed for their exam can use them in papers.`)) return;
      const r = await attempt(() => api('POST', '/api/pyq-desk/publish', {}));
      if (r) { toast(`${r.added} added to the library` + (r.duplicates ? `, ${r.duplicates} were already there` : '') + (r.error_count ? `, ${r.error_count} could not go in` : '') + '.'); paint(r.status, r); }
    } }, `Publish ${st.waiting} to the library`);
    put(box, h('h2', {}, 'PYQ library desk'),
      h('p', { class: 'muted' }, 'Upload past papers here (Add questions, Many past papers at once), review them, then publish. '
        + 'Only approved questions go to the shared library; institutes see the exams they are licensed for. '
        + 'A question changed here after publishing keeps its library copy: delete that copy on the owner page and publish again.'),
      rows.length ? h('div', { class: 'table-wrap' }, h('table', {},
        h('thead', {}, h('tr', {}, ['Bank', 'Ready to publish', 'In the library', 'Not reviewed yet'].map((t) => h('th', {}, t)))),
        h('tbody', {}, rows.map((b) => h('tr', {}, h('td', {}, `${EXAM_SHORT[b.exam] || b.exam} ${b.subject}`),
          h('td', {}, b.publishable ? String(b.waiting) : h('span', { class: 'small muted' }, 'not a library subject')),
          h('td', {}, String(b.published)), h('td', {}, String(b.unreviewed)))))))
        : h('p', { class: 'small muted' }, 'Nothing here yet.'),
      result && result.errors && result.errors.length ? h('details', {}, h('summary', {}, `${result.error_count} could not go in`),
        h('ul', { class: 'small' }, result.errors.map((e) => h('li', {}, h('strong', {}, e.bank), e.question ? `: ${e.question}` : '', ` (${e.error})`)))) : null,
      h('div', { class: 'row' }, publish, h('a', { class: 'btn', href: '#/uploads' }, 'Uploads')));
  };
  api('GET', '/api/pyq-desk/status').then((st) => paint(st)).catch((e) => put(box, h('p', { class: 'error' }, e.message)));
  return box;
}
