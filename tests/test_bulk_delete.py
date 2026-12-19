"""Ticking many questions and deleting them at once, in a bank and in the owner's PYQ library."""
import json
import os
import sqlite3
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import control  # noqa: E402
import tenancy  # noqa: E402
from test_institutes import OWNER_PASSWORD, ServerCase, png_bytes, seed  # noqa: E402
from test_library import KIN, make_library, num, numerical_template  # noqa: E402


class BankBulkDeleteTests(ServerCase):
    def test_select_all_and_delete(self):
        s = seed("alpha", "AAA", self.days(200))
        t = self.client()
        t.login("alpha", "teacher")
        ws = s["ws"]
        status, res = t.json("GET", f"/api/ws/{ws}/questions?ids_only=1")
        self.assertEqual(status, 200)
        ids = res["ids"]
        total = t.json("GET", f"/api/ws/{ws}/questions")[1]["total"]
        self.assertEqual(len(ids), total)
        # a filter narrows "Select all"
        self.assertLess(len(t.json("GET", f"/api/ws/{ws}/questions?ids_only=1&qtype=numerical")[1]["ids"]), len(ids))

        status, check = t.json("POST", f"/api/ws/{ws}/questions/delete", {"ids": ids, "check": True})
        self.assertEqual(status, 200, check)
        self.assertEqual(check["selected"], len(ids))
        self.assertGreater(check["in_final"], 0)
        self.assertGreater(check["in_drafts"], 0)
        self.assertEqual(check["deletable"], len(ids) - check["in_final"] - check["in_drafts"])
        self.assertEqual(t.json("GET", f"/api/ws/{ws}/questions")[1]["total"], total)  # a check deletes nothing

        status, res = t.json("POST", f"/api/ws/{ws}/questions/delete", {"ids": ids})
        self.assertEqual((res["deleted"], res["papers_deleted"]), (check["deletable"], 0))
        left = t.json("GET", f"/api/ws/{ws}/questions?ids_only=1")[1]["ids"]
        self.assertEqual(len(left), check["in_final"] + check["in_drafts"])

        status, res = t.json("POST", f"/api/ws/{ws}/questions/delete", {"ids": left, "with_drafts": True})
        self.assertEqual((res["deleted"], res["papers_deleted"]), (check["in_drafts"], 1))
        left = t.json("GET", f"/api/ws/{ws}/questions?ids_only=1")[1]["ids"]
        self.assertEqual(len(left), check["in_final"])  # the finalized paper keeps its questions
        papers = t.json("GET", f"/api/ws/{ws}/papers")[1]
        self.assertEqual([p["status"] for p in papers["papers"]], ["final"])
        conn = tenancy.connect("alpha")
        self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        conn.close()

    def test_only_own_bank_and_needs_permission(self):
        s = seed("alpha", "AAA", self.days(200))
        admin = self.client()
        admin.login("alpha", "admin")
        t = self.client()
        t.login("alpha", "teacher")
        ids = t.json("GET", f"/api/ws/{s['ws']}/questions?ids_only=1")[1]["ids"]
        self.assertEqual(t.json("POST", f"/api/ws/{s['ws']}/questions/delete", {"ids": []})[0], 400)
        # ids from elsewhere are ignored
        status, res = t.json("POST", f"/api/ws/{s['ws']}/questions/delete", {"ids": [999999], "check": True})
        self.assertEqual((status, res["selected"]), (200, 0))
        self.assertTrue(ids)


