"""Marks of paper tests: typed in, or read from a filled sheet, so a student's profile shows every test,
online and on paper, in one growth curve.

A paper test belongs to one batch and one of its exams. Its subjects each have their own maximum (one subject
called "Total" when the institute keeps only a total). A student with no row in paper_marks was absent."""
import json
import re
import time
from datetime import date, datetime, timedelta, timezone

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
IST = timezone(timedelta(hours=5, minutes=30))

SCHEMA = """
CREATE TABLE IF NOT EXISTS paper_tests (
    id INTEGER PRIMARY KEY,
    batch_id INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
    exam_id INTEGER REFERENCES exams(id) ON DELETE SET NULL,
    name TEXT NOT NULL,
    held_on TEXT NOT NULL,
    domain TEXT NOT NULL DEFAULT '',
    test_type TEXT NOT NULL DEFAULT '',
    subjects TEXT NOT NULL,
    created_by INTEGER,
    created_at REAL NOT NULL DEFAULT (strftime('%s', 'now')),
    updated_at REAL
);
CREATE INDEX IF NOT EXISTS idx_paper_tests_batch ON paper_tests (batch_id, held_on);
CREATE TABLE IF NOT EXISTS paper_marks (
    test_id INTEGER NOT NULL REFERENCES paper_tests(id) ON DELETE CASCADE,
    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    marks TEXT NOT NULL,
    PRIMARY KEY (test_id, student_id)
);
-- Who may open student profiles and marks, per exam: given by the head admin (any exam) or an exam admin (theirs).
-- The head admin and exam admins (for their own exams) always may.
CREATE TABLE IF NOT EXISTS student_reviewers (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    exam TEXT NOT NULL,
    granted_by INTEGER,
    granted_at REAL NOT NULL DEFAULT (strftime('%s', 'now')),
    PRIMARY KEY (user_id, exam)
);
"""


def reviewer_exams(conn, user_id):
    return [r[0] for r in conn.execute("SELECT exam FROM student_reviewers WHERE user_id = ? ORDER BY exam", (user_id,))]


def set_reviewer(conn, user_id, exams, allowed, by=None):
    """Give or take the student review permission in the exams the admin runs (others stay as they are)."""
    want = {e for e in exams if e in allowed}
    for e in allowed:
        if e in want:
            conn.execute("INSERT OR IGNORE INTO student_reviewers (user_id, exam, granted_by) VALUES (?, ?, ?)", (user_id, e, by))
        else:
            conn.execute("DELETE FROM student_reviewers WHERE user_id = ? AND exam = ?", (user_id, e))
    return reviewer_exams(conn, user_id)


class MarksError(Exception):
    pass


def ensure(conn):
    conn.executescript(SCHEMA)


def held_at(day):
    """The test day as a time to sort with the online tests: 10 AM in India."""
    d = date.fromisoformat(day)
    return datetime(d.year, d.month, d.day, 10, 0, tzinfo=IST).timestamp()


ALIASES = {"maths": "mathematics", "math": "mathematics", "phy": "physics", "chem": "chemistry", "bio": "biology",
           "botany": "botany", "zoology": "zoology"}


def subject_name(conn, name):
    """The institute's own spelling of a subject (so "maths" from a sheet joins Mathematics from the online tests)."""
    key = ALIASES.get(name.lower(), name.lower())
    row = conn.execute("SELECT name FROM subjects WHERE name = ? COLLATE NOCASE", (key,)).fetchone()
    return row[0] if row else name


def _num(value, what):
    if isinstance(value, bool):
        raise MarksError(f"{what} must be a number.")
    try:
        n = float(str(value).strip())
    except (TypeError, ValueError):
        raise MarksError(f"{what} must be a number.")
    if n != n or abs(n) > 100000:
        raise MarksError(f"{what} must be a number.")
    return int(n) if n == int(n) else round(n, 2)


