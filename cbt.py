"""Online tests (CBT): students sit an exam's finalized paper on a computer or phone, and are marked at once.

How it fits together
    students          the institute's students, each in one batch, signing in with a roll number and a password.
                      They are not staff (users): they can only see their own tests and results.
    cbt_tests         an online test made from an exam whose subjects are all in (exams.assembled). The questions
                      are copied into the test when it is made (cbt_items), so later changes to the bank never
                      change a test that is running or its results. The admin can copy them again before it starts.
    cbt_items         one row per question: what a student may see (public, JSON) and, kept apart, its answer key,
                      solution, topic and difficulty. The key never leaves the server before the test closes.
    cbt_attempts      one per student and test: the student's own question order, the saved answers, the time on
                      each question, and once submitted, the marks.

The window: the test opens at starts_at for the batches it is for; a student may start until entry_min minutes
after that, and everyone's time ends at starts_at + duration (one fixed end, as in a real exam centre). A test that
is open but not submitted is submitted by itself once its end has passed (GRACE seconds later, for the last save).

Marking follows each section of the paper's pattern: marks for a correct answer, the negative marks for a wrong one,
JEE Advanced partial marks for multiple-correct questions (+1 for each correct option chosen when no wrong one is),
numerical answers rounded to two decimals or inside a range, and sections where a student answers only some
questions (attempt) count the first ones answered. Descriptive questions are left out of an online test; questions
without an answer key are shown but count for nobody.

Each student gets the questions in their own shuffled order: inside each section, and a paragraph's questions stay
together. Subjects and sections keep the paper's order, so marking and the screen stay the same as the printed paper.
"""
import hashlib
import hmac
import json
import os
import random
import re
import secrets
import shutil
import sqlite3
import statistics
import threading
import time
from contextlib import contextmanager
from datetime import date as _date, datetime

import control
import db
import engine
import exams as exam_schedule
import figures
import library

# Students' writes (opening, saving, submitting) take turns here. When hundreds press Start or Submit in the same
# second, SQLite would otherwise make each wait in growing sleeps of up to a tenth of a second; queued here, each
# write takes about a millisecond and the next one follows at once. The write is committed before the turn ends.
WRITE_TURN = threading.Lock()


@contextmanager
def write_turn(conn):
    with WRITE_TURN:
        yield
        conn.commit()


GRACE = 90  # seconds after the end in which a last save or the submit is still taken
MAX_ANSWER_LEN = 60
ERROR_SHARE = 0.5  # a question this share of the students got wrong goes to the error bank
ERROR_MIN_STUDENTS = 5  # ...once at least this many submitted, so one student's slip does not count
NO_KEY = "nokey"

SCHEMA = """
CREATE TABLE IF NOT EXISTS students (
    id INTEGER PRIMARY KEY,
    batch_id INTEGER NOT NULL REFERENCES batches(id),
    roll TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name TEXT NOT NULL,
    pw_salt TEXT NOT NULL,
    pw_hash TEXT NOT NULL,
    paused INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL DEFAULT (strftime('%s', 'now'))
);
CREATE INDEX IF NOT EXISTS idx_students_batch ON students (batch_id);
CREATE TABLE IF NOT EXISTS student_sessions (
    token TEXT PRIMARY KEY,
    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    created_at REAL NOT NULL
);
-- domain: the exam domain of the exam it was made from (so exam admins keep seeing it if the exam is deleted)
CREATE TABLE IF NOT EXISTS cbt_tests (
    id INTEGER PRIMARY KEY,
    exam_id INTEGER REFERENCES exams(id) ON DELETE SET NULL,
    domain TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    starts_at REAL NOT NULL,
    duration_min INTEGER NOT NULL,
    entry_min INTEGER NOT NULL DEFAULT 15,
    shuffle INTEGER NOT NULL DEFAULT 1,
    show_key INTEGER NOT NULL DEFAULT 1,
    -- the subjects and sections of the paper (names, marking), and the paragraphs: what every student may see
    layout TEXT NOT NULL DEFAULT '{}',
    max_marks REAL NOT NULL DEFAULT 0,
    fig_secret TEXT NOT NULL,
    copied_at REAL NOT NULL,
    created_by INTEGER,
    created_at REAL NOT NULL DEFAULT (strftime('%s', 'now'))
);
CREATE TABLE IF NOT EXISTS cbt_test_batches (
    test_id INTEGER NOT NULL REFERENCES cbt_tests(id) ON DELETE CASCADE,
    batch_id INTEGER NOT NULL REFERENCES batches(id),
    PRIMARY KEY (test_id, batch_id)
);
CREATE TABLE IF NOT EXISTS cbt_items (
    id INTEGER PRIMARY KEY,
    test_id INTEGER NOT NULL REFERENCES cbt_tests(id) ON DELETE CASCADE,
    pos INTEGER NOT NULL,
    section INTEGER NOT NULL,
    unit TEXT NOT NULL,
    qtype TEXT NOT NULL,
    public TEXT NOT NULL,
    answer TEXT NOT NULL DEFAULT '',
    solution TEXT NOT NULL DEFAULT '',
    solution_figure TEXT NOT NULL DEFAULT '',
    topic TEXT NOT NULL DEFAULT '',
    difficulty INTEGER NOT NULL DEFAULT 2
);
CREATE INDEX IF NOT EXISTS idx_cbt_items_test ON cbt_items (test_id, pos);
-- tests whose mostly-wrong questions were already sent to the error bank (each test is looked at once, after it ends)
CREATE TABLE IF NOT EXISTS cbt_error_bank_done (test_id INTEGER PRIMARY KEY, at REAL NOT NULL, added INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS cbt_figures (
    test_id INTEGER NOT NULL REFERENCES cbt_tests(id) ON DELETE CASCADE,
    key TEXT NOT NULL,
    file TEXT NOT NULL,
    mime TEXT NOT NULL,
    PRIMARY KEY (test_id, key)
);
CREATE TABLE IF NOT EXISTS cbt_attempts (
    id INTEGER PRIMARY KEY,
    test_id INTEGER NOT NULL REFERENCES cbt_tests(id) ON DELETE CASCADE,
    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    started_at REAL NOT NULL,
    item_order TEXT NOT NULL,
    answers TEXT NOT NULL DEFAULT '{}',
    review TEXT NOT NULL DEFAULT '[]',
    visited TEXT NOT NULL DEFAULT '[]',
    times TEXT NOT NULL DEFAULT '{}',
    seq INTEGER NOT NULL DEFAULT 0,
    saved_at REAL,
    submitted_at REAL,
    auto_submitted INTEGER NOT NULL DEFAULT 0,
    score REAL,
    marks TEXT NOT NULL DEFAULT '{}',
    UNIQUE (test_id, student_id)
);
CREATE INDEX IF NOT EXISTS idx_cbt_attempts_test ON cbt_attempts (test_id);
"""


class CbtError(engine.EngineError):
    pass


def ensure(conn):
    conn.executescript(SCHEMA)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(students)")}
    if "dob" not in cols:
        conn.execute("ALTER TABLE students ADD COLUMN dob TEXT NOT NULL DEFAULT ''")
    if "must_change" not in cols:  # Dec 2026: a student on the shared default password picks their own at first sign-in
        conn.execute("ALTER TABLE students ADD COLUMN must_change INTEGER NOT NULL DEFAULT 0")
        try:
            pw = default_password(conn)
        except sqlite3.OperationalError:  # no meta table yet: a new database, so no default password either
            pw = None
        if pw:
            conn.execute("UPDATE students SET must_change = 1 WHERE pw_salt = ? AND pw_hash = ?", pw)
    db.hash_session_tokens(conn, "student_sessions")
    if "source_qid" not in {r[1] for r in conn.execute("PRAGMA table_info(cbt_items)")}:
        conn.execute("ALTER TABLE cbt_items ADD COLUMN source_qid INTEGER")  # the bank question it was copied from


DATE_FORMATS = ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y", "%d-%m-%y", "%d/%m/%y", "%d.%m.%y", "%Y/%m/%d")


