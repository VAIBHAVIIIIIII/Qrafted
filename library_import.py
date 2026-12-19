"""Filling the shared PYQ library from the owner's page: an official past-paper PDF (read by Gemini in the
background, with the diagrams taken from the paper), or
an "Export questions" zip from a Qrafted bank.

A PDF takes minutes (Gemini reads three pages at a time on the free tier and rate limits are waited out), so it runs
as a job in a thread of the server. Each job keeps a small status file in data/library/jobs/; the owner's page polls
it. A question goes into the library only when it is complete (topic, answer, and its diagram when it needs one);
the rest are listed in the job's report so they can be added by hand with "Add a question".
"""
import io
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import traceback
import zipfile

import ai
import engine
import imports
import library
import syllabus
import tenancy

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools"))
import load_pyq  # noqa: E402  (the command-line loader: splitting by subject, diagrams by question number)

INLINE = re.compile(r"\[\[fig:(\d+)(?:\|\d{1,3})?\]\]")
_lock = threading.Lock()
_running = set()


def jobs_dir():
    return os.path.join(tenancy.data_dir(), "library", "jobs")


def _job_path(job_id):
    return os.path.join(jobs_dir(), f"{job_id}.json")


def _save(job):
    os.makedirs(jobs_dir(), exist_ok=True)
    job["updated_at"] = time.time()
    tmp = _job_path(job["id"]) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(job, fh)
    os.replace(tmp, _job_path(job["id"]))


def list_jobs(limit=10):
    if not os.path.isdir(jobs_dir()):
        return []
    out = []
    for name in sorted(os.listdir(jobs_dir()), reverse=True):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(jobs_dir(), name), encoding="utf-8") as fh:
                job = json.load(fh)
        except (OSError, ValueError):
            continue
        if job.get("status") == "running" and job["id"] not in _running:
            job["status"] = "stopped"  # the server restarted while it was reading
            job["log"] = (job.get("log") or []) + ["Stopped when the server restarted. Upload the PDF again to finish."]
        out.append(job)
        if len(out) >= limit:
            break
    return out


# ----------------------------------------------------------------------------------------------
# Export zip
# ----------------------------------------------------------------------------------------------

def _entry_from_export(e, figs_dir, inline):
    """A library entry from one question of questions.json."""
    out = {k: e.get(k) for k in ("type", "difficulty", "question", "options", "answer", "solution", "left", "right",
                                 "figure", "solution_figure", "source_ref", "topic")}
    text = str(out.get("question") or "")
    tokens = INLINE.findall(text)
    if tokens and not out.get("figure") and inline.get(tokens[0]):
        out["figure"] = inline[tokens[0]]  # the library keeps one diagram per question: the first placed one
    out["question"] = INLINE.sub("", text).strip()
    for k in ("figure", "solution_figure"):
        if out.get(k) and not os.path.isfile(os.path.join(figs_dir, os.path.basename(out[k]))):
            out[k] = ""
    return out


