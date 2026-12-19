"""The PYQ desk: the platform owner's own workspace for filling the shared PYQ library.

It is an ordinary institute folder (data/institutes/pyq-desk/) marked kind = 'library' in control.db, so the owner
gets every upload and review tool institutes have: many past papers at once, the background reader, AI diagram
crops, Save clean, the formula editor. It is never listed on the owner page, never counted as "the only institute",
and nobody signs in to it with a password: the owner page hands the owner in with a one-time link (`handoff`).

Questions approved in the desk reach institutes only when the owner presses Publish (`publish`): each approved
question not published yet is copied into data/library.db with its subject, master topic, exam, year and shift, and
its diagrams. Institutes see library questions of the exams they are licensed for (library.py). A question edited
in the desk after publishing keeps its library copy; delete that copy on the owner's PYQ library screen and publish
again (a library copy that is gone is published again).
"""
import os
import re
import secrets
import sqlite3
import tempfile
import time

import control
import db
import engine
import exporter
import library
import library_import
import tenancy

SLUG = "pyq-desk"
NAME = "PYQ library desk"
USERNAME = "qrafted-owner"
HANDOFF_TTL = 120  # seconds a link from the owner page works (once)

DESK_SCHEMA = """
CREATE TABLE IF NOT EXISTS pyq_published (
    question_id INTEGER PRIMARY KEY,
    lib_id INTEGER NOT NULL,
    lib_kind TEXT NOT NULL DEFAULT 'question',
    at REAL NOT NULL
);
"""


class DeskError(Exception):
    pass


def is_desk(inst):
    return bool(inst) and inst.get("kind") == "library"


def desk_slug(cc):
    row = cc.execute("SELECT slug FROM institutes WHERE kind = 'library' ORDER BY id LIMIT 1").fetchone()
    return row["slug"] if row else None


def ensure(cc):
    """Create the desk the first time (control rows and its folder). Returns its slug."""
    slug = desk_slug(cc)
    if slug is None:
        if cc.execute("SELECT 1 FROM institutes WHERE slug = ?", (SLUG,)).fetchone():
            raise DeskError(f"An institute already uses the code {SLUG}. Rename it before opening the PYQ desk.")
        control.add_institute(cc, SLUG, NAME, "2099-12-31", list(control.EXAMS), plan="internal", actor="system",
                              access="full", paper_cap=None, tier="pro")
        cc.execute("UPDATE institutes SET kind = 'library' WHERE slug = ?", (SLUG,))
        slug = SLUG
    if not tenancy.exists(slug):
        tenancy.create(slug, USERNAME, secrets.token_urlsafe(24), "Qrafted")
    return slug


def new_handoff(cc, owner_id, slug):
    """A one-time token for the link into the desk (kept as a hash)."""
    token = secrets.token_urlsafe(24)
    cc.execute("DELETE FROM owner_handoffs WHERE created_at < ?", (time.time() - HANDOFF_TTL,))
    cc.execute("INSERT INTO owner_handoffs (token, slug, owner_id, created_at) VALUES (?, ?, ?, ?)",
               (db.token_hash(token), slug, int(owner_id), time.time()))
    return token


def take_handoff(cc, slug, token):
    """True once for a valid, fresh token for this desk; it can never be used again."""
    key = db.token_hash(str(token or ""))
    row = cc.execute("SELECT slug, created_at FROM owner_handoffs WHERE token = ?", (key,)).fetchone()
    cc.execute("DELETE FROM owner_handoffs WHERE token = ? OR created_at < ?", (key, time.time() - HANDOFF_TTL))
    return bool(row) and row["slug"] == slug and time.time() - row["created_at"] <= HANDOFF_TTL


def desk_user(conn):
    """The desk's head admin (the owner, inside the desk); made again if someone deleted it."""
    row = conn.execute("SELECT id FROM users WHERE username = ?", (USERNAME,)).fetchone()
    if row:
        conn.execute("UPDATE users SET role = 'admin' WHERE id = ?", (row["id"],))
        return row["id"]
    return db.create_user(conn, USERNAME, "Qrafted", secrets.token_urlsafe(24), "admin")


