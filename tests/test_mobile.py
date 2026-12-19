"""Phase 7: "keep me signed in" devices (rotating, revocable), the installable app's files, and the light
counts endpoint for Make a paper."""
import json
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import devices  # noqa: E402
import printing  # noqa: E402
import server  # noqa: E402
import tenancy  # noqa: E402
from test_exams import ExamWorld  # noqa: E402
from test_institutes import ServerCase, seed  # noqa: E402
from test_printing import png  # noqa: E402

PHONE = "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Mobile Safari/537.36"


class DeviceRuleTests(ExamWorld):
    def setUp(self):
        super().setUp()
        self.uid = self.w["teacher"]["Physics"]

    def session_for(self, dev):
        self.conn.execute("INSERT INTO sessions (token, user_id, created_at, device_id) VALUES ('tok', ?, ?, ?)",
                          (self.uid, time.time(), dev))

    def test_rotation_grace_and_theft(self):
        dev, first = devices.create(self.conn, self.uid, PHONE, now=1000)
        row, second = devices.resume(self.conn, dev, first, now=2000)
        self.assertEqual(row["user_id"], self.uid)
        self.assertTrue(second and second != first)  # rotated
        self.assertEqual(devices.resume(self.conn, dev, first, now=2000 + devices.GRACE)[1], None)  # a request already on its way
        self.assertIsNone(devices.resume(self.conn, dev, "x" * 43, now=2001))  # a guessed secret
        row, third = devices.resume(self.conn, dev, second, now=3000)
        self.assertTrue(third)
        self.session_for(dev)
        self.assertIsNone(devices.resume(self.conn, dev, second, now=3000 + devices.GRACE + 1))  # an old secret, later: copied
        self.assertIsNotNone(self.conn.execute("SELECT revoked_at FROM devices WHERE id = ?", (dev,)).fetchone()[0])
        self.assertIsNone(devices.resume(self.conn, dev, third, now=3002))  # the real one is out too
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM sessions WHERE device_id = ?", (dev,)).fetchone()[0], 0)

    def test_expiry_revoke_and_limits(self):
        dev, secret = devices.create(self.conn, self.uid, PHONE, now=1000)
        self.assertIsNone(devices.resume(self.conn, dev, secret, now=1000 + devices.DEVICE_TTL + 1))
        dev, secret = devices.create(self.conn, self.uid, PHONE, now=5000)
        self.session_for(dev)
        devices.revoke_user(self.conn, self.uid)
        self.assertIsNone(devices.resume(self.conn, dev, secret, now=5001))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM sessions WHERE token = 'tok'").fetchone()[0], 0)
        for i in range(devices.MAX_PER_USER + 3):
            devices.create(self.conn, self.uid, PHONE, now=10_000 + i)
        self.assertEqual(len(devices.listing(self.conn, self.uid, now=20_000)), devices.MAX_PER_USER)
        stored = self.conn.execute("SELECT token_hash FROM devices LIMIT 1").fetchone()[0]
        self.assertEqual(len(stored), 64)  # only a hash is kept

    def test_names(self):
        self.assertEqual(devices.describe(PHONE), "Android phone, Chrome")
        self.assertEqual(devices.describe("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit Version/17.0 Mobile/15E148 Safari/604.1"), "iPhone, Safari")
        self.assertEqual(devices.describe(""), "Device")
        self.assertIsNone(devices.split_cookie("alpha.notanumber.secretsecretsecretsecret"))
        self.assertEqual(devices.split_cookie("alpha.7." + "s" * 30), ("alpha", 7, "s" * 30))