def clean_dob(value, required=False):
    """A date of birth as YYYY-MM-DD. Takes 2008-04-21, 21-04-2008, 21/04/2008 or 21.04.2008. '' when empty."""
    text = str(value or "").strip()
    if not text:
        if required:
            raise CbtError("Type your date of birth.")
        return ""
    for fmt in DATE_FORMATS:
        try:
            d = datetime.strptime(text, fmt).date()
        except ValueError:
            continue
        if not (1950 <= d.year <= _date.today().year):
            break
        return d.isoformat()
    raise CbtError(f"Write the date of birth {text} as day-month-year, like 21-04-2008.")


def looks_like_date(text):
    try:
        return bool(clean_dob(text))
    except CbtError:
        return False


DEFAULT_PW_KEY = "student_default_password"


def default_password(conn):
    """(salt, hash) of the institute's default student password, or None. Only the hash is kept."""
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (DEFAULT_PW_KEY,)).fetchone()
    if not row:
        return None
    try:
        v = json.loads(row["value"] if hasattr(row, "keys") else row[0])
        return v["salt"], v["hash"]
    except (ValueError, KeyError, TypeError):
        return None


def set_default_password(conn, password):
    """Set (or with '' clear) the password new students get when none is given."""
    password = str(password or "").strip()
    if not password:
        conn.execute("DELETE FROM meta WHERE key = ?", (DEFAULT_PW_KEY,))
        return False
    if len(password) < 6:
        raise CbtError("The default password must have at least 6 characters.")
    salt, digest = hash_student_password(password)
    conn.execute("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (DEFAULT_PW_KEY, json.dumps({"salt": salt, "hash": digest, "set_at": time.time()})))
    return True


def apply_default_password(conn, batch_id):
    """Give every student in a batch the default password. Returns how many."""
    pw = default_password(conn)
    if not pw:
        raise CbtError("Set a default password first.")
    ids = [r[0] for r in conn.execute("SELECT id FROM students WHERE batch_id = ?", (int(batch_id),))]
    no_dob = conn.execute("SELECT COUNT(*) FROM students WHERE batch_id = ? AND (dob IS NULL OR dob = '')",
                          (int(batch_id),)).fetchone()[0]
    if no_dob:
        raise CbtError(f"{no_dob} student{'s have' if no_dob != 1 else ' has'} no date of birth. Add the dates first: "
                       "with only a shared password, a classmate could sign in as them.")
    for sid in ids:  # a shared password: each student picks their own at the next sign-in
        conn.execute("UPDATE students SET pw_salt = ?, pw_hash = ?, must_change = 1 WHERE id = ?", (pw[0], pw[1], sid))
        conn.execute("DELETE FROM student_sessions WHERE student_id = ?", (sid,))
    return len(ids)


# ----------------------------------------------------------------------------------------------
# Time (India)
# ----------------------------------------------------------------------------------------------

def parse_start(value):
    """'2027-01-20T10:00' or '2027-01-20 10:00' in India time -> epoch seconds."""
    text = str(value or "").strip().replace(" ", "T")
    m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})T(\d{1,2}):(\d{2})", text)
    if not m:
        raise CbtError("Give the start as a date and a time, for example 2027-01-20 10:00.")
    try:
        dt = datetime.fromisoformat(f"{m.group(1)}T{int(m.group(2)):02d}:{m.group(3)}").replace(tzinfo=control.IST)
    except ValueError:
        raise CbtError("That start date or time does not exist.")
    return dt.timestamp()


def ist_text(ts):
    return datetime.fromtimestamp(ts, control.IST).strftime("%Y-%m-%dT%H:%M")


def ends_at(test):
    return test["starts_at"] + test["duration_min"] * 60


def entry_ends(test):
    return min(test["starts_at"] + test["entry_min"] * 60, ends_at(test))


def state_of(test, now=None):
    now = time.time() if now is None else now
    if now < test["starts_at"]:
        return "upcoming"
    if now < ends_at(test):
        return "open"
    return "closed"


# ----------------------------------------------------------------------------------------------
# Students
# ----------------------------------------------------------------------------------------------

ROLL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")


# Lighter than staff passwords (200,000), so 1000 students signing in at once do not queue for long. A new hash keeps
# its rounds in the salt ("r<rounds>:<hex>"); a bare hex salt is from before Dec 2026, made with OLD_STUDENT_ROUNDS,
# and still works. A student's hash moves to the new rounds when the password is next set.
STUDENT_ROUNDS = 60_000
OLD_STUDENT_ROUNDS = 20_000


def _salt_rounds(salt):
    if salt.startswith("r") and ":" in salt:
        rounds, hexsalt = salt[1:].split(":", 1)
        return int(rounds), hexsalt
    return OLD_STUDENT_ROUNDS, salt


def hash_student_password(password, salt=None):
    salt = salt or f"r{STUDENT_ROUNDS}:{secrets.token_hex(16)}"
    rounds, hexsalt = _salt_rounds(salt)
    return salt, hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(hexsalt), rounds).hex()


def check_student_password(password, salt, expected):
    return hmac.compare_digest(hash_student_password(password, salt)[1], expected)


def new_password():
    """Easy to read out and type on a phone: no 0/O or 1/l."""
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    return "".join(secrets.choice(alphabet) for _ in range(8))


def clean_student(roll, name):
    roll, name = str(roll or "").strip(), " ".join(str(name or "").split())
    if not ROLL_RE.match(roll):
        raise CbtError(f"'{roll}' cannot be a roll number: use letters, digits, dots, dashes or underscores (up to 40).")
    if not name or len(name) > 80:
        raise CbtError(f"Give a name (up to 80 letters) for roll number {roll}.")
    return roll, name


def parse_student_lines(text):
    """'roll, name[, date of birth][, password]' per line (a CSV pasted from a sheet). A header line is skipped.
    A third column that reads as a date is the date of birth; anything else is the password."""
    rows = []
    for n, line in enumerate(str(text or "").splitlines(), 1):
        if not line.strip():
            continue
        parts = [p.strip() for p in re.split(r"[,\t;]", line)]
        if n == 1 and parts[0].lower() in ("roll", "roll no", "roll number", "rollno", "id"):
            continue
        if len(parts) < 2:
            raise CbtError(f"Line {n}: write the roll number, a comma, then the name.")
        rest = [p for p in parts[2:] if p]
        dob = rest.pop(0) if rest and looks_like_date(rest[0]) else ""
        rows.append({"roll": parts[0], "name": parts[1], "dob": dob, "password": rest[0] if rest else ""})
    return rows


