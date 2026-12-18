"""Qrafted web server. Standard library only.

Run:  python3 server.py            (http://127.0.0.1:8000)
      python3 server.py --host 0.0.0.0 --port 8000   (to share on a network; put HTTPS in front)
"""
import argparse
import hashlib
import json
import mimetypes
import os
import re
import secrets
import signal
import sys
import threading
import time
import traceback
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import ai
import backups
import control
import devices
import exporter
import exams as exam_schedule
import db
import engine
import figures
import imports
import library
import library_import
import notify
import patterns
import printing
import ratelimit
import syllabus
import tenancy
import webpush

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
SESSION_TTL = 12 * 3600
MAX_BODY = 8 * 1024 * 1024
RAW_MAX = imports.MAX_PDF_BYTES  # largest file upload (a PDF)
SECURE_COOKIE = os.environ.get("QRAFTED_SECURE") == "1"
# With QRAFTED_DOMAIN=prepbuddy.in, https://<code>.prepbuddy.in picks the institute; otherwise the
# sign-in screen asks for the institute code.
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


def route(method, pattern, role="any", raw=False, access=None, usage=None):
    """role: None = public, 'any' = signed in, 'admin' or 'teacher' = that role only, 'owner' = platform owner.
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


def question_json(r):
    return {"id": r["id"], "topic_id": r["topic_id"], "topic": r["topic"], "qtype": r["qtype"],
            "difficulty": r["difficulty"], "difficulty_auto": r["difficulty_auto"], "source": r["source"], "source_ref": r["source_ref"], "figure_id": r["figure_id"], "text": r["text"],
            "left": engine.matrix_parts(r["extra"])[0], "right": engine.matrix_parts(r["extra"])[1],
            "passage_id": r["passage_id"], "passage_pos": r["passage_pos"], "passage_text": r["passage_text"],
            "passage_figure_id": r["passage_figure_id"],
            "topic_kind": r["topic_kind"], "topic_auto": r["topic_auto"], "topic_confidence": r["topic_confidence"],
            "options": [r["opt_a"], r["opt_b"], r["opt_c"], r["opt_d"]], "answer": r["answer"],
            "solution": r["solution"], "solution_figure_id": r["solution_figure_id"], "solution_ai": bool(r["solution_ai"]),
            "status": r["status"], "aside_count": r["aside_count"],
            "times_used": r["times_used"]}


def workspace_counts(conn, ws_id):
    row = conn.execute(
        """SELECT COUNT(*) AS total,
                  COALESCE(SUM(status='fresh'), 0) AS fresh, COALESCE(SUM(status='used'), 0) AS used,
                  COALESCE(SUM(status='set_aside'), 0) AS set_aside
           FROM questions WHERE workspace_id = ?""", (ws_id,)).fetchone()
    return dict(row)


def workspace_json(conn, w, with_topics):
    out = {"id": w["id"], "subject_id": w["subject_id"], "subject": w["subject_name"], "batch_id": w["batch_id"],
           "batch": w["batch_name"], "teacher_id": w["teacher_id"], "teacher": w["teacher_name"],
           "subject_key": engine.subject_key(conn, w),
           "counts": workspace_counts(conn, w["id"]),
           "papers": conn.execute("SELECT COUNT(*) FROM papers WHERE workspace_id = ?", (w["id"],)).fetchone()[0]}
    if with_topics:
        out["topics"] = topic_list(conn, w["subject_id"], w["id"])
    return out


def topic_list(conn, subject_id, ws_id=None):
    """The subject's topics in syllabus order: master topics of the institute's exams, custom topics, Unsorted, and
    any topic outside the exams that still holds questions in this workspace (kept, but not offered)."""
    rows = conn.execute(
        "SELECT t.id, t.name, t.kind, t.chapter, t.exams, t.active, "
        "(SELECT COUNT(*) FROM questions q WHERE q.topic_id = t.id" + (" AND q.workspace_id = ?" if ws_id else "") + ") AS questions "
        "FROM topics t WHERE t.subject_id = ? ORDER BY CASE t.kind WHEN 'master' THEN 0 WHEN 'custom' THEN 1 ELSE 2 END, t.pos, t.name",
        ((ws_id, subject_id) if ws_id else (subject_id,))).fetchall()
    return [dict(r, exams=[e for e in r["exams"].split(",") if e]) for r in rows if r["active"] or r["questions"]]


WS_SELECT = """SELECT w.*, s.name AS subject_name, b.name AS batch_name, u.name AS teacher_name
               FROM workspaces w JOIN subjects s ON s.id = w.subject_id JOIN batches b ON b.id = w.batch_id
               JOIN users u ON u.id = w.teacher_id"""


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


def own_workspace(ctx, ws_id):
    """A teacher reaches only the workspaces assigned to them. Admins never reach question banks."""
    if ctx.user["role"] != "teacher":
        raise ApiError(403, "Question banks belong to the teachers. Admins can see counts only.")
    row = ctx.conn.execute("SELECT id FROM workspaces WHERE id = ? AND teacher_id = ?",
                           (int(ws_id), ctx.user["id"])).fetchone()
    if not row:
        raise ApiError(404, "Workspace not found.")
    return int(ws_id)


def library_lent(ctx):
    """PYQ library content is lent only while the institute's licence is active: when it is read-only or locked,
    library questions are hidden everywhere, old papers included."""
    return bool(ctx.institute) and ctx.institute["licence"]["state"] == "active"


def paper_for(ctx, paper_id, write=False):
    try:
        detail = engine.paper_detail(ctx.conn, int(paper_id), library_visible=library_lent(ctx))
    except engine.EngineError:
        raise ApiError(404, "Paper not found.")
    if ctx.user["role"] == "teacher":
        if detail["teacher_id"] != ctx.user["id"]:
            raise ApiError(404, "Paper not found.")
    elif write or detail["status"] != "final":
        raise ApiError(403, "Admins can only open finalized papers.")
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
    return {"difficulty_mix": mix, "sections": sections}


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
        "WHERE s.token = ?", (token,)).fetchone()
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
    token = secrets.token_urlsafe(32)
    conn.execute("INSERT INTO sessions (token, user_id, created_at, device_id) VALUES (?, ?, ?, ?)",
                 (db.token_hash(token), row["user_id"], time.time(), row["id"]))
    user = {"id": row["user_id"], "username": row["username"], "name": row["name"], "role": row["role"], "token": db.token_hash(token),
            "device_id": row["id"]}
    return user, token, new_secret


def institute_json(inst):
    return {"slug": inst["slug"], "name": inst["name"]} if inst else None


def licence_json(inst):
    """What the screens may know about the subscription (for the banner and the read-only notice)."""
    if not inst:
        return None
    lic = inst["licence"]
    out = {k: lic[k] for k in ("state", "plan", "exams", "valid_until", "read_only_until", "delete_after",
                               "days_left", "renewal_banner")}
    out.update(access=lic.get("access", "full"), access_name=lic.get("access_name", "Full access"),
               custom_patterns=lic.get("custom_patterns", True))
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
    return {"user": dict({k: u[k] for k in ("id", "username", "name", "role")}, unread=notify.unread(ctx.conn, u["id"])) if u else None,
            "institute": institute_json(ctx.institute), "licence": licence_json(ctx.institute) if u else None,
            "host_institute": bool(ctx.institute and ctx.institute.get("from_host"))}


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
        raise ApiError(401, "Wrong institute code, username or password.")
    token = secrets.token_urlsafe(32)
    ctx.conn.execute("DELETE FROM sessions WHERE created_at < ?", (time.time() - SESSION_TTL,))
    device_id = None
    if ctx.body.get("keep") is True:  # "keep me signed in": a revocable, rotating device cookie
        device_id, secret = devices.create(ctx.conn, row["id"], ctx.user_agent)
        ctx.device_cookie = ("set", f"{ctx.institute['slug']}.{device_id}.{secret}")
    ctx.conn.execute("INSERT INTO sessions (token, user_id, created_at, device_id) VALUES (?, ?, ?, ?)",
                     (db.token_hash(token), row["id"], time.time(), device_id))
    ctx.cookie = ("set", ctx.institute["slug"] + "." + token)
    return {"user": {"id": row["id"], "username": row["username"], "name": row["name"], "role": row["role"]},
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
    if ctx.user["role"] == "teacher":
        rows = ctx.conn.execute(WS_SELECT + " WHERE w.teacher_id = ? ORDER BY s.name, b.name", (ctx.user["id"],)).fetchall()
        return {"workspaces": [workspace_json(ctx.conn, w, True) for w in rows]}
    rows = ctx.conn.execute(WS_SELECT + " ORDER BY b.name, s.name").fetchall()
    return {"workspaces": [workspace_json(ctx.conn, w, False) for w in rows]}


@route("GET", r"/api/config")
def api_config(ctx):
    """What the screens need to know about the optional Gemini tagging."""
    return {"ai": {"enabled": ai.enabled(), "model": ai.model_name()}, "figures": figures.capabilities()}


@route("GET", r"/api/templates")
def api_templates(ctx):
    """The patterns this institute may use: its exams' built-in ones, and its own with Full access."""
    rows = ctx.conn.execute("SELECT id, name, spec FROM templates ORDER BY id").fetchall()
    mine, allowed = exams(ctx), custom_patterns(ctx)
    out = []
    for r in rows:
        spec = json.loads(r["spec"])
        if patterns.visible(spec, mine, allowed):
            out.append({"id": r["id"], "name": r["name"], "spec": spec, "builtin": bool(spec.get("builtin"))})
    out.sort(key=lambda t: (not t["builtin"], t["id"]))
    return {"templates": out, "custom_patterns": allowed}


