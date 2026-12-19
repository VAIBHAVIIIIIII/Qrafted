"""The PYQ library: past-year questions kept once for every institute in data/library.db.

The library is written only by the platform owner's loader (tools/library_load.py). Institutes never get a copy:
each request attaches the file read-only as the schema `lib`, papers point at library questions by id
(paper_items.source_kind = 'library', lib_qid), and each workspace keeps its own use of them in library_usage
(no row = fresh). Which library questions a workspace can draw on is decided by the institute's exams (entitlements)
and the workspace's syllabus topics: a library question belongs to one master topic (syllabus.py) and lists the
exams whose papers it comes from.
"""
import base64
import csv
import hashlib
import io
import json
import os
import sqlite3
import time
import urllib.parse

import engine
import figures
import syllabus
import tenancy

EXAM_BITS = {"JEE_MAIN": 1, "JEE_ADV": 2, "MHT_CET": 4, "NEET": 8, "HSC": 16, "CBSE": 32}
EXAM_WORDS = {"jee_main": "JEE_MAIN", "jee main": "JEE_MAIN", "main": "JEE_MAIN", "m": "JEE_MAIN",
              "jee_adv": "JEE_ADV", "jee advanced": "JEE_ADV", "jee adv": "JEE_ADV", "advanced": "JEE_ADV", "a": "JEE_ADV",
              "mht_cet": "MHT_CET", "mht cet": "MHT_CET", "mhtcet": "MHT_CET", "cet": "MHT_CET", "c": "MHT_CET",
              "neet": "NEET", "n": "NEET", "hsc": "HSC", "hsc board": "HSC", "cbse": "CBSE", "cbse board": "CBSE"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
-- exam_mask: the exams the question comes from, as bits (JEE_MAIN 1, JEE_ADV 2, MHT_CET 4, NEET 8, HSC 16, CBSE 32)
CREATE TABLE IF NOT EXISTS passages (
    id INTEGER PRIMARY KEY,
    subject TEXT NOT NULL,
    topic_key TEXT NOT NULL,
    exam_mask INTEGER NOT NULL,
    text TEXT NOT NULL,
    figure TEXT NOT NULL DEFAULT '',
    source_ref TEXT NOT NULL DEFAULT '',
    year INTEGER,
    added_at REAL NOT NULL,
    shift TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS questions (
    id INTEGER PRIMARY KEY,
    subject TEXT NOT NULL,
    topic_key TEXT NOT NULL,
    exam_mask INTEGER NOT NULL,
    qtype TEXT NOT NULL,
    difficulty INTEGER NOT NULL CHECK (difficulty BETWEEN 1 AND 3),
    text TEXT NOT NULL,
    text_key TEXT NOT NULL,
    opt_a TEXT NOT NULL DEFAULT '',
    opt_b TEXT NOT NULL DEFAULT '',
    opt_c TEXT NOT NULL DEFAULT '',
    opt_d TEXT NOT NULL DEFAULT '',
    answer TEXT NOT NULL DEFAULT '',
    solution TEXT NOT NULL DEFAULT '',
    extra TEXT NOT NULL DEFAULT '',
    figure TEXT NOT NULL DEFAULT '',
    passage_id INTEGER REFERENCES passages(id),
    passage_pos INTEGER NOT NULL DEFAULT 0,
    source_ref TEXT NOT NULL DEFAULT '',
    year INTEGER,
    added_at REAL NOT NULL,
    -- the sitting, such as "Jan 24 shift 1" (phase 4)
    shift TEXT NOT NULL DEFAULT '',
    -- a picture that is part of the printed solution (phase 4)
    solution_figure TEXT NOT NULL DEFAULT '',
    -- 1 = the figure is the whole question as printed (text and diagram): it shows alone, across the full width
    figure_whole INTEGER NOT NULL DEFAULT 0,
    UNIQUE (subject, text_key)
);
CREATE INDEX IF NOT EXISTS idx_lib_pool ON questions (topic_key, qtype, passage_id);
CREATE INDEX IF NOT EXISTS idx_lib_passage ON questions (passage_id, passage_pos);
CREATE INDEX IF NOT EXISTS idx_lib_ptopic ON passages (topic_key);
"""


class LibraryError(Exception):
    pass


def mask(exams):
    m = 0
    for e in exams or []:
        m |= EXAM_BITS.get(e, 0)
    return m


def exams_of(m):
    return [e for e, bit in EXAM_BITS.items() if m & bit]


def parse_exams(value):
    """'JEE_MAIN, NEET' or 'JEE Main; NEET' or 'MN' -> sorted exam codes. Raises LibraryError for unknown words."""
    text = str(value or "").strip()
    if not text:
        return []
    parts = [p.strip() for p in text.replace(";", ",").replace("|", ",").split(",") if p.strip()]
    if len(parts) == 1 and parts[0].upper() == parts[0] and set(parts[0]) <= set("MACN") and parts[0] not in EXAM_BITS:
        parts = list(parts[0])
    out = set()
    for p in parts:
        code = p.upper() if p.upper() in EXAM_BITS else EXAM_WORDS.get(p.lower())
        if not code:
            raise LibraryError(f"Unknown exam '{p}'. Use JEE_MAIN, JEE_ADV, MHT_CET or NEET.")
        out.add(code)
    return sorted(out)


# ----------------------------------------------------------------------------------------------
# Where it lives, and the read-only attach
# ----------------------------------------------------------------------------------------------

def db_path():
    return os.path.join(tenancy.data_dir(), "library.db")


def figures_dir():
    return os.path.join(tenancy.data_dir(), "library", "figures")


def attached(conn):
    return any(r[1] == "lib" for r in conn.execute("PRAGMA database_list"))


def attach(conn, path=None):
    """Attach the library read-only as `lib` (the connection must be a URI connection, see db.connect).
    Returns False when there is no library yet."""
    if attached(conn):
        return True
    path = path or db_path()
    if not os.path.isfile(path):
        return False
    conn.execute("ATTACH DATABASE ? AS lib", ("file:" + urllib.parse.quote(os.path.abspath(path)) + "?mode=ro",))
    return True


def open_rw(path=None):
    """The loader's connection: the only one that writes the library. Rollback journal (not WAL), so that the
    read-only attach needs no -wal/-shm files."""
    path = path or db_path()
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = DELETE")
    conn.executescript(SCHEMA)
    for table, cols in (("passages", ("shift",)), ("questions", ("shift", "solution_figure"))):
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for col in cols:
            if col not in have:  # a library made before phase 4
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
    if "figure_whole" not in {r[1] for r in conn.execute("PRAGMA table_info(questions)")}:
        conn.execute("ALTER TABLE questions ADD COLUMN figure_whole INTEGER NOT NULL DEFAULT 0")
    conn.commit()
    return conn


def yes(value):
    """A yes/no column from JSON or CSV: true, 1, yes (any case) count as yes."""
    return value is True or str(value or "").strip().lower() in ("1", "true", "yes", "y")


def col(row, name, default=""):
    """A column that an older library file may not have yet (it is attached read-only, so it is not migrated
    until the loader next opens it)."""
    return row[name] if row is not None and name in row.keys() else default


# ----------------------------------------------------------------------------------------------
# What a workspace can draw on (all queries take the institute connection with `lib` attached)
# ----------------------------------------------------------------------------------------------

def _status(alias, batch_ids):
    """SQL for a library question's state for these batches (see engine.status_sql), and its arguments."""
    if not batch_ids:
        return "'fresh'", []
    marks = ",".join("?" * len(batch_ids))
    has = lambda st: (f"EXISTS (SELECT 1 FROM main.library_usage u WHERE u.lib_qid = {alias}.id "  # noqa: E731
                      f"AND u.batch_id IN ({marks}) AND u.status = '{st}')")
    return f"(CASE WHEN {has('used')} THEN 'used' WHEN {has('set_aside')} THEN 'set_aside' ELSE 'fresh' END)", list(batch_ids) * 2


def pool(conn, ws_id, batch_ids, topic_key, qtype, exam_mask, statuses=("fresh", "used")):
    """Single library questions of one topic and type for these exams, with their state for these batches:
    [{id, difficulty, status}]."""
    if not exam_mask or not topic_key or not attached(conn):
        return []
    expr, args = _status("q", batch_ids)
    rows = conn.execute(
        f"SELECT q.id, q.difficulty, {expr} AS status FROM lib.questions q "
        "WHERE q.topic_key = ? AND q.qtype = ? AND q.passage_id IS NULL AND (q.exam_mask & ?) != 0 "
        # the same question already in the bank is taken from the bank, never twice
        "AND q.text_key NOT IN (SELECT text_key FROM main.questions WHERE workspace_id = ?)",
        args + [topic_key, qtype, exam_mask, ws_id]).fetchall()
    return [dict(r) for r in rows if r["status"] in statuses]


def passage_units(conn, batch_ids, topic_key, exam_mask):
    """[(passage_id, difficulty, status)] like engine.passage_units, for library paragraphs."""
    if not exam_mask or not topic_key or not attached(conn):
        return []
    expr, args = _status("q", batch_ids)
    units = {}
    for r in conn.execute(
            f"SELECT p.id AS pid, q.difficulty, {expr} AS st FROM lib.passages p JOIN lib.questions q ON q.passage_id = p.id "
            "WHERE p.topic_key = ? AND (p.exam_mask & ?) != 0", args + [topic_key, exam_mask]):
        units.setdefault(r["pid"], []).append(r)
    out = []
    for pid, rows in sorted(units.items()):
        states = {r["st"] for r in rows}
        level = max(1, min(3, int(round(sum(r["difficulty"] for r in rows) / len(rows)))))
        out.append((pid, level, states.pop() if len(states) == 1 else "set_aside"))
    return out


def passage_members(conn, passage_id):
    return [r[0] for r in conn.execute("SELECT id FROM lib.questions WHERE passage_id = ? ORDER BY passage_pos, id",
                                       (passage_id,))]


def question(conn, lib_qid):
    if not attached(conn):
        return None
    return conn.execute("SELECT * FROM lib.questions WHERE id = ?", (lib_qid,)).fetchone()


def set_status(conn, batch_ids, lib_qids, status, count_use=False):
    """Record the batches' use of library questions (used, set aside or fresh again). aside_count restarts."""
    for b in batch_ids:
        for qid in lib_qids:
            conn.execute(
                "INSERT INTO library_usage (batch_id, lib_qid, status, aside_count, times_used) VALUES (?, ?, ?, 0, ?) "
                "ON CONFLICT (batch_id, lib_qid) DO UPDATE SET status = excluded.status, aside_count = 0, "
                "times_used = times_used + excluded.times_used", (b, qid, status, 1 if count_use else 0))


def reset_cycle(conn, batch_ids, topic_key, qtype):
    """The topic's round ran out: used library questions of this type become fresh again for these batches (qtype
    'paragraph' for paragraph questions)."""
    if not attached(conn):
        return
    if qtype == "paragraph":
        sub = "SELECT id FROM lib.questions WHERE topic_key = ? AND passage_id IS NOT NULL"
        args = (topic_key,)
    else:
        sub = "SELECT id FROM lib.questions WHERE topic_key = ? AND qtype = ? AND passage_id IS NULL"
        args = (topic_key, qtype)
    for b in batch_ids:
        conn.execute(f"UPDATE library_usage SET status = 'fresh' WHERE batch_id = ? AND status = 'used' AND lib_qid IN ({sub})",
                     (b,) + args)


def stats(conn, batch_ids, exam_mask):
    """{topic_key: {qtype or 'comprehension': {fresh, used, set_aside, levels}}} for these batches."""
    out = {}
    if not exam_mask or not attached(conn):
        return out

    def slot(key, qtype):
        return out.setdefault(key, {}).setdefault(qtype, {"fresh": 0, "used": 0, "set_aside": 0, "levels": {"1": 0, "2": 0, "3": 0}})
    expr, args = _status("q", batch_ids)
    for r in conn.execute(
            f"SELECT q.topic_key, q.qtype, q.difficulty, {expr} AS status, COUNT(*) AS n "
            "FROM lib.questions q WHERE q.passage_id IS NULL AND (q.exam_mask & ?) != 0 GROUP BY 1, 2, 3, 4",
            args + [exam_mask]):
        s = slot(r["topic_key"], r["qtype"])
        s[r["status"]] += r["n"]
        if r["status"] != "set_aside":
            s["levels"][str(r["difficulty"])] += r["n"]
    for key in {r[0] for r in conn.execute("SELECT DISTINCT topic_key FROM lib.passages WHERE (exam_mask & ?) != 0", (exam_mask,))}:
        for _, level, status in passage_units(conn, batch_ids, key, exam_mask):
            s = slot(key, "comprehension")
            s[status] += 1
            if status != "set_aside":
                s["levels"][str(level)] += 1
    return out


def browse(conn, batch_ids, exam_mask, topic_keys, topic_key=None, qtype=None, status=None, q=None, limit=30, offset=0):
    """Library questions a bank may see (its exams and syllabus topics), with their state for these batches."""
    if not exam_mask or not topic_keys or not attached(conn):
        return {"questions": [], "total": 0}
    keys = [topic_key] if topic_key else sorted(topic_keys)
    expr, sargs = _status("q", batch_ids)
    where = ["(q.exam_mask & ?) != 0", "q.topic_key IN (%s)" % ",".join("?" * len(keys))]
    args = [exam_mask] + keys
    if qtype == "comprehension":
        where.append("q.passage_id IS NOT NULL")
    elif qtype:
        where.append("q.qtype = ? AND q.passage_id IS NULL")
        args.append(qtype)
    if status:
        where.append(f"{expr} = ?")
        args += sargs + [status]
    if q:
        where.append("q.text LIKE ?")
        args.append("%" + q.strip()[:100] + "%")
    base = "FROM lib.questions q LEFT JOIN lib.passages p ON p.id = q.passage_id WHERE " + " AND ".join(where)
    total = conn.execute("SELECT COUNT(*) " + base, args).fetchone()[0]
    marks = ",".join("?" * len(batch_ids)) if batch_ids else ""
    used = (f"(SELECT COALESCE(SUM(u.times_used), 0) FROM main.library_usage u WHERE u.lib_qid = q.id "
            f"AND u.batch_id IN ({marks}))") if batch_ids else "0"
    rows = conn.execute(f"SELECT q.*, {expr} AS status, {used} AS times_used, "
                        "p.text AS passage_text, p.figure AS passage_figure " + base +
                        " ORDER BY q.topic_key, q.passage_id, q.passage_pos, q.id LIMIT ? OFFSET ?",
                        sargs + list(batch_ids) + args + [int(limit), int(offset)]).fetchall()
    return {"questions": [dict(r) for r in rows], "total": total}


def figure_file(name):
    """The path of a library figure file (names are content hashes made by the loader)."""
    if not name or "/" in name or "\\" in name or name.startswith("."):
        return None
    path = os.path.join(figures_dir(), name)
    return path if os.path.isfile(path) else None


# ----------------------------------------------------------------------------------------------
# Loading (owner only)
# ----------------------------------------------------------------------------------------------

def resolve_topic(subject, topic, text=""):
    """A master topic key from a key, a topic name, or 'Chapter / Topic'; matched from the text when empty.
    Returns (key, how) or raises LibraryError."""
    master = syllabus.load()
    topic = str(topic or "").strip()
    if topic in master["topics"]:
        if master["topics"][topic]["subject"] != subject:
            raise LibraryError(f"Topic {topic} is not a {subject} topic.")
        return topic, "given"
    if topic:
        chapter, _, name = topic.rpartition("/")
        name, chapter = name.strip().lower(), chapter.strip().lower()
        found = [k for k, t in master["topics"].items() if t["subject"] == subject and t["name"].lower() == name
                 and (not chapter or t["chapter"].lower() == chapter)]
        if len(found) == 1:
            return found[0], "given"
        raise LibraryError(f"Topic '{topic}' is not in the {subject} syllabus (see syllabus/{subject}.txt).")
    m = syllabus.match(subject, text)
    if m["key"] and m["confidence"] >= syllabus.AUTO_CONFIDENCE:
        return m["key"], "matched"
    raise LibraryError("No topic given and the keywords are not sure. Add the topic id (see syllabus/*.txt).")


def _store_figure(data):
    data, ext, _, _ = figures.prepare_image(data)
    name = hashlib.sha256(data).hexdigest()[:32] + "." + ext
    os.makedirs(figures_dir(), exist_ok=True)
    path = os.path.join(figures_dir(), name)
    if not os.path.exists(path):
        with open(path + ".tmp", "wb") as fh:
            fh.write(data)
        os.replace(path + ".tmp", path)
    return name


def _read_figure(name, figures_from):
    if not name:
        return ""
    if not figures_from:
        raise LibraryError(f"The figure '{name}' needs --figures (the folder it is in).")
    try:
        with open(os.path.join(figures_from, os.path.basename(name)), "rb") as fh:
            return _store_figure(fh.read())
    except OSError:
        raise LibraryError(f"The figure file '{name}' was not found.")
    except engine.EngineError as exc:
        raise LibraryError(f"Figure '{name}': {exc}")


def _shift(entry, defaults):
    return str(entry.get("shift") or defaults.get("shift") or "").strip()[:80]


def _meta(entry, defaults):
    """subject, exams, source_ref and year of an entry, falling back to the loader's defaults."""
    subject = syllabus.master_subject(entry.get("subject") or defaults.get("subject"))
    if not subject:
        raise LibraryError("Say the subject (physics, chemistry, mathematics or biology).")
    exams = parse_exams(entry.get("exams")) or list(defaults.get("exams") or [])
    if not exams:
        raise LibraryError("Say which exam the question comes from (JEE_MAIN, JEE_ADV, MHT_CET or NEET).")
    year = entry.get("year") or defaults.get("year")
    try:
        year = int(year) if str(year or "").strip() else None
    except ValueError:
        raise LibraryError(f"Year '{year}' is not a number.")
    return subject, exams, str(entry.get("source_ref") or defaults.get("source_ref") or "").strip()[:200], year


def _check_topic_exams(topic_key, exams):
    t = syllabus.load()["topics"][topic_key]
    if not set(t["exams"]) & set(exams):
        raise LibraryError(f"'{t['name']}' is not in the current syllabus of {', '.join(exams)}, so it would never be used.")


def _question_row(entry, in_passage=False):
    data = {k: entry.get(k) for k in ("text", "qtype", "difficulty", "answer", "solution", "opt_a", "opt_b", "opt_c", "opt_d", "left", "right")}
    if data["qtype"] is None and entry.get("type") is not None:
        data["qtype"] = entry.get("type")
    if data["text"] is None and entry.get("question") is not None:
        data["text"] = entry.get("question")
    options = entry.get("options")
    if isinstance(options, list):
        for letter, value in zip("abcd", options):
            data["opt_" + letter] = value
    for letter in "abcd":
        if data["opt_" + letter] is None and entry.get("option_" + letter) is not None:
            data["opt_" + letter] = entry.get("option_" + letter)
    for side in ("left", "right"):
        if isinstance(data[side], str):
            data[side] = data[side].split("|")
    try:
        return engine.clean_fields(data, allow_auto=False, in_passage=in_passage)
    except engine.EngineError as exc:
        raise LibraryError(str(exc))


def add_question(lconn, entry, defaults=None, figures_from=None):
    """One single question. Returns ('added' | 'duplicate', id)."""
    subject, exams, source_ref, year = _meta(entry, defaults or {})
    q = _question_row(entry)
    key, _ = resolve_topic(subject, entry.get("topic"), q["text"])
    _check_topic_exams(key, exams)
    dup = lconn.execute("SELECT id, exam_mask FROM questions WHERE subject = ? AND text_key = ?", (subject, q["text_key"])).fetchone()
    if dup:  # the same question asked in another exam: remember that exam too
        lconn.execute("UPDATE questions SET exam_mask = exam_mask | ? WHERE id = ?", (mask(exams), dup["id"]))
        return "duplicate", dup["id"]
    fig = _read_figure(entry.get("figure"), figures_from)
    sol_fig = _read_figure(entry.get("solution_figure"), figures_from)
    cur = lconn.execute(
        "INSERT INTO questions (subject, topic_key, exam_mask, qtype, difficulty, text, text_key, opt_a, opt_b, opt_c, "
        "opt_d, answer, solution, extra, figure, source_ref, year, added_at, shift, solution_figure, figure_whole) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (subject, key, mask(exams), q["qtype"], q["difficulty"], q["text"], q["text_key"], q["opt_a"], q["opt_b"],
         q["opt_c"], q["opt_d"], q["answer"], q["solution"], q["extra"], fig, source_ref, year, time.time(),
         _shift(entry, defaults or {}), sol_fig, 1 if fig and yes(entry.get("figure_whole")) else 0))
    return "added", cur.lastrowid


def add_passage(lconn, entry, defaults=None, figures_from=None):
    """A paragraph with its questions, all or nothing. Returns ('added' | 'duplicate', passage id)."""
    subject, exams, source_ref, year = _meta(entry, defaults or {})
    text = str(entry.get("text") or entry.get("passage") or "").strip()
    if not text:
        raise LibraryError("The paragraph text is empty.")
    members = entry.get("questions") or []
    if not 1 <= len(members) <= 6:
        raise LibraryError("A paragraph needs 1 to 6 questions.")
    rows = [_question_row(m, in_passage=True) for m in members]
    key, _ = resolve_topic(subject, entry.get("topic"), text + " " + " ".join(r["text"] for r in rows))
    _check_topic_exams(key, exams)
    base = engine.text_key(text)
    for r in rows:
        r["text_key"] = base[:200] + "##" + r["text_key"]
    dup = lconn.execute("SELECT passage_id FROM questions WHERE subject = ? AND text_key = ?", (subject, rows[0]["text_key"])).fetchone()
    if dup:
        lconn.execute("UPDATE passages SET exam_mask = exam_mask | ? WHERE id = ?", (mask(exams), dup[0]))
        lconn.execute("UPDATE questions SET exam_mask = exam_mask | ? WHERE passage_id = ?", (mask(exams), dup[0]))
        return "duplicate", dup[0]
    fig = _read_figure(entry.get("figure"), figures_from)
    shift = _shift(entry, defaults or {})
    pid = lconn.execute("INSERT INTO passages (subject, topic_key, exam_mask, text, figure, source_ref, year, added_at, shift) "
                        "VALUES (?,?,?,?,?,?,?,?,?)", (subject, key, mask(exams), text, fig, source_ref, year, time.time(), shift)).lastrowid
    for pos, (m, q) in enumerate(zip(members, rows), start=1):
        lconn.execute(
            "INSERT INTO questions (subject, topic_key, exam_mask, qtype, difficulty, text, text_key, opt_a, opt_b, opt_c, "
            "opt_d, answer, solution, extra, figure, passage_id, passage_pos, source_ref, year, added_at, shift, "
            "solution_figure) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (subject, key, mask(exams), q["qtype"], q["difficulty"], q["text"], q["text_key"], q["opt_a"], q["opt_b"],
             q["opt_c"], q["opt_d"], q["answer"], q["solution"], q["extra"], _read_figure(m.get("figure"), figures_from),
             pid, pos, source_ref, year, time.time(), shift, _read_figure(m.get("solution_figure"), figures_from)))
    return "added", pid


