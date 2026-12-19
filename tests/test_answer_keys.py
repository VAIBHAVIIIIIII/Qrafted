"""Answer keys (Dec 19 2026): a key or hints and solutions printed after a set of questions, or a separate key file
added in review, are matched to the questions by section and number, even when every exercise or level numbers its
questions from 1 again. Hints are kept in front of the solution. Gemini never runs here."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
os.environ.setdefault("QRAFTED_UPLOADS", tempfile.mkdtemp())
os.environ.setdefault("QRAFTED_FIGURES", tempfile.mkdtemp())
import ai  # noqa: E402
import docx_samples  # noqa: E402
import engine  # noqa: E402
import imports  # noqa: E402
import server  # noqa: E402
from test_engine import make_world  # noqa: E402
from test_solutions import typed_pdf  # noqa: E402
from test_upload_reliability import row  # noqa: E402


class HintTests(unittest.TestCase):
    def test_hint_goes_in_front_of_the_solution(self):
        self.assertEqual(ai.with_hint("v = 5 m/s", "Hint: use v = d/t"), "Hint: use v = d/t\n\nv = 5 m/s")
        self.assertEqual(ai.with_hint("", "use energy"), "Hint: use energy")
        self.assertEqual(ai.with_hint("Use energy conservation.", "energy conservation"), "Use energy conservation.")
        self.assertEqual(ai.with_hint("x", ""), "x")

    def test_key_entries_keep_section_and_hint(self):
        reply = json.dumps({"answer_key": [{"section": "Level 2", "number": "3", "answer": "C", "hint": "Hint- think of g",
                                            "solution": ""}, {"number": "", "answer": "A"}]})
        self.assertEqual(ai.parse_answer_key(reply), [{"section": "Level 2", "number": "3", "answer": "C", "solution": "Hint: think of g"}])

    def test_question_hint_joins_its_solution(self):
        reply = json.dumps({"questions": [dict(row(), hint="Use v = d/t", solution="5")]})
        self.assertEqual(ai.parse_extracted(reply)[0]["solution"], "Hint: Use v = d/t\n\n5")


class MatchCase(unittest.TestCase):
    def setUp(self):
        self.conn, self.ws, self.topics, _ = make_world(n_per_topic=1)
        self.batch = imports.new_batch(self.conn, self.ws, "pdf", "book.pdf", use_ai=True)

    def stage(self, number, level=0, answer="", answer_from="", chunk=0, text=None):
        it = {"text": text or f"Question {number} of level {level}: a body moves {number} m in 1 s.", "qtype": "mcq_single",
              "options": ["1", "2", "3", "4"], "answer": answer, "answer_from": answer_from, "solution": "",
              "number": str(number), "level": level, "topic_id": self.topics[0]}
        return self.conn.execute("INSERT INTO staged_questions (batch_id, chunk, data) VALUES (?, ?, ?)",
                                 (self.batch, chunk, json.dumps(it))).lastrowid

    def key(self, entries):
        self.conn.execute("UPDATE import_batches SET answer_key = ? WHERE id = ?", (json.dumps(entries), self.batch))
        return imports.apply_answer_key(self.conn, self.batch)

    def answers(self):
        return [(it["level"], it["number"], it["answer"], it.get("answer_from")) for it in
                (json.loads(r[0]) for r in self.conn.execute("SELECT data FROM staged_questions WHERE batch_id = ? ORDER BY id", (self.batch,)))]

    def report(self):
        return json.loads(imports.get_batch(self.conn, self.batch)["report"])["answer_key"]


class MatchTests(MatchCase):
    def test_levels_that_number_from_one_again(self):
        for lvl in (1, 2):
            for n in (1, 2, 3):
                self.stage(n, lvl)
        e = [{"section": "Level - I", "number": "1", "answer": "A"}, {"section": "Level-1", "number": "2", "answer": "B"},
             {"section": "LEVEL 1", "number": "3", "answer": "C"}, {"section": "Level II", "number": "1", "answer": "D"},
             {"section": "Level 2", "number": "2", "answer": "A"}, {"section": "Level 2", "number": "3", "answer": "B"}]
        self.assertEqual(self.key([dict(x, chunk=5, pos=i, source="pdf") for i, x in enumerate(e)]), 6)
        self.assertEqual([a[2] for a in self.answers()], ["A", "B", "C", "D", "A", "B"])
        self.assertEqual(self.report()["unmatched_count"], 0)

    def test_sections_counted_from_where_numbering_starts_again(self):
        # no level headings: Exercise A and Exercise B both start at 1, and so does their key after each set
        for n in (1, 2):
            self.stage(n, chunk=0)
        for n in (1, 2):
            self.stage(n, chunk=1)
        e = [dict(number="1", answer="B", section="Exercise A", chunk=0, pos=0), dict(number="2", answer="C", section="Exercise A", chunk=0, pos=1),
             dict(number="1", answer="D", section="Exercise B", chunk=1, pos=0), dict(number="2", answer="A", section="Exercise B", chunk=1, pos=1)]
        self.assertEqual(self.key(e), 4)
        self.assertEqual([a[2] for a in self.answers()], ["B", "C", "D", "A"])

    def test_a_repeated_number_without_sections_stays_unmatched(self):
        self.stage(1), self.stage(2), self.stage(1, chunk=1)
        self.key([{"number": "1", "answer": "B"}, {"number": "2", "answer": "C"}])
        self.assertEqual([a[2] for a in self.answers()], ["", "C", ""])
        self.assertEqual(self.report()["unmatched"], ["Q1"])

    def test_key_replaces_an_ai_worked_answer_but_not_a_printed_one(self):
        self.stage(1, answer="A", answer_from="ai")
        self.stage(2, answer="A", answer_from="source")
        self.key([{"number": "1", "answer": "C"}, {"number": "2", "answer": "D"}])
        self.assertEqual([(a[2], a[3]) for a in self.answers()], [("C", "key"), ("A", "source")])

    def test_unmatched_entries_are_reported_with_their_section(self):
        self.stage(1, 1)
        self.key([{"section": "Level 1", "number": "1", "answer": "A"}, {"section": "Level 1", "number": "9", "answer": "B"}])
        r = self.report()
        self.assertEqual((r["answers_from_key"], r["unmatched"]), (1, ["Level 1 Q9"]))


class KeyFileTests(MatchCase):
    def test_typed_pdf_key_without_ai(self):
        for n in (1, 2, 3):
            self.stage(n)
        with mock.patch.object(ai, "enabled", return_value=False):
            entries = imports.read_answer_key_file("key.pdf", typed_pdf("ANSWER KEY\n1. (B)  2. (C)  3. (A)\n" +
                                                   "\n".join(f"Filler line {i} so the page reads as typed text." for i in range(20))))
        report = imports.add_answer_key(self.conn, self.batch, entries)
        self.assertEqual(report["added"], 3)
        self.assertEqual([a[2] for a in self.answers()], ["B", "C", "A"])

    def test_word_key_goes_to_gemini_as_text(self):
        self.stage(4)
        data = docx_samples.build([docx_samples.para(docx_samples.run("4. B"))])
        with mock.patch.object(ai, "enabled", return_value=True), \
                mock.patch.object(ai, "read_answer_key", return_value=[{"section": "", "number": "4", "answer": "B", "solution": ""}]) as read:
            entries = imports.read_answer_key_file("key.docx", data)
        self.assertIn("4. B", read.call_args.kwargs["text"])
        imports.add_answer_key(self.conn, self.batch, entries)
        self.assertEqual(self.answers()[0][2], "B")

    def test_long_pdf_key_is_read_in_parts(self):
        from test_imports import blank_pdf
        with mock.patch.object(ai, "enabled", return_value=True), \
                mock.patch.object(ai, "read_answer_key", return_value=[]) as read:
            imports.read_answer_key_file("key.pdf", blank_pdf(12))
        self.assertEqual(read.call_count, 3)

    def test_a_second_key_file_is_its_own_source(self):
        self.stage(1), self.stage(2)
        imports.add_answer_key(self.conn, self.batch, [{"number": "1", "answer": "A"}])
        imports.add_answer_key(self.conn, self.batch, [{"number": "2", "answer": "B"}])
        sources = {e["source"] for e in json.loads(imports.get_batch(self.conn, self.batch)["answer_key"])}
        self.assertEqual(sources, {"file1", "file2"})
        self.assertEqual([a[2] for a in self.answers()], ["A", "B"])

    def test_no_numbered_answers_is_an_error(self):
        with self.assertRaises(engine.EngineError):
            imports.add_answer_key(self.conn, self.batch, [{"number": "", "answer": "B"}])

    def test_other_files_are_refused(self):
        with self.assertRaises(engine.EngineError):
            imports.read_answer_key_file("key.txt", b"1. B 2. C")

    def test_review_has_the_button(self):
        js = open(os.path.join(os.path.dirname(HERE), "static", "app.js"), encoding="utf-8").read()
        self.assertIn("/answer-key?name=${encodeURIComponent(f.name)}", js)
        self.assertIn("'Add answer key'", js)
        self.assertTrue(callable(server.import_answer_key))


if __name__ == "__main__":
    unittest.main()
