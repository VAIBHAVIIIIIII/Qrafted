"""Exams: the admin's schedule, the teachers' sections, submission by finalizing, reminders and assembly.

An exam is for one batch on one day (Asia/Kolkata) and uses one paper format. It has one section per subject
workspace of that batch, in the subject order the admin chooses. A teacher makes a paper "for" a section; when
the paper is finalized, the section is submitted. When every section is in, the admin gets one assembled paper:
subjects in order, question numbers running on, one answer key. The admin sees finalized papers only.

Printing: a subject's paper is final once its reviewer approves it; the printing staff (people with the print permission
on the exam's banks) can print it from then on. When the last subject is approved, the full paper goes to the printing
staff by itself; the admin can send it again. A section returned for a new paper takes the exam back from printing.

Reminders: 7 days before the exam (or as soon as the exam is created inside that week) every teacher with a
section still missing is reminded, and every admin gets a summary; on the day before (or the day itself, if the
day before was missed) once more if still missing. Each reminder is written to reminder_log under a UNIQUE key
before it goes out, so however often run_reminders runs, a reminder goes out once.
"""
import difflib
import json
import re
from datetime import date, datetime, timedelta

import access
import control
import engine
import notify
import patterns
import sheets

REMINDER_HOUR = 8  # no reminders before 08:00 in India
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ExamError(engine.EngineError):
    pass


def _day(value):
    value = str(value or "").strip()
    if not DATE_RE.match(value):
        raise ExamError("Give the exam date as YYYY-MM-DD.")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ExamError("That exam date does not exist.")


BATCH_NAMES = ("(SELECT GROUP_CONCAT(name, ', ') FROM (SELECT b.name FROM exam_batches eb JOIN batches b ON b.id = eb.batch_id "
               "WHERE eb.exam_id = e.id ORDER BY b.name))")


def exam_row(conn, exam_id):
    row = conn.execute(f"SELECT e.*, {BATCH_NAMES} AS batch_name, t.name AS template_name, t.spec AS template_spec FROM exams e "
                       "JOIN templates t ON t.id = e.template_id WHERE e.id = ?",
                       (int(exam_id),)).fetchone()
    if not row:
        raise ExamError("Exam not found.")
    return row


def exam_batch_ids(conn, exam_id):
    return [r[0] for r in conn.execute("SELECT batch_id FROM exam_batches WHERE exam_id = ? ORDER BY batch_id", (int(exam_id),))]


def exam_batches_of_section(conn, section_id):
    row = conn.execute("SELECT exam_id FROM exam_sections WHERE id = ?", (int(section_id),)).fetchone()
    return exam_batch_ids(conn, row[0]) if row else []


def _check_batches(conn, batch_ids):
    if not isinstance(batch_ids, (list, tuple)):
        batch_ids = [batch_ids]
    try:
        ids = sorted({int(b) for b in batch_ids if str(b).strip() != ""})
    except (TypeError, ValueError):
        raise ExamError("Choose the batches from the list.")
    if not ids or len(ids) != conn.execute("SELECT COUNT(*) FROM batches WHERE id IN (%s)" % ",".join("?" * len(ids)), ids).fetchone()[0]:
        raise ExamError("Choose at least one batch.")
    return ids


def _check_workspaces(conn, batch_id, workspace_ids):
    ids = []
    for w in workspace_ids or []:
        try:
            w = int(w)
        except (TypeError, ValueError):
            raise ExamError("Pick the subjects from the list.")
        if w not in ids:
            ids.append(w)
    if not ids:
        raise ExamError("Pick at least one subject section.")
    if len(ids) > 12:
        raise ExamError("An exam can have at most 12 sections.")
    batch_ids = batch_id if isinstance(batch_id, (list, tuple)) else [batch_id]
    rows = conn.execute(f"SELECT id, batch_id FROM workspaces WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall()
    # a bank from before exam domains belongs to one batch; a bank of an exam domain serves any batch
    found = {r["id"] for r in rows if r["batch_id"] is None or r["batch_id"] in batch_ids}
    if found != set(ids):
        raise ExamError("Every section must be a question bank that serves the exam's batches.")
    return ids


def _duration(value):
    text = " ".join(str(value or "").split())
    if len(text) > 40:
        raise ExamError("The duration can be at most 40 characters, for example 3 hours.")
    return text


def _layout(conn, template_id, layout):
    """The exam's preset and sections that are on, checked against its pattern; '' when it uses the pattern as is."""
    row = conn.execute("SELECT spec FROM templates WHERE id = ?", (template_id,)).fetchone()
    try:
        clean = patterns.clean_layout(json.loads(row["spec"]), layout) if row else None
    except ValueError as exc:
        raise ExamError(str(exc))
    return json.dumps(clean) if clean else ""


def _test_type(value):
    return " ".join(str(value or "").split())[:60]


def _papers_due(value, exam_day):
    """The day the subject papers are due: '' (the exam day itself) or a date no later than the exam."""
    value = str(value or "").strip()
    if not value:
        return ""
    if not DATE_RE.match(value):
        raise ExamError("Give the papers due date as YYYY-MM-DD.")
    try:
        due = date.fromisoformat(value)
    except ValueError:
        raise ExamError("That papers due date does not exist.")
    if due > exam_day:
        raise ExamError("The papers are due after the exam. Pick a day on or before the exam.")
    return due.isoformat()


def default_due(exam_day, today=None):
    """Two days before the exam, but not before today."""
    today = today or control.today_ist()
    return max(today, min(exam_day, exam_day - timedelta(days=2))).isoformat()


def _first_page(conn, fp_id, domain):
    """A saved first page for this exam: one of its own exam's, or one for every exam. None: the simple first page."""
    if fp_id in (None, "", 0):
        return None
    try:
        fp_id = int(fp_id)
    except (TypeError, ValueError):
        raise ExamError("Pick a first page from the list.")
    row = conn.execute("SELECT domain FROM first_pages WHERE id = ?", (fp_id,)).fetchone()
    if not row:
        raise ExamError("That first page is gone. Pick another.")
    if row[0] and row[0] != (domain or ""):
        raise ExamError("That first page belongs to another exam.")
    return fp_id


def create_exam(conn, name, exam_date, batch_id, template_id, workspace_ids, today=None, duration="", layout=None,
                test_type="", first_page_id=None, papers_due=""):
    """batch_id: one batch id or a list of them (the exam is for all of them). papers_due: '' = the exam day."""
    name = str(name or "").strip()[:120]
    if not name:
        raise ExamError("Give the exam a name.")
    day = _day(exam_date)
    if day < (today or control.today_ist()):
        raise ExamError("The exam date is in the past.")
    batch_ids = _check_batches(conn, batch_id)
    tpl = conn.execute("SELECT spec FROM templates WHERE id = ?", (template_id,)).fetchone()
    if not tpl:
        raise ExamError("Choose a paper format.")
    ids = _check_workspaces(conn, batch_ids, workspace_ids)
    tspec = json.loads(tpl["spec"])
    domain = tspec.get("exam") or ""
    if not str(duration or "").strip():
        duration = patterns.duration_text(tspec)
    fp = _first_page(conn, first_page_id, domain)
    due = _papers_due(papers_due, day)
    exam_id = conn.execute("INSERT INTO exams (name, exam_date, batch_id, template_id, duration, layout, domain, test_type, first_page_id, "
                           "papers_due) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (name, day.isoformat(), batch_ids[0], int(template_id), _duration(duration),
                            _layout(conn, template_id, layout), domain, _test_type(test_type), fp, due)).lastrowid
    conn.executemany("INSERT INTO exam_batches (exam_id, batch_id) VALUES (?, ?)", [(exam_id, b) for b in batch_ids])
    for pos, w in enumerate(ids):
        conn.execute("INSERT INTO exam_sections (exam_id, workspace_id, pos) VALUES (?, ?, ?)", (exam_id, w, pos))
    for t in {u for w in ids for u in access.people_with(conn, w, "generate")}:
        notify.add_in_app(conn, t, f"New exam: {name} on {day.isoformat()}",
                          "Make and finalize your subject's paper for it from Make a paper"
                          + (f", by {due}." if due and due != day.isoformat() else "."), "#/")
    return exam_id