def load_entries(lconn, entries, defaults=None, figures_from=None):
    """Load a list of entries (a paragraph has "questions"). Each entry is its own transaction.
    Returns {"added", "duplicates", "errors": [{"n", "error"}]}."""
    added = dups = 0
    errors = []
    for n, entry in enumerate(entries, start=1):
        try:
            with lconn:
                how, _ = (add_passage if entry.get("questions") else add_question)(lconn, entry, defaults, figures_from)
            added += how == "added"
            dups += how == "duplicate"
        except (LibraryError, sqlite3.IntegrityError) as exc:
            errors.append({"n": n, "error": str(exc)})
    with lconn:
        lconn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('loaded_at', ?)", (str(time.time()),))
    return {"added": added, "duplicates": dups, "errors": errors}


def summary(path=None):
    """Counts for the owner: by subject and exam. Never the questions themselves."""
    path = path or db_path()
    if not os.path.isfile(path):
        return {"exists": False, "questions": 0, "paragraphs": 0, "by_subject": {}}
    conn = sqlite3.connect("file:" + urllib.parse.quote(os.path.abspath(path)) + "?mode=ro", uri=True)
    try:
        by = {}
        for subject, m, n in conn.execute("SELECT subject, exam_mask, COUNT(*) FROM questions GROUP BY 1, 2"):
            row = by.setdefault(subject, {e: 0 for e in EXAM_BITS})
            for e in exams_of(m):
                row[e] += n
        loaded = conn.execute("SELECT value FROM meta WHERE key = 'loaded_at'").fetchone()
        return {"exists": True, "questions": conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0],
                "paragraphs": conn.execute("SELECT COUNT(*) FROM passages").fetchone()[0], "by_subject": by,
                "loaded_at": float(loaded[0]) if loaded else None}
    finally:
        conn.close()


