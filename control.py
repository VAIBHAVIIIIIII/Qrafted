"""The platform's control database (data/control.db).

It holds only what the platform owner needs: institutes, their licences and exam entitlements, the owner's
own accounts and sessions, and usage counters. No question, paper or institute user is ever stored here.

Licence rules (all dates are Asia/Kolkata calendar days; `valid_until` is the last fully paid day):

    active      today <= valid_until + grace_full_days
    read_only   the next `read_only_days` days (default 7): view and export only
    locked      after that, or whenever the owner suspends the licence. Sign-in shows a renewal message.
                The data is kept until `delete_after` = end of read-only + `retention_days` (default 90).

A renewal banner shows from 30 days before `valid_until` until the licence is locked.

Tiers and features: what an institute may do besides its exams. Each feature can be on or off per institute:
    questions   add, edit and upload its own questions (PDF, Word, photo, CSV) into its banks
    papers      make papers and scheduled tests from its banks and the PYQ library
    cbt         online tests: students, test settings, students sitting the test, their own score
    analysis    the results panel, each student's analysis, rank lists, marks over time and paper-test marks
A tier (Starter, Standard, Pro) is a preset of features. The owner picks a tier and can then turn single features on
or off; the licence keeps the features themselves (`features`, a JSON list) and the tier it started from (`tier`,
'custom' once the features differ from every preset). Institutes from before tiers keep every feature (Pro).

Monthly test cap: `paper_cap` is how many finished tests each exam may have in a calendar month (IST). A test counts
once, when its first paper is finalized: the papers of one scheduled test (one per subject) count as one, a paper made
without a test counts alone. NULL means no limit. New institutes start at DEFAULT_PAPER_CAP; the owner sets it per
institute.
"""
import json
import os
import secrets
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone

import db
import tenancy

EXAMS = ("JEE_MAIN", "JEE_ADV", "MHT_CET", "NEET", "HSC", "CBSE")
EXAM_NAMES = {"JEE_MAIN": "JEE Main", "JEE_ADV": "JEE Advanced", "MHT_CET": "MHT CET", "NEET": "NEET",
              "HSC": "HSC Board (Maharashtra)", "CBSE": "CBSE Board"}
# What an institute buys. Each package fixes its exams; only Full access lets the admin make custom paper patterns.
ACCESS = {
    "full": {"name": "Full access", "exams": None, "custom_patterns": True,
             "note": "Every exam you tick, plus custom paper patterns."},
    "jee": {"name": "JEE (Main + Advanced)", "exams": ["JEE_ADV", "JEE_MAIN"], "custom_patterns": False,
            "note": "JEE Main and JEE Advanced patterns only."},
    "mht_cet": {"name": "MHT CET", "exams": ["MHT_CET"], "custom_patterns": False,
                "note": "The MHT CET (standard) pattern only."},
    "neet": {"name": "NEET", "exams": ["NEET"], "custom_patterns": False,
             "note": "The NEET pattern only."},
}
IST = timezone(timedelta(hours=5, minutes=30))  # India has no daylight saving, so a fixed offset is exact
RENEWAL_NOTICE_DAYS = 30
DEFAULT_READ_ONLY_DAYS = 7
DEFAULT_RETENTION_DAYS = int(os.environ.get("QRAFTED_RETENTION_DAYS") or 90)
OWNER_SESSION_TTL = 12 * 3600
FEATURES = ("questions", "papers", "cbt", "analysis")
FEATURE_NAMES = {"questions": "Add questions", "papers": "Make papers", "cbt": "Online tests (CBT)",
                 "analysis": "Results and analysis"}
FEATURE_NOTES = {"questions": "Their own question banks: add, edit and upload past papers and notes.",
                 "papers": "Generate papers and schedule tests from their banks and the PYQ library.",
                 "cbt": "Students sign in and sit tests online; each sees their own score.",
                 "analysis": "Results panel, each student's analysis, rank lists, marks over time and paper-test marks."}
