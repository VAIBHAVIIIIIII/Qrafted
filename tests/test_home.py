"""The start pages: what the teacher and admin homes are built from (own sections, who makes each subject, papers
waiting for review)."""
import json
import os
import sys
import unittest
from datetime import date, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import control  # noqa: E402
import exams  # noqa: E402
import server  # noqa: E402
from test_roles import Ctx, make_institute  # noqa: E402


class HomeTests(unittest.TestCase):
    def setUp(self):
        self.w = make_institute(4)
        c = self.conn = self.w["conn"]
        c.execute("INSERT INTO users (username, name, role, pw_salt, pw_hash) VALUES ('t1', 'Teacher One', 'teacher', '', '')")
        c.execute("INSERT INTO users (username, name, role, pw_salt, pw_hash) VALUES ('ea', 'Exam Admin', 'teacher', '', '')")
        self.t1 = c.execute("SELECT id FROM users WHERE username = 't1'").fetchone()[0]
        self.ea = c.execute("SELECT id FROM users WHERE username = 'ea'").fetchone()[0]
        c.execute("INSERT INTO exam_admins (user_id, exam) VALUES (?, 'JEE_MAIN')", (self.ea,))
        c.execute("INSERT INTO grants (user_id, workspace_id, perm) VALUES (?, ?, 'generate')", (self.t1, self.w["bank"]))
        day = (date.today() + timedelta(days=3)).isoformat()
        self.exam = exams.create_exam(c, "Unit test", day, [self.w["a"]], self.w["tpl"], [self.w["bank"]])
        c.commit()

    def sections(self, uid, query=None):
        return server.my_exams(Ctx(self.conn, {"id": uid, "role": "teacher"}, query=query))["sections"]

    def test_own_sections_leave_out_what_an_exam_admin_only_could_make(self):
        self.assertEqual(len(self.sections(self.ea)), 1)                    # the exam admin may make it
        self.assertEqual(self.sections(self.ea, {"own": ["1"]}), [])        # but it was not given to them
        self.assertEqual(len(self.sections(self.t1, {"own": ["1"]})), 1)    # the teacher was given it

    def test_makers_are_the_teachers_given_the_subject_not_the_exam_admins(self):
        sec = exams.exam_json(self.conn, exams.exam_row(self.conn, self.exam))["sections"][0]
        self.assertEqual(sec["makers"], ["Teacher One"])
        self.assertIn("Exam Admin", sec["teacher"])  # the older field still names everyone who may make it

    def test_papers_waiting_for_review_are_counted_per_bank(self):
        c = self.conn
        row = c.execute(server.WS_SELECT + " WHERE w.id = ?", (self.w["bank"],)).fetchone()
        self.assertEqual(server.workspace_json(c, row, False)["papers_review"], 0)
        c.execute("INSERT INTO papers (workspace_id, title, status, review_state, created_at, spec, topic_ids, seed) VALUES (?, 'P', 'draft', 'pending', 0, '{}', '[]', 1)", (self.w["bank"],))
        c.execute("INSERT INTO papers (workspace_id, title, status, review_state, created_at, spec, topic_ids, seed) VALUES (?, 'Q', 'final', 'approved', 0, '{}', '[]', 1)", (self.w["bank"],))
        self.assertEqual(server.workspace_json(c, row, False)["papers_review"], 1)

    def test_bank_home_shows_stock_next_exam_and_this_week(self):
        c, bank = self.conn, self.w["bank"]
        head = {"id": self.w["admin"], "role": "admin"}
        home = server.ws_home(Ctx(c, head), bank)
        st = home["stock"]
        self.assertEqual(st["totals"], {"fresh": 8, "used": 0, "set_aside": 0})
        self.assertEqual(sum(st["types"]["mcq_single"]["levels"].values()), 8)
        self.assertEqual((st["thin_count"], st["topics"]), (2, 2))        # 4 questions each, fewer than 10
        self.assertEqual([t["questions"] for t in st["thin_topics"]], [4, 4])
        self.assertEqual((home["activity"]["added_total"], home["activity"]["papers_total"]), (8, 0))
        ne = home["next_exam"]
        days = (date.fromisoformat(ne["exam_date"]) - control.today_ist()).days   # the server counts days in IST
        self.assertEqual((ne["name"], ne["days_left"], ne["stage"], ne["batch"]), ("Unit test", days, "none", "JEE A"))
        sec = ne["section_id"]
        pid = c.execute("INSERT INTO papers (workspace_id, title, status, review_state, spec, topic_ids, seed, exam_section_id, created_by) "
                        "VALUES (?, 'Unit test paper', 'draft', 'pending', '{}', '[]', 1, ?, ?)", (bank, sec, self.t1)).lastrowid
        home = server.ws_home(Ctx(c, head), bank)
        self.assertEqual((home["next_exam"]["stage"], home["next_exam"]["paper_id"]), ("review", pid))
        self.assertEqual(home["activity"]["papers"][0]["by"], "Teacher One")
        self.assertEqual(home["activity"]["papers_review"], 1)
        c.execute("UPDATE papers SET review_state = 'returned' WHERE id = ?", (pid,))
        self.assertEqual(server.ws_home(Ctx(c, head), bank)["next_exam"]["stage"], "returned")
        c.execute("UPDATE exam_sections SET paper_id = ? WHERE id = ?", (pid, sec))
        self.assertEqual(server.ws_home(Ctx(c, head), bank)["next_exam"]["stage"], "final")

    def test_bank_home_keeps_the_questions_from_people_who_only_print(self):
        c, bank = self.conn, self.w["bank"]
        c.execute("INSERT INTO users (username, name, role, pw_salt, pw_hash) VALUES ('pr', 'Printer', 'teacher', '', '')")
        pr = c.execute("SELECT id FROM users WHERE username = 'pr'").fetchone()[0]
        with self.assertRaises(Exception):
            server.ws_home(Ctx(c, {"id": pr, "role": "teacher"}), bank)   # no permission on the bank
        c.execute("INSERT INTO grants (user_id, workspace_id, perm) VALUES (?, ?, 'print')", (pr, bank))
        home = server.ws_home(Ctx(c, {"id": pr, "role": "teacher"}), bank)
        self.assertIsNone(home["stock"])
        self.assertEqual(home["next_exam"]["name"], "Unit test")

    def test_papers_page_lists_every_reachable_bank_and_only_finals_for_printers(self):
        c, bank = self.conn, self.w["bank"]
        for title, status in (("Draft one", "draft"), ("Final one", "final")):
            c.execute("INSERT INTO papers (workspace_id, title, status, spec, topic_ids, seed) VALUES (?, ?, ?, '{}', '[]', 1)",
                      (bank, title, status))
        head = {"id": self.w["admin"], "role": "admin"}
        self.assertEqual([p["title"] for p in server.all_papers(Ctx(c, head))["papers"]], ["Final one", "Draft one"])
        c.execute("INSERT INTO users (username, name, role, pw_salt, pw_hash) VALUES ('pp', 'Printer', 'teacher', '', '')")
        pr = c.execute("SELECT id FROM users WHERE username = 'pp'").fetchone()[0]
        self.assertEqual(server.all_papers(Ctx(c, {"id": pr, "role": "teacher"}))["papers"], [])
        c.execute("INSERT INTO grants (user_id, workspace_id, perm) VALUES (?, ?, 'print')", (pr, bank))
        self.assertEqual([p["title"] for p in server.all_papers(Ctx(c, {"id": pr, "role": "teacher"}))["papers"]], ["Final one"])
        self.assertEqual(server.all_papers(Ctx(c, head, query={"ws": ["999"]}))["papers"], [])


if __name__ == "__main__":
    unittest.main()
