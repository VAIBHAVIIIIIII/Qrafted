"""Hardening of Dec 19 2026: a classmate can't lock a student out of signing in, Cloudflare's real visitor address is
used only for requests that really came from Cloudflare, and the shared default password needs a date of birth."""
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import cbt  # noqa: E402
import ratelimit  # noqa: E402
import tenancy  # noqa: E402
from test_institutes import ServerCase, seed  # noqa: E402


class ClientAddressTests(unittest.TestCase):
    ENV = {"QRAFTED_TRUST_PROXY": "1", "QRAFTED_CLOUDFLARE": "1"}

    def test_cloudflare_visitor_is_used_only_when_the_request_came_from_cloudflare(self):
        with mock.patch.dict(os.environ, self.ENV):
            # Caddy saw a Cloudflare address, Cloudflare named the visitor
            self.assertEqual(ratelimit.client_ip("127.0.0.1", "173.245.48.5", "9.9.9.9"), "9.9.9.9")
            self.assertEqual(ratelimit.client_ip("127.0.0.1", "6.6.6.6, 104.16.0.1", "2001:db8::5"), "2001:db8::5")
            self.assertEqual(ratelimit.client_ip("::1", "2606:4700::1", "9.9.9.9"), "9.9.9.9")
            # not from Cloudflare: the header is only something the visitor typed
            self.assertEqual(ratelimit.client_ip("127.0.0.1", "8.8.8.8", "9.9.9.9"), "8.8.8.8")
            # a bad header falls back to the address Caddy saw
            self.assertEqual(ratelimit.client_ip("127.0.0.1", "173.245.48.5", "not-an-ip"), "173.245.48.5")
            self.assertEqual(ratelimit.client_ip("127.0.0.1", "173.245.48.5", None), "173.245.48.5")
            # a request that does not come from this machine is never trusted
            self.assertEqual(ratelimit.client_ip("203.0.113.5", "173.245.48.5", "9.9.9.9"), "203.0.113.5")

    def test_switched_off_by_default(self):
        with mock.patch.dict(os.environ, {"QRAFTED_TRUST_PROXY": "1"}):
            os.environ.pop("QRAFTED_CLOUDFLARE", None)
            self.assertEqual(ratelimit.client_ip("127.0.0.1", "173.245.48.5", "9.9.9.9"), "173.245.48.5")


class StudentCaseBase(ServerCase):
    def setUp(self):
        super().setUp()
        seed("aaa", "AAA", self.days(300))
        conn = tenancy.connect("aaa")
        self.batch = conn.execute("SELECT id FROM batches").fetchone()[0]
        conn.close()
        self.admin = self.client()
        self.assertEqual(self.admin.login("aaa", "admin")[0], 200)

    def student_login(self, roll, password, dob="", ip=None):
        kid = self.client()
        headers = {"X-Forwarded-For": ip} if ip else None
        st, out = kid.json("POST", "/api/cbt/s/login",
                           {"institute": "aaa", "roll": roll, "password": password, "dob": dob}, headers=headers)
        return st, out


class StudentLockoutTests(StudentCaseBase):
    def test_a_classmate_guessing_does_not_block_the_real_student(self):
        with mock.patch.dict(os.environ, {"QRAFTED_TRUST_PROXY": "1"}), \
                mock.patch.object(ratelimit, "SLOW_SECONDS", 0), mock.patch("time.sleep"):
            st, out = self.admin.json("POST", "/api/admin/students", {"batch_id": self.batch, "text": "S9, Ira, real-pass-9"})
            self.assertEqual(st, 200, out)
            codes = [self.student_login("S9", f"guess-{i}", ip="6.6.6.6")[0] for i in range(13)]
            self.assertEqual(codes[:10], [401] * 10)
            self.assertEqual(set(codes[10:]), {429})  # the guesser's own address is blocked...
            st, out = self.student_login("S9", "real-pass-9", ip="7.7.7.7")
            self.assertEqual(st, 200, out)  # ...and the real student, from another address, still signs in


class DefaultPasswordDobTests(StudentCaseBase):
    def setUp(self):
        super().setUp()
        st, _ = self.admin.json("PUT", "/api/admin/students/default-password", {"password": "batch-pass"})
        self.assertEqual(st, 200)

    def test_new_students_on_the_shared_password_need_a_date_of_birth(self):
        st, out = self.admin.json("POST", "/api/admin/students", {"batch_id": self.batch, "text": "S7, Gita"})
        self.assertEqual(st, 400)
        self.assertIn("date of birth", out["error"])
        st, out = self.admin.json("POST", "/api/admin/students", {"batch_id": self.batch, "text": "S7, Gita, 2008-07-07"})
        self.assertEqual(st, 200, out)
        # their own password needs no date
        st, out = self.admin.json("POST", "/api/admin/students", {"batch_id": self.batch, "text": "S8, Hari, hari-own-8"})
        self.assertEqual(st, 200, out)

    def test_giving_a_batch_the_shared_password_needs_every_date(self):
        self.admin.json("POST", "/api/admin/students", {"batch_id": self.batch, "text": "S8, Hari, hari-own-8"})
        st, out = self.admin.json("POST", f"/api/admin/batches/{self.batch}/default-password")
        self.assertEqual(st, 400)
        self.assertIn("no date of birth", out["error"])
        conn = tenancy.connect("aaa")  # nobody was changed
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM students WHERE must_change = 1").fetchone()[0], 0)
        conn.close()

    def test_a_student_already_on_the_shared_password_without_a_date_cannot_sign_in(self):
        self.admin.json("POST", "/api/admin/students", {"batch_id": self.batch, "text": "S8, Hari, hari-own-8"})
        conn = tenancy.connect("aaa")
        salt, digest = cbt.default_password(conn)
        conn.execute("UPDATE students SET pw_salt = ?, pw_hash = ?, must_change = 1 WHERE roll = 'S8'", (salt, digest))
        conn.commit()
        conn.close()
        st, out = self.student_login("S8", "batch-pass")
        self.assertEqual(st, 403)
        self.assertIn("date of birth", out["error"])
        # the institute adds the date: now the right date and the shared password work
        conn = tenancy.connect("aaa")
        sid = conn.execute("SELECT id FROM students WHERE roll = 'S8'").fetchone()[0]
        conn.close()
        self.assertEqual(self.admin.json("PUT", f"/api/admin/students/{sid}", {"dob": "2008-08-08"})[0], 200)
        self.assertEqual(self.student_login("S8", "batch-pass", "2008-08-08")[0], 200)
        self.assertEqual(self.student_login("S8", "batch-pass", "2008-08-09")[0], 401)  # a wrong date still fails


if __name__ == "__main__":
    unittest.main()