TIERS = {
    "starter": {"name": "Starter", "features": ["papers"],
                "note": "Papers from the PYQ library for their licensed exams."},
    "standard": {"name": "Standard", "features": ["questions", "papers"],
                 "note": "Adds their own question banks and uploads."},
    "pro": {"name": "Pro", "features": ["questions", "papers", "cbt", "analysis"],
            "note": "Adds online tests and results analysis."},
}
DEFAULT_TIER = "pro"
DEFAULT_PAPER_CAP = 20  # finished tests per exam per month for a new institute (the pricing plan's allowance)
CAP_WARN_LEFT = 3  # the banner shows once this many or fewer are left

SCHEMA = """
CREATE TABLE IF NOT EXISTS institutes (
    id INTEGER PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    contact TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT (strftime('%s', 'now')),
    -- 'institute', or 'library' for the owner's PYQ desk (pyqdesk.py): never listed, licensed or handed over
    kind TEXT NOT NULL DEFAULT 'institute'
);
CREATE TABLE IF NOT EXISTS licences (
    institute_id INTEGER PRIMARY KEY REFERENCES institutes(id) ON DELETE CASCADE,
    plan TEXT NOT NULL DEFAULT 'yearly',
    access TEXT NOT NULL DEFAULT 'full',
    valid_until TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended')),
    grace_full_days INTEGER NOT NULL DEFAULT 0,
    read_only_days INTEGER NOT NULL DEFAULT 7,
    retention_days INTEGER NOT NULL DEFAULT 90,
    tier TEXT NOT NULL DEFAULT 'pro',
    features TEXT NOT NULL DEFAULT '["questions", "papers", "cbt", "analysis"]',
    updated_at REAL NOT NULL DEFAULT (strftime('%s', 'now'))
);
CREATE TABLE IF NOT EXISTS entitlements (
    institute_id INTEGER NOT NULL REFERENCES institutes(id) ON DELETE CASCADE,
    exam TEXT NOT NULL,
    PRIMARY KEY (institute_id, exam)
);
-- Every licence change, with who made it. Payments will add rows here too.
CREATE TABLE IF NOT EXISTS licence_log (
    id INTEGER PRIMARY KEY,
    institute_id INTEGER NOT NULL REFERENCES institutes(id) ON DELETE CASCADE,
    at REAL NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS owners (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name TEXT NOT NULL,
    pw_salt TEXT NOT NULL,
    pw_hash TEXT NOT NULL
);
-- One-time links that take the owner from the owner page into the PYQ desk (pyqdesk.py). token: SHA-256 hash.
CREATE TABLE IF NOT EXISTS owner_handoffs (
    token TEXT PRIMARY KEY,
    slug TEXT NOT NULL,
    owner_id INTEGER NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS owner_sessions (
    token TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES owners(id) ON DELETE CASCADE,
    created_at REAL NOT NULL
);
-- Counters per institute per day (IST), e.g. logins, papers_generated, questions_added, ai_calls.
CREATE TABLE IF NOT EXISTS usage (
    institute_id INTEGER NOT NULL REFERENCES institutes(id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    metric TEXT NOT NULL,
    n INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (institute_id, day, metric)
);
-- Finished tests per institute, month (IST, YYYY-MM) and exam, for the monthly cap. unit: test:<exam id> for a
-- scheduled test (its subject papers count once), paper:<paper id> for a paper made without one.
CREATE TABLE IF NOT EXISTS test_counts (
    institute_id INTEGER NOT NULL REFERENCES institutes(id) ON DELETE CASCADE,
    month TEXT NOT NULL,
    exam TEXT NOT NULL,
    unit TEXT NOT NULL,
    at REAL NOT NULL,
    PRIMARY KEY (institute_id, month, unit)
);
"""


class ControlError(Exception):
    pass


def path():
    return os.path.join(tenancy.data_dir(), "control.db")


def connect():
    conn = db.connect(path())
    return conn


