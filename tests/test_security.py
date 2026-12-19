"""Security fixes of Dec 2026: Word files checked before unpacking, students on the shared default password pick their
own, KaTeX served from the app with a strict content security policy, no staff lock-out by wrong passwords, session
tokens kept as hashes, stronger student password hashes that still accept old ones, and the figure check on papers."""
import hashlib
import http.client
import io
import json
import os
import sqlite3
import sys
import time
import unittest
import zipfile
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import cbt  # noqa: E402
import control  # noqa: E402
import db  # noqa: E402
import parsers  # noqa: E402
import ratelimit  # noqa: E402
import server  # noqa: E402
import tenancy  # noqa: E402
from test_institutes import PASSWORD, ServerCase, seed  # noqa: E402

STATIC = os.path.join(os.path.dirname(HERE), "static")


class DocxSizeTests(unittest.TestCase):
    def test_too_large_is_refused_before_anything_is_unpacked(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("word/document.xml", "<w:document/>" + " " * 5000)
        reads = []
        real = zipfile.ZipFile.read

        def spy(self, name, *a, **kw):
            reads.append(name)
            return real(self, name, *a, **kw)
        with mock.patch.object(parsers, "DOCX_MAX_UNPACKED", 1000), mock.patch.object(zipfile.ZipFile, "read", spy):
            with self.assertRaises(parsers.DocxError) as cm:
                parsers.read_docx(buf.getvalue())
        self.assertIn("too large", str(cm.exception))
        self.assertEqual(reads, [])  # nothing was unpacked

    def test_not_a_word_file(self):
        with self.assertRaises(parsers.DocxError):
            parsers.read_docx(b"PK not a zip")


class StudentPasswordHashTests(unittest.TestCase):
    def test_new_hashes_carry_their_rounds_and_old_ones_still_work(self):
        salt, digest = cbt.hash_student_password("secret-1")
        self.assertTrue(salt.startswith(f"r{cbt.STUDENT_ROUNDS}:"))
        self.assertGreater(cbt.STUDENT_ROUNDS, cbt.OLD_STUDENT_ROUNDS)
        self.assertTrue(cbt.check_student_password("secret-1", salt, digest))
        self.assertFalse(cbt.check_student_password("secret-2", salt, digest))
        old_salt = "ab" * 16  # a hash made before Dec 2026: bare hex salt, 20,000 rounds
        old = hashlib.pbkdf2_hmac("sha256", b"secret-1", bytes.fromhex(old_salt), 20_000).hex()
        self.assertTrue(cbt.check_student_password("secret-1", old_salt, old))
        self.assertFalse(cbt.check_student_password("nope", old_salt, old))


class FigureMatchTests(unittest.TestCase):
    def test_figure_one_does_not_match_figure_twelve(self):
        conn = sqlite3.connect(":memory:")
        pat = server.figure_glob(1)
        match = lambda text: conn.execute("SELECT ? GLOB ?", (text, pat)).fetchone()[0]  # noqa: E731
        self.assertEqual(match("see [[fig:1|60]] here"), 1)
        self.assertEqual(match("[[fig:1]]"), 1)
        self.assertEqual(match("[[fig:12|60]]"), 0)
        self.assertEqual(match("[[fig:10]]"), 0)
        self.assertEqual(match("[[fig:21|40]]"), 0)


class KatexTests(ServerCase):
    def test_served_from_the_app_with_no_outside_scripts(self):
        self.assertNotIn("jsdelivr", server.CSP)
        self.assertIn("script-src 'self';", server.CSP)
        for page in ("index.html", "print.html", "test.html"):
            with open(os.path.join(STATIC, page), encoding="utf-8") as fh:
                html = fh.read()
            self.assertNotIn("cdn.jsdelivr.net", html, page)
            self.assertIn("/vendor/katex/katex.min.js", html, page)
        conn = http.client.HTTPConnection("127.0.0.1", self.port)
        for path, kind in (("/vendor/katex/katex.min.js", "javascript"), ("/vendor/katex/katex.min.css", "text/css"),
                           ("/vendor/katex/contrib/mhchem.min.js", "javascript"),
                           ("/vendor/katex/contrib/auto-render.min.js", "javascript"),
                           ("/vendor/katex/fonts/KaTeX_Main-Regular.woff2", "font/woff2")):
            conn.request("GET", path)
            res = conn.getresponse()
            body = res.read()
            self.assertEqual(res.status, 200, path)
            self.assertIn(kind, res.getheader("Content-Type"), path)
            self.assertGreater(len(body), 100, path)
        conn.close()
        # every font the stylesheet names in woff2 is there
        with open(os.path.join(STATIC, "vendor", "katex", "katex.min.css"), encoding="utf-8") as fh:
            import re
            fonts = set(re.findall(r"url\(fonts/([^)]+\.woff2)\)", fh.read()))
        self.assertTrue(fonts)
        for name in fonts:
            self.assertTrue(os.path.isfile(os.path.join(STATIC, "vendor", "katex", "fonts", name)), name)


class SessionTokenTests(ServerCase):
    def test_staff_tokens_are_kept_as_hashes(self):
        seed("alpha", "AAA", self.days(200))
        c = self.client()
        self.assertEqual(c.login("alpha", "admin")[0], 200)
        token = c.cookies["sid"].split(".", 1)[1]
        conn = tenancy.connect("alpha")
        stored = [r[0] for r in conn.execute("SELECT token FROM sessions")]
        conn.close()
        self.assertEqual(stored, [hashlib.sha256(token.encode()).hexdigest()])
        self.assertNotIn(token, stored)
        self.assertEqual(c.json("GET", "/api/me")[1]["user"]["username"], "admin")
        # signing out ends it
        self.assertEqual(c.json("POST", "/api/logout")[0], 200)
        conn = tenancy.connect("alpha")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 0)
        conn.close()

    def test_old_plain_tokens_are_hashed_and_keep_working(self):
        seed("alpha", "AAA", self.days(200))
        conn = tenancy.connect("alpha")
        uid = conn.execute("SELECT id FROM users WHERE username = 'admin'").fetchone()[0]
        plain = "x" * 43  # a token from before the change, as token_urlsafe(32) makes them
        conn.execute("INSERT INTO sessions (token, user_id, created_at) VALUES (?, ?, ?)", (plain, uid, time.time()))
        conn.commit()
        db.migrate(conn)
        db.migrate(conn)  # a second run changes nothing
        conn.commit()
        self.assertEqual([r[0] for r in conn.execute("SELECT token FROM sessions")], [db.token_hash(plain)])
        conn.close()
        c = self.client()
        c.cookies["sid"] = "alpha." + plain
        self.assertEqual(c.json("GET", "/api/me")[1]["user"]["username"], "admin")
        # the stored hash itself does not open a session
        c.cookies["sid"] = "alpha." + db.token_hash(plain)
        self.assertIsNone(c.json("GET", "/api/me")[1]["user"])

    def test_owner_tokens_are_kept_as_hashes(self):
        cc = control.connect()
        control.init(cc)
        control.create_owner(cc, "boss", "Boss", "owner-password-1")
        token, _owner = control.owner_login(cc, "boss", "owner-password-1")
        cc.commit()
        self.assertEqual([r[0] for r in cc.execute("SELECT token FROM owner_sessions")], [db.token_hash(token)])
        self.assertEqual(control.owner_from_token(cc, token)["username"], "boss")
        self.assertIsNone(control.owner_from_token(cc, db.token_hash(token)))
        cc.execute("INSERT INTO owner_sessions (token, owner_id, created_at) VALUES ('p' || hex(randomblob(21)), 1, ?)",
                   (time.time(),))
        control.init(cc)
        self.assertTrue(all(len(r[0]) == 64 for r in cc.execute("SELECT token FROM owner_sessions")))
        cc.close()


