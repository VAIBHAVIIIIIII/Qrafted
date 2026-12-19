"""Phase 6: the first-page template (saved per institute), the logo, an exam's duration, and who may change them."""
import io
import os
import sys
import unittest
from datetime import timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import engine  # noqa: E402
import exams  # noqa: E402
import printing  # noqa: E402
import tenancy  # noqa: E402
from test_exams import TODAY, ExamWorld  # noqa: E402
from test_institutes import ServerCase, seed  # noqa: E402


def png(colour=(200, 30, 30), size=(60, 30)):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", size, colour).save(buf, "PNG")
    return buf.getvalue()


class TemplateTests(ExamWorld):
    def test_defaults_and_round_trip(self):
        tpl = printing.load(self.conn, "Bright Minds")
        self.assertEqual((tpl["institute_name"], tpl["layout"], tpl["logo_url"]), ("Bright Minds", "one", None))
        saved = printing.save(self.conn, {"institute_name": "  Bright   Minds Academy ", "duration": "90 minutes", "layout": "two",
                                          "own_page": False, "instructions": "1. Read carefully.\r\n2. No phones.",
                                          "extra_lines": ["Name: ____", "  ", "Roll no: ____"], "max_marks": 999}, "Bright Minds")
        self.assertEqual(saved["institute_name"], "Bright Minds Academy")
        self.assertEqual((saved["layout"], saved["own_page"], saved["duration"]), ("two", False, "90 minutes"))
        self.assertEqual(saved["instructions"], "1. Read carefully.\n2. No phones.")
        self.assertEqual(saved["extra_lines"], ["Name: ____", "Roll no: ____"])  # empty lines dropped
        self.assertNotIn("max_marks", saved)  # never stored: maximum marks are added up from the paper
        self.assertEqual(printing.load(self.conn, "Other")["institute_name"], "Bright Minds Academy")

    def test_rules(self):
        for bad in ({"layout": "three"}, {"extra_lines": ["x"] * 9}, {"extra_lines": "one line"},
                    {"institute_name": "x" * 121}, {"instructions": "x" * 4001}, {"duration": "x" * 41}, ["not", "an", "object"]):
            with self.assertRaises(printing.PrintError, msg=str(bad)[:40]):
                printing.save(self.conn, bad)

    def test_damaged_template_falls_back(self):
        self.conn.execute("INSERT INTO meta (key, value) VALUES ('print_template', '{not json')")
        self.assertEqual(printing.load(self.conn, "X")["layout"], "one")

    def test_logo(self):
        printing.set_logo(self.conn, png())
        tpl = printing.load(self.conn)
        self.assertTrue(tpl["logo_url"].startswith("/api/print/logo?v="))
        mime, data = printing.logo(self.conn)
        self.assertIn(mime, ("image/jpeg", "image/png"))  # compressed like every picture (a flat drawing stays PNG)
        for bad in (b"", b"GIF89a....", b"<svg onload=alert(1)>", b"\x89PNG broken"):
            with self.assertRaises(printing.PrintError):
                printing.set_logo(self.conn, bad)
        self.assertEqual(printing.logo(self.conn)[1], data)  # a refused upload keeps the old logo
        printing.remove_logo(self.conn)
        self.assertIsNone(printing.logo(self.conn))
        self.assertIsNone(printing.load(self.conn)["logo_url"])

    def test_exam_duration(self):
        e = exams.create_exam(self.conn, "Mock", (TODAY + timedelta(days=4)).isoformat(), self.w["batch"], self.w["tpl"],
                              [self.w["ws"]["Physics"]], today=TODAY, duration="  2   hours ")
        self.assertEqual(exams.exam_json(self.conn, exams.exam_row(self.conn, e), TODAY)["duration"], "2 hours")
        with self.assertRaises(exams.ExamError):
            exams.update_exam(self.conn, e, duration="x" * 41)
        exams.update_exam(self.conn, e, duration="3 hours")
        pid = self.submit(e, "Physics")
        self.assertEqual(engine.paper_detail(self.conn, pid)["exam"]["duration"], "3 hours")
        full = exams.assembled(self.conn, e)
        self.assertEqual((full["duration"], full["total_marks"]), ("3 hours", 24))


