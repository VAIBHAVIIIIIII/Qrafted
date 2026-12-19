"""Dec 2026: NEET Biology becomes two banks, NEET Botany and NEET Zoology.

Runs once per institute, from syllabus.sync_institute, after the Botany and Zoology subjects and their topics exist.
The NEET Biology bank becomes the NEET Botany bank (same bank, so its papers, exams, people and uploads stay), a NEET
Zoology bank is made with the same people, and every question on a zoology topic moves there with its paragraph and
pictures. Exams still to come get a Zoology section next to the Botany one. Taught chapters and the institute's own
paper formats are copied across. MHT CET and the boards keep their Biology bank.
"""
import json
import os

DONE_KEY = "neet_split"


def _branch_of(master):
    """{biology topic key: 'botany' | 'zoology'} for every biology topic, NEET or not."""
    import syllabus
    names = {n.lower(): k for k, ns in syllabus.NEET_SPLIT.items() for n in ns}
    return {key: names[t["name"].lower()] for key, t in master["topics"].items()
            if t["subject"] == "biology" and t["name"].lower() in names}


def run(conn, exams, by_key, master):
    """Split the institute's NEET Biology bank. Returns the number of questions moved to Zoology (0 when there was
    nothing to do). Safe to call again: it runs once."""
    if "NEET" not in exams or conn.execute("SELECT 1 FROM meta WHERE key = ?", (DONE_KEY,)).fetchone():
        return 0
    bio, bot, zoo = by_key.get("biology"), by_key.get("botany"), by_key.get("zoology")
    moved = 0
    if bio and bot and zoo:
        for ws in conn.execute("SELECT * FROM workspaces WHERE exam = 'NEET' AND subject_id = ?", (bio,)).fetchall():
            moved += _split_bank(conn, ws, bio, bot, zoo, master)
        _copy_taught(conn, bio, {"botany": bot, "zoology": zoo}, master)
        import syllabus
        if "biology" not in syllabus.subjects_for(exams, master) and _drop_if_unused(conn, bio):
            by_key.pop("biology", None)
    _split_formats(conn)
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, '1')", (DONE_KEY,))
    return moved


