"""Paper patterns: the built-in exam patterns, presets, per-subject rules and section on/off with balancing.

A pattern's spec (stored as JSON in templates.spec) is
    {"difficulty_mix": {...}, "sections": [...],
     "exam": "JEE_ADV",            built-in patterns: the exam they belong to (custom patterns have none)
     "builtin": "jee_adv",         built-in patterns: their key; they cannot be edited or deleted
     "toggles": true,              sections can be switched off; their questions go to the sections still on
     "presets": [{"name": "2025 Paper 1", "sections": [{"on": true, "count": 4, "marks": 3, ...}, ...]}],
     "subjects": {"biology": {"sections": [{"count": 100}]}},  per subject (master syllabus key) changes
     "exams": ["JEE_MAIN"],        custom patterns: the exams they are for (one exam also sets "exam"); none = any exam
     "duration_min": 180}          the paper time exams made with the pattern take unless they set their own
Each section may carry "per_unit": the questions one unit brings (a paragraph section counts paragraphs, about two
questions each). A paper stores the resolved spec: only the sections that were on, with their marks.

JEE Advanced presets are taken from the instruction pages of the official question papers
(jeeadv.ac.in/past_qps/<year>_<paper>_English.pdf), one subject's part each; the three subjects are the same.
"""
import copy
import json

PARAGRAPH_QUESTIONS = 2  # a JEE Advanced paragraph has two questions

SINGLE = "Each question has four options. ONLY ONE of them is correct."
MULTI = "Each question has four options. ONE OR MORE of them are correct."
MULTI_PARTIAL = (MULTI + " Full marks only if all correct options are chosen; +3, +2 or +1 when only some correct "
                 "options are chosen and no wrong one.")
NUMERIC = "The answer to each question is a NUMERICAL VALUE (rounded off to two decimal places)."
INTEGER = "The answer to each question is a NON-NEGATIVE INTEGER."
MATCH = ("Each question has List-I and List-II and four options; ONLY ONE option gives the correct combination of "
         "List-I and List-II entries.")
PARA = ("Each paragraph is followed by two questions. The answer to each question is a NUMERICAL VALUE (rounded off "
        "to two decimal places).")


def _sec(name, qtype, count, marks, negative, instructions, partial=False, **extra):
    out = {"name": name, "qtype": qtype, "count": count, "marks": marks, "negative": negative,
           "partial": partial, "instructions": instructions}
    out.update(extra)
    return out


def _p(on, count=0, marks=None, negative=None, instructions=None, qtype=None):
    """One section of a preset; None keeps the pattern's value. A section whose answers are non-negative integers
    draws integer-type questions."""
    if qtype is None and instructions == INTEGER:
        qtype = "integer"
    out = {"on": on, "count": count}
    for key, value in (("marks", marks), ("negative", negative), ("instructions", instructions), ("qtype", qtype)):
        if value is not None:
            out[key] = value
    return out


OFF = {"on": False, "count": 0}

# JEE Advanced sections, in this order: single, multiple, numerical, matching list, paragraphs.
JEE_ADV_PRESETS = [
    {"name": "2025 Paper 1", "sections": [_p(True, 4), _p(True, 3), _p(True, 6, 4, 0, NUMERIC),
                                          _p(True, 3, 4, 1), OFF]},
    {"name": "2025 Paper 2", "sections": [_p(True, 4), _p(True, 4), _p(True, 8, 4, 0, NUMERIC), OFF, OFF]},
    {"name": "2024 Paper 1", "sections": [_p(True, 4), _p(True, 3), _p(True, 6, 4, 0, INTEGER),
                                          _p(True, 4, 3, 1), OFF]},
    {"name": "2024 Paper 2", "sections": [_p(True, 4), _p(True, 3), _p(True, 6, 4, 0, INTEGER), OFF,
                                          _p(True, 2, 3, 0)]},
    {"name": "2023 Paper 1", "sections": [_p(True, 4), _p(True, 3), _p(True, 6, 4, 0, INTEGER),
                                          _p(True, 4, 3, 1), OFF]},
    {"name": "2023 Paper 2", "sections": [_p(True, 4), _p(True, 3), _p(True, 6, 4, 0, INTEGER), OFF,
                                          _p(True, 2, 3, 0)]},
    {"name": "2022 Paper 1", "sections": [OFF, _p(True, 6), _p(True, 8, 3, 0, NUMERIC), _p(True, 4, 3, 1), OFF]},
    {"name": "2022 Paper 2", "sections": [_p(True, 4), _p(True, 6), _p(True, 8, 3, 1, INTEGER), OFF, OFF]},
]

