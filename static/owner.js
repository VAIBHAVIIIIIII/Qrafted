'use strict';
// The platform owner's screens: institutes, licences, usage and the shared PYQ library. Nothing here reaches an
// institute's own questions or papers.
const app = document.getElementById('app');
const ostate = { owner: null, exams: [], access: [], features: [], tiers: [], institutes: [], today: '' };
const STATE_LABEL = { active: 'Active', read_only: 'Read-only', locked: 'Locked' };
const STATE_CLASS = { active: 'fresh', read_only: 'set_aside', locked: 'warn' };

function toast(message, bad) {
  const t = h('div', { class: 'toast' + (bad ? ' bad' : ''), role: 'status' }, message);
  document.body.append(t);
  setTimeout(() => t.remove(), bad ? 6500 : 3500);
}
function field(label, input, hint) {
  return h('div', { class: 'field' }, h('label', {}, label), input, hint ? h('div', { class: 'hint' }, hint) : null);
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
function shell(...content) {
  return [
    h('div', { class: 'top' }, h('div', { class: 'top-in' },
      h('span', { class: 'brand' }, 'Qrafted'), h('span', { class: 'inst' }, 'Platform owner'),
      // The first owner account is named "Platform owner" too; show the name only when it says something more.
      ostate.owner && (ostate.owner.name || '').trim().toLowerCase() !== 'platform owner'
        ? h('span', { class: 'who' }, ostate.owner.name) : null,
      ostate.owner ? h('button', { type: 'button', onclick: passwordDialog }, 'Change password') : null,
      ostate.owner ? h('button', { type: 'button', onclick: logout }, 'Sign out') : null)),
    h('main', {}, content),
  ];
}
function mount(...nodes) { app.replaceChildren(...nodes.flat()); }

async function logout() {
  try { await api('POST', '/api/owner/logout'); } catch (e) { /* signed out anyway */ }
  ostate.owner = null;
  render();
}

function passwordDialog() {
  const cur = h('input', { type: 'password', autocomplete: 'current-password' });
  const nw = h('input', { type: 'password', autocomplete: 'new-password' });
  const err = h('div', { class: 'error', role: 'alert' });
  const dlg = openDialog('Change password', h('form', { onsubmit: async (ev) => {
    ev.preventDefault();
    try { await api('POST', '/api/owner/password', { current: cur.value, new: nw.value }); dlg.close(); toast('Password changed.'); } catch (e) { err.textContent = e.message; }
  } }, field('Current password', cur), field('New password', nw, 'At least 10 characters.'), err,
  h('button', { class: 'btn primary', type: 'submit' }, 'Change password')));
}

function viewLogin() {
  const user = h('input', { type: 'text', autocomplete: 'username', required: true, autocapitalize: 'none' });
  const pass = h('input', { type: 'password', autocomplete: 'current-password', required: true });
  const err = h('div', { class: 'error', role: 'alert' });
  mount(shell(h('form', { class: 'card login', onsubmit: async (ev) => {
    ev.preventDefault();
    try {
      ostate.owner = (await api('POST', '/api/owner/login', { username: user.value, password: pass.value })).owner;
      render();
    } catch (e) { err.textContent = e.message; }
  } }, h('h1', {}, 'Owner sign in'), h('p', { class: 'muted' }, 'Institutes, licences and usage.'),
  field('Username', user), field('Password', pass), err, h('button', { class: 'btn primary', type: 'submit' }, 'Sign in'))));
  user.focus();
}

// The package decides the exams: JEE, MHT CET and NEET have fixed exams, Full access ticks its own.
function packagePicker(access, selected) {
  const exams = examBoxes(selected);
  const pick = h('select', {}, ostate.access.map((a) => h('option', { value: a.code }, a.name)));
  pick.value = access || 'full';
  const note = h('p', { class: 'hint' });
  const sync = () => {
    const a = ostate.access.find((x) => x.code === pick.value) || {};
    note.textContent = a.note || '';
    exams.lock(a.exams);
  };
  pick.addEventListener('change', sync);
  sync();
  return { pick, note, exams, value: () => pick.value };
}

function examBoxes(selected) {
  const boxes = ostate.exams.map((e) => {
    const box = h('input', { type: 'checkbox', value: e.code });
    box.checked = selected.includes(e.code);
    return { code: e.code, box, el: h('label', { class: 'row', style: 'gap:.35rem' }, box, e.name) };
  });
  const full = h('button', { class: 'btn small', type: 'button', onclick: () => boxes.forEach((b) => { b.box.checked = true; }) }, 'Full package');
  return {
    el: h('div', { class: 'row' }, boxes.map((b) => b.el), full),
    value: () => boxes.filter((b) => b.box.checked).map((b) => b.code),
    // a fixed package ticks its exams and locks the boxes; null unlocks them
    lock: (fixed) => {
      boxes.forEach((b) => { if (fixed) b.box.checked = fixed.includes(b.code); b.box.disabled = !!fixed; });
      full.disabled = !!fixed;
    },
  };
}

// The tier: a preset of features (Starter, Standard, Pro). Picking a tier ticks its features; ticking a feature by
// hand turns the tier into Custom. What is saved is the features themselves.
function tierPicker(features) {
  const boxes = ostate.features.map((f) => {
    const box = h('input', { type: 'checkbox', value: f.code });
    box.checked = features.includes(f.code);
    return { code: f.code, box, el: h('label', { class: 'tier-feature' }, box, h('span', {}, h('strong', {}, f.name), h('span', { class: 'hint' }, f.note))) };
  });
  const pick = h('select', {}, ostate.tiers.map((t) => h('option', { value: t.code }, t.name)), h('option', { value: 'custom' }, 'Custom'));
  const note = h('p', { class: 'hint' });
  const value = () => boxes.filter((b) => b.box.checked).map((b) => b.code);
  const match = () => {
    const now = value().join(',');
    const t = ostate.tiers.find((x) => x.features.join(',') === now);
    pick.value = t ? t.code : 'custom';
    note.textContent = t ? t.note : 'Your own mix of features.';
  };
  pick.addEventListener('change', () => {
    const t = ostate.tiers.find((x) => x.code === pick.value);
    if (t) boxes.forEach((b) => { b.box.checked = t.features.includes(b.code); });
    match();
  });
  boxes.forEach((b) => b.box.addEventListener('change', match));
  match();
  return { pick, note, el: h('div', { class: 'tier-features' }, boxes.map((b) => b.el)), value };
}

function tierLabel(lic) {
  const names = (lic.features || []).map((c) => (ostate.features.find((f) => f.code === c) || { name: c }).name);
  return (lic.tier_name || 'Pro') + (lic.tier === 'custom' ? ': ' + (names.join(', ') || 'nothing') : '');
}

// The monthly test cap: finished tests each exam may have in a calendar month. Empty or 0 means no limit.
function capInput(value) {
  return h('input', { type: 'number', min: 0, max: 100000, step: 1, value: value == null ? '' : String(value), placeholder: 'No limit' });
}
const CAP_HINT = 'Finished tests each exam may have in a month. A test with several subject papers counts once. Empty or 0 means no limit.';

function examName(code) {
  const e = (ostate.exams || []).find((x) => x.code === code);
  return e ? e.name : (code || 'No exam');
}

function testsSummary(tm) {
  if (!tm) return '';
  const used = Object.entries(tm.exams || {});
  const cap = tm.cap ? ` of ${tm.cap}` : '';
  if (!used.length) return tm.cap ? `None yet (limit ${tm.cap} per exam)` : 'None yet (no limit)';
  return used.map(([e, n]) => `${examName(e)} ${n}${cap}`).join(', ') + (tm.cap ? '' : ' (no limit)');
}

function plusYear(iso) {
  const d = iso ? new Date(iso + 'T00:00:00') : new Date();
  d.setFullYear(d.getFullYear() + 1);
  return d.toISOString().slice(0, 10);
}

function addDialog() {
  const name = h('input', { type: 'text', required: true });
  const slug = h('input', { type: 'text', required: true, pattern: '[a-z0-9][a-z0-9-]{0,30}[a-z0-9]', autocapitalize: 'none' });
  name.addEventListener('input', () => { if (!slug.dataset.touched) slug.value = name.value.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 32); });
  slug.addEventListener('input', () => { slug.dataset.touched = '1'; });
  const contact = h('input', { type: 'text', placeholder: 'Phone or email of the person who pays' });
  const until = h('input', { type: 'date', required: true, value: plusYear(ostate.today) });
  const plan = h('input', { type: 'text', value: 'yearly' });
  const pkg = packagePicker('full', ostate.exams.map((e) => e.code));
  const exams = pkg.exams;
  const cap = capInput(20);
  const tier = tierPicker((ostate.tiers.find((t) => t.code === 'pro') || { features: [] }).features);
  const adminUser = h('input', { type: 'text', value: 'admin', autocapitalize: 'none' });
  const adminPass = h('input', { type: 'text', autocomplete: 'off', placeholder: 'Leave empty to generate one' });
  const err = h('div', { class: 'error', role: 'alert' });
  const dlg = openDialog('New institute', h('form', { onsubmit: async (ev) => {
    ev.preventDefault();
    err.textContent = '';
    try {
      const res = await api('POST', '/api/owner/institutes', { name: name.value, slug: slug.value, contact: contact.value,
        valid_until: until.value, plan: plan.value, access: pkg.value(), exams: exams.value(), paper_cap: cap.value,
        features: tier.value(), admin_username: adminUser.value, admin_password: adminPass.value });
      dlg.close();
      await load();
      openDialog('Institute created', h('div', {},
        h('p', {}, 'Give these to the institute admin. The password is shown only now.'),
        h('table', {}, h('tbody', {},
          h('tr', {}, h('th', {}, 'Institute code'), h('td', {}, h('code', {}, res.slug))),
          h('tr', {}, h('th', {}, 'Username'), h('td', {}, h('code', {}, res.admin_username))),
          h('tr', {}, h('th', {}, 'Password'), h('td', {}, h('code', {}, res.admin_password || '(the one you typed)')))))));
    } catch (e) { err.textContent = e.message; }
  } },
  h('div', { class: 'grid2' }, field('Institute name', name), field('Institute code', slug, 'Lower-case letters, digits and dashes. Also its subdomain.')),
  h('div', { class: 'grid2' }, field('Valid until (last paid day)', until), field('Billing', plan, 'For example yearly.')),
  field('Package', pkg.pick), pkg.note, field('Licensed exams', exams.el),
  field('Tier', tier.pick), tier.note, tier.el,
  field('Tests a month per exam', cap, CAP_HINT), field('Contact', contact),
  h('div', { class: 'grid2' }, field('First admin username', adminUser), field('First admin password', adminPass)),
  err, h('button', { class: 'btn primary', type: 'submit' }, 'Create institute')));
  name.focus();
}