KEEP = object()


def update_exam(conn, exam_id, name=None, exam_date=None, workspace_ids=None, duration=None, test_type=None, first_page_id=KEEP,
                papers_due=None):
    """Rename, move the date, set the duration, the type of test, the first page and the papers due date, or change the
    sections (order, add, remove pending ones). A papers due date that would fall after a moved exam goes back to the
    exam day."""
    exam = exam_row(conn, exam_id)
    new_day = _day(exam_date) if exam_date is not None else date.fromisoformat(exam["exam_date"])
    due = exam["papers_due"] if papers_due is None else _papers_due(papers_due, new_day)
    if due and date.fromisoformat(due) > new_day:
        due = ""
    if due != exam["papers_due"]:
        conn.execute("UPDATE exams SET papers_due = ? WHERE id = ?", (due, exam["id"]))
        conn.execute("DELETE FROM reminder_log WHERE exam_id = ?", (exam["id"],))  # reminders go by the new due date
    if test_type is not None:
        conn.execute("UPDATE exams SET test_type = ? WHERE id = ?", (_test_type(test_type), exam["id"]))
    if first_page_id is not KEEP:
        conn.execute("UPDATE exams SET first_page_id = ? WHERE id = ?", (_first_page(conn, first_page_id, exam["domain"]), exam["id"]))
    if duration is not None:
        conn.execute("UPDATE exams SET duration = ? WHERE id = ?", (_duration(duration), exam["id"]))
    if name is not None:
        name = str(name).strip()[:120]
        if not name:
            raise ExamError("Give the exam a name.")
        conn.execute("UPDATE exams SET name = ? WHERE id = ?", (name, exam["id"]))
    if exam_date is not None and str(exam_date) != exam["exam_date"]:
        day = _day(exam_date)
        conn.execute("UPDATE exams SET exam_date = ? WHERE id = ?", (day.isoformat(), exam["id"]))
        conn.execute("DELETE FROM reminder_log WHERE exam_id = ?", (exam["id"],))  # a new date gets its own reminders
    if workspace_ids is not None:
        ids = _check_workspaces(conn, exam_batch_ids(conn, exam["id"]), workspace_ids)
        current = {r["workspace_id"]: r for r in conn.execute("SELECT * FROM exam_sections WHERE exam_id = ?", (exam["id"],))}
        for w, sec in current.items():
            if w not in ids:
                if sec["paper_id"]:
                    raise ExamError("A submitted section cannot be removed. Return it to the teacher first.")
                conn.execute("DELETE FROM exam_sections WHERE id = ?", (sec["id"],))
        for pos, w in enumerate(ids):
            if w in current:
                conn.execute("UPDATE exam_sections SET pos = ? WHERE id = ?", (pos, current[w]["id"]))
            else:
                conn.execute("INSERT INTO exam_sections (exam_id, workspace_id, pos) VALUES (?, ?, ?)", (exam["id"], w, pos))


def delete_exam(conn, exam_id):
    exam_row(conn, exam_id)
    conn.execute("DELETE FROM exams WHERE id = ?", (int(exam_id),))  # papers stay; their link to the section goes


# teacher: the people who may make the section's paper (permission "generate" on its bank, or the bank's exam admins)
SECTION_SELECT = """SELECT s.*, w.subject_id, w.exam AS bank_exam, sub.name AS subject, p.title AS paper_title,
    (SELECT GROUP_CONCAT(u.name, ', ') FROM users u WHERE u.id IN (
        SELECT g.user_id FROM grants g WHERE g.workspace_id = w.id AND g.perm = 'generate'
        UNION SELECT w.teacher_id
        UNION SELECT x.user_id FROM exam_admins x WHERE x.exam = w.exam AND w.exam != ''))
      AS teacher
    FROM exam_sections s JOIN workspaces w ON w.id = s.workspace_id JOIN subjects sub ON sub.id = w.subject_id
    LEFT JOIN papers p ON p.id = s.paper_id"""


def sections(conn, exam_id):
    return conn.execute(SECTION_SELECT + " WHERE s.exam_id = ? ORDER BY s.pos, s.id", (int(exam_id),)).fetchall()