# ----------------------------------------------------------------------------------------------
# Admin routes
# ----------------------------------------------------------------------------------------------

@route("GET", r"/api/admin/overview", role="admin")
def admin_overview(ctx):
    c = ctx.conn
    subjects = []
    for s in c.execute("SELECT id, name, master_key FROM subjects ORDER BY name"):
        subjects.append({"id": s["id"], "name": s["name"], "master": bool(s["master_key"]), "topics": topic_list(c, s["id"])})
    return {
        "users": [dict(u) for u in c.execute(
            "SELECT id, username, name, role, email, (SELECT COUNT(*) FROM devices d WHERE d.user_id = users.id AND d.revoked_at IS NULL "
            "AND d.last_used_at > ?) AS devices FROM users ORDER BY role, name", (time.time() - devices.DEVICE_TTL,))],
        "batches": [dict(b) for b in c.execute("SELECT id, name FROM batches ORDER BY name")],
        "subjects": subjects,
        "workspaces": [workspace_json(c, w, False) for w in c.execute(WS_SELECT + " ORDER BY b.name, s.name")],
    }


def _unique(fn, message):
    try:
        return fn()
    except Exception as exc:
        if "UNIQUE" in str(exc):
            raise ApiError(400, message)
        raise


@route("POST", r"/api/admin/users", role="admin")
def admin_add_user(ctx):
    username, name, password = need(ctx.body, "username", "Username"), need(ctx.body, "name", "Name"), str(ctx.body.get("password", ""))
    role = ctx.body.get("role", "teacher")
    if role not in ("teacher", "admin"):
        raise ApiError(400, "Role must be teacher or admin.")
    if not re.fullmatch(r"[A-Za-z0-9._-]{3,40}", username):
        raise ApiError(400, "Usernames use letters, digits, dot, dash or underscore (3 to 40 characters).")
    if len(password) < 8:
        raise ApiError(400, "Use at least 8 characters for the password.")
    uid = _unique(lambda: db.create_user(ctx.conn, username, name, password, role), "That username is taken.")
    ctx.conn.execute("UPDATE users SET email = ? WHERE id = ?", (clean_email(ctx.body.get("email")), uid))
    return {"id": uid}