function licenceDialog(inst) {
  const st = inst.settings;
  const name = h('input', { type: 'text', value: inst.name });
  const until = h('input', { type: 'date', value: st.valid_until });
  const plan = h('input', { type: 'text', value: st.plan });
  const status = h('select', {}, h('option', { value: 'active' }, 'Active'), h('option', { value: 'suspended' }, 'Suspended (locks now)'));
  status.value = st.status;
  const num = (v) => h('input', { type: 'number', min: 0, max: 3650, value: String(v) });
  const grace = num(st.grace_full_days); const ro = num(st.read_only_days); const keep = num(st.retention_days);
  const cap = capInput(st.paper_cap);
  const pkg = packagePicker(inst.licence.access, inst.licence.exams);
  const exams = pkg.exams;
  const tier = tierPicker(inst.licence.features || []);
  const err = h('div', { class: 'error', role: 'alert' });
  const history = h('div', { class: 'small muted' }, 'Loading history...');
  const dlg = openDialog(inst.name, h('div', {},
    h('div', { class: 'row', style: 'margin-bottom:1rem' },
      h('button', { class: 'btn', type: 'button', onclick: () => extend(365) }, 'Extend 1 year'),
      h('button', { class: 'btn', type: 'button', onclick: () => extend(30) }, 'Extend 30 days')),
    h('form', { onsubmit: async (ev) => {
      ev.preventDefault();
      err.textContent = '';
      try {
        await api('PUT', `/api/owner/institutes/${inst.slug}/licence`, { name: name.value, valid_until: until.value, plan: plan.value,
          status: status.value, grace_full_days: grace.value, read_only_days: ro.value, retention_days: keep.value, access: pkg.value(), exams: exams.value(), paper_cap: cap.value,
          features: tier.value() });
        dlg.close(); toast('Licence saved.'); load();
      } catch (e) { err.textContent = e.message; }
    } },
    h('div', { class: 'grid2' }, field('Name', name), field('Billing', plan)),
    h('div', { class: 'grid2' }, field('Valid until (last paid day)', until), field('Status', status)),
    field('Package', pkg.pick), pkg.note, field('Licensed exams', exams.el),
    field('Tier', tier.pick), tier.note, tier.el,
    field('Tests a month per exam', cap, CAP_HINT + ' This month so far: ' + testsSummary(inst.tests_month) + '.'),
    h('div', { class: 'grid2' }, field('Full-access grace days after expiry', grace, 'Default 0.'),
      field('Read-only days after that', ro, 'Default 7.')),
    field('Keep data for (days after read-only ends)', keep, 'Default 90. Nothing is deleted automatically yet.'),
    err, h('div', { class: 'row' }, h('button', { class: 'btn primary', type: 'submit' }, 'Save licence'),
      h('button', { class: 'btn', type: 'button', onclick: () => resetAdmin(inst) }, 'Reset an admin password'),
      h('button', { class: 'btn danger', type: 'button', style: 'margin-left:auto', onclick: () => { dlg.close(); cleanDialog(inst); } }, 'Clean for handover'))),
    h('h3', { style: 'margin-top:1.2rem' }, 'History'), history));
  async function extend(days) {
    try {
      const res = await api('POST', `/api/owner/institutes/${inst.slug}/extend`, { days });
      dlg.close(); toast(`Valid until ${res.valid_until}.`); load();
    } catch (e) { err.textContent = e.message; }
  }
  api('GET', `/api/owner/institutes/${inst.slug}/history`).then((res) => {
    put(history, res.history.length ? h('ul', {}, res.history.map((x) =>
      h('li', {}, `${new Date(x.at * 1000).toLocaleString()}: ${x.action} by ${x.actor} ${JSON.stringify(x.detail)}`))) : 'No changes yet.');
  }).catch(() => put(history, ''));
}

