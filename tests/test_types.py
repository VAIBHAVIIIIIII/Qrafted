import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import db  # noqa: E402
import engine  # noqa: E402
from test_engine import make_world  # noqa: E402


def matrix(topic, text="Match the entries of Column I with Column II.", left=None, right=None, answer="A-P,Q;B-R;C-S;D-T"):
    return {"topic_id": topic, "qtype": "matrix", "difficulty": "hard", "text": text,
            "left": left or ["Alpha", "Beta", "Gamma", "Delta"], "right": right or ["One", "Two", "Three", "Four", "Five"],
            "answer": answer}


def sub(text, qtype="mcq_single", level="medium", answer="B"):
    d = {"qtype": qtype, "difficulty": level, "text": text, "answer": answer}
    if qtype != "numerical":
        d.update(opt_a="1", opt_b="2", opt_c="3", opt_d="4")
    else:
        d["answer"] = "7"
    return d


def paragraph(topic, tag, n=3, level="medium"):
    return {"topic_id": topic, "text": f"Read the passage {tag}. A body moves along a line.",
            "questions": [sub(f"Find the value asked in part {i + 1}", level=level) for i in range(n)]}  # same stems on purpose


def spec_with(conn, name, sections, mix=None):
    spec = {"difficulty_mix": mix or {"1": 0.3, "2": 0.5, "3": 0.2}, "sections": sections}
    return conn.execute("INSERT INTO templates (name, spec) VALUES (?, ?)", (name, json.dumps(spec))).lastrowid


def ids(conn, paper):
    return [r["question_id"] for r in conn.execute("SELECT question_id FROM paper_items WHERE paper_id=? ORDER BY section_idx, pos", (paper,))]


class MatrixTests(unittest.TestCase):
    def test_answer_is_checked_and_normalised(self):
        conn, ws, topics, _ = make_world(n_per_topic=1)
        qid = engine.add_question(conn, ws, matrix(topics[0], answer="a -> q,p ; B: R ; C = S ; D T"))
        row = conn.execute("SELECT answer, extra, qtype FROM questions WHERE id = ?", (qid,)).fetchone()
        self.assertEqual((row["answer"], row["qtype"]), ("A-P,Q;B-R;C-S;D-T", "matrix"))
        self.assertEqual(engine.matrix_parts(row["extra"])[1][0], "One")
        for bad, why in (("A-P;B-R;C-S", "Missing"), ("A-P;B-R;C-S;D-Z", "Column II"), ("A-P;B-R;C-S;D-T;E-P", "Column I"),
                         ("A-P;A-Q;B-R;C-S;D-T", "twice"), ("A-P;B-R;C-S;D", "Could not read")):
            with self.assertRaises(engine.EngineError, msg=bad) as cm:
                engine.add_question(conn, ws, matrix(topics[0], text="Another stem " + bad, answer=bad))
            self.assertIn(why, str(cm.exception))
        with self.assertRaises(engine.EngineError):
            engine.add_question(conn, ws, matrix(topics[0], text="Too short", left=["only one"], answer="A-P"))

    def test_same_stem_different_columns_is_not_a_duplicate(self):
        conn, ws, topics, _ = make_world(n_per_topic=1)
        engine.add_question(conn, ws, matrix(topics[0]))
        engine.add_question(conn, ws, matrix(topics[0], left=["W", "X", "Y", "Z"]))
        with self.assertRaises(engine.EngineError):
            engine.add_question(conn, ws, matrix(topics[0]))

    def test_matrix_section_in_a_paper_and_csv(self):
        conn, ws, topics, _ = make_world(n_per_topic=1)
        for i in range(6):
            engine.add_question(conn, ws, matrix(topics[i % 3], left=[f"L{i}a", f"L{i}b"], answer="A-P;B-Q"))
        res = engine.import_csv(conn, ws, "topic,type,difficulty,question,answer,left,right\n"
                                "Kinematics,matrix,hard,Match them,A-Q;B-P,Slope|Area,Velocity|Displacement\n")
        self.assertEqual((res["added"], res["errors"]), (1, []))
        tpl = spec_with(conn, "Adv matrix", [{"name": "Section 3", "qtype": "matrix", "count": 4, "marks": 3, "negative": 0, "partial": True}])
        p = engine.generate_paper(conn, ws, tpl, topics, {}, "M", seed=2)
        items = engine.paper_detail(conn, p)["sections"][0]["items"]
        self.assertEqual(len(items), 4)
        self.assertTrue(all(i["qtype"] == "matrix" and len(i["left"]) >= 2 and len(i["right"]) >= 2 for i in items))


