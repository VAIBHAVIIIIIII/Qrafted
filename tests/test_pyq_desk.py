"""The PYQ desk (the owner's workspace for the shared library), publishing to the library, many past papers at once,
the Uploads page with Save all clean, and uploads taking turns in the background reader."""
import io
import json
import os
import sqlite3
import sys
import threading
import time
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import ai  # noqa: E402
import control  # noqa: E402
import engine  # noqa: E402
import imports  # noqa: E402
import library  # noqa: E402
import papernames  # noqa: E402
import pyqdesk  # noqa: E402
import readqueue  # noqa: E402
import server  # noqa: E402
import syllabus  # noqa: E402
import tenancy  # noqa: E402
from test_institutes import OWNER_PASSWORD, ServerCase, seed  # noqa: E402


def pdf_bytes(pages=1):
    from pypdf import PdfWriter
    w = PdfWriter()
    for _ in range(pages):
        w.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


class DeskCase(ServerCase):
    def owner(self):
        cc = control.connect()
        control.init(cc)
        control.create_owner(cc, "owner", "Owner", OWNER_PASSWORD)
        cc.commit()
        cc.close()
        o = self.client()
        status, _ = o.json("POST", "/api/owner/login", {"username": "owner", "password": OWNER_PASSWORD})
        self.assertEqual(status, 200)
        return o

    def enter_desk(self):
        o = self.owner()
        status, body = o.json("POST", "/api/owner/pyq-desk", {})
        self.assertEqual(status, 200, body)
        c = self.client()
        status, page = c.request("GET", body["url"])
        self.assertEqual(status, 200)
        self.assertIn(b'http-equiv="refresh"', page)
        return o, c, body["url"]

    def desk_conn(self):
        return tenancy.connect(pyqdesk.SLUG)

    def bank(self, exam="JEE_MAIN", subject="physics"):
        conn = self.desk_conn()
        try:
            row = conn.execute("SELECT w.id, w.subject_id FROM workspaces w JOIN subjects s ON s.id = w.subject_id "
                               "WHERE w.exam = ? AND s.master_key = ?", (exam, subject)).fetchone()
            master = syllabus.load()["topics"]
            topic = next(t["id"] for t in conn.execute(
                "SELECT id, master_key FROM topics WHERE subject_id = ? AND kind = 'master' AND active = 1", (row["subject_id"],))
                if exam in master[t["master_key"]]["exams"])
            return row["id"], topic
        finally:
            conn.close()


class DeskTests(DeskCase):
    def test_owner_enters_the_desk_once_per_link(self):
        seed("tiny", "AAA", self.days(100))
        o, c, url = self.enter_desk()
        _, me = c.json("GET", "/api/me")
        self.assertTrue(me["user"]["head"])
        self.assertTrue(me["institute"]["pyq_desk"])
        self.assertEqual(me["licence"]["features"], list(control.FEATURES))
        # every exam has its subject banks
        conn = self.desk_conn()
        exams = {r[0] for r in conn.execute("SELECT DISTINCT exam FROM workspaces")}
        conn.close()
        self.assertTrue({"JEE_MAIN", "JEE_ADV", "NEET", "MHT_CET"} <= exams)
        # the link works once
        status, _ = self.client().request("GET", url)
        self.assertEqual(status, 403)
        # the desk is not an institute on the owner page, and the only real institute stays the default
        _, lst = o.json("GET", "/api/owner/institutes")
        self.assertEqual([i["slug"] for i in lst["institutes"]], ["tiny"])
        self.assertEqual(server.default_institute(), "tiny")
        # an institute's head admin cannot reach the desk routes
        t = self.client()
        t.login("tiny", "admin")
        status, _ = t.json("GET", "/api/pyq-desk/status")
        self.assertEqual(status, 404)

    def test_a_link_for_the_desk_cannot_open_an_institute(self):
        seed("tiny", "AAA", self.days(100))
        o, _, url = self.enter_desk()
        _, body = o.json("POST", "/api/owner/pyq-desk", {})
        token = body["url"].rsplit("/", 1)[1]
        status, _ = self.client().request("GET", f"/api/pyq-desk/enter/tiny/{token}")
        self.assertEqual(status, 404)

    def test_publish_approved_questions_to_the_library(self):
        _, c, _ = self.enter_desk()
        ws, topic = self.bank()
        conn = self.desk_conn()
        q1 = engine.add_question(conn, ws, {"topic_id": topic, "qtype": "mcq_single", "difficulty": 2,
                                            "text": "A ball is dropped from 20 m. Find the time to fall.", "opt_a": "1 s",
                                            "opt_b": "2 s", "opt_c": "3 s", "opt_d": "4 s", "answer": "B"})
        q2 = engine.add_question(conn, ws, {"topic_id": topic, "qtype": "numerical", "difficulty": 1,
                                            "text": "Find the speed after 2 s of free fall (g = 10).", "answer": "20"})
        conn.execute("UPDATE questions SET source = 'pyq', source_ref = 'JEE Main 2024, 5 April, Shift 2' WHERE id IN (?, ?)", (q1, q2))
        conn.execute("UPDATE questions SET review = 'pending' WHERE id = ?", (q2,))
        conn.commit()
        conn.close()
        _, st = c.json("GET", "/api/pyq-desk/status")
        self.assertEqual(st["waiting"], 1)
        status, res = c.json("POST", "/api/pyq-desk/publish", {})
        self.assertEqual(status, 200, res)
        self.assertEqual((res["added"], res["error_count"]), (1, 0))
        self.assertEqual(res["status"]["waiting"], 0)
        lconn = library.open_rw()
        row = lconn.execute("SELECT * FROM questions").fetchone()
        self.assertEqual((row["year"], row["exam_mask"], row["subject"]), (2024, library.EXAM_BITS["JEE_MAIN"], "physics"))
        self.assertEqual(row["shift"], "5 April shift 2")
        # gone from the library: published again
        lconn.execute("DELETE FROM questions")
        lconn.commit()
        lconn.close()
        _, st = c.json("GET", "/api/pyq-desk/status")
        self.assertEqual(st["waiting"], 1)
        _, res = c.json("POST", "/api/pyq-desk/publish", {})
        self.assertEqual(res["added"], 1)

    def test_a_question_without_a_syllabus_topic_is_reported(self):
        _, c, _ = self.enter_desk()
        ws, _ = self.bank()
        conn = self.desk_conn()
        unsorted = conn.execute("SELECT t.id FROM topics t JOIN workspaces w ON w.subject_id = t.subject_id "
                                "WHERE w.id = ? AND t.kind = 'unsorted'", (ws,)).fetchone()
        if not unsorted:
            conn.close()
            self.skipTest("no Unsorted topic in this bank")
        engine.add_question(conn, ws, {"topic_id": unsorted[0], "qtype": "numerical", "difficulty": 1,
                                       "text": "An unsorted question", "answer": "1"})
        conn.commit()
        conn.close()
        _, res = c.json("POST", "/api/pyq-desk/publish", {})
        self.assertEqual(res["added"], 0)
        self.assertEqual(res["error_count"], 1)


