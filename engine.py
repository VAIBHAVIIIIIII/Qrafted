"""Qrafted engine: question bank rules, balanced paper generation, no-repeat cycles and
the replace-a-question rule.

A workspace is a question bank: one subject of one exam domain. Question states are kept per batch
(question_usage), so the same bank serves every batch and a paper may be made for several batches at once: a
question counts as used if any of the paper's batches has used it. Starred questions always count as fresh.
Only approved questions (questions.review) go into papers.

Question states for a batch:

  fresh      can be picked by normal generation
  used       appeared in a finalized paper during the running cycle; cannot be picked
  set_aside  the teacher asked to replace it; normal generation skips it. It may still be picked
             as a replacement for another question. After ASIDE_PAPERS consecutive papers on its
             topic with no replacement requested, it becomes fresh again.

A "cycle" is tracked per (topic, question type). When a request needs more questions than are
fresh, all fresh ones are taken first and the cycle restarts: every question becomes fresh again
except the ones in the paper being finalized.
"""
import csv
import io
import json
import os
import random
import re
import time

import ai
import library
import patterns
import syllabus
import figures

# mcq_single (single correct; nature says numerical or theory), mcq_multi (one or more correct), integer (an integer
# answer, no options), numerical (a numerical value, no options), matrix (matching lists), assertion_reason (an
# assertion and a reason, four standard options), subjective (descriptive, no options: boards and theory exams).
QTYPES = ("mcq_single", "mcq_multi", "integer", "numerical", "matrix", "assertion_reason", "subjective")
PASSAGE_QTYPES = ("mcq_single", "mcq_multi", "integer", "numerical", "assertion_reason", "subjective")  # inside a paragraph
NATURES = ("", "numerical", "theory")
AR_OPTIONS = ("Both Assertion (A) and Reason (R) are true, and R is the correct explanation of A.",
              "Both Assertion (A) and Reason (R) are true, but R is not the correct explanation of A.",
              "Assertion (A) is true, but Reason (R) is false.",
              "Assertion (A) is false, but Reason (R) is true.")
SECTION_TYPES = QTYPES + ("comprehension",)  # a comprehension section is made of whole paragraphs
LEFT_LABELS, RIGHT_LABELS = "ABCDEF", "PQRSTU"
QTYPE_ALIASES = {
    "mcq_single": "mcq_single", "single": "mcq_single", "mcq": "mcq_single", "scq": "mcq_single",
    "mcq_multi": "mcq_multi", "multi": "mcq_multi", "multiple": "mcq_multi", "mcq_multiple": "mcq_multi",
    "numerical": "numerical", "numeric": "numerical", "nat": "numerical", "numerical_value": "numerical",
    "integer": "integer", "int": "integer", "integer_type": "integer",
    "matrix": "matrix", "match": "matrix", "matching": "matrix", "matrix_match": "matrix",
    "assertion_reason": "assertion_reason", "assertion": "assertion_reason", "ar": "assertion_reason",
    "assertion-reason": "assertion_reason",
    "subjective": "subjective", "descriptive": "subjective", "theory": "subjective", "long": "subjective",
    "short": "subjective", "board": "subjective",
}
DIFFICULTY_ALIASES = {"1": 1, "easy": 1, "e": 1, "2": 2, "medium": 2, "m": 2, "3": 3, "hard": 3, "h": 3}
AUTO_DIFFICULTY = ("", "auto", "ai", "gemini")
LEVEL_KEYS = {1: ("1", "easy"), 2: ("2", "medium"), 3: ("3", "hard")}
LEVEL_NAMES = {1: "easy", 2: "medium", 3: "hard"}
ASIDE_PAPERS = 3
NO_KEY_HINT = "No AI key is set, so this question has no difficulty. Add GEMINI_API_KEY, or pick easy, medium or hard yourself."


class EngineError(Exception):
    pass


# ----------------------------------------------------------------------------------------------
# Question validation and CRUD
# ----------------------------------------------------------------------------------------------

def text_key(text):
    """The text for duplicate checks: figure ids are left out (the same question imported twice files its pictures
    again under new ids), and spacing and case do not count."""
    text = re.sub(r"\[\[fig:\d+(?:\|\d{1,3})?\]\]", "[[fig]]", text)
    return re.sub(r"\s+", " ", text.strip().lower())


def question_key(data):
    """Use exactly the same duplicate key before validation and when inserting into the bank."""
    text = (data.get("text") or "").strip()
    qtype = QTYPE_ALIASES.get(str(data.get("qtype", "")).strip().lower())
    if qtype == "matrix":
        text += "||" + "|".join(_items(data.get("left"))) + "||" + "|".join(_items(data.get("right")))
    elif qtype == "assertion_reason":
        text += "||" + str(data.get("assertion") or "").strip() + "||" + str(data.get("reason") or "").strip()
    return text_key(text)


def workspace_row(conn, ws_id):
    row = conn.execute(
        """SELECT w.*, s.name AS subject_name, b.name AS batch_name
           FROM workspaces w JOIN subjects s ON s.id = w.subject_id LEFT JOIN batches b ON b.id = w.batch_id
           WHERE w.id = ?""", (ws_id,)).fetchone()
    if not row:
        raise EngineError("Question bank not found.")
    return row


# ----------------------------------------------------------------------------------------------
# Usage per batch
# ----------------------------------------------------------------------------------------------

def batch_ids_for(conn, ws, batch_ids=None):
    """The batches a paper (or a count) is for. Given ids are checked; without them a bank from before exam domains
    uses its own batch, and a bank of an exam domain has none (everything counts as fresh)."""
    if batch_ids:
        try:
            ids = sorted({int(b) for b in batch_ids})
        except (TypeError, ValueError):
            raise EngineError("Choose the batches by their ids.")
        found = {r[0] for r in conn.execute("SELECT id FROM batches WHERE id IN (%s)" % ",".join("?" * len(ids)), ids)}
        if found != set(ids):
            raise EngineError("One of the chosen batches does not exist.")
        return ids
    if ws is not None and ws["batch_id"]:
        return [ws["batch_id"]]
    return []


def status_sql(alias, batch_ids, table="question_usage", key="question_id", starred=True):
    """An SQL expression for a question's state for these batches, and its arguments: used if any batch used it (a
    starred question never counts as used), else set_aside if any batch set it aside, else fresh."""
    if not batch_ids:
        return "'fresh'", []
    marks = ",".join("?" * len(batch_ids))
    has = lambda st: f"EXISTS (SELECT 1 FROM {table} u WHERE u.{key} = {alias}.id AND u.batch_id IN ({marks}) AND u.status = '{st}')"  # noqa: E731
    star = f"{alias}.starred = 0 AND " if starred else ""
    return f"(CASE WHEN {star}{has('used')} THEN 'used' WHEN {has('set_aside')} THEN 'set_aside' ELSE 'fresh' END)", list(batch_ids) * 2


def in_topic_sql(alias):
    """Its main topic or one of its extra topics (question_topics). Takes the topic id twice."""
    return f"({alias}.topic_id = ? OR {alias}.id IN (SELECT question_id FROM question_topics WHERE topic_id = ?))"


def set_usage(conn, batch_ids, qids, status, count_use=False):
    for b in batch_ids:
        for qid in qids:
            conn.execute(
                "INSERT INTO question_usage (batch_id, question_id, status, aside_count, times_used) VALUES (?, ?, ?, 0, ?) "
                "ON CONFLICT (batch_id, question_id) DO UPDATE SET status = excluded.status, aside_count = 0, "
                "times_used = times_used + excluded.times_used", (b, qid, status, 1 if count_use else 0))


def question_states(conn, qids, batch_ids):
    """{question id: state} for these batches."""
    if not qids:
        return {}
    expr, args = status_sql("q", batch_ids)
    return {r[0]: r[1] for r in conn.execute(
        f"SELECT q.id, {expr} FROM questions q WHERE q.id IN (%s)" % ",".join("?" * len(qids)), args + list(qids))}


def set_extra_topics(conn, qid, topic_ids, ws):
    """The question's topics besides its main one. Each must be a topic of the bank's subject."""
    main = conn.execute("SELECT topic_id FROM questions WHERE id = ?", (qid,)).fetchone()[0]
    clean = []
    for t in topic_ids or []:
        try:
            t = int(t)
        except (TypeError, ValueError):
            continue
        if t != main and t not in clean and conn.execute(
                "SELECT 1 FROM topics WHERE id = ? AND subject_id = ? AND active = 1 AND kind != 'unsorted'", (t, ws["subject_id"])).fetchone():
            clean.append(t)
    conn.execute("DELETE FROM question_topics WHERE question_id = ?", (qid,))
    conn.executemany("INSERT INTO question_topics (question_id, topic_id) VALUES (?, ?)", [(qid, t) for t in clean])
    return clean


def _items(value):
    """Column items from a list or from text with one item per line."""
    if isinstance(value, str):
        value = value.splitlines()
    return [str(v).strip() for v in (value or []) if str(v).strip()]


def parse_matrix_answer(answer, n_left, n_right):
    """Normalise a matrix answer such as 'A-P,Q; B-R; C-S; D-T'. Every Column I row needs at least one match."""
    left_labels, right_labels = LEFT_LABELS[:n_left], RIGHT_LABELS[:n_right]
    rows = {}
    for part in re.split(r"[;\n]+", str(answer or "")):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"^\(?([A-Za-z])\)?\s*(?:[-:=>\u2192]+|\s)\s*(.+)$", part)
        if not m:
            raise EngineError(f"Could not read '{part}'. Write each row like A-P,Q.")
        left = m.group(1).upper()
        if left not in left_labels:
            raise EngineError(f"Row {left} is not in Column I (rows are {', '.join(left_labels)}).")
        rights = sorted(set(re.findall(r"[A-Za-z]", m.group(2).upper())))
        bad = [c for c in rights if c not in right_labels]
        if bad or not rights:
            raise EngineError(f"Row {left} must match items from Column II ({', '.join(right_labels)}).")
        if left in rows:
            raise EngineError(f"Row {left} appears twice in the answer.")
        rows[left] = rights
    missing = [l for l in left_labels if l not in rows]
    if missing:
        raise EngineError("Give the matches for every row of Column I. Missing: " + ", ".join(missing) + ".")
    return ";".join(f"{l}-{','.join(rows[l])}" for l in left_labels)


def _extra(extra):
    try:
        data = json.loads(extra) if extra else {}
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


def ar_parts(extra):
    """(assertion, reason) of an assertion-reason question, or two empty strings."""
    data = _extra(extra)
    return str(data.get("assertion") or ""), str(data.get("reason") or "")


def extra_value(extra, key):
    return _extra(extra).get(key)


def matrix_parts(extra):
    """(left, right) item lists from a stored matrix question, or two empty lists."""
    try:
        data = json.loads(extra) if extra else {}
    except ValueError:
        data = {}
    return list(data.get("left") or []), list(data.get("right") or [])


def check_topic(conn, ws, topic_id, keep=None):
    """A topic of the workspace's subject that may hold questions: a master topic of the institute's exams, a custom
    topic, or Unsorted. `keep` is a question's current topic, which it may keep even if it is no longer offered."""
    try:
        topic_id = int(topic_id)
    except (TypeError, ValueError):
        raise EngineError(f"Choose a topic from {ws['subject_name']}.")
    row = conn.execute("SELECT id, name, active FROM topics WHERE id = ? AND subject_id = ?", (topic_id, ws["subject_id"])).fetchone()
    if not row:
        raise EngineError(f"Choose a topic from {ws['subject_name']}.")
    if not row["active"] and topic_id != keep:
        raise EngineError(f"'{row['name']}' is not part of the exams your institute has. Choose another topic.")
    return row


def clean_question(conn, ws, data, allow_auto=False, in_passage=False, allow_no_topic=False, keep_topic=None):
    """Validate and normalise question fields coming from a form or a CSV row.
    With allow_auto, an empty or 'auto' difficulty is left as None for Gemini to tag.
    With allow_no_topic, a missing or unknown topic gives topic_id None, for the topic matcher to fill in."""
    out = clean_fields(data, allow_auto, in_passage)
    topic = data.get("topic_id")
    if topic in (None, "") and data.get("topic"):
        row = conn.execute("SELECT id FROM topics WHERE subject_id = ? AND name = ? AND active = 1",
                           (ws["subject_id"], str(data["topic"]).strip())).fetchone()
        topic = row["id"] if row else None
        if topic is None and not allow_no_topic:
            raise EngineError(f"Topic '{data['topic']}' is not in {ws['subject_name']}. Ask the admin to add it.")
    if topic in (None, "") and allow_no_topic:
        topic_id, topic_name = None, ""
    else:
        trow = check_topic(conn, ws, topic, keep_topic)
        topic_id, topic_name = trow["id"], trow["name"]
    out.update(topic_id=topic_id, topic_name=topic_name, topic_auto=0, topic_confidence=None,
               figure_id=figures.check_owned(conn, data.get("figure_id"), ws["id"]),
               solution_figure_id=figures.check_owned(conn, data.get("solution_figure_id"), ws["id"]),
               material=clean_material(conn, data.get("material")), level=clean_level(data.get("level")))
    return out