def init(conn):
    conn.executescript(SCHEMA)
    db.hash_session_tokens(conn, "owner_sessions")  # Dec 2026: kept as SHA-256 hashes
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'entitlements'").fetchone()[0]
    if "CHECK (exam IN" in sql:  # board exams joined: the list of exams is checked in code now
        conn.commit()
        conn.execute("ALTER TABLE entitlements RENAME TO entitlements_old")
        create = SCHEMA[SCHEMA.index("CREATE TABLE IF NOT EXISTS entitlements"):]
        conn.execute(create[:create.index(");") + 2])
        conn.execute("INSERT INTO entitlements SELECT * FROM entitlements_old")
        conn.execute("DROP TABLE entitlements_old")
    if "access" not in {r[1] for r in conn.execute("PRAGMA table_info(licences)")}:
        # licences from before packages keep everything they had: Full access
        conn.execute("ALTER TABLE licences ADD COLUMN access TEXT NOT NULL DEFAULT 'full'")
    if "paper_cap" not in {r[1] for r in conn.execute("PRAGMA table_info(licences)")}:
        # institutes from before the cap keep making papers without a limit until the owner sets one
        conn.execute("ALTER TABLE licences ADD COLUMN paper_cap INTEGER")
    if "kind" not in {r[1] for r in conn.execute("PRAGMA table_info(institutes)")}:
        conn.execute("ALTER TABLE institutes ADD COLUMN kind TEXT NOT NULL DEFAULT 'institute'")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(licences)")}
    if "tier" not in cols:  # institutes from before tiers keep every feature they had: Pro
        conn.execute("ALTER TABLE licences ADD COLUMN tier TEXT NOT NULL DEFAULT 'pro'")
    if "features" not in cols:
        conn.execute("ALTER TABLE licences ADD COLUMN features TEXT NOT NULL DEFAULT '%s'" % json.dumps(list(FEATURES)))
    conn.commit()


def clean_access(access):
    access = str(access or "full").strip().lower()
    if access not in ACCESS:
        raise ControlError("The package is one of: " + ", ".join(a["name"] for a in ACCESS.values()) + ".")
    return access


def clean_features(features):
    """A list of feature codes, in FEATURES order. Accepts a list or a comma-separated string; empty is allowed."""
    if features is None:
        return None
    if isinstance(features, str):
        features = [f for f in features.replace(" ", "").split(",") if f]
    if not isinstance(features, (list, tuple)):
        raise ControlError("Features are a list: " + ", ".join(FEATURES) + ".")
    wanted = {str(f).strip().lower() for f in features}
    bad = sorted(wanted - set(FEATURES))
    if bad:
        raise ControlError("Unknown feature: " + ", ".join(bad) + ". Use " + ", ".join(FEATURES) + ".")
    return [f for f in FEATURES if f in wanted]


def tier_of(features):
    """The tier whose preset is exactly these features, else 'custom'."""
    for key, tier in TIERS.items():
        if tier["features"] == list(features):
            return key
    return "custom"


def tier_and_features(tier=None, features=None):
    """(tier, features) from what the owner sent: features win when given; a tier alone uses its preset."""
    features = clean_features(features)
    if features is None:
        tier = str(tier or DEFAULT_TIER).strip().lower()
        if tier not in TIERS:
            raise ControlError("The tier is one of: " + ", ".join(t["name"] for t in TIERS.values()) + ".")
        features = list(TIERS[tier]["features"])
    return tier_of(features), features


def stored_features(value):
    """The features column as a list (a bad or missing value counts as every feature, as before tiers)."""
    try:
        got = json.loads(value) if isinstance(value, str) else value
        return [f for f in FEATURES if f in set(got or [])] if isinstance(got, list) else list(FEATURES)
    except (TypeError, ValueError):
        return list(FEATURES)


def exams_for(access, exams):
    """The exams a package gets: fixed for JEE, MHT CET and NEET, the ticked ones (or all) for Full access."""
    fixed = ACCESS[access]["exams"]
    if fixed:
        return list(fixed)
    if not exams:
        return list(EXAMS)
    return clean_exams(exams)


def today_ist():
    return datetime.now(IST).date()


def _date(value):
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise ControlError("Dates are written as YYYY-MM-DD.")


# ----------------------------------------------------------------------------------------------
# Licence state
# ----------------------------------------------------------------------------------------------

