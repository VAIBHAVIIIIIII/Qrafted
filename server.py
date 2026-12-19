"""Qrafted web server. Standard library only.

Run:  python3 server.py            (http://127.0.0.1:8000)
      python3 server.py --host 0.0.0.0 --port 8000   (to share on a network; put HTTPS in front)
"""
import argparse
import hashlib
import io
import json
import mimetypes
import os
import re
import secrets
import signal
import sys
import threading
import sqlite3
import time
import traceback
from datetime import date
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import access
import ai
import backups
import batches as batchmod
import cbt
import control
import devices
import exporter
import papermarks
import topicsview
import exams as exam_schedule
import db
import engine
import figures
import firstpages
import handover
import imports
import library
import library_import
import notify
import papernames
import patterns
import printing
import pyqdesk
import ratelimit
import readqueue
import syllabus
import tenancy
import webpush

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
SESSION_TTL = 12 * 3600
MAX_BODY = 8 * 1024 * 1024
RAW_MAX = imports.MAX_PDF_BYTES  # largest file upload (a PDF)
SECURE_COOKIE = os.environ.get("QRAFTED_SECURE") == "1"
# With QRAFTED_DOMAIN=prepbuddy.in, https://<code>.prepbuddy.in picks the institute. Without a subdomain the
# institute is QRAFTED_INSTITUTE, or the only institute on the server; sign-in asks only for username and password.
DEFAULT_INSTITUTE = (os.environ.get("QRAFTED_INSTITUTE") or "").strip().lower()
BASE_DOMAIN = (os.environ.get("QRAFTED_DOMAIN") or "").strip().lower().strip(".")
SESSION_COOKIE, OWNER_COOKIE, DEVICE_COOKIE = "sid", "osid", "did"


class ApiError(Exception):
    def __init__(self, status, message, code=None):
        super().__init__(message)
        self.status, self.message, self.code = status, message, code


class Ctx:
    def __init__(self, conn, user, body, query, raw=b"", institute=None):
        self.conn, self.user, self.body, self.query, self.raw = conn, user, body, query, raw
        self.institute = institute  # control.institute(...) of the request, or None
        self.cookie = None  # ("set", value) or ("clear", None)
        self.device_cookie = None  # the same for the "keep me signed in" cookie
        self.device_id = None  # the device this request came from, when its cookie checked out
        self.count_test = None  # (slug, exam, unit): a finished test to count for the monthly cap after saving
        self.ip, self.peer, self.forwarded = "", "", ""  # the client's address (for rate limits) and how it arrived


class Raw:
    """A file sent back as it is (an uploaded page, a figure or an export)."""
    def __init__(self, ctype, data, cache="private, no-store", disposition="inline"):
        self.ctype, self.data, self.cache, self.disposition = ctype, data, cache, disposition


ROUTES = []


class Route:
    def __init__(self, method, pattern, role, fn, raw, access, usage):
        self.method, self.pattern, self.role, self.fn, self.raw = method, re.compile("^" + pattern + "$"), role, fn, raw
        self.access, self.usage = access, usage
        self.source = pattern

    @property
    def features(self):
        return _FEATURE_OF.get((self.method, self.source))


# Which routes need which feature of the institute's tier (control.FEATURES). A route listed here works only when the
# institute has at least one of the features named; everything else (viewing banks, papers already made, printing,
# people, batches) works on every tier. Checked on the server for every request, like the licence.
FEATURE_ROUTES = {
    "questions": [
        ("POST", r"/api/ws/(\d+)/questions"), ("PUT", r"/api/ws/(\d+)/questions/(\d+)"),
        ("DELETE", r"/api/ws/(\d+)/questions/(\d+)"), ("POST", r"/api/ws/(\d+)/questions/delete"),
        ("POST", r"/api/ws/(\d+)/questions/(\d+)/error-bank"), ("POST", r"/api/ws/(\d+)/review"),
        ("POST", r"/api/ws/(\d+)/star"), ("POST", r"/api/ws/(\d+)/passages"), ("PUT", r"/api/ws/(\d+)/passages/(\d+)"),
        ("DELETE", r"/api/ws/(\d+)/passages/(\d+)"), ("POST", r"/api/ws/(\d+)/import"),
        ("POST", r"/api/ws/(\d+)/questions/topic"), ("POST", r"/api/ws/(\d+)/sort"), ("POST", r"/api/ws/(\d+)/restore"),
        ("POST", r"/api/ws/(\d+)/solution-draft"), ("POST", r"/api/ws/(\d+)/tag-difficulty"),
        ("GET", r"/api/ws/(\d+)/imports"), ("POST", r"/api/ws/(\d+)/imports"), ("POST", r"/api/imports/(\d+)/file"),
        ("POST", r"/api/imports/(\d+)/extract"), ("POST", r"/api/imports/(\d+)/read"),
        ("GET", r"/api/imports/(\d+)/progress"), ("GET", r"/api/imports/(\d+)"), ("GET", r"/api/imports/(\d+)/source/(\d+)"),
        ("GET", r"/api/imports/(\d+)/diagram-source/(\d+)"), ("POST", r"/api/imports/(\d+)/diagram-lasso"),
        ("POST", r"/api/imports/(\d+)/remove-auto-crop"), ("POST", r"/api/imports/(\d+)/save"),
        ("POST", r"/api/imports/(\d+)/skip"), ("DELETE", r"/api/imports/(\d+)"), ("POST", r"/api/ws/(\d+)/figures"),
        ("PUT", r"/api/figures/(\d+)/scale"), ("PUT", r"/api/figures/(\d+)/whole"), ("POST", r"/api/imports/(\d+)/figure"),
        ("POST", r"/api/ws/(\d+)/imports/bulk"), ("GET", r"/api/imports"), ("POST", r"/api/imports/save-clean"),
    ],
    "papers": [
        ("POST", r"/api/ws/(\d+)/generate"), ("POST", r"/api/papers/(\d+)/replace"),
        ("GET", r"/api/papers/(\d+)/items/(\d+)/candidates"), ("POST", r"/api/papers/(\d+)/finalize"),
        ("POST", r"/api/papers/(\d+)/request-review"), ("POST", r"/api/papers/(\d+)/review"),
        ("POST", r"/api/admin/exams"), ("POST", r"/api/admin/exams/import"), ("POST", r"/api/admin/exams/import-file"),
    ],
    "cbt": [
        ("GET", r"/api/admin/cbt"), ("POST", r"/api/admin/exams/(\d+)/cbt"), ("GET", r"/api/admin/cbt/(\d+)"),
        ("PUT", r"/api/admin/cbt/(\d+)"), ("POST", r"/api/admin/cbt/(\d+)/recopy"), ("DELETE", r"/api/admin/cbt/(\d+)"),
    ],
    "analysis": [
        ("GET", r"/api/admin/cbt/(\d+)/results"), ("GET", r"/api/admin/cbt/(\d+)/students/(\d+)"),
        ("GET", r"/api/admin/cbt/(\d+)/ranklist\.csv"), ("GET", r"/api/admin/students/(\d+)/profile"),
        ("GET", r"/api/admin/batches/(\d+)/paper-tests"), ("POST", r"/api/admin/batches/(\d+)/paper-tests"),
        ("GET", r"/api/admin/paper-tests/(\d+)"), ("PUT", r"/api/admin/paper-tests/(\d+)"),
        ("DELETE", r"/api/admin/paper-tests/(\d+)"),
    ],
    # students are needed for online tests and for paper-test marks alike
    ("cbt", "analysis"): [
        ("GET", r"/api/admin/students"), ("PUT", r"/api/admin/students/default-password"),
        ("POST", r"/api/admin/batches/(\d+)/default-password"), ("POST", r"/api/admin/students"),
        ("PUT", r"/api/admin/students/(\d+)"), ("POST", r"/api/admin/students/(\d+)/password"),
        ("DELETE", r"/api/admin/students/(\d+)"),
    ],
}
_FEATURE_OF = {(m, p): (k if isinstance(k, tuple) else (k,)) for k, pairs in FEATURE_ROUTES.items() for m, p in pairs}


def feature_check(inst, features):
    """Raise unless the institute's tier includes at least one of these features."""
    if features and inst and not control.has_feature(inst, *features):
        names = " or ".join(control.FEATURE_NAMES[f] for f in features)
        raise ApiError(403, f"{names} is not part of {inst['name']}'s plan. The institute admin can ask Qrafted to add it.",
                       code="feature_off")


def route(method, pattern, role="any", raw=False, access=None, usage=None):
    """role: None = public, 'any' or 'teacher' = signed in (the handler checks the bank permissions), 'admin' = the
    head admin or an exam admin (the handler checks the exam domain), 'head' = the head admin only, 'owner' =
    platform owner.
    raw=True: the request body is a file (bytes), not JSON.
    access: 'read' (allowed while the licence is read-only), 'write' (needs an active licence) or 'always'
    (sign in and out, own password). Defaults: GET is 'read', everything else 'write'.
    usage: a counter in control.db to add one to after the request succeeds."""
    def deco(fn):
        ROUTES.append(Route(method, pattern, role, fn, raw, access or ("read" if method == "GET" else "write"), usage))
        return fn
    return deco


# ----------------------------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------------------------

def need(body, key, label=None):
    value = body.get(key)
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ApiError(400, f"{label or key} is required.")
    return value.strip() if isinstance(value, str) else value


def question_json(r, extra_topics=None):
    keys = r.keys()
    return {"id": r["id"], "topic_id": r["topic_id"], "topic": r["topic"], "qtype": r["qtype"],
            "difficulty": r["difficulty"], "difficulty_auto": r["difficulty_auto"], "source": r["source"], "source_ref": r["source_ref"], "figure_id": r["figure_id"], "text": r["text"],
            "left": engine.matrix_parts(r["extra"])[0], "right": engine.matrix_parts(r["extra"])[1],
            "assertion": engine.ar_parts(r["extra"])[0], "reason": engine.ar_parts(r["extra"])[1],
            "marks": engine.extra_value(r["extra"], "marks"),
            "passage_id": r["passage_id"], "passage_pos": r["passage_pos"], "passage_text": r["passage_text"],
            "passage_figure_id": r["passage_figure_id"],
            "topic_kind": r["topic_kind"], "topic_auto": r["topic_auto"], "topic_confidence": r["topic_confidence"],
            "options": [r["opt_a"], r["opt_b"], r["opt_c"], r["opt_d"]], "answer": r["answer"],
            "solution": r["solution"], "solution_figure_id": r["solution_figure_id"], "solution_ai": bool(r["solution_ai"]),
            "status": r["bstatus"] if "bstatus" in keys else "fresh",
            "times_used": r["btimes"] if "btimes" in keys else 0,
            "review": "pending" if r["review"] == "approved" and r["topic_kind"] == "unsorted" else r["review"], "review_note": r["review_note"], "starred": bool(r["starred"]), "nature": r["nature"],
            "added_by": r["added_by_name"] if "added_by_name" in keys else None, "created_at": r["created_at"],
            "figure_scale": r["figure_scale"] if "figure_scale" in keys else 0,
            "figure_whole": bool(r["figure_whole"]) if "figure_whole" in keys else False,
            "material": r["material"] if "material" in keys else "", "level": r["level"] if "level" in keys else 0,
            "error_bank": bool(r["error_bank"]) if "error_bank" in keys else False,
            "error_rate": r["error_rate"] if "error_rate" in keys else None,
            "topics": extra_topics or []}


def workspace_counts(conn, ws_id):
    row = conn.execute(
        """SELECT COUNT(*) AS total,
                  COALESCE(SUM(q.review = 'pending' OR (q.review = 'approved' AND t.kind = 'unsorted')), 0) AS pending,
                  COALESCE(SUM(q.review = 'returned'), 0) AS returned,
                  COALESCE(SUM(q.review = 'approved' AND t.kind != 'unsorted'), 0) AS approved,
                  COALESCE(SUM(q.review = 'approved' AND t.kind != 'unsorted' AND q.starred), 0) AS starred
           FROM questions q JOIN topics t ON t.id = q.topic_id WHERE q.workspace_id = ?""", (ws_id,)).fetchone()
    return dict(row)


def bank_name(w):
    exam = control.EXAM_NAMES.get(w["exam"], "") if w["exam"] else ""
    if exam:
        return f"{exam} {w['subject_name']}"
    return w["subject_name"] + (f" ({w['batch_name']})" if w["batch_name"] else "")


def workspace_json(conn, w, with_topics, perms=None):
    out = {"id": w["id"], "subject_id": w["subject_id"], "subject": w["subject_name"], "exam": w["exam"],
           "name": bank_name(w), "batch_id": w["batch_id"], "batch": w["batch_name"] or "",
           "teacher_id": w["teacher_id"], "teacher": w["teacher_name"] or "",
           "subject_key": engine.subject_key(conn, w),
           "counts": workspace_counts(conn, w["id"]),
           "perms": sorted(perms) if perms is not None else None,
           "people": [dict(r) for r in conn.execute(
               "SELECT u.id, u.name, GROUP_CONCAT(g.perm) AS perms FROM grants g JOIN users u ON u.id = g.user_id "
               "WHERE g.workspace_id = ? GROUP BY u.id ORDER BY u.name", (w["id"],))],
           "papers": conn.execute("SELECT COUNT(*) FROM papers WHERE workspace_id = ?", (w["id"],)).fetchone()[0],
           "papers_review": conn.execute("SELECT COUNT(*) FROM papers WHERE workspace_id = ? AND status = 'draft' "
                                         "AND review_state = 'pending'", (w["id"],)).fetchone()[0]}
    for p in out["people"]:
        p["perms"] = (p["perms"] or "").split(",")
    if with_topics:
        out["topics"] = topic_list(conn, w["subject_id"], w["id"], w["exam"])
    return out


def topic_list(conn, subject_id, ws_id=None, exam=None):
    """The subject's topics in syllabus order: master topics of the institute's exams (only the bank's exam domain's
    when it has one), custom topics, Unsorted, and any topic outside them that still holds questions in this bank
    (kept, but not offered)."""
    rows = conn.execute(
        "SELECT t.id, t.name, t.kind, t.chapter, t.exams, t.active, "
        "(SELECT COUNT(*) FROM questions q WHERE " + engine.in_topic_sql("q").replace("?", "t.id") +
        (" AND q.workspace_id = ?" if ws_id else "") + ") AS questions "
        "FROM topics t WHERE t.subject_id = ? ORDER BY CASE t.kind WHEN 'master' THEN 0 WHEN 'custom' THEN 1 ELSE 2 END, t.pos, t.name",
        ((ws_id, subject_id) if ws_id else (subject_id,))).fetchall()
    out = []
    for r in rows:
        r = dict(r, exams=[e for e in r["exams"].split(",") if e])
        if exam and r["kind"] in ("master", "custom") and r["active"] and r["exams"] and not syllabus.topic_in_exam(r["exams"], exam):
            r["active"] = 0  # a master topic outside the bank's exam, or an own topic tied to other exams
        if r["active"] or r["questions"]:
            out.append(r)
    return out


WS_SELECT = """SELECT w.*, s.name AS subject_name, b.name AS batch_name, u.name AS teacher_name
               FROM workspaces w JOIN subjects s ON s.id = w.subject_id LEFT JOIN batches b ON b.id = w.batch_id
               LEFT JOIN users u ON u.id = w.teacher_id"""


def exams(ctx):
    """The exams the institute has now (its entitlements)."""
    return list(ctx.institute["licence"]["exams"]) if ctx.institute else []


def custom_patterns(ctx):
    """Only a Full-access institute makes its own paper patterns."""
    return bool(ctx.institute) and bool(ctx.institute["licence"].get("custom_patterns", True))


def need_custom_patterns(ctx):
    if not custom_patterns(ctx):
        raise ApiError(403, "Your institute's package comes with its exams' patterns. Custom patterns are part of "
                            "Full access: ask the platform owner to upgrade.")


def pattern_row(ctx, tid):
    row = ctx.conn.execute("SELECT id, name, spec FROM templates WHERE id = ?", (int(tid),)).fetchone()
    if not row:
        raise ApiError(404, "No such format.")
    return row, json.loads(row["spec"])


def bank(ctx, ws_id, *perms):
    """The bank id, when the signed-in person has one of these permissions on it (any permission when none given)."""
    return access.need(ctx.conn, ctx.user, int(ws_id), *(perms or access.PERMS))


def own_workspace(ctx, ws_id):
    """Adding, editing and deleting questions."""
    return bank(ctx, ws_id, "questions")


def req_batches(ctx, ws):
    """The batches a bank screen asks about (?batches=1,2); an older bank defaults to its own batch."""
    ids = batch_ids(ctx.query.get("batches", [""])[0])
    if not ids:
        row = ctx.conn.execute("SELECT batch_id FROM workspaces WHERE id = ?", (ws,)).fetchone()
        ids = [row[0]] if row and row[0] else []
    return ids


def batch_ids(value):
    if value in (None, ""):
        return []
    if isinstance(value, str):
        value = value.split(",")
    try:
        return sorted({int(v) for v in value if str(v).strip()})
    except (TypeError, ValueError):
        raise ApiError(400, "Batches must be given by their ids.")


def track_new_questions(ctx, ws_id, fn, also=()):
    """Run fn (which adds questions); then mark the new questions with who added them, and as waiting for review
    unless that person may review questions in this bank. also: other banks fn may add to (all subjects)."""
    before = ctx.conn.execute("SELECT COALESCE(MAX(id), 0) FROM questions").fetchone()[0]
    result = fn()
    for other in sorted(set(also) - {ws_id}):
        _mark_new(ctx, other, before)
    _mark_new(ctx, ws_id, before)
    return result


def _mark_new(ctx, ws_id, before):
    reviewer = "review_questions" in access.perms_on(ctx.conn, ctx.user, ws_id)
    ctx.conn.execute("UPDATE questions SET added_by = ?, review = CASE WHEN ? AND "
                     "topic_id NOT IN (SELECT id FROM topics WHERE kind = 'unsorted') "
                     "THEN 'approved' ELSE 'pending' END WHERE id > ? AND workspace_id = ?",
                     (ctx.user["id"], reviewer, before, ws_id))
    n = ctx.conn.execute("SELECT COUNT(*) FROM questions WHERE id > ? AND workspace_id = ? AND review = 'pending'",
                         (before, ws_id)).fetchone()[0]
    if n:
        name = bank_name(ctx.conn.execute(WS_SELECT + " WHERE w.id = ?", (ws_id,)).fetchone())
        for uid in access.people_with(ctx.conn, ws_id, "review_questions"):
            if uid != ctx.user["id"]:
                notify.add_in_app(ctx.conn, uid, f"{n} new question{'s' if n != 1 else ''} to review in {name}",
                                  f"Added by {ctx.user['name']}.", f"#/ws/{ws_id}/check")


def library_lent(ctx):
    """PYQ library content is lent only while the institute's licence is active: when it is read-only or locked,
    library questions are hidden everywhere, old papers included."""
    return bool(ctx.institute) and ctx.institute["licence"]["state"] == "active"


def paper_for(ctx, paper_id, write=False, perm=None):
    """A paper the person may see: anyone who can open its bank sees drafts and finalized papers; with only the
    print permission, finalized papers. write (or perm) needs that permission (default: generate)."""
    try:
        detail = engine.paper_detail(ctx.conn, int(paper_id), library_visible=library_lent(ctx))
    except engine.EngineError:
        raise ApiError(404, "Paper not found.")
    have = access.perms_on(ctx.conn, ctx.user, detail["workspace_id"])
    if not have or (not have & set(access.VIEW_BANK) and detail["status"] != "final"):
        raise ApiError(404, "Paper not found.")
    if write or perm:
        need_perm = perm or "generate"
        if need_perm not in have:
            raise ApiError(403, f"You do not have the permission to {access.PERM_NAMES[need_perm].lower()} in this bank.")
    detail["perms"] = sorted(have)
    detail["can_finalize"] = detail["status"] == "draft" and access.can_finalize(ctx.conn, ctx.user, detail)
    detail["can_print"] = "print" in have and detail["status"] == "final"
    return detail


def validate_spec(spec):
    if not isinstance(spec, dict) or not isinstance(spec.get("sections"), list) or not spec["sections"]:
        raise ApiError(400, "A format needs at least one section.")
    if len(spec["sections"]) > 10:
        raise ApiError(400, "A format can have at most 10 sections.")
    sections = []
    for sec in spec["sections"]:
        try:
            clean = {"name": str(sec.get("name", "")).strip(), "qtype": sec.get("qtype"),
                     "count": int(sec.get("count", 0)), "marks": float(sec.get("marks", 0)),
                     "negative": float(sec.get("negative", 0)), "partial": bool(sec.get("partial", False)),
                     "instructions": str(sec.get("instructions", "")).strip()}
        except (TypeError, ValueError):
            raise ApiError(400, "Section counts and marks must be numbers.")
        if not clean["name"]:
            raise ApiError(400, "Every section needs a name.")
        if clean["qtype"] not in engine.SECTION_TYPES:
            raise ApiError(400, "Pick a question type for every section.")
        if not 0 <= clean["count"] <= 200 or not 0 <= clean["marks"] <= 50 or not 0 <= clean["negative"] <= 50:
            raise ApiError(400, "Section counts or marks are out of range.")
        for key in ("marks", "negative"):
            if clean[key] == int(clean[key]):
                clean[key] = int(clean[key])
        sections.append(clean)
    mix = spec.get("difficulty_mix") or {}
    try:
        mix = {str(k): float(mix.get(str(k), 0)) for k in (1, 2, 3)}
    except (TypeError, ValueError):
        raise ApiError(400, "Difficulty mix must be numbers.")
    if min(mix.values()) < 0 or sum(mix.values()) <= 0:
        mix = {"1": 0.3, "2": 0.5, "3": 0.2}
    out = {"difficulty_mix": mix, "sections": sections}
    for sec, raw in zip(sections, spec["sections"]):
        for key in ("per_unit", "attempt"):
            if raw.get(key) not in (None, ""):
                try:
                    sec[key] = int(raw[key])
                except (TypeError, ValueError):
                    raise ApiError(400, "Section counts and marks must be numbers.")
        if "per_unit" in sec and not 1 <= sec["per_unit"] <= 10:
            raise ApiError(400, "Questions per paragraph must be between 1 and 10.")
        if "attempt" in sec and not 0 < sec["attempt"] <= sec["count"] * sec.get("per_unit", 1):
            raise ApiError(400, f"{sec['name']}: students cannot attempt more questions than the section has.")
    subjects = spec.get("subjects")
    if isinstance(subjects, dict):
        keep = {}
        for key, rule in list(subjects.items())[:12]:
            secs = rule.get("sections") if isinstance(rule, dict) else None
            if not isinstance(secs, list):
                continue
            rows = []
            for row in secs[:len(sections)]:
                row = row if isinstance(row, dict) else {}
                clean = {}
                for k in ("count", "attempt", "per_unit"):
                    if row.get(k) not in (None, ""):
                        try:
                            clean[k] = max(0, min(200, int(row[k])))
                        except (TypeError, ValueError):
                            pass
                for k in ("marks", "negative"):
                    if row.get(k) not in (None, ""):
                        try:
                            v = max(0.0, min(50.0, float(row[k])))
                            clean[k] = int(v) if v == int(v) else v
                        except (TypeError, ValueError):
                            pass
                for k in ("name", "instructions"):
                    if str(row.get(k) or "").strip():
                        clean[k] = str(row[k]).strip()[:300]
                rows.append(clean)
            if any(rows):
                keep[str(key).strip().lower()[:40]] = {"sections": rows}
        if keep:
            out["subjects"] = keep
    tied = spec.get("exams") if isinstance(spec.get("exams"), list) else []
    tied = [e for e in dict.fromkeys(str(e) for e in tied) if e in control.EXAMS]
    if tied:
        out["exams"] = tied
        if len(tied) == 1:
            out["exam"] = tied[0]   # tied to one exam: papers and exams made with it belong to that exam
    if spec.get("duration_min") not in (None, ""):
        try:
            minutes = int(spec["duration_min"])
        except (TypeError, ValueError):
            raise ApiError(400, "The paper time must be a number of minutes.")
        if not 10 <= minutes <= 600:
            raise ApiError(400, "The paper time must be between 10 minutes and 10 hours.")
        out["duration_min"] = minutes
    return out


# ----------------------------------------------------------------------------------------------
# Session and account routes
# ----------------------------------------------------------------------------------------------

def read_cookies(header):
    jar = SimpleCookie()
    try:
        jar.load(header or "")
    except Exception:
        return {}
    return {k: m.value for k, m in jar.items()}


def split_session(value):
    """The session cookie is "<institute code>.<token>". Returns (slug, token) or None."""
    slug, _, token = str(value or "").partition(".")
    if not token or not tenancy.valid_slug(slug):
        return None
    return slug, token


def default_institute():
    """The institute for requests without a subdomain: QRAFTED_INSTITUTE, or the only institute on this server."""
    if DEFAULT_INSTITUTE:
        return DEFAULT_INSTITUTE
    cc = control.connect()
    try:
        control.init(cc)
        rows = cc.execute("SELECT slug FROM institutes WHERE kind = 'institute' LIMIT 2").fetchall()
    finally:
        cc.close()
    return rows[0]["slug"] if len(rows) == 1 else None


def host_institute(host):
    """The institute named by the subdomain, when QRAFTED_DOMAIN is set."""
    if not BASE_DOMAIN or not host:
        return None
    name = host.split(":")[0].strip().lower().rstrip(".")
    if not name.endswith("." + BASE_DOMAIN):
        return None
    return tenancy.clean_slug(name[: -len(BASE_DOMAIN) - 1])


def current_user(conn, token):
    """The signed-in person for a session cookie's token. The table keeps only the token's SHA-256, and the user's
    "token" here is that hash (it is only used to end this session)."""
    if not token:
        return None
    token = db.token_hash(token)
    row = conn.execute(
        "SELECT u.id, u.username, u.name, u.role, s.created_at, s.device_id FROM sessions s JOIN users u ON u.id = s.user_id "
        "WHERE s.token = ? AND u.paused = 0", (token,)).fetchone()
    if not row:
        return None
    if time.time() - row["created_at"] > SESSION_TTL:
        conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
        return None
    return {"id": row["id"], "username": row["username"], "name": row["name"], "role": row["role"], "token": token,
            "device_id": row["device_id"]}


