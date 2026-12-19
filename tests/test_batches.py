"""Dec 2026: Banks and batches. Batches tagged with several exams, added several at once and renamed; the batch
cards (students, next exam, last online test); and an exam's missing question banks made in one press."""
import os
import sys
import unittest
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import batches  # noqa: E402
import cbt  # noqa: E402
import db  # noqa: E402
import exams  # noqa: E402
import server  # noqa: E402
from test_roles import Ctx, make_institute  # noqa: E402


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.w = make_institute(n=0)
        c = self.c = self.w["conn"]
        self.head = {"id": self.w["admin"], "role": "admin", "name": "Admin"}
        self.jee = dict(c.execute("SELECT * FROM users WHERE id = ?", (db.create_user(c, "jee", "Jee Admin", "pw-123456", "teacher"),)).fetchone())
        self.neet = dict(c.execute("SELECT * FROM users WHERE id = ?", (db.create_user(c, "neet", "Neet Admin", "pw-123456", "teacher"),)).fetchone())
        c.execute("INSERT INTO exam_admins (user_id, exam) VALUES (?, 'JEE_MAIN')", (self.jee["id"],))
        c.execute("INSERT INTO exam_admins (user_id, exam) VALUES (?, 'NEET')", (self.neet["id"],))

    def test_add_several_batches_with_tags_and_skip_ones_that_exist(self):
        r = server.admin_add_batch(Ctx(self.c, self.jee, {"names": "JEE C\nJEE D\njee a\n", "exams": ["JEE_MAIN"]}))
        self.assertEqual([b["name"] for b in r["added"]], ["JEE C", "JEE D"])
        self.assertEqual(r["skipped"], ["jee a"])
        t = batches.tags(self.c)
        self.assertEqual(t[r["added"][0]["id"]], ["JEE_MAIN"])
        with self.assertRaises(server.ApiError):  # an exam admin can't add batches to another exam
            server.admin_add_batch(Ctx(self.c, self.jee, {"names": "NEET X", "exams": ["NEET"]}))
        with self.assertRaises(server.ApiError):  # the older single-batch form still works, and still refuses doubles
            server.admin_add_batch(Ctx(self.c, self.jee, {"name": "JEE C", "exam": "JEE_MAIN"}))

    def test_tags_let_another_exams_admin_see_the_batch_but_not_change_it(self):
        a = self.w["a"]
        self.assertNotIn(a, server.visible_batches(Ctx(self.c, self.neet)))
        server.admin_edit_batch(Ctx(self.c, self.head, {"exams": ["JEE_MAIN", "NEET"]}), str(a))
        self.assertEqual(batches.tags(self.c)[a], ["JEE_MAIN", "NEET"])
        self.assertIn(a, server.visible_batches(Ctx(self.c, self.neet)))
        self.assertNotIn(a, server.visible_batches(Ctx(self.c, self.neet), write=True))
        with self.assertRaises(server.ApiError):  # renaming stays with the batch's main exam
            server.admin_edit_batch(Ctx(self.c, self.neet, {"name": "Mine now"}), str(a))
        # the JEE admin can't remove the NEET tag, only their own changes
        with self.assertRaises(server.ApiError):
            server.admin_edit_batch(Ctx(self.c, self.jee, {"exams": ["JEE_MAIN"]}), str(a))
        server.admin_edit_batch(Ctx(self.c, self.jee, {"name": "JEE 12th A"}), str(a))
        self.assertEqual(self.c.execute("SELECT name FROM batches WHERE id = ?", (a,)).fetchone()[0], "JEE 12th A")
        with self.assertRaises(server.ApiError):
            server.admin_edit_batch(Ctx(self.c, self.jee, {"name": "JEE B"}), str(a))
        # the overview and the batch picker carry the tags
        ov = server.admin_overview(Ctx(self.c, self.neet))
        self.assertEqual([b["exams"] for b in ov["batches"] if b["id"] == a], [["JEE_MAIN", "NEET"]])
        self.assertIn("exam_subjects", ov)
        # the schedule sheet of the NEET admin lists the tagged batch
        self.assertIn("JEE 12th A", [r[0] for r in self.c.execute(
            "SELECT name FROM batches b WHERE exam = ? OR exam = '' OR EXISTS (SELECT 1 FROM batch_exams x "
            "WHERE x.batch_id = b.id AND x.exam = ?)", ("NEET", "NEET"))])

    def test_cards_show_students_next_exam_and_last_online_test(self):
        c, a = self.c, self.w["a"]
        exams.create_exam(c, "Unit 5", "2099-01-15", [a], self.w["tpl"], [self.w["bank"]], today=date(2098, 12, 1))
        cbt.add_students(c, a, [{"roll": "101", "name": "Asha"}, {"roll": "102", "name": "Bilal"}, {"roll": "103", "name": "Chitra"}])
        test = c.execute("INSERT INTO cbt_tests (domain, name, starts_at, duration_min, max_marks, fig_secret, copied_at) "
                         "VALUES ('JEE_MAIN', 'Online 1', 100, 180, 300, 'x', 100)").lastrowid
        c.execute("INSERT INTO cbt_test_batches (test_id, batch_id) VALUES (?, ?)", (test, a))
        for sid, score in zip([r[0] for r in c.execute("SELECT id FROM students WHERE batch_id = ? ORDER BY roll", (a,))][:2], (120, 200)):
            c.execute("INSERT INTO cbt_attempts (test_id, student_id, started_at, item_order, submitted_at, score) VALUES (?, ?, 1, '[]', 2, ?)",
                      (test, sid, score))
        res = server.admin_batch_cards(Ctx(c, self.jee))
        card = next(x for x in res["batches"] if x["id"] == a)
        self.assertEqual((card["students"], card["upcoming"], card["can_edit"]), (3, 1, True))
        self.assertEqual(card["next_exam"]["name"], "Unit 5")
        self.assertEqual([s["name"] for s in card["sample"]], ["Asha", "Bilal", "Chitra"])
        self.assertEqual((card["last_test"]["taken"], card["last_test"]["average"], card["last_test"]["top"]), (2, 160.0, 200))
        self.assertEqual(server.admin_batch_cards(Ctx(c, self.neet))["batches"], [])  # not theirs
        # a batch with students or online tests is kept
        with self.assertRaises(server.ApiError):
            server.admin_delete_batch(Ctx(c, self.head), str(a))

    def test_student_profile_groups_marks_by_exam_and_type_with_a_trend(self):
        import json
        import secrets
        c, a = self.c, self.w["a"]
        cbt.add_students(c, a, [{"roll": "101", "name": "Asha"}, {"roll": "102", "name": "Bilal"}])
        asha, bilal = [r[0] for r in c.execute("SELECT id FROM students WHERE batch_id = ? ORDER BY roll", (a,))]
        layout = json.dumps({"subjects": ["Physics", "Chemistry"], "sections": [
            {"subject": "Physics", "name": "A", "marks": 4}, {"subject": "Chemistry", "name": "B", "marks": 4}]})

        def online(name, day, typ, asha_marks, bilal_score):
            ex = c.execute("INSERT INTO exams (name, exam_date, batch_id, template_id, test_type) VALUES (?, ?, ?, ?, ?)",
                           (name, "2098-01-%02d" % day, a, self.w["tpl"], typ)).lastrowid
            t = c.execute("INSERT INTO cbt_tests (exam_id, domain, name, starts_at, duration_min, layout, max_marks, fig_secret, copied_at) "
                          "VALUES (?, 'JEE_MAIN', ?, ?, 180, ?, 8, ?, 1)", (ex, name, 1000 + day * 86400, layout, secrets.token_hex(8))).lastrowid
            c.execute("INSERT INTO cbt_test_batches (test_id, batch_id) VALUES (?, ?)", (t, a))
            ids = [c.execute("INSERT INTO cbt_items (test_id, pos, section, unit, qtype, public, answer) VALUES (?, ?, ?, '', 'single', '{}', 'A')",
                             (t, i, i)).lastrowid for i in range(2)]
            if asha_marks is not None:
                marks = {str(ids[0]): [asha_marks[0], "correct" if asha_marks[0] else "wrong"], str(ids[1]): [asha_marks[1], "correct" if asha_marks[1] else "wrong"]}
                c.execute("INSERT INTO cbt_attempts (test_id, student_id, started_at, item_order, submitted_at, score, marks) VALUES (?, ?, 1, '[]', 2, ?, ?)",
                          (t, asha, sum(asha_marks), json.dumps(marks)))
            c.execute("INSERT INTO cbt_attempts (test_id, student_id, started_at, item_order, submitted_at, score) VALUES (?, ?, 1, '[]', 2, ?)", (t, bilal, bilal_score))
        online("Weekly 1", 1, "Weekly test", (0, 0), 4)
        online("Weekly 2", 2, "Weekly test", (4, 0), 4)
        online("Weekly 3", 3, "Weekly test", None, 4)  # Asha was absent
        online("Weekly 4", 4, "Weekly test", (4, 4), 4)
        online("Mock 1", 5, "Full mock", (4, 0), 8)
        prof = server.admin_student_profile(Ctx(c, self.jee), str(asha))
        self.assertEqual((prof["student"]["name"], prof["taken"], prof["missed"]), ("Asha", 4, 1))
        weekly = next(g for g in prof["groups"] if g["test_type"] == "Weekly test")
        self.assertEqual([t["percent"] for t in weekly["tests"]], [0.0, 50.0, None, 100.0])
        self.assertEqual((weekly["taken"], weekly["missed"], weekly["average"], weekly["best"]), (3, 1, 50.0, 100.0))
        self.assertEqual(weekly["trend"]["way"], "up")
        self.assertEqual(weekly["tests"][3]["subjects"], [{"subject": "Physics", "score": 4, "max": 4.0}, {"subject": "Chemistry", "score": 4, "max": 4.0}])
        self.assertEqual(weekly["tests"][1]["rank"], 1)  # tied with Bilal at 4 of 8
        mock = next(g for g in prof["groups"] if g["test_type"] == "Full mock")
        self.assertEqual((mock["tests"][0]["rank"], mock["tests"][0]["batch_average"]), (2, 6.0))
        self.assertEqual([x["subject"] for x in prof["subjects"]], ["Physics", "Chemistry"])  # stronger first
        with self.assertRaises(server.ApiError):  # another exam's admin
            server.admin_student_profile(Ctx(c, self.neet), str(asha))
        self.assertEqual((mock["tests"][0]["batch_rank"], mock["tests"][0]["percentile"]), (2, 25.0))
        self.assertEqual(mock["tests"][0]["batch_subjects"], {"Physics": 50.0, "Chemistry": 0.0})  # Bilal left his blank
        self.assertEqual([t["name"] for t in prof["tests"]], ["Weekly 1", "Weekly 2", "Weekly 3", "Weekly 4", "Mock 1"])
        self.assertEqual(prof["subjects"][0]["batch_percent"], 33.3)
        with self.assertRaises(server.ApiError):
            server.admin_student_profile(Ctx(c, self.jee), "99999")

    def test_paper_test_marks_show_in_the_profile_and_check_their_numbers(self):
        c, a = self.c, self.w["a"]
        cbt.add_students(c, a, [{"roll": "101", "name": "Asha"}, {"roll": "102", "name": "Bilal"}, {"roll": "103", "name": "Chitra"}])
        asha, bilal, chitra = [r[0] for r in c.execute("SELECT id FROM students WHERE batch_id = ? ORDER BY roll", (a,))]
        body = {"name": "Unit test 1", "held_on": "2026-01-10", "domain": "JEE_MAIN", "test_type": "Unit test",
                "subjects": [{"subject": "Physics", "max": 40}, {"subject": "Maths", "max": 60}],
                "marks": {str(asha): {"Physics": 30, "Maths": "45.5"}, str(bilal): {"Physics": 10, "Maths": 20}, str(chitra): None}}
        r = server.admin_add_paper_test(Ctx(c, self.jee, body), str(a))
        self.assertEqual((r["tests"][0]["entered"], r["tests"][0]["max_marks"], r["tests"][0]["average"]), (2, 100, 52.8))
        got = server.admin_paper_test(Ctx(c, self.jee), str(r["id"]))
        self.assertEqual(got["marks"][str(asha)], {"Physics": 30, "Maths": 45.5})
        prof = server.admin_student_profile(Ctx(c, self.jee), str(asha))
        t = prof["tests"][0]
        self.assertEqual((t["kind"], t["test_type"], t["score"], t["percent"], t["batch_rank"], t["batch_average"]),
                         ("paper", "Unit test", 75.5, 75.5, 1, 52.8))
        self.assertEqual(t["subjects"], [{"subject": "Physics", "score": 30, "max": 40}, {"subject": "Maths", "score": 45.5, "max": 60}])
        self.assertEqual(t["batch_subjects"], {"Physics": 50.0, "Maths": 54.6})
        self.assertTrue(server.admin_student_profile(Ctx(c, self.jee), str(chitra))["tests"][0]["absent"])
        bad = dict(body, marks={str(asha): {"Physics": 41, "Maths": 1}})
        with self.assertRaises(server.ApiError):  # more than the maximum
            server.admin_add_paper_test(Ctx(c, self.jee, bad), str(a))
        with self.assertRaises(server.ApiError):  # a blank mark is neither a mark nor absent
            server.admin_add_paper_test(Ctx(c, self.jee, dict(body, marks={str(asha): {"Physics": 3}})), str(a))
        with self.assertRaises(server.ApiError):  # not held yet
            server.admin_add_paper_test(Ctx(c, self.jee, dict(body, held_on="2099-01-01")), str(a))
        with self.assertRaises(server.ApiError):  # the NEET admin can't enter marks for a JEE batch
            server.admin_add_paper_test(Ctx(c, self.neet, dict(body, domain="NEET")), str(a))
        # a total only: no subject lines in the profile, and editing replaces the marks
        server.admin_edit_paper_test(Ctx(c, self.jee, dict(body, subjects=[{"subject": "Total", "max": 100}],
                                                             marks={str(asha): {"Total": 60}})), str(r["id"]))
        t = server.admin_student_profile(Ctx(c, self.jee), str(asha))["tests"][0]
        self.assertEqual((t["score"], t["subjects"], t["batch_taken"]), (60, [], 1))
        server.admin_delete_paper_test(Ctx(c, self.jee), str(r["id"]))
        self.assertEqual(server.admin_student_profile(Ctx(c, self.jee), str(asha))["tests"], [])

    def test_student_review_permission_is_given_by_the_owner_or_the_exam_admin(self):
        c, a = self.c, self.w["a"]
        cbt.add_students(c, a, [{"roll": "101", "name": "Asha"}])
        asha = c.execute("SELECT id FROM students WHERE batch_id = ?", (a,)).fetchone()[0]
        t = dict(c.execute("SELECT * FROM users WHERE id = ?", (db.create_user(c, "teach", "Teacher", "pw-123456", "teacher"),)).fetchone())
        with self.assertRaises(server.ApiError):  # a teacher without the permission
            server.admin_student_profile(Ctx(c, t), str(asha))
        self.assertEqual(server.review_batch_list(Ctx(c, t))["batches"], [])
        with self.assertRaises(server.ApiError):  # the NEET admin can't give JEE's
            server.admin_set_review(Ctx(c, self.neet, {"exams": ["JEE_MAIN"]}), str(t["id"]))
        r = server.admin_set_review(Ctx(c, self.jee, {"exams": ["JEE_MAIN"]}), str(t["id"]))
        self.assertEqual(r["review"], ["JEE_MAIN"])
        self.assertEqual(server.admin_student_profile(Ctx(c, t), str(asha))["student"]["name"], "Asha")
        self.assertEqual(server.admin_paper_tests(Ctx(c, t), str(a))["can_edit"], [])  # sees marks, doesn't enter them
        self.assertEqual([b["id"] for b in server.review_batch_list(Ctx(c, t))["batches"]], [a, self.w["b"]])  # both JEE batches
        # the NEET admin's change leaves the JEE permission alone; the owner can take it away
        server.admin_set_review(Ctx(c, self.neet, {"exams": []}), str(t["id"]))
        self.assertEqual(server.admin_student_profile(Ctx(c, t), str(asha))["student"]["id"], asha)
        server.admin_set_review(Ctx(c, self.head, {"exams": []}), str(t["id"]))
        with self.assertRaises(server.ApiError):
            server.admin_student_profile(Ctx(c, t), str(asha))

    def test_make_the_missing_banks_of_an_exam(self):
        c = self.c
        for name, key in (("Chemistry", "chemistry"), ("Mathematics", "mathematics"), ("Biology", "biology"),
                          ("Botany", "botany"), ("Zoology", "zoology")):
            c.execute("INSERT INTO subjects (name, master_key) VALUES (?, ?)", (name, key))
        c.execute("UPDATE subjects SET master_key = 'physics' WHERE name = 'Physics'")
        r = server.admin_missing_workspaces(Ctx(c, self.jee, {"exam": "JEE_MAIN"}))
        self.assertEqual(sorted(r["made"]), ["Chemistry", "Mathematics"])  # Physics had one; Biology isn't in JEE Main
        self.assertEqual(server.admin_missing_workspaces(Ctx(c, self.jee, {"exam": "JEE_MAIN"}))["made"], [])
        with self.assertRaises(server.ApiError):
            server.admin_missing_workspaces(Ctx(c, self.jee, {"exam": "NEET"}))
        subs = batches.exam_subjects(c, ["NEET"])["NEET"]
        names = [c.execute("SELECT name FROM subjects WHERE id = ?", (i,)).fetchone()[0] for i in subs]
        self.assertIn("Botany", names)  # NEET has Botany and Zoology, not Biology
        self.assertIn("Zoology", names)
        self.assertNotIn("Biology", names)
        self.assertNotIn("Mathematics", names)


if __name__ == "__main__":
    unittest.main()
