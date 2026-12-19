'use strict';
// The online test for students: sign in with a roll number, see the tests for their batch, take one (the JEE
// computer-based test layout), and see the result straight after submitting.
//
// Saving on a poor connection: every change is kept on this device at once (localStorage) and sent to the server
// a few seconds later, the whole state each time with a rising number (seq), so a late or repeated save can never
// undo a newer one. If the connection drops, the screen says so and keeps trying; nothing typed is lost.
// The clock follows the server's time, so a wrong clock on the device does not change the end.

const app = document.getElementById('app');
const QS = new URLSearchParams(location.search);
const T = {  // the test being taken
  paper: null, answers: {}, review: new Set(), visited: new Set(), times: {}, seq: 0, sentSeq: 0, cur: 0,
  offset: 0, timer: null, saveTimer: null, saving: false, failed: 0, submitting: false, done: false,
};
let ME = null;

function serverNow() { return Date.now() / 1000 + T.offset; }

function clockText(sec) {
  sec = Math.max(0, Math.floor(sec));
  const hh = Math.floor(sec / 3600), mm = Math.floor((sec % 3600) / 60), ss = sec % 60;
  return (hh ? hh + ':' : '') + String(mm).padStart(2, '0') + ':' + String(ss).padStart(2, '0');
}

function timeText(ts) {
  return new Date(ts * 1000).toLocaleString('en-IN', { weekday: 'short', day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit', timeZone: 'Asia/Kolkata' });
}

function errorBox(msg) { return h('div', { class: 'error' }, msg); }

/* ---------------- signing in ---------------- */

// Typing 21042008 becomes 21-04-2008 as they go.
function dobBox() {
  const el = h('input', { type: 'text', inputmode: 'numeric', autocomplete: 'bday', placeholder: 'DD-MM-YYYY', maxlength: 10 });
  el.addEventListener('input', () => {
    const d = el.value.replace(/\D/g, '').slice(0, 8);
    el.value = d.length > 4 ? `${d.slice(0, 2)}-${d.slice(2, 4)}-${d.slice(4)}` : d.length > 2 ? `${d.slice(0, 2)}-${d.slice(2)}` : d;
  });
  return el;
}

const PEP_LINES = ['Every test here is practice for the real one.', 'Read each question twice. Answer once.',
  'Skip, mark for review, come back. Just like the real exam.', 'Your answers save as you go, even on a weak connection.'];

function viewLogin(message) {
  const roll = h('input', { type: 'text', autocomplete: 'username', autocapitalize: 'characters', required: true, placeholder: 'e.g. JM24017' });
  const pw = h('input', { type: 'password', autocomplete: 'current-password', required: true });
  const dob = dobBox();
  const code = h('input', { type: 'text', autocapitalize: 'none', placeholder: 'Only if asked', value: QS.get('i') || '' });
  const err = h('div');
  const eye = h('button', { type: 'button', class: 'cbt-eye', 'aria-label': 'Show password' }, 'Show');
  eye.addEventListener('click', () => {
    const show = pw.type === 'password';
    pw.type = show ? 'text' : 'password'; eye.textContent = show ? 'Hide' : 'Show';
    eye.setAttribute('aria-label', show ? 'Hide password' : 'Show password'); pw.focus();
  });
  const hello = h('h1', {}, 'Ready for your test?');
  const pep = h('p', { class: 'cbt-pep' }, PEP_LINES[0]);
  let k = 0;
  const pepTimer = setInterval(() => {
    if (!pep.isConnected) return clearInterval(pepTimer);
    k = (k + 1) % PEP_LINES.length; pep.classList.remove('in'); void pep.offsetWidth; pep.textContent = PEP_LINES[k]; pep.classList.add('in');
  }, 4000);
  const go = h('button', { class: 'btn primary cbt-go', type: 'submit' }, 'Let\u2019s go');
  const form = h('form', { class: 'card stack cbt-login', onsubmit: async (ev) => {
    ev.preventDefault();
    put(err); form.classList.remove('shake'); go.disabled = true; go.textContent = 'Checking…';
    try {
      ME = await api('POST', '/api/cbt/s/login', { roll: roll.value.trim(), password: pw.value, dob: dob.value.trim(), institute: code.value.trim() });
      form.classList.add('welcome');
      put(form, h('div', { class: 'cbt-hi' }, h('div', { class: 'cbt-hi-badge' }, (ME.student.name || '?').trim().charAt(0).toUpperCase()),
        h('h1', {}, `Hi, ${(ME.student.name || '').split(' ')[0]}!`), h('p', { class: 'muted' }, 'Opening your tests…')));
      setTimeout(viewList, 700);
    } catch (e) {
      go.disabled = false; go.textContent = 'Let\u2019s go';
      put(err, errorBox(e.message)); void form.offsetWidth; form.classList.add('shake');
    }
  } },
  hello, pep,
  message ? h('div', { class: 'note' }, message) : null,
  h('div', { class: 'field' }, h('label', {}, 'Roll number'), roll),
  h('div', { class: 'field' }, h('label', {}, 'Password'), h('div', { class: 'cbt-pw' }, pw, eye),
    h('div', { class: 'hint' }, 'Your institute gave you this. It may be the same for your whole batch.')),
  h('div', { class: 'field' }, h('label', {}, 'Date of birth'), dob,
    h('div', { class: 'hint' }, 'As your institute has it. This keeps your profile yours, even if a friend knows the password.')),
  ME && ME.institute ? null : h('div', { class: 'field' }, h('label', {}, 'Institute code'), code,
    h('div', { class: 'hint' }, 'Needed only when the page asks for it.')),
  err, go);
  const floaters = h('div', { class: 'cbt-floaters', 'aria-hidden': 'true' },
    ['π', '∫', 'Δ', 'H₂O', 'λ', '√2', '⚛', 'ΣF'].map((t, i) => h('span', { style: `left:${5 + i * 12}%;top:${[12, 70, 30, 86, 50, 8, 64, 36][i]}%;--i:${i}` }, t)));
  put(app, h('div', { class: 'cbt-wrap cbt-login-wrap' }, floaters, brand(), form));
  roll.focus();
}

function brand() {
  return h('div', { class: 'cbt-brand' }, h('img', { src: '/brand/logo.png', alt: '' }),
    h('strong', {}, (ME && ME.institute && ME.institute.name) || 'Online test'));
}

/* ---------------- picking their own password ---------------- */

// A student signed in with the batch's shared password picks their own before any test opens.
function viewSetPassword() {
  const pw = h('input', { type: 'password', autocomplete: 'new-password', required: true, minlength: 6 });
  const again = h('input', { type: 'password', autocomplete: 'new-password', required: true, minlength: 6 });
  const err = h('div');
  const go = h('button', { class: 'btn primary cbt-go', type: 'submit' }, 'Save and continue');
  const form = h('form', { class: 'card stack cbt-login', onsubmit: async (ev) => {
    ev.preventDefault();
    put(err);
    if (pw.value !== again.value) { put(err, errorBox('The two passwords are not the same.')); return; }
    go.disabled = true; go.textContent = 'Saving…';
    try {
      ME = await api('POST', '/api/cbt/s/password', { password: pw.value });
      viewList();
    } catch (e) {
      go.disabled = false; go.textContent = 'Save and continue';
      put(err, errorBox(e.message));
    }
  } },
  h('h1', {}, `Hi, ${(ME.student.name || '').split(' ')[0]}!`),
  h('p', { class: 'muted' }, 'Choose your own password before your first test, so only you can open your profile. Use it from now on.'),
  h('div', { class: 'field' }, h('label', {}, 'New password'), pw, h('div', { class: 'hint' }, 'At least 6 characters.')),
  h('div', { class: 'field' }, h('label', {}, 'New password again'), again),
  err, go,
  h('button', { class: 'btn small', type: 'button', onclick: async () => { await api('POST', '/api/cbt/s/logout').catch(() => {}); ME = null; viewLogin(); } }, 'Sign out'));
  put(app, h('div', { class: 'cbt-wrap cbt-login-wrap' }, brand(), form));
  pw.focus();
}

/* ---------------- the list of tests ---------------- */

let listTimer = null;
async function viewList() {
  clearInterval(listTimer);
  try { ME = await api('GET', '/api/cbt/s/me'); } catch (e) { put(app, h('div', { class: 'cbt-wrap' }, errorBox(e.message))); return; }
  if (!ME.student) { viewLogin(); return; }
  if (ME.student.must_change) { viewSetPassword(); return; }
  T.offset = ME.server_now - Date.now() / 1000;
  const rows = ME.tests.map((t) => {
    let action = null, line;
    if (t.state === 'upcoming') {
      line = 'Opens ' + timeText(t.starts_at) + ' · ' + t.duration_min + ' minutes';
    } else if (t.state === 'open') {
      line = 'Ends ' + timeText(t.ends_at);
      if (t.attempt === 'submitted') action = h('button', { class: 'btn', onclick: () => viewResult(t.id) }, 'See my result');
      else if (t.can_enter) action = h('button', { class: 'btn primary', onclick: () => startTest(t.id) }, t.attempt === 'started' ? 'Continue' : 'Start');
      else line += ' · the time to start is over';
    } else {
      line = 'Ended ' + timeText(t.ends_at);
      if (t.attempt !== 'none') action = h('button', { class: 'btn', onclick: () => viewResult(t.id) }, 'See my result');
      else line += ' · not taken';
    }
    return h('div', { class: 'card cbt-test' },
      h('div', {}, h('h3', {}, t.name), h('div', { class: 'small muted' }, line,
        ' · ', t.questions, ' questions · ', t.max_marks, ' marks')),
      h('div', { class: 'row' }, h('span', { class: 'cbt-state ' + t.state },
        { upcoming: 'Coming up', open: 'Open now', closed: 'Over' }[t.state]), action));
  });
  put(app, h('div', { class: 'cbt-wrap' }, brand(),
    h('div', { class: 'spread', style: 'margin-bottom:1rem' },
      h('div', {}, h('h2', {}, ME.student.name), h('div', { class: 'small muted' }, ME.student.roll + ' · ' + ME.student.batch)),
      h('button', { class: 'btn small', onclick: async () => { await api('POST', '/api/cbt/s/logout').catch(() => {}); ME = null; viewLogin(); } }, 'Sign out')),
    rows.length ? h('div', { class: 'cbt-tests' }, rows) : h('div', { class: 'card empty' }, 'No tests for your batch yet.')));
  // refresh while something is coming up, so the Start button appears at the start time
  if (ME.tests.some((t) => t.state === 'upcoming' || t.state === 'open')) listTimer = setInterval(viewList, 30000);
}

/* ---------------- taking the test ---------------- */

const storeKey = (tid) => `cbt-${tid}-${ME && ME.student ? ME.student.id : ''}`;

async function startTest(tid) {
  clearInterval(listTimer);
  let paper;
  try { paper = await api('POST', `/api/cbt/s/tests/${tid}/start`); } catch (e) { alert(e.message); viewList(); return; }
  Object.assign(T, { paper, cur: 0, seq: paper.saved.seq || 0, sentSeq: paper.saved.seq || 0, failed: 0, submitting: false, done: false,
    answers: paper.saved.answers || {}, review: new Set(paper.saved.review || []), visited: new Set(paper.saved.visited || []),
    times: paper.saved.times || {} });
  T.offset = paper.server_now - Date.now() / 1000;
  // a copy on this device newer than the server's (the connection dropped before it was sent) wins
  try {
    const local = JSON.parse(localStorage.getItem(storeKey(tid)) || 'null');
    if (local && local.seq > T.seq) {
      Object.assign(T, { answers: local.answers || {}, review: new Set(local.review || []), visited: new Set(local.visited || []),
        times: local.times || {}, seq: local.seq });
    }
  } catch (e) { /* storage blocked */ }
  FIGURE_BASE = paper.fig_base + 'f';
  const firstOpen = paper.items.findIndex((it) => !T.visited.has(it.id));
  T.cur = firstOpen > 0 ? firstOpen : 0;
  if (!paper.saved.seq && !T.visited.size) { viewInstructions(); return; }
  viewExam();
}

/* ---------------- instructions (as the NTA screen gives them) ---------------- */

const STATUS_TEXT = {
  'not-visited': 'You have not visited the question yet.',
  'not-answered': 'You have not answered the question.',
  answered: 'You have answered the question.',
  review: 'You have NOT answered the question, but have marked the question for review.',
  'review-answered': 'The question(s) "Answered and Marked for Review" will be considered for evaluation.',
};
const STATUS_SHORT = { answered: 'Answered', 'not-answered': 'Not Answered', 'not-visited': 'Not Visited',
  review: 'Marked for Review', 'review-answered': 'Answered & Marked for Review (will be considered for evaluation)' };

function symbol(state, n) { return h('span', { class: 'pal mini ' + state }, n == null ? '' : n); }

function sectionLabel(p, i) {
  const s = p.sections[i];
  const same = p.sections.filter((x) => x.subject === s.subject).length;
  return same > 1 ? `${s.subject} ${s.name || 'Section ' + 'ABCDEFGH'[p.sections.slice(0, i).filter((x) => x.subject === s.subject).length]}` : s.subject;
}

function markingText(s) {
  return `+${s.marks} for a correct answer` + (s.negative ? `, −${s.negative} for a wrong one` : ', no negative marks')
    + (s.partial ? ', part marks when only some correct options are chosen and no wrong one' : '')
    + (s.attempt ? `; only ${s.attempt} questions of this section are counted` : '');
}

function generalInstructions() {
  return [
    h('h3', {}, 'General Instructions'),
    h('ol', { class: 'cbt-instr' },
      h('li', {}, 'The clock is set at the server. The countdown timer in the top right corner of the screen shows the time left to complete the test. When the timer reaches zero, the test ends by itself. You do not have to end or submit it.'),
      h('li', {}, 'The Question Palette on the right of the screen shows the status of each question with one of these symbols:',
        h('ul', { class: 'cbt-symbols' }, ['not-visited', 'not-answered', 'answered', 'review', 'review-answered']
          .map((st, i) => h('li', {}, symbol(st, i + 1), STATUS_TEXT[st])))),
      h('li', {}, 'Click the ">" arrow to the left of the Question Palette to hide it and make the question window wider. Click "<" to show it again.'),
      h('li', {}, 'Use the down and up arrows in the question window to go to the bottom or the top of a long question without scrolling.')),
    h('h3', {}, 'Navigating to a Question'),
    h('ol', { class: 'cbt-instr', start: 5 },
      h('li', {}, 'Click a question number in the Question Palette to go to that question directly. This does NOT save your answer to the current question.'),
      h('li', {}, 'Click ', h('b', {}, 'Save & Next'), ' to save your answer to the current question and go to the next question.'),
      h('li', {}, 'Click ', h('b', {}, 'Save & Mark for Review'), ' to save your answer, mark the question for review, and go to the next question.'),
      h('li', {}, 'Click ', h('b', {}, 'Mark for Review & Next'), ' to mark the question for review and go to the next question without saving a new answer.'),
      h('li', {}, h('b', {}, 'Back'), ' and ', h('b', {}, 'Next'), ' move between questions without saving.'),
      h('li', {}, 'Click ', h('b', {}, 'Question Paper'), ' to see all the questions at a glance.')),
    h('h3', {}, 'Answering a Question'),
    h('ol', { class: 'cbt-instr', start: 11 },
      h('li', {}, 'Multiple choice: click the bubble of an option. Click it again, or click ', h('b', {}, 'Clear'), ', to deselect it. Where more than one option can be correct, tick every correct one.'),
      h('li', {}, 'Numerical answer: type the number with the on-screen keypad. A decimal such as −0.3 or −.3 can be entered with or without the 0. The keyboard of your device is not used.'),
      h('li', {}, 'To save your answer you MUST click ', h('b', {}, 'Save & Next'), ' or ', h('b', {}, 'Save & Mark for Review'), '. An answer that is not saved is not marked.'),
      h('li', {}, 'To change a saved answer, open the question, choose the new answer and save again.'),
      h('li', {}, 'Only questions with saved answers, including those Answered and Marked for Review, are marked.')),
    h('h3', {}, 'Navigating through Sections'),
    h('ol', { class: 'cbt-instr', start: 16 },
      h('li', {}, 'The sections are shown on the top bar. Click a section name to see its questions. The section you are in is highlighted.'),
      h('li', {}, 'After Save & Next on the last question of a section, you go to the first question of the next section.'),
      h('li', {}, 'Point at (or press and hold) a section name to see how many of its questions you have answered.'),
      h('li', {}, 'You can move between sections and questions at any time during the test.')),
  ];
}

function testDetails(p) {
  return [
    h('h3', {}, 'This Test'),
    h('p', {}, `${p.items.length} questions, ${p.test.max_marks} marks, ${p.test.duration_min} minutes. The test ends for everyone at ${timeText(p.test.ends_at)}.`),
    h('ul', {}, p.sections.map((s, i) => {
      const n = p.items.filter((it) => it.section === i).length;
      return n ? h('li', {}, h('b', {}, sectionLabel(p, i)), ` (${n} questions${SECTION_TYPE[s.qtype] ? ', ' + SECTION_TYPE[s.qtype] : ''}): ${markingText(s)}.`,
        s.instructions ? h('div', { class: 'small cbt-sec-instr' }, s.instructions) : null) : null;
    })),
  ];
}

function viewInstructions(page = 1) {
  const p = T.paper;
  if (page === 1) {
    put(app, h('div', { class: 'cbt-instr-page' }, examHeader(p),
      h('div', { class: 'cbt-instr-body' }, h('h2', {}, 'Please read the instructions carefully'), generalInstructions()),
      h('div', { class: 'cbt-instr-foot' }, h('span'), h('button', { class: 'btn cbt-b blue', onclick: () => viewInstructions(2) }, 'Next >'))));
    return;
  }
  const agree = h('input', { type: 'checkbox', id: 'cbt-agree' });
  const begin = h('button', { class: 'btn cbt-b green', disabled: true, onclick: () => viewExam() }, 'I am ready to begin');
  agree.addEventListener('change', () => { begin.disabled = !agree.checked; });
  put(app, h('div', { class: 'cbt-instr-page' }, examHeader(p),
    h('div', { class: 'cbt-instr-body' }, h('h2', {}, 'Other Important Instructions'), testDetails(p),
      h('ul', { class: 'small' },
        h('li', {}, 'If the internet drops, keep going: your saved answers stay on this device and are sent when it comes back.'),
        h('li', {}, 'Do not open the test on two devices at once.')),
      h('label', { class: 'cbt-declare', for: 'cbt-agree' }, agree,
        ' I have read and understood the instructions. I will take this test on my own, on this one device, without help from anyone.')),
    h('div', { class: 'cbt-instr-foot' }, h('button', { class: 'btn cbt-b', onclick: () => viewInstructions(1) }, '< Previous'), begin)));
}

function examHeader(p, timer) {
  const initials = ME.student.name.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0].toUpperCase()).join('');
  return h('header', { class: 'cbt-head' },
    h('div', { class: 'cbt-head-brand' }, h('img', { src: '/brand/logo.png', alt: '' }),
      h('span', {}, (ME.institute && ME.institute.name) || 'Online test')),
    h('div', { class: 'cbt-head-info' },
      h('div', { class: 'cbt-photo', 'aria-hidden': 'true' }, initials),
      h('dl', {},
        h('dt', {}, 'Candidate Name'), h('dd', {}, ME.student.name + ' (' + ME.student.roll + ')'),
        h('dt', {}, 'Exam Name'), h('dd', {}, p.test.name),
        h('dt', {}, 'Subject Name'), h('dd', { class: 'cbt-subject' }, [...new Set(p.sections.map((s) => s.subject))].join(', ')),
        timer ? h('dt', {}, 'Remaining Time') : null, timer ? h('dd', {}, timer) : null)));
}