def add_students(conn, batch_id, rows):
    """Add students to a batch. Returns [{roll, name, password}] with the passwords (shown once; only hashes are kept)."""
    if not conn.execute("SELECT 1 FROM batches WHERE id = ?", (int(batch_id),)).fetchone():
        raise CbtError("Choose a batch.")
    if not rows:
        raise CbtError("Add at least one student.")
    if len(rows) > 2000:
        raise CbtError("Add at most 2000 students at a time.")
    seen, out = set(), []
    default = default_password(conn)
    for r in rows:
        roll, name = clean_student(r.get("roll"), r.get("name"))
        if roll.lower() in seen:
            raise CbtError(f"Roll number {roll} is in the list twice.")
        seen.add(roll.lower())
        if conn.execute("SELECT 1 FROM students WHERE roll = ?", (roll,)).fetchone():
            raise CbtError(f"Roll number {roll} is already a student here.")
        try:
            dob = clean_dob(r.get("dob"))
        except CbtError as e:
            raise CbtError(f"{roll}: {e}")
        password = str(r.get("password") or "").strip()
        if password and len(password) < 6:
            raise CbtError(f"The password for {roll} must have at least 6 characters.")
        if not password and default and not dob:
            raise CbtError(f"{roll}: add a date of birth. Students on the shared default password sign in with it, "
                           "so a classmate could otherwise use the roll number and that password.")
        out.append((roll, name, dob, password))
    result = []
    for roll, name, dob, password in out:
        shared = False
        if password:
            salt, digest = hash_student_password(password)
        elif default:
            salt, digest = default
            shared = True  # the whole batch knows it: the student picks their own at the first sign-in
        else:
            password = new_password()
            salt, digest = hash_student_password(password)
        conn.execute("INSERT INTO students (batch_id, roll, name, dob, pw_salt, pw_hash, must_change) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (int(batch_id), roll, name, dob, salt, digest, 1 if shared else 0))
        result.append({"roll": roll, "name": name, "dob": dob, "password": password, "default": not password})
    return result


def set_student_password(conn, student_id, password=None):
    password = password or new_password()
    salt, digest = hash_student_password(password)
    conn.execute("UPDATE students SET pw_salt = ?, pw_hash = ?, must_change = 0 WHERE id = ?", (salt, digest, int(student_id)))
    conn.execute("DELETE FROM student_sessions WHERE student_id = ?", (int(student_id),))
    return password


def must_change(student):
    """True while a student still has the shared default password and has not picked their own."""
    return bool(student["must_change"]) if "must_change" in student.keys() else False


def needs_dob(student):
    """True for a student on the shared default password with no date of birth on file: the roll number and the shared
    password are all a classmate would need, so such a student cannot sign in until the institute adds the date."""
    keys = student.keys()
    return "must_change" in keys and "dob" in keys and bool(student["must_change"]) and not student["dob"]


def change_own_password(conn, student, password, keep_token_hash=None):
    """A signed-in student picks their own password. Their other sign-ins end."""
    password = str(password or "").strip()
    if len(password) < 6:
        raise CbtError("Use at least 6 characters for your new password.")
    if len(password) > 100:
        raise CbtError("Use at most 100 characters for your new password.")
    row = conn.execute("SELECT pw_salt, pw_hash FROM students WHERE id = ?", (student["id"],)).fetchone()
    if check_student_password(password, row["pw_salt"], row["pw_hash"]):
        raise CbtError("Choose a new password, not the one your institute gave you.")
    default = default_password(conn)
    if default and check_student_password(password, default[0], default[1]):
        raise CbtError("Choose a new password, not the one your institute gave you.")
    salt, digest = hash_student_password(password)
    conn.execute("UPDATE students SET pw_salt = ?, pw_hash = ?, must_change = 0 WHERE id = ?", (salt, digest, student["id"]))
    conn.execute("DELETE FROM student_sessions WHERE student_id = ? AND token != ?", (student["id"], keep_token_hash or ""))


def student_json(r):
    return {"id": r["id"], "roll": r["roll"], "name": r["name"], "batch_id": r["batch_id"],
            "batch": r["batch_name"] if "batch_name" in r.keys() else "", "paused": bool(r["paused"]),
            "dob": r["dob"] if "dob" in r.keys() else ""}


def check_student_login(conn, roll, password, dob=None):
    """The student row when the roll number and password match, and the date of birth too when the institute
    has one for this student, so a classmate who knows the shared default password can't open another profile."""
    row = conn.execute("SELECT * FROM students WHERE roll = ?", (str(roll or "").strip(),)).fetchone()
    if not row or not check_student_password(str(password or ""), row["pw_salt"], row["pw_hash"]):
        return None
    if row["dob"]:
        try:
            given = clean_dob(dob)
        except CbtError:
            given = ""
        if not hmac.compare_digest(given, row["dob"]):
            return None
    return row


# ----------------------------------------------------------------------------------------------
# Making a test from an exam
# ----------------------------------------------------------------------------------------------

def cbt_root():
    return os.path.join(os.path.dirname(figures.figures_root()), "cbt")


def _fig_source(conn, key):
    """(path, mime) of a figure named by its key: fN = the bank's figure N, lqN / lsN / lpN = a library question's
    figure, solution picture or paragraph figure."""
    if key.startswith("f"):
        found = figures.figure_file(conn, int(key[1:]))
        return (found[0], found[1]) if found else None
    if not library.attached(conn):
        return None
    kind, num = key[1], int(key[2:])
    table = "passages" if kind == "p" else "questions"
    row = conn.execute(f"SELECT * FROM lib.{table} WHERE id = ?", (num,)).fetchone()
    if not row:
        return None
    name = library.col(row, "solution_figure") if kind == "s" else row["figure"]
    path = library.figure_file(name) if name else None
    if not path:
        return None
    mime = "image/jpeg" if path.endswith(".jpg") else "image/png" if path.endswith(".png") else "image/webp"
    return path, mime


def _url_key(url):
    """The key of a figure address made by engine.paper_detail."""
    if not url:
        return None
    m = re.match(r"^/api/figures/(\d+)$", url)
    if m:
        return "f" + m.group(1)
    m = re.match(r"^/api/library/figures/([qps])(\d+)$", url)
    if m:
        return "l" + m.group(1) + m.group(2)
    return None


def _text_keys(*texts):
    keys = set()
    for t in texts:
        for m in engine_fig_tokens(t or ""):
            keys.add("f" + m)
    return keys


FIG_TOKEN = re.compile(r"\[\[fig:(\d+)(?:\|\d{1,3})?\]\]")


def engine_fig_tokens(text):
    return FIG_TOKEN.findall(text or "")


def _snapshot(conn, exam_id, library_visible=True):
    """The exam's full paper as test items: [(section, unit, qtype, public, answer, solution, topic, difficulty)],
    the layout (subjects, sections, paragraphs), the figure keys used, the questions left out and those without a key."""
    paper = exam_schedule.assembled(conn, exam_id, library_visible=library_visible)
    sections, passages, items, fig_keys, left_out, no_key = [], {}, [], set(), 0, 0
    for si, sec in enumerate(paper["sections"]):
        sections.append({"subject": sec.get("subject") or paper["subject"], "name": sec.get("name") or "",
                         "qtype": sec.get("qtype") or "", "marks": float(sec.get("marks") or 0),
                         "negative": float(sec.get("negative") or 0), "partial": bool(sec.get("partial")),
                         "attempt": int(sec["attempt"]) if sec.get("attempt") else None,
                         "instructions": sec.get("instructions") or ""})
        for pid, p in (sec.get("passages") or {}).items():
            key = _url_key(p.get("figure_url"))
            if key:
                fig_keys.add(key)
            fig_keys.update(_text_keys(p.get("text")))
            passages[f"{si}-{pid}"] = {"text": p.get("text") or "", "figure": key}
        for pos, it in enumerate(sec["items"]):
            if it["qtype"] == "subjective":
                left_out += 1
                continue
            fig = _url_key(it.get("figure_url"))
            if fig:
                fig_keys.add(fig)
            fig_keys.update(_text_keys(it["text"], *it["options"], *(it.get("left") or []), *(it.get("right") or []),
                                       it.get("assertion"), it.get("reason")))
            pub = {"qtype": it["qtype"], "text": it["text"], "figure": fig, "figure_scale": it.get("figure_scale") or 0,
                   "figure_whole": bool(it.get("figure_whole")),
                   "options": it["options"] if it["qtype"] in ("mcq_single", "mcq_multi", "assertion_reason") else [],
                   "left": it.get("left") or [], "right": it.get("right") or [],
                   "assertion": it.get("assertion") or "", "reason": it.get("reason") or "",
                   "passage": f"{si}-{it['passage_id']}" if it.get("passage_id") else None}
            sol_fig = _url_key(it.get("solution_figure_url"))
            if sol_fig:
                fig_keys.add("sol-" + sol_fig)  # solution pictures are only sent once the test is over
            fig_keys.update("sol-" + k for k in _text_keys(it.get("solution")))
            answer = it.get("answer") or ""
            if not answer:
                no_key += 1
            unit = f"p{si}-{it['passage_id']}" if it.get("passage_id") else f"q{si}-{pos}"
            items.append((si, unit, it["qtype"], pub, answer, it.get("solution") or "", it.get("topic") or "",
                          int(it.get("difficulty") or 2), sol_fig or "",
                          it.get("question_id") if it.get("source_kind", "own") == "own" else None))
    if not items:
        raise CbtError("This exam has no questions that can be marked online (descriptive questions are left out).")
    layout = {"title": paper["title"], "sections": sections, "passages": passages,
              "subjects": [s["subject"] for s in paper.get("subjects", [])] or sorted({s["subject"] for s in sections})}
    return items, layout, fig_keys, left_out, no_key


def _max_marks(layout, items):
    per = {}
    for it in items:
        if it[4]:  # only questions with a key count
            per.setdefault(it[0], 0)
            per[it[0]] += 1
    total = 0.0
    for si, n in per.items():
        sec = layout["sections"][si]
        total += sec["marks"] * (min(n, sec["attempt"]) if sec["attempt"] else n)
    return total


def _store_items(conn, test_id, exam_id, library_visible):
    items, layout, fig_keys, left_out, no_key = _snapshot(conn, exam_id, library_visible)
    conn.execute("DELETE FROM cbt_items WHERE test_id = ?", (test_id,))
    for pos, (si, unit, qtype, pub, answer, solution, topic, difficulty, sol_fig, source_qid) in enumerate(items):
        conn.execute("INSERT INTO cbt_items (test_id, pos, section, unit, qtype, public, answer, solution, solution_figure, "
                     "topic, difficulty, source_qid) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (test_id, pos, si, unit, qtype, json.dumps(pub, ensure_ascii=False), answer, solution, sol_fig,
                      topic, difficulty, source_qid))
    # the pictures are copied too, so the test never changes and they can be sent without the bank's permissions
    folder = os.path.join(cbt_root(), str(int(test_id)))
    shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(folder, exist_ok=True)
    conn.execute("DELETE FROM cbt_figures WHERE test_id = ?", (test_id,))
    missing = 0
    for key in sorted(fig_keys):
        src = _fig_source(conn, key[4:] if key.startswith("sol-") else key)
        if not src:
            missing += 1
            continue
        ext = os.path.splitext(src[0])[1] or ".png"
        shutil.copyfile(src[0], os.path.join(folder, key + ext))
        conn.execute("INSERT INTO cbt_figures (test_id, key, file, mime) VALUES (?, ?, ?, ?)", (test_id, key, key + ext, src[1]))
    conn.execute("UPDATE cbt_tests SET layout = ?, max_marks = ?, copied_at = ? WHERE id = ?",
                 (json.dumps(layout, ensure_ascii=False), _max_marks(layout, items), time.time(), test_id))
    notes = []
    if left_out:
        notes.append(f"{left_out} descriptive question{'s are' if left_out != 1 else ' is'} left out: they cannot be marked online.")
    if no_key:
        notes.append(f"{no_key} question{'s have' if no_key != 1 else ' has'} no answer key: shown to students, but counted for nobody. "
                     "Add the answers in the bank and copy the questions again before the test starts.")
    if missing:
        notes.append(f"{missing} picture{'s' if missing != 1 else ''} could not be found and will not show.")
    return {"questions": len(items), "notes": notes}


