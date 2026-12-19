"""Dec 2026: Subjects and topics. Question counts per topic in each exam's bank, chapters taught so far per batch
(Make a paper starts with them), and the institute's own topics renamed, moved and tied to exams."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import db  # noqa: E402
import server  # noqa: E402
from test_roles import Ctx, make_institute  # noqa: E402


class TopicScreenTests(unittest.TestCase):
    def setUp(self):
        self.w = make_institute(n=4)
        c = self.c = self.w["conn"]
        k, o = self.w["topics"]
        c.execute("UPDATE topics SET chapter = 'Motion' WHERE id = ?", (k,))
        c.execute("UPDATE topics SET chapter = 'Light' WHERE id = ?", (o,))
        self.head = {"id": self.w["admin"], "role": "admin", "name": "Admin"}
        self.jee = dict(c.execute("SELECT * FROM users WHERE id = ?", (db.create_user(c, "jee", "Jee Admin", "pw-123456", "teacher"),)).fetchone())
        self.neet = dict(c.execute("SELECT * FROM users WHERE id = ?", (db.create_user(c, "neet", "Neet Admin", "pw-123456", "teacher"),)).fetchone())
        c.execute("INSERT INTO exam_admins (user_id, exam) VALUES (?, 'JEE_MAIN')", (self.jee["id"],))
        c.execute("INSERT INTO exam_admins (user_id, exam) VALUES (?, 'NEET')", (self.neet["id"],))

    def test_counts_per_topic_and_exam(self):
        k, o = self.w["topics"]
        self.c.execute("UPDATE questions SET review = 'pending' WHERE id = (SELECT MIN(id) FROM questions WHERE topic_id = ?)", (o,))
        d = server.admin_syllabus(Ctx(self.c, self.head))
        self.assertEqual(set(d["exams"]), {"JEE_MAIN", "NEET"})
        phys = next(s for s in d["subjects"] if s["id"] == self.w["subject"])
        by = {t["id"]: t for t in phys["topics"]}
        self.assertEqual(by[k]["questions"]["JEE_MAIN"], [4, 0])
        self.assertEqual(by[o]["questions"]["JEE_MAIN"], [3, 1])
        self.assertEqual(by[k]["questions"]["NEET"], [0, 0])
        self.assertEqual(phys["banks"], {"JEE_MAIN": self.w["bank"]})
        # the NEET admin sees only NEET, and no JEE batches
        n = server.admin_syllabus(Ctx(self.c, self.neet))
        self.assertEqual(n["exams"], ["NEET"])
        self.assertEqual(n["batches"], [])

    def test_taught_chapters_per_batch_and_make_a_paper_gets_them(self):
        a, b, s = self.w["a"], self.w["b"], self.w["subject"]
        r = server.admin_set_taught(Ctx(self.c, self.jee, {"subject_id": s, "chapter": "Motion"}), str(a))
        self.assertEqual(r["taught"], ["Motion"])
        server.admin_set_taught(Ctx(self.c, self.jee, {"subject_id": s, "chapters": ["Motion", "Light"]}), str(b))
        with self.assertRaises(server.ApiError):  # not a chapter of the subject
            server.admin_set_taught(Ctx(self.c, self.jee, {"subject_id": s, "chapter": "Biology"}), str(a))
        with self.assertRaises(server.ApiError):  # another exam's admin can't tick JEE batches
            server.admin_set_taught(Ctx(self.c, self.neet, {"subject_id": s, "chapter": "Light"}), str(a))
        d = server.admin_syllabus(Ctx(self.c, self.jee))
        self.assertEqual(d["taught"][str(a)][s], ["Motion"])
        self.assertIn(a, d["can_mark"])
        pc = server.ws_paper_counts(Ctx(self.c, self.head), str(self.w["bank"]))
        self.assertEqual(pc["taught"], {str(a): ["Motion"], str(b): ["Motion", "Light"]})
        server.admin_set_taught(Ctx(self.c, self.jee, {"subject_id": s, "chapter": "Motion", "done": False}), str(a))
        self.assertNotIn(str(a), server.ws_paper_counts(Ctx(self.c, self.head), str(self.w["bank"]))["taught"])

    def test_own_topics_tied_to_an_exam_renamed_and_moved(self):
        s = self.w["subject"]
        r = server.admin_add_topics(Ctx(self.c, self.jee, {"subject_id": s, "name": "Graphs\nVernier", "chapter": "Motion", "exams": ["JEE_MAIN"]}))
        self.assertEqual(r["added"], 2)
        with self.assertRaises(server.ApiError):  # the JEE admin can't tie a topic to NEET
            server.admin_add_topics(Ctx(self.c, self.jee, {"subject_id": s, "name": "X", "exams": ["NEET"]}))
        tid = self.c.execute("SELECT id FROM topics WHERE name = 'Vernier'").fetchone()[0]
        server.admin_rename_topic(Ctx(self.c, self.jee, {"name": "Vernier caliper", "chapter": "Light"}), str(tid))
        row = self.c.execute("SELECT name, chapter, exams FROM topics WHERE id = ?", (tid,)).fetchone()
        self.assertEqual(tuple(row), ("Vernier caliper", "Light", "JEE_MAIN"))  # exams kept when not sent
        server.admin_rename_topic(Ctx(self.c, self.head, {"name": "Vernier caliper", "chapter": "Light", "exams": ["NEET"]}), str(tid))
        # a topic tied to NEET is not offered in the JEE Main bank
        ws = server.topic_list(self.c, s, self.w["bank"], "JEE_MAIN")
        self.assertFalse(next(t for t in ws if t["id"] == tid)["active"] if any(t["id"] == tid for t in ws) else False)
        self.assertTrue(next(t for t in ws if t["name"] == "Graphs")["active"])
        # taught chapters accept an own topic's chapter
        server.admin_set_taught(Ctx(self.c, self.jee, {"subject_id": s, "chapter": "Light"}), str(self.w["a"]))


if __name__ == "__main__":
    unittest.main()