def resume_device(conn, device):
    """No live session, but a remembered device: start a session for it. Returns (user, session token, new secret)."""
    found = devices.resume(conn, device[1], device[2])
    if not found:
        return None, None, None
    row, new_secret = found
    if conn.execute("SELECT paused FROM users WHERE id = ?", (row["user_id"],)).fetchone()[0]:
        return None, None, None
    token = secrets.token_urlsafe(32)
    conn.execute("INSERT INTO sessions (token, user_id, created_at, device_id) VALUES (?, ?, ?, ?)",
                 (db.token_hash(token), row["user_id"], time.time(), row["id"]))
    user = {"id": row["user_id"], "username": row["username"], "name": row["name"], "role": row["role"], "token": db.token_hash(token),
            "device_id": row["id"]}
    return user, token, new_secret


def institute_json(inst):
    return {"slug": inst["slug"], "name": inst["name"], "pyq_desk": pyqdesk.is_desk(inst)} if inst else None


def licence_json(inst, signed_in=True):
    """What the screens may know about the subscription (for the banner and the read-only notice). This month's test
    counts go only to people who are signed in."""
    if not inst:
        return None
    lic = inst["licence"]
    out = {k: lic[k] for k in ("state", "plan", "exams", "valid_until", "read_only_until", "delete_after",
                               "days_left", "renewal_banner")}
    out.update(access=lic.get("access", "full"), access_name=lic.get("access_name", "Full access"),
               custom_patterns=lic.get("custom_patterns", True),
               features=lic.get("features", list(control.FEATURES)), tier=lic.get("tier", control.DEFAULT_TIER),
               tier_name=lic.get("tier_name", "Pro"),
               tests_month=inst.get("tests_month") if signed_in else None)
    return out


def locked_message(inst):
    lic = inst["licence"]
    if lic["suspended"]:
        return f"The subscription of {inst['name']} is paused. Please contact the platform owner to renew."
    return (f"The subscription of {inst['name']} ended on {lic['valid_until']}. Your data is kept until "
            f"{lic['delete_after']}. Please renew to sign in again.")


# ----------------------------------------------------------------------------------------------
# Operations (phase 8): a health check for monitoring, and the question Caddy asks before getting a certificate
# ----------------------------------------------------------------------------------------------

@route("GET", r"/api/health", role=None, access="always")
def api_health(ctx):
    cc = control.connect()  # the control database opens and answers
    try:
        cc.execute("SELECT 1").fetchone()
    finally:
        cc.close()
    return {"ok": True}


@route("GET", r"/api/internal/tls-check", role=None, access="always")
def tls_check(ctx):
    """Caddy's on-demand TLS asks here before it gets a certificate for a host name. Only names of this platform get
    one: the main domain and the subdomains of institutes that exist. Only Caddy itself may ask (from this machine,
    not a request it forwards, which would carry X-Forwarded-For)."""
    if ctx.peer not in ("127.0.0.1", "::1") or ctx.forwarded:
        raise ApiError(404, "Not found.")
    name = str(ctx.query.get("domain", [""])[0]).strip().lower().rstrip(".")
    if BASE_DOMAIN and name in (BASE_DOMAIN, "www." + BASE_DOMAIN):
        return {"ok": True}
    slug = host_institute(name)
    if slug and tenancy.exists(slug):
        cc = control.connect()
        try:
            if control.institute(cc, slug):
                return {"ok": True}
        finally:
            cc.close()
    raise ApiError(404, "Unknown host name.")


@route("GET", r"/api/me", role=None, access="always")
def api_me(ctx):
    u = ctx.user
    return {"user": dict({k: u[k] for k in ("id", "username", "name", "role")}, unread=notify.unread(ctx.conn, u["id"]),
                         **user_scope(ctx)) if u else None,
            "institute": institute_json(ctx.institute), "licence": licence_json(ctx.institute) if u else None,
            "host_institute": bool(ctx.institute and ctx.institute.get("from_host"))}


def user_scope(ctx):
    """What the screens need to show only what the person may do."""
    u = ctx.user
    banks = access.banks_for(ctx.conn, u)
    can = set().union(*banks.values()) if banks else set()
    return {"head": access.is_head(u), "exam_admin": access.exam_admin_of(ctx.conn, u["id"]),
            "admin": access.is_admin(ctx.conn, u), "can": sorted(can), "review": review_exams(ctx),
            "banks": {str(k): sorted(v) for k, v in banks.items()}}


@route("POST", r"/api/login", role=None, access="always", usage="logins")
def api_login(ctx):
    username, password = str(ctx.body.get("username", "")).strip(), str(ctx.body.get("password", ""))
    ratelimit.LIMITER.hit("login_ip", ctx.ip)  # counted before the password is checked: guessing is slowed either way
    who = (ctx.institute["slug"] if ctx.institute else "", username.lower())
    ratelimit.LIMITER.hit("login_user", who + (ctx.ip,))  # blocks only this address, so nobody can lock others out
    if ratelimit.LIMITER.over("login_user_fail", who):  # many wrong passwords from many addresses: slow, never blocked
        time.sleep(ratelimit.SLOW_SECONDS)
    row = ctx.conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone() if ctx.conn else None
    if not row or not db.check_password(password, row["pw_salt"], row["pw_hash"]):
        ratelimit.LIMITER.note("login_user_fail", who)
        time.sleep(0.4)
        raise ApiError(401, "Wrong username or password.")
    if row["paused"]:
        raise ApiError(403, "This account is paused. Ask your admin to turn it back on.")
    token = secrets.token_urlsafe(32)
    ctx.conn.execute("DELETE FROM sessions WHERE created_at < ?", (time.time() - SESSION_TTL,))
    device_id = None
    if ctx.body.get("keep") is True:  # "keep me signed in": a revocable, rotating device cookie
        device_id, secret = devices.create(ctx.conn, row["id"], ctx.user_agent)
        ctx.device_cookie = ("set", f"{ctx.institute['slug']}.{device_id}.{secret}")
    ctx.conn.execute("INSERT INTO sessions (token, user_id, created_at, device_id) VALUES (?, ?, ?, ?)",
                     (db.token_hash(token), row["id"], time.time(), device_id))
    ctx.cookie = ("set", ctx.institute["slug"] + "." + token)
    ctx.user = {"id": row["id"], "username": row["username"], "name": row["name"], "role": row["role"]}
    return {"user": dict(ctx.user, **user_scope(ctx)),
            "institute": institute_json(ctx.institute), "licence": licence_json(ctx.institute)}


@route("POST", r"/api/logout", role=None, access="always")
def api_logout(ctx):
    if ctx.user:
        ctx.conn.execute("DELETE FROM sessions WHERE token = ?", (ctx.user["token"],))
        if ctx.user.get("device_id"):  # signing out forgets this device too
            devices.revoke(ctx.conn, ctx.user["device_id"])
    ctx.cookie = ("clear", None)
    ctx.device_cookie = ("clear", None)
    return {"ok": True}


@route("POST", r"/api/password", access="always")
def api_change_password(ctx):
    row = ctx.conn.execute("SELECT * FROM users WHERE id = ?", (ctx.user["id"],)).fetchone()
    if not db.check_password(str(ctx.body.get("current", "")), row["pw_salt"], row["pw_hash"]):
        raise ApiError(400, "The current password is wrong.")
    new = str(ctx.body.get("new", ""))
    if len(new) < 8:
        raise ApiError(400, "Use at least 8 characters for the new password.")
    salt, digest = db.hash_password(new)
    ctx.conn.execute("UPDATE users SET pw_salt = ?, pw_hash = ? WHERE id = ?", (salt, digest, row["id"]))
    devices.revoke_user(ctx.conn, row["id"], keep=ctx.user.get("device_id"))  # every other remembered device
    ctx.conn.execute("DELETE FROM sessions WHERE user_id = ? AND token != ?", (row["id"], ctx.user["token"]))
    return {"ok": True}


@route("GET", r"/api/workspaces")
def api_workspaces(ctx):
    """The banks the person has any permission on, with those permissions."""
    banks = access.banks_for(ctx.conn, ctx.user)
    rows = [w for w in ctx.conn.execute(WS_SELECT + " ORDER BY w.exam, s.name, b.name").fetchall() if w["id"] in banks]
    return {"workspaces": [workspace_json(ctx.conn, w, True, banks[w["id"]]) for w in rows]}


@route("GET", r"/api/batches")
def api_batches(ctx):
    """Batches to choose from when making a paper (all of them; exam domain first)."""
    return {"batches": batchmod.batch_list(ctx.conn)}


@route("GET", r"/api/config")
def api_config(ctx):
    """What the screens need to know about the optional Gemini tagging."""
    return {"ai": {"enabled": ai.enabled(), "model": ai.model_name(), "parallel": ai.parallel_reads()},
            "figures": figures.capabilities()}


@route("GET", r"/api/templates")
def api_templates(ctx):
    """The patterns this institute may use: its exams' built-in ones, and its own with Full access."""
    rows = ctx.conn.execute("SELECT id, name, spec FROM templates ORDER BY id").fetchall()
    mine, allowed = exams(ctx), custom_patterns(ctx)
    used = {r[0]: r[1] for r in ctx.conn.execute("SELECT template_id, COUNT(*) FROM exams GROUP BY template_id")}
    out = []
    for r in rows:
        spec = json.loads(r["spec"])
        if patterns.visible(spec, mine, allowed):
            out.append({"id": r["id"], "name": r["name"], "spec": spec, "builtin": bool(spec.get("builtin")),
                        "used": used.get(r["id"], 0)})
    out.sort(key=lambda t: (not t["builtin"], t["id"]))
    return {"templates": out, "custom_patterns": allowed}


# ----------------------------------------------------------------------------------------------
# Admin routes
# ----------------------------------------------------------------------------------------------

def managed(ctx):
    """The exam domains the person administers among the institute's exams."""
    return access.managed_exams(ctx.conn, ctx.user, exams(ctx))


def need_domain(ctx, exam):
    if not access.manages_exam(ctx.conn, ctx.user, exam):
        raise ApiError(403, "That belongs to another exam's admin.")


def need_bank_admin(ctx, ws_id):
    if not access.manages_bank(ctx.conn, ctx.user, ws_id):
        raise ApiError(403, "Only the head admin or this exam's admin can do that.")
    return int(ws_id)


@route("GET", r"/api/admin/overview", role="admin")
def admin_overview(ctx):
    c = ctx.conn
    mine = managed(ctx)
    head = access.is_head(ctx.user)
    subjects = []
    for s in c.execute("SELECT id, name, master_key FROM subjects ORDER BY name"):
        subjects.append({"id": s["id"], "name": s["name"], "master": bool(s["master_key"]), "topics": topic_list(c, s["id"])})
    users = []
    my_banks = None if head else {r[0] for r in c.execute(
        "SELECT id FROM workspaces WHERE exam IN (%s)" % ",".join("?" * len(mine)), mine)} if mine else set()
    for u in c.execute(
            "SELECT id, username, name, role, email, paused, (SELECT COUNT(*) FROM devices d WHERE d.user_id = users.id AND d.revoked_at IS NULL "
            "AND d.last_used_at > ?) AS devices FROM users ORDER BY role, name", (time.time() - devices.DEVICE_TTL,)):
        u = dict(u, exam_admin=access.exam_admin_of(c, u["id"]), paused=bool(u["paused"]))
        if not head and u["id"] != ctx.user["id"] and (u["role"] == "admin" or u["exam_admin"]):
            continue  # an exam admin never sees the head admin's or other exam admins' accounts
        u["grants"] = {str(r[0]): r[1].split(",") for r in c.execute(
            "SELECT workspace_id, GROUP_CONCAT(perm) FROM grants WHERE user_id = ? GROUP BY workspace_id", (u["id"],))}
        for (wid,) in c.execute("SELECT id FROM workspaces WHERE teacher_id = ?", (u["id"],)):  # an older bank's own teacher
            u["grants"][str(wid)] = sorted(set(u["grants"].get(str(wid), [])) | set(access.OWNER_PERMS))
        if my_banks is not None:
            u["grants"] = {k: v for k, v in u["grants"].items() if int(k) in my_banks}
        u["review"] = [e for e in papermarks.reviewer_exams(c, u["id"]) if head or e in mine]
        u["manageable"] = head or u["id"] == ctx.user["id"] or not access.outside_staff(c, ctx.user, u["id"])
        users.append(u)
    banks = [workspace_json(c, w, False) for w in c.execute(WS_SELECT + " ORDER BY w.exam, s.name, b.name")
             if head or w["exam"] in mine]
    return {
        "head": head, "exams": [{"code": e, "name": control.EXAM_NAMES.get(e, e)} for e in exams(ctx)], "managed": mine,
        "perms": [{"code": p, "name": access.PERM_NAMES[p]} for p in access.PERMS],
        "users": users,
        "batches": batchmod.batch_list(c, lambda bid, ex: head or set(ex) & set(mine) or not ex),
        "exam_subjects": batchmod.exam_subjects(c, exams(ctx)),
        "subjects": subjects,
        "workspaces": banks,
    }


def _unique(fn, message):
    try:
        return fn()
    except Exception as exc:
        if "UNIQUE" in str(exc):
            raise ApiError(400, message)
        raise


def _target_user(ctx, uid):
    """Exam admins manage only staff (not the head admin, not other exam admins)."""
    row = ctx.conn.execute("SELECT id, role FROM users WHERE id = ?", (int(uid),)).fetchone()
    if not row:
        raise ApiError(404, "User not found.")
    if not access.is_head(ctx.user) and (row["role"] == "admin" or access.exam_admin_of(ctx.conn, row["id"])) and row["id"] != ctx.user["id"]:
        raise ApiError(403, "Only the head admin can change another admin's account.")
    if row["id"] != ctx.user["id"] and access.outside_staff(ctx.conn, ctx.user, row["id"]):
        raise ApiError(403, "This person also works in another exam's banks. Only the head admin can change their account.")
    return row["id"]


@route("POST", r"/api/admin/users", role="admin")
def admin_add_user(ctx):
    """role: teacher (staff, permissions per bank), exam_admin (with exams: [...]) or admin (head admin)."""
    username, name, password = need(ctx.body, "username", "Username"), need(ctx.body, "name", "Name"), str(ctx.body.get("password", ""))
    role = ctx.body.get("role", "teacher")
    if role not in ("teacher", "admin", "exam_admin"):
        raise ApiError(400, "Role must be staff, exam admin or head admin.")
    if role != "teacher" and not access.is_head(ctx.user):
        raise ApiError(403, "Only the head admin can make admins.")
    exam_list = [e for e in (ctx.body.get("exams") or []) if e in exams(ctx)] if role == "exam_admin" else []
    if role == "exam_admin" and not exam_list:
        raise ApiError(400, "Choose the exam or exams this admin runs.")
    if not re.fullmatch(r"[A-Za-z0-9._-]{3,40}", username):
        raise ApiError(400, "Usernames use letters, digits, dot, dash or underscore (3 to 40 characters).")
    if len(password) < 8:
        raise ApiError(400, "Use at least 8 characters for the password.")
    uid = _unique(lambda: db.create_user(ctx.conn, username, name, password, "admin" if role == "admin" else "teacher"),
                  "That username is taken.")
    ctx.conn.execute("UPDATE users SET email = ? WHERE id = ?", (clean_email(ctx.body.get("email")), uid))
    ctx.conn.executemany("INSERT INTO exam_admins (user_id, exam) VALUES (?, ?)", [(uid, e) for e in exam_list])
    return {"id": uid}


def clean_email(value):
    value = str(value or "").strip()
    if value and not re.fullmatch(r"[^@\s<>,;]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}", value):
        raise ApiError(400, "That e-mail address does not look right.")
    return value


@route("PUT", r"/api/admin/users/(\d+)", role="admin")
def admin_edit_user(ctx, uid):
    """The e-mail address reminders fall back to, paused (true: no sign-in until turned back on; their work stays);
    for the head admin also the exams someone administers."""
    uid = _target_user(ctx, uid)
    if "paused" in ctx.body:
        paused = bool(ctx.body.get("paused"))
        if paused and uid == ctx.user["id"]:
            raise ApiError(400, "You cannot pause your own account.")
        ctx.conn.execute("UPDATE users SET paused = ? WHERE id = ?", (int(paused), uid))
        if paused:
            ctx.conn.execute("DELETE FROM sessions WHERE user_id = ?", (uid,))
            devices.revoke_user(ctx.conn, uid)
    if "email" in ctx.body:
        ctx.conn.execute("UPDATE users SET email = ? WHERE id = ?", (clean_email(ctx.body.get("email")), uid))
    if "exam_admin" in ctx.body:
        if not access.is_head(ctx.user):
            raise ApiError(403, "Only the head admin can make exam admins.")
        if ctx.conn.execute("SELECT role FROM users WHERE id = ?", (uid,)).fetchone()[0] == "admin":
            raise ApiError(400, "The head admin already runs every exam.")
        wanted = [e for e in (ctx.body.get("exam_admin") or []) if e in exams(ctx)]
        ctx.conn.execute("DELETE FROM exam_admins WHERE user_id = ?", (uid,))
        ctx.conn.executemany("INSERT INTO exam_admins (user_id, exam) VALUES (?, ?)", [(uid, e) for e in wanted])
    return {"ok": True}


@route("PUT", r"/api/admin/users/(\d+)/grants", role="admin")
def admin_set_grants(ctx, uid):
    """{grants: {bank id: [permissions]}}: the person's permissions in the banks the admin runs (others stay)."""
    uid = _target_user(ctx, uid)
    grants = ctx.body.get("grants")
    if not isinstance(grants, dict):
        raise ApiError(400, "Send the permissions per bank.")
    for ws_id, perms in grants.items():
        need_bank_admin(ctx, ws_id)
        if not isinstance(perms, list) or any(p not in access.PERMS for p in perms):
            raise ApiError(400, "Unknown permission.")
        access.set_grants(ctx.conn, uid, int(ws_id), perms)
    return {"ok": True}


@route("PUT", r"/api/admin/users/(\d+)/review", role="admin")
def admin_set_review(ctx, uid):
    """{exams: [...]}: give or take the student review permission in the exams this admin runs."""
    uid = _target_user(ctx, uid)
    if ctx.conn.execute("SELECT role FROM users WHERE id = ?", (uid,)).fetchone()[0] == "admin":
        raise ApiError(400, "The head admin opens every student profile already.")
    want = ctx.body.get("exams")
    if not isinstance(want, list):
        raise ApiError(400, "Send the exams as a list.")
    allowed = list(exams(ctx)) if access.is_head(ctx.user) else managed(ctx)
    if any(e not in allowed for e in want):
        raise ApiError(403, "You can only give this for your own exams.")
    return {"review": papermarks.set_reviewer(ctx.conn, uid, want, allowed, by=ctx.user["id"])}


@route("GET", r"/api/review/batches")
def review_batch_list(ctx):
    """The batches whose students the person may review, with their students."""
    ids = review_batches(ctx)
    t = batchmod.tags(ctx.conn)
    out = []
    for b in ctx.conn.execute("SELECT id, name FROM batches ORDER BY name COLLATE NOCASE"):
        if b["id"] not in ids:
            continue
        out.append({"id": b["id"], "name": b["name"], "exams": t.get(b["id"], []),
                    "students": [dict(r) for r in ctx.conn.execute(
                        "SELECT id, roll, name, paused FROM students WHERE batch_id = ? ORDER BY roll COLLATE NOCASE", (b["id"],))]})
    return {"batches": out, "exams": review_exams(ctx)}


@route("POST", r"/api/admin/users/(\d+)/password", role="admin")
def admin_reset_password(ctx, uid):
    uid = _target_user(ctx, uid)
    password = str(ctx.body.get("password", ""))
    if len(password) < 8:
        raise ApiError(400, "Use at least 8 characters for the password.")
    salt, digest = db.hash_password(password)
    ctx.conn.execute("UPDATE users SET pw_salt = ?, pw_hash = ? WHERE id = ?", (salt, digest, uid))
    ctx.conn.execute("DELETE FROM sessions WHERE user_id = ?", (uid,))
    devices.revoke_user(ctx.conn, uid)
    return {"ok": True}


@route("DELETE", r"/api/admin/users/(\d+)", role="head")
def admin_delete_user(ctx, uid):
    uid = int(uid)
    if uid == ctx.user["id"]:
        raise ApiError(400, "You cannot delete your own account.")
    if ctx.conn.execute("SELECT 1 FROM workspaces WHERE teacher_id = ?", (uid,)).fetchone():
        raise ApiError(400, "This teacher still owns a bank from before exam domains. Give it an exam and hand it over first.")
    ctx.conn.execute("DELETE FROM users WHERE id = ?", (uid,))
    return {"ok": True}


@route("POST", r"/api/admin/batches", role="admin")
def admin_add_batch(ctx):
    """{names: one batch per line, exams: [codes]} (or the older {name, exam}). Names that exist are skipped."""
    b = ctx.body
    text = b.get("names") if b.get("names") is not None else need(b, "name", "Batch name")
    tags = b.get("exams") if isinstance(b.get("exams"), list) else ([b["exam"]] if b.get("exam") else [])
    for e in tags:
        if str(e).upper() in exams(ctx):
            need_domain(ctx, str(e).upper())
    if not tags and not access.is_head(ctx.user):
        raise ApiError(400, "Say which exam the batch prepares for.")
    try:
        r = batchmod.add_batches(ctx.conn, text, tags, exams(ctx))
    except batchmod.BatchError as e:
        raise ApiError(400, str(e))
    if not r["added"] and r["skipped"]:
        raise ApiError(400, "That batch already exists." if len(r["skipped"]) == 1 else "Those batches already exist.")
    return {"id": r["added"][0]["id"] if r["added"] else None, **r}


@route("PUT", r"/api/admin/batches/(\d+)", role="admin")
def admin_edit_batch(ctx, bid):
    """{name} and/or {exams: [codes]}. An exam admin may add or remove only the exams they look after."""
    bid = need_batch(ctx, bid)
    b = ctx.body
    try:
        if "name" in b:
            batchmod.rename(ctx.conn, bid, b["name"])
        if "exams" in b:
            new = batchmod._clean_exams(b["exams"] if isinstance(b["exams"], list) else [], exams(ctx))
            old = batchmod.tags(ctx.conn).get(bid, [])
            for e in set(new) ^ set(old):
                need_domain(ctx, e)
            if not new and not access.is_head(ctx.user):
                raise ApiError(400, "Keep at least one exam on the batch.")
            batchmod.set_tags(ctx.conn, bid, new)
    except batchmod.BatchError as e:
        raise ApiError(400, str(e))
    return {"ok": True, "exams": batchmod.tags(ctx.conn).get(bid, [])}


@route("GET", r"/api/admin/batches/cards", role="admin")
def admin_batch_cards(ctx):
    return {"batches": batchmod.cards(ctx.conn, visible_batches(ctx), visible_batches(ctx, write=True))}


@route("GET", r"/api/admin/students/(\d+)/profile")
def admin_student_profile(ctx, sid):
    """A student's marks over time, online and on paper: growth, subjects, place in the batch, by exam and type of
    test. Open to the head admin, the exam admins and people with the student review permission."""
    row = ctx.conn.execute("SELECT batch_id FROM students WHERE id = ?", (int(sid),)).fetchone()
    if not row:
        raise ApiError(404, "Student not found.")
    need_review(ctx, row["batch_id"])
    return batchmod.student_profile(ctx.conn, int(sid))


def _marks_exams(ctx, bid):
    """The batch's exams this person may enter paper marks for: all its tags for the head admin, else their own."""
    ex = batchmod.tags(ctx.conn).get(int(bid), [])
    if access.is_head(ctx.user):
        return ex
    mine = managed(ctx)
    return [e for e in ex if e in mine]


def _marks_reply(ctx, bid):
    out = papermarks.batch_overview(ctx.conn, int(bid))
    row = ctx.conn.execute("SELECT name FROM batches WHERE id = ?", (int(bid),)).fetchone()
    tags = batchmod.tags(ctx.conn).get(int(bid), [])
    names = {r[0]: r[1] for r in ctx.conn.execute("SELECT id, name FROM subjects")}
    out.update(batch={"id": int(bid), "name": row["name"], "exams": tags}, can_edit=_marks_exams(ctx, bid),
               exam_subjects={e: [names[i] for i in ids if i in names] for e, ids in batchmod.exam_subjects(ctx.conn, tags).items()})
    return out


@route("GET", r"/api/admin/batches/(\d+)/paper-tests")
def admin_paper_tests(ctx, bid):
    need_review(ctx, bid)
    return _marks_reply(ctx, bid)


@route("POST", r"/api/admin/batches/(\d+)/paper-tests", role="admin")
def admin_add_paper_test(ctx, bid):
    need_batch(ctx, bid, write=False)
    allowed = _marks_exams(ctx, bid)
    if not allowed:
        raise ApiError(403, "Only the admin of this batch's exams can enter its marks.")
    try:
        tid = papermarks.save(ctx.conn, int(bid), ctx.body, allowed, user_id=ctx.user["id"])
    except papermarks.MarksError as exc:
        raise ApiError(400, str(exc))
    ctx.conn.commit()
    return {"id": tid, **_marks_reply(ctx, bid)}


def _need_paper_test(ctx, tid, write):
    t = ctx.conn.execute("SELECT * FROM paper_tests WHERE id = ?", (int(tid),)).fetchone()
    if not t:
        raise ApiError(404, "Paper test not found.")
    need_review(ctx, t["batch_id"])
    if write and t["domain"] not in _marks_exams(ctx, t["batch_id"]):
        raise ApiError(403, "Only the admin of this test's exam can change its marks.")
    return t


@route("GET", r"/api/admin/paper-tests/(\d+)")
def admin_paper_test(ctx, tid):
    _need_paper_test(ctx, tid, False)
    return papermarks.get(ctx.conn, int(tid))


@route("PUT", r"/api/admin/paper-tests/(\d+)", role="admin")
def admin_edit_paper_test(ctx, tid):
    t = _need_paper_test(ctx, tid, True)
    try:
        papermarks.save(ctx.conn, t["batch_id"], ctx.body, _marks_exams(ctx, t["batch_id"]), test_id=t["id"])
    except papermarks.MarksError as exc:
        raise ApiError(400, str(exc))
    ctx.conn.commit()
    return {"id": t["id"], **_marks_reply(ctx, t["batch_id"])}


@route("DELETE", r"/api/admin/paper-tests/(\d+)", role="admin")
def admin_delete_paper_test(ctx, tid):
    t = _need_paper_test(ctx, tid, True)
    ctx.conn.execute("DELETE FROM paper_marks WHERE test_id = ?", (t["id"],))
    ctx.conn.execute("DELETE FROM paper_tests WHERE id = ?", (t["id"],))
    ctx.conn.commit()
    return _marks_reply(ctx, t["batch_id"])