# ---------- Dec 17: the material a question came from, and its exercise level ----------

PYQ_MATERIAL = "PYQ"  # past-year questions (bank questions marked PYQ and the PYQ library) count as this material


def clean_material(conn, value):
    """Free text (Narayana, MTG, Allen module 3...). A name already used in this institute is reused with its spelling,
    so "narayana" and "Narayana " stay one material."""
    name = " ".join(str(value or "").split())[:60]
    if not name:
        return ""
    if name.lower() == PYQ_MATERIAL.lower():
        return PYQ_MATERIAL
    row = conn.execute("SELECT material FROM questions WHERE material = ? COLLATE NOCASE AND material != '' "
                       "GROUP BY material ORDER BY COUNT(*) DESC LIMIT 1", (name,)).fetchone()
    return row[0] if row else name


def clean_level(value):
    """An exercise level 1 to 4 ("2", "L2", "Level 2", "Exercise-2"); 0 when not given."""
    m = re.search(r"[1-4]", str(value or ""))
    if not m or len(re.findall(r"\d+", str(value or ""))) > 1:
        return 0
    return int(m.group(0))


# Levels each exam's papers draw from: JEE Main uses the first two exercise levels, JEE Advanced all four.
# A question with no level (0) can go in any paper.
EXAM_LEVELS = {"JEE_MAIN": (0, 1, 2), "JEE_ADV": (0, 2, 3, 4)}
# Exercise levels (confirmed Dec 19 2026): levels 1 and 2 are JEE Main; in JEE Advanced, level 2 is easy, 3 medium and 4 hard,
# so an Advanced paper's difficulty mix goes by the level (a question with no level keeps its own difficulty).
LEVEL_DIFFICULTY = {"JEE_ADV": {2: 1, 3: 2, 4: 3}}


def material_sql(alias):
    """The material of a bank question, with PYQs counted as PYQ when no other material was given."""
    return f"(CASE WHEN {alias}.material != '' THEN {alias}.material WHEN {alias}.source = 'pyq' THEN '{PYQ_MATERIAL}' ELSE '' END)"


def materials(conn, ws_id=None):
    """Every material name used in the institute (for suggestions), with its question count in this bank."""
    rows = conn.execute(f"SELECT {material_sql('q')} AS m, COUNT(*) AS n, SUM(q.workspace_id = ?) AS here FROM questions q "
                        "GROUP BY m HAVING m != '' ORDER BY n DESC, m", (ws_id or 0,)).fetchall()
    return [{"name": r["m"], "count": r["here"] or 0} for r in rows]


def clean_fields(data, allow_auto=False, in_passage=False):
    """The checks that do not depend on a workspace: text, type, difficulty, options and answer.
    The answer may be empty: a paper that uses such a question flags it (needs_answer).
    Used for the bank and for the PYQ library."""
    text = (data.get("text") or "").strip()
    if not text:
        raise EngineError("The question text is empty.")
    qtype = QTYPE_ALIASES.get(str(data.get("qtype", "")).strip().lower())
    if not qtype:
        raise EngineError("Question type must be single correct, multiple correct, integer, numerical, matrix, "
                          "assertion and reason, or descriptive.")
    if in_passage and qtype not in PASSAGE_QTYPES:
        raise EngineError("A question inside a paragraph cannot be a matrix question.")
    raw_difficulty = str(data.get("difficulty", "")).strip().lower()
    auto = allow_auto and raw_difficulty in AUTO_DIFFICULTY
    difficulty = None if auto else DIFFICULTY_ALIASES.get(raw_difficulty)
    if difficulty is None and not auto:
        raise EngineError("Difficulty must be easy, medium or hard (or 1, 2, 3), or auto.")
    out = {"qtype": qtype, "difficulty": difficulty, "difficulty_auto": 1 if auto else 0, "text": text,
           "text_key": question_key(data), "extra": "", "solution": (data.get("solution") or "").strip(),
           "opt_a": "", "opt_b": "", "opt_c": "", "opt_d": ""}
    # an AI-drafted solution stays marked unverified until the teacher ticks that they checked it
    out["solution_ai"] = 1 if out["solution"] and _truthy(data.get("solution_ai")) else 0
    nature = str(data.get("nature") or "").strip().lower()
    out["nature"] = nature if qtype == "mcq_single" and nature in NATURES else ""
    answer = str(data.get("answer") or "").strip()
    if qtype == "assertion_reason":
        assertion = str(data.get("assertion") or "").strip()
        reason = str(data.get("reason") or "").strip()
        if not assertion or not reason:
            raise EngineError("An assertion and reason question needs both the assertion and the reason.")
        for letter, standard in zip("abcd", AR_OPTIONS):  # the standard four options unless others are given
            out["opt_" + letter] = (data.get("opt_" + letter) or "").strip() or standard
        letters = sorted({c for c in re.findall(r"[A-Da-d]", answer.upper())})
        if answer and len(letters) != 1:
            raise EngineError("Give the one correct option as A, B, C or D.")
        out["answer"] = letters[0] if letters else ""
        out["extra"] = json.dumps({"assertion": assertion, "reason": reason}, ensure_ascii=False)
    elif qtype == "subjective":
        out["answer"] = answer  # a model answer or the main points; may be empty
        try:
            marks = float(data.get("marks")) if str(data.get("marks") or "").strip() else None
        except (TypeError, ValueError):
            raise EngineError("Marks must be a number.")
        if marks is not None:
            out["extra"] = json.dumps({"marks": int(marks) if marks == int(marks) else marks})
    elif qtype == "integer":
        if answer and not re.fullmatch(r"[+-]?\d+", answer):
            raise EngineError("An integer-type question needs a whole number as its answer.")
        out["answer"] = str(int(answer)) if answer else ""
    elif qtype in ("mcq_single", "mcq_multi"):
        for letter in "abcd":
            value = (data.get("opt_" + letter) or "").strip()
            if not value:
                raise EngineError(f"Option {letter.upper()} is empty. MCQs need four options.")
            out["opt_" + letter] = value
        letters = sorted({c for c in re.findall(r"[A-Da-d]", answer.upper())})
        if answer and not letters:
            raise EngineError("Give the correct option as A, B, C or D.")
        if qtype == "mcq_single" and len(letters) > 1:
            raise EngineError("A single-correct question needs exactly one correct option.")
        out["answer"] = ",".join(letters)
    elif qtype == "matrix":
        left, right = _items(data.get("left")), _items(data.get("right"))
        if not 2 <= len(left) <= len(LEFT_LABELS) or not 2 <= len(right) <= len(RIGHT_LABELS):
            raise EngineError("A matrix question needs 2 to 6 items in Column I and 2 to 6 in Column II.")
        out["answer"] = parse_matrix_answer(answer, len(left), len(right)) if answer else ""
        out["extra"] = json.dumps({"left": left, "right": right}, ensure_ascii=False)
    else:
        try:
            out["answer"] = numeric_answer(answer) if answer else ""
        except ValueError:
            raise EngineError("A numerical question needs a number (or a range like 0.45 to 0.55) as its answer.")
    return out


NUM = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)"


def numeric_answer(value):
    """A numerical answer: one number ('12.5'), or a range of accepted values as JEE Advanced keys give them
    ('[0.45 - 0.55]', '0.45 to 0.55', '0.45-0.55'), kept as 'low to high'. Raises ValueError otherwise."""
    text = str(value or "").strip().strip("[]()").strip()
    if re.fullmatch(NUM, text):
        return text
    m = re.fullmatch(rf"({NUM})\s*(?:to|-|–|—|,)\s*({NUM})", text, re.I)
    if m:
        low, high = sorted((float(m.group(1)), float(m.group(2))))
        fmt = lambda x: ("%f" % x).rstrip("0").rstrip(".")  # noqa: E731
        return f"{fmt(low)} to {fmt(high)}"
    raise ValueError(text)


def _truthy(value):
    return value is True or str(value).strip().lower() in ("1", "true", "yes", "y", "ai", "draft")


def ai_tag(ws, questions):
    """Ask Gemini for a difficulty for each cleaned question. Returns levels in order."""
    if not ai.enabled():
        raise EngineError(NO_KEY_HINT)
    items = [{"topic": q.get("topic_name", ""), "qtype": q["qtype"], "text": q["text"],
              "options": [q.get("opt_a"), q.get("opt_b"), q.get("opt_c"), q.get("opt_d")]} for q in questions]
    exam = {"JEE_MAIN": "JEE Main", "JEE_ADV": "JEE Advanced", "MHT_CET": "MHT CET", "NEET": "NEET", "HSC": "HSC board",
            "CBSE": "CBSE board"}.get(ws["exam"] if "exam" in ws.keys() else "", "")
    try:
        return [r["difficulty"] for r in ai.tag_questions(ws["subject_name"] + (f" ({exam})" if exam else ""), items)]
    except ai.AiError as exc:
        raise EngineError(f"AI could not tag the difficulty: {exc} Pick a level yourself instead.")