def _check_settings(conn, body, test=None):
    out = {}
    if test is None or "name" in body:
        name = " ".join(str(body.get("name") or "").split())
        if not name or len(name) > 120:
            raise CbtError("Give the test a name (up to 120 letters).")
        out["name"] = name
    if test is None or "starts_at" in body:
        out["starts_at"] = parse_start(body.get("starts_at"))
    for key, label, low, high, default in (("duration_min", "The duration", 5, 600, 180), ("entry_min", "Late entry", 0, 120, 15)):
        if test is None or key in body:
            try:
                out[key] = int(body.get(key, default) if body.get(key) not in (None, "") else default)
            except (TypeError, ValueError):
                raise CbtError(f"{label} must be a number of minutes.")
            if not low <= out[key] <= high:
                raise CbtError(f"{label} must be {low} to {high} minutes.")
    for key in ("shuffle", "show_key"):
        if test is None or key in body:
            out[key] = 0 if body.get(key) in (False, 0, "0", "false") else 1
    return out


def _check_batches(conn, batch_ids):
    try:
        ids = sorted({int(b) for b in batch_ids or []})
    except (TypeError, ValueError):
        raise CbtError("Choose the batches from the list.")
    if not ids or len(ids) != conn.execute(f"SELECT COUNT(*) FROM batches WHERE id IN ({','.join('?' * len(ids))})", ids).fetchone()[0]:
        raise CbtError("Choose at least one batch.")
    return ids


def create_test(conn, exam_id, body, user_id=None, library_visible=True, now=None):
    """Make an online test from an exam whose subjects are all in. Returns (test id, {questions, notes})."""
    now = time.time() if now is None else now
    exam = exam_schedule.exam_row(conn, exam_id)
    body = dict(body or {})
    body.setdefault("name", exam["name"])
    s = _check_settings(conn, body)
    if s["starts_at"] < now - 60:
        raise CbtError("The start is in the past. Pick a time from now on.")
    batches = _check_batches(conn, body.get("batch_ids") or exam_schedule.exam_batch_ids(conn, exam_id))
    tid = conn.execute("INSERT INTO cbt_tests (exam_id, domain, name, starts_at, duration_min, entry_min, shuffle, show_key, "
                       "fig_secret, copied_at, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (int(exam_id), exam["domain"] or "", s["name"], s["starts_at"], s["duration_min"], s["entry_min"],
                        s["shuffle"], s["show_key"], secrets.token_hex(16), now, user_id)).lastrowid
    for b in batches:
        conn.execute("INSERT INTO cbt_test_batches (test_id, batch_id) VALUES (?, ?)", (tid, b))
    report = _store_items(conn, tid, int(exam_id), library_visible)
    return tid, report


def test_row(conn, test_id):
    row = conn.execute("SELECT * FROM cbt_tests WHERE id = ?", (int(test_id),)).fetchone()
    if not row:
        raise CbtError("Online test not found.")
    return row


def test_batch_ids(conn, test_id):
    return [r[0] for r in conn.execute("SELECT batch_id FROM cbt_test_batches WHERE test_id = ? ORDER BY batch_id", (int(test_id),))]


def _not_started(conn, test, now=None):
    now = time.time() if now is None else now
    if now >= test["starts_at"] or conn.execute("SELECT 1 FROM cbt_attempts WHERE test_id = ?", (test["id"],)).fetchone():
        raise CbtError("The test has started, so it can no longer be changed.")


def update_test(conn, test_id, body, now=None):
    now = time.time() if now is None else now
    test = test_row(conn, test_id)
    _not_started(conn, test, now)
    s = _check_settings(conn, body or {}, test)
    if "starts_at" in s and s["starts_at"] < now - 60:
        raise CbtError("The start is in the past. Pick a time from now on.")
    for k, v in s.items():
        conn.execute(f"UPDATE cbt_tests SET {k} = ? WHERE id = ?", (v, test["id"]))
    if "batch_ids" in (body or {}):
        ids = _check_batches(conn, body["batch_ids"])
        conn.execute("DELETE FROM cbt_test_batches WHERE test_id = ?", (test["id"],))
        for b in ids:
            conn.execute("INSERT INTO cbt_test_batches (test_id, batch_id) VALUES (?, ?)", (test["id"], b))


def recopy(conn, test_id, library_visible=True, now=None):
    test = test_row(conn, test_id)
    _not_started(conn, test, now)
    if not test["exam_id"]:
        raise CbtError("The exam of this test was deleted, so its questions cannot be copied again.")
    return _store_items(conn, test["id"], test["exam_id"], library_visible)


def delete_test(conn, test_id):
    test = test_row(conn, test_id)
    conn.execute("DELETE FROM cbt_tests WHERE id = ?", (test["id"],))
    shutil.rmtree(os.path.join(cbt_root(), str(int(test["id"]))), ignore_errors=True)


def fig_sig(test):
    return hmac.new(test["fig_secret"].encode(), f"cbt-fig-{test['id']}".encode(), hashlib.sha256).hexdigest()[:24]


def figure(conn, test_id, sig, key, now=None):
    """(path, mime) of a test's picture, once the test has started and with the test's own signature."""
    now = time.time() if now is None else now
    try:
        test = test_row(conn, test_id)
    except CbtError:
        return None
    if now < test["starts_at"] or not hmac.compare_digest(str(sig), fig_sig(test)):
        return None
    if str(key).startswith("sol-") and (now < ends_at(test) or not test["show_key"]):
        return None
    row = conn.execute("SELECT file, mime FROM cbt_figures WHERE test_id = ? AND key = ?", (test["id"], str(key))).fetchone()
    if not row:
        return None
    path = os.path.join(cbt_root(), str(int(test["id"])), row["file"])
    return (path, row["mime"]) if os.path.isfile(path) else None


# ----------------------------------------------------------------------------------------------
# Marking
# ----------------------------------------------------------------------------------------------

def _letters(value):
    return sorted({c for c in re.findall(r"[A-D]", str(value or "").upper())})


def _number(value):
    try:
        x = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return x if x == x and abs(x) != float("inf") else None


def numeric_ok(key, given):
    x = _number(given)
    if x is None:
        return False
    m = re.fullmatch(r"\s*(\S+)\s+to\s+(\S+)\s*", str(key))
    if m:
        low, high = _number(m.group(1)), _number(m.group(2))
        return low is not None and high is not None and low - 1e-9 <= x <= high + 1e-9
    k = _number(key)
    if k is None:
        return False
    return abs(x - k) <= 1e-9 * max(1.0, abs(k)) or round(x + 1e-12, 2) == round(k + 1e-12, 2)


