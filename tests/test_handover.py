"""Clean for handover: the platform owner empties an institute of everything made while trying Qrafted out
(questions, uploads, papers, exams, tests, students, teachers) and keeps its admins and set-up."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
import control  # noqa: E402
import engine  # noqa: E402
import handover  # noqa: E402
import server  # noqa: E402
import tenancy  # noqa: E402


class HandoverCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # one demo institute, filled by seed_demo.py, copied fresh for each test
        cls.base = tempfile.mkdtemp()
        tenancy.configure(cls.base)
        cc = control.connect()
        control.init(cc)
        control.add_institute(cc, "demo", "Demo Classes", "2030-01-01", ["JEE_MAIN"])
        cc.commit()
        cc.close()
        tenancy.create("demo", "admin", "admin-pass-1")
        subprocess.run([sys.executable, "seed_demo.py", "--institute", "demo"], cwd=ROOT, check=True, capture_output=True,
                       env=dict(os.environ, QRAFTED_DATA=cls.base))
        tenancy.configure(None)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)

    def setUp(self):
        self.data = tempfile.mkdtemp()
        shutil.rmtree(self.data)
        shutil.copytree(self.base, self.data)
        tenancy.configure(self.data)
        self.cc = control.connect()
        self.iid = control.institute(self.cc, "demo")["id"]
        self.conn = tenancy.connect("demo")
        self.fill()

    def tearDown(self):
        self.conn.close()
        self.cc.close()
        tenancy.configure(None)
        shutil.rmtree(self.data, ignore_errors=True)

    def fill(self):
        c = self.conn
        ws = c.execute("SELECT workspace_id FROM questions GROUP BY workspace_id ORDER BY COUNT(*) DESC").fetchone()[0]
        self.ws = ws
        tpl = c.execute("INSERT INTO templates (name, spec) VALUES ('Five', ?)", (json.dumps({
            "difficulty_mix": {"1": 0.3, "2": 0.4, "3": 0.3},
            "sections": [{"name": "A", "qtype": "mcq_single", "count": 5, "marks": 4, "negative": 1}]}),)).lastrowid
        topic = c.execute("SELECT topic_id FROM questions WHERE workspace_id = ? GROUP BY topic_id ORDER BY COUNT(*) DESC",
                          (ws,)).fetchone()[0]
        paper = engine.generate_paper(c, ws, tpl, [topic], {"mcq_single": 5}, "Demo paper", seed=1)
        pid = paper["paper_id"] if isinstance(paper, dict) else paper
        engine.finalize_paper(c, pid)
        engine.generate_paper(c, ws, tpl, [topic], {"mcq_single": 5}, "Draft paper", seed=2)
        batch = c.execute("SELECT id FROM batches WHERE name = 'Batch B'").fetchone()[0]
        exam = c.execute("INSERT INTO exams (name, exam_date, batch_id, template_id) VALUES ('Mock', '2027-01-05', ?, ?)",
                         (batch, tpl)).lastrowid
        c.execute("INSERT INTO exam_sections (exam_id, workspace_id) VALUES (?, ?)", (exam, ws))
        c.execute("INSERT INTO students (batch_id, roll, name, pw_salt, pw_hash) VALUES (?, 'R1', 'Asha', 's', 'h')", (batch,))
        up = c.execute("INSERT INTO import_batches (workspace_id, kind, name) VALUES (?, 'pdf', 'demo.pdf')", (ws,)).lastrowid
        c.execute("INSERT INTO staged_questions (batch_id, chunk, data) VALUES (?, 0, '{}')", (up,))
        teacher = c.execute("SELECT id FROM users WHERE role = 'teacher'").fetchone()[0]
        c.execute("INSERT INTO notifications (user_id, title) VALUES (?, 'Hi')", (teacher,))
        c.execute("INSERT INTO print_assets (name, mime, data, updated_at) VALUES ('logo', 'image/png', x'00', 0)")
        c.commit()
        for folder in ("figures", "uploads", "cbt"):
            os.makedirs(os.path.join(tenancy.institute_dir("demo"), folder, "x"), exist_ok=True)
            with open(os.path.join(tenancy.institute_dir("demo"), folder, "x", "f.png"), "wb") as fh:
                fh.write(b"1")
        self.cc.execute("INSERT INTO test_counts (institute_id, month, exam, unit, at) VALUES (?, '2026-12', 'JEE_MAIN', 'paper:1', 0)",
                        (self.iid,))
        self.cc.execute("INSERT INTO usage (institute_id, day, metric, n) VALUES (?, '2026-12-19', 'ai_reads', 4)", (self.iid,))
        self.cc.commit()

    def n(self, sql, *args):
        return self.conn.execute(sql, args).fetchone()[0]


class CleanTests(HandoverCase):
    def test_every_table_is_classified(self):
        self.assertEqual(handover.unclassified(self.conn), [])

    def test_clean_removes_demo_data_and_keeps_the_set_up(self):
        before = {"banks": self.n("SELECT COUNT(*) FROM workspaces"), "topics": self.n("SELECT COUNT(*) FROM topics"),
                  "subjects": self.n("SELECT COUNT(*) FROM subjects"), "templates": self.n("SELECT COUNT(*) FROM templates")}
        pre = handover.counts(self.conn)
        self.assertGreater(pre["questions"], 0)
        self.assertEqual((pre["papers"], pre["exams"], pre["students"], pre["uploads"], pre["teachers"]), (2, 1, 1, 1, 3))
        removed = handover.clean(self.conn, "demo", self.cc, self.iid)
        self.cc.commit()
        self.assertEqual(removed, pre)
        for table in ("questions", "papers", "paper_items", "exams", "exam_sections", "students", "import_batches",
                      "staged_questions", "notifications", "question_usage", "figures"):
            self.assertEqual(self.n(f"SELECT COUNT(*) FROM {table}"), 0, table)
        # the admin stays and can still sign in; teachers and their grants go
        self.assertEqual([r[0] for r in self.conn.execute("SELECT username FROM users")], ["admin"])
        self.assertEqual(self.n("SELECT COUNT(*) FROM grants g JOIN users u ON u.id = g.user_id WHERE u.role != 'admin'"), 0)
        self.assertIsNone(self.conn.execute("SELECT teacher_id FROM workspaces WHERE teacher_id IS NOT NULL").fetchone())
        # the set-up stays: banks, topics, subjects, formats, logo; and the batches banks belong to
        after = {"banks": self.n("SELECT COUNT(*) FROM workspaces"), "topics": self.n("SELECT COUNT(*) FROM topics"),
                 "subjects": self.n("SELECT COUNT(*) FROM subjects"), "templates": self.n("SELECT COUNT(*) FROM templates")}
        self.assertEqual(after, before)
        self.assertEqual(self.n("SELECT COUNT(*) FROM print_assets"), 1)
        self.assertEqual(self.n("SELECT COUNT(*) FROM batches WHERE id NOT IN (SELECT batch_id FROM workspaces WHERE batch_id IS NOT NULL)"), 0)
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        # files and the monthly counts go too
        for folder in handover.FOLDERS:
            self.assertFalse(os.path.exists(os.path.join(tenancy.institute_dir("demo"), folder)), folder)
        self.assertEqual(self.cc.execute("SELECT COUNT(*) FROM test_counts WHERE institute_id = ?", (self.iid,)).fetchone()[0], 0)
        self.assertEqual(self.cc.execute("SELECT COUNT(*) FROM usage WHERE institute_id = ?", (self.iid,)).fetchone()[0], 0)

    def test_the_institute_works_after_a_clean(self):
        topic = self.conn.execute("SELECT topic_id FROM questions WHERE workspace_id = ? LIMIT 1", (self.ws,)).fetchone()[0]
        handover.clean(self.conn, "demo", self.cc, self.iid)
        qid = engine.add_question(self.conn, self.ws, {"topic_id": topic, "qtype": "mcq_single", "difficulty": 1,
                                                       "text": "A new question after the clean", "opt_a": "a", "opt_b": "b", "opt_c": "c", "opt_d": "d",
                                                       "answer": "A"})
        self.assertTrue(qid)

    def test_an_unknown_table_stops_it_before_anything_goes(self):
        self.conn.execute("CREATE TABLE something_new (x)")
        before = self.n("SELECT COUNT(*) FROM questions")
        with self.assertRaises(RuntimeError):
            handover.clean(self.conn, "demo")
        self.assertEqual(self.n("SELECT COUNT(*) FROM questions"), before)


class OwnerRouteTests(HandoverCase):
    def ctx(self, body=None):
        return server.Ctx(self.cc, {"username": "owner", "role": "owner"}, body or {}, {})

    def test_confirm_must_be_the_code(self):
        with self.assertRaises(server.ApiError) as caught:
            server.owner_clean(self.ctx({"confirm": "dem"}), "demo")
        self.assertIn("Nothing was removed", str(caught.exception))
        self.assertGreater(self.n("SELECT COUNT(*) FROM questions"), 0)

    def test_preview_then_clean(self):
        pre = server.owner_clean_preview(self.ctx(), "demo")
        self.assertEqual(pre["unknown"], [])
        self.assertEqual(pre["counts"]["papers"], 2)
        res = server.owner_clean(self.ctx({"confirm": " DEMO "}), "demo")
        self.assertEqual(res["removed"]["papers"], 2)
        self.conn.close()
        self.conn = tenancy.connect("demo")
        self.assertEqual(self.n("SELECT COUNT(*) FROM questions"), 0)
        history = control.licence_history(self.cc, "demo")
        self.assertEqual(history[0]["action"], "cleaned for handover")

    def test_owner_page_has_the_button_and_typed_confirm(self):
        js = open(os.path.join(ROOT, "static", "owner.js"), encoding="utf-8").read()
        self.assertIn("'Clean for handover'", js)
        self.assertIn("go.disabled = code.value.trim().toLowerCase() !== inst.slug", js)


if __name__ == "__main__":
    unittest.main()
