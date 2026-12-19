"""Phase 2: the master syllabus, topics by entitlement, topic matching with confidence and the Unsorted list."""
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import ai  # noqa: E402
import control  # noqa: E402
import db  # noqa: E402
import engine  # noqa: E402
import syllabus  # noqa: E402
from test_institutes import ServerCase, seed  # noqa: E402
from topic_samples import SAMPLES  # noqa: E402

KIN = "physics.kinematics.motion-in-a-straight-line"
ADV_ONLY = None  # found in setUpModule: a physics topic only JEE Advanced has


def setUpModule():
    global ADV_ONLY
    ADV_ONLY = next(k for k, t in syllabus.load()["topics"].items()
                    if t["subject"] == "physics" and t["exams"] == ["JEE_ADV"])


def institute_db(exams=("JEE_MAIN",)):
    conn = db.connect(os.path.join(tempfile.mkdtemp(), "i.db"))
    db.init_db(conn)
    syllabus.sync_institute(conn, exams)
    return conn


def topic(conn, key):
    return conn.execute("SELECT * FROM topics WHERE master_key = ?", (key,)).fetchone()


def workspace(conn, subject_key="physics"):
    teacher = db.create_user(conn, "t", "T", "pw-123456", "teacher")
    subj = conn.execute("SELECT id FROM subjects WHERE master_key = ?", (subject_key,)).fetchone()["id"]
    batch = conn.execute("INSERT INTO batches (name) VALUES ('A')").lastrowid
    return conn.execute("INSERT INTO workspaces (teacher_id, subject_id, batch_id) VALUES (?, ?, ?)",
                        (teacher, subj, batch)).lastrowid


def add(conn, ws, topic_id, text, qtype="mcq_single", difficulty=1):
    data = {"topic_id": topic_id, "qtype": qtype, "difficulty": difficulty, "text": text, "answer": "A",
            "opt_a": "a", "opt_b": "b", "opt_c": "c", "opt_d": "d"}
    if qtype == "numerical":
        data["answer"] = "1"
    return engine.add_question(conn, ws, data)


class MasterListTests(unittest.TestCase):
    def test_files_parse_into_a_consistent_list(self):
        m = syllabus.load()
        self.assertEqual(set(m["subjects"]), {"physics", "chemistry", "mathematics", "biology", "botany", "zoology"})
        self.assertGreater(len(m["topics"]), 150)
        for key, t in m["topics"].items():
            self.assertTrue(key.startswith(t["subject"] + "."), key)
            self.assertTrue(t["exams"] and set(t["exams"]) <= set(control.EXAMS), key)
            self.assertTrue(t["keywords"], f"{key} has no official keywords")
        # each exam has the subjects it really has
        self.assertEqual(syllabus.subjects_for(["NEET"]), ["botany", "chemistry", "physics", "zoology"])
        self.assertEqual(syllabus.subjects_for(["JEE_MAIN"]), ["chemistry", "mathematics", "physics"])
        self.assertEqual(syllabus.subjects_for(["JEE_ADV"]), ["chemistry", "mathematics", "physics"])
        self.assertEqual(syllabus.subjects_for(["MHT_CET"]), ["biology", "chemistry", "mathematics", "physics"])

    def test_sources_are_listed_for_the_owner(self):
        with open(os.path.join(syllabus.SOURCE_DIR, "SOURCES.md"), encoding="utf-8") as fh:
            text = fh.read()
        for name in ("JEE (Main)", "JEE (Advanced)", "NEET", "MHT", "sha-256"):
            self.assertIn(name.lower(), text.lower())

    def test_bad_lines_are_refused(self):
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "x.txt"), "w") as fh:
            fh.write("# subject: physics | Physics\n== Ch | 11\nTopic | MZ | words\n")
        with self.assertRaises(syllabus.SyllabusError):
            syllabus.load(d)
        syllabus._cache.clear()

    def test_master_table_is_built_once_per_change(self):
        path = os.path.join(tempfile.mkdtemp(), "syllabus.db")
        self.assertTrue(syllabus.build(path))
        self.assertFalse(syllabus.build(path))
        conn = sqlite3.connect(path)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM topics").fetchone()[0], len(syllabus.load()["topics"]))
        conn.close()


