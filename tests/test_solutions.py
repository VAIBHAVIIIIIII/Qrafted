"""Phase 4: solutions everywhere, reading typed sources without AI, answer keys matched by number, scans read once
by Gemini, solution pictures, AI drafts always labelled unverified, and the library's shift and licence rules."""
import importlib.util
import io
import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
os.environ.setdefault("QRAFTED_UPLOADS", tempfile.mkdtemp())
os.environ.setdefault("QRAFTED_FIGURES", tempfile.mkdtemp())
import ai  # noqa: E402
import db  # noqa: E402
import docx_samples  # noqa: E402
import engine  # noqa: E402
import exporter  # noqa: E402
import figures  # noqa: E402
import imports  # noqa: E402
import library  # noqa: E402
import parsers  # noqa: E402
import tenancy  # noqa: E402
from test_engine import make_world  # noqa: E402
from test_institutes import ServerCase, png_bytes, seed  # noqa: E402
from test_library import KIN, LibraryWorld, make_library, num, numerical_template  # noqa: E402

HAS_PYPDF = importlib.util.find_spec("pypdf") is not None
HAS_REPORTLAB = importlib.util.find_spec("reportlab") is not None

SAMPLE = """PHYSICS - KINEMATICS
Section A: Single correct
1. A car accelerates uniformly from rest to 20 m/s in 5 s. The distance covered is
(A) 25 m (B) 50 m (C) 75 m (D) 100 m
2. A ball is thrown up with speed 10 m/s. The maximum height reached
is (take g = 10 m/s2)
(a) 5 m
(b) 10 m
(c) 15 m
(d) 20 m
Ans. (a)
Sol. h = u^2/2g = 100/20 = 5 m.
3. The velocity-time graph shown in the figure is a straight line. The acceleration is
(1) zero (2) constant (3) increasing (4) decreasing
Section B: One or more options correct
4. Which of the following are vector quantities?
(A) velocity (B) speed (C) displacement (D) distance
Section C: Numerical
5. A body falls freely for 2 s. Find the distance fallen in metres (g = 10).
Paragraph for Questions 6 and 7
A train moves with 20 m/s and brakes uniformly to stop in 10 s.
6. The retardation in m/s2 is
7. The distance covered while braking, in metres, is
8. Match the columns.
Column I Column II
(A) Speed (P) Vector
(B) Velocity (Q) Scalar
(C) Displacement (R) Has direction
(D) Distance (S) Has no direction
9. A stone is dropped from a tower. Its speed after 3 s is
ANSWER KEY
1. (b) 2. (c) 3. (2) 4. (a, c) 5. 20 6. 2 7. 100
8. A-Q,S; B-P,R; C-P,R; D-Q,S
HINTS AND SOLUTIONS
1. s = (0 + 20)/2 x 5 = 50 m.
4. Velocity and displacement have direction.
5. s = 1/2 g t^2 = 20 m.
"""


def lines(text, page=1):
    return [{"text": t, "images": [], "page": page} for t in text.splitlines()]


def typed_pdf(text, per_page=40):
    """A PDF with a real text layer (reportlab draws the lines as text)."""
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(595, 842))
    rows = text.splitlines()
    for start in range(0, len(rows), per_page):
        y = 800
        for row in rows[start:start + per_page]:
            c.drawString(40, y, row)
            y -= 18
        c.showPage()
    c.save()
    return buf.getvalue()