/* ---------------- the exam screen ---------------- */
// As on the NTA screen: choosing an option does not save it. Save & Next (or Save & Mark for Review) saves it;
// Back, Next, a question number or a section name leave the question without saving. Saved answers are what the
// server keeps and marks.

function item() { return T.paper.items[T.cur]; }
function hasAnswer(id) { return !!(T.answers[String(id)] || '').trim(); }
function stateOf(it) {
  const a = hasAnswer(it.id), r = T.review.has(it.id);
  if (r) return a ? 'review-answered' : 'review';
  if (a) return 'answered';
  return T.visited.has(it.id) ? 'not-answered' : 'not-visited';
}
function countStates(items) {
  const c = { answered: 0, 'not-answered': 0, 'not-visited': 0, review: 0, 'review-answered': 0 };
  items.forEach((x) => { c[stateOf(x)] += 1; });
  return c;
}

let tickAt = 0;
function viewExam() {
  const p = T.paper;
  clearInterval(T.timer);
  const timer = h('span', { class: 'cbt-timer' }, '');
  const net = h('span', { class: 'cbt-net' }, 'Saved');
  const tabs = h('nav', { class: 'cbt-tabs', 'aria-label': 'Sections' });
  const qhead = h('div', { class: 'cbt-qhead' });
  const qbox = h('div', { class: 'cbt-q' });
  const side = h('aside', { class: 'cbt-side' });
  const scrim = h('div', { class: 'cbt-scrim', onclick: () => showPalette(false) });
  const main = h('div', { class: 'cbt-main' });
  const pop = h('div', { class: 'cbt-pop', role: 'tooltip' });
  const head = examHeader(p, timer);
  const subjectCell = head.querySelector('.cbt-subject');

  const btn = (cls, label, fn) => h('button', { class: 'btn cbt-b ' + cls, type: 'button', onclick: fn }, label);
  const bar = h('div', { class: 'cbt-bar' },
    h('div', { class: 'cbt-bar-row' },
      btn('green', 'SAVE & NEXT', () => { save(false); next(); }),
      btn('', 'CLEAR', () => { T.draft = ''; drawAnswer(); }),
      btn('orange', 'SAVE & MARK FOR REVIEW', () => { save(true); next(); }),
      btn('blue', 'MARK FOR REVIEW & NEXT', () => { T.review.add(item().id); changed(); next(); })),
    h('div', { class: 'cbt-bar-row' },
      btn('', '<< BACK', () => open(T.cur - 1)),
      btn('', 'NEXT >>', () => open(T.cur + 1)),
      btn('cbt-pal-btn', 'Question palette', () => showPalette(true)),
      h('span', { class: 'grow' }),
      btn('green', 'SUBMIT', confirmSubmit)));
  const tools = h('div', { class: 'cbt-tools' },
    h('button', { class: 'cbt-link', type: 'button', onclick: questionPaper }, 'Question Paper'),
    h('button', { class: 'cbt-link', type: 'button', onclick: showInstructions }, 'Instructions'),
    h('span', { class: 'grow' }), net);
  const collapse = h('button', { class: 'cbt-collapse', type: 'button', title: 'Hide or show the question palette',
    onclick: () => { main.classList.toggle('wide'); collapse.textContent = main.classList.contains('wide') ? '<' : '>'; } }, '>');
  const toBottom = h('button', { class: 'cbt-jump down', type: 'button', title: 'Go to the bottom', onclick: () => { qbox.scrollTop = qbox.scrollHeight; } }, '↓');
  const toTop = h('button', { class: 'cbt-jump up', type: 'button', title: 'Go to the top', onclick: () => { qbox.scrollTop = 0; } }, '↑');
  put(main, h('section', { class: 'cbt-qwrap' }, qhead, qbox, toBottom, toTop), collapse, side);
  put(app, h('div', { class: 'cbt-exam' }, head, tabs, tools, main, bar, scrim, pop));
  T.net = net;

  function showPalette(on) { side.classList.toggle('open', on); scrim.classList.toggle('open', on); }

  function open(i) {
    if (i < 0 || i >= p.items.length) return;
    T.cur = i;
    T.draft = T.answers[String(item().id)] || '';
    showPalette(false);
    render();
    qbox.scrollTop = 0;
  }
  T.go = open;

  function next() {  // the next question; after the last one of a section, the first of the next section
    if (T.cur + 1 < p.items.length) open(T.cur + 1);
    else render();
  }

  function save(mark) {
    const id = item().id;
    let v = String(T.draft || '').trim();
    if (['integer', 'numerical'].includes(item().qtype) && !/\d/.test(v)) v = '';  // a lone minus sign or point
    if (v) T.answers[String(id)] = v; else delete T.answers[String(id)];
    if (mark) T.review.add(id); else T.review.delete(id);
    changed();
  }

  function render() {
    const it = item();
    if (!T.visited.has(it.id)) { T.visited.add(it.id); changed(); }
    const sec = p.sections[it.section];
    subjectCell.textContent = sec.subject;
    drawTabs(it.section);
    put(qhead, h('strong', {}, `Question No. ${it.number}`),
      h('span', { class: 'cbt-qtype' }, QTYPE[it.qtype] || ''),
      h('span', { class: 'cbt-marks' }, h('span', { class: 'plus' }, `+${sec.marks}`),
        sec.negative ? h('span', { class: 'minus' }, `−${sec.negative}`) : null));
    // only this question is drawn, so only its pictures load
    const base = p.fig_base;
    const passage = it.passage && p.passages[it.passage];
    const body = [];
    if (passage) body.push(h('div', { class: 'cbt-passage' }, h('div', { class: 'small muted' }, 'Paragraph'), passageNode(passage.text, passage.figure ? base + passage.figure : null)));
    if (it.figure && it.figure_whole) body.push(wholeQuestionImg(base + it.figure, it.text));
    else {
      body.push(mathText(it.text, 'div', 'q-text'));
      if (it.figure) body.push(figureImg(base + it.figure, it.figure_scale || 60, 'Figure for the question'));
    }
    if (it.qtype === 'assertion_reason') body.push(arNode(it.assertion, it.reason));
    if (it.qtype === 'matrix') body.push(matrixNode(it.left || [], it.right || []));
    body.push(h('div', { class: 'cbt-answer' }));
    put(qbox, body);
    drawAnswer();
    drawSide();
  }
  T.render = render;

  function drawAnswer() {
    const slot = qbox.querySelector('.cbt-answer');
    if (slot) put(slot, answerInput(item(), drawAnswer));
  }

  function drawTabs(current) {
    put(tabs, p.sections.map((s, i) => {
      const mine = p.items.filter((x) => x.section === i);
      if (!mine.length) return null;
      const b = h('button', { type: 'button', class: i === current ? 'on' : '', onclick: () => open(p.items.indexOf(mine[0])) }, sectionLabel(p, i),
        h('span', { class: 'cbt-tab-i', 'aria-hidden': 'true' }, 'i'));
      const show = () => {
        const c = countStates(mine);
        put(pop, h('strong', {}, sectionLabel(p, i)),
          ['answered', 'not-answered', 'not-visited', 'review', 'review-answered'].map((st) => h('div', {}, symbol(st, c[st]), STATUS_SHORT[st].replace(' (will be considered for evaluation)', ''))),
          h('div', { class: 'small cbt-pop-mark' }, markingText(s) + '.'), s.instructions ? h('div', { class: 'small' }, s.instructions) : null);
        const r = b.getBoundingClientRect();
        pop.style.left = Math.max(8, Math.min(r.left, window.innerWidth - 260)) + 'px';
        pop.style.top = (r.bottom + 6) + 'px';
        pop.classList.add('on');
      };
      b.addEventListener('mouseenter', show);
      b.addEventListener('mouseleave', () => pop.classList.remove('on'));
      let hold = null;
      b.addEventListener('touchstart', () => { hold = setTimeout(show, 450); }, { passive: true });
      b.addEventListener('touchend', () => { clearTimeout(hold); setTimeout(() => pop.classList.remove('on'), 1500); });
      return b;
    }));
  }

  function drawSide() {
    const it = item();
    const mine = p.items.map((x, i) => ({ x, i })).filter(({ x }) => x.section === it.section);
    const c = countStates(mine.map(({ x }) => x));
    const initials = head.querySelector('.cbt-photo').textContent;
    put(side,
      h('div', { class: 'cbt-side-who' }, h('div', { class: 'cbt-photo' }, initials), h('div', {}, h('strong', {}, ME.student.name), h('div', { class: 'small muted' }, ME.student.roll))),
      h('div', { class: 'cbt-legend' },
        ['answered', 'not-answered', 'not-visited', 'review', 'review-answered'].map((st) =>
          h('div', { class: st === 'review-answered' ? 'wide' : '' }, symbol(st, c[st]), h('span', {}, STATUS_SHORT[st])))),
      h('div', { class: 'cbt-side-sec' }, sectionLabel(p, it.section)),
      h('div', { class: 'cbt-side-choose' }, 'Choose a Question'),
      h('div', { class: 'cbt-grid' }, mine.map(({ x, i }) =>
        h('button', { type: 'button', class: 'pal ' + stateOf(x) + (i === T.cur ? ' current' : ''), title: `Question ${x.number}: ${STATUS_SHORT[stateOf(x)]}`, onclick: () => open(i) }, x.number))));
  }

  function modal(title, content, foot) {
    const close = () => box.remove();
    const box = h('div', { class: 'cover cbt-modal' }, h('div', { class: 'card' },
      h('div', { class: 'spread' }, h('h2', {}, title), h('button', { class: 'btn small', type: 'button', onclick: close }, 'Close')),
      h('div', { class: 'cbt-modal-body' }, content), foot ? foot(close) : null));
    box.addEventListener('click', (ev) => { if (ev.target === box) close(); });
    document.body.append(box);
    return close;
  }

  function showInstructions() { modal('Instructions', [generalInstructions(), testDetails(p)]); }

  function questionPaper() {
    let close = null;
    const list = p.sections.map((s, si) => {
      const mine = p.items.map((x, i) => ({ x, i })).filter(({ x }) => x.section === si);
      if (!mine.length) return null;
      return h('div', {}, h('h3', {}, sectionLabel(p, si)), mine.map(({ x, i }) => h('div', { class: 'cbt-qp' },
        h('button', { class: 'cbt-link', type: 'button', onclick: () => { close(); open(i); } }, `Question No. ${x.number}`),
        x.figure && x.figure_whole ? wholeQuestionImg(p.fig_base + x.figure, x.text) : mathText(x.text, 'div', 'q-text'),
        x.figure && !x.figure_whole ? figureImg(p.fig_base + x.figure, x.figure_scale || 60, 'Figure for the question') : null,
        (x.options || []).some(Boolean) ? h('ol', { type: 'A', class: 'small' }, x.options.map((o) => h('li', {}, mathText(o, 'span')))) : null)));
    });
    close = modal('Question Paper', list);
  }

  function confirmSubmit() {
    const rows = p.sections.map((s, si) => {
      const mine = p.items.filter((x) => x.section === si);
      if (!mine.length) return null;
      const c = countStates(mine);
      const cell = (label, n) => h('td', { class: 'num', 'data-label': label }, n);
      return h('tr', {}, h('td', { class: 'sec-name' }, sectionLabel(p, si)), cell('Questions', mine.length), cell('Answered', c.answered),
        cell('Not answered', c['not-answered']), cell('Marked for review', c.review), cell('Answered & marked for review', c['review-answered']), cell('Not visited', c['not-visited']));
    });
    const left = Math.floor((p.test.ends_at - serverNow()) / 60);
    modal('Exam Summary', [
      h('div', { class: 'cbt-sum-wrap' }, h('table', { class: 'cbt-table cbt-sum' },
        h('tr', {}, h('th', {}, 'Section Name'), h('th', { class: 'num' }, 'No. of Questions'), h('th', { class: 'num' }, 'Answered'),
          h('th', { class: 'num' }, 'Not Answered'), h('th', { class: 'num' }, 'Marked for Review'),
          h('th', { class: 'num' }, 'Answered & Marked for Review (will be considered for evaluation)'), h('th', { class: 'num' }, 'Not Visited')),
        rows)),
      h('p', {}, (left > 0 ? `${left} minutes are left. ` : '') + 'Are you sure you want to submit for final marking? No changes will be allowed after submission.'),
    ], (close) => h('div', { class: 'row', style: 'justify-content:flex-end;gap:.6rem;margin-top:1rem' },
      h('button', { class: 'btn cbt-b', type: 'button', onclick: close }, 'No'),
      h('button', { class: 'btn cbt-b green', type: 'button', onclick: () => { close(); submitTest(false); } }, 'Yes')));
  }

  tickAt = Date.now();
  T.timer = setInterval(() => {
    const now = Date.now();
    const id = String(item().id);
    if (!document.hidden) T.times[id] = (T.times[id] || 0) + Math.round((now - tickAt) / 1000);
    tickAt = now;
    const left = p.test.ends_at - serverNow();
    timer.textContent = clockText(left);
    timer.classList.toggle('low', left < 300);
    if (left <= 0 && !T.submitting) submitTest(true);
  }, 1000);
  timer.textContent = clockText(p.test.ends_at - serverNow());
  open(T.cur);
  saveSoon(500);
}