class SyncTests(unittest.TestCase):
    def test_topics_follow_the_exams(self):
        conn = institute_db(["JEE_MAIN"])
        names = {r["name"] for r in conn.execute("SELECT name FROM subjects")}
        self.assertEqual(names, {"Physics", "Chemistry", "Mathematics"})
        self.assertEqual(topic(conn, KIN)["active"], 1)
        self.assertIsNone(topic(conn, ADV_ONLY))  # not offered to a JEE Main-only institute
        # every subject has one Unsorted topic
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM topics WHERE kind = 'unsorted'").fetchone()[0], 3)

        syllabus.sync_institute(conn, ["JEE_MAIN", "JEE_ADV"])
        self.assertEqual(topic(conn, ADV_ONLY)["active"], 1)
        syllabus.sync_institute(conn, ["JEE_MAIN", "JEE_ADV"])  # running it again changes nothing
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM topics WHERE master_key = ?", (ADV_ONLY,)).fetchone()[0], 1)

        syllabus.sync_institute(conn, ["JEE_MAIN"])  # exam dropped: kept for old questions, but not offered
        self.assertEqual(topic(conn, ADV_ONLY)["active"], 0)

        syllabus.sync_institute(conn, ["JEE_MAIN", "NEET"])
        self.assertTrue(conn.execute("SELECT 1 FROM subjects WHERE master_key = 'botany'").fetchone())
        self.assertTrue(conn.execute("SELECT 1 FROM subjects WHERE master_key = 'zoology'").fetchone())
        self.assertFalse(conn.execute("SELECT 1 FROM subjects WHERE master_key = 'biology'").fetchone())
        # one bank per subject of each exam, made once
        banks = lambda: sorted((r[0], r[1]) for r in conn.execute(  # noqa: E731
            "SELECT w.exam, s.master_key FROM workspaces w JOIN subjects s ON s.id = w.subject_id"))
        self.assertIn(("NEET", "botany"), banks())
        self.assertIn(("NEET", "zoology"), banks())
        self.assertIn(("JEE_MAIN", "mathematics"), banks())
        self.assertIn(("JEE_ADV", "physics"), banks())  # kept after JEE Advanced was dropped
        self.assertNotIn(("NEET", "mathematics"), banks())
        before = banks()
        syllabus.sync_institute(conn, ["JEE_MAIN", "NEET"])
        self.assertEqual(banks(), before)

    def test_old_names_are_adopted_and_custom_topics_kept(self):
        conn = db.connect(os.path.join(tempfile.mkdtemp(), "i.db"))
        db.init_db(conn)
        maths = conn.execute("INSERT INTO subjects (name) VALUES ('Maths')").lastrowid
        same = conn.execute("INSERT INTO topics (subject_id, name) VALUES (?, 'Binomial Theorem')", (maths,)).lastrowid
        own = conn.execute("INSERT INTO topics (subject_id, name) VALUES (?, 'Olympiad tricks')", (maths,)).lastrowid
        syllabus.sync_institute(conn, ["JEE_MAIN"])
        self.assertEqual(conn.execute("SELECT master_key FROM subjects WHERE id = ?", (maths,)).fetchone()[0], "mathematics")
        row = conn.execute("SELECT kind, master_key FROM topics WHERE id = ?", (same,)).fetchone()
        self.assertEqual((row["kind"], row["master_key"]), ("master", "mathematics.binomial-theorem.binomial-theorem"))
        self.assertEqual(conn.execute("SELECT kind FROM topics WHERE id = ?", (own,)).fetchone()[0], "custom")
        self.assertFalse(conn.execute("SELECT 1 FROM subjects WHERE name = 'Mathematics'").fetchone())  # no second subject

    def test_ensure_synced_notices_exam_changes(self):
        conn = institute_db(["JEE_MAIN"])
        self.assertFalse(syllabus.ensure_synced(conn, "x", ["JEE_MAIN"]) and topic(conn, ADV_ONLY))
        syllabus.ensure_synced(conn, "x", ["JEE_ADV", "JEE_MAIN"])
        self.assertEqual(topic(conn, ADV_ONLY)["active"], 1)


