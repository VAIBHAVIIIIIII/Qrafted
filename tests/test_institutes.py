"""Phase 1: one database per institute, the control database, licences and the owner panel."""
import http.client
import io
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import unittest
import zipfile
from datetime import date, timedelta
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
import control  # noqa: E402
import db  # noqa: E402
import devices  # noqa: E402
import engine  # noqa: E402
import exams as exam_schedule  # noqa: E402
import figures  # noqa: E402
import imports  # noqa: E402
import notify  # noqa: E402
import printing  # noqa: E402
import server  # noqa: E402
import tenancy  # noqa: E402

PASSWORD = "secret-pass-1"
OWNER_PASSWORD = "owner-pass-123"


def png_bytes(color):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (120, 80), color).save(buf, "PNG")
    return buf.getvalue()


def seed(slug, mark, valid_until, exams=("JEE_MAIN",)):
    """An institute with an admin, a teacher, a workspace, questions, a finalized paper, a draft, a figure and an
    upload. Every name and text carries `mark` so a leak shows up in any response."""
    cc = control.connect()
    control.init(cc)
    control.add_institute(cc, slug, f"Institute {mark}", valid_until, list(exams))
    cc.commit()
    cc.close()
    tenancy.create(slug, "admin", PASSWORD)
    conn = tenancy.connect(slug)
    token = tenancy.activate(slug)
    try:
        teacher = db.create_user(conn, "teacher", f"Teacher {mark}", PASSWORD, "teacher")
        subj = conn.execute("INSERT INTO subjects (name) VALUES (?)", (f"Physics {mark}",)).lastrowid
        batch = conn.execute("INSERT INTO batches (name) VALUES (?)", (f"Batch {mark}",)).lastrowid
        topics = [conn.execute("INSERT INTO topics (subject_id, name) VALUES (?, ?)", (subj, f"Topic {i} {mark}")).lastrowid
                  for i in range(2)]
        ws = conn.execute("INSERT INTO workspaces (teacher_id, subject_id, batch_id) VALUES (?, ?, ?)",
                          (teacher, subj, batch)).lastrowid
        fig = figures.store_figure(conn, ws, png_bytes((200, 30, 30) if mark == "AAA" else (30, 30, 200)))
        for t in topics:
            for i in range(14):
                engine.add_question(conn, ws, {"topic_id": t, "qtype": "mcq_single", "difficulty": 1 + i % 3,
                                               "text": f"Question {mark} {t}-{i}", "opt_a": f"opt {mark}", "opt_b": "b",
                                               "opt_c": "c", "opt_d": "d", "answer": "A", "solution": f"Solution {mark}",
                                               "figure_id": fig if i == 0 else None,
                                               "solution_figure_id": fig if i == 1 else None})
            for i in range(6):
                engine.add_question(conn, ws, {"topic_id": t, "qtype": "numerical", "difficulty": 1 + i % 3,
                                               "text": f"Numeric {mark} {t}-{i}", "answer": str(i)})
        tpl = conn.execute("SELECT id FROM templates WHERE name = 'JEE Main'").fetchone()["id"]
        conn.execute("UPDATE templates SET name = ? WHERE id = ?", (f"JEE Main {mark}", tpl))
        final = engine.generate_paper(conn, ws, tpl, topics, {}, f"Paper {mark} final")
        engine.finalize_paper(conn, final)
        engine.generate_paper(conn, ws, tpl, topics, {}, f"Paper {mark} draft")
        # an exam with the workspace's section, and its notes (phase 5): they must never leak either
        tpl_row = conn.execute("SELECT id FROM templates LIMIT 1").fetchone()[0]
        exam_schedule.create_exam(conn, f"Exam {mark}", (control.today_ist() + timedelta(days=5)).isoformat(), batch, tpl, [ws])
        notify.add_in_app(conn, teacher, f"Note {mark}", f"Body {mark}")
        # a remembered device (phase 7), named with the mark
        dev, _secret = devices.create(conn, teacher, "")
        conn.execute("UPDATE devices SET name = ? WHERE id = ?", (f"Phone {mark}", dev))
        # the first-page template (phase 6) carries the mark too
        printing.save(conn, {"institute_name": f"Print {mark}", "instructions": f"Rule {mark}", "extra_lines": [f"Line {mark}"]})
        batch_id = imports.new_batch(conn, ws, "photos", f"Upload {mark}")
        imports.add_image(conn, batch_id, b"\x89PNG\r\n\x1a\n" + mark.encode() * 20)
        conn.commit()
        fig_path = figures.figure_file(conn, fig)[0]
        with open(fig_path, "rb") as fh:
            fig_bytes = fh.read()
    finally:
        tenancy.deactivate(token)
        conn.close()
    return {"ws": ws, "figure": fig, "figure_bytes": fig_bytes, "paper": final}


