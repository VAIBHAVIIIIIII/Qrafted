import io
import json
import os
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
os.environ["QRAFTED_FIGURES"] = tempfile.mkdtemp()
os.environ["QRAFTED_UPLOADS"] = tempfile.mkdtemp()
import backup_export  # noqa: E402
import engine  # noqa: E402
import figures  # noqa: E402
import imports  # noqa: E402
from test_engine import make_world  # noqa: E402
from PIL import Image  # noqa: E402


def png(size=(2400, 1600), color=(255, 0, 0, 0)):
    buf = io.BytesIO()
    Image.new("RGBA", size, color).save(buf, "PNG")  # fully transparent
    return buf.getvalue()


def question(topic, text, figure_id=None):
    return {"topic_id": topic, "qtype": "mcq_single", "difficulty": "easy", "text": text, "opt_a": "a", "opt_b": "b",
            "opt_c": "c", "opt_d": "d", "answer": "A", "figure_id": figure_id}


class FigureTests(unittest.TestCase):
    def test_a_drawing_stays_a_sharp_png_on_white(self):
        conn, ws, topics, _ = make_world(n_per_topic=1)
        fid = figures.store_figure(conn, ws, png())
        path, mime, owner = figures.figure_file(conn, fid)
        self.assertEqual((mime, owner), ("image/png", ws))  # few colours: a diagram, kept lossless
        img = Image.open(path)
        self.assertEqual(img.format, "PNG")
        self.assertLessEqual(max(img.size), figures.MAX_SIDE)
        r, g, b = img.convert("RGB").getpixel((10, 10))
        self.assertGreater(min(r, g, b), 240)  # the transparent PNG became white, not black
        self.assertLess(os.path.getsize(path), 60_000)

    def test_a_photo_is_compressed_to_jpeg(self):
        conn, ws, topics, _ = make_world(n_per_topic=1)
        noise = Image.frombytes("RGB", (900, 600), os.urandom(900 * 600 * 3))
        buf = io.BytesIO()
        noise.save(buf, "PNG")
        fid = figures.store_figure(conn, ws, buf.getvalue())
        self.assertEqual(figures.figure_file(conn, fid)[1], "image/jpeg")
        self.assertEqual(figures.set_scale(conn, fid, 45), 45)
        with self.assertRaises(engine.EngineError):
            figures.set_scale(conn, fid, 400)

    def test_rejects_non_images_and_big_files(self):
        conn, ws, topics, _ = make_world(n_per_topic=1)
        with self.assertRaises(engine.EngineError):
            figures.store_figure(conn, ws, b"hello world")
        with self.assertRaises(engine.EngineError):
            figures.store_figure(conn, ws, b"\x89PNG" + b"0" * (figures.MAX_UPLOAD + 1))
        with self.assertRaises(engine.EngineError):
            figures.store_figure(conn, ws, b"\x89PNG not really a picture")

    def test_attach_change_remove_and_ownership(self):
        conn, ws, topics, _ = make_world(n_per_topic=1)
        other_batch = conn.execute("INSERT INTO batches (name) VALUES ('Z')").lastrowid
        row = conn.execute("SELECT teacher_id, subject_id FROM workspaces WHERE id = ?", (ws,)).fetchone()
        ws2 = conn.execute("INSERT INTO workspaces (teacher_id, subject_id, batch_id) VALUES (?,?,?)",
                           (row[0], row[1], other_batch)).lastrowid
        fid = figures.store_figure(conn, ws, png((300, 200)))
        qid = engine.add_question(conn, ws, question(topics[0], "Figure question one", fid))
        self.assertEqual(conn.execute("SELECT figure_id FROM questions WHERE id = ?", (qid,)).fetchone()[0], fid)
        with self.assertRaises(engine.EngineError):  # another workspace cannot use this picture
            engine.add_question(conn, ws2, question(topics[0], "Figure question two", fid))
        engine.update_question(conn, ws, qid, dict(question(topics[0], "Figure question one"), figure_id=None))
        self.assertIsNone(conn.execute("SELECT figure_id FROM questions WHERE id = ?", (qid,)).fetchone()[0])

    def test_paper_carries_the_figure(self):
        conn, ws, topics, tpl = make_world(n_per_topic=3)
        fid = figures.store_figure(conn, ws, png((300, 200)))
        conn.execute("UPDATE questions SET figure_id = ? WHERE topic_id = ? AND qtype = 'mcq_single'", (fid, topics[0]))
        p = engine.generate_paper(conn, ws, tpl, [topics[0]], {"0": 3, "1": 0}, "Fig paper", seed=3)
        items = engine.paper_detail(conn, p)["sections"][0]["items"]
        self.assertTrue(items and all(i["figure_id"] == fid for i in items))

    def test_a_question_printed_as_a_picture_shows_once(self):
        conn, ws, topics, tpl = make_world(n_per_topic=3)
        fid = figures.store_figure(conn, ws, png((300, 200)))
        conn.execute("UPDATE questions SET figure_id = ? WHERE topic_id = ? AND qtype = 'mcq_single'", (fid, topics[0]))
        p = engine.generate_paper(conn, ws, tpl, [topics[0]], {"0": 3, "1": 0}, "Fig paper", seed=3)
        items = engine.paper_detail(conn, p)["sections"][0]["items"]
        self.assertTrue(items and not any(i["figure_whole"] for i in items))  # a diagram: text and picture
        self.assertTrue(figures.set_whole(conn, fid, True))
        items = engine.paper_detail(conn, p)["sections"][0]["items"]
        self.assertTrue(all(i["figure_whole"] for i in items))  # the screens and print then show only the picture
        self.assertTrue(all(i["text"] for i in items))  # the typed text is kept for search and tagging
        self.assertFalse(figures.set_whole(conn, fid, False))

    def test_review_shows_whether_the_picture_is_the_whole_question(self):
        conn, ws, topics, _ = make_world(n_per_topic=1)
        b = imports.new_batch(conn, ws, "photos", "p")
        conn.execute("INSERT INTO staged_questions (batch_id, chunk, data) VALUES (?, 0, ?)",
                     (b, json.dumps({"text": "Q", "qtype": "mcq_single", "options": ["1", "2", "3", "4"]})))
        item = imports.batch_detail(conn, b)["items"][0]
        fid = figures.store_figure(conn, ws, png((300, 200)))
        imports.set_figure(conn, b, item["id"], fid)
        figures.set_scale(conn, fid, 100)
        figures.set_whole(conn, fid, True)
        item = imports.batch_detail(conn, b)["items"][0]
        self.assertEqual((item["figure_scale"], item["figure_whole"]), (100, True))

    def test_staged_question_keeps_its_figure_through_review(self):
        conn, ws, topics, _ = make_world(n_per_topic=1)
        real = imports.ai.extract_questions
        imports.ai.extract_questions = lambda subject, topics_, mime, data, **kw: [{
            "text": "Circuit question shown in the figure", "qtype": "mcq_single", "options": ["1", "2", "3", "4"], "answer": "B",
            "solution": "", "topic": "Kinematics", "difficulty": "hard", "has_figure": True, "figure_note": "circuit"}]
        try:
            b = imports.new_batch(conn, ws, "photos", "p")
            imports.add_image(conn, b, b"\x89PNG\r\n\x1a\n" + b"\0" * 32)
            imports.extract_chunk(conn, b, 0)
        finally:
            imports.ai.extract_questions = real
        item = imports.batch_detail(conn, b)["items"][0]
        self.assertTrue(item["has_figure"])
        fid = figures.store_figure(conn, ws, png((300, 200)))
        imports.set_figure(conn, b, item["id"], fid)
        item = imports.batch_detail(conn, b)["items"][0]  # reopening the review keeps it
        self.assertEqual(item["figure_id"], fid)
        item["difficulty_ai"] = True
        self.assertTrue(imports.save_items(conn, b, [item])[0]["ok"])
        self.assertEqual(conn.execute("SELECT figure_id FROM questions WHERE text LIKE 'Circuit%'").fetchone()[0], fid)

    def test_orphans_are_purged_but_used_figures_stay(self):
        conn, ws, topics, _ = make_world(n_per_topic=1)
        used = figures.store_figure(conn, ws, png((300, 200)))
        spare = figures.store_figure(conn, ws, png((300, 200)))
        engine.add_question(conn, ws, question(topics[0], "Keeps its figure", used))
        conn.execute("UPDATE figures SET created_at = ?", (time.time() - 5 * 86400,))
        self.assertEqual(figures.purge_orphans(conn), 1)
        self.assertIsNotNone(figures.figure_file(conn, used))
        self.assertIsNone(figures.figure_file(conn, spare))

    def test_backup_round_trip_keeps_figures(self):
        conn, ws, topics, _ = make_world(n_per_topic=1)
        fid = figures.store_figure(conn, ws, png((600, 400)))
        engine.add_question(conn, ws, question(topics[0], "Backed up with a figure", fid))
        out = tempfile.mkdtemp()
        files = backup_export.export_all(conn, out)
        self.assertTrue(os.listdir(os.path.join(out, "figures")))
        data = json.load(open(os.path.join(out, "questions.json"), encoding="utf-8"))
        self.assertTrue(any(q["figure"] for w in data for q in w["questions"]))
        batch2 = conn.execute("INSERT INTO batches (name) VALUES ('R')").lastrowid
        row = conn.execute("SELECT teacher_id, subject_id FROM workspaces WHERE id = ?", (ws,)).fetchone()
        ws2 = conn.execute("INSERT INTO workspaces (teacher_id, subject_id, batch_id) VALUES (?,?,?)", (row[0], row[1], batch2)).lastrowid
        csv_path = [f for f in files if f.endswith(".csv")][0]
        res = engine.import_csv(conn, ws2, open(csv_path, encoding="utf-8").read(), figures_dir=os.path.join(out, "figures"))
        self.assertEqual(res["errors"], [])
        restored = conn.execute("SELECT figure_id FROM questions WHERE workspace_id = ? AND text = 'Backed up with a figure'", (ws2,)).fetchone()
        self.assertIsNotNone(restored[0])
        self.assertNotEqual(restored[0], fid)  # its own copy, in its own workspace