def _insert_question(conn, ws_id, q):
    try:
        cur = conn.execute(
            """INSERT INTO questions (workspace_id, topic_id, qtype, difficulty, difficulty_auto, text, text_key,
               opt_a, opt_b, opt_c, opt_d, answer, solution, source, source_ref, figure_id,
               extra, passage_id, passage_pos, topic_auto, topic_confidence, solution_figure_id, solution_ai, nature,
               material, level)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (ws_id, q["topic_id"], q["qtype"], q["difficulty"], q["difficulty_auto"], q["text"], q["text_key"],
             q["opt_a"], q["opt_b"], q["opt_c"], q["opt_d"], q["answer"], q["solution"],
             "pyq" if q.get("source") == "pyq" else "new", str(q.get("source_ref") or "")[:200], q.get("figure_id"),
             q["extra"], q.get("passage_id"), q.get("passage_pos", 0), q.get("topic_auto", 0), q.get("topic_confidence"),
             q.get("solution_figure_id"), q.get("solution_ai", 0), q.get("nature", ""), q.get("material", ""), q.get("level", 0)))
    except Exception as exc:
        if "UNIQUE" in str(exc):
            raise EngineError("This question is already in the bank.")
        raise
    return cur.lastrowid


def add_question(conn, ws_id, data):
    ws = workspace_row(conn, ws_id)
    q = clean_question(conn, ws, data, allow_auto=True)
    if q["difficulty"] is None:
        q["difficulty"] = ai_tag(ws, [q])[0]
        q["difficulty_auto"] = 1
    return _insert_question(conn, ws_id, q)


def update_question(conn, ws_id, qid, data):
    ws = workspace_row(conn, ws_id)
    row = conn.execute("SELECT passage_id, topic_id, topic_auto, topic_confidence, material, level FROM questions "
                       "WHERE id = ? AND workspace_id = ?", (qid, ws_id)).fetchone()
    if not row:
        raise EngineError("Question not found.")
    in_passage = row["passage_id"] is not None
    if in_passage:  # a paragraph question keeps its paragraph's topic
        data = dict(data, topic_id=conn.execute("SELECT topic_id FROM passages WHERE id = ?", (row["passage_id"],)).fetchone()[0])
    q = clean_question(conn, ws, data, allow_auto=not in_passage, in_passage=in_passage, keep_topic=row["topic_id"])
    for key in ("material", "level"):  # a form that does not show them keeps them
        if key not in data:
            q[key] = row[key]
    if q["topic_id"] == row["topic_id"]:  # unchanged: keep how it was tagged
        q["topic_auto"], q["topic_confidence"] = row["topic_auto"], row["topic_confidence"]
    if q["difficulty"] is None:
        q["difficulty"] = ai_tag(ws, [q])[0]
        q["difficulty_auto"] = 1
    if in_passage:
        q["text_key"] = _passage_key(conn, row["passage_id"], q["text_key"])
    try:
        conn.execute(
            """UPDATE questions SET topic_id=?, qtype=?, difficulty=?, difficulty_auto=?, text=?, text_key=?,
               opt_a=?, opt_b=?, opt_c=?, opt_d=?, answer=?, solution=?, figure_id=?, extra=?, topic_auto=?,
               topic_confidence=?, solution_figure_id=?, solution_ai=?, nature=?, material=?, level=? WHERE id=?""",
            (q["topic_id"], q["qtype"], q["difficulty"], q["difficulty_auto"], q["text"], q["text_key"],
             q["opt_a"], q["opt_b"], q["opt_c"], q["opt_d"], q["answer"], q["solution"], q["figure_id"], q["extra"],
             q["topic_auto"], q["topic_confidence"], q["solution_figure_id"], q["solution_ai"], q["nature"],
             q["material"], q["level"], qid))
    except Exception as exc:
        if "UNIQUE" in str(exc):
            raise EngineError("Another question in the bank has the same text.")
        raise


def tag_bank_difficulties(conn, ws_id, limit=20):
    """Tag every question in the bank that Gemini has not tagged yet, up to limit per call."""
    ws = workspace_row(conn, ws_id)
    limit = max(1, min(int(limit), 60))
    rows = conn.execute(
        """SELECT q.id, q.topic_id, q.qtype, q.text, q.opt_a, q.opt_b, q.opt_c, q.opt_d
           FROM questions q WHERE q.workspace_id = ? AND q.difficulty_auto = 0 ORDER BY q.id LIMIT ?""",
        (ws_id, limit)).fetchall()
    remaining = conn.execute("SELECT COUNT(*) FROM questions WHERE workspace_id = ? AND difficulty_auto = 0",
                             (ws_id,)).fetchone()[0]
    if not rows:
        return {"tagged": 0, "remaining": remaining, "levels": {}}
    names = {r["id"]: r["name"] for r in conn.execute(
        "SELECT id, name FROM topics WHERE subject_id = ?", (ws["subject_id"],))}
    items = [{"topic_id": r["topic_id"], "topic_name": names.get(r["topic_id"], ""), "qtype": r["qtype"],
              "text": r["text"], "opt_a": r["opt_a"], "opt_b": r["opt_b"], "opt_c": r["opt_c"],
              "opt_d": r["opt_d"]} for r in rows]
    levels = ai_tag(ws, items)
    counts = {1: 0, 2: 0, 3: 0}
    for row, level in zip(rows, levels):
        conn.execute("UPDATE questions SET difficulty = ?, difficulty_auto = 1 WHERE id = ?", (level, row["id"]))
        counts[level] += 1
    remaining = conn.execute("SELECT COUNT(*) FROM questions WHERE workspace_id = ? AND difficulty_auto = 0",
                             (ws_id,)).fetchone()[0]
    return {"tagged": len(rows), "remaining": remaining,
            "levels": {str(k): v for k, v in counts.items()}}


def delete_question(conn, ws_id, qid):
    row = conn.execute("SELECT passage_id FROM questions WHERE id = ? AND workspace_id = ?", (qid, ws_id)).fetchone()
    if not row:
        raise EngineError("Question not found.")
    if conn.execute("SELECT 1 FROM paper_items WHERE question_id = ?", (qid,)).fetchone():
        raise EngineError("This question appears in a paper, so it cannot be deleted. Edit it instead.")
    conn.execute("DELETE FROM questions WHERE id = ?", (qid,))
    if row["passage_id"] and not conn.execute("SELECT 1 FROM questions WHERE passage_id = ?", (row["passage_id"],)).fetchone():
        conn.execute("DELETE FROM passages WHERE id = ?", (row["passage_id"],))  # an empty paragraph is useless


# ----------------------------------------------------------------------------------------------
# Paragraphs (comprehension): one passage, several questions, used and replaced together
# ----------------------------------------------------------------------------------------------

def _passage_key(conn, passage_id, base_key):
    """Questions of different paragraphs may share a stem ("Find x"), so the paragraph is part of the key."""
    text = conn.execute("SELECT text FROM passages WHERE id = ?", (passage_id,)).fetchone()[0]
    return text_key(text)[:160] + "||" + base_key


def _base_key(stored_key):
    return stored_key.split("||", 1)[1] if "||" in stored_key else stored_key


def _check_topic(conn, ws, topic_id, keep=None):
    return check_topic(conn, ws, topic_id, keep)["id"]


def create_passage(conn, ws_id, data):
    """data: {topic_id, text, figure_id, source, source_ref, questions: [question dicts]}. All or nothing."""
    ws = workspace_row(conn, ws_id)
    text = (data.get("text") or "").strip()
    if not text:
        raise EngineError("The paragraph text is empty.")
    subs = data.get("questions")
    if not isinstance(subs, list) or not 1 <= len(subs) <= 6:
        raise EngineError("A paragraph needs between 1 and 6 questions.")
    topic_id = _check_topic(conn, ws, data.get("topic_id"))
    figure_id = figures.check_owned(conn, data.get("figure_id"), ws["id"])
    conn.execute("SAVEPOINT passage_save")
    try:
        pid = conn.execute("INSERT INTO passages (workspace_id, topic_id, text, figure_id) VALUES (?, ?, ?, ?)",
                           (ws_id, topic_id, text, figure_id)).lastrowid
        for pos, sub in enumerate(subs, start=1):
            try:
                q = clean_question(conn, ws, dict(sub, topic_id=topic_id), in_passage=True)
                q["difficulty_auto"] = 1 if sub.get("difficulty_ai") else 0  # a level Gemini suggested and the teacher kept
                q["passage_id"], q["passage_pos"] = pid, pos
                q["text_key"] = text_key(text)[:160] + "||" + q["text_key"]
                q["source"], q["source_ref"] = data.get("source"), data.get("source_ref")
                _insert_question(conn, ws_id, q)
            except EngineError as exc:
                raise EngineError(f"Question {pos} of the paragraph: {exc}")
        conn.execute("RELEASE passage_save")
    except BaseException:
        conn.execute("ROLLBACK TO passage_save")
        conn.execute("RELEASE passage_save")
        raise
    return pid


def update_passage(conn, ws_id, pid, data):
    """Change a paragraph's text, topic or figure. Its questions are edited one by one as usual."""
    ws = workspace_row(conn, ws_id)
    if not conn.execute("SELECT 1 FROM passages WHERE id = ? AND workspace_id = ?", (pid, ws_id)).fetchone():
        raise EngineError("Paragraph not found.")
    text = (data.get("text") or "").strip()
    if not text:
        raise EngineError("The paragraph text is empty.")
    topic_id = _check_topic(conn, ws, data.get("topic_id"))
    figure_id = figures.check_owned(conn, data.get("figure_id"), ws["id"])
    conn.execute("UPDATE passages SET text = ?, topic_id = ?, figure_id = ? WHERE id = ?", (text, topic_id, figure_id, pid))
    for q in conn.execute("SELECT id, text_key FROM questions WHERE passage_id = ?", (pid,)).fetchall():
        conn.execute("UPDATE questions SET topic_id = ?, text_key = ? WHERE id = ?",
                     (topic_id, text_key(text)[:160] + "||" + _base_key(q["text_key"]), q["id"]))


def delete_passage(conn, ws_id, pid):
    if not conn.execute("SELECT 1 FROM passages WHERE id = ? AND workspace_id = ?", (pid, ws_id)).fetchone():
        raise EngineError("Paragraph not found.")
    if conn.execute("SELECT 1 FROM paper_items i JOIN questions q ON q.id = i.question_id WHERE q.passage_id = ?",
                    (pid,)).fetchone():
        raise EngineError("This paragraph appears in a paper, so it cannot be deleted.")
    conn.execute("DELETE FROM questions WHERE passage_id = ?", (pid,))
    conn.execute("DELETE FROM passages WHERE id = ?", (pid,))


def passage_units(conn, ws_id, topic_id, batch_ids=()):
    """[(passage_id, difficulty 1..3, status)] for one topic and these batches. A paragraph's status is the status
    shared by all of its questions; if they disagree (one was edited or set aside alone) it is reported as set_aside,
    i.e. blocked. Only paragraphs whose questions are all approved count."""
    expr, args = status_sql("q", batch_ids)
    units = {}
    for r in conn.execute(
            f"""SELECT p.id AS pid, q.difficulty, q.review, {expr} AS st
               FROM passages p JOIN questions q ON q.passage_id = p.id
               WHERE p.workspace_id = ? AND p.topic_id = ?""", args + [ws_id, topic_id]):
        units.setdefault(r["pid"], []).append(r)
    out = []
    for pid, rows in units.items():
        if any(r["review"] != "approved" for r in rows):
            continue
        states = {r["st"] for r in rows}
        level = max(1, min(3, int(round(sum(r["difficulty"] for r in rows) / len(rows)))))
        out.append((pid, level, states.pop() if len(states) == 1 else "set_aside"))
    return sorted(out)


def import_csv(conn, ws_id, csv_text, source="new", source_ref="", figures_dir=None):
    """Bulk import. Columns: topic, type, difficulty, question, option_a..option_d, answer, solution.
    Optional columns source (new or pyq) and source_ref (for example "JEE Main 2023 Jan 25 shift 1")
    override the defaults given here. An optional figure column names an image file inside figures_dir (the
    backup export writes these). Matrix questions use type matrix and the columns left and right, each a list
    of items separated by | (the answer looks like A-P,Q;B-R). Paragraphs are added from the screen, not by CSV.
    A CSV is read with code: an empty difficulty means medium (Gemini tags difficulty only when a row says
    'auto'), and Gemini is asked only for topics the keywords cannot settle. Optional columns solution_figure (an
    image file in figures_dir) and solution_unverified (1 for an AI draft nobody has checked).
    Separate multiple topics with |. Unrecognised topics are matched to the closest available tags.
    Returns {added, skipped, unsorted, errors:[{row, error}]}. Each row is independent."""
    ws = workspace_row(conn, ws_id)
    reader = csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff")))
    if not reader.fieldnames:
        raise EngineError("The CSV file is empty.")
    fields = {f.strip().lower(): f for f in reader.fieldnames if f}
    for needed in ("type", "question"):  # answer and difficulty may be empty; topic is matched if empty
        if needed not in fields:
            raise EngineError(f"The CSV is missing the '{needed}' column.")
    get = lambda row, name: (row.get(fields.get(name, ""), "") or "").strip()
    added, skipped, errors, pending = 0, 0, [], []
    seen = set()
    allowed_topics = {r["name"].casefold(): r["id"] for r in syllabus.bank_topics(conn, ws)}
    for number, row in enumerate(reader, start=2):
        if not any((v or "").strip() for v in row.values() if isinstance(v, str)):
            continue
        data = {"topic": get(row, "topic"), "qtype": get(row, "type"), "difficulty": get(row, "difficulty") or "medium",
                "text": get(row, "question"), "answer": get(row, "answer"), "solution": get(row, "solution"),
                "solution_ai": get(row, "solution_unverified"),
                "opt_a": get(row, "option_a"), "opt_b": get(row, "option_b"),
                "opt_c": get(row, "option_c"), "opt_d": get(row, "option_d"),
                "left": [s for s in get(row, "left").split("|")], "right": [s for s in get(row, "right").split("|")],
                "assertion": get(row, "assertion"), "reason": get(row, "reason"), "nature": get(row, "nature"),
                "marks": get(row, "marks"), "material": get(row, "material"), "level": get(row, "level")}
        key = question_key(data)
        if conn.execute("SELECT 1 FROM questions WHERE workspace_id = ? AND text_key = ?", (ws_id, key)).fetchone():
            skipped += 1
            continue
        hints = [t.strip() for t in (data.pop("topic") + "|" + get(row, "topics")).split("|") if t.strip()]
        named = list(dict.fromkeys(allowed_topics[t.casefold()] for t in hints if t.casefold() in allowed_topics))
        data["topic_id"] = named[0] if named else None
        try:
            q = clean_question(conn, ws, data, allow_auto=True, allow_no_topic=True)
            if q["text_key"] in seen:
                skipped += 1
                continue
            q["topic_hint"] = " ".join(hints)
            q["also"] = named[1:]
            row_source = get(row, "source").lower()
            q["source"] = "pyq" if (row_source or source) == "pyq" else "new"
            q["source_ref"] = get(row, "source_ref") or source_ref
            for column, field in (("figure", "figure_id"), ("solution_figure", "solution_figure_id")):
                figure_name = get(row, column)
                if figure_name and figures_dir:
                    try:
                        with open(os.path.join(figures_dir, os.path.basename(figure_name)), "rb") as fh:
                            q[field] = figures.store_figure(conn, ws_id, fh.read())
                    except OSError:
                        raise EngineError(f"The figure file '{figure_name}' was not found.")
            pending.append((number, q))
            seen.add(q["text_key"])
        except EngineError as exc:
            errors.append({"row": number, "error": str(exc)})

    # Rows without a known topic get the closest related topic(s), or wait for review if none fits.
    untopiced = [q for _, q in pending if q["topic_id"] is None]
    if untopiced:
        tags = syllabus.upload_topics(conn, [ws], [(q["text"], q["topic_hint"]) for q in untopiced])
        for q, tag in zip(untopiced, tags):
            q["topic_id"] = tag["topic_id"] or syllabus.unsorted_topic(conn, ws["subject_id"])
            q["topic_auto"] = {"keywords": 1, "ai": 2}.get(tag["how"], 0)
            q["topic_confidence"] = tag["confidence"]
            q["also"] = tag["also"]
            q["topic_name"] = conn.execute("SELECT name FROM topics WHERE id = ?", (q["topic_id"],)).fetchone()[0]

    # One Gemini pass for every row whose difficulty column says 'auto'.
    need_ai = [(number, q) for number, q in pending if q["difficulty"] is None]
    if need_ai:
        if not ai.enabled():
            errors.extend({"row": number, "error": NO_KEY_HINT} for number, _ in need_ai)
            pending = [(number, q) for number, q in pending if q["difficulty"] is not None]
        else:
            levels = ai_tag(ws, [q for _, q in need_ai])
            for (number, q), level in zip(need_ai, levels):
                q["difficulty"], q["difficulty_auto"] = level, 1

    unsorted = 0
    for number, q in pending:
        # The key is unique in the DB as well, in case another upload finishes while this one classifies.
        existing = lambda: conn.execute("SELECT 1 FROM questions WHERE workspace_id = ? AND text_key = ?",
                                        (ws_id, q["text_key"])).fetchone()
        if existing():
            skipped += 1
            continue
        try:
            qid = _insert_question(conn, ws_id, q)
            if q["also"]:
                set_extra_topics(conn, qid, q["also"], ws)
            added += 1
            unsorted += q.get("topic_auto") == 0 and q.get("topic_confidence") is not None
        except EngineError as exc:
            if existing():
                skipped += 1
            else:
                errors.append({"row": number, "error": str(exc)})
    return {"added": added, "skipped": skipped, "errors": errors, "unsorted": unsorted}


def restore_workspace(conn, ws_id, entry, figures_dir=None):
    """Load one bank entry of questions.json (an export or a backup): single, matrix, assertion-reason and
    descriptive questions and paragraphs, with their figures (attached ones and ones placed in the text), stars and
    extra topics. A topic the bank does not know goes to Unsorted. Everything comes back fresh: usage history is not
    part of a restore. Returns {added, paragraphs, skipped, errors, unsorted}."""
    ws = workspace_row(conn, ws_id)
    topics = {r["name"].lower(): r["id"] for r in conn.execute("SELECT id, name FROM topics WHERE subject_id = ?", (ws["subject_id"],))}
    unsorted = syllabus.unsorted_topic(conn, ws["subject_id"])
    result = {"added": 0, "paragraphs": 0, "skipped": 0, "errors": [], "unsorted": 0}
    filed = {}

    def figure(name):
        if not (name and figures_dir):
            return None
        if name not in filed:
            try:
                with open(os.path.join(figures_dir, os.path.basename(name)), "rb") as fh:
                    filed[name] = figures.store_figure(conn, ws_id, fh.read())
            except (OSError, EngineError):
                filed[name] = None
        return filed[name]

    def inline(text, mapping):
        """[[fig:<old id>|w]] -> the figure filed here again; a picture that did not travel is dropped."""
        if not text or "[[fig:" not in text:
            return text
        def sub(m):
            new = figure((mapping or {}).get(m.group(1)))
            return f"[[fig:{new}{m.group(2) or ''}]]" if new else ""
        return re.sub(r"\[\[fig:(\d+)(\|\d{1,3})?\]\]", sub, text)

    def topic_of(name):
        tid = topics.get((name or "").lower())
        if tid is None:
            result["unsorted"] += 1
        return tid or unsorted

    def as_data(q, topic_id=None):
        m = q.get("inline_figures") or {}
        options = [inline(o, m) for o in (list(q.get("options") or []) + [""] * 4)[:4]]
        return {"topic_id": topic_id or topic_of(q.get("topic")), "qtype": q.get("type"), "difficulty": q.get("difficulty"),
                "text": inline(q.get("question"), m), "answer": q.get("answer"), "solution": inline(q.get("solution"), m),
                "solution_ai": q.get("solution_unverified"), "solution_figure_id": figure(q.get("solution_figure")),
                "opt_a": options[0], "opt_b": options[1], "opt_c": options[2], "opt_d": options[3],
                "left": q.get("left"), "right": q.get("right"), "difficulty_ai": q.get("difficulty_by_ai"),
                "assertion": q.get("assertion"), "reason": q.get("reason"), "marks": q.get("marks"), "nature": q.get("nature"),
                "material": q.get("material"), "level": q.get("level")}

    def finish(qid, q):
        if q.get("starred"):
            conn.execute("UPDATE questions SET starred = 1 WHERE id = ?", (qid,))
        extra = [topics[t.lower()] for t in (q.get("topics") or []) if t and t.lower() in topics]
        if extra:
            set_extra_topics(conn, qid, extra, ws)

    for q in entry.get("questions", []):
        try:
            c = clean_question(conn, ws, as_data(q))
            c["difficulty_auto"] = 1 if q.get("difficulty_by_ai") else 0
            c["source"], c["source_ref"] = q.get("source"), q.get("source_ref")
            c["figure_id"] = figure(q.get("figure"))
            finish(_insert_question(conn, ws_id, c), q)
            result["added"] += 1
        except EngineError as exc:
            if "already" in str(exc):
                result["skipped"] += 1
            else:
                result["errors"].append(f"{(q.get('question') or '')[:60]}: {exc}")
    for p in entry.get("paragraphs", []):
        topic_id = topic_of(p.get("topic"))
        try:
            pid = create_passage(conn, ws_id, {"topic_id": topic_id, "text": inline(p.get("text"), p.get("inline_figures")),
                                               "figure_id": figure(p.get("figure")),
                                               "questions": [as_data(q, topic_id) for q in p.get("questions", [])],
                                               "source": (p.get("questions") or [{}])[0].get("source"),
                                               "source_ref": (p.get("questions") or [{}])[0].get("source_ref")})
            members = [r[0] for r in conn.execute("SELECT id FROM questions WHERE passage_id = ? ORDER BY passage_pos", (pid,))]
            for qid, q in zip(members, p.get("questions", [])):
                if q.get("starred"):
                    conn.execute("UPDATE questions SET starred = 1 WHERE id = ?", (qid,))
            result["paragraphs"] += 1
        except EngineError as exc:
            if "already" in str(exc):
                result["skipped"] += 1
            else:
                result["errors"].append(f"paragraph {(p.get('text') or '')[:40]}: {exc}")
    return result


def bank_stats(conn, ws_id, batch_ids=()):
    """Per topic and question type, for these batches: how many approved questions are fresh, used, set aside, and
    how many of each difficulty could still be picked (fresh + used). A question with several topics counts under
    each of them."""
    batch_ids = batch_ids or batch_ids_for(conn, workspace_row(conn, ws_id))
    expr, args = status_sql("q", batch_ids)
    rows = conn.execute(
        f"""SELECT t.id AS topic_id, t.name AS topic, q.qtype, {expr} AS status, q.difficulty, COUNT(*) AS n
           FROM questions q
           JOIN (SELECT id AS qid, topic_id FROM questions WHERE workspace_id = ?
                 UNION SELECT qt.question_id, qt.topic_id FROM question_topics qt
                       JOIN questions x ON x.id = qt.question_id WHERE x.workspace_id = ?) m ON m.qid = q.id
           JOIN topics t ON t.id = m.topic_id
           WHERE q.workspace_id = ? AND q.passage_id IS NULL AND q.review = 'approved'
           GROUP BY t.id, q.qtype, status, q.difficulty ORDER BY t.name""",
        args + [ws_id, ws_id, ws_id]).fetchall()
    topics = {}
    for r in rows:
        t = topics.setdefault(r["topic_id"], {"topic_id": r["topic_id"], "topic": r["topic"], "types": {}})
        ty = t["types"].setdefault(r["qtype"], {"fresh": 0, "used": 0, "set_aside": 0,
                                                 "levels": {"1": 0, "2": 0, "3": 0}})
        ty[r["status"]] += r["n"]  # one row per difficulty, so counts add up
        if r["status"] in ("fresh", "used"):
            ty["levels"][str(r["difficulty"])] += r["n"]
    # paragraphs are counted as whole units under their own type
    for t in conn.execute("SELECT DISTINCT p.topic_id, t.name FROM passages p JOIN topics t ON t.id = p.topic_id "
                          "WHERE p.workspace_id = ?", (ws_id,)).fetchall():
        entry = topics.setdefault(t["topic_id"], {"topic_id": t["topic_id"], "topic": t["name"], "types": {}})
        ty = entry["types"].setdefault("comprehension", {"fresh": 0, "used": 0, "set_aside": 0,
                                                         "levels": {"1": 0, "2": 0, "3": 0}})
        for _, level, status in passage_units(conn, ws_id, t["topic_id"], batch_ids):
            ty[status] += 1
            if status in ("fresh", "used"):
                ty["levels"][str(level)] += 1
    return sorted(topics.values(), key=lambda x: x["topic"].lower())


# ----------------------------------------------------------------------------------------------
# Selection helpers
# ----------------------------------------------------------------------------------------------

def largest_remainder(total, weights):
    """Split an integer total across keys in proportion to weights."""
    total_weight = sum(weights.values())
    if total <= 0 or total_weight <= 0:
        return {k: 0 for k in weights}
    raw = {k: total * w / total_weight for k, w in weights.items()}
    base = {k: int(v) for k, v in raw.items()}
    leftover = total - sum(base.values())
    for k in sorted(weights, key=lambda key: raw[key] - base[key], reverse=True)[:leftover]:
        base[k] += 1
    return base


def pick_with_mix(pool, k, weights, rng):
    """Choose k (id, difficulty) pairs from pool, steering towards the difficulty weights.
    When a level runs short, the nearest difficulty fills the gap."""
    k = min(k, len(pool))
    if k <= 0:
        return []
    by_level = {1: [], 2: [], 3: []}
    for qid, level in pool:
        by_level[level].append((qid, level))
    for level in by_level:
        rng.shuffle(by_level[level])
    target = largest_remainder(k, {lvl: max(weights.get(lvl, 0), 0) for lvl in (1, 2, 3)})
    chosen, unmet = [], []
    for level in (1, 2, 3):
        take = min(target[level], len(by_level[level]))
        chosen += by_level[level][:take]
        by_level[level] = by_level[level][take:]
        unmet += [level] * (target[level] - take)
    for level in unmet:
        options = [e for e in (1, 2, 3) if by_level[e]]
        options.sort(key=lambda e: (abs(e - level), rng.random()))
        chosen.append(by_level[options[0]].pop())
    return chosen


def allocate(n, topic_ids, capacity, rng, weights=None):
    """Split n questions over the topics by priority (equal when no weights are given), never
    exceeding what a topic can supply; the excess moves to topics that still have room."""
    alloc = {t: 0 for t in topic_ids}
    order = list(topic_ids)
    rng.shuffle(order)
    weights = {t: max(float((weights or {}).get(t, 1.0)), 0.0) for t in topic_ids}
    if sum(weights.values()) <= 0:
        weights = {t: 1.0 for t in topic_ids}
    left = min(n, sum(capacity.values()))
    while left > 0:
        room = [t for t in order if alloc[t] < capacity[t]]
        if not room:
            break
        share = largest_remainder(left, {t: weights[t] for t in room})
        moved = 0
        for t in room:
            give = min(share[t], capacity[t] - alloc[t], left)
            alloc[t] += give
            left -= give
            moved += give
        if not moved:
            break
    return alloc


def _section_want(levels, si, got, mix):
    """The easy/medium/hard target for one section: the teacher's exact counts when given,
    otherwise the format's mix spread over the questions that were actually available."""
    raw = None
    if isinstance(levels, dict):
        raw = levels.get(str(si), levels.get(si))
    elif isinstance(levels, (list, tuple)) and si < len(levels):
        raw = levels[si]
    counts = {1: 0, 2: 0, 3: 0}
    if isinstance(raw, dict):
        for level, keys in LEVEL_KEYS.items():
            value = next((raw[key] for key in keys if key in raw), 0)
            try:
                counts[level] = max(int(value or 0), 0)
            except (TypeError, ValueError):
                counts[level] = 0
    if sum(counts.values()) <= 0:
        return largest_remainder(got, mix), False
    return largest_remainder(got, counts), True


def _load_spec(conn, template_id):
    row = conn.execute("SELECT * FROM templates WHERE id = ?", (template_id,)).fetchone()
    if not row:
        raise EngineError("Choose a paper format.")
    return row, json.loads(row["spec"])


# ----------------------------------------------------------------------------------------------
# Bank and library questions side by side
#
# Inside the generator a question is a signed reference: a positive number is a question of the bank
# (questions.id), a negative number is a question of the PYQ library (-lib.questions.id). Paragraphs likewise
# (passages.id or -lib.passages.id). paper_items stores them as source_kind + question_id / lib_qid.
# ----------------------------------------------------------------------------------------------

def _item_ref(item):
    return item["question_id"] if item["source_kind"] == "own" else -item["lib_qid"]


def _item_values(ref):
    """(question_id, lib_qid, source_kind) for a paper_items row."""
    return (ref, None, "own") if ref > 0 else (None, -ref, "library")


def _library_mask(conn, library_exams):
    return library.mask(library_exams) if library_exams and library.attached(conn) else 0


def _topic_keys(conn, topic_ids):
    """{topic id: master syllabus key} for the master topics among topic_ids (custom topics have no library)."""
    if not topic_ids:
        return {}
    return {r["id"]: r["master_key"] for r in conn.execute(
        "SELECT id, master_key FROM topics WHERE kind = 'master' AND id IN (%s)" % ",".join("?" * len(topic_ids)),
        list(topic_ids))}


def _ref_row(conn, ref):
    """qtype, difficulty, passage (signed), topic_id (bank only) of a reference; None when it is gone."""
    if ref > 0:
        r = conn.execute("SELECT qtype, difficulty, passage_id, topic_id FROM questions WHERE id = ?", (ref,)).fetchone()
        return r and {"qtype": r["qtype"], "difficulty": r["difficulty"], "passage": r["passage_id"], "topic_id": r["topic_id"]}
    r = library.question(conn, -ref)
    return r and {"qtype": r["qtype"], "difficulty": r["difficulty"],
                  "passage": -r["passage_id"] if r["passage_id"] else None, "topic_id": None, "topic_key": r["topic_key"]}


def _unit_refs(conn, pref):
    """The question references of a paragraph, in order."""
    if pref > 0:
        return [r[0] for r in conn.execute("SELECT id FROM questions WHERE passage_id = ? ORDER BY passage_pos, id", (pref,))]
    return [-q for q in library.passage_members(conn, -pref)]


def _set_status(conn, batch_ids, refs, status, count_use=False):
    own = [r for r in refs if r > 0]
    if own:
        set_usage(conn, batch_ids, own, status, count_use)
    lib = [-r for r in refs if r < 0]
    if lib:
        library.set_status(conn, batch_ids, lib, status, count_use)


def _pool_filter(ex_levels=None, error_bank=False):
    """Extra conditions on bank questions: the exercise levels the exam allows, or the error bank only."""
    where, args = "", []
    if ex_levels:
        where += " AND q.level IN (%s)" % ",".join("?" * len(ex_levels))
        args += list(ex_levels)
    if error_bank:
        where += " AND q.error_bank = 1"
    return where, args


def _single_pool(conn, ws_id, topic, qtype, statuses, key, lib_mask, batch_ids=(), ex_levels=None, error_bank=False,
                 level_difficulty=None):
    expr, args = status_sql("q", batch_ids)
    fwhere, fargs = _pool_filter(ex_levels, error_bank)
    level_difficulty = level_difficulty or {}
    rows = conn.execute(
        f"SELECT * FROM (SELECT q.id, q.difficulty, q.level, {expr} AS status, {material_sql('q')} AS material FROM questions q "
        f"WHERE q.workspace_id = ? AND {in_topic_sql('q')} AND q.qtype = ? AND q.passage_id IS NULL AND q.review = 'approved'{fwhere}) "
        "WHERE status IN (%s)" % ",".join("?" * len(statuses)),
        args + [ws_id, topic, topic, qtype] + fargs + list(statuses)).fetchall()
    out = [{"id": r["id"], "difficulty": level_difficulty.get(r["level"], r["difficulty"]), "status": r["status"],
            "material": r["material"]} for r in rows]
    if lib_mask and key and not error_bank:  # the error bank holds bank questions only
        out += [{"id": -r["id"], "difficulty": r["difficulty"], "status": r["status"], "material": PYQ_MATERIAL}
                for r in library.pool(conn, ws_id, batch_ids, key, qtype, lib_mask, statuses)]
    return out


def _unit_pool(conn, ws_id, topic, key, lib_mask, batch_ids=(), error_bank=False):
    """Paragraphs as (signed id, difficulty, state, material); a paragraph takes the material of its first question."""
    out = []
    for pid, d, st in passage_units(conn, ws_id, topic, batch_ids):
        r = conn.execute(f"SELECT {material_sql('q')}, MAX(q.error_bank) FROM questions q WHERE q.passage_id = ? "
                         "ORDER BY q.passage_pos LIMIT 1", (pid,)).fetchone()
        if error_bank and not (r and r[1]):
            continue
        out.append((pid, d, st, (r[0] if r else "") or ""))
    if lib_mask and key and not error_bank:
        out += [(-pid, d, st, PYQ_MATERIAL) for pid, d, st in library.passage_units(conn, batch_ids, key, lib_mask)]
    return out


def paper_batches(conn, paper_id):
    return [r[0] for r in conn.execute("SELECT batch_id FROM paper_batches WHERE paper_id = ? ORDER BY batch_id", (paper_id,))]


# ----------------------------------------------------------------------------------------------
# Generate
# ----------------------------------------------------------------------------------------------

def _clean_materials(materials):
    """{material: count} with positive whole counts; names as the maker typed them."""
    out = {}
    if isinstance(materials, dict):
        for name, count in materials.items():
            name = " ".join(str(name or "").split())[:60]
            try:
                count = int(count or 0)
            except (TypeError, ValueError):
                raise EngineError("Material counts must be whole numbers.")
            if count < 0:
                raise EngineError("Material counts cannot be negative.")
            if name and count:
                out[name] = out.get(name, 0) + count
    return out


def material_stats(conn, ws_id, batch_ids=()):
    """Approved single questions per material for Make a paper: fresh, used and set aside for these batches."""
    batch_ids = batch_ids or batch_ids_for(conn, workspace_row(conn, ws_id))
    expr, args = status_sql("q", batch_ids)
    out = {}
    for r in conn.execute(f"SELECT {material_sql('q')} AS m, {expr} AS st, COUNT(*) AS n FROM questions q "
                          "WHERE q.workspace_id = ? AND q.review = 'approved' GROUP BY m, st", args + [ws_id]):
        e = out.setdefault(r["m"], {"name": r["m"], "fresh": 0, "used": 0, "set_aside": 0})
        e[r["st"]] += r["n"]
    return sorted(out.values(), key=lambda e: (e["name"] == "", -(e["fresh"] + e["used"]), e["name"].lower()))


def error_bank_stats(conn, ws_id, batch_ids=()):
    """How many approved questions are in the error bank, and how many of them are fresh for these batches."""
    batch_ids = batch_ids or batch_ids_for(conn, workspace_row(conn, ws_id))
    expr, args = status_sql("q", batch_ids)
    r = conn.execute(f"SELECT COUNT(*), SUM({expr} = 'fresh') FROM questions q WHERE q.workspace_id = ? "
                     "AND q.review = 'approved' AND q.error_bank = 1", args + [ws_id]).fetchone()
    return {"total": r[0] or 0, "fresh": r[1] or 0}


def subject_key(conn, ws):
    """The master syllabus key of a workspace's subject (physics, chemistry, mathematics, biology), or None."""
    row = conn.execute("SELECT master_key FROM subjects WHERE id = ?", (ws["subject_id"],)).fetchone()
    return row["master_key"] if row and "master_key" in row.keys() else None


def generate_paper(conn, ws_id, template_id, topic_ids, counts, title, seed=None, priorities=None, levels=None,
                   library_exams=None, exam_section_id=None, layout=None, allowed=None, batch_ids=None, created_by=None,
                   materials=None, error_bank_only=False):
    """Build a draft paper.

    materials      {material name: count} - how many questions to take from each material (Narayana 5, PYQ 5...).
                   The rest of the paper, and any shortfall, comes from any material.
    error_bank_only  take only questions the students mostly got wrong (the error bank), e.g. before exams.
    A JEE Main paper takes exercise levels 1 and 2 only (and questions with no level); JEE Advanced takes levels 2 to
    4, treating level 2 as easy, 3 as medium and 4 as hard.

    priorities     {topic_id: weight} - how much of the paper each chosen topic should get.
    levels         {section_index: {easy, medium, hard}} - exact difficulty counts per section.
                   Leave it out to use the format's difficulty mix.
    library_exams  the institute's exams, to draw PYQ library questions of those exams as well (None: bank only).
    exam_section_id  the exam section the paper is for: the exam's paper format is used, and finalizing submits it.
    layout         {"preset": index, "on": [section indexes]}: a preset of the pattern and the sections that are on
                   (patterns with toggles). counts and levels are keyed by the pattern's own section indexes.
    allowed        a check that the institute may use the pattern (its package); None allows every pattern.
    batch_ids      the batches the paper is for: none of their used questions is picked (an exam section uses the
                   exam's batches).
    """
    ws = workspace_row(conn, ws_id)
    wanted_on = None
    if exam_section_id:
        import exams  # late import: exams builds on this module
        wanted_on = layout.get("on") if isinstance(layout, dict) else None
        template_id, layout = exams.section_for_paper(conn, ws_id, exam_section_id)
        batch_ids = exams.exam_batches_of_section(conn, exam_section_id)
    batch_ids = batch_ids_for(conn, ws, batch_ids)
    if not batch_ids:
        raise EngineError("Choose the batch or batches this paper is for.")
    tpl, spec = _load_spec(conn, template_id)
    exam = spec.get("exam") or (spec["exams"][0] if len(spec.get("exams") or []) == 1 else None)
    ex_levels = EXAM_LEVELS.get(exam)
    quotas = _clean_materials(materials)
    if allowed is not None and not exam_section_id and not allowed(spec):
        raise EngineError("That format is not part of your institute's package.")
    if exam_section_id and wanted_on and spec.get("toggles"):
        # the exam fixes the format and preset; the maker may still switch its sections on or off (sections that
        # don't exist in the exam's preset are ignored, and with none left the exam's own choice stands)
        try:
            base = patterns.clean_layout(spec, layout)
            have = {x["idx"] for x in patterns.resolve(spec, subject_key(conn, ws), *((base["preset"], None) if base else (None, None)))
                    if x["on"] and x.get("count", 1)}
            on = sorted({int(i) for i in wanted_on if str(i).lstrip("-").isdigit() and int(i) in have})
        except (ValueError, TypeError):
            on = []
        if on:
            layout = dict(layout or {"preset": None}, on=on)
    try:
        layout = patterns.clean_layout(spec, layout)
        resolved = patterns.resolve(spec, subject_key(conn, ws), *((layout["preset"], layout["on"]) if layout else (None, None)))
    except ValueError as exc:
        raise EngineError(str(exc))
    # the pattern's sections that are on, renumbered for the paper; counts and levels follow them
    counts = counts if isinstance(counts, dict) else {}
    on = [s for s in resolved if s["on"]]
    counts = {str(new): counts.get(str(s["idx"]), counts.get(s["idx"], s["count"])) for new, s in enumerate(on)}
    if isinstance(levels, dict):
        levels = {str(new): levels.get(str(s["idx"]), levels.get(s["idx"])) for new, s in enumerate(on)
                  if levels.get(str(s["idx"]), levels.get(s["idx"])) is not None}
    elif isinstance(levels, (list, tuple)):
        levels = [levels[s["idx"]] if s["idx"] < len(levels) else None for s in on]
    spec = patterns.paper_spec(spec, resolved, layout["preset"] if layout else None)
    topic_ids = [int(t) for t in topic_ids]
    if not topic_ids:
        raise EngineError("Select at least one topic.")
    valid = {r["id"] for r in conn.execute("SELECT id FROM topics WHERE subject_id = ? AND active = 1 AND kind != 'unsorted'",
                                           (ws["subject_id"],))}
    if any(t not in valid for t in topic_ids):
        raise EngineError(f"Only {ws['subject_name']} topics of your institute's exams can be used (not Unsorted).")
    lib_mask = _library_mask(conn, library_exams)
    keys = _topic_keys(conn, topic_ids) if lib_mask else {}
    seed = int(seed) if seed not in (None, "") else random.SystemRandom().randrange(1, 2 ** 31)
    rng = random.Random(seed)
    mix = {int(k): float(v) for k, v in spec.get("difficulty_mix", {}).items()} or {1: .3, 2: .5, 3: .2}
    weights = {t: 1.0 for t in topic_ids}
    if isinstance(priorities, dict):
        for key, value in priorities.items():
            try:
                tid = int(key)
                weight = max(float(value), 0.0)
            except (TypeError, ValueError):
                continue
            if tid in weights:
                weights[tid] = weight
    if sum(weights.values()) <= 0:
        weights = {t: 1.0 for t in topic_ids}

    chosen, chosen_units, placed, notes = set(), set(), [], []
    for si, sec in enumerate(spec["sections"]):
        is_unit = sec["qtype"] == "comprehension"  # these sections are made of whole paragraphs
        taken = chosen_units if is_unit else chosen
        noun = "paragraphs" if is_unit else "questions"
        n = counts.get(str(si), counts.get(si, sec["count"]))
        n = int(n) if str(n).strip() != "" else sec["count"]
        if n < 0:
            raise EngineError("Question counts cannot be negative.")
        sec["expected_units"] = n  # the requested count, including explicit zeroes, not the template default
        if n == 0:
            continue
        rows_by_topic = {}
        for t in topic_ids:
            if is_unit:
                rows = [{"id": pid, "difficulty": d, "status": st, "material": m}
                        for pid, d, st, m in _unit_pool(conn, ws_id, t, keys.get(t), lib_mask, batch_ids, error_bank_only)]
            else:
                rows = _single_pool(conn, ws_id, t, sec["qtype"], ("fresh", "used"), keys.get(t), lib_mask, batch_ids,
                                    ex_levels, error_bank_only, LEVEL_DIFFICULTY.get(exam))
            rows_by_topic[t] = rows

        def pools_for(material=None, besides=()):
            """{topic: (fresh, used)} not yet taken, of one material (None: any material but those in besides)."""
            out = {}
            skip = {m.lower() for m in besides}
            for t, rows in rows_by_topic.items():
                rows = [r for r in rows if r["id"] not in taken and (r["material"].lower() == material.lower() if material
                                                                      else r["material"].lower() not in skip)]
                out[t] = ([(r["id"], r["difficulty"]) for r in rows if r["status"] == "fresh"],
                          [(r["id"], r["difficulty"]) for r in rows if r["status"] == "used"])
            return out

        capacity = {t: len(f) + len(u) for t, (f, u) in pools_for().items()}
        got = min(n, len({x for f, u in pools_for().values() for x, _ in f + u}))
        if got < n:
            notes.append(f"{sec['name']}: only {got} of {n} {noun} were available for the selected topics.")
        want, exact = _section_want(levels, si, got, mix)
        target = dict(want)
        section_items, picked_levels = [], []

        def take_part(k, pools):
            """Pick k across the topics by priority, fresh first, steering towards the difficulty mix."""
            capacity = {t: len(f) + len(u) for t, (f, u) in pools.items()}
            alloc = allocate(k, topic_ids, capacity, rng, weights)
            order = list(topic_ids)
            rng.shuffle(order)
            done = 0
            for t in order:
                k_t = alloc[t]
                if not k_t:
                    continue
                fresh, used = pools[t]  # a question with several topics may sit in more than one pool
                fresh = [x for x in fresh if x[0] not in taken]
                used = [x for x in used if x[0] not in taken]
                mix_weights = lambda: {lvl: max(want[lvl], 0) + 0.001 * mix.get(lvl, 0) for lvl in (1, 2, 3)}  # noqa: E731
                part_cur = pick_with_mix(fresh, k_t, mix_weights(), rng)
                part = [(qid, lvl, "cur") for qid, lvl in part_cur]
                if k_t - len(part_cur):
                    part += [(qid, lvl, "next") for qid, lvl in pick_with_mix(used, k_t - len(part_cur), mix_weights(), rng)]
                for qid, lvl, when in part:
                    want[lvl] -= 1
                    section_items.append((qid, t, when))
                    picked_levels.append(lvl)
                    taken.add(qid)
                    done += 1
            return done

        if quotas:  # the maker's split by material: this section takes its share of what is still wanted
            left = {m: q for m, q in quotas.items() if q > 0}
            share = largest_remainder(min(got, sum(left.values())), left) if left else {}
            for m, k in share.items():
                if k:
                    done = take_part(k, pools_for(m))
                    quotas[m] -= done
        if len(section_items) < got and quotas:  # the rest of the paper: other material first, so the counts stay as asked
            take_part(got - len(section_items), pools_for(besides=quotas))
        if len(section_items) < got:
            take_part(got - len(section_items), pools_for())
        if exact and sum(target.values()) == got:
            actual = {1: 0, 2: 0, 3: 0}
            for lvl in picked_levels:
                actual[lvl] += 1
            short = [LEVEL_NAMES[lvl] for lvl in (1, 2, 3) if actual[lvl] < target[lvl]]
            if short:
                notes.append(f"{sec['name']}: some selected topics had no {' or '.join(short)} question left, "
                             "so nearby difficulties filled the paper.")
        rng.shuffle(section_items)
        if is_unit:  # a paragraph brings all of its questions, in order
            section_items = [(qid, t, part) for pid, t, part in section_items for qid in _unit_refs(conn, pid)]
        for pos, (qid, t, part) in enumerate(section_items):
            placed.append((si, pos, qid, t, part))
    if quotas and any(v > 0 for v in quotas.values()):
        short = ", ".join(f"{m} ({v} short)" for m, v in quotas.items() if v > 0)
        notes.append(f"Not enough questions from {short} for the selected topics, so other material filled the paper.")
    if not placed:
        if error_bank_only:
            raise EngineError("The error bank has no questions for these topics yet.")
        raise EngineError("No questions could be selected. Add questions to the bank or choose other topics.")

    cur = conn.execute(
        "INSERT INTO papers (workspace_id, title, template_id, spec, topic_ids, seed, notes, use_library, exam_section_id, "
        "created_by) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (ws_id, title.strip() or "Untitled paper", tpl["id"], json.dumps(spec), json.dumps(topic_ids), seed,
         json.dumps(notes), 1 if lib_mask else 0, int(exam_section_id) if exam_section_id else None, created_by))
    paper_id = cur.lastrowid
    conn.executemany("INSERT INTO paper_batches (paper_id, batch_id) VALUES (?, ?)", [(paper_id, b) for b in batch_ids])
    conn.executemany(
        "INSERT INTO paper_items (paper_id, section_idx, pos, question_id, lib_qid, source_kind, topic_id, part) "
        "VALUES (?,?,?,?,?,?,?,?)",
        [(paper_id, si, pos) + _item_values(ref) + (t, part) for si, pos, ref, t, part in placed])
    return paper_id


