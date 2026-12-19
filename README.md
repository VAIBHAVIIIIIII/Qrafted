<a href="https://github.com/VAIBHAVIIIIIII"><img src="sketch.svg" width="100%" alt="Qrafted — can we skip repeated questions? Back to Vaibhavi’s sketchbook"/></a>

## Qrafted

**What to explore first:** [Quick start](#run-it) · [Tiers](#tiers-what-each-institute-gets) · [PYQ desk](#the-pyq-desk-filling-the-shared-library) · [Paper patterns](#paper-patterns) · [Generator rules](#the-rules-the-generator-follows) · [Deployment](#deploying)

| Paper creation | Question curation | Institute operations |
| --- | --- | --- |
| Topic and difficulty-aware generation, no-repeat rules, exam patterns | Banks per exam and subject, shared PYQ library, reviewed AI reading of whole papers | Separate institute data, tiers and exam licences, roles, online tests, backups |

To run the test suite: `python3 -m unittest discover tests`. Install `pypdf` and `pillow` to exercise the PDF and image paths.

A web app for a JEE coaching institute. Each subject teacher keeps a private question bank for their
batch, picks topics and a paper format, and Qrafted builds a balanced paper that avoids repeating
questions. Phase 1: workspaces and logins, question bank, paper formats, generator with the no-repeat
rule, replace-a-question, print/PDF export. Phase 2: add questions from a PDF or a photo, read by Gemini
and reviewed by the teacher before they enter the bank.

## Run it

Needs Python 3.9 or newer. The app itself needs no packages. Reading PDFs needs one small one:

    pip install pypdf         # splits a PDF into a few pages per Gemini call
    pip install pillow        # compresses figures (works without it, but stores them as uploaded)
    export GEMINI_API_KEY=... # turns on Gemini: difficulty tags, and reading PDFs and photos
    python3 seed_demo.py     # optional: the institute "demo" with demo teachers and practice questions
    python3 server.py        # http://127.0.0.1:8000  (owner panel: http://127.0.0.1:8000/owner)

`GEMINI_MODEL` overrides the model (default `gemini-3.5-flash-lite`). Without a key the app works
as before except that a question has to be given an easy/medium/hard level by hand.

On the first run the server prints the **platform owner** password once (username `owner`; set
`QRAFTED_OWNER_PASSWORD` before the first run to choose it). The owner creates institutes at `/owner`; each new
institute gets a first admin account whose password is shown once there. `seed_demo.py` creates the institute
`demo` itself and prints its admin password (or uses `QRAFTED_ADMIN_PASSWORD`). Demo teachers `phys.a`,
`maths.a`, `phys.b` use the password `demo-pass-1`; delete or reset them before real use.

The page loads KaTeX (formulas) and fonts from public CDNs, so the browser needs internet. For an
offline lab, download KaTeX into `static/vendor/` and change the links in `index.html` and `print.html`.

## Institutes, licences and the owner

Qrafted is hosted for many coaching institutes. Each institute's data lives in its own files and nothing
else ever opens them:

    data/control.db                          institutes, licences, exam entitlements, owner accounts, usage counters
    data/institutes/<code>/qrafted.db        that institute's users, banks and papers
    data/institutes/<code>/figures/          its figures
    data/institutes/<code>/uploads/          its PDFs and photos waiting for review

`QRAFTED_DATA` moves the whole `data/` folder. At sign-in the institute comes from the subdomain when
`QRAFTED_DOMAIN` is set (`sunrise.example.com` is the institute `sunrise`); without a subdomain it is
`QRAFTED_INSTITUTE`, or the only institute on the server. Sign-in asks only for the username and password. The session
cookie names the institute, and every request opens only that institute's file.

**Logo.** The sign-in page, the top bar and the student test screen show the logo the institute's admin uploads under
Admin, Printing; until then they show the Qrafted logo (`static/brand/logo.png`).

## Tiers: what each institute gets

Besides its licensed exams (the package), every institute has a tier, set by the owner at `/owner` (New institute or
Licence):

| Tier | Features |
| --- | --- |
| Starter | Make papers: papers and scheduled tests from the PYQ library of its licensed exams |
| Standard | Starter, plus Add questions: its own banks, typing and uploading papers, notes and books |
| Pro | Standard, plus Online tests (CBT) and Results and analysis (results panel, student analysis, rank lists, marks over time) |

The owner can tick single features on or off; the tier then shows as Custom. The server refuses anything that is off
(`FEATURE_ROUTES` in `server.py`, code `feature_off`) and the screens hide its links. Students cannot sign in to online
tests when they are off. Institutes from before tiers keep every feature (Pro). The licence keeps the features
themselves (`licences.features`), so moving features between tiers later changes no institute by surprise.

## Exam domains, banks and permissions

- **Exam domains:** JEE Main, JEE Advanced, MHT CET, NEET, HSC board (Maharashtra) and CBSE board. Each has its own
  question bank per subject (JEE Main Physics, NEET Physics, ...), its own built-in paper pattern and its own batches.
  Board topics are the Class XII topics of MHT CET (HSC) and of JEE Main or NEET (CBSE); check them against the boards.
- **Head admin** (`role = admin`): everything, and makes the exam admins. **Exam admins** (`exam_admins`): everything in
  their exams' banks, batches and exams, and give the permissions there. They see only their own exam's staff, never the
  head admin's or other exam admins' accounts, and cannot change staff who also work in another exam's banks.
- **Banks are made for you:** one per subject of every exam on the licence (JEE Main Physics, NEET Biology, ...).
- **Permissions per bank** (`grants`), in any combination: add and delete questions, review new questions, review papers,
  generate papers, print. Each person's screens show only what they may do.
- **Question review.** Questions added by someone without the review permission wait as "pending" and stay out of papers
  until a reviewer approves them, or returns them with a note (the adder fixes them and they wait again). Reviewers can
  **star** a question: a starred question always counts as fresh, even after it was used.
- **Paper review.** The paper maker sends a draft for review; a reviewer approves it (which finalizes it) or returns it
  with a note. Nobody finalizes a paper they made themselves (admins excepted). Finalizing requires the requested
  number of questions (or paragraphs) in each section and answers for every objective question. The draft lists blockers;
  a deliberately shorter paper must be made with the shorter counts. Older drafts with custom counts may need to be remade.
- **Final papers are fixed.** Approval preserves the institute's question text, figures, and answer key as issued, so
  later edits to the bank only affect drafts and future papers. Existing finals are preserved as they appear when the app
  is upgraded; versions already changed before the upgrade cannot be reconstructed. Licensed PYQ access is unchanged.
- **Printing is never implied:** only admins and people given the print permission see print buttons or open the print
  page, and they print finalized papers.
- **Batches.** Question states are kept per batch (`question_usage`). A paper (and an exam) can be for several batches:
  a question any of them has had counts as used, and finalizing counts it for each of them.
- **Several topics.** A question can carry extra topics (`question_topics`): it shows and is drawn under each.
- **Older databases** move over at start-up: each old workspace becomes a bank (its exam is set later under Admin,
  Banks), its teacher keeps every permission on it, and its question states become its batch's.

**Question types:** single correct (optionally marked numerical or factual/theory), multiple correct, integer type,
numerical value, matrix match, assertion and reason (the four standard options are added), descriptive (theory, with
optional marks), and paragraphs. **Bank filters:** topic, type and difficulty; under "Advanced filters"
the state for chosen batches, source and PYQ year, starred, kind, figure, solution, how the topic and difficulty were
tagged, times used, who added it and when, and questions with several topics.

**Figures and chemistry.** A figure's width is a share of the text width, so it keeps its place and proportions on a
phone, a laptop, a computer-based-test screen and paper. A figure can sit inside the text with `[[fig:<id>|<width %>]]`
("Insert picture in the text" in the question form). Drawings are stored as lossless PNG, photos as JPEG. Word files
keep each picture where it stands, with Word's width; EMF/WMF drawings (ChemDraw structures, equation objects) are
converted with LibreOffice (`soffice` on the server; without it they are skipped and counted). Chemistry formulas use
KaTeX's mhchem: `$\ce{H2SO4}$`, `$\ce{CH3-CH2-OH}$`.

**Schedule.** Admin, Exams, "Upload schedule" takes a CSV with the columns name, date, batches, format, subjects and
optionally duration (several batches or subjects separated by `|`); each row becomes an exam. Each paper maker's "Make a
paper" then offers the exam papers they still have to make.

**Printing an exam.** The Printing page lists the schedule's exams by date with each subject: a subject can be printed as
soon as its reviewer finalizes it. When the last subject is finalized, the full paper (subjects in order, one answer key)
goes to everyone with the print permission on the exam's banks by itself. Returning a section takes the exam back from
printing. Reminders 7 days, 2 days and 1 day before go to
whoever still has to make a section's paper, and to its paper reviewers when a draft waits for them; two days before,
an exam whose sections are all in but that is not sent yet reminds its admins to send it.

**Gemini key.** Put `GEMINI_API_KEY=...` in a `.env` file next to `server.py` (copy `.env.example`; `.env` is never
committed), or in `/etc/qrafted/env` on the server. `GEMINI_MODEL` picks the model.

**Measuring AI tagging.** `python3 tools/eval_tagging.py --file checked.csv [--models a,b] [--runs 2]` compares topic and
difficulty tags with questions your teachers have checked, per model.

**Roles.** The platform owner manages institutes and licences and sees licence and usage numbers only, never
questions or papers. The institute admin manages teachers, workspaces and formats and sees finalized papers.
A teacher sees only their own workspaces.

**Package.** The owner picks one of four packages for each institute; it decides the exams and the paper
patterns:

| Package | Exams | Paper patterns |
|---|---|---|
| Full access | the exams the owner ticks (all four by default) | the exams' built-in patterns, plus the institute's own custom patterns |
| JEE (Main + Advanced) | `JEE_MAIN`, `JEE_ADV` | JEE Main and JEE Advanced only; the admin cannot add patterns |
| MHT CET | `MHT_CET` | MHT CET (standard) only; the admin cannot add patterns |
| NEET | `NEET` | NEET only; the admin cannot add patterns |

Institutes created before packages existed are Full access.

**Licence.** Each institute has a billing plan, its package and exams, a last paid day `valid_until` and a status. The server checks it on every request (dates in
Asia/Kolkata):

| When | What works |
|---|---|
| until `valid_until` + `grace_full_days` (default 0) | everything; a renewal banner shows from 30 days before `valid_until` |
| the next 7 days | read-only: view, print and export ("Export my questions" on a workspace); no new questions, papers or uploads |
| after that, or when the owner suspends it | locked: sign-in shows only a renewal message. The data is kept for `retention_days` (default 90) |

The owner extends a licence at `/owner` ("Extend 1 year" counts from `valid_until`, or from today when it has
already run out) or edits any field. Every change is logged with who made it.

**Monthly test limit.** "Tests a month per exam" on the licence caps how many finished tests each exam may have in a
calendar month (IST). A test counts once, when its first paper is finalized: the subject papers of one scheduled test
count as one, and a paper made without a test counts alone. Drafts never count. New institutes start at 20;
institutes from before the limit have none until the owner sets one; empty or 0 means no limit. Past the limit,
finalizing (or approving) a paper is refused with a message, and from 3 left a banner tells the institute. The owner
list shows each institute's count for the month.

**Moving the old single-institute data.** `python3 tools/migrate_to_institutes.py` copies `data/qrafted.db`
(with SQLite's online backup), `data/figures/` and `data/uploads/` into the institute `demo` and gives it a one-year
licence for all exams. Everyone then signs in with institute code `demo` and their old username and password.
The old files are left in place for you to move somewhere safe. Options: `--slug`, `--name`, `--valid-until`, `--exams`.

## Syllabus and topics

- **The master syllabus** lives in `syllabus/physics.txt`, `chemistry.txt`, `mathematics.txt` and `biology.txt`:
  chapter, topic, the exams that include the topic (M = JEE Main, A = JEE Advanced, C = MHT CET, N = NEET) and its
  keywords. `syllabus/SOURCES.md` names the official documents they come from, with checksums, and lists what to
  verify (mainly the MHT CET Std XII tags). At start-up the server compiles the files into `data/syllabus.db`.
  Edit the files and restart to change the list; no institute can change it.
- **An institute's topics follow its exams.** Each institute gets the subjects and topics of the exams on its
  licence, grouped by chapter. When the owner adds an exam, its topics appear on the next request; when an exam is
  removed, its topics are kept for the questions already in them but can no longer be chosen.
- **Custom topics.** The admin can add the institute's own topics (with an optional chapter) and remove them while
  they are empty. Syllabus topics cannot be renamed or removed.
- **Review questions.** Pending and returned questions, including old Unsorted questions, are kept out of View bank.
  To approve an Unsorted question, choose a real topic first. Pending uploads can also be reopened from Review.
- **Upload topics.** Use the closest related topic offered in the destination bank when the source topic is absent.
  When several topics fit, one question carries all those tags in its subject bank. Use `|` between named topics
  in a CSV. If the matcher has no related topic, leave it for review rather than choosing one at random.

## Deleting many questions

In "View bank", tick the questions to delete (Select all ticks every question the filters show, not only the
loaded page; Select none clears) and press "Delete selected". The app says how many it will delete first. A
question in a finalized paper stays (that paper is kept in the history). A question in a draft paper stays too,
unless you tick "Also delete the draft papers", which deletes those drafts with it.

## PYQ library

- **One shared file, read-only.** Past-year questions live once in `data/library.db` (figures in
  `data/library/figures/`). Each request attaches it read-only; institutes cannot change it and never get a copy.
  Each question has a syllabus topic, the exams whose papers it comes from, and a note such as
  "JEE Main 2024, 27 Jan, shift 1".
- **Who sees what.** A teacher sees the library questions of their institute's exams in their subject's syllabus
  topics (the "PYQ library" tab). While the licence is read-only, the library cannot be browsed or drawn on.
- **In papers.** "Also use the PYQ library" on "Make a paper" draws library questions alongside the teacher's own,
  with the same rules: fresh first, no repeat until the topic's round runs out (one round for the bank and library
  together), the same replace and set-aside rules, paragraphs as whole units. A paper item records whether it is a
  bank question or a library question. Which library questions a batch has used is kept in that institute's file
  (`library_usage`), so every batch has its own state. A library question whose text is already in the teacher's
  bank is not drawn twice.
- **Licence ends, library goes.** When the licence is read-only or locked, library questions are hidden in every
  paper (old ones included) behind a placeholder, with their answers, solutions and figures; they come back on
  renewal.
- **The owner's library screen.** At `/owner`, under "PYQ library": browse every library question (filter by
  subject, exam, year or text), "Add a question" (one at a time, with an optional diagram; the form stays open for
  the next one), "Upload a file" (an official past-paper PDF, which Gemini reads in the background with the paper's diagrams,
  listing what it could not complete under "Papers being read"; an "Export questions" zip from a bank; or the CSV or
  JSON below; the subject, exams, year and paper fill what the file leaves out; a PDF needs GEMINI_API_KEY and
  poppler-utils), and tick questions to delete them (Select all, Select none, Delete selected). A library question that an
  institute's paper already uses is kept, so old papers still open.