def load_export_zip(data, defaults):
    """Load an "Export questions" zip. defaults: subject, exams, year, source_ref, shift for what the file leaves out.
    Returns {"added", "duplicates", "errors": [{"row", "error"}]}."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data or b""))
    except zipfile.BadZipFile:
        raise library.LibraryError("That is not a .zip file. Use the file that \"Export questions\" gives.")
    names = zf.namelist()
    main = next((n for n in names if n.endswith("questions.json")), None)
    if not main or sum(i.file_size for i in zf.infolist()) > 300 * 1024 * 1024:
        raise library.LibraryError("This .zip has no questions.json, so it is not a Qrafted export.")
    try:
        banks = json.loads(zf.read(main).decode("utf-8"))
    except ValueError:
        raise library.LibraryError("The questions.json in this file is damaged.")
    if not isinstance(banks, list):
        raise library.LibraryError("This export has no questions.")
    folder = os.path.dirname(main)
    total = {"added": 0, "duplicates": 0, "errors": []}
    with tempfile.TemporaryDirectory() as tmp:
        prefix = (folder + "/" if folder else "") + "figures/"
        for n in names:  # only plain file names inside figures/
            base = os.path.basename(n)
            if n.startswith(prefix) and base and base == n[len(prefix):] and not base.startswith("."):
                with open(os.path.join(tmp, base), "wb") as fh:
                    fh.write(zf.read(n))
        entries = []
        for bank in banks:
            if not isinstance(bank, dict):
                continue
            meta = {"subject": syllabus.master_subject(bank.get("subject")) or defaults.get("subject")}
            if str(bank.get("exam") or "") in library.EXAM_BITS and not defaults.get("exams"):
                meta["exams"] = bank["exam"]
            for q in bank.get("questions") or []:
                entries.append(dict(_entry_from_export(q, tmp, q.get("inline_figures") or {}), **meta))
            for p in bank.get("paragraphs") or []:
                inline = p.get("inline_figures") or {}
                entries.append(dict({"text": INLINE.sub("", str(p.get("text") or "")).strip(), "topic": p.get("topic"),
                                     "figure": p.get("figure") if p.get("figure") and os.path.isfile(os.path.join(tmp, os.path.basename(p["figure"]))) else "",
                                     "questions": [_entry_from_export(m, tmp, m.get("inline_figures") or inline) for m in p.get("questions") or []]}, **meta))
        if not entries:
            raise library.LibraryError("This export has no questions.")
        lconn = library.open_rw()
        try:
            res = library.load_entries(lconn, entries, defaults, tmp)
        finally:
            lconn.close()
    total.update(added=res["added"], duplicates=res["duplicates"],
                 errors=[{"row": e["n"], "error": e["error"]} for e in res["errors"][:200]])
    return total


# ----------------------------------------------------------------------------------------------
# Official paper PDF (background job)
# ----------------------------------------------------------------------------------------------

def start_pdf_job(data, opts):
    """opts: exams (list), year, source_ref, shift, subject ('' = split the paper by subject). Returns the job."""
    if not data.startswith(b"%PDF"):
        raise library.LibraryError("That file is not a PDF.")
    if not ai.enabled():
        raise library.LibraryError("Reading with AI is not switched on yet. Add the AI key to the server settings (docs/DEPLOY.md) and restart.")
    if not opts.get("exams"):
        raise library.LibraryError("Say which exam the paper is from.")
    if not shutil.which("pdftotext") or not shutil.which("pdftohtml"):
        raise library.LibraryError("Reading a PDF needs poppler-utils on the server: sudo apt install -y poppler-utils")
    job_id = time.strftime("%Y%m%d-%H%M%S") + "-" + os.urandom(3).hex()
    os.makedirs(jobs_dir(), exist_ok=True)
    pdf = os.path.join(jobs_dir(), f"{job_id}.pdf")
    with open(pdf, "wb") as fh:
        fh.write(data)
    job = {"id": job_id, "status": "running", "name": opts.get("source_ref") or opts.get("filename") or "PDF",
           "started_at": time.time(), "added": 0, "duplicates": 0, "left": [], "log": ["Waiting to start."]}
    _save(job)
    with _lock:
        _running.add(job_id)
    threading.Thread(target=_run_pdf_job, args=(job, pdf, dict(opts)), daemon=True, name=f"pyq-{job_id}").start()
    return job


def _run_pdf_job(job, pdf, opts):
    log = lambda m: (job["log"].append(m), job.__setitem__("log", job["log"][-60:]), _save(job))  # noqa: E731
    try:
        read_pdf_into_library(pdf, opts, job, log)
        job["status"] = "done"
        log(f"Finished: {job['added']} added, {job['duplicates']} already there, {len(job['left'])} need adding by hand.")
    except Exception as exc:  # the job's report is the only place an error can go
        traceback.print_exc()
        job["status"] = "failed"
        log(f"Stopped: {exc}")
    finally:
        with _lock:
            _running.discard(job["id"])
        try:
            os.remove(pdf)
        except OSError:
            pass
        _save(job)


def _extract(subject_name, topic_names, data, log, label):
    for attempt in range(1, 30):
        try:
            return ai.extract_questions(subject_name, topic_names, "application/pdf", data)
        except ai.AiError as exc:
            text = str(exc)
            if "RECITATION" in text or "blocked" in text.lower():
                log(f"{label}: we could not read these pages; add them by hand.")
                return {"questions": [], "answer_key": []}
            if "rate limit" in text.lower() or "HTTP 5" in text or "reach" in text.lower():
                wait = min(60 * attempt, 600)
                log(f"{label}: waiting {wait}s ({text})")
                time.sleep(wait)
                continue
            raise
    raise library.LibraryError("Gave up after repeated rate limits. Upload the PDF again later.")


def _chunks(part):
    from pypdf import PdfReader, PdfWriter
    reader = PdfReader(io.BytesIO(part))
    out = []
    for start in range(0, len(reader.pages), imports.PAGES_PER_CHUNK):
        w = PdfWriter()
        for i in range(start, min(start + imports.PAGES_PER_CHUNK, len(reader.pages))):
            w.add_page(reader.pages[i])
        buf = io.BytesIO()
        w.write(buf)
        out.append(buf.getvalue())
    return out


def read_pdf_into_library(pdf, opts, job, log, extract=None):
    """Split the paper by subject, have Gemini read each part, attach the diagrams and load what is complete."""
    extract = extract or _extract
    exams = list(opts["exams"])
    texts = load_pyq.page_texts(pdf)
    subject = syllabus.master_subject(opts.get("subject"))
    parts = [(subject, 1, len(texts), {})] if subject else load_pyq.auto_split(texts)
    if not subject and len({p[0] for p in parts}) != len(parts):
        raise library.LibraryError("Two parts of the paper looked like the same subject. Upload one subject at a time.")
    log("Parts: " + ", ".join(f"{s} pages {a}-{b}" for s, a, b, _ in parts))
    master = syllabus.load()
    lconn = library.open_rw()
    try:
        for sub, a, b, _ in parts:
            part = load_pyq.cut(pdf, a, b)
            topics = [t for k, t in sorted(master["topics"].items(), key=lambda kv: kv[1]["pos"])
                      if t["subject"] == sub and set(t["exams"]) & set(exams)]
            by_name = {t["name"].lower(): t["key"] for t in topics}
            rows, key = [], {}
            chunks = _chunks(part)
            for i, data in enumerate(chunks):
                res = extract(master["subjects"][sub]["name"], [t["name"] for t in topics], data, log, f"{sub} part {i + 1}/{len(chunks)}")
                found = res.get("questions") or []
                for e in res.get("answer_key") or []:
                    if isinstance(e, dict) and e.get("number"):
                        key[str(e["number"]).strip()] = e
                for r in found:
                    r["_chunk"] = i
                rows += found
                log(f"{sub} part {i + 1}/{len(chunks)}: {len(found)} questions")
            pics, words = load_pyq.diagrams_by_question(part)
            _load_rows(lconn, sub, rows, key, pics, words, by_name, exams, opts, job, log)
    finally:
        lconn.close()


def _load_rows(lconn, sub, rows, key, pics, words, by_name, exams, opts, job, log):
    meta = {"subject": sub, "exams": ",".join(exams), "year": opts.get("year"), "source_ref": opts.get("source_ref") or "",
            "shift": opts.get("shift") or ""}
    with tempfile.TemporaryDirectory() as figs:
        def figure_for(number, needs):
            found = pics.get(number) or []
            if not needs or not found:
                return "", False
            whole = False  # a plain import: the picture is the question's diagram
            data = max(found, key=lambda p: len(p[0]))[0]  # the library keeps one picture: the largest
            name = f"{len(os.listdir(figs))}.img"
            with open(os.path.join(figs, name), "wb") as fh:
                fh.write(data)
            return name, whole

        def entry_of(r):
            number = str(r.get("number") or "").strip().lstrip("Qq.").strip()
            left, right = r.get("left") or [], r.get("right") or []
            qtype = engine.QTYPE_ALIASES.get(str(r.get("qtype") or "").lower()) or (
                "matrix" if left and right else "mcq_single" if any(r.get("options") or []) else "numerical")
            answer = imports._clean_answer(str(r.get("answer") or ""), qtype, len(left), len(right))
            k = key.get(number)
            if not answer and k and k.get("answer"):
                answer = imports._clean_answer(str(k["answer"]), qtype, len(left), len(right))
                if not answer and qtype == "mcq_single":
                    multi = imports._clean_answer(str(k["answer"]), "mcq_multi")
                    if multi:
                        qtype, answer = "mcq_multi", multi
            fig, whole = figure_for(number, r.get("has_figure"))
            e = {"qtype": qtype, "text": r.get("text") or "", "options": r.get("options") or ["", "", "", ""],
                 "left": left, "right": right, "answer": answer,
                 "solution": r.get("solution") or (k or {}).get("solution") or "",
                 "difficulty": engine.DIFFICULTY_ALIASES.get(str(r.get("difficulty") or "").lower()) or 2,
                 "topic": by_name.get(str(r.get("topic") or "").lower(), ""), "figure": fig, "figure_whole": whole}
            missing = ("no answer" if not answer else
                       "its diagram was not found in the paper" if r.get("has_figure") and not fig else "")
            return number, e, missing

        singles, groups = [], {}
        for r in rows:
            if r.get("passage"):
                groups.setdefault((r["_chunk"], r.get("passage_key") or r["passage"][:40]), []).append(r)
            else:
                singles.append(r)
        for r in singles:
            number, e, missing = entry_of(r)
            _add(lconn, dict(e, **meta), number, missing, figs, job, sub)
        for members in groups.values():
            built = [entry_of(m) for m in members]
            missing = "; ".join(f"Q{n}: {m}" for n, _, m in built if m)
            entry = dict(meta, text=members[0]["passage"], questions=[e for _, e, _ in built],
                         topic=next((e["topic"] for _, e, _ in built if e["topic"]), ""))
            _add(lconn, entry, ",".join(n for n, _, _ in built), missing, figs, job, sub)
        log(f"{sub}: {job['added']} added so far, {len(job['left'])} need adding by hand")


def _add(lconn, entry, number, missing, figs, job, sub):
    label = f"{sub} Q{number}" if number else f"{sub} (no number)"
    if missing:
        job["left"].append(f"{label}: {missing}")
        return
    try:
        with lconn:
            how, _ = (library.add_passage if entry.get("questions") else library.add_question)(lconn, entry, {}, figs)
            lconn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('loaded_at', ?)", (str(time.time()),))
        job["added" if how == "added" else "duplicates"] += 1
    except (library.LibraryError, Exception) as exc:  # noqa: B014  (one bad question never stops the paper)
        job["left"].append(f"{label}: {exc}")