class ParagraphTests(unittest.TestCase):
    def world(self, per_topic=3):
        conn, ws, topics, jee = make_world(n_per_topic=6)
        self.tpl = spec_with(conn, "Adv paragraphs", [
            {"name": "Section 2", "qtype": "comprehension", "count": 2, "marks": 3, "negative": 1, "partial": False}])
        self.pids = {t: [engine.create_passage(conn, ws, paragraph(t, f"{t}-{k}")) for k in range(per_topic)] for t in topics}
        return conn, ws, topics, jee

    def test_create_rejects_bad_input_atomically(self):
        conn, ws, topics, _ = make_world(n_per_topic=1)
        bad = paragraph(topics[0], "bad")
        bad["questions"][2]["answer"] = "AB"  # third question: two answers for a single-correct question
        before = conn.execute("SELECT COUNT(*) FROM passages").fetchone()[0], conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0]
        with self.assertRaises(engine.EngineError) as cm:
            engine.create_passage(conn, ws, bad)
        self.assertIn("Question 3", str(cm.exception))
        self.assertEqual(before, (conn.execute("SELECT COUNT(*) FROM passages").fetchone()[0], conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0]))
        for broken in (dict(paragraph(topics[0], "x"), text=" "), dict(paragraph(topics[0], "y"), questions=[]),
                       dict(paragraph(topics[0], "z"), questions=[dict(sub("m"), qtype="matrix")])):
            with self.assertRaises(engine.EngineError):
                engine.create_passage(conn, ws, broken)

    def test_same_part_text_in_different_paragraphs_is_allowed(self):
        conn, ws, topics, _ = self.world(per_topic=2)  # every paragraph has the same three stems
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM passages").fetchone()[0], 6)
        with self.assertRaises(engine.EngineError):  # but the very same paragraph twice is a duplicate
            engine.create_passage(conn, ws, paragraph(topics[0], f"{topics[0]}-0"))

    def test_paper_gets_whole_paragraphs_and_single_sections_ignore_them(self):
        conn, ws, topics, jee = self.world()
        p = engine.generate_paper(conn, ws, self.tpl, topics, {}, "P", seed=4)
        sec = engine.paper_detail(conn, p)["sections"][0]
        self.assertEqual(len(sec["items"]), 6)  # 2 paragraphs x 3 questions
        self.assertEqual(len(sec["passages"]), 2)
        runs = [i["passage_id"] for i in sec["items"]]
        self.assertEqual(runs[0:3], [runs[0]] * 3)  # a paragraph's questions sit together
        self.assertEqual(runs[3:6], [runs[3]] * 3)
        self.assertNotEqual(runs[0], runs[3])
        q = engine.generate_paper(conn, ws, jee, topics, {}, "Single MCQs", seed=4)  # JEE Main: MCQ + numerical sections
        self.assertTrue(all(i["passage_id"] is None for s in engine.paper_detail(conn, q)["sections"] for i in s["items"]))

    def test_draft_uses_nothing_and_finalize_uses_the_whole_paragraph(self):
        conn, ws, topics, _ = self.world()
        p = engine.generate_paper(conn, ws, self.tpl, topics, {}, "P", seed=5)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM (SELECT q.id, q.topic_id, q.qtype, q.passage_id, COALESCE(u.status, 'fresh') AS status FROM questions q LEFT JOIN question_usage u ON u.question_id = q.id) AS qs WHERE status != 'fresh'").fetchone()[0], 0)
        engine.finalize_paper(conn, p)
        used = {r[0]: r[1] for r in conn.execute("SELECT passage_id, COUNT(*) FROM (SELECT q.id, q.topic_id, q.qtype, q.passage_id, COALESCE(u.status, 'fresh') AS status FROM questions q LEFT JOIN question_usage u ON u.question_id = q.id) AS qs WHERE status='used' AND passage_id IS NOT NULL GROUP BY passage_id")}
        self.assertEqual(len(used), 2)
        self.assertTrue(all(n == 3 for n in used.values()))
        stats = {t["topic_id"]: t["types"].get("comprehension") for t in engine.bank_stats(conn, ws)}
        self.assertEqual(sum(s["used"] for s in stats.values() if s), 2)
        self.assertEqual(sum(s["fresh"] for s in stats.values() if s), 7)

    def test_no_repeat_for_paragraphs_and_the_cycle_is_separate(self):
        conn, ws, topics, _ = self.world(per_topic=3)  # three paragraphs in the topic
        t = [topics[0]]
        tpl = spec_with(conn, "Two paragraphs", [{"name": "S", "qtype": "comprehension", "count": 2, "marks": 3, "negative": 0, "partial": False}])
        singles = lambda: conn.execute("SELECT status, COUNT(*) FROM (SELECT q.id, q.topic_id, q.qtype, q.passage_id, COALESCE(u.status, 'fresh') AS status FROM questions q LEFT JOIN question_usage u ON u.question_id = q.id) AS qs WHERE passage_id IS NULL GROUP BY status").fetchall()
        before = singles()
        first = engine.generate_paper(conn, ws, tpl, t, {}, "A", seed=1)
        first_pids = {i["passage_id"] for i in engine.paper_detail(conn, first)["sections"][0]["items"]}
        engine.finalize_paper(conn, first)  # two of the three paragraphs are used
        second = engine.generate_paper(conn, ws, tpl, t, {}, "B", seed=2)
        items = engine.paper_detail(conn, second)["sections"][0]["items"]
        self.assertEqual({i["part"] for i in items}, {"cur", "next"})  # the one fresh paragraph, then the round restarts
        self.assertEqual(len({i["passage_id"] for i in items} & first_pids), 1)  # exactly one repeat, and only because it had to be
        engine.finalize_paper(conn, second)
        self.assertEqual(before, singles())  # single questions were not touched by the paragraph cycle
        used = {r[0] for r in conn.execute("SELECT passage_id FROM (SELECT q.id, q.topic_id, q.qtype, q.passage_id, COALESCE(u.status, 'fresh') AS status FROM questions q LEFT JOIN question_usage u ON u.question_id = q.id) AS qs WHERE status='used' AND passage_id IS NOT NULL")}
        self.assertEqual(used, {i["passage_id"] for i in items})  # after the restart only this paper's paragraphs are used

    def test_replace_swaps_the_whole_paragraph(self):
        conn, ws, topics, _ = self.world()
        p = engine.generate_paper(conn, ws, self.tpl, topics, {}, "P", seed=6)
        before = engine.paper_detail(conn, p)["sections"][0]
        old_pid = before["items"][0]["passage_id"]
        keep_pid = before["items"][3]["passage_id"]
        res = engine.replace_item(conn, p, before["items"][1]["item_id"])  # any question of the paragraph
        after = engine.paper_detail(conn, p)["sections"][0]
        pids = [i["passage_id"] for i in after["items"]]
        self.assertEqual(len(pids), 6)
        self.assertNotIn(old_pid, pids)
        self.assertIn(keep_pid, pids)
        self.assertEqual(len(set(pids)), 2)
        self.assertEqual(sorted(r[0] for r in conn.execute("SELECT pos FROM paper_items WHERE paper_id=?", (p,))), list(range(6)))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM (SELECT q.id, q.topic_id, q.qtype, q.passage_id, COALESCE(u.status, 'fresh') AS status FROM questions q LEFT JOIN question_usage u ON u.question_id = q.id) AS qs WHERE passage_id=? AND status='set_aside'", (old_pid,)).fetchone()[0], 3)
        self.assertIsNotNone(res["new_question_id"])
        # the rejected paragraph never comes back into this paper
        for _ in range(3):
            try:
                engine.replace_item(conn, p, engine.paper_detail(conn, p)["sections"][0]["items"][0]["item_id"])
            except engine.EngineError:
                break
            self.assertNotIn(old_pid, [i["passage_id"] for i in engine.paper_detail(conn, p)["sections"][0]["items"]])

    def test_set_aside_paragraph_returns_after_three_papers_without_replacement(self):
        conn, ws, topics, _ = self.world(per_topic=4)
        one = spec_with(conn, "Two paragraphs", [{"name": "S", "qtype": "comprehension", "count": 2, "marks": 3, "negative": 0, "partial": False}])
        p1 = engine.generate_paper(conn, ws, one, [topics[0]], {}, "P1", seed=9)
        sec = engine.paper_detail(conn, p1)["sections"][0]
        gone = sec["items"][0]["passage_id"]
        engine.replace_item(conn, p1, sec["items"][0]["item_id"])
        engine.finalize_paper(conn, p1)
        states = lambda: {r[0] for r in conn.execute("SELECT status FROM (SELECT q.id, q.topic_id, q.qtype, q.passage_id, COALESCE(u.status, 'fresh') AS status FROM questions q LEFT JOIN question_usage u ON u.question_id = q.id) AS qs WHERE passage_id = ?", (gone,))}
        self.assertEqual(states(), {"set_aside"})
        for n in range(3):
            p = engine.generate_paper(conn, ws, one, [topics[0]], {}, f"P{n + 2}", seed=20 + n)
            self.assertNotIn(gone, [i["passage_id"] for i in engine.paper_detail(conn, p)["sections"][0]["items"]])
            engine.finalize_paper(conn, p)
        self.assertEqual(states(), {"fresh"})

    def test_edit_delete_and_guards(self):
        conn, ws, topics, _ = self.world(per_topic=1)
        pid = self.pids[topics[0]][0]
        engine.update_passage(conn, ws, pid, {"topic_id": topics[1], "text": "A new text for the passage.", "figure_id": None})
        self.assertEqual({r[0] for r in conn.execute("SELECT topic_id FROM questions WHERE passage_id=?", (pid,))}, {topics[1]})
        qid = conn.execute("SELECT id FROM questions WHERE passage_id=? ORDER BY passage_pos", (pid,)).fetchone()[0]
        engine.update_question(conn, ws, qid, dict(sub("Edited part one"), topic_id=topics[2]))  # topic stays with the paragraph
        self.assertEqual(conn.execute("SELECT topic_id, text FROM questions WHERE id=?", (qid,)).fetchone()[:], (topics[1], "Edited part one"))
        with self.assertRaises(engine.EngineError):
            engine.update_question(conn, ws, qid, matrix(topics[1]))  # a paragraph question cannot become a matrix
        p = engine.generate_paper(conn, ws, self.tpl, topics, {}, "P", seed=1)
        in_paper = engine.paper_detail(conn, p)["sections"][0]["items"][0]["passage_id"]
        with self.assertRaises(engine.EngineError):
            engine.delete_passage(conn, ws, in_paper)
        free = [x for x in self.pids[topics[0]] + self.pids[topics[1]] + self.pids[topics[2]] if x != in_paper and x not in {i["passage_id"] for i in engine.paper_detail(conn, p)["sections"][0]["items"]}][0]
        engine.delete_passage(conn, ws, free)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM questions WHERE passage_id=?", (free,)).fetchone()[0], 0)
        lone = engine.create_passage(conn, ws, paragraph(topics[0], "lone", n=1))
        only = conn.execute("SELECT id FROM questions WHERE passage_id=?", (lone,)).fetchone()[0]
        engine.delete_question(conn, ws, only)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM passages WHERE id=?", (lone,)).fetchone()[0], 0)