class MatcherTests(unittest.TestCase):
    def test_sample_questions(self):
        right = wrong_auto = 0
        for subject, text, want in SAMPLES:
            self.assertIn(want, syllabus.load()["topics"])
            m = syllabus.match(subject, text)
            right += m["key"] == want
            wrong_auto += m["key"] != want and m["confidence"] >= syllabus.AUTO_CONFIDENCE
        self.assertGreaterEqual(right / len(SAMPLES), 0.9)
        self.assertEqual(wrong_auto, 0, "a confident keyword match must not be wrong")

    def test_vague_text_is_not_confident(self):
        for text in ("", "Which of the following is correct?", "Find the value of x."):
            self.assertLess(syllabus.match("physics", text)["confidence"], syllabus.AUTO_CONFIDENCE, text)

    def test_tagging_falls_back_to_unsorted_then_gemini(self):
        conn = institute_db(["JEE_MAIN"])
        sid = conn.execute("SELECT id FROM subjects WHERE master_key = 'physics'").fetchone()["id"]
        unsorted = syllabus.unsorted_topic(conn, sid)
        clear, vague = SAMPLES[0][1], "Which of the following statements is correct?"
        with mock.patch.object(ai, "enabled", return_value=False):
            got = syllabus.tag_questions(conn, sid, [clear, vague])
        self.assertEqual(got[0]["how"], "keywords")
        self.assertEqual(got[0]["topic_id"], topic(conn, SAMPLES[0][2])["id"])
        self.assertEqual((got[1]["how"], got[1]["topic_id"]), ("unsorted", unsorted))
        # Gemini is asked only for the vague one, and only its answer from the list is accepted
        with mock.patch.object(ai, "enabled", return_value=True), \
                mock.patch.object(ai, "pick_topics", return_value=[(KIN, 0.9)]) as pick:
            got = syllabus.tag_questions(conn, sid, [clear, vague])
        self.assertEqual(pick.call_args[0][2], [vague])
        self.assertEqual((got[1]["how"], got[1]["topic_id"]), ("ai", topic(conn, KIN)["id"]))
        with mock.patch.object(ai, "enabled", return_value=True), \
                mock.patch.object(ai, "pick_topics", return_value=[(KIN, 0.3)]):
            self.assertEqual(syllabus.tag_questions(conn, sid, [vague])[0]["how"], "unsorted")  # unsure: Unsorted
        with mock.patch.object(ai, "enabled", return_value=True), \
                mock.patch.object(ai, "pick_topics", side_effect=ai.AiError("down")):
            self.assertEqual(syllabus.tag_questions(conn, sid, [vague])[0]["how"], "unsorted")

    def test_gemini_answers_outside_the_list_are_dropped(self):
        reply = ('{"topics":[{"n":1,"id":"physics.kinematics.motion-in-a-straight-line","confidence":0.9},'
                 '{"n":2,"id":"made.up.topic","confidence":1},{"n":7,"id":"x","confidence":1}]}')
        listing = [{"id": KIN, "chapter": "Kinematics", "name": "Motion in a straight line"}]
        with mock.patch.object(ai, "_call", return_value=reply) as call:
            got = ai.pick_topics("Physics", listing, ["a car", "a dragon"])
        self.assertEqual(got, [(KIN, 0.9), (None, 0.0)])
        self.assertNotIn("inline", call.call_args.kwargs)  # text only, no pictures