class ParserTests(unittest.TestCase):
    def setUp(self):
        self.res = parsers.parse(lines(SAMPLE))
        self.q = {q["number"]: q for q in self.res["questions"]}

    def test_questions_options_and_types(self):
        self.assertEqual(sorted(self.q), list(range(1, 10)))
        self.assertEqual(self.q[1]["options"], ["25 m", "50 m", "75 m", "100 m"])
        self.assertIn("(take g = 10 m/s2)", self.q[2]["text"])  # a stem wrapped over two lines is joined
        self.assertEqual(self.q[3]["options"][1], "constant")  # (1)..(4) labels
        self.assertEqual([self.q[n]["qtype"] for n in (1, 4, 5, 8)], ["mcq_single", "mcq_multi", "numerical", "matrix"])
        self.assertEqual(self.q[8]["left"], ["Speed", "Velocity", "Displacement", "Distance"])
        self.assertEqual(self.q[8]["right"][3], "Has no direction")
        self.assertTrue(self.q[3]["has_figure"])

    def test_paragraph_questions_share_the_passage(self):
        self.assertEqual(self.q[6]["passage_key"], self.q[7]["passage_key"])
        self.assertTrue(self.q[6]["passage"].startswith("A train moves"))
        self.assertEqual(self.q[5]["passage_key"], "")
        self.assertEqual(self.q[8]["passage_key"], "")

    def test_answer_key_and_solutions_are_matched_by_number(self):
        self.assertEqual((self.q[1]["answer"], self.q[1]["answer_from"]), ("B", "key"))
        self.assertEqual(self.q[3]["answer"], "B")  # "(2)" for options labelled (1)..(4)
        self.assertEqual(self.q[4]["answer"], "A,C")
        self.assertEqual(self.q[8]["answer"], "A-Q,S; B-P,R; C-P,R; D-Q,S")
        self.assertEqual(self.q[1]["solution"], "s = (0 + 20)/2 x 5 = 50 m.")
        self.assertEqual(self.q[5]["solution_from"], "key")

    def test_a_printed_answer_wins_over_the_key(self):
        # question 2 prints "Ans. (a)" and a solution; the key at the back says (c): the printed one stays
        self.assertEqual((self.q[2]["answer"], self.q[2]["answer_from"]), ("A", "source"))
        self.assertTrue(self.q[2]["solution"].startswith("h = u^2/2g"))
        self.assertEqual(self.res["report"]["answers_unmatched"], 0)

    def test_nothing_is_invented(self):
        # question 9 has no answer anywhere and no solution: they stay empty
        self.assertEqual((self.q[9]["answer"], self.q[9]["solution"], self.q[9]["answer_from"]), ("", "", ""))
        self.assertEqual(self.q[3]["solution"], "")

    def test_sections_restart_numbering_and_table_keys(self):
        text = "\n".join(["Exercise 1", "Q1. Unit of force is", "(1) newton (2) joule (3) watt (4) pascal",
                          "Q2. Unit of work is", "(1) newton (2) joule (3) watt (4) pascal", "Exercise 2",
                          "Q1. Find 2+3.", "Q2. Dimension of velocity is", "(a) LT^-1 (b) LT (c) L (d) T",
                          "Answers", "Exercise 1", "Q.No 1 2", "Ans 1 2", "Exercise 2", "1. 5 2. a"])
        qs = parsers.parse(lines(text))["questions"]
        self.assertEqual([(q["section"], q["number"], q["answer"]) for q in qs], [(0, 1, "A"), (0, 2, "B"), (1, 1, "5"), (1, 2, "A")])

    def test_a_key_that_cannot_be_placed_is_not_used(self):
        # two sections of questions but a key with one run: number 1 is ambiguous, number 3 exists once
        text = "\n".join(["1. First of part one is", "2. Second of part one is", "1. First of part two is",
                          "2. Second of part two is", "3. Third of part two is", "Answer Key", "1. 4 2. 5 3. 6"])
        res = parsers.parse(lines(text))
        got = {(q["section"], q["number"]): q["answer"] for q in res["questions"]}
        self.assertEqual(got, {(0, 1): "", (0, 2): "", (1, 1): "", (1, 2): "", (1, 3): "6"})
        self.assertEqual(res["report"]["answers_unmatched"], 2)

    def test_docx_numbering_equations_and_pictures(self):
        pic = png_bytes((5, 120, 5))
        doc = parsers.read_docx(docx_samples.sample(pic))
        qs = parsers.parse(doc["lines"], "\n")["questions"]
        self.assertEqual(len(qs), 2)
        self.assertIn(r"$\frac{g}{2}$", qs[0]["text"])
        self.assertEqual(qs[0]["options"], ["the incline is smooth", "the incline is rough", "the block is at rest", "none of these"])
        # a picture stays where it stood in the text, as a marker the import turns into a figure
        self.assertEqual((qs[0]["answer"], qs[0]["text"].count("[[img:"), qs[0]["solution_images"]), ("A", 1, []))
        self.assertIn("x$^{2}$", qs[1]["text"])
        self.assertEqual((qs[1]["answer"], qs[1]["answer_from"], qs[1]["solution"]), ("9", "key", "x$^{2}$ = 9.\n[[img:1:50]]"))
        self.assertEqual(qs[1]["solution_images"], [])  # the picture is a marker in the solution text

    def test_not_a_docx(self):
        with self.assertRaises(parsers.DocxError):
            parsers.read_docx(b"PK not really a zip")