def clean_email(value):
    value = str(value or "").strip()
    if value and not re.fullmatch(r"[^@\s<>,;]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}", value):
        raise ApiError(400, "That e-mail address does not look right.")
    return value


@route("PUT", r"/api/admin/users/(\d+)", role="admin")
def admin_edit_user(ctx, uid):
    """The e-mail address reminders fall back to when web push does not reach the person."""
    if not ctx.conn.execute("SELECT 1 FROM users WHERE id = ?", (int(uid),)).fetchone():
        raise ApiError(404, "User not found.")
    ctx.conn.execute("UPDATE users SET email = ? WHERE id = ?", (clean_email(ctx.body.get("email")), int(uid)))
    return {"ok": True}


@route("POST", r"/api/admin/users/(\d+)/password", role="admin")
def admin_reset_password(ctx, uid):
    password = str(ctx.body.get("password", ""))
    if len(password) < 8:
        raise ApiError(400, "Use at least 8 characters for the password.")
    salt, digest = db.hash_password(password)
    ctx.conn.execute("UPDATE users SET pw_salt = ?, pw_hash = ? WHERE id = ?", (salt, digest, int(uid)))
    ctx.conn.execute("DELETE FROM sessions WHERE user_id = ?", (int(uid),))
    devices.revoke_user(ctx.conn, int(uid))
    return {"ok": True}


@route("DELETE", r"/api/admin/users/(\d+)", role="admin")
def admin_delete_user(ctx, uid):
    uid = int(uid)
    if uid == ctx.user["id"]:
        raise ApiError(400, "You cannot delete your own account.")
    if ctx.conn.execute("SELECT 1 FROM workspaces WHERE teacher_id = ?", (uid,)).fetchone():
        raise ApiError(400, "This teacher still owns workspaces. Remove or reassign them first.")
    ctx.conn.execute("DELETE FROM users WHERE id = ?", (uid,))
    return {"ok": True}


@route("POST", r"/api/admin/batches", role="admin")
def admin_add_batch(ctx):
    name = need(ctx.body, "name", "Batch name")
    return {"id": _unique(lambda: ctx.conn.execute("INSERT INTO batches (name) VALUES (?)", (name,)).lastrowid,
                          "That batch already exists.")}


@route("DELETE", r"/api/admin/batches/(\d+)", role="admin")
def admin_delete_batch(ctx, bid):
    if ctx.conn.execute("SELECT 1 FROM workspaces WHERE batch_id = ?", (int(bid),)).fetchone():
        raise ApiError(400, "This batch still has workspaces.")
    if ctx.conn.execute("SELECT 1 FROM exams WHERE batch_id = ?", (int(bid),)).fetchone():
        raise ApiError(400, "This batch has exams. Delete them first.")
    ctx.conn.execute("DELETE FROM batches WHERE id = ?", (int(bid),))
    return {"ok": True}


@route("POST", r"/api/admin/subjects", role="admin")
def admin_add_subject(ctx):
    """Subjects come from the syllabus of the institute's exams; they are created automatically."""
    raise ApiError(400, "Subjects come from your institute's exams (" + ", ".join(ctx.institute["licence"]["exams"]) +
                   ") and are added automatically. Ask the platform owner to add an exam for another subject.")