def _section_json(conn, s):
    drafts = conn.execute("SELECT COUNT(*) FROM papers WHERE exam_section_id = ? AND status = 'draft'", (s["id"],)).fetchone()[0]
    return {"id": s["id"], "workspace_id": s["workspace_id"], "subject": s["subject"], "teacher": s["teacher"] or "",
            "pos": s["pos"], "submitted": bool(s["paper_id"]), "paper_id": s["paper_id"], "paper_title": s["paper_title"],
            "submitted_at": s["submitted_at"], "drafts": drafts,
            # the people given this subject's paper (generate on the bank, or the bank's own teacher), without exam admins
            "makers": [r[0] for r in conn.execute(
                "SELECT u.name FROM users u WHERE u.id IN (SELECT g.user_id FROM grants g WHERE g.workspace_id = ? AND "
                "g.perm = 'generate' UNION SELECT w.teacher_id FROM workspaces w WHERE w.id = ?) ORDER BY u.name",
                (s["workspace_id"], s["workspace_id"]))]}


def _preset_name(spec, layout):
    presets = spec.get("presets") or []
    if layout and layout.get("preset") is not None and 0 <= layout["preset"] < len(presets):
        return presets[layout["preset"]]["name"]
    return None


def exam_json(conn, exam, today=None):
    today = today or control.today_ist()
    secs = [_section_json(conn, s) for s in sections(conn, exam["id"])]
    spec = json.loads(exam["template_spec"])
    layout = json.loads(exam["layout"]) if exam["layout"] else None
    secs_on = [s for s in patterns.resolve(spec, None, *((layout["preset"], layout["on"]) if layout else (None, None))) if s["on"]]
    preset = _preset_name(spec, layout)
    return {"id": exam["id"], "name": exam["name"], "exam_date": exam["exam_date"], "duration": exam["duration"],
            "batch_id": exam["batch_id"], "batch_ids": exam_batch_ids(conn, exam["id"]), "batch": exam["batch_name"] or "",
            "domain": exam["domain"], "template_id": exam["template_id"], "template": exam["template_name"],
            "test_type": exam["test_type"], "first_page_id": exam["first_page_id"],
            "papers_due": exam["papers_due"] or exam["exam_date"], "papers_due_set": bool(exam["papers_due"]),
            "due_days_left": (date.fromisoformat(exam["papers_due"] or exam["exam_date"]) - today).days,
            "late": [s["subject"] for s in secs if not s["submitted"]]
            if (date.fromisoformat(exam["papers_due"] or exam["exam_date"]) - today).days < 0 else [],
            "layout": layout, "preset": preset,
            "marks_per_section": sum(patterns.section_marks(s) for s in secs_on),
            "days_left": (date.fromisoformat(exam["exam_date"]) - today).days,
            "sent_to_print_at": exam["sent_to_print_at"], "printers": printer_names(conn, exam["id"]),
            "sections": secs, "submitted": sum(1 for s in secs if s["submitted"]), "total": len(secs),
            "complete": bool(secs) and all(s["submitted"] for s in secs)}


def printers(conn, exam_id):
    """The people with the print permission on any of the exam's banks (exam admins included)."""
    ids = set()
    for (ws,) in conn.execute("SELECT workspace_id FROM exam_sections WHERE exam_id = ?", (int(exam_id),)).fetchall():
        ids.update(access.people_with(conn, ws, "print"))
    return sorted(ids)


def printer_names(conn, exam_id):
    ids = printers(conn, exam_id)
    if not ids:
        return []
    return [r[0] for r in conn.execute("SELECT name FROM users WHERE id IN (%s) ORDER BY name" % ",".join("?" * len(ids)), ids)]


def send_to_print(conn, exam_id, user):
    """The admin hands the full paper to the printing staff. Every section must be in."""
    exam = exam_row(conn, exam_id)
    secs = sections(conn, exam_id)
    pending = [s["subject"] for s in secs if not s["paper_id"]]
    if not secs or pending:
        raise ExamError("Every section must be in first. Waiting for: " + ", ".join(pending) + "." if pending else "This exam has no sections.")
    who = printers(conn, exam_id)
    if not who:
        raise ExamError("Nobody has the print permission on this exam's banks. Give it to the printing staff under People first.")
    conn.execute("UPDATE exams SET sent_to_print_at = strftime('%s','now'), sent_to_print_by = ? WHERE id = ?", (user["id"], exam["id"]))
    for uid in who:
        notify.add_in_app(conn, uid, f"Ready to print: {exam['name']} ({exam['exam_date']})",
                          f"{user['name']} sent the full paper for {exam['batch_name'] or 'the exam'}. Print it from Qrafted.",
                          f"#/exam/{exam['id']}")
    return who


def can_print(conn, user, exam_id):
    """The full paper is open to the printing staff once the admin has sent it."""
    exam = exam_row(conn, exam_id)
    return bool(exam["sent_to_print_at"]) and user["id"] in printers(conn, exam_id)


def print_queue(conn, user, today=None, past_days=14):
    """Exams sent to printing that this person may print, soonest first."""
    today = today or control.today_ist()
    since = date.fromordinal(today.toordinal() - past_days).isoformat()
    rows = conn.execute(f"SELECT e.*, {BATCH_NAMES} AS batch_name, t.name AS template_name, t.spec AS template_spec FROM exams e "
                        "JOIN templates t ON t.id = e.template_id WHERE e.sent_to_print_at IS NOT NULL AND e.exam_date >= ? "
                        "ORDER BY e.exam_date, e.id", (since,)).fetchall()
    return [exam_json(conn, r, today) for r in rows if user["id"] in printers(conn, r["id"])]


def print_schedule(conn, user, domains=None, today=None, past_days=14):
    """The printing page: exams from two weeks ago on, soonest first, that this person prints (print permission on one of
    the exam's banks) or administers (domains: None for the head admin, else the exam admin's domains). Each exam
    carries its subjects with their final papers, so a subject can be printed alone and the full paper when all are in."""
    today = today or control.today_ist()
    since = date.fromordinal(today.toordinal() - past_days).isoformat()
    rows = conn.execute(f"SELECT e.*, {BATCH_NAMES} AS batch_name, t.name AS template_name, t.spec AS template_spec FROM exams e "
                        "JOIN templates t ON t.id = e.template_id WHERE e.exam_date >= ? ORDER BY e.exam_date, e.id", (since,)).fetchall()
    admin = access.is_admin(conn, user)
    out = []
    for r in rows:
        runs = admin and (domains is None or r["domain"] in domains)
        if runs or user["id"] in printers(conn, r["id"]):
            item = exam_json(conn, r, today)
            item["full_ready"] = item["complete"] and (runs or bool(item["sent_to_print_at"]))
            out.append(item)
    return out