class MigrationTests(unittest.TestCase):
    def test_old_database_gains_matrix_support_without_losing_data(self):
        path = os.path.join(tempfile.mkdtemp(), "old.db")
        conn = db.connect(path)
        old = db.SCHEMA.replace("    qtype TEXT NOT NULL,", "    qtype TEXT NOT NULL CHECK (qtype IN ('mcq_single', 'mcq_multi', 'numerical')),")
        for col in ("    extra TEXT NOT NULL DEFAULT '',\n", "    passage_id INTEGER REFERENCES passages(id),\n", "    passage_pos INTEGER NOT NULL DEFAULT 0,\n"):
            old = old.replace(col, "")
        conn.executescript(old)
        conn.execute("INSERT INTO users (username, name, role, pw_salt, pw_hash) VALUES ('t','T','teacher','s','h')")
        conn.execute("INSERT INTO subjects (name) VALUES ('Physics')")
        conn.execute("INSERT INTO batches (name) VALUES ('A')")
        conn.execute("INSERT INTO topics (subject_id, name) VALUES (1, 'Kinematics')")
        conn.execute("INSERT INTO workspaces (teacher_id, subject_id, batch_id) VALUES (1,1,1)")
        conn.execute("INSERT INTO questions (workspace_id, topic_id, qtype, difficulty, text, text_key, opt_a, opt_b, opt_c, opt_d, answer) "
                     "VALUES (1,1,'mcq_single',1,'Old question','old question','a','b','c','d','A')")
        conn.commit()
        self.assertIn("CHECK (qtype IN", conn.execute("SELECT sql FROM sqlite_master WHERE name='questions'").fetchone()[0])
        db.init_db(conn)
        self.assertNotIn("CHECK (qtype IN", conn.execute("SELECT sql FROM sqlite_master WHERE name='questions'").fetchone()[0])
        self.assertEqual(conn.execute("SELECT text FROM questions").fetchone()[0], "Old question")
        qid = engine.add_question(conn, 1, matrix(1))
        self.assertEqual(conn.execute("SELECT qtype FROM questions WHERE id=?", (qid,)).fetchone()[0], "matrix")
        self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        db.init_db(conn)  # running it again changes nothing
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0], 2)


