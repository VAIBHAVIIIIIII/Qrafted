import importlib.util
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
os.environ["QRAFTED_UPLOADS"] = tempfile.mkdtemp()
import ai  # noqa: E402
import engine  # noqa: E402
import imports  # noqa: E402
from test_engine import make_world  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def blank_pdf(pages):
    from pypdf import PdfWriter
    w = PdfWriter()
    for _ in range(pages):
        w.add_page_blank = None
        w.add_blank_page(width=300, height=300)
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def fake_rows(topic="Kinematics", n=2, start=0):
    rows = []
    for i in range(n):
        rows.append({"text": f"Extracted question {start + i} with $x^2$", "qtype": "mcq_single",
                     "options": ["1", "2", "3", "4"], "answer": "B" if i % 2 == 0 else "",
                     "solution": "", "topic": topic, "difficulty": "hard", "has_figure": i == 1, "figure_note": "circuit" if i == 1 else ""})
    return rows


HAS_PYPDF = importlib.util.find_spec("pypdf") is not None


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.conn, self.ws, self.topics, _ = make_world(n_per_topic=2)
        self.calls = []
        self.real = ai.extract_questions

        def stub(subject, topics, mime, data, **kw):
            self.calls.append((subject, list(topics), mime, len(data)))
            return fake_rows(n=2, start=10 * len(self.calls))
        ai.extract_questions = stub

    def tearDown(self):
        ai.extract_questions = self.real

    @unittest.skipUnless(HAS_PYPDF, "pypdf is not installed (python3 -I hides user-installed packages)")
    def test_pdf_is_split_read_and_reviewed(self):
        b = imports.new_batch(self.conn, self.ws, "pdf", "pyq.pdf", "pyq", "JEE Main 2023")
        info = imports.add_pdf(self.conn, b, blank_pdf(7))
        self.assertEqual((info["pages"], info["chunks"]), (7, 3))
        for i in range(3):
            self.assertEqual(imports.extract_chunk(self.conn, b, i)["found"], 2)
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.calls[0][2], "application/pdf")
        self.assertIn("Kinematics", self.calls[0][1])
        again = imports.extract_chunk(self.conn, b, 1)  # a retry must not read or stage twice
        self.assertTrue(again["repeat"])
        self.assertEqual(len(self.calls), 3)
        d = imports.batch_detail(self.conn, b)
        self.assertEqual(len(d["items"]), 6)
        self.assertEqual([x["label"] for x in d["items"][::2]], ["pages 1 to 3", "pages 4 to 6", "page 7"])
        self.assertTrue(d["items"][0]["difficulty_ai"])
        self.assertTrue(d["items"][1]["has_figure"])
        self.assertIsNotNone(d["items"][0]["topic_id"])

    @unittest.skipUnless(HAS_PYPDF, "pypdf is not installed (python3 -I hides user-installed packages)")
    def test_save_only_reviewed_valid_questions(self):
        b = imports.new_batch(self.conn, self.ws, "pdf", "pyq.pdf", "pyq", "JEE Main 2023")
        imports.add_pdf(self.conn, b, blank_pdf(2))
        imports.extract_chunk(self.conn, b, 0)
        items = imports.batch_detail(self.conn, b)["items"]
        first, second = items  # the second has no answer in its source
        second["answer"] = "AB"  # a wrong answer stops a save; a missing one does not (see test_save_without_answer)
        res = imports.save_items(self.conn, b, items)
        self.assertEqual([r["ok"] for r in res], [True, False])
        self.assertIn("correct option", res[1]["error"])
        row = self.conn.execute("SELECT * FROM questions WHERE text = ?", (first["text"],)).fetchone()
        self.assertEqual((row["source"], row["source_ref"], row["difficulty"], row["difficulty_auto"], row["answer"]),
                         ("pyq", "JEE Main 2023", 3, 1, "B"))
        # fix the answer, save again: it works and the saved one is not saved twice
        second["answer"] = "C"
        res = imports.save_items(self.conn, b, [first, second])
        self.assertEqual([r["ok"] for r in res], [False, True])
        d = imports.batch_detail(self.conn, b)
        self.assertEqual((len(d["items"]), d["saved"]), (0, 2))

    @unittest.skipUnless(HAS_PYPDF, "pypdf is not installed (python3 -I hides user-installed packages)")
    def test_a_question_starred_in_review_is_saved_starred(self):
        b = imports.new_batch(self.conn, self.ws, "pdf", "pyq.pdf", "pyq", "JEE Main 2023")
        imports.add_pdf(self.conn, b, blank_pdf(2))
        imports.extract_chunk(self.conn, b, 0)
        first, second = imports.batch_detail(self.conn, b)["items"]
        first["starred"] = True
        second["answer"] = second["answer"] or "A"
        res = imports.save_items(self.conn, b, [first, second])
        self.assertEqual([r["ok"] for r in res], [True, True])
        rows = dict(self.conn.execute("SELECT text, starred FROM questions WHERE source_ref = 'JEE Main 2023'").fetchall())
        self.assertEqual((rows[first["text"]], rows[second["text"]]), (1, 0))

    @unittest.skipUnless(HAS_PYPDF, "pypdf is not installed (python3 -I hides user-installed packages)")
    def test_save_without_answer(self):
        b = imports.new_batch(self.conn, self.ws, "pdf", "pyq.pdf", "pyq", "")
        imports.add_pdf(self.conn, b, blank_pdf(2))
        imports.extract_chunk(self.conn, b, 0)
        items = imports.batch_detail(self.conn, b)["items"]
        self.assertEqual(items[1]["answer"], "")
        res = imports.save_items(self.conn, b, items)
        self.assertEqual([r["ok"] for r in res], [True, True])
        row = self.conn.execute("SELECT answer FROM questions WHERE text = ?", (items[1]["text"],)).fetchone()
        self.assertEqual(row["answer"], "")

    def test_duplicates_are_skipped_before_review_and_checked_again_on_save(self):
        first = {"topic_id": self.topics[0], "qtype": "mcq_single", "difficulty": "easy",
                 "text": "Extracted question 10 with $x^2$", "opt_a": "a", "opt_b": "b",
                 "opt_c": "c", "opt_d": "d", "answer": "A"}
        engine.add_question(self.conn, self.ws, first)
        b = imports.new_batch(self.conn, self.ws, "photos", "photo")
        imports.add_image(self.conn, b, PNG)
        imports.extract_chunk(self.conn, b, 0)
        review = imports.batch_detail(self.conn, b)
        self.assertEqual(review["duplicates_skipped"], 1)
        self.assertEqual([i["text"] for i in review["items"]], ["Extracted question 11 with $x^2$"])
        item = review["items"][0]
        engine.add_question(self.conn, self.ws, dict(first, text=item["text"]))
        self.assertEqual(imports.save_items(self.conn, b, [item]),
                         [{"id": item["id"], "ok": True, "skipped": "duplicate"}])
        self.assertEqual(imports.batch_detail(self.conn, b)["duplicates_skipped"], 2)

    def test_fallback_and_multiple_topics_are_saved_on_one_question(self):
        b = imports.new_batch(self.conn, self.ws, "photos", "photo")
        imports.add_image(self.conn, b, PNG)
        q = fake_rows(topic="Kinematics applications", n=1)[0]
        q["text"] = "Kinematics with laws of motion"
        # Gemini can select a related listed topic at low confidence; close alternatives belong on the same row.
        with mock.patch.object(ai, "extract_questions", return_value=[q]), mock.patch.object(ai, "enabled", return_value=True), \
             mock.patch.object(ai, "pick_topics", return_value=[(str(self.topics[0]), .4, tuple(map(str, self.topics[1:])))]) as pick:
            imports.extract_chunk(self.conn, b, 0)
        self.assertTrue(pick.call_args.kwargs["closest"])
        item = imports.batch_detail(self.conn, b)["items"][0]
        self.assertEqual(item["topic_id"], self.topics[0])
        self.assertEqual(item["topics"], self.topics[1:])
        self.assertTrue(imports.save_items(self.conn, b, [item])[0]["ok"])
        qids = [self.conn.execute(
            f"SELECT id FROM questions q WHERE text = ? AND {engine.in_topic_sql('q')}", (q["text"], t, t)
        ).fetchone()[0] for t in self.topics]
        self.assertEqual(len(set(qids)), 1)

    def test_routed_duplicate_is_checked_in_the_destination_not_home(self):
        subject = self.conn.execute("INSERT INTO subjects (name) VALUES ('Chemistry')").lastrowid
        topic = self.conn.execute("INSERT INTO topics (subject_id, name) VALUES (?, 'Solutions')", (subject,)).lastrowid
        bank = self.conn.execute("INSERT INTO workspaces (subject_id, batch_id) SELECT ?, batch_id FROM workspaces WHERE id = ?",
                                 (subject, self.ws)).lastrowid
        q = fake_rows(topic="Chemistry: Solutions", n=1)[0]
        data = {"topic_id": self.topics[0], "qtype": "mcq_single", "difficulty": "easy", "text": q["text"],
                "opt_a": "a", "opt_b": "b", "opt_c": "c", "opt_d": "d", "answer": "A"}
        engine.add_question(self.conn, self.ws, data)
        with mock.patch.object(ai, "extract_questions", return_value=[q]):
            b = imports.new_batch(self.conn, self.ws, "photos", "routed", route=[self.ws, bank])
            imports.add_image(self.conn, b, PNG)
            imports.extract_chunk(self.conn, b, 0)
            self.assertEqual(imports.batch_detail(self.conn, b)["items"][0]["ws_id"], bank)
            engine.add_question(self.conn, bank, dict(data, topic_id=topic))
            self.assertEqual(imports.batch_detail(self.conn, b)["duplicates_skipped"], 1)
            self.assertEqual(imports.batch_detail(self.conn, b)["items"], [])

    def test_csv_skips_duplicates_and_uses_named_and_related_topics(self):
        csv = ("topic,type,question,option_a,option_b,option_c,option_d,answer\n"
               "Kinematics|Laws of Motion,single,Two chapters?,1,2,3,4,A\n"
               "Work and Energy Problems,single,Find the net work and energy,1,2,3,4,A\n"
               "Laws of Motion,single,TWO   CHAPTERS?,1,2,3,4,A\n")
        with mock.patch.object(ai, "enabled", return_value=False):
            res = engine.import_csv(self.conn, self.ws, csv)
            again = engine.import_csv(self.conn, self.ws, csv)
        self.assertEqual((res["added"], res["skipped"], res["unsorted"], res["errors"]), (2, 1, 0, []))
        self.assertEqual((again["added"], again["skipped"]), (0, 3))
        self.assertEqual(self.conn.execute("SELECT topic_id FROM questions WHERE text = 'Find the net work and energy'").fetchone()[0],
                         self.topics[2])
        self.assertEqual(self.conn.execute("SELECT qt.topic_id FROM question_topics qt JOIN questions q ON q.id = qt.question_id "
                                           "WHERE q.text = 'Two chapters?'").fetchone()[0], self.topics[1])

    def test_photos_skip_discard_and_purge(self):
        b = imports.new_batch(self.conn, self.ws, "photos", "photos")
        with self.assertRaises(engine.EngineError):
            imports.add_image(self.conn, b, b"not an image")
        imports.add_image(self.conn, b, PNG)
        imports.add_image(self.conn, b, PNG)
        self.assertEqual(imports.get_batch(self.conn, b)["chunks"], 2)
        self.assertEqual(imports.open_batches(self.conn, self.ws)[0]["unread"], 2)
        imports.extract_chunk(self.conn, b, 0)
        imports.extract_chunk(self.conn, b, 1)
        ids = [i["id"] for i in imports.batch_detail(self.conn, b)["items"]]
        imports.skip_items(self.conn, b, ids[:2])
        self.assertEqual(len(imports.batch_detail(self.conn, b)["items"]), len(ids) - 2)
        path, mime = imports.chunk_path(b, 0)
        self.assertEqual(mime, "image/png")
        imports.discard_batch(self.conn, b)
        self.assertFalse(os.path.exists(path))
        with self.assertRaises(engine.EngineError):
            imports.get_batch(self.conn, b)

    def test_bad_pdf_and_wrong_kind(self):
        b = imports.new_batch(self.conn, self.ws, "pdf", "x.pdf")
        with self.assertRaises(engine.EngineError):
            imports.add_pdf(self.conn, b, b"hello")
        with self.assertRaises(engine.EngineError):
            imports.add_image(self.conn, b, PNG)

    def test_csv_import_carries_source(self):
        csv_text = ("topic,type,difficulty,question,option_a,option_b,option_c,option_d,answer,solution\n"
                    "Kinematics,single,easy,Source test question?,1,2,3,4,A,\n")
        engine.import_csv(self.conn, self.ws, csv_text, source="pyq", source_ref="JEE Advanced 2022")
        row = self.conn.execute("SELECT source, source_ref FROM questions WHERE text = 'Source test question?'").fetchone()
        self.assertEqual((row[0], row[1]), ("pyq", "JEE Advanced 2022"))


