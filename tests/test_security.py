"""Security fixes of Dec 2026: Word files checked before unpacking, KaTeX served from the app with a strict content
security policy, no staff lock-out by wrong passwords, and session tokens kept as hashes."""
import hashlib
import http.client
import io
import os
import sys
import time
import unittest
import zipfile
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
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


class KatexTests(ServerCase):
    def test_served_from_the_app_with_no_outside_scripts(self):
        self.assertNotIn("jsdelivr", server.CSP)
        self.assertIn("script-src 'self';", server.CSP)
        for page in ("index.html", "print.html"):
            with open(os.path.join(STATIC, page), encoding="utf-8") as fh:
                html = fh.read()
            self.assertNotIn("cdn.jsdelivr.net", html, page)
            self.assertIn("/vendor/katex/katex.min.js", html, page)
        conn = http.client.HTTPConnection("127.0.0.1", self.port)
        for path, kind in (("/vendor/katex/katex.min.js", "javascript"), ("/vendor/katex/katex.min.css", "text/css"),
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


if __name__ == "__main__":
    unittest.main()