def _split_bank(conn, ws, bio, bot, zoo, master):
    import syllabus
    branch_of = _branch_of(master)
    sid_of = {"botany": bot, "zoology": zoo}
    bot_ws = conn.execute("SELECT id FROM workspaces WHERE exam = 'NEET' AND subject_id = ?", (bot,)).fetchone()
    if bot_ws:
        bot_ws = bot_ws["id"]
    else:  # the Biology bank itself becomes the Botany bank
        conn.execute("UPDATE workspaces SET subject_id = ? WHERE id = ?", (bot, ws["id"]))
        bot_ws = ws["id"]
    zoo_ws = conn.execute("SELECT id FROM workspaces WHERE exam = 'NEET' AND subject_id = ?", (zoo,)).fetchone()
    zoo_ws = zoo_ws["id"] if zoo_ws else conn.execute(
        "INSERT INTO workspaces (exam, subject_id, teacher_id, batch_id) VALUES ('NEET', ?, ?, ?)",
        (zoo, ws["teacher_id"], ws["batch_id"])).lastrowid
    conn.execute("INSERT OR IGNORE INTO grants (user_id, workspace_id, perm) SELECT user_id, ?, perm FROM grants "
                 "WHERE workspace_id = ?", (zoo_ws, ws["id"]))
    if bot_ws != ws["id"]:
        conn.execute("INSERT OR IGNORE INTO grants (user_id, workspace_id, perm) SELECT user_id, ?, perm FROM grants "
                     "WHERE workspace_id = ?", (bot_ws, ws["id"]))
    ws_of = {bot: bot_ws, zoo: zoo_ws}

    mapping = {}  # old topic id -> (subject id, new topic id)

    def target(topic_id):
        if topic_id in mapping:
            return mapping[topic_id]
        t = conn.execute("SELECT * FROM topics WHERE id = ?", (topic_id,)).fetchone()
        if t is None or t["subject_id"] != bio:
            out = (t["subject_id"] if t else bot, topic_id)
        elif t["kind"] == "unsorted":
            out = (bot, syllabus.unsorted_topic(conn, bot))
        elif t["kind"] == "master" and t["master_key"] in branch_of:
            sid = sid_of[branch_of[t["master_key"]]]
            row = conn.execute("SELECT id FROM topics WHERE subject_id = ? AND master_key = ?", (sid, t["master_key"])).fetchone()
            if row is None:  # a biology topic NEET does not have: kept, but it cannot be picked
                m = master["topics"][t["master_key"]]
                row = {"id": conn.execute(
                    "INSERT INTO topics (subject_id, name, kind, master_key, chapter, exams, active, pos) "
                    "VALUES (?, ?, 'master', ?, ?, ?, 0, ?)",
                    (sid, m["name"], t["master_key"], m["chapter"], ",".join(m["exams"]), m["pos"])).lastrowid}
            out = (sid, row["id"])
        else:  # the institute's own topic: Botany gets a topic of the same name (it can be moved later)
            row = conn.execute("SELECT id FROM topics WHERE subject_id = ? AND name = ?", (bot, t["name"])).fetchone()
            if row is None:
                row = {"id": conn.execute(
                    "INSERT INTO topics (subject_id, name, kind, chapter, exams, active, pos) VALUES (?, ?, 'custom', ?, ?, ?, ?)",
                    (bot, t["name"], t["chapter"], t["exams"], t["active"], t["pos"])).lastrowid}
            out = (bot, row["id"])
        mapping[topic_id] = out
        return out

    figs = {}  # figure id -> new workspace
    passage_ws = {}
    for p in conn.execute("SELECT id, topic_id, figure_id FROM passages WHERE workspace_id = ?", (ws["id"],)).fetchall():
        sid, tid = target(p["topic_id"])
        passage_ws[p["id"]] = (ws_of[sid], sid, tid)
        conn.execute("UPDATE passages SET workspace_id = ?, topic_id = ? WHERE id = ?", (ws_of[sid], tid, p["id"]))
        if p["figure_id"]:
            figs[p["figure_id"]] = ws_of[sid]
    moved = 0
    for q in conn.execute("SELECT id, topic_id, passage_id, text_key, figure_id, solution_figure_id FROM questions "
                          "WHERE workspace_id = ?", (ws["id"],)).fetchall():
        sid, tid = target(q["topic_id"])
        if q["passage_id"] in passage_ws:
            new_ws, psid, ptid = passage_ws[q["passage_id"]]
            if sid != psid:
                sid, tid = psid, ptid
        new_ws = ws_of[sid]
        if new_ws != ws["id"] and conn.execute("SELECT 1 FROM questions WHERE workspace_id = ? AND text_key = ?",
                                               (new_ws, q["text_key"])).fetchone():
            continue  # already in that bank: left where it was
        conn.execute("UPDATE questions SET workspace_id = ?, topic_id = ? WHERE id = ?", (new_ws, tid, q["id"]))
        moved += new_ws == zoo_ws
        for f in (q["figure_id"], q["solution_figure_id"]):
            if f:
                figs[f] = new_ws
        for extra in conn.execute("SELECT topic_id FROM question_topics WHERE question_id = ?", (q["id"],)).fetchall():
            esid, etid = target(extra["topic_id"])
            conn.execute("DELETE FROM question_topics WHERE question_id = ? AND topic_id = ?", (q["id"], extra["topic_id"]))
            if esid == sid and etid != tid:
                conn.execute("INSERT OR IGNORE INTO question_topics (question_id, topic_id) VALUES (?, ?)", (q["id"], etid))
    _move_figures(conn, figs)

    # papers stay in the Botany bank; their topic ids follow the topics
    remap = {old: new for old, (_, new) in mapping.items()}
    for p in conn.execute("SELECT id, topic_ids FROM papers WHERE workspace_id = ?", (ws["id"],)).fetchall():
        try:
            ids = json.loads(p["topic_ids"])
            conn.execute("UPDATE papers SET topic_ids = ? WHERE id = ?",
                         (json.dumps(list(dict.fromkeys(remap.get(int(i), int(i)) for i in ids))), p["id"]))
        except (TypeError, ValueError):
            pass
        for old, new in remap.items():
            conn.execute("UPDATE paper_items SET topic_id = ? WHERE paper_id = ? AND topic_id = ?", (new, p["id"], old))
            conn.execute("UPDATE paper_replacements SET topic_id = ? WHERE paper_id = ? AND topic_id = ?", (new, p["id"], old))

    # exams still to come get a Zoology section right after the Botany one
    import control
    today = control.today_ist().isoformat()
    for s in conn.execute("SELECT s.id, s.exam_id, s.pos FROM exam_sections s JOIN exams e ON e.id = s.exam_id "
                          "WHERE s.workspace_id = ? AND s.paper_id IS NULL AND e.exam_date >= ?", (bot_ws, today)).fetchall():
        if conn.execute("SELECT 1 FROM exam_sections WHERE exam_id = ? AND workspace_id = ?", (s["exam_id"], zoo_ws)).fetchone():
            continue
        conn.execute("UPDATE exam_sections SET pos = pos + 1 WHERE exam_id = ? AND pos > ?", (s["exam_id"], s["pos"]))
        conn.execute("INSERT INTO exam_sections (exam_id, workspace_id, pos) VALUES (?, ?, ?)", (s["exam_id"], zoo_ws, s["pos"] + 1))
    return moved