class TypedImportTests(unittest.TestCase):
    """Typed sources never send pages to Gemini."""

    def setUp(self):
        self.conn, self.ws, self.topics, _ = make_world(n_per_topic=1)
        self.real = (ai.extract_questions, ai.enabled)

        def no_vision(*a, **k):
            raise AssertionError("Gemini vision must not read a typed source")
        ai.extract_questions = no_vision

    def tearDown(self):
        ai.extract_questions, ai.enabled = self.real

    @unittest.skipUnless(HAS_PYPDF and HAS_REPORTLAB, "needs pypdf and reportlab")
    def test_typed_pdf_is_read_with_code(self):
        b = imports.new_batch(self.conn, self.ws, "pdf", "book.pdf", "pyq", "Sample book")
        info = imports.add_pdf(self.conn, b, typed_pdf(SAMPLE + "\n" + "\n".join(f"Extra line {i} of filler text for the page." for i in range(30))))
        self.assertEqual(info["reader"], "text")
        d = imports.batch_detail(self.conn, b)
        self.assertEqual(d["reader"], "text")
        self.assertEqual(d["done"], list(range(d["chunks"])))  # nothing left for Gemini to read
        by_text = {i["text"][:12]: i for i in d["items"]}
        first = by_text["A car accele"]
        self.assertEqual((first["answer"], first["answer_from"], first["difficulty_ai"], first["difficulty"]), ("B", "key", False, 2))
        self.assertEqual(first["solution"], "s = (0 + 20)/2 x 5 = 50 m.")
        self.assertEqual(d["report"]["answers_from_key"], 7)
        # a retry of "extract" on a text upload is a no-op, not a Gemini call
        self.assertTrue(imports.extract_chunk(self.conn, b, 0)["repeat"])
        # saving carries the solution
        first["topic_id"] = self.topics[0]
        res = imports.save_items(self.conn, b, [first])
        self.assertTrue(res[0]["ok"], res)
        row = self.conn.execute("SELECT solution, solution_ai, difficulty_auto FROM questions WHERE text LIKE 'A car%'").fetchone()
        self.assertEqual(tuple(row), ("s = (0 + 20)/2 x 5 = 50 m.", 0, 0))

    @unittest.skipUnless(HAS_PYPDF and HAS_REPORTLAB, "needs pypdf and reportlab")
    def test_forcing_gemini_on_a_typed_pdf(self):
        b = imports.new_batch(self.conn, self.ws, "pdf", "book.pdf", use_ai=True)
        self.assertEqual(imports.add_pdf(self.conn, b, typed_pdf(SAMPLE))["reader"], "ai")

    def test_docx_upload_keeps_figures_and_solution_pictures(self):
        b = imports.new_batch(self.conn, self.ws, "docx", "chapter.docx")
        info = imports.add_docx(self.conn, b, docx_samples.sample(png_bytes((5, 120, 5))))
        self.assertEqual((info["reader"], info["found"]), ("text", 2))
        items = imports.batch_detail(self.conn, b)["items"]
        # Word pictures stay in place: a figure inside the question text, and inside the solution
        self.assertRegex(items[0]["text"], r"\[\[fig:\d+\|\d+\]\]")
        self.assertNotIn("[[fig:", items[0]["solution"])
        self.assertRegex(items[1]["solution"], r"\[\[fig:\d+\|\d+\]\]")
        path, mime = imports.chunk_path(b, 0)
        self.assertEqual(mime, imports.DOCX_MIME)
        for it in items:
            it["topic_id"] = self.topics[0]
        self.assertEqual([r["ok"] for r in imports.save_items(self.conn, b, items)], [True, True])
        solution = self.conn.execute("SELECT solution FROM questions WHERE text LIKE 'Find the value%'").fetchone()[0]
        sol_fig = int(re.search(r"\[\[fig:(\d+)", solution).group(1))
        q_fig = int(re.search(r"\[\[fig:(\d+)", items[0]["text"]).group(1))
        # pictures placed in the text are in use, so the clean-up keeps them
        self.conn.execute("UPDATE figures SET created_at = 0")
        figures.purge_orphans(self.conn, min_age_days=0)
        self.assertIsNotNone(figures.figure_file(self.conn, sol_fig))
        self.assertIsNotNone(figures.figure_file(self.conn, q_fig))

    def test_bad_docx_and_a_docx_without_questions(self):
        b = imports.new_batch(self.conn, self.ws, "docx", "x.docx")
        with self.assertRaises(engine.EngineError):
            imports.add_docx(self.conn, b, b"not a word file")
        empty = docx_samples.build([docx_samples.para(docx_samples.run("Just a heading"))])
        with self.assertRaises(engine.EngineError):
            imports.add_docx(self.conn, b, empty)

    def test_csv_needs_no_gemini_for_difficulty(self):
        ai.enabled = lambda: False  # no key at all: an empty difficulty still imports, as medium
        csv_text = ("type,difficulty,question,option_a,option_b,option_c,option_d,answer,solution,solution_unverified\n"
                    "single,,First CSV question?,1,2,3,4,A,Because.,\n"
                    "numerical,hard,Second CSV question?,,,,,4,Worked out.,1\n")
        res = engine.import_csv(self.conn, self.ws, csv_text)
        self.assertEqual((res["added"], res["errors"]), (2, []))
        rows = {r["text"]: r for r in self.conn.execute("SELECT * FROM questions WHERE text LIKE '%CSV question?'")}
        self.assertEqual((rows["First CSV question?"]["difficulty"], rows["First CSV question?"]["difficulty_auto"]), (2, 0))
        self.assertEqual(rows["First CSV question?"]["solution_ai"], 0)
        self.assertEqual(rows["Second CSV question?"]["solution_ai"], 1)  # a draft stays marked when it comes back in