if __name__ == "__main__":
    unittest.main(verbosity=2)


class ReplyRepairTests(unittest.TestCase):
    def test_latex_backslashes_the_model_forgot_to_double(self):
        import ai
        raw = ('[{"number": "6", "text": "Loops $\\vec{B}$, $\\frac{1}{2}\\theta \\nu$, $\\\\alpha$\\nnext line",'
               ' "type": "mcq_multi", "options": ["$\\rho$", "b", "c", "d"]}]')
        q = ai.parse_extracted(raw)
        self.assertEqual(len(q), 1)
        self.assertEqual(q[0]["text"], "Loops $\\vec{B}$, $\\frac{1}{2}\\theta \\nu$, $\\alpha$\nnext line")
        self.assertEqual(q[0]["options"][0], "$\\rho$")

    def test_numerical_answers_may_be_ranges(self):
        self.assertEqual(engine.numeric_answer("[0.45 - 0.55]"), "0.45 to 0.55")
        self.assertEqual(engine.numeric_answer("1.40-1.30"), "1.3 to 1.4")
        self.assertEqual(engine.numeric_answer("-1.5 - -1.2"), "-1.5 to -1.2")
        self.assertEqual(engine.numeric_answer("12.5"), "12.5")
        with self.assertRaises(ValueError):
            engine.numeric_answer("about 3")
        q = engine.clean_fields({"qtype": "numerical", "difficulty": "easy", "text": "x", "answer": "[7.30 - 7.70]"})
        self.assertEqual(q["answer"], "7.3 to 7.7")