BUILTIN = [
    {"key": "jee_main", "name": "JEE Main", "legacy": ["JEE Main style"], "spec": {
        "exam": "JEE_MAIN",
        "difficulty_mix": {"1": 0.3, "2": 0.5, "3": 0.2},
        "sections": [
            _sec("Section A", "mcq_single", 20, 4, 1, SINGLE),
            _sec("Section B", "numerical", 5, 4, 1, "The answer to each question is a NUMERICAL VALUE. All five are compulsory."),
        ]}},
    {"key": "jee_adv", "name": "JEE Advanced", "legacy": ["JEE Advanced style"], "spec": {
        "exam": "JEE_ADV",
        "toggles": True,
        "difficulty_mix": {"1": 0.2, "2": 0.4, "3": 0.4},
        "sections": [
            _sec("Single correct", "mcq_single", 3, 3, 1, SINGLE),
            _sec("One or more correct", "mcq_multi", 3, 4, 2, MULTI_PARTIAL, partial=True),
            _sec("Numerical value", "numerical", 5, 4, 0, NUMERIC),
            _sec("Matching list", "matrix", 2, 3, 1, MATCH),
            _sec("Paragraphs", "comprehension", 2, 3, 0, PARA, per_unit=PARAGRAPH_QUESTIONS),
        ],
        "presets": JEE_ADV_PRESETS}},
    # NEET UG since 2025: 180 compulsory questions, 45 each in Physics, Chemistry, Botany and Zoology, +4 / -1.
    {"key": "neet", "name": "NEET", "legacy": ["NEET style"], "spec": {
        "exam": "NEET",
        "difficulty_mix": {"1": 0.35, "2": 0.45, "3": 0.2},
        "sections": [_sec("Section A", "mcq_single", 45, 4, 1, SINGLE + " +4 for a correct answer, -1 for a wrong one.")]}},
    # MHT CET (standard): 50 questions each in Physics and Chemistry (1 mark), Mathematics 50 (2 marks),
    # Biology 100 (1 mark). No negative marking.
    {"key": "mht_cet", "name": "MHT CET", "legacy": [], "spec": {
        "exam": "MHT_CET",
        "difficulty_mix": {"1": 0.4, "2": 0.45, "3": 0.15},
        "sections": [_sec("Section A", "mcq_single", 50, 1, 0, SINGLE + " No negative marking.")],
        "subjects": {"mathematics": {"sections": [{"marks": 2}]}, "biology": {"sections": [{"count": 100}]}}}},
]
# Board exams (Class XII theory papers). Check them against the boards' current blueprints each year.
# CBSE (2024-25 sample papers): Physics, Chemistry and Biology 70 marks in 33 questions; Mathematics 80 marks in
# 38 questions. Case-based questions are written as one descriptive question with its sub-parts.
CBSE_AR = ("Each question has an Assertion (A) and a Reason (R). Choose the correct option.")
BOARD_CBSE = {"key": "cbse", "name": "CBSE Board", "legacy": [], "spec": {
    "exam": "CBSE",
    "difficulty_mix": {"1": 0.4, "2": 0.4, "3": 0.2},
    "sections": [
        _sec("Section A (MCQ)", "mcq_single", 12, 1, 0, SINGLE),
        _sec("Section A (Assertion and Reason)", "assertion_reason", 4, 1, 0, CBSE_AR),
        _sec("Section B", "subjective", 5, 2, 0, "Very short answer questions, 2 marks each."),
        _sec("Section C", "subjective", 7, 3, 0, "Short answer questions, 3 marks each."),
        _sec("Section D (Case-based)", "subjective", 2, 4, 0, "Case-based questions, 4 marks each."),
        _sec("Section E", "subjective", 3, 5, 0, "Long answer questions, 5 marks each."),
    ],
    "subjects": {"mathematics": {"sections": [
        {"count": 18}, {"count": 2}, {"count": 5}, {"count": 6},
        {"name": "Section D", "count": 4, "marks": 5, "instructions": "Long answer questions, 5 marks each."},
        {"name": "Section E (Case-based)", "count": 3, "marks": 4, "instructions": "Case-based questions, 4 marks each."}]}}}}