# ----------------------------------------------------------------------------------------------
# Replace one question in a draft
# ----------------------------------------------------------------------------------------------

def _paper_lib_mask(conn, paper, library_exams):
    """Replacements come from the library only for a paper that used it, and only for the exams the institute
    has now."""
    return _library_mask(conn, library_exams) if paper["use_library"] else 0


def _replaced_refs(conn, paper_id):
    return [r["old_qid"] if r["old_kind"] == "own" else -r["old_qid"] for r in conn.execute(
        "SELECT old_qid, old_kind FROM paper_replacements WHERE paper_id = ?", (paper_id,))]


def _log_replacement(conn, paper_id, topic_id, old_ref, new_ref):
    conn.execute("INSERT INTO paper_replacements (paper_id, topic_id, old_qid, new_qid, old_kind, new_kind) VALUES (?,?,?,?,?,?)",
                 (paper_id, topic_id, abs(old_ref), abs(new_ref), "own" if old_ref > 0 else "library",
                  "own" if new_ref > 0 else "library"))


def _replacement_pool(conn, paper, item, old, ref, lib_mask):
    """Every question that may replace a single question, best first: the old question's topic before the paper's
    other topics, fresh before earlier-replaced, the old level before others. [(ref, topic, tier, level)]."""
    paper_id = paper["id"]
    in_paper = [_item_ref(r) for r in conn.execute("SELECT * FROM paper_items WHERE paper_id = ?", (paper_id,))]
    banned = set(in_paper) | set(_replaced_refs(conn, paper_id)) | {ref}
    old_topic = old["topic_id"] or item["topic_id"]
    topics = [old_topic] + [t for t in json.loads(paper["topic_ids"]) if t != old_topic]
    keys = _topic_keys(conn, topics) if lib_mask else {}
    out, seen = [], set()
    for topic in topics:
        rows = [r for r in _single_pool(conn, paper["workspace_id"], topic, old["qtype"], ("fresh", "set_aside"),
                                        keys.get(topic), lib_mask, paper_batches(conn, paper_id)) if r["id"] not in banned]
        for tier in ("fresh", "set_aside"):
            for same in (True, False):
                for r in rows:
                    if r["status"] == tier and (r["difficulty"] == old["difficulty"]) == same and r["id"] not in seen:
                        seen.add(r["id"])
                        out.append((r["id"], topic, tier, r["difficulty"]))
    return out


