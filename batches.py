"""Batches: their exam tags, the cards on Banks and batches, adding several at once, and making an exam's
missing question banks in one go.

A batch has one main exam (batches.exam: whose exam admin looks after it) and may be tagged with more exams
(batch_exams, which always holds the main one too). The tags decide which exam admins see the batch, so a batch
tagged JEE Main and MHT CET can sit in exams and online tests of both."""
import json
import time
from datetime import date

import control
import syllabus


class BatchError(Exception):
    pass


def tags(conn):
    """{batch id: [exam codes]}, main exam first."""
    out = {}
    for b in conn.execute("SELECT id, exam FROM batches"):
        out[b["id"]] = [b["exam"]] if b["exam"] else []
    for r in conn.execute("SELECT batch_id, exam FROM batch_exams ORDER BY exam"):
        if r["batch_id"] in out and r["exam"] not in out[r["batch_id"]]:
            out[r["batch_id"]].append(r["exam"])
    return out


def batch_list(conn, visible=None):
    """id, name, main exam and tags, for pickers."""
    t = tags(conn)
    return [{"id": b["id"], "name": b["name"], "exam": b["exam"], "exams": t.get(b["id"], [])}
            for b in conn.execute("SELECT id, name, exam FROM batches ORDER BY exam, name")
            if visible is None or visible(b["id"], t.get(b["id"], []))]


def _clean_exams(values, allowed):
    out = []
    for v in values or []:
        v = str(v or "").strip().upper()
        if not v:
            continue
        if v not in allowed:
            raise BatchError(f"{control.EXAM_NAMES.get(v, v)} is not one of your institute's exams.")
        if v not in out:
            out.append(v)
    return out


def set_tags(conn, batch_id, exams):
    """Main exam = the current one if kept, else the first tag."""
    main = conn.execute("SELECT exam FROM batches WHERE id = ?", (batch_id,)).fetchone()["exam"]
    if exams and main not in exams:
        main = exams[0]
    if not exams:
        main = ""
    conn.execute("UPDATE batches SET exam = ? WHERE id = ?", (main, batch_id))
    conn.execute("DELETE FROM batch_exams WHERE batch_id = ?", (batch_id,))
    conn.executemany("INSERT INTO batch_exams (batch_id, exam) VALUES (?, ?)", [(batch_id, e) for e in exams])


def add_batches(conn, text, exams, allowed):
    """One batch per line. Names that already exist are skipped and reported."""
    exams = _clean_exams(exams, allowed)
    names, seen = [], set()
    for line in str(text or "").replace(",", "\n").split("\n"):
        n = " ".join(line.split())[:60]
        if n and n.lower() not in seen:
            seen.add(n.lower())
            names.append(n)
    if not names:
        raise BatchError("Type at least one batch name.")
    added, skipped = [], []
    for n in names:
        if conn.execute("SELECT 1 FROM batches WHERE name = ?", (n,)).fetchone():
            skipped.append(n)
            continue
        bid = conn.execute("INSERT INTO batches (name, exam) VALUES (?, ?)", (n, exams[0] if exams else "")).lastrowid
        set_tags(conn, bid, exams)
        added.append({"id": bid, "name": n})
    return {"added": added, "skipped": skipped}


def rename(conn, batch_id, name):
    name = " ".join(str(name or "").split())[:60]
    if not name:
        raise BatchError("Type the batch name.")
    other = conn.execute("SELECT id FROM batches WHERE name = ? AND id != ?", (name, batch_id)).fetchone()
    if other:
        raise BatchError("Another batch already has that name.")
    conn.execute("UPDATE batches SET name = ? WHERE id = ?", (name, batch_id))


def _has_table(conn, name):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone())