class QuietHandler(server.Handler):
    def log_message(self, fmt, *args):
        pass


class Client:
    def __init__(self, port, host=None):
        self.port, self.host, self.cookies = port, host, {}

    def request(self, method, path, body=None, raw=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        hdrs = dict(headers or {})
        if self.host:
            hdrs["Host"] = self.host
        if self.cookies:
            hdrs["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        data = None
        if raw is not None:
            data = raw
            hdrs.setdefault("X-Qrafted", "1")
        elif method != "GET":
            data = json.dumps(body or {}).encode()
            hdrs["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=hdrs)
        res = conn.getresponse()
        payload = res.read()
        for header, value in res.getheaders():
            if header.lower() == "set-cookie":
                name, _, rest = value.partition("=")
                val = rest.split(";")[0]
                if "Max-Age=0" in value:
                    self.cookies.pop(name, None)
                else:
                    self.cookies[name] = val
        conn.close()
        return res.status, payload

    def json(self, method, path, body=None, **kw):
        status, payload = self.request(method, path, body, **kw)
        return status, json.loads(payload or b"{}")

    def login(self, institute, username, password=PASSWORD):
        return self.json("POST", "/api/login", {"institute": institute, "username": username, "password": password})


class ServerCase(unittest.TestCase):
    """A real server on a free port with its own data folder."""

    def setUp(self):
        self.data = tempfile.mkdtemp()
        tenancy.configure(self.data)
        server.ratelimit.LIMITER.reset()  # each test starts with fresh rate-limit counters
        self.today = control.today_ist()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        tenancy.configure(None)
        server.BASE_DOMAIN = ""
        shutil.rmtree(self.data, ignore_errors=True)

    def client(self, host=None):
        return Client(self.port, host)

    def set_licence(self, slug, **changes):
        cc = control.connect()
        control.update_licence(cc, slug, changes)
        cc.commit()
        cc.close()

    def days(self, n):
        return (self.today + timedelta(days=n)).isoformat()


class LicenceRuleTests(unittest.TestCase):
    def lic(self, valid_until, **kw):
        base = {"plan": "yearly", "valid_until": valid_until, "status": "active", "grace_full_days": 0,
                "read_only_days": 7, "retention_days": 90, "exams": ["NEET"]}
        base.update(kw)
        return base

    def test_states_by_day(self):
        until = date(2027, 3, 31)
        state = lambda today, **kw: control.licence_state(self.lic("2027-03-31", **kw), today)["state"]  # noqa: E731
        self.assertEqual(state(until), "active")  # the last paid day is a full day
        self.assertEqual(state(until + timedelta(days=1)), "read_only")
        self.assertEqual(state(until + timedelta(days=7)), "read_only")
        self.assertEqual(state(until + timedelta(days=8)), "locked")
        self.assertEqual(state(until - timedelta(days=100), status="suspended"), "locked")
        # grace days of full access come before the read-only week
        self.assertEqual(state(until + timedelta(days=3), grace_full_days=3), "active")
        self.assertEqual(state(until + timedelta(days=4), grace_full_days=3), "read_only")
        self.assertEqual(state(until + timedelta(days=11), grace_full_days=3), "locked")

    def test_renewal_banner_and_retention(self):
        until = date(2027, 3, 31)
        info = lambda today: control.licence_state(self.lic("2027-03-31"), today)  # noqa: E731
        self.assertFalse(info(until - timedelta(days=31))["renewal_banner"])
        self.assertTrue(info(until - timedelta(days=30))["renewal_banner"])
        self.assertTrue(info(until + timedelta(days=2))["renewal_banner"])  # still shown while read-only
        self.assertFalse(info(until + timedelta(days=8))["renewal_banner"])  # locked: sign-in shows the message instead
        self.assertEqual(info(until)["delete_after"], (until + timedelta(days=7 + 90)).isoformat())
        custom = control.licence_state(self.lic("2027-03-31", retention_days=30), until)
        self.assertEqual(custom["delete_after"], (until + timedelta(days=37)).isoformat())

    def test_extend_counts_from_end_or_today(self):
        tenancy.configure(tempfile.mkdtemp())
        try:
            cc = control.connect()
            control.init(cc)
            today = date(2027, 1, 10)
            control.add_institute(cc, "early", "Early", "2027-02-01", ["NEET"])
            control.add_institute(cc, "late", "Late", "2026-12-01", ["NEET"])
            self.assertEqual(control.extend(cc, "early", 365, today=today), "2028-02-01")
            self.assertEqual(control.extend(cc, "late", 365, today=today), "2028-01-09")  # from today, not from December
            self.assertEqual(control.institute(cc, "late", today)["licence"]["state"], "active")
            with self.assertRaises(control.ControlError):
                control.add_institute(cc, "www", "Reserved", "2027-01-01", ["NEET"])
            with self.assertRaises(control.ControlError):
                control.add_institute(cc, "bad-exam", "Bad", "2027-01-01", ["GATE"])
            cc.close()
        finally:
            tenancy.configure(None)


class InstituteHttpTests(ServerCase):
    def test_login_needs_the_right_institute(self):
        seed("alpha", "AAA", self.days(200))
        seed("beta", "BBB", self.days(200))
        c = self.client()
        status, res = c.login("alpha", "teacher")
        self.assertEqual(status, 200)
        self.assertEqual(res["institute"]["slug"], "alpha")
        self.assertTrue(c.cookies["sid"].startswith("alpha."))
        status, res = c.json("GET", "/api/workspaces")
        self.assertEqual(status, 200)
        self.assertIn("AAA", res["workspaces"][0]["subject"])
        # same username and password, other institute: a different account in a different file
        c2 = self.client()
        status, res = c2.login("beta", "teacher")
        self.assertEqual(status, 200)
        self.assertIn("BBB", c2.json("GET", "/api/workspaces")[1]["workspaces"][0]["subject"])
        for code in ("", "gamma", "../alpha", "ALPHA ", "www"):
            status, res = self.client().login(code, "teacher")
            if code.strip().lower() == "alpha":
                self.assertEqual(status, 200)
                continue
            self.assertEqual(status, 401, code)
            self.assertIn("username or password", res["error"])

    def test_tampered_session_cookie_is_refused(self):
        seed("alpha", "AAA", self.days(200))
        seed("beta", "BBB", self.days(200))
        c = self.client()
        c.login("alpha", "teacher")
        token = c.cookies["sid"].split(".", 1)[1]
        c.cookies["sid"] = "beta." + token  # alpha's token presented to beta
        status, _ = c.json("GET", "/api/workspaces")
        self.assertEqual(status, 401)
        c.cookies["sid"] = "alpha." + token
        self.assertEqual(c.json("GET", "/api/workspaces")[0], 200)

    def test_subdomain_picks_the_institute_and_must_match_the_session(self):
        server.BASE_DOMAIN = "prepbuddy.test"
        seed("alpha", "AAA", self.days(200))
        seed("beta", "BBB", self.days(200))
        c = self.client("alpha.prepbuddy.test")
        status, me = c.json("GET", "/api/me")
        self.assertTrue(me["host_institute"])
        self.assertEqual(me["institute"]["name"], "Institute AAA")
        # the subdomain wins over a typed code
        status, res = c.json("POST", "/api/login", {"institute": "beta", "username": "teacher", "password": PASSWORD})
        self.assertEqual((status, res["institute"]["slug"]), (200, "alpha"))
        cookie = c.cookies["sid"]
        other = self.client("beta.prepbuddy.test")
        other.cookies["sid"] = cookie  # alpha's cookie sent to beta's address
        self.assertEqual(other.json("GET", "/api/workspaces")[0], 401)

    def test_each_institute_has_its_own_files(self):
        seed("alpha", "AAA", self.days(200))
        seed("beta", "BBB", self.days(200))
        for slug in ("alpha", "beta"):
            folder = os.path.join(self.data, "institutes", slug)
            self.assertTrue(os.path.isfile(os.path.join(folder, "qrafted.db")))
            self.assertTrue(os.listdir(os.path.join(folder, "figures")))
            self.assertTrue(os.listdir(os.path.join(folder, "uploads")))
        self.assertFalse(os.path.exists(os.path.join(self.data, "figures")))
        self.assertFalse(os.path.exists(os.path.join(self.data, "qrafted.db")))
        cc = control.connect()
        tables = {r[0] for r in cc.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        cc.close()
        self.assertFalse(tables & {"questions", "papers", "users", "workspaces"})  # control.db holds no institute data

    def test_no_route_reads_another_institutes_data(self):
        """Signed in to alpha as teacher and as admin, call every route with ids 1 to 4 (ids repeat across
        institutes, since each file counts from 1). Nothing from beta may come back."""
        os.environ["QRAFTED_RATE_LIMITS"] = "0"  # hundreds of requests: rate limits are tested on their own
        self.addCleanup(os.environ.pop, "QRAFTED_RATE_LIMITS", None)
        seed("alpha", "AAA", self.days(200))
        b = seed("beta", "BBB", self.days(200))
        teacher, admin = self.client(), self.client()
        self.assertEqual(teacher.login("alpha", "teacher")[0], 200)
        self.assertEqual(admin.login("alpha", "admin")[0], 200)
        calls, own_data, statuses = 0, 0, {}
        order = {"GET": 0, "POST": 1, "PUT": 2, "DELETE": 3}  # read first, then change, then delete
        for rt in sorted(server.ROUTES, key=lambda r: order[r.method]):
            pattern = rt.pattern.pattern.strip("^$")
            for ident in ("1", "2", "3", "4"):
                path = pattern.replace(r"(\d+)", ident).replace(server.OWNER_SLUG, "beta").replace("([qps])", "q").replace("\\", "")
                for c in (teacher, admin):
                    raw = b"\x89PNG\r\n\x1a\n" + b"\0" * 64 if rt.raw else None
                    body = {"item_id": int(ident), "chunk": 0, "id": int(ident), "ids": [int(ident)], "kind": "photos",
                            "name": "x", "csv": "", "username": "admin", "password": PASSWORD}
                    status, payload = c.request(rt.method, path, body, raw=raw)
                    calls += 1
                    own_data += b"AAA" in payload
                    statuses[status] = statuses.get(status, 0) + 1
                    self.assertNotEqual(status, 500, f"{rt.method} {path} crashed")
                    self.assertNotIn(b"BBB", payload, f"{rt.method} {path} leaked beta data")
                    self.assertNotEqual(payload, b["figure_bytes"], f"{rt.method} {path} served beta's figure")
                    if path.startswith("/api/owner/"):
                        self.assertIn(status, (200, 401), path)  # owner routes need the owner's own session
                        if status == 200:
                            self.assertFalse(re.search(rb"beta|institutes", payload), path)
            # sign in again when a route (sign out, password reset) ended a session, so every route runs signed in
            for c, who in ((teacher, "teacher"), (admin, "admin")):
                if not c.json("GET", "/api/me")[1]["user"]:
                    self.assertEqual(c.login("alpha", who)[0], 200)
        self.assertGreater(calls, 300)
        self.assertGreater(own_data, 40, statuses)  # the routes really ran and returned alpha's own data
        self.assertGreater(statuses.get(200, 0), 80, statuses)
        # and beta's figure file is still only reachable by beta
        c = self.client()
        c.login("beta", "teacher")
        status, payload = c.request("GET", f"/api/figures/{b['figure']}")
        self.assertEqual((status, payload), (200, b["figure_bytes"]))

    def test_read_only_week(self):
        seeded = seed("alpha", "AAA", self.days(-3))  # expired 3 days ago
        t = self.client()
        status, res = t.login("alpha", "teacher")
        self.assertEqual(status, 200)
        self.assertEqual(res["licence"]["state"], "read_only")
        ws = seeded["ws"]
        self.assertEqual(t.json("GET", "/api/workspaces")[0], 200)
        self.assertEqual(t.json("GET", f"/api/ws/{ws}/questions")[0], 200)
        self.assertEqual(t.json("GET", f"/api/papers/{seeded['paper']}")[0], 200)
        status, payload = t.request("GET", f"/api/ws/{ws}/export")
        self.assertEqual(status, 200)
        names = zipfile.ZipFile(io.BytesIO(payload)).namelist()
        self.assertIn("questions.json", names)
        blocked = [("POST", f"/api/ws/{ws}/questions", {"topic_id": 1, "qtype": "numerical", "difficulty": 1, "text": "new", "answer": "1"}),
                   ("POST", f"/api/ws/{ws}/generate", {"template_id": 1, "topic_ids": [1]}),
                   ("POST", f"/api/ws/{ws}/imports", {"kind": "pdf", "name": "x"}),
                   ("POST", f"/api/ws/{ws}/import", {"csv": "topic,type\n"}),
                   ("POST", f"/api/papers/{seeded['paper']}/finalize", {}),
                   ("DELETE", f"/api/ws/{ws}/questions/1", None)]
        for method, path, body in blocked:
            status, res = t.json(method, path, body)
            self.assertEqual((status, res.get("code")), (403, "read_only"), path)
        status, _ = t.request("POST", f"/api/ws/{ws}/figures", raw=b"\x89PNG\r\n\x1a\n")
        self.assertEqual(status, 403)
        a = self.client()
        a.login("alpha", "admin")
        self.assertEqual(a.json("POST", "/api/admin/batches", {"name": "New"})[1].get("code"), "read_only")
        # changing one's own password still works
        self.assertEqual(t.json("POST", "/api/password", {"current": PASSWORD, "new": "another-pass-2"})[0], 200)

    def test_locked_shows_only_renewal(self):
        seed("alpha", "AAA", self.days(200))
        t = self.client()
        t.login("alpha", "teacher")
        self.set_licence("alpha", valid_until=self.days(-8))  # past the read-only week
        status, res = t.json("GET", "/api/workspaces")
        self.assertEqual((status, res["code"]), (402, "locked"))
        self.assertNotIn("sid", t.cookies)  # the cookie is cleared
        status, res = self.client().login("alpha", "teacher")
        self.assertEqual((status, res["code"]), (402, "locked"))
        self.assertIn("renew", res["error"])
        self.assertIn("kept until", res["error"])
        # suspended by the owner locks at once, even inside the paid period
        self.set_licence("alpha", valid_until=self.days(200), status="suspended")
        self.assertEqual(self.client().login("alpha", "teacher")[0], 402)
        self.set_licence("alpha", status="active")
        self.assertEqual(self.client().login("alpha", "teacher")[0], 200)

    def test_renewal_banner_in_me(self):
        seed("alpha", "AAA", self.days(20))
        t = self.client()
        t.login("alpha", "teacher")
        lic = t.json("GET", "/api/me")[1]["licence"]
        self.assertTrue(lic["renewal_banner"])
        self.assertEqual(lic["days_left"], 20)
        self.set_licence("alpha", valid_until=self.days(60))
        self.assertFalse(t.json("GET", "/api/me")[1]["licence"]["renewal_banner"])

    def test_usage_is_counted(self):
        s = seed("alpha", "AAA", self.days(200))
        t = self.client()
        t.login("alpha", "teacher")
        t.json("POST", f"/api/ws/{s['ws']}/questions", {"topic_id": 1, "qtype": "numerical", "difficulty": 1, "text": "Counted", "answer": "1"})
        cc = control.connect()
        usage = control.list_institutes(cc)[0]["usage"]
        cc.close()
        self.assertEqual((usage.get("logins"), usage.get("questions_added")), (1, 1))


class OwnerTests(ServerCase):
    def owner(self):
        cc = control.connect()
        control.init(cc)
        control.create_owner(cc, "owner", "Owner", OWNER_PASSWORD)
        cc.commit()
        cc.close()
        o = self.client()
        status, _ = o.json("POST", "/api/owner/login", {"username": "owner", "password": OWNER_PASSWORD})
        self.assertEqual(status, 200)
        return o

    def test_owner_creates_and_extends_an_institute(self):
        o = self.owner()
        status, res = o.json("POST", "/api/owner/institutes", {"name": "Sunrise Classes", "slug": "sunrise",
                                                                 "valid_until": self.days(-2), "exams": ["JEE_MAIN", "NEET"]})
        self.assertEqual(status, 200, res)
        self.assertTrue(res["admin_password"])
        admin = self.client()
        status, me = admin.login("sunrise", "admin", res["admin_password"])
        self.assertEqual((status, me["licence"]["state"], me["licence"]["exams"]), (200, "read_only", ["JEE_MAIN", "NEET"]))
        status, res2 = o.json("POST", "/api/owner/institutes/sunrise/extend", {"years": 1})
        self.assertEqual(res2["institute"]["licence"]["state"], "active")
        self.assertEqual(res2["valid_until"], (self.today - timedelta(days=1) + timedelta(days=365)).isoformat())
        status, res3 = o.json("PUT", "/api/owner/institutes/sunrise/licence", {"exams": ["JEE_MAIN", "JEE_ADV", "MHT_CET", "NEET"], "retention_days": 120})
        self.assertEqual(res3["institute"]["licence"]["exams"], ["JEE_ADV", "JEE_MAIN", "MHT_CET", "NEET"])
        history = o.json("GET", "/api/owner/institutes/sunrise/history")[1]["history"]
        self.assertEqual([h["action"] for h in history], ["update", "extend", "create"])
        listing = o.json("GET", "/api/owner/institutes")[1]["institutes"]
        self.assertEqual([i["slug"] for i in listing], ["sunrise"])
        self.assertEqual(listing[0]["usage"].get("logins"), 1)
        # duplicates and bad codes
        self.assertEqual(o.json("POST", "/api/owner/institutes", {"name": "X", "slug": "sunrise", "valid_until": self.days(9), "exams": ["NEET"]})[0], 400)
        self.assertEqual(o.json("POST", "/api/owner/institutes", {"name": "X", "slug": "owner", "valid_until": self.days(9), "exams": ["NEET"]})[0], 400)

    def test_owner_cannot_see_questions_and_users_cannot_reach_owner_routes(self):
        seed("alpha", "AAA", self.days(200))
        o = self.owner()
        for path in ("/api/workspaces", "/api/ws/1/questions", "/api/papers/1", "/api/admin/overview", "/api/figures/1"):
            status, payload = o.request("GET", path)
            self.assertEqual(status, 401, path)
            self.assertNotIn(b"AAA", payload)
        listing = o.request("GET", "/api/owner/institutes")[1]
        self.assertNotIn(b"Question AAA", listing)
        admin = self.client()
        admin.login("alpha", "admin")
        for method, path in (("GET", "/api/owner/institutes"), ("POST", "/api/owner/institutes/alpha/extend")):
            self.assertEqual(admin.json(method, path, {"days": 30})[0], 401)

    def test_owner_resets_only_admin_passwords(self):
        seed("alpha", "AAA", self.days(200))
        o = self.owner()
        status, res = o.json("POST", "/api/owner/institutes/alpha/admin-password", {"username": "admin"})
        self.assertEqual(status, 200)
        self.assertEqual(self.client().login("alpha", "admin", res["password"])[0], 200)
        self.assertEqual(o.json("POST", "/api/owner/institutes/alpha/admin-password", {"username": "teacher"})[0], 404)


class MigrationTests(unittest.TestCase):
    def test_old_file_becomes_the_demo_institute(self):
        import migrate_to_institutes
        old = tempfile.mkdtemp()
        os.environ["QRAFTED_FIGURES"] = os.path.join(old, "figures")
        try:
            conn = db.connect(os.path.join(old, "qrafted.db"))
            db.init_db(conn, admin_password=PASSWORD)
            teacher = db.create_user(conn, "phys.a", "Teacher", PASSWORD, "teacher")
            subj = conn.execute("INSERT INTO subjects (name) VALUES ('Physics')").lastrowid
            batch = conn.execute("INSERT INTO batches (name) VALUES ('A')").lastrowid
            topic = conn.execute("INSERT INTO topics (subject_id, name) VALUES (?, 'Kinematics')", (subj,)).lastrowid
            ws = conn.execute("INSERT INTO workspaces (teacher_id, subject_id, batch_id) VALUES (?, ?, ?)", (teacher, subj, batch)).lastrowid
            fig = figures.store_figure(conn, ws, png_bytes((0, 120, 0)))
            for i in range(5):
                engine.add_question(conn, ws, {"topic_id": topic, "qtype": "numerical", "difficulty": 2, "text": f"Old question {i}",
                                               "answer": "1", "figure_id": fig if i == 0 else None})
            conn.commit()
            conn.close()
        finally:
            del os.environ["QRAFTED_FIGURES"]
        new = tempfile.mkdtemp()
        tenancy.configure(new)
        try:
            out = migrate_to_institutes.migrate(os.path.join(old, "qrafted.db"))
            self.assertEqual(out["counts"]["questions"], 5)
            self.assertEqual(out["copied"], ["figures"])
            conn = tenancy.connect("demo")
            token = tenancy.activate("demo")
            try:
                self.assertTrue(figures.figure_file(conn, fig))  # found in the institute's own folder
            finally:
                tenancy.deactivate(token)
            row = conn.execute("SELECT * FROM users WHERE username = 'phys.a'").fetchone()
            self.assertTrue(db.check_password(PASSWORD, row["pw_salt"], row["pw_hash"]))
            conn.close()
            cc = control.connect()
            inst = control.institute(cc, "demo")
            cc.close()
            self.assertEqual((inst["licence"]["state"], inst["licence"]["exams"]), ("active", sorted(control.EXAMS)))
            with self.assertRaises(migrate_to_institutes.MigrationError):  # never overwrites
                migrate_to_institutes.migrate(os.path.join(old, "qrafted.db"))
            self.assertTrue(os.path.isfile(os.path.join(old, "qrafted.db")))  # the old file is left in place
        finally:
            tenancy.configure(None)


if __name__ == "__main__":
    unittest.main(verbosity=2)
