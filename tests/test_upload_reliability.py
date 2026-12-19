"""Uploads that survive a busy AI and read every question right (Dec 19 2026):
- pages are read in the background, busy answers are waited out, failed parts are set aside and tried again;
- each PDF part carries the next page, so options that run over a page break are read whole;
- every question gets a topic (several when it covers several, the nearest one when none is named);
- a question with a diagram waits for the teacher to crop it.
Gemini never runs here: ai.extract_questions is replaced."""
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
os.environ.setdefault("QRAFTED_UPLOADS", tempfile.mkdtemp())
os.environ.setdefault("QRAFTED_FIGURES", tempfile.mkdtemp())
import ai  # noqa: E402
import db  # noqa: E402
import imports  # noqa: E402
import parsers  # noqa: E402
import readqueue  # noqa: E402
import syllabus  # noqa: E402
from test_engine import make_world  # noqa: E402
from test_imports import blank_pdf  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def row(text="A body moves 5 m in 1 s. Its speed is", topic="Kinematics", options=("5", "10", "1", "0"), **kw):
    r = {"text": text, "qtype": "mcq_single", "options": list(options), "answer": "", "solution": "", "topic": topic,
         "difficulty": "easy", "has_figure": False, "figure_note": "", "figure_page": "1", "question_box": [],
         "figure_box": [], "question_with_options_box": [], "left": [], "right": [], "passage_key": "", "passage": "",
         "number": "", "topics": [], "level": 0}
    r.update(kw)
    return r


def db_path(conn):
    return conn.execute("PRAGMA database_list").fetchone()["file"]


