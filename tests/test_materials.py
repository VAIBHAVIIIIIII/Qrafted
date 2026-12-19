"""the material a question came from, exercise levels, the material mix of a paper, and the error bank."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import cbt  # noqa: E402
import engine  # noqa: E402
from test_engine import make_world  # noqa: E402


def paper_qids(conn, paper):
    return [r[0] for r in conn.execute("SELECT question_id FROM paper_items WHERE paper_id = ?", (paper,))]


class MaterialTests(unittest.TestCase):
    def setUp(self):
        self.conn, self.ws, self.topics, self.tpl = make_world()
        ids = [r[0] for r in self.conn.execute("SELECT id FROM questions WHERE qtype = 'mcq_single' ORDER BY id")]
        self.mcq = ids
        for n, qid in enumerate(ids):  # 36 MCQs: a third Narayana, a third MTG, a third untagged
            mat = ("Narayana", "MTG", "")[n % 3]
            self.conn.execute("UPDATE questions SET material = ?, level = ? WHERE id = ?", (mat, 1 + n % 4, qid))

    def test_spelling_is_reused(self):
        self.assertEqual(engine.clean_material(self.conn, "  narayana  "), "Narayana")
        self.assertEqual(engine.clean_material(self.conn, "pyq"), "PYQ")
        self.assertEqual(engine.clean_material(self.conn, "Allen   module 3"), "Allen module 3")
        self.assertEqual(engine.clean_material(self.conn, ""), "")

    def test_levels_parse(self):
        self.assertEqual([engine.clean_level(v) for v in ("2", "L3", "Level 4", "Exercise-1", "", "7", 3)], [2, 3, 4, 1, 0, 0, 3])

    def test_saved_and_kept_on_edit(self):
        t = self.topics[0]
        qid = engine.add_question(self.conn, self.ws, {"topic_id": t, "qtype": "numerical", "difficulty": 2,
                                                       "text": "A new one", "answer": "4", "material": "mtg", "level": "L2"})
        row = self.conn.execute("SELECT material, level FROM questions WHERE id = ?", (qid,)).fetchone()
        self.assertEqual((row[0], row[1]), ("MTG", 2))
        engine.update_question(self.conn, self.ws, qid, {"topic_id": t, "qtype": "numerical", "difficulty": 2,
                                                         "text": "A new one, edited", "answer": "4"})
        row = self.conn.execute("SELECT material, level FROM questions WHERE id = ?", (qid,)).fetchone()
        self.assertEqual((row[0], row[1]), ("MTG", 2))

    def test_jee_main_takes_levels_one_and_two(self):
        p = engine.generate_paper(self.conn, self.ws, self.tpl, self.topics, {"0": 10, "1": 0}, "Main", seed=4)
        levels = {self.conn.execute("SELECT level FROM questions WHERE id = ?", (q,)).fetchone()[0] for q in paper_qids(self.conn, p)}
        self.assertTrue(levels <= {0, 1, 2}, levels)

    def test_material_mix(self):
        p = engine.generate_paper(self.conn, self.ws, self.tpl, self.topics, {"0": 9, "1": 0}, "Mix", seed=5,
                                  materials={"Narayana": 4, "MTG": 3})
        mats = [self.conn.execute("SELECT material FROM questions WHERE id = ?", (q,)).fetchone()[0] for q in paper_qids(self.conn, p)]
        self.assertEqual(len(mats), 9)
        self.assertEqual(mats.count("Narayana"), 4)
        self.assertEqual(mats.count("MTG"), 3)

    def test_material_short_is_noted(self):
        p = engine.generate_paper(self.conn, self.ws, self.tpl, self.topics, {"0": 8, "1": 0}, "Short", seed=6,
                                  materials={"Arihant": 3})
        notes = engine.paper_detail(self.conn, p)["notes"]
        self.assertTrue(any("Arihant" in n for n in notes), notes)
        self.assertEqual(len(paper_qids(self.conn, p)), 8)

    def test_stats(self):
        names = {m["name"]: m for m in engine.material_stats(self.conn, self.ws)}
        self.assertEqual(names["Narayana"]["fresh"], 12)
        self.assertIn("", names)


class ErrorBankTests(unittest.TestCase):
    def setUp(self):
        self.conn, self.ws, self.topics, self.tpl = make_world()
        cbt.ensure(self.conn)
        self.qids = [r[0] for r in self.conn.execute("SELECT id FROM questions WHERE qtype = 'mcq_single' ORDER BY id LIMIT 3")]
        batch = self.conn.execute("SELECT batch_id FROM workspaces WHERE id = ?", (self.ws,)).fetchone()[0]
        engine.set_usage(self.conn, [batch], self.qids, "used", True)
        self.batch = batch

    def run_test(self, wrong_counts, submitted=10, test_id=1):
        items = [{"id": 100 + i, "source_qid": q, "public": "{}"} for i, q in enumerate(self.qids)]
        questions = [{"item_id": 100 + i, "has_key": True, "wrong": w} for i, w in enumerate(wrong_counts)]
        return cbt.update_error_bank(self.conn, {"id": test_id}, items, questions, submitted)

    def test_half_wrong_goes_in_and_is_fresh_again(self):
        self.assertEqual(self.run_test([5, 4, 9]), 2)
        rows = {r[0]: (r[1], r[2]) for r in self.conn.execute("SELECT id, error_bank, error_rate FROM questions WHERE id IN (?,?,?)", self.qids)}
        self.assertEqual(rows[self.qids[0]], (1, 0.5))
        self.assertEqual(rows[self.qids[1]][0], 0)
        states = engine.question_states(self.conn, self.qids, [self.batch])
        self.assertEqual(states[self.qids[0]], "fresh")
        self.assertEqual(states[self.qids[1]], "used")
        self.assertEqual(self.run_test([9, 9, 9]), 0)  # a test is looked at once

    def test_few_students_do_not_count(self):
        self.assertEqual(self.run_test([3, 3, 3], submitted=3), 0)

    def test_error_bank_paper(self):
        self.run_test([6, 7, 8])
        p = engine.generate_paper(self.conn, self.ws, self.tpl, self.topics, {"0": 10, "1": 0}, "Errors", seed=2,
                                  error_bank_only=True)
        self.assertEqual(sorted(paper_qids(self.conn, p)), sorted(self.qids))
        with self.assertRaises(engine.EngineError):
            engine.generate_paper(self.conn, self.ws, self.tpl, self.topics, {"0": 0, "1": 5}, "None", seed=2,
                                  error_bank_only=True)


if __name__ == "__main__":
    unittest.main()


class UploadTagTests(unittest.TestCase):
    """An upload carries its material and level, and a question that joins topics is tagged with each of them."""

    def setUp(self):
        import ai
        import imports
        from test_imports import HAS_PYPDF, blank_pdf
        if not HAS_PYPDF:
            self.skipTest("pypdf is not installed")
        self.ai, self.imports, self.blank_pdf = ai, imports, blank_pdf
        self.conn, self.ws, self.topics, _ = make_world(n_per_topic=2)
        self.real = ai.extract_questions
        ai.extract_questions = lambda subject, topics, mime, data, **kw: [
            {"text": "A block slides down a rough incline and then moves in a circle", "qtype": "mcq_single",
             "options": ["1", "2", "3", "4"], "answer": "A", "solution": "", "topic": "Laws of Motion",
             "topics": ["Work and Energy", "Nonsense topic", "Laws of Motion"], "difficulty": "medium", "level": "Level 3",
             "has_figure": False, "figure_note": ""},
            {"text": "Plain kinematics", "qtype": "mcq_single", "options": ["1", "2", "3", "4"], "answer": "B",
             "solution": "", "topic": "Kinematics", "difficulty": "easy", "has_figure": False, "figure_note": ""}]

    def tearDown(self):
        self.ai.extract_questions = self.real

    def test_material_level_and_extra_topics_are_saved(self):
        b = self.imports.new_batch(self.conn, self.ws, "pdf", "nara.pdf", material=" Narayana ", level="2")
        self.imports.add_pdf(self.conn, b, self.blank_pdf(1))
        self.imports.extract_chunk(self.conn, b, 0)
        items = self.imports.batch_detail(self.conn, b)["items"]
        self.assertEqual(items[0]["topics"], [self.topics[2]])
        # a printed level wins over the upload's, and the next question stays under that heading (Dec 19 2026)
        self.assertEqual((items[0]["level"], items[1]["level"]), (3, 3))
        self.assertEqual([r["ok"] for r in self.imports.save_items(self.conn, b, items)], [True, True])
        q = self.conn.execute("SELECT id, material, level FROM questions WHERE text LIKE 'A block%'").fetchone()
        self.assertEqual((q["material"], q["level"]), ("Narayana", 3))
        extra = [r[0] for r in self.conn.execute("SELECT topic_id FROM question_topics WHERE question_id = ?", (q["id"],))]
        self.assertEqual(extra, [self.topics[2]])