def replace_candidates(conn, paper_id, item_id, library_exams=None, limit=5):
    """A few questions the reviewer or paper maker can pick from to replace one single question (not a paragraph)."""
    paper = conn.execute("SELECT * FROM papers WHERE id = ?", (paper_id,)).fetchone()
    if not paper or paper["status"] != "draft":
        raise EngineError("Only a draft paper can be changed.")
    item = conn.execute("SELECT * FROM paper_items WHERE id = ? AND paper_id = ?", (item_id, paper_id)).fetchone()
    if not item:
        raise EngineError("That question is not in this paper.")
    ref = _item_ref(item)
    old = _ref_row(conn, ref)
    if not old:
        raise EngineError("That question is no longer available, so it cannot be replaced.")
    if old["passage"]:
        return {"paragraph": True, "candidates": []}
    old_topic = old["topic_id"] or item["topic_id"]
    pool = _replacement_pool(conn, paper, item, old, ref, _paper_lib_mask(conn, paper, library_exams))
    # a stable mix: the same list each time the reviewer opens it, until something is replaced
    n_done = conn.execute("SELECT COUNT(*) FROM paper_replacements WHERE paper_id = ?", (paper_id,)).fetchone()[0]
    rng = random.Random(paper["seed"] * 1_000_003 + item_id * 101 + n_done)
    best = [c for c in pool if c[1] == pool[0][1] and c[2] == pool[0][2]] if pool else []
    rng.shuffle(best)
    picked = (best + [c for c in pool if c not in best])[:limit]
    topic_names = {r[0]: r[1] for r in conn.execute("SELECT id, name FROM topics")}
    return {"paragraph": False, "candidates": [dict(question_preview(conn, c[0]), ref=c[0], topic=topic_names.get(c[1], ""),
                                                    topic_changed=c[1] != old_topic, used_before=c[2] == "set_aside", difficulty=c[3])
                                               for c in picked]}