def licence_state(lic, today=None):
    """Work out what an institute may do today. `lic` is a licences row (or dict) plus `exams`."""
    today = today or today_ist()
    valid_until = _date(lic["valid_until"])
    full_end = valid_until + timedelta(days=int(lic["grace_full_days"] or 0))
    read_only_end = full_end + timedelta(days=int(lic["read_only_days"] if lic["read_only_days"] is not None else DEFAULT_READ_ONLY_DAYS))
    delete_after = read_only_end + timedelta(days=int(lic["retention_days"] if lic["retention_days"] is not None else DEFAULT_RETENTION_DAYS))
    if lic["status"] == "suspended":
        state = "locked"
    elif today <= full_end:
        state = "active"
    elif today <= read_only_end:
        state = "read_only"
    else:
        state = "locked"
    days_left = (valid_until - today).days
    access = lic["access"] if "access" in _keys(lic) and lic["access"] in ACCESS else "full"
    features = stored_features(lic["features"]) if "features" in _keys(lic) else list(FEATURES)
    tier = tier_of(features)
    return {
        "features": features,
        "tier": tier,
        "tier_name": TIERS[tier]["name"] if tier in TIERS else "Custom",
        "state": state,
        "plan": lic["plan"],
        "access": access,
        "access_name": ACCESS[access]["name"],
        "custom_patterns": ACCESS[access]["custom_patterns"],
        "exams": list(lic["exams"]) if "exams" in _keys(lic) else [],
        "valid_until": valid_until.isoformat(),
        "full_access_until": full_end.isoformat(),
        "read_only_until": read_only_end.isoformat(),
        "delete_after": delete_after.isoformat(),
        "days_left": days_left,
        "suspended": lic["status"] == "suspended",
        "renewal_banner": state != "locked" and days_left <= RENEWAL_NOTICE_DAYS,
    }


def _keys(row):
    return row.keys() if hasattr(row, "keys") else []


def institute(conn, slug, today=None):
    """{id, slug, name, licence: licence_state(...)} or None when there is no such institute."""
    if not tenancy.valid_slug(slug):
        return None
    row = conn.execute(
        "SELECT i.id, i.slug, i.name, i.contact, i.created_at, i.kind, l.plan, l.access, l.valid_until, l.status, l.grace_full_days, "
        "l.read_only_days, l.retention_days, l.paper_cap, l.tier, l.features FROM institutes i JOIN licences l ON l.institute_id = i.id WHERE i.slug = ?",
        (slug,)).fetchone()
    if not row:
        return None
    lic = dict(row)
    lic["exams"] = exams_of(conn, row["id"])
    return {"id": row["id"], "slug": row["slug"], "name": row["name"], "contact": row["contact"],
            "created_at": row["created_at"], "kind": row["kind"], "licence": licence_state(lic, today),
            "settings": dict({k: row[k] for k in ("plan", "access", "valid_until", "status", "grace_full_days", "read_only_days",
                                                  "retention_days", "paper_cap")}, features=stored_features(row["features"])),
            "tests_month": tests_month(conn, row["id"], row["paper_cap"], today)}


def exams_of(conn, institute_id):
    return [r[0] for r in conn.execute("SELECT exam FROM entitlements WHERE institute_id = ? ORDER BY exam", (institute_id,))]


def clean_exams(exams):
    if isinstance(exams, str):
        exams = [e for e in exams.replace(" ", "").split(",") if e]
    if not isinstance(exams, (list, tuple)):
        raise ControlError("Choose the exams the institute pays for.")
    out = sorted({str(e).strip().upper() for e in exams})
    bad = [e for e in out if e not in EXAMS]
    if bad:
        raise ControlError("Unknown exam code: " + ", ".join(bad) + ". Use " + ", ".join(EXAMS) + ".")
    if not out:
        raise ControlError("Choose at least one exam.")
    return out


def _log(conn, institute_id, actor, action, detail):
    conn.execute("INSERT INTO licence_log (institute_id, at, actor, action, detail) VALUES (?, ?, ?, ?, ?)",
                 (institute_id, time.time(), actor, action, json.dumps(detail, sort_keys=True)))