def cards(conn, batch_ids, writable=(), today=None):
    """What each batch card shows: tags, students, the next exam, papers made and the last online test."""
    today = (today or date.today()).isoformat()
    t = tags(conn)
    cbt = _has_table(conn, "students") and _has_table(conn, "cbt_attempts")
    out = []
    for b in conn.execute("SELECT id, name, exam FROM batches ORDER BY name"):
        if b["id"] not in batch_ids:
            continue
        bid = b["id"]
        card = {"id": bid, "name": b["name"], "exam": b["exam"], "exams": t.get(bid, []), "can_edit": bid in writable,
                "students": 0, "paused": 0, "sample": [], "last_test": None}
        nxt = conn.execute("SELECT e.id, e.name, e.exam_date FROM exams e JOIN exam_batches eb ON eb.exam_id = e.id "
                           "WHERE eb.batch_id = ? AND e.exam_date >= ? ORDER BY e.exam_date, e.id LIMIT 1", (bid, today)).fetchone()
        card["next_exam"] = ({"id": nxt["id"], "name": nxt["name"], "date": nxt["exam_date"],
                              "days_left": (date.fromisoformat(nxt["exam_date"]) - date.fromisoformat(today)).days} if nxt else None)
        card["upcoming"] = conn.execute("SELECT COUNT(*) FROM exams e JOIN exam_batches eb ON eb.exam_id = e.id "
                                        "WHERE eb.batch_id = ? AND e.exam_date >= ?", (bid, today)).fetchone()[0]
        card["exams_done"] = conn.execute("SELECT COUNT(*) FROM exams e JOIN exam_batches eb ON eb.exam_id = e.id "
                                          "WHERE eb.batch_id = ? AND e.exam_date < ?", (bid, today)).fetchone()[0]
        card["papers"] = conn.execute("SELECT COUNT(*) FROM paper_batches WHERE batch_id = ?", (bid,)).fetchone()[0]
        if cbt:
            card["students"], card["paused"] = conn.execute(
                "SELECT COALESCE(SUM(paused = 0), 0), COALESCE(SUM(paused = 1), 0) FROM students WHERE batch_id = ?", (bid,)).fetchone()
            card["sample"] = [{"roll": r["roll"], "name": r["name"]} for r in conn.execute(
                "SELECT roll, name FROM students WHERE batch_id = ? AND paused = 0 ORDER BY roll LIMIT 5", (bid,))]
            card["last_test"] = _last_test(conn, bid)
        out.append(card)
    return out


def _last_test(conn, bid):
    """The batch's latest online test that its students have submitted, with average and top marks."""
    last = conn.execute(
        "SELECT t.id, t.name, t.starts_at, t.max_marks, COUNT(a.id) AS taken, AVG(a.score) AS avg, MAX(a.score) AS top "
        "FROM cbt_tests t JOIN cbt_attempts a ON a.test_id = t.id JOIN students s ON s.id = a.student_id "
        "WHERE s.batch_id = ? AND a.submitted_at IS NOT NULL GROUP BY t.id ORDER BY t.starts_at DESC LIMIT 1", (bid,)).fetchone()
    if not last:
        return None
    return {"id": last["id"], "name": last["name"], "starts_at": last["starts_at"], "max_marks": last["max_marks"],
            "taken": last["taken"], "average": round(last["avg"], 1), "top": last["top"]}


def _subject_marks(conn, test, marks_json):
    """[{subject, score, max}] of one attempt, from the online test's own marking."""
    import cbt  # the online tests add-on
    try:
        _counts, subs = cbt._summary(cbt.items_of(conn, test["id"]), json.loads(test["layout"]), json.loads(marks_json or "{}"))
    except (KeyError, ValueError, TypeError, IndexError):
        return []
    return [{"subject": x["subject"], "score": x["score"], "max": x["max"]} for x in subs if x["max"]]


def _trend(points):
    """How the student is doing lately: the last three tests against the three before, in percent points."""
    vals = [p["percent"] for p in points if p.get("percent") is not None]
    if len(vals) < 2:
        return None
    if len(vals) <= 3:  # too few to average: the latest against the first
        change = round(vals[-1] - vals[0], 1)
    else:
        recent, before = vals[-3:], vals[-6:-3]
        change = round(sum(recent) / len(recent) - sum(before) / len(before), 1)
    return {"change": change, "way": "up" if change >= 3 else "down" if change <= -3 else "steady"}


