"""Reading a folder of past-paper PDFs: names into exam details, copies skipped, papers read once."""
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
sys.path.insert(0, HERE)
import library_pdfs as L  # noqa: E402
import syllabus  # noqa: E402
import tenancy  # noqa: E402
from test_imports import blank_pdf  # noqa: E402
from test_library import KIN  # noqa: E402


def g(name):
    x = L.guess(name, ["JEE_MAIN"])
    return x["subject"], x["year"], x["day"], x["month"], x["shift"]


class NameTests(unittest.TestCase):
    def test_names_seen_in_real_folders(self):
        self.assertEqual(g("15449-28-06 EVENING CHEMISTRY 2022.pdf"), ("chemistry", "2022", 28, 6, "2"))
        self.assertEqual(g("1503-2402-Physics-Paper-With-Ans-Solution-Morning.pdf"), ("physics", "2021", 24, 2, "1"))
        self.assertEqual(g("152041-16-3-21 maths morning.pdf"), ("mathematics", "2021", 16, 3, "1"))
        self.assertEqual(g("162039-Physics _ 6_April Shift 1.pdf"), ("physics", "2023", 6, 4, "1"))
        self.assertEqual(g("16151-(maths)-(10-04-2023) shift 2.pdf"), ("mathematics", "2023", 10, 4, "2"))
        self.assertEqual(g("124259-JEE-Main_Morning-Shift-2_08-04-2024_Student-copy.pdf"), ("", "2024", 8, 4, "2"))
        self.assertEqual(g("192951-JEE-Main-2025-Question-Papers-With-Solutions-23-Jan-2025-Shift-1-PDF-Download.pdf"),
                         ("", "2025", 23, 1, "1"))
        self.assertEqual(g("152040-24-01-23_Mathematicss_Paper+With+Answer_Morning.pdf"), ("mathematics", "2023", 24, 1, "1"))
        self.assertEqual(g("164027-10-April-23-chem-shift 2.pdf"), ("chemistry", "2023", 10, 4, "2"))
        self.assertIn("year guessed", L.guess("2502-Chemistry-Morning.pdf", ["JEE_MAIN"])["check"])
        self.assertIn("no year", L.guess("2502-Chemistry-Morning.pdf", ["NEET"])["check"])

    def test_source_ref(self):
        self.assertEqual(L.source_ref(["JEE_MAIN"], L.guess("28-06 EVENING CHEMISTRY 2022.pdf", ["JEE_MAIN"])),
                         "JEE Main 2022, 28 June, Shift 2")


class FolderTests(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.folder = tempfile.mkdtemp()
        tenancy.configure(self.data)

    def tearDown(self):
        shutil.rmtree(self.data, ignore_errors=True)
        shutil.rmtree(self.folder, ignore_errors=True)

    def put(self, name, pages):
        with open(os.path.join(self.folder, name), "wb") as fh:
            fh.write(blank_pdf(pages))

    @unittest.skipUnless(shutil.which("pdfinfo"), "needs poppler-utils")
    def test_plan_skips_copies_and_run_reads_each_paper_once(self):
        self.put("25-06 MORNING PHYSICS 2022.pdf", 2)
        self.put("25-06 MORNING PHYSICS 2022 (1).pdf", 2)       # the same file again
        self.put("13236-25-06 Morning physics 2022.pdf", 3)       # another file, same paper
        self.put("26-06 EVENING PHYSICS 2022.pdf", 4)
        rows = L.make_plan(self.folder, ["JEE_MAIN"])
        status = {r["file"]: r["status"] for r in rows}
        read = sorted(f for f, s in status.items() if s == "read")
        self.assertEqual(len(read), 2)
        self.assertIn("26-06 EVENING PHYSICS 2022.pdf", read)
        self.assertEqual(status["25-06 MORNING PHYSICS 2022 (1).pdf"], "skip")  # a "(1)" copy is never the one kept
        plan = os.path.join(self.folder, "plan.csv")
        L.write_plan(plan, rows)
        self.assertEqual(L.read_plan(plan), rows)

        kin = syllabus.load()["topics"][KIN]["name"]
        seen = []

        def fake_extract(subject, topics, data, log, label):
            seen.append(label)
            n = len(seen)
            return {"questions": [{"number": "1", "text": f"Sample folder question {n}", "qtype": "numerical",
                                   "options": ["", "", "", ""], "answer": str(n), "topic": kin, "difficulty": "easy"},
                                  {"number": "2", "text": f"Sample folder question {n} b", "qtype": "numerical",
                                   "options": ["", "", "", ""], "answer": "", "topic": kin}], "answer_key": []}

        out = []
        totals = L.run(self.folder, rows, ["JEE_MAIN"], extract=fake_extract, say=out.append)
        self.assertEqual(totals["papers"], 2)
        self.assertEqual(totals["added"], len(seen))
        self.assertEqual(len(totals["left"]), len(seen))  # each chunk's second question has no answer
        lib = sqlite3.connect(os.path.join(self.data, "library.db"))
        refs = {r[0] for r in lib.execute("SELECT source_ref FROM questions")}
        self.assertEqual(refs, {"JEE Main 2022, 25 June, Shift 1", "JEE Main 2022, 26 June, Shift 2"})
        before = len(seen)
        again = L.run(self.folder, rows, ["JEE_MAIN"], extract=fake_extract, say=out.append)
        self.assertEqual((again["papers"], len(seen)), (0, before))  # read before: not sent to Gemini again

    def test_dry_run_writes_the_plan_only(self):
        self.put("25-06 MORNING PHYSICS 2022.pdf", 1)
        self.assertEqual(L.main([self.folder, "--exams", "JEE_MAIN", "--dry-run", "--data", self.data]), 0)
        self.assertTrue(os.path.isfile(os.path.join(self.folder, "qrafted_plan.csv")))
        self.assertFalse(os.path.exists(os.path.join(self.data, "library.db")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
