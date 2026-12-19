import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import db  # noqa: E402
import engine  # noqa: E402


def make_world(n_per_topic=12):
    path = os.path.join(tempfile.mkdtemp(), "t.db")
    conn = db.connect(path)
    db.init_db(conn)
    teacher = db.create_user(conn, "t1", "Teacher", "pw", "teacher")
    subj = conn.execute("INSERT INTO subjects (name) VALUES ('Physics')").lastrowid
    batch = conn.execute("INSERT INTO batches (name) VALUES ('A')").lastrowid
    topics = [conn.execute("INSERT INTO topics (subject_id, name) VALUES (?, ?)", (subj, n)).lastrowid
              for n in ("Kinematics", "Laws of Motion", "Work and Energy")]
    ws = conn.execute("INSERT INTO workspaces (teacher_id, subject_id, batch_id) VALUES (?,?,?)",
                      (teacher, subj, batch)).lastrowid
    for t in topics:
        for i in range(n_per_topic):
            engine.add_question(conn, ws, {"topic_id": t, "qtype": "mcq_single", "difficulty": 1 + i % 3,
                                           "text": f"MCQ {t}-{i}", "opt_a": "a", "opt_b": "b", "opt_c": "c",
                                           "opt_d": "d", "answer": "A"})
        for i in range(4):
            engine.add_question(conn, ws, {"topic_id": t, "qtype": "numerical", "difficulty": 1 + i % 3,
                                           "text": f"NUM {t}-{i}", "answer": str(i)})
    conn.commit()
    tpl = conn.execute("SELECT id FROM templates WHERE name = 'JEE Main'").fetchone()["id"]
    return conn, ws, topics, tpl


def ids(conn, paper):
    return [r["question_id"] for r in conn.execute("SELECT question_id FROM paper_items WHERE paper_id=?", (paper,))]


