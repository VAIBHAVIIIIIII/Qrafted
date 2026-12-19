"""Phase 3: the shared PYQ library (read-only, referenced never copied, usage per workspace, entitlements)."""
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
import control  # noqa: E402
import db  # noqa: E402
import engine  # noqa: E402
import library  # noqa: E402
import library_load  # noqa: E402
import syllabus  # noqa: E402
import tenancy  # noqa: E402
from test_institutes import ServerCase, png_bytes, seed  # noqa: E402

KIN = "physics.kinematics.motion-in-a-straight-line"
FRICTION = "physics.laws-of-motion.friction"
ADV_ONLY = None


def setUpModule():
    global ADV_ONLY
    ADV_ONLY = next(k for k, t in syllabus.load()["topics"].items() if t["subject"] == "physics" and t["exams"] == ["JEE_ADV"])


def num(i, topic=KIN, exams="JEE_MAIN", difficulty="medium", **kw):
    """A synthetic numerical question (test data, not a real PYQ)."""
    return dict({"subject": "physics", "topic": topic, "exams": exams, "type": "numerical", "difficulty": difficulty,
                 "question": f"Sample library question {topic} {exams} number {i}", "answer": str(i),
                 "source_ref": f"Sample paper {exams}"}, **kw)


def paragraph(i, topic=KIN, exams="JEE_MAIN"):
    return {"subject": "physics", "topic": topic, "exams": exams, "text": f"Sample paragraph {i} about a moving car.",
            "questions": [{"type": "numerical", "difficulty": "easy", "question": f"Part {k} of paragraph {i}", "answer": str(k)}
                          for k in (1, 2)]}


def make_library(entries, path=None, figures_from=None):
    path = path or os.path.join(tenancy.data_dir(), "library.db")
    conn = library.open_rw(path)
    res = library.load_entries(conn, entries, {}, figures_from)
    conn.close()
    return path, res


def numerical_template(conn, count, qtype="numerical"):
    spec = {"difficulty_mix": {"1": 0.3, "2": 0.5, "3": 0.2},
            "sections": [{"name": "S", "qtype": qtype, "count": count, "marks": 4, "negative": 0, "partial": False, "instructions": ""}]}
    return conn.execute("INSERT INTO templates (name, spec) VALUES (?, ?)", (f"T{count}{qtype}", json.dumps(spec))).lastrowid


class LibraryWorld(unittest.TestCase):
    """An institute file with one Physics workspace and a library in a temporary data folder."""
    exams = ("JEE_MAIN",)

    def setUp(self):
        self.data = tempfile.mkdtemp()
        tenancy.configure(self.data)
        self.conn = db.connect(os.path.join(self.data, "inst.db"))
        db.init_db(self.conn)
        syllabus.sync_institute(self.conn, self.exams)
        teacher = db.create_user(self.conn, "t", "T", "pw-123456", "teacher")
        subj = self.conn.execute("SELECT id FROM subjects WHERE master_key = 'physics'").fetchone()["id"]
        batch = self.conn.execute("INSERT INTO batches (name) VALUES ('A')").lastrowid
        self.ws = self.conn.execute("INSERT INTO workspaces (teacher_id, subject_id, batch_id) VALUES (?, ?, ?)",
                                    (teacher, subj, batch)).lastrowid
        self.kin = self.topic(KIN)

    def tearDown(self):
        self.conn.close()
        tenancy.configure(None)

    def topic(self, key):
        row = self.conn.execute("SELECT id FROM topics WHERE master_key = ?", (key,)).fetchone()
        return row and row["id"]

    def load(self, entries, **kw):
        path, res = make_library(entries, **kw)
        library.attach(self.conn)
        return res

    def kinds(self, paper):
        return [(r["source_kind"], r["question_id"] or -r["lib_qid"]) for r in self.conn.execute(
            "SELECT * FROM paper_items WHERE paper_id = ? ORDER BY section_idx, pos", (paper,))]