function changed() {
  T.seq += 1;
  keepLocal();
  saveSoon(2500);
}

function keepLocal() {
  try {
    localStorage.setItem(storeKey(T.paper.test.id), JSON.stringify({ seq: T.seq, answers: T.answers, review: [...T.review],
      visited: [...T.visited], times: T.times }));
  } catch (e) { /* storage full or blocked: the server copy still works */ }
}

function payload() {
  return { seq: T.seq, answers: T.answers, review: [...T.review], visited: [...T.visited], times: T.times };
}

function saveSoon(ms) {
  clearTimeout(T.saveTimer);
  T.saveTimer = setTimeout(saveNow, ms);
}

function setNet(ok, text) {
  if (!T.net) return;
  T.net.textContent = text;
  T.net.classList.toggle('bad', !ok);
}

async function saveNow() {
  if (T.done || T.saving || T.seq <= T.sentSeq) { if (!T.done) saveSoon(30000); return; }
  T.saving = true;
  const body = payload();
  try {
    const res = await api('PUT', `/api/cbt/s/tests/${T.paper.test.id}/save`, body);
    T.offset = res.server_now - Date.now() / 1000;
    T.sentSeq = Math.max(T.sentSeq, body.seq);
    T.failed = 0;
    setNet(true, 'Saved');
    if (res.submitted) { T.done = true; viewResult(T.paper.test.id); return; }
  } catch (e) {
    if (e.status === 401) { setNet(false, 'Signed out'); alert('You were signed out. Sign in again: your answers are kept.'); location.reload(); return; }
    T.failed += 1;
    setNet(false, navigator.onLine === false ? 'Offline: answers kept here' : 'Not saved yet: trying again');
  } finally {
    T.saving = false;
  }
  if (!T.done) saveSoon(T.seq > T.sentSeq ? Math.min(30000, 2000 * 2 ** Math.min(T.failed, 4)) : 30000);
}