# ----------------------------------------------------------------------------------------------
# Publishing to the shared library
# ----------------------------------------------------------------------------------------------

YEAR = re.compile(r"(?<!\d)((?:19|20)\d\d)(?!\d)")
SHIFT = re.compile(r"shift\s*-?\s*(\d)", re.I)


def _init(conn):
    conn.executescript(DESK_SCHEMA)


def _year_shift(ref):
    ref = str(ref or "")
    y = YEAR.search(ref)
    s = SHIFT.search(ref)
    shift = ""
    if s:
        date = re.search(r"(\d{1,2}\s+[A-Z][a-z]+)", ref)
        shift = (date.group(1) + " " if date else "") + "shift " + s.group(1)
    return (int(y.group(1)) if y else None), shift


def _alive(lconn, kind, lib_id):
    table = "passages" if kind == "passage" else "questions"
    return bool(lconn.execute(f"SELECT 1 FROM {table} WHERE id = ?", (lib_id,)).fetchone())


def _banks(conn):
    return conn.execute(
        "SELECT w.id, w.exam, s.name AS subject, s.master_key FROM workspaces w JOIN subjects s ON s.id = w.subject_id "
        "WHERE w.exam IS NOT NULL ORDER BY w.exam, s.name").fetchall()


def _waiting(conn, lconn, ws_id):
    """Approved questions of a bank that are not in the library: (singles, {passage_id: members})."""
    done = {r["question_id"]: r for r in conn.execute(
        "SELECT p.question_id, p.lib_id, p.lib_kind FROM pyq_published p JOIN questions q ON q.id = p.question_id "
        "WHERE q.workspace_id = ?", (ws_id,))}
    rows = exporter.questions_of(conn, ws_id)
    singles, groups = [], {}
    for r in rows:
        if r["review"] != "approved":
            continue
        pub = done.get(r["id"])
        if pub and (lconn is None or _alive(lconn, pub["lib_kind"], pub["lib_id"])):
            continue
        if r["passage_id"] is None:
            singles.append(r)
        else:
            groups.setdefault(r["passage_id"], []).append(r)
    return singles, groups


def status(conn):
    """Per bank: approved questions waiting to be published and those already in the library."""
    _init(conn)
    path = library.db_path()
    lconn = library.open_rw() if os.path.isfile(path) else None
    try:
        out = []
        for b in _banks(conn):
            singles, groups = _waiting(conn, lconn, b["id"])
            waiting = len(singles) + sum(len(m) for m in groups.values())
            published = conn.execute("SELECT COUNT(*) FROM pyq_published p JOIN questions q ON q.id = p.question_id "
                                     "WHERE q.workspace_id = ?", (b["id"],)).fetchone()[0]
            pending = conn.execute("SELECT COUNT(*) FROM questions WHERE workspace_id = ? AND review != 'approved'",
                                   (b["id"],)).fetchone()[0]
            if waiting or published or pending:
                out.append({"ws_id": b["id"], "exam": b["exam"], "subject": b["subject"], "waiting": waiting,
                            "published": published, "unreviewed": pending,
                            "publishable": b["exam"] in library.EXAM_BITS and bool(b["master_key"])})
        return {"banks": out, "waiting": sum(x["waiting"] for x in out if x["publishable"])}
    finally:
        if lconn is not None:
            lconn.close()


def _topic_key(conn, topic_id):
    row = conn.execute("SELECT master_key FROM topics WHERE id = ?", (topic_id,)).fetchone()
    return row["master_key"] if row and row["master_key"] else None


def _entry(conn, r, figs, out_dir):
    e = exporter.question_entry(r, exporter.copy_figure(conn, r["figure_id"], out_dir),
                                exporter.copy_figure(conn, r["solution_figure_id"], out_dir), conn, out_dir)
    out = library_import._entry_from_export(e, figs, e.get("inline_figures") or {})
    year, shift = _year_shift(r["source_ref"])
    out.update(topic=_topic_key(conn, r["topic_id"]) or "", year=year, shift=shift,
               figure_whole=bool(r["figure_id"]) and _figure_whole(conn, r["figure_id"]))
    return out