@route("POST", r"/api/admin/topics", role="admin")
def admin_add_topics(ctx):
    """Custom topics of the institute (one per line). The master syllabus topics cannot be added, renamed or removed."""
    sid = int(need(ctx.body, "subject_id", "Subject"))
    if not ctx.conn.execute("SELECT 1 FROM subjects WHERE id = ?", (sid,)).fetchone():
        raise ApiError(404, "Subject not found.")
    chapter = str(ctx.body.get("chapter") or "").strip()[:80]
    names = [n.strip()[:120] for n in str(need(ctx.body, "name", "Topic name")).split("\n") if n.strip()]
    added, clashes = 0, []
    for n in names:
        if ctx.conn.execute("SELECT 1 FROM topics WHERE subject_id = ? AND name = ?", (sid, n)).fetchone():
            clashes.append(n)
            continue
        ctx.conn.execute("INSERT INTO topics (subject_id, name, kind, chapter, pos) VALUES (?, ?, 'custom', ?, 100000)", (sid, n, chapter))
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
    name = need(ctx.body, "name", "Topic name")[:120]
    _unique(lambda: ctx.conn.execute("UPDATE topics SET name = ?, chapter = ? WHERE id = ?",
                                     (name, str(ctx.body.get("chapter") or "").strip()[:80], tid)), "A topic with that name exists.")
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
    t, s, b = (int(need(ctx.body, k, k)) for k in ("teacher_id", "subject_id", "batch_id"))
    row = ctx.conn.execute("SELECT role FROM users WHERE id = ?", (t,)).fetchone()
    if not row or row["role"] != "teacher":
        raise ApiError(400, "Choose a teacher account.")
    return {"id": _unique(lambda: ctx.conn.execute(
        "INSERT INTO workspaces (teacher_id, subject_id, batch_id) VALUES (?, ?, ?)", (t, s, b)).lastrowid,
        "That subject already has a teacher for this batch.")}


@route("DELETE", r"/api/admin/workspaces/(\d+)", role="admin")
def admin_delete_workspace(ctx, wid):
    wid = int(wid)
    if ctx.conn.execute("SELECT 1 FROM questions WHERE workspace_id = ?", (wid,)).fetchone() or \
            ctx.conn.execute("SELECT 1 FROM papers WHERE workspace_id = ?", (wid,)).fetchone():
        raise ApiError(400, "This workspace has questions or papers, so it cannot be removed.")
    if ctx.conn.execute("SELECT 1 FROM exam_sections WHERE workspace_id = ?", (wid,)).fetchone():
        raise ApiError(400, "This workspace is a section of an exam. Remove it from the exam first.")
    ctx.conn.execute("DELETE FROM workspaces WHERE id = ?", (wid,))
    return {"ok": True}


@route("POST", r"/api/admin/templates", role="admin")
def admin_add_template(ctx):
    need_custom_patterns(ctx)
    name, spec = need(ctx.body, "name", "Format name"), validate_spec(ctx.body.get("spec"))
    return {"id": _unique(lambda: ctx.conn.execute("INSERT INTO templates (name, spec) VALUES (?, ?)",
                                                  (name, json.dumps(spec))).lastrowid, "A format with that name exists.")}


@route("PUT", r"/api/admin/templates/(\d+)", role="admin")
def admin_edit_template(ctx, tid):
    need_custom_patterns(ctx)
    if pattern_row(ctx, tid)[1].get("builtin"):
        raise ApiError(400, "Exam patterns are built in and kept up to date for you, so they cannot be changed. "
                            "Make your own pattern instead.")
    name, spec = need(ctx.body, "name", "Format name"), validate_spec(ctx.body.get("spec"))
    _unique(lambda: ctx.conn.execute("UPDATE templates SET name = ?, spec = ? WHERE id = ?", (name, json.dumps(spec), int(tid))),
            "A format with that name exists.")
    return {"ok": True}


@route("DELETE", r"/api/admin/templates/(\d+)", role="admin")
def admin_delete_template(ctx, tid):
    need_custom_patterns(ctx)
    if pattern_row(ctx, tid)[1].get("builtin"):
        raise ApiError(400, "Exam patterns are built in, so they cannot be deleted.")
    if ctx.conn.execute("SELECT 1 FROM exams WHERE template_id = ?", (int(tid),)).fetchone():
        raise ApiError(400, "An exam uses this format. Delete or change that exam first.")
    ctx.conn.execute("DELETE FROM templates WHERE id = ?", (int(tid),))
    return {"ok": True}


# ----------------------------------------------------------------------------------------------
# Teacher routes: question bank
# ----------------------------------------------------------------------------------------------