window.addEventListener('online', () => { if (T.paper && !T.done) saveSoon(200); });
document.addEventListener('visibilitychange', () => {
  if (document.hidden && T.paper && !T.done && T.seq > T.sentSeq) {  // the phone may stop the page: send what is there
    try {
      fetch(`/api/cbt/s/tests/${T.paper.test.id}/save`, { method: 'PUT', keepalive: true, credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload()) });
    } catch (e) { /* the next save sends it */ }
  }
});

async function submitTest(auto) {
  if (T.submitting) return;
  T.submitting = true;
  clearTimeout(T.saveTimer);
  const body = payload();  // the answers as they are now: nothing changed after this counts
  const cover = h('div', { class: 'cover' }, h('div', { class: 'card stack' },
    h('strong', {}, auto ? 'The time is over.' : 'Submitting your test…'),
    h('span', { class: 'muted' }, 'Your answers are being marked. Please keep this page open.')));
  document.body.append(cover);
  setNet(true, 'Submitting…');
  // When the time ends, every student's page submits in the same second; spread over 15 seconds, the server marks
  // them as they come instead of all at once. It takes submits until 90 seconds after the end.
  if (auto) await new Promise((r) => setTimeout(r, Math.random() * 15000));
  for (let attempt = 0; attempt < 40; attempt += 1) {
    try {
      const res = await api('POST', `/api/cbt/s/tests/${T.paper.test.id}/submit`, body);
      cover.remove();
      T.done = true;
      clearInterval(T.timer);
      try { localStorage.removeItem(storeKey(T.paper.test.id)); } catch (e) { /* ignore */ }
      showResult(res, auto);
      return;
    } catch (e) {
      if (e.status && e.status < 500 && e.status !== 429) { cover.remove(); alert(e.message); T.done = true; clearInterval(T.timer); viewList(); return; }
      setNet(false, 'No connection: trying to submit again');
      await new Promise((r) => setTimeout(r, 3000));
    }
  }
  cover.remove();
  alert('The test could not be submitted because there is no connection. Your saved answers are marked when the time ends.');
}

