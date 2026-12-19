'use strict';
// Admin screens for online tests (cbt.py): students, making a test from a complete exam, and the results with
// analysis (summary, spread of scores, subjects, topics, difficulty, each question), the rank list and each
// student's own report. The head admin sees every test; an exam admin sees the tests of their exams.
// Uses the helpers of app.js (api, h, put, shell, adminCall, attempt, openDialog, field, chip, toast).

const TEST_STATE = { upcoming: ['Coming up', 'set_aside'], open: ['Running now', 'warn'], closed: ['Over', 'final'] };
const RESULT_WORD = { correct: 'Correct', partial: 'Partly', wrong: 'Wrong', blank: 'Not answered', extra: 'Extra', nokey: 'No key' };
const studentPage = () => location.origin + '/test';

function istInput(ts) {  // epoch seconds -> the value of a datetime-local box, in India time
  const d = new Date((ts + 5.5 * 3600) * 1000);
  return d.toISOString().slice(0, 16);
}
function istText(ts) {
  return new Date(ts * 1000).toLocaleString('en-IN', { day: 'numeric', month: 'short', year: 'numeric', hour: 'numeric', minute: '2-digit', timeZone: 'Asia/Kolkata' });
}
function minutes(sec) { return Math.round((sec || 0) / 60) + ' min'; }
function pct(v) { return v == null ? '—' : v + '%'; }