class OwnerLibraryTests(ServerCase):
    def owner(self):
        cc = control.connect()
        control.init(cc)
        control.create_owner(cc, "owner", "Owner", OWNER_PASSWORD)
        cc.commit()
        cc.close()
        o = self.client()
        self.assertEqual(o.json("POST", "/api/owner/login", {"username": "owner", "password": OWNER_PASSWORD})[0], 200)
        return o

    def test_add_upload_browse_and_delete(self):
        o = self.owner()
        # an empty library lists nothing
        self.assertEqual(o.json("GET", "/api/owner/library/questions")[1]["total"], 0)
        topics = o.json("GET", "/api/owner/library/topics?subject=physics")[1]["topics"]
        self.assertIn(KIN, [t["key"] for t in topics])
        import base64
        pic = "data:image/png;base64," + base64.b64encode(png_bytes((10, 200, 10))).decode()
        status, res = o.json("POST", "/api/owner/library/questions", {
            "subject": "physics", "exams": "JEE_MAIN", "topic": KIN, "qtype": "mcq_single", "difficulty": 2,
            "text": "Sample owner question one", "opt_a": "1", "opt_b": "2", "opt_c": "3", "opt_d": "4", "answer": "B",
            "year": "2024", "figure_data": pic, "figure_whole": True})
        self.assertEqual((status, res["result"]), (200, "added"), res)
        # missing exam is refused with a reason
        status, res = o.json("POST", "/api/owner/library/questions", {"subject": "physics", "topic": KIN, "qtype": "numerical",
                                                                      "difficulty": 1, "text": "No exam", "answer": "3"})
        self.assertEqual(status, 400)
        csv_text = ("type,difficulty,question,answer,topic\n"
                    "numerical,easy,Sample csv question A,4,%s\n"
                    "numerical,hard,Sample csv question B,5,%s\n"
                    "numerical,easy,,5,%s\n") % (KIN, KIN, KIN)
        status, res = o.json("POST", "/api/owner/library/upload", {"filename": "p.csv", "text": csv_text, "subject": "physics",
                                                                   "exams": ["JEE_MAIN", "NEET"], "year": "2023"})
        self.assertEqual(status, 200, res)
        self.assertEqual((res["added"], len(res["errors"])), (2, 1))
        self.assertEqual(res["errors"][0]["row"], 4)
        status, lst = o.json("GET", "/api/owner/library/questions?exam=NEET")
        self.assertEqual(lst["total"], 2)
        status, lst = o.json("GET", "/api/owner/library/questions")
        self.assertEqual(lst["total"], 3)
        first = next(q for q in lst["questions"] if q["figure_url"])
        self.assertTrue(first["figure_whole"])
        status, body = o.request("GET", first["figure_url"])
        self.assertEqual(status, 200)
        self.assertEqual(o.json("GET", "/api/owner/library")[1]["questions"], 3)
        ids = o.json("GET", "/api/owner/library/questions?ids_only=1&q=csv")[1]["ids"]
        self.assertEqual(len(ids), 2)
        status, res = o.json("POST", "/api/owner/library/delete", {"ids": ids})
        self.assertEqual((res["deleted"], res["kept"]), (2, []))
        self.assertEqual(o.json("GET", "/api/owner/library/questions")[1]["total"], 1)
        # institutes cannot reach these routes
        seed("alpha", "AAA", self.days(200))
        t = self.client()
        t.login("alpha", "teacher")
        for method, path in (("GET", "/api/owner/library/questions"), ("POST", "/api/owner/library/delete"),
                             ("POST", "/api/owner/library/questions")):
            self.assertEqual(t.json(method, path, {"ids": [1]})[0], 401)

    def test_questions_in_an_institutes_paper_are_kept(self):
        seed("alpha", "AAA", self.days(200))
        make_library([num(i) for i in range(4)])
        t = self.client()
        t.login("alpha", "teacher")  # the first request brings the master subjects in
        conn = tenancy.connect("alpha")
        phys = conn.execute("SELECT id FROM subjects WHERE master_key = 'physics'").fetchone()[0]
        teacher = conn.execute("SELECT id FROM users WHERE username = 'teacher'").fetchone()[0]
        batch = conn.execute("SELECT id FROM batches").fetchone()[0]
        ws = conn.execute("INSERT INTO workspaces (teacher_id, subject_id, batch_id) VALUES (?, ?, ?)", (teacher, phys, batch)).lastrowid
        kin = conn.execute("SELECT id FROM topics WHERE master_key = ?", (KIN,)).fetchone()[0]
        tpl = numerical_template(conn, 2)
        conn.commit()
        conn.close()
        status, res = t.json("POST", f"/api/ws/{ws}/generate", {"template_id": tpl, "topic_ids": [kin], "library": True, "title": "L"})
        self.assertEqual(status, 200, res)
        o = self.owner()
        ids = o.json("GET", "/api/owner/library/questions?ids_only=1")[1]["ids"]
        status, res = o.json("POST", "/api/owner/library/delete", {"ids": ids})
        self.assertEqual((res["deleted"], len(res["kept"])), (2, 2))
        lib = sqlite3.connect(os.path.join(self.data, "library.db"))
        self.assertEqual(lib.execute("SELECT COUNT(*) FROM questions").fetchone()[0], 2)
        self.assertNotIn("Sample", json.dumps(o.json("GET", "/api/owner/institutes")[1]))


if __name__ == "__main__":
    unittest.main(verbosity=2)