# Maharashtra State Board HSC (from 2024-25): Physics, Chemistry and Biology 70 marks, Mathematics and Statistics 80.
# Sections B, C and D print more questions than a student answers (attempt).
BOARD_HSC = {"key": "hsc", "name": "HSC Board (Maharashtra)", "legacy": [], "spec": {
    "exam": "HSC",
    "difficulty_mix": {"1": 0.4, "2": 0.4, "3": 0.2},
    "sections": [
        _sec("Section A, Q.1 (MCQ)", "mcq_single", 10, 1, 0, SINGLE),
        _sec("Section A, Q.2 (Very short answer)", "subjective", 8, 1, 0, "Answer in one sentence or a word."),
        _sec("Section B", "subjective", 12, 2, 0, "Attempt any EIGHT questions. 2 marks each.", attempt=8),
        _sec("Section C", "subjective", 12, 3, 0, "Attempt any EIGHT questions. 3 marks each.", attempt=8),
        _sec("Section D", "subjective", 5, 4, 0, "Attempt any THREE questions. 4 marks each.", attempt=3),
    ],
    "subjects": {"mathematics": {"sections": [
        {"count": 8, "marks": 2}, {"count": 4}, {}, {},
        {"count": 8, "attempt": 5, "instructions": "Attempt any FIVE questions. 4 marks each."}]}}}}
BUILTIN += [BOARD_CBSE, BOARD_HSC]
BUILTIN_BY_KEY = {b["key"]: b for b in BUILTIN}


def section_marks(sec, n_items=None):
    """The marks a section is worth: its marks times the questions a student answers (all, or `attempt`)."""
    n = sec.get("count", 0) * per_unit(sec) if n_items is None else n_items
    if sec.get("attempt"):
        n = min(n, int(sec["attempt"]))
    return sec.get("marks", 0) * n

# Every built-in exam paper runs for 3 hours; exams made with the format take this time unless they set their own.
for _b in BUILTIN:
    _b["spec"].setdefault("duration_min", 180)

# Old built-in patterns that the single JEE Advanced pattern replaces: hidden from new papers, kept while an
# exam still uses them.
RETIRED = ["JEE Advanced with paragraphs and matching"]


# ----------------------------------------------------------------------------------------------
# Keeping each institute's built-in patterns current (run at every start, through db.init_db)
# ----------------------------------------------------------------------------------------------

def _spec_of(builtin):
    spec = copy.deepcopy(builtin["spec"])
    spec["builtin"] = builtin["key"]
    return spec