// Clean for handover: everything made while trying Qrafted out goes; the admins and the set-up stay. It cannot be
// undone, so it shows what would go and the last backup, and asks for the institute code typed again.
async function cleanDialog(inst) {
  let pre;
  try { pre = await api('GET', `/api/owner/institutes/${inst.slug}/clean`); } catch (e) { toast(e.message, true); return; }
  const c = pre.counts;
  const b = ostate.backup && ostate.backup.last;
  const when = b && b.finished_at ? new Date(b.finished_at * 1000).toLocaleString() : null;
  const code = h('input', { type: 'text', autocomplete: 'off', autocapitalize: 'none', spellcheck: 'false', 'aria-label': 'Institute code' });
  const err = h('div', { class: 'error', role: 'alert' });
  const go = h('button', { class: 'btn danger', type: 'submit', disabled: true }, 'Remove everything listed');
  code.addEventListener('input', () => { go.disabled = code.value.trim().toLowerCase() !== inst.slug; });
  const row = (n, what) => h('li', {}, `${n} ${what}`);
  const dlg = openDialog('Clean for handover: ' + inst.name, h('form', { onsubmit: async (ev) => {
    ev.preventDefault();
    err.textContent = '';
    go.disabled = true;
    try {
      const res = await api('POST', `/api/owner/institutes/${inst.slug}/clean`, { confirm: code.value });
      dlg.close();
      toast(`${inst.name} is clean: ${res.removed.questions} questions and ${res.removed.papers} papers removed.`);
      load();
    } catch (e) { err.textContent = e.message; go.disabled = false; }
  } },
  h('p', {}, 'This removes everything made while trying Qrafted out. It cannot be undone.'),
  h('div', { class: 'grid2' },
    h('div', {}, h('strong', {}, 'Removed'), h('ul', { class: 'small' },
      row(c.questions, 'questions, with their pictures'), row(c.uploads, 'uploads'), row(c.papers, 'papers, finalized ones too'),
      row(c.exams, 'exams'), row(c.online_tests, 'online tests and their results'), row(c.students, 'students, and marks'),
      row(c.teachers, 'teacher accounts'), h('li', {}, 'batches no bank belongs to, notifications, this month\u2019s test count'))),
    h('div', {}, h('strong', {}, 'Kept'), h('ul', { class: 'small' },
      h('li', {}, 'admin accounts and their passwords'), h('li', {}, 'banks, subjects and topics'),
      h('li', {}, 'paper formats, first pages, logo'), h('li', {}, 'the licence')))),
  h('p', { class: when ? 'banner' : 'banner warn' }, when
    ? `Last backup: ${when}${b.ok ? '' : ' (it failed)'}. Take a fresh one on the server first: sudo systemctl start qrafted-backup.service`
    : 'No backup has run yet. Take one on the server first: sudo systemctl start qrafted-backup.service'),
  pre.unknown && pre.unknown.length ? h('p', { class: 'banner warn' }, 'This copy of Qrafted has tables cleaning does not know yet, so it will refuse. Update Qrafted first.') : null,
  field(`Type the institute code (${inst.slug}) to confirm`, code), err, go));
  code.focus();
}