class PrintHttpTests(ServerCase):
    def test_who_may_read_and_change(self):
        seed("alpha", "AAA", self.days(200))
        seed("beta", "BBB", self.days(200))
        admin, teacher, other = self.client(), self.client(), self.client()
        admin.login("alpha", "admin")
        teacher.login("alpha", "teacher")
        other.login("beta", "admin")
        status, tpl = teacher.json("GET", "/api/print/template")
        self.assertEqual((status, tpl["institute_name"]), (200, "Print AAA"))  # teachers print with it
        # a person with no print permission cannot change it (the teacher owns a bank, so they may)
        conn = tenancy.connect("alpha")
        import db
        db.create_user(conn, "noprint", "No Print", "pass-word-1", "teacher")
        conn.commit()
        conn.close()
        noprint = self.client()
        self.assertEqual(noprint.login("alpha", "noprint", "pass-word-1")[0], 200)
        self.assertEqual(noprint.json("PUT", "/api/admin/print/template", {"institute_name": "Hacked"})[0], 403)
        self.assertEqual(noprint.request("POST", "/api/admin/print/logo", raw=png())[0], 403)
        status, saved = admin.json("PUT", "/api/admin/print/template", dict(tpl, layout="two", institute_name="Alpha Academy"))
        self.assertEqual((status, saved["layout"]), (200, "two"))
        self.assertEqual(admin.json("PUT", "/api/admin/print/template", dict(tpl, layout="sideways"))[0], 400)
        # the logo: an upload needs the upload header, and stays in its own institute
        self.assertEqual(admin.request("POST", "/api/admin/print/logo", raw=png(), headers={"X-Qrafted": "0"})[0], 403)
        status, after = admin.json("POST", "/api/admin/print/logo", raw=png())
        self.assertEqual(status, 200, after)
        self.assertEqual(teacher.request("GET", after["logo_url"])[0], 200)
        self.assertEqual(other.request("GET", "/api/print/logo")[0], 404)  # beta has none, and never sees alpha's
        status, theirs = other.json("GET", "/api/print/template")
        self.assertEqual(theirs["institute_name"], "Print BBB")
        self.assertIsNone(theirs["logo_url"])
        self.assertEqual(self.client().request("GET", "/api/print/logo")[0], 401)  # signed out
        # read-only week: printing still works, changing the template does not
        self.set_licence("alpha", valid_until=self.days(-2))
        self.assertEqual(admin.json("GET", "/api/print/template")[0], 200)
        self.assertEqual(admin.request("GET", "/api/print/logo")[0], 200)
        self.assertEqual(admin.json("PUT", "/api/admin/print/template", tpl)[0], 403)
        self.assertEqual(admin.json("DELETE", "/api/admin/print/logo")[0], 403)

    def test_exam_duration_over_http(self):
        info = seed("alpha", "AAA", self.days(200))
        admin = self.client()
        admin.login("alpha", "admin")
        conn = tenancy.connect("alpha")
        batch = conn.execute("SELECT batch_id FROM workspaces WHERE id = ?", (info["ws"],)).fetchone()[0]
        tpl = conn.execute("SELECT id FROM templates ORDER BY id LIMIT 1").fetchone()[0]
        conn.close()
        status, res = admin.json("POST", "/api/admin/exams", {"name": "Timed", "exam_date": (self.today + timedelta(days=3)).isoformat(),
                                                             "batch_id": batch, "template_id": tpl, "workspace_ids": [info["ws"]], "duration": "1 hour"})
        self.assertEqual(status, 200, res)
        self.assertEqual(admin.json("GET", f"/api/admin/exams/{res['id']}")[1]["duration"], "1 hour")
        self.assertEqual(admin.json("PUT", f"/api/admin/exams/{res['id']}", {"duration": "75 minutes"})[0], 200)
        self.assertEqual(admin.json("GET", f"/api/admin/exams/{res['id']}")[1]["duration"], "75 minutes")


if __name__ == "__main__":
    unittest.main()