def question_preview(conn, ref):
    """What a reviewer needs to judge a question: text, options, picture, answer."""
    if ref > 0:
        r = conn.execute("SELECT * FROM questions WHERE id = ?", (ref,)).fetchone()
        fig = f"/api/figures/{r['figure_id']}" if r["figure_id"] else None
        source = r["source_ref"] if r["source"] == "pyq" else ""
    else:
        r = library.question(conn, -ref)
        fig = f"/api/library/figures/q{-ref}" if r["figure"] else None
        source = r["source_ref"] or "PYQ library"
    left, right = matrix_parts(r["extra"])
    return {"qtype": r["qtype"], "text": r["text"], "options": [r["opt_a"], r["opt_b"], r["opt_c"], r["opt_d"]],
            "left": left, "right": right, "assertion": ar_parts(r["extra"])[0], "reason": ar_parts(r["extra"])[1],
            "figure_url": fig, "answer": r["answer"], "source_ref": source, "library": ref < 0}


def replace_item(conn, paper_id, item_id, library_exams=None, choose=None):
    """choose: the reference (bank id, or minus a library id) the person picked from replace_candidates; None picks
    one at random as before."""
    paper = conn.execute("SELECT * FROM papers WHERE id = ?", (paper_id,)).fetchone()
    if not paper or paper["status"] != "draft":
        raise EngineError("Only a draft paper can be changed.")
    item = conn.execute("SELECT * FROM paper_items WHERE id = ? AND paper_id = ?", (item_id, paper_id)).fetchone()
    if not item:
        raise EngineError("That question is not in this paper.")
    ref = _item_ref(item)
    old = _ref_row(conn, ref)
    if not old:
        raise EngineError("That question is no longer available, so it cannot be replaced.")
    old_topic = old["topic_id"] or item["topic_id"]
    lib_mask = _paper_lib_mask(conn, paper, library_exams)
    if old["passage"]:
        return _replace_passage(conn, paper, item, old["passage"], old_topic, lib_mask)
    if choose is not None:
        match = [c for c in _replacement_pool(conn, paper, item, old, ref, lib_mask) if c[0] == int(choose)]
        if not match:
            raise EngineError("That question can no longer go into this paper. Open the list again.")
        new_ref, new_topic = match[0][0], match[0][1]
        _set_status(conn, paper_batches(conn, paper_id), [ref], "set_aside")
        conn.execute("UPDATE paper_items SET question_id=?, lib_qid=?, source_kind=?, topic_id=?, part='cur', note='' WHERE id=?",
                     _item_values(new_ref) + (new_topic, item_id))
        _log_replacement(conn, paper_id, old_topic, ref, new_ref)
        return {"new_question_id": new_ref if new_ref > 0 else None, "new_library_id": -new_ref if new_ref < 0 else None,
                "topic_changed": new_topic != old_topic}
    in_paper = [_item_ref(r) for r in conn.execute("SELECT * FROM paper_items WHERE paper_id = ?", (paper_id,))]
    banned = set(in_paper) | set(_replaced_refs(conn, paper_id)) | {ref}
    topics = [old_topic] + [t for t in json.loads(paper["topic_ids"]) if t != old_topic]
    keys = _topic_keys(conn, topics) if lib_mask else {}
    n_done = conn.execute("SELECT COUNT(*) FROM paper_replacements WHERE paper_id = ?", (paper_id,)).fetchone()[0]
    rng = random.Random(paper["seed"] * 1_000_003 + item_id * 101 + n_done)

    new_row, topic_changed = None, False
    for step, topic in enumerate(topics):
        rows = [r for r in _single_pool(conn, paper["workspace_id"], topic, old["qtype"], ("fresh", "set_aside"),
                                        keys.get(topic), lib_mask, paper_batches(conn, paper_id)) if r["id"] not in banned]
        for tier in ("fresh", "set_aside"):  # fresh questions first, earlier-replaced ones second
            pool = [(r["id"], r["difficulty"]) for r in rows if r["status"] == tier]
            if pool:
                weights = {lvl: (1.0 if lvl == old["difficulty"] else 0.0) for lvl in (1, 2, 3)}
                new_row = pick_with_mix(pool, 1, weights, rng)[0]
                topic_changed = step > 0
                break
        if new_row:
            new_topic = topic
            break
    if not new_row:
        raise EngineError("No replacement is available: every other question of this type is used up or already in the paper.")

    new_ref = new_row[0]
    _set_status(conn, paper_batches(conn, paper_id), [ref], "set_aside")
    conn.execute("UPDATE paper_items SET question_id=?, lib_qid=?, source_kind=?, topic_id=?, part='cur', note='' WHERE id=?",
                 _item_values(new_ref) + (new_topic, item_id))
    _log_replacement(conn, paper_id, old_topic, ref, new_ref)
    return {"new_question_id": new_ref if new_ref > 0 else None, "new_library_id": -new_ref if new_ref < 0 else None,
            "topic_changed": topic_changed}