class ReviewTests(unittest.TestCase):
    def test_matrix_and_paragraph_rows_flow_through_review(self):
        import imports
        os.environ.setdefault("QRAFTED_UPLOADS", tempfile.mkdtemp())
        conn, ws, topics, _ = make_world(n_per_topic=1)
        passage = "A projectile is fired at 45 degrees from the ground. Neglect air resistance."
        rows = [
            {"text": "Match the quantities in Column I with their values in Column II.", "qtype": "matrix",
             "left": ["Range", "Time of flight", "Max height"], "right": ["u^2/g", "u^2/4g", "u/g * sqrt(2)"], "options": [],
             "answer": "A-P;B-R;C-Q", "topic": "Kinematics", "difficulty": "hard", "passage": "", "passage_key": ""},
            {"text": "The range is", "qtype": "mcq_single", "options": ["1", "2", "3", "4"], "answer": "B", "topic": "Kinematics",
             "difficulty": "medium", "passage": passage, "passage_key": "P1", "left": [], "right": []},
            {"text": "The maximum height, in units of u^2/g, times 4, is", "qtype": "numerical", "options": [], "answer": "1", "topic": "Kinematics",
             "difficulty": "hard", "passage": passage, "passage_key": "P1", "left": [], "right": []},
        ]
        real = imports.ai.extract_questions
        imports.ai.extract_questions = lambda subject, topics_, mime, data, **kw: rows
        try:
            b = imports.new_batch(conn, ws, "photos", "adv", "pyq", "JEE Advanced 2016")
            imports.add_image(conn, b, b"\x89PNG\r\n\x1a\n" + b"\0" * 32)
            imports.extract_chunk(conn, b, 0)
        finally:
            imports.ai.extract_questions = real
        items = imports.batch_detail(conn, b)["items"]
        self.assertEqual([i["qtype"] for i in items], ["matrix", "mcq_single", "numerical"])
        self.assertEqual(items[0]["left"], ["Range", "Time of flight", "Max height"])
        self.assertEqual(items[0]["answer"], "A-P;B-R;C-Q")
        self.assertEqual(items[1]["passage_key"], items[2]["passage_key"])
        self.assertTrue(items[1]["passage_key"].startswith("0:"))
        for it in items:
            it["difficulty_ai"] = True
        group = {"topic_id": items[1]["topic_id"], "text": items[1]["passage"], "figure_id": None, "items": items[1:]}
        res = imports.save_items(conn, b, [items[0]], [group])
        self.assertEqual([r["ok"] for r in res], [True, True, True])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM passages").fetchone()[0], 1)
        self.assertEqual([r[0] for r in conn.execute("SELECT qtype FROM questions WHERE passage_id IS NOT NULL ORDER BY passage_pos")], ["mcq_single", "numerical"])
        m = conn.execute("SELECT source, source_ref, answer FROM questions WHERE qtype = 'matrix'").fetchone()
        self.assertEqual((m[0], m[1], m[2]), ("pyq", "JEE Advanced 2016", "A-P;B-R;C-Q"))
        # a paragraph with a bad member saves nothing of it, and the others are untouched
        bad = dict(group, items=[dict(items[1], id=items[1]["id"]), dict(items[2], answer="not a number")])
        again = imports.save_items(conn, b, [], [bad])
        self.assertTrue(all(not r["ok"] for r in again))