class Base(unittest.TestCase):
    def setUp(self):
        self.conn, self.ws, self.topics, _ = make_world(n_per_topic=1)
        self.conn.commit()
        self.rows = [row()]
        self.calls = []

        def fake(subject, topics, mime, data, **kw):
            self.calls.append(kw)
            rows = self.rows(kw, data) if callable(self.rows) else self.rows
            return {"questions": [dict(r) for r in rows], "answer_key": [], "truncated": False}
        patcher = mock.patch.object(ai, "extract_questions", side_effect=fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        # no AI topic picking unless a test asks for it
        p2 = mock.patch.object(ai, "enabled", return_value=False)
        p2.start()
        self.addCleanup(p2.stop)

    def staged(self, batch):
        return [json.loads(r[0]) for r in self.conn.execute(
            "SELECT data FROM staged_questions WHERE batch_id = ? AND status = 'pending' ORDER BY chunk, id", (batch,))]

    def pdf_batch(self, pages):
        b = imports.new_batch(self.conn, self.ws, "pdf", "book.pdf", use_ai=True)
        imports.add_pdf(self.conn, b, blank_pdf(pages))
        return b


class PageBreakTests(Base):
    def test_each_part_carries_the_next_page_and_says_so(self):
        b = self.pdf_batch(7)
        batch = imports.get_batch(self.conn, b)
        self.assertEqual([imports.chunk_layout(batch, i) for i in range(3)], [(3, True), (3, True), (1, False)])
        from pypdf import PdfReader
        pages = [len(PdfReader(imports.chunk_path(b, i)[0]).pages) for i in range(3)]
        self.assertEqual(pages, [4, 4, 1])  # three own pages plus the next one; the last part has none after it
        for i in range(3):
            imports.extract_chunk(self.conn, b, i)
        self.assertEqual(self.calls, [{"own_pages": 3, "lookahead": True}, {"own_pages": 3, "lookahead": True},
                                      {"own_pages": 1, "lookahead": False}])
        self.assertEqual(imports.batch_detail(self.conn, b)["items"][0]["source_pages"], 4)

    def test_the_prompt_tells_gemini_to_join_options_across_the_break(self):
        note = ai._pages_note(3, True)
        self.assertIn("Page 4 is attached ONLY", note)
        self.assertIn("all its options", note)
        self.assertIn("ONE", ai.SYSTEM_EXTRACT.split("Page breaks:")[1][:400])
        self.assertNotIn("cut off at the\n  edge of the page", ai.SYSTEM_EXTRACT)

    def test_a_leftover_piece_of_options_is_dropped(self):
        b = self.pdf_batch(2)
        self.rows = [row(text="(C) 2.5 m/s (D) 20 m/s", options=("", "", "", "")), row()]
        imports.extract_chunk(self.conn, b, 0)
        self.assertEqual([it["text"] for it in self.staged(b)], [row()["text"]])

    def test_missing_options_are_flagged_for_review(self):
        b = self.pdf_batch(1)
        self.rows = [row(options=("10 m/s", "5 m/s", "", ""))]
        imports.extract_chunk(self.conn, b, 0)
        self.assertEqual(self.staged(b)[0]["options_incomplete"], 2)

    def test_a_cut_off_reply_is_read_again_page_by_page(self):
        b = self.pdf_batch(4)
        seen = []

        def fake(subject, topics, mime, data, **kw):
            seen.append(kw)
            if kw.get("own_pages") == 3:  # the whole part: the reply hit the output limit after one question
                return {"questions": [row(text="Q on page 1")], "answer_key": [], "truncated": True}
            n = len(seen) - 1
            return {"questions": [row(text=f"Question from page {n}", figure_page="1")], "answer_key": [], "truncated": False}
        with mock.patch.object(ai, "extract_questions", side_effect=fake):
            imports.extract_chunk(self.conn, b, 0)
        self.assertEqual(seen[1:], [{"own_pages": 1, "lookahead": True}] * 3)
        items = self.staged(b)
        self.assertEqual([it["text"] for it in items], ["Question from page 1", "Question from page 2", "Question from page 3"])
        self.assertEqual([str(it["source_page"]) for it in items], ["1", "2", "3"])

    def test_typed_pdf_headers_and_page_numbers_do_not_join_the_options(self):
        lines = [{"text": t, "page": p, "images": []} for p, t in [
            (1, "Physics Module - Kinematics"), (1, "4. A car starts from rest. Its final speed is"), (1, "(A) 10 m/s"),
            (1, "(B) 5 m/s"), (1, "Page 1"), (2, "Physics Module - Kinematics"), (2, "(C) 2.5 m/s"), (2, "(D) 20 m/s"),
            (2, "5. A stone falls for 2 s. The distance is"), (2, "(A) 20 m"), (2, "(B) 10 m"), (2, "(C) 40 m"),
            (2, "(D) 5 m"), (2, "Page 2")]]
        parsed = parsers.parse(parsers.drop_page_furniture(lines), " ")
        self.assertEqual([q["options"] for q in parsed["questions"]],
                         [["10 m/s", "5 m/s", "2.5 m/s", "20 m/s"], ["20 m", "10 m", "40 m", "5 m"]])


class TopicTests(Base):
    def test_several_topics_are_all_kept_and_names_match_loosely(self):
        b = self.pdf_batch(1)
        self.rows = [row(topic="kinematics.", topics=["Laws  of motion", "Work & Energy"])]
        imports.extract_chunk(self.conn, b, 0)
        it = self.staged(b)[0]
        self.assertEqual(it["topic_id"], self.topics[0])
        self.assertEqual(sorted(it["topics"]), sorted(self.topics[1:]))

    def test_a_question_with_no_named_topic_takes_its_neighbours(self):
        b = self.pdf_batch(1)
        self.rows = [row(text="Q1 velocity"), row(text="Zzz qqq", topic=""), row(text="Q3 velocity")]
        imports.extract_chunk(self.conn, b, 0)
        items = self.staged(b)
        self.assertEqual(items[1]["topic_id"], self.topics[0])
        self.assertEqual(items[1]["topic_how"], "nearby")
        self.assertFalse(items[1]["topic_unsorted"])

    def test_alone_it_takes_the_uploads_usual_topic_then_the_closest_name(self):
        b = self.pdf_batch(7)
        self.rows = [row(text="Q laws", topic="Laws of Motion"), row(text="Q laws 2", topic="Laws of Motion")]
        imports.extract_chunk(self.conn, b, 0)
        self.rows = [row(text="Xyzzy plugh", topic="")]
        imports.extract_chunk(self.conn, b, 1)
        it = self.staged(b)[-1]
        self.assertEqual((it["topic_id"], it["topic_how"]), (self.topics[1], "nearby"))
        # a fresh upload with nothing read yet and no word to go by: still a topic, marked as a guess
        b2 = self.pdf_batch(1)
        self.rows = [row(text="Xyzzy plugh", topic="")]
        imports.extract_chunk(self.conn, b2, 0)
        it = self.staged(b2)[0]
        self.assertEqual((it["topic_id"], it["topic_how"], it["topic_unsorted"]), (self.topics[0], "closest", False))

    def test_closest_name_shares_words_with_the_question(self):
        rows = {1: [{"id": 7, "chapter": "Mechanics", "name": "Kinematics"}, {"id": 8, "chapter": "Energy", "name": "Work and Energy"}]}
        self.assertEqual(imports._closest_topic("the energy stored in a spring", rows), (8, 1))

    def test_the_ai_is_told_never_to_answer_none(self):
        with mock.patch.object(ai, "_call", return_value='{"topics":[{"n":1,"id":"7","confidence":0.4,"also":["8"]}]}') as call:
            out = ai.pick_topics("Physics", [{"id": 7, "chapter": "A", "name": "a"}, {"id": 8, "chapter": "B", "name": "b"}],
                                 ["q"], closest=True)
        self.assertEqual(out, [("7", 0.4, ("8",))])
        self.assertIn("Never answer none", call.call_args.kwargs["system"])


class CropTests(Base):
    def test_a_diagram_waits_for_the_teacher_to_crop_it(self):
        b = imports.new_batch(self.conn, self.ws, "photos", "shot")
        imports.add_image(self.conn, b, PNG)
        self.rows = [row(has_figure=True, figure_note="circuit", question_with_options_box=[100, 50, 600, 950])]
        with mock.patch.object(ai, "locate_diagram", side_effect=AssertionError("no AI cropping by default")):
            imports.extract_chunk(self.conn, b, 0)
        it = imports.batch_detail(self.conn, b)["items"][0]
        self.assertTrue(it["needs_crop"])
        self.assertIsNone(it["figure_id"])
        self.assertEqual(it["source_question_box"], [100, 50, 600, 950])  # the crop screen starts from this box

    def test_attaching_a_picture_clears_the_flag(self):
        import figures
        from test_figures import png
        b = imports.new_batch(self.conn, self.ws, "photos", "shot")
        imports.add_image(self.conn, b, PNG)
        self.rows = [row(has_figure=True)]
        imports.extract_chunk(self.conn, b, 0)
        item = imports.batch_detail(self.conn, b)["items"][0]
        imports.set_figure(self.conn, b, item["id"], figures.store_figure(self.conn, self.ws, png((300, 200))))
        item = imports.batch_detail(self.conn, b)["items"][0]
        self.assertFalse(item["needs_crop"])


class QuestionShapeTests(Base):
    """Her three cases (Dec 19 2026): statements before the real options, a diagram mid-text, picture options."""

    def test_picture_options_stay_a_choice_question_and_wait_for_crops(self):
        b = self.pdf_batch(1)
        self.rows = [row(options=("", "", "", ""), option_pictures=True)]
        imports.extract_chunk(self.conn, b, 0)
        it = self.staged(b)[0]
        self.assertEqual(it["qtype"], "mcq_single")  # not turned into a numerical question for lack of words
        self.assertTrue(it["picture_options"] and it["needs_crop"])
        self.assertNotIn("options_incomplete", it)

    def test_a_matching_table_is_read_as_text_not_a_diagram(self):
        b = self.pdf_batch(1)
        self.rows = [row(text="Match Column I with Column II.", qtype="matrix", options=("", "", "", ""),
                         left=["Speed", "Velocity", "Force", "Work"], right=["N", "J", "m/s (vector)", "m/s"],
                         has_figure=True, figure_note="matching table"),
                     row(text="Match the graphs with the motions.", qtype="matrix", options=("", "", "", ""),
                         left=["Graph A", "Graph B"], right=["Uniform", "Accelerated"], has_figure=True,
                         figure_note="velocity-time graphs"),
                     row(text="Find the current in the circuit.", has_figure=True, figure_note="circuit")]
        imports.extract_chunk(self.conn, b, 0)
        table, graphs, circuit = self.staged(b)
        self.assertEqual((table["qtype"], table["has_figure"], table.get("needs_crop", False)), ("matrix", False, False))
        self.assertEqual(table["left"], ["Speed", "Velocity", "Force", "Work"])
        self.assertTrue(graphs["needs_crop"])  # columns of drawings still need their crop
        self.assertTrue(circuit["needs_crop"])  # a real diagram is still flagged
        self.assertIn("NOT a figure", ai.SYSTEM_EXTRACT)

    def test_the_prompts_cover_the_three_cases(self):
        self.assertIn("Statement lists", ai.SYSTEM_EXTRACT)
        self.assertIn("[[DIAGRAM]]", ai.SYSTEM_EXTRACT)
        self.assertIn("option_pictures", ai.SYSTEM_EXTRACT + ai.PROMPT_EXTRACT)
        self.assertTrue(ai.parse_extracted('{"questions":[{"text":"q","option_pictures":true}]}')[0]["option_pictures"])

    def test_typed_statements_stay_in_the_question_on_their_own_lines(self):
        lines = []
        for n in range(1, 6):
            lines += [f"{n}. A body moves {n} m in 1 s. Its speed is", "(a) 5 m/s (b) 10 m/s (c) 1 m/s (d) 0"]
        lines += ["6. Consider the following statements:", "(A) Speed is a scalar.", "(B) Velocity is a vector.",
                  "(C) Distance can be negative.", "(D) Displacement can be zero.", "Choose the correct answer:",
                  "(1) A and B only", "(2) A, B and D only", "(3) C and D only", "(4) All of these"]
        q = parsers.parse([{"text": t, "page": 1, "images": []} for t in lines], " ")["questions"][5]
        self.assertEqual(q["options"], ["A and B only", "A, B and D only", "C and D only", "All of these"])
        self.assertIn("\n(B) Velocity is a vector.\n", q["text"])

    def test_a_marker_left_uncropped_is_not_saved(self):
        self.assertEqual(imports._question_data({"text": "Before\n[[DIAGRAM]]\nafter"})["text"], "Before\nafter")


class MatchingAndLevelTests(Base):
    """Her example (Dec 19 2026): a Set 1 / Set 2 table, "The correct match is", four rows of codes under A B C D.
    And combined PDFs: each question takes the level of the heading above it."""

    TABLE = ("| Set - 1 (Conc) | Set - 2 (pH) |\n| I. $10^{-1}$ M HCl | A. 0.6990 |\n| II. $10^{-1}$ M $H_2SO_4$ | B. Between 1 & 2 |\n"
             "| III. $10^{-1}$ M $CH_3COOH$ | C. Between 6 & 7 |\n| IV. $10^{-8}$ M HCl solution | D. 1 |")

    def test_her_example_as_gemini_is_told_to_read_it(self):
        b = self.pdf_batch(1)
        self.rows = [row(text="Match the concentrations with the pH.\n" + self.TABLE + "\nThe correct match is",
                         options=("A-III, B-II, C-I, D-IV", "A-II, B-III, C-IV, D-I", "A-IV, B-I, C-III, D-II",
                                  "A-I, B-IV, C-II, D-III"), has_figure=True, figure_note="table", number="23")]
        imports.extract_chunk(self.conn, b, 0)
        it = self.staged(b)[0]
        self.assertEqual((it["qtype"], it["has_figure"], it.get("needs_crop", False)), ("mcq_single", False, False))
        self.assertIn("| IV. $10^{-8}$ M HCl solution | D. 1 |", it["text"])  # the wrapped cell is one cell
        self.assertEqual(it["options"][0], "A-III, B-II, C-I, D-IV")
        self.assertIn("The correct match is", ai.SYSTEM_EXTRACT.replace('"', ""))

    def test_her_example_read_as_columns_with_code_rows(self):
        b = self.pdf_batch(1)
        self.rows = [row(text="The correct match is", qtype="matrix", has_figure=True, figure_note="table",
                         left=["10^-1 M HCl", "10^-1 M H2SO4", "10^-1 M CH3COOH", "10^-8 M HCl solution"],
                         right=["0.6990", "Between 1 & 2", "Between 6 & 7", "1"],
                         options=("III II I IV", "II III IV I", "IV I III II", "I IV II III"))]
        imports.extract_chunk(self.conn, b, 0)
        it = self.staged(b)[0]
        self.assertEqual((it["qtype"], it["has_figure"], it.get("needs_crop", False)), ("mcq_single", False, False))
        self.assertIn("| A. 10^-1 M HCl | P. 0.6990 |", it["text"])
        self.assertEqual(it["options"], ["A-III, B-II, C-I, D-IV", "A-II, B-III, C-IV, D-I", "A-IV, B-I, C-III, D-II",
                                         "A-I, B-IV, C-II, D-III"])

    def test_ordinary_options_are_left_alone(self):
        self.assertEqual(imports.coded_options(["5 m/s", "10 m/s", "1 m/s", "0"]), ["5 m/s", "10 m/s", "1 m/s", "0"])

    def test_levels_come_from_the_headings_in_a_combined_pdf(self):
        b = self.pdf_batch(7)
        self.rows = {0: [row(text="L1 first", level=1), row(text="L1 second", level=0)],
                     1: [row(text="Still level 1", level=0), row(text="L2 starts", level=2)],
                     2: [row(text="Still level 2", level=0)]}
        rows = self.rows
        order = []

        def by_part(kw, data):
            return rows[order[-1]]
        self.rows = by_part
        for part in (2, 0, 1):  # out of order, as parallel reading can do
            order.append(part)
            imports.extract_chunk(self.conn, b, part)
        levels = {it["text"]: it["level"] for it in self.staged(b)}
        self.assertEqual(levels, {"L1 first": 1, "L1 second": 1, "Still level 1": 1, "L2 starts": 2, "Still level 2": 2})

    def test_no_heading_uses_the_level_chosen_at_upload(self):
        b = imports.new_batch(self.conn, self.ws, "pdf", "book.pdf", use_ai=True, level=3)
        imports.add_pdf(self.conn, b, blank_pdf(1))
        self.rows = [row(level=0)]
        imports.extract_chunk(self.conn, b, 0)
        self.assertEqual((self.staged(b)[0]["level"], self.staged(b)[0]["level_how"]), (3, "upload"))

    def test_typed_pdf_levels(self):
        lines = ["Level 1"] + [f"{n}. Q one {n}\n" for n in range(1, 4)] + ["Exercise - II"] + [f"{n}. Q two {n}" for n in range(1, 4)]
        out = []
        for t in lines:
            out += [{"text": t.strip(), "page": 1, "images": []}, {"text": "(a) 1 (b) 2 (c) 3 (d) 4", "page": 1, "images": []}] \
                if t[0].isdigit() else [{"text": t, "page": 1, "images": []}]
        self.assertEqual([q["level"] for q in parsers.parse(out, " ")["questions"]], [1, 1, 1, 2, 2, 2])

    def test_jee_advanced_takes_levels_2_to_4_as_easy_medium_hard(self):
        import engine
        self.assertEqual(engine.EXAM_LEVELS["JEE_MAIN"], (0, 1, 2))
        self.assertEqual(engine.EXAM_LEVELS["JEE_ADV"], (0, 2, 3, 4))
        for level, diff in ((1, 3), (2, 3), (3, 1), (4, 1)):
            engine.add_question(self.conn, self.ws, {"topic_id": self.topics[0], "qtype": "numerical", "difficulty": diff,
                                                     "text": f"Level {level} q", "answer": "1", "level": level})
        pool = engine._single_pool(self.conn, self.ws, self.topics[0], "numerical", ("fresh", "used"), None, 0, (),
                                   engine.EXAM_LEVELS["JEE_ADV"], False, engine.LEVEL_DIFFICULTY["JEE_ADV"])
        got = {self.conn.execute("SELECT text FROM questions WHERE id = ?", (r["id"],)).fetchone()[0]: r["difficulty"] for r in pool}
        got = {k: v for k, v in got.items() if k.startswith("Level")}  # questions with no level stay in as they are
        self.assertEqual(got, {"Level 2 q": 1, "Level 3 q": 2, "Level 4 q": 3})


class NoOptionTypeTests(Base):
    """Her KOH question (Dec 19 2026): no options on the page, but Gemini copied the reply shape's mcq_single, so it
    showed as Single correct with four empty options."""

    KOH = "The pH of a sample of KOH solution is 12.3979. The weight of solid KOH of 70% pure required to prepare 2.5 lit of this solution is"

    def test_a_question_with_no_options_is_never_single_correct(self):
        b = self.pdf_batch(1)
        self.rows = [row(text=self.KOH, qtype="mcq_single", options=("", "", "", ""), worked_answer="5")]
        imports.extract_chunk(self.conn, b, 0)
        it = self.staged(b)[0]
        self.assertEqual((it["qtype"], it["answer"], it["answer_from"]), ("numerical", "5", "ai"))
        self.assertTrue(imports.save_items(self.conn, b, imports.batch_detail(self.conn, b)["items"])[0]["ok"])

    def test_integer_type_comes_from_the_page_and_a_decimal_answer_overrules_it(self):
        b = self.pdf_batch(1)
        self.rows = [row(text="Integer type: find n.", qtype="integer", options=("", "", "", ""), worked_answer="3"),
                     row(text="Integer type but decimal.", qtype="integer", options=("", "", "", ""), worked_answer="2.45"),
                     row(text="Numerical value section, whole answer.", qtype="numerical", options=("", "", "", ""), worked_answer="12"),
                     row(text="Printed answer wins.", qtype="numerical", options=("", "", "", ""), answer="7.5", worked_answer="8")]
        imports.extract_chunk(self.conn, b, 0)
        got = [(it["qtype"], it["answer"], it["answer_from"]) for it in self.staged(b)]
        self.assertEqual(got, [("integer", "3", "ai"), ("numerical", "2.45", "ai"), ("numerical", "12", "ai"),
                               ("numerical", "7.5", "source")])

    def test_old_staged_choice_questions_without_options_show_as_numerical(self):
        b = self.pdf_batch(1)
        self.conn.execute("INSERT INTO staged_questions (batch_id, chunk, data) VALUES (?, 0, ?)",
                          (b, json.dumps({"text": self.KOH, "qtype": "mcq_single", "options": ["", "", "", ""], "topic_id": self.topics[0]})))
        self.assertEqual(imports.batch_detail(self.conn, b)["items"][0]["qtype"], "numerical")

    def test_the_prompt_forbids_choice_types_without_options(self):
        self.assertIn("NEVER mcq_single", ai.SYSTEM_EXTRACT)
        self.assertEqual(ai.parse_extracted('{"questions":[{"text":"q","worked_answer":"4"}]}')[0]["worked_answer"], "4")


class LatexTests(Base):
    """Her KOH case (Dec 19 2026): Gemini wrote \\text{KOH} with one backslash, JSON read "\\t" as a tab, and the
    preview showed "extKOH"."""

    REPLY = r'{"questions":[{"text":"The $\text{pH}$ of a sample of $\text{KOH}$ solution is $12.3979$. Find $\frac{1}{2}mv^2$ and $\beta$, $\rho$.\nNext line","options":["$\sqrt{2}$","$\theta$","$\nu$","4"]}]}'

    def test_single_backslashes_keep_their_commands(self):
        q = ai.parse_extracted(self.REPLY)[0]
        self.assertIn(r"$\text{KOH}$", q["text"])
        self.assertIn(r"$\frac{1}{2}mv^2$", q["text"])
        self.assertIn(r"$\beta$, $\rho$.", q["text"])
        self.assertIn("\nNext line", q["text"])  # a real line break stays one
        self.assertEqual(q["options"][:3], [r"$\sqrt{2}$", r"$\theta$", r"$\nu$"])
        self.assertFalse(any(c in q["text"] for c in "\t\x0c\x08\r"))

    def test_broken_text_is_repaired(self):
        broken = "The $\text{pH}$ of $\text{KOH}$ is $\x0crac{1}{2}$, $x\nu$\nequation and a tab\there"
        self.assertEqual(ai.fix_latex_controls(broken),
                         r"The $\text{pH}$ of $\text{KOH}$ is $\frac{1}{2}$, $x\nu$" + "\nequation and a tab\there")

    def test_saved_questions_and_waiting_uploads_are_repaired_at_start(self):
        import engine
        qid = engine.add_question(self.conn, self.ws, {"topic_id": self.topics[0], "qtype": "mcq_single", "difficulty": 2,
                                                       "text": "pH of $\text{KOH}$ solution", "opt_a": "$\theta$",
                                                       "opt_b": "b", "opt_c": "c", "opt_d": "d", "answer": "A"})
        b = self.pdf_batch(1)
        self.conn.execute("INSERT INTO staged_questions (batch_id, chunk, data) VALUES (?, 0, ?)",
                          (b, json.dumps({"text": "Find $\x0crac{1}{2}$", "options": ["$\text{a}$", "", "", ""]})))
        self.assertGreaterEqual(db.repair_latex_controls(self.conn), 2)
        row = self.conn.execute("SELECT text, opt_a FROM questions WHERE id = ?", (qid,)).fetchone()
        self.assertEqual((row["text"], row["opt_a"]), (r"pH of $\text{KOH}$ solution", r"$\theta$"))
        staged = self.staged(b)[-1]
        self.assertEqual((staged["text"], staged["options"][0]), (r"Find $\frac{1}{2}$", r"$\text{a}$"))
        self.assertEqual(db.repair_latex_controls(self.conn), 0)  # nothing left to do on the next start

    def test_drafted_solutions_keep_their_commands(self):
        with mock.patch.object(ai, "enabled", return_value=True), \
                mock.patch.object(ai, "_call", return_value=r'{"solution":"Use $\text{pH} = -\log[H^+]$","answer":"4"}'):
            out = ai.draft_solution("Chemistry", {"qtype": "numerical", "text": "q"})
        self.assertEqual(out["solution"], r"Use $\text{pH} = -\log[H^+]$")

    def test_the_formula_editor_is_shipped_with_the_app(self):
        root = os.path.join(os.path.dirname(HERE), "static", "vendor", "mathlive")
        self.assertTrue(os.path.isfile(os.path.join(root, "mathlive.min.js")))
        self.assertTrue(os.path.isfile(os.path.join(root, "fonts", "KaTeX_Main-Regular.woff2")))
        app = open(os.path.join(os.path.dirname(HERE), "static", "app.js"), encoding="utf-8").read()
        self.assertIn("/vendor/mathlive/mathlive.min.js", app)
        self.assertIn("mathEditable(text.value", app)


class ConcurrencyTests(Base):
    def test_two_parts_read_at_once_are_both_kept(self):
        b = self.pdf_batch(7)
        self.conn.commit()
        other = db.connect(db_path(self.conn))
        self.addCleanup(other.close)
        state = {"nested": False}

        def rows(kw, data):
            mine = len(self.calls)
            if not state["nested"]:  # while part 0 waits for Gemini, part 1 is read and saved on another connection
                state["nested"] = True
                imports.extract_chunk(other, b, 1)
                other.commit()
            return [row(text=f"Question {mine}")]
        self.rows = rows
        imports.extract_chunk(self.conn, b, 0)
        self.conn.commit()
        self.assertEqual(json.loads(imports.get_batch(self.conn, b)["done_chunks"]), [0, 1])
        self.assertEqual(len(self.staged(b)), 2)

    def test_nothing_is_locked_while_gemini_reads(self):
        b = self.pdf_batch(1)
        self.conn.execute("UPDATE import_batches SET name = 'renamed' WHERE id = ?", (b,))  # an open write
        other = db.connect(db_path(self.conn))
        self.addCleanup(other.close)

        def rows(kw, data):
            other.execute("PRAGMA busy_timeout = 100")
            other.execute("UPDATE import_batches SET source_ref = 'x' WHERE id = ?", (b,))  # would time out if locked
            other.commit()
            return [row()]
        self.rows = rows
        imports.extract_chunk(self.conn, b, 0)


class ReaderTests(Base):
    def start(self, b, **kw):
        path = db_path(self.conn)
        self.conn.commit()
        return readqueue.start(("t", path), b, lambda: db.connect(path), sleep=self.waits.append, wait=True, **kw)

    def setUp(self):
        super().setUp()
        self.waits = []

    def test_busy_parts_are_waited_out_and_read(self):
        b = self.pdf_batch(7)
        answers = {"n": 0}

        def rows(kw, data):
            answers["n"] += 1
            if answers["n"] in (1, 2, 4):
                raise ai.Busy("The AI service is busy (HTTP 503).")
            return [row(text=f"Q{answers['n']}")]
        self.rows = rows
        read = []
        self.assertTrue(self.start(b, on_read=lambda: read.append(1)))
        p = readqueue.progress(self.conn, b, ("t", db_path(self.conn)))
        self.assertEqual((p["state"], sorted(p["done"]), p["failed"], p["found"]), ("done", [0, 1, 2], [], 3))
        self.assertEqual(len(self.waits), 3)
        self.assertGreaterEqual(min(self.waits), readqueue.BACKOFF[0])
        self.assertEqual(len(read), 3)

    def test_a_part_that_stays_busy_is_set_aside_and_tried_again_later(self):
        b = self.pdf_batch(4)

        def rows(kw, data):
            if kw.get("own_pages") == 1:  # the second part (page 4)
                raise ai.Busy("busy")
            return [row()]
        self.rows = rows
        self.start(b)
        p = readqueue.progress(self.conn, b)
        self.assertEqual((p["state"], p["done"], p["failed"]), ("done", [0], [1]))
        self.assertIn("Read the rest", p["message"])
        self.assertEqual(len(self.waits), readqueue.MAX_TRIES - 1)
        self.rows = [row(text="Now read")]
        self.waits.clear()
        self.start(b)  # Read the rest
        p = readqueue.progress(self.conn, b)
        self.assertEqual((p["done"], p["failed"]), ([0, 1], []))

    def test_a_used_up_daily_quota_stops_with_a_clear_message(self):
        b = self.pdf_batch(7)

        def rows(kw, data):
            raise ai.Busy("The AI key's daily limit is used up for every model it can use.", daily=True)
        self.rows = rows
        self.start(b)
        p = readqueue.progress(self.conn, b)
        self.assertEqual(p["state"], "stopped")
        self.assertIn("daily limit", p["message"])
        self.assertEqual(self.waits, [])  # no point waiting minutes for a daily quota
        self.assertEqual(len(self.calls), 1)

    def test_progress_restarts_a_reader_lost_in_a_server_restart(self):
        b = self.pdf_batch(4)
        self.conn.execute("UPDATE import_batches SET progress = ? WHERE id = ?", (json.dumps({"state": "reading"}), b))
        self.conn.commit()
        started = []
        p = readqueue.progress(self.conn, b, ("t", "x"), restart=lambda: started.append(1))
        self.assertEqual((started, p["running"]), ([1], True))

    def test_reading_in_a_thread_does_not_block(self):
        b = self.pdf_batch(1)
        path = db_path(self.conn)
        self.conn.commit()
        gate = threading.Event()

        def rows(kw, data):
            gate.wait(5)
            return [row()]
        self.rows = rows
        self.assertTrue(readqueue.start(("t2", path), b, lambda: db.connect(path)))
        self.assertTrue(readqueue.running(("t2", path), b))
        self.assertFalse(readqueue.start(("t2", path), b, lambda: db.connect(path)))  # already reading
        gate.set()
        for _ in range(100):
            if not readqueue.running(("t2", path), b):
                break
            time.sleep(0.05)
        self.assertEqual(readqueue.progress(self.conn, b)["done"], [0])


class EndpointTests(unittest.TestCase):
    """The screens start the reading with /read and follow /progress; the reading runs on the server."""

    def setUp(self):
        from test_institutes import ServerCase, seed
        self.case = ServerCase("run")
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.bank = seed("read", "Rd", self.case.days(30))["ws"]
        self.staff = self.case.client()
        self.assertEqual(self.staff.login("read", "admin")[0], 200)

    def test_read_then_follow_progress(self):
        def fake(subject, topics, mime, data, **kw):
            return {"questions": [row(text=f"Question {kw.get('own_pages')} {len(data)}", topic=topics[0])],
                    "answer_key": [], "truncated": False}
        with mock.patch.object(ai, "enabled", return_value=True), mock.patch.object(ai, "extract_questions", side_effect=fake):
            code, out = self.staff.json("POST", f"/api/ws/{self.bank}/imports", {"kind": "pdf", "name": "b.pdf", "use_ai": True})
            self.assertEqual(code, 200, out)
            bid = out["batch_id"]
            code, out = self.staff.json("POST", f"/api/imports/{bid}/file", raw=blank_pdf(5))
            self.assertEqual((code, out["chunks"]), (200, 2), out)
            code, p = self.staff.json("POST", f"/api/imports/{bid}/read", {})
            self.assertEqual(code, 200, p)
            for _ in range(100):
                code, p = self.staff.json("GET", f"/api/imports/{bid}/progress")
                if not p["running"]:
                    break
                time.sleep(0.05)
        self.assertEqual((p["state"], p["done"], p["found"]), ("done", [0, 1], 2), p)
        code, detail = self.staff.json("GET", f"/api/imports/{bid}")
        self.assertEqual(len(detail["items"]), 2)
        self.assertTrue(all(i["topic_id"] for i in detail["items"]))


class PickAllTests(EndpointTests):
    """Dec 19 2026: Pick all on the Review screen approves every waiting question, not 60 or 200."""

    def test_approve_more_than_200_and_skip_the_unsorted(self):
        import engine
        import tenancy
        conn = tenancy.connect("read")
        try:
            subject = conn.execute("SELECT subject_id FROM workspaces WHERE id = ?", (self.bank,)).fetchone()[0]
            topic = conn.execute("SELECT id FROM topics WHERE subject_id = ? AND kind != 'unsorted' LIMIT 1", (subject,)).fetchone()[0]
            ids = [engine.add_question(conn, self.bank, {"topic_id": topic, "qtype": "numerical", "difficulty": 2,
                                                         "text": f"Waiting question {i}", "answer": "1"}) for i in range(260)]
            unsorted = syllabus.unsorted_topic(conn, subject)
            ids.append(engine.add_question(conn, self.bank, {"topic_id": topic, "qtype": "numerical", "difficulty": 2,
                                                             "text": "No topic yet", "answer": "1"}))
            conn.execute("UPDATE questions SET topic_id = ? WHERE id = ?", (unsorted, ids[-1]))
            conn.execute("UPDATE questions SET review = 'pending' WHERE id IN (%s)" % ",".join("?" * len(ids)), ids)
            conn.commit()
        finally:
            conn.close()
        code, out = self.staff.json("GET", f"/api/ws/{self.bank}/questions?review=pending&ids_only=1")
        self.assertEqual(code, 200, out)
        self.assertEqual(len(out["ids"]), 261)  # every page, not the 60 shown
        code, out = self.staff.json("POST", f"/api/ws/{self.bank}/review", {"ids": out["ids"], "action": "approve"})
        self.assertEqual(code, 200, out)
        self.assertEqual((out["updated"], out["skipped_unsorted"]), (260, 1))
        code, out = self.staff.json("POST", f"/api/ws/{self.bank}/review", {"ids": [ids[-1]], "action": "approve"})
        self.assertEqual(code, 400)  # only an unsorted one: it still needs a topic

    def test_read_then_follow_progress(self):
        pass  # covered by EndpointTests


if __name__ == "__main__":
    unittest.main()