function answerInput(it, redraw) {
  const id = String(it.id);
  const cur = T.draft || '';
  const set = (v) => { T.draft = v; redraw(); };
  if (['mcq_single', 'assertion_reason', 'mcq_multi'].includes(it.qtype)) {
    const multi = it.qtype === 'mcq_multi';
    const chosen = new Set(cur.split(',').filter(Boolean));
    return h('div', { class: 'cbt-opts', role: multi ? 'group' : 'radiogroup' }, (it.options || []).map((opt, i) => {
      const key = 'ABCD'[i];
      const pick = (ev) => {
        ev.preventDefault();
        if (multi) { if (chosen.has(key)) chosen.delete(key); else chosen.add(key); set([...chosen].sort().join(',')); }
        else set(chosen.has(key) ? '' : key);  // clicking the chosen bubble again deselects it
      };
      return h('label', { class: 'cbt-opt' + (chosen.has(key) ? ' on' : ''), onclick: pick, tabindex: 0,
        onkeydown: (ev) => { if (ev.key === ' ' || ev.key === 'Enter') pick(ev); } },
        h('input', { type: multi ? 'checkbox' : 'radio', name: 'opt-' + id, checked: chosen.has(key), tabindex: -1 }),
        h('span', { class: 'opt-key' }, `(${key})`), mathText(opt, 'span'));
    }));
  }
  if (it.qtype === 'integer' || it.qtype === 'numerical') return numberPad(it, cur, set);
  if (it.qtype === 'matrix') {
    const rows = {};
    cur.split(';').forEach((part) => { const [l, r] = part.split('-'); if (l && r) rows[l.trim()] = new Set(r.split(',').map((x) => x.trim())); });
    const left = (it.left || []).length, right = (it.right || []).length;
    const write = () => set(Object.keys(rows).sort().filter((l) => rows[l].size)
      .map((l) => l + '-' + [...rows[l]].sort().join(',')).join(';'));
    return h('table', { class: 'cbt-matrix' },
      h('tr', {}, h('th'), [...RIGHT_LABELS.slice(0, right)].map((r) => h('th', {}, r))),
      [...LEFT_LABELS.slice(0, left)].map((l) => h('tr', {}, h('th', {}, l), [...RIGHT_LABELS.slice(0, right)].map((r) => {
        const box = h('input', { type: 'checkbox', 'aria-label': `${l} matches ${r}`, checked: rows[l] && rows[l].has(r), onchange: () => {
          rows[l] = rows[l] || new Set();
          if (box.checked) rows[l].add(r); else rows[l].delete(r);
          write();
        } });
        return h('td', {}, box);
      }))));
  }
  return h('p', { class: 'muted' }, 'This question cannot be answered online.');
}