class LoaderTests(LibraryWorld):
    def test_csv_with_keys_names_and_matching(self):
        csv_text = ("topic,type,difficulty,question,option_a,option_b,option_c,option_d,answer\n"
                    f"{KIN},numerical,easy,Sample with an id,,,,,3\n"
                    "Friction,single,hard,Sample with a name,1,2,3,4,B\n"
                    ",single,easy,A block rests on a rough incline. The coefficient of static friction is 0.8. Will it slide?,y,n,maybe,never,A\n"
                    "Astrology,numerical,easy,Sample with a bad topic,,,,,1\n"
                    ",numerical,easy,Which of the following is correct?,,,,,1\n"
                    f"{ADV_ONLY},numerical,easy,Sample outside the exam,,,,,1\n")
        f = os.path.join(self.data, "pyq.csv")
        with open(f, "w") as fh:
            fh.write(csv_text)
        lib = os.path.join(self.data, "library.db")
        out = io.StringIO()
        sys.stdout, saved = out, sys.stdout
        try:
            library_load.main(["--file", f, "--subject", "physics", "--exams", "JEE Main", "--ref", "Sample 2024", "--year", "2024", "--library", lib])
        finally:
            sys.stdout = saved
        self.assertIn("Added 3, already there 0, refused 3.", out.getvalue())
        self.assertIn("row 5: Topic 'Astrology'", out.getvalue())
        self.assertIn("row 7:", out.getvalue())
        conn = sqlite3.connect(lib)
        rows = conn.execute("SELECT topic_key, exam_mask, source_ref, year FROM questions ORDER BY id").fetchall()
        self.assertEqual([r[0] for r in rows], [KIN, FRICTION, FRICTION])
        self.assertEqual({(r[1], r[2], r[3]) for r in rows}, {(1, "Sample 2024", 2024)})
        self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "delete")  # attachable read-only
        conn.close()

    def test_duplicates_widen_the_exam_list_and_paragraphs_load_whole(self):
        res = self.load([num(1), dict(num(1), exams="MHT_CET"), paragraph(1), paragraph(1, exams="NEET"),
                         {"subject": "physics", "topic": KIN, "exams": "JEE_MAIN", "text": "Bad paragraph",
                          "questions": [{"type": "matrix", "difficulty": "easy", "question": "x", "answer": "A-P"}]}])
        self.assertEqual((res["added"], res["duplicates"], len(res["errors"])), (2, 2, 1))
        row = self.conn.execute("SELECT exam_mask FROM lib.questions WHERE passage_id IS NULL").fetchone()
        self.assertEqual(library.exams_of(row[0]), ["JEE_MAIN", "MHT_CET"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM lib.passages").fetchone()[0], 1)  # bad one left nothing
        self.assertEqual(library.summary()["questions"], 3)

    def test_figures_are_stored_by_content(self):
        folder = tempfile.mkdtemp()
        with open(os.path.join(folder, "f.png"), "wb") as fh:
            fh.write(png_bytes((10, 200, 10)))
        self.load([num(1, figure="f.png"), num(2, figure="f.png"), num(3, figure="missing.png")], figures_from=folder)
        names = [r[0] for r in self.conn.execute("SELECT figure FROM lib.questions ORDER BY id")]
        self.assertEqual(len(names), 2)
        self.assertEqual(names[0], names[1])
        self.assertTrue(library.figure_file(names[0]))
        self.assertIsNone(library.figure_file("../" + names[0]))

    def test_a_question_printed_as_a_picture_is_marked(self):
        folder = tempfile.mkdtemp()
        with open(os.path.join(folder, "f.png"), "wb") as fh:
            fh.write(png_bytes((10, 200, 10)))
        self.load([num(1, figure="f.png", figure_whole="yes"), num(2, figure="f.png"), num(3, figure_whole="1")],
                  figures_from=folder)
        rows = [library.to_json(r) for r in self.conn.execute("SELECT * FROM lib.questions ORDER BY id")]
        self.assertEqual([r["figure_whole"] for r in rows], [True, False, False])  # no picture: nothing to show alone

    def test_the_institute_cannot_write_the_library(self):
        self.load([num(1)])
        with self.assertRaises(sqlite3.OperationalError):
            self.conn.execute("UPDATE lib.questions SET text = 'changed'")
        with self.assertRaises(sqlite3.OperationalError):
            self.conn.execute("DELETE FROM lib.questions")


class GeneratorTests(LibraryWorld):
    def test_library_questions_are_referenced_never_copied(self):
        self.load([num(i) for i in range(6)])
        tpl = numerical_template(self.conn, 4)
        with self.assertRaises(engine.EngineError):  # bank only: nothing to draw
            engine.generate_paper(self.conn, self.ws, tpl, [self.kin], {}, "P")
        paper = engine.generate_paper(self.conn, self.ws, tpl, [self.kin], {}, "P", seed=3, library_exams=["JEE_MAIN"])
        self.assertEqual({k for k, _ in self.kinds(paper)}, {"library"})
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0], 0)
        detail = engine.paper_detail(self.conn, paper)
        item = detail["sections"][0]["items"][0]
        self.assertEqual((item["source_kind"], item["question_id"]), ("library", None))
        self.assertTrue(item["text"].startswith("Sample library question"))
        self.assertEqual(detail["library_items"], 4)
        engine.finalize_paper(self.conn, paper)
        used = self.conn.execute("SELECT COUNT(*) FROM library_usage WHERE batch_id = (SELECT batch_id FROM workspaces WHERE id = ?) AND status = 'used' AND times_used = 1",
                                 (self.ws,)).fetchone()[0]
        self.assertEqual(used, 4)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0], 0)

    def test_entitlements_decide_what_can_be_drawn(self):
        self.load([num(i, exams="NEET") for i in range(3)] + [num(i, exams="JEE_MAIN") for i in range(3, 5)])
        tpl = numerical_template(self.conn, 5)
        paper = engine.generate_paper(self.conn, self.ws, tpl, [self.kin], {}, "P", library_exams=["JEE_MAIN"])
        texts = [i["text"] for i in engine.paper_detail(self.conn, paper)["sections"][0]["items"]]
        self.assertEqual(len(texts), 2)
        self.assertTrue(all("JEE_MAIN" in t for t in texts))
        with self.assertRaises(engine.EngineError):
            engine.generate_paper(self.conn, self.ws, tpl, [self.kin], {}, "P", library_exams=["MHT_CET"])

    def test_bank_and_library_share_one_no_repeat_cycle(self):
        for i in range(3):
            engine.add_question(self.conn, self.ws, {"topic_id": self.kin, "qtype": "numerical", "difficulty": 2,
                                                     "text": f"Own question {i}", "answer": "1"})
        self.load([num(i) for i in range(3)])
        tpl = numerical_template(self.conn, 4)
        first = engine.generate_paper(self.conn, self.ws, tpl, [self.kin], {}, "1", seed=1, library_exams=["JEE_MAIN"])
        engine.finalize_paper(self.conn, first)
        second = engine.generate_paper(self.conn, self.ws, tpl, [self.kin], {}, "2", seed=2, library_exams=["JEE_MAIN"])
        refs1 = {r for _, r in self.kinds(first)}
        parts = {(r["question_id"] or -r["lib_qid"]): r["part"] for r in self.conn.execute(
            "SELECT * FROM paper_items WHERE paper_id = ?", (second,))}
        fresh_left = {r for r, p in parts.items() if p == "cur"}
        self.assertEqual(len(fresh_left), 2)  # the two questions paper 1 did not use come first
        self.assertFalse(fresh_left & refs1)
        self.assertEqual(sum(p == "next" for p in parts.values()), 2)
        engine.finalize_paper(self.conn, second)
        # the round ran out: everything else is fresh again, in the bank and in the library
        in_second = set(parts)
        own_used = {r["id"] for r in self.conn.execute("SELECT id FROM (SELECT q.id, q.topic_id, q.qtype, q.passage_id, COALESCE(u.status, 'fresh') AS status FROM questions q LEFT JOIN question_usage u ON u.question_id = q.id) AS qs WHERE status = 'used'")}
        lib_used = {-r["lib_qid"] for r in self.conn.execute("SELECT lib_qid FROM library_usage WHERE status = 'used'")}
        self.assertEqual(own_used | lib_used, in_second)

    def test_replace_works_across_bank_and_library(self):
        self.load([num(i) for i in range(4)])
        engine.add_question(self.conn, self.ws, {"topic_id": self.kin, "qtype": "numerical", "difficulty": 2, "text": "Own one", "answer": "1"})
        tpl = numerical_template(self.conn, 1)
        paper = engine.generate_paper(self.conn, self.ws, tpl, [self.kin], {}, "P", seed=5, library_exams=["JEE_MAIN"])
        seen = set()
        for _ in range(4):
            item = self.conn.execute("SELECT * FROM paper_items WHERE paper_id = ?", (paper,)).fetchone()
            seen.add(item["question_id"] or -item["lib_qid"])
            engine.replace_item(self.conn, paper, item["id"], library_exams=["JEE_MAIN"])
        item = self.conn.execute("SELECT * FROM paper_items WHERE paper_id = ?", (paper,)).fetchone()
        seen.add(item["question_id"] or -item["lib_qid"])
        self.assertEqual(len(seen), 5)  # every question once, never a rejected one again
        aside = self.conn.execute("SELECT COUNT(*) FROM library_usage WHERE status = 'set_aside'").fetchone()[0]
        aside += self.conn.execute("SELECT COUNT(*) FROM (SELECT q.id, q.topic_id, q.qtype, q.passage_id, COALESCE(u.status, 'fresh') AS status FROM questions q LEFT JOIN question_usage u ON u.question_id = q.id) AS qs WHERE status = 'set_aside'").fetchone()[0]
        self.assertEqual(aside, 4)
        kinds = {r[0] for r in self.conn.execute("SELECT old_kind FROM paper_replacements")}
        self.assertIn("library", kinds)

    def test_a_bank_only_paper_never_takes_a_library_replacement(self):
        self.load([num(i) for i in range(4)])
        engine.add_question(self.conn, self.ws, {"topic_id": self.kin, "qtype": "numerical", "difficulty": 2, "text": "Own one", "answer": "1"})
        tpl = numerical_template(self.conn, 1)
        paper = engine.generate_paper(self.conn, self.ws, tpl, [self.kin], {}, "Own", seed=1)
        item = self.conn.execute("SELECT id FROM paper_items WHERE paper_id = ?", (paper,)).fetchone()[0]
        with self.assertRaises(engine.EngineError):  # the library has fresh questions, but this paper did not use it
            engine.replace_item(self.conn, paper, item, library_exams=["JEE_MAIN"])

    def test_bank_copy_of_a_library_question_is_not_drawn_twice(self):
        self.load([num(1)])
        engine.add_question(self.conn, self.ws, {"topic_id": self.kin, "qtype": "numerical", "difficulty": 2,
                                                 "text": num(1)["question"], "answer": "1"})
        tpl = numerical_template(self.conn, 2)
        paper = engine.generate_paper(self.conn, self.ws, tpl, [self.kin], {}, "P", library_exams=["JEE_MAIN"])
        self.assertEqual([k for k, _ in self.kinds(paper)], ["own"])

    def test_library_paragraphs(self):
        self.load([paragraph(i) for i in range(3)])
        tpl = numerical_template(self.conn, 1, "comprehension")
        paper = engine.generate_paper(self.conn, self.ws, tpl, [self.kin], {}, "P", seed=2, library_exams=["JEE_MAIN"])
        detail = engine.paper_detail(self.conn, paper)
        items = detail["sections"][0]["items"]
        self.assertEqual(len(items), 2)
        self.assertEqual(len({i["passage_id"] for i in items}), 1)
        self.assertLess(items[0]["passage_id"], 0)
        self.assertIn("Sample paragraph", detail["sections"][0]["passages"][str(items[0]["passage_id"])]["text"])
        engine.replace_item(self.conn, paper, items[0]["item_id"], library_exams=["JEE_MAIN"])
        new = engine.paper_detail(self.conn, paper)["sections"][0]["items"]
        self.assertEqual(len(new), 2)
        self.assertNotEqual(new[0]["passage_id"], items[0]["passage_id"])
        engine.finalize_paper(self.conn, paper)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM library_usage WHERE status = 'used'").fetchone()[0], 2)

    def test_missing_library_file_shows_a_placeholder(self):
        self.load([num(i) for i in range(2)])
        tpl = numerical_template(self.conn, 2)
        paper = engine.generate_paper(self.conn, self.ws, tpl, [self.kin], {}, "P", library_exams=["JEE_MAIN"])
        self.conn.commit()
        self.conn.execute("DETACH DATABASE lib")
        detail = engine.paper_detail(self.conn, paper)
        self.assertEqual(detail["sections"][0]["items"][0]["text"], engine.MISSING_LIBRARY_TEXT)
        with self.assertRaises(engine.EngineError):
            engine.finalize_paper(self.conn, paper)