@route("DELETE", r"/api/admin/batches/(\d+)", role="admin")
def admin_delete_batch(ctx, bid):
    row = ctx.conn.execute("SELECT exam FROM batches WHERE id = ?", (int(bid),)).fetchone()
    if not row:
        raise ApiError(404, "Batch not found.")
    need_domain(ctx, row["exam"]) if row["exam"] else None
    if not row["exam"] and not access.is_head(ctx.user):
        raise ApiError(403, "Only the head admin can remove this batch.")
    if ctx.conn.execute("SELECT 1 FROM workspaces WHERE batch_id = ?", (int(bid),)).fetchone():
        raise ApiError(400, "This batch still has its own question bank.")
    if ctx.conn.execute("SELECT 1 FROM exam_batches WHERE batch_id = ?", (int(bid),)).fetchone():
        raise ApiError(400, "This batch has exams. Delete them first.")
    if ctx.conn.execute("SELECT 1 FROM students WHERE batch_id = ?", (int(bid),)).fetchone():
        raise ApiError(400, "This batch has students. Move them to another batch first.")
    if ctx.conn.execute("SELECT 1 FROM cbt_test_batches WHERE batch_id = ?", (int(bid),)).fetchone():
        raise ApiError(400, "This batch has online tests, so it is kept.")
    if ctx.conn.execute("SELECT 1 FROM paper_batches WHERE batch_id = ?", (int(bid),)).fetchone():
        raise ApiError(400, "Papers were made for this batch, so it is kept.")
    ctx.conn.execute("DELETE FROM batches WHERE id = ?", (int(bid),))
    return {"ok": True}


@route("POST", r"/api/admin/subjects", role="admin")
def admin_add_subject(ctx):
    """Subjects come from the syllabus of the institute's exams; they are created automatically."""
    raise ApiError(400, "Subjects come from your institute's exams (" + ", ".join(ctx.institute["licence"]["exams"]) +
                   ") and are added automatically. Ask the platform owner to add an exam for another subject.")


def _topic_exams(ctx, values):
    """The exams an own topic belongs to (empty: every exam). Only the person's own exams can be named."""
    out = []
    for v in values or []:
        v = str(v or "").strip().upper()
        if v and v not in out:
            if v not in exams(ctx):
                raise ApiError(400, "Choose your institute's exams.")
            need_domain(ctx, v)
            out.append(v)
    return ",".join(out)


@route("GET", r"/api/admin/syllabus", role="admin")
def admin_syllabus(ctx):
    """Subjects and topics by exam: topics with question counts per exam bank, Class 11/12, chapters taught per batch."""
    mine = managed(ctx)
    out = topicsview.overview(ctx.conn, mine)
    seen = visible_batches(ctx)
    out["batches"] = [b for b in batchmod.batch_list(ctx.conn) if b["id"] in seen and set(b["exams"]) & set(mine)]
    out["can_mark"] = sorted(_taught_batches(ctx))
    out["taught"] = {k: v for k, v in out["taught"].items() if int(k) in seen}
    return out


def _taught_batches(ctx):
    """Batches whose taught chapters the person may tick: the head admin all, an exam admin batches of their exams."""
    head, mine = access.is_head(ctx.user), set(managed(ctx))
    return {bid for bid, ex in batchmod.tags(ctx.conn).items() if head or set(ex) & mine}


@route("PUT", r"/api/admin/batches/(\d+)/taught", role="admin")
def admin_set_taught(ctx, bid):
    bid = int(bid)
    if bid not in _taught_batches(ctx):
        raise ApiError(403, "That batch belongs to another exam's admin.")
    sid = int(need(ctx.body, "subject_id", "Subject"))
    chapters = ctx.body.get("chapters")
    if chapters is None:
        chapters = [need(ctx.body, "chapter", "Chapter")]
    if not isinstance(chapters, list) or not chapters:
        raise ApiError(400, "Choose a chapter.")
    try:
        done = topicsview.set_taught(ctx.conn, bid, sid, [str(c) for c in chapters], bool(ctx.body.get("done", True)), ctx.user["id"])
    except topicsview.TopicError as e:
        raise ApiError(400, str(e))
    return {"taught": done}


@route("POST", r"/api/admin/topics", role="admin")
def admin_add_topics(ctx):
    """Custom topics of the institute (one per line). The master syllabus topics cannot be added, renamed or removed."""
    sid = int(need(ctx.body, "subject_id", "Subject"))
    if not ctx.conn.execute("SELECT 1 FROM subjects WHERE id = ?", (sid,)).fetchone():
        raise ApiError(404, "Subject not found.")
    chapter = str(ctx.body.get("chapter") or "").strip()[:80]
    tags = _topic_exams(ctx, ctx.body.get("exams"))
    names = [n.strip()[:120] for n in str(need(ctx.body, "name", "Topic name")).split("\n") if n.strip()]
    added, clashes = 0, []
    for n in names:
        if ctx.conn.execute("SELECT 1 FROM topics WHERE subject_id = ? AND name = ?", (sid, n)).fetchone():
            clashes.append(n)
            continue
        ctx.conn.execute("INSERT INTO topics (subject_id, name, kind, chapter, exams, pos) VALUES (?, ?, 'custom', ?, ?, 100000)",
                         (sid, n, chapter, tags))
        added += 1
    return {"added": added, "skipped": clashes}


def _custom_topic(ctx, tid):
    row = ctx.conn.execute("SELECT id, kind FROM topics WHERE id = ?", (int(tid),)).fetchone()
    if not row:
        raise ApiError(404, "Topic not found.")
    if row["kind"] != "custom":
        raise ApiError(403, "This topic is part of the master syllabus (or the Unsorted list) and cannot be changed.")
    return row["id"]


@route("PUT", r"/api/admin/topics/(\d+)", role="admin")
def admin_rename_topic(ctx, tid):
    tid = _custom_topic(ctx, tid)
    name = need(ctx.body, "name", "Topic name").strip()[:120]
    tags = _topic_exams(ctx, ctx.body["exams"]) if "exams" in ctx.body else \
        ctx.conn.execute("SELECT exams FROM topics WHERE id = ?", (tid,)).fetchone()[0]
    _unique(lambda: ctx.conn.execute("UPDATE topics SET name = ?, chapter = ?, exams = ? WHERE id = ?",
                                     (name, str(ctx.body.get("chapter") or "").strip()[:80], tags, tid)), "A topic with that name exists.")
    return {"ok": True}


@route("DELETE", r"/api/admin/topics/(\d+)", role="admin")
def admin_delete_topic(ctx, tid):
    tid = _custom_topic(ctx, tid)
    if ctx.conn.execute("SELECT 1 FROM questions WHERE topic_id = ?", (tid,)).fetchone() or \
            ctx.conn.execute("SELECT 1 FROM passages WHERE topic_id = ?", (tid,)).fetchone():
        raise ApiError(400, "Teachers have questions under this topic, so it cannot be removed.")
    ctx.conn.execute("DELETE FROM topics WHERE id = ?", (tid,))
    return {"ok": True}


@route("POST", r"/api/admin/workspaces", role="admin")
def admin_add_workspace(ctx):
    """A question bank: one subject of one exam domain."""
    exam = str(need(ctx.body, "exam", "Exam"))
    if exam not in exams(ctx):
        raise ApiError(400, "Choose one of your institute's exams.")
    need_domain(ctx, exam)
    sid = int(need(ctx.body, "subject_id", "Subject"))
    sub = ctx.conn.execute("SELECT master_key FROM subjects WHERE id = ?", (sid,)).fetchone()
    if not sub:
        raise ApiError(404, "Subject not found.")
    if sub["master_key"] and sub["master_key"] not in syllabus.subjects_for([exam]):
        raise ApiError(400, f"{control.EXAM_NAMES.get(exam, exam)} has no such subject.")
    if ctx.conn.execute("SELECT 1 FROM workspaces WHERE exam = ? AND subject_id = ?", (exam, sid)).fetchone():
        raise ApiError(400, "That exam already has a bank for this subject.")
    return {"id": ctx.conn.execute("INSERT INTO workspaces (exam, subject_id) VALUES (?, ?)", (exam, sid)).lastrowid}


@route("POST", r"/api/admin/workspaces/missing", role="admin")
def admin_missing_workspaces(ctx):
    """Make a bank for every subject of the exam that has none yet."""
    exam = str(need(ctx.body, "exam", "Exam"))
    if exam not in exams(ctx):
        raise ApiError(400, "Choose one of your institute's exams.")
    need_domain(ctx, exam)
    return {"made": batchmod.make_missing_banks(ctx.conn, exam)}


@route("PUT", r"/api/admin/workspaces/(\d+)", role="admin")
def admin_edit_workspace(ctx, wid):
    """Give an older bank (from before exam domains) its exam."""
    wid = int(wid)
    row = ctx.conn.execute("SELECT exam, subject_id FROM workspaces WHERE id = ?", (wid,)).fetchone()
    if not row:
        raise ApiError(404, "Question bank not found.")
    if row["exam"]:
        raise ApiError(400, "This bank already belongs to an exam.")
    exam = str(need(ctx.body, "exam", "Exam"))
    if exam not in exams(ctx):
        raise ApiError(400, "Choose one of your institute's exams.")
    need_domain(ctx, exam)
    ctx.conn.execute("UPDATE workspaces SET exam = ? WHERE id = ?", (exam, wid))
    return {"ok": True}


@route("DELETE", r"/api/admin/workspaces/(\d+)", role="admin")
def admin_delete_workspace(ctx, wid):
    wid = need_bank_admin(ctx, wid)
    if ctx.conn.execute("SELECT 1 FROM questions WHERE workspace_id = ?", (wid,)).fetchone() or \
            ctx.conn.execute("SELECT 1 FROM papers WHERE workspace_id = ?", (wid,)).fetchone():
        raise ApiError(400, "This bank has questions or papers, so it cannot be removed.")
    if ctx.conn.execute("SELECT 1 FROM exam_sections WHERE workspace_id = ?", (wid,)).fetchone():
        raise ApiError(400, "This bank is a section of an exam. Remove it from the exam first.")
    ctx.conn.execute("DELETE FROM workspaces WHERE id = ?", (wid,))
    return {"ok": True}


def need_format_exams(ctx, spec):
    """A format tied to exams: they must be this institute's, and the person must run each of them."""
    for code in spec.get("exams") or []:
        if code not in exams(ctx):
            raise ApiError(400, "That exam is not part of your institute's package.")
        need_domain(ctx, code)


@route("POST", r"/api/admin/templates", role="admin")
def admin_add_template(ctx):
    need_custom_patterns(ctx)
    name, spec = need(ctx.body, "name", "Format name"), validate_spec(ctx.body.get("spec"))
    need_format_exams(ctx, spec)
    return {"id": _unique(lambda: ctx.conn.execute("INSERT INTO templates (name, spec) VALUES (?, ?)",
                                                  (name, json.dumps(spec))).lastrowid, "A format with that name exists.")}


@route("PUT", r"/api/admin/templates/(\d+)", role="admin")
def admin_edit_template(ctx, tid):
    need_custom_patterns(ctx)
    if pattern_row(ctx, tid)[1].get("builtin"):
        raise ApiError(400, "Exam patterns are built in and kept up to date for you, so they cannot be changed. "
                            "Make your own pattern instead.")
    need_format_exams(ctx, pattern_row(ctx, tid)[1])
    name, spec = need(ctx.body, "name", "Format name"), validate_spec(ctx.body.get("spec"))
    need_format_exams(ctx, spec)
    _unique(lambda: ctx.conn.execute("UPDATE templates SET name = ?, spec = ? WHERE id = ?", (name, json.dumps(spec), int(tid))),
            "A format with that name exists.")
    return {"ok": True}


@route("DELETE", r"/api/admin/templates/(\d+)", role="admin")
def admin_delete_template(ctx, tid):
    need_custom_patterns(ctx)
    if pattern_row(ctx, tid)[1].get("builtin"):
        raise ApiError(400, "Exam patterns are built in, so they cannot be deleted.")
    need_format_exams(ctx, pattern_row(ctx, tid)[1])
    using = [r["name"] for r in ctx.conn.execute("SELECT name FROM exams WHERE template_id = ? ORDER BY exam_date, id",
                                                 (int(tid),))]
    if using:
        names = ", ".join(using[:3]) + (f" and {len(using) - 3} more" if len(using) > 3 else "")
        raise ApiError(400, f"{len(using)} exam{'s' if len(using) != 1 else ''} use{'' if len(using) != 1 else 's'} "
                            f"this format ({names}). Change or delete {'those exams' if len(using) != 1 else 'that exam'} first.")
    ctx.conn.execute("DELETE FROM templates WHERE id = ?", (int(tid),))
    return {"ok": True}


# ----------------------------------------------------------------------------------------------
# Teacher routes: question bank
# ----------------------------------------------------------------------------------------------

FILTERS_BASIC = ("topic", "qtype", "difficulty", "review", "q", "material")
FILTERS_ADVANCED = ("source", "source_ref", "status", "starred", "nature", "figure", "topic_how", "difficulty_how",
                    "used_min", "used_max", "added_by", "added_from", "added_to", "multi_topic", "solution",
                    "level", "error_bank")


@route("GET", r"/api/ws/(\d+)/questions", role="teacher")
def ws_questions(ctx, ws):
    """The bank with filters. Basic: topic (a question with several topics shows under each), type, difficulty,
    review state, search. Advanced: source (own or PYQ), its reference (year, shift), state for the chosen batches
    (batches=1,2), starred, nature (numerical or theory), with or without a figure, how the topic and difficulty were
    tagged, times used, who added it and when, several topics, with or without a solution."""
    ws = bank(ctx, ws, *access.VIEW_BANK)
    q = lambda k: (ctx.query.get(k, [""])[0] or "").strip()  # noqa: E731
    bids = req_batches(ctx, ws)
    expr, sargs = engine.status_sql("q", bids)
    where, args = ["q.workspace_id = ?"], [ws]
    if q("topic"):
        where.append(engine.in_topic_sql("q"))
        args += [q("topic"), q("topic")]
    review = q("review") or "approved"
    if review == "pending":
        where.append("(q.review = 'pending' OR (q.review = 'approved' AND t.kind = 'unsorted'))")
    elif review == "returned":
        where.append("q.review = 'returned'")
    elif review == "approved":
        where.append("q.review = 'approved' AND t.kind != 'unsorted'")
    else:
        raise ApiError(400, "Choose approved, pending or returned questions.")
    for key, col in (("difficulty", "q.difficulty"), ("source", "q.source"), ("nature", "q.nature")):
        if q(key):
            where.append(f"{col} = ?")
            args.append(q(key))
    kind = q("qtype")
    if kind == "comprehension":  # paragraph questions are listed under their own filter
        where.append("q.passage_id IS NOT NULL")
    elif kind:
        where.append("q.qtype = ? AND q.passage_id IS NULL")
        args.append(kind)
    if q("q"):
        where.append("q.text_key LIKE ?")
        args.append("%" + engine.text_key(q("q")) + "%")
    if q("source_ref"):
        where.append("q.source_ref LIKE ?")
        args.append("%" + q("source_ref")[:100] + "%")
    if q("status"):
        where.append(f"{expr} = ?")
        args += sargs + [q("status")]
    if q("starred") in ("1", "0"):
        where.append("q.starred = ?")
        args.append(int(q("starred")))
    if q("figure") == "1":
        where.append("(q.figure_id IS NOT NULL OR q.text LIKE '%[[fig:%')")
    elif q("figure") == "0":
        where.append("(q.figure_id IS NULL AND q.text NOT LIKE '%[[fig:%')")
    if q("solution") == "1":
        where.append("(q.solution != '' OR q.solution_figure_id IS NOT NULL)")
    elif q("solution") == "0":
        where.append("(q.solution = '' AND q.solution_figure_id IS NULL)")
    if q("topic_how") in ("0", "1", "2"):
        where.append("q.topic_auto = ?")
        args.append(int(q("topic_how")))
    if q("difficulty_how") in ("0", "1"):
        where.append("q.difficulty_auto = ?")
        args.append(int(q("difficulty_how")))
    marks = ",".join("?" * len(bids))
    times = (f"(SELECT COALESCE(SUM(u.times_used), 0) FROM question_usage u WHERE u.question_id = q.id AND u.batch_id IN ({marks}))"
             if bids else "(SELECT COALESCE(SUM(u.times_used), 0) FROM question_usage u WHERE u.question_id = q.id)")
    for key, op in (("used_min", ">="), ("used_max", "<=")):
        if q(key).isdigit():
            where.append(f"{times} {op} ?")
            args += list(bids) + [int(q(key))]
    if q("added_by").isdigit():
        where.append("q.added_by = ?")
        args.append(int(q("added_by")))
    for key, op in (("added_from", ">="), ("added_to", "<")):
        if q(key):
            try:
                day = time.mktime(time.strptime(q(key), "%Y-%m-%d")) + (86400 if key == "added_to" else 0)
            except ValueError:
                raise ApiError(400, "Dates are YYYY-MM-DD.")
            where.append(f"q.created_at {op} ?")
            args.append(day)
    if q("multi_topic") == "1":
        where.append("EXISTS (SELECT 1 FROM question_topics x WHERE x.question_id = q.id)")
    if q("material") == "-":  # no material given
        where.append(engine.material_sql("q") + " = ''")
    elif q("material"):
        where.append(engine.material_sql("q") + " = ? COLLATE NOCASE")
        args.append(q("material")[:60])
    if q("level") in ("0", "1", "2", "3", "4"):
        where.append("q.level = ?")
        args.append(int(q("level")))
    if q("error_bank") in ("0", "1"):
        where.append("q.error_bank = ?")
        args.append(int(q("error_bank")))
    try:
        limit = max(1, min(int(q("limit") or 50), 200))
        offset = max(0, int(q("offset") or 0))
    except ValueError:
        raise ApiError(400, "limit and offset must be numbers.")
    base = (" FROM questions q JOIN topics t ON t.id = q.topic_id LEFT JOIN passages p ON p.id = q.passage_id "
            "LEFT JOIN users ab ON ab.id = q.added_by WHERE " + " AND ".join(where))
    if q("ids_only") == "1":  # "Select all": every question the filter shows, not only the loaded page
        return {"ids": [r[0] for r in ctx.conn.execute("SELECT q.id" + base, args)]}
    total = ctx.conn.execute("SELECT COUNT(*)" + base, args).fetchone()[0]
    rows = ctx.conn.execute(f"SELECT q.*, t.name AS topic, t.kind AS topic_kind, p.text AS passage_text, p.figure_id AS passage_figure_id, "
                            f"ab.name AS added_by_name, {expr} AS bstatus, {times} AS btimes, "
                            "(SELECT scale FROM figures f WHERE f.id = q.figure_id) AS figure_scale, "
                            "(SELECT whole FROM figures f WHERE f.id = q.figure_id) AS figure_whole" + base +
                            " ORDER BY CASE WHEN q.passage_id IS NULL THEN q.id ELSE (SELECT MAX(m.id) FROM questions m WHERE m.passage_id = q.passage_id) END DESC,"
                            " q.passage_pos ASC, q.id DESC LIMIT ? OFFSET ?",
                            sargs + list(bids) + args + [limit, offset]).fetchall()
    extra = {}
    if rows:
        for r in ctx.conn.execute("SELECT qt.question_id, t.id, t.name FROM question_topics qt JOIN topics t ON t.id = qt.topic_id "
                                  "WHERE qt.question_id IN (%s)" % ",".join("?" * len(rows)), [r["id"] for r in rows]):
            extra.setdefault(r[0], []).append({"id": r[1], "name": r[2]})
    people = [dict(r) for r in ctx.conn.execute("SELECT DISTINCT u.id, u.name FROM questions q JOIN users u ON u.id = q.added_by "
                                                 "WHERE q.workspace_id = ? ORDER BY u.name", (ws,))]
    return {"total": total, "questions": [question_json(r, extra.get(r["id"])) for r in rows],
            "filters": {"basic": FILTERS_BASIC, "advanced": FILTERS_ADVANCED, "people": people}}


@route("POST", r"/api/ws/(\d+)/questions/(\d+)/error-bank", role="teacher")
def ws_error_bank(ctx, ws, qid):
    """Take a question out of the error bank (on: false), or put one in by hand (on: true)."""
    ws = own_workspace(ctx, ws)
    on = bool(ctx.body.get("on"))
    row = ctx.conn.execute("SELECT error_bank FROM questions WHERE id = ? AND workspace_id = ?", (int(qid), ws)).fetchone()
    if not row:
        raise ApiError(404, "Question not found.")
    if on and not row["error_bank"]:
        ctx.conn.execute("DELETE FROM question_usage WHERE question_id = ?", (int(qid),))  # fresh again, as when a test adds it
    ctx.conn.execute("UPDATE questions SET error_bank = ? WHERE id = ?", (1 if on else 0, int(qid)))
    return {"ok": True, "error_bank": on}


@route("GET", r"/api/ws/(\d+)/materials", role="teacher")
def ws_materials(ctx, ws):
    """Material names used in the institute, for suggestions while typing, with how many questions each has here."""
    ws = bank(ctx, ws, *access.VIEW_BANK)
    return {"materials": engine.materials(ctx.conn, ws)}


def _save_topics(ctx, ws, qid):
    if isinstance(ctx.body.get("topics"), list):
        engine.set_extra_topics(ctx.conn, qid, ctx.body["topics"], engine.workspace_row(ctx.conn, ws))


@route("POST", r"/api/ws/(\d+)/questions", role="teacher", usage="questions_added")
def ws_add_question(ctx, ws):
    ws = own_workspace(ctx, ws)
    qid = track_new_questions(ctx, ws, lambda: engine.add_question(ctx.conn, ws, ctx.body))
    _save_topics(ctx, ws, qid)
    return {"id": qid}


@route("PUT", r"/api/ws/(\d+)/questions/(\d+)", role="teacher")
def ws_edit_question(ctx, ws, qid):
    """Who adds questions edits them; a reviewer may correct them too, and so may a paper's maker or reviewer from a
    draft paper the question is in (paper_id). A returned question goes back for review."""
    ws = int(ws)
    if not (access.perms_on(ctx.conn, ctx.user, ws) & {"questions", "review_questions"}) and not in_changeable_paper(ctx, ws, qid):
        ws = bank(ctx, ws, "questions", "review_questions")  # raises the usual message
    engine.update_question(ctx.conn, ws, int(qid), ctx.body)
    _save_topics(ctx, ws, int(qid))
    ctx.conn.execute("UPDATE questions SET review = 'pending' WHERE id = ? AND review = 'returned'", (int(qid),))
    return {"ok": True}


@route("DELETE", r"/api/ws/(\d+)/questions/(\d+)", role="teacher")
def ws_delete_question(ctx, ws, qid):
    ws = own_workspace(ctx, ws)
    engine.delete_question(ctx.conn, ws, int(qid))
    return {"ok": True}


@route("POST", r"/api/ws/(\d+)/questions/delete", role="teacher")
def ws_delete_questions(ctx, ws):
    """{ids, check, with_drafts}: delete many questions. check=true only counts. A question in a finalized paper is
    kept (that paper stays in the history). A question in a draft paper is kept too, unless with_drafts=true: then
    those draft papers are deleted with it."""
    ws = own_workspace(ctx, ws)
    ids = ctx.body.get("ids")
    if not isinstance(ids, list) or not 1 <= len(ids) <= 20000:
        raise ApiError(400, "Choose the questions to delete.")
    try:
        ids = sorted({int(i) for i in ids})
    except (TypeError, ValueError):
        raise ApiError(400, "Questions are given by their ids.")
    found, in_final, drafts_of = [], set(), {}
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        marks = ",".join("?" * len(chunk))
        found += [r[0] for r in ctx.conn.execute(f"SELECT id FROM questions WHERE workspace_id = ? AND id IN ({marks})", [ws] + chunk)]
        for r in ctx.conn.execute(f"SELECT i.question_id, p.id, p.status FROM paper_items i JOIN papers p ON p.id = i.paper_id "
                                  f"WHERE i.question_id IN ({marks})", chunk):
            if r[2] == "draft":
                drafts_of.setdefault(r[0], set()).add(r[1])
            else:
                in_final.add(r[0])
    found = set(found)
    in_final &= found
    in_drafts = {qid for qid in drafts_of if qid in found and qid not in in_final}
    draft_papers = set().union(*[drafts_of[q] for q in in_drafts]) if in_drafts else set()
    # a draft paper that also holds a question kept for a final paper is still deleted: drafts are throwaway
    with_drafts = ctx.body.get("with_drafts") is True
    deletable = found - in_final - (set() if with_drafts else in_drafts)
    summary = {"selected": len(found), "in_final": len(in_final), "in_drafts": len(in_drafts),
               "draft_papers": len(draft_papers), "deletable": len(deletable)}
    if ctx.body.get("check") is True:
        return summary
    if with_drafts:
        for pid in draft_papers:
            ctx.conn.execute("DELETE FROM papers WHERE id = ? AND status = 'draft'", (pid,))
    touched = set()
    doomed = sorted(deletable)
    for start in range(0, len(doomed), 500):
        chunk = doomed[start:start + 500]
        marks = ",".join("?" * len(chunk))
        touched.update(r[0] for r in ctx.conn.execute(f"SELECT DISTINCT passage_id FROM questions WHERE passage_id IS NOT NULL AND id IN ({marks})", chunk))
        ctx.conn.execute(f"DELETE FROM questions WHERE id IN ({marks})", chunk)
    for pid in touched:  # an empty paragraph is useless
        if not ctx.conn.execute("SELECT 1 FROM questions WHERE passage_id = ?", (pid,)).fetchone():
            ctx.conn.execute("DELETE FROM passages WHERE id = ?", (pid,))
    summary.update(deleted=len(doomed), papers_deleted=len(draft_papers) if with_drafts else 0)
    return summary


MAX_PICK = 5000  # questions approved, returned, starred or moved in one go ("Pick all" on a whole bank)


def _question_ids(ctx, ws):
    ids = ctx.body.get("ids")
    if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_PICK:
        raise ApiError(400, f"Choose between 1 and {MAX_PICK} questions.")
    try:
        ids = [int(i) for i in ids]
    except (TypeError, ValueError):
        raise ApiError(400, "Questions are given by their ids.")
    found = [r[0] for r in ctx.conn.execute("SELECT id FROM questions WHERE workspace_id = ? AND id IN (%s)" % ",".join("?" * len(ids)),
                                             [ws] + ids)]
    # a paragraph is reviewed and starred as a whole
    passages = [r[0] for r in ctx.conn.execute("SELECT DISTINCT passage_id FROM questions WHERE passage_id IS NOT NULL AND id IN (%s)"
                                                % ",".join("?" * len(found)), found)] if found else []
    for pid in passages:
        found += [r[0] for r in ctx.conn.execute("SELECT id FROM questions WHERE passage_id = ?", (pid,))]
    return sorted(set(found))