# ----------------------------------------------------------------------------------------------
# The owner's library screen: browse, add one question, upload a file, delete
# ----------------------------------------------------------------------------------------------

def parse_entries(text, filename=""):
    """Entries from a CSV or JSON file's text (see tools/library_load.py for the columns)."""
    text = (text or "").lstrip("\ufeff")
    if filename.lower().endswith(".json") or text.lstrip()[:1] in ("[", "{"):
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise LibraryError(f"The JSON file could not be read: {exc}")
        data = data.get("questions", []) if isinstance(data, dict) else data
        if not isinstance(data, list) or not all(isinstance(e, dict) for e in data):
            raise LibraryError("The JSON file must be a list of questions.")
        return data
    out = []
    for row in csv.DictReader(io.StringIO(text)):
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items() if k}
        if any(row.values()):
            out.append(row)
    return out


def figure_from_data(data_url):
    """A picture sent from the owner's screen as a data URL or base64 text -> its stored file name."""
    if not data_url:
        return ""
    raw = str(data_url).split(",", 1)[-1]
    try:
        data = base64.b64decode(raw, validate=False)
    except (ValueError, TypeError):
        raise LibraryError("The picture could not be read.")
    if len(data) > 8 * 1024 * 1024:
        raise LibraryError("The picture is larger than 8 MB.")
    try:
        return _store_figure(data)
    except engine.EngineError as exc:
        raise LibraryError(f"Picture: {exc}")


