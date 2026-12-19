"""The monthly test cap: finished tests per exam per month, set per institute by the platform owner."""
import os
import shutil
import sys
import tempfile
import unittest
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import control  # noqa: E402
import db  # noqa: E402
import engine  # noqa: E402
import server  # noqa: E402
import tenancy  # noqa: E402
from test_roles import make_institute  # noqa: E402


class CapCase(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp()
        tenancy.configure(self.data)
        self.cc = control.connect()
        control.init(self.cc)
        control.add_institute(self.cc, "capco", "Cap Classes", "2030-01-01", ["JEE_MAIN"])
        self.cc.commit()

    def tearDown(self):
        self.cc.close()
        tenancy.configure(None)
        shutil.rmtree(self.data, ignore_errors=True)

    def cap(self, value):
        control.update_licence(self.cc, "capco", {"paper_cap": value})
        self.cc.commit()


class ControlCapTests(CapCase):
    def test_new_institutes_start_at_twenty_and_the_owner_changes_it(self):
        inst = control.institute(self.cc, "capco")
        self.assertEqual(inst["settings"]["paper_cap"], control.DEFAULT_PAPER_CAP)
        self.cap("35")
        self.assertEqual(control.institute(self.cc, "capco")["settings"]["paper_cap"], 35)
        self.cap("")  # empty: no limit
        self.assertIsNone(control.institute(self.cc, "capco")["settings"]["paper_cap"])
        self.cap(0)  # 0: no limit too
        self.assertIsNone(control.institute(self.cc, "capco")["settings"]["paper_cap"])
        with self.assertRaises(control.ControlError):
            self.cap("many")
        with self.assertRaises(control.ControlError):
            self.cap(-3)
        actions = [h["detail"].get("paper_cap", "-") for h in control.licence_history(self.cc, "capco")]
        self.assertIn(35, actions)

    def test_the_cap_counts_tests_per_exam_per_month(self):
        self.cap(2)
        day = date(2027, 1, 10)
        for unit in ("paper:1", "test:7"):
            control.check_test_cap(self.cc, "capco", "JEE_MAIN", unit, today=day)
            control.record_test(self.cc, "capco", "JEE_MAIN", unit, today=day)
        # a third test this month is refused, with the exam named
        with self.assertRaises(control.ControlError) as caught:
            control.check_test_cap(self.cc, "capco", "JEE_MAIN", "paper:9", today=day)
        self.assertIn("2 finished tests for JEE Main", str(caught.exception))
        # another subject paper of a test already counted goes through, and counts no more
        control.check_test_cap(self.cc, "capco", "JEE_MAIN", "test:7", today=day)
        control.record_test(self.cc, "capco", "JEE_MAIN", "test:7", today=day)
        # another exam has its own count, and next month starts again
        control.check_test_cap(self.cc, "capco", "NEET", "paper:9", today=day)
        control.check_test_cap(self.cc, "capco", "JEE_MAIN", "paper:9", today=date(2027, 2, 1))
        tm = control.tests_month(self.cc, control._iid(self.cc, "capco"), 2, today=day)
        self.assertEqual((tm["month"], tm["exams"], tm["near"]), ("2027-01", {"JEE_MAIN": 2}, ["JEE_MAIN"]))

    def test_no_cap_means_no_limit(self):
        self.cap("")
        for i in range(30):
            control.check_test_cap(self.cc, "capco", "JEE_MAIN", f"paper:{i}")
            control.record_test(self.cc, "capco", "JEE_MAIN", f"paper:{i}")

    def test_institutes_from_before_the_cap_get_no_limit(self):
        self.cc.execute("ALTER TABLE licences DROP COLUMN paper_cap")
        self.cc.commit()
        control.init(self.cc)
        self.assertIsNone(control.institute(self.cc, "capco")["settings"]["paper_cap"])


class FinalizeCapTests(CapCase):
    def setUp(self):
        super().setUp()
        self.w = make_institute(20)
        c = self.conn = self.w["conn"]
        self.maker = db.create_user(c, "maker", "Maker", "pass-word-1", "teacher")
        self.rev = db.create_user(c, "rev", "Reviewer", "pass-word-1", "teacher")
        c.execute("INSERT INTO grants (user_id, workspace_id, perm) VALUES (?, ?, 'generate')", (self.maker, self.w["bank"]))
        c.execute("INSERT INTO grants (user_id, workspace_id, perm) VALUES (?, ?, 'review_papers')", (self.rev, self.w["bank"]))
        c.commit()

    def ctx(self, body):
        return server.Ctx(self.conn, {"id": self.rev, "role": "teacher", "name": "Reviewer"}, body, {},
                          institute={"slug": "capco", "licence": {"exams": ["JEE_MAIN"], "state": "active"}})

    def approve(self, seed):
        pid = engine.generate_paper(self.conn, self.w["bank"], self.w["tpl"], self.w["topics"], {}, f"P{seed}", seed=seed,
                                    batch_ids=[self.w["a"]], created_by=self.maker)
        self.conn.execute("UPDATE papers SET review_state = 'pending' WHERE id = ?", (pid,))
        self.conn.commit()
        ctx = self.ctx({"action": "approve"})
        try:
            server.paper_review(ctx, str(pid))
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            raise
        server.Handler.count_test(*ctx.count_test)  # what the request handler does once the paper is saved
        return pid

    def test_approving_past_the_cap_is_refused_and_the_paper_stays_a_draft(self):
        self.cap(2)
        self.approve(1)
        self.approve(2)
        with self.assertRaises(server.ApiError) as caught:
            self.approve(3)
        self.assertEqual(caught.exception.status, 403)
        self.assertIn("limit of 2", str(caught.exception))
        statuses = [r[0] for r in self.conn.execute("SELECT status FROM papers ORDER BY id")]
        self.assertEqual(statuses, ["final", "final", "draft"])
        tm = control.institute(self.cc, "capco")["tests_month"]
        self.assertEqual(tm["exams"], {"JEE_MAIN": 2})
        self.cap(5)  # the owner raises it: the paper can be finalized now
        pid = self.conn.execute("SELECT id FROM papers WHERE status = 'draft'").fetchone()[0]
        ctx = self.ctx({"action": "approve"})
        server.paper_review(ctx, str(pid))
        self.conn.commit()
        self.assertEqual(self.conn.execute("SELECT status FROM papers WHERE id = ?", (pid,)).fetchone()[0], "final")


if __name__ == "__main__":
    unittest.main()