@route("POST", r"/api/ws/(\d+)/review", role="teacher")
def ws_review_questions(ctx, ws):
    """{ids, action: approve | return, note}: approved questions can go into papers; returned ones go back to who
    added them with the note."""
    ws = bank(ctx, ws, "review_questions")
    action = ctx.body.get("action")
    if action not in ("approve", "return"):
        raise ApiError(400, "Approve or return.")
    note = str(ctx.body.get("note") or "").strip()[:500]
    if action == "return" and not note:
        raise ApiError(400, "Say what needs fixing when you return a question.")
    ids = _question_ids(ctx, ws)
    marks = ",".join("?" * len(ids))
    skipped = 0
    if action == "approve" and ids:
        # A question with no topic yet can't be approved; the rest of the picked questions still are.
        unsorted = {r[0] for r in ctx.conn.execute(
            f"SELECT q.id FROM questions q JOIN topics t ON t.id = q.topic_id WHERE q.id IN ({marks}) AND t.kind = 'unsorted'", ids)}
        if unsorted:
            passages = {r[0] for r in ctx.conn.execute(
                "SELECT DISTINCT passage_id FROM questions WHERE passage_id IS NOT NULL AND id IN (%s)" % ",".join("?" * len(unsorted)),
                list(unsorted))}
            held = unsorted | {i for i, p in ctx.conn.execute(f"SELECT id, passage_id FROM questions WHERE id IN ({marks})", ids)
                               if p in passages}
            skipped = len(held)
            ids = [i for i in ids if i not in held]
            if not ids:
                raise ApiError(400, "Choose a topic for each unsorted question before approving.")
            marks = ",".join("?" * len(ids))
    ctx.conn.execute(f"UPDATE questions SET review = ?, review_note = ? WHERE id IN ({marks})",
                     ["approved" if action == "approve" else "returned", "" if action == "approve" else note] + ids)
    if action == "return":
        for (uid,) in ctx.conn.execute(f"SELECT DISTINCT added_by FROM questions WHERE added_by IS NOT NULL AND id IN ({marks})", ids).fetchall():
            if uid != ctx.user["id"]:
                notify.add_in_app(ctx.conn, uid, "Questions returned for changes", note, f"#/ws/{ws}/check/returned")
    return {"updated": len(ids), "skipped_unsorted": skipped}


@route("POST", r"/api/ws/(\d+)/star", role="teacher")
def ws_star_questions(ctx, ws):
    """{ids, starred: true|false}: a starred question always counts as fresh, even after it was used."""
    ws = bank(ctx, ws, "review_questions")
    ids = _question_ids(ctx, ws)
    ctx.conn.execute("UPDATE questions SET starred = ? WHERE id IN (%s)" % ",".join("?" * len(ids)),
                     [1 if ctx.body.get("starred", True) else 0] + ids)
    return {"updated": len(ids)}


@route("POST", r"/api/ws/(\d+)/passages", role="teacher")
def ws_add_passage(ctx, ws):
    ws = own_workspace(ctx, ws)
    return {"passage_id": track_new_questions(ctx, ws, lambda: engine.create_passage(ctx.conn, ws, ctx.body))}


@route("PUT", r"/api/ws/(\d+)/passages/(\d+)", role="teacher")
def ws_edit_passage(ctx, ws, pid):
    ws = bank(ctx, ws, "questions", "review_questions")
    engine.update_passage(ctx.conn, ws, int(pid), ctx.body)
    return {"ok": True}


@route("DELETE", r"/api/ws/(\d+)/passages/(\d+)", role="teacher")
def ws_delete_passage(ctx, ws, pid):
    ws = own_workspace(ctx, ws)
    engine.delete_passage(ctx.conn, ws, int(pid))
    return {"ok": True}


@route("POST", r"/api/ws/(\d+)/import", role="teacher")
def ws_import(ctx, ws):
    ws = own_workspace(ctx, ws)
    return track_new_questions(ctx, ws, lambda: engine.import_csv(
        ctx.conn, ws, str(ctx.body.get("csv", "")), "pyq" if ctx.body.get("source") == "pyq" else "new",
        str(ctx.body.get("source_ref") or "")[:200]))


@route("GET", r"/api/ws/(\d+)/paper-counts", role="teacher")
def ws_paper_counts(ctx, ws):
    """What Make a paper needs and nothing more: counts per topic, type, state and level, own bank and library."""
    ws = bank(ctx, ws, "generate")
    bids = req_batches(ctx, ws)
    sid = ctx.conn.execute("SELECT subject_id FROM workspaces WHERE id = ?", (ws,)).fetchone()[0]
    taught = {str(b): subs.get(sid, []) for b, subs in topicsview.taught(ctx.conn, sid).items()}
    return {"topics": engine.bank_stats(ctx.conn, ws, bids), "library": library_stats(ctx, ws, bids), "taught": taught,
            "materials": engine.material_stats(ctx.conn, ws, bids), "error_bank": engine.error_bank_stats(ctx.conn, ws, bids)}


@route("GET", r"/api/ws/(\d+)/stats", role="teacher")
def ws_stats(ctx, ws):
    ws = bank(ctx, ws, *access.VIEW_BANK)
    bids = req_batches(ctx, ws)
    untagged = ctx.conn.execute(
        "SELECT COUNT(*) FROM questions WHERE workspace_id = ? AND difficulty_auto = 0", (ws,)).fetchone()[0]
    return {"topics": engine.bank_stats(ctx.conn, ws, bids), "counts": workspace_counts(ctx.conn, ws),
            "untagged": untagged, "ai": {"enabled": ai.enabled(), "model": ai.model_name()},
            "library": library_stats(ctx, ws, bids)}


@route("GET", r"/api/ws/(\d+)/home", role="teacher")
def ws_home(ctx, ws):
    """Bank home: how well stocked the bank is (for people who may see its questions), its next exam and the last
    week's work on it. ?batches= picks the batches that count as fresh, as on View bank."""
    ws = bank(ctx, ws)
    conn = ctx.conn
    perms = access.perms_on(conn, ctx.user, ws)
    w = conn.execute(WS_SELECT + " WHERE w.id = ?", (ws,)).fetchone()
    out = {"counts": workspace_counts(conn, ws), "thin": topicsview.THIN, "good": topicsview.GOOD,
           "stock": None, "next_exam": None, "activity": None}
    if perms & set(access.VIEW_BANK):
        bids = req_batches(ctx, ws)
        stats = engine.bank_stats(conn, ws, bids)
        types, totals, per_topic = {}, {"fresh": 0, "used": 0, "set_aside": 0}, {}
        for t in stats:
            n = 0
            for qtype, ty in t["types"].items():
                agg = types.setdefault(qtype, {"fresh": 0, "used": 0, "set_aside": 0, "levels": {"1": 0, "2": 0, "3": 0}})
                for k in totals:
                    agg[k] += ty[k]
                for lv, c in ty["levels"].items():
                    agg["levels"][lv] += c
                n += ty["fresh"] + ty["used"]
            per_topic[t["topic_id"]] = n
        # bank_stats counts a question under each of its topics, so the totals come from the questions themselves
        expr, args = engine.status_sql("q", bids or engine.batch_ids_for(conn, w))
        for r in conn.execute(f"SELECT {expr} AS status, COUNT(*) AS n FROM questions q WHERE q.workspace_id = ? "
                              "AND q.passage_id IS NULL AND q.review = 'approved' GROUP BY status", args + [ws]):
            totals[r["status"]] = r["n"]
        syllabus_topics = [t for t in topic_list(conn, w["subject_id"], ws, w["exam"])
                           if t["active"] and t["kind"] in ("master", "custom")]
        thin = [{"id": t["id"], "name": t["name"], "chapter": t["chapter"], "questions": per_topic.get(t["id"], 0)}
                for t in syllabus_topics if per_topic.get(t["id"], 0) < topicsview.THIN]
        thin.sort(key=lambda t: t["questions"])
        out["stock"] = {"types": types, "totals": totals, "thin_count": len(thin), "thin_topics": thin[:6],
                        "topics": len(syllabus_topics)}
    today = control.today_ist()
    row = conn.execute(
        "SELECT s.id, s.paper_id, s.submitted_at, e.id AS exam_id, e.name, e.exam_date, e.papers_due, "
        "(SELECT GROUP_CONCAT(b.name, ', ') FROM exam_batches eb JOIN batches b ON b.id = eb.batch_id "
        " WHERE eb.exam_id = e.id) AS batch "
        "FROM exam_sections s JOIN exams e ON e.id = s.exam_id WHERE s.workspace_id = ? AND e.exam_date >= ? "
        "ORDER BY e.exam_date, e.id LIMIT 1", (ws, today.isoformat())).fetchone()
    if row:
        due = row["papers_due"] or row["exam_date"]
        draft = conn.execute("SELECT id, title, review_state FROM papers WHERE exam_section_id = ? AND status = 'draft' "
                             "ORDER BY created_at DESC LIMIT 1", (row["id"],)).fetchone()
        if row["paper_id"]:
            stage = "final"
        elif draft:
            stage = {"pending": "review", "returned": "returned", "approved": "approved"}.get(draft["review_state"], "draft")
        else:
            stage = "none"
        out["next_exam"] = {"section_id": row["id"], "exam_id": row["exam_id"], "name": row["name"],
                            "exam_date": row["exam_date"], "papers_due": due, "batch": row["batch"] or "",
                            "days_left": (date.fromisoformat(row["exam_date"]) - today).days,
                            "due_days_left": (date.fromisoformat(due) - today).days,
                            "stage": stage, "paper_id": row["paper_id"] or (draft["id"] if draft else None),
                            "paper_title": (draft["title"] if draft else "")}
    since = time.time() - 7 * 86400
    added = [dict(r) for r in conn.execute(
        "SELECT COALESCE(u.name, '') AS name, COUNT(*) AS n FROM questions q LEFT JOIN users u ON u.id = q.added_by "
        "WHERE q.workspace_id = ? AND q.created_at >= ? GROUP BY q.added_by ORDER BY n DESC", (ws, since))]
    papers = [dict(r) for r in conn.execute(
        "SELECT p.id, p.title, p.status, p.review_state, p.created_at, COALESCE(u.name, '') AS by "
        "FROM papers p LEFT JOIN users u ON u.id = p.created_by WHERE p.workspace_id = ? AND p.created_at >= ? "
        "ORDER BY p.created_at DESC", (ws, since))]
    out["activity"] = {"added": added, "added_total": sum(a["n"] for a in added), "papers": papers[:5],
                       "papers_total": len(papers),
                       "papers_review": conn.execute("SELECT COUNT(*) FROM papers WHERE workspace_id = ? AND status = 'draft' "
                                                     "AND review_state = 'pending'", (ws,)).fetchone()[0],
                       "papers_returned": conn.execute("SELECT COUNT(*) FROM papers WHERE workspace_id = ? AND status = 'draft' "
                                                       "AND review_state = 'returned'", (ws,)).fetchone()[0]}
    return out


def library_exams_for(ctx, ws):
    """The library questions a bank may draw: its exam domain's (boards use the exams whose syllabus they share),
    or every exam of the institute for an older bank without a domain."""
    exam = access.bank_exam(ctx.conn, ws)
    return [exam] if exam and exam in library.EXAM_BITS else ([] if exam else exams(ctx))


def library_stats(ctx, ws, bids=()):
    """What the PYQ library offers this bank, per topic id: {available, total, topics: {id: types}}."""
    m = library.mask(library_exams_for(ctx, ws))
    if not m or not library.attached(ctx.conn) or ctx.institute["licence"]["state"] != "active":
        return {"available": False, "total": 0, "topics": {}}
    by_key = library.stats(ctx.conn, bids, m)
    topics = {}
    for r in ctx.conn.execute("SELECT t.id, t.master_key FROM topics t JOIN workspaces w ON w.subject_id = t.subject_id "
                              "WHERE w.id = ? AND t.kind = 'master' AND t.active = 1", (ws,)):
        if r["master_key"] in by_key:
            topics[str(r["id"])] = by_key[r["master_key"]]
    total = sum(x["fresh"] + x["used"] + x["set_aside"] for ty in topics.values() for x in ty.values())
    return {"available": True, "total": total, "topics": topics}


@route("GET", r"/api/ws/(\d+)/library", role="teacher", access="write")
def ws_library(ctx, ws):
    """Browse the PYQ library questions this workspace may use (its subject's syllabus topics, the institute's
    exams), with their state in this workspace. Not while the licence is read-only."""
    ws = bank(ctx, ws, "generate", "questions")
    m = library.mask(library_exams_for(ctx, ws))
    bids = req_batches(ctx, ws)
    keys = {r["master_key"]: r["id"] for r in ctx.conn.execute(
        "SELECT t.id, t.master_key FROM topics t JOIN workspaces w ON w.subject_id = t.subject_id "
        "WHERE w.id = ? AND t.kind = 'master' AND t.active = 1", (ws,))}
    q = lambda k: (ctx.query.get(k, [""])[0] or "").strip()  # noqa: E731
    topic_key = None
    if q("topic"):
        topic_key = next((k for k, tid in keys.items() if str(tid) == q("topic")), None)
        if topic_key is None:
            return {"questions": [], "total": 0, "available": library.attached(ctx.conn)}
    try:
        limit, offset = min(max(int(q("limit") or 30), 1), 100), max(int(q("offset") or 0), 0)
    except ValueError:
        raise ApiError(400, "limit and offset must be numbers.")
    res = library.browse(ctx.conn, bids, m, set(keys), topic_key, q("qtype") or None, q("status") or None, q("q") or None, limit, offset)
    out = []
    for r in res["questions"]:
        item = library.to_json(r)
        item.update(topic_id=keys.get(r["topic_key"]), status=r["status"], times_used=r["times_used"],
                    passage_text=r["passage_text"],
                    passage_figure_url=f"/api/library/figures/p{r['passage_id']}" if r["passage_figure"] else None)
        out.append(item)
    return {"questions": out, "total": res["total"], "available": library.attached(ctx.conn)}


@route("GET", r"/api/library/figures/([qps])(\d+)")
def library_figure(ctx, kind, num):
    """A library figure: q = a question's figure, s = its solution picture, p = a paragraph's figure. Only while the
    licence is active. Teachers see figures of the institute's exams, or ones on their papers; admins only ones on
    finalized papers."""
    if not library.attached(ctx.conn) or not library_lent(ctx):
        raise ApiError(404, "Figure not found.")
    table = "passages" if kind == "p" else "questions"
    row = ctx.conn.execute(f"SELECT * FROM lib.{table} WHERE id = ?", (int(num),)).fetchone()
    name = library.col(row, "solution_figure") if kind == "s" else (row["figure"] if row else "")
    path = library.figure_file(name) if name else None
    if not path:
        raise ApiError(404, "Figure not found.")
    member = "i.lib_qid IN (SELECT id FROM lib.questions WHERE passage_id = ?)" if kind == "p" else "i.lib_qid = ?"
    banks = access.banks_for(ctx.conn, ctx.user)
    browsing = any(p & {"generate", "questions"} for p in banks.values())
    allowed = (browsing and row["exam_mask"] & library.mask(exams(ctx))) or any(
        ctx.conn.execute("SELECT 1 FROM paper_items i JOIN papers p ON p.id = i.paper_id "
                         f"WHERE p.workspace_id = ? AND {member}" + ("" if perms & set(access.VIEW_BANK) else " AND p.status = 'final'"),
                         (ws_id, int(num))).fetchone() for ws_id, perms in banks.items())
    if not allowed:
        raise ApiError(404, "Figure not found.")
    mime = "image/jpeg" if path.endswith(".jpg") else "image/png" if path.endswith(".png") else "image/webp"
    with open(path, "rb") as fh:
        return Raw(mime, fh.read(), "private, max-age=86400, immutable")


@route("POST", r"/api/ws/(\d+)/questions/topic", role="teacher")
def ws_set_topic(ctx, ws):
    """Put questions into a topic (from the Unsorted list or anywhere). Paragraphs move whole."""
    ws = bank(ctx, ws, "questions", "review_questions")
    ids = ctx.body.get("ids") or []
    if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_PICK:
        raise ApiError(400, f"Choose between 1 and {MAX_PICK} questions.")
    return {"moved": engine.set_topic(ctx.conn, ws, ids, ctx.body.get("topic_id"))}


@route("GET", r"/api/ws/(\d+)/topic-suggestions", role="teacher")
def ws_topic_suggestions(ctx, ws):
    ws = bank(ctx, ws, "questions", "review_questions")
    try:
        ids = [int(x) for x in (ctx.query.get("ids", [""])[0]).split(",") if x][:100]
    except ValueError:
        raise ApiError(400, "ids must be numbers.")
    return {"suggestions": {str(k): v for k, v in engine.topic_suggestions(ctx.conn, ws, ids).items()}}


@route("POST", r"/api/ws/(\d+)/sort", role="teacher", usage="topic_sorts")
def ws_auto_sort(ctx, ws):
    """Match the Unsorted questions (or one custom topic's questions) again; only confident matches move."""
    ws = own_workspace(ctx, ws)
    tid = ctx.body.get("topic_id")
    return engine.auto_sort(ctx.conn, ws, int(tid) if tid not in (None, "") else None, use_ai=bool(ctx.body.get("ai", True)))


@route("GET", r"/api/ws/(\d+)/export", role="teacher")
def ws_export(ctx, ws):
    """The bank's questions as a zip (JSON, CSV and figures). Allowed while the licence is read-only."""
    ws = own_workspace(ctx, ws)
    name = re.sub(r"[^A-Za-z0-9]+", "_", "questions_" + bank_name(ctx.conn.execute(WS_SELECT + " WHERE w.id = ?", (ws,)).fetchone())
                  ).strip("_") + ".zip"
    return Raw("application/zip", exporter.workspace_zip(ctx.conn, ws), disposition=f'attachment; filename="{name}"')


@route("POST", r"/api/ws/(\d+)/restore", role="teacher", raw=True, usage="questions_added")
def ws_restore(ctx, ws):
    """Load an "Export questions" zip (from this site or another Qrafted) into the bank: the entry of the bank's
    subject (or the only one), with its figures. New questions wait for review unless the person may review."""
    import tempfile
    import zipfile
    ws = own_workspace(ctx, ws)
    try:
        zf = zipfile.ZipFile(io.BytesIO(ctx.raw or b""))
    except zipfile.BadZipFile:
        raise ApiError(400, "That is not a .zip file. Use the file that \"Export questions\" gives.")
    names = zf.namelist()
    main = next((n for n in names if n.endswith("questions.json")), None)
    if not main or sum(i.file_size for i in zf.infolist()) > 300 * 1024 * 1024:
        raise ApiError(400, "This .zip has no questions.json, so it is not a Qrafted export.")
    try:
        entries = json.loads(zf.read(main).decode("utf-8"))
    except ValueError:
        raise ApiError(400, "The questions.json in this file is damaged.")
    if not isinstance(entries, list) or not entries:
        raise ApiError(400, "This export has no questions.")
    subject = ctx.conn.execute("SELECT s.name FROM workspaces w JOIN subjects s ON s.id = w.subject_id WHERE w.id = ?", (ws,)).fetchone()[0]
    mine = [e for e in entries if str(e.get("subject", "")).lower() == subject.lower()] or (entries if len(entries) == 1 else [])
    if not mine:
        raise ApiError(400, f"This export has no {subject} questions (it has: "
                            + ", ".join(sorted({str(e.get('subject')) for e in entries})) + "). Open the right bank.")
    folder = os.path.dirname(main)
    with tempfile.TemporaryDirectory() as tmp:
        figs = os.path.join(tmp, "figures")
        os.makedirs(figs)
        prefix = (folder + "/" if folder else "") + "figures/"
        for n in names:  # only plain file names inside figures/: nothing can be written outside the folder
            base = os.path.basename(n)
            if n.startswith(prefix) and base and base == n[len(prefix):] and not base.startswith("."):
                with open(os.path.join(figs, base), "wb") as fh:
                    fh.write(zf.read(n))
        total = {"added": 0, "paragraphs": 0, "skipped": 0, "unsorted": 0, "errors": []}

        def run():
            for e in mine:
                r = engine.restore_workspace(ctx.conn, ws, e, figs)
                for k in total:
                    total[k] += r[k]
        track_new_questions(ctx, ws, run)
    total["pending"] = "review_questions" not in access.perms_on(ctx.conn, ctx.user, ws)
    return total


@route("POST", r"/api/ws/(\d+)/solution-draft", role="teacher", usage="ai_drafts")
def ws_solution_draft(ctx, ws):
    """Only when the teacher asks: Gemini drafts a solution from the question's text. It is returned, not saved, and
    always marked unverified; the form keeps that mark until the teacher ticks that they checked it."""
    ws = bank(ctx, ws, "questions", "review_questions", "review_papers", "generate")
    b = ctx.body
    if not str(b.get("text") or "").strip():
        raise ApiError(400, "Write the question first.")
    if not ai.enabled():
        raise ApiError(400, ai.NO_KEY_MESSAGE)
    subject = ctx.conn.execute("SELECT s.name FROM workspaces w JOIN subjects s ON s.id = w.subject_id WHERE w.id = ?", (ws,)).fetchone()[0]
    question = {"qtype": b.get("qtype"), "text": b.get("text"), "options": b.get("options") if isinstance(b.get("options"), list) else [],
                "left": b.get("left") if isinstance(b.get("left"), list) else [],
                "right": b.get("right") if isinstance(b.get("right"), list) else [], "answer": b.get("answer")}
    try:
        draft = ai.draft_solution(subject, question)
    except ai.AiError as exc:
        raise ApiError(502, "We could not draft a solution just now. Try again or write it yourself.")
    return {"solution": draft["solution"], "answer": draft["answer"], "unverified": True,
            "label": "AI draft, unverified: check it before you rely on it."}


@route("POST", r"/api/ws/(\d+)/tag-difficulty", role="teacher")
def ws_tag_difficulty(ctx, ws):
    """Tag one batch of the bank's questions with Gemini. The screen repeats this call
    until nothing is left untagged."""
    ws = own_workspace(ctx, ws)
    try:
        limit = int(ctx.body.get("limit") or 20)
    except (TypeError, ValueError):
        limit = 20
    return engine.tag_bank_difficulties(ctx.conn, ws, limit)


# ----------------------------------------------------------------------------------------------
# Teacher routes: papers
# ----------------------------------------------------------------------------------------------

@route("POST", r"/api/ws/(\d+)/generate", role="teacher", usage="papers_generated")
def ws_generate(ctx, ws):
    ws = bank(ctx, ws, "generate")
    b = ctx.body
    counts = b.get("counts") if isinstance(b.get("counts"), dict) else {}
    try:
        pid = engine.generate_paper(ctx.conn, ws, int(b.get("template_id") or 0), b.get("topic_ids") or [],
                                    counts, str(b.get("title") or ""), b.get("seed"),
                                    priorities=b.get("priorities"), levels=b.get("levels"),
                                    library_exams=library_exams_for(ctx, ws) if b.get("library") else None,
                                    exam_section_id=b.get("exam_section_id") or None,
                                    layout=b.get("layout"), allowed=lambda spec: patterns.visible(spec, exams(ctx), custom_patterns(ctx)),
                                    batch_ids=batch_ids(b.get("batch_ids")), created_by=ctx.user["id"],
                                    materials=b.get("materials"), error_bank_only=bool(b.get("error_bank_only")))
    except (TypeError, ValueError):
        raise ApiError(400, "Check the counts and the seed: they must be whole numbers.")
    return {"paper_id": pid}


@route("GET", r"/api/ws/(\d+)/papers", role="any")
def ws_papers(ctx, ws):
    """The bank's papers: drafts and finalized ones for whoever can open the bank, finalized ones for printing."""
    ws = bank(ctx, ws)
    where = "" if access.perms_on(ctx.conn, ctx.user, ws) & set(access.VIEW_BANK) else " AND p.status = 'final'"
    rows = ctx.conn.execute(
        "SELECT p.id, p.title, p.status, p.created_at, p.finalized_at, p.review_state, p.review_note, "
        "(SELECT name FROM users u WHERE u.id = p.created_by) AS made_by, "
        "(SELECT GROUP_CONCAT(b.name, ', ') FROM paper_batches pb JOIN batches b ON b.id = pb.batch_id WHERE pb.paper_id = p.id) AS batches, "
        "(SELECT COUNT(*) FROM paper_items i WHERE i.paper_id = p.id) AS questions, "
        "(SELECT COUNT(*) FROM paper_replacements r WHERE r.paper_id = p.id) AS replacements "
        "FROM papers p WHERE p.workspace_id = ?" + where + " ORDER BY p.id DESC", (ws,)).fetchall()
    return {"papers": [dict(r) for r in rows]}


@route("GET", r"/api/papers", role="any")
def all_papers(ctx):
    """The Papers page: the papers of every bank the person may open, newest first (drafts only where they may see
    the bank's questions, finalized ones for printing). ?ws= keeps one bank's."""
    banks = access.banks_for(ctx.conn, ctx.user)
    only = ctx.query.get("ws", [""])[0]
    if only:
        banks = {k: v for k, v in banks.items() if str(k) == only}
    if not banks:
        return {"papers": [], "banks": []}
    full = [b for b, perms in banks.items() if perms & set(access.VIEW_BANK)]
    finals = [b for b in banks if b not in full]
    marks = lambda ids: ",".join("?" * len(ids)) or "NULL"  # noqa: E731
    rows = ctx.conn.execute(
        "SELECT p.id, p.workspace_id, p.title, p.status, p.created_at, p.finalized_at, p.review_state, p.review_note, "
        "(SELECT name FROM users u WHERE u.id = p.created_by) AS made_by, "
        "(SELECT GROUP_CONCAT(b.name, ', ') FROM paper_batches pb JOIN batches b ON b.id = pb.batch_id WHERE pb.paper_id = p.id) AS batches, "
        "(SELECT COUNT(*) FROM paper_items i WHERE i.paper_id = p.id) AS questions, "
        "(SELECT COUNT(*) FROM paper_replacements r WHERE r.paper_id = p.id) AS replacements "
        f"FROM papers p WHERE p.workspace_id IN ({marks(full)}) OR (p.workspace_id IN ({marks(finals)}) AND p.status = 'final') "
        "ORDER BY p.id DESC LIMIT 500", full + finals).fetchall()
    return {"papers": [dict(r, can_review="review_papers" in banks[r["workspace_id"]]) for r in rows],
            "banks": sorted(banks)}