def add_one(lconn, entry):
    """One question typed on the owner's screen, with an optional picture (figure_data). Returns (how, id)."""
    entry = dict(entry)
    fig = figure_from_data(entry.pop("figure_data", ""))
    sol = figure_from_data(entry.pop("solution_figure_data", ""))
    entry.pop("figure", None)
    entry.pop("solution_figure", None)
    with lconn:
        how, qid = add_question(lconn, entry, {})
        if how == "added" and (fig or sol):
            lconn.execute("UPDATE questions SET figure = ?, solution_figure = ?, figure_whole = ? WHERE id = ?",
                          (fig, sol, 1 if fig and yes(entry.get("figure_whole")) else 0, qid))
        lconn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('loaded_at', ?)", (str(time.time()),))
    return how, qid


def owner_browse(lconn, subject=None, exam=None, q=None, year=None, limit=30, offset=0):
    """Library questions for the owner's screen, newest first: {"questions": [...], "total"}."""
    where, args = ["1 = 1"], []
    if subject:
        where.append("q.subject = ?")
        args.append(subject)
    if exam in EXAM_BITS:
        where.append("(q.exam_mask & ?) != 0")
        args.append(EXAM_BITS[exam])
    if year:
        where.append("q.year = ?")
        args.append(int(year))
    if q:
        where.append("(q.text LIKE ? OR q.source_ref LIKE ?)")
        args += ["%" + q.strip()[:100] + "%"] * 2
    base = "FROM questions q LEFT JOIN passages p ON p.id = q.passage_id WHERE " + " AND ".join(where)
    total = lconn.execute("SELECT COUNT(*) " + base, args).fetchone()[0]
    rows = lconn.execute("SELECT q.*, p.text AS passage_text " + base + " ORDER BY q.id DESC LIMIT ? OFFSET ?",
                         args + [int(limit), int(offset)]).fetchall()
    master = syllabus.load()["topics"]
    out = []
    for r in rows:
        item = to_json(r)
        t = master.get(r["topic_key"]) or {}
        item.update(subject=r["subject"], topic=t.get("name", r["topic_key"]), chapter=t.get("chapter", ""),
                    passage_text=r["passage_text"] or "", figure_url=f"/api/owner/library/figures/q{r['id']}" if r["figure"] else None,
                    solution_figure_url=f"/api/owner/library/figures/s{r['id']}" if col(r, "solution_figure") else None)
        out.append(item)
    return {"questions": out, "total": total}


