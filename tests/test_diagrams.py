"""AI cropping of diagrams while reading (Dec 19 2026): each page with diagrams is drawn as a picture, Gemini gives
only the boxes on it (ai.detect_diagrams), the server cuts them, scores them and places them like a hand crop: after
the text, inside it at the [[DIAGRAM]] marker, or as picture options. Gemini never runs here."""
import io
import json
import os
import shutil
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
import figures  # noqa: E402
import imports  # noqa: E402
from test_engine import make_world  # noqa: E402

REAL_DETECT = ai.detect_diagrams

try:
    from PIL import Image, ImageDraw
except ImportError:  # pragma: no cover
    Image = None


def page_picture():
    """A 1000x1000 page: question 1 (text y 50-250, a circle diagram y 400-800), question 2's four picture options in
    a row at the bottom."""
    img = Image.new("RGB", (1000, 1000), "white")
    d = ImageDraw.Draw(img)
    for y in (60, 130, 200):
        d.rectangle((60, y, 900, y + 30), fill="black")  # a line of text
    d.ellipse((350, 420, 650, 780), outline="black", width=8)  # the diagram
    for i in range(4):
        d.rectangle((60 + i * 230, 850, 240 + i * 230, 960), outline="black", width=6)  # option pictures
    return img


def png_bytes(img):
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def figure_image(conn, fid):
    row = conn.execute("SELECT * FROM figures WHERE id = ?", (fid,)).fetchone()
    return Image.open(figures.file_path(row["workspace_id"], row["id"], row["ext"])).convert("L")


def has_text_band(img):
    w, h = img.size
    px = img.load()
    return w > 400 and any(sum(1 for x in range(w) if px[x, y] < 100) > 0.8 * w for y in range(h))


def row(**kw):
    r = {"text": "Find the radius of the circle shown.", "qtype": "numerical", "options": ["", "", "", ""],
         "answer": "", "solution": "", "topic": "Kinematics", "difficulty": "easy", "has_figure": True,
         "figure_note": "circle", "figure_page": "1", "question_box": [], "figure_box": [],
         "question_with_options_box": [30, 30, 820, 950], "left": [], "right": [], "passage_key": "", "passage": "",
         "number": "1", "topics": [], "level": 0, "option_pictures": False}
    r.update(kw)
    return r