SCHEDULE_COLUMNS = ("name", "date", "batches", "format", "subjects")
# what a heading in the sheet may say, for each column (lower case, spaces collapsed)
COLUMN_NAMES = {
    "name": ("name", "exam", "exam name", "test name", "test"),
    "date": ("date", "exam date", "day", "test date"),
    "batches": ("batches", "batch"),
    "format": ("format", "paper format", "pattern"),
    "subjects": ("subjects", "subject", "sections"),
    "duration": ("duration", "time"),
    "test_type": ("type of test", "test type", "type"),
    "papers_due": ("papers due by", "papers due", "due by", "due", "papers due on"),
    "first_page": ("first page", "cover page"),
}
SHEET_HEADINGS = ["name", "date", "batches", "format", "subjects", "duration", "type of test", "papers due by", "first page"]


def _sheet_date(text, what="date"):
    """A date as people type it in a sheet: 2027-01-15, 15-01-2027, 15/1/2027, 15 Jan 2027, or an Excel date number."""
    text = " ".join(str(text or "").split())
    if not text:
        return ""
    serial = sheets.excel_date(text)
    if serial:
        return serial
    m = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", text)
    if m:
        text = f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if m:
        text = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    else:
        for fmt in ("%d %b %Y", "%d %B %Y", "%d-%b-%Y", "%d-%B-%Y", "%b %d %Y", "%B %d %Y", "%b %d, %Y", "%B %d, %Y"):
            try:
                text = datetime.strptime(text, fmt).date().isoformat()
                break
            except ValueError:
                continue
    if not DATE_RE.match(text):
        raise ExamError(f"Could not read the {what} '{text}'. Write it like 15-01-2027.")
    try:
        date.fromisoformat(text)
    except ValueError:
        raise ExamError(f"The {what} {text} does not exist.")
    return text


def _named(name, choices, what, display=None, missing=None):
    """choices: {lower-case name: value}; display: {lower-case name: the name as written in Qrafted}. The value for
    name, or an error that suggests the closest name."""
    key = " ".join(name.split()).lower()
    if key in choices:
        return choices[key]
    if not key:
        raise ExamError(f"The {what} is empty.")
    close = difflib.get_close_matches(key, list(choices), n=1, cutoff=0.6)
    hint = f" Did you mean '{(display or {}).get(close[0], close[0])}'?" if close else ""
    raise ExamError((missing or f"No {what} called '{name}'.") + hint)


def _split(text):
    return [x.strip() for x in re.split(r"[|;\n]", text or "") if x.strip()]