def ids_matching(lconn, subject=None, exam=None, q=None, year=None):
    """Every id the owner's current filter shows (for Select all)."""
    where, args = ["1 = 1"], []
    if subject:
        where.append("subject = ?")
        args.append(subject)
    if exam in EXAM_BITS:
        where.append("(exam_mask & ?) != 0")
        args.append(EXAM_BITS[exam])
    if year:
        where.append("year = ?")
        args.append(int(year))
    if q:
        where.append("(text LIKE ? OR source_ref LIKE ?)")
        args += ["%" + q.strip()[:100] + "%"] * 2
    ids = [r[0] for r in lconn.execute("SELECT id FROM questions WHERE " + " AND ".join(where) + " ORDER BY id DESC", args)]
    return ids


def ids_in_papers(lib_qids, institute_paths):
    """The library questions that some institute's paper uses (those are kept, so old papers still open)."""
    wanted = set(lib_qids)
    used = set()
    if not wanted:
        return used
    for path in institute_paths:
        try:
            conn = sqlite3.connect("file:" + urllib.parse.quote(os.path.abspath(path)) + "?mode=ro", uri=True, timeout=10)
        except sqlite3.Error:
            continue
        try:
            ids = sorted(wanted - used)
            for start in range(0, len(ids), 500):
                chunk = ids[start:start + 500]
                used.update(r[0] for r in conn.execute(
                    "SELECT DISTINCT lib_qid FROM paper_items WHERE source_kind = 'library' AND lib_qid IN (%s)"
                    % ",".join("?" * len(chunk)), chunk))
        except sqlite3.Error:
            pass
        finally:
            conn.close()
    return used