def _matrix_rows(value):
    rows = {}
    for part in str(value or "").split(";"):
        left, _, right = part.partition("-")
        left = left.strip().upper()
        letters = sorted({c for c in right.upper() if c.isalpha()})
        if left and letters:
            rows[left] = letters
    return rows


def grade(qtype, key, given, sec):
    """(marks, result) for one answer. result: correct, partial, wrong, blank or nokey."""
    given = str(given or "").strip()
    if not given:
        return 0.0, "blank"
    if not key:
        return 0.0, NO_KEY
    full, neg = float(sec["marks"]), -float(sec["negative"])
    if qtype in ("mcq_single", "assertion_reason"):
        return (full, "correct") if _letters(given) == _letters(key) and len(_letters(given)) == 1 else (neg, "wrong")
    if qtype == "mcq_multi":
        want, got = set(_letters(key)), set(_letters(given))
        if not got:
            return 0.0, "blank"
        if got == want:
            return full, "correct"
        if got - want:
            return neg, "wrong"
        if sec.get("partial"):  # only correct options, not all of them: +1 each on a 4-mark question
            return round(full * len(got) / 4, 2), "partial"
        return neg, "wrong"
    if qtype == "integer":
        if not re.fullmatch(r"[+-]?\d+", given):
            return neg, "wrong"
        try:
            return (full, "correct") if int(given) == int(key) else (neg, "wrong")
        except ValueError:
            return neg, "wrong"
    if qtype == "numerical":
        return (full, "correct") if numeric_ok(key, given) else (neg, "wrong")
    if qtype == "matrix":
        mine = _matrix_rows(given)
        if not mine:
            return 0.0, "blank"
        return (full, "correct") if mine == _matrix_rows(key) else (neg, "wrong")
    return 0.0, NO_KEY


def mark_attempt(items, layout, answers):
    """Marks for every item: {item_id: [marks, result]} and the total. In a section where only some questions are
    answered (attempt), the first ones answered in the paper's order count; later ones are 'extra' (0 marks)."""
    out, total, counted = {}, 0.0, {}
    for it in items:  # items in paper order
        sec = layout["sections"][it["section"]]
        given = answers.get(str(it["id"]), "")
        marks, result = grade(it["qtype"], it["answer"], given, sec)
        if result not in ("blank", NO_KEY) and sec.get("attempt"):
            counted[it["section"]] = counted.get(it["section"], 0) + 1
            if counted[it["section"]] > sec["attempt"]:
                marks, result = 0.0, "extra"
        out[str(it["id"])] = [marks, result]
        total += marks
    return out, round(total, 2)


# ----------------------------------------------------------------------------------------------
# A student's test
# ----------------------------------------------------------------------------------------------

# A test's questions, kept in memory: they only change when the test is copied again from its exam, which gives it a
# new copied_at. Reading 75 rows for each of a thousand students opening the test at once is what slows a burst down
# (each row hands Python's interpreter lock back and forth), while one row to check copied_at costs nothing.
_ITEMS = {}
_ITEMS_LOCK = threading.Lock()


def _items_entry(conn, test_id):
    head = conn.execute("SELECT fig_secret, copied_at FROM cbt_tests WHERE id = ?", (int(test_id),)).fetchone()
    if not head:
        return [], {}
    key = (int(test_id), head["fig_secret"], head["copied_at"])
    entry = _ITEMS.get(key)
    if entry is None:
        items = [dict(r) for r in conn.execute("SELECT * FROM cbt_items WHERE test_id = ? ORDER BY pos", (int(test_id),))]
        entry = (items, {it["id"]: json.loads(it["public"]) for it in items})
        with _ITEMS_LOCK:
            for old in [k for k in _ITEMS if k[0] == key[0] or len(_ITEMS) > 200]:
                _ITEMS.pop(old, None)
            _ITEMS[key] = entry
    return entry


def items_of(conn, test_id):
    """The test's questions in paper order (dicts shared between requests: read them, never change them)."""
    return list(_items_entry(conn, test_id)[0])


def _order(items, shuffle, seed):
    """Item ids in this student's order: sections in the paper's order; inside a section, units (one question, or a
    paragraph's questions together in their order) shuffled."""
    rng = random.Random(seed)
    out, by_section = [], {}
    for it in items:
        by_section.setdefault(it["section"], {}).setdefault(it["unit"], []).append(it["id"])
    for si in sorted(by_section):
        units = list(by_section[si].values())
        if shuffle:
            rng.shuffle(units)
        for u in units:
            out.extend(u)
    return out


def can_take(conn, test, student):
    return student["batch_id"] in test_batch_ids(conn, test["id"])


def tests_for_student(conn, student, now=None):
    now = time.time() if now is None else now
    rows = conn.execute("SELECT t.* FROM cbt_tests t JOIN cbt_test_batches b ON b.test_id = t.id WHERE b.batch_id = ? "
                        "ORDER BY t.starts_at DESC", (student["batch_id"],)).fetchall()
    out = []
    for t in rows:
        finish_overdue(conn, t, now)
        a = conn.execute("SELECT started_at, submitted_at, score FROM cbt_attempts WHERE test_id = ? AND student_id = ?",
                         (t["id"], student["id"])).fetchone()
        st = state_of(t, now)
        out.append({"id": t["id"], "name": t["name"], "starts_at": t["starts_at"], "ends_at": ends_at(t),
                    "entry_ends": entry_ends(t), "duration_min": t["duration_min"], "state": st,
                    "questions": conn.execute("SELECT COUNT(*) FROM cbt_items WHERE test_id = ?", (t["id"],)).fetchone()[0],
                    "max_marks": t["max_marks"],
                    "attempt": "submitted" if a and a["submitted_at"] else "started" if a else "none",
                    "can_enter": st == "open" and (a is not None or now <= entry_ends(t))})
    return out


def _paper_for(conn, test, attempt):
    item_list, publics = _items_entry(conn, test["id"])
    items = {it["id"]: it for it in item_list}
    layout = json.loads(test["layout"])
    order = json.loads(attempt["item_order"])
    public = []
    for n, iid in enumerate(order, 1):
        it = items.get(iid)
        if not it:
            continue
        pub = dict(publics[iid], id=iid, number=n, section=it["section"])
        public.append(pub)
    return {"test": {"id": test["id"], "name": test["name"], "starts_at": test["starts_at"], "ends_at": ends_at(test),
                     "duration_min": test["duration_min"], "max_marks": test["max_marks"], "title": layout.get("title", "")},
            "sections": layout["sections"], "passages": layout["passages"], "items": public,
            "fig_base": f"/api/cbt/fig/{test['id']}/{fig_sig(test)}/",
            "saved": {"answers": json.loads(attempt["answers"]), "review": json.loads(attempt["review"]),
                      "visited": json.loads(attempt["visited"]), "times": json.loads(attempt["times"]), "seq": attempt["seq"]}}


def start(conn, test_id, student, now=None):
    """Open the test for a student: their attempt is made the first time (with their own question order).
    Returns the paper (no answers, no solutions) and what they saved so far."""
    now = time.time() if now is None else now
    test = test_row(conn, test_id)
    if not can_take(conn, test, student):
        raise CbtError("This test is not for your batch.")
    st = state_of(test, now)
    if st == "upcoming":
        raise CbtError("The test has not started yet.")
    attempt = conn.execute("SELECT * FROM cbt_attempts WHERE test_id = ? AND student_id = ?", (test["id"], student["id"])).fetchone()
    if attempt and attempt["submitted_at"]:
        raise CbtError("You have submitted this test.", )
    if st == "closed":
        if attempt:
            finish_overdue(conn, test, now)
        raise CbtError("The test is over.")
    if not attempt:
        if now > entry_ends(test):
            raise CbtError("The time to start this test is over.")
        order = _order(items_of(conn, test["id"]), test["shuffle"], f"{test['id']}-{student['id']}-{test['fig_secret']}")
        with write_turn(conn):
            conn.execute("INSERT OR IGNORE INTO cbt_attempts (test_id, student_id, started_at, item_order) VALUES (?, ?, ?, ?)",
                         (test["id"], student["id"], now, json.dumps(order)))
        attempt = conn.execute("SELECT * FROM cbt_attempts WHERE test_id = ? AND student_id = ?",
                               (test["id"], student["id"])).fetchone()
    out = _paper_for(conn, test, attempt)
    out["server_now"] = now
    return out


