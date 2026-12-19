"""Saved first pages: a photo of the institute's own first page with boxes, kept per exam and picked per exam."""
import io
import json
import os
import sys
import unittest
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import access  # noqa: E402
import db  # noqa: E402
import exams  # noqa: E402
import firstpages  # noqa: E402
import server  # noqa: E402
from test_roles import make_institute  # noqa: E402


def photo():
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (420, 594), (250, 250, 245)).save(buf, "JPEG")
    return buf.getvalue()


class Ctx(server.Ctx):
    def __init__(self, conn, user, body=None, query=None, raw=b""):
        super().__init__(conn, user, body or {}, query or {}, raw,
                         institute={"licence": {"exams": ["JEE_MAIN", "NEET"], "state": "active"}})


BOX = {"field": "exam_name", "x": 0.1, "y": 0.2, "w": 0.5, "h": 0.04, "size": 16, "align": "center", "bold": True}


class FirstPageTests(unittest.TestCase):
    def setUp(self):
        self.w = make_institute(3)
        c = self.conn = self.w["conn"]
        self.head = {"id": self.w["admin"], "role": "admin", "name": "Head"}
        jee = db.create_user(c, "jee", "JEE admin", "pass-word-1", "teacher")
        neet = db.create_user(c, "neet", "NEET admin", "pass-word-1", "teacher")
        c.execute("INSERT INTO exam_admins (user_id, exam) VALUES (?, 'JEE_MAIN')", (jee,))
        c.execute("INSERT INTO exam_admins (user_id, exam) VALUES (?, 'NEET')", (neet,))
        self.jee = {"id": jee, "role": "teacher", "name": "JEE admin"}
        self.neet = {"id": neet, "role": "teacher", "name": "NEET admin"}
        c.execute("UPDATE templates SET spec = json_set(spec, '$.exam', 'JEE_MAIN') WHERE id = ?", (self.w["tpl"],))
        c.commit()

    def make(self, user, domain="JEE_MAIN", name="Weekly test"):
        return server.first_page_create(Ctx(self.conn, user, query={"domain": [domain], "name": [name]}, raw=photo()))

    def test_an_exam_admin_saves_a_photo_with_boxes(self):
        fp = self.make(self.jee)
        self.assertEqual((fp["name"], fp["domain"], fp["boxes"]), ("Weekly test", "JEE_MAIN", []))
        self.assertGreater(fp["width"], 0)
        fp = server.first_page_update(Ctx(self.conn, self.jee, {"boxes": [BOX, dict(BOX, field="instructions", y=0.5, h=0.3)],
                                                                 "instructions": "Use a black pen.\nNo phones."}), str(fp["id"]))
        self.assertEqual([b["field"] for b in fp["boxes"]], ["exam_name", "instructions"])
        self.assertEqual(fp["boxes"][0]["size"], 16)
        mime, data = firstpages.image(self.conn, fp["id"])
        self.assertTrue(mime.startswith("image/") and data)

    def test_each_exam_admin_sees_and_changes_only_their_exams_pages(self):
        jee_fp = self.make(self.jee)
        self.make(self.neet, "NEET", "NEET weekly")
        every = self.make(self.head, "", "Plain")
        names = lambda u: sorted(f["name"] for f in server.first_pages_list(Ctx(self.conn, u))["first_pages"])
        self.assertEqual(names(self.jee), ["Plain", "Weekly test"])
        self.assertEqual(names(self.neet), ["NEET weekly", "Plain"])
        self.assertEqual(len(server.first_pages_list(Ctx(self.conn, self.head))["first_pages"]), 3)
        with self.assertRaises((server.ApiError, access.AccessError)):
            server.first_page_update(Ctx(self.conn, self.neet, {"name": "Mine now"}), str(jee_fp["id"]))
        with self.assertRaises((server.ApiError, access.AccessError)):
            server.first_page_delete(Ctx(self.conn, self.jee), str(every["id"]))  # only the head admin's
        with self.assertRaises((server.ApiError, access.AccessError)):
            self.make(self.jee, "", "For everyone")

    def test_boxes_must_stay_on_the_page(self):
        fp = self.make(self.jee)
        for bad in ([dict(BOX, x=0.8)], [dict(BOX, field="price")], [BOX] * 21):
            with self.assertRaises(firstpages.FirstPageError):
                firstpages.update(self.conn, fp["id"], {"boxes": bad})

    def test_an_exam_picks_its_first_page_and_its_paper_carries_it(self):
        fp = self.make(self.jee)
        other = self.make(self.neet, "NEET", "NEET weekly")
        today = date(2026, 12, 1)
        with self.assertRaises(exams.ExamError):  # another exam's first page
            exams.create_exam(self.conn, "Unit test", "2026-12-20", self.w["a"], self.w["tpl"], [self.w["bank"]], today=today,
                              first_page_id=other["id"])
        eid = exams.create_exam(self.conn, "Unit test", "2026-12-20", self.w["a"], self.w["tpl"], [self.w["bank"]], today=today,
                                test_type=" Weekly   test ", first_page_id=fp["id"])
        e = exams.exam_json(self.conn, exams.exam_row(self.conn, eid), today=today)
        self.assertEqual((e["test_type"], e["first_page_id"]), ("Weekly test", fp["id"]))
        exams.update_exam(self.conn, eid, first_page_id=None)
        self.assertIsNone(exams.exam_row(self.conn, eid)["first_page_id"])
        exams.update_exam(self.conn, eid, test_type="Full mock")  # leaves the first page alone
        exams.update_exam(self.conn, eid, first_page_id=fp["id"])
        firstpages.delete(self.conn, fp["id"])  # the exam falls back to the simple first page
        self.assertIsNone(exams.exam_row(self.conn, eid)["first_page_id"])
        self.assertEqual(exams.exam_row(self.conn, eid)["test_type"], "Full mock")