class StaffLockoutTests(ServerCase):
    def setUp(self):
        super().setUp()
        os.environ.update(QRAFTED_TRUST_PROXY="1", QRAFTED_RATE_LOGIN_USER="3/600", QRAFTED_RATE_LOGIN_USER_FAIL="4/600")
        for k in ("QRAFTED_TRUST_PROXY", "QRAFTED_RATE_LOGIN_USER", "QRAFTED_RATE_LOGIN_USER_FAIL"):
            self.addCleanup(os.environ.pop, k, None)
        patcher = mock.patch.object(ratelimit, "SLOW_SECONDS", 0.3)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_wrong_passwords_cannot_lock_the_real_person_out(self):
        seed("alpha", "AAA", self.days(200))
        c = self.client()
        wrong = {"institute": "alpha", "username": "admin", "password": "wrong-pass"}
        # someone tries wrong passwords from many addresses
        for n in range(6):
            ip = f"203.0.113.{n}"
            codes = [c.request("POST", "/api/login", wrong, headers={"X-Forwarded-For": ip})[0] for _ in range(4)]
            self.assertEqual(codes, [401, 401, 401, 429])  # each address is blocked on its own
        # the real person, at their own address, still signs in, only a little slower
        right = dict(wrong, password=PASSWORD)
        t = time.monotonic()
        st, _ = c.json("POST", "/api/login", right, headers={"X-Forwarded-For": "198.51.100.50"})
        self.assertEqual(st, 200)
        self.assertGreaterEqual(time.monotonic() - t, 0.3)

    def test_limiter_over_and_note(self):
        lim = ratelimit.Limiter()
        os.environ["QRAFTED_RATE_LOGIN_USER_FAIL"] = "2/10"
        self.assertFalse(lim.over("login_user_fail", "k", now=100))
        lim.note("login_user_fail", "k", now=100)
        lim.note("login_user_fail", "k", now=101)
        self.assertTrue(lim.over("login_user_fail", "k", now=102))
        self.assertFalse(lim.over("login_user_fail", "k", now=200))  # the window has passed
        for _ in range(100):
            lim.note("login_user_fail", "k", now=300)
        self.assertLessEqual(len(lim._hits[("login_user_fail", "k")]), 8)  # memory stays bounded