def _move_figures(conn, figs):
    import figures
    for fid, new_ws in figs.items():
        row = conn.execute("SELECT workspace_id, ext FROM figures WHERE id = ?", (fid,)).fetchone()
        if not row or row["workspace_id"] == new_ws:
            continue
        old, new = figures.file_path(row["workspace_id"], fid, row["ext"]), figures.file_path(new_ws, fid, row["ext"])
        try:
            if os.path.exists(old):
                os.makedirs(os.path.dirname(new), exist_ok=True)
                os.replace(old, new)
        except OSError:
            continue  # the picture stays where it was and keeps working from there
        conn.execute("UPDATE figures SET workspace_id = ? WHERE id = ?", (new_ws, fid))


def _copy_taught(conn, bio, sids, master):
    """Chapters marked taught in Biology for NEET batches count in Botany and Zoology wherever that chapter is."""
    import syllabus
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'taught_chapters'").fetchone():
        return
    chapters = {k: {t["chapter"] for t in syllabus.topics_of(k, master)} for k in sids}
    rows = conn.execute("SELECT t.batch_id, t.chapter, t.marked_by, t.marked_at FROM taught_chapters t "
                        "JOIN batch_exams b ON b.batch_id = t.batch_id AND b.exam = 'NEET' WHERE t.subject_id = ?", (bio,)).fetchall()
    for r in rows:
        for k, sid in sids.items():
            if r["chapter"] in chapters[k]:
                conn.execute("INSERT OR IGNORE INTO taught_chapters (batch_id, subject_id, chapter, marked_by, marked_at) "
                             "VALUES (?, ?, ?, ?, ?)", (r["batch_id"], sid, r["chapter"], r["marked_by"], r["marked_at"]))


def _drop_if_unused(conn, bio):
    """With no bank, question or paragraph left on it (a NEET-only institute), the Biology subject goes."""
    used = conn.execute("SELECT 1 FROM workspaces WHERE subject_id = ? UNION ALL "
                        "SELECT 1 FROM questions q JOIN topics t ON t.id = q.topic_id WHERE t.subject_id = ? UNION ALL "
                        "SELECT 1 FROM passages p JOIN topics t ON t.id = p.topic_id WHERE t.subject_id = ? UNION ALL "
                        "SELECT 1 FROM question_topics x JOIN topics t ON t.id = x.topic_id WHERE t.subject_id = ? LIMIT 1",
                        (bio, bio, bio, bio)).fetchone()
    if used:
        return False
    conn.execute("DELETE FROM topics WHERE subject_id = ?", (bio,))
    conn.execute("DELETE FROM subjects WHERE id = ?", (bio,))
    return True


def _split_formats(conn):
    """The institute's own formats with a Biology change for NEET give Botany and Zoology the same change, each with
    half the questions."""
    for t in conn.execute("SELECT id, spec FROM templates").fetchall():
        try:
            spec = json.loads(t["spec"])
        except ValueError:
            continue
        subs = spec.get("subjects") if isinstance(spec, dict) else None
        if spec.get("builtin") or not isinstance(subs, dict) or "biology" not in subs:
            continue
        if spec.get("exams") and "NEET" not in spec["exams"]:
            continue
        if "botany" in subs or "zoology" in subs:
            continue
        rows = (subs["biology"] or {}).get("sections") or []
        for key in ("botany", "zoology"):
            subs[key] = {"sections": [dict(r, count=(r["count"] + (key == "botany")) // 2) if isinstance(r.get("count"), int)
                                      else dict(r) for r in rows]}
        if spec.get("exams") == ["NEET"] or spec.get("exam") == "NEET":
            subs.pop("biology", None)
        conn.execute("UPDATE templates SET spec = ? WHERE id = ?", (json.dumps(spec), t["id"]))
