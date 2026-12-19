"""Subjects and topics: the syllabus by exam, how many questions each topic holds in that exam's bank, the chapters
each batch has been taught so far, and the institute's own topics.

"Taught so far" is one row per batch, subject and chapter. Make a paper starts with only those chapters picked
(the chapters every batch of the paper has finished), so a weekly test stays inside what was taught.
"""
import time

import syllabus

SCHEMA = """
CREATE TABLE IF NOT EXISTS taught_chapters (
    batch_id INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
    subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
    chapter TEXT NOT NULL,
    marked_by INTEGER,
    marked_at REAL NOT NULL,
    PRIMARY KEY (batch_id, subject_id, chapter)
);
"""

# Question counts that mark a topic as thin or well stocked (shown on the screen with these words).
THIN, GOOD = 10, 25


class TopicError(Exception):
    pass


def ensure(conn):
    conn.executescript(SCHEMA)


def taught(conn, subject_id=None):
    """{batch_id: {subject_id: [chapter, ...]}} (one subject's only when given)."""
    out = {}
    q = "SELECT batch_id, subject_id, chapter FROM taught_chapters"
    rows = conn.execute(q + (" WHERE subject_id = ?" if subject_id else "") + " ORDER BY marked_at",
                        (subject_id,) if subject_id else ())
    for r in rows:
        out.setdefault(r["batch_id"], {}).setdefault(r["subject_id"], []).append(r["chapter"])
    return out


def chapters_of(conn, subject_id):
    """Every chapter name a subject's topics use (master and the institute's own)."""
    return {r[0] for r in conn.execute("SELECT DISTINCT chapter FROM topics WHERE subject_id = ? AND chapter != ''", (subject_id,))}


def set_taught(conn, batch_id, subject_id, chapters, done, by):
    if not conn.execute("SELECT 1 FROM subjects WHERE id = ?", (subject_id,)).fetchone():
        raise TopicError("Subject not found.")
    known = chapters_of(conn, subject_id)
    for ch in chapters:
        if ch not in known:
            raise TopicError(f"{ch} is not a chapter of this subject.")
        if done:
            conn.execute("INSERT OR IGNORE INTO taught_chapters (batch_id, subject_id, chapter, marked_by, marked_at) "
                         "VALUES (?, ?, ?, ?, ?)", (batch_id, subject_id, ch, by, time.time()))
        else:
            conn.execute("DELETE FROM taught_chapters WHERE batch_id = ? AND subject_id = ? AND chapter = ?",
                         (batch_id, subject_id, ch))
    return taught(conn, subject_id).get(batch_id, {}).get(subject_id, [])


def _counts(conn):
    """{(topic_id, exam): [approved, waiting]}: a question counts under its main topic and its extra topics."""
    out = {}
    rows = conn.execute(
        "SELECT x.topic_id, w.exam, SUM(q.review = 'approved'), SUM(q.review = 'pending') FROM ("
        " SELECT id AS question_id, topic_id FROM questions UNION SELECT question_id, topic_id FROM question_topics"
        ") x JOIN questions q ON q.id = x.question_id JOIN workspaces w ON w.id = q.workspace_id "
        "GROUP BY x.topic_id, w.exam")
    for tid, exam, approved, waiting in rows:
        out[(tid, exam or "")] = [approved or 0, waiting or 0]
    return out


def overview(conn, exams, master=None):
    """Everything the screen shows, for these exams (the ones the person manages)."""
    master = master or syllabus.load()
    counts = _counts(conn)
    banks = {}
    for r in conn.execute("SELECT id, exam, subject_id FROM workspaces"):
        banks.setdefault(r["subject_id"], {})[r["exam"]] = r["id"]
    subjects = []
    for s in conn.execute("SELECT id, name, master_key FROM subjects ORDER BY name"):
        cls_of = {}
        topics = []
        for t in conn.execute("SELECT id, name, kind, master_key, chapter, exams, active FROM topics WHERE subject_id = ? "
                              "ORDER BY CASE kind WHEN 'master' THEN 0 WHEN 'custom' THEN 1 ELSE 2 END, pos, name", (s["id"],)):
            q = {e: counts.get((t["id"], e), [0, 0]) for e in exams}
            if t["kind"] == "master":
                m = master["topics"].get(t["master_key"]) or {}
                cls = m.get("cls") or 0
                if t["chapter"] and cls:
                    cls_of.setdefault(t["chapter"], cls)
                if not t["active"] and not any(sum(v) for v in q.values()):
                    continue
            topics.append({"id": t["id"], "name": t["name"], "kind": t["kind"], "chapter": t["chapter"],
                           "exams": [e for e in t["exams"].split(",") if e], "active": bool(t["active"]), "questions": q})
        for t in topics:
            t["cls"] = cls_of.get(t["chapter"], 0)
        in_exams = sorted({e for t in topics if t["kind"] == "master" and t["active"] for e in t["exams"]} & set(exams))
        subjects.append({"id": s["id"], "name": s["name"], "key": s["master_key"] or "", "exams": in_exams,
                         "banks": {e: banks.get(s["id"], {}).get(e) for e in exams if banks.get(s["id"], {}).get(e)},
                         "topics": topics})
    return {"exams": list(exams), "subjects": subjects, "taught": {str(k): v for k, v in taught(conn).items()},
            "thin": THIN, "good": GOOD}