class EngineTopicTests(unittest.TestCase):
    def setUp(self):
        self.conn = institute_db(["JEE_MAIN", "JEE_ADV"])
        self.ws = workspace(self.conn)
        self.kin = topic(self.conn, KIN)["id"]
        sid = self.conn.execute("SELECT subject_id FROM topics WHERE id = ?", (self.kin,)).fetchone()[0]
        self.unsorted = syllabus.unsorted_topic(self.conn, sid)
        self.tpl = self.conn.execute("SELECT id FROM templates WHERE name = 'JEE Main'").fetchone()["id"]

    def test_generator_refuses_unsorted_and_inactive_topics(self):
        for i in range(30):
            add(self.conn, self.ws, self.unsorted, f"unsorted {i}")
        with self.assertRaises(engine.EngineError):
            engine.generate_paper(self.conn, self.ws, self.tpl, [self.unsorted], {}, "T")
        adv = topic(self.conn, ADV_ONLY)["id"]
        qid = add(self.conn, self.ws, adv, "advanced question")
        syllabus.sync_institute(self.conn, ["JEE_MAIN"])
        with self.assertRaises(engine.EngineError):
            engine.generate_paper(self.conn, self.ws, self.tpl, [adv], {}, "T")
        with self.assertRaises(engine.EngineError):  # no new questions in a topic outside the exams
            add(self.conn, self.ws, adv, "another advanced question")
        # but the old question can still be edited where it is
        engine.update_question(self.conn, self.ws, qid, {"topic_id": adv, "qtype": "mcq_single", "difficulty": 2,
                                                         "text": "advanced question, edited", "answer": "B",
                                                         "opt_a": "a", "opt_b": "b", "opt_c": "c", "opt_d": "d"})

    def test_csv_without_a_topic_is_matched(self):
        csv_text = ("type,difficulty,question,option_a,option_b,option_c,option_d,answer\n"
                    f"single,easy,\"{SAMPLES[0][1]}\",1,2,3,4,A\n"
                    "single,easy,Which of the following is correct?,1,2,3,4,A\n")
        with mock.patch.object(ai, "enabled", return_value=False):
            res = engine.import_csv(self.conn, self.ws, csv_text)
        self.assertEqual((res["added"], res["unsorted"]), (2, 1))
        rows = {r["text"][:20]: r for r in self.conn.execute("SELECT text, topic_id, topic_auto, topic_confidence FROM questions")}
        first = rows[SAMPLES[0][1][:20]]
        self.assertEqual((first["topic_id"], first["topic_auto"]), (topic(self.conn, SAMPLES[0][2])["id"], 1))
        self.assertGreaterEqual(first["topic_confidence"], syllabus.AUTO_CONFIDENCE)

    def test_sorting_the_unsorted_list(self):
        clear = add(self.conn, self.ws, self.unsorted, SAMPLES[0][1])
        vague = add(self.conn, self.ws, self.unsorted, "Which of the following is correct?")
        with mock.patch.object(ai, "enabled", return_value=False):
            res = engine.auto_sort(self.conn, self.ws)
        self.assertEqual((res["moved"], res["left"]), (1, 1))
        self.assertEqual(self.conn.execute("SELECT topic_id FROM questions WHERE id = ?", (clear,)).fetchone()[0],
                         topic(self.conn, SAMPLES[0][2])["id"])
        self.assertEqual(engine.set_topic(self.conn, self.ws, [vague], self.kin), 1)
        row = self.conn.execute("SELECT topic_id, topic_auto FROM questions WHERE id = ?", (vague,)).fetchone()
        self.assertEqual((row["topic_id"], row["topic_auto"]), (self.kin, 0))
        with self.assertRaises(engine.EngineError):  # master topics are never re-sorted automatically
            engine.auto_sort(self.conn, self.ws, self.kin)
        self.assertTrue(engine.topic_suggestions(self.conn, self.ws, [clear])[clear])

    def test_a_paragraph_moves_whole(self):
        pid = engine.create_passage(self.conn, self.ws, {"topic_id": self.unsorted, "text": "A car moves on a road.",
                                                         "questions": [{"qtype": "numerical", "difficulty": 1, "text": "Speed?", "answer": "1"},
                                                                       {"qtype": "numerical", "difficulty": 1, "text": "Time?", "answer": "2"}]})
        first = self.conn.execute("SELECT id FROM questions WHERE passage_id = ? ORDER BY passage_pos", (pid,)).fetchone()[0]
        self.assertEqual(engine.set_topic(self.conn, self.ws, [first], self.kin), 2)
        self.assertEqual(self.conn.execute("SELECT topic_id FROM passages WHERE id = ?", (pid,)).fetchone()[0], self.kin)
        self.assertEqual({r[0] for r in self.conn.execute("SELECT topic_id FROM questions WHERE passage_id = ?", (pid,))}, {self.kin})

    def test_other_workspaces_and_subjects_are_refused(self):
        other_subject_topic = self.conn.execute(
            "SELECT t.id FROM topics t JOIN subjects s ON s.id = t.subject_id WHERE s.master_key = 'chemistry' LIMIT 1").fetchone()[0]
        qid = add(self.conn, self.ws, self.unsorted, "q")
        with self.assertRaises(engine.EngineError):
            engine.set_topic(self.conn, self.ws, [qid], other_subject_topic)
        self.assertEqual(engine.set_topic(self.conn, self.ws, [qid + 999], self.kin), 0)  # not in this workspace: ignored