def add_institute(conn, slug, name, valid_until, exams, plan="yearly", actor="system", contact="", access="full",
                  paper_cap=DEFAULT_PAPER_CAP, tier=DEFAULT_TIER, features=None):
    """Record a new institute and its licence (the caller creates the database file)."""
    if not tenancy.valid_slug(slug):
        raise ControlError("Institute codes use 2 to 32 lower-case letters, digits or dashes, and some words are reserved.")
    name = str(name or "").strip()
    if not name:
        raise ControlError("Give the institute a name.")
    access = clean_access(access)
    exams = exams_for(access, exams)
    valid_until = _date(valid_until).isoformat()
    if conn.execute("SELECT 1 FROM institutes WHERE slug = ?", (slug,)).fetchone():
        raise ControlError("That institute code is taken.")
    iid = conn.execute("INSERT INTO institutes (slug, name, contact) VALUES (?, ?, ?)", (slug, name, str(contact or "")[:200])).lastrowid
    paper_cap = clean_cap(paper_cap)
    tier, features = tier_and_features(tier, features)
    conn.execute("INSERT INTO licences (institute_id, plan, access, valid_until, read_only_days, retention_days, paper_cap, "
                 "tier, features) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (iid, str(plan or "yearly")[:40], access, valid_until, DEFAULT_READ_ONLY_DAYS, DEFAULT_RETENTION_DAYS, paper_cap,
                  tier, json.dumps(features)))
    conn.executemany("INSERT INTO entitlements (institute_id, exam) VALUES (?, ?)", [(iid, e) for e in exams])
    _log(conn, iid, actor, "create", {"valid_until": valid_until, "exams": exams, "plan": plan, "access": access,
                                      "paper_cap": paper_cap, "tier": tier, "features": features})
    return iid


def _iid(conn, slug):
    row = conn.execute("SELECT id FROM institutes WHERE slug = ?", (slug,)).fetchone()
    if not row:
        raise ControlError("No such institute.")
    return row["id"]


def update_licence(conn, slug, changes, actor="system"):
    """Change any of plan, access, valid_until, status, grace_full_days, read_only_days, retention_days, paper_cap,
    tier, features, exams, name. A tier alone sets that tier's features; features (a list) set them one by one. paper_cap: a whole number of tests per exam a month, or empty / 0 for no limit.
    A JEE, MHT CET or NEET package always has that package's exams, whatever exams are sent."""
    iid = _iid(conn, slug)
    sets, args, done = [], [], {}
    current = conn.execute("SELECT access FROM licences WHERE institute_id = ?", (iid,)).fetchone()["access"]
    access = clean_access(changes["access"]) if changes.get("access") else current
    if access != current:
        sets.append("access = ?")
        args.append(access)
        done["access"] = access
    if ACCESS[access]["exams"] and (access != current or changes.get("exams") is not None):
        changes = dict(changes, exams=ACCESS[access]["exams"])
    for key in ("plan", "valid_until", "status", "grace_full_days", "read_only_days", "retention_days"):
        if key not in changes or changes[key] is None:
            continue
        value = changes[key]
        if key == "valid_until":
            value = _date(value).isoformat()
        elif key == "status":
            if value not in ("active", "suspended"):
                raise ControlError("Status is active or suspended.")
        elif key == "plan":
            value = str(value).strip()[:40] or "yearly"
        else:
            try:
                value = int(value)
            except (TypeError, ValueError):
                raise ControlError("Day counts are whole numbers.")
            if not 0 <= value <= 3650:
                raise ControlError("Day counts must be between 0 and 3650.")
        sets.append(f"{key} = ?")
        args.append(value)
        done[key] = value
    if "paper_cap" in changes:
        cap = clean_cap(changes["paper_cap"])
        old = conn.execute("SELECT paper_cap FROM licences WHERE institute_id = ?", (iid,)).fetchone()["paper_cap"]
        if cap != old:
            sets.append("paper_cap = ?")
            args.append(cap)
            done["paper_cap"] = cap
    if changes.get("tier") or changes.get("features") is not None:
        tier, features = tier_and_features(changes.get("tier"), changes.get("features"))
        old = stored_features(conn.execute("SELECT features FROM licences WHERE institute_id = ?", (iid,)).fetchone()[0])
        if features != old:
            sets += ["tier = ?", "features = ?"]
            args += [tier, json.dumps(features)]
            done.update(tier=tier, features=features)
    if sets:
        conn.execute(f"UPDATE licences SET {', '.join(sets)}, updated_at = ? WHERE institute_id = ?", args + [time.time(), iid])
    if changes.get("exams") is not None:
        exams = clean_exams(changes["exams"])
        conn.execute("DELETE FROM entitlements WHERE institute_id = ?", (iid,))
        conn.executemany("INSERT INTO entitlements (institute_id, exam) VALUES (?, ?)", [(iid, e) for e in exams])
        done["exams"] = exams
    if changes.get("name"):
        conn.execute("UPDATE institutes SET name = ? WHERE id = ?", (str(changes["name"]).strip()[:120], iid))
        done["name"] = str(changes["name"]).strip()[:120]
    if done:
        _log(conn, iid, actor, "update", done)
    return done