// The on-screen keypad of the NTA screen: the device keyboard is not used, so a phone shows no keyboard either.
function numberPad(it, cur, set) {
  const integer = it.qtype === 'integer';
  const show = h('input', { type: 'text', class: 'cbt-num', readonly: true, value: cur, 'aria-label': 'Your answer', placeholder: '' });
  const press = (k) => {
    let v = T.draft || '';
    if (k === 'back') v = v.slice(0, -1);
    else if (k === 'clear') v = '';
    else if (k === '-') v = v.startsWith('-') ? v.slice(1) : '-' + v;
    else if (k === '.') { if (!v.includes('.')) v += (v === '' || v === '-' ? '0.' : '.'); }
    else if (v.replace('-', '').replace('.', '').length < 12) v += k;
    set(v);
  };
  const key = (label, k, cls) => h('button', { type: 'button', class: 'cbt-key ' + (cls || ''), disabled: integer && k === '.', onclick: () => press(k) }, label);
  return h('div', { class: 'cbt-pad' }, show,
    h('div', { class: 'cbt-keys' },
      key('Backspace', 'back', 'wide'),
      ['7', '8', '9', '4', '5', '6', '1', '2', '3', '0'].map((d) => key(d, d)),
      key('.', '.'), key('−', '-'),
      key('Clear All', 'clear', 'wide')),
    h('div', { class: 'hint' }, integer ? 'Enter a whole number.' : 'Enter a number; up to two decimal places are checked.'));
}