def clean(conn, batch_id, body, allowed_exams):
    """The test's details, checked: (fields, subjects, marks {student id: {subject: score}})."""
    name = " ".join(str(body.get("name") or "").split())[:120]
    if not name:
        raise MarksError("Give the test a name.")
    held_on = str(body.get("held_on") or "").strip()
    if not DATE_RE.match(held_on):
        raise MarksError("Give the test date as YYYY-MM-DD.")
    try:
        day = date.fromisoformat(held_on)
    except ValueError:
        raise MarksError("That test date does not exist.")
    if day > datetime.now(IST).date():
        raise MarksError("That date is still to come. Marks go in once the test is held.")
    domain = str(body.get("domain") or "").strip()
    if domain not in allowed_exams:
        raise MarksError("Pick one of the batch's exams.")
    test_type = " ".join(str(body.get("test_type") or "").split())[:60] or "Paper test"
    subjects, seen = [], set()
    for s in body.get("subjects") or []:
        given = " ".join(str((s or {}).get("subject") or "").split())[:60]
        if not given:
            continue
        nm = "Total" if given.lower() == "total" else subject_name(conn, given)
        if nm.lower() in seen:
            raise MarksError(f"{nm} is listed twice.")
        seen.add(nm.lower())
        mx = _num(s.get("max"), f"The maximum for {nm}")
        if mx <= 0:
            raise MarksError(f"The maximum for {nm} must be more than 0.")
        subjects.append({"subject": nm, "max": mx, "given": given})
    if not subjects:
        raise MarksError("Add at least one subject, or one called Total.")
    if any(s["subject"] == "Total" for s in subjects) and len(subjects) > 1:
        raise MarksError("Keep Total only when it is the one subject. With subjects, the total is added up for you.")
    if len(subjects) > 12:
        raise MarksError("A test can have at most 12 subjects.")
    roster = {r[0] for r in conn.execute("SELECT id FROM students WHERE batch_id = ?", (batch_id,))}
    marks = {}
    for sid, row in (body.get("marks") or {}).items():
        try:
            sid = int(sid)
        except (TypeError, ValueError):
            raise MarksError("A row of marks names no student.")
        if sid not in roster:
            raise MarksError("A row of marks is for a student who is not in this batch.")
        if row is None:
            continue  # absent
        if not isinstance(row, dict):
            raise MarksError("Marks must be given subject by subject.")
        got = {}
        for s in subjects:
            v = row.get(s["subject"], row.get(s.get("given", s["subject"])))
            if v is None or str(v).strip() == "":
                raise MarksError(f"A student has no {s['subject']} marks. Fill them in, or mark the student absent.")
            n = _num(v, f"{s['subject']} marks")
            if n > s["max"]:
                raise MarksError(f"{s['subject']} marks of {n} are more than the maximum of {s['max']}.")
            if n < -s["max"]:
                raise MarksError(f"{s['subject']} marks of {n} are too far below zero.")
            got[s["subject"]] = n
        marks[sid] = got
    exam_id = body.get("exam_id")
    if exam_id not in (None, ""):
        try:
            exam_id = int(exam_id)
        except (TypeError, ValueError):
            raise MarksError("That paper exam was not found.")
        if not conn.execute("SELECT 1 FROM exams WHERE id = ? AND batch_id = ?", (exam_id, batch_id)).fetchone():
            raise MarksError("That paper exam was not found.")
    else:
        exam_id = None
    subjects = [{"subject": s["subject"], "max": s["max"]} for s in subjects]
    return {"name": name, "held_on": held_on, "domain": domain, "test_type": test_type, "exam_id": exam_id}, subjects, marks


def save(conn, batch_id, body, allowed_exams, user_id=None, test_id=None):
    fields, subjects, marks = clean(conn, batch_id, body, allowed_exams)
    if test_id is None:
        test_id = conn.execute(
            "INSERT INTO paper_tests (batch_id, exam_id, name, held_on, domain, test_type, subjects, created_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (batch_id, fields["exam_id"], fields["name"], fields["held_on"], fields["domain"], fields["test_type"],
             json.dumps(subjects), user_id)).lastrowid
    else:
        conn.execute("UPDATE paper_tests SET exam_id = ?, name = ?, held_on = ?, domain = ?, test_type = ?, subjects = ?, "
                     "updated_at = ? WHERE id = ?",
                     (fields["exam_id"], fields["name"], fields["held_on"], fields["domain"], fields["test_type"],
                      json.dumps(subjects), time.time(), test_id))
        conn.execute("DELETE FROM paper_marks WHERE test_id = ?", (test_id,))
    conn.executemany("INSERT INTO paper_marks (test_id, student_id, marks) VALUES (?, ?, ?)",
                     [(test_id, sid, json.dumps(m)) for sid, m in marks.items()])
    return test_id