class BulkTests(DeskCase):
    def setUp(self):
        super().setUp()
        self.started = []
        self._enabled, self._start = ai.enabled, readqueue.start
        ai.enabled = lambda: True
        readqueue.start = lambda key, bid, *a, **k: self.started.append(bid) or True

    def tearDown(self):
        ai.enabled, readqueue.start = self._enabled, self._start
        super().tearDown()

    def test_many_papers_become_uploads_marked_as_past_papers(self):
        _, c, _ = self.enter_desk()
        ws, _ = self.bank()
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("papers/JEE-Main_Evening-Shift-2_05-04-2024.pdf", pdf_bytes(2))
            zf.writestr("papers/25-06 MORNING CHEMISTRY 2022.pdf", pdf_bytes(1))
            zf.writestr("papers/readme.txt", "not a paper")
        status, res = c.json("POST", f"/api/ws/{ws}/imports/bulk?name=papers.zip", raw=buf.getvalue())
        self.assertEqual(status, 200, res)
        self.assertEqual(len(res["uploads"]), 2)
        refs = sorted(u["source_ref"] for u in res["uploads"])
        self.assertEqual(refs, ["JEE Main 2022, 25 June, Shift 1", "JEE Main 2024, 5 April, Shift 2"])
        self.assertEqual(sorted(self.started), sorted(u["id"] for u in res["uploads"]))
        conn = self.desk_conn()
        self.assertEqual({r[0] for r in conn.execute("SELECT source FROM import_batches")}, {"pyq"})
        conn.close()
        # one PDF on its own; the same name again is skipped
        status, res = c.json("POST", f"/api/ws/{ws}/imports/bulk?name=NEET%202023.pdf", raw=pdf_bytes(1))
        self.assertEqual(len(res["uploads"]), 1)
        status, res = c.json("POST", f"/api/ws/{ws}/imports/bulk?name=NEET%202023.pdf", raw=pdf_bytes(1))
        self.assertEqual((res["uploads"], len(res["skipped"])), ([], 1))
        status, res = c.json("POST", f"/api/ws/{ws}/imports/bulk?name=x.pdf", raw=b"hello")
        self.assertEqual(status, 400)

    def test_uploads_page_and_save_all_clean(self):
        _, c, _ = self.enter_desk()
        ws, topic = self.bank()
        conn = self.desk_conn()
        bid = imports.new_batch(conn, ws, "docx", "paper.docx", "pyq", "JEE Main 2023", use_ai=False)
        clean = {"text": "Which is a vector?", "topic_id": topic, "topic_how": "ai", "qtype": "mcq_single", "difficulty": 2,
                 "options": ["Speed", "Mass", "Velocity", "Time"], "answer": "C"}
        look = dict(clean, text="Which is a scalar?", answer="")
        guessed = dict(clean, text="Which is a unit of force?", options=["N", "J", "W", "Pa"], answer="A", topic_how="closest")
        for d in (clean, look, guessed):
            conn.execute("INSERT INTO staged_questions (batch_id, chunk, data) VALUES (?, 0, ?)", (bid, json.dumps(d)))
        conn.commit()
        conn.close()
        status, data = c.json("GET", "/api/imports")
        self.assertEqual(status, 200, data)
        row = next(x for x in data["imports"] if x["id"] == bid)
        self.assertEqual((row["clean"], row["look"], row["source_ref"]), (1, 2, "JEE Main 2023"))
        status, res = c.json("POST", "/api/imports/save-clean", {"ids": [bid]})
        self.assertEqual(status, 200, res)
        self.assertEqual(res["saved"], 1)
        conn = self.desk_conn()
        q = conn.execute("SELECT text, source, source_ref, review FROM questions WHERE workspace_id = ?", (ws,)).fetchall()
        conn.close()
        self.assertEqual([(r["text"], r["source"], r["source_ref"]) for r in q], [("Which is a vector?", "pyq", "JEE Main 2023")])
        self.assertEqual(q[0]["review"], "approved")  # the head admin may review
        _, data = c.json("GET", "/api/imports")
        row = next(x for x in data["imports"] if x["id"] == bid)
        self.assertEqual((row["clean"], row["look"], row["pending"]), (0, 2, 2))

    def test_starter_tier_cannot_upload(self):
        seed("tiny", "AAA", self.days(100))
        cc = control.connect()
        control.update_licence(cc, "tiny", {"tier": "starter"})
        cc.commit()
        cc.close()
        t = self.client()
        t.login("tiny", "admin")
        conn = tenancy.connect("tiny")
        ws = conn.execute("SELECT id FROM workspaces LIMIT 1").fetchone()[0]
        conn.close()
        status, body = t.json("POST", f"/api/ws/{ws}/imports/bulk?name=a.pdf", raw=pdf_bytes(1))
        self.assertEqual((status, body.get("code")), (403, "feature_off"))
        status, body = t.json("GET", "/api/imports")
        self.assertEqual(body.get("code"), "feature_off")