/* ---------------- the result ---------------- */

async function viewResult(tid) {
  clearInterval(listTimer);
  try { showResult(await api('GET', `/api/cbt/s/tests/${tid}/result`), false); } catch (e) { alert(e.message); viewList(); }
}

const VERDICT = { correct: 'Correct', partial: 'Partly correct', wrong: 'Wrong', blank: 'Not answered', extra: 'Not counted (more than needed)', nokey: 'Not counted' };

function showResult(r, auto) {
  const c = r.counts;
  const parts = [brand(), h('div', { class: 'card stack' },
    h('div', { class: 'small muted' }, r.test.name + (auto || r.auto_submitted ? ' · submitted when the time ended' : '')),
    h('div', { class: 'cbt-score' }, String(r.score), h('small', {}, '/ ' + r.test.max_marks)),
    r.rank ? h('div', {}, h('strong', {}, `Rank ${r.rank}`), ` of ${r.out_of}`) : h('div', { class: 'small muted' }, 'Ranks come out when the test ends for everyone, at ' + timeText(r.test.ends_at) + '.'),
    h('div', { class: 'cbt-stats' },
      h('div', {}, h('b', {}, c.correct), h('span', {}, 'Correct')), h('div', {}, h('b', {}, c.partial), h('span', {}, 'Partly')),
      h('div', {}, h('b', {}, c.wrong), h('span', {}, 'Wrong')), h('div', {}, h('b', {}, c.blank + (c.extra || 0)), h('span', {}, 'Not answered'))),
    h('table', { class: 'cbt-table cbt-subj' }, h('tr', {}, h('th', {}, 'Subject'), h('th', { class: 'num' }, 'Marks'), h('th', { class: 'num' }, 'Correct'), h('th', { class: 'num' }, 'Wrong')),
      r.subjects.map((s) => h('tr', {}, h('td', {}, s.subject), h('td', { class: 'num' }, `${s.score} / ${s.max}`), h('td', { class: 'num' }, s.correct + s.partial), h('td', { class: 'num' }, s.wrong)))),
    h('button', { class: 'btn', onclick: viewList }, 'Back to my tests'))];
  if (r.review) {
    FIGURE_BASE = r.fig_base + 'f';
    const list = r.review.map((q) => {
      const passage = q.passage && r.passages[q.passage];
      return h('div', { class: 'cbt-review' },
        h('div', { class: 'spread' }, h('strong', {}, `Question ${q.number}`), h('span', { class: 'verdict ' + q.result }, `${VERDICT[q.result] || ''} · ${q.marks > 0 ? '+' : ''}${q.marks}`)),
        passage ? passageNode(passage.text, passage.figure ? r.fig_base + passage.figure : null) : null,
        q.figure && q.figure_whole ? wholeQuestionImg(r.fig_base + q.figure, q.text) : mathText(q.text),
        q.figure && !q.figure_whole ? figureImg(r.fig_base + q.figure, q.figure_scale || 60) : null,
        q.qtype === 'assertion_reason' ? arNode(q.assertion, q.reason) : null,
        q.qtype === 'matrix' ? matrixNode(q.left || [], q.right || []) : null,
        (q.options || []).some(Boolean) ? h('ol', { type: 'A', class: 'small' }, q.options.map((o) => h('li', {}, mathText(o, 'span')))) : null,
        h('div', { class: 'small' }, 'Your answer: ', h('strong', {}, q.given || '—'), ' · Correct answer: ', h('strong', {}, q.answer || '—')),
        q.solution || q.solution_figure ? h('div', { class: 'solution' }, h('strong', {}, 'Solution: '), mathText(q.solution, 'span'),
          q.solution_figure ? figureImg(r.fig_base + q.solution_figure, 60, 'Solution figure') : null) : null);
    });
    parts.push(h('div', { class: 'card' }, h('h2', {}, 'Answers and solutions'), list));
  } else if (r.closed === false) {
    parts.push(h('p', { class: 'small muted' }, 'The answers and solutions show here after the test ends for everyone.'));
  }
  put(app, h('div', { class: 'cbt-wrap' }, parts));
  window.scrollTo(0, 0);
}

viewList();
