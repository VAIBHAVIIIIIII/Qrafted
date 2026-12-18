"""Database layer for Qrafted (SQLite, standard library only)."""
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import urllib.parse

import patterns

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("QRAFTED_DB", os.path.join(BASE_DIR, "data", "qrafted.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin', 'teacher')),
    pw_salt TEXT NOT NULL,
    pw_hash TEXT NOT NULL,
    -- for reminders by email when web push does not reach the person (phase 5); '' = none
    email TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at REAL NOT NULL,
    device_id INTEGER  -- set when the session was started by a "keep me signed in" device (phase 7)
);
-- Phase 7: "keep me signed in" devices. Only hashes of the rotating secret are stored.
CREATE TABLE IF NOT EXISTS devices (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL DEFAULT '',
    token_hash TEXT NOT NULL,
    prev_hash TEXT,
    rotated_at REAL,
    created_at REAL NOT NULL,
    last_used_at REAL NOT NULL,
    revoked_at REAL
);
CREATE INDEX IF NOT EXISTS idx_devices_user ON devices (user_id);
CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE
);
-- master_key: the master syllabus subject (physics, chemistry, mathematics, biology), or NULL for a custom one
CREATE TABLE IF NOT EXISTS subjects (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    master_key TEXT
);
-- kind: master = copied from the master syllabus (read-only here), custom = added by the institute,
--       unsorted = holds questions whose topic is not decided yet (never used in a paper).
-- active = 0: a master topic outside the institute's exams (kept for old questions, cannot be picked).
CREATE TABLE IF NOT EXISTS topics (
    id INTEGER PRIMARY KEY,
    subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
    name TEXT NOT NULL COLLATE NOCASE,
    kind TEXT NOT NULL DEFAULT 'custom',
    master_key TEXT,
    chapter TEXT NOT NULL DEFAULT '',
    exams TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    pos INTEGER NOT NULL DEFAULT 0,
    UNIQUE (subject_id, name)
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
-- One workspace = one subject for one batch, owned by one teacher.
CREATE TABLE IF NOT EXISTS workspaces (
    id INTEGER PRIMARY KEY,
    teacher_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
    batch_id INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
    UNIQUE (subject_id, batch_id)
);
CREATE TABLE IF NOT EXISTS templates (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    spec TEXT NOT NULL
);
-- A paragraph (comprehension) shared by several questions. It is picked, used and replaced as one unit.
CREATE TABLE IF NOT EXISTS passages (
    id INTEGER PRIMARY KEY,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    topic_id INTEGER NOT NULL REFERENCES topics(id),
    text TEXT NOT NULL,
    figure_id INTEGER REFERENCES figures(id) ON DELETE SET NULL,
    created_at REAL NOT NULL DEFAULT (strftime('%s', 'now'))
);
-- status: fresh = can be picked, used = appeared in a finalized paper this cycle,
--         set_aside = teacher asked to replace it (see engine.py for the return rule)
CREATE TABLE IF NOT EXISTS questions (
    id INTEGER PRIMARY KEY,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    topic_id INTEGER NOT NULL REFERENCES topics(id),
    -- mcq_single, mcq_multi, numerical, matrix (checked in engine.py so new types need no table rebuild)
    qtype TEXT NOT NULL,
    difficulty INTEGER NOT NULL CHECK (difficulty BETWEEN 1 AND 3),
    -- 1 = the stored difficulty was tagged by Gemini, 0 = chosen by the teacher
    difficulty_auto INTEGER NOT NULL DEFAULT 0,
    -- how the topic was chosen: 0 = by the teacher, 1 = keywords, 2 = Gemini; topic_confidence for 1 and 2
    topic_auto INTEGER NOT NULL DEFAULT 0,
    topic_confidence REAL,
    -- where the question came from: 'new' = written by the teacher, 'pyq' = a past-year paper
    source TEXT NOT NULL DEFAULT 'new',
    source_ref TEXT NOT NULL DEFAULT '',
    figure_id INTEGER REFERENCES figures(id) ON DELETE SET NULL,
    -- matrix questions: {"left": [...], "right": [...]} (Column I and Column II items)
    extra TEXT NOT NULL DEFAULT '',
    -- sub-questions of a paragraph point at it; passage_pos is their order
    passage_id INTEGER REFERENCES passages(id),
    passage_pos INTEGER NOT NULL DEFAULT 0,
    text TEXT NOT NULL,
    text_key TEXT NOT NULL,
    opt_a TEXT NOT NULL DEFAULT '',
    opt_b TEXT NOT NULL DEFAULT '',
    opt_c TEXT NOT NULL DEFAULT '',
    opt_d TEXT NOT NULL DEFAULT '',
    answer TEXT NOT NULL DEFAULT '',
    solution TEXT NOT NULL DEFAULT '',
    -- a picture that is part of the solution (shown with the solution: answer keys and the teacher's view)
    solution_figure_id INTEGER REFERENCES figures(id) ON DELETE SET NULL,
    -- 1 = the solution is a Gemini draft that the teacher has not checked yet (always labelled "unverified")
    solution_ai INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'fresh' CHECK (status IN ('fresh', 'used', 'set_aside')),
    aside_count INTEGER NOT NULL DEFAULT 0,
    times_used INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL DEFAULT (strftime('%s', 'now')),
    UNIQUE (workspace_id, text_key)
);
CREATE INDEX IF NOT EXISTS idx_q_pool ON questions (workspace_id, topic_id, qtype, status);
CREATE TABLE IF NOT EXISTS papers (
    id INTEGER PRIMARY KEY,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    template_id INTEGER,
    spec TEXT NOT NULL,
    topic_ids TEXT NOT NULL,
    seed INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'final')),
    notes TEXT NOT NULL DEFAULT '[]',
    -- 1 = the teacher chose to draw PYQ library questions too (replacements then may come from it as well)
    use_library INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL DEFAULT (strftime('%s', 'now')),
    finalized_at REAL,
    -- the exam section this paper is made for (phase 5): finalizing it submits it to the admin
    exam_section_id INTEGER REFERENCES exam_sections(id) ON DELETE SET NULL
);
-- part: 'cur' = from the running cycle, 'next' = taken after the topic's cycle ran out
-- source_kind: 'own' = a question of the bank (question_id), 'library' = a PYQ library question (lib_qid)
CREATE TABLE IF NOT EXISTS paper_items (
    id INTEGER PRIMARY KEY,
    paper_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    section_idx INTEGER NOT NULL,
    pos INTEGER NOT NULL,
    question_id INTEGER REFERENCES questions(id),
    topic_id INTEGER NOT NULL,
    part TEXT NOT NULL DEFAULT 'cur' CHECK (part IN ('cur', 'next')),
    source_kind TEXT NOT NULL DEFAULT 'own' CHECK (source_kind IN ('own', 'library')),
    lib_qid INTEGER,
    CHECK ((source_kind = 'own' AND question_id IS NOT NULL AND lib_qid IS NULL) OR
           (source_kind = 'library' AND lib_qid IS NOT NULL AND question_id IS NULL))
);
-- Use of the read-only PYQ library (data/library.db) in one workspace. No row = fresh. The library question itself
-- is never copied here; lib_qid is its id in the library.
CREATE TABLE IF NOT EXISTS library_usage (
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    lib_qid INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'fresh' CHECK (status IN ('fresh', 'used', 'set_aside')),
    aside_count INTEGER NOT NULL DEFAULT 0,
    times_used INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (workspace_id, lib_qid)
);
-- A diagram stored as an image file (data/figures/<workspace>/<id>.png). One question can carry one figure.
CREATE TABLE IF NOT EXISTS figures (
    id INTEGER PRIMARY KEY,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    ext TEXT NOT NULL,
    width INTEGER NOT NULL DEFAULT 0,
    height INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL DEFAULT (strftime('%s', 'now'))
);
-- An upload (PDF or photos) being read and reviewed. Nothing reaches the bank until the teacher saves it.
CREATE TABLE IF NOT EXISTS import_batches (
    id INTEGER PRIMARY KEY,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('pdf', 'photos', 'docx')),
    name TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'new',
    source_ref TEXT NOT NULL DEFAULT '',
    pages INTEGER NOT NULL DEFAULT 0,
    chunks INTEGER NOT NULL DEFAULT 0,
    done_chunks TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL DEFAULT (strftime('%s', 'now')),
    -- how the file is read: 'auto' (decided on upload), 'text' (with code, no AI) or 'ai' (Gemini reads the pages)
    reader TEXT NOT NULL DEFAULT 'ai',
    -- answer key and solution entries Gemini found on scanned pages: [{"number", "answer", "solution"}]
    answer_key TEXT NOT NULL DEFAULT '[]',
    -- what reading found (counts of questions, answers from the key, ...), for the review screen
    report TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS staged_questions (
    id INTEGER PRIMARY KEY,
    batch_id INTEGER NOT NULL REFERENCES import_batches(id) ON DELETE CASCADE,
    chunk INTEGER NOT NULL,
    data TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'saved', 'skipped'))
);
CREATE INDEX IF NOT EXISTS idx_staged_batch ON staged_questions (batch_id, status);
-- old_kind / new_kind say whether old_qid / new_qid are bank ('own') or library ('library') ids
CREATE TABLE IF NOT EXISTS paper_replacements (
    id INTEGER PRIMARY KEY,
    paper_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    topic_id INTEGER NOT NULL,
    old_qid INTEGER NOT NULL,
    new_qid INTEGER NOT NULL,
    old_kind TEXT NOT NULL DEFAULT 'own',
    new_kind TEXT NOT NULL DEFAULT 'own'
);
-- Phase 5: an exam for one batch, made of one section per subject workspace, all in one paper format.
-- exam_date is a calendar day in Asia/Kolkata (YYYY-MM-DD).
CREATE TABLE IF NOT EXISTS exams (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    exam_date TEXT NOT NULL,
    batch_id INTEGER NOT NULL REFERENCES batches(id),
    template_id INTEGER NOT NULL REFERENCES templates(id),
    duration TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT (strftime('%s', 'now'))
);
-- pos: the subject order in the assembled paper. paper_id: the finalized paper that was submitted (NULL = pending).
CREATE TABLE IF NOT EXISTS exam_sections (
    id INTEGER PRIMARY KEY,
    exam_id INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    pos INTEGER NOT NULL DEFAULT 0,
    paper_id INTEGER REFERENCES papers(id) ON DELETE SET NULL,
    submitted_at REAL,
    UNIQUE (exam_id, workspace_id)
);
CREATE INDEX IF NOT EXISTS idx_sections_ws ON exam_sections (workspace_id);
-- the in-app notification list
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT '',
    link TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT (strftime('%s', 'now')),
    read_at REAL
);
CREATE INDEX IF NOT EXISTS idx_notes_user ON notifications (user_id, read_at);
-- one row per reminder sent: the UNIQUE key is what makes reminders go out once
CREATE TABLE IF NOT EXISTS reminder_log (
    id INTEGER PRIMARY KEY,
    exam_id INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    sent_on TEXT NOT NULL,
    channels TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT (strftime('%s', 'now')),
    UNIQUE (exam_id, user_id, kind)
);
-- web push subscriptions of a person's browsers and phones
CREATE TABLE IF NOT EXISTS push_subscriptions (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    endpoint TEXT NOT NULL UNIQUE,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    created_at REAL NOT NULL DEFAULT (strftime('%s', 'now')),
    failures INTEGER NOT NULL DEFAULT 0
);
-- Phase 6: the institute's logo for the first page of printed papers (the template itself is JSON in meta)
CREATE TABLE IF NOT EXISTS print_assets (
    name TEXT PRIMARY KEY,
    mime TEXT NOT NULL,
    data BLOB NOT NULL,
    updated_at REAL NOT NULL
);
"""

# Patterns are per subject: each teacher generates only their own subject's part of a paper. The exam patterns are
# built in (patterns.py); this example is an institute's own pattern, offered to new Full-access institutes.
CUSTOM_EXAMPLES = {
    "Chapter test (custom example)": {
        "difficulty_mix": {"1": 0.4, "2": 0.4, "3": 0.2},
        "sections": [
            {"name": "Part I", "qtype": "mcq_single", "count": 10, "marks": 4, "negative": 1,
             "partial": False, "instructions": "Single correct answer."},
            {"name": "Part II", "qtype": "mcq_multi", "count": 3, "marks": 4, "negative": 2,
             "partial": False, "instructions": "One or more options are correct."},
            {"name": "Part III", "qtype": "numerical", "count": 2, "marks": 4, "negative": 0,
             "partial": False, "instructions": "Numerical value answer."},
        ],
    },
}


def connect(path=None):
    path = path or DB_PATH
    if path != ":memory:":
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    if path == ":memory:":
        conn = sqlite3.connect(path, timeout=15)
    else:  # a URI connection, so that the PYQ library can be attached read-only (see library.py)
        conn = sqlite3.connect("file:" + urllib.parse.quote(os.path.abspath(path)), timeout=15, uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if path != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    return conn


def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), 200_000)
    return salt, digest.hex()


def check_password(password, salt, expected):
    return hmac.compare_digest(hash_password(password, salt)[1], expected)


def token_hash(token):
    """What a sign-in table keeps for a session token: its SHA-256, so a copy of the database opens no session."""
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def hash_session_tokens(conn, table):
    """Swap any session token still kept as plain text (from before Dec 2026) for its SHA-256, so the people signed
    in stay signed in. A stored hash is 64 hex characters; a plain token (token_urlsafe(32)) is 43."""
    rows = conn.execute(f"SELECT rowid, token FROM {table} WHERE length(token) != 64").fetchall()
    for r in rows:
        conn.execute(f"UPDATE {table} SET token = ? WHERE rowid = ?", (token_hash(r[1]), r[0]))


def create_user(conn, username, name, password, role):
    salt, digest = hash_password(password)
    cur = conn.execute(
        "INSERT INTO users (username, name, role, pw_salt, pw_hash) VALUES (?, ?, ?, ?, ?)",
        (username, name, role, salt, digest),
    )
    return cur.lastrowid


def _drop_qtype_check(conn):
    """Databases from earlier versions limited questions.qtype to three values. Rebuild the table without
    that limit so matrix questions can be stored (SQLite cannot change a CHECK in place)."""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'questions'").fetchone()
    if not row or "CHECK (qtype IN" not in row["sql"]:
        return
    ddl = re.sub(r"CHECK \(qtype IN \([^)]*\)\)", "", row["sql"])
    ddl = re.sub(r'CREATE TABLE\s+"?questions"?', "CREATE TABLE questions_rebuild", ddl, count=1)
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute(ddl)
        conn.execute("INSERT INTO questions_rebuild SELECT * FROM questions")
        conn.execute("DROP TABLE questions")
        conn.execute("ALTER TABLE questions_rebuild RENAME TO questions")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_q_pool ON questions (workspace_id, topic_id, qtype, status)")
        conn.commit()
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def migrate(conn):
    """Bring a database created by an earlier version up to date."""
    _drop_qtype_check(conn)
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(questions)")}
    if "difficulty_auto" not in columns:
        conn.execute("ALTER TABLE questions ADD COLUMN difficulty_auto INTEGER NOT NULL DEFAULT 0")
    if "source" not in columns:
        conn.execute("ALTER TABLE questions ADD COLUMN source TEXT NOT NULL DEFAULT 'new'")
    if "source_ref" not in columns:
        conn.execute("ALTER TABLE questions ADD COLUMN source_ref TEXT NOT NULL DEFAULT ''")
    if "figure_id" not in columns:
        conn.execute("ALTER TABLE questions ADD COLUMN figure_id INTEGER REFERENCES figures(id) ON DELETE SET NULL")
    if "extra" not in columns:
        conn.execute("ALTER TABLE questions ADD COLUMN extra TEXT NOT NULL DEFAULT ''")
    if "passage_id" not in columns:
        conn.execute("ALTER TABLE questions ADD COLUMN passage_id INTEGER REFERENCES passages(id)")
    if "passage_pos" not in columns:
        conn.execute("ALTER TABLE questions ADD COLUMN passage_pos INTEGER NOT NULL DEFAULT 0")
    if "topic_auto" not in columns:
        conn.execute("ALTER TABLE questions ADD COLUMN topic_auto INTEGER NOT NULL DEFAULT 0")
    if "topic_confidence" not in columns:
        conn.execute("ALTER TABLE questions ADD COLUMN topic_confidence REAL")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_q_passage ON questions (passage_id)")
    subject_cols = {row["name"] for row in conn.execute("PRAGMA table_info(subjects)")}
    if "master_key" not in subject_cols:
        conn.execute("ALTER TABLE subjects ADD COLUMN master_key TEXT")
    topic_cols = {row["name"] for row in conn.execute("PRAGMA table_info(topics)")}
    for col, ddl in (("kind", "TEXT NOT NULL DEFAULT 'custom'"), ("master_key", "TEXT"), ("chapter", "TEXT NOT NULL DEFAULT ''"),
                     ("exams", "TEXT NOT NULL DEFAULT ''"), ("active", "INTEGER NOT NULL DEFAULT 1"), ("pos", "INTEGER NOT NULL DEFAULT 0")):
        if col not in topic_cols:
            conn.execute(f"ALTER TABLE topics ADD COLUMN {col} {ddl}")
    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_topic_master ON topics (subject_id, master_key) WHERE master_key IS NOT NULL")
    # phase 3: papers may hold PYQ library questions
    paper_cols = {row["name"] for row in conn.execute("PRAGMA table_info(papers)")}
    if "use_library" not in paper_cols:
        conn.execute("ALTER TABLE papers ADD COLUMN use_library INTEGER NOT NULL DEFAULT 0")
    repl_cols = {row["name"] for row in conn.execute("PRAGMA table_info(paper_replacements)")}
    for col in ("old_kind", "new_kind"):
        if col not in repl_cols:
            conn.execute(f"ALTER TABLE paper_replacements ADD COLUMN {col} TEXT NOT NULL DEFAULT 'own'")
    item_cols = {row["name"] for row in conn.execute("PRAGMA table_info(paper_items)")}
    if "source_kind" not in item_cols:  # question_id becomes optional: rebuild the table, keeping every row and id
        create = SCHEMA[SCHEMA.index("CREATE TABLE IF NOT EXISTS paper_items"):]
        create = create[:create.index(");") + 2]
        conn.execute("ALTER TABLE paper_items RENAME TO paper_items_old")
        conn.execute(create)
        conn.execute("INSERT INTO paper_items (id, paper_id, section_idx, pos, question_id, topic_id, part) "
                     "SELECT id, paper_id, section_idx, pos, question_id, topic_id, part FROM paper_items_old")
        conn.execute("DROP TABLE paper_items_old")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_items_paper ON paper_items (paper_id)")
    # phase 7: sessions started by a remembered device end when the device is signed out
    if "device_id" not in {row["name"] for row in conn.execute("PRAGMA table_info(sessions)")}:
        conn.execute("ALTER TABLE sessions ADD COLUMN device_id INTEGER")
    # Dec 2026: session tokens are kept as SHA-256 hashes
    hash_session_tokens(conn, "sessions")
    # phase 6: an exam's own duration for the first page
    if "layout" not in {row["name"] for row in conn.execute("PRAGMA table_info(exams)")}:
        # the exam's pattern preset and the sections that are on: {"preset": 0, "on": [0, 1, 2]} (empty: as is)
        conn.execute("ALTER TABLE exams ADD COLUMN layout TEXT NOT NULL DEFAULT ''")
    if "duration" not in {row["name"] for row in conn.execute("PRAGMA table_info(exams)")}:
        conn.execute("ALTER TABLE exams ADD COLUMN duration TEXT NOT NULL DEFAULT ''")
    # phase 5: exam sections on papers, e-mail addresses for reminders (the new tables come from SCHEMA)
    if "exam_section_id" not in {row["name"] for row in conn.execute("PRAGMA table_info(papers)")}:
        conn.execute("ALTER TABLE papers ADD COLUMN exam_section_id INTEGER REFERENCES exam_sections(id) ON DELETE SET NULL")
    if "email" not in {row["name"] for row in conn.execute("PRAGMA table_info(users)")}:
        conn.execute("ALTER TABLE users ADD COLUMN email TEXT NOT NULL DEFAULT ''")
    # phase 4: solution pictures, unverified AI drafts, Word uploads and reading without AI
    q_cols = {row["name"] for row in conn.execute("PRAGMA table_info(questions)")}
    if "solution_figure_id" not in q_cols:
        conn.execute("ALTER TABLE questions ADD COLUMN solution_figure_id INTEGER REFERENCES figures(id) ON DELETE SET NULL")
    if "solution_ai" not in q_cols:
        conn.execute("ALTER TABLE questions ADD COLUMN solution_ai INTEGER NOT NULL DEFAULT 0")
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'import_batches'").fetchone()[0]
    if "'docx'" not in sql:  # the kind CHECK must allow Word files: rebuild the table, keeping ids
        conn.commit()
        conn.execute("PRAGMA foreign_keys = OFF")
        try:
            create = SCHEMA[SCHEMA.index("CREATE TABLE IF NOT EXISTS import_batches"):]
            create = create[:create.index(");") + 2].replace("import_batches", "import_batches_new", 1)
            old_cols = [r["name"] for r in conn.execute("PRAGMA table_info(import_batches)")]
            conn.execute(create)
            cols = ", ".join(old_cols)
            conn.execute(f"INSERT INTO import_batches_new ({cols}) SELECT {cols} FROM import_batches")
            conn.execute("DROP TABLE import_batches")
            conn.execute("ALTER TABLE import_batches_new RENAME TO import_batches")
            conn.commit()
        finally:
            conn.execute("PRAGMA foreign_keys = ON")
    batch_cols = {row["name"] for row in conn.execute("PRAGMA table_info(import_batches)")}
    for col, ddl in (("reader", "TEXT NOT NULL DEFAULT 'ai'"), ("answer_key", "TEXT NOT NULL DEFAULT '[]'"),
                     ("report", "TEXT NOT NULL DEFAULT '{}'")):
        if col not in batch_cols:
            conn.execute(f"ALTER TABLE import_batches ADD COLUMN {col} {ddl}")


def init_db(conn, admin_username="admin", admin_password=None, admin_name="Administrator", create_admin=True):
    """Create tables, the starter templates and a first admin account. Returns the admin
    password if a new admin was created, otherwise None. create_admin=False only brings the schema up to date."""
    conn.executescript(SCHEMA)
    migrate(conn)
    if not conn.execute("SELECT 1 FROM templates").fetchone():  # a new institute: the example, once
        for name, spec in CUSTOM_EXAMPLES.items():
            conn.execute("INSERT INTO templates (name, spec) VALUES (?, ?)", (name, json.dumps(spec)))
    patterns.sync(conn)
    new_password = None
    if create_admin and conn.execute("SELECT COUNT(*) FROM users WHERE role = 'admin'").fetchone()[0] == 0:
        new_password = admin_password or os.environ.get("QRAFTED_ADMIN_PASSWORD") or secrets.token_urlsafe(9)
        create_user(conn, admin_username, admin_name, new_password, "admin")
    conn.commit()
    return new_password