class DefaultPasswordTests(ServerCase):
    def setUp(self):
        super().setUp()
        seed("aaa", "AAA", self.days(300))
        conn = tenancy.connect("aaa")
        self.batch = conn.execute("SELECT id FROM batches").fetchone()[0]
        conn.close()
        self.admin = self.client()
        self.assertEqual(self.admin.login("aaa", "admin")[0], 200)
        st, _ = self.admin.json("PUT", "/api/admin/students/default-password", {"password": "batch-pass"})
        self.assertEqual(st, 200)

    def login(self, roll, password, dob=""):
        kid = self.client()
        st, me = kid.json("POST", "/api/cbt/s/login", {"institute": "aaa", "roll": roll, "password": password, "dob": dob})
        return kid, st, me

    def test_students_on_the_default_pick_their_own_at_first_sign_in(self):
        st, out = self.admin.json("POST", "/api/admin/students",
                                  {"batch_id": self.batch, "text": "S1, Asha, 2008-05-14\nS2, Ben, own-pass-2"})
        self.assertEqual(st, 200, out)
        kid, st, me = self.login("S1", "batch-pass", "2008-05-14")
        self.assertEqual(st, 200, me)
        self.assertTrue(me["student"]["must_change"])
        # no test opens and no result shows until then
        st, err = kid.json("POST", "/api/cbt/s/tests/1/start")
        self.assertEqual((st, err.get("code")), (403, "change_password"))
        st, err = kid.json("GET", "/api/cbt/s/tests/1/result")
        self.assertEqual((st, err.get("code")), (403, "change_password"))
        # a second sign-in elsewhere with the shared password
        other, st, _ = self.login("S1", "batch-pass", "2008-05-14")
        self.assertEqual(st, 200)
        # the shared password itself is refused, and so is a short one
        self.assertEqual(kid.json("POST", "/api/cbt/s/password", {"password": "batch-pass"})[0], 400)
        self.assertEqual(kid.json("POST", "/api/cbt/s/password", {"password": "abc"})[0], 400)
        st, me = kid.json("POST", "/api/cbt/s/password", {"password": "asha-secret"})
        self.assertEqual(st, 200, me)
        self.assertFalse(me["student"]["must_change"])
        self.assertEqual(kid.json("GET", "/api/cbt/s/me")[1]["student"]["roll"], "S1")  # still signed in here
        self.assertIsNone(other.json("GET", "/api/cbt/s/me")[1]["student"])  # the other sign-in ended
        self.assertEqual(self.login("S1", "batch-pass", "2008-05-14")[1], 401)  # a classmate with the default can't get in
        _k, st, me = self.login("S1", "asha-secret", "2008-05-14")
        self.assertEqual((st, me["student"]["must_change"]), (200, False))
        # a student given their own password is not asked
        _k, st, me = self.login("S2", "own-pass-2")
        self.assertEqual((st, me["student"]["must_change"]), (200, False))

    def test_giving_a_batch_the_default_asks_them_again(self):
        st, out = self.admin.json("POST", "/api/admin/students", {"batch_id": self.batch, "text": "S3, Chitra, 2008-01-02, own-pass-3"})
        self.assertEqual(st, 200, out)
        self.assertEqual(self.admin.json("POST", f"/api/admin/batches/{self.batch}/default-password")[0], 200)
        _k, st, me = self.login("S3", "batch-pass", "2008-01-02")
        self.assertEqual((st, me["student"]["must_change"]), (200, True))
        # an admin setting one student's own password clears it
        conn = tenancy.connect("aaa")
        sid = conn.execute("SELECT id FROM students WHERE roll = 'S3'").fetchone()[0]
        conn.close()
        st, out = self.admin.json("POST", f"/api/admin/students/{sid}/password", {"password": "chitra-new"})
        self.assertEqual(st, 200, out)
        _k, st, me = self.login("S3", "chitra-new", "2008-01-02")
        self.assertEqual((st, me["student"]["must_change"]), (200, False))

    def test_student_session_tokens_are_hashes(self):
        self.admin.json("POST", "/api/admin/students", {"batch_id": self.batch, "text": "S4, Dev, own-pass-4"})
        kid, st, _ = self.login("S4", "own-pass-4")
        self.assertEqual(st, 200)
        token = kid.cookies["tsid"].split(".", 1)[1]
        conn = tenancy.connect("aaa")
        self.assertEqual([r[0] for r in conn.execute("SELECT token FROM student_sessions")], [db.token_hash(token)])
        conn.close()
        self.assertEqual(kid.json("POST", "/api/cbt/s/logout")[0], 200)
        conn = tenancy.connect("aaa")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM student_sessions").fetchone()[0], 0)
        conn.close()

    def test_students_already_on_the_default_are_asked_after_the_update(self):
        self.admin.json("POST", "/api/admin/students", {"batch_id": self.batch, "text": "S5, Esha, 2008-03-03\nS6, Farid, own-pass-6"})
        conn = tenancy.connect("aaa")
        conn.execute("ALTER TABLE students DROP COLUMN must_change")  # as a database from before the change
        conn.execute("INSERT INTO student_sessions (token, student_id, created_at) "
                     "SELECT 'old-plain-token-from-before', id, ? FROM students WHERE roll = 'S6'", (time.time(),))
        conn.commit()
        cbt.ensure(conn)
        conn.commit()
        flags = dict(conn.execute("SELECT roll, must_change FROM students").fetchall())
        tokens = [r[0] for r in conn.execute("SELECT token FROM student_sessions")]
        conn.close()
        self.assertEqual(flags, {"S5": 1, "S6": 0})
        self.assertEqual(tokens, [db.token_hash("old-plain-token-from-before")])
        kid = self.client()
        kid.cookies["tsid"] = "aaa.old-plain-token-from-before"
        self.assertEqual(kid.json("GET", "/api/cbt/s/me")[1]["student"]["roll"], "S6")  # still signed in


if __name__ == "__main__":
    unittest.main()