class ScanImportTests(unittest.TestCase):
    """Scans: Gemini reads each page group once; an answer key on a later page is matched by question number."""

    def setUp(self):
        self.conn, self.ws, self.topics, _ = make_world(n_per_topic=1)
        self.real = ai.extract_questions
        pages = [
            {"questions": [{"number": "1", "text": "Scanned question one?", "qtype": "numerical", "answer": "", "solution": ""},
                           {"number": "2", "text": "Scanned question two?", "qtype": "mcq_single", "options": ["a", "b", "c", "d"],
                            "answer": "", "solution": "Printed solution two."}],
             "answer_key": []},
            {"questions": [], "answer_key": [{"number": "1", "answer": "42", "solution": "Printed solution one."},
                                              {"number": "2", "answer": "(c)", "solution": "Another solution."},
                                              {"number": "7", "answer": "B", "solution": ""}]},
        ]
        self.calls = 0

        def vision(subject, topics, mime, data, **kw):
            self.calls += 1
            return {"questions": ai.parse_extracted(json.dumps(pages[self.calls - 1])), "answer_key": pages[self.calls - 1]["answer_key"]}
        ai.extract_questions = vision

    def tearDown(self):
        ai.extract_questions = self.real

    def test_answer_key_on_a_later_page(self):
        b = imports.new_batch(self.conn, self.ws, "photos", "scans")
        png = png_bytes((1, 1, 1))
        imports.add_image(self.conn, b, png)
        imports.add_image(self.conn, b, png)
        imports.extract_chunk(self.conn, b, 0)
        res = imports.extract_chunk(self.conn, b, 1)
        self.assertEqual((self.calls, res["key_matched"]), (2, 2))
        items = {i["number"]: i for i in imports.batch_detail(self.conn, b)["items"]}
        self.assertEqual((items["1"]["answer"], items["1"]["answer_from"], items["1"]["solution"]), ("42", "key", "Printed solution one."))
        # question 2's printed solution is kept; only its missing answer comes from the key
        self.assertEqual((items["2"]["answer"], items["2"]["solution"], items["2"]["solution_from"]), ("C", "Printed solution two.", "source"))