@route("GET", r"/api/ws/(\d+)/questions", role="teacher")
def ws_questions(ctx, ws):
    ws = own_workspace(ctx, ws)
    q = ctx.query
    where, args = ["q.workspace_id = ?"], [ws]
    for key, col in (("topic", "q.topic_id"), ("status", "q.status"), ("difficulty", "q.difficulty"), ("source", "q.source")):
        if q.get(key, [""])[0]:
            where.append(f"{col} = ?")
            args.append(q[key][0])
    kind = q.get("qtype", [""])[0]
    if kind == "comprehension":  # paragraph questions are listed under their own filter
        where.append("q.passage_id IS NOT NULL")
    elif kind:
        where.append("q.qtype = ? AND q.passage_id IS NULL")
        args.append(kind)
    if q.get("q", [""])[0]:
        where.append("q.text_key LIKE ?")
        args.append("%" + engine.text_key(q["q"][0]) + "%")
    limit = max(1, min(int(q.get("limit", ["50"])[0]), 200))
    offset = max(0, int(q.get("offset", ["0"])[0]))
    base = (" FROM questions q JOIN topics t ON t.id = q.topic_id LEFT JOIN passages p ON p.id = q.passage_id WHERE "
            + " AND ".join(where))
    total = ctx.conn.execute("SELECT COUNT(*)" + base, args).fetchone()[0]
    rows = ctx.conn.execute("SELECT q.*, t.name AS topic, t.kind AS topic_kind, p.text AS passage_text, p.figure_id AS passage_figure_id" + base + " ORDER BY CASE WHEN q.passage_id IS NULL THEN q.id ELSE (SELECT MAX(m.id) FROM questions m WHERE m.passage_id = q.passage_id) END DESC,"
                            " q.passage_pos ASC, q.id DESC LIMIT ? OFFSET ?",
                            args + [limit, offset]).fetchall()
    return {"total": total, "questions": [question_json(r) for r in rows]}


@route("POST", r"/api/ws/(\d+)/questions", role="teacher", usage="questions_added")
def ws_add_question(ctx, ws):
    ws = own_workspace(ctx, ws)
    return {"id": engine.add_question(ctx.conn, ws, ctx.body)}


@route("PUT", r"/api/ws/(\d+)/questions/(\d+)", role="teacher")
def ws_edit_question(ctx, ws, qid):
    ws = own_workspace(ctx, ws)
    engine.update_question(ctx.conn, ws, int(qid), ctx.body)
    return {"ok": True}


@route("DELETE", r"/api/ws/(\d+)/questions/(\d+)", role="teacher")
def ws_delete_question(ctx, ws, qid):
    ws = own_workspace(ctx, ws)
    engine.delete_question(ctx.conn, ws, int(qid))
    return {"ok": True}


@route("POST", r"/api/ws/(\d+)/passages", role="teacher")
def ws_add_passage(ctx, ws):
    ws = own_workspace(ctx, ws)
    return {"passage_id": engine.create_passage(ctx.conn, ws, ctx.body)}


@route("PUT", r"/api/ws/(\d+)/passages/(\d+)", role="teacher")
def ws_edit_passage(ctx, ws, pid):
    ws = own_workspace(ctx, ws)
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
    return engine.import_csv(ctx.conn, ws, str(ctx.body.get("csv", "")),
                             "pyq" if ctx.body.get("source") == "pyq" else "new", str(ctx.body.get("source_ref") or "")[:200])


@route("GET", r"/api/ws/(\d+)/paper-counts", role="teacher")
def ws_paper_counts(ctx, ws):
    """What Make a paper needs and nothing more: counts per topic, type, state and level, own bank and library."""
    ws = own_workspace(ctx, ws)
    return {"topics": engine.bank_stats(ctx.conn, ws), "library": library_stats(ctx, ws)}


@route("GET", r"/api/ws/(\d+)/stats", role="teacher")
def ws_stats(ctx, ws):
    ws = own_workspace(ctx, ws)
    untagged = ctx.conn.execute(
        "SELECT COUNT(*) FROM questions WHERE workspace_id = ? AND difficulty_auto = 0", (ws,)).fetchone()[0]
    return {"topics": engine.bank_stats(ctx.conn, ws), "counts": workspace_counts(ctx.conn, ws),
            "untagged": untagged, "ai": {"enabled": ai.enabled(), "model": ai.model_name()},
            "library": library_stats(ctx, ws)}


def library_stats(ctx, ws):
    """What the PYQ library offers this workspace, per topic id: {available, total, topics: {id: types}}."""
    m = library.mask(exams(ctx))
    if not m or not library.attached(ctx.conn) or ctx.institute["licence"]["state"] != "active":
        return {"available": False, "total": 0, "topics": {}}
    by_key = library.stats(ctx.conn, ws, m)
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
    ws = own_workspace(ctx, ws)
    m = library.mask(exams(ctx))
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
    res = library.browse(ctx.conn, ws, m, set(keys), topic_key, q("qtype") or None, q("status") or None, q("q") or None, limit, offset)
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
    if ctx.user["role"] == "teacher":
        allowed = (row["exam_mask"] & library.mask(exams(ctx))) or \
            ctx.conn.execute("SELECT 1 FROM paper_items i JOIN papers p ON p.id = i.paper_id JOIN workspaces w ON w.id = p.workspace_id "
                             f"WHERE w.teacher_id = ? AND {member}", (ctx.user["id"], int(num))).fetchone()
    else:
        allowed = ctx.conn.execute("SELECT 1 FROM paper_items i JOIN papers p ON p.id = i.paper_id "
                                   f"WHERE p.status = 'final' AND {member}", (int(num),)).fetchone()
    if not allowed:
        raise ApiError(404, "Figure not found.")
    mime = "image/jpeg" if path.endswith(".jpg") else "image/png" if path.endswith(".png") else "image/webp"
    with open(path, "rb") as fh:
        return Raw(mime, fh.read(), "private, max-age=86400, immutable")