def import_schedule(conn, source, allowed, manages, today=None, check=False):
    """Exams from a schedule sheet (CSV text, or the bytes of a CSV or Excel file). Columns: name, date, batches and
    subjects (names, separated by |, subjects in paper order), format (a paper format's name), and optionally duration,
    type of test, papers due by and first page. Each row is one exam. A row whose name and batches match an exam that
    is already made updates that exam instead of making a second one; an empty optional cell leaves it as it is. Exams
    missing from the sheet are left alone. A bad row is reported and the others still go ahead.
    check: work everything out and report it, but change nothing.
    allowed(spec): the format is in the package; manages(exam): the person runs that exam.
    Returns {added, updated, same, errors: [{row, error}], rows: [{row, name, date, ..., status, changes, error}]}."""
    today = today or control.today_ist()
    try:
        grid = sheets.read_any(source)
    except sheets.SheetError as exc:
        raise ExamError(str(exc))
    grid = [r for r in grid]
    while grid and not any(grid[0]):
        grid.pop(0)
    if not grid:
        raise ExamError("The schedule is empty.")
    heads = [" ".join(str(h or "").split()).lower() for h in grid[0]]
    col = {}
    for key, names in COLUMN_NAMES.items():
        for i, h in enumerate(heads):
            if h in names and key not in col:
                col[key] = i
    missing = [c for c in SCHEDULE_COLUMNS if c not in col]
    if missing:
        raise ExamError("The schedule is missing the column" + ("s " if len(missing) > 1 else " ") + ", ".join(missing)
                        + ". The first row should be the headings: " + ", ".join(SHEET_HEADINGS[:5]) + ".")
    batch_rows = conn.execute("SELECT id, name FROM batches").fetchall()
    batches = {r["name"].lower(): r["id"] for r in batch_rows}
    batch_names = {r["name"].lower(): r["name"] for r in batch_rows}
    formats = {r["name"].lower(): dict(r) for r in conn.execute("SELECT id, name, spec FROM templates")}
    formats = {k: v for k, v in formats.items() if allowed(json.loads(v["spec"]))}
    format_names = {k: v["name"] for k, v in formats.items()}
    pages = [dict(r) for r in conn.execute("SELECT id, name, domain FROM first_pages")]
    out = {"added": 0, "updated": 0, "same": 0, "errors": [], "rows": [], "check": bool(check)}
    conn.execute("SAVEPOINT sheet")
    try:
        for number, raw in enumerate(grid[1:], start=2):
            get = lambda key: " ".join(str(raw[col[key]] if key in col and col[key] < len(raw) else "").split())
            if not any(str(v).strip() for v in raw):
                continue
            plan = {"row": number, "name": get("name"), "date": get("date"), "batches": _split(get("batches")),
                    "format": get("format"), "subjects": _split(get("subjects")), "papers_due": "", "status": "", "changes": [],
                    "error": ""}
            conn.execute("SAVEPOINT row")
            try:
                name = plan["name"]
                if not name:
                    raise ExamError("The exam has no name.")
                day = _sheet_date(get("date"), "exam date")
                if not day:
                    raise ExamError("The exam has no date.")
                plan["date"] = day
                tpl = _named(plan["format"], formats, "paper format", format_names)
                domain = json.loads(tpl["spec"]).get("exam") or ""
                if domain and not manages(domain):
                    raise ExamError("That format belongs to an exam you do not run.")
                if not plan["batches"]:
                    raise ExamError("Give at least one batch.")
                batch_ids = sorted({_named(b, batches, "batch", batch_names) for b in plan["batches"]})
                banks, bank_names = {}, {}
                for r in conn.execute("SELECT w.id, w.exam, s.name FROM workspaces w JOIN subjects s ON s.id = w.subject_id "
                                      "WHERE (w.exam = ? OR (? = '' AND w.exam != '')) ORDER BY w.id", (domain, domain)):
                    if manages(r["exam"]):
                        banks.setdefault(r["name"].lower(), r["id"])
                        bank_names.setdefault(r["name"].lower(), r["name"])
                if not plan["subjects"]:
                    raise ExamError("Give at least one subject.")
                ws_ids = []
                for sub in plan["subjects"]:
                    ws_ids.append(_named(sub, banks, "subject", bank_names,
                                         f"No {sub} question bank for this exam. Make it on Banks and batches, or check the spelling."))
                fp_text = get("first_page")
                fp_id = None
                if fp_text:
                    mine = {p["name"].lower(): p["id"] for p in pages if not p["domain"] or p["domain"] == domain}
                    if fp_text.lower() in ("simple", "simple first page"):
                        fp_id = 0
                    else:
                        fp_id = _named(fp_text, mine, "saved first page", {p["name"].lower(): p["name"] for p in pages})
                due_text = _sheet_date(get("papers_due"), "papers due date")
                if due_text and date.fromisoformat(due_text) > date.fromisoformat(day):
                    raise ExamError(f"The papers are due ({due_text}) after the exam ({day}).")
                match = None
                for e in conn.execute("SELECT * FROM exams WHERE name = ? COLLATE NOCASE AND domain = ? ORDER BY id",
                                      (name, domain)):
                    if exam_batch_ids(conn, e["id"]) == batch_ids:
                        match = e
                        break
                if match:
                    if match["template_id"] != tpl["id"]:
                        old = conn.execute("SELECT name FROM templates WHERE id = ?", (match["template_id"],)).fetchone()[0]
                        raise ExamError(f"This exam is already made with the format {old}. To change its format, delete "
                                        "the exam on its page, then upload again.")
                    now_ws = [r["workspace_id"] for r in conn.execute(
                        "SELECT workspace_id FROM exam_sections WHERE exam_id = ? ORDER BY pos, id", (match["id"],))]
                    changes, kw = [], {}
                    if day != match["exam_date"]:
                        changes.append(f"date {match['exam_date']} to {day}")
                        kw["exam_date"] = day
                    if ws_ids != now_ws:
                        changes.append("subjects")
                        kw["workspace_ids"] = ws_ids
                    if get("duration") and _duration(get("duration")) != match["duration"]:
                        changes.append("duration")
                        kw["duration"] = get("duration")
                    if get("test_type") and _test_type(get("test_type")) != match["test_type"]:
                        changes.append("type of test")
                        kw["test_type"] = get("test_type")
                    if fp_id is not None and (fp_id or None) != match["first_page_id"]:
                        changes.append("first page")
                        kw["first_page_id"] = fp_id or None
                    due = due_text or (default_due(date.fromisoformat(day), today) if "exam_date" in kw else "")
                    if due and due != (match["papers_due"] or match["exam_date"]):
                        changes.append("papers due date")
                        kw["papers_due"] = due
                    plan["papers_due"] = due or match["papers_due"] or match["exam_date"]
                    plan["exam_id"] = match["id"]
                    if changes:
                        update_exam(conn, match["id"], **kw)
                        plan["status"], plan["changes"] = "update", changes
                        out["updated"] += 1
                    else:
                        plan["status"] = "same"
                        out["same"] += 1
                else:
                    due = due_text or default_due(date.fromisoformat(day), today)
                    plan["papers_due"] = due
                    plan["exam_id"] = create_exam(conn, name, day, batch_ids, tpl["id"], ws_ids, today=today,
                                                  duration=get("duration"), test_type=get("test_type"),
                                                  first_page_id=fp_id or None, papers_due=due)
                    plan["status"] = "new"
                    out["added"] += 1
                conn.execute("RELEASE row")
            except ExamError as exc:
                conn.execute("ROLLBACK TO row")
                conn.execute("RELEASE row")
                plan["status"], plan["error"] = "error", str(exc)
                out["errors"].append({"row": number, "error": str(exc)})
            out["rows"].append(plan)
        if not out["rows"]:
            raise ExamError("The schedule has headings but no exams under them.")
    except BaseException:
        conn.execute("ROLLBACK TO sheet")
        conn.execute("RELEASE sheet")
        raise
    if check:
        conn.execute("ROLLBACK TO sheet")
    conn.execute("RELEASE sheet")
    if check:  # nothing was made, so a new row has no exam yet
        for plan in out["rows"]:
            if plan["status"] == "new":
                plan.pop("exam_id", None)
    return out


def schedule_template(conn, allowed, manages, today=None):
    """A sheet to fill in: the headings, two example rows made from this institute's own names, and a second sheet that
    lists the names to use for each exam. Returns .xlsx bytes."""
    today = today or control.today_ist()
    groups = []
    for t in conn.execute("SELECT id, name, spec FROM templates ORDER BY name"):
        spec = json.loads(t["spec"])
        dom = spec.get("exam") or ""
        if not allowed(spec) or (dom and not manages(dom)):
            continue
        groups.append((dom, t["name"]))
    by_exam = {}
    for dom, fmt in groups:
        by_exam.setdefault(dom, []).append(fmt)
    names = [["Exam", "Paper formats", "Batches", "Subjects (in paper order)", "Saved first pages"]]
    examples = []
    for dom, fmts in sorted(by_exam.items(), key=lambda kv: (kv[0] == "", kv[0])):  # formats for any exam come last
        batch = [r[0] for r in conn.execute("SELECT name FROM batches b WHERE exam = ? OR exam = '' OR EXISTS (SELECT 1 FROM batch_exams x "
                                             "WHERE x.batch_id = b.id AND x.exam = ?) ORDER BY exam = ? DESC, name", (dom, dom, dom))]
        subs = sorted({r[0] for r in conn.execute("SELECT s.name, w.exam FROM workspaces w JOIN subjects s ON s.id = w.subject_id "
                                                  "WHERE (w.exam = ? OR (? = '' AND w.exam != ''))", (dom, dom)) if manages(r[1])})
        fps = [r[0] for r in conn.execute("SELECT name FROM first_pages WHERE domain = ? OR domain = '' ORDER BY name", (dom,))]
        names.append([control.EXAM_NAMES.get(dom, dom) if dom else "Any exam", " | ".join(fmts), " | ".join(batch), " | ".join(subs), " | ".join(fps) or "Simple first page"])
        if batch and subs and len(examples) < 2:
            day = today + timedelta(days=(7 - today.weekday()) % 7 + 7 + 3 * len(examples))  # a weekday or two ahead
            examples.append([f"Unit test {len(examples) + 1}", day.strftime("%d-%m-%Y"), batch[0], fmts[0], " | ".join(subs),
                             "3 hours", "Weekly test", (day - timedelta(days=2)).strftime("%d-%m-%Y"), fps[0] if fps else ""])
    guide = [["How to fill in the Schedule sheet"],
             ["One row is one exam. Copy the names exactly from the Names to use sheet."],
             ["batches and subjects: several names go in one cell, separated by |. Subjects go in the order they appear in the paper."],
             ["date and papers due by: write them like 15-01-2027. Left empty, the papers are due two days before the exam."],
             ["duration, type of test and first page can be left empty."],
             ["Upload the sheet again after changing it: an exam with the same name and batches is updated, not made twice."],
             ["Delete the two example rows before you upload."]]
    return sheets.write_xlsx([("Schedule", [SHEET_HEADINGS] + examples, [18, 12, 22, 16, 34, 10, 14, 13, 16]),
                              ("Names to use", names, [12, 26, 34, 40, 26]),
                              ("How to fill it in", guide, [110])])