function resetAdmin(inst) {
  const user = h('input', { type: 'text', value: 'admin', autocapitalize: 'none' });
  const pass = h('input', { type: 'text', autocomplete: 'off', placeholder: 'Leave empty to generate one' });
  const err = h('div', { class: 'error', role: 'alert' });
  const out = h('div');
  openDialog('Reset an admin password: ' + inst.name, h('form', { onsubmit: async (ev) => {
    ev.preventDefault();
    err.textContent = '';
    try {
      const res = await api('POST', `/api/owner/institutes/${inst.slug}/admin-password`, { username: user.value, password: pass.value });
      put(out, h('p', { class: 'banner' }, res.password ? `New password for ${res.username}: ${res.password} (shown only now)` : 'Password changed.'));
    } catch (e) { err.textContent = e.message; }
  } }, h('p', { class: 'muted small' }, 'Only institute admin accounts can be reset here. It signs that admin out everywhere.'),
  field('Admin username', user), field('New password', pass), err, out,
  h('button', { class: 'btn primary', type: 'submit' }, 'Reset password')));
}

async function load() {
  const [res, lib, backup] = await Promise.all([api('GET', '/api/owner/institutes'), api('GET', '/api/owner/library'),
    api('GET', '/api/owner/backup').catch(() => null)]);
  ostate.backup = backup;
  ostate.institutes = res.institutes;
  ostate.today = res.today;
  ostate.library = lib;
  viewList();
}

// The last nightly backup, so a failed or missing one is noticed (tools/backup.py writes the status).
function backupNote(b) {
  if (!b) return null;
  if (!b.last) return h('div', { class: 'banner warn', role: 'status' }, 'No backup has run yet. Set up the nightly backup (docs/DEPLOY.md).');
  const l = b.last;
  const when = new Date((l.finished_at || l.started_at) * 1000).toLocaleString('en-IN', { dateStyle: 'medium', timeStyle: 'short' });
  const hours = (Date.now() / 1000 - (l.finished_at || l.started_at)) / 3600;
  if (!l.ok) return h('div', { class: 'banner warn', role: 'alert' }, `The last backup (${when}) failed: ${l.error || 'unknown error'}`);
  if (hours > 36) return h('div', { class: 'banner warn', role: 'alert' }, `The last backup was ${when}, more than a day ago. Check the backup timer.`);
  return h('p', { class: 'small muted' }, `Last backup ${when}: ${l.institutes} institutes, ${(l.size / 1048576).toFixed(1)} MB, `
    + (l.copied ? 'copied off the machine.' : 'NOT copied off the machine (set QRAFTED_BACKUP_COPY).') + ` ${b.archives} archives kept here.`);
}

function viewList() {
  const list = ostate.institutes;
  const count = (k) => list.filter((i) => i.licence.state === k).length;
  const usage = (i, k) => (i.usage && i.usage[k]) || 0;
  mount(shell(
    h('div', { class: 'row spread' }, h('h1', {}, 'Institutes'),
      h('button', { class: 'btn primary', type: 'button', onclick: addDialog }, 'New institute')),
    backupNote(ostate.backup),
    h('p', { class: 'muted' }, `${list.length} institutes: ${count('active')} active, ${count('read_only')} read-only, ${count('locked')} locked. `
      + `Today (IST) is ${ostate.today}. Usage is the last 30 days.`),
    list.length ? h('div', { class: 'card table-wrap', style: 'margin-top:1rem' }, h('table', {},
      h('thead', {}, h('tr', {}, ['Institute', 'Code', 'Package', 'Tier', 'Valid until', 'State', 'Sign-ins', 'Questions added', 'Papers made', 'Papers final', 'Tests this month', ''].map((t) => h('th', {}, t)))),
      h('tbody', {}, list.map((i) => h('tr', {},
        h('td', {}, h('strong', {}, i.name), i.contact ? h('div', { class: 'small muted' }, i.contact) : null),
        h('td', {}, h('code', {}, i.slug)),
        h('td', { class: 'small' }, i.licence.access_name, h('div', { class: 'muted' }, i.licence.exams.map(examName).join(', '))),
        h('td', { class: 'small' }, tierLabel(i.licence)),
        h('td', {}, i.licence.valid_until, h('div', { class: 'small muted' }, i.licence.days_left >= 0 ? `${i.licence.days_left} days left` : `ended ${-i.licence.days_left} days ago`)),
        h('td', {}, h('span', { class: 'chip ' + STATE_CLASS[i.licence.state] }, STATE_LABEL[i.licence.state]),
          i.licence.renewal_banner && i.licence.state === 'active' ? h('div', { class: 'small muted' }, 'Renewal due') : null,
          i.licence.state === 'locked' ? h('div', { class: 'small muted' }, 'Keep data until ' + i.licence.delete_after) : null),
        h('td', {}, usage(i, 'logins')), h('td', {}, usage(i, 'questions_added')),
        h('td', {}, usage(i, 'papers_generated')), h('td', {}, usage(i, 'papers_finalized')),
        h('td', { class: 'small' }, testsSummary(i.tests_month)),
        h('td', {}, h('button', { class: 'btn small', type: 'button', onclick: () => licenceDialog(i) }, 'Licence'))))))) :
      h('div', { class: 'card' }, h('p', {}, 'No institutes yet. Create the first one.')),
    deskCard(),
    libraryCard(ostate.library)));
}