@route("POST", r"/api/ws/(\d+)/questions/topic", role="teacher")
def ws_set_topic(ctx, ws):
    """Put questions into a topic (from the Unsorted list or anywhere). Paragraphs move whole."""
    ws = own_workspace(ctx, ws)
    ids = ctx.body.get("ids") or []
    if not isinstance(ids, list) or not 1 <= len(ids) <= 200:
        raise ApiError(400, "Choose between 1 and 200 questions.")
    return {"moved": engine.set_topic(ctx.conn, ws, ids, ctx.body.get("topic_id"))}


@route("GET", r"/api/ws/(\d+)/topic-suggestions", role="teacher")
def ws_topic_suggestions(ctx, ws):
    ws = own_workspace(ctx, ws)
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
    """The teacher's own questions as a zip (JSON, CSV and figures). Allowed while the licence is read-only."""
    ws = own_workspace(ctx, ws)
    row = ctx.conn.execute("SELECT s.name AS subject, b.name AS batch FROM workspaces w JOIN subjects s ON s.id = w.subject_id "
                           "JOIN batches b ON b.id = w.batch_id WHERE w.id = ?", (ws,)).fetchone()
    name = re.sub(r"[^A-Za-z0-9]+", "_", f"questions_{row['subject']}_{row['batch']}").strip("_") + ".zip"
    return Raw("application/zip", exporter.workspace_zip(ctx.conn, ws), disposition=f'attachment; filename="{name}"')


@route("POST", r"/api/ws/(\d+)/solution-draft", role="teacher", usage="ai_drafts")
def ws_solution_draft(ctx, ws):
    """Only when the teacher asks: Gemini drafts a solution from the question's text. It is returned, not saved, and
    always marked unverified; the form keeps that mark until the teacher ticks that they checked it."""
    ws = own_workspace(ctx, ws)
    b = ctx.body
    if not str(b.get("text") or "").strip():
        raise ApiError(400, "Write the question first.")
    if not ai.enabled():
        raise ApiError(400, engine.NO_KEY_HINT)
    subject = ctx.conn.execute("SELECT s.name FROM workspaces w JOIN subjects s ON s.id = w.subject_id WHERE w.id = ?", (ws,)).fetchone()[0]
    question = {"qtype": b.get("qtype"), "text": b.get("text"), "options": b.get("options") if isinstance(b.get("options"), list) else [],
                "left": b.get("left") if isinstance(b.get("left"), list) else [],
                "right": b.get("right") if isinstance(b.get("right"), list) else [], "answer": b.get("answer")}
    try:
        draft = ai.draft_solution(subject, question)
    except ai.AiError as exc:
        raise ApiError(502, f"Gemini could not draft a solution: {exc}")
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
    ws = own_workspace(ctx, ws)
    b = ctx.body
    counts = b.get("counts") if isinstance(b.get("counts"), dict) else {}
    try:
        pid = engine.generate_paper(ctx.conn, ws, int(b.get("template_id") or 0), b.get("topic_ids") or [],
                                    counts, str(b.get("title") or ""), b.get("seed"),
                                    priorities=b.get("priorities"), levels=b.get("levels"),
                                    library_exams=exams(ctx) if b.get("library") else None,
                                    exam_section_id=b.get("exam_section_id") or None,
                                    layout=b.get("layout"), allowed=lambda spec: patterns.visible(spec, exams(ctx), custom_patterns(ctx)))
    except (TypeError, ValueError):
        raise ApiError(400, "Check the counts and the seed: they must be whole numbers.")
    return {"paper_id": pid}


@route("GET", r"/api/ws/(\d+)/papers", role="any")
def ws_papers(ctx, ws):
    if ctx.user["role"] == "teacher":
        ws = own_workspace(ctx, ws)
        where = ""
    else:
        ws, where = int(ws), " AND p.status = 'final'"
    rows = ctx.conn.execute(
        "SELECT p.id, p.title, p.status, p.created_at, p.finalized_at, "
        "(SELECT COUNT(*) FROM paper_items i WHERE i.paper_id = p.id) AS questions, "
        "(SELECT COUNT(*) FROM paper_replacements r WHERE r.paper_id = p.id) AS replacements "
        "FROM papers p WHERE p.workspace_id = ?" + where + " ORDER BY p.id DESC", (ws,)).fetchall()
    return {"papers": [dict(r) for r in rows]}


@route("GET", r"/api/papers/(\d+)")
def paper_get(ctx, pid):
    return paper_for(ctx, pid)


@route("POST", r"/api/papers/(\d+)/replace", role="teacher")
def paper_replace(ctx, pid):
    paper_for(ctx, pid, write=True)
    return engine.replace_item(ctx.conn, int(pid), int(need(ctx.body, "item_id", "item_id")), library_exams=exams(ctx))