if __name__ == "__main__":
    unittest.main()


class DesignedFirstPageTests(FirstPageTests):
    """Dec 17: a first page designed on a blank A4 page, and uploads fitted to A4 without stretching."""

    def test_a_blank_page_takes_text_logo_lines_and_labelled_boxes(self):
        fp = server.first_page_create(Ctx(self.conn, self.jee, query={"domain": ["JEE_MAIN"], "name": ["Designed"], "blank": ["1"]}, raw=b"junk"))
        self.assertEqual((fp["width"], fp["height"]), (210, 297))
        boxes = [{"field": "text", "x": .1, "y": .1, "w": .8, "h": .05, "text": "Near Bus Stand\nSangli"},
                 {"field": "text", "x": .1, "y": .2, "w": .8, "h": .05, "text": "Roll number: ____"},
                 {"field": "logo", "x": .05, "y": .02, "w": .15, "h": .07},
                 {"field": "line", "x": .05, "y": .3, "w": .9, "h": .01},
                 dict(BOX, field="date", y=.4, label="Date:", border=True)]
        fp = server.first_page_update(Ctx(self.conn, self.jee, {"boxes": boxes}), str(fp["id"]))
        self.assertEqual([b["field"] for b in fp["boxes"]], ["text", "text", "logo", "line", "date"])
        self.assertEqual(fp["boxes"][0]["text"], "Near Bus Stand\nSangli")
        self.assertEqual((fp["boxes"][4]["label"], fp["boxes"][4]["border"]), ("Date:", True))
        with self.assertRaises(firstpages.FirstPageError):
            firstpages.clean_boxes([{"field": "text", "x": .1, "y": .1, "w": .5, "h": .1, "text": "x" * 2001}])

    def test_a_screenshot_or_pdf_is_fitted_to_a4_not_stretched(self):
        from PIL import Image
        for size in ((1600, 700), (1080, 2400)):
            buf = io.BytesIO()
            Image.new("RGB", size, "white").save(buf, "PNG")
            data, mime, w, h = firstpages._image(buf.getvalue())
            self.assertAlmostEqual(h / w, 297 / 210, places=2)
        buf = io.BytesIO()
        Image.new("RGB", (1700, 900), "white").save(buf, "PDF")
        if __import__("shutil").which("pdftoppm"):
            data, mime, w, h = firstpages._image(buf.getvalue())
            self.assertAlmostEqual(h / w, 297 / 210, places=2)