class ServerSideCleanRules(unittest.TestCase):
    """imports.review_concerns follows reviewConcerns in app.js."""
    BASE = {"text": "Q", "topic_id": 3, "qtype": "mcq_single", "options": ["a", "b", "c", "d"], "answer": "A"}

    def test_rules(self):
        rc = imports.review_concerns
        self.assertEqual(rc(self.BASE), [])
        self.assertIn("no answer", rc(dict(self.BASE, answer=" ")))
        self.assertIn("answer worked out by AI", rc(dict(self.BASE, answer_from="ai")))
        self.assertIn("topic guessed", rc(dict(self.BASE, topic_how="nearby")))
        self.assertIn("topic guessed", rc(dict(self.BASE, topic_unsorted=True)))
        self.assertIn("options missing", rc(dict(self.BASE, options=["a", "", "c", "d"])))
        self.assertEqual(rc(dict(self.BASE, qtype="numerical", options=[])), [])
        self.assertIn("diagram to crop", rc(dict(self.BASE, has_figure=True)))
        self.assertEqual(rc(dict(self.BASE, has_figure=True, figure_id=9)), [])
        self.assertIn("AI crop to check", rc(dict(self.BASE, figure_id=9, auto_crop={"check": True})))
        self.assertIn("no subject", rc(self.BASE, routed=True))
        self.assertEqual(rc(dict(self.BASE, ws_id=4), routed=True), [])
        self.assertIn("paragraph", rc(dict(self.BASE, passage_key="p1")))


class FileNames(unittest.TestCase):
    def test_source_ref_from_names(self):
        g = papernames.guess("NEET 2023.pdf", ["NEET"])
        self.assertEqual(papernames.source_ref(["NEET"], g), "NEET 2023")
        g = papernames.guess("HSC Physics March 2024.pdf", ["HSC"])
        self.assertTrue(papernames.source_ref(["HSC"], g).startswith("HSC Board 2024"))


class TakingTurns(unittest.TestCase):
    """Uploads read one after another: the second waits until the first is done."""

    def test_second_upload_waits_for_its_turn(self):
        order, release = [], threading.Event()

        class FakeJob:
            def __init__(self, name):
                self.name, self.stop, self.lock, self.state = name, threading.Event(), threading.Lock(), {}
                self.connect = lambda: (_ for _ in ()).throw(sqlite3.Error("no db"))
                self.batch_id = 0

        a, b = FakeJob("a"), FakeJob("b")
        saved = []
        real_save = readqueue._save
        readqueue._save = lambda job, **ch: saved.append((job.name, ch.get("state")))
        try:
            self.assertTrue(readqueue._take_turn(a))
            order.append("a")
            t = threading.Thread(target=lambda: (readqueue._take_turn(b), order.append("b")))
            t.start()
            time.sleep(0.3)
            self.assertEqual(order, ["a"])
            self.assertIn(("b", "queued"), saved)
            readqueue._give_turn(a)
            t.join(5)
            self.assertEqual(order, ["a", "b"])
            readqueue._give_turn(b)
            release.set()
        finally:
            readqueue._save = real_save
        self.assertEqual(readqueue._reading, [])
        self.assertEqual(readqueue._line, [])


if __name__ == "__main__":
    unittest.main()