def sync(conn):
    rows = [dict(r) for r in conn.execute("SELECT id, name, spec FROM templates")]
    for r in rows:
        r["spec"] = json.loads(r["spec"])
    for b in BUILTIN:
        spec = json.dumps(_spec_of(b))
        mine = next((r for r in rows if r["spec"].get("builtin") == b["key"]), None)
        if not mine:
            mine = next((r for r in rows if r["name"].lower() in [n.lower() for n in [b["name"]] + b["legacy"]]
                         and not r["spec"].get("builtin")), None)
        clash = next((r for r in rows if r["name"].lower() == b["name"].lower() and r is not mine), None)
        if clash:  # an institute's own pattern already has the name: it keeps it with "(custom)"
            conn.execute("UPDATE templates SET name = ? WHERE id = ?", (clash["name"] + " (custom)", clash["id"]))
            clash["name"] += " (custom)"
        if mine:
            conn.execute("UPDATE templates SET name = ?, spec = ? WHERE id = ?", (b["name"], spec, mine["id"]))
            mine["name"], mine["spec"] = b["name"], json.loads(spec)
        else:
            conn.execute("INSERT INTO templates (name, spec) VALUES (?, ?)", (b["name"], spec))
    for name in RETIRED:
        row = next((r for r in rows if r["name"].lower() == name.lower() and not r["spec"].get("builtin")), None)
        if not row:
            continue
        if conn.execute("SELECT 1 FROM exams WHERE template_id = ?", (row["id"],)).fetchone():
            if not row["spec"].get("retired"):
                row["spec"]["retired"] = True
                conn.execute("UPDATE templates SET spec = ? WHERE id = ?", (json.dumps(row["spec"]), row["id"]))
        else:
            conn.execute("DELETE FROM templates WHERE id = ?", (row["id"],))


def duration_text(spec):
    """The paper time a format sets for its exams, as words ("3 hours", "1 hour 30 minutes"); '' when it sets none."""
    try:
        minutes = int(spec.get("duration_min") or 0)
    except (TypeError, ValueError):
        return ""
    if minutes <= 0:
        return ""
    hours, mins = divmod(minutes, 60)
    parts = []
    if hours:
        parts.append(f"{hours} hour{'s' if hours != 1 else ''}")
    if mins:
        parts.append(f"{mins} minute{'s' if mins != 1 else ''}")
    return " ".join(parts)


# ----------------------------------------------------------------------------------------------
# Who sees which pattern
# ----------------------------------------------------------------------------------------------

def visible(spec, exams, custom_allowed):
    """A built-in pattern shows when the institute has its exam; a custom one only with Full access."""
    if spec.get("retired"):
        return False
    if spec.get("builtin"):
        return spec.get("exam") in (exams or [])
    return bool(custom_allowed)


# ----------------------------------------------------------------------------------------------
# Resolving a pattern for one paper
# ----------------------------------------------------------------------------------------------

# attempt: how many of the section's questions a student answers (board papers with internal choice); marks count those
SECTION_KEYS = ("name", "qtype", "count", "marks", "negative", "partial", "instructions", "per_unit", "attempt")


def per_unit(sec):
    """Questions one unit of the section brings (paragraph sections count paragraphs)."""
    if sec.get("qtype") != "comprehension":
        return 1
    return int(sec.get("per_unit") or PARAGRAPH_QUESTIONS)


def resolve(spec, subject_key=None, preset=None, on=None):
    """The sections of a pattern for one subject, preset and on/off choice:
    a list of {"idx", "on", <section fields>}. `preset` is an index into spec["presets"]; `on` is the list of section
    indexes that are on (only when the pattern has toggles). Counts are balanced so that switching sections off keeps
    the total number of questions."""
    secs = []
    for i, sec in enumerate(spec.get("sections") or []):
        s = {k: sec[k] for k in SECTION_KEYS if k in sec}
        s["idx"], s["on"] = i, True
        secs.append(s)
    subject = (spec.get("subjects") or {}).get(subject_key or "") or {}
    for i, change in enumerate(subject.get("sections") or []):
        if i < len(secs):
            secs[i].update({k: v for k, v in change.items() if k in SECTION_KEYS})
    presets = spec.get("presets") or []
    if preset is not None and str(preset) != "":
        try:
            p = presets[int(preset)]
        except (ValueError, IndexError, TypeError):
            raise ValueError("Choose one of the pattern's presets.")
        for i, change in enumerate(p.get("sections") or []):
            if i < len(secs):
                secs[i].update({k: v for k, v in change.items() if k in SECTION_KEYS or k == "on"})
    target = sum(s["count"] * per_unit(s) for s in secs if s["on"])
    if on is not None and spec.get("toggles"):
        wanted = {int(i) for i in on}
        if not wanted & {s["idx"] for s in secs}:
            raise ValueError("Keep at least one section on.")
        defaults = {s["idx"]: (s["count"] if s["on"] else 0) or (spec["sections"][s["idx"]]["count"]) for s in secs}
        for s in secs:
            s["on"] = s["idx"] in wanted
        counts = balance([(defaults[s["idx"]], per_unit(s)) if s["on"] else None for s in secs], target)
        for s, c in zip(secs, counts):
            s["count"] = c
    for s in secs:
        if not s["on"]:
            s["count"] = 0
    return secs