def nta_picture(text_lines=3, below=False):
    """A question printed as one picture: lines of text, then a small circuit-like drawing (and maybe a line below)."""
    from PIL import ImageDraw, ImageFont
    img = Image.new("RGB", (600, 230), "white")
    d = ImageDraw.Draw(img)
    font = ImageFont.load_default()
    y = 6
    for i in range(text_lines):
        d.text((6, y), "From the circuit given below, the capacitance between the terminals A and B is"[: 60 + i * 5], fill="black", font=font)
        y += 20
    top = y + 20
    d.rectangle((40, top, 200, top + 70), outline="black", width=2)  # wires
    d.line((40, top + 35, 200, top + 35), fill="black", width=2)
    d.text((30, top + 72), "A", fill="black", font=font)
    d.text((205, top + 72), "B", fill="black", font=font)
    if below:
        d.text((6, top + 110), "(take C1 = C2 = C3 = 1 uF and C4 = 2 uF and answer in microfarad)", fill="black", font=font)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


class CropTests(unittest.TestCase):
    def test_question_picture_keeps_only_the_drawing(self):
        for below in (False, True):
            out, share = figures.crop_to_diagram(nta_picture(below=below))
            img = Image.open(io.BytesIO(out))
            self.assertLess(share, 0.5)
            self.assertLess(img.size[1], 130)  # the text lines are gone
            self.assertGreater(img.size[1], 70)  # the whole drawing is kept

    def test_a_diagram_alone_or_text_alone_is_left_as_it_is(self):
        diagram = Image.new("RGB", (300, 150), "white")
        from PIL import ImageDraw
        ImageDraw.Draw(diagram).rectangle((20, 20, 260, 120), outline="black", width=3)
        buf = io.BytesIO()
        diagram.save(buf, "PNG")
        self.assertEqual(figures.crop_to_diagram(buf.getvalue()), (buf.getvalue(), 1.0))
        text_only = nta_picture(text_lines=3)
        img = Image.open(io.BytesIO(text_only)).crop((0, 0, 600, 64))
        buf = io.BytesIO()
        img.save(buf, "PNG")
        self.assertEqual(figures.crop_to_diagram(buf.getvalue())[1], 1.0)

    def test_repair_tool_fixes_stored_questions(self):
        import subprocess
        import tenancy
        data = tempfile.mkdtemp()
        env = dict(os.environ, QRAFTED_DATA=data)
        os.environ["QRAFTED_DATA"] = data
        self.addCleanup(os.environ.pop, "QRAFTED_DATA", None)
        import control
        cc = control.connect()
        control.init(cc)
        control.add_institute(cc, "fix", "Fix", "2099-01-01", ["JEE_MAIN"])
        cc.commit()
        cc.close()
        tenancy.create("fix", "admin", "admin-pass-1")
        conn = tenancy.connect("fix")
        active = tenancy.activate("fix")
        try:
            subj = conn.execute("INSERT INTO subjects (name) VALUES ('Physics')").lastrowid
            t = conn.execute("INSERT INTO topics (subject_id, name) VALUES (?, 'Capacitors')", (subj,)).lastrowid
            ws = conn.execute("INSERT INTO workspaces (exam, subject_id) VALUES ('JEE_MAIN', ?)", (subj,)).lastrowid
            fid = figures.store_figure(conn, ws, nta_picture())
            qid = engine._insert_question(conn, ws, dict(engine.clean_fields(question(t, "From the circuit given below")),
                                                        topic_id=t, figure_id=fid, source="pyq"))
            conn.commit()
        finally:
            tenancy.deactivate(active)
            conn.close()
        tool = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "fix_question_pictures.py")
        dry = subprocess.run([sys.executable, tool, "--institute", "fix", "--dry-run"], env=env, capture_output=True, text=True)
        self.assertIn("1 would be cut", dry.stdout, dry.stderr)
        real = subprocess.run([sys.executable, tool, "--institute", "fix"], env=env, capture_output=True, text=True)
        self.assertIn("1 cut down", real.stdout, real.stderr)
        conn = tenancy.connect("fix")
        new_fid = conn.execute("SELECT figure_id FROM questions WHERE id = ?", (qid,)).fetchone()[0]
        self.assertNotEqual(new_fid, fid)
        self.assertLess(conn.execute("SELECT scale FROM figures WHERE id = ?", (new_fid,)).fetchone()[0], 40)
        conn.close()
        again = subprocess.run([sys.executable, tool, "--institute", "fix"], env=env, capture_output=True, text=True)
        self.assertIn("0 cut down", again.stdout, again.stderr)  # a cut picture is only a drawing: left alone


if __name__ == "__main__":
    unittest.main(verbosity=2)