class SolutionRuleTests(unittest.TestCase):
    def setUp(self):
        self.conn, self.ws, self.topics, _ = make_world(n_per_topic=1)

    def add(self, **kw):
        data = dict({"topic_id": self.topics[0], "qtype": "numerical", "difficulty": "easy", "text": "Solve for x: 2x = 8",
                     "answer": "4"}, **kw)
        return engine.add_question(self.conn, self.ws, data)

    def test_unverified_flag(self):
        q = self.add(solution="x = 4", solution_ai=True)
        self.assertEqual(self.conn.execute("SELECT solution_ai FROM questions WHERE id = ?", (q,)).fetchone()[0], 1)
        # the teacher ticks "I checked this solution": the form sends solution_ai false
        engine.update_question(self.conn, self.ws, q, {"topic_id": self.topics[0], "qtype": "numerical", "difficulty": "easy",
                                                       "text": "Solve for x: 2x = 8", "answer": "4", "solution": "x = 4", "solution_ai": False})
        self.assertEqual(self.conn.execute("SELECT solution_ai FROM questions WHERE id = ?", (q,)).fetchone()[0], 0)
        # a flag without a solution means nothing
        q2 = self.add(text="Another one", solution="", solution_ai=True)
        self.assertEqual(self.conn.execute("SELECT solution_ai FROM questions WHERE id = ?", (q2,)).fetchone()[0], 0)

    def test_solution_picture_must_belong_to_the_workspace(self):
        other = self.conn.execute("INSERT INTO batches (name) VALUES ('B')").lastrowid
        other_ws = self.conn.execute("INSERT INTO workspaces (teacher_id, subject_id, batch_id) SELECT teacher_id, subject_id, ? "
                                     "FROM workspaces WHERE id = ?", (other, self.ws)).lastrowid
        foreign = figures.store_figure(self.conn, other_ws, png_bytes((9, 9, 9)))
        with self.assertRaises(engine.EngineError):
            self.add(solution="x", solution_figure_id=foreign)
        mine = figures.store_figure(self.conn, self.ws, png_bytes((9, 9, 9)))
        q = self.add(solution="x", solution_figure_id=mine)
        self.assertEqual(self.conn.execute("SELECT solution_figure_id FROM questions WHERE id = ?", (q,)).fetchone()[0], mine)

    def test_export_and_restore_keep_solution_pictures_and_the_flag(self):
        pic = figures.store_figure(self.conn, self.ws, png_bytes((50, 60, 70)))
        self.add(text="Exported with a solution picture", solution="Draft text", solution_ai=True, solution_figure_id=pic)
        out = tempfile.mkdtemp()
        exporter.export_all(self.conn, out, only_ws=self.ws)
        with open(os.path.join(out, "questions.json"), encoding="utf-8") as fh:
            entry = json.load(fh)[0]
        q = next(q for q in entry["questions"] if q["question"] == "Exported with a solution picture")
        self.assertTrue(q["solution_unverified"])
        self.assertTrue(os.path.isfile(os.path.join(out, "figures", q["solution_figure"])))
        conn2, ws2, _, _ = make_world(n_per_topic=0)
        engine.restore_workspace(conn2, ws2, entry, os.path.join(out, "figures"))
        row = conn2.execute("SELECT solution_ai, solution_figure_id FROM questions WHERE text = ?", (q["question"],)).fetchone()
        self.assertEqual(row["solution_ai"], 1)
        self.assertIsNotNone(figures.figure_file(conn2, row["solution_figure_id"]))