def _clean_payload(body, item_ids):
    answers = body.get("answers") if isinstance(body.get("answers"), dict) else {}
    clean = {}
    for k, v in answers.items():
        if str(k).isdigit() and int(k) in item_ids:
            v = str(v or "").strip()[:MAX_ANSWER_LEN]
            if v:
                clean[str(int(k))] = v
    review = sorted({int(x) for x in (body.get("review") or []) if str(x).isdigit() and int(x) in item_ids})
    visited = sorted({int(x) for x in (body.get("visited") or []) if str(x).isdigit() and int(x) in item_ids})
    times = {}
    for k, v in (body.get("times") if isinstance(body.get("times"), dict) else {}).items():
        if str(k).isdigit() and int(k) in item_ids:
            try:
                times[str(int(k))] = max(0, min(int(float(v)), 6 * 3600))
            except (TypeError, ValueError):
                pass
    try:
        seq = int(body.get("seq") or 0)
    except (TypeError, ValueError):
        seq = 0
    return clean, review, visited, times, seq


def _open_attempt(conn, test, student):
    attempt = conn.execute("SELECT * FROM cbt_attempts WHERE test_id = ? AND student_id = ?", (test["id"], student["id"])).fetchone()
    if not attempt:
        raise CbtError("Start the test first.")
    return attempt


def save(conn, test_id, student, body, now=None):
    """Keep the student's answers. Saves can arrive late or twice on a poor connection: a save older than the
    stored one (seq) changes nothing. Returns {seq, submitted}."""
    now = time.time() if now is None else now
    test = test_row(conn, test_id)
    attempt = _open_attempt(conn, test, student)
    if attempt["submitted_at"]:
        return {"seq": attempt["seq"], "submitted": True}
    if now > ends_at(test) + GRACE:
        finish_overdue(conn, test, now)
        return {"seq": attempt["seq"], "submitted": True}
    item_ids = set(json.loads(attempt["item_order"]))
    answers, review, visited, times, seq = _clean_payload(body, item_ids)
    if seq > attempt["seq"]:
        with write_turn(conn):  # "seq < ?": of two saves racing each other, the newer one stays
            conn.execute("UPDATE cbt_attempts SET answers = ?, review = ?, visited = ?, times = ?, seq = ?, saved_at = ? "
                         "WHERE id = ? AND seq < ? AND submitted_at IS NULL",
                         (json.dumps(answers), json.dumps(review), json.dumps(visited), json.dumps(times), seq, now,
                          attempt["id"], seq))
        return {"seq": seq, "submitted": False}
    return {"seq": attempt["seq"], "submitted": False}


def _finish(conn, test, attempt, now, auto=False):
    items = items_of(conn, test["id"])
    marks, total = mark_attempt(items, json.loads(test["layout"]), json.loads(attempt["answers"]))
    with write_turn(conn):
        conn.execute("UPDATE cbt_attempts SET submitted_at = ?, auto_submitted = ?, score = ?, marks = ? "
                     "WHERE id = ? AND submitted_at IS NULL",
                     (min(now, ends_at(test)) if auto else now, 1 if auto else 0, total, json.dumps(marks), attempt["id"]))


def submit(conn, test_id, student, body=None, now=None):
    """Save the last answers sent and mark the test. Returns the student's result."""
    now = time.time() if now is None else now
    test = test_row(conn, test_id)
    attempt = _open_attempt(conn, test, student)
    if not attempt["submitted_at"]:
        if body and now <= ends_at(test) + GRACE:
            save(conn, test_id, student, body, now)
            attempt = _open_attempt(conn, test, student)
        _finish(conn, test, attempt, now, auto=now > ends_at(test))
    return result_for_student(conn, test_id, student, now)


def finish_overdue(conn, test, now=None):
    """Mark every attempt of a test whose time has run out with what was saved."""
    now = time.time() if now is None else now
    if now <= ends_at(test) + GRACE:
        return 0
    rows = conn.execute("SELECT * FROM cbt_attempts WHERE test_id = ? AND submitted_at IS NULL", (test["id"],)).fetchall()
    for a in rows:
        _finish(conn, test, a, now, auto=True)
    return len(rows)


def _summary(items, layout, marks):
    by_subject = {}
    counts = {"correct": 0, "partial": 0, "wrong": 0, "blank": 0, "extra": 0, NO_KEY: 0}
    for it in items:
        m, res = marks.get(str(it["id"]), [0, "blank"])
        sub = layout["sections"][it["section"]]["subject"]
        s = by_subject.setdefault(sub, {"subject": sub, "score": 0.0, "correct": 0, "partial": 0, "wrong": 0, "blank": 0, "max": 0.0})
        s["score"] = round(s["score"] + m, 2)
        key = res if res in s else "blank"
        s[key] += 1
        counts[res] = counts.get(res, 0) + 1
    for si, sec in enumerate(layout["sections"]):
        keyed = sum(1 for it in items if it["section"] == si and it["answer"])
        n = min(keyed, sec["attempt"]) if sec.get("attempt") else keyed
        by_subject.setdefault(sec["subject"], {"subject": sec["subject"], "score": 0.0, "correct": 0, "partial": 0,
                                               "wrong": 0, "blank": 0, "max": 0.0})["max"] += sec["marks"] * n
    order = [s for s in layout.get("subjects", []) if s in by_subject] + [s for s in by_subject if s not in layout.get("subjects", [])]
    return counts, [by_subject[s] for s in order]


def _ranks(scores):
    """Competition ranks (1, 2, 2, 4) for scores, highest first."""
    ordered = sorted(scores, reverse=True)
    first = {}
    for i, s in enumerate(ordered):
        first.setdefault(s, i + 1)
    return {s: first[s] for s in scores}


def result_for_student(conn, test_id, student, now=None):
    now = time.time() if now is None else now
    test = test_row(conn, test_id)
    finish_overdue(conn, test, now)
    attempt = conn.execute("SELECT * FROM cbt_attempts WHERE test_id = ? AND student_id = ?", (test["id"], student["id"])).fetchone()
    if not attempt or not attempt["submitted_at"]:
        raise CbtError("There is no result yet: the test is not submitted.")
    items = items_of(conn, test["id"])
    layout = json.loads(test["layout"])
    marks = json.loads(attempt["marks"])
    counts, subjects = _summary(items, layout, marks)
    closed = state_of(test, now) == "closed"
    out = {"test": {"id": test["id"], "name": test["name"], "max_marks": test["max_marks"], "ends_at": ends_at(test)},
           "score": attempt["score"], "counts": counts, "subjects": subjects, "closed": closed,
           "submitted_at": attempt["submitted_at"], "auto_submitted": bool(attempt["auto_submitted"]),
           "time_taken": int(attempt["submitted_at"] - attempt["started_at"])}
    if closed:  # ranks only once everyone is done
        scores = [r[0] for r in conn.execute("SELECT score FROM cbt_attempts WHERE test_id = ? AND submitted_at IS NOT NULL", (test["id"],))]
        out["rank"], out["out_of"] = _ranks(scores)[attempt["score"]], len(scores)
    if closed and test["show_key"]:  # the key and solutions only after the test is over for everyone
        answers = json.loads(attempt["answers"])
        by_id = {it["id"]: it for it in items}
        review = []
        for n, iid in enumerate(json.loads(attempt["item_order"]), 1):
            it = by_id.get(iid)
            if not it:
                continue
            pub = json.loads(it["public"])
            pub.update(id=iid, number=n, section=it["section"], answer=it["answer"], solution=it["solution"],
                       solution_figure=("sol-" + it["solution_figure"]) if it["solution_figure"] else None,
                       given=answers.get(str(iid), ""), marks=marks.get(str(iid), [0, "blank"])[0],
                       result=marks.get(str(iid), [0, "blank"])[1])
            review.append(pub)
        out.update(review=review, sections=layout["sections"], passages=layout["passages"],
                   fig_base=f"/api/cbt/fig/{test['id']}/{fig_sig(test)}/")
    return out