def list_exams(conn, today=None, domains=None):
    """Every exam, or (domains given) the exams of those exam domains."""
    rows = conn.execute(f"SELECT e.*, {BATCH_NAMES} AS batch_name, t.name AS template_name, t.spec AS template_spec FROM exams e "
                        "JOIN templates t ON t.id = e.template_id "
                        "ORDER BY e.exam_date DESC, e.id DESC").fetchall()
    if domains is not None:
        rows = [r for r in rows if r["domain"] in domains]
    return [exam_json(conn, r, today) for r in rows]


def teacher_exams(conn, teacher_id, today=None, past_days=14, everything=False, own=False):
    """The exam sections a person may make the paper for (permission generate on the bank, or its exam admin), from
    two weeks ago onwards (soonest first). own: only the sections given to them (generate on the bank, or its own
    teacher), not those they reach as an exam admin."""
    today = today or control.today_ist()
    since = date.fromordinal(today.toordinal() - past_days).isoformat()
    out = []
    mine = ("(w.id IN (SELECT workspace_id FROM grants WHERE user_id = ? AND perm = 'generate') OR w.teacher_id = ? "
            "OR w.exam IN (SELECT exam FROM exam_admins WHERE user_id = ?))")
    if own:
        mine = "(w.id IN (SELECT workspace_id FROM grants WHERE user_id = ? AND perm = 'generate') OR w.teacher_id = ? OR ? IS NULL)"
    elif everything:  # the head admin may make every section's paper
        mine = "(? IS NOT NULL OR ? IS NOT NULL OR ? IS NOT NULL)"
    for s in conn.execute(SECTION_SELECT.replace("SELECT s.*", f"SELECT s.*, e.name AS exam_name, e.exam_date, e.papers_due, e.template_id, e.layout, "
                                                 f"{BATCH_NAMES} AS batch, t.name AS template, t.spec AS template_spec")
                          .replace("FROM exam_sections s", "FROM exam_sections s JOIN exams e ON e.id = s.exam_id "
                                   "JOIN templates t ON t.id = e.template_id")
                          + f" WHERE {mine} AND e.exam_date >= ? ORDER BY e.exam_date, e.id", (teacher_id, teacher_id, teacher_id, since)):
        item = _section_json(conn, s)
        item.update(exam_id=s["exam_id"], exam=s["exam_name"], exam_date=s["exam_date"], batch=s["batch"],
                    template_id=s["template_id"], template=s["template"],
                    template_spec=json.loads(s["template_spec"]), layout=json.loads(s["layout"]) if s["layout"] else None,
                    preset=_preset_name(json.loads(s["template_spec"]), json.loads(s["layout"]) if s["layout"] else None),
                    days_left=(date.fromisoformat(s["exam_date"]) - today).days,
                    papers_due=s["papers_due"] or s["exam_date"],
                    due_days_left=(date.fromisoformat(s["papers_due"] or s["exam_date"]) - today).days,
                    batch_ids=[r[0] for r in conn.execute("SELECT batch_id FROM exam_batches WHERE exam_id = ?", (s["exam_id"],))])
        out.append(item)
    return out


def section_for_paper(conn, ws_id, section_id):
    """The section a teacher is making a paper for: it must be this workspace's and still open. Returns the
    exam's paper format id and its layout (the paper must use them)."""
    row = conn.execute("SELECT s.*, e.template_id, e.layout FROM exam_sections s JOIN exams e ON e.id = s.exam_id "
                       "WHERE s.id = ? AND s.workspace_id = ?", (int(section_id), ws_id)).fetchone()
    if not row:
        raise ExamError("That exam section is not one of this bank's.")
    if row["paper_id"]:
        raise ExamError("This exam section has already been submitted.")
    return row["template_id"], (json.loads(row["layout"]) if row["layout"] else None)


def check_submit(conn, paper):
    """Called before a paper is finalized: a section takes only one paper."""
    if not paper["exam_section_id"]:
        return
    row = conn.execute("SELECT paper_id FROM exam_sections WHERE id = ?", (paper["exam_section_id"],)).fetchone()
    if row and row["paper_id"] and row["paper_id"] != paper["id"]:
        raise ExamError("This exam section was already submitted with another paper. Finalize this one without the "
                        "exam, or ask the admin to return the section.")


def submit(conn, paper):
    """Called after a paper is finalized: it counts as submitted to the admin."""
    if not paper["exam_section_id"]:
        return
    sec = conn.execute(SECTION_SELECT + " WHERE s.id = ?", (paper["exam_section_id"],)).fetchone()
    if not sec:
        return
    conn.execute("UPDATE exam_sections SET paper_id = ?, submitted_at = strftime('%s','now') WHERE id = ?", (paper["id"], sec["id"]))
    exam = exam_row(conn, sec["exam_id"])
    left = conn.execute("SELECT COUNT(*) FROM exam_sections WHERE exam_id = ? AND paper_id IS NULL", (exam["id"],)).fetchone()[0]
    maker = conn.execute("SELECT u.name FROM users u JOIN papers p ON p.created_by = u.id WHERE p.id = ?", (paper["id"],)).fetchone()
    sent = False
    if not left and printers(conn, exam["id"]):  # the last subject is in: the full paper goes to the printing staff
        sent = bool(send_to_print(conn, exam["id"], {"id": None, "name": "The reviewer"}))
    for admin in access.admins_for(conn, sec["bank_exam"]):
        notify.add_in_app(conn, admin, f"{sec['subject']} is in for {exam['name']}",
                          f"{maker[0] if maker else 'The paper maker'} submitted. " + (
                              ("All sections are in and the full paper went to printing." if sent else
                               "All sections are in, but nobody has the print permission yet.") if not left
                              else f"{left} section{'s' if left != 1 else ''} still pending."),
                          f"#/admin/exams/{exam['id']}")


