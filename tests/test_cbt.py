"""Online tests: students, a test made from an exam, the student's own question order, saving on a poor connection,
instant marking (JEE rules), results and analysis for admins, and the HTTP side (student sign-in, the key never sent
before the test is over, exam admins seeing only their exams)."""
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import cbt  # noqa: E402
import control  # noqa: E402
import db  # noqa: E402
import engine  # noqa: E402
import exams  # noqa: E402
import figures  # noqa: E402
import tenancy  # noqa: E402
from test_exams import TODAY, ExamWorld  # noqa: E402
from test_institutes import PASSWORD, ServerCase, png_bytes, seed  # noqa: E402

SEC = {"marks": 4, "negative": 1, "partial": False}
ADV = {"marks": 4, "negative": 2, "partial": True}


class GradeTests(unittest.TestCase):
    def test_single_and_assertion(self):
        self.assertEqual(cbt.grade("mcq_single", "B", "B", SEC), (4.0, "correct"))
        self.assertEqual(cbt.grade("mcq_single", "B", "C", SEC), (-1.0, "wrong"))
        self.assertEqual(cbt.grade("mcq_single", "B", "", SEC), (0.0, "blank"))
        self.assertEqual(cbt.grade("mcq_single", "B", "B,C", SEC), (-1.0, "wrong"))
        self.assertEqual(cbt.grade("assertion_reason", "A", "a", SEC), (4.0, "correct"))
        self.assertEqual(cbt.grade("mcq_single", "", "A", SEC), (0.0, cbt.NO_KEY))

    def test_multi_partial(self):
        self.assertEqual(cbt.grade("mcq_multi", "A,C,D", "D,A,C", ADV), (4.0, "correct"))
        self.assertEqual(cbt.grade("mcq_multi", "A,C,D", "A,C", ADV), (2.0, "partial"))
        self.assertEqual(cbt.grade("mcq_multi", "A,C,D", "A", ADV), (1.0, "partial"))
        self.assertEqual(cbt.grade("mcq_multi", "A,C,D", "A,B", ADV), (-2.0, "wrong"))
        self.assertEqual(cbt.grade("mcq_multi", "A,C", "A", SEC), (-1.0, "wrong"))  # no partial marking in this section

    def test_numbers(self):
        self.assertEqual(cbt.grade("integer", "5", "5", SEC)[1], "correct")
        self.assertEqual(cbt.grade("integer", "5", "05", SEC)[1], "correct")
        self.assertEqual(cbt.grade("integer", "5", "5.5", SEC)[1], "wrong")
        self.assertEqual(cbt.grade("numerical", "12.5", "12.50", SEC)[1], "correct")
        self.assertEqual(cbt.grade("numerical", "0.333", "0.33", SEC)[1], "correct")  # rounded to two decimals
        self.assertEqual(cbt.grade("numerical", "0.45 to 0.55", "0.5", SEC)[1], "correct")
        self.assertEqual(cbt.grade("numerical", "0.45 to 0.55", "0.56", SEC)[1], "wrong")
        self.assertEqual(cbt.grade("numerical", "2", "abc", SEC)[1], "wrong")

    def test_matrix(self):
        key = "A-P,Q;B-R;C-S;D-T"
        self.assertEqual(cbt.grade("matrix", key, "A-Q,P;B-R;C-S;D-T", SEC)[1], "correct")
        self.assertEqual(cbt.grade("matrix", key, "A-P;B-R;C-S;D-T", SEC), (-1.0, "wrong"))

    def test_attempt_limit(self):
        layout = {"sections": [{"subject": "P", "marks": 4, "negative": 0, "partial": False, "attempt": 2}]}
        items = [{"id": i, "section": 0, "qtype": "integer", "answer": "1"} for i in (1, 2, 3)]
        marks, total = cbt.mark_attempt(items, layout, {"1": "1", "2": "9", "3": "1"})
        self.assertEqual(total, 4.0)  # the first two answered count; the third is extra
        self.assertEqual(marks["3"], [0.0, "extra"])

    def test_start_time_and_ranks(self):
        ts = cbt.parse_start("2027-01-20 10:00")
        self.assertEqual(datetime.fromtimestamp(ts, control.IST).hour, 10)
        self.assertEqual(cbt.ist_text(ts), "2027-01-20T10:00")
        with self.assertRaises(cbt.CbtError):
            cbt.parse_start("tomorrow")
        self.assertEqual(cbt._ranks([50, 70, 50, 20]), {70: 1, 50: 2, 20: 4})