class LibraryHttpTests(ServerCase):
    def test_library_through_the_api(self):
        seed("alpha", "AAA", self.days(200))  # JEE_MAIN
        seed("beta", "BBB", self.days(200), exams=("NEET",))
        folder = tempfile.mkdtemp()
        with open(os.path.join(folder, "f.png"), "wb") as fh:
            fh.write(png_bytes((10, 10, 200)))
        make_library([num(i) for i in range(6)] + [num(9, exams="NEET", figure="f.png")], figures_from=folder)
        a, b = self.client(), self.client()
        a.login("alpha", "teacher")
        b.login("beta", "teacher")
        # a workspace on the master Physics subject for alpha's teacher
        conn = tenancy.connect("alpha")
        phys = conn.execute("SELECT id FROM subjects WHERE master_key = 'physics'").fetchone()[0]
        teacher = conn.execute("SELECT id FROM users WHERE username = 'teacher'").fetchone()[0]
        batch = conn.execute("SELECT id FROM batches").fetchone()[0]
        ws = conn.execute("INSERT INTO workspaces (teacher_id, subject_id, batch_id) VALUES (?, ?, ?)", (teacher, phys, batch)).lastrowid
        kin = conn.execute("SELECT id FROM topics WHERE master_key = ?", (KIN,)).fetchone()[0]
        tpl = numerical_template(conn, 3)
        conn.commit()
        conn.close()

        status, stats = a.json("GET", f"/api/ws/{ws}/stats")
        self.assertEqual((status, stats["library"]["total"]), (200, 6))  # the NEET question is not offered
        status, lib = a.json("GET", f"/api/ws/{ws}/library")
        self.assertEqual((status, lib["total"]), (200, 6))
        self.assertNotIn("NEET", json.dumps(lib))
        status, res = a.json("POST", f"/api/ws/{ws}/generate", {"template_id": tpl, "topic_ids": [kin], "library": True, "title": "L"})
        self.assertEqual(status, 200, res)
        pid = res["paper_id"]
        status, paper = a.json("GET", f"/api/papers/{pid}")
        self.assertEqual({i["source_kind"] for i in paper["sections"][0]["items"]}, {"library"})
        item = paper["sections"][0]["items"][0]["item_id"]
        self.assertEqual(a.json("POST", f"/api/papers/{pid}/replace", {"item_id": item})[0], 200)
        admin = self.client()
        admin.login("alpha", "admin")  # the reviewer finalizes, not the paper's maker
        self.assertEqual(admin.json("POST", f"/api/papers/{pid}/finalize", {})[0], 200)
        status, lib = a.json("GET", f"/api/ws/{ws}/library?status=used")
        self.assertEqual(lib["total"], 3)

        # figures: alpha (JEE Main) cannot load the NEET question's figure; beta (NEET) can
        neet_q = sqlite3.connect(os.path.join(self.data, "library.db")).execute(
            "SELECT id FROM questions WHERE figure != ''").fetchone()[0]
        self.assertEqual(a.request("GET", f"/api/library/figures/q{neet_q}")[0], 404)
        status, body = b.request("GET", f"/api/library/figures/q{neet_q}")
        self.assertEqual(status, 200)
        self.assertTrue(body[:3] == b"\xff\xd8\xff" or body[:4] == b"\x89PNG")
        # beta's usage is its own: nothing used there
        self.assertEqual(b.json("GET", "/api/owner/library")[0], 401)

        # read-only week: no browsing or drawing; the paper still opens, but its library questions are hidden
        status, paper = a.json("GET", f"/api/papers/{pid}")
        lib_texts = [i["text"] for i in paper["sections"][0]["items"]]
        self.set_licence("alpha", valid_until=self.days(-2))
        self.assertEqual(a.json("GET", f"/api/ws/{ws}/library")[0], 403)
        status, paper = a.json("GET", f"/api/papers/{pid}")
        self.assertEqual(status, 200)
        self.assertTrue(paper["library_hidden"])
        for it in paper["sections"][0]["items"]:
            self.assertEqual((it["text"], it["answer"], it["solution"], it["figure_url"]), (engine.HIDDEN_LIBRARY_TEXT, "", "", None))
        dump = json.dumps(paper)
        self.assertFalse(any(t in dump for t in lib_texts))
        # and library figures stop too, even for an institute whose exams match
        self.set_licence("beta", valid_until=self.days(-2))
        self.assertEqual(b.request("GET", f"/api/library/figures/q{neet_q}")[0], 404)
        self.set_licence("beta", valid_until=self.days(200))
        self.assertEqual(b.request("GET", f"/api/library/figures/q{neet_q}")[0], 200)

    def test_owner_sees_counts_only(self):
        make_library([num(i) for i in range(3)] + [paragraph(1, exams="NEET")])
        c = self.client()
        cc = control.connect()
        control.init(cc)
        control.create_owner(cc, "boss", "Boss", "owner-pass-123")
        cc.commit()
        cc.close()
        self.assertEqual(c.json("POST", "/api/owner/login", {"username": "boss", "password": "owner-pass-123"})[0], 200)
        status, res = c.json("GET", "/api/owner/library")
        self.assertEqual(status, 200)
        self.assertEqual((res["questions"], res["paragraphs"]), (5, 1))
        self.assertEqual(res["by_subject"]["physics"]["JEE_MAIN"], 3)
        self.assertEqual(res["by_subject"]["physics"]["NEET"], 2)
        self.assertNotIn("Sample", json.dumps(res))


if __name__ == "__main__":
    unittest.main(verbosity=2)