def extend(conn, slug, days, actor="system", today=None):
    """Add `days` of paid time. Counted from valid_until while the licence has not run out yet, otherwise from
    today, so a late renewal does not pay for the days the institute was without access."""
    iid = _iid(conn, slug)
    try:
        days = int(days)
    except (TypeError, ValueError):
        raise ControlError("Say how many days to add.")
    if not 1 <= days <= 3 * 366:
        raise ControlError("Extend by 1 day to 3 years at a time.")
    today = today or today_ist()
    current = _date(conn.execute("SELECT valid_until FROM licences WHERE institute_id = ?", (iid,)).fetchone()[0])
    start = max(current, today - timedelta(days=1))
    new = (start + timedelta(days=days)).isoformat()
    conn.execute("UPDATE licences SET valid_until = ?, status = 'active', updated_at = ? WHERE institute_id = ?",
                 (new, time.time(), iid))
    _log(conn, iid, actor, "extend", {"days": days, "from": current.isoformat(), "to": new})
    return new


def has_feature(inst, *features):
    """True when the institute (control.institute(...)) has at least one of these features."""
    have = set(((inst or {}).get("licence") or {}).get("features") or FEATURES)
    return bool(have & set(features))


def list_institutes(conn, today=None, usage_days=30):
    today = today or today_ist()
    since = (today - timedelta(days=usage_days - 1)).isoformat()
    out = []
    for r in conn.execute("SELECT slug FROM institutes WHERE kind = 'institute' ORDER BY name"):
        inst = institute(conn, r["slug"], today)
        inst["usage"] = {m: n for m, n in conn.execute(
            "SELECT metric, SUM(n) FROM usage WHERE institute_id = ? AND day >= ? GROUP BY metric", (inst["id"], since))}
        out.append(inst)
    return out


def licence_history(conn, slug, limit=20):
    iid = _iid(conn, slug)
    return [{"at": r["at"], "actor": r["actor"], "action": r["action"], "detail": json.loads(r["detail"] or "{}")}
            for r in conn.execute("SELECT * FROM licence_log WHERE institute_id = ? ORDER BY id DESC LIMIT ?", (iid, limit))]


# ----------------------------------------------------------------------------------------------
# Usage counters
# ----------------------------------------------------------------------------------------------

def bump(conn, slug, metric, n=1):
    row = conn.execute("SELECT id FROM institutes WHERE slug = ?", (slug,)).fetchone()
    if not row:
        return
    conn.execute("INSERT INTO usage (institute_id, day, metric, n) VALUES (?, ?, ?, ?) "
                 "ON CONFLICT (institute_id, day, metric) DO UPDATE SET n = n + excluded.n",
                 (row["id"], today_ist().isoformat(), metric, int(n)))


# ----------------------------------------------------------------------------------------------
# Monthly test cap
# ----------------------------------------------------------------------------------------------

def clean_cap(value):
    """A cap as stored: a whole number of 1 or more, or None for no limit (empty, None or 0)."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        value = int(value)
    except (TypeError, ValueError):
        raise ControlError("The test limit is a whole number, or empty for no limit.")
    if value < 0 or value > 100000:
        raise ControlError("The test limit must be between 0 and 100000 (0 or empty means no limit).")
    return value or None


def month_ist(today=None):
    return (today or today_ist()).isoformat()[:7]


def tests_month(conn, institute_id, cap, today=None):
    """This month's finished tests: {month, cap, exams: {exam: used}, near: [exams with CAP_WARN_LEFT or fewer left]}."""
    month = month_ist(today)
    used = {r[0]: r[1] for r in conn.execute(
        "SELECT exam, COUNT(*) FROM test_counts WHERE institute_id = ? AND month = ? GROUP BY exam", (institute_id, month))}
    near = sorted(e for e, n in used.items() if cap and cap - n <= CAP_WARN_LEFT)
    return {"month": month, "cap": cap, "exams": used, "near": near}