class LibraryPhase4Tests(LibraryWorld):
    def test_shift_and_solution_picture(self):
        folder = tempfile.mkdtemp()
        with open(os.path.join(folder, "s.png"), "wb") as fh:
            fh.write(png_bytes((1, 200, 1)))
        _, res = make_library([num(1, shift="27 Jan shift 1", solution="Printed.", solution_figure="s.png"), num(2)],
                              figures_from=folder)
        self.assertEqual(res["errors"], [])
        library.attach(self.conn)
        row = self.conn.execute("SELECT * FROM lib.questions WHERE text LIKE '%number 1'").fetchone()
        item = library.to_json(row)
        self.assertEqual(item["shift"], "27 Jan shift 1")
        self.assertEqual(item["solution_figure_url"], f"/api/library/figures/s{row['id']}")
        self.assertTrue(library.figure_file(row["solution_figure"]))
        tpl = numerical_template(self.conn, 2)
        paper = engine.generate_paper(self.conn, self.ws, tpl, [self.kin], {}, "P", library_exams=["JEE_MAIN"])
        items = engine.paper_detail(self.conn, paper)["sections"][0]["items"]
        mine = next(i for i in items if i["lib_qid"] == row["id"])
        self.assertIn("27 Jan shift 1", mine["source_ref"])
        self.assertEqual(mine["solution_figure_url"], item["solution_figure_url"])
        hidden = engine.paper_detail(self.conn, paper, library_visible=False)
        self.assertTrue(hidden["library_hidden"])
        self.assertNotIn("Printed.", json.dumps(hidden))

    def test_an_older_library_file_still_reads(self):
        path = os.path.join(self.data, "library.db")
        make_library([num(1)])
        old = sqlite3.connect(path)  # drop the phase 4 columns, as a library made in phase 3 would be
        old.executescript("ALTER TABLE questions DROP COLUMN shift; ALTER TABLE questions DROP COLUMN solution_figure;"
                          "ALTER TABLE passages DROP COLUMN shift;")
        old.close()
        library.attach(self.conn)
        row = self.conn.execute("SELECT * FROM lib.questions").fetchone()
        self.assertEqual((library.to_json(row)["shift"], library.to_json(row)["solution_figure_url"]), ("", None))
        self.conn.commit()
        self.conn.execute("DETACH DATABASE lib")
        library.open_rw(path).close()  # the loader adds the columns back
        cols = {r[1] for r in sqlite3.connect(path).execute("PRAGMA table_info(questions)")}
        self.assertTrue({"shift", "solution_figure"} <= cols)