@route("GET", r"/api/papers/(\d+)")
def paper_get(ctx, pid):
    """?print=1 is the print page: only admins and the printing staff print, and they print finalized papers."""
    p = paper_for(ctx, pid)
    if ctx.query.get("print", [""])[0] == "1" and not p["can_print"]:
        raise ApiError(403, "Only the printing staff and admins print papers, once they are final.")
    return p


@route("POST", r"/api/papers/(\d+)/replace", role="teacher")
def paper_replace(ctx, pid):
    """The paper maker, or a reviewer while the paper waits for review, swaps a question."""
    p = paper_for(ctx, pid)
    if not set(p["perms"]) & ({"generate", "review_papers"} if p["review_state"] == "pending" else {"generate"}):
        raise ApiError(403, "You do not have the permission to generate papers in this bank.")
    choose = ctx.body.get("choose")
    try:
        choose = int(choose) if choose not in (None, "") else None
    except (TypeError, ValueError):
        raise ApiError(400, "Pick one of the questions offered.")
    return engine.replace_item(ctx.conn, int(pid), int(need(ctx.body, "item_id", "item_id")),
                               library_exams=library_exams_for(ctx, p["workspace_id"]), choose=choose)


def paper_changer(ctx, pid):
    """A draft paper the person may change: its maker (generate), or a reviewer while it waits for review."""
    p = paper_for(ctx, pid)
    if p["status"] != "draft":
        raise ApiError(400, "Only a draft paper can be changed.")
    if not set(p["perms"]) & ({"generate", "review_papers"} if p["review_state"] == "pending" else {"generate"}):
        raise ApiError(403, "You do not have the permission to change this paper.")
    return p


@route("GET", r"/api/papers/(\d+)/items/(\d+)/candidates", role="teacher")
def paper_candidates(ctx, pid, iid):
    """A few questions to pick from when replacing one question of a draft."""
    p = paper_changer(ctx, pid)
    try:
        return engine.replace_candidates(ctx.conn, int(pid), int(iid), library_exams=library_exams_for(ctx, p["workspace_id"]))
    except engine.EngineError as exc:
        raise ApiError(400, str(exc))


@route("GET", r"/api/papers/(\d+)/items/(\d+)/question", role="teacher")
def paper_item_question(ctx, pid, iid):
    """The bank question behind one paper question, for editing it from the paper (the edit fixes the bank)."""
    p = paper_changer(ctx, pid)
    row = ctx.conn.execute("SELECT question_id FROM paper_items WHERE id = ? AND paper_id = ?", (int(iid), int(pid))).fetchone()
    if not row:
        raise ApiError(404, "That question is not in this paper.")
    if not row["question_id"]:
        raise ApiError(400, "PYQ library questions cannot be edited. Replace it instead.")
    r = ctx.conn.execute(
        "SELECT q.*, t.name AS topic, t.kind AS topic_kind, p.text AS passage_text, p.figure_id AS passage_figure_id, "
        "(SELECT scale FROM figures f WHERE f.id = q.figure_id) AS figure_scale, "
        "(SELECT whole FROM figures f WHERE f.id = q.figure_id) AS figure_whole "
        "FROM questions q JOIN topics t ON t.id = q.topic_id LEFT JOIN passages p ON p.id = q.passage_id WHERE q.id = ?",
        (row["question_id"],)).fetchone()
    extra = [dict(t) for t in ctx.conn.execute(
        "SELECT t.id, t.name FROM question_topics qt JOIN topics t ON t.id = qt.topic_id WHERE qt.question_id = ?", (r["id"],))]
    return {"question": question_json(r, extra), "workspace_id": p["workspace_id"]}


@route("POST", r"/api/papers/(\d+)/items/(\d+)/note", role="teacher")
def paper_item_note(ctx, pid, iid):
    """{note}: a note on one question of a draft, for the paper maker; empty clears it."""
    paper_changer(ctx, pid)
    note = str(ctx.body.get("note") or "").strip()[:300]
    if not ctx.conn.execute("UPDATE paper_items SET note = ? WHERE id = ? AND paper_id = ?", (note, int(iid), int(pid))).rowcount:
        raise ApiError(404, "That question is not in this paper.")
    return {"note": note}


def in_changeable_paper(ctx, ws, qid):
    """Editing a bank question from a draft paper it is in: the paper's maker, or its reviewer while it waits."""
    try:
        pid = int(ctx.body.get("paper_id") or ctx.query.get("paper_id", [0])[0] or 0)
    except (TypeError, ValueError):
        return False
    if not pid:
        return False
    try:
        p = paper_changer(ctx, pid)
    except ApiError:
        return False
    return p["workspace_id"] == ws and bool(ctx.conn.execute(
        "SELECT 1 FROM paper_items WHERE paper_id = ? AND question_id = ?", (pid, int(qid))).fetchone())


def _lock_paper_approval(conn):
    # Readiness, the snapshot and exam submission must all see the same bank state.
    # The request handler owns commit/rollback; existing write transactions already hold this lock.
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")


def _test_cap(ctx, pid):
    """Before a paper is finalized: refuse when the institute's monthly test cap for the paper's exam is used up.
    Returns what to count once the request has saved, or None (no institute, so no cap)."""
    slug = (getattr(ctx, "institute", None) or {}).get("slug")
    if not slug:
        return None
    row = ctx.conn.execute("SELECT w.exam, p.exam_section_id, s.exam_id FROM papers p JOIN workspaces w ON w.id = p.workspace_id "
                           "LEFT JOIN exam_sections s ON s.id = p.exam_section_id WHERE p.id = ?", (int(pid),)).fetchone()
    if not row:
        return None
    unit = f"test:{row['exam_id']}" if row["exam_id"] else f"paper:{int(pid)}"
    cc = control.connect()
    try:
        control.check_test_cap(cc, slug, row["exam"] or "", unit)
    except control.ControlError as exc:
        raise ApiError(403, str(exc))
    finally:
        cc.close()
    return (slug, row["exam"] or "", unit)


@route("POST", r"/api/papers/(\d+)/finalize", role="teacher", usage="papers_finalized")
def paper_finalize(ctx, pid):
    """Finalizing is approving: it needs the paper review permission. Without it, send the paper for review."""
    _lock_paper_approval(ctx.conn)
    p = paper_for(ctx, pid, perm="review_papers")
    if not p["can_finalize"]:
        raise ApiError(403, "A paper is finalized by its reviewer, not by the person who made it. Send it for review.")
    ctx.count_test = _test_cap(ctx, pid)
    engine.finalize_paper(ctx.conn, int(pid))
    ctx.conn.execute("UPDATE papers SET review_state = 'approved', review_note = '' WHERE id = ?", (int(pid),))
    return {"ok": True}


@route("POST", r"/api/papers/(\d+)/request-review", role="teacher")
def paper_request_review(ctx, pid):
    p = paper_for(ctx, pid, write=True)
    if p["status"] != "draft":
        raise ApiError(400, "Only a draft can be sent for review.")
    ctx.conn.execute("UPDATE papers SET review_state = 'pending', review_note = '' WHERE id = ?", (int(pid),))
    for uid in access.people_with(ctx.conn, p["workspace_id"], "review_papers"):
        if uid != ctx.user["id"]:
            notify.add_in_app(ctx.conn, uid, f"Paper to review: {p['title']}", f"{p['subject']}, sent by {ctx.user['name']}.",
                              f"#/paper/{int(pid)}")
    return {"ok": True}


@route("POST", r"/api/papers/(\d+)/review", role="teacher", usage="papers_finalized")
def paper_review(ctx, pid):
    """{action: approve | return, note}: approving finalizes the paper; returning sends it back with the note."""
    action = ctx.body.get("action")
    if action == "approve":
        _lock_paper_approval(ctx.conn)
    p = paper_for(ctx, pid, perm="review_papers")
    if p["status"] != "draft":
        raise ApiError(400, "This paper is already final.")
    if action == "approve" and not p["can_finalize"]:
        raise ApiError(403, "A paper is approved by its reviewer, not by the person who made it.")
    if action == "approve":
        ctx.count_test = _test_cap(ctx, pid)
        engine.finalize_paper(ctx.conn, int(pid))
        ctx.conn.execute("UPDATE papers SET review_state = 'approved', review_note = '' WHERE id = ?", (int(pid),))
        text = "approved and finalized"
    elif action == "return":
        note = str(ctx.body.get("note") or "").strip()[:500]
        marked = ctx.conn.execute("SELECT COUNT(*) FROM paper_items WHERE paper_id = ? AND note != ''", (int(pid),)).fetchone()[0]
        if not note and not marked:
            raise ApiError(400, "Say what needs changing, here or as a note on a question.")
        if not note:
            note = f"See the notes on {marked} question{'' if marked == 1 else 's'}."
        ctx.conn.execute("UPDATE papers SET review_state = 'returned', review_note = ? WHERE id = ?", (note, int(pid)))
        text = "returned: " + note
    else:
        raise ApiError(400, "Approve or return.")
    if p["created_by"] and p["created_by"] != ctx.user["id"]:
        notify.add_in_app(ctx.conn, p["created_by"], f"{p['title']} was {text.split(':')[0]}", text, f"#/paper/{int(pid)}")
    return {"ok": True}


@route("POST", r"/api/papers/(\d+)/title", role="teacher")
def paper_title(ctx, pid):
    paper_for(ctx, pid, write=True)
    ctx.conn.execute("UPDATE papers SET title = ? WHERE id = ?", (need(ctx.body, "title", "Title"), int(pid)))
    return {"ok": True}


@route("DELETE", r"/api/papers/(\d+)", role="teacher")
def paper_discard(ctx, pid):
    paper_for(ctx, pid, write=True)
    engine.discard_paper(ctx.conn, int(pid))
    return {"ok": True}


# ----------------------------------------------------------------------------------------------
# Teacher routes: reading PDFs and photos
# ----------------------------------------------------------------------------------------------

def batch_for(ctx, batch_id):
    """An upload is reachable by whoever may add questions to its bank."""
    row = ctx.conn.execute("SELECT workspace_id FROM import_batches WHERE id = ?", (int(batch_id),)).fetchone()
    if not row or "questions" not in access.perms_on(ctx.conn, ctx.user, row[0]):
        raise ApiError(404, "Upload not found.")
    return int(batch_id)


@route("GET", r"/api/ws/(\d+)/imports", role="teacher")
def ws_imports(ctx, ws):
    ws = own_workspace(ctx, ws)
    return {"imports": imports.open_batches(ctx.conn, ws)}


@route("POST", r"/api/ws/(\d+)/imports", role="teacher")
def ws_new_import(ctx, ws):
    ws = own_workspace(ctx, ws)
    b = ctx.body
    route = None
    if b.get("all_subjects"):  # every subject bank of this bank's exam that the person may add to
        me = ctx.conn.execute("SELECT exam, batch_id FROM workspaces WHERE id = ?", (ws,)).fetchone()
        route = [r["id"] for r in ctx.conn.execute("SELECT id FROM workspaces WHERE exam = ? AND batch_id IS ?", (me["exam"], me["batch_id"]))
                 if "questions" in access.perms_on(ctx.conn, ctx.user, r["id"])]
    try:
        return {"batch_id": imports.new_batch(ctx.conn, ws, b.get("kind"), b.get("name"), b.get("source"), b.get("source_ref"),
                                              use_ai=None if b.get("use_ai") in (None, "") else bool(b.get("use_ai")),
                                              topic_id=None if route else b.get("topic_id"), route=route,
                                              material=b.get("material") or "", level=b.get("level") or 0)}
    except engine.EngineError as exc:
        raise ApiError(400, str(exc))


@route("POST", r"/api/imports/(\d+)/file", role="teacher", raw=True)
def import_file(ctx, bid):
    bid = batch_for(ctx, bid)
    data = ctx.raw
    if not data:
        raise ApiError(400, "The file reached Qrafted empty. On a phone, save it to Downloads first, "
                            "then choose it again from Files > Downloads.")
    kind = imports.get_batch(ctx.conn, bid)["kind"]
    if kind == "pdf":
        return imports.add_pdf(ctx.conn, bid, data)
    if kind == "docx":
        return imports.add_docx(ctx.conn, bid, data)
    if len(data) > imports.MAX_IMAGE_BYTES:
        raise ApiError(413, "That photo is too large.")
    return imports.add_image(ctx.conn, bid, data)


@route("POST", r"/api/imports/(\d+)/extract", role="teacher", usage="ai_reads")
def import_extract(ctx, bid):
    bid = batch_for(ctx, bid)
    try:
        chunk = int(ctx.body.get("chunk"))
    except (TypeError, ValueError):
        raise ApiError(400, "Say which page group to read.")
    return imports.extract_chunk(ctx.conn, bid, chunk)


def _reader_args(ctx):
    """(key, connect, slug) for the background reader of this request's institute."""
    slug = (ctx.institute or {}).get("slug")
    path = ctx.conn.execute("PRAGMA database_list").fetchone()["file"]
    return slug or path, (lambda: db.connect(path)), slug


def _start_reading(ctx, bid):
    key, connect, slug = _reader_args(ctx)
    on_read = (lambda: Handler.count_usage(slug, "ai_reads")) if slug else None
    ctx.conn.commit()  # the reader opens its own connection: it must see this request's changes
    readqueue.start(key, bid, connect, slug=slug, on_read=on_read)


@route("POST", r"/api/imports/(\d+)/read", role="teacher")
def import_read(ctx, bid):
    """Read every unread page group in the background (see readqueue.py); the screens follow /progress."""
    bid = batch_for(ctx, bid)
    batch = imports.get_batch(ctx.conn, bid)
    if batch["reader"] == "ai" and not ai.enabled():
        raise ApiError(400, ai.NO_KEY_MESSAGE)
    key, _, _ = _reader_args(ctx)
    if len(json.loads(batch["done_chunks"])) < batch["chunks"] and not readqueue.running(key, bid):
        _start_reading(ctx, bid)
    return readqueue.progress(ctx.conn, bid, key)


# ----------------------------------------------------------------------------------------------
# Many past papers at once, and every upload on one page
# ----------------------------------------------------------------------------------------------

def _bulk_files(raw, name):
    """[(file name, PDF bytes)] from one uploaded PDF or a .zip of PDFs (other files in the zip are skipped)."""
    import zipfile
    if raw[:4] == b"PK\x03\x04":
        try:
            zf = zipfile.ZipFile(io.BytesIO(raw))
        except zipfile.BadZipFile:
            raise ApiError(400, "That .zip file is damaged.")
        infos = [i for i in zf.infolist() if not i.is_dir() and i.filename.lower().endswith(".pdf")
                 and not os.path.basename(i.filename).startswith((".", "__"))]
        if not infos:
            raise ApiError(400, "This .zip has no PDF files in it.")
        if len(infos) > 60 or sum(i.file_size for i in infos) > 400 * 1024 * 1024:
            raise ApiError(400, "Send at most 60 papers (400 MB unpacked) in one .zip.")
        out = []
        for i in sorted(infos, key=lambda i: i.filename.lower()):
            if i.file_size > imports.MAX_PDF_BYTES:
                out.append((os.path.basename(i.filename), None))
                continue
            out.append((os.path.basename(i.filename), zf.read(i)))
        return out
    if b"%PDF" not in raw[:1024]:
        raise ApiError(400, f'"{name or "This file"}" is not a PDF or a .zip of PDFs.')
    return [(name or "paper.pdf", raw)]