// The PYQ desk: the owner's own workspace with every upload and review tool institutes have (many past papers at
// once, AI diagram crops, Save clean). What is approved there is published into the shared PYQ library below.
function deskCard() {
  const info = h('p', { class: 'muted' }, 'Loading\u2026');
  const open = h('button', { class: 'btn primary', type: 'button', onclick: async () => {
    const tab = window.open('', '_blank');
    try {
      const res = await api('POST', '/api/owner/pyq-desk', {});
      const url = new URL(res.url, location.href).href;
      if (tab) tab.location.href = url; else location.href = url;
    } catch (e) { if (tab) tab.close(); toast(e.message, true); }
  } }, 'Open the PYQ desk');
  api('GET', '/api/owner/pyq-desk').then((st) => {
    info.textContent = st.exists
      ? `${st.waiting} approved question${st.waiting === 1 ? '' : 's'} waiting to be published, ${st.uploads} upload${st.uploads === 1 ? '' : 's'} on the desk.`
      : 'Opens a workspace with the full upload and review screens. Upload many past papers at once, review them, then publish them to the library.';
  }).catch(() => { info.textContent = ''; });
  return h('div', { class: 'card', style: 'margin-top:1.5rem' },
    h('div', { class: 'row spread' }, h('h2', {}, 'PYQ desk'), open), info,
    h('p', { class: 'hint' }, 'It opens in a new tab, signed in for you. Only questions you approve there and publish reach institutes.'));
}

// The shared PYQ library: what it holds, adding questions (one at a time or a CSV/JSON file), and deleting.
const SUBJECTS = [['physics', 'Physics'], ['chemistry', 'Chemistry'], ['mathematics', 'Mathematics'], ['biology', 'Biology']];
const libState = { filters: { subject: '', exam: '', q: '', year: '' }, picked: new Set() };

function libraryCard(lib) {
  const exams = ostate.exams.map((e) => e.code || e);
  const counts = lib && lib.exists
    ? [h('p', { class: 'muted' }, `${lib.questions} questions (${lib.paragraphs} paragraphs)` +
        (lib.loaded_at ? `, last changed ${new Date(lib.loaded_at * 1000).toLocaleDateString()}` : '') +
        '. Institutes see the questions of their exams; a question can count for several exams.'),
      h('div', { class: 'table-wrap' }, h('table', {}, h('thead', {}, h('tr', {}, ['Subject'].concat(exams).map((t) => h('th', {}, t)))),
        h('tbody', {}, Object.entries(lib.by_subject).map(([subj, row]) => h('tr', {}, h('td', {}, subj),
          exams.map((e) => h('td', {}, row[e] || 0)))))))]
    : [h('p', { class: 'muted' }, 'Empty. Add past-year questions one by one, or upload a past paper PDF, an export zip, or a CSV or JSON file.')];
  const listBox = h('div');
  const card = h('div', { class: 'card', style: 'margin-top:1.5rem' },
    h('div', { class: 'row spread' }, h('h2', {}, 'PYQ library'),
      h('div', { class: 'row' },
        h('button', { class: 'btn primary', type: 'button', onclick: () => libAddDialog() }, 'Add a question'),
        h('button', { class: 'btn', type: 'button', onclick: () => libUploadDialog() }, 'Upload a file'))),
    counts, h('div', { id: 'pyq-jobs' }), listBox);
  libraryList(listBox);
  setTimeout(pollJobs, 0);
  return card;
}

async function reloadLibrary() {
  ostate.library = await api('GET', '/api/owner/library');
  viewList();
}

function libExamPicker(selected) {
  const boxes = ostate.exams.map((e) => {
    const box = h('input', { type: 'checkbox', value: e.code });
    box.checked = (selected || []).includes(e.code);
    return { code: e.code, box, el: h('label', { class: 'row', style: 'gap:.35rem' }, box, e.name) };
  });
  return { el: h('div', { class: 'row' }, boxes.map((b) => b.el)), value: () => boxes.filter((b) => b.box.checked).map((b) => b.code) };
}

function readAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(r.result);
    r.onerror = () => reject(new Error('The picture could not be read.'));
    r.readAsDataURL(file);
  });
}

