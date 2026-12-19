"""Dec 2026: NEET Biology is two subjects, Botany and Zoology, with a bank each; an old NEET Biology bank is split."""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import control  # noqa: E402
import db  # noqa: E402
import engine  # noqa: E402
import patterns  # noqa: E402
import syllabus  # noqa: E402


def key_of(name):
    return next(k for k, t in syllabus.load()["topics"].items() if t["subject"] == "biology" and t["name"] == name)


class MasterTests(unittest.TestCase):
    def test_every_neet_biology_topic_is_botany_or_zoology_with_its_key(self):
        m = syllabus.load()
        neet = {k for k, t in m["topics"].items() if t["subject"] == "biology" and "NEET" in t["exams"]}
        bot = {t["key"] for t in syllabus.topics_of("botany", m)}
        zoo = {t["key"] for t in syllabus.topics_of("zoology", m)}
        self.assertEqual(bot | zoo, neet)
        self.assertFalse(bot & zoo)
        self.assertIn(key_of("Photosynthesis"), bot)
        self.assertIn(key_of("Human reproduction"), zoo)
        self.assertTrue(all(t["exams"] == ["NEET"] for t in syllabus.topics_of("zoology", m)))
        # MHT CET keeps Biology, without NEET
        bio = syllabus.topics_of("biology", m)
        self.assertTrue(bio and all("NEET" not in t["exams"] for t in bio))
        self.assertIn(key_of("Human nutrition"), {t["key"] for t in bio})
        self.assertNotIn(key_of("Animal kingdom"), {t["key"] for t in bio})  # NEET only
        # topic tagging works inside each new subject
        self.assertEqual(syllabus.match("zoology", "The loop of Henle and the nephron reabsorb water")["key"],
                         key_of("Excretion and osmoregulation"))
        self.assertEqual(m["subjects"]["botany"]["name"], "Botany")

    def test_neet_format_is_45_botany_and_45_zoology(self):
        neet = patterns._spec_of(patterns.BUILTIN_BY_KEY["neet"])
        for s in ("physics", "chemistry", "botany", "zoology"):
            self.assertEqual(patterns.resolve(neet, s)[0]["count"], 45)
        cet = patterns._spec_of(patterns.BUILTIN_BY_KEY["mht_cet"])
        self.assertEqual(patterns.resolve(cet, "biology")[0]["count"], 100)