# ----------------------------------------------------------------------------------------------
# Results and analysis for admins
# ----------------------------------------------------------------------------------------------

def test_json(conn, test, now=None):
    now = time.time() if now is None else now
    counts = conn.execute("SELECT COUNT(*) AS started, COALESCE(SUM(submitted_at IS NOT NULL), 0) AS submitted "
                          "FROM cbt_attempts WHERE test_id = ?", (test["id"],)).fetchone()
    batch_ids = test_batch_ids(conn, test["id"])
    students = conn.execute(f"SELECT COUNT(*) FROM students WHERE paused = 0 AND batch_id IN ({','.join('?' * len(batch_ids)) or 'NULL'})",
                            batch_ids).fetchone()[0] if batch_ids else 0
    exam = conn.execute("SELECT name FROM exams WHERE id = ?", (test["exam_id"],)).fetchone() if test["exam_id"] else None
    batches = [r[0] for r in conn.execute(f"SELECT name FROM batches WHERE id IN ({','.join('?' * len(batch_ids)) or 'NULL'}) ORDER BY name",
                                          batch_ids)] if batch_ids else []
    layout = json.loads(test["layout"])
    return {"id": test["id"], "name": test["name"], "exam_id": test["exam_id"], "exam": exam["name"] if exam else "",
            "domain": test["domain"], "starts_at": test["starts_at"], "starts_text": ist_text(test["starts_at"]),
            "ends_at": ends_at(test), "entry_ends": entry_ends(test), "duration_min": test["duration_min"],
            "entry_min": test["entry_min"], "shuffle": bool(test["shuffle"]), "show_key": bool(test["show_key"]),
            "state": state_of(test, now), "batch_ids": batch_ids, "batches": batches, "students": students,
            "started": counts["started"], "submitted": counts["submitted"], "max_marks": test["max_marks"],
            "questions": conn.execute("SELECT COUNT(*) FROM cbt_items WHERE test_id = ?", (test["id"],)).fetchone()[0],
            "subjects": layout.get("subjects", []), "copied_at": test["copied_at"],
            "can_change": now < test["starts_at"] and not counts["started"]}


def _students_of(conn, test):
    batch_ids = test_batch_ids(conn, test["id"])
    if not batch_ids:
        return []
    return conn.execute("SELECT s.*, b.name AS batch_name FROM students s JOIN batches b ON b.id = s.batch_id "
                        f"WHERE s.batch_id IN ({','.join('?' * len(batch_ids))}) ORDER BY s.roll", batch_ids).fetchall()


def results(conn, test_id, now=None):
    """Everything the admin's results page shows: the summary, the rank list, subject, question, topic and
    difficulty analysis, and the spread of scores."""
    now = time.time() if now is None else now
    test = test_row(conn, test_id)
    finish_overdue(conn, test, now)
    items = items_of(conn, test["id"])
    layout = json.loads(test["layout"])
    attempts = conn.execute("SELECT a.*, s.roll, s.name, b.name AS batch FROM cbt_attempts a JOIN students s ON s.id = a.student_id "
                            "JOIN batches b ON b.id = s.batch_id WHERE a.test_id = ?", (test["id"],)).fetchall()
    done = [a for a in attempts if a["submitted_at"]]
    ranks = _ranks([a["score"] for a in done])
    max_marks = test["max_marks"] or 0
    rows = []
    for a in done:
        marks = json.loads(a["marks"])
        counts, subjects = _summary(items, layout, marks)
        rows.append({"student_id": a["student_id"], "roll": a["roll"], "name": a["name"], "batch": a["batch"],
                     "score": a["score"], "rank": ranks[a["score"]],
                     "percent": round(100 * a["score"] / max_marks, 1) if max_marks else 0,
                     "correct": counts["correct"], "partial": counts["partial"], "wrong": counts["wrong"],
                     "blank": counts["blank"] + counts.get("extra", 0),
                     "subjects": {s["subject"]: s["score"] for s in subjects},
                     "time_taken": int(a["submitted_at"] - a["started_at"]), "auto": bool(a["auto_submitted"])})
    rows.sort(key=lambda r: (r["rank"], r["name"].lower()))
    n = len(rows)
    for r in rows:  # percentile: the share of students who scored less, plus half of the ties
        below = sum(1 for x in rows if x["score"] < r["score"])
        same = sum(1 for x in rows if x["score"] == r["score"])
        r["percentile"] = round(100 * (below + 0.5 * same) / n, 1) if n else 0
    scores = [r["score"] for r in rows]
    roster = _students_of(conn, test)
    started_ids = {a["student_id"] for a in attempts}
    absent = [{"roll": s["roll"], "name": s["name"], "batch": s["batch_name"]} for s in roster
              if s["id"] not in started_ids and not s["paused"]]
    in_progress = [{"roll": a["roll"], "name": a["name"], "batch": a["batch"]} for a in attempts if not a["submitted_at"]]
    # per question
    per_q = {it["id"]: {"attempted": 0, "correct": 0, "partial": 0, "wrong": 0, "time": 0, "answers": {}} for it in items}
    for a in done:
        marks, answers, times = json.loads(a["marks"]), json.loads(a["answers"]), json.loads(a["times"])
        for it in items:
            q = per_q[it["id"]]
            m, res = marks.get(str(it["id"]), [0, "blank"])
            q["time"] += times.get(str(it["id"]), 0)
            if res in ("correct", "partial", "wrong"):
                q["attempted"] += 1
                q[res] += 1
                if res == "wrong":
                    g = answers.get(str(it["id"]), "")
                    q["answers"][g] = q["answers"].get(g, 0) + 1
    questions = []
    for n_, it in enumerate(items, 1):
        q = per_q[it["id"]]
        sec = layout["sections"][it["section"]]
        pub = json.loads(it["public"])
        common = max(q["answers"].items(), key=lambda kv: kv[1]) if q["answers"] else None
        questions.append({"number": n_, "item_id": it["id"], "subject": sec["subject"], "section": sec["name"],
                          "qtype": it["qtype"], "topic": it["topic"], "difficulty": it["difficulty"],
                          "text": pub["text"][:160], "answer": it["answer"], "has_key": bool(it["answer"]),
                          "attempted": q["attempted"], "correct": q["correct"], "partial": q["partial"], "wrong": q["wrong"],
                          "accuracy": round(100 * (q["correct"] + 0.5 * q["partial"]) / q["attempted"], 1) if q["attempted"] else None,
                          "attempt_rate": round(100 * q["attempted"] / len(done), 1) if done else 0,
                          "avg_time": round(q["time"] / len(done)) if done else 0,
                          "common_wrong": {"answer": common[0], "count": common[1]} if common else None})

    def group(key_fn):
        out = {}
        for q in questions:
            if not q["has_key"]:
                continue
            g = out.setdefault(key_fn(q), {"questions": 0, "attempted": 0, "correct": 0, "partial": 0, "wrong": 0})
            g["questions"] += 1
            for k in ("attempted", "correct", "partial", "wrong"):
                g[k] += q[k]
        for name, g in out.items():
            g["name"] = name
            g["accuracy"] = round(100 * (g["correct"] + 0.5 * g["partial"]) / g["attempted"], 1) if g["attempted"] else None
            g["attempt_rate"] = round(100 * g["attempted"] / (g["questions"] * len(done)), 1) if done else 0
        return list(out.values())

    topics = sorted(group(lambda q: f"{q['subject']}: {q['topic'] or 'No topic'}"), key=lambda g: (g["accuracy"] is None, g["accuracy"] or 0))
    # for the charts: each topic's subject and name apart, the answers left blank, and how many students got at
    # least one of its questions wrong
    wrong_students = {}
    keyed = {it["id"]: it for it in items if it["answer"]}
    for a in done:
        marks = json.loads(a["marks"])
        hit = set()
        for iid, it in keyed.items():
            if marks.get(str(iid), [0, "blank"])[1] == "wrong":
                hit.add(f"{layout['sections'][it['section']]['subject']}: {it['topic'] or 'No topic'}")
        for k in hit:
            wrong_students[k] = wrong_students.get(k, 0) + 1
    for g in topics:
        subject, _, name = g["name"].partition(": ")
        g.update(subject=subject, topic=name, blank=g["questions"] * len(done) - g["attempted"],
                 students_wrong=wrong_students.get(g["name"], 0))
    difficulty = sorted(group(lambda q: engine.LEVEL_NAMES.get(q["difficulty"], "medium")),
                        key=lambda g: ["easy", "medium", "hard"].index(g["name"]) if g["name"] in ("easy", "medium", "hard") else 9)
    subjects = []
    for sub in layout.get("subjects", []):
        vals = [r["subjects"].get(sub, 0) for r in rows]
        sub_max = sum(sec["marks"] * (min(cnt, sec["attempt"]) if sec.get("attempt") else cnt)
                      for si, sec in enumerate(layout["sections"]) if sec["subject"] == sub
                      for cnt in [sum(1 for it in items if it["section"] == si and it["answer"])])
        subjects.append({"subject": sub, "max": sub_max, "average": round(statistics.mean(vals), 2) if vals else 0,
                         "highest": max(vals) if vals else 0, "lowest": min(vals) if vals else 0})
    # the spread: ten bands of the maximum marks (negative scores fall in the first)
    bands = []
    if max_marks > 0:
        step = max_marks / 10
        for i in range(10):
            low, high = i * step, (i + 1) * step
            cnt = sum(1 for s in scores if (s < high or i == 9) and (s >= low or i == 0))
            bands.append({"from": round(low, 1), "to": round(high, 1), "students": cnt})
    summary = {"appeared": len(attempts), "submitted": n, "in_progress": len(in_progress), "absent": len(absent),
               "average": round(statistics.mean(scores), 2) if scores else 0,
               "median": round(statistics.median(scores), 2) if scores else 0,
               "highest": max(scores) if scores else 0, "lowest": min(scores) if scores else 0,
               "max_marks": max_marks}
    if now > ends_at(test) + GRACE:  # every attempt is final by now
        update_error_bank(conn, test, items, questions, n)
    return {"test": test_json(conn, test, now), "summary": summary, "ranklist": rows, "absent": absent,
            "in_progress": in_progress, "subjects": subjects, "questions": questions, "topics": topics,
            "difficulty": difficulty, "bands": bands, "sections": layout["sections"]}