def _figure_whole(conn, fig_id):
    row = conn.execute("SELECT whole FROM figures WHERE id = ?", (fig_id,)).fetchone()
    return bool(row and row["whole"])


def _label(r):
    text = re.sub(r"\s+", " ", re.sub(r"\[\[fig:[^\]]*\]\]|\$", "", r["text"] or "")).strip()
    return (text[:70] + "...") if len(text) > 70 else text


def publish(conn, ws_ids=None):
    """Copy approved, unpublished questions of the desk's banks (or only these banks) into the shared library.
    Returns {added, duplicates, errors: [{bank, question, error}]}. A question already in the library (same text
    and subject) is a duplicate: it adds its exam to the library copy and counts as published."""
    _init(conn)
    lconn = library.open_rw()
    added = dups = 0
    errors = []
    try:
        with tempfile.TemporaryDirectory() as tmp:
            figs = os.path.join(tmp, "figures")
            os.makedirs(figs, exist_ok=True)
            for b in _banks(conn):
                if ws_ids is not None and b["id"] not in ws_ids:
                    continue
                bank = f"{control.EXAM_NAMES.get(b['exam'], b['exam'])} {b['subject']}"
                singles, groups = _waiting(conn, lconn, b["id"])
                if not singles and not groups:
                    continue
                if b["exam"] not in library.EXAM_BITS or not b["master_key"]:
                    errors.append({"bank": bank, "question": "", "error": "This bank's subject or exam is not in the PYQ library."})
                    continue
                defaults = {"subject": b["master_key"], "exams": [b["exam"]]}
                for r in singles:
                    try:
                        entry = _entry(conn, r, figs, tmp)
                        if not entry["topic"]:
                            raise library.LibraryError("Give it a syllabus topic (not one of your own or Not sorted).")
                        with lconn:
                            how, lib_id = library.add_question(lconn, entry, defaults, figs)
                        conn.execute("INSERT OR REPLACE INTO pyq_published (question_id, lib_id, lib_kind, at) VALUES (?, ?, 'question', ?)",
                                     (r["id"], lib_id, time.time()))
                        added += how == "added"
                        dups += how == "duplicate"
                    except (library.LibraryError, engine.EngineError, sqlite3.IntegrityError) as exc:
                        errors.append({"bank": bank, "question": _label(r), "error": str(exc)})
                for pid, members in groups.items():
                    p = conn.execute("SELECT p.text, p.figure_id, p.topic_id FROM passages p WHERE p.id = ?", (pid,)).fetchone()
                    try:
                        members.sort(key=lambda m: (m["passage_pos"], m["id"]))
                        key = _topic_key(conn, p["topic_id"])
                        if not key:
                            raise library.LibraryError("Give the paragraph a syllabus topic.")
                        year, shift = _year_shift(members[0]["source_ref"])
                        fig = exporter.copy_figure(conn, p["figure_id"], tmp)
                        entry = {"text": exporter.INLINE.sub("", p["text"] or "").strip(), "topic": key, "figure": fig,
                                 "source_ref": members[0]["source_ref"], "year": year, "shift": shift,
                                 "questions": [_entry(conn, m, figs, tmp) for m in members]}
                        with lconn:
                            how, lib_id = library.add_passage(lconn, entry, defaults, figs)
                        for m in members:
                            conn.execute("INSERT OR REPLACE INTO pyq_published (question_id, lib_id, lib_kind, at) VALUES (?, ?, 'passage', ?)",
                                         (m["id"], lib_id, time.time()))
                        added += len(members) if how == "added" else 0
                        dups += len(members) if how == "duplicate" else 0
                    except (library.LibraryError, engine.EngineError, sqlite3.IntegrityError) as exc:
                        errors.append({"bank": bank, "question": "Paragraph: " + _label(members[0]), "error": str(exc)})
        with lconn:
            lconn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('loaded_at', ?)", (str(time.time()),))
    finally:
        lconn.close()
    return {"added": added, "duplicates": dups, "errors": errors[:200], "error_count": len(errors)}