class TopicHttpTests(ServerCase):
    def test_admin_master_topics_are_read_only(self):
        seed("alpha", "AAA", self.days(200))
        c = self.client()
        self.assertEqual(c.login("alpha", "admin")[0], 200)
        status, d = c.json("GET", "/api/admin/overview")
        phys = next(s for s in d["subjects"] if s["name"] == "Physics")
        self.assertTrue(phys["master"])
        master = next(t for t in phys["topics"] if t["kind"] == "master")
        unsorted = next(t for t in phys["topics"] if t["kind"] == "unsorted")
        self.assertIn("JEE_MAIN", master["exams"])
        self.assertFalse(any(s["name"] == "Biology" for s in d["subjects"]))  # not a NEET institute
        for tid in (master["id"], unsorted["id"]):
            self.assertEqual(c.json("DELETE", f"/api/admin/topics/{tid}")[0], 403)
            self.assertEqual(c.json("PUT", f"/api/admin/topics/{tid}", {"name": "Renamed"})[0], 403)
        self.assertEqual(c.json("POST", "/api/admin/subjects", {"name": "Astrology"})[0], 400)
        status, res = c.json("POST", "/api/admin/topics", {"subject_id": phys["id"], "name": f"Olympiad set\n{master['name']}"})
        self.assertEqual((status, res["added"], res["skipped"]), (200, 1, [master["name"]]))
        status, d = c.json("GET", "/api/admin/overview")
        custom = next(t for s in d["subjects"] for t in s["topics"] if t["name"] == "Olympiad set")
        self.assertEqual(custom["kind"], "custom")
        self.assertEqual(c.json("PUT", f"/api/admin/topics/{custom['id']}", {"name": "Olympiad drills"})[0], 200)
        self.assertEqual(c.json("DELETE", f"/api/admin/topics/{custom['id']}")[0], 200)

    def test_owner_exam_change_reaches_the_institute(self):
        seed("alpha", "AAA", self.days(200))
        c = self.client()
        c.login("alpha", "admin")
        names = lambda: {s["name"] for s in c.json("GET", "/api/admin/overview")[1]["subjects"]}  # noqa: E731
        self.assertNotIn("Botany", names())
        self.set_licence("alpha", exams=["JEE_MAIN", "NEET"])
        self.assertIn("Botany", names())
        self.assertIn("Zoology", names())

    def test_teacher_sorting_routes_stay_in_the_institute(self):
        seed("alpha", "AAA", self.days(200))
        seed("beta", "BBB", self.days(200))
        a, b = self.client(), self.client()
        a.login("alpha", "teacher")
        b.login("beta", "teacher")
        ws_a = a.json("GET", "/api/workspaces")[1]["workspaces"][0]
        # the seeded subject "Physics AAA" is custom: its questions can be re-sorted, nothing else moves
        status, res = a.json("POST", f"/api/ws/{ws_a['id']}/sort", {"topic_id": ws_a["topics"][0]["id"], "ai": False})
        self.assertEqual(status, 200)
        self.assertEqual(res["moved"], 0)  # a custom subject has no master topics to match
        status, res = a.json("GET", f"/api/ws/{ws_a['id']}/topic-suggestions?ids=1,2,3")
        self.assertEqual(status, 200)
        # beta's teacher cannot touch alpha's workspace ids
        for method, path, body in (("POST", f"/api/ws/{ws_a['id']}/questions/topic", {"ids": [1], "topic_id": 1}),
                                   ("POST", f"/api/ws/{ws_a['id']}/sort", {}),
                                   ("GET", f"/api/ws/{ws_a['id']}/topic-suggestions?ids=1", None)):
            status, res = b.json(method, path, body)
            self.assertNotIn("AAA", str(res))
            ws_b = b.json("GET", "/api/workspaces")[1]["workspaces"][0]
            if ws_b["id"] != ws_a["id"]:
                self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main(verbosity=2)