@route("POST", r"/api/papers/(\d+)/finalize", role="teacher", usage="papers_finalized")
def paper_finalize(ctx, pid):
    paper_for(ctx, pid, write=True)
    engine.finalize_paper(ctx.conn, int(pid))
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
    """An upload is reachable only by the teacher who owns its workspace."""
    row = ctx.conn.execute(
        "SELECT b.id FROM import_batches b JOIN workspaces w ON w.id = b.workspace_id "
        "WHERE b.id = ? AND w.teacher_id = ?", (int(batch_id), ctx.user["id"])).fetchone()
    if not row:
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
    return {"batch_id": imports.new_batch(ctx.conn, ws, b.get("kind"), b.get("name"), b.get("source"), b.get("source_ref"),
                                          use_ai=bool(b.get("use_ai")))}


@route("POST", r"/api/imports/(\d+)/file", role="teacher", raw=True)
def import_file(ctx, bid):
    bid = batch_for(ctx, bid)
    data = ctx.raw
    if not data:
        raise ApiError(400, "The file is empty.")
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


@route("POST", r"/api/imports/(\d+)/save", role="teacher")
def import_save(ctx, bid):
    items, groups = ctx.body.get("items") or [], ctx.body.get("groups") or []
    if not isinstance(items, list) or not isinstance(groups, list) or len(items) + len(groups) > 200 or not (items or groups):
        raise ApiError(400, "Send between 1 and 200 questions to save.")
    return {"results": imports.save_items(ctx.conn, batch_for(ctx, bid), items, groups)}


@route("POST", r"/api/imports/(\d+)/skip", role="teacher")
def import_skip(ctx, bid):
    return imports.skip_items(ctx.conn, batch_for(ctx, bid), ctx.body.get("ids") or [])


@route("DELETE", r"/api/imports/(\d+)", role="teacher")
def import_discard(ctx, bid):
    imports.discard_batch(ctx.conn, batch_for(ctx, bid))
    return {"ok": True}


# ----------------------------------------------------------------------------------------------
# Figures: pictures attached to questions
# ----------------------------------------------------------------------------------------------

@route("POST", r"/api/ws/(\d+)/figures", role="teacher", raw=True)
def ws_add_figure(ctx, ws):
    ws = own_workspace(ctx, ws)
    return {"figure_id": figures.store_figure(ctx.conn, ws, ctx.raw)}


@route("GET", r"/api/figures/(\d+)")
def figure_get(ctx, fid):
    found = figures.figure_file(ctx.conn, int(fid))
    if not found:
        raise ApiError(404, "Figure not found.")
    path, mime, ws_id = found
    if ctx.user["role"] == "teacher":
        allowed = ctx.conn.execute("SELECT 1 FROM workspaces WHERE id = ? AND teacher_id = ?", (ws_id, ctx.user["id"])).fetchone()
    else:  # admins see only figures on finalized papers
        allowed = ctx.conn.execute(
            "SELECT 1 FROM paper_items i JOIN papers p ON p.id = i.paper_id JOIN questions q ON q.id = i.question_id "
            "WHERE (q.figure_id = ? OR q.solution_figure_id = ?) AND p.status = 'final'", (int(fid), int(fid))).fetchone()
    if not allowed:
        raise ApiError(404, "Figure not found.")
    with open(path, "rb") as fh:
        return Raw(mime, fh.read(), "private, max-age=86400, immutable")  # a figure never changes once stored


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
# institute file is to create it or to reset its admin's password. They never read questions or papers.
# ----------------------------------------------------------------------------------------------

OWNER_SLUG = r"([a-z0-9-]{1,40})"


def owner_institute(ctx, slug):
    inst = control.institute(ctx.conn, slug)
    if not inst:
        raise ApiError(404, "No such institute.")
    return inst


def owner_institute_json(inst):
    return {"slug": inst["slug"], "name": inst["name"], "contact": inst["contact"], "created_at": inst["created_at"],
            "licence": inst["licence"], "settings": inst["settings"], "usage": inst.get("usage", {})}