class CbtWorld(ExamWorld):
    def setUp(self):
        super().setUp()
        self.figdir = tempfile.mkdtemp()
        os.environ["QRAFTED_FIGURES"] = os.path.join(self.figdir, "figures")
        self.addCleanup(os.environ.pop, "QRAFTED_FIGURES", None)
        self.e = self.exam()
        for s in ("Physics", "Chemistry", "Mathematics"):
            self.submit(self.e, s)
        self.start = time.time() + 3600
        self.added = cbt.add_students(self.conn, self.w["batch"],
                                      [{"roll": f"R{i:03d}", "name": f"Student {i}"} for i in range(1, 6)])
        self.students = {r["roll"]: r for r in self.conn.execute("SELECT * FROM students")}
        self.tid, self.report = cbt.create_test(self.conn, self.e, {"name": "Online unit test",
                                                                     "starts_at": cbt.ist_text(self.start),
                                                                     "duration_min": 60}, now=self.start - 3600)
        self.test = cbt.test_row(self.conn, self.tid)
        self.start = self.test["starts_at"]  # the start is kept to the minute
        self.items = cbt.items_of(self.conn, self.tid)

    def correct(self, paper, only=None):
        """Right answers for the items of a student's paper (from the key, looked up on the server side)."""
        key = {it["id"]: it["answer"] for it in self.items}
        return {str(it["id"]): key[it["id"]] for it in paper["items"] if only is None or it["id"] in only}


class StudentTests(CbtWorld):
    def test_add_students(self):
        self.assertEqual(len(self.added), 5)
        self.assertTrue(all(len(r["password"]) == 8 for r in self.added))
        row = cbt.check_student_login(self.conn, "r001", self.added[0]["password"])  # roll numbers ignore case
        self.assertEqual(row["name"], "Student 1")
        self.assertIsNone(cbt.check_student_login(self.conn, "R001", "nope"))
        with self.assertRaises(cbt.CbtError):  # already there
            cbt.add_students(self.conn, self.w["batch"], [{"roll": "R001", "name": "Again"}])
        with self.assertRaises(cbt.CbtError):  # twice in one list
            cbt.add_students(self.conn, self.w["batch"], [{"roll": "X1", "name": "A"}, {"roll": "x1", "name": "B"}])
        rows = cbt.parse_student_lines("Roll, Name\nA1, Asha Rao\nA2\tBen\tpass-word-9\n\n")
        self.assertEqual(rows, [{"roll": "A1", "name": "Asha Rao", "dob": "", "password": ""},
                                {"roll": "A2", "name": "Ben", "dob": "", "password": "pass-word-9"}])
        new = cbt.set_student_password(self.conn, self.students["R002"]["id"])
        self.assertTrue(cbt.check_student_login(self.conn, "R002", new))