def delete_questions(lconn, lib_qids, institute_paths):
    """Delete library questions that no institute's paper uses. A paragraph left with no questions goes too.
    Returns {"deleted", "kept": [ids in papers]}."""
    ids = sorted({int(i) for i in lib_qids})
    if ids:
        found = set()
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            found.update(r[0] for r in lconn.execute("SELECT id FROM questions WHERE id IN (%s)" % ",".join("?" * len(chunk)), chunk))
        ids = sorted(found)
    kept = ids_in_papers(ids, institute_paths)
    gone = [i for i in ids if i not in kept]
    with lconn:
        for start in range(0, len(gone), 500):
            chunk = gone[start:start + 500]
            lconn.execute("DELETE FROM questions WHERE id IN (%s)" % ",".join("?" * len(chunk)), chunk)
        lconn.execute("DELETE FROM passages WHERE id NOT IN (SELECT passage_id FROM questions WHERE passage_id IS NOT NULL)")
    return {"deleted": len(gone), "kept": sorted(kept)}


def topics_for(subject):
    """The syllabus topics of a subject, for the owner's add form."""
    return [{"key": k, "name": t["name"], "chapter": t["chapter"], "exams": t["exams"]}
            for k, t in sorted(syllabus.load()["topics"].items(), key=lambda kv: kv[1]["pos"]) if t["subject"] == subject]


def to_json(row):
    """A library question for the screens (figures go through /api/library/figures)."""
    left, right = engine.matrix_parts(row["extra"])
    return {"id": row["id"], "topic_key": row["topic_key"], "qtype": row["qtype"], "difficulty": row["difficulty"],
            "text": row["text"], "options": [row["opt_a"], row["opt_b"], row["opt_c"], row["opt_d"]],
            "left": left, "right": right, "answer": row["answer"], "solution": row["solution"],
            "exams": exams_of(row["exam_mask"]), "source_ref": row["source_ref"], "year": row["year"],
            "shift": col(row, "shift"),
            "figure_url": f"/api/library/figures/q{row['id']}" if row["figure"] else None,
            "figure_whole": bool(row["figure"]) and col(row, "figure_whole", 0) in (1, "1"),
            "solution_figure_url": f"/api/library/figures/s{row['id']}" if col(row, "solution_figure") else None,
            "passage_id": row["passage_id"], "passage_pos": row["passage_pos"]}