class SolutionHttpTests(ServerCase):
    def setUp(self):
        super().setUp()
        self.real = (ai.enabled, ai.draft_solution)
        ai.enabled = lambda: True
        ai.draft_solution = lambda subject, q: {"solution": "Drafted steps for " + q["text"], "answer": "4"}

    def tearDown(self):
        ai.enabled, ai.draft_solution = self.real
        super().tearDown()

    def test_draft_is_labelled_unverified_and_isolated(self):
        a_info = seed("alpha", "AAA", self.days(200))
        b_info = seed("beta", "BBB", self.days(200))
        a, b = self.client(), self.client()
        a.login("alpha", "teacher")
        b.login("beta", "teacher")
        status, res = a.json("POST", f"/api/ws/{a_info['ws']}/solution-draft", {"qtype": "numerical", "text": "2x = 8"})
        self.assertEqual(status, 200, res)
        self.assertTrue(res["unverified"])
        self.assertIn("unverified", res["label"].lower())
        # the draft is not saved anywhere by itself
        conn = tenancy.connect("alpha")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM questions WHERE solution LIKE 'Drafted%'").fetchone()[0], 0)
        conn.close()
        # JSON only, and only for the teacher's own workspace
        self.assertEqual(a.request("POST", f"/api/ws/{a_info['ws']}/solution-draft", raw=b'{"text": "x"}',
                                   headers={"Content-Type": "text/plain", "X-Qrafted": "0"})[0], 415)
        self.assertEqual(a.json("POST", f"/api/ws/{a_info['ws'] + 99}/solution-draft", {"text": "x"})[0], 404)
        # saving with the flag shows it in the bank
        status, res = a.json("POST", f"/api/ws/{a_info['ws']}/questions", {
            "topic_id": 1, "qtype": "numerical", "difficulty": "easy", "text": "Draft flag question", "answer": "4",
            "solution": "Drafted steps", "solution_ai": True})
        self.assertEqual(status, 200, res)
        status, bank = a.json("GET", f"/api/ws/{a_info['ws']}/questions?q=Draft+flag+question")
        self.assertTrue(bank["questions"][0]["solution_ai"])
        # the read-only week blocks drafts like any other change
        self.set_licence("alpha", valid_until=self.days(-2))
        self.assertEqual(a.json("POST", f"/api/ws/{a_info['ws']}/solution-draft", {"text": "x"})[0], 403)
        # beta's solution picture (seed attaches one) never reaches alpha, even with beta's figure id
        status, payload = a.request("GET", f"/api/figures/{b_info['figure']}")
        self.assertNotEqual(payload, b_info["figure_bytes"])
        self.assertEqual(b.request("GET", f"/api/figures/{b_info['figure']}")[0], 200)

    def test_docx_upload_over_http(self):
        info = seed("alpha", "AAA", self.days(200))
        a = self.client()
        a.login("alpha", "teacher")
        status, res = a.json("POST", f"/api/ws/{info['ws']}/imports", {"kind": "docx", "name": "c.docx", "use_ai": False})  # read with code
        self.assertEqual(status, 200, res)
        bid = res["batch_id"]
        data = docx_samples.sample(png_bytes((5, 120, 5)))
        # an upload without the Qrafted header is refused
        self.assertEqual(a.request("POST", f"/api/imports/{bid}/file", raw=data, headers={"X-Qrafted": "0"})[0], 403)
        status, body = a.request("POST", f"/api/imports/{bid}/file", raw=data, headers={"X-Qrafted": "1"})
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["reader"], "text")
        status, d = a.json("GET", f"/api/imports/{bid}")
        self.assertEqual(len(d["items"]), 2)
        status, payload = a.request("GET", f"/api/imports/{bid}/source/0")
        self.assertEqual((status, payload[:2]), (200, b"PK"))
        # another institute's teacher cannot open it (ids repeat across institutes, so seed beta and try the same id)
        seed("beta", "BBB", self.days(200))
        b = self.client()
        b.login("beta", "teacher")
        status, payload = b.request("GET", f"/api/imports/{bid}")
        self.assertNotIn(b"Find the value", payload)

    def test_upload_sent_in_chunks_is_read(self):
        """A phone streams a picked file with no Content-Length, and Caddy passes it on in chunks."""
        import http.client
        info = seed("alpha", "AAA", self.days(200))
        a = self.client()
        a.login("alpha", "teacher")
        cookie = "; ".join(f"{k}={v}" for k, v in a.cookies.items())

        def send(parts, extra=None):
            bid = a.json("POST", f"/api/ws/{info['ws']}/imports", {"kind": "docx", "name": "c.docx", "use_ai": False})[1]["batch_id"]
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
            conn.request("POST", f"/api/imports/{bid}/file", body=iter(parts), encode_chunked=True,
                         headers=dict({"X-Qrafted": "1", "Cookie": cookie}, **(extra or {})))
            res = conn.getresponse()
            body = json.loads(res.read() or b"{}")
            conn.close()
            return res.status, body

        data = docx_samples.sample(png_bytes((5, 120, 5)))
        status, body = send([data[i:i + 700] for i in range(0, len(data), 700)])
        self.assertEqual(status, 200, body)
        self.assertEqual(body["reader"], "text")
        # a file that really has nothing in it gets a message that says what to do
        status, body = send([])
        self.assertEqual(status, 400)
        self.assertIn("Downloads", body["error"])

if __name__ == "__main__":
    unittest.main()