def return_section(conn, exam_id, section_id, reason=""):
    """The admin asks for a new paper: the section is pending again (the old paper stays finalized)."""
    sec = conn.execute(SECTION_SELECT + " WHERE s.id = ? AND s.exam_id = ?", (int(section_id), int(exam_id))).fetchone()
    if not sec:
        raise ExamError("Section not found.")
    if not sec["paper_id"]:
        raise ExamError("This section has not been submitted.")
    conn.execute("UPDATE exam_sections SET paper_id = NULL, submitted_at = NULL WHERE id = ?", (sec["id"],))
    exam = exam_row(conn, exam_id)
    if exam["sent_to_print_at"]:  # the paper changes: it goes back from printing until it is sent again
        conn.execute("UPDATE exams SET sent_to_print_at = NULL, sent_to_print_by = NULL WHERE id = ?", (exam["id"],))
        for uid in printers(conn, exam["id"]):
            notify.add_in_app(conn, uid, f"Do not print {exam['name']} yet",
                              f"The {sec['subject']} part is being remade. The admin will send the full paper again.", "#/")
    for uid in access.people_with(conn, sec["workspace_id"], "generate"):
        notify.add_in_app(conn, uid, f"{exam['name']}: please make a new {sec['subject']} paper",
                          (str(reason).strip()[:500] or "The admin returned your section.") + " Make and finalize a new paper for it.",
                          f"#/make/{sec['workspace_id']}")


def reorder(conn, exam_id, section_ids):
    exam_row(conn, exam_id)
    current = [r["id"] for r in conn.execute("SELECT id FROM exam_sections WHERE exam_id = ?", (int(exam_id),))]
    try:
        ids = [int(i) for i in section_ids]
    except (TypeError, ValueError):
        raise ExamError("Send the sections in their new order.")
    if sorted(ids) != sorted(current):
        raise ExamError("Send every section of the exam once.")
    for pos, sid in enumerate(ids):
        conn.execute("UPDATE exam_sections SET pos = ? WHERE id = ?", (pos, sid))


def assembled(conn, exam_id, library_visible=True):
    """One paper from the submitted sections, in subject order. Shaped like engine.paper_detail so the paper and
    print screens can show it: each subject's sections keep their headings (prefixed with the subject), question
    numbers run on because the screens count across sections, paragraphs and matrix questions are kept whole.
    Each section carries its subject, and the screens open each subject with a heading."""
    exam = exam_row(conn, exam_id)
    secs = sections(conn, exam_id)
    pending = [s["subject"] for s in secs if not s["paper_id"]]
    if not secs or pending:
        raise ExamError("Waiting for: " + ", ".join(pending) + "." if pending else "This exam has no sections.")
    out_sections, subjects, total = [], [], 0
    for s in secs:
        p = engine.paper_detail(conn, s["paper_id"], library_visible=library_visible)
        if p["status"] != "final":
            raise ExamError(f"The {s['subject']} paper is not final.")
        start = len(out_sections)
        for sec in p["sections"]:
            out_sections.append(dict(sec, subject=s["subject"]))  # the screens print a heading per subject
        subjects.append({"subject": s["subject"], "teacher": s["teacher"], "paper_id": s["paper_id"], "section_id": s["id"],
                         "marks": p["total_marks"], "first_section": start,
                         "questions": sum(len(x["items"]) for x in p["sections"])})
        total += p["total_marks"]
    return {"id": None, "exam_id": exam["id"], "title": exam["name"], "status": "final", "exam_date": exam["exam_date"],
            "duration": exam["duration"], "test_type": exam["test_type"], "first_page_id": exam["first_page_id"],
            "exam_domain": exam["domain"],
            "subject": ", ".join(x["subject"] for x in subjects), "batch": exam["batch_name"] or "", "topics": [],
            "sections": out_sections, "subjects": subjects, "total_marks": total, "notes": [],
            "library_hidden": not library_visible, "assembled": True}


# ----------------------------------------------------------------------------------------------
# Reminders
# ----------------------------------------------------------------------------------------------

def now_ist():
    return datetime.now(control.IST)


def _kind(days_left):
    if days_left < 0:
        return None
    if days_left <= 1:
        return "1d"
    if days_left <= 2:
        return "2d"
    if days_left <= 7:
        return "7d"
    return None