class SplitTests(unittest.TestCase):
    def old_institute(self, exams):
        """An institute as it was before the split: one Biology subject and a NEET Biology bank."""
        self.dir = tempfile.mkdtemp()
        os.environ["QRAFTED_FIGURES"] = os.path.join(self.dir, "figures")
        c = db.connect(os.path.join(self.dir, "i.db"))
        db.init_db(c)
        syllabus.sync_institute(c, ["JEE_MAIN"])
        m = syllabus.load()
        bio = c.execute("INSERT INTO subjects (name, master_key) VALUES ('Biology', 'biology')").lastrowid
        for k, t in m["topics"].items():
            if t["subject"] == "biology":
                c.execute("INSERT INTO topics (subject_id, name, kind, master_key, chapter, exams, active, pos) "
                          "VALUES (?, ?, 'master', ?, ?, ?, 1, ?)", (bio, t["name"], k, t["chapter"], ",".join(t["exams"]), t["pos"]))
        syllabus.unsorted_topic(c, bio)
        ws = c.execute("INSERT INTO workspaces (exam, subject_id) VALUES ('NEET', ?)", (bio,)).lastrowid
        if "MHT_CET" in exams:
            self.cet_ws = c.execute("INSERT INTO workspaces (exam, subject_id) VALUES ('MHT_CET', ?)", (bio,)).lastrowid
        t = lambda name: c.execute("SELECT id FROM topics WHERE subject_id = ? AND name = ?", (bio, name)).fetchone()["id"]  # noqa: E731
        u = db.create_user(c, "ravi", "Ravi", "pw-123456", "teacher")
        c.execute("INSERT INTO grants (user_id, workspace_id, perm) VALUES (?, ?, 'questions')", (u, ws))
        q = lambda topic, text, **kw: engine.add_question(c, ws, dict(  # noqa: E731
            {"topic_id": topic, "qtype": "mcq_single", "difficulty": 1, "text": text, "answer": "A",
             "opt_a": "a", "opt_b": "b", "opt_c": "c", "opt_d": "d"}, **kw))
        self.photo = q(t("Photosynthesis"), "Where does the Calvin cycle happen?")
        self.kidney = q(t("Excretion and osmoregulation"), "Which part of the nephron is impermeable to water?")
        fig = c.execute("INSERT INTO figures (workspace_id, ext) VALUES (?, 'png')", (ws,)).lastrowid
        os.makedirs(os.path.join(self.dir, "figures", str(ws)))
        open(os.path.join(self.dir, "figures", str(ws), f"{fig}.png"), "wb").write(b"png")
        c.execute("UPDATE questions SET figure_id = ? WHERE id = ?", (fig, self.kidney))
        self.fig = fig
        batch = c.execute("INSERT INTO batches (name, exam) VALUES ('NEET A', 'NEET')").lastrowid
        c.execute("INSERT INTO batch_exams (batch_id, exam) VALUES (?, 'NEET')", (batch,))
        tpl = c.execute("SELECT id FROM templates LIMIT 1").fetchone()
        tpl = tpl["id"] if tpl else c.execute("INSERT INTO templates (name, spec) VALUES ('x', '{}')").lastrowid
        soon = (control.today_ist().toordinal() + 5)
        from datetime import date
        exam = c.execute("INSERT INTO exams (name, exam_date, batch_id, template_id) VALUES ('Unit 4', ?, ?, ?)",
                         (date.fromordinal(soon).isoformat(), batch, tpl)).lastrowid
        c.execute("INSERT INTO exam_sections (exam_id, workspace_id, pos) VALUES (?, ?, 0)", (exam, ws))
        c.execute("INSERT INTO templates (name, spec) VALUES ('Our NEET test', ?)", (json.dumps(
            {"exams": ["NEET"], "exam": "NEET", "sections": [{"name": "A", "qtype": "mcq_single", "count": 45, "marks": 4}],
             "subjects": {"biology": {"sections": [{"count": 90}]}}}),))
        self.bio, self.ws, self.user, self.exam, self.batch = bio, ws, u, exam, batch
        return c

    def test_neet_biology_bank_becomes_botany_and_zoology(self):
        c = self.old_institute(["NEET"])
        syllabus.sync_institute(c, ["NEET"])
        sub = lambda ws: c.execute("SELECT s.master_key FROM workspaces w JOIN subjects s ON s.id = w.subject_id "  # noqa: E731
                                   "WHERE w.id = ?", (ws,)).fetchone()[0]
        self.assertEqual(sub(self.ws), "botany")  # the same bank, so papers, exams and people stay
        zoo = c.execute("SELECT w.id FROM workspaces w JOIN subjects s ON s.id = w.subject_id "
                        "WHERE w.exam = 'NEET' AND s.master_key = 'zoology'").fetchone()[0]
        banks = [r[0] for r in c.execute("SELECT s.master_key FROM workspaces w JOIN subjects s ON s.id = w.subject_id "
                                         "WHERE w.exam = 'NEET' ORDER BY s.master_key")]
        self.assertEqual(banks, ["botany", "chemistry", "physics", "zoology"])
        qrow = lambda q: c.execute("SELECT q.workspace_id, t.master_key, t.subject_id FROM questions q "  # noqa: E731
                                   "JOIN topics t ON t.id = q.topic_id WHERE q.id = ?", (q,)).fetchone()
        self.assertEqual(qrow(self.photo)["workspace_id"], self.ws)
        self.assertEqual(qrow(self.photo)["master_key"], key_of("Photosynthesis"))
        self.assertEqual(qrow(self.kidney)["workspace_id"], zoo)
        self.assertEqual(qrow(self.kidney)["master_key"], key_of("Excretion and osmoregulation"))
        # its picture moved with it
        self.assertEqual(c.execute("SELECT workspace_id FROM figures WHERE id = ?", (self.fig,)).fetchone()[0], zoo)
        self.assertTrue(os.path.exists(os.path.join(self.dir, "figures", str(zoo), f"{self.fig}.png")))
        # the same people, and the coming exam gets a Zoology section after Botany
        self.assertTrue(c.execute("SELECT 1 FROM grants WHERE user_id = ? AND workspace_id = ? AND perm = 'questions'",
                                  (self.user, zoo)).fetchone())
        self.assertEqual([r[0] for r in c.execute("SELECT workspace_id FROM exam_sections WHERE exam_id = ? ORDER BY pos",
                                                  (self.exam,))], [self.ws, zoo])
        # an own NEET format splits its Biology change in two
        spec = json.loads(c.execute("SELECT spec FROM templates WHERE name = 'Our NEET test'").fetchone()[0])
        self.assertEqual(spec["subjects"]["botany"]["sections"][0]["count"], 45)
        self.assertEqual(spec["subjects"]["zoology"]["sections"][0]["count"], 45)
        self.assertNotIn("biology", spec["subjects"])
        # no Biology left in a NEET-only institute, and running it again changes nothing
        self.assertFalse(c.execute("SELECT 1 FROM subjects WHERE master_key = 'biology'").fetchone())
        before = c.execute("SELECT COUNT(*) FROM workspaces").fetchone()[0]
        syllabus.sync_institute(c, ["NEET"])
        self.assertEqual(c.execute("SELECT COUNT(*) FROM workspaces").fetchone()[0], before)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM exam_sections WHERE exam_id = ?", (self.exam,)).fetchone()[0], 2)

    def test_mht_cet_keeps_its_biology_bank(self):
        c = self.old_institute(["NEET", "MHT_CET"])
        syllabus.sync_institute(c, ["NEET", "MHT_CET"])
        row = c.execute("SELECT s.master_key FROM workspaces w JOIN subjects s ON s.id = w.subject_id WHERE w.id = ?",
                        (self.cet_ws,)).fetchone()
        self.assertEqual(row[0], "biology")
        active = {r[0] for r in c.execute("SELECT name FROM topics WHERE subject_id = ? AND active = 1 AND kind = 'master'", (self.bio,))}
        self.assertIn("Human nutrition", active)  # CET only
        self.assertIn("Human reproduction", active)  # CET and NEET
        self.assertNotIn("Animal kingdom", active)  # NEET only: Zoology has it now


if __name__ == "__main__":
    unittest.main()
