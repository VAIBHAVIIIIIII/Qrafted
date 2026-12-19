"""Dec 2026: the exam schedule sheet. Excel or CSV, checked before anything is made, uploaded again to change exams
(never twice), names that are close get a suggestion, and the papers due date that the reminders go by."""
import io
import os
import sys
import unittest
from datetime import date, datetime

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import access  # noqa: E402
import control  # noqa: E402
import db  # noqa: E402
import exams  # noqa: E402
import server  # noqa: E402
import sheets  # noqa: E402
from test_roles import Ctx, make_institute  # noqa: E402

TODAY = date(2027, 1, 1)
SHEET = ("name,date,batches,format,subjects,type of test\n"
         "Unit 1,15-01-2027,JEE A|JEE B,Ten,Physics,Weekly test\n"
         "Unit 2,20/1/2027,JEE A,Ten,Physics,\n")


class ScheduleSheetTests(unittest.TestCase):
    def setUp(self):
        self.w = make_institute(n=0)
        c = self.c = self.w["conn"]
        c.execute("UPDATE templates SET spec = json_set(spec, '$.exam', 'JEE_MAIN') WHERE id = ?", (self.w["tpl"],))
        self.admin = {"id": self.w["admin"], "role": "admin", "name": "Admin"}
        self.manages = lambda e: True
        self.allowed = lambda spec: True

    def run_sheet(self, source, check=False):
        return exams.import_schedule(self.c, source, self.allowed, self.manages, today=TODAY, check=check)

    def count(self):
        return self.c.execute("SELECT COUNT(*) FROM exams").fetchone()[0]

    def test_check_changes_nothing_and_then_the_same_sheet_makes_the_exams(self):
        res = self.run_sheet(SHEET, check=True)
        self.assertEqual((res["added"], res["updated"], res["errors"]), (2, 0, []))
        self.assertEqual([r["status"] for r in res["rows"]], ["new", "new"])
        self.assertEqual(res["rows"][0]["papers_due"], "2027-01-13")  # two days before, when the sheet gives none
        self.assertEqual(self.count(), 0)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM notifications").fetchone()[0], 0)
        res = self.run_sheet(SHEET)
        self.assertEqual((res["added"], self.count()), (2, 2))
        e = exams.exam_json(self.c, exams.exam_row(self.c, res["rows"][0]["exam_id"]), TODAY)
        self.assertEqual((e["exam_date"], e["papers_due"], e["test_type"], len(e["batch_ids"])), ("2027-01-15", "2027-01-13", "Weekly test", 2))

    def test_uploading_again_updates_instead_of_doubling(self):
        self.run_sheet(SHEET)
        moved = SHEET.replace("15-01-2027", "16-01-2027") + "Unit 3,25-01-2027,JEE B,Ten,Physics,\n"
        res = self.run_sheet(moved)
        self.assertEqual((res["added"], res["updated"], res["same"]), (1, 1, 1))
        self.assertEqual(res["rows"][0]["changes"], ["date 2027-01-15 to 2027-01-16", "papers due date"])
        self.assertEqual(self.count(), 3)
        e = self.c.execute("SELECT exam_date, papers_due FROM exams WHERE name = 'Unit 1'").fetchone()
        self.assertEqual(tuple(e), ("2027-01-16", "2027-01-14"))
        # the same name for other batches is another exam; leaving a row out of the sheet removes nothing
        res = self.run_sheet("name,date,batches,format,subjects\nUnit 1,16-01-2027,JEE A,Ten,Physics\n")
        self.assertEqual(res["added"], 1)
        self.assertEqual(self.count(), 4)

    def test_close_names_get_a_suggestion_and_bad_rows_do_not_stop_the_rest(self):
        sheet = ("Name,Exam date,Batch,Paper format,Subjects,Papers due by\n"
                 "A,15-01-2027,JEE  a,Ten,Physics,\n"          # case and spaces do not matter
                 "B,15-01-2027,JEE C,Ten,Physics,\n"
                 "C,15-01-2027,JEE A,Tne,Physics,\n"
                 "D,15-01-2027,JEE A,Ten,Phisics,\n"
                 "E,15-01-2027,JEE A,Ten,Physics,16-01-2027\n"
                 "F,2026-12-01,JEE A,Ten,Physics,\n"
                 "G,15 Jan 2027,JEE A,Ten,Physics,\n")
        res = self.run_sheet(sheet)
        errors = {e["row"]: e["error"] for e in res["errors"]}
        self.assertEqual(res["added"], 2)
        self.assertIn("No batch called 'JEE C'. Did you mean 'JEE", errors[3])
        self.assertIn("Did you mean 'Ten'", errors[4])
        self.assertIn("No Phisics question bank", errors[5])
        self.assertIn("Did you mean 'Physics'", errors[5])
        self.assertIn("after the exam", errors[6])
        self.assertIn("past", errors[7])

    def test_excel_sheet_with_real_dates(self):
        try:
            import openpyxl
        except ImportError:
            self.skipTest("openpyxl not installed")
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["name", "date", "batches", "format", "subjects", "papers due by", "duration"])
        ws.append(["Unit 1", datetime(2027, 1, 15), "JEE A", "Ten", "Physics", datetime(2027, 1, 12), 3])
        out = io.BytesIO()
        wb.save(out)
        res = self.run_sheet(out.getvalue())
        self.assertEqual(res["errors"], [])
        self.assertEqual(tuple(self.c.execute("SELECT exam_date, papers_due, duration FROM exams").fetchone()), ("2027-01-15", "2027-01-12", "3"))

    def test_the_blank_sheet_lists_this_institutes_names(self):
        data = exams.schedule_template(self.c, self.allowed, self.manages, today=TODAY)
        rows = sheets.read_xlsx(data)
        self.assertEqual(rows[0], exams.SHEET_HEADINGS)
        self.assertEqual((rows[1][2], rows[1][4]), ("JEE A", "Physics"))
        # its example rows go through the importer as they are
        res = self.run_sheet(data, check=True)
        self.assertEqual(res["errors"], [])

    def test_routes_check_and_file_upload(self):
        res = server.admin_import_exams(Ctx(self.c, self.admin, {"csv": SHEET.replace("2027", "2099"), "check": True}))
        self.assertEqual((res["added"], self.count()), (2, 0))
        ctx = Ctx(self.c, self.admin, query={"check": ["0"]})
        ctx.raw = SHEET.replace("2027", "2099").encode()
        self.assertEqual(server.admin_import_exams_file(ctx)["added"], 2)
        raw = server.admin_schedule_sheet(Ctx(self.c, self.admin))
        self.assertTrue(raw.data.startswith(b"PK"))
        self.assertIn("attachment", raw.disposition)

    def test_reminders_go_by_the_papers_due_date(self):
        c = self.c
        t = db.create_user(c, "t", "Teacher", "pw-123456", "teacher")
        access.set_grants(c, t, self.w["bank"], ["generate"])
        eid = exams.create_exam(c, "Unit 9", "2027-01-15", [self.w["a"]], self.w["tpl"], [self.w["bank"]], today=TODAY,
                                papers_due="2027-01-10")
        at = lambda d: datetime(2027, 1, d, 9, 0, tzinfo=control.IST)
        sent = exams.run_reminders(c, now=at(9))  # one day before the due date
        mine = [s for s in sent if s["user_id"] == t]
        self.assertEqual([s["kind"] for s in mine], ["1d"])
        note = c.execute("SELECT title, body FROM notifications WHERE user_id = ? ORDER BY id DESC", (t,)).fetchone()
        self.assertIn("papers are due tomorrow (2027-01-10)", note["title"])
        self.assertIn("The exam is on 2027-01-15", note["body"])
        sent = exams.run_reminders(c, now=at(11))  # late, the exam still ahead: told once
        self.assertEqual([s["kind"] for s in sent if s["user_id"] == t], ["late"])
        self.assertEqual(exams.run_reminders(c, now=at(12)), [])
        e = exams.exam_json(c, exams.exam_row(c, eid), date(2027, 1, 11))
        self.assertEqual(e["late"], ["Physics"])
        # moving the exam earlier than the due date puts the due date back to the exam day
        exams.update_exam(c, eid, exam_date="2027-01-08")
        self.assertEqual(c.execute("SELECT papers_due FROM exams WHERE id = ?", (eid,)).fetchone()[0], "")


if __name__ == "__main__":
    unittest.main()