def check_test_cap(conn, slug, exam, unit, today=None):
    """Raise ControlError when finishing `unit` would go over the institute's cap for `exam` this month.
    A unit already counted this month (another subject paper of the same test) always goes through."""
    row = conn.execute("SELECT i.id, l.paper_cap FROM institutes i JOIN licences l ON l.institute_id = i.id WHERE i.slug = ?",
                       (slug,)).fetchone()
    if not row or not row["paper_cap"]:
        return
    month = month_ist(today)
    if conn.execute("SELECT 1 FROM test_counts WHERE institute_id = ? AND month = ? AND unit = ?",
                    (row["id"], month, unit)).fetchone():
        return
    used = conn.execute("SELECT COUNT(*) FROM test_counts WHERE institute_id = ? AND month = ? AND exam = ?",
                        (row["id"], month, exam)).fetchone()[0]
    if used >= row["paper_cap"]:
        name = EXAM_NAMES.get(exam, exam or "this exam")
        raise ControlError(f"This month's limit of {row['paper_cap']} finished tests for {name} is used up. "
                           "Your institute admin can ask Qrafted to raise it, or finalize this paper from the 1st of next month.")


def record_test(conn, slug, exam, unit, today=None):
    """Count `unit` as one finished test for `exam` this month (once)."""
    row = conn.execute("SELECT id FROM institutes WHERE slug = ?", (slug,)).fetchone()
    if not row:
        return
    conn.execute("INSERT OR IGNORE INTO test_counts (institute_id, month, exam, unit, at) VALUES (?, ?, ?, ?, ?)",
                 (row["id"], month_ist(today), exam or "", unit, time.time()))


# ----------------------------------------------------------------------------------------------
# Platform owner accounts
# ----------------------------------------------------------------------------------------------

def create_owner(conn, username, name, password):
    salt, digest = db.hash_password(password)
    try:
        return conn.execute("INSERT INTO owners (username, name, pw_salt, pw_hash) VALUES (?, ?, ?, ?)",
                            (username, name, salt, digest)).lastrowid
    except sqlite3.IntegrityError:
        raise ControlError("That owner username is taken.")


def ensure_owner(conn):
    """Create the first owner account when there is none. Returns its password once, otherwise None."""
    if conn.execute("SELECT COUNT(*) FROM owners").fetchone()[0]:
        return None
    password = os.environ.get("QRAFTED_OWNER_PASSWORD") or secrets.token_urlsafe(12)
    create_owner(conn, "owner", "Platform owner", password)
    conn.commit()
    return password


def owner_login(conn, username, password):
    row = conn.execute("SELECT * FROM owners WHERE username = ?", (username,)).fetchone()
    if not row or not db.check_password(password, row["pw_salt"], row["pw_hash"]):
        return None
    token = secrets.token_urlsafe(32)
    conn.execute("DELETE FROM owner_sessions WHERE created_at < ?", (time.time() - OWNER_SESSION_TTL,))
    conn.execute("INSERT INTO owner_sessions (token, owner_id, created_at) VALUES (?, ?, ?)",
                 (db.token_hash(token), row["id"], time.time()))
    return token, {"id": row["id"], "username": row["username"], "name": row["name"], "role": "owner"}


def owner_from_token(conn, token):
    if not token:
        return None
    token = db.token_hash(token)
    row = conn.execute("SELECT o.id, o.username, o.name, s.created_at FROM owner_sessions s JOIN owners o ON o.id = s.owner_id "
                       "WHERE s.token = ?", (token,)).fetchone()
    if not row:
        return None
    if time.time() - row["created_at"] > OWNER_SESSION_TTL:
        conn.execute("DELETE FROM owner_sessions WHERE token = ?", (token,))
        return None
    return {"id": row["id"], "username": row["username"], "name": row["name"], "role": "owner", "token": token}