- **Loading (platform owner).** `python3 tools/library_load.py --file pyq.csv --subject physics --exams JEE_MAIN
  --ref "JEE Main 2024" --year 2024 --shift "27 Jan shift 1" [--figures folder]`. Entries may name a
  `solution_figure`. CSV columns as for the bank import plus
  `topic` (a topic id from `syllabus/*.txt`, a topic name, or empty to match by keywords; rows the matcher is not
  sure about are refused). Paragraphs are loaded from JSON (see the tool's help). A question already in the library
  is not added again; the new exam is added to its list. `--summary` prints the counts, which the owner panel also
  shows.

## Paper patterns

The exam patterns are built in (`patterns.py`) and kept up to date in every institute at each start; admins cannot
change or delete them. Each pattern describes one subject's part of a paper.

- **JEE Main:** 20 single correct and 5 numerical, +4 / -1.
- **JEE Advanced:** one pattern with five sections (single correct, one or more correct, numerical value, matching
  list, paragraphs). A **preset** fills the sections, counts and marks of an official paper (2022 to 2025, Paper 1
  and Paper 2, taken from the instruction pages of the papers at jeeadv.ac.in; each is 60 marks per subject).
  Each section can be **switched off**; its questions go to the sections still on, in proportion to their sizes, so
  the paper keeps its number of questions (a paragraph counts as two). An exam fixes the preset and the sections
  for every subject.
- **NEET:** 45 single correct per subject (Biology 90), +4 / -1.
- **MHT CET (standard):** 50 single correct per subject at 1 mark (Mathematics 2 marks; Biology 100 questions), no
  negative marking.

A paper keeps its own copy of the pattern it was made with (only the sections that were on). The two older JEE
Advanced patterns became this one; "JEE Advanced with paragraphs and matching" stays only while an exam uses it.

## Exams, reminders and the full paper

- **The admin schedules an exam** (Admin, Exams): a name, a date, a batch, one paper format, and the subject
  sections (the batch's workspaces, each with its teacher) in the order they appear in the paper.
- **Teachers see "Your exams"** on their start page. "Make paper" opens Make a paper with the exam chosen and the
  format fixed to the exam's. **Finalizing that paper submits it** to the admin; a section takes one paper. The
  admin can return a section with a note, and the teacher makes a new one.
- **Progress.** The admin sees which sections are in or pending (and whether drafts exist), and gets a note for each
  submission.
- **The full paper.** When every section is in, "Open the full paper" puts the finalized subject papers together:
  subjects in order (the arrows reorder them), each with its heading and its sections, question numbers running
  straight through, paragraphs and matrix questions whole, one answer key. It prints from the same print page. The
  admin sees only finalized papers, never a bank.
- **Reminders** (Asia/Kolkata, from 08:00): 7 days before the exam (or as soon as an exam is set inside that week)
  every teacher with a missing section is reminded and each admin gets a summary; on the day before (or on the day
  itself if the day before was missed) once more. Each reminder is written to `reminder_log` under a unique key
  before it is sent, so it goes out once however often the job runs. The server runs the job every 15 minutes
  (`QRAFTED_REMINDER_MINUTES`, 0 = off; then use `tools/send_reminders.py` from cron). Only institutes whose
  licence is active get reminders.
- **Channels:** the in-app list ("Notifications" at the top) always; web push to the person's subscribed browsers
  and phones; e-mail (`SMTP_*` settings) when no push got through and the admin has set an address under People.
  Web push uses VAPID keys from `.env` (`python3 tools/vapid_keys.py`) and the system package
  `python3-cryptography`; without them push is off. The browser side of push (service worker, permission prompt)
  arrives with the PWA in phase 7. The server only sends to the browsers' push services (Google, Mozilla, Apple,
  Microsoft).

## Online tests (CBT)

A complete exam can be given as a timed online test that students take on a phone or computer.

- **Students:** the admin adds them to a batch under *Students* by pasting lines of `roll, name` (an optional third
  column is the password). Passwords are shown once, with a CSV to hand out; one can be reset any time.
- **Making a test:** open a complete exam and press *Make an online test*: pick the batches, the start time and the
  length. The paper is copied into the test then (copy it again from the test's page until it starts). Descriptive
  questions are left out because they cannot be marked online.
- **Taking it:** students open `/test` on the institute's address (for example `sunrise.qrafted.in/test`) and sign in
  with roll number and password. The test opens at its start time; students can start until 15 minutes after.
  Each student gets their own question order (sections stay in order, paragraph questions stay together), and each
  picture loads only when its question is opened. The screen follows the NTA computer-based test: candidate name,
  exam, subject and time left at the top; sections on a bar (point at one to see its counts); the palette with the
  five NTA symbols, which can be hidden; Question Paper and Instructions; an on-screen keypad for numerical answers;
  and the NTA buttons Save & Next, Clear, Save & Mark for Review, Mark for Review & Next, Back, Next and Submit, with
  the exam summary table before the final submit. As in the real exam, an answer counts only once it is saved, and
  moving away without saving leaves it out. Saved answers are kept on the device and on the server, so a dropped
  connection loses nothing. The test submits itself when the time ends.
- **Marking:** the answer key never leaves the server. Each answer is marked on submit with the exam's marking
  (negative and partial marks, numerical ranges, matrix match) and the student sees the score at once; the rank and
  the answer review open when the test closes.
- **Results:** *Online tests* lists the tests. A test's page has the scores, rank list (CSV download), subjects,
  topics weakest first, difficulty, accuracy for each question with the most common wrong answer, who did not
  appear, and each student's own report. The institute admin sees every test; an exam admin sees the tests of
  their exams.
- **Load:** `python3 tools/cbt_load_test.py --students 1000` runs a practice test with 1000 simulated students on
  a throwaway copy and prints how long each kind of request took.

## On a phone (the installable app)

- **Install.** Qrafted is a web app that installs to the home screen.
  - Android Chrome: Account, then "Install the app", or the browser menu.
  - iPhone and iPad: Safari, then Share, then "Add to Home Screen".
  - It needs HTTPS (any address other than localhost).
- **The service worker** (`static/sw.js`) keeps only the app's own files: the page, script, styles and icons.
  - It never stores API answers, so questions, papers and names always come from the server.
  - Its cache is named after a hash of those files, so a new version reaches phones on their next visit.
- **Keep me signed in.** A tick box on the sign-in screen.
  - The phone gets a long-lived cookie, valid for up to 60 days without use. When the 12-hour session ends, the
    cookie starts a new one and is swapped for a new secret.
  - An old secret used later means the cookie was copied, so that device is signed out.
  - People see and sign out their devices under Account. The admin sees each person's devices under People and
    can sign them out.
  - Signing out forgets the device. A new password signs out every other device.
- **Reminders as notifications.** Account, then "Turn on notifications". This needs the `VAPID_*` keys on the
  server. On iPhone, the app must be installed to the home screen first.
- **Teacher screens.**
  - A workspace opens on its Home: Make paper, Add questions, View bank, Papers, its exams and the latest reminders.
  - The bank loads only when "View bank" is opened, a page at a time, with a debounced search.
  - Make a paper reads a counts-only endpoint (`/api/ws/<id>/paper-counts`).
  - Printing buttons are hidden on phones; the admin prints on a laptop.
- **Play Store later.** The app can be wrapped as a Trusted Web Activity or with Capacitor. That is not built yet.

## Printing

- **Print page** (`/print?paper=<id>` or `/print?exam=<id>` for an assembled exam). Choose:
  - what to print: the question paper, the paper and answer key, or the answer key only;
  - the layout:
    - one column, full width;
    - two columns with a rule between. A question, a matrix table or a figure never splits, a section heading stays
      with its first question, and a paragraph stays with its first question.
  - whether to print the first page, and whether it gets a sheet of its own.

  Then use "Print or save as PDF".
- **First page** (Admin, Printing). It is saved per institute: the logo, institute name, usual duration and layout,
  general instructions (one per line, numbered for you) and up to 8 extra lines (Name, Roll number...). A live
  preview shows the result.
  - The exam name, date, batch, subjects and maximum marks come from the paper itself. Maximum marks are always
    added up from its sections.
  - An exam can set its own duration.
  - On its own sheet, the first page also lists each section with its question numbers and marks.
- Teachers print their own papers with the same first page, but only the admin can change it. Printing works in
  the read-only week; changing the template does not.

## How it is organised

- **Workspace** = one subject for one batch, owned by one teacher (the admin assigns it).
  A teacher sees only their own workspaces; the admin sees counts and finalized papers, never questions.
- **Paper format** = one subject's part of a paper: sections, question types, counts, marks, negative
  marking, difficulty mix. The admin edits formats; JEE Main style, JEE Advanced style, a JEE Advanced format with paragraph and matrix sections, and a custom
  chapter test are included as starting points. Check them against the current official pattern.
- **Questions** support LaTeX between `$...$`. Types: single correct, multiple correct, numerical,
  and **matrix match** (Column I with 2 to 6 items labelled A, B, C..., Column II with 2 to 6 items labelled
  P, Q, R...; the answer is written like `A-P,Q;B-R;C-S;D-T`). Duplicate question text in one bank is rejected
  (a matrix question counts the columns as part of its text).
- **Paragraph (comprehension) questions.** A paragraph with 1 to 6 questions (single, multiple or numerical).
  The paragraph is one unit: it goes into a paper with all its questions, is used up as one, is set aside
  and replaced as one, and has its own no-repeat cycle. In a paper format, a "Paragraph questions" section
  counts paragraphs, and the marks apply to every question inside.
- **Difficulty** is easy, medium or hard. Choose it yourself, or leave it on "Auto (Gemini)" and the
  Gemini API reads the question and tags it (`difficulty_auto` records where a level came from).
  "Tag difficulties with AI" on the Questions tab tags a whole existing bank, and a CSV row with an
  empty difficulty column is tagged on import.

## The PYQ desk: filling the shared library

The owner fills the PYQ library with the same tools institutes use. On the owner page, **Open the PYQ desk** opens a
workspace (`data/institutes/pyq-desk/`, marked `kind = 'library'` in `control.db`) in a new tab, signed in with a
one-time link that works for two minutes. It has a bank for every subject of every exam, every upload and review tool
below, and a **PYQ library desk** card on its Home page:

- Upload past papers (Add questions, **Many past papers at once**), review them on the **Uploads** page or each review
  screen, and approve them.
- **Publish** copies every approved question not in the library yet into `data/library.db`, with its subject, syllabus
  topic, exam, year and shift (read from the upload's note, such as "JEE Main 2024, 5 April, Shift 2") and its
  diagrams. A question needs a syllabus topic (not a custom topic or Not sorted); the card lists what could not go in.
  The same question already in the library adds its exam to the library copy.
- Institutes see library questions of the exams they are licensed for, as before. A question changed on the desk
  after publishing keeps its library copy; delete the copy on the owner's PYQ library screen and publish again.

The desk is never listed as an institute, never counts as "the only institute on the server", and nobody signs in to
it with a password. It is backed up with the institutes.

## Many past papers at once, and the Uploads page

- **Many past papers at once** (Add questions) takes as many PDFs as you pick, or one .zip of PDFs (up to 40 MB).
  Each paper becomes its own upload, marked as a past paper, with the year, date and shift from its file name
  (`papernames.py`: "JEE-Main_Evening-Shift-2_05-04-2024.pdf" is "JEE Main 2024, 5 April, Shift 2"). From "All
  subjects", each question goes to its own subject's bank. A file name already uploaded to the bank is skipped.
- **Uploads take turns.** At most `QRAFTED_UPLOADS_AT_ONCE` uploads (default 1) are read at once on the server; the
  rest wait in line and say how many are ahead. Closing the page does not stop them.
- **Uploads page** (side menu): every unfinished upload with its reading progress, how many questions are clean and
  how many need a look. **Save all clean** saves the clean questions of every finished upload, with the same rules as
  Save clean on a review screen (`imports.review_concerns`); paragraphs and questions that need a look stay for review.

## Adding questions

"Add questions" opens with these choices: upload a PDF or Word file, many past papers at once, capture a photo, import a CSV, type one question (including matrix match), type a paragraph with its questions, or import an export file.

- **Typed PDF and Word (.docx): read with code, no AI.** If a PDF has a text layer, `parsers.py` reads it:
  numbered questions (`1.`, `Q1.`, `1)`, `(1)`), options `(A)`..`(D)`, `(a)`..`(d)`, `(1)`..`(4)` or `A.`, printed
  `Ans.` and `Sol.` lines, Column I/II matrix questions, "Paragraph for questions 6 and 7" blocks, and section
  instructions ("one or more correct"). An **answer key** ("Answer Key", "1. (b) 2. (c) ...", or a
  `Q.No / Ans` table) and a **solutions section** at the back are matched to questions **by number**; when
  numbering restarts in each exercise, keys are matched exercise by exercise, and a key entry that cannot be
  placed without guessing is left out (the review screen says how many). Word files are read the same way,
  including Word's automatic list numbers, equations (as LaTeX), superscripts, tables and pictures: a picture in a
  question becomes its figure, a picture in a solution becomes the solution picture. Difficulty starts at medium.
  Gemini is asked only for topics the keywords cannot settle, with the question text only. A typed PDF whose
  layout the code cannot follow (too few questions found) goes to Gemini, and a tick box forces Gemini.
- **Scanned PDF.** A PDF without a usable text layer is cut into groups of 3 pages and Gemini reads each group
  once, copying every complete question with its formulas as LaTeX, its printed number, any printed answer and
  solution, and any answer-key entries on the page; those are matched by number across the whole upload.
- **Photo.** On a phone the first button opens the camera. Pictures are shrunk to 1800 px in the browser
  before upload. One photo per page works best: flat, well lit, edges in view.
- **Matrix and paragraphs from PDFs and photos.** Gemini is told to copy matrix questions with both columns and
  to repeat a shared paragraph on each of its questions. Paragraph questions appear on the review screen as one
  block that is saved all together or not at all. Check the columns and the answer pairs there.
- **Review.** Everything lands on a review screen first, with the source pages beside it. The teacher fixes
  anything, fills in missing answers, and saves the ones they trust. Nothing enters the bank without that.
  Existing questions are skipped automatically, including questions already added to the destination subject bank
  since the upload started. Gemini is told never to solve a question, so a missing answer stays empty for the teacher.
- **PYQ or your own.** Each upload is marked "my own questions" or "past-year paper (PYQ)" with an optional
  note such as "JEE Main 2023, 25 Jan, shift 1". The bank can be filtered by it.
- **Unfinished uploads** stay on the Add screen for 30 days: reading can be resumed ("Read the rest") and
  reviewing can be done in several sittings.

Limits to know about:

- **Figures are attached by hand.** Gemini only flags a question that needs a diagram ("Needs a figure"); it
  does not find or cut out the diagram. See Figures below.
- **Always check formulas and options.** Gemini can misread a scan; the review step exists for that.
- **Solutions are never invented.** Imports keep only printed solutions. In the question form, "Draft with
  Gemini" (shown when a key is set) writes a draft from the question text; it is labelled **"AI draft,
  unverified"** in the form, the bank, the teacher's paper view and the printed answer key until the teacher ticks
  "I checked this solution". A solution (text and an optional picture) is shown only on answer keys and to the
  teacher, never on the question paper.
- **CSV** is read with code too: an empty difficulty means medium; `auto` asks Gemini. Optional columns
  `solution_figure` and `solution_unverified` round-trip the export.
- **Free tier.** Gemini's free tier has per-minute and per-day limits, and Google may use free-tier content to
  improve its products (check the current terms). When the per-minute limit is hit, the screen waits 30
  seconds and retries up to 4 times. Switching to a paid key later needs no code change.
- A request to Gemini can take up to two minutes. If you put a reverse proxy in front, raise its timeout.

### Correcting a diagram on an uploaded PDF or photo

In the upload review, choose **Fix diagram crop** (or **Crop diagram from source**) on a question. Trace only the
diagram on the original page, then **Save diagram**. A passage has its own crop button. The paper will use typed
text and the new image, not a screenshot of the whole question. The crop stays in staging until you save the
question to the bank.

For supported objective questions, optionally draw a **Question boundary** around the text, options and diagram,
then choose **Re-read text and options without the diagram**. This sends only the bounded question with the lassoed
region masked to Gemini, if configured. Compare the suggested transcription and choose whether to use it; the
existing fields and answer key do not change automatically. Cropping needs Pillow, and PDF previews need Poppler
(`pdftoppm`). Word and CSV uploads still use the existing image attachment controls.

## Figures

A question can carry one picture: a diagram, graph or circuit. In the question form and on each review card there
is a Figure box with "Take a photo" (opens the camera on a phone) and "Choose an image". Nothing is read from
the picture. It is shrunk in the browser, then compressed again on the server to a JPEG of at most 1200 px on
a white background (transparent PNGs do not turn black) and stored in `data/institutes/<code>/figures/<workspace>/`. Thin
lines come out very slightly softer than in a PNG. The picture shows on the question card, the draft paper and
the printed paper, and travels with the question into backups. A question Gemini flagged as needing a figure is
not pre-selected on the review screen until a picture is attached. A teacher can open only their own
workspace's figures; an admin can open figures that are on finalized papers.

**A question printed as a picture.** Past papers from NTA print many questions as one picture holding the text and
the diagram. When that picture is attached, tick "This picture is the whole question" under it: the question card,
the draft paper and the printed paper then show only the picture, across the full width of the page, the column or
the test screen, and not the typed text as well. The typed text stays with the question for search, topic tagging and
duplicates, and is the picture's description for screen readers. Options and matrix columns show as before.
`tools/load_pyq.py` ticks it by itself when a question has almost no words of its own as text and one wide picture
(it says so in the review note). For questions already in a bank, `python3 tools/mark_whole_figures.py` lists the PYQs
whose picture is as wide as the text, and `--apply` marks them (`--question <ids>` for chosen ones, `--undo` to show
the text again; `--library --question <ids> --apply` in the shared PYQ library, whose loader also takes a
`figure_whole` column).

## Where the questions live, and backups

The live store is one SQLite database per institute (`data/institutes/<code>/qrafted.db`): fast to query, one file, nothing to run.
GitHub is not used as the live store, because question states change with every paper and teachers edit at
the same time. Use it for backups and for loading past-year papers instead.

- `python3 tools/import_questions.py --institute demo --list` shows workspace ids. `--institute demo --workspace 3 --file
  pyq.csv --source pyq --ref "JEE Main 2019 to 2024"` loads a CSV (the same columns as the web import) into one workspace.
- `python3 tools/backup_export.py --institute demo --out backups` writes `questions.json` (single, matrix and paragraph questions) and one CSV per workspace (single and matrix questions; paragraphs live in the JSON). `python3 tools/import_questions.py --workspace 3 --file backups/questions.json` restores a whole workspace including paragraphs. Commit
  that folder (it includes a `figures/` folder) to a **private** repository on a schedule (a cron job or Task Scheduler entry running the
  export, then `git add`, `git commit`, `git push`). CSV columns for matrix questions: `left` and `right`, items separated by `|`.
- Do not commit any database file (`data/control.db`, `data/institutes/`) or upload folder: they hold password hashes and your unreviewed
  uploads. `.gitignore` covers both. If `data/qrafted.db` is already in your repository, remove it
  with `git rm --cached data/qrafted.db` and change the admin password.
- For a copy of the database file itself: `python3 tools/backup_export.py --db-copy /safe/place/qrafted.db`.

**Whole-platform backups** (what the server runs every night, see docs/DEPLOY.md):

- `python3 tools/backup.py` copies every database with SQLite's online backup API (safe while the server runs), plus
  every institute's pictures and uploads, checks them, packs one archive into `QRAFTED_BACKUP_DIR` (default
  `backups/` next to `data/`), runs `QRAFTED_BACKUP_COPY` to copy it off the machine, and keeps the newest archive
  of each of the last 14 days and 8 weeks. `--verify ARCHIVE` checks an archive.
- `python3 tools/restore.py ARCHIVE --data DIR [--institute CODE] [--force]` restores everything or one institute.
  The data it replaces is moved aside, never deleted.
- `python3 tools/export_institute.py --institute CODE --out CODE.zip` writes one institute's readable export
  (questions, pictures, papers, exams, people; no passwords). `--full --out DIR` writes its database and files as an
  archive, to move it to another server.

## Deploying

`sudo bash deploy/install.sh example.com you@example.com` on an Ubuntu server sets up Caddy (HTTPS for the domain and
every institute's subdomain), the systemd service, `/etc/qrafted/env` for secrets, and the nightly backup timer.
The whole guide, including DNS, off-site encrypted copies and a restore drill, is docs/DEPLOY.md.
`GET /api/health` answers `{"ok": true}` for an uptime monitor.

## The rules the generator follows

1. **Balance.** Each section's questions are spread over the chosen topics by the priority the teacher
   gave each topic (equal priority means an even spread), and picked to match the easy/medium/hard
   numbers asked for in step 3. Those numbers start from the format's mix and can be changed per
   section; when a topic has no question of a level left, the nearest difficulty fills in and the
   draft says so. The same draw number on the same bank gives the same paper.
2. **No repeats.** A question joins the "used" list only when a paper is finalized (drafts use nothing).
   Used questions are not picked again until the fresh ones of that topic and question type run out.
   Then the round restarts: every question becomes fresh again except the ones in the paper being finalized.
3. **Replace.** "Replace this question" swaps in a seeded random question of the same topic and type,
   closest in difficulty, fresh ones first, then earlier-replaced ones, never used-up ones and never one
   already rejected in this paper. The rejected question is set aside.
4. **Coming back.** A set-aside question is skipped by normal selection. It returns to fresh after 3
   consecutive finalized papers on its topic in which the teacher requested no replacement. A paper
   that does include a replacement on that topic restarts the count.

## Printing

Open a paper, choose "Print question paper" or "Print with answer key", then use the browser's print
dialog and pick "Save as PDF". Formulas, numbering and page breaks are handled by the print page.

## Security notes

- Passwords are salted PBKDF2. Sessions are HttpOnly, SameSite=Lax cookies that expire after 12 hours.
- All changes require a JSON request, which blocks cross-site form posts.
- Run it behind HTTPS (a reverse proxy such as Caddy or nginx) and set `QRAFTED_SECURE=1` so the
  cookie is marked Secure. Bind to `0.0.0.0` only behind that proxy.
- Each institute's session cookie is `<code>.<token>`, kept on the one host (no Domain attribute). A token is looked
  up only in its own institute's file, and a cookie whose code disagrees with the subdomain is ignored.
- The owner panel uses its own cookie and only `data/control.db`. It can create an institute and reset an institute
  admin's password, and nothing else inside an institute.
- Secrets for reminders live only in the environment: `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `VAPID_SUBJECT`,
  `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_TLS`; `QRAFTED_BASE_URL` makes e-mail links absolute.
- Requests are rate limited per address (sign-ins also per username), with HTTP 429 and `Retry-After`. The limits
  are in docs/DEPLOY.md and can be changed with `QRAFTED_RATE_<RULE>=<requests>/<seconds>`. Behind a proxy on the
  same machine, set `QRAFTED_TRUST_PROXY=1` so the visitor's address is counted (otherwise `X-Forwarded-For` is ignored).
- Nightly backups of every file: see below and docs/DEPLOY.md.

## Files

    server.py       HTTP server and API: institute resolution, licence checks, owner routes
    control.py      the control database: institutes, licences, entitlements, owner accounts, usage
    tenancy.py      where each institute's files live; which institute the running request belongs to
    exporter.py     JSON/CSV/figure exports (backups and the teacher's download)
    engine.py       generation, no-repeat cycles, replace and finalize rules
    ai.py           Gemini calls: difficulty tagging, topic picking (text only), reading PDF pages and photos
    syllabus.py     the master syllabus: parsing, data/syllabus.db, syncing institutes, topic matching
    library.py      the shared PYQ library: read-only attach, pools and usage per workspace, loading
    syllabus/       the master syllabus files and SOURCES.md
    exams.py        exam schedule, sections, submission, assembly, reminders
    printing.py     the first-page template and logo for printed papers
    devices.py      "keep me signed in": rotating, revocable device cookies
    ratelimit.py    per-address and per-username request limits
    backups.py      consistent backups of every file, checks, pruning, copying off, restore
    notify.py       in-app notifications, web push, e-mail fallback
    webpush.py      VAPID and RFC 8291 encryption for web push
    imports.py      uploads: typed or scanned PDF, Word, photos; staging, answer keys, review and save
    parsers.py      reading typed PDFs, Word files and text without AI; answer keys matched by number
    figures.py      pictures attached to questions: checks, JPEG compression, access
    db.py           schema, passwords, default formats
    seed_demo.py    demo data
    static/         the screens (index.html, app.js, print.html, print.js, owner.html, owner.js, style.css),
                    the app files (manifest.webmanifest, sw.js, icons/)
    tools/          backup_export.py, import_questions.py, migrate_to_institutes.py, library_load.py,
                    send_reminders.py, vapid_keys.py, backup.py, restore.py, export_institute.py
    deploy/         install.sh, Caddyfile, nginx.conf.example, systemd units, env.example
    docs/           PLAN.md (the build plan), DEPLOY.md, and one note per phase
    tests/          python3 -m unittest discover tests

## Next

- Payments (Razorpay) are not built: licences are extended in the owner panel. docs/DEPLOY.md says how a webhook would plug in.

- A switch of AI provider (Claude Haiku or another model) if the free tier is too tight.
- Paper history and usage stats, and an optional merge of subject sections into one full paper.