class TestFlowTests(CbtWorld):
    def test_snapshot(self):
        self.assertEqual(self.report["questions"], 18)  # 3 subjects x (4 MCQ + 2 numerical)
        self.assertEqual(self.test["max_marks"], 72)
        layout = json.loads(self.test["layout"])
        self.assertEqual([s["subject"] for s in layout["sections"]][:2], ["Physics", "Physics"])
        for it in self.items:  # what students see never carries the key
            self.assertNotIn("answer", json.loads(it["public"]))
            self.assertTrue(it["answer"])

    def test_window(self):
        s = self.students["R001"]
        with self.assertRaises(cbt.CbtError):
            cbt.start(self.conn, self.tid, s, now=self.start - 10)
        paper = cbt.start(self.conn, self.tid, s, now=self.start + 5)
        self.assertEqual(len(paper["items"]), 18)
        self.assertNotIn('"answer"', json.dumps(paper["items"]))
        self.assertNotIn("solution", json.dumps(paper["items"]))
        late = self.students["R002"]
        with self.assertRaises(cbt.CbtError):  # late entry closes after 15 minutes
            cbt.start(self.conn, self.tid, late, now=self.start + 16 * 60)
        again = cbt.start(self.conn, self.tid, s, now=self.start + 30 * 60)  # an started attempt can come back
        self.assertEqual([i["id"] for i in again["items"]], [i["id"] for i in paper["items"]])
        with self.assertRaises(cbt.CbtError):  # other batches cannot take it
            other = self.conn.execute("SELECT id FROM batches WHERE name = 'Batch B'").fetchone()[0]
            cbt.add_students(self.conn, other, [{"roll": "B1", "name": "Other"}])
            cbt.start(self.conn, self.tid, self.conn.execute("SELECT * FROM students WHERE roll = 'B1'").fetchone(), now=self.start + 5)

    def test_shuffle_keeps_sections(self):
        orders = []
        for roll in ("R001", "R002", "R003", "R004"):
            paper = cbt.start(self.conn, self.tid, self.students[roll], now=self.start + 5)
            secs = [i["section"] for i in paper["items"]]
            self.assertEqual(secs, sorted(secs))  # subjects and sections stay in the paper's order
            self.assertEqual([i["number"] for i in paper["items"]], list(range(1, 19)))
            orders.append([i["id"] for i in paper["items"]])
        self.assertGreater(len({tuple(o) for o in orders}), 1)
        self.assertEqual({tuple(sorted(o)) for o in orders}, {tuple(sorted(orders[0]))})

    def test_save_order_and_marking(self):
        s = self.students["R001"]
        paper = cbt.start(self.conn, self.tid, s, now=self.start + 5)
        answers = self.correct(paper)
        first = next(iter(answers))
        self.assertEqual(cbt.save(self.conn, self.tid, s, {"seq": 2, "answers": answers}, now=self.start + 60)["seq"], 2)
        # an older save that arrives late changes nothing
        cbt.save(self.conn, self.tid, s, {"seq": 1, "answers": {first: "Z"}}, now=self.start + 61)
        res = cbt.submit(self.conn, self.tid, s, now=self.start + 120)
        self.assertEqual(res["score"], 72)
        self.assertEqual(res["counts"]["correct"], 18)
        self.assertFalse(res["closed"])
        self.assertNotIn("review", res)  # the key waits until the test is over for everyone
        # after submitting, saves and starts change nothing
        self.assertTrue(cbt.save(self.conn, self.tid, s, {"seq": 9, "answers": {}}, now=self.start + 130)["submitted"])
        with self.assertRaises(cbt.CbtError):
            cbt.start(self.conn, self.tid, s, now=self.start + 140)

    def test_wrong_and_negative(self):
        s = self.students["R003"]
        paper = cbt.start(self.conn, self.tid, s, now=self.start + 5)
        mcq = [i for i in paper["items"] if i["qtype"] == "mcq_single"]
        answers = {str(mcq[0]["id"]): "D", str(mcq[1]["id"]): "A"}  # every key is A in the test bank
        res = cbt.submit(self.conn, self.tid, s, {"seq": 1, "answers": answers}, now=self.start + 100)
        self.assertEqual(res["score"], 3.0)  # +4 -1
        self.assertEqual((res["counts"]["correct"], res["counts"]["wrong"]), (1, 1))

    def test_overdue_attempts_are_marked(self):
        s = self.students["R004"]
        paper = cbt.start(self.conn, self.tid, s, now=self.start + 5)
        cbt.save(self.conn, self.tid, s, {"seq": 1, "answers": self.correct(paper)}, now=self.start + 50)
        end = cbt.ends_at(self.test)
        self.assertEqual(cbt.finish_overdue(self.conn, self.test, now=end + 10), 0)  # still in the grace time
        self.assertEqual(cbt.finish_overdue(self.conn, self.test, now=end + cbt.GRACE + 1), 1)
        res = cbt.result_for_student(self.conn, self.tid, s, now=end + 200)
        self.assertTrue(res["auto_submitted"])
        self.assertEqual(res["score"], 72)
        self.assertEqual(res["rank"], 1)
        self.assertEqual(len(res["review"]), 18)  # now the key and solutions are shown
        self.assertTrue(all("answer" in r for r in res["review"]))

    def test_results_and_report(self):
        scores = {}
        for n, roll in enumerate(("R001", "R002", "R003")):
            s = self.students[roll]
            paper = cbt.start(self.conn, self.tid, s, now=self.start + 5)
            right = [i["id"] for i in paper["items"]][: 18 - 4 * n]
            scores[roll] = cbt.submit(self.conn, self.tid, s, {"seq": 1, "answers": self.correct(paper, set(right))},
                                      now=self.start + 300)["score"]
        cbt.start(self.conn, self.tid, self.students["R004"], now=self.start + 10)  # started, never submitted
        mid = cbt.results(self.conn, self.tid, now=self.start + 600)
        self.assertEqual(mid["summary"]["submitted"], 3)
        self.assertEqual(mid["summary"]["in_progress"], 1)
        self.assertEqual(mid["summary"]["absent"], 1)
        self.assertEqual([r["roll"] for r in mid["ranklist"]], ["R001", "R002", "R003"])
        self.assertEqual([r["rank"] for r in mid["ranklist"]], [1, 2, 3])
        self.assertEqual(mid["summary"]["highest"], 72)
        self.assertEqual(len(mid["questions"]), 18)
        self.assertTrue(mid["topics"] and mid["difficulty"] and mid["subjects"])
        self.assertEqual(sum(b["students"] for b in mid["bands"]), 3)
        after = cbt.results(self.conn, self.tid, now=cbt.ends_at(self.test) + 1000)
        self.assertEqual(after["summary"]["submitted"], 4)  # the started one was marked when time ran out
        rep = cbt.student_report(self.conn, self.tid, self.students["R002"]["id"], now=cbt.ends_at(self.test) + 1000)
        self.assertEqual(rep["status"], "submitted")
        self.assertEqual(rep["rank"], 2)
        self.assertEqual(len(rep["questions"]), 18)
        self.assertEqual(cbt.student_report(self.conn, self.tid, self.students["R005"]["id"])["status"], "absent")
        csv_text = cbt.ranklist_csv(self.conn, self.tid, now=cbt.ends_at(self.test) + 1000)
        self.assertIn("R001", csv_text.splitlines()[1])
        self.assertIn("Absent", csv_text)

    def test_change_only_before_start(self):
        cbt.update_test(self.conn, self.tid, {"duration_min": 90}, now=self.start - 100)
        self.assertEqual(cbt.test_row(self.conn, self.tid)["duration_min"], 90)
        self.assertEqual(cbt.recopy(self.conn, self.tid, now=self.start - 100)["questions"], 18)
        with self.assertRaises(cbt.CbtError):
            cbt.update_test(self.conn, self.tid, {"duration_min": 30}, now=self.start + 1)

    def test_needs_a_complete_exam(self):
        e2 = self.exam(subjects=("Physics", "Chemistry"))
        self.submit(e2, "Physics")
        with self.assertRaises(exams.ExamError):
            cbt.create_test(self.conn, e2, {"starts_at": cbt.ist_text(self.start)}, now=self.start - 3600)