def _bank_question(conn, item):
    """The bank question a test item was copied from: stored for new tests, else found by its exact text."""
    keys = item.keys()
    if "source_qid" in keys and item["source_qid"]:
        row = conn.execute("SELECT id FROM questions WHERE id = ?", (item["source_qid"],)).fetchone()
        return row and row[0]
    text = json.loads(item["public"]).get("text") or ""
    rows = conn.execute("SELECT id FROM questions WHERE text_key = ? LIMIT 2", (engine.text_key(text),)).fetchall()
    return rows[0][0] if len(rows) == 1 else None


def update_error_bank(conn, test, items, questions, submitted):
    """Once a test is over: each bank question that at least half the students got wrong goes to the error bank.
    It counts as fresh again for every batch, so it can go in any paper, and an error-bank paper can be made
    from these alone. Each test is looked at once. Returns how many questions were added."""
    if submitted < ERROR_MIN_STUDENTS or conn.execute(
            "SELECT 1 FROM cbt_error_bank_done WHERE test_id = ?", (test["id"],)).fetchone():
        return 0
    added = 0
    by_item = {it["id"]: it for it in items}
    for q in questions:
        if not q["has_key"]:
            continue
        rate = q["wrong"] / submitted
        if rate < ERROR_SHARE:
            continue
        qid = _bank_question(conn, by_item[q["item_id"]])
        if not qid:
            continue  # a PYQ library question: the library is shared, so it has no error bank
        row = conn.execute("SELECT error_bank, passage_id FROM questions WHERE id = ?", (qid,)).fetchone()
        if not row or row["passage_id"]:
            continue  # a paragraph's questions stay together, so one of them is not moved alone
        if not row["error_bank"]:
            conn.execute("DELETE FROM question_usage WHERE question_id = ?", (qid,))
            added += 1
        conn.execute("UPDATE questions SET error_bank = 1, error_rate = ? WHERE id = ?", (round(rate, 3), qid))
    conn.execute("INSERT INTO cbt_error_bank_done (test_id, at, added) VALUES (?, ?, ?)", (test["id"], time.time(), added))
    return added


def student_report(conn, test_id, student_id, now=None):
    """One student's analysis for the admin: score, rank, subjects, topics, and each question with their answer,
    the key, the marks and the time spent."""
    now = time.time() if now is None else now
    test = test_row(conn, test_id)
    finish_overdue(conn, test, now)
    s = conn.execute("SELECT s.*, b.name AS batch_name FROM students s JOIN batches b ON b.id = s.batch_id WHERE s.id = ?",
                     (int(student_id),)).fetchone()
    if not s or s["batch_id"] not in test_batch_ids(conn, test["id"]):
        a = conn.execute("SELECT 1 FROM cbt_attempts WHERE test_id = ? AND student_id = ?", (test["id"], int(student_id))).fetchone()
        if not s or not a:
            raise CbtError("That student is not in this test.")
    attempt = conn.execute("SELECT * FROM cbt_attempts WHERE test_id = ? AND student_id = ?", (test["id"], s["id"])).fetchone()
    base = {"student": student_json(s), "test": test_json(conn, test, now)}
    if not attempt:
        return dict(base, status="absent")
    if not attempt["submitted_at"]:
        answered = len(json.loads(attempt["answers"]))
        return dict(base, status="in_progress", answered=answered, saved_at=attempt["saved_at"])
    items = items_of(conn, test["id"])
    layout = json.loads(test["layout"])
    marks, answers, times = json.loads(attempt["marks"]), json.loads(attempt["answers"]), json.loads(attempt["times"])
    counts, subjects = _summary(items, layout, marks)
    scores = [r[0] for r in conn.execute("SELECT score FROM cbt_attempts WHERE test_id = ? AND submitted_at IS NOT NULL", (test["id"],))]
    topic_stats = {}
    qs = []
    order = {iid: n for n, iid in enumerate(json.loads(attempt["item_order"]), 1)}
    for n, it in enumerate(items, 1):
        m, res = marks.get(str(it["id"]), [0, "blank"])
        sec = layout["sections"][it["section"]]
        qs.append({"number": n, "their_number": order.get(it["id"]), "subject": sec["subject"], "topic": it["topic"],
                   "difficulty": it["difficulty"], "qtype": it["qtype"], "given": answers.get(str(it["id"]), ""),
                   "answer": it["answer"], "marks": m, "result": res, "time": times.get(str(it["id"]), 0)})
        if it["answer"]:
            t = topic_stats.setdefault(f"{sec['subject']}: {it['topic'] or 'No topic'}",
                                       {"questions": 0, "correct": 0, "partial": 0, "wrong": 0, "blank": 0, "marks": 0.0, "max": 0.0})
            t["questions"] += 1
            t[res if res in ("correct", "partial", "wrong") else "blank"] += 1
            t["marks"] = round(t["marks"] + m, 2)
            t["max"] += sec["marks"]
    topics = [dict(v, name=k, percent=round(100 * v["marks"] / v["max"], 1) if v["max"] else 0) for k, v in topic_stats.items()]
    topics.sort(key=lambda t: t["percent"])
    return dict(base, status="submitted", score=attempt["score"], rank=_ranks(scores)[attempt["score"]], out_of=len(scores),
                counts=counts, subjects=subjects, topics=topics, questions=qs,
                time_taken=int(attempt["submitted_at"] - attempt["started_at"]), auto_submitted=bool(attempt["auto_submitted"]),
                average=round(statistics.mean(scores), 2) if scores else 0)


def ranklist_csv(conn, test_id, now=None):
    import csv
    import io
    data = results(conn, test_id, now)
    subjects = data["test"]["subjects"]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Rank", "Roll", "Name", "Batch", "Score", "Out of", "Percent", "Percentile", *subjects,
                "Correct", "Partly correct", "Wrong", "Not answered", "Minutes taken"])
    for r in data["ranklist"]:
        w.writerow([r["rank"], r["roll"], r["name"], r["batch"], r["score"], data["summary"]["max_marks"], r["percent"],
                    r["percentile"], *[r["subjects"].get(s, 0) for s in subjects], r["correct"], r["partial"], r["wrong"],
                    r["blank"], round(r["time_taken"] / 60)])
    for s in data["absent"]:
        w.writerow(["Absent", s["roll"], s["name"], s["batch"]])
    return buf.getvalue()