def _summary(conn, t):
    subjects = json.loads(t["subjects"])
    mx = sum(s["max"] for s in subjects)
    scores = [sum(json.loads(m).values()) for (m,) in conn.execute("SELECT marks FROM paper_marks WHERE test_id = ?", (t["id"],))]
    return {"id": t["id"], "batch_id": t["batch_id"], "exam_id": t["exam_id"], "name": t["name"], "held_on": t["held_on"],
            "domain": t["domain"], "test_type": t["test_type"], "subjects": subjects, "max_marks": mx,
            "entered": len(scores), "average": round(sum(scores) / len(scores), 1) if scores else None,
            "top": max(scores) if scores else None}


def batch_overview(conn, batch_id):
    """The batch's paper tests (newest first), its students, and its paper exams already held that have no marks yet."""
    tests = [_summary(conn, t) for t in conn.execute(
        "SELECT * FROM paper_tests WHERE batch_id = ? ORDER BY held_on DESC, id DESC", (batch_id,))]
    students = [dict(r) for r in conn.execute(
        "SELECT id, roll, name, paused FROM students WHERE batch_id = ? ORDER BY roll COLLATE NOCASE", (batch_id,))]
    today = datetime.now(IST).date().isoformat()
    done = {t["exam_id"] for t in tests if t["exam_id"]}
    online = set()
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'cbt_tests'").fetchone():
        online = {r[0] for r in conn.execute("SELECT exam_id FROM cbt_tests WHERE exam_id IS NOT NULL")}
    exams = []
    for e in conn.execute("SELECT id, name, exam_date, domain, test_type FROM exams WHERE batch_id = ? AND exam_date <= ? "
                          "ORDER BY exam_date DESC, id DESC LIMIT 60", (batch_id, today)):
        if len(exams) >= 6:
            break
        if e["id"] in done or e["id"] in online:
            continue
        subs = [r[0] for r in conn.execute(
            "SELECT s.name FROM exam_sections x JOIN workspaces w ON w.id = x.workspace_id JOIN subjects s ON s.id = w.subject_id "
            "WHERE x.exam_id = ? ORDER BY x.pos", (e["id"],))]
        exams.append({"id": e["id"], "name": e["name"], "held_on": e["exam_date"], "domain": e["domain"] or "",
                      "test_type": e["test_type"] or "", "subjects": subs})
    types = sorted({r[0] for r in conn.execute("SELECT test_type FROM paper_tests WHERE test_type != ''")}
                   | {r[0] for r in conn.execute("SELECT test_type FROM exams WHERE test_type != ''")})
    return {"tests": tests, "students": students, "exams": exams, "test_types": types}


def get(conn, test_id):
    t = conn.execute("SELECT * FROM paper_tests WHERE id = ?", (test_id,)).fetchone()
    if not t:
        return None
    out = _summary(conn, t)
    out["marks"] = {str(sid): json.loads(m) for sid, m in conn.execute(
        "SELECT student_id, marks FROM paper_marks WHERE test_id = ?", (test_id,))}
    return out


def events(conn, batch_id, student_id):
    """The batch's paper tests in the shape the profile uses: one dict per test with every batch student's marks."""
    out = []
    for t in conn.execute("SELECT * FROM paper_tests WHERE batch_id = ? ORDER BY held_on, id", (batch_id,)):
        subjects = json.loads(t["subjects"])
        rows = {sid: json.loads(m) for sid, m in conn.execute(
            "SELECT pm.student_id, pm.marks FROM paper_marks pm JOIN students s ON s.id = pm.student_id "
            "WHERE pm.test_id = ? AND s.batch_id = ?", (t["id"], batch_id))}
        def subs(m):
            return [{"subject": s["subject"], "score": m.get(s["subject"], 0), "max": s["max"]}
                    for s in subjects if s["subject"].lower() != "total"]
        out.append({"key": "p" + str(t["id"]), "test_id": t["id"], "kind": "paper", "name": t["name"],
                    "starts_at": held_at(t["held_on"]), "domain": t["domain"], "test_type": t["test_type"] or "Paper test",
                    "max_marks": sum(s["max"] for s in subjects),
                    "batch": [(sum(m.values()), subs(m)) for m in rows.values()],
                    "all": [sum(m.values()) for m in rows.values()],
                    "mine": (sum(rows[student_id].values()), subs(rows[student_id])) if student_id in rows else None})
    return out