class FigureTests(CbtWorld):
    def test_pictures_copied_and_guarded(self):
        ws = self.w["ws"]["Physics"]
        fig = figures.store_figure(self.conn, ws, png_bytes((10, 200, 10)))
        exams.return_section(self.conn, self.e, self.section(self.e, "Physics"), "Add the diagram")
        draft = self.submit(self.e, "Physics", finalize=False)
        q = self.conn.execute("SELECT q.id FROM questions q JOIN paper_items i ON i.question_id = q.id "
                              "WHERE i.paper_id = ? AND q.qtype = 'mcq_single' LIMIT 1", (draft,)).fetchone()[0]
        self.conn.execute("UPDATE questions SET figure_id = ? WHERE id = ?", (fig, q))
        engine.finalize_paper(self.conn, draft)
        # Even when CBT recopies, it reads the approved version, not a subsequent bank edit.
        self.conn.execute("UPDATE questions SET figure_id = NULL WHERE id = ?", (q,))
        cbt.recopy(self.conn, self.tid, now=self.start - 100)
        test = cbt.test_row(self.conn, self.tid)
        sig, key = cbt.fig_sig(test), f"f{fig}"
        self.assertIsNone(cbt.figure(self.conn, self.tid, sig, key, now=self.start - 1))  # not before the start
        self.assertIsNone(cbt.figure(self.conn, self.tid, "0" * 24, key, now=self.start + 1))
        path, mime = cbt.figure(self.conn, self.tid, sig, key, now=self.start + 1)
        self.assertEqual(mime, "image/png")
        os.remove(figures.figure_file(self.conn, fig)[0])  # the bank's copy can go: the test keeps its own
        self.assertTrue(os.path.isfile(path))