function libAddDialog() {
  const subject = h('select', {}, SUBJECTS.map(([v, l]) => h('option', { value: v }, l)));
  const exams = libExamPicker(['JEE_MAIN']);
  const topic = h('select', {});
  async function fillTopics() {
    const res = await api('GET', '/api/owner/library/topics?subject=' + subject.value).catch(() => ({ topics: [] }));
    let chapter = null;
    const opts = [h('option', { value: '' }, 'Match from the question text')];
    let group = null;
    res.topics.forEach((t) => {
      if (t.chapter !== chapter) { chapter = t.chapter; group = h('optgroup', { label: t.chapter }); opts.push(group); }
      group.append(h('option', { value: t.key }, t.name));
    });
    topic.replaceChildren(...opts);
  }
  subject.addEventListener('change', fillTopics);
  fillTopics();
  const qtype = h('select', {}, Object.entries(QTYPE).filter(([k]) => k !== 'subjective' && k !== 'assertion_reason').map(([k, l]) => h('option', { value: k }, l)));
  const diff = h('select', {}, Object.entries(LEVEL).map(([k, l]) => h('option', { value: k }, l)));
  diff.value = '2';
  const text = h('textarea', { required: true, style: 'min-height:7rem', placeholder: 'The question. LaTeX between $...$ works.' });
  const opt = 'ABCD'.split('').map((l) => h('input', { type: 'text', placeholder: 'Option ' + l }));
  const optBox = h('div', { class: 'grid2' }, opt.map((o, i) => field('Option ' + 'ABCD'[i], o)));
  const left = h('textarea', { placeholder: 'Column I, one row per line' });
  const right = h('textarea', { placeholder: 'Column II, one row per line' });
  const matrixBox = h('div', { class: 'grid2', hidden: true }, field('Column I', left), field('Column II', right));
  const answer = h('input', { type: 'text', required: true });
  const answerHint = h('div', { class: 'hint' });
  const solution = h('textarea', { placeholder: 'Optional' });
  const year = h('input', { type: 'number', min: 1978, max: 2100, value: String(new Date().getFullYear()) });
  const shift = h('input', { type: 'text', placeholder: 'e.g. 27 Jan shift 1' });
  const ref = h('input', { type: 'text', placeholder: 'e.g. JEE Main 2025, 22 Jan, shift 1' });
  const pic = h('input', { type: 'file', accept: 'image/*' });
  const whole = h('input', { type: 'checkbox' });
  const err = h('div', { class: 'error', role: 'alert' });
  const syncType = () => {
    const t = qtype.value;
    optBox.hidden = NO_OPTIONS.includes(t);
    matrixBox.hidden = t !== 'matrix';
    answerHint.textContent = t === 'mcq_single' ? 'One letter, e.g. B' : t === 'mcq_multi' ? 'Letters, e.g. A,C'
      : t === 'matrix' ? MATRIX_HINT : t === 'assertion_reason' ? 'One letter, A to D' : 'The number, e.g. 12 or 2.5';
  };
  qtype.addEventListener('change', syncType);
  syncType();
  const addBtn = h('button', { class: 'btn primary', type: 'submit' }, 'Add to library');
  const dlg = openDialog('Add a PYQ', h('form', { onsubmit: async (ev) => {
    ev.preventDefault();
    err.textContent = '';
    addBtn.disabled = true;
    try {
      const body = { subject: subject.value, exams: exams.value().join(','), topic: topic.value, qtype: qtype.value,
        difficulty: Number(diff.value), text: text.value, answer: answer.value, solution: solution.value,
        year: year.value, shift: shift.value, source_ref: ref.value, figure_whole: whole.checked };
      if (!NO_OPTIONS.includes(qtype.value)) opt.forEach((o, i) => { body['opt_' + 'abcd'[i]] = o.value; });
      if (qtype.value === 'matrix') { body.left = splitLines(left.value); body.right = splitLines(right.value); }
      if (pic.files[0]) body.figure_data = await readAsDataUrl(await shrinkFigure(pic.files[0]));
      const res = await api('POST', '/api/owner/library/questions', body);
      toast(res.result === 'added' ? 'Added to the PYQ library.' : 'Already in the library: its exam list was widened.');
      text.value = ''; answer.value = ''; solution.value = ''; opt.forEach((o) => { o.value = ''; }); pic.value = ''; whole.checked = false;
      left.value = ''; right.value = '';
      text.focus();
      dlg.dataset.changed = '1';
    } catch (e) { err.textContent = e.message; }
    addBtn.disabled = false;
  } },
  h('p', { class: 'small muted' }, 'The form stays open after each question, so you can add a whole paper in a row.'),
  h('div', { class: 'grid2' }, field('Subject', subject), field('Topic', topic)),
  field('Exams it was asked in', exams.el),
  h('div', { class: 'grid2' }, field('Type', qtype), field('Difficulty', diff)),
  field('Question', text), optBox, matrixBox,
  h('div', { class: 'grid2' }, field('Answer', answer), field('Year', year)), answerHint,
  field('Solution', solution),
  h('div', { class: 'grid2' }, field('Sitting', shift), field('Paper', ref)),
  field('Diagram (optional)', pic), h('label', { class: 'row', style: 'gap:.4rem' }, whole, 'This picture is the whole question as printed (show it alone, full width)'),
  err, addBtn));
  dlg.addEventListener('close', () => { if (dlg.dataset.changed) reloadLibrary(); });
}