class StatsTests(unittest.TestCase):
    def test_counts_add_up_across_difficulty_levels(self):
        conn, ws, topics, _ = make_world(n_per_topic=1)
        for level, n in ((1, 2), (2, 3), (3, 1)):
            for i in range(n):
                engine.add_question(conn, ws, {"topic_id": topics[0], "qtype": "numerical", "difficulty": level,
                                               "text": f"Stats question {level}-{i}", "answer": "1"})
        ty = [t for t in engine.bank_stats(conn, ws) if t["topic_id"] == topics[0]][0]["types"]["numerical"]
        real = conn.execute("SELECT COUNT(*) FROM questions WHERE topic_id = ? AND qtype = 'numerical'", (topics[0],)).fetchone()[0]
        self.assertEqual(ty["fresh"], real)
        self.assertEqual(sum(ty["levels"].values()), ty["fresh"])


class RestoreTests(unittest.TestCase):
    def test_json_backup_restores_matrix_and_paragraphs(self):
        sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
        import backup_export
        conn, ws, topics, _ = make_world(n_per_topic=2)
        engine.add_question(conn, ws, matrix(topics[0]))
        pid = engine.create_passage(conn, ws, paragraph(topics[1], "restore-me", n=2, level="hard"))
        out = tempfile.mkdtemp()
        files = backup_export.export_all(conn, out)
        data = json.load(open(os.path.join(out, "questions.json"), encoding="utf-8"))
        entry = data[0]
        self.assertEqual(len(entry["paragraphs"]), 1)
        self.assertEqual(len(entry["paragraphs"][0]["questions"]), 2)
        self.assertTrue(any(q["type"] == "matrix" and q["left"] for q in entry["questions"]))
        csv_text = open([f for f in files if f.endswith(".csv")][0], encoding="utf-8").read()
        self.assertIn("Alpha|Beta|Gamma|Delta", csv_text)
        # restore into a second batch's workspace of the same subject
        batch2 = conn.execute("INSERT INTO batches (name) VALUES ('Restored')").lastrowid
        row = conn.execute("SELECT teacher_id, subject_id FROM workspaces WHERE id = ?", (ws,)).fetchone()
        ws2 = conn.execute("INSERT INTO workspaces (teacher_id, subject_id, batch_id) VALUES (?,?,?)", (row[0], row[1], batch2)).lastrowid
        res = engine.restore_workspace(conn, ws2, entry, os.path.join(out, "figures"))
        self.assertEqual((res["paragraphs"], res["errors"]), (1, []))
        self.assertEqual(res["added"], len(entry["questions"]))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM questions WHERE workspace_id=?", (ws2,)).fetchone()[0],
                         conn.execute("SELECT COUNT(*) FROM questions WHERE workspace_id=?", (ws,)).fetchone()[0])
        self.assertEqual(conn.execute("SELECT answer FROM questions WHERE workspace_id=? AND qtype='matrix'", (ws2,)).fetchone()[0], "A-P,Q;B-R;C-S;D-T")
        again = engine.restore_workspace(conn, ws2, entry, os.path.join(out, "figures"))  # restoring twice changes nothing
        self.assertEqual((again["added"], again["paragraphs"]), (0, 0))


if __name__ == "__main__":
    unittest.main(verbosity=2)