class LibraryFileTests(ServerCase):
    def owner(self):
        return OwnerLibraryTests.owner(self)

    def test_export_zip_goes_into_the_library(self):
        import io as _io
        import zipfile
        kin_name = __import__("syllabus").load()["topics"][KIN]["name"]
        bank = {"exam": "JEE_MAIN", "subject": "Physics", "questions": [
            {"topic": kin_name, "type": "numerical", "difficulty": "easy", "question": "Sample zip question one", "answer": "4",
             "options": ["", "", "", ""], "figure": "fig_1.png", "solution_figure": ""},
            {"topic": kin_name, "type": "mcq_single", "difficulty": "hard", "question": "Sample zip question two [[fig:7|50]]",
             "options": ["a", "b", "c", "d"], "answer": "C", "figure": "", "inline_figures": {"7": "fig_7.png"}},
            {"topic": "Not a topic", "type": "numerical", "difficulty": "easy", "question": "Sample zip bad topic", "answer": "1"}],
            "paragraphs": [{"topic": kin_name, "text": "Sample zip paragraph", "figure": "",
                            "questions": [{"type": "numerical", "difficulty": "easy", "question": "Part one", "answer": "2"}]}]}
        buf = _io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("export/questions.json", json.dumps([bank]))
            zf.writestr("export/figures/fig_1.png", png_bytes((1, 2, 3)))
            zf.writestr("export/figures/fig_7.png", png_bytes((7, 7, 7)))
        o = self.owner()
        status, res = o.request("POST", "/api/owner/library/zip?year=2022&ref=Sample%20paper", raw=buf.getvalue(),
                                headers={"Content-Type": "application/zip"})
        res = json.loads(res)
        self.assertEqual(status, 200, res)
        self.assertEqual((res["added"], len(res["errors"])), (3, 1))
        lst = o.json("GET", "/api/owner/library/questions?q=zip")[1]["questions"]
        two = next(q for q in lst if "two" in q["text"])
        self.assertNotIn("[[fig", two["text"])
        self.assertTrue(two["figure_url"])
        self.assertEqual({q["year"] for q in lst}, {2022})
        self.assertEqual(lst[0]["exams"], ["JEE_MAIN"])
        status, _ = o.request("POST", "/api/owner/library/zip", raw=b"not a zip", headers={"Content-Type": "application/zip"})
        self.assertEqual(status, 400)

    def test_pdf_needs_an_exam_and_gemini(self):
        from test_imports import blank_pdf
        o = self.owner()
        hdr = {"X-Qrafted": "1", "Content-Type": "application/pdf"}
        status, body = o.request("POST", "/api/owner/library/pdf?exams=JEE_MAIN", raw=b"nope", headers=hdr)
        self.assertEqual(status, 400)
        saved = os.environ.pop("GEMINI_API_KEY", None)
        try:
            status, body = o.request("POST", "/api/owner/library/pdf?exams=JEE_MAIN", raw=blank_pdf(1), headers=hdr)
        finally:
            if saved is not None:
                os.environ["GEMINI_API_KEY"] = saved
        self.assertEqual(status, 400)
        self.assertIn(b"not switched on", body)
        self.assertEqual(o.json("GET", "/api/owner/library/jobs")[1]["jobs"], [])

    def test_pdf_reading_loads_complete_questions(self):
        import library_import
        import syllabus
        from test_imports import blank_pdf
        kin_name = syllabus.load()["topics"][KIN]["name"]
        path = os.path.join(self.data, "paper.pdf")
        with open(path, "wb") as fh:
            fh.write(blank_pdf(4))

        def fake_extract(subject, topics, data, log, label):
            self.assertIn(kin_name, topics)
            if not label.endswith("1/2"):
                return {"questions": [], "answer_key": []}
            return {"questions": [
                {"number": "1", "text": "Sample pdf question one", "qtype": "numerical", "options": ["", "", "", ""], "answer": "5", "topic": kin_name, "difficulty": "easy"},
                {"number": "2", "text": "Sample pdf question two", "qtype": "numerical", "options": ["", "", "", ""], "answer": "", "topic": kin_name},
                {"number": "3", "text": "Sample pdf question three", "qtype": "mcq_single", "options": ["a", "b", "c", "d"], "answer": "", "topic": kin_name},
                {"number": "4", "text": "Sample pdf question four", "qtype": "numerical", "options": ["", "", "", ""], "answer": "1", "topic": kin_name, "has_figure": True},
                {"number": "5", "text": "Part A", "qtype": "numerical", "options": ["", "", "", ""], "answer": "2", "topic": kin_name,
                 "passage": "Sample pdf paragraph", "passage_key": "P1"}],
                "answer_key": [{"number": "3", "answer": "D"}]}
        job = {"id": "t", "added": 0, "duplicates": 0, "left": [], "log": []}
        library_import.read_pdf_into_library(path, {"subject": "physics", "exams": ["JEE_MAIN"], "year": "2024",
                                                    "source_ref": "Sample 2024"}, job, job["log"].append, extract=fake_extract)
        self.assertEqual(job["added"], 3, job)  # Q1, Q3 (answer from the key) and the paragraph
        self.assertEqual(len(job["left"]), 2)  # Q2 has no answer, Q4's diagram is not in the paper
        self.assertTrue(any("Q2" in l and "no answer" in l for l in job["left"]))
        lib = sqlite3.connect(os.path.join(self.data, "library.db"))
        self.assertEqual(lib.execute("SELECT answer FROM questions WHERE text LIKE '%three%'").fetchone()[0], "D")
        self.assertEqual(lib.execute("SELECT DISTINCT year FROM questions").fetchall(), [(2024,)])