function libUploadDialog() {
  const file = h('input', { type: 'file', accept: '.pdf,.zip,.csv,.json,application/pdf,application/zip,text/csv,application/json', required: true });
  const subject = h('select', {}, h('option', { value: '' }, 'Find it in the file (a full paper is split by subject)'), SUBJECTS.map(([v, l]) => h('option', { value: v }, l)));
  const exams = libExamPicker([]);
  const year = h('input', { type: 'number', min: 1978, max: 2100 });
  const shift = h('input', { type: 'text', placeholder: 'e.g. 27 Jan shift 1' });
  const ref = h('input', { type: 'text', placeholder: 'e.g. JEE Main 2025, 22 Jan, shift 1' });
  const err = h('div', { class: 'error', role: 'alert' });
  const out = h('div');
  const go = h('button', { class: 'btn primary', type: 'submit' }, 'Upload');
  const dlg = openDialog('Upload PYQs', h('form', { onsubmit: async (ev) => {
    ev.preventDefault();
    err.textContent = ''; put(out);
    const f = file.files[0];
    if (!f) { err.textContent = 'Choose a file.'; return; }
    const kind = (f.name.split('.').pop() || '').toLowerCase();
    if (kind === 'pdf' && !exams.value().length) { err.textContent = 'Tick the exam this paper is from.'; return; }
    go.disabled = true; go.textContent = 'Uploading…';
    try {
      if (kind === 'pdf' || kind === 'zip') {
        const qs = new URLSearchParams({ exams: exams.value().join(','), year: year.value, ref: ref.value, shift: shift.value,
          subject: subject.value, filename: f.name });
        const res = await uploadFile(`/api/owner/library/${kind}?${qs}`, f);
        if (kind === 'pdf') {
          put(out, h('p', { class: 'banner' }, 'Uploaded. We are reading the paper now; it takes a few minutes. '
            + 'You can close this window: progress shows under "Papers being read" on this page.'));
          dlg.dataset.changed = '1';
          pollJobs();
        } else {
          put(out, h('p', { class: 'banner' }, `Added ${res.added}, already there ${res.duplicates}, refused ${res.errors.length}.`),
            res.errors.length ? h('ul', { class: 'small' }, res.errors.slice(0, 50).map((e) => h('li', {}, `Question ${e.row}: ${e.error}`))) : null);
          dlg.dataset.changed = '1';
        }
      } else {
        const res = await api('POST', '/api/owner/library/upload', { filename: f.name, text: await f.text(), subject: subject.value,
          exams: exams.value(), year: year.value, shift: shift.value, source_ref: ref.value });
        put(out, h('p', { class: 'banner' }, `Added ${res.added}, already there ${res.duplicates}, refused ${res.errors.length}.`),
          res.errors.length ? h('ul', { class: 'small' }, res.errors.slice(0, 50).map((e) => h('li', {}, `Row ${e.row}: ${e.error}`))) : null);
        dlg.dataset.changed = '1';
      }
    } catch (e) { err.textContent = e.message; }
    go.disabled = false; go.textContent = 'Upload';
  } },
  h('ul', { class: 'small muted' },
    h('li', {}, h('strong', {}, 'PDF: '), 'an official past paper, ideally the one with answer keys. We read it and take the diagrams from the paper. '
      + 'Questions missing an answer or a diagram are listed for you to add by hand.'),
    h('li', {}, h('strong', {}, 'Zip: '), 'the file a bank\'s "Export questions" gives, with its diagrams.'),
    h('li', {}, h('strong', {}, 'CSV or JSON: '), 'columns type, difficulty, question, option_a to option_d, answer, solution, topic.')),
  field('File', file),
  field('Exams', exams.el, 'Needed for a PDF. For a zip, leave empty to keep each bank\'s own exam.'),
  h('div', { class: 'grid2' }, field('Subject', subject), field('Year', year)),
  h('div', { class: 'grid2' }, field('Sitting', shift), field('Paper', ref)),
  err, out, go));
  dlg.addEventListener('close', () => { if (dlg.dataset.changed) reloadLibrary(); });
}

// PDFs being read in the background, newest first. The box refreshes itself while one is running.
const JOB_LABEL = { running: 'Reading', done: 'Done', failed: 'Stopped with an error', stopped: 'Stopped' };
let jobTimer = null;
async function pollJobs() {
  clearTimeout(jobTimer);
  const box = document.getElementById('pyq-jobs');
  let res;
  try { res = await api('GET', '/api/owner/library/jobs'); } catch (e) { return; }
  if (box) paintJobs(box, res.jobs);
  const running = res.jobs.some((j) => j.status === 'running');
  if (running) jobTimer = setTimeout(pollJobs, 5000);
  else if (ostate.jobsRunning) { ostate.jobsRunning = false; reloadLibrary(); return; }
  ostate.jobsRunning = running;
}

function paintJobs(box, jobs) {
  if (!jobs.length) { put(box); return; }
  put(box, h('h3', { style: 'margin-top:1.2rem' }, 'Papers being read'),
    jobs.slice(0, 5).map((j) => h('details', { class: 'card', style: 'margin-top:.5rem', open: j.status === 'running' },
      h('summary', {}, h('strong', {}, j.name), ' ', h('span', { class: 'chip ' + (j.status === 'done' ? 'fresh' : j.status === 'running' ? '' : 'warn') }, JOB_LABEL[j.status] || j.status),
        h('span', { class: 'small muted' }, ` ${j.added} added, ${j.duplicates} already there, ${j.left.length} to add by hand`)),
      h('div', { class: 'small', style: 'margin-top:.5rem' }, (j.log || []).slice(-6).map((l) => h('div', { class: 'muted' }, l))),
      j.left.length ? h('div', { class: 'small', style: 'margin-top:.5rem' }, h('strong', {}, 'Add these by hand ("Add a question"):'),
        h('ul', {}, j.left.slice(0, 80).map((l) => h('li', {}, l)))) : null)));
}

