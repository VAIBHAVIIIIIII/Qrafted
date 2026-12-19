"""People page: pausing an account instead of deleting it."""
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import db  # noqa: E402
import server  # noqa: E402
from test_roles import Ctx, make_institute  # noqa: E402


class PauseTests(unittest.TestCase):
    def setUp(self):
        self.w = make_institute(2)
        c = self.conn = self.w["conn"]
        self.t1 = db.create_user(c, "t1", "Teacher One", "pass-word-1", "teacher")
        c.execute("INSERT INTO sessions (token, user_id, created_at) VALUES (?, ?, ?)", (db.token_hash("tok"), self.t1, time.time()))
        self.admin = {"id": self.w["admin"], "role": "admin"}

    def edit(self, uid, body, user=None):
        return server.admin_edit_user(Ctx(self.conn, user or self.admin, body), str(uid))

    def paused(self, uid):
        return {u["id"]: u["paused"] for u in server.admin_overview(Ctx(self.conn, self.admin))["users"]}[uid]

    def test_pausing_signs_them_out_and_turning_back_on_lets_them_in(self):
        self.assertIsNotNone(server.current_user(self.conn, "tok"))
        self.edit(self.t1, {"paused": True})
        self.assertTrue(self.paused(self.t1))
        self.assertIsNone(server.current_user(self.conn, "tok"))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM sessions WHERE user_id = ?", (self.t1,)).fetchone()[0], 0)
        self.edit(self.t1, {"paused": False})
        self.assertFalse(self.paused(self.t1))
        self.conn.execute("INSERT INTO sessions (token, user_id, created_at) VALUES (?, ?, ?)", (db.token_hash("tok2"), self.t1, time.time()))
        self.assertIsNotNone(server.current_user(self.conn, "tok2"))

    def test_a_paused_session_that_was_left_behind_does_not_work(self):
        self.conn.execute("UPDATE users SET paused = 1 WHERE id = ?", (self.t1,))
        self.assertIsNone(server.current_user(self.conn, "tok"))

    def test_nobody_pauses_their_own_account(self):
        with self.assertRaises(server.ApiError):
            self.edit(self.w["admin"], {"paused": True})


if __name__ == "__main__":
    unittest.main()