class DeviceHttpTests(ServerCase):
    def phone(self):
        c = self.client()
        status, _ = c.request("POST", "/api/login", {"institute": "alpha", "username": "teacher", "password": "pass-word-1", "keep": True},
                              headers={"User-Agent": PHONE})
        return c, status

    def setUp(self):
        super().setUp()
        self.info = seed("alpha", "AAA", self.days(200))
        seed("beta", "BBB", self.days(200))
        conn = tenancy.connect("alpha")
        conn.execute("DELETE FROM devices")  # seed() adds one for the isolation sweep; these tests count from none
        conn.commit()
        conn.close()

    def login_keep(self):
        from test_institutes import PASSWORD
        c = self.client()
        status, res = c.json("POST", "/api/login", {"institute": "alpha", "username": "teacher", "password": PASSWORD, "keep": True},
                             headers={"User-Agent": PHONE})
        self.assertEqual(status, 200, res)
        return c

    def test_keep_signed_in_after_the_session_ends(self):
        from test_institutes import PASSWORD
        plain = self.client()
        plain.login("alpha", "teacher")
        self.assertNotIn("did", plain.cookies)  # only when asked
        c = self.login_keep()
        first = c.cookies["did"]
        self.assertTrue(first.startswith("alpha."))
        del c.cookies["sid"]  # the 12-hour session ran out
        status, me = c.json("GET", "/api/me")
        self.assertEqual(me["user"]["username"], "teacher")
        self.assertIn("sid", c.cookies)
        self.assertNotEqual(c.cookies["did"], first)  # rotated
        status, mine = c.json("GET", "/api/my/devices")
        self.assertEqual([(d["name"], d["this_device"]) for d in mine["devices"]], [("Android phone, Chrome", True)])
        # someone copied the first cookie and uses it later
        conn = tenancy.connect("alpha")
        conn.execute("UPDATE devices SET rotated_at = rotated_at - 3600")
        conn.commit()
        conn.close()
        thief = self.client()
        thief.cookies["did"] = first
        self.assertEqual(thief.json("GET", "/api/me")[1]["user"], None)
        self.assertEqual(c.json("GET", "/api/my/devices")[0], 401)  # the device and its session are gone
        # a password change signs the other devices out, and keeps the one it was made on
        c = self.login_keep()
        other = self.login_keep()
        self.assertEqual(c.json("POST", "/api/password", {"current": PASSWORD, "new": "another-pass-9"})[0], 200)
        self.assertEqual(len(c.json("GET", "/api/my/devices")[1]["devices"]), 1)
        self.assertEqual(other.json("GET", "/api/my/devices")[0], 401)

    def test_device_cookie_stays_in_its_institute(self):
        c = self.login_keep()
        slug, dev, secret = c.cookies["did"].split(".", 2)
        other = self.client()
        other.cookies["did"] = f"beta.{dev}.{secret}"
        self.assertIsNone(other.json("GET", "/api/me")[1]["user"])
        hosted = self.client(host="beta.papers.test")
        server.BASE_DOMAIN = "papers.test"
        hosted.cookies["did"] = c.cookies["did"]
        self.assertIsNone(hosted.json("GET", "/api/me")[1].get("user"))  # alpha's device on beta's address

    def test_logout_admin_revoke_and_files(self):
        c = self.login_keep()
        admin = self.client()
        admin.login("alpha", "admin")
        conn = tenancy.connect("alpha")
        uid = conn.execute("SELECT id FROM users WHERE username = 'teacher'").fetchone()[0]
        printing.set_logo(conn, png())
        conn.commit()
        conn.close()
        status, over = admin.json("GET", "/api/admin/overview")
        self.assertEqual(next(u for u in over["users"] if u["id"] == uid)["devices"], 1)
        status, listed = admin.json("GET", f"/api/admin/users/{uid}/devices")
        dev = listed["devices"][0]["id"]
        self.assertEqual(c.json("GET", f"/api/admin/users/{uid}/devices")[0], 403)
        # a picture can start the new session too, and carries the new cookies
        del c.cookies["sid"]
        before = c.cookies["did"]
        self.assertEqual(c.request("GET", "/api/print/logo")[0], 200)
        self.assertIn("sid", c.cookies)
        self.assertNotEqual(c.cookies["did"], before)
        # read-only week: signing a device out still works
        self.set_licence("alpha", valid_until=self.days(-2))
        self.assertEqual(admin.json("DELETE", f"/api/admin/users/{uid}/devices/{dev}")[0], 200)
        self.assertEqual(c.json("GET", "/api/my/devices")[0], 401)
        self.set_licence("alpha", valid_until=self.days(200))
        # signing out forgets the device
        c = self.login_keep()
        self.assertEqual(c.json("POST", "/api/logout", {})[0], 200)
        self.assertNotIn("did", c.cookies)
        conn = tenancy.connect("alpha")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM devices WHERE revoked_at IS NULL").fetchone()[0], 0)
        conn.close()
        # a teacher cannot sign out someone else's device
        c = self.login_keep()
        other_admin_dev = admin.json("GET", f"/api/admin/users/{uid}/devices")[1]["devices"][0]["id"]
        t2 = self.client()
        t2.login("alpha", "admin")
        self.assertEqual(self.client().json("DELETE", f"/api/my/devices/{other_admin_dev}")[0], 401)
        self.assertEqual(t2.json("DELETE", f"/api/my/devices/{other_admin_dev}")[0], 404)  # not the admin's own

    def test_counts_endpoint_is_light(self):
        t, admin = self.client(), self.client()
        t.login("alpha", "teacher")
        admin.login("alpha", "admin")
        status, res = t.json("GET", f"/api/ws/{self.info['ws']}/paper-counts")
        self.assertEqual(status, 200)
        self.assertEqual(set(res), {"topics", "library", "taught", "materials", "error_bank"})  # taught: chapters each batch has finished
        self.assertTrue(res["topics"])
        self.assertNotIn("text", json.dumps(res))  # counts only, never question text
        self.assertEqual(admin.json("GET", f"/api/ws/{self.info['ws']}/paper-counts")[0], 200)  # the head admin may make papers


class AppFileTests(ServerCase):
    def test_manifest_service_worker_and_icons(self):
        c = self.client()
        status, raw = c.request("GET", "/manifest.webmanifest")
        self.assertEqual(status, 200)
        man = json.loads(raw)
        self.assertEqual((man["display"], man["scope"]), ("standalone", "/"))
        self.assertTrue(any(i["purpose"] == "maskable" for i in man["icons"]))
        for icon in man["icons"]:
            st, data = c.request("GET", icon["src"])
            self.assertEqual((st, data[:4]), (200, b"\x89PNG"))
        status, sw = c.request("GET", "/sw.js")
        sw = sw.decode()
        self.assertEqual(status, 200)
        self.assertNotIn("__SHELL_VERSION__", sw)
        self.assertIn("if (url.pathname.startsWith('/api/')) return;", sw)  # API answers are never cached
        version = sw.split("const VERSION = '")[1][:16]
        self.assertEqual(version, server.shell_version())
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", self.port)
        conn.request("GET", "/manifest.webmanifest")
        res = conn.getresponse()
        res.read()
        self.assertEqual(res.getheader("Content-Type"), "application/manifest+json")
        self.assertIn("worker-src 'self'", res.getheader("Content-Security-Policy"))
        conn.close()
        status, page = c.request("GET", "/")
        self.assertIn(b'rel="manifest"', page)


if __name__ == "__main__":
    unittest.main()