@route("GET", r"/api/owner/me", role=None)
def owner_me(ctx):
    u = ctx.user
    return {"owner": {k: u[k] for k in ("id", "username", "name")} if u else None,
            "exams": [{"code": c, "name": control.EXAM_NAMES[c]} for c in control.EXAMS],
            "access": [{"code": k, "name": v["name"], "exams": v["exams"], "note": v["note"]} for k, v in control.ACCESS.items()]}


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
                          access=b.get("access") or "full")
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
SHELL_FILES = ("index.html", "app.js", "common.js", "style.css", "icon.svg", "mosaic.svg", "manifest.webmanifest",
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
        self.ip = ratelimit.client_ip(self.peer, self.forwarded)
        try:
            if parsed.path.startswith("/api/"):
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
        if session and (from_host is None or from_host == session[0]):
            slug, token = session
        elif device and rt.fn is not api_login:
            slug = device[0]
        elif rt.fn is api_login:
            slug = from_host or tenancy.clean_slug(body.get("institute"))
        elif from_host:
            slug = from_host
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
                return self.send_json({"user": None, "institute": institute_json(inst), "licence": licence_json(inst),
                                       "locked": locked_message(inst), "host_institute": inst["from_host"]})
            if rt.fn is api_logout:
                return self.send_json({"ok": True}, 200, ("clear", None), device_cookie=("clear", None))
            raise ApiError(402, locked_message(inst), code="locked")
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
                if rt.role in ("admin", "teacher") and user["role"] != rt.role:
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
        self.send_result(result, ctx.cookie, device_cookie=ctx.device_cookie)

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
        if is_raw:
            # A file upload. The custom header cannot be sent by another website's form, so it
            # protects this route the way the JSON content type protects the others.
            if self.headers.get("X-Qrafted") != "1":
                raise ApiError(403, "Upload requests must come from the Qrafted screens.")
            if length > RAW_MAX:
                raise ApiError(413, "That file is too large (the limit is %d MB)." % (RAW_MAX // 1048576))
            return body, self.rfile.read(length) if length else b""
        if length > MAX_BODY:
            raise ApiError(413, "That request is too large.")
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            raise ApiError(415, "Send JSON.")
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            raise ApiError(400, "The request body is not valid JSON.")
        if not isinstance(body, dict):
            raise ApiError(400, "The request body must be a JSON object.")
        return body, raw_body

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

    def serve_static(self, path):
        if path in ("/", ""):
            path = "/index.html"
        elif path == "/print":
            path = "/print.html"
        elif path == "/owner":
            path = "/owner.html"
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

@route("GET", r"/api/admin/exams", role="admin")
def admin_exams(ctx):
    return {"exams": exam_schedule.list_exams(ctx.conn)}


@route("POST", r"/api/admin/exams", role="admin")
def admin_add_exam(ctx):
    b = ctx.body
    try:
        batch, tpl = int(b.get("batch_id") or 0), int(b.get("template_id") or 0)
    except (TypeError, ValueError):
        raise ApiError(400, "Choose a batch and a paper format.")
    ids = b.get("workspace_ids") if isinstance(b.get("workspace_ids"), list) else []
    _, spec = pattern_row(ctx, tpl) if tpl else (None, {})
    if tpl and not patterns.visible(spec, exams(ctx), custom_patterns(ctx)):
        raise ApiError(400, "That format is not part of your institute's package.")
    return {"id": exam_schedule.create_exam(ctx.conn, b.get("name"), b.get("exam_date"), batch, tpl, ids,
                                            duration=b.get("duration", ""), layout=b.get("layout"))}


@route("GET", r"/api/admin/exams/(\d+)", role="admin")
def admin_exam(ctx, eid):
    return exam_schedule.exam_json(ctx.conn, exam_schedule.exam_row(ctx.conn, int(eid)))


@route("PUT", r"/api/admin/exams/(\d+)", role="admin")
def admin_edit_exam(ctx, eid):
    b = ctx.body
    ids = b.get("workspace_ids") if isinstance(b.get("workspace_ids"), list) else None
    exam_schedule.update_exam(ctx.conn, int(eid), b.get("name"), b.get("exam_date"), ids, b.get("duration"))
    return {"ok": True}


@route("DELETE", r"/api/admin/exams/(\d+)", role="admin")
def admin_delete_exam(ctx, eid):
    exam_schedule.delete_exam(ctx.conn, int(eid))
    return {"ok": True}


@route("POST", r"/api/admin/exams/(\d+)/order", role="admin")
def admin_exam_order(ctx, eid):
    ids = ctx.body.get("section_ids")
    exam_schedule.reorder(ctx.conn, int(eid), ids if isinstance(ids, list) else [])
    return {"ok": True}


@route("POST", r"/api/admin/exams/(\d+)/sections/(\d+)/return", role="admin")
def admin_exam_return(ctx, eid, sid):
    exam_schedule.return_section(ctx.conn, int(eid), int(sid), ctx.body.get("reason") or "")
    return {"ok": True}


@route("GET", r"/api/admin/exams/(\d+)/paper", role="admin")
def admin_exam_paper(ctx, eid):
    """The full paper, from the finalized section papers only (admins never see the banks)."""
    try:
        return exam_schedule.assembled(ctx.conn, int(eid), library_visible=library_lent(ctx))
    except exam_schedule.ExamError as exc:
        raise ApiError(409, str(exc))


@route("GET", r"/api/my/exams", role="teacher")
def my_exams(ctx):
    return {"sections": exam_schedule.teacher_exams(ctx.conn, ctx.user["id"])}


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


@route("PUT", r"/api/admin/print/template", role="admin")
def admin_print_template(ctx):
    return printing.save(ctx.conn, ctx.body, institute_name(ctx))


@route("POST", r"/api/admin/print/logo", role="admin", raw=True)
def admin_print_logo(ctx):
    printing.set_logo(ctx.conn, ctx.raw)
    return printing.load(ctx.conn, institute_name(ctx))


@route("DELETE", r"/api/admin/print/logo", role="admin")
def admin_print_logo_remove(ctx):
    printing.remove_logo(ctx.conn)
    return printing.load(ctx.conn, institute_name(ctx))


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


def main():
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
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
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