def _replace_passage(conn, paper, item, pref, old_topic, lib_mask):
    """Swap a whole paragraph (with all its questions) for another one. Same rules as a single question:
    fresh paragraphs first, then earlier-replaced ones, never used-up ones, never one rejected in this paper."""
    paper_id = paper["id"]
    items = conn.execute("SELECT * FROM paper_items WHERE paper_id = ?", (paper_id,)).fetchall()
    passage_of = {}
    for r in items:
        row = _ref_row(conn, _item_ref(r))
        passage_of[r["id"]] = row["passage"] if row else None
    in_paper = {p for p in passage_of.values() if p}
    rejected = set()
    for old_ref in _replaced_refs(conn, paper_id):
        row = _ref_row(conn, old_ref)
        if row and row["passage"]:
            rejected.add(row["passage"])
    banned = in_paper | rejected | {pref}
    n_done = conn.execute("SELECT COUNT(*) FROM paper_replacements WHERE paper_id = ?", (paper_id,)).fetchone()[0]
    rng = random.Random(paper["seed"] * 1_000_003 + item["id"] * 101 + n_done)
    members = _unit_refs(conn, pref)
    levels = [(_ref_row(conn, m) or {"difficulty": 2})["difficulty"] for m in members] or [2]
    old_level = max(1, min(3, int(round(sum(levels) / len(levels)))))
    topics = [old_topic] + [t for t in json.loads(paper["topic_ids"]) if t != old_topic]
    keys = _topic_keys(conn, topics) if lib_mask else {}
    new_pid, new_topic, changed = None, old_topic, False
    for step, topic in enumerate(topics):
        units = [u for u in _unit_pool(conn, paper["workspace_id"], topic, keys.get(topic), lib_mask,
                                       paper_batches(conn, paper_id)) if u[0] not in banned]
        for tier in ("fresh", "set_aside"):
            pool = [(p, d) for p, d, st, *_ in units if st == tier]
            if pool:
                weights = {lvl: (1.0 if lvl == old_level else 0.0) for lvl in (1, 2, 3)}
                new_pid, new_topic, changed = pick_with_mix(pool, 1, weights, rng)[0][0], topic, step > 0
                break
        if new_pid:
            break
    if not new_pid:
        raise EngineError("No replacement paragraph is available: every other paragraph is used up or already in the paper.")
    old_rows = sorted((r for r in items if r["section_idx"] == item["section_idx"] and passage_of[r["id"]] == pref),
                      key=lambda r: (r["pos"], r["id"]))
    new_refs = _unit_refs(conn, new_pid)
    first_pos = old_rows[0]["pos"]
    _set_status(conn, paper_batches(conn, paper_id), members, "set_aside")
    conn.execute("DELETE FROM paper_items WHERE id IN (%s)" % ",".join("?" * len(old_rows)), [r["id"] for r in old_rows])
    for ref in new_refs:
        conn.execute("INSERT INTO paper_items (paper_id, section_idx, pos, question_id, lib_qid, source_kind, topic_id, part) "
                     "VALUES (?,?,?,?,?,?,?,'cur')", (paper_id, item["section_idx"], first_pos) + _item_values(ref) + (new_topic,))
    for pos, (row_id,) in enumerate(conn.execute(  # renumber the section so positions stay 0, 1, 2 ...
            "SELECT id FROM paper_items WHERE paper_id = ? AND section_idx = ? ORDER BY pos, id",
            (paper_id, item["section_idx"])).fetchall()):
        conn.execute("UPDATE paper_items SET pos = ? WHERE id = ?", (pos, row_id))
    _log_replacement(conn, paper_id, old_topic, _item_ref(old_rows[0]), new_refs[0])
    return {"new_question_id": new_refs[0] if new_refs[0] > 0 else None,
            "new_library_id": -new_refs[0] if new_refs[0] < 0 else None, "topic_changed": changed}


# ----------------------------------------------------------------------------------------------
# Finalize / discard
# ----------------------------------------------------------------------------------------------

def paper_readiness_issues(sections):
    """Validate requested section counts and objective answer keys before approval."""
    issues, number, unkeyed = [], 0, []
    for section in sections:
        rows = section["items"]
        paragraphs = section["qtype"] == "comprehension"
        actual = len({r["passage_id"] for r in rows if r["passage_id"] is not None}) if paragraphs else len(rows)
        # Older drafts only stored the resolved template count. Recreate older custom-count drafts if needed.
        expected = section.get("expected_units", section.get("count"))
        if expected is not None and actual != expected:
            unit = "paragraphs" if paragraphs else "questions"
            issues.append(f"{section['name']}: {actual} of {expected} {unit}. "
                          "Check the question bank and make a new draft.")
        for row in rows:
            number += 1
            if row["qtype"] != "subjective" and not str(row.get("answer") or "").strip():
                unkeyed.append(str(number))
    if unkeyed:
        numbers = ", ".join(unkeyed[:15]) + (" and others" if len(unkeyed) > 15 else "")
        issues.append(f"Missing answer keys for questions {numbers}. Add the keys or replace those questions.")
    return issues


def finalize_paper(conn, paper_id):
    paper = conn.execute("SELECT * FROM papers WHERE id = ?", (paper_id,)).fetchone()
    if not paper or paper["status"] != "draft":
        raise EngineError("Only a draft paper can be finalized.")
    import exams  # late import: exams builds on this module
    exams.check_submit(conn, paper)
    detail = paper_detail(conn, paper_id)
    if detail["finalization_issues"]:
        raise EngineError("Cannot finalize this paper. " + " ".join(detail["finalization_issues"]))
    ws_id = paper["workspace_id"]
    ws = workspace_row(conn, ws_id)
    batch_ids = paper_batches(conn, paper_id)
    items = conn.execute("SELECT * FROM paper_items WHERE paper_id = ?", (paper_id,)).fetchall()
    groups = {}
    for it in items:  # paragraph questions run their own cycle, apart from single questions of the same type
        ref = _item_ref(it)
        row = _ref_row(conn, ref)
        if not row:
            raise EngineError("A PYQ library question in this paper is not available right now. Try again later.")
        groups.setdefault((it["topic_id"], "paragraph" if row["passage"] else row["qtype"]), []).append(ref)
    keys = _topic_keys(conn, list({t for t, _ in groups}))
    in_paper = set()
    for (topic, qtype), refs in groups.items():
        if any(it["part"] == "next" for it in items if it["topic_id"] == topic and _item_ref(it) in refs):
            # the cycle for this topic and type ran out: everything becomes fresh again (bank and library),
            # except the questions of this very paper
            if qtype == "paragraph":
                members = "SELECT id FROM questions WHERE workspace_id = ? AND topic_id = ? AND passage_id IS NOT NULL"
                args = (ws_id, topic)
            else:
                members = (f"SELECT q.id FROM questions q WHERE q.workspace_id = ? AND {in_topic_sql('q')} AND q.qtype = ? "
                           "AND q.passage_id IS NULL")
                args = (ws_id, topic, topic, qtype)
            for b in batch_ids:
                conn.execute(f"UPDATE question_usage SET status = 'fresh' WHERE batch_id = ? AND status = 'used' "
                             f"AND question_id IN ({members})", (b,) + args)
            if keys.get(topic):
                library.reset_cycle(conn, batch_ids, keys[topic], qtype)
        _set_status(conn, batch_ids, refs, "used", count_use=True)
        in_paper.update(refs)

    # return rule for set-aside questions (bank and library alike)
    paper_topics = set(json.loads(paper["topic_ids"]))
    replaced_topics = {r["topic_id"] for r in conn.execute(
        "SELECT topic_id FROM paper_replacements WHERE paper_id = ?", (paper_id,))}
    marks = ",".join("?" * len(batch_ids))
    aside = [(u["batch_id"], u["question_id"], u["topic_id"], u["aside_count"]) for u in conn.execute(
        f"SELECT u.batch_id, u.question_id, q.topic_id, u.aside_count FROM question_usage u JOIN questions q ON q.id = u.question_id "
        f"WHERE q.workspace_id = ? AND u.status = 'set_aside' AND u.batch_id IN ({marks})", [ws_id] + batch_ids)]
    if library.attached(conn):
        topic_of = {r["master_key"]: r["id"] for r in conn.execute(
            "SELECT id, master_key FROM topics WHERE subject_id = ? AND master_key IS NOT NULL", (ws["subject_id"],))}
        for r in conn.execute("SELECT u.batch_id, u.lib_qid, u.aside_count, q.topic_key FROM library_usage u "
                              f"JOIN lib.questions q ON q.id = u.lib_qid WHERE u.status = 'set_aside' AND u.batch_id IN ({marks})",
                              batch_ids):
            if topic_of.get(r["topic_key"]):
                aside.append((r["batch_id"], -r["lib_qid"], topic_of[r["topic_key"]], r["aside_count"]))
    for batch, ref, topic, aside_count in aside:
        if ref in in_paper or topic not in paper_topics:
            continue
        count = 0 if topic in replaced_topics else aside_count + 1
        if count >= ASIDE_PAPERS:
            _set_status(conn, [batch], [ref], "fresh")
        elif ref > 0:
            conn.execute("UPDATE question_usage SET aside_count=? WHERE batch_id=? AND question_id=?", (count, batch, ref))
        else:
            conn.execute("UPDATE library_usage SET aside_count=? WHERE batch_id=? AND lib_qid=?", (count, batch, -ref))
    _freeze_paper(conn, detail)
    conn.execute("UPDATE papers SET status='final', finalized_at=? WHERE id=?", (time.time(), paper_id))
    exams.submit(conn, paper)  # a paper made for an exam section is submitted to the admin by finalizing it


def discard_paper(conn, paper_id):
    paper = conn.execute("SELECT status FROM papers WHERE id = ?", (paper_id,)).fetchone()
    if not paper:
        raise EngineError("Paper not found.")
    if paper["status"] != "draft":
        raise EngineError("A finalized paper is kept in the history and cannot be deleted.")
    conn.execute("DELETE FROM papers WHERE id = ?", (paper_id,))


# ----------------------------------------------------------------------------------------------
# Read a paper with its questions
# ----------------------------------------------------------------------------------------------

MISSING_LIBRARY_TEXT = "(This PYQ library question is not available right now.)"
HIDDEN_LIBRARY_TEXT = "(PYQ library question: hidden while the institute's licence is not active.)"


def _paper_exam(conn, section_id):
    """The exam a paper is made for: {section_id, exam_id, name, exam_date, submitted} or None."""
    if not section_id:
        return None
    r = conn.execute("SELECT s.id, s.exam_id, s.paper_id, e.name, e.exam_date, e.duration, e.test_type, e.first_page_id "
                     "FROM exam_sections s JOIN exams e ON e.id = s.exam_id WHERE s.id = ?", (section_id,)).fetchone()
    return {"section_id": r["id"], "exam_id": r["exam_id"], "name": r["name"], "exam_date": r["exam_date"], "duration": r["duration"],
            "test_type": r["test_type"], "first_page_id": r["first_page_id"], "submitted_paper": r["paper_id"]} if r else None


def _freeze_paper(conn, detail):
    """Keep an approved copy of bank content; PYQ lives in the immutable, licence-checked library."""
    own, passages, figure_ids = {}, {}, set()
    inline = re.compile(r"\[\[fig:(\d+)(?:\|\d{1,3})?\]\]")

    def keep_figure(url):
        match = re.fullmatch(r"/api/figures/(\d+)", url or "")
        if match:
            figure_ids.add(int(match[1]))

    def keep_inline(values):
        for value in values:
            if isinstance(value, str):
                figure_ids.update(int(fid) for fid in inline.findall(value))

    for section in detail["sections"]:
        for item in section["items"]:
            if item["source_kind"] != "own":
                continue
            own[str(item["item_id"])] = item
            keep_figure(item["figure_url"])
            keep_figure(item["solution_figure_url"])
            keep_inline([item["text"], item["solution"], item["assertion"], item["reason"],
                         *item["options"], *item["left"], *item["right"]])
            pid = str(item["passage_id"])
            if pid not in passages and pid in section.get("passages", {}):
                passage = passages[pid] = section["passages"][pid]
                keep_figure(passage["figure_url"])
                keep_inline([passage["text"]])
    data = json.dumps({"items": own, "passages": passages, "topics": detail["topics"]}, ensure_ascii=False)
    inserted = conn.execute("INSERT OR IGNORE INTO paper_snapshots (paper_id, data) VALUES (?, ?)",
                            (detail["id"], data))
    if inserted.rowcount:
        conn.executemany("INSERT INTO paper_snapshot_figures (paper_id, figure_id) "
                         "SELECT ?, id FROM figures WHERE id = ? AND workspace_id = ?",
                         ((detail["id"], fid, detail["workspace_id"]) for fid in sorted(figure_ids)))