function libraryList(box) {
  const f = libState.filters;
  const picked = libState.picked;
  const list = h('div');
  const count = h('span', { class: 'muted small' });
  const info = h('span', { class: 'small muted' });
  const more = h('button', { class: 'btn', type: 'button', hidden: true }, 'Show more');
  const delBtn = h('button', { class: 'btn small danger', type: 'button', onclick: () => delSelected() }, 'Delete selected');
  const boxes = new Map();
  let offset = 0;
  let asked = 0;
  const paint = () => {
    info.textContent = picked.size ? `${picked.size} selected` : 'None selected';
    delBtn.disabled = !picked.size;
    delBtn.textContent = picked.size ? `Delete ${picked.size} selected` : 'Delete selected';
    boxes.forEach((b, id) => { b.checked = picked.has(id); });
  };
  const qs = (extra) => {
    const p = new URLSearchParams(extra);
    Object.entries(f).forEach(([k, v]) => { if (v) p.set(k, v); });
    return p.toString();
  };
  async function load(reset) {
    const mine = ++asked;
    let res;
    try { res = await api('GET', '/api/owner/library/questions?' + qs({ limit: 30, offset: reset ? 0 : offset })); } catch (e) { toast(e.message, true); return; }
    if (mine !== asked) return;
    if (reset) { offset = 0; list.replaceChildren(); boxes.clear(); }
    res.questions.forEach((q) => list.append(libQuestion(q)));
    offset += res.questions.length;
    more.hidden = offset >= res.total;
    count.textContent = `${res.total} question${res.total === 1 ? '' : 's'}`;
    if (!res.total) list.replaceChildren(h('p', { class: 'muted' }, 'No questions match.'));
    paint();
  }
  function libQuestion(q) {
    const pick = h('input', { type: 'checkbox', class: 'q-pick', 'aria-label': 'Select this question' });
    boxes.set(q.id, pick);
    pick.checked = picked.has(q.id);
    pick.addEventListener('change', () => { if (pick.checked) picked.add(q.id); else picked.delete(q.id); paint(); });
    const letters = new Set(String(q.answer || '').split(','));
    const answer = NO_OPTIONS.includes(q.qtype) ? h('div', { class: 'small' }, 'Answer: ' + (q.answer || '(none)'))
      : h('ul', { class: 'opts' }, q.options.map((o, i) => h('li', { class: letters.has('ABCD'[i]) ? 'correct' : '' },
        h('span', { class: 'opt-key' }, 'ABCD'[i] + '.'), mathText(o, 'span'))));
    const body = q.figure_url && q.figure_whole ? [wholeQuestionImg(q.figure_url, q.text)]
      : [q.passage_text ? h('div', { class: 'small muted' }, 'Paragraph: ' + q.passage_text.slice(0, 160) + (q.passage_text.length > 160 ? '…' : '')) : null,
        mathText(q.text, 'div', 'q-text'), q.qtype === 'matrix' ? matrixNode(q.left, q.right) : null,
        q.figure_url ? figureImg(q.figure_url, 60, 'Figure for this question') : null];
    return h('article', { class: 'q lib-q' }, pick, h('div', {},
      h('div', { class: 'q-meta' }, h('span', { class: 'chip' }, q.subject), h('span', { class: 'chip' }, q.topic),
        h('span', { class: 'chip' }, QTYPE[q.qtype] || q.qtype), h('span', { class: 'chip' }, LEVEL[q.difficulty]),
        q.exams.map((e) => h('span', { class: 'chip fresh' }, e)),
        q.year ? h('span', { class: 'chip' }, String(q.year)) : null,
        q.source_ref || q.shift ? h('span', { class: 'small muted' }, [q.source_ref, q.shift].filter(Boolean).join(', ')) : null),
      body, answer));
  }
  async function selectAll() {
    try {
      const res = await api('GET', '/api/owner/library/questions?' + qs({ ids_only: 1 }));
      res.ids.forEach((id) => picked.add(id));
      paint();
      toast(`${res.ids.length} selected.`);
    } catch (e) { toast(e.message, true); }
  }
  async function delSelected() {
    const n = picked.size;
    if (!n || !confirm(`Delete ${n} question${n === 1 ? '' : 's'} from the PYQ library? Questions already in an institute's paper are kept. This cannot be undone.`)) return;
    try {
      const res = await api('POST', '/api/owner/library/delete', { ids: [...picked] });
      picked.clear();
      toast(`${res.deleted} deleted.` + (res.kept.length ? ` ${res.kept.length} kept because institute papers use them.` : ''));
      reloadLibrary();
    } catch (e) { toast(e.message, true); }
  }
  more.onclick = () => load(false);
  let timer;
  const search = h('input', { type: 'search', placeholder: 'Search text or paper', value: f.q, 'aria-label': 'Search',
    oninput: (e) => { clearTimeout(timer); timer = setTimeout(() => { f.q = e.target.value.trim(); load(true); }, 250); } });
  const selectOf = (key, options, label) => {
    const el = h('select', { 'aria-label': label, onchange: (e) => { f[key] = e.target.value; load(true); } }, options.map(([v, l]) => h('option', { value: v }, l)));
    el.value = f[key];
    return el;
  };
  const yearIn = h('input', { type: 'number', min: 1978, max: 2100, placeholder: 'Year', value: f.year, style: 'width:6rem', 'aria-label': 'Year',
    onchange: (e) => { f.year = e.target.value; load(true); } });
  put(box,
    h('h3', { style: 'margin-top:1.2rem' }, 'Questions'),
    h('div', { class: 'row', style: 'margin:.6rem 0' },
      selectOf('subject', [['', 'All subjects']].concat(SUBJECTS), 'Subject'),
      selectOf('exam', [['', 'All exams']].concat(ostate.exams.map((e) => [e.code, e.name])), 'Exam'),
      yearIn, h('div', { class: 'grow' }, search), count),
    h('div', { class: 'row select-bar' },
      h('button', { class: 'btn small', type: 'button', onclick: selectAll, title: 'Every question the filters show' }, 'Select all'),
      h('button', { class: 'btn small', type: 'button', onclick: () => { picked.clear(); paint(); } }, 'Select none'),
      info, h('span', { class: 'grow' }), delBtn),
    list, h('div', { style: 'margin-top:1rem' }, more));
  load(true);
}

async function render() {
  if (!ostate.owner) return viewLogin();
  try { await load(); } catch (e) {
    if (e.status === 401) { ostate.owner = null; return viewLogin(); }
    mount(shell(h('div', { class: 'card' }, h('p', {}, e.message))));
  }
}

(async function boot() {
  try {
    const me = await api('GET', '/api/owner/me');
    ostate.owner = me.owner;
    ostate.exams = me.exams;
    ostate.access = me.access || [];
    ostate.features = me.features || [];
    ostate.tiers = me.tiers || [];
  } catch (e) { /* show sign-in */ }
  render();
})();