def student_profile(conn, student_id, now=None):
    """One student's test record, online and on paper, for the exam admin (and the weekly parents meet): every test with marks,
    rank and subject marks, grouped by exam and type of test, with averages and the trend of each group."""
    now = time.time() if now is None else now
    st = conn.execute("SELECT s.id, s.roll, s.name, s.paused, s.batch_id, b.name AS batch FROM students s "
                      "JOIN batches b ON b.id = s.batch_id WHERE s.id = ?", (student_id,)).fetchone()
    if not st:
        return None
    events = []
    tests = conn.execute(
        "SELECT t.*, COALESCE(e.test_type, '') AS test_type FROM cbt_tests t LEFT JOIN exams e ON e.id = t.exam_id "
        "WHERE t.id IN (SELECT test_id FROM cbt_test_batches WHERE batch_id = ?) "
        "OR t.id IN (SELECT test_id FROM cbt_attempts WHERE student_id = ?) ORDER BY t.starts_at, t.id",
        (st["batch_id"], st["id"])).fetchall()
    for t in tests:
        mine = conn.execute("SELECT score, marks, submitted_at FROM cbt_attempts WHERE test_id = ? AND student_id = ?",
                            (t["id"], st["id"])).fetchone()
        over = t["starts_at"] + 60 * (t["duration_min"] + (t["entry_min"] or 0)) < now
        if not (mine and mine["submitted_at"]) and not over:
            continue  # not held yet, or still going on
        events.append({
            "key": "o" + str(t["id"]), "test_id": t["id"], "kind": "online", "name": t["name"], "starts_at": t["starts_at"],
            "domain": t["domain"], "test_type": t["test_type"] or "Online test", "max_marks": t["max_marks"] or 0,
            "all": [r[0] for r in conn.execute(
                "SELECT score FROM cbt_attempts WHERE test_id = ? AND submitted_at IS NOT NULL", (t["id"],))],
            "batch": [(sc, _subject_marks(conn, t, mj)) for sc, mj in conn.execute(
                "SELECT a.score, a.marks FROM cbt_attempts a JOIN students s ON s.id = a.student_id "
                "WHERE a.test_id = ? AND s.batch_id = ? AND a.submitted_at IS NOT NULL", (t["id"], st["batch_id"]))],
            "mine": (mine["score"], _subject_marks(conn, t, mine["marks"])) if mine and mine["submitted_at"] else None})
    if _has_table(conn, "paper_tests"):
        import papermarks
        events += papermarks.events(conn, st["batch_id"], st["id"])
    events.sort(key=lambda e: (e["starts_at"], e["kind"] == "online", e["test_id"]))
    rows = []
    subj, batch_subj = {}, {}
    for t in events:
        all_scores = t["all"]
        batch_scores = [sc for sc, _ in t["batch"]]
        mx = t["max_marks"]
        row = {"key": t["key"], "test_id": t["test_id"], "kind": t["kind"], "name": t["name"], "starts_at": t["starts_at"],
               "domain": t["domain"], "test_type": t["test_type"], "max_marks": mx, "taken_by": len(all_scores),
               "batch_average": round(sum(batch_scores) / len(batch_scores), 1) if batch_scores else None,
               "batch_average_percent": round(100 * sum(batch_scores) / len(batch_scores) / mx, 1) if batch_scores and mx else None,
               "top": max(all_scores) if all_scores else None}
        # the batch's subject averages in this test, to set the student's subject marks against
        bsub = {}
        for _sc, subs in t["batch"]:
            for x in subs:
                v = bsub.setdefault(x["subject"], [0.0, 0.0, 0])
                v[0] += x["score"]
                v[1] += x["max"]
                v[2] += 1
        row["batch_subjects"] = {k: round(100 * v[0] / v[1], 1) for k, v in bsub.items() if v[1]}
        for k, v in bsub.items():
            agg = batch_subj.setdefault(k, [0.0, 0.0])
            agg[0] += v[0]
            agg[1] += v[1]
        if t["mine"]:
            sc, mysubs = t["mine"]
            below = sum(1 for x in batch_scores if x < sc)
            same = sum(1 for x in batch_scores if x == sc)
            row.update(absent=False, score=sc, percent=round(100 * sc / mx, 1) if mx else None,
                       rank=1 + sum(1 for x in all_scores if x > sc), subjects=mysubs,
                       batch_rank=1 + sum(1 for x in batch_scores if x > sc), batch_taken=len(batch_scores),
                       percentile=round(100 * (below + 0.5 * same) / len(batch_scores), 1) if batch_scores else None)
            for x in mysubs:
                a = subj.setdefault(x["subject"], [0.0, 0.0])
                a[0] += x["score"]
                a[1] += x["max"]
        else:
            row.update(absent=True, score=None, percent=None, rank=None, subjects=[], batch_rank=None,
                       batch_taken=len(batch_scores), percentile=None)
        rows.append(row)
    groups = {}
    for r in rows:
        groups.setdefault((r["domain"], r["test_type"]), []).append(r)
    out_groups = []
    for (dom, typ), items in groups.items():
        taken = [r for r in items if not r["absent"]]
        pc = [r["percent"] for r in taken if r["percent"] is not None]
        out_groups.append({"domain": dom, "test_type": typ, "tests": items, "taken": len(taken), "missed": len(items) - len(taken),
                           "average": round(sum(pc) / len(pc), 1) if pc else None, "best": max(pc) if pc else None,
                           "trend": _trend(taken)})
    taken = [r for r in rows if not r["absent"]]
    pc = [r["percent"] for r in taken if r["percent"] is not None]
    subjects = [{"subject": k, "percent": round(100 * v[0] / v[1], 1),
                 "batch_percent": round(100 * batch_subj[k][0] / batch_subj[k][1], 1) if batch_subj.get(k, [0, 0])[1] else None}
                for k, v in subj.items() if v[1]]
    subjects.sort(key=lambda x: -x["percent"])
    return {"student": {"id": st["id"], "roll": st["roll"], "name": st["name"], "paused": bool(st["paused"]),
                        "batch_id": st["batch_id"], "batch": st["batch"]},
            "taken": len(taken), "missed": len(rows) - len(taken),
            "average": round(sum(pc) / len(pc), 1) if pc else None, "trend": _trend(taken),
            "subjects": subjects, "groups": out_groups, "tests": rows}


def exam_subjects(conn, exam_codes):
    """{exam: [subject ids]}: the master subjects of each exam's syllabus that the institute has, then its custom
    subjects (which any exam may use)."""
    rows = conn.execute("SELECT id, master_key FROM subjects ORDER BY name").fetchall()
    out = {}
    for e in exam_codes:
        keys = set(syllabus.subjects_for([e]))
        out[e] = [r["id"] for r in rows if r["master_key"] in keys] + [r["id"] for r in rows if not r["master_key"]]
    return out


def make_missing_banks(conn, exam):
    """A bank for every master subject of the exam that has none yet. Returns the subjects made."""
    keys = set(syllabus.subjects_for([exam]))
    made = []
    for s in conn.execute("SELECT id, name, master_key FROM subjects WHERE master_key IS NOT NULL ORDER BY name").fetchall():
        if s["master_key"] not in keys:
            continue
        if conn.execute("SELECT 1 FROM workspaces WHERE exam = ? AND subject_id = ?", (exam, s["id"])).fetchone():
            continue
        conn.execute("INSERT INTO workspaces (exam, subject_id) VALUES (?, ?)", (exam, s["id"]))
        made.append(s["name"])
    return made