class CbtHttpTests(ServerCase):
    def setUp(self):
        super().setUp()
        self.info = seed("aaa", "AAA", self.days(300), exams=("JEE_MAIN", "NEET"))
        conn = tenancy.connect("aaa")
        token = tenancy.activate("aaa")
        try:
            self.exam_id = conn.execute("SELECT id FROM exams").fetchone()[0]
            sec = conn.execute("SELECT id, workspace_id FROM exam_sections WHERE exam_id = ?", (self.exam_id,)).fetchone()
            topics = [r[0] for r in conn.execute("SELECT id FROM topics")]
            tpl = conn.execute("SELECT id FROM templates WHERE name LIKE 'JEE Main%'").fetchone()[0]
            pid = engine.generate_paper(conn, sec["workspace_id"], tpl, topics, {}, "Exam paper", exam_section_id=sec["id"])
            engine.finalize_paper(conn, pid)
            self.batch = conn.execute("SELECT id FROM batches").fetchone()[0]
            conn.execute("UPDATE exams SET domain = 'JEE_MAIN' WHERE id = ?", (self.exam_id,))
            db.create_user(conn, "neetadmin", "NEET admin", PASSWORD, "teacher")
            uid = conn.execute("SELECT id FROM users WHERE username = 'neetadmin'").fetchone()[0]
            conn.execute("INSERT INTO exam_admins (user_id, exam) VALUES (?, 'NEET')", (uid,))
            conn.commit()
        finally:
            tenancy.deactivate(token)
            conn.close()
        self.admin = self.client()
        self.assertEqual(self.admin.login("aaa", "admin")[0], 200)

    def test_end_to_end(self):
        st, out = self.admin.json("POST", "/api/admin/students", {"batch_id": self.batch, "text": "S1, Asha\nS2, Ben\nS3, Chitra"})
        self.assertEqual(st, 200, out)
        pw = {r["roll"]: r["password"] for r in out["added"]}
        start = time.time() + 2
        st, made = self.admin.json("POST", f"/api/admin/exams/{self.exam_id}/cbt",
                                   {"name": "Mock 1", "starts_at": cbt.ist_text(start + 60), "duration_min": 30})
        self.assertEqual(st, 200, made)
        tid = made["id"]
        # an exam admin of another exam does not see it
        other = self.client()
        other.login("aaa", "neetadmin")
        self.assertEqual(other.json("GET", f"/api/admin/cbt/{tid}/results")[0], 404)
        self.assertEqual(other.json("GET", "/api/admin/cbt")[1]["tests"], [])
        # move the start to now (the start minute is rounded, so set it in the database)
        conn = tenancy.connect("aaa")
        conn.execute("UPDATE cbt_tests SET starts_at = ? WHERE id = ?", (time.time() - 1, tid))
        conn.commit()
        conn.close()
        kid = self.client()
        self.assertEqual(kid.json("POST", "/api/cbt/s/login", {"institute": "aaa", "roll": "S1", "password": "bad"})[0], 401)
        st, me = kid.json("POST", "/api/cbt/s/login", {"institute": "aaa", "roll": "S1", "password": pw["S1"]})
        self.assertEqual(st, 200, me)
        self.assertEqual(me["tests"][0]["state"], "open")
        self.assertIn("tsid", kid.cookies)
        self.assertNotIn("sid", kid.cookies)
        self.assertEqual(kid.json("GET", "/api/admin/students")[0], 401)  # a student is not staff
        st, paper = kid.json("POST", f"/api/cbt/s/tests/{tid}/start")
        self.assertEqual(st, 200, paper)
        self.assertTrue(paper["fig_base"].startswith(f"/api/cbt/fig/aaa/{tid}/"))
        raw = json.dumps(paper)
        self.assertNotIn("Solution AAA", raw)  # no solutions
        self.assertNotIn('"answer"', raw)  # and no key
        # the figure on the paper is served from the test's own copy, cacheable, with no sign-in
        figs = [i["figure"] for i in paper["items"] if i.get("figure")]
        if figs:
            st, data = self.client().request("GET", paper["fig_base"] + figs[0])
            self.assertEqual(st, 200)
            self.assertEqual(data, self.info["figure_bytes"])
        ids = [i["id"] for i in paper["items"]]
        st, saved = kid.json("PUT", f"/api/cbt/s/tests/{tid}/save", {"seq": 1, "answers": {str(ids[0]): "A"}, "times": {str(ids[0]): 30}})
        self.assertEqual((st, saved["seq"]), (200, 1))
        st, res = kid.json("POST", f"/api/cbt/s/tests/{tid}/submit", {"seq": 2, "answers": {str(ids[0]): "A", str(ids[1]): "B"}})
        self.assertEqual(st, 200, res)
        sec = paper["sections"][paper["items"][0]["section"]]
        self.assertEqual((res["counts"]["correct"], res["counts"]["wrong"]), (1, 1))  # every key in the seed is A
        self.assertEqual(res["score"], sec["marks"] - sec["negative"])
        # admin results
        st, r = self.admin.json("GET", f"/api/admin/cbt/{tid}/results")
        self.assertEqual(st, 200, r)
        self.assertEqual(r["summary"]["submitted"], 1)
        self.assertEqual(r["summary"]["absent"], 2)
        self.assertEqual(r["ranklist"][0]["roll"], "S1")
        sid = r["ranklist"][0]["student_id"]
        st, rep = self.admin.json("GET", f"/api/admin/cbt/{tid}/students/{sid}")
        self.assertEqual((st, rep["score"]), (200, res["score"]))
        st, csv_data = self.admin.request("GET", f"/api/admin/cbt/{tid}/ranklist.csv")
        self.assertEqual(st, 200)
        self.assertIn(b"S1", csv_data)
        # results are kept: deleting asks first
        st, err = self.admin.json("DELETE", f"/api/admin/cbt/{tid}")
        self.assertEqual((st, err.get("code")), (400, "has_results"))
        self.assertEqual(self.admin.json("DELETE", f"/api/admin/students/{sid}")[0], 400)
        # the test page itself
        st, html = self.client().request("GET", "/test")
        self.assertEqual(st, 200)
        self.assertIn(b"test.js", html)

    def test_many_students_from_one_address(self):
        """A whole hall behind one school network: sign-ins and saves are limited per student, not per address."""
        rows = [{"roll": f"H{i:04d}", "name": f"Hall {i}", "password": "hall-pass"} for i in range(700)]
        st, out = self.admin.json("POST", "/api/admin/students", {"batch_id": self.batch, "rows": rows})
        self.assertEqual(st, 200, out)
        for i in range(650):  # more than the staff limit per address (600 a minute, 20 sign-ins in 5 minutes)
            c = self.client()
            st, _me = c.json("POST", "/api/cbt/s/login", {"institute": "aaa", "roll": f"H{i:04d}", "password": "hall-pass"})
            self.assertEqual(st, 200, (i, _me))


if __name__ == "__main__":
    unittest.main()