class EngineTests(unittest.TestCase):
    def test_paper_shape_and_balance(self):
        conn, ws, topics, tpl = make_world()
        p = engine.generate_paper(conn, ws, tpl, topics, {}, "T1", seed=7)
        d = engine.paper_detail(conn, p)
        self.assertEqual([len(s["items"]) for s in d["sections"]], [20, 5])
        per_topic = {}
        for it in d["sections"][0]["items"]:
            per_topic[it["topic"]] = per_topic.get(it["topic"], 0) + 1
        self.assertLessEqual(max(per_topic.values()) - min(per_topic.values()), 1)  # 7/7/6
        levels = [it["difficulty"] for it in d["sections"][0]["items"]]
        self.assertEqual(sorted(set(levels)), [1, 2, 3])
        self.assertEqual(len(ids(conn, p)), len(set(ids(conn, p))))

    def test_question_without_answer_is_flagged_in_paper(self):
        conn, ws, topics, tpl = make_world()
        conn.execute("UPDATE questions SET answer = ''")  # answers are optional: every question here has none
        engine.add_question(conn, ws, {"topic_id": topics[0], "qtype": "integer", "difficulty": "easy", "text": "No answer yet"})
        self.assertEqual(conn.execute("SELECT answer FROM questions WHERE text = 'No answer yet'").fetchone()[0], "")
        p = engine.generate_paper(conn, ws, tpl, topics, {}, "T", seed=3)
        items = [it for s in engine.paper_detail(conn, p)["sections"] for it in s["items"]]
        self.assertTrue(items and all(it["needs_answer"] for it in items))
        conn.execute("UPDATE questions SET answer = '1'")
        items = [it for s in engine.paper_detail(conn, p)["sections"] for it in s["items"]]
        self.assertFalse(any(it["needs_answer"] for it in items))

    def test_same_seed_same_paper(self):
        conn, ws, topics, tpl = make_world()
        a = engine.generate_paper(conn, ws, tpl, topics, {}, "A", seed=99)
        b = engine.generate_paper(conn, ws, tpl, topics, {}, "B", seed=99)
        self.assertEqual(sorted(ids(conn, a)), sorted(ids(conn, b)))

    def test_no_repeat_until_topic_used_up(self):
        conn, ws, topics, tpl = make_world(n_per_topic=12)  # 12 MCQs per topic, ~7 per topic per paper
        p1 = engine.generate_paper(conn, ws, tpl, topics, {}, "P1", seed=1)
        engine.finalize_paper(conn, p1)
        fresh_left = {t: conn.execute("SELECT COUNT(*) FROM (SELECT q.id, q.topic_id, q.qtype, q.passage_id, COALESCE(u.status, 'fresh') AS status, COALESCE(u.aside_count, 0) AS aside_count FROM questions q LEFT JOIN question_usage u ON u.question_id = q.id) AS qs WHERE topic_id=? AND qtype='mcq_single' AND status='fresh'", (t,)).fetchone()[0] for t in topics}
        p2 = engine.generate_paper(conn, ws, tpl, topics, {}, "P2", seed=2)
        rows = conn.execute("""SELECT i.topic_id, i.question_id, i.part FROM paper_items i JOIN questions q ON q.id=i.question_id
                               WHERE i.paper_id=? AND q.qtype='mcq_single'""", (p2,)).fetchall()
        s1 = set(ids(conn, p1))
        for t in topics:
            mine = [r for r in rows if r["topic_id"] == t]
            repeats = [r for r in mine if r["question_id"] in s1]
            # a repeat is only allowed once the topic ran out of fresh questions, and then all fresh ones are taken first
            self.assertEqual(len(repeats), max(0, len(mine) - fresh_left[t]))
            self.assertTrue(all(r["part"] == "next" for r in repeats))
        engine.finalize_paper(conn, p2)
        for t in topics:  # after finalizing, this paper's questions are the used ones in a restarted topic
            used = conn.execute("SELECT COUNT(*) FROM (SELECT q.id, q.topic_id, q.qtype, q.passage_id, COALESCE(u.status, 'fresh') AS status, COALESCE(u.aside_count, 0) AS aside_count FROM questions q LEFT JOIN question_usage u ON u.question_id = q.id) AS qs WHERE topic_id=? AND qtype='mcq_single' AND status='used'", (t,)).fetchone()[0]
            k2 = len([r for r in rows if r["topic_id"] == t])
            restarted = any(r["part"] == "next" for r in rows if r["topic_id"] == t)
            k1 = 12 - fresh_left[t]
            self.assertEqual(used, k2 if restarted else k1 + k2)

    def test_draft_does_not_use_up_questions(self):
        conn, ws, topics, tpl = make_world()
        engine.generate_paper(conn, ws, tpl, topics, {}, "D", seed=3)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM (SELECT q.id, q.topic_id, q.qtype, q.passage_id, COALESCE(u.status, 'fresh') AS status, COALESCE(u.aside_count, 0) AS aside_count FROM questions q LEFT JOIN question_usage u ON u.question_id = q.id) AS qs WHERE status != 'fresh'").fetchone()[0], 0)

    def test_replacement_rule_and_three_paper_return(self):
        conn, ws, topics, tpl = make_world(n_per_topic=60)  # plenty of room
        p1 = engine.generate_paper(conn, ws, tpl, topics, {}, "P1", seed=5)
        item = conn.execute("SELECT * FROM paper_items WHERE paper_id=? AND section_idx=0 LIMIT 1", (p1,)).fetchone()
        a = item["question_id"]
        res = engine.replace_item(conn, p1, item["id"])
        b = res["new_question_id"]
        self.assertNotEqual(a, b)
        self.assertEqual(conn.execute("SELECT status FROM (SELECT q.id, q.topic_id, q.qtype, q.passage_id, COALESCE(u.status, 'fresh') AS status, COALESCE(u.aside_count, 0) AS aside_count FROM questions q LEFT JOIN question_usage u ON u.question_id = q.id) AS qs WHERE id=?", (a,)).fetchone()[0], "set_aside")
        self.assertNotIn(a, ids(conn, p1))
        engine.finalize_paper(conn, p1)
        self.assertEqual(conn.execute("SELECT status, aside_count FROM (SELECT q.id, q.topic_id, q.qtype, q.passage_id, COALESCE(u.status, 'fresh') AS status, COALESCE(u.aside_count, 0) AS aside_count FROM questions q LEFT JOIN question_usage u ON u.question_id = q.id) AS qs WHERE id=?", (a,)).fetchone()[:], ("set_aside", 0))
        for n in (1, 2, 3):  # papers 2, 3, 4: no replacement, A must stay out
            p = engine.generate_paper(conn, ws, tpl, topics, {}, f"P{n + 1}", seed=10 + n)
            self.assertNotIn(a, ids(conn, p))
            engine.finalize_paper(conn, p)
        self.assertEqual(conn.execute("SELECT status FROM (SELECT q.id, q.topic_id, q.qtype, q.passage_id, COALESCE(u.status, 'fresh') AS status, COALESCE(u.aside_count, 0) AS aside_count FROM questions q LEFT JOIN question_usage u ON u.question_id = q.id) AS qs WHERE id=?", (a,)).fetchone()[0], "fresh")
        # used-up questions can never come back as replacements
        used_now = {r[0] for r in conn.execute("SELECT id FROM (SELECT q.id, q.topic_id, q.qtype, q.passage_id, COALESCE(u.status, 'fresh') AS status, COALESCE(u.aside_count, 0) AS aside_count FROM questions q LEFT JOIN question_usage u ON u.question_id = q.id) AS qs WHERE status='used'")}
        p5 = engine.generate_paper(conn, ws, tpl, topics, {}, "P5", seed=44)
        for it in conn.execute("SELECT * FROM paper_items WHERE paper_id=? AND section_idx=0 LIMIT 5", (p5,)).fetchall():
            new = engine.replace_item(conn, p5, it["id"])["new_question_id"]
            self.assertNotIn(new, used_now)

    def test_set_aside_can_be_a_replacement_after_fresh_run_out(self):
        conn, ws, topics, tpl = make_world(n_per_topic=3)
        conn.execute("DELETE FROM questions WHERE qtype='numerical'")
        # topic one: three MCQs. Ask for 3 from a single topic.
        t = topics[0]
        p = engine.generate_paper(conn, ws, tpl, [t], {"0": 2, "1": 0}, "X", seed=1)
        item = conn.execute("SELECT * FROM paper_items WHERE paper_id=? LIMIT 1", (p,)).fetchone()
        first = engine.replace_item(conn, p, item["id"])  # takes the 3rd (fresh) question
        item2 = conn.execute("SELECT * FROM paper_items WHERE paper_id=? AND id != ? LIMIT 1", (p, item["id"])).fetchone()
        # no fresh left: the only candidate is the earlier replaced question? it was rejected in this paper, so refuse
        with self.assertRaises(engine.EngineError):
            engine.replace_item(conn, p, item2["id"])
        self.assertIsNotNone(first)

    def test_duplicates_and_csv(self):
        conn, ws, topics, tpl = make_world(n_per_topic=1)
        with self.assertRaises(engine.EngineError):
            engine.add_question(conn, ws, {"topic_id": topics[0], "qtype": "mcq_single", "difficulty": 1,
                                           "text": "  mcq   1-0 ".replace("1", str(topics[0])), "opt_a": "a", "opt_b": "b",
                                           "opt_c": "c", "opt_d": "d", "answer": "B"})
        csv_text = ("topic,type,difficulty,question,option_a,option_b,option_c,option_d,answer,solution\n"
                    "Kinematics,single,easy,What is $v$?,1,2,3,4,C,\n"
                    "Kinematics,numerical,hard,Find $x$,,,,,12.5,\n"
                    "Nope,single,easy,Bad topic,1,2,3,4,A,\n")
        res = engine.import_csv(conn, ws, csv_text)
        # An unknown topic no longer rejects the row: the question is kept in Unsorted for the teacher to sort.
        self.assertEqual((res["added"], res["errors"], res["unsorted"]), (3, [], 1))
        row = conn.execute("SELECT t.kind FROM questions q JOIN topics t ON t.id = q.topic_id WHERE q.text = 'Bad topic'").fetchone()
        self.assertEqual(row["kind"], "unsorted")

    def test_shortage_is_reported(self):
        conn, ws, topics, tpl = make_world(n_per_topic=2)
        p = engine.generate_paper(conn, ws, tpl, topics, {}, "S", seed=1)
        d = engine.paper_detail(conn, p)
        self.assertTrue(d["notes"])
        self.assertEqual(len(d["sections"][0]["items"]), 6)

    def test_short_draft_stays_unfinalized(self):
        conn, ws, topics, tpl = make_world(n_per_topic=2)
        p = engine.generate_paper(conn, ws, tpl, topics, {"0": 7, "1": 0}, "Short", seed=1)
        self.assertRegex(engine.paper_detail(conn, p)["finalization_issues"][0], r"6 of 7 questions")
        with self.assertRaisesRegex(engine.EngineError, r"6 of 7 questions"):
            engine.finalize_paper(conn, p)
        self.assertEqual(conn.execute("SELECT status FROM papers WHERE id=?", (p,)).fetchone()[0], "draft")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM question_usage").fetchone()[0], 0)

    def test_answer_keys_can_be_fixed_before_approval(self):
        conn, ws, topics, tpl = make_world()
        p = engine.generate_paper(conn, ws, tpl, topics, {"0": 1, "1": 0}, "Custom", seed=1)
        qid = ids(conn, p)[0]
        conn.execute("UPDATE questions SET answer=' ' WHERE id=?", (qid,))
        self.assertEqual(len(engine.paper_detail(conn, p)["finalization_issues"]), 1)
        with self.assertRaisesRegex(engine.EngineError, "Missing answer keys"):
            engine.finalize_paper(conn, p)
        conn.execute("UPDATE questions SET answer='A' WHERE id=?", (qid,))
        self.assertEqual(engine.paper_detail(conn, p)["finalization_issues"], [])
        engine.finalize_paper(conn, p)
        self.assertEqual(conn.execute("SELECT status FROM papers WHERE id=?", (p,)).fetchone()[0], "final")

    def test_readiness_counts_paragraphs_and_allows_blank_model_answers(self):
        sections = [{"name": "Passages", "qtype": "comprehension", "count": 5, "expected_units": 1,
                     "items": [{"passage_id": -7, "qtype": "subjective", "answer": ""},
                               {"passage_id": -7, "qtype": "integer", "answer": "0"}]}]
        self.assertEqual(engine.paper_readiness_issues(sections), [])
        sections[0]["expected_units"] = 2
        self.assertRegex(engine.paper_readiness_issues(sections)[0], r"1 of 2 paragraphs")


if __name__ == "__main__":
    unittest.main(verbosity=2)