function downloadText(name, text, type) {
  const url = URL.createObjectURL(new Blob(['﻿' + text], { type: type || 'text/csv' }));
  const a = h('a', { href: url, download: name });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

function csvCell(v) { const s = String(v == null ? '' : v); return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s; }

/* ---------------- students ---------------- */

async function adminStudents(d, body) {
  const chosen = d.extra && /^\d+$/.test(d.extra) ? d.extra : '';  // #/admin/batches/<batch id>
  const res = await api('GET', '/api/admin/students' + (chosen ? '?batch=' + chosen : ''));
  const editable = res.batches.filter((b) => b.can_edit && (!d.fixed || String(b.id) === chosen));
  const pick = h('select', { onchange: () => { location.hash = '#/admin/batches/' + (pick.value || 'students'); } },
    h('option', { value: '' }, 'All batches'),
    res.batches.map((b) => h('option', { value: b.id, selected: String(b.id) === chosen }, `${b.name} (${b.students})`)));
  const addBatch = h('select', { required: true }, editable.map((b) => h('option', { value: b.id, selected: String(b.id) === chosen }, b.name)));
  const lines = h('textarea', { rows: 8, required: true, placeholder: 'R1001, Asha Rao, 21-04-2008\nR1002, Ben Thomas, 03-11-2007\nR1003, Chitra N, 17-01-2008, her-own-pass' });
  const search = h('input', { type: 'search', placeholder: 'Find a roll number or name' });
  const tbody = h('tbody');
  function paint() {
    const q = search.value.trim().toLowerCase();
    const rows = res.students.filter((s) => !q || s.roll.toLowerCase().includes(q) || s.name.toLowerCase().includes(q));
    put(tbody, rows.slice(0, 500).map((s) => h('tr', {},
      h('td', {}, h('strong', {}, s.roll)), h('td', {}, s.name), d.fixed ? null : h('td', {}, s.batch),
      h('td', {}, s.dob ? dobText(s.dob) : chip('Not set', 'warn')),
      h('td', {}, s.paused ? chip('Paused', 'warn') : chip('Active', 'final')),
      h('td', { class: 'row' },
        h('a', { class: 'btn small primary', href: '#/admin/student/' + s.id }, 'View profile'),
        h('button', { class: 'btn small', type: 'button', onclick: async () => {
          if (!confirm(`Make a new password for ${s.name} (${s.roll})? The old one stops working.`)) return;
          const r = await attempt(() => api('POST', `/api/admin/students/${s.id}/password`));
          if (r) passwordsDialog([{ roll: r.roll, name: s.name, password: r.password }]);
        } }, 'New password'),
        h('button', { class: 'btn small', type: 'button', onclick: () => dobDialog(s) }, s.dob ? 'Change birth date' : 'Add birth date'),
        h('button', { class: 'btn small', type: 'button', onclick: () => adminCall(() => api('PUT', '/api/admin/students/' + s.id, { paused: !s.paused }), s.paused ? 'Student turned back on.' : 'Student paused: they cannot sign in.') }, s.paused ? 'Turn on' : 'Pause'),
        h('button', { class: 'btn small danger', type: 'button', onclick: () => confirm(`Remove ${s.name} (${s.roll})?`) && adminCall(() => api('DELETE', '/api/admin/students/' + s.id), 'Student removed.') }, 'Remove')))));
    if (rows.length > 500) tbody.append(h('tr', {}, h('td', { colspan: d.fixed ? 5 : 6, class: 'muted' }, `Showing 500 of ${rows.length}. Search to find the rest.`)));
  }
  search.addEventListener('input', paint);
  paint();
  const heads = d.fixed ? ['Roll number', 'Name', 'Date of birth', '', ''] : ['Roll number', 'Name', 'Batch', 'Date of birth', '', ''];
  const noDob = res.students.filter((s) => !s.dob).length;
  // Adding students folds away; it opens by itself while the batch has nobody yet.
  const adder = h('details', { class: 'card add-fold', style: 'margin-top:1rem', open: res.students.length && !state.openAdd ? null : '' },
    h('summary', {}, icon('plus'), h('span', {}, 'Add students'), h('span', { class: 'small muted' }, ' paste roll numbers and names')));
  body.append(
    h('div', { class: 'card stack' },
      h('div', { class: 'row spread' }, h('h2', { style: 'margin:0' }, d.fixed ? 'Students' : 'All students'),
        h('span', { class: 'small muted' }, `${res.students.length} student${res.students.length === 1 ? '' : 's'}`)),
      h('p', { class: 'muted small', style: 'margin:0' }, 'Students sign in at ', h('a', { href: studentPage(), target: '_blank' }, studentPage()),
        ' with their roll number, password and date of birth, and see the online tests of their batch.'),
      signInCard(res, chosen, editable, noDob),
      d.fixed ? field('Search', search) : h('div', { class: 'grid2' }, field('Batch', pick), field('Search', search)),
      res.students.length ? h('div', { class: 'table-wrap' }, h('table', {},
        h('thead', {}, h('tr', {}, heads.map((x) => h('th', {}, x)))), tbody))
        : h('p', { class: 'empty' }, 'No students here yet.')),
    editable.length ? adder : null);
  state.openAdd = false;
  if (editable.length) adder.append(h('form', { class: 'stack', style: 'margin-top:1rem', onsubmit: async (ev) => {
      ev.preventDefault();
      const r = await attempt(() => api('POST', '/api/admin/students', { batch_id: Number(addBatch.value), text: lines.value }));
      if (r) { passwordsDialog(r.added, () => reloadAdmin()); }
    } },
    d.fixed ? null : field('Batch', addBatch),
    field('Students, one per line', lines, 'Roll number, name, then date of birth (day-month-year). Add a password at the end only to choose one; otherwise '
      + (res.default_password ? 'they get the default password.' : 'one is made for each student.') + ' You can paste columns straight from a spreadsheet.'),
    h('button', { class: 'btn primary', type: 'submit' }, 'Add students')));
}

function dobText(iso) {
  const [y, m, dd] = iso.split('-').map(Number);
  return new Date(Date.UTC(y, m - 1, dd)).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' });
}

function dobDialog(s) {
  const box = h('input', { type: 'date', value: s.dob || '', max: new Date().toISOString().slice(0, 10) });
  const dlg = openDialog(`Date of birth: ${s.name}`, h('form', { class: 'stack', onsubmit: async (ev) => {
    ev.preventDefault();
    if (await adminCall(() => api('PUT', '/api/admin/students/' + s.id, { dob: box.value }), box.value ? 'Date of birth saved.' : 'Date of birth removed.')) dlg.close();
  } }, field('Date of birth', box, 'The student types this when signing in, so a classmate who knows the password still can\u2019t open their profile. Leave empty to skip the check.'),
  h('button', { class: 'btn primary', type: 'submit' }, 'Save')));
}

// How students sign in: the institute's default password and the date of birth check.
function signInCard(res, chosen, editable, noDob) {
  const box = h('details', { class: 'signin-card' }, h('summary', {}, icon('lock'), h('span', {}, 'How students sign in'),
    chip(res.default_password ? 'Default password on' : 'No default password', res.default_password ? 'final' : ''),
    noDob ? chip(`${noDob} without a birth date`, 'warn') : chip('Birth date check on for all', 'final')));
  const pw = h('input', { type: 'text', minlength: 6, autocomplete: 'off', placeholder: 'At least 6 characters' });
  const inner = h('div', { class: 'stack', style: 'margin-top:.8rem' },
    h('p', { class: 'small muted', style: 'margin:0' }, 'Students sign in with their roll number, a password and their date of birth. '
      + 'The password can be one shared default; the date of birth keeps each profile private.'));
  if (res.can_set_default) inner.append(h('form', { class: 'row', style: 'flex-wrap:wrap;align-items:flex-end', onsubmit: async (ev) => {
      ev.preventDefault();
      if (await adminCall(() => api('PUT', '/api/admin/students/default-password', { password: pw.value }), 'Default password saved. Note it down: it can\u2019t be shown again.')) pw.value = '';
    } },
    field(res.default_password ? 'Change the default password' : 'Set a default password', pw, 'New students get this unless you give them their own, and choose their own password at their first sign-in. Kept only as a code, so note it down.'),
    h('button', { class: 'btn primary', type: 'submit' }, 'Save'),
    res.default_password ? h('button', { class: 'btn', type: 'button', onclick: () => confirm('Stop using a default password? New students will get a password made for each.')
      && adminCall(() => api('PUT', '/api/admin/students/default-password', { password: '' }), 'Default password turned off.') }, 'Turn off') : null));
  else inner.append(h('p', { class: 'small' }, res.default_password ? 'Your institute admin has set a default password for new students.' : 'Your institute admin can set a default password for new students.'));
  const batch = editable.find((b) => String(b.id) === String(chosen));
  if (batch && res.default_password) inner.append(h('button', { class: 'btn', type: 'button', onclick: () =>
    confirm(`Give everyone in ${batch.name} the default password? Their current passwords stop working.`)
    && adminCall(() => api('POST', `/api/admin/batches/${batch.id}/default-password`), `Everyone in ${batch.name} now has the default password.`) },
    `Give ${batch.name} the default password`));
  box.append(inner);
  return box;
}

function passwordsDialog(rows, onClose) {
  const dlg = openDialog('Passwords', h('div', { class: 'stack' },
    h('div', { class: 'banner' }, 'These passwords show only now. Download them or copy them before you close this.'),
    h('div', { class: 'table-wrap' }, h('table', {}, h('thead', {}, h('tr', {}, h('th', {}, 'Roll number'), h('th', {}, 'Name'), h('th', {}, 'Password'))),
      h('tbody', {}, rows.map((r) => h('tr', {}, h('td', {}, r.roll), h('td', {}, r.name), h('td', {}, r.password ? h('code', {}, r.password) : h('span', { class: 'muted' }, 'Default password'))))))),
    h('div', { class: 'row' },
      h('button', { class: 'btn primary', type: 'button', onclick: () => downloadText('student-passwords.csv',
        ['Roll number,Name,Password,Sign in at', ...rows.map((r) => [r.roll, r.name, r.password || 'Default password', studentPage()].map(csvCell).join(','))].join('\n')) }, 'Download as a sheet'))));
  if (onClose) dlg.addEventListener('close', onClose);
}

/* ---------------- making a test ---------------- */

function testForm(d, values, onSave) {
  const start = values.starts_at ? istInput(values.starts_at) : '';
  const f = {
    name: h('input', { type: 'text', required: true, maxlength: 120, value: values.name || '' }),
    start: h('input', { type: 'datetime-local', required: true, value: start }),
    duration: h('input', { type: 'number', min: 5, max: 600, required: true, value: values.duration_min || 180 }),
    entry: h('input', { type: 'number', min: 0, max: 120, required: true, value: values.entry_min == null ? 15 : values.entry_min }),
    shuffle: h('input', { type: 'checkbox', class: 'switch', checked: values.shuffle !== false }),
    key: h('input', { type: 'checkbox', class: 'switch', checked: values.show_key !== false }),
  };
  const chosen = new Set(values.batch_ids || []);
  const batches = d.batches.map((b) => {
    const box = h('input', { type: 'checkbox', checked: chosen.has(b.id), onchange: () => { if (box.checked) chosen.add(b.id); else chosen.delete(b.id); } });
    return h('label', { class: 'chip-check' }, box, ' ', b.name);
  });
  return h('form', { class: 'stack', onsubmit: (ev) => {
    ev.preventDefault();
    if (!chosen.size) { toast('Choose at least one batch.', true); return; }
    onSave({ name: f.name.value, starts_at: f.start.value, duration_min: Number(f.duration.value), entry_min: Number(f.entry.value),
      shuffle: f.shuffle.checked, show_key: f.key.checked, batch_ids: [...chosen] });
  } },
  field('Name', f.name),
  h('div', { class: 'grid2' }, field('Starts (India time)', f.start), field('Duration in minutes', f.duration)),
  field('Late entry in minutes', f.entry, 'How long after the start a student can still begin. Everyone ends at the same time.'),
  field('Batches', h('div', { class: 'row', style: 'flex-wrap:wrap' }, batches), 'Students of these batches see the test.'),
  h('label', { class: 'row' }, f.shuffle, ' Shuffle the questions for each student (inside each section; paragraphs stay together)'),
  h('label', { class: 'row' }, f.key, ' Show students the answers and solutions after the test ends'),
  h('button', { class: 'btn primary', type: 'submit' }, values.id ? 'Save' : 'Make the online test'));
}

function makeTestDialog(d, e) {
  const hrs = /(\d+(?:\.\d+)?)\s*h/i.exec(e.duration || '');
  const mins = /(\d+)\s*m/i.exec(e.duration || '');
  const duration = hrs ? Math.round(Number(hrs[1]) * 60) + (mins ? Number(mins[1]) : 0) : mins ? Number(mins[1]) : 180;
  const dayStart = Math.floor(new Date(e.exam_date + 'T10:00:00+05:30').getTime() / 1000);
  const dlg = openDialog('Make an online test', h('div', {},
    h('p', { class: 'muted small' }, 'The questions of the full paper are copied into the test. Descriptive questions are left out. '
      + 'The answer key stays on the server: students see it only after the test ends.'),
    testForm(d, { name: e.name, starts_at: dayStart, duration_min: duration, batch_ids: e.batch_ids }, async (v) => {
      const r = await attempt(() => api('POST', `/api/admin/exams/${e.id}/cbt`, v));
      if (!r) return;
      dlg.close();
      (r.notes || []).forEach((n) => toast(n, true));
      toast(`Online test made with ${r.questions} questions.`);
      location.hash = '#/admin/tests/' + r.id;
    })));
}

/* ---------------- the tests and their results ---------------- */

async function adminTests(d, body) {
  if (d.extra) return adminTestResults(d, body, Number(d.extra));
  const res = await api('GET', '/api/admin/cbt');
  body.append(
    h('div', { class: 'card stack', style: 'margin-bottom:1rem' },
      h('p', { class: 'muted', style: 'margin:0' }, 'To make an online test, open an exam whose subjects are all in and press ',
        h('strong', {}, 'Make an online test'), '. Students sign in at ', h('a', { href: studentPage(), target: '_blank' }, studentPage()),
        '. Add them under ', h('a', { href: '#/admin/batches' }, 'Batches'), '.')),
    res.tests.length ? h('div', { class: 'stack' }, res.tests.map((t) => {
      const [label, cls] = TEST_STATE[t.state];
      return h('a', { class: 'card exam-card', href: '#/admin/tests/' + t.id },
        h('div', { class: 'row spread' },
          h('div', {}, h('h2', {}, t.name), h('div', { class: 'small muted' },
            `${istText(t.starts_at)}, ${t.duration_min} min · ${t.batches.join(', ')} · ${t.questions} questions, ${t.max_marks} marks`)),
          h('div', { class: 'row' }, chip(label, cls), chip(`${t.submitted} of ${t.students} done`))));
    })) : h('div', { class: 'card empty' }, 'No online tests yet.'));
}

let resultsTimer = null;
window.addEventListener('hashchange', () => clearTimeout(resultsTimer));

async function adminTestResults(d, body, tid) {
  clearTimeout(resultsTimer);
  const r = await api('GET', `/api/admin/cbt/${tid}/results`);
  const t = r.test, s = r.summary;
  const [label, cls] = TEST_STATE[t.state];
  const actions = h('div', { class: 'row', style: 'flex-wrap:wrap' },
    t.can_change ? h('button', { class: 'btn small', type: 'button', onclick: () => {
      const dlg = openDialog('Change the online test', testForm(d, t, async (v) => {
        if (await attempt(() => api('PUT', '/api/admin/cbt/' + t.id, v))) { dlg.close(); toast('Saved.'); reloadAdmin(); }
      }));
    } }, 'Change') : null,
    t.can_change && t.exam_id ? h('button', { class: 'btn small', type: 'button', onclick: async () => {
      const res = await attempt(() => api('POST', `/api/admin/cbt/${t.id}/recopy`));
      if (res) { (res.notes || []).forEach((n) => toast(n, true)); toast(`Questions copied again: ${res.questions}.`); reloadAdmin(); }
    } }, 'Copy the questions again') : null,
    s.submitted ? h('a', { class: 'btn small', href: `/api/admin/cbt/${t.id}/ranklist.csv` }, 'Download the rank list') : null,
    h('button', { class: 'btn small danger', type: 'button', onclick: async () => {
      const taken = s.appeared;
      if (!confirm(taken ? `Delete this test and the results of ${taken} student${taken === 1 ? '' : 's'}? This cannot be undone.` : 'Delete this online test?')) return;
      if (await attempt(() => api('DELETE', `/api/admin/cbt/${t.id}` + (taken ? '?results=delete' : '')))) location.hash = '#/admin/tests';
    } }, 'Delete'));
  body.append(h('div', { class: 'crumbs' }, h('a', { href: '#/admin/tests' }, 'All online tests')),
    h('div', { class: 'card stack' },
      h('div', { class: 'row spread' },
        h('div', {}, h('h2', {}, t.name), h('div', { class: 'small muted' },
          `${istText(t.starts_at)} to ${istText(t.ends_at)} · late entry ${t.entry_min} min · ${t.batches.join(', ')} · `
          + `${t.questions} questions, ${t.max_marks} marks${t.exam ? ' · from the exam ' + t.exam : ''}`)),
        chip(label, cls)),
      h('div', { class: 'small' }, 'Students sign in at ', h('a', { href: studentPage(), target: '_blank' }, studentPage()), '.'),
      actions));
  if (t.state === 'open') resultsTimer = setTimeout(() => { if (location.hash === '#/admin/tests/' + tid) reloadAdmin(); }, 20000);
  const tile = (n, l) => h('div', { class: 'tile' }, h('strong', {}, String(n)), h('span', {}, l));
  body.append(h('div', { class: 'tiles', style: 'margin:1rem 0' },
    tile(s.submitted, 'Submitted'), tile(s.in_progress, 'Writing now'), tile(s.absent, 'Not started'),
    tile(s.submitted ? s.average : '—', 'Average'), tile(s.submitted ? s.median : '—', 'Middle score'),
    tile(s.submitted ? `${s.highest} / ${s.max_marks}` : '—', 'Highest')));
  if (!s.submitted) {
    body.append(h('div', { class: 'card empty' }, t.state === 'upcoming' ? 'Results show here once students submit.' : 'Nobody has submitted yet.'));
    body.append(absentCard(r));
    return;
  }
  // the spread of scores
  const most = Math.max(1, ...r.bands.map((b) => b.students));
  body.append(h('div', { class: 'card', style: 'margin-bottom:1rem' }, h('h2', {}, 'How the scores spread'),
    h('div', { class: 'cbt-bands' }, r.bands.map((b) => h('div', { class: 'cbt-band', title: `${b.from} to ${b.to}: ${b.students}` },
      h('span', { class: 'cbt-band-n' }, b.students || ''),
      h('span', { class: 'cbt-band-bar', style: `height:${Math.round(100 * b.students / most)}%` }),
      h('span', { class: 'cbt-band-l' }, Math.round(b.from))))),
    h('div', { class: 'table-wrap', style: 'margin-top:1rem' }, h('table', {},
      h('thead', {}, h('tr', {}, ['Subject', 'Out of', 'Average', 'Highest', 'Lowest'].map((x) => h('th', {}, x)))),
      h('tbody', {}, r.subjects.map((x) => h('tr', {}, h('td', {}, h('strong', {}, x.subject)), h('td', {}, x.max), h('td', {}, x.average), h('td', {}, x.highest), h('td', {}, x.lowest))))))));
  // Each subject on its own: which topics and questions the students got wrong, as bars, not tables.
  body.append(subjectCharts(r, s.submitted));
  body.append(difficultyCard(r, s.submitted));
  // the rank list
  const subjects = t.subjects;
  const find = h('input', { type: 'search', placeholder: 'Find a roll number or name' });
  const rankBody = h('tbody');
  const paintRanks = () => {
    const q = find.value.trim().toLowerCase();
    put(rankBody, r.ranklist.filter((x) => !q || x.roll.toLowerCase().includes(q) || x.name.toLowerCase().includes(q)).slice(0, 300).map((x) => h('tr', { class: 'clickable', onclick: () => studentReport(t.id, x.student_id) },
      h('td', {}, h('strong', {}, x.rank)), h('td', {}, x.roll), h('td', {}, x.name, h('div', { class: 'small muted' }, x.batch)),
      h('td', {}, h('strong', {}, x.score)), h('td', {}, x.percent + '%'), h('td', {}, x.percentile),
      subjects.map((sub) => h('td', {}, x.subjects[sub] == null ? '—' : x.subjects[sub])),
      h('td', { class: 'small' }, `${x.correct + x.partial} / ${x.wrong} / ${x.blank}`), h('td', { class: 'small' }, minutes(x.time_taken) + (x.auto ? ' (time up)' : '')))));
  };
  find.addEventListener('input', paintRanks);
  paintRanks();
  body.append(h('div', { class: 'card stack', style: 'margin-bottom:1rem' },
    h('div', { class: 'row spread' }, h('h2', {}, 'Rank list'), find),
    h('p', { class: 'small muted', style: 'margin:0' }, 'Equal scores share a rank. Tap a student for their own analysis.'),
    h('div', { class: 'table-wrap' }, h('table', { class: 'cbt-rank' },
      h('thead', {}, h('tr', {}, ['Rank', 'Roll', 'Name', 'Score', '%', 'Percentile', ...subjects, 'Right / wrong / blank', 'Time'].map((x) => h('th', {}, x)))),
      rankBody))));
  body.append(absentCard(r));
}

// One subject at a time (tabs): topics with how many students got a question of it wrong, then the questions most
// got wrong, then every question of the subject as a table for whoever wants the detail.
function subjectCharts(r, submitted) {
  const subjects = (r.subjects || []).map((x) => x.subject);
  if (!subjects.length) return null;
  const tabs = h('div', { class: 'seg cbt-subj-tabs', role: 'tablist', 'aria-label': 'Subject' });
  const panel = h('div', { class: 'cbt-subj-panel' });
  const legend = h('div', { class: 'cbt-legend', 'aria-hidden': 'true' },
    h('span', {}, h('i', { class: 'sw right' }), 'Right'), h('span', {}, h('i', { class: 'sw wrong' }), 'Wrong'),
    h('span', {}, h('i', { class: 'sw blank' }), 'Not answered'));
  const bar = (right, wrong, blank, label) => {
    const all = Math.max(1, right + wrong + blank);
    const seg = (n, cls) => (n ? h('span', { class: 'seg-' + cls, style: `flex:${n / all}` }) : null);
    return h('div', { class: 'cbt-stack', role: 'img', 'aria-label': label, title: label }, seg(right, 'right'), seg(wrong, 'wrong'), seg(blank, 'blank'));
  };
  function paint(sub) {
    tabs.querySelectorAll('button').forEach((b) => b.setAttribute('aria-selected', String(b.dataset.sub === sub)));
    const info = r.subjects.find((x) => x.subject === sub) || {};
    const topics = r.topics.filter((t) => t.subject === sub).sort((a, b) => b.students_wrong - a.students_wrong || (a.accuracy || 0) - (b.accuracy || 0));
    const qs = r.questions.filter((q) => q.subject === sub && q.has_key);
    const worst = qs.filter((q) => q.wrong).sort((a, b) => b.wrong - a.wrong || a.number - b.number).slice(0, 8);
    put(panel,
      h('p', { class: 'cbt-subj-line' }, h('strong', {}, sub), `: average ${info.average} of ${info.max}, highest ${info.highest}, lowest ${info.lowest}.`),
      h('h3', {}, 'Topics, most students wrong first'), legend,
      topics.length ? h('div', { class: 'cbt-rows' }, topics.map((t) => {
        const right = t.correct + t.partial;
        return h('div', { class: 'cbt-row' },
          h('div', { class: 'cbt-row-label' }, h('strong', {}, t.topic), h('span', { class: 'small muted' }, `${t.questions} question${t.questions === 1 ? '' : 's'}`)),
          bar(right, t.wrong, t.blank, `${t.topic}: ${right} right, ${t.wrong} wrong, ${t.blank} not answered`),
          h('div', { class: 'cbt-row-n' + (t.students_wrong * 2 >= submitted && t.students_wrong ? ' bad' : '') },
            h('strong', {}, String(t.students_wrong)), h('span', { class: 'small muted' }, ` of ${submitted} got one wrong`)));
      })) : h('p', { class: 'muted' }, 'No marked questions in this subject.'),
      h('h3', {}, 'Questions most got wrong'),
      worst.length ? h('div', { class: 'cbt-rows' }, worst.map((q) => h('div', { class: 'cbt-row' },
        h('div', { class: 'cbt-row-label' }, h('strong', {}, `Q ${q.number}`, h('span', { class: 'small muted' }, ` ${q.topic || ''}`)),
          h('span', { class: 'small muted cbt-qtext' }, q.text)),
        bar(q.correct + q.partial, q.wrong, submitted - q.attempted, `Question ${q.number}: ${q.correct + q.partial} right, ${q.wrong} wrong, ${submitted - q.attempted} not answered`),
        h('div', { class: 'cbt-row-n' + (q.wrong * 2 >= submitted ? ' bad' : '') }, h('strong', {}, String(q.wrong)),
          h('span', { class: 'small muted' }, ` of ${submitted} wrong`), q.common_wrong ? h('div', { class: 'small muted' }, `most chose ${q.common_wrong.answer}`) : null))))
        : h('p', { class: 'muted' }, 'Nobody got a question of this subject wrong.'),
      h('details', { class: 'cbt-all-q' }, h('summary', {}, `Every ${sub} question as a table`),
        h('div', { class: 'table-wrap' }, h('table', { class: 'cbt-table' },
          h('thead', {}, h('tr', {}, ['No.', 'Topic', 'Level', 'Key', 'Tried', 'Accuracy', 'Common wrong answer', 'Avg time'].map((x) => h('th', {}, x)))),
          h('tbody', {}, r.questions.filter((q) => q.subject === sub).map((q) => h('tr', {},
            h('td', { class: 'num' }, q.number), h('td', {}, q.topic || '', h('div', { class: 'small muted cbt-qtext' }, q.text)),
            h('td', {}, LEVEL[q.difficulty] || ''), h('td', {}, q.has_key ? q.answer : chip('No key', 'warn')),
            h('td', { class: 'num' }, pct(q.attempt_rate)), h('td', { class: 'num' }, h('strong', { class: q.accuracy != null && q.accuracy < 40 ? 'cbt-low' : '' }, pct(q.accuracy))),
            h('td', {}, q.common_wrong ? `${q.common_wrong.answer} (${q.common_wrong.count})` : '—'),
            h('td', { class: 'num' }, q.avg_time ? Math.round(q.avg_time) + ' s' : '—'))))))));
  }
  subjects.forEach((sub) => tabs.append(h('button', { type: 'button', class: 'seg-btn', role: 'tab', 'data-sub': sub, onclick: () => paint(sub) }, sub)));
  paint(subjects[0]);
  return h('div', { class: 'card cbt-subjects', style: 'margin-bottom:1rem' }, h('h2', {}, 'Where students went wrong'),
    h('p', { class: 'small muted' }, 'Open a subject to see which topics and questions tripped students up. A question half or more got wrong goes to the error bank once the test is over.'),
    tabs, panel);
}

// Easy, medium and hard side by side, as the same right / wrong / not answered bars.
function difficultyCard(r, submitted) {
  if (!r.difficulty.length) return null;
  const word = { easy: 'Easy', medium: 'Medium', hard: 'Hard' };
  return h('div', { class: 'card cbt-subjects', style: 'margin-bottom:1rem' }, h('h2', {}, 'By difficulty'),
    h('div', { class: 'cbt-rows' }, r.difficulty.map((g) => {
      const right = g.correct + g.partial, blank = g.questions * submitted - g.attempted;
      const all = Math.max(1, right + g.wrong + blank);
      const seg = (n, cls) => (n ? h('span', { class: 'seg-' + cls, style: `flex:${n / all}` }) : null);
      const label = `${word[g.name] || g.name}: ${right} right, ${g.wrong} wrong, ${blank} not answered`;
      return h('div', { class: 'cbt-row' },
        h('div', { class: 'cbt-row-label' }, h('strong', {}, word[g.name] || g.name), h('span', { class: 'small muted' }, `${g.questions} question${g.questions === 1 ? '' : 's'}`)),
        h('div', { class: 'cbt-stack', role: 'img', 'aria-label': label, title: label }, seg(right, 'right'), seg(g.wrong, 'wrong'), seg(blank, 'blank')),
        h('div', { class: 'cbt-row-n' }, h('strong', {}, pct(g.accuracy)), h('span', { class: 'small muted' }, ' accuracy')));
    })),
    h('p', { class: 'hint' }, 'Green is right, red is wrong, grey is not answered. Accuracy counts a partly correct answer as half.'));
}

function absentCard(r) {
  if (!r.absent.length && !r.in_progress.length) return null;
  return h('details', { class: 'card' },
    h('summary', {}, h('strong', {}, `${r.absent.length} not started`), r.in_progress.length ? `, ${r.in_progress.length} still writing` : ''),
    h('ul', { class: 'small' }, r.in_progress.map((x) => h('li', {}, `${x.roll} ${x.name} (${x.batch}): writing now`)),
      r.absent.map((x) => h('li', {}, `${x.roll} ${x.name} (${x.batch})`))));
}

async function studentReport(tid, sid) {
  const r = await attempt(() => api('GET', `/api/admin/cbt/${tid}/students/${sid}`));
  if (!r) return;
  const who = `${r.student.name} (${r.student.roll}, ${r.student.batch})`;
  if (r.status !== 'submitted') {
    openDialog(who, h('p', {}, r.status === 'absent' ? 'Did not start this test.' : `Writing now: ${r.answered} answers saved so far.`));
    return;
  }
  const c = r.counts;
  openDialog(who, h('div', { class: 'stack cbt-report' },
    h('div', { class: 'row spread' },
      h('div', { class: 'cbt-score' }, String(r.score), h('small', {}, '/ ' + r.test.max_marks)),
      h('div', {}, h('strong', {}, `Rank ${r.rank} of ${r.out_of}`), h('div', { class: 'small muted' }, `Average ${r.average} · ${minutes(r.time_taken)}${r.auto_submitted ? ', submitted when the time ended' : ''}`))),
    h('div', { class: 'small' }, `${c.correct} correct, ${c.partial} partly, ${c.wrong} wrong, ${c.blank + (c.extra || 0)} not answered.`),
    h('table', {}, h('thead', {}, h('tr', {}, ['Subject', 'Marks', 'Right', 'Wrong', 'Blank'].map((x) => h('th', {}, x)))),
      h('tbody', {}, r.subjects.map((x) => h('tr', {}, h('td', {}, x.subject), h('td', {}, `${x.score} / ${x.max}`), h('td', {}, x.correct + x.partial), h('td', {}, x.wrong), h('td', {}, x.blank))))),
    h('h3', {}, 'Topics, weakest first'),
    h('table', {}, h('thead', {}, h('tr', {}, ['Topic', 'Marks', 'Right', 'Wrong', 'Blank'].map((x) => h('th', {}, x)))),
      h('tbody', {}, r.topics.map((x) => h('tr', {}, h('td', {}, x.name), h('td', {}, `${x.marks} / ${x.max}`), h('td', {}, x.correct + x.partial), h('td', {}, x.wrong), h('td', {}, x.blank))))),
    h('h3', {}, 'Each question'),
    h('div', { class: 'table-wrap' }, h('table', {}, h('thead', {}, h('tr', {}, ['No.', 'Their no.', 'Subject and topic', 'Answer', 'Key', 'Result', 'Marks', 'Time'].map((x) => h('th', {}, x)))),
      h('tbody', {}, r.questions.map((q) => h('tr', {},
        h('td', {}, q.number), h('td', {}, q.their_number || ''), h('td', { class: 'small' }, q.subject, h('div', { class: 'muted' }, q.topic || '')),
        h('td', {}, q.given || '—'), h('td', {}, q.answer || '—'),
        h('td', {}, h('span', { class: 'verdict ' + q.result }, RESULT_WORD[q.result] || q.result)),
        h('td', {}, q.marks > 0 ? '+' + q.marks : String(q.marks)), h('td', {}, q.time ? q.time + ' s' : '—'))))))));
}