def balance(sections, total):
    """Share `total` questions among the sections that are on, in proportion to their usual sizes.
    `sections` holds (usual count, questions per unit) for a section that is on and None for one that is off.
    Returns counts in units (paragraphs for a paragraph section). A section that is on gets at least one unit when
    the total allows it."""
    on = [(i, c, u) for i, s in enumerate(sections) if s is not None for c, u in [s]]
    out = [0] * len(sections)
    if not on or total <= 0:
        return out
    weight = sum(max(c, 1) * u for _, c, u in on)
    ideal = {i: total * max(c, 1) * u / weight for i, c, u in on}
    units = {i: max(int(ideal[i] // u), 1 if total >= u else 0) for i, c, u in on}
    left = total - sum(units[i] * u for i, _, u in on)
    while left < 0:  # the minimum of one each overshot: take back from the largest sections
        i, _, u = max(on, key=lambda x: units[x[0]] * x[2])
        if units[i] <= 1:
            break
        units[i] -= 1
        left += u
    order = sorted(on, key=lambda x: (ideal[x[0]] - units[x[0]] * x[2]), reverse=True)
    while left > 0:
        fitted = False
        for i, _, u in order:
            if u <= left:
                units[i] += 1
                left -= u
                fitted = True
                if left <= 0:
                    break
        if not fitted:
            break
    for i, _, _ in on:
        out[i] = units[i]
    return out


def paper_spec(spec, secs, preset=None):
    """The spec a paper keeps: only its sections that are on, with their resolved marks."""
    out = {"difficulty_mix": spec.get("difficulty_mix") or {"1": 0.3, "2": 0.5, "3": 0.2},
           "sections": [{k: s[k] for k in SECTION_KEYS if k in s} for s in secs if s["on"]]}
    if spec.get("exam"):
        out["exam"] = spec["exam"]
    presets = spec.get("presets") or []
    if preset is not None and str(preset) != "":
        out["preset"] = presets[int(preset)]["name"]
    return out


def clean_layout(spec, layout):
    """{"preset": index or None, "on": [indexes] or None} from what a screen sent; None when nothing was chosen."""
    if not isinstance(layout, dict):
        return None
    preset, on = layout.get("preset"), layout.get("on")
    if preset in ("", None):
        preset = None
    else:
        try:
            preset = int(preset)
        except (TypeError, ValueError):
            raise ValueError("Choose one of the pattern's presets.")
        if not 0 <= preset < len(spec.get("presets") or []):
            raise ValueError("Choose one of the pattern's presets.")
    if on is not None:
        if not spec.get("toggles"):
            on = None
        else:
            try:
                on = sorted({int(i) for i in on})
            except (TypeError, ValueError):
                raise ValueError("Say which sections are on.")
            if not on or any(not 0 <= i < len(spec["sections"]) for i in on):
                raise ValueError("Keep at least one section on.")
    if preset is None and on is None:
        return None
    return {"preset": preset, "on": on}