def backfill_paper_snapshots(conn):
    """Preserve the currently visible version of old finals; earlier bank edits cannot be recovered."""
    ids = conn.execute("SELECT p.id FROM papers p LEFT JOIN paper_snapshots f ON f.paper_id = p.id "
                       "WHERE p.status = 'final' AND f.paper_id IS NULL").fetchall()
    for (paper_id,) in ids:
        _freeze_paper(conn, paper_detail(conn, paper_id, library_visible=False))


def paper_detail(conn, paper_id, library_visible=True):
    """A paper with its questions. library_visible False (the licence is read-only or locked) hides every PYQ
    library question, its figures, answer and solution behind a placeholder: library content is only lent while
    the licence is active."""
    paper = conn.execute(
        """SELECT p.*, w.teacher_id, w.exam AS bank_exam, s.name AS subject_name
           FROM papers p JOIN workspaces w ON w.id = p.workspace_id
           JOIN subjects s ON s.id = w.subject_id WHERE p.id = ?""",
        (paper_id,)).fetchone()
    if not paper:
        raise EngineError("Paper not found.")
    batches = [r[0] for r in conn.execute("SELECT b.name FROM paper_batches pb JOIN batches b ON b.id = pb.batch_id "
                                          "WHERE pb.paper_id = ? ORDER BY b.name", (paper_id,))]
    spec = json.loads(paper["spec"])
    stored = conn.execute("SELECT data FROM paper_snapshots WHERE paper_id = ?", (paper_id,)).fetchone()
    snapshot = json.loads(stored["data"]) if stored else None
    frozen_items = snapshot["items"] if snapshot else {}
    items = conn.execute("SELECT i.*, COALESCE(t.name, '') AS item_topic FROM paper_items i "
                         "LEFT JOIN topics t ON t.id = i.topic_id "
                         "WHERE i.paper_id = ? ORDER BY i.section_idx, i.pos", (paper_id,)).fetchall()
    sections = [dict(sec, items=[]) for sec in spec["sections"]]
    passages = {}
    for it in items:
        saved = frozen_items.get(str(it["id"]))
        if saved is not None:
            sections[it["section_idx"]]["items"].append(saved)
            passage = snapshot["passages"].get(str(saved["passage_id"]))
            if passage is not None:
                passages[saved["passage_id"]] = passage
            continue
        if it["source_kind"] == "own":
            r = conn.execute("SELECT q.*, t.name AS topic FROM questions q JOIN topics t ON t.id = q.topic_id WHERE q.id = ?",
                             (it["question_id"],)).fetchone()
            pref = r["passage_id"]
            if pref and pref not in passages:
                p = conn.execute("SELECT text, figure_id FROM passages WHERE id = ?", (pref,)).fetchone()
                passages[pref] = {"text": p["text"], "figure_id": p["figure_id"],
                                  "figure_url": f"/api/figures/{p['figure_id']}" if p["figure_id"] else None}
            figure_url = f"/api/figures/{r['figure_id']}" if r["figure_id"] else None
            fig_row = conn.execute("SELECT scale, whole FROM figures WHERE id = ?", (r["figure_id"],)).fetchone() \
                if r["figure_id"] else None
            figure_scale = fig_row["scale"] if fig_row else 0
            figure_whole = bool(fig_row["whole"]) if fig_row else False
            solution_figure_url = f"/api/figures/{r['solution_figure_id']}" if r["solution_figure_id"] else None
            source_ref = r["source_ref"] if r["source"] == "pyq" else ""
            topic, qid, solution_ai = r["topic"], r["id"], bool(r["solution_ai"])
        else:
            r = library.question(conn, it["lib_qid"]) if library_visible else None
            if r is None:  # hidden (licence) or the library file is missing: a placeholder rather than a failure
                r = {"qtype": "numerical", "difficulty": 2, "figure": "", "opt_a": "", "opt_b": "",
                     "text": MISSING_LIBRARY_TEXT if library_visible else HIDDEN_LIBRARY_TEXT,
                     "opt_c": "", "opt_d": "", "extra": "", "passage_id": None, "answer": "", "solution": "", "source_ref": ""}
            pref = -r["passage_id"] if r["passage_id"] else None
            if pref and pref not in passages:
                p = conn.execute("SELECT text, figure FROM lib.passages WHERE id = ?", (-pref,)).fetchone()
                passages[pref] = {"text": p["text"], "figure_id": None,
                                  "figure_url": f"/api/library/figures/p{-pref}" if p["figure"] else None}
            figure_url = f"/api/library/figures/q{it['lib_qid']}" if r["figure"] else None
            solution_figure_url = f"/api/library/figures/s{it['lib_qid']}" if library.col(r, "solution_figure") else None
            source_ref, shift = r["source_ref"] or "PYQ library", library.col(r, "shift")
            if shift and shift.lower() not in source_ref.lower():
                source_ref += ", " + shift
            topic, qid, solution_ai = it["item_topic"], None, False
            figure_scale = 0
            figure_whole = bool(figure_url) and library.col(r, "figure_whole", 0) in (1, "1", True)
        left, right = matrix_parts(r["extra"])
        sections[it["section_idx"]]["items"].append({
            "item_id": it["id"], "question_id": qid, "lib_qid": it["lib_qid"], "source_kind": it["source_kind"],
            "source_ref": source_ref, "topic": topic, "qtype": r["qtype"],
            "difficulty": r["difficulty"], "text": r["text"], "figure_id": r["figure_id"] if it["source_kind"] == "own" else None,
            "figure_url": figure_url, "figure_scale": figure_scale, "figure_whole": figure_whole, "options": [r["opt_a"], r["opt_b"], r["opt_c"], r["opt_d"]],
            "left": left, "right": right, "passage_id": pref,
            "assertion": ar_parts(r["extra"])[0], "reason": ar_parts(r["extra"])[1], "marks": extra_value(r["extra"], "marks"),
            "answer": r["answer"], "solution": r["solution"], "solution_figure_url": solution_figure_url,
            "solution_ai": solution_ai, "part": it["part"], "note": it["note"] if "note" in it.keys() else "",
            # a question with no answer in a paper: shown as needing attention (a descriptive one may have none)
            "needs_answer": not (r["answer"] or "").strip() and r["qtype"] != "subjective"
                            and (it["source_kind"] == "own" or library_visible)})
    for sec in sections:
        ids = {i["passage_id"] for i in sec["items"] if i["passage_id"]}
        if ids:
            sec["passages"] = {str(pid): passages[pid] for pid in ids}
    total = sum(patterns.section_marks(sec, len(sec["items"])) for sec in sections)
    n_replaced = conn.execute("SELECT COUNT(*) FROM paper_replacements WHERE paper_id = ?", (paper_id,)).fetchone()[0]
    topics = [r["name"] for r in conn.execute(
        "SELECT name FROM topics WHERE id IN (%s) ORDER BY name" % ",".join("?" * len(json.loads(paper["topic_ids"]))),
        json.loads(paper["topic_ids"]))]
    if snapshot is not None:
        topics = snapshot["topics"]
    return {"id": paper["id"], "workspace_id": paper["workspace_id"], "teacher_id": paper["teacher_id"],
            "created_by": paper["created_by"], "review_state": paper["review_state"], "review_note": paper["review_note"],
            "title": paper["title"], "status": paper["status"], "seed": paper["seed"], "exam_domain": paper["bank_exam"],
            "subject": paper["subject_name"], "batch": ", ".join(batches), "batches": batches, "topics": topics,
            "sections": sections, "total_marks": total, "notes": json.loads(paper["notes"]),
            "finalization_issues": paper_readiness_issues(sections) if paper["status"] == "draft" else [],
            "exam": _paper_exam(conn, paper["exam_section_id"]),
            "use_library": bool(paper["use_library"]), "library_items": sum(1 for it in items if it["source_kind"] == "library"),
            "library_hidden": not library_visible and any(it["source_kind"] == "library" for it in items),
            "replacements": n_replaced, "created_at": paper["created_at"], "finalized_at": paper["finalized_at"]}


# ----------------------------------------------------------------------------------------------
# Sorting questions into topics (the Unsorted list, and old custom topics)
# ----------------------------------------------------------------------------------------------

def _units(conn, ws_id, qids):
    """Group question ids into units: a single question, or a whole paragraph (which moves as one)."""
    units, seen = [], set()
    for qid in qids:
        row = conn.execute("SELECT id, passage_id FROM questions WHERE id = ? AND workspace_id = ?", (int(qid), ws_id)).fetchone()
        if not row or row["id"] in seen:
            continue
        if row["passage_id"]:
            members = [r["id"] for r in conn.execute("SELECT id FROM questions WHERE passage_id = ? ORDER BY passage_pos", (row["passage_id"],))]
            seen.update(members)
            units.append({"passage_id": row["passage_id"], "ids": members})
        else:
            seen.add(row["id"])
            units.append({"passage_id": None, "ids": [row["id"]]})
    return units


def _unit_text(conn, unit):
    parts = []
    if unit["passage_id"]:
        parts.append(conn.execute("SELECT text FROM passages WHERE id = ?", (unit["passage_id"],)).fetchone()[0])
    for qid in unit["ids"]:
        r = conn.execute("SELECT text, opt_a, opt_b, opt_c, opt_d, extra FROM questions WHERE id = ?", (qid,)).fetchone()
        parts += [r["text"], r["opt_a"], r["opt_b"], r["opt_c"], r["opt_d"], " ".join(sum(matrix_parts(r["extra"]), []))]
    return " ".join(p for p in parts if p)


def _move(conn, unit, topic_id, how=0, confidence=None):
    marks = ",".join("?" * len(unit["ids"]))
    conn.execute(f"UPDATE questions SET topic_id = ?, topic_auto = ?, topic_confidence = ? WHERE id IN ({marks})",
                 [topic_id, how, confidence] + unit["ids"])
    if unit["passage_id"]:
        conn.execute("UPDATE passages SET topic_id = ? WHERE id = ?", (topic_id, unit["passage_id"]))


def set_topic(conn, ws_id, qids, topic_id):
    """The teacher puts questions (paragraphs move whole) into a topic. Returns how many questions moved."""
    ws = workspace_row(conn, ws_id)
    topic_id = _check_topic(conn, ws, topic_id)
    moved = 0
    for unit in _units(conn, ws_id, qids):
        _move(conn, unit, topic_id)
        moved += len(unit["ids"])
    return moved


def topic_suggestions(conn, ws_id, qids):
    """Up to three likely topics for each question (keywords only, so it is instant). {qid: [topic ids]}"""
    ws = workspace_row(conn, ws_id)
    out = {}
    for unit in _units(conn, ws_id, qids):
        tag = syllabus.tag_questions(conn, ws["subject_id"], [_unit_text(conn, unit)], use_ai=False)[0]
        ids = ([tag["topic_id"]] if tag["how"] != "unsorted" else []) + tag["suggestions"]
        ids = list(dict.fromkeys(ids))[:3]
        for qid in unit["ids"]:
            out[qid] = ids
    return out


def auto_sort(conn, ws_id, topic_id=None, use_ai=True, limit=60):
    """Re-run topic matching on the Unsorted questions (or on one custom topic's questions) and move only the
    confident ones. Returns {"checked", "moved", "left"}."""
    ws = workspace_row(conn, ws_id)
    unsorted = syllabus.unsorted_topic(conn, ws["subject_id"])
    source = unsorted if topic_id is None else int(topic_id)
    row = conn.execute("SELECT kind FROM topics WHERE id = ? AND subject_id = ?", (source, ws["subject_id"])).fetchone()
    if not row or row["kind"] == "master":
        raise EngineError("Only Unsorted and your own custom topics can be sorted automatically.")
    qids = [r["id"] for r in conn.execute("SELECT id FROM questions WHERE workspace_id = ? AND topic_id = ? ORDER BY id LIMIT ?",
                                          (ws_id, source, int(limit)))]
    units = _units(conn, ws_id, qids)
    tags = syllabus.tag_questions(conn, ws["subject_id"], [_unit_text(conn, u) for u in units], use_ai=use_ai)
    moved = 0
    for unit, tag in zip(units, tags):
        if tag["how"] != "unsorted":
            _move(conn, unit, tag["topic_id"], 1 if tag["how"] == "keywords" else 2, tag["confidence"])
            moved += len(unit["ids"])
    left = conn.execute("SELECT COUNT(*) FROM questions WHERE workspace_id = ? AND topic_id = ?", (ws_id, source)).fetchone()[0]
    return {"checked": sum(len(u["ids"]) for u in units), "moved": moved, "left": left}
