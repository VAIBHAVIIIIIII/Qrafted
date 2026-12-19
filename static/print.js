'use strict';
(async function () {
  const root = document.getElementById('root');
  const params = new URLSearchParams(location.search);
  let paper, tpl, me;
  if (params.get('firstpage')) {  // a test print of a saved first page, filled with sample details
    try {
      const [fp, t] = await Promise.all([api('GET', '/api/first-pages/' + encodeURIComponent(params.get('firstpage'))), api('GET', '/api/print/template')]);
      document.title = 'Test print: ' + fp.name;
      const sample = { title: 'Unit test 3', assembled: true, test_type: 'Weekly test', batch: 'Batch A', duration: '3 hours',
        exam_date: new Date(Date.now() + 19800000).toISOString().slice(0, 10), total_marks: 300, subject: 'Physics, Chemistry, Mathematics' };
      root.append(h('div', { class: 'toolbar' },
        h('button', { type: 'button', onclick: async () => { await document.fonts.ready; window.print(); } }, 'Print or save as PDF'),
        h('span', { class: 'hint' }, 'Sample details. Hold the print against your own first page to check the boxes line up.')),
        h('div', { class: 'page' }, photoFirstPageNode(fp, sample, t)));
    } catch (e) {
      root.append(h('p', { style: 'padding:2rem;font-family:sans-serif' }, e.status === 401 ? 'Sign in to Qrafted first, then open this page again.' : e.message));
    }
    return;
  }
  try {
    // ?exam=<id>: the admin's assembled exam paper (all subjects in order); ?paper=<id>: one subject's paper
    [paper, tpl, me] = await Promise.all([
      params.get('exam')
        ? api('GET', '/api/exams/' + encodeURIComponent(params.get('exam')) + '/paper')
        : api('GET', '/api/papers/' + encodeURIComponent(params.get('paper') || '') + '?print=1'),
      api('GET', '/api/print/template'),
      api('GET', '/api/me')]);
  } catch (e) {
    root.append(h('p', { style: 'padding:2rem;font-family:sans-serif' }, e.status === 401 ? 'Sign in to Qrafted first, then open this page again.' : e.message));
    return;
  }
  document.title = paper.title;
  // saved first pages of the paper's exam (a photo with boxes); the exam's own choice is picked first
  const domain = paper.exam_domain || '';
  const fps = (await api('GET', '/api/first-pages?domain=' + encodeURIComponent(domain)).catch(() => ({ first_pages: [] }))).first_pages;
  const chosen = paper.first_page_id || (paper.exam && paper.exam.first_page_id) || null;
  const keyParam = params.get('key');
  const state = {
    part: keyParam === 'only' ? 'key' : keyParam === '1' ? 'both' : 'paper',  // what to print
    solutions: false,
    layout: ['one', 'two'].includes(params.get('layout')) ? params.get('layout') : tpl.layout,
    firstPage: params.get('first') !== '0',
    ownPage: tpl.own_page,
    fp: fps.some((f) => f.id === chosen) ? chosen : null,  // null: the simple first page
    subjectPage: params.get('subjectpage') !== '0',
  };
  const page = h('div', { class: 'page' });
  const isAdmin = me.user && me.user.admin;

  const select = (value, options, onchange, label) => h('label', {}, label,
    h('select', { onchange: (e) => { onchange(e.target.value); draw(); } },
      options.map(([v, text]) => h('option', { value: v, selected: v === value }, text))));
  const check = (value, label, onchange) => h('label', {},
    h('input', { type: 'checkbox', checked: value, onchange: (e) => { onchange(e.target.checked); draw(); } }), label);
  const toolbar = h('div', { class: 'toolbar' },
    h('button', { type: 'button', onclick: async () => { await document.fonts.ready; window.print(); } }, 'Print or save as PDF'),  // maths fonts first
    select(state.part, [['paper', 'Question paper'], ['both', 'Paper and answer key'], ['key', 'Answer key only']], (v) => { state.part = v; }, 'Print '),
    select(state.layout, [['one', 'One column'], ['two', 'Two columns']], (v) => { state.layout = v; }, 'Layout '),
    check(state.firstPage, 'First page', (v) => { state.firstPage = v; }),
    fps.length ? select(String(state.fp || ''), [['', 'Simple first page'], ...fps.map((f) => [String(f.id), f.name])],
      (v) => { state.fp = v ? Number(v) : null; }, 'Which ') : null,
    check(state.ownPage, 'First page on its own sheet', (v) => { state.ownPage = v; }),
    paper.sections.some((x) => x.subject) ? check(state.subjectPage, 'Each subject on a new page', (v) => { state.subjectPage = v; }) : null,
    check(state.solutions, 'Solutions in the key', (v) => { state.solutions = v; }),
    isAdmin ? h('a', { class: 'tool-link', href: '/#/admin/print', target: '_blank', rel: 'noopener' }, 'Edit the first page') : null,
    h('span', { class: 'hint' }, 'In the print dialog choose "Save as PDF" as the destination.'));
  root.append(toolbar, page);

  function questionNode(it, no) {
    const whole = it.figure_url && it.figure_whole;  // the question printed as a picture: it alone, full width
    const body = whole ? h('div', { class: 'body' }, wholeQuestionImg(it.figure_url, it.text)) :
      h('div', { class: 'body' }, mathText(it.text, 'div', 'text'),
        it.qtype === 'assertion_reason' ? arNode(it.assertion, it.reason) : null,
        it.figure_url ? figureImg(it.figure_url, it.figure_scale, 'Figure for question ' + no) : null);
    if (it.qtype === 'matrix') {
      body.append(matrixNode(it.left, it.right), h('div', { class: 'blank' }, 'Answer: ________________'));
    } else if (it.qtype === 'subjective') {
      if (it.marks) body.append(h('div', { class: 'marks-note' }, `[${it.marks} marks]`));
    } else if (!NO_OPTIONS.includes(it.qtype)) {
      // short options sit two to a row; long ones (or ones in a narrow column) one per row
      const long = it.options.some((o) => String(o).length > (state.layout === 'two' ? 18 : 34));
      body.append(h('ul', { class: 'opts' + (long ? ' long' : '') }, it.options.map((o, i) =>
        h('li', {}, h('span', {}, '(' + 'ABCD'[i] + ')'), mathText(o, 'span')))));
    } else {
      body.append(h('div', { class: 'blank' }, 'Answer: ________________'));
    }
    return h('div', { class: 'q' }, h('div', { class: 'no' }, no + '.'), body);
  }

  // The questions, in one or two columns. A .keep block never splits: a section's heading goes with its first
  // question, and a paragraph with its first question. A question, a matrix table and a figure never split either.
  // An assembled exam prints each subject as its own block, and each subject after the first starts on a new page.
  function questionsNode(keyRows) {
    const all = h('div', { class: 'qs-all' });
    let box = null;
    const newBlock = (subjectName) => {
      const block = h('div', { class: 'subject-block' + (state.subjectPage ? ' new-page' : '') },
        subjectName ? h('h2', { class: 'subject-head' }, subjectName) : null);
      box = h('div', { class: 'qs layout-' + state.layout });
      block.append(box);
      all.append(block);
    };
    let n = 0, subject = null;
    for (const sec of paper.sections) {
      if (!sec.items.length) continue;
      if (!box || (sec.subject && sec.subject !== subject)) {  // an assembled exam: each subject opens with its own heading
        subject = sec.subject || null;
        newBlock(subject);
      }
      const secNode = h('section', { class: 'sec' });
      let pending = h('div', { class: 'keep' },
        h('h2', {}, sec.name + ' (' + SECTION_TYPE[sec.qtype] + ')'),
        h('div', { class: 'rule' }, (sec.instructions ? sec.instructions + ' ' : '') + marksLine(sec) + '.'));
      secNode.append(pending);
      const place = (node, container) => { if (pending) { pending.append(node); pending = null; } else container.append(node); };
      let group = null, groupId = null;
      for (const it of sec.items) {
        n += 1;
        if (it.passage_id) {
          if (groupId !== it.passage_id) {  // a paragraph is printed once, above its questions
            const ps = sec.passages[String(it.passage_id)];
            groupId = it.passage_id;
            group = h('div', { class: 'pgroup' });
            const para = passageNode(ps.text, ps.figure_url);
            if (pending) pending.append(para);
            else { pending = h('div', { class: 'keep' }, para); group.append(pending); }
            secNode.append(group);
          }
          place(questionNode(it, n), group);
        } else {
          group = null; groupId = null;
          place(questionNode(it, n), secNode);
        }
        keyRows.push({ no: n, subject: sec.subject, answer: it.answer, solution: it.solution, figure: it.solution_figure_url, ai: it.solution_ai });
      }
      box.append(secNode);
    }
    return all;
  }

  // A formula wider than its column (a long reaction or fraction can't wrap) is shrunk to fit, never let out of
  // the page. Pictures and tables are held to the column by the stylesheet.
  function fitWide() {
    page.querySelectorAll('.qs .katex').forEach((k) => {
      k.style.fontSize = '';
      const box = k.closest('li, td, .passage, .body');
      if (!box) return;
      const room = box.clientWidth - (k.closest('li') ? 34 : 0);
      const wide = k.getBoundingClientRect().width;
      if (room > 0 && wide > room) k.style.fontSize = Math.max(30, Math.floor((room / wide) * 100)) + '%';
    });
  }

  function keyNode(keyRows, separate) {
    const head = ['Q.', 'Answer'].concat(state.solutions ? ['Solution'] : []);
    const rows = [];
    let subject = null;
    for (const r of keyRows) {
      if (r.subject && r.subject !== subject) {
        subject = r.subject;
        rows.push(h('tr', { class: 'key-subject' }, h('th', { colspan: head.length }, subject)));
      }
      rows.push(h('tr', {},
        h('td', {}, r.no), h('td', {}, r.answer),
        state.solutions ? h('td', {}, r.ai && r.solution ? h('em', { class: 'unverified' }, '[AI draft, unverified] ') : null,
          mathText(r.solution || ''), r.figure ? h('img', { class: 'fig', src: r.figure, alt: 'Picture in the solution to question ' + r.no }) : null) : null));
    }
    const date = longDate(paper.exam_date || (paper.exam && paper.exam.exam_date));
    return h('section', { class: 'key' + (separate ? ' separate' : '') },
      h('h2', {}, 'Answer key: ' + paper.title),
      h('div', { class: 'key-meta' }, [paper.batch, date, 'Maximum marks ' + paper.total_marks].filter(Boolean).join(' · ')),
      h('table', {}, h('thead', {}, h('tr', {}, head.map((t) => h('th', {}, t)))), h('tbody', {}, rows)));
  }

  function draw() {
    page.replaceChildren();
    const keyRows = [];
    const questions = questionsNode(keyRows);  // also numbers the questions for the key
    if (state.part !== 'key') {
      const fp = state.fp && fps.find((f) => f.id === state.fp);
      if (state.firstPage && fp) page.append(photoFirstPageNode(fp, paper, tpl));
      else if (state.firstPage) page.append(firstPageNode(tpl, paper, { ownPage: state.ownPage }));
      else {
        page.append(h('header', { class: 'paper-head' },
          h('h1', {}, paper.title),
          h('div', { class: 'meta' },
            h('span', {}, paper.subject + ', ' + paper.batch + (paper.exam_date ? ', ' + paper.exam_date : '')),
            h('span', {}, 'Maximum marks: ' + paper.total_marks),
            h('span', {}, 'Time: ' + (paper.duration || (paper.exam && paper.exam.duration) || tpl.duration || '____________')))));
      }
      page.append(questions);
    }
    if (state.part !== 'paper') page.append(keyNode(keyRows, state.part === 'both'));
    requestAnimationFrame(fitWide);
    if (document.fonts) document.fonts.ready.then(fitWide);
  }
  window.addEventListener('beforeprint', fitWide);
  draw();
})();
