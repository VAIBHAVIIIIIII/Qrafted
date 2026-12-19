"""Test the real upload-review endpoints using disposable photos and PDFs."""
import io
import json
import os
import shutil
import sys
from unittest import skipUnless
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_institutes import ServerCase, seed  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402
import ai  # noqa: E402
import tenancy  # noqa: E402

TRIANGLE = [[.35, .35], [.65, .35], [.35, .65]]
ITEM = {
    "qtype": "mcq_single", "text": "Printed stem", "number": "9", "options": ["a", "b", "c", "d"],
    "answer": "B", "solution": "", "has_figure": True, "figure_id": None, "difficulty": 2,
}


def page(color="red"):
    image = Image.new("RGB", (200, 200), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 199, 199), fill="green")  # marks on another question
    draw.rectangle((20, 20, 179, 179), fill="white")
    draw.rectangle((65, 65, 135, 135), fill=color)  # diagram
    draw.rectangle((37, 36, 80, 39), fill="black")  # question text
    return image


class LassoTests(ServerCase):
    def setUp(self):
        super().setUp()
        self.bank = seed("review", "Photo", self.days(30))["ws"]
        self.staff = self.client()
        self.assertEqual(self.staff.login("review", "admin")[0], 200)

    def source(self, kind="photos", source_page=1):
        f = io.BytesIO()
        image = page()
        if kind == "pdf":
            image.save(f, "PDF", save_all=True, append_images=[page("blue")])
        else:
            image.save(f, "PNG")
        code, payload = self.staff.json("POST", f"/api/ws/{self.bank}/imports",
                                        {"kind": kind, "name": "source", "use_ai": True})
        self.assertEqual(code, 200, payload)
        bid = payload["batch_id"]
        code, payload = self.staff.json("POST", f"/api/imports/{bid}/file", raw=f.getvalue())
        self.assertEqual(code, 200, payload)
        conn = tenancy.connect("review")
        try:
            topic = conn.execute("SELECT id FROM topics WHERE name LIKE 'Topic %' ORDER BY id LIMIT 1").fetchone()[0]
            sid = conn.execute("INSERT INTO staged_questions(batch_id,chunk,data) VALUES (?,0,?)",
                               (bid, json.dumps(dict(ITEM, topic_id=topic, source_page=source_page,
                                                     left=[], right=[], passage_key="", passage="", solution_ai=0)))).lastrowid
            conn.commit()
        finally:
            conn.close()
        return bid, sid

    def test_photo_lasso_masks_outside_polygon_and_preserves_question(self):
        bid, sid = self.source()
        endpoint = f"/api/imports/{bid}/diagram-lasso"
        code, raster = self.staff.request("GET", f"/api/imports/{bid}/diagram-source/{sid}")
        self.assertEqual(code, 200)
        self.assertEqual(Image.open(io.BytesIO(raster)).size, (200, 200))
        with patch.object(ai, "enabled", return_value=False):
            code, out = self.staff.json("POST", endpoint, {"id": sid, "points": TRIANGLE, "reparse": True})
        self.assertEqual(code, 200, out)
        self.assertIsNone(out["candidate"])
        code, cropped = self.staff.request("GET", out["figure_url"])
        self.assertEqual(code, 200)
        img = Image.open(io.BytesIO(cropped)).convert("RGB")
        self.assertEqual(img.size, (60, 60))
        self.assertEqual(img.getpixel((5, 5)), (255, 0, 0))
        self.assertEqual(img.getpixel((55, 55)), (255, 255, 255))
        code, detail = self.staff.json("GET", f"/api/imports/{bid}")
        self.assertEqual(code, 200, detail)
        item = detail["items"][0]
        self.assertEqual(item["figure_id"], out["figure_id"])
        self.assertFalse(item["figure_whole"])
        self.assertEqual(item["answer"], ITEM["answer"])
        self.assertEqual(item["text"], ITEM["text"])

    def test_re_read_uses_only_masked_question_region_and_keeps_the_re_read_text(self):
        bid, sid = self.source()
        def ocr(_, data):
            img = Image.open(io.BytesIO(data)).convert("RGB")
            self.assertEqual(img.size, (160, 160))
            self.assertEqual(img.getpixel((56, 56)), (255, 255, 255))  # selected diagram masked
            self.assertEqual(img.getpixel((42, 17)), (0, 0, 0))  # text retained
            self.assertEqual(img.getpixel((0, 0)), (255, 255, 255))  # outside question cropped away
            return [{"qtype": "mcq_single", "number": "9", "text": r"Find $x^2$.",
                     "options": ["1", "4", "9", "16"], "answer": "A"}]
        with patch.object(ai, "enabled", return_value=True), patch.object(ai, "reread_question_image", side_effect=ocr) as extract:
            code, out = self.staff.json("POST", f"/api/imports/{bid}/diagram-lasso",
                                        {"id": sid, "points": TRIANGLE, "question_box": [.1, .1, .9, .9], "reparse": True})
        self.assertEqual(code, 200, out)
        extract.assert_called_once()
        self.assertEqual(out["candidate"]["text"], r"Find $x^2$.")
        self.assertNotIn("answer", out["candidate"])
        # Since Dec 19 2026 the teacher crops so the question is read again: the re-read text is kept on the question.
        _, detail = self.staff.json("GET", f"/api/imports/{bid}")
        self.assertEqual(detail["items"][0]["options"], ["1", "4", "9", "16"])
        self.assertFalse(detail["items"][0]["needs_crop"])

    def test_a_diagram_in_the_middle_of_the_text_is_placed_there(self):
        bid, sid = self.source()
        conn = tenancy.connect("review")
        try:
            data = json.loads(conn.execute("SELECT data FROM staged_questions WHERE id = ?", (sid,)).fetchone()[0])
            data.update(text="A block slides as shown.\n[[DIAGRAM]]\nFind its speed.", needs_crop=True)
            conn.execute("UPDATE staged_questions SET data = ? WHERE id = ?", (json.dumps(data), sid))
            conn.commit()
        finally:
            conn.close()
        with patch.object(ai, "enabled", return_value=False):
            code, out = self.staff.json("POST", f"/api/imports/{bid}/diagram-lasso", {"id": sid, "points": TRIANGLE})
        self.assertEqual(code, 200, out)
        self.assertTrue(out["inline"])
        self.assertRegex(out["text"], r"^A block slides as shown\.\n\[\[fig:\d+\|\d+\]\]\nFind its speed\.$")
        _, detail = self.staff.json("GET", f"/api/imports/{bid}")
        item = detail["items"][0]
        self.assertIsNone(item["figure_id"])  # shown inside the text, not again after it
        self.assertFalse(item["needs_crop"])

    def test_picture_options_are_cropped_one_by_one(self):
        bid, sid = self.source()
        conn = tenancy.connect("review")
        try:
            data = json.loads(conn.execute("SELECT data FROM staged_questions WHERE id = ?", (sid,)).fetchone()[0])
            data.update(options=["", "", "", ""], picture_options=True, needs_crop=True, has_figure=False)
            conn.execute("UPDATE staged_questions SET data = ? WHERE id = ?", (json.dumps(data), sid))
            conn.commit()
        finally:
            conn.close()
        for i in range(4):
            code, out = self.staff.json("POST", f"/api/imports/{bid}/diagram-lasso", {"id": sid, "points": TRIANGLE, "option": i})
            self.assertEqual(code, 200, out)
            self.assertEqual(out["option"], i)
            self.assertRegex(out["option_text"], r"^\[\[fig:\d+\|\d+\]\]$")
            self.assertEqual(out["needs_crop"], i < 3)
        _, detail = self.staff.json("GET", f"/api/imports/{bid}")
        item = detail["items"][0]
        self.assertTrue(all(o.startswith("[[fig:") for o in item["options"]))
        code, out = self.staff.json("POST", f"/api/imports/{bid}/diagram-lasso", {"id": sid, "points": TRIANGLE, "option": 4})
        self.assertEqual(code, 400, out)

    def test_invalid_selection_or_item_never_saves_a_figure(self):
        bid, sid = self.source()
        failures = [{"id": sid + 1, "points": TRIANGLE}, {"id": sid, "points": TRIANGLE, "page": 2},
                    {"id": sid, "points": [[.5, .5]] * 3}, {"id": sid, "points": [[-.1, .35], *TRIANGLE[1:]]}]
        for body in failures:
            result, out = self.staff.json("POST", f"/api/imports/{bid}/diagram-lasso", body)
            self.assertEqual(result, 400, out)
        _, detail = self.staff.json("GET", f"/api/imports/{bid}")
        self.assertIsNone(detail["items"][0]["figure_id"])

    @skipUnless(shutil.which("pdftoppm"), "PDF rendering needs Poppler")
    def test_pdf_preview_matches_selected_page(self):
        bid, sid = self.source("pdf", source_page=2)
        _, detail = self.staff.json("GET", f"/api/imports/{bid}")
        self.assertEqual(detail["items"][0]["source_pages"], 2)
        self.assertEqual(detail["items"][0]["source_page"], 2)
        code, out = self.staff.json("POST", f"/api/imports/{bid}/diagram-lasso", {"id": sid, "points": TRIANGLE, "page": 2})
        self.assertEqual(code, 200, out)
        code, cropped = self.staff.request("GET", out["figure_url"])
        self.assertEqual(code, 200)
        r, g, b = Image.open(io.BytesIO(cropped)).convert("RGB").getpixel((20, 20))
        self.assertGreater(b, 220)
        self.assertLess(max(r, g), 35)