def run_reminders(conn, now=None, push_sender=None, smtp=None, base_url=""):
    """Send the reminders that are due now. Safe to call as often as you like. Returns what was sent:
    [{exam_id, user_id, kind, channels}]."""
    now = now or now_ist()
    if now.hour < REMINDER_HOUR:
        return []
    today = now.date()
    sent = []
    pending_rows = conn.execute(
        SECTION_SELECT.replace("SELECT s.*", f"SELECT s.*, e.name AS exam_name, e.exam_date, e.papers_due, e.domain, {BATCH_NAMES} AS batch")
        .replace("FROM exam_sections s", "FROM exam_sections s JOIN exams e ON e.id = s.exam_id")
        + " WHERE s.paper_id IS NULL AND e.exam_date >= ? ORDER BY e.exam_date, s.pos", (today.isoformat(),)).fetchall()
    by_exam = {}
    for r in pending_rows:
        by_exam.setdefault(r["exam_id"], []).append(r)
    for exam_id, rows in by_exam.items():
        admins = access.admins_for(conn, rows[0]["domain"] or rows[0]["bank_exam"])
        first = rows[0]
        due = first["papers_due"] or first["exam_date"]  # reminders count down to the papers due date
        days_left = (date.fromisoformat(due) - today).days
        kind = _kind(days_left)
        if days_left < 0:  # past the due date, the exam still ahead: one note that it is late
            kind = "late"
        if not kind:
            continue
        when = "tomorrow" if days_left == 1 else "today" if days_left == 0 else f"in {days_left} days"
        if first["papers_due"]:  # the reminder speaks of the due date, and names the exam day too
            t_title = (f"Late: the {first['exam_name']} papers were due on {due}" if kind == "late"
                       else f"Reminder: the {first['exam_name']} papers are due {when} ({due})")
            a_title = (f"{first['exam_name']} papers are late" if kind == "late" else f"{first['exam_name']} papers are due {when}")
            exam_line = f" The exam is on {first['exam_date']}."
        else:
            t_title = f"Reminder: {first['exam_name']} is {when} ({first['exam_date']})"
            a_title = f"{first['exam_name']} is {when}"
            exam_line = ""
        teachers = {}
        for r in rows:
            for uid in access.people_with(conn, r["workspace_id"], "generate"):
                teachers.setdefault(uid, []).append(r)
            # a draft waiting for review: its reviewers are reminded too
            if conn.execute("SELECT 1 FROM papers WHERE exam_section_id = ? AND status = 'draft' AND review_state = 'pending'",
                            (r["id"],)).fetchone():
                for uid in access.people_with(conn, r["workspace_id"], "review_papers"):
                    teachers.setdefault(uid, []).append(r)
        messages = []
        for teacher_id, mine in teachers.items():
            subjects = ", ".join(r["subject"] for r in mine)
            messages.append((teacher_id, kind,
                             t_title,
                             f"The {subjects} paper for {first['batch']} is not final yet. Make it, or review it if it waits "
                             "for you, so it reaches the admin for printing." + exam_line, f"#/make/{mine[0]['workspace_id']}"))
        waiting = "; ".join(f"{r['subject']} ({r['teacher'] or 'nobody can make it yet'})" for r in rows)
        for admin in admins:
            messages.append((admin, kind + "_summary", f"{a_title}: {len(rows)} section"
                             f"{'s' if len(rows) != 1 else ''} missing", f"Still waiting for: {waiting}.", f"#/admin/exams/{exam_id}"))
        for user_id, k, title, body, link in messages:
            # claim the reminder and add the in-app note in one transaction: a second run finds the row and skips
            with conn:
                cur = conn.execute("INSERT OR IGNORE INTO reminder_log (exam_id, user_id, kind, sent_on, channels) "
                                   "VALUES (?, ?, ?, ?, 'app')", (exam_id, user_id, k, today.isoformat()))
                if not cur.rowcount:
                    continue
                notify.add_in_app(conn, user_id, title, body, link)
            # web push, else e-mail, outside the transaction (they reach other machines)
            channels = ["app"]
            if notify.send_push(conn, user_id, {"title": title, "body": body, "link": link}, push_sender):
                channels.append("push")
            else:
                email = conn.execute("SELECT email FROM users WHERE id = ?", (user_id,)).fetchone()["email"]
                if email and notify.send_email(email, title, body + (f"\n\n{base_url}/{link}" if base_url else ""), smtp):
                    channels.append("email")
            with conn:
                conn.execute("UPDATE reminder_log SET channels = ? WHERE exam_id = ? AND user_id = ? AND kind = ?",
                             (",".join(channels), exam_id, user_id, k))
            sent.append({"exam_id": exam_id, "user_id": user_id, "kind": k, "channels": channels})
    sent += _print_reminders(conn, today, push_sender, smtp, base_url)
    return sent


def _print_reminders(conn, today, push_sender=None, smtp=None, base_url=""):
    """Two days (or one) before an exam whose sections are all in but that has not gone to printing: the admins are
    asked to send it."""
    out = []
    for e in conn.execute(f"SELECT e.*, {BATCH_NAMES} AS batch_name FROM exams e WHERE e.sent_to_print_at IS NULL "
                          "AND e.exam_date >= ?", (today.isoformat(),)).fetchall():
        days_left = (date.fromisoformat(e["exam_date"]) - today).days
        if days_left > 2:
            continue
        secs = conn.execute("SELECT paper_id, workspace_id FROM exam_sections WHERE exam_id = ?", (e["id"],)).fetchall()
        if not secs or any(s["paper_id"] is None for s in secs):
            continue  # the missing-section reminders cover it
        domain = e["domain"] or conn.execute("SELECT exam FROM workspaces WHERE id = ?", (secs[0]["workspace_id"],)).fetchone()[0]
        kind = "print_" + ("1d" if days_left <= 1 else "2d")
        for uid in access.admins_for(conn, domain):
            with conn:
                cur = conn.execute("INSERT OR IGNORE INTO reminder_log (exam_id, user_id, kind, sent_on, channels) "
                                   "VALUES (?, ?, ?, ?, 'app')", (e["id"], uid, kind, today.isoformat()))
                if not cur.rowcount:
                    continue
                title = f"Send {e['name']} to printing"
                body = f"Every section is in and the exam is {'tomorrow' if days_left == 1 else 'today' if days_left == 0 else 'in 2 days'}."
                notify.add_in_app(conn, uid, title, body, f"#/admin/exams/{e['id']}")
            notify.send_push(conn, uid, {"title": title, "body": body, "link": f"#/admin/exams/{e['id']}"}, push_sender)
            out.append({"exam_id": e["id"], "user_id": uid, "kind": kind, "channels": ["app"]})
    return out


def reminder_pass(now=None, base_url=""):
    """One round over every institute whose licence is active (the read-only week cannot make papers, so it gets
    no reminders). Each institute's file is opened on its own. Returns {slug: number sent}."""
    import tenancy  # late imports: only the server and the tool need these
    import db
    cc = control.connect()
    try:
        control.init(cc)
        slugs = [r["slug"] for r in cc.execute("SELECT slug FROM institutes")]
        active = [s for s in slugs if control.institute(cc, s)["licence"]["state"] == "active"]
    finally:
        cc.close()
    out = {}
    for slug in active:
        if not tenancy.exists(slug):
            continue
        conn = tenancy.connect(slug)
        try:
            db.migrate(conn)
            out[slug] = len(run_reminders(conn, now=now, base_url=base_url))
            conn.commit()
        except Exception:  # one institute's problem must not stop the others
            import traceback
            traceback.print_exc()
        finally:
            conn.close()
    return out