@unittest.skipIf(Image is None, "Pillow is not installed")
class AutoCropTests(unittest.TestCase):
    def setUp(self):
        self.conn, self.ws, self.topics, _ = make_world(n_per_topic=1)
        self.rows, self.found, self.looked = [], [], []
        patches = [mock.patch.object(ai, "extract_questions", side_effect=lambda *a, **k: {"questions": [dict(r) for r in self.rows], "answer_key": []}),
                   mock.patch.object(ai, "detect_diagrams", side_effect=self.detect),
                   mock.patch.object(ai, "enabled", return_value=True),
                   mock.patch.object(ai, "pick_topics", return_value=[])]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def detect(self, png, wanted):
        self.looked.append((Image.open(io.BytesIO(png)).size, wanted))
        if isinstance(self.found, Exception):
            raise self.found
        return self.found

    def staged(self, batch):
        return [json.loads(r[0]) for r in self.conn.execute("SELECT data FROM staged_questions WHERE batch_id = ? ORDER BY id", (batch,))]

    def photo_batch(self):
        b = imports.new_batch(self.conn, self.ws, "photos", "shot")
        imports.add_image(self.conn, b, png_bytes(page_picture()))
        imports.extract_chunk(self.conn, b, 0)
        return self.staged(b)

    def test_the_diagram_is_cut_from_the_page_picture_and_placed_after_the_text(self):
        self.rows = [row()]
        self.found = [{"number": "1", "target": "Q", "box": [410, 340, 790, 660], "confidence": 0.92}]
        it = self.photo_batch()[0]
        self.assertEqual(self.looked[0][0], (1000, 1000))  # one look at the page picture itself
        self.assertEqual(self.looked[0][1][0]["number"], "1")
        self.assertIsNotNone(it["figure_id"])
        self.assertFalse(it["needs_crop"] or it["has_figure"])
        self.assertFalse(it["auto_crop"]["check"])
        self.assertEqual(it["auto_crop"]["figures"], [it["figure_id"]])
        self.assertFalse(has_text_band(figure_image(self.conn, it["figure_id"])))

    def test_a_diagram_mid_text_goes_inside_the_text(self):
        self.rows = [row(text="A circle is drawn.\n[[DIAGRAM]]\nFind its radius.")]
        self.found = [{"number": "1", "target": "Q", "box": [410, 340, 790, 660], "confidence": 0.9}]
        it = self.photo_batch()[0]
        self.assertRegex(it["text"], r"^A circle is drawn\.\n\[\[fig:\d+\|\d+\]\]\nFind its radius\.$")
        self.assertIsNone(it["figure_id"])

    def test_picture_options_are_each_cut(self):
        self.rows = [row(number="2", text="Which shape is a square?", qtype="mcq_single", has_figure=False, option_pictures=True,
                         question_with_options_box=[820, 30, 980, 980])]
        self.found = [{"number": "2", "target": t, "box": [845, 55 + i * 230, 965, 245 + i * 230], "confidence": 0.85}
                      for i, t in enumerate("ABCD")]
        it = self.photo_batch()[0]
        self.assertTrue(all(o.startswith("[[fig:") for o in it["options"]))
        self.assertFalse(it["needs_crop"])
        self.assertEqual(len(it["auto_crop"]["figures"]), 4)

    def test_shaky_crops_are_flagged_for_checking(self):
        self.rows = [row()]
        self.found = [{"number": "1", "target": "Q", "box": [0, 0, 990, 1000], "confidence": 0.9}]
        it = self.photo_batch()[0]
        self.assertTrue(it["auto_crop"]["check"])
        self.assertIn("touches the page edge", it["auto_crop"]["flags"])
        self.assertIn("very large", it["auto_crop"]["flags"])
        self.assertIn("check it", it["figure_note"])

    def test_a_blank_or_low_confidence_box_is_flagged(self):
        self.rows = [row()]
        self.found = [{"number": "1", "target": "Q", "box": [300, 30, 380, 300], "confidence": 0.5}]  # white space
        it = self.photo_batch()[0]
        self.assertTrue(it["auto_crop"]["check"])
        self.assertIn("looks empty", it["auto_crop"]["flags"])

    def test_not_found_or_ai_down_leaves_the_hand_crop(self):
        self.rows = [row()]
        self.found = []
        it = self.photo_batch()[0]
        self.assertTrue(it["needs_crop"])
        self.assertNotIn("auto_crop", it)
        self.found = ai.Busy("busy")
        it = self.photo_batch()[0]
        self.assertTrue(it["needs_crop"])

    def test_boxes_for_other_questions_are_not_taken(self):
        self.rows = [row(number="1"), row(number="2", text="Another diagram question.")]
        self.found = [{"number": "2", "target": "Q", "box": [410, 340, 790, 660], "confidence": 0.9}]
        first, second = self.photo_batch()
        self.assertTrue(first["needs_crop"])
        self.assertIsNotNone(second["figure_id"])
        self.assertEqual(len(self.looked), 1)  # both questions are on one page: one look

    def test_removing_an_ai_crop_brings_back_the_hand_crop(self):
        self.rows = [row(text="A circle.\n[[DIAGRAM]]\nRadius?")]
        self.found = [{"number": "1", "target": "Q", "box": [410, 340, 790, 660], "confidence": 0.9}]
        b = imports.new_batch(self.conn, self.ws, "photos", "shot")
        imports.add_image(self.conn, b, png_bytes(page_picture()))
        imports.extract_chunk(self.conn, b, 0)
        sid = self.conn.execute("SELECT id FROM staged_questions WHERE batch_id = ?", (b,)).fetchone()[0]
        out = imports.remove_auto_crop(self.conn, b, sid)
        self.assertEqual(out["text"], "A circle.\n[[DIAGRAM]]\nRadius?")
        it = self.staged(b)[0]
        self.assertTrue(it["needs_crop"])
        self.assertNotIn("auto_crop", it)

    def test_auto_crop_can_be_turned_off(self):
        self.rows = [row()]
        self.found = [{"number": "1", "target": "Q", "box": [410, 340, 790, 660], "confidence": 0.9}]
        with mock.patch.dict(os.environ, {"QRAFTED_AUTO_CROP": "0"}):
            it = self.photo_batch()[0]
        self.assertTrue(it["needs_crop"])
        self.assertEqual(self.looked, [])

    @unittest.skipUnless(shutil.which("pdftoppm"), "pdftoppm is not installed")
    def test_pdf_page_is_drawn_like_the_crop_screen_and_cut(self):
        buf = io.BytesIO()
        page_picture().save(buf, "PDF", resolution=100)
        b = imports.new_batch(self.conn, self.ws, "pdf", "paper.pdf", use_ai=True)
        imports.add_pdf(self.conn, b, buf.getvalue())
        self.rows = [row()]
        self.found = [{"number": "1", "target": "Q", "box": [410, 340, 790, 660], "confidence": 0.9}]
        imports.extract_chunk(self.conn, b, 0)
        it = self.staged(b)[0]
        self.assertEqual(max(self.looked[0][0]), 2000)  # the same 2000 px picture the crop screen shows
        self.assertFalse(has_text_band(figure_image(self.conn, it["figure_id"])))

    def test_detection_reply_is_read_safely(self):
        with mock.patch.object(ai, "_call", return_value='{"drawings":[{"number":"Q. 12","target":"b","box_2d":[100,100,400,500],"confidence":"0.8"},'
                                                          '{"number":"3","target":"Z","box_2d":[1,2,3,4]},{"bad":1}]}'):
            out = REAL_DETECT(b"png", [{"number": "12", "what": "picture options"}])
        self.assertEqual(out, [{"number": "12", "target": "B", "box": [100.0, 100.0, 400.0, 500.0], "confidence": 0.8}])


if __name__ == "__main__":
    unittest.main()