@route("POST", r"/api/ws/(\d+)/imports/bulk", role="teacher", raw=True)
def ws_bulk_import(ctx, ws):
    """Past papers in bulk: one PDF (the screens send each picked PDF on its own) or a .zip of PDFs. Each paper
    becomes its own upload, marked as a past paper with the year, date and shift read from its file name, and is
    read in the background, one paper after another. ?all=1 sends each question to its own subject's bank (a full
    paper); ?name= is the file's name."""
    ws = own_workspace(ctx, ws)
    if not ai.enabled():
        raise ApiError(400, ai.NO_KEY_MESSAGE)
    if not ctx.raw:
        raise ApiError(400, "The file reached Qrafted empty.")
    name = os.path.basename(str(ctx.query.get("name", [""])[0]))[:200]
    me = ctx.conn.execute("SELECT exam, batch_id FROM workspaces WHERE id = ?", (ws,)).fetchone()
    route = None
    if ctx.query.get("all", [""])[0] == "1":
        route = [r["id"] for r in ctx.conn.execute("SELECT id FROM workspaces WHERE exam = ? AND batch_id IS ?",
                                                   (me["exam"], me["batch_id"]))
                 if "questions" in access.perms_on(ctx.conn, ctx.user, r["id"])]
    seen = {r["name"] for r in ctx.conn.execute("SELECT name FROM import_batches WHERE workspace_id IN (%s)"
                                                % ",".join("?" * len(route or [ws])), route or [ws])}
    uploads, skipped = [], []
    for fname, data in _bulk_files(ctx.raw, name):
        if data is None:
            skipped.append({"name": fname, "why": "larger than %d MB" % (imports.MAX_PDF_BYTES // 1048576)})
            continue
        if fname in seen:
            skipped.append({"name": fname, "why": "already uploaded to this bank (discard the old upload to read it again)"})
            continue
        seen.add(fname)
        g = papernames.guess(fname, [me["exam"]] if me["exam"] else [])
        ref = papernames.source_ref([me["exam"]], g) if me["exam"] else ""
        try:
            bid = imports.new_batch(ctx.conn, ws, "pdf", fname, "pyq", ref, use_ai=True, topic_id=None, route=route)
            info = imports.add_pdf(ctx.conn, bid, data)
        except engine.EngineError as exc:
            ctx.conn.rollback()
            skipped.append({"name": fname, "why": str(exc)})
            continue
        if info.get("reader") == "ai":
            _start_reading(ctx, bid)
        else:
            ctx.conn.commit()
        uploads.append({"id": bid, "name": fname, "source_ref": ref, "check": g["check"], "chunks": info.get("chunks")})
    return {"uploads": uploads, "skipped": skipped}


def _upload_banks(ctx):
    return [w for w in ctx.conn.execute(WS_SELECT + " ORDER BY w.exam, s.name").fetchall()
            if "questions" in access.perms_on(ctx.conn, ctx.user, w["id"])]


@route("GET", r"/api/imports", role="teacher")
def all_imports(ctx):
    """Every unfinished upload in the banks this person adds questions to, with its reading progress and how many
    questions are clean (nothing to check) and how many need a look."""
    key, _, _ = _reader_args(ctx)
    out = []
    for w in _upload_banks(ctx):
        for b in imports.open_batches(ctx.conn, w["id"]):
            p = readqueue.progress(ctx.conn, b["id"], key, restart=lambda bid=b["id"]: _start_reading(ctx, bid))
            clean, look = imports.clean_items(ctx.conn, b["id"]) if b["pending"] else ([], 0)
            ref = ctx.conn.execute("SELECT source_ref FROM import_batches WHERE id = ?", (b["id"],)).fetchone()[0]
            out.append(dict(b, ws_id=w["id"], bank=bank_name(w), source_ref=ref, state=p["state"], message=p["message"],
                            running=p["running"], chunks=p["chunks"], read=len(p["done"]), failed=len(p["failed"]),
                            found=p["found"], clean=len(clean), look=look))
    out.sort(key=lambda x: x["id"])
    return {"imports": out}


@route("POST", r"/api/imports/save-clean", role="teacher")
def imports_save_clean(ctx):
    """Save the clean questions (nothing to check) of these uploads, as Save clean does on each review screen.
    Questions that need a look stay in their upload."""
    ids = ctx.body.get("ids")
    if not isinstance(ids, list) or not ids or len(ids) > 200 or not all(type(i) is int for i in ids):
        raise ApiError(400, "Choose the uploads to save.")
    results = []
    for bid in ids:
        bid = batch_for(ctx, bid)
        batch = imports.get_batch(ctx.conn, bid)
        ws = batch["workspace_id"]
        items, look = imports.clean_items(ctx.conn, bid)
        route = imports.batch_options(batch).get("route") or []
        allowed = [w for w in set(route) | {ws} if "questions" in access.perms_on(ctx.conn, ctx.user, w)]
        saved = dups = failed = 0
        for start in range(0, len(items), 200):
            res = track_new_questions(ctx, ws, lambda part=items[start:start + 200]: imports.save_items(ctx.conn, bid, part, [], allowed),
                                      also=route)
            saved += sum(1 for r in res if r.get("ok") and not r.get("skipped"))
            dups += sum(1 for r in res if r.get("skipped"))
            failed += sum(1 for r in res if not r.get("ok"))
        results.append({"id": bid, "saved": saved, "duplicates": dups, "failed": failed, "look": look + failed})
    return {"results": results, "saved": sum(r["saved"] for r in results)}


@route("GET", r"/api/imports/(\d+)/progress", role="teacher")
def import_progress(ctx, bid):
    bid = batch_for(ctx, bid)
    key, _, _ = _reader_args(ctx)
    return readqueue.progress(ctx.conn, bid, key, restart=lambda: _start_reading(ctx, bid))


@route("GET", r"/api/imports/(\d+)", role="teacher")
def import_detail(ctx, bid):
    return imports.batch_detail(ctx.conn, batch_for(ctx, bid))


@route("GET", r"/api/imports/(\d+)/source/(\d+)", role="teacher")
def import_source(ctx, bid, chunk):
    path, mime = imports.chunk_path(batch_for(ctx, bid), int(chunk))
    if not path:
        raise ApiError(404, "That page is no longer stored.")
    with open(path, "rb") as fh:
        return Raw(mime or "application/octet-stream", fh.read())


@route("GET", r"/api/imports/(\d+)/diagram-source/(\d+)", role="teacher")
def import_diagram_source(ctx, bid, sid):
    ratelimit.LIMITER.hit("upload_ip", ctx.ip)
    return Raw("image/png", imports.diagram_source(
        ctx.conn, batch_for(ctx, bid), int(sid), ctx.query.get("page", [None])[0]))


@route("POST", r"/api/imports/(\d+)/diagram-lasso", role="teacher")
def import_diagram_lasso(ctx, bid):
    ratelimit.LIMITER.hit("upload_ip", ctx.ip)
    sid = ctx.body.get("id")
    if type(sid) is not int or sid < 1:
        raise ApiError(400, "Say which question.")
    return imports.save_diagram_lasso(
        ctx.conn, batch_for(ctx, bid), sid, ctx.body.get("points"), ctx.body.get("page"),
        ctx.body.get("question_box"), ctx.body.get("reparse") is True, ctx.body.get("option"))


@route("POST", r"/api/imports/(\d+)/answer-key", role="teacher", raw=True, usage="ai_reads")
def import_answer_key(ctx, bid):
    """A separate answer-key file (PDF, Word or photo; ?name= its file name) for this upload: its answers, hints
    and solutions are matched to the questions by section and number. Returns what matched."""
    bid = batch_for(ctx, bid)
    if not ctx.raw:
        raise ApiError(400, "The file reached Qrafted empty. Choose it again.")
    name = str((ctx.query.get("name") or [""])[0])[:200]
    ctx.conn.commit()  # reading may take a while: hold no write lock meanwhile
    try:
        entries = imports.read_answer_key_file(name, ctx.raw)
    except ai.AiError as exc:
        raise ApiError(502, "We could not read the answer key just now. Try again in a few minutes.")
    return imports.add_answer_key(ctx.conn, bid, entries)


@route("POST", r"/api/imports/(\d+)/remove-auto-crop", role="teacher")
def import_remove_auto_crop(ctx, bid):
    sid = ctx.body.get("id")
    if type(sid) is not int or sid < 1:
        raise ApiError(400, "Say which question.")
    return imports.remove_auto_crop(ctx.conn, batch_for(ctx, bid), sid)


@route("POST", r"/api/imports/(\d+)/save", role="teacher")
def import_save(ctx, bid):
    items, groups = ctx.body.get("items") or [], ctx.body.get("groups") or []
    if not isinstance(items, list) or not isinstance(groups, list) or len(items) + len(groups) > 200 or not (items or groups):
        raise ApiError(400, "Send between 1 and 200 questions to save.")
    bid = batch_for(ctx, bid)
    ws = imports.get_batch(ctx.conn, bid)["workspace_id"]
    if "review_questions" not in access.perms_on(ctx.conn, ctx.user, ws):  # starring is the reviewers' call
        for x in items + groups:
            if isinstance(x, dict):
                x.pop("starred", None)
    route = imports.batch_options(imports.get_batch(ctx.conn, bid)).get("route") or []
    allowed = [w for w in set(route) | {ws} if "questions" in access.perms_on(ctx.conn, ctx.user, w)]
    return {"results": track_new_questions(ctx, ws, lambda: imports.save_items(ctx.conn, bid, items, groups, allowed), also=route)}


@route("POST", r"/api/imports/(\d+)/skip", role="teacher")
def import_skip(ctx, bid):
    return imports.skip_items(ctx.conn, batch_for(ctx, bid), ctx.body.get("ids") or [])


@route("DELETE", r"/api/imports/(\d+)", role="teacher")
def import_discard(ctx, bid):
    bid = batch_for(ctx, bid)
    readqueue.stop(_reader_args(ctx)[0], bid)
    imports.discard_batch(ctx.conn, bid)
    return {"ok": True}


# ----------------------------------------------------------------------------------------------
# Figures: pictures attached to questions
# ----------------------------------------------------------------------------------------------

@route("POST", r"/api/ws/(\d+)/figures", role="teacher", raw=True)
def ws_add_figure(ctx, ws):
    ws = bank(ctx, ws, "questions", "review_questions", "review_papers", "generate")
    return {"figure_id": figures.store_figure(ctx.conn, ws, ctx.raw)}



def figure_glob(fid):
    """A GLOB pattern for text that places figure fid: [[fig:<id>|<width>]] or [[fig:<id>]], so figure 1 does not
    match [[fig:12|60]]."""
    return f"*[[][[]fig:{int(fid)}[]|]*"

@route("GET", r"/api/figures/(\d+)")
def figure_get(ctx, fid):
    found = figures.figure_file(ctx.conn, int(fid))
    if not found:
        raise ApiError(404, "Figure not found.")
    path, mime, ws_id = found
    perms = access.perms_on(ctx.conn, ctx.user, ws_id)
    allowed = bool(perms & set(access.VIEW_BANK))
    if not allowed:
        published = ctx.conn.execute(
            "SELECT p.workspace_id, s.exam_id, e.domain FROM paper_snapshot_figures f JOIN papers p ON p.id = f.paper_id "
            "LEFT JOIN exam_sections s ON s.paper_id = p.id LEFT JOIN exams e ON e.id = s.exam_id "
            "WHERE f.figure_id = ? AND p.status = 'final'", (int(fid),)).fetchall()
        allowed = any("print" in access.perms_on(ctx.conn, ctx.user, row["workspace_id"])
                      or (row["exam_id"] and (access.manages_exam(ctx.conn, ctx.user, row["domain"])
                                             or exam_schedule.can_print(ctx.conn, ctx.user, row["exam_id"])))
                      for row in published)
    if not allowed and (perms or access.is_admin(ctx.conn, ctx.user)):  # printing: figures on finalized papers
        fig = figure_glob(fid)
        allowed = ctx.conn.execute(
            "SELECT 1 FROM paper_items i JOIN papers p ON p.id = i.paper_id JOIN questions q ON q.id = i.question_id "
            "LEFT JOIN passages ps ON ps.id = q.passage_id "
            "WHERE (q.figure_id = ? OR q.solution_figure_id = ? OR ps.figure_id = ? OR q.text GLOB ? OR q.solution GLOB ? "
            "OR q.opt_a GLOB ? OR q.opt_b GLOB ? OR q.opt_c GLOB ? OR q.opt_d GLOB ? OR ps.text GLOB ?) AND p.status = 'final' "
            "AND NOT EXISTS (SELECT 1 FROM paper_snapshots f WHERE f.paper_id = p.id)",
            (int(fid), int(fid), int(fid), fig, fig, fig, fig, fig, fig, fig)).fetchone()
    if not allowed:
        raise ApiError(404, "Figure not found.")
    with open(path, "rb") as fh:
        return Raw(mime, fh.read(), "private, max-age=86400, immutable")  # a figure never changes once stored


@route("PUT", r"/api/figures/(\d+)/scale", role="teacher")
def figure_scale(ctx, fid):
    """{scale: 10..100}: how wide the figure shows, as a percentage of the text width."""
    found = figures.figure_file(ctx.conn, int(fid))
    if not found:
        raise ApiError(404, "Figure not found.")
    bank(ctx, found[2], "questions", "review_questions", "review_papers", "generate")
    return {"scale": figures.set_scale(ctx.conn, int(fid), ctx.body.get("scale"))}


@route("PUT", r"/api/figures/(\d+)/whole", role="teacher")
def figure_whole(ctx, fid):
    """{whole: true|false}: the picture is the whole question as printed. It then shows alone across the full width
    (on the screen, in print and in a PDF on a phone) and the typed text is not shown twice."""
    found = figures.figure_file(ctx.conn, int(fid))
    if not found:
        raise ApiError(404, "Figure not found.")
    bank(ctx, found[2], "questions", "review_questions", "review_papers", "generate")
    return {"whole": figures.set_whole(ctx.conn, int(fid), bool(ctx.body.get("whole")))}


@route("POST", r"/api/imports/(\d+)/figure", role="teacher")
def import_figure(ctx, bid):
    try:
        staged = int(ctx.body.get("id"))
    except (TypeError, ValueError):
        raise ApiError(400, "Say which question.")
    return imports.set_figure(ctx.conn, batch_for(ctx, bid), staged, ctx.body.get("figure_id"),
                              "solution" if ctx.body.get("which") == "solution" else "question")


# ----------------------------------------------------------------------------------------------
# Platform owner: institutes and licences. These routes use only data/control.db; the only time they open an
# institute file is to create it, to reset its admin's password, or (deleting PYQs) to see which library question
# ids its papers use. They never read an institute's own questions or papers.
# ----------------------------------------------------------------------------------------------

OWNER_SLUG = r"([a-z0-9-]{1,40})"


def owner_institute(ctx, slug):
    inst = control.institute(ctx.conn, slug)
    if not inst:
        raise ApiError(404, "No such institute.")
    return inst


def owner_institute_json(inst):
    return {"slug": inst["slug"], "name": inst["name"], "contact": inst["contact"], "created_at": inst["created_at"],
            "licence": inst["licence"], "settings": inst["settings"], "usage": inst.get("usage", {}),
            "tests_month": inst.get("tests_month")}


@route("GET", r"/api/owner/me", role=None)
def owner_me(ctx):
    u = ctx.user
    return {"owner": {k: u[k] for k in ("id", "username", "name")} if u else None,
            "exams": [{"code": c, "name": control.EXAM_NAMES[c]} for c in control.EXAMS],
            "access": [{"code": k, "name": v["name"], "exams": v["exams"], "note": v["note"]} for k, v in control.ACCESS.items()],
            "features": [{"code": f, "name": control.FEATURE_NAMES[f], "note": control.FEATURE_NOTES[f]} for f in control.FEATURES],
            "tiers": [{"code": k, "name": v["name"], "features": v["features"], "note": v["note"]} for k, v in control.TIERS.items()]}


@route("GET", r"/api/owner/backup", role="owner")
def owner_backup(ctx):
    """How the last nightly backup went (never the archives themselves)."""
    out = os.environ.get("QRAFTED_BACKUP_DIR") or os.path.join(os.path.dirname(tenancy.data_dir()), "backups")
    last = backups.last_status(out)
    if last:
        last = {k: last.get(k) for k in ("started_at", "finished_at", "ok", "size", "institutes", "copied", "error")}
    return {"last": last, "archives": len(backups.archives(out))}


@route("POST", r"/api/owner/login", role=None)
def owner_login(ctx):
    ratelimit.LIMITER.hit("owner_login_ip", ctx.ip)
    found = control.owner_login(ctx.conn, str(ctx.body.get("username", "")).strip(), str(ctx.body.get("password", "")))
    if not found:
        time.sleep(0.4)
        raise ApiError(401, "Wrong username or password.")
    token, owner = found
    ctx.cookie = ("set", token)
    return {"owner": owner}


@route("POST", r"/api/owner/logout", role=None)
def owner_logout(ctx):
    if ctx.user:
        ctx.conn.execute("DELETE FROM owner_sessions WHERE token = ?", (ctx.user["token"],))
    ctx.cookie = ("clear", None)
    return {"ok": True}


@route("POST", r"/api/owner/password", role="owner")
def owner_password(ctx):
    row = ctx.conn.execute("SELECT * FROM owners WHERE id = ?", (ctx.user["id"],)).fetchone()
    if not db.check_password(str(ctx.body.get("current", "")), row["pw_salt"], row["pw_hash"]):
        raise ApiError(400, "The current password is wrong.")
    new = str(ctx.body.get("new", ""))
    if len(new) < 10:
        raise ApiError(400, "Use at least 10 characters for the owner password.")
    salt, digest = db.hash_password(new)
    ctx.conn.execute("UPDATE owners SET pw_salt = ?, pw_hash = ? WHERE id = ?", (salt, digest, row["id"]))
    ctx.conn.execute("DELETE FROM owner_sessions WHERE owner_id = ? AND token != ?", (row["id"], ctx.user["token"]))
    return {"ok": True}


@route("GET", r"/api/owner/library", role="owner")
def owner_library(ctx):
    """How many PYQs the shared library holds, by subject and exam (loaded with tools/library_load.py)."""
    return library.summary()


# The owner's PYQ library screen: browse, add one question, upload a CSV or JSON file, delete. The library is the
# owner's own data (institutes only read it), so these are the one place the owner sees questions.

def _owner_lib_filters(ctx):
    q = lambda k: (ctx.query.get(k, [""])[0] or "").strip()  # noqa: E731
    subject = syllabus.master_subject(q("subject")) if q("subject") else None
    year = q("year") if q("year").isdigit() else None
    return {"subject": subject, "exam": q("exam") or None, "q": q("q") or None, "year": year}


def _owner_lib(write=False):
    if not write and not os.path.isfile(library.db_path()):
        return None
    return library.open_rw()


def _institute_paths(ctx):
    return [tenancy.db_path(r["slug"]) for r in ctx.conn.execute("SELECT slug FROM institutes")
            if tenancy.exists(r["slug"])]


@route("GET", r"/api/owner/library/questions", role="owner")
def owner_library_questions(ctx):
    f = _owner_lib_filters(ctx)
    try:
        limit = max(1, min(int(ctx.query.get("limit", ["30"])[0] or 30), 100))
        offset = max(0, int(ctx.query.get("offset", ["0"])[0] or 0))
    except ValueError:
        raise ApiError(400, "limit and offset must be numbers.")
    lconn = _owner_lib()
    if not lconn:
        return {"questions": [], "total": 0}
    try:
        if ctx.query.get("ids_only", [""])[0] == "1":
            return {"ids": library.ids_matching(lconn, **f)}
        return library.owner_browse(lconn, limit=limit, offset=offset, **f)
    finally:
        lconn.close()


@route("GET", r"/api/owner/library/topics", role="owner")
def owner_library_topics(ctx):
    subject = syllabus.master_subject(ctx.query.get("subject", [""])[0])
    if not subject:
        raise ApiError(400, "Say the subject.")
    return {"topics": library.topics_for(subject)}


@route("POST", r"/api/owner/library/questions", role="owner")
def owner_library_add(ctx):
    lconn = _owner_lib(write=True)
    try:
        how, qid = library.add_one(lconn, ctx.body)
    except library.LibraryError as exc:
        raise ApiError(400, str(exc))
    finally:
        lconn.close()
    return {"result": how, "id": qid}


@route("POST", r"/api/owner/library/upload", role="owner")
def owner_library_upload(ctx):
    """{filename, text, subject, exams, year, source_ref, shift}: a CSV or JSON file read in the browser. The other
    fields are the defaults for rows that leave them empty."""
    text = ctx.body.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ApiError(400, "The file is empty.")
    try:
        entries = library.parse_entries(text, str(ctx.body.get("filename") or ""))
        defaults = {"subject": ctx.body.get("subject"), "exams": library.parse_exams(",".join(ctx.body.get("exams") or [])
                                                                                     if isinstance(ctx.body.get("exams"), list) else ctx.body.get("exams")),
                    "source_ref": ctx.body.get("source_ref") or "", "year": ctx.body.get("year"), "shift": ctx.body.get("shift") or ""}
    except library.LibraryError as exc:
        raise ApiError(400, str(exc))
    if not entries:
        raise ApiError(400, "No questions were found in the file.")
    if len(entries) > 5000:
        raise ApiError(400, "Upload at most 5000 questions at a time.")
    lconn = _owner_lib(write=True)
    try:
        res = library.load_entries(lconn, entries, defaults)
    finally:
        lconn.close()
    first = 1 if str(ctx.body.get("filename") or "").lower().endswith(".json") else 2
    res["errors"] = [{"row": e["n"] + first - 1, "error": e["error"]} for e in res["errors"][:200]]
    return res


def _owner_upload_opts(ctx):
    """subject, exams, year, paper and sitting for a file upload, from the query string."""
    q = lambda k: (ctx.query.get(k, [""])[0] or "").strip()  # noqa: E731
    try:
        exams = library.parse_exams(q("exams"))
    except library.LibraryError as exc:
        raise ApiError(400, str(exc))
    if q("year") and not q("year").isdigit():
        raise ApiError(400, "The year is a number, like 2024.")
    return {"subject": syllabus.master_subject(q("subject")) if q("subject") else None, "exams": exams,
            "year": q("year") or None, "source_ref": q("ref")[:200], "shift": q("shift")[:80], "filename": q("filename")[:120]}


@route("POST", r"/api/owner/library/pdf", role="owner", raw=True)
def owner_library_pdf(ctx):
    """An official past paper (PDF): Gemini reads it in the background; the page polls /api/owner/library/jobs."""
    try:
        job = library_import.start_pdf_job(ctx.raw or b"", _owner_upload_opts(ctx))
    except library.LibraryError as exc:
        raise ApiError(400, str(exc))
    return {"job": job}


@route("GET", r"/api/owner/library/jobs", role="owner")
def owner_library_jobs(ctx):
    return {"jobs": library_import.list_jobs()}


@route("POST", r"/api/owner/library/zip", role="owner", raw=True)
def owner_library_zip(ctx):
    """An "Export questions" zip from a Qrafted bank."""
    opts = _owner_upload_opts(ctx)
    try:
        return library_import.load_export_zip(ctx.raw or b"", {k: opts[k] for k in ("subject", "exams", "year", "source_ref", "shift")})
    except library.LibraryError as exc:
        raise ApiError(400, str(exc))


@route("POST", r"/api/owner/library/delete", role="owner")
def owner_library_delete(ctx):
    """{ids}: delete these library questions. Ones that an institute's paper uses are kept, so its papers still open."""
    ids = ctx.body.get("ids")
    if not isinstance(ids, list) or not ids or len(ids) > 20000:
        raise ApiError(400, "Choose the questions to delete.")
    try:
        ids = [int(i) for i in ids]
    except (TypeError, ValueError):
        raise ApiError(400, "Questions are given by their ids.")
    lconn = _owner_lib()
    if not lconn:
        return {"deleted": 0, "kept": []}
    try:
        return library.delete_questions(lconn, ids, _institute_paths(ctx))
    finally:
        lconn.close()


@route("GET", r"/api/owner/library/figures/q(\d+)", role="owner")
def owner_library_figure(ctx, num):
    return _owner_library_figure("q", num)


@route("GET", r"/api/owner/library/figures/s(\d+)", role="owner")
def owner_library_solution_figure(ctx, num):
    return _owner_library_figure("s", num)


def _owner_library_figure(kind, num):
    lconn = _owner_lib()
    if not lconn:
        raise ApiError(404, "Figure not found.")
    try:
        row = lconn.execute("SELECT * FROM questions WHERE id = ?", (int(num),)).fetchone()
    finally:
        lconn.close()
    name = (library.col(row, "solution_figure") if kind == "s" else row["figure"]) if row else ""
    path = library.figure_file(name) if name else None
    if not path:
        raise ApiError(404, "Figure not found.")
    mime = "image/jpeg" if path.endswith(".jpg") else "image/png" if path.endswith(".png") else "image/webp"
    with open(path, "rb") as fh:
        return Raw(mime, fh.read(), "private, max-age=86400, immutable")


# ----------------------------------------------------------------------------------------------
# The PYQ desk (pyqdesk.py): the owner's own workspace with the full upload and review screens, published into the
# shared PYQ library. The owner page opens it with a one-time link; it is the only institute folder the owner enters.
# ----------------------------------------------------------------------------------------------

def desk_url(slug, token):
    path = f"/api/pyq-desk/enter/{slug}/{token}"
    if BASE_DOMAIN:
        return ("https://" if SECURE_COOKIE else "http://") + f"{slug}.{BASE_DOMAIN}{path}"
    return path


@route("POST", r"/api/owner/pyq-desk", role="owner")
def owner_open_desk(ctx):
    try:
        slug = pyqdesk.ensure(ctx.conn)
    except pyqdesk.DeskError as exc:
        raise ApiError(400, str(exc))
    return {"url": desk_url(slug, pyqdesk.new_handoff(ctx.conn, ctx.user["id"], slug))}


@route("GET", r"/api/owner/pyq-desk", role="owner")
def owner_desk_status(ctx):
    slug = pyqdesk.desk_slug(ctx.conn)
    if not slug or not tenancy.exists(slug):
        return {"exists": False}
    conn = tenancy.connect(slug)
    try:
        st = pyqdesk.status(conn)
        conn.commit()
        open_uploads = conn.execute("SELECT COUNT(*) FROM import_batches").fetchone()[0]
    finally:
        conn.close()
    return dict(st, exists=True, uploads=open_uploads)


@route("GET", r"/api/pyq-desk/enter/([a-z0-9-]+)/([A-Za-z0-9_-]{16,64})", role=None, access="always")
def pyq_desk_enter(ctx, slug, token):
    """The one-time link from the owner page: signs the owner in to the desk as its head admin, makes a bank for
    every subject of every exam the first time, and opens the app."""
    if not pyqdesk.is_desk(ctx.institute):
        raise ApiError(404, "Not found.")
    cc = control.connect()
    try:
        ok = pyqdesk.take_handoff(cc, ctx.institute["slug"], token)
        cc.commit()
    finally:
        cc.close()
    if not ok:
        raise ApiError(403, "This link has been used or is too old. Open the PYQ desk again from the owner page.")
    uid = pyqdesk.desk_user(ctx.conn)
    for exam in ctx.institute["licence"]["exams"]:
        batchmod.make_missing_banks(ctx.conn, exam)
    session = secrets.token_urlsafe(32)
    ctx.conn.execute("INSERT INTO sessions (token, user_id, created_at, device_id) VALUES (?, ?, ?, NULL)",
                     (db.token_hash(session), uid, time.time()))
    ctx.cookie = ("set", ctx.institute["slug"] + "." + session)
    page = ('<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="0;url=/">'
            '<title>PYQ desk</title><p><a href="/">Open the PYQ desk</a></p>')
    return Raw("text/html; charset=utf-8", page.encode(), "no-store")


def need_desk(ctx):
    if not pyqdesk.is_desk(ctx.institute):
        raise ApiError(404, "Not found.")


@route("GET", r"/api/pyq-desk/status", role="head")
def pyq_desk_status(ctx):
    need_desk(ctx)
    return pyqdesk.status(ctx.conn)


@route("POST", r"/api/pyq-desk/publish", role="head")
def pyq_desk_publish(ctx):
    """Copy the desk's approved questions that are not in the shared PYQ library yet into it."""
    need_desk(ctx)
    ws_ids = ctx.body.get("ws_ids")
    if ws_ids is not None and (not isinstance(ws_ids, list) or not all(type(w) is int for w in ws_ids)):
        raise ApiError(400, "Choose the banks to publish.")
    result = pyqdesk.publish(ctx.conn, ws_ids)
    return dict(result, status=pyqdesk.status(ctx.conn))


@route("GET", r"/api/owner/institutes", role="owner")
def owner_institutes(ctx):
    return {"institutes": [owner_institute_json(i) for i in control.list_institutes(ctx.conn)], "today": control.today_ist().isoformat()}


@route("POST", r"/api/owner/institutes", role="owner")
def owner_add_institute(ctx):
    b = ctx.body
    slug = str(b.get("slug", "")).strip().lower()
    admin_username = str(b.get("admin_username") or "admin").strip()
    admin_password = str(b.get("admin_password") or "")
    if not re.fullmatch(r"[A-Za-z0-9._-]{3,40}", admin_username):
        raise ApiError(400, "The admin username uses letters, digits, dot, dash or underscore (3 to 40 characters).")
    if admin_password and len(admin_password) < 8:
        raise ApiError(400, "Use at least 8 characters for the admin password, or leave it empty to generate one.")
    if not tenancy.valid_slug(slug):
        raise ApiError(400, "Institute codes use 2 to 32 lower-case letters, digits or dashes (not www, owner, api...).")
    if tenancy.exists(slug):
        raise ApiError(400, "That institute code is taken.")
    control.add_institute(ctx.conn, slug, b.get("name"), b.get("valid_until"), b.get("exams") or [],
                          b.get("plan") or "yearly", actor=ctx.user["username"], contact=b.get("contact") or "",
                          access=b.get("access") or "full",
                          paper_cap=b.get("paper_cap", control.DEFAULT_PAPER_CAP),
                          tier=b.get("tier") or control.DEFAULT_TIER, features=b.get("features"))
    password = tenancy.create(slug, admin_username, admin_password or None, str(b.get("admin_name") or "Institute admin")[:80])
    return {"slug": slug, "admin_username": admin_username, "admin_password": None if admin_password else password}


@route("PUT", r"/api/owner/institutes/" + OWNER_SLUG + r"/licence", role="owner")
def owner_update_licence(ctx, slug):
    owner_institute(ctx, slug)
    control.update_licence(ctx.conn, slug, ctx.body, actor=ctx.user["username"])
    return {"institute": owner_institute_json(owner_institute(ctx, slug))}


@route("POST", r"/api/owner/institutes/" + OWNER_SLUG + r"/extend", role="owner")
def owner_extend(ctx, slug):
    owner_institute(ctx, slug)
    days = ctx.body.get("days")
    if days is None and ctx.body.get("years") is not None:
        try:
            days = 365 * int(ctx.body["years"])
        except (TypeError, ValueError):
            raise ApiError(400, "Years must be a whole number.")
    new = control.extend(ctx.conn, slug, days, actor=ctx.user["username"])
    return {"valid_until": new, "institute": owner_institute_json(owner_institute(ctx, slug))}


@route("GET", r"/api/owner/institutes/" + OWNER_SLUG + r"/history", role="owner")
def owner_history(ctx, slug):
    owner_institute(ctx, slug)
    return {"history": control.licence_history(ctx.conn, slug)}


@route("POST", r"/api/owner/institutes/" + OWNER_SLUG + r"/admin-password", role="owner")
def owner_reset_admin(ctx, slug):
    """Support: set a new password for one of the institute's admin accounts (never a teacher's)."""
    owner_institute(ctx, slug)
    username = need(ctx.body, "username", "Admin username")
    password = str(ctx.body.get("password") or "") or secrets.token_urlsafe(9)
    if len(password) < 8:
        raise ApiError(400, "Use at least 8 characters for the password.")
    conn = tenancy.connect(slug)
    try:
        row = conn.execute("SELECT id FROM users WHERE username = ? AND role = 'admin'", (username,)).fetchone()
        if not row:
            raise ApiError(404, "That institute has no admin with this username.")
        salt, digest = db.hash_password(password)
        conn.execute("UPDATE users SET pw_salt = ?, pw_hash = ? WHERE id = ?", (salt, digest, row["id"]))
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (row["id"],))
        devices.revoke_user(conn, row["id"])
        conn.commit()
    finally:
        conn.close()
    return {"username": username, "password": None if ctx.body.get("password") else password}


@route("GET", r"/api/owner/institutes/" + OWNER_SLUG + r"/clean", role="owner")
def owner_clean_preview(ctx, slug):
    """What Clean for handover would remove from this institute, shown before the owner confirms."""
    owner_institute(ctx, slug)
    conn = tenancy.connect(slug)
    try:
        return {"counts": handover.counts(conn), "unknown": handover.unclassified(conn)}
    finally:
        conn.close()


@route("POST", r"/api/owner/institutes/" + OWNER_SLUG + r"/clean", role="owner")
def owner_clean(ctx, slug):
    """{confirm}: the institute code typed again. Removes everything made while trying Qrafted out (questions,
    uploads, papers, exams, tests, students, teachers) and keeps the admins and the set-up. See handover.py."""
    inst = owner_institute(ctx, slug)
    if str(ctx.body.get("confirm") or "").strip().lower() != slug:
        raise ApiError(400, "Type the institute code exactly to confirm. Nothing was removed.")
    conn = tenancy.connect(slug)
    try:
        try:
            removed = handover.clean(conn, slug, ctx.conn, inst["id"])
        except RuntimeError as exc:
            raise ApiError(409, str(exc))
    finally:
        conn.close()
    control._log(ctx.conn, inst["id"], ctx.user["username"], "cleaned for handover", removed)  # shows in its History
    return {"removed": removed}


# ----------------------------------------------------------------------------------------------
# HTTP plumbing
# ----------------------------------------------------------------------------------------------

# KaTeX is served from static/vendor/katex, so no outside script may run
CSP = ("default-src 'self'; script-src 'self'; "
       "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
       "font-src 'self' https://fonts.gstatic.com data:; img-src 'self' data: blob:; "
       "worker-src 'self'; manifest-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


mimetypes.add_type("application/manifest+json", ".webmanifest")
mimetypes.add_type("font/woff2", ".woff2")
UPLOAD_USAGE = {"ai_drafts", "ai_reads", "topic_sorts"}  # routes that call Gemini share the upload limit
SHELL_FILES = ("index.html", "app.js", "cbt_admin.js", "common.js", "style.css", "manifest.webmanifest", "brand/logo.png",
               "icons/icon-192.png", "icons/icon-512.png", "icons/maskable-512.png", "icons/apple-touch-icon.png")


def shell_version():
    digest = hashlib.sha256()
    for name in SHELL_FILES:
        try:
            with open(os.path.join(STATIC_DIR, name), "rb") as fh:
                digest.update(fh.read())
        except OSError:
            pass
    return digest.hexdigest()[:16]


# ----------------------------------------------------------------------------------------------
# Online tests (cbt.py): students, tests made from exams, results. The student side (/api/cbt/s/...) and the
# test pictures (/api/cbt/fig/...) are served by Handler.handle_student, apart from staff sign-ins.
# ----------------------------------------------------------------------------------------------

STUDENT_COOKIE = "tsid"
# How many student requests do their work at the same time; the rest wait their turn here. Python runs one thread at a
# time anyway: with hundreds of threads all wanting to run (everyone pressing Start together), the thread holding the
# database's write turn would wait behind all of them, and every request would take seconds. Waiting here costs nothing.
STUDENT_WORK = threading.BoundedSemaphore(int(os.environ.get("QRAFTED_STUDENT_WORKERS", "6")))

# Student requests reuse open database connections: opening one means reading the whole database layout again,
# which is most of the cost of a small request. Keyed by the file (and its inode, should an institute be made anew).
_STUDENT_DBS = {}
_STUDENT_DBS_LOCK = threading.Lock()
_INSTITUTES = {}  # slug -> (read at, institute or None): the licence is read again after a few seconds
INSTITUTE_TTL = 5


def student_db(slug):
    path = tenancy.db_path(slug)
    try:
        key = (path, os.stat(path).st_ino)
    except OSError:
        raise tenancy.TenancyError("No such institute.")
    with _STUDENT_DBS_LOCK:
        idle = _STUDENT_DBS.get(key)
        if idle:
            return key, idle.pop()
    return key, db.connect(path, shared=True)


def student_db_done(key, conn):
    try:
        conn.rollback()
    except sqlite3.Error:
        conn.close()
        return
    with _STUDENT_DBS_LOCK:
        idle = _STUDENT_DBS.setdefault(key, [])
        if len(idle) < 12:
            idle.append(conn)
            return
    conn.close()


def student_institute(slug):
    hit = _INSTITUTES.get(slug)
    if hit and time.time() - hit[0] < INSTITUTE_TTL:
        return hit[1]
    cc = control.connect()
    try:
        inst = control.institute(cc, slug)
    finally:
        cc.close()
    if inst and not tenancy.exists(slug):
        inst = None
    _INSTITUTES[slug] = (time.time(), inst)
    return inst
STUDENT_TTL = 12 * 3600


def cbt_error(fn):
    def wrapped(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (cbt.CbtError, exam_schedule.ExamError) as exc:
            raise ApiError(400, str(exc))
    wrapped.__name__ = fn.__name__
    return wrapped


def visible_batches(ctx, write=False):
    """The batches whose students the person manages: the head admin all; an exam admin those of their exams
    (and, to read, batches with no exam)."""
    head, mine = access.is_head(ctx.user), managed(ctx)
    if write:  # changed only by its main exam's admin
        return {b["id"] for b in ctx.conn.execute("SELECT id, exam FROM batches") if head or b["exam"] in mine}
    return {bid for bid, ex in batchmod.tags(ctx.conn).items() if head or set(ex) & set(mine) or not ex}


def need_batch(ctx, bid, write=True):
    if int(bid) not in visible_batches(ctx, write):
        raise ApiError(403 if ctx.conn.execute("SELECT 1 FROM batches WHERE id = ?", (int(bid),)).fetchone() else 404,
                       "That batch belongs to another exam's admin." if write else "Batch not found.")
    return int(bid)


def review_exams(ctx):
    """The exams whose student profiles and marks the person may open: every exam for the head admin, their own for
    an exam admin, and the ones they were given the student review permission in."""
    if access.is_head(ctx.user):
        return list(exams(ctx))
    have = set(managed(ctx)) | set(papermarks.reviewer_exams(ctx.conn, ctx.user["id"]))
    return [e for e in exams(ctx) if e in have]


def review_batches(ctx):
    head, mine = access.is_head(ctx.user), set(review_exams(ctx))
    return {bid for bid, ex in batchmod.tags(ctx.conn).items() if head or set(ex) & mine}


def need_review(ctx, bid):
    if int(bid) not in review_batches(ctx):
        raise ApiError(403 if ctx.conn.execute("SELECT 1 FROM batches WHERE id = ?", (int(bid),)).fetchone() else 404,
                       "Opening student profiles needs the student review permission for this batch's exam.")
    return int(bid)


def need_student(ctx, sid):
    row = ctx.conn.execute("SELECT * FROM students WHERE id = ?", (int(sid),)).fetchone()
    if not row:
        raise ApiError(404, "Student not found.")
    need_batch(ctx, row["batch_id"])
    return row


def need_test(ctx, tid):
    try:
        test = cbt.test_row(ctx.conn, tid)
    except cbt.CbtError:
        raise ApiError(404, "Online test not found.")
    if not access.is_head(ctx.user) and test["domain"] not in managed(ctx):
        raise ApiError(404, "Online test not found.")
    return test


@route("GET", r"/api/admin/students", role="admin")
def admin_students(ctx):
    visible = visible_batches(ctx)
    bid = ctx.query.get("batch", [""])[0]
    ids = [need_batch(ctx, bid, write=False)] if bid else sorted(visible)
    rows = ctx.conn.execute("SELECT s.*, b.name AS batch_name FROM students s JOIN batches b ON b.id = s.batch_id "
                            f"WHERE s.batch_id IN ({','.join('?' * len(ids)) or 'NULL'}) ORDER BY b.name, s.roll", ids).fetchall() if ids else []
    counts = dict(ctx.conn.execute("SELECT batch_id, COUNT(*) FROM students GROUP BY batch_id").fetchall())
    writable = visible_batches(ctx, write=True)
    batches = [{"id": b["id"], "name": b["name"], "exam": b["exam"], "students": counts.get(b["id"], 0), "can_edit": b["id"] in writable}
               for b in ctx.conn.execute("SELECT id, name, exam FROM batches ORDER BY exam, name") if b["id"] in visible]
    return {"students": [cbt.student_json(r) for r in rows], "batches": batches,
            "default_password": bool(cbt.default_password(ctx.conn)), "can_set_default": access.is_head(ctx.user)}


@route("PUT", r"/api/admin/students/default-password", role="admin")
@cbt_error
def admin_student_default_password(ctx):
    """The institute admin sets the password new students get when none is given ('' clears it).
    Only its hash is kept, so it can't be shown again."""
    if not access.is_head(ctx.user):
        raise ApiError(403, "Only the institute admin sets the default student password.")
    return {"default_password": cbt.set_default_password(ctx.conn, ctx.body.get("password"))}


@route("POST", r"/api/admin/batches/(\d+)/default-password", role="admin")
@cbt_error
def admin_batch_default_password(ctx, bid):
    """Give every student in the batch the default password (their old passwords stop working)."""
    return {"students": cbt.apply_default_password(ctx.conn, need_batch(ctx, bid))}


@route("POST", r"/api/admin/students", role="admin")
@cbt_error
def admin_add_students(ctx):
    """{batch_id, text: "roll, name[, password]" lines} or {batch_id, rows: [{roll, name, password}]}.
    Returns the passwords once: only their hashes are kept."""
    bid = need_batch(ctx, ctx.body.get("batch_id") or 0)
    rows = ctx.body.get("rows") if isinstance(ctx.body.get("rows"), list) else cbt.parse_student_lines(ctx.body.get("text"))
    return {"added": cbt.add_students(ctx.conn, bid, rows)}


@route("PUT", r"/api/admin/students/(\d+)", role="admin")
@cbt_error
def admin_edit_student(ctx, sid):
    row = need_student(ctx, sid)
    b = ctx.body
    if "name" in b or "roll" in b:
        roll, name = cbt.clean_student(b.get("roll", row["roll"]), b.get("name", row["name"]))
        _unique(lambda: ctx.conn.execute("UPDATE students SET roll = ?, name = ? WHERE id = ?", (roll, name, row["id"])),
                "Another student has that roll number.")
    if "batch_id" in b:
        ctx.conn.execute("UPDATE students SET batch_id = ? WHERE id = ?", (need_batch(ctx, b["batch_id"]), row["id"]))
    if "dob" in b:
        ctx.conn.execute("UPDATE students SET dob = ? WHERE id = ?", (cbt.clean_dob(b["dob"]), row["id"]))
    if "paused" in b:
        ctx.conn.execute("UPDATE students SET paused = ? WHERE id = ?", (1 if b["paused"] else 0, row["id"]))
        if b["paused"]:
            ctx.conn.execute("DELETE FROM student_sessions WHERE student_id = ?", (row["id"],))
    return {"ok": True}


@route("POST", r"/api/admin/students/(\d+)/password", role="admin")
@cbt_error
def admin_student_password(ctx, sid):
    row = need_student(ctx, sid)
    password = str(ctx.body.get("password") or "").strip()
    if password and len(password) < 6:
        raise ApiError(400, "The password must have at least 6 characters.")
    return {"roll": row["roll"], "password": cbt.set_student_password(ctx.conn, row["id"], password or None)}


@route("DELETE", r"/api/admin/students/(\d+)", role="admin")
def admin_delete_student(ctx, sid):
    row = need_student(ctx, sid)
    if ctx.conn.execute("SELECT 1 FROM cbt_attempts WHERE student_id = ?", (row["id"],)).fetchone():
        raise ApiError(400, "This student has taken a test, so their results are kept. Pause the student instead.")
    ctx.conn.execute("DELETE FROM students WHERE id = ?", (row["id"],))
    return {"ok": True}


@route("GET", r"/api/admin/cbt", role="admin")
def admin_cbt_tests(ctx):
    head, mine = access.is_head(ctx.user), managed(ctx)
    rows = ctx.conn.execute("SELECT * FROM cbt_tests ORDER BY starts_at DESC").fetchall()
    return {"tests": [cbt.test_json(ctx.conn, t) for t in rows if head or t["domain"] in mine], "now": time.time()}


@route("POST", r"/api/admin/exams/(\d+)/cbt", role="admin")
@cbt_error
def admin_make_cbt(ctx, eid):
    eid = need_exam(ctx, eid)
    body = dict(ctx.body)
    if body.get("batch_ids"):
        for b in body["batch_ids"]:
            need_batch(ctx, b, write=False)
    tid, report = cbt.create_test(ctx.conn, eid, body, ctx.user["id"], library_visible=library_lent(ctx))
    return {"id": tid, **report}


@route("GET", r"/api/admin/cbt/(\d+)", role="admin")
def admin_cbt_test(ctx, tid):
    return cbt.test_json(ctx.conn, need_test(ctx, tid))


@route("PUT", r"/api/admin/cbt/(\d+)", role="admin")
@cbt_error
def admin_edit_cbt(ctx, tid):
    test = need_test(ctx, tid)
    for b in ctx.body.get("batch_ids") or []:
        need_batch(ctx, b, write=False)
    cbt.update_test(ctx.conn, test["id"], ctx.body)
    return cbt.test_json(ctx.conn, cbt.test_row(ctx.conn, test["id"]))


@route("POST", r"/api/admin/cbt/(\d+)/recopy", role="admin")
@cbt_error
def admin_recopy_cbt(ctx, tid):
    test = need_test(ctx, tid)
    return cbt.recopy(ctx.conn, test["id"], library_visible=library_lent(ctx))


@route("DELETE", r"/api/admin/cbt/(\d+)", role="admin")
def admin_delete_cbt(ctx, tid):
    test = need_test(ctx, tid)
    taken = ctx.conn.execute("SELECT COUNT(*) FROM cbt_attempts WHERE test_id = ?", (test["id"],)).fetchone()[0]
    if taken and ctx.query.get("results", [""])[0] != "delete":
        raise ApiError(400, f"{taken} student{'s have' if taken != 1 else ' has'} taken this test. Deleting it deletes their results too.",
                       code="has_results")
    cbt.delete_test(ctx.conn, test["id"])
    return {"ok": True}


@route("GET", r"/api/admin/cbt/(\d+)/results", role="admin")
def admin_cbt_results(ctx, tid):
    return cbt.results(ctx.conn, need_test(ctx, tid)["id"])


@route("GET", r"/api/admin/cbt/(\d+)/students/(\d+)", role="admin")
@cbt_error
def admin_cbt_student(ctx, tid, sid):
    return cbt.student_report(ctx.conn, need_test(ctx, tid)["id"], int(sid))


@route("GET", r"/api/admin/cbt/(\d+)/ranklist\.csv", role="admin")
def admin_cbt_csv(ctx, tid):
    test = need_test(ctx, tid)
    name = re.sub(r"[^A-Za-z0-9]+", "-", test["name"]).strip("-") or "test"
    return Raw("text/csv; charset=utf-8", ("﻿" + cbt.ranklist_csv(ctx.conn, test["id"])).encode("utf-8"),
               disposition=f'attachment; filename="{name}-ranks.csv"')


# The student side. These handlers get ctx.user = the student row (or None) and are run by handle_student.

def student_session(conn, token):
    if not token:
        return None
    token = db.token_hash(token)
    row = conn.execute("SELECT s.*, t.created_at AS signed_in FROM student_sessions t JOIN students s ON s.id = t.student_id "
                       "WHERE t.token = ?", (token,)).fetchone()
    if not row or row["paused"] or time.time() - row["signed_in"] > STUDENT_TTL:
        return None
    return row


def student_me_json(ctx):
    s = ctx.user
    batch = ctx.conn.execute("SELECT name FROM batches WHERE id = ?", (s["batch_id"],)).fetchone()
    return {"student": {"id": s["id"], "roll": s["roll"], "name": s["name"], "batch": batch["name"] if batch else "",
                        "must_change": cbt.must_change(s)},
            "institute": institute_json(ctx.institute), "tests": cbt.tests_for_student(ctx.conn, s), "server_now": time.time()}


@route("POST", r"/api/cbt/s/login", role=None, access="always")
def student_login(ctx):
    roll, password = str(ctx.body.get("roll", "")).strip(), str(ctx.body.get("password", ""))
    dob = str(ctx.body.get("dob", ""))
    ratelimit.LIMITER.hit("student_login_ip", ctx.ip)
    who = (ctx.institute["slug"] if ctx.institute else "", roll.lower())
    ratelimit.LIMITER.hit("student_login_user", who + (ctx.ip,))  # blocks only this address: nobody can lock a classmate out
    if ratelimit.LIMITER.over("student_login_user_fail", who):  # many wrong tries from many addresses: slow, never blocked
        time.sleep(ratelimit.SLOW_SECONDS)
    if not ctx.conn:
        raise ApiError(400, "Open the test page from your institute's address, or type the institute code.")
    row = cbt.check_student_login(ctx.conn, roll, password, dob)
    if not row:
        ratelimit.LIMITER.note("student_login_user_fail", who)
        time.sleep(0.3)
        raise ApiError(401, "Wrong roll number, password or date of birth.")
    if row["paused"]:
        raise ApiError(403, "Your account is paused. Ask your institute.")
    if cbt.needs_dob(row):
        raise ApiError(403, "Your date of birth is not on file yet, so you cannot sign in with the shared password. "
                            "Ask your institute to add it.")
    token = secrets.token_urlsafe(32)
    with cbt.write_turn(ctx.conn):
        ctx.conn.execute("DELETE FROM student_sessions WHERE created_at < ?", (time.time() - STUDENT_TTL,))
        ctx.conn.execute("INSERT INTO student_sessions (token, student_id, created_at) VALUES (?, ?, ?)",
                         (db.token_hash(token), row["id"], time.time()))
    ctx.cookie = ("set", ctx.institute["slug"] + "." + token)
    ctx.user = row
    return student_me_json(ctx)


@route("POST", r"/api/cbt/s/logout", role=None, access="always")
def student_logout(ctx):
    if ctx.user:
        ctx.conn.execute("DELETE FROM student_sessions WHERE token = ?", (db.token_hash(ctx.student_token),))
    ctx.cookie = ("clear", None)
    return {"ok": True}


@route("GET", r"/api/cbt/s/me", role=None, access="always")
def student_me(ctx):
    if not ctx.user:
        return {"student": None, "institute": institute_json(ctx.institute), "server_now": time.time()}
    return student_me_json(ctx)


def need_own_password(ctx):
    """A student still on the shared default password picks their own before opening a test or a result, so a
    classmate who knows the default can't use their profile once they have signed in."""
    if cbt.must_change(ctx.user):
        raise ApiError(403, "Choose your own password first.", code="change_password")


@route("POST", r"/api/cbt/s/password", role="student", access="always")
@cbt_error
def student_change_password(ctx):
    cbt.change_own_password(ctx.conn, ctx.user, ctx.body.get("password"), db.token_hash(ctx.student_token))
    ctx.user = ctx.conn.execute("SELECT * FROM students WHERE id = ?", (ctx.user["id"],)).fetchone()
    return student_me_json(ctx)


@route("POST", r"/api/cbt/s/tests/(\d+)/start", role="student", access="always")
@cbt_error
def student_start(ctx, tid):
    need_own_password(ctx)
    return cbt.start(ctx.conn, int(tid), ctx.user)


@route("PUT", r"/api/cbt/s/tests/(\d+)/save", role="student", access="always")
@cbt_error
def student_save(ctx, tid):
    return dict(cbt.save(ctx.conn, int(tid), ctx.user, ctx.body), server_now=time.time())


@route("POST", r"/api/cbt/s/tests/(\d+)/submit", role="student", access="always")
@cbt_error
def student_submit(ctx, tid):
    return cbt.submit(ctx.conn, int(tid), ctx.user, ctx.body)


@route("GET", r"/api/cbt/s/tests/(\d+)/result", role="student", access="always")
@cbt_error
def student_result(ctx, tid):
    need_own_password(ctx)
    return cbt.result_for_student(ctx.conn, int(tid), ctx.user)


@route("GET", r"/api/cbt/fig/([a-z0-9-]+)/(\d+)/([0-9a-f]{24})/((?:sol-)?(?:f|lq|lp|ls)\d+)", role=None, access="always")
def student_figure(ctx, _slug, tid, sig, key):
    found = cbt.figure(ctx.conn, int(tid), sig, key)
    if not found:
        raise ApiError(404, "Picture not found.")
    with open(found[0], "rb") as fh:
        data = fh.read()
    # the address is secret to the test and never changes: browsers (and Cloudflare, when it is on) can keep it.
    # Solution pictures only exist after the test, so they too can be kept.
    return Raw(found[1], data, cache="public, max-age=86400, immutable")



def cookie_headers(cookie, cookie_name=SESSION_COOKIE, device_cookie=None):
    """Set-Cookie headers. No Domain attribute: the cookies stay on the one host (one institute's subdomain)."""
    flags = "; Path=/; HttpOnly; SameSite=Lax" + ("; Secure" if SECURE_COOKIE else "")
    out = []
    for name, ck, ttl in ((cookie_name, cookie, SESSION_TTL), (DEVICE_COOKIE, device_cookie, devices.DEVICE_TTL)):
        if ck and ck[0] == "set":
            out.append(("Set-Cookie", f"{name}={ck[1]}{flags}; Max-Age={ttl}"))
        elif ck:
            out.append(("Set-Cookie", f"{name}={flags}; Max-Age=0"))
    return out


class Handler(BaseHTTPRequestHandler):
    server_version = "Qrafted/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))

    def _headers(self, status, ctype, length, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or []):
            self.send_header(k, v)
        self.end_headers()

    def send_json(self, data, status=200, cookie=None, cookie_name=SESSION_COOKIE, device_cookie=None, extra_headers=None):
        raw = json.dumps(data).encode("utf-8")
        extra = cookie_headers(cookie, cookie_name, device_cookie) + list(extra_headers or [])
        self._headers(status, "application/json; charset=utf-8", len(raw), extra)
        self.wfile.write(raw)

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_PUT(self):
        self.dispatch("PUT")

    def do_DELETE(self):
        self.dispatch("DELETE")

    def dispatch(self, method):
        parsed = urlparse(self.path)
        self.peer = self.client_address[0] if self.client_address else ""
        self.forwarded = self.headers.get("X-Forwarded-For", "")
        self.ip = ratelimit.client_ip(self.peer, self.forwarded, self.headers.get("CF-Connecting-IP"))
        try:
            if parsed.path.startswith(("/api/cbt/s/", "/api/cbt/fig/")):  # students in a test: their own limits
                self.handle_student(method, parsed.path, parse_qs(parsed.query))
            elif parsed.path.startswith("/api/"):
                ratelimit.LIMITER.hit("api_ip", self.ip)
                self.handle_api(method, parsed.path, parse_qs(parsed.query))
            elif method == "GET":
                self.serve_static(parsed.path)
            else:
                raise ApiError(405, "Method not allowed.")
        except ratelimit.Limited as exc:
            self.send_json({"error": f"Too many requests. Please wait {exc.retry_after} seconds and try again.", "code": "rate_limited"},
                           429, extra_headers=[("Retry-After", str(exc.retry_after))])
        except ApiError as exc:
            self.send_json({"error": exc.message, **({"code": exc.code} if exc.code else {})}, exc.status,
                           ("clear", None) if exc.code == "locked" else None)
        except access.AccessError as exc:
            self.send_json({"error": str(exc)}, exc.status)
        except engine.EngineError as exc:
            self.send_json({"error": str(exc)}, 400)
        except ai.AiError as exc:
            self.send_json({"error": str(exc)}, 400)
        except Exception:
            traceback.print_exc()
            self.send_json({"error": "Something went wrong on the server."}, 500)

    def handle_api(self, method, path, query):
        rt = next((r for r in ROUTES if r.method == method and r.pattern.match(path)), None)
        if not rt:
            raise ApiError(404, "Not found.")
        mt = rt.pattern.match(path)
        if rt.raw or rt.usage in UPLOAD_USAGE:  # uploads and AI calls: a tighter limit, checked before reading the body
            ratelimit.LIMITER.hit("upload_ip", self.ip)
        body, raw_body = self.read_body(method, rt.raw)
        cookies = read_cookies(self.headers.get("Cookie"))
        if path.startswith("/api/owner/"):
            return self.handle_owner(rt, mt, body, query, raw_body, cookies)
        if rt.role == "student" or path.startswith("/api/cbt/s/"):
            raise ApiError(404, "Not found.")
        if rt.role == "owner":
            raise ApiError(403, "Your account cannot do that.")

        # 1. Which institute? The session cookie names it; a subdomain must agree with it. Signing in takes the
        #    subdomain or the institute code typed on the screen.
        from_host = host_institute(self.headers.get("Host"))
        session = split_session(cookies.get(SESSION_COOKIE))
        device = devices.split_cookie(cookies.get(DEVICE_COOKIE))
        if device and from_host is not None and from_host != device[0]:
            device = None
        slug, token = None, None
        if rt.fn is pyq_desk_enter:  # the link names the desk; any other sign-in in this browser does not count
            slug = from_host or tenancy.clean_slug(mt.group(1))
            device = None
        elif session and (from_host is None or from_host == session[0]):
            slug, token = session
        elif device and rt.fn is not api_login:
            slug = device[0]
        elif rt.fn is api_login:
            slug = from_host or default_institute() or tenancy.clean_slug(body.get("institute"))
        elif from_host:
            slug = from_host
        elif rt.fn is api_me:
            slug = default_institute()
        inst = None
        if slug:
            cc = control.connect()
            try:
                inst = control.institute(cc, slug)
            finally:
                cc.close()
            if inst and not tenancy.exists(slug):
                inst = None
        if inst:
            inst["from_host"] = from_host == slug
        else:
            slug, token = None, None
        if device and device[0] != slug:
            device = None
        if rt.role is not None and not token and not device:
            raise ApiError(401, "Sign in first.")

        # 2. The licence, checked here for every request and never in the browser.
        state = inst["licence"]["state"] if inst else None
        if state == "locked":
            if rt.fn is api_me:
                return self.send_json({"user": None, "institute": institute_json(inst), "licence": licence_json(inst, signed_in=False),
                                       "locked": locked_message(inst), "host_institute": inst["from_host"]})
            if rt.fn is api_logout:
                return self.send_json({"ok": True}, 200, ("clear", None), device_cookie=("clear", None))
            raise ApiError(402, locked_message(inst), code="locked")
        if inst:
            feature_check(inst, rt.features)
        if state == "read_only" and rt.access == "write":
            raise ApiError(403, f"The subscription ended on {inst['licence']['valid_until']}. Until "
                                f"{inst['licence']['read_only_until']} you can view and export, but not add or generate. "
                                "Please renew.", code="read_only")

        # 3. Only this institute's file is opened, and its folder is the only one figures and uploads can use.
        conn = tenancy.connect(slug) if slug else None
        active = tenancy.activate(slug)
        try:
            if conn:  # the institute's topics follow its exams (a no-op unless the exams or the syllabus changed)
                syllabus.ensure_synced(conn, slug, inst["licence"]["exams"])
                library.attach(conn)  # the shared PYQ library, read-only
            user = current_user(conn, token) if conn else None
            new_session = new_secret = None
            if conn and not user and device and rt.fn is not api_login:  # the session ran out: the device starts a new one
                user, new_session, new_secret = resume_device(conn, device)
            if rt.role is not None:
                if not user:
                    raise ApiError(401, "Sign in first.")
                if rt.role == "head" and user["role"] != "admin":
                    raise ApiError(403, "Only the head admin can do that.")
                if rt.role == "admin" and not access.is_admin(conn, user):
                    raise ApiError(403, "Your account cannot do that.")
            ctx = Ctx(conn, user, body, query, raw_body, inst)
            ctx.ip, ctx.peer, ctx.forwarded = self.ip, self.peer, self.forwarded
            ctx.user_agent = self.headers.get("User-Agent", "")
            if new_session:
                ctx.cookie = ("set", f"{slug}.{new_session}")
            if new_secret:
                ctx.device_cookie = ("set", f"{slug}.{device[1]}.{new_secret}")
            result = rt.fn(ctx, *mt.groups())
            if conn:
                conn.commit()
        except BaseException:
            if conn:
                conn.rollback()
            raise
        finally:
            tenancy.deactivate(active)
            if conn:
                conn.close()
        if rt.usage and slug:
            self.count_usage(slug, rt.usage)
        if ctx.count_test:
            self.count_test(*ctx.count_test)
        self.send_result(result, ctx.cookie, device_cookie=ctx.device_cookie)

    def handle_student(self, method, path, query):
        """Students signing in and taking tests. Up to 1000 can sit one test behind the same school network, so the
        staff limit per address does not apply: each student has a limit of their own, and the address a much larger one.
        The institute comes from the student cookie, the subdomain, the only institute, or the code typed when signing in;
        a picture's address names it."""
        is_fig = path.startswith("/api/cbt/fig/")
        ratelimit.LIMITER.hit("cbt_fig_ip" if is_fig else "student_ip", self.ip)
        rt = next((r for r in ROUTES if r.method == method and r.pattern.match(path)), None)
        if not rt:
            raise ApiError(404, "Not found.")
        mt = rt.pattern.match(path)
        body, raw_body = self.read_body(method, False)
        cookies = read_cookies(self.headers.get("Cookie"))
        from_host = host_institute(self.headers.get("Host"))
        session = split_session(cookies.get(STUDENT_COOKIE))
        slug, token = None, None
        if is_fig:
            slug = tenancy.clean_slug(mt.group(1))
        elif session and (from_host is None or from_host == session[0]):
            slug, token = session
        elif rt.fn is student_login:
            slug = from_host or default_institute() or tenancy.clean_slug(body.get("institute"))
        else:
            slug = from_host or default_institute()
        inst = student_institute(slug) if slug else None
        if not inst:
            slug, token = None, None
        if rt.role == "student" and not token:
            raise ApiError(401, "Sign in first.", code="signed_out")
        if inst and inst["licence"]["state"] == "locked":
            raise ApiError(402, "Online tests are paused for this institute. Please ask your institute.", code="locked")
        if inst and not control.has_feature(inst, "cbt") and rt.fn not in (student_logout, student_me):
            raise ApiError(403, "Online tests are not part of this institute's plan. Please ask your institute.",
                           code="feature_off")
        with STUDENT_WORK:
            result, cookie = self.student_work(rt, mt, slug, token, body, query, raw_body, inst)
        self.send_result(result, cookie, STUDENT_COOKIE)

    def student_work(self, rt, mt, slug, token, body, query, raw_body, inst):
        key, conn = student_db(slug) if slug else (None, None)
        active = tenancy.activate(slug)
        ctx = Ctx(conn, None, body, query, raw_body, inst)
        try:
            if conn and token:
                ctx.user = student_session(conn, token)
                ctx.student_token = token
            if rt.role == "student":
                if not ctx.user:
                    raise ApiError(401, "Sign in again.", code="signed_out")
                ratelimit.LIMITER.hit("student", (slug, ctx.user["id"]))
            ctx.ip, ctx.peer, ctx.forwarded = self.ip, self.peer, self.forwarded
            result = rt.fn(ctx, *mt.groups())
            if conn:
                conn.commit()
        except BaseException:
            if conn:
                conn.rollback()
            raise
        finally:
            tenancy.deactivate(active)
            if conn:
                student_db_done(key, conn)
        if isinstance(result, dict) and isinstance(result.get("fig_base"), str):  # pictures name the institute in their address
            result["fig_base"] = result["fig_base"].replace("/api/cbt/fig/", f"/api/cbt/fig/{slug}/", 1)
        return result, ctx.cookie

    def handle_owner(self, rt, mt, body, query, raw_body, cookies):
        conn = control.connect()
        try:
            owner = control.owner_from_token(conn, cookies.get(OWNER_COOKIE))
            if rt.role is not None and (rt.role != "owner" or not owner):
                raise ApiError(401, "Sign in as the platform owner first.")
            ctx = Ctx(conn, owner, body, query, raw_body)
            ctx.ip, ctx.peer, ctx.forwarded = self.ip, self.peer, self.forwarded
            try:
                result = rt.fn(ctx, *mt.groups())
            except (control.ControlError, tenancy.TenancyError) as exc:
                raise ApiError(400, str(exc))
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        self.send_result(result, ctx.cookie, OWNER_COOKIE)

    @staticmethod
    def count_test(slug, exam, unit):
        """One finished test for the monthly cap, counted once the paper is saved as final."""
        try:
            cc = control.connect()
            try:
                control.record_test(cc, slug, exam, unit)
                cc.commit()
            finally:
                cc.close()
        except Exception:
            traceback.print_exc()

    @staticmethod
    def count_usage(slug, metric):
        try:
            cc = control.connect()
            try:
                control.bump(cc, slug, metric)
                cc.commit()
            finally:
                cc.close()
        except Exception:  # a counter must never fail the request it counts
            traceback.print_exc()

    def read_body(self, method, is_raw):
        body, raw_body = {}, b""
        if method == "GET":
            return body, raw_body
        length = int(self.headers.get("Content-Length") or 0)
        # A phone browser streaming a file it does not know the size of (Android files picked from
        # Downloads, Drive or WhatsApp) sends no Content-Length, and a proxy such as Caddy then
        # passes the body on in chunks. Reading only Content-Length saw such a file as empty.
        chunked = "chunked" in (self.headers.get("Transfer-Encoding") or "").lower()
        if is_raw:
            # A file upload. The custom header cannot be sent by another website's form, so it
            # protects this route the way the JSON content type protects the others.
            if self.headers.get("X-Qrafted") != "1":
                raise ApiError(403, "Upload requests must come from the Qrafted screens.")
            too_big = "That file is too large (the limit is %d MB)." % (RAW_MAX // 1048576)
            if chunked:
                return body, self.read_chunked(RAW_MAX, too_big)
            if length > RAW_MAX:
                raise ApiError(413, too_big)
            return body, self.rfile.read(length) if length else b""
        if length > MAX_BODY:
            raise ApiError(413, "That request is too large.")
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            raise ApiError(415, "Send JSON.")
        if chunked:
            raw = self.read_chunked(MAX_BODY, "That request is too large.")
        else:
            raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            raise ApiError(400, "The request body is not valid JSON.")
        if not isinstance(body, dict):
            raise ApiError(400, "The request body must be a JSON object.")
        return body, raw_body

    def read_chunked(self, limit, too_big):
        """Read a body sent with Transfer-Encoding: chunked, refusing it once it passes limit."""
        out = bytearray()
        while True:
            line = self.rfile.readline(1026)
            if not line:
                raise ApiError(400, "The upload was cut off. Try again.")
            try:
                size = int(line.split(b";", 1)[0].strip(), 16)
            except ValueError:
                raise ApiError(400, "The upload could not be read. Try again.")
            if size < 0:
                raise ApiError(400, "The upload could not be read. Try again.")
            if size == 0:
                while self.rfile.readline(1026) not in (b"\r\n", b"\n", b""):
                    pass  # skip any trailer lines
                return bytes(out)
            if len(out) + size > limit:
                raise ApiError(413, too_big)
            chunk = self.rfile.read(size)
            if len(chunk) < size:
                raise ApiError(400, "The upload was cut off. Try again.")
            out += chunk
            self.rfile.readline(3)  # the CRLF after each chunk

    def send_result(self, result, cookie, cookie_name=SESSION_COOKIE, device_cookie=None):
        if isinstance(result, Raw):
            self.send_response(200)
            self.send_header("Content-Type", result.ctype)
            self.send_header("Content-Length", str(len(result.data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", result.cache)
            self.send_header("Content-Disposition", result.disposition)
            for k, v in cookie_headers(cookie, cookie_name, device_cookie):  # a picture can start a session too
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(result.data)
            return
        self.send_json(result, 200, cookie, cookie_name, device_cookie)

    def institute_logo(self):
        """The logo the institute's admin uploaded (Admin, Printing) for the sign-in page, the top bar and the test
        screen; None shows the Qrafted logo. The institute comes from the subdomain, else a signed-in person's or
        student's cookie, else the only institute on the server."""
        cookies = read_cookies(self.headers.get("Cookie"))
        slug = host_institute(self.headers.get("Host"))
        for name in (SESSION_COOKIE, STUDENT_COOKIE):
            if not slug:
                found = split_session(cookies.get(name))
                slug = found[0] if found else None
        slug = slug or default_institute()
        if not slug or not tenancy.exists(slug):
            return None
        conn = tenancy.connect(slug)
        try:
            return printing.logo(conn)
        except sqlite3.Error:
            return None
        finally:
            conn.close()

    def serve_static(self, path):
        if path in ("/", ""):
            path = "/index.html"
        elif path == "/print":
            path = "/print.html"
        elif path == "/owner":
            path = "/owner.html"
        elif path in ("/test", "/test/"):
            path = "/test.html"
        if path == "/brand/logo.png":
            found = self.institute_logo()
            if found:
                self._headers(200, found[0], len(found[1]))
                self.wfile.write(found[1])
                return
        full = os.path.normpath(os.path.join(STATIC_DIR, path.lstrip("/")))
        if not full.startswith(STATIC_DIR + os.sep) or not os.path.isfile(full):
            raise ApiError(404, "Page not found.")
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        with open(full, "rb") as fh:
            raw = fh.read()
        if path == "/sw.js":  # the service worker names its cache after the shell's contents, so a change reaches phones
            raw = raw.replace(b"__SHELL_VERSION__", shell_version().encode())
        self._headers(200, ctype + ("; charset=utf-8" if ctype.startswith("text/") or ctype.endswith("javascript") else ""),
                      len(raw))
        self.wfile.write(raw)


# ----------------------------------------------------------------------------------------------
# Exams: schedule (admin), sections (teacher), progress and the assembled paper
# ----------------------------------------------------------------------------------------------

def need_exam(ctx, eid):
    """An exam the person administers: the head admin all, an exam admin those of their exam domain."""
    row = exam_schedule.exam_row(ctx.conn, int(eid))
    if not access.is_head(ctx.user) and row["domain"] not in managed(ctx):
        raise ApiError(404, "Exam not found.")
    return int(eid)


@route("GET", r"/api/admin/exams", role="admin")
def admin_exams(ctx):
    return {"exams": exam_schedule.list_exams(ctx.conn, domains=None if access.is_head(ctx.user) else managed(ctx))}


@route("POST", r"/api/admin/exams", role="admin")
def admin_add_exam(ctx):
    b = ctx.body
    try:
        batch = batch_ids(b.get("batch_ids")) or [int(b.get("batch_id") or 0)]
        tpl = int(b.get("template_id") or 0)
    except (TypeError, ValueError):
        raise ApiError(400, "Choose the batches and a paper format.")
    ids = b.get("workspace_ids") if isinstance(b.get("workspace_ids"), list) else []
    _, spec = pattern_row(ctx, tpl) if tpl else (None, {})
    if tpl and not patterns.visible(spec, exams(ctx), custom_patterns(ctx)):
        raise ApiError(400, "That format is not part of your institute's package.")
    if spec.get("exam"):
        need_domain(ctx, spec["exam"])
    for w in ids:
        try:
            need_bank_admin(ctx, int(w))
        except (TypeError, ValueError):
            raise ApiError(400, "Pick the subjects from the list.")
    return {"id": exam_schedule.create_exam(ctx.conn, b.get("name"), b.get("exam_date"), batch, tpl, ids,
                                            duration=b.get("duration", ""), layout=b.get("layout"),
                                            test_type=b.get("test_type", ""), first_page_id=b.get("first_page_id"),
                                            papers_due=b.get("papers_due", ""))}


@route("GET", r"/api/admin/exams/(\d+)", role="admin")
def admin_exam(ctx, eid):
    need_exam(ctx, eid)
    return exam_schedule.exam_json(ctx.conn, exam_schedule.exam_row(ctx.conn, int(eid)))


@route("PUT", r"/api/admin/exams/(\d+)", role="admin")
def admin_edit_exam(ctx, eid):
    need_exam(ctx, eid)
    b = ctx.body
    ids = b.get("workspace_ids") if isinstance(b.get("workspace_ids"), list) else None
    exam_schedule.update_exam(ctx.conn, int(eid), b.get("name"), b.get("exam_date"), ids, b.get("duration"), b.get("test_type"),
                              b["first_page_id"] if "first_page_id" in b else exam_schedule.KEEP, b.get("papers_due"))
    return {"ok": True}


@route("DELETE", r"/api/admin/exams/(\d+)", role="admin")
def admin_delete_exam(ctx, eid):
    need_exam(ctx, eid)
    exam_schedule.delete_exam(ctx.conn, int(eid))
    return {"ok": True}


@route("POST", r"/api/admin/exams/(\d+)/order", role="admin")
def admin_exam_order(ctx, eid):
    need_exam(ctx, eid)
    ids = ctx.body.get("section_ids")
    exam_schedule.reorder(ctx.conn, int(eid), ids if isinstance(ids, list) else [])
    return {"ok": True}


@route("POST", r"/api/admin/exams/(\d+)/sections/(\d+)/return", role="admin")
def admin_exam_return(ctx, eid, sid):
    need_exam(ctx, eid)
    exam_schedule.return_section(ctx.conn, int(eid), int(sid), ctx.body.get("reason") or "")
    return {"ok": True}


@route("GET", r"/api/admin/exams/(\d+)/paper", role="admin")
def admin_exam_paper(ctx, eid):
    """The full paper, from the finalized section papers only (admins never see the banks)."""
    need_exam(ctx, eid)
    try:
        return exam_schedule.assembled(ctx.conn, int(eid), library_visible=library_lent(ctx))
    except exam_schedule.ExamError as exc:
        raise ApiError(409, str(exc))


@route("POST", r"/api/admin/exams/(\d+)/send-to-print", role="admin")
def admin_exam_send_to_print(ctx, eid):
    """Hand the full paper to the printing staff (everyone with the print permission on the exam's banks)."""
    need_exam(ctx, eid)
    try:
        who = exam_schedule.send_to_print(ctx.conn, int(eid), ctx.user)
    except exam_schedule.ExamError as exc:
        raise ApiError(409, str(exc))
    return {"printers": len(who)}


@route("GET", r"/api/exams/(\d+)/paper", role="any")
def exam_paper(ctx, eid):
    """The full paper: for its admins, and for the printing staff once the admin has sent it."""
    exam_schedule.exam_row(ctx.conn, int(eid))
    if access.is_admin(ctx.conn, ctx.user):
        need_exam(ctx, eid)
    elif not exam_schedule.can_print(ctx.conn, ctx.user, int(eid)):
        raise ApiError(404, "Exam not found.")
    try:
        return exam_schedule.assembled(ctx.conn, int(eid), library_visible=library_lent(ctx))
    except exam_schedule.ExamError as exc:
        raise ApiError(409, str(exc))


@route("GET", r"/api/print/exams", role="any")
def print_exams(ctx):
    """The printing page: the schedule's exams this person prints (or administers), each with its subject papers."""
    domains = None if access.is_head(ctx.user) else managed(ctx)
    return {"exams": exam_schedule.print_schedule(ctx.conn, ctx.user, domains), "admin": access.is_admin(ctx.conn, ctx.user)}


@route("POST", r"/api/print/exams/(\d+)/first-page", role="any")
def print_exam_first_page(ctx, exam_id):
    """Printing: pick the exam's first page ({first_page_id}, null for the simple one). Open to the admins who run the
    exam and to the people who print it."""
    row = ctx.conn.execute("SELECT id, domain FROM exams WHERE id = ?", (int(exam_id),)).fetchone()
    if not row:
        raise ApiError(404, "That exam is not there any more.")
    runs = access.is_admin(ctx.conn, ctx.user) and (access.is_head(ctx.user) or row["domain"] in (managed(ctx) or []))
    if not runs and ctx.user["id"] not in exam_schedule.printers(ctx.conn, row["id"]):
        raise ApiError(403, "Only the people who run or print this exam can choose its first page.")
    fp = ctx.body.get("first_page_id")
    try:
        exam_schedule.update_exam(ctx.conn, row["id"], first_page_id=int(fp) if fp else None)
    except exam_schedule.ExamError as exc:
        raise ApiError(400, str(exc))
    return {"ok": True}


@route("POST", r"/api/admin/exams/import", role="admin")
def admin_import_exams(ctx):
    """A schedule pasted as CSV: {csv, check}. See exams.import_schedule. check: report what would happen, change nothing."""
    return _import_schedule(ctx, str(ctx.body.get("csv") or ""), bool(ctx.body.get("check")))


@route("POST", r"/api/admin/exams/import-file", role="admin", raw=True)
def admin_import_exams_file(ctx):
    """A schedule sheet uploaded as a file (Excel .xlsx or CSV). ?check=1: report what would happen, change nothing."""
    if not ctx.raw:
        raise ApiError(400, "The file is empty.")
    return _import_schedule(ctx, ctx.raw, (ctx.query.get("check") or ["0"])[0] == "1")


def _import_schedule(ctx, source, check):
    allowed = lambda spec: patterns.visible(spec, exams(ctx), custom_patterns(ctx))
    try:
        return exam_schedule.import_schedule(ctx.conn, source, allowed,
                                             lambda exam: access.manages_exam(ctx.conn, ctx.user, exam), check=check)
    except exam_schedule.ExamError as exc:
        raise ApiError(400, str(exc))


@route("GET", r"/api/admin/exams/sheet", role="admin")
def admin_schedule_sheet(ctx):
    """A schedule sheet to fill in, made with this institute's own batch, format and subject names."""
    allowed = lambda spec: patterns.visible(spec, exams(ctx), custom_patterns(ctx))
    data = exam_schedule.schedule_template(ctx.conn, allowed, lambda exam: access.manages_exam(ctx.conn, ctx.user, exam))
    return Raw("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", data,
               disposition='attachment; filename="exam_schedule.xlsx"')


@route("GET", r"/api/print/queue", role="any")
def print_queue(ctx):
    """Full papers the admin has sent to this person for printing."""
    return {"exams": exam_schedule.print_queue(ctx.conn, ctx.user)}


@route("GET", r"/api/my/exams", role="any")
def my_exams(ctx):
    # ?own=1: only the sections the person was given to make (the admins' home), not every section they could make
    if ctx.query.get("own"):
        return {"sections": exam_schedule.teacher_exams(ctx.conn, ctx.user["id"], own=True)}
    return {"sections": exam_schedule.teacher_exams(ctx.conn, ctx.user["id"], everything=access.is_head(ctx.user))}


# ----------------------------------------------------------------------------------------------
# Notifications: the in-app list, and web push subscriptions (the browser side comes with the PWA)
# ----------------------------------------------------------------------------------------------

@route("GET", r"/api/notifications")
def notifications(ctx):
    return {"unread": notify.unread(ctx.conn, ctx.user["id"]), "items": notify.listing(ctx.conn, ctx.user["id"])}


# ----------------------------------------------------------------------------------------------
# Remembered devices ("keep me signed in", phase 7). Signing a device out works in the read-only week too.
# ----------------------------------------------------------------------------------------------

@route("GET", r"/api/my/devices", access="read")
def my_devices(ctx):
    return {"devices": devices.listing(ctx.conn, ctx.user["id"], ctx.user.get("device_id"))}


@route("DELETE", r"/api/my/devices/(\d+)", access="always")
def my_device_revoke(ctx, did):
    if not ctx.conn.execute("SELECT 1 FROM devices WHERE id = ? AND user_id = ?", (int(did), ctx.user["id"])).fetchone():
        raise ApiError(404, "Device not found.")
    devices.revoke(ctx.conn, int(did))
    if int(did) == ctx.user.get("device_id"):
        ctx.device_cookie = ("clear", None)
    return {"ok": True}


def admin_target(ctx, uid):
    if not ctx.conn.execute("SELECT 1 FROM users WHERE id = ?", (int(uid),)).fetchone():
        raise ApiError(404, "User not found.")
    return int(uid)


@route("GET", r"/api/admin/users/(\d+)/devices", role="admin")
def admin_user_devices(ctx, uid):
    return {"devices": devices.listing(ctx.conn, admin_target(ctx, uid))}


@route("DELETE", r"/api/admin/users/(\d+)/devices", role="admin", access="read")
def admin_revoke_all_devices(ctx, uid):
    devices.revoke_user(ctx.conn, admin_target(ctx, uid))
    return {"ok": True}


@route("DELETE", r"/api/admin/users/(\d+)/devices/(\d+)", role="admin", access="read")
def admin_revoke_device(ctx, uid, did):
    uid = admin_target(ctx, uid)
    if not ctx.conn.execute("SELECT 1 FROM devices WHERE id = ? AND user_id = ?", (int(did), uid)).fetchone():
        raise ApiError(404, "Device not found.")
    devices.revoke(ctx.conn, int(did))
    return {"ok": True}


# ----------------------------------------------------------------------------------------------
# Printing: the institute's first-page template and logo (phase 6)
# ----------------------------------------------------------------------------------------------

def institute_name(ctx):
    return ctx.institute["name"] if ctx.institute else ""


@route("GET", r"/api/print/template")
def print_template(ctx):
    return printing.load(ctx.conn, institute_name(ctx))  # teachers print their own papers with it too


def need_print(ctx):
    """Setting the printed paper's template: admins, and whoever has the print permission on some bank."""
    if not access.is_admin(ctx.conn, ctx.user) and not any("print" in p for p in access.banks_for(ctx.conn, ctx.user).values()):
        raise ApiError(403, "You do not have the print permission.")


@route("PUT", r"/api/admin/print/template", role="any")
def admin_print_template(ctx):
    need_print(ctx)
    return printing.save(ctx.conn, ctx.body, institute_name(ctx))


@route("POST", r"/api/admin/print/logo", role="any", raw=True)
def admin_print_logo(ctx):
    need_print(ctx)
    printing.set_logo(ctx.conn, ctx.raw)
    return printing.load(ctx.conn, institute_name(ctx))


@route("DELETE", r"/api/admin/print/logo", role="any")
def admin_print_logo_remove(ctx):
    need_print(ctx)
    printing.remove_logo(ctx.conn)
    return printing.load(ctx.conn, institute_name(ctx))


# ----------------------------------------------------------------------------------------------
# Saved first pages: a photo of the institute's own first page, with boxes for the exam's details
# ----------------------------------------------------------------------------------------------

def need_first_page_admin(ctx, domain):
    """The head admin manages every first page; an exam admin only their own exam's."""
    if access.is_head(ctx.user):
        return
    if not domain:
        raise ApiError(403, "Only the head admin can make a first page for every exam.")
    need_domain(ctx, domain)


@route("GET", r"/api/first-pages")
def first_pages_list(ctx):
    """?domain=X: the first pages for exam X (and those for every exam). Admins without it: the ones they manage."""
    domain = ctx.query.get("domain", [None])[0]
    if domain is not None:
        return {"first_pages": firstpages.list_for(ctx.conn, [domain])}
    if access.is_head(ctx.user):
        return {"first_pages": firstpages.list_for(ctx.conn), "domains": exams(ctx)}
    mine = managed(ctx)
    return {"first_pages": firstpages.list_for(ctx.conn, mine), "domains": mine}


@route("GET", r"/api/first-pages/(\d+)")
def first_page_get(ctx, fid):
    return firstpages.get(ctx.conn, fid)


@route("GET", r"/api/first-pages/(\d+)/image")
def first_page_image(ctx, fid):
    found = firstpages.image(ctx.conn, fid)
    if not found:
        raise ApiError(404, "No such first page.")
    return Raw(found[0], found[1], "private, max-age=86400")  # the URL carries ?v=<time saved>


@route("POST", r"/api/admin/first-pages", role="admin", raw=True)
def first_page_create(ctx):
    """The photo is the body; ?domain=<exam>&name=<name>."""
    domain = ctx.query.get("domain", [""])[0]
    need_first_page_admin(ctx, domain)
    blank = ctx.query.get("blank", [""])[0] == "1"  # designed on a blank A4 page, no photo
    return firstpages.create(ctx.conn, domain, ctx.query.get("name", [""])[0], b"" if blank else ctx.raw, ctx.user["id"])


@route("PUT", r"/api/admin/first-pages/(\d+)", role="admin")
def first_page_update(ctx, fid):
    need_first_page_admin(ctx, firstpages.domain_of(ctx.conn, fid))
    return firstpages.update(ctx.conn, fid, ctx.body if isinstance(ctx.body, dict) else {})


@route("POST", r"/api/admin/first-pages/(\d+)/image", role="admin", raw=True)
def first_page_photo(ctx, fid):
    need_first_page_admin(ctx, firstpages.domain_of(ctx.conn, fid))
    return firstpages.replace_image(ctx.conn, fid, ctx.raw)


@route("DELETE", r"/api/admin/first-pages/(\d+)", role="admin")
def first_page_delete(ctx, fid):
    need_first_page_admin(ctx, firstpages.domain_of(ctx.conn, fid))
    firstpages.delete(ctx.conn, fid)
    return {"ok": True}


@route("GET", r"/api/print/logo")
def print_logo(ctx):
    found = printing.logo(ctx.conn)
    if not found:
        raise ApiError(404, "No logo.")
    return Raw(found[0], found[1], "private, max-age=86400")  # the URL carries ?v=<time saved>, so a new logo shows at once


@route("POST", r"/api/notifications/read", access="read")
def notifications_read(ctx):
    ids = ctx.body.get("ids")
    try:
        notify.mark_read(ctx.conn, ctx.user["id"], ids if isinstance(ids, list) else None)
    except (TypeError, ValueError):
        raise ApiError(400, "Send the ids of the notes to mark.")
    return {"unread": notify.unread(ctx.conn, ctx.user["id"])}


@route("GET", r"/api/push/key")
def push_key(ctx):
    return {"enabled": webpush.enabled(), "public_key": webpush.public_key()}


@route("POST", r"/api/push/subscribe", access="read")
def push_subscribe(ctx):
    if not webpush.enabled():
        raise ApiError(400, "Web push is not set up on this server.")
    try:
        notify.subscribe(ctx.conn, ctx.user["id"], ctx.body.get("subscription"))
    except webpush.PushError as exc:
        raise ApiError(400, str(exc))
    return {"ok": True}


@route("POST", r"/api/push/unsubscribe", access="read")
def push_unsubscribe(ctx):
    notify.unsubscribe(ctx.conn, ctx.user["id"], ctx.body.get("endpoint"))
    return {"ok": True}


def reminder_loop(minutes):
    """Every few minutes, send the reminders that are due (they are logged, so nothing goes out twice)."""
    base = os.environ.get("QRAFTED_BASE_URL", "").rstrip("/")
    while True:
        try:
            exam_schedule.reminder_pass(base_url=base)
        except Exception:
            traceback.print_exc()
        time.sleep(minutes * 60)


def prepare_data():
    """Create control.db and the first owner account, and bring every institute's file up to date.
    Returns the new owner password when one was created."""
    cc = control.connect()
    control.init(cc)
    password = control.ensure_owner(cc)
    slugs = [r["slug"] for r in cc.execute("SELECT slug FROM institutes")]
    exams = {s: control.institute(cc, s)["licence"]["exams"] for s in slugs}
    cc.close()
    if syllabus.build():
        print("Built the master syllabus table from syllabus/*.txt")
    for slug in slugs:
        if not tenancy.exists(slug):
            print(f"Warning: institute {slug} has a licence but no database file.")
            continue
        conn = tenancy.connect(slug)
        active = tenancy.activate(slug)
        try:
            db.init_db(conn, create_admin=False)
            syllabus.ensure_synced(conn, slug, exams[slug])
            engine.backfill_paper_snapshots(conn)
            imports.purge_old(conn)  # drop upload files older than 30 days
            figures.purge_orphans(conn)  # and figures nothing refers to any more
            conn.commit()
        finally:
            tenancy.deactivate(active)
            conn.close()
    legacy = os.path.join(tenancy.data_dir(), "qrafted.db")
    if os.path.isfile(legacy) and "demo" not in slugs:
        print("Found the old single-institute database " + legacy + ".")
        print("Move it into the institute 'demo' with:  python3 tools/migrate_to_institutes.py")
    return password


class Server(ThreadingHTTPServer):
    # Python's default waiting line for new connections is 5: when hundreds of students open or submit a test in
    # the same second, the rest would be refused or wait a second for their phone to retry.
    request_queue_size = 1024
    daemon_threads = True


def main():
    import envfile
    loaded = envfile.load()  # a .env file next to the app, for running on your own computer
    if loaded:
        print("Read from .env: " + ", ".join(loaded))
    parser = argparse.ArgumentParser(description="Qrafted")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    password = prepare_data()
    if password:
        print("=" * 60)
        print("First run: created the platform owner account")
        print("  username: owner")
        print(f"  password: {password}")
        print(f"Sign in at http://{args.host}:{args.port}/owner and create institutes there.")
        print("=" * 60)
    httpd = Server((args.host, args.port), Handler)
    minutes = float(os.environ.get("QRAFTED_REMINDER_MINUTES") or 15)
    if minutes > 0:
        threading.Thread(target=reminder_loop, args=(minutes,), daemon=True, name="reminders").start()
    print(f"Qrafted is running at http://{args.host}:{args.port}", flush=True)

    def stop(_signum, _frame):  # systemd stops the service with SIGTERM: finish the requests in progress, then exit
        threading.Thread(target=httpd.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, stop)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    httpd.server_close()
    print("Stopped.", flush=True)


if __name__ == "__main__":
    main()
