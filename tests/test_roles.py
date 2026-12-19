"""Exam domains: banks per exam and subject, permissions, papers for several batches, review, stars, several topics,
the new question types, the board patterns, and moving an old database over."""
import json
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import access  # noqa: E402
import db  # noqa: E402
import engine  # noqa: E402
import patterns  # noqa: E402
import server  # noqa: E402


def mcq(topic, text, level=2, **extra):
    return dict({"topic_id": topic, "qtype": "mcq_single", "difficulty": level, "text": text,
                 "opt_a": "a", "opt_b": "b", "opt_c": "c", "opt_d": "d", "answer": "A"}, **extra)


def make_institute(n=12):
    conn = db.connect(os.path.join(tempfile.mkdtemp(), "r.db"))
    db.init_db(conn, admin_password="admin-pass-1")
    subj = conn.execute("INSERT INTO subjects (name) VALUES ('Physics')").lastrowid
    topics = [conn.execute("INSERT INTO topics (subject_id, name) VALUES (?, ?)", (subj, n)).lastrowid
              for n in ("Kinematics", "Optics")]
    bank = conn.execute("INSERT INTO workspaces (exam, subject_id) VALUES ('JEE_MAIN', ?)", (subj,)).lastrowid
    a = conn.execute("INSERT INTO batches (name, exam) VALUES ('JEE A', 'JEE_MAIN')").lastrowid
    b = conn.execute("INSERT INTO batches (name, exam) VALUES ('JEE B', 'JEE_MAIN')").lastrowid
    for t in topics:
        for i in range(n):
            engine.add_question(conn, bank, mcq(t, f"Q {t}-{i}", 1 + i % 3))
    tpl = conn.execute("INSERT INTO templates (name, spec) VALUES ('Ten', ?)", (json.dumps({
        "difficulty_mix": {"1": 0.3, "2": 0.4, "3": 0.3},
        "sections": [{"name": "A", "qtype": "mcq_single", "count": 10, "marks": 4, "negative": 1}]}),)).lastrowid
    admin = conn.execute("SELECT id FROM users WHERE role = 'admin'").fetchone()[0]
    conn.commit()
    return {"conn": conn, "bank": bank, "subject": subj, "topics": topics, "a": a, "b": b, "tpl": tpl, "admin": admin}


def qids(conn, paper):
    return {r[0] for r in conn.execute("SELECT question_id FROM paper_items WHERE paper_id = ?", (paper,))}


class Ctx(server.Ctx):
    def __init__(self, conn, user, body=None, query=None):
        super().__init__(conn, user, body or {}, query or {}, institute={"licence": {"exams": ["JEE_MAIN", "NEET"], "state": "active"}})


class WholeQuestionPictureTests(unittest.TestCase):
    def test_marking_a_picture_as_the_whole_question(self):
        os.environ.setdefault("QRAFTED_FIGURES", tempfile.mkdtemp())
        import io
        import figures
        from PIL import Image
        w = make_institute(2)
        conn, admin = w["conn"], {"id": w["admin"], "role": "admin"}
        buf = io.BytesIO()
        Image.new("RGB", (300, 120), (255, 255, 255)).save(buf, "PNG")
        fid = figures.store_figure(conn, w["bank"], buf.getvalue())
        conn.execute("UPDATE questions SET figure_id = ? WHERE text = ?", (fid, f"Q {w['topics'][0]}-0"))
        self.assertEqual(server.figure_whole(Ctx(conn, admin, {"whole": True}), str(fid)), {"whole": True})
        rows = server.ws_questions(Ctx(conn, admin), w["bank"])["questions"]
        marked = [q for q in rows if q["figure_id"] == fid]
        self.assertTrue(marked and marked[0]["figure_whole"])
        self.assertFalse(any(q["figure_whole"] for q in rows if q["figure_id"] != fid))
        self.assertEqual(server.figure_whole(Ctx(conn, admin, {"whole": False}), str(fid)), {"whole": False})


class BatchUsageTests(unittest.TestCase):
    def test_a_paper_for_two_batches_uses_its_questions_for_both(self):
        w = make_institute()
        conn = w["conn"]
        p = engine.generate_paper(conn, w["bank"], w["tpl"], w["topics"], {}, "AB", seed=3, batch_ids=[w["a"], w["b"]])
        engine.finalize_paper(conn, p)
        first = qids(conn, p)
        for batch in (w["a"], w["b"]):
            q = engine.generate_paper(conn, w["bank"], w["tpl"], w["topics"], {}, "next", seed=4, batch_ids=[batch])
            self.assertFalse(qids(conn, q) & first, "a batch got a question it already had")
        # another batch has used nothing
        c = conn.execute("INSERT INTO batches (name) VALUES ('Fresh batch')").lastrowid
        stats = engine.bank_stats(conn, w["bank"], [c])
        self.assertEqual(sum(ty["used"] for t in stats for ty in t["types"].values()), 0)

    def test_batches_are_independent(self):
        w = make_institute()
        conn = w["conn"]
        p = engine.generate_paper(conn, w["bank"], w["tpl"], w["topics"], {}, "A only", seed=3, batch_ids=[w["a"]])
        engine.finalize_paper(conn, p)
        states_b = engine.question_states(conn, list(qids(conn, p)), [w["b"]])
        self.assertEqual(set(states_b.values()), {"fresh"})
        states_ab = engine.question_states(conn, list(qids(conn, p)), [w["a"], w["b"]])
        self.assertEqual(set(states_ab.values()), {"used"})  # for A and B together they count as used

    def test_a_bank_of_an_exam_needs_batches(self):
        w = make_institute()
        with self.assertRaises(engine.EngineError):
            engine.generate_paper(w["conn"], w["bank"], w["tpl"], w["topics"], {}, "none", seed=1)

    def test_starred_questions_stay_fresh(self):
        w = make_institute(n=6)
        conn = w["conn"]
        star = conn.execute("SELECT id FROM questions WHERE topic_id = ? ORDER BY id LIMIT 1", (w["topics"][0],)).fetchone()[0]
        conn.execute("UPDATE questions SET starred = 1 WHERE id = ?", (star,))
        p = engine.generate_paper(conn, w["bank"], w["tpl"], w["topics"], {"0": 12}, "all", seed=1, batch_ids=[w["a"]])
        self.assertIn(star, qids(conn, p))
        engine.finalize_paper(conn, p)
        self.assertEqual(engine.question_states(conn, [star], [w["a"]])[star], "fresh")
        others = [q for q in qids(conn, p) if q != star]
        self.assertEqual(set(engine.question_states(conn, others, [w["a"]]).values()), {"used"})

    def test_pending_questions_stay_out_of_papers(self):
        w = make_institute(n=3)
        conn = w["conn"]
        conn.execute("UPDATE questions SET review = 'pending' WHERE topic_id = ?", (w["topics"][1],))
        p = engine.generate_paper(conn, w["bank"], w["tpl"], w["topics"], {}, "approved only", seed=1, batch_ids=[w["a"]])
        topics = {r[0] for r in conn.execute("SELECT q.topic_id FROM paper_items i JOIN questions q ON q.id = i.question_id "
                                             "WHERE i.paper_id = ?", (p,))}
        self.assertEqual(topics, {w["topics"][0]})


class TopicTests(unittest.TestCase):
    def test_a_question_with_two_topics_shows_and_is_drawn_under_both(self):
        w = make_institute(n=0)
        conn = w["conn"]
        kin, opt = w["topics"]
        both = engine.add_question(conn, w["bank"], mcq(kin, "Projectile seen through a lens"))
        engine.set_extra_topics(conn, both, [opt, kin, "x"], engine.workspace_row(conn, w["bank"]))
        self.assertEqual([r[0] for r in conn.execute("SELECT topic_id FROM question_topics WHERE question_id = ?", (both,))], [opt])
        stats = {t["topic_id"]: t["types"]["mcq_single"]["fresh"] for t in engine.bank_stats(conn, w["bank"], [w["a"]])}
        self.assertEqual(stats, {kin: 1, opt: 1})
        p = engine.generate_paper(conn, w["bank"], w["tpl"], [opt], {"0": 1}, "optics", seed=1, batch_ids=[w["a"]])
        self.assertEqual(qids(conn, p), {both})
        # chosen once, even when both of its topics are in the paper
        engine.add_question(conn, w["bank"], mcq(kin, "Only kinematics"))
        p = engine.generate_paper(conn, w["bank"], w["tpl"], [kin, opt], {"0": 5}, "both", seed=2, batch_ids=[w["a"]])
        items = [r[0] for r in conn.execute("SELECT question_id FROM paper_items WHERE paper_id = ?", (p,))]
        self.assertEqual(len(items), len(set(items)))
        # the bank screen lists it under the second topic too
        res = server.ws_questions(Ctx(conn, {"id": w["admin"], "role": "admin"}, query={"topic": [str(opt)]}), w["bank"])
        self.assertEqual([q["id"] for q in res["questions"]], [both])
        self.assertEqual(res["questions"][0]["topics"], [{"id": opt, "name": "Optics"}])


class TypeTests(unittest.TestCase):
    def setUp(self):
        self.w = make_institute(n=0)
        self.conn, self.ws, self.t = self.w["conn"], self.w["bank"], self.w["topics"][0]

    def add(self, **data):
        return engine.add_question(self.conn, self.ws, dict({"topic_id": self.t, "difficulty": 2}, **data))

    def test_integer_is_its_own_type(self):
        qid = self.add(qtype="integer", text="How many?", answer=" 7 ")
        self.assertEqual(self.conn.execute("SELECT qtype, answer FROM questions WHERE id = ?", (qid,)).fetchone()[:], ("integer", "7"))
        with self.assertRaises(engine.EngineError):
            self.add(qtype="integer", text="Half?", answer="0.5")
        self.assertEqual(self.add(qtype="numerical", text="Half", answer="0.5") > 0, True)

    def test_assertion_reason_gets_the_standard_options(self):
        qid = self.add(qtype="assertion_reason", text="", assertion="Ice floats.", reason="Ice is less dense.", answer="a") \
            if False else self.add(qtype="assertion_reason", text="Read both statements.", assertion="Ice floats.",
                                   reason="Ice is less dense than water.", answer="a")
        row = self.conn.execute("SELECT opt_a, answer, extra FROM questions WHERE id = ?", (qid,)).fetchone()
        self.assertEqual(row["opt_a"], engine.AR_OPTIONS[0])
        self.assertEqual(row["answer"], "A")
        self.assertEqual(engine.ar_parts(row["extra"]), ("Ice floats.", "Ice is less dense than water."))
        with self.assertRaises(engine.EngineError):
            self.add(qtype="assertion_reason", text="x", assertion="only one", answer="A")

    def test_descriptive_and_nature(self):
        qid = self.add(qtype="subjective", text="Derive the lens formula.", marks="3", answer="")
        self.assertEqual(engine.extra_value(self.conn.execute("SELECT extra FROM questions WHERE id = ?", (qid,)).fetchone()[0], "marks"), 3)
        qid = self.add(qtype="mcq_single", text="Find v.", opt_a="1", opt_b="2", opt_c="3", opt_d="4", answer="B", nature="numerical")
        self.assertEqual(self.conn.execute("SELECT nature FROM questions WHERE id = ?", (qid,)).fetchone()[0], "numerical")
        qid = self.add(qtype="mcq_multi", text="Which?", opt_a="1", opt_b="2", opt_c="3", opt_d="4", answer="AB", nature="theory")
        self.assertEqual(self.conn.execute("SELECT nature FROM questions WHERE id = ?", (qid,)).fetchone()[0], "")


class PatternTests(unittest.TestCase):
    def test_board_patterns_add_up(self):
        cbse = patterns.BUILTIN_BY_KEY["cbse"]["spec"]
        hsc = patterns.BUILTIN_BY_KEY["hsc"]["spec"]
        total = lambda spec, subject: sum(patterns.section_marks(s) for s in patterns.resolve(spec, subject) if s["on"])  # noqa: E731
        self.assertEqual(total(cbse, "physics"), 70)
        self.assertEqual(total(cbse, "mathematics"), 80)
        self.assertEqual(total(hsc, "chemistry"), 70)
        self.assertEqual(total(hsc, "mathematics"), 80)

    def test_jee_advanced_integer_sections_draw_integer_questions(self):
        spec = patterns.BUILTIN_BY_KEY["jee_adv"]["spec"]
        names = [p["name"] for p in spec["presets"]]
        secs = patterns.resolve(spec, "physics", names.index("2024 Paper 1"))
        self.assertEqual(secs[2]["qtype"], "integer")
        secs = patterns.resolve(spec, "physics", names.index("2025 Paper 1"))
        self.assertEqual(secs[2]["qtype"], "numerical")


class PermissionTests(unittest.TestCase):
    def setUp(self):
        self.w = make_institute(n=4)
        self.conn = self.w["conn"]
        c = self.conn
        self.adder = {"id": db.create_user(c, "adder", "Adder", "pw-123456", "teacher"), "role": "teacher", "name": "Adder"}
        self.reviewer = {"id": db.create_user(c, "rev", "Reviewer", "pw-123456", "teacher"), "role": "teacher", "name": "Reviewer"}
        self.examadmin = {"id": db.create_user(c, "jee", "JEE Admin", "pw-123456", "teacher"), "role": "teacher", "name": "JEE Admin"}
        self.neetadmin = {"id": db.create_user(c, "neet", "NEET Admin", "pw-123456", "teacher"), "role": "teacher", "name": "NEET Admin"}
        c.execute("INSERT INTO exam_admins (user_id, exam) VALUES (?, 'JEE_MAIN')", (self.examadmin["id"],))
        c.execute("INSERT INTO exam_admins (user_id, exam) VALUES (?, 'NEET')", (self.neetadmin["id"],))
        access.set_grants(c, self.adder["id"], self.w["bank"], ["questions"])
        access.set_grants(c, self.reviewer["id"], self.w["bank"], ["review_questions", "review_papers"])

    def test_who_may_do_what(self):
        c, bank = self.conn, self.w["bank"]
        self.assertEqual(access.perms_on(c, self.adder, bank), {"questions"})
        self.assertEqual(access.perms_on(c, self.examadmin, bank), set(access.PERMS))
        self.assertEqual(access.perms_on(c, self.neetadmin, bank), set())  # another exam's admin
        with self.assertRaises(access.AccessError):
            access.need(c, self.adder, bank, "generate")
        with self.assertRaises(access.AccessError):
            server.ws_questions(Ctx(c, self.neetadmin), bank)

    def test_bank_and_review_are_separate_including_legacy_unsorted(self):
        c, bank, topic = self.conn, self.w["bank"], self.w["topics"][0]
        reviewer = Ctx(c, self.reviewer)
        pending = server.ws_add_question(Ctx(c, self.adder, mcq(topic, "In Review only")), bank)["id"]
        old_topic = c.execute("INSERT INTO topics (subject_id, name, kind) VALUES (?, 'Unsorted', 'unsorted')",
                              (self.w["subject"],)).lastrowid
        legacy = engine.add_question(c, bank, mcq(old_topic, "Needs a topic"))
        def visible(which=None):
            reviewer.query = {"review": [which]} if which else {}
            return {q["id"] for q in server.ws_questions(reviewer, bank)["questions"]}
        self.assertNotIn(pending, visible())
        self.assertNotIn(legacy, visible())
        self.assertEqual(visible("pending"), {pending, legacy})
        with self.assertRaises(server.ApiError):
            server.ws_review_questions(Ctx(c, self.reviewer, {"ids": [legacy], "action": "approve"}), bank)
        server.ws_review_questions(Ctx(c, self.reviewer, {"ids": [pending], "action": "return", "note": "Fix C"}), bank)
        self.assertEqual(visible("returned"), {pending})
        self.assertNotIn(pending, visible())
        server.ws_set_topic(Ctx(c, self.reviewer, {"ids": [legacy], "topic_id": topic}), bank)
        server.ws_review_questions(Ctx(c, self.reviewer, {"ids": [legacy], "action": "approve"}), bank)
        self.assertIn(legacy, visible())

    def test_new_questions_wait_for_review(self):
        c, bank, t = self.conn, self.w["bank"], self.w["topics"][0]
        qid = server.ws_add_question(Ctx(c, self.adder, mcq(t, "Fresh from the adder")), bank)["id"]
        self.assertEqual(c.execute("SELECT review, added_by FROM questions WHERE id = ?", (qid,)).fetchone()[:], ("pending", self.adder["id"]))
        self.assertTrue(any("to review" in n["title"] for n in
                            [dict(r) for r in c.execute("SELECT title FROM notifications WHERE user_id = ?", (self.reviewer["id"],))]))
        with self.assertRaises(access.AccessError):  # the adder cannot approve their own question
            server.ws_review_questions(Ctx(c, self.adder, {"ids": [qid], "action": "approve"}), bank)
        with self.assertRaises(server.ApiError):  # returning needs a note
            server.ws_review_questions(Ctx(c, self.reviewer, {"ids": [qid], "action": "return"}), bank)
        server.ws_review_questions(Ctx(c, self.reviewer, {"ids": [qid], "action": "return", "note": "Fix option C"}), bank)
        self.assertEqual(c.execute("SELECT review FROM questions WHERE id = ?", (qid,)).fetchone()[0], "returned")
        server.ws_edit_question(Ctx(c, self.adder, mcq(t, "Fresh from the adder, fixed")), bank, qid)
        self.assertEqual(c.execute("SELECT review FROM questions WHERE id = ?", (qid,)).fetchone()[0], "pending")
        server.ws_review_questions(Ctx(c, self.reviewer, {"ids": [qid], "action": "approve"}), bank)
        self.assertEqual(c.execute("SELECT review FROM questions WHERE id = ?", (qid,)).fetchone()[0], "approved")
        # a reviewer's own questions are approved at once; stars are for reviewers
        own = server.ws_add_question(Ctx(c, self.examadmin, mcq(t, "From the exam admin")), bank)["id"]
        self.assertEqual(c.execute("SELECT review FROM questions WHERE id = ?", (own,)).fetchone()[0], "approved")
        server.ws_star_questions(Ctx(c, self.reviewer, {"ids": [own]}), bank)
        self.assertEqual(c.execute("SELECT starred FROM questions WHERE id = ?", (own,)).fetchone()[0], 1)
        with self.assertRaises(access.AccessError):
            server.ws_star_questions(Ctx(c, self.adder, {"ids": [own]}), bank)
        # the filters
        res = server.ws_questions(Ctx(c, self.reviewer, query={"starred": ["1"]}), bank)
        self.assertEqual([q["id"] for q in res["questions"]], [own])
        res = server.ws_questions(Ctx(c, self.reviewer, query={"added_by": [str(self.adder["id"])]}), bank)
        self.assertEqual([q["id"] for q in res["questions"]], [qid])

    def test_paper_review_flow(self):
        c, bank = self.conn, self.w["bank"]
        maker = {"id": db.create_user(c, "maker", "Maker", "pw-123456", "teacher"), "role": "teacher", "name": "Maker"}
        access.set_grants(c, maker["id"], bank, ["generate"])
        body = {"template_id": self.w["tpl"], "topic_ids": self.w["topics"], "title": "Weekly", "counts": {"0": 8}, "batch_ids": [self.w["a"], self.w["b"]]}
        pid = server.ws_generate(Ctx(c, maker, body), bank)["paper_id"]
        with self.assertRaises(server.ApiError):  # finalizing is the reviewer's
            server.paper_finalize(Ctx(c, maker), pid)
        server.paper_request_review(Ctx(c, maker), pid)
        server.paper_review(Ctx(c, self.reviewer, {"action": "return", "note": "Too easy"}), pid)
        self.assertEqual(c.execute("SELECT review_state, review_note FROM papers WHERE id = ?", (pid,)).fetchone()[:], ("returned", "Too easy"))
        server.paper_request_review(Ctx(c, maker), pid)
        server.paper_review(Ctx(c, self.reviewer, {"action": "approve"}), pid)
        self.assertEqual(c.execute("SELECT status FROM papers WHERE id = ?", (pid,)).fetchone()[0], "final")
        self.assertEqual(engine.paper_batches(c, pid), sorted([self.w["a"], self.w["b"]]))

    def test_exam_admin_scope(self):
        c = self.conn
        ov = server.admin_overview(Ctx(c, self.neetadmin))
        self.assertEqual(ov["workspaces"], [])  # the JEE bank is not theirs
        with self.assertRaises(server.ApiError):
            server.admin_set_grants(Ctx(c, self.neetadmin, {"grants": {str(self.w["bank"]): ["generate"]}}), self.adder["id"])
        server.admin_set_grants(Ctx(c, self.examadmin, {"grants": {str(self.w["bank"]): ["generate", "print"]}}), self.adder["id"])
        self.assertEqual(access.perms_on(c, self.adder, self.w["bank"]), {"generate", "print"})
        with self.assertRaises(server.ApiError):  # only the head admin makes admins
            server.admin_add_user(Ctx(c, self.examadmin, {"username": "boss", "name": "Boss", "password": "pw-123456", "role": "exam_admin",
                                                          "exams": ["JEE_MAIN"]}))


    def test_exam_admin_sees_and_manages_only_their_staff(self):
        c, bank = self.conn, self.w["bank"]
        neet_bank = c.execute("INSERT INTO workspaces (exam, subject_id) VALUES ('NEET', ?)", (self.w["subject"],)).lastrowid
        shared = db.create_user(c, "shared", "Shared", "pw-123456", "teacher")
        access.set_grants(c, shared, bank, ["generate"])
        access.set_grants(c, shared, neet_bank, ["generate"])
        ov = server.admin_overview(Ctx(c, self.examadmin))
        names = {u["username"]: u for u in ov["users"]}
        self.assertNotIn("admin", names)  # never the head admin's account
        self.assertNotIn("neet", names)  # nor another exam's admin
        self.assertIn("jee", names)  # themselves
        self.assertEqual(set(names["shared"]["grants"]), {str(bank)})  # only grants in their own banks
        self.assertFalse(names["shared"]["manageable"])
        self.assertTrue(names["adder"]["manageable"])
        for uid in (self.w["admin"], self.neetadmin["id"], shared):
            with self.assertRaises(server.ApiError):
                server.admin_reset_password(Ctx(c, self.examadmin, {"password": "new-pass-123"}), uid)
        server.admin_reset_password(Ctx(c, self.examadmin, {"password": "new-pass-123"}), self.adder["id"])
        server.admin_reset_password(Ctx(c, {"id": self.w["admin"], "role": "admin", "name": "Admin"}, {"password": "new-pass-123"}), shared)

    def test_only_a_reviewer_finalizes_and_not_their_own_paper(self):
        c, bank = self.conn, self.w["bank"]
        both = {"id": db.create_user(c, "both", "Both", "pw-123456", "teacher"), "role": "teacher", "name": "Both"}
        access.set_grants(c, both["id"], bank, ["generate", "review_papers"])
        body = {"template_id": self.w["tpl"], "topic_ids": self.w["topics"], "title": "Own", "counts": {"0": 8}, "batch_ids": [self.w["a"]]}
        pid = server.ws_generate(Ctx(c, both, body), bank)["paper_id"]
        self.assertFalse(server.paper_get(Ctx(c, both), pid)["can_finalize"])
        with self.assertRaises(server.ApiError):
            server.paper_finalize(Ctx(c, both), pid)
        with self.assertRaises(server.ApiError):
            server.paper_review(Ctx(c, both, {"action": "approve"}), pid)
        self.assertTrue(server.paper_get(Ctx(c, self.reviewer), pid)["can_finalize"])
        server.paper_finalize(Ctx(c, self.reviewer), pid)
        self.assertEqual(c.execute("SELECT status FROM papers WHERE id = ?", (pid,)).fetchone()[0], "final")

    def test_only_reviewers_star_while_saving_an_upload(self):
        import imports
        c, bank = self.conn, self.w["bank"]
        stars = {}
        for who in (self.adder, self.reviewer):
            b = imports.new_batch(c, bank, "pdf", "x.pdf", "pyq", "Ref " + who["name"], use_ai=False)
            sid = c.execute("INSERT INTO staged_questions (batch_id, chunk, data) VALUES (?, 0, ?)", (b, json.dumps({
                "text": "Starred by " + who["name"], "qtype": "mcq_single", "options": ["a", "b", "c", "d"], "answer": "A",
                "topic_id": self.w["topics"][0], "difficulty": 2}))).lastrowid
            item = dict(json.loads(c.execute("SELECT data FROM staged_questions WHERE id = ?", (sid,)).fetchone()[0]), id=sid, starred=True)
            if who is self.reviewer:
                access.set_grants(c, who["id"], bank, ["questions", "review_questions"])
            res = server.import_save(Ctx(c, who, {"items": [item]}), b)
            self.assertTrue(res["results"][0]["ok"], res)
            stars[who["name"]] = c.execute("SELECT starred FROM questions WHERE text = ?", ("Starred by " + who["name"],)).fetchone()[0]
        self.assertEqual(stars, {"Adder": 0, "Reviewer": 1})

    def test_an_old_banks_teacher_does_not_print(self):
        c = self.conn
        old = c.execute("INSERT INTO workspaces (exam, subject_id, teacher_id) VALUES ('', ?, ?)", (self.w["subject"], self.adder["id"])).lastrowid
        self.assertEqual(access.perms_on(c, self.adder, old), set(access.OWNER_PERMS))
        self.assertNotIn("print", access.banks_for(c, self.adder)[old])
        self.assertNotIn(self.adder["id"], access.people_with(c, old, "print"))

    def test_schedule_upload_makes_one_exam_per_row(self):
        import exams
        from datetime import date
        c = self.conn
        tpl = c.execute("SELECT id FROM templates WHERE name = 'Ten'").fetchone()[0]
        c.execute("UPDATE templates SET spec = json_set(spec, '$.exam', 'JEE_MAIN') WHERE id = ?", (tpl,))
        sheet = ("name,date,batches,format,subjects,duration\n"
                 "Unit 1,15-01-2027,JEE A|JEE B,Ten,Physics,3 hours\n"
                 "Unit 2,2027-01-20,JEE A,Ten,Biology,\n"
                 "Unit 3,2027-01-25,Nobody,Ten,Physics,\n")
        res = server.admin_import_exams(Ctx(c, self.examadmin, {"csv": sheet}))
        self.assertEqual(res["added"], 1)
        self.assertEqual([e["row"] for e in res["errors"]], [3, 4])
        e = exams.list_exams(c, today=date(2027, 1, 1))[0]
        self.assertEqual((e["name"], e["exam_date"], e["duration"], len(e["batch_ids"]), e["domain"]), ("Unit 1", "2027-01-15", "3 hours", 2, "JEE_MAIN"))
        with self.assertRaises(server.ApiError):  # another exam's admin cannot use the JEE format
            res = server.admin_import_exams(Ctx(c, self.neetadmin, {"csv": "name,date\nx,2027-01-01\n"}))
        res = server.admin_import_exams(Ctx(c, self.neetadmin, {"csv": sheet}))
        self.assertEqual(res["added"], 0)


class MigrationTests(unittest.TestCase):
    def test_an_old_workspace_becomes_a_bank_with_its_history(self):
        path = os.path.join(tempfile.mkdtemp(), "old.db")
        raw = sqlite3.connect(path)
        raw.executescript("""
            CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, name TEXT, role TEXT, pw_salt TEXT, pw_hash TEXT, email TEXT DEFAULT '');
            CREATE TABLE batches (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE);
            CREATE TABLE subjects (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE);
            CREATE TABLE workspaces (id INTEGER PRIMARY KEY, teacher_id INTEGER NOT NULL, subject_id INTEGER NOT NULL,
                                     batch_id INTEGER NOT NULL, UNIQUE (subject_id, batch_id));
            INSERT INTO users VALUES (1, 'admin', 'Admin', 'admin', 'x', 'y', ''), (2, 't', 'T', 'teacher', 'x', 'y', '');
            INSERT INTO batches VALUES (1, 'Old batch');
            INSERT INTO subjects VALUES (1, 'Physics');
            INSERT INTO workspaces VALUES (1, 2, 1, 1);
            CREATE TABLE topics (id INTEGER PRIMARY KEY, subject_id INTEGER NOT NULL, name TEXT NOT NULL COLLATE NOCASE,
                                 UNIQUE (subject_id, name));
            INSERT INTO topics VALUES (1, 1, 'Kinematics');
            CREATE TABLE questions (id INTEGER PRIMARY KEY, workspace_id INTEGER NOT NULL, topic_id INTEGER NOT NULL,
                qtype TEXT NOT NULL, difficulty INTEGER NOT NULL, text TEXT NOT NULL, text_key TEXT NOT NULL,
                opt_a TEXT NOT NULL DEFAULT '', opt_b TEXT NOT NULL DEFAULT '', opt_c TEXT NOT NULL DEFAULT '',
                opt_d TEXT NOT NULL DEFAULT '', answer TEXT NOT NULL DEFAULT '', solution TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'fresh', aside_count INTEGER NOT NULL DEFAULT 0,
                times_used INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL DEFAULT 0, UNIQUE (workspace_id, text_key));
            INSERT INTO questions (id, workspace_id, topic_id, qtype, difficulty, text, text_key, answer, status, times_used)
                VALUES (1, 1, 1, 'numerical', 2, 'Used once', 'used once', '1', 'used', 1),
                       (2, 1, 1, 'numerical', 2, 'Never used', 'never used', '2', 'fresh', 0);
        """)
        raw.commit()
        raw.close()
        conn = db.connect(path)
        db.init_db(conn, create_admin=False)
        self.assertEqual(conn.execute("SELECT exam, teacher_id, batch_id FROM workspaces").fetchone()[:], ("", 2, 1))
        self.assertEqual(sorted(r[0] for r in conn.execute("SELECT perm FROM grants WHERE user_id = 2")), sorted(db.PERMS))
        self.assertEqual(access.perms_on(conn, {"id": 2, "role": "teacher"}, 1), set(db.PERMS))
        self.assertEqual(engine.question_states(conn, [1, 2], [1]), {1: "used", 2: "fresh"})
        self.assertEqual(conn.execute("SELECT review FROM questions WHERE id = 1").fetchone()[0], "approved")
        # the foreign keys still point at the bank table: new questions and papers work
        q = engine.add_question(conn, 1, mcq(1, "New after the move"))
        self.assertTrue(q)
        self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])


class WordPictureTests(unittest.TestCase):
    """A diagram between two lines of a question stays there; a ChemDraw-style EMF drawing is turned into a picture."""

    def setUp(self):
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import docx_samples
        self.d = docx_samples

    def png(self):
        import io as _io
        from PIL import Image
        buf = _io.BytesIO()
        Image.new("RGB", (300, 120), (255, 255, 255)).save(buf, "PNG")
        return buf.getvalue()

    def test_picture_in_the_middle_keeps_its_place(self):
        import parsers
        d = self.d
        sized = ('<w:r><w:drawing><wp:inline><wp:extent cx="2971800" cy="1000000"/><a:graphic><a:graphicData><pic:pic>'
                 '<pic:blipFill><a:blip r:embed="rId9"/></pic:blipFill></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>')
        doc = d.build([d.para(d.run("1. A block rests on the incline shown")), d.para(sized),
                       d.para(d.run("Find the friction on it.")),
                       d.para(d.run("(A) 1 N (B) 2 N (C) 3 N (D) 4 N"))], {"rId9": self.png()})
        read = parsers.read_docx(doc)
        q = parsers.parse(read["lines"], "\n")["questions"][0]
        self.assertRegex(q["text"], r"incline shown\s*\[\[img:0:50\]\]\s*Find the friction")  # half the page width
        self.assertEqual(len(read["pictures"]), 1)

    @unittest.skipUnless(__import__("shutil").which("soffice"), "needs LibreOffice")
    def test_an_emf_drawing_becomes_a_png(self):
        import parsers
        import subprocess
        tmp = tempfile.mkdtemp()
        svg = os.path.join(tmp, "benzene.svg")
        with open(svg, "w") as fh:
            fh.write('<svg xmlns="http://www.w3.org/2000/svg" width="200" height="200"><polygon points="100,20 170,60 170,140 '
                     '100,180 30,140 30,60" fill="none" stroke="black" stroke-width="4"/></svg>')
        subprocess.run(["soffice", "--headless", f"-env:UserInstallation=file://{tmp}/p", "--convert-to", "emf", "--outdir", tmp, svg],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
        emf_path = os.path.join(tmp, "benzene.emf")
        if not os.path.isfile(emf_path):
            self.skipTest("LibreOffice could not make an EMF here")
        with open(emf_path, "rb") as fh:
            emf = fh.read()
        self.assertTrue(parsers._is_vector(emf))
        out = parsers.vector_to_png({0: emf})
        self.assertTrue(out[0].startswith(b"\x89PNG"))


class PrintHandoverTests(unittest.TestCase):
    """Reviewed papers reach the admin as one full paper; the admin sends it to the printing staff; reminders two days
    before go to whoever still has to make or review a paper, and to the admins when it is not sent yet."""

    def setUp(self):
        from datetime import date, datetime, timedelta
        import control
        import exams
        self.exams, self.today = exams, date(2027, 1, 10)
        self.at = lambda d: datetime(d.year, d.month, d.day, 9, 0, tzinfo=control.IST)  # noqa: E731
        self.w = make_institute(n=10)
        c = self.conn = self.w["conn"]
        self.maker = {"id": db.create_user(c, "maker", "Maker", "pw-123456", "teacher"), "role": "teacher", "name": "Maker"}
        self.reviewer = {"id": db.create_user(c, "rev", "Reviewer", "pw-123456", "teacher"), "role": "teacher", "name": "Reviewer"}
        self.printer = {"id": db.create_user(c, "prn", "Printer", "pw-123456", "teacher"), "role": "teacher", "name": "Printer"}
        access.set_grants(c, self.maker["id"], self.w["bank"], ["generate"])
        access.set_grants(c, self.reviewer["id"], self.w["bank"], ["review_papers"])
        access.set_grants(c, self.printer["id"], self.w["bank"], ["print"])
        self.admin = {"id": self.w["admin"], "role": "admin", "name": "Admin"}
        self.eid = exams.create_exam(c, "Unit test", (self.today + timedelta(days=5)).isoformat(), [self.w["a"], self.w["b"]],
                                     self.w["tpl"], [self.w["bank"]], today=self.today)
        self.sec = c.execute("SELECT id FROM exam_sections WHERE exam_id = ?", (self.eid,)).fetchone()[0]

    def kinds(self, day):
        return {(r["user_id"], r["kind"]) for r in self.exams.run_reminders(self.conn, now=self.at(day))}

    def test_reminders_two_days_before_reach_makers_and_reviewers(self):
        from datetime import timedelta
        c = self.conn
        pid = server.ws_generate(Ctx(c, self.maker, {"template_id": self.w["tpl"], "topic_ids": self.w["topics"], "title": "P",
                                                     "exam_section_id": self.sec}), self.w["bank"])["paper_id"]
        self.assertEqual(engine.paper_batches(c, pid), sorted([self.w["a"], self.w["b"]]))  # the exam's batches
        server.paper_request_review(Ctx(c, self.maker), pid)
        got = self.kinds(self.today + timedelta(days=3))  # two days before
        self.assertIn((self.maker["id"], "2d"), got)
        self.assertIn((self.reviewer["id"], "2d"), got)  # a draft waits for them
        self.assertIn((self.admin["id"], "2d_summary"), got)
        self.assertNotIn((self.printer["id"], "2d"), got)

    def test_send_to_print_and_who_may_print(self):
        from datetime import timedelta
        c, eid = self.conn, self.eid
        with self.assertRaises(self.exams.ExamError):  # not every section is in yet
            self.exams.send_to_print(c, eid, self.admin)
        pid = server.ws_generate(Ctx(c, self.maker, {"template_id": self.w["tpl"], "topic_ids": self.w["topics"], "title": "P",
                                                     "exam_section_id": self.sec}), self.w["bank"])["paper_id"]
        with self.assertRaises(server.ApiError):  # the printer cannot open the full paper before every subject is in
            server.exam_paper(Ctx(c, self.printer), eid)
        with self.assertRaises(server.ApiError):  # the maker never prints, not even their draft
            server.paper_get(Ctx(c, self.maker, query={"print": ["1"]}), pid)
        server.paper_request_review(Ctx(c, self.maker), pid)
        # the printer's page lists the exam with its subject before it is in
        sched = server.print_exams(Ctx(c, self.printer))["exams"]
        self.assertEqual([(e["id"], e["full_ready"]) for e in sched], [(eid, False)])
        server.paper_review(Ctx(c, self.reviewer, {"action": "approve"}), pid)  # final: the last subject, so it goes to printing
        self.assertTrue(self.exams.exam_json(c, self.exams.exam_row(c, eid), self.today)["complete"])
        self.assertTrue(server.paper_get(Ctx(c, self.printer, query={"print": ["1"]}), pid)["can_print"])  # one subject alone
        self.assertEqual(server.print_exams(Ctx(c, self.printer))["exams"][0]["full_ready"], True)
        self.assertNotIn((self.admin["id"], "print_2d"), self.kinds(self.today + timedelta(days=3)))  # nothing left to send
        self.assertTrue(any("Ready to print" in r[0] for r in c.execute("SELECT title FROM notifications WHERE user_id = ?",
                                                                       (self.printer["id"],))))
        paper = server.exam_paper(Ctx(c, self.printer), eid)
        self.assertTrue(paper["assembled"])
        self.assertEqual([e["id"] for e in server.print_queue(Ctx(c, self.printer))["exams"]], [eid])
        self.assertEqual(server.print_queue(Ctx(c, self.maker))["exams"], [])
        with self.assertRaises(server.ApiError):  # the maker has no print permission
            server.exam_paper(Ctx(c, self.maker), eid)
        # a returned section takes it back from printing
        self.exams.return_section(c, eid, self.sec, "Fix Q3")
        with self.assertRaises(server.ApiError):
            server.exam_paper(Ctx(c, self.printer), eid)


class WordLayoutTests(unittest.TestCase):
    """Papers numbered 1. 2. 3. with options (1) (2) (3) (4), numbers alone on a line, the Symbol font, and Word
    files read by Gemini with their diagrams attached by question number."""

    def setUp(self):
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import docx_samples
        self.d = docx_samples

    def png(self, colour=(255, 255, 255)):
        import io as _io
        from PIL import Image
        buf = _io.BytesIO()
        Image.new("RGB", (300, 120), colour).save(buf, "PNG")
        return buf.getvalue()

    def paper(self):
        d = self.d
        sym = '<w:r><w:sym w:font="Symbol" w:char="F057"/></w:r>'
        paras = []
        for n in range(1, 6):
            paras.append(d.para(d.run(f"{n}. Question number {n} about a coil.")))
            paras.append(d.para(d.run(" (1) 40 \uf057  (2) 25 \uf057")))
            paras.append(d.para(d.run(" (3) 500 \uf0b4 10  (4) 250")))
        paras.append(d.para(d.run("6.")))  # the number alone; the figure and the text follow
        paras.append(d.para(d.picture("rIdF")))
        paras.append(d.para(d.run("A battery feeds the network shown.")))
        paras.append(d.para(d.run("(1) 9 V (2) 2 A")))
        paras.append(d.para(d.run("(3) 7 V (4) 18 A")))
        return d.build(paras, {"rIdF": self.png()})

    def test_option_numbers_are_not_questions(self):
        import parsers
        read = parsers.read_docx(self.paper())
        qs = parsers.parse(read["lines"], "\n")["questions"]
        self.assertEqual([str(q["number"]) for q in qs], ["1", "2", "3", "4", "5", "6"])
        self.assertEqual(qs[0]["options"][:2], ["40 Ω", "25 Ω"])  # Symbol font turned into real characters
        self.assertEqual(qs[0]["options"][2], "500 × 10")
        self.assertIn("[[img:0:", qs[5]["text"])
        self.assertIn("A battery feeds", qs[5]["text"])
        self.assertEqual(read["kinds"], ["picture"])

    @unittest.skipUnless(__import__("shutil").which("soffice"), "needs LibreOffice")
    def test_gemini_reads_the_word_file_and_diagrams_are_attached(self):
        import ai
        import imports
        w = make_institute(n=0)
        conn = w["conn"]
        os.environ["QRAFTED_FIGURES"] = tempfile.mkdtemp()
        self.addCleanup(os.environ.pop, "QRAFTED_FIGURES", None)
        seen = []

        def fake(subject, topics, mime, data, **kw):
            seen.append(mime)
            return {"questions": [{"number": str(k), "text": f"Q{k} with $\\Omega$", "qtype": "mcq_single",
                                   "options": ["a", "b", "c", "d"], "answer": "", "has_figure": k == 6} for k in (1, 6)],
                    "answer_key": [{"number": "6", "answer": "C", "solution": ""}]}
        old = ai.extract_questions, ai.enabled
        ai.extract_questions, ai.enabled = fake, (lambda: True)
        try:
            b = imports.new_batch(conn, w["bank"], "docx", "paper.docx")
            info = imports.add_docx(conn, b, self.paper())
            self.assertEqual(info["reader"], "ai")
            for c in range(info["chunks"]):
                imports.extract_chunk(conn, b, c)
        finally:
            ai.extract_questions, ai.enabled = old
        self.assertEqual(set(seen), {"application/pdf"})
        items = {it["number"]: it for it in imports.batch_detail(conn, b)["items"]}
        self.assertNotIn("[[fig:", items["1"]["text"])
        self.assertRegex(items["6"]["text"], r"\[\[fig:\d+\|\d+\]\]")  # its diagram, from the Word file
        self.assertFalse(items["6"]["has_figure"])
        self.assertEqual(items["6"]["answer"], "C")  # answer-key entries from the pages are used


class ExportImportTests(unittest.TestCase):
    """"Export questions" from a bank and the website import put everything back, also for banks of an exam."""

    def test_round_trip_into_another_institute(self):
        import exporter
        figdir = tempfile.mkdtemp()
        os.environ["QRAFTED_FIGURES"] = figdir
        self.addCleanup(os.environ.pop, "QRAFTED_FIGURES", None)
        import io as _io
        from PIL import Image
        buf = _io.BytesIO()
        Image.new("RGB", (60, 40), "white").save(buf, "PNG")
        src = make_institute(n=0)
        c, bank = src["conn"], src["bank"]
        kin, opt = src["topics"]
        import figures as figs
        fid = figs.store_figure(c, bank, buf.getvalue())
        a = engine.add_question(c, bank, mcq(kin, f"A block on a ramp\n[[fig:{fid}|40]]\nFind the friction.", nature="numerical"))
        c.execute("UPDATE questions SET starred = 1 WHERE id = ?", (a,))
        engine.set_extra_topics(c, a, [opt], engine.workspace_row(c, bank))
        engine.add_question(c, bank, {"topic_id": kin, "qtype": "assertion_reason", "difficulty": 2, "text": "Read.",
                                      "assertion": "A is true.", "reason": "R explains it.", "answer": "A"})
        engine.add_question(c, bank, {"topic_id": opt, "qtype": "subjective", "difficulty": 3, "text": "Derive it.", "marks": "5", "answer": ""})
        data = exporter.workspace_zip(c, bank)  # a bank of an exam: no batch, no teacher

        dst = make_institute(n=0)
        d, target = dst["conn"], dst["bank"]
        admin = {"id": dst["admin"], "role": "admin", "name": "Admin"}
        ctx = Ctx(d, admin)
        ctx.raw = data
        res = server.ws_restore(ctx, target)
        self.assertEqual((res["added"], res["errors"], res["skipped"]), (3, [], 0))
        rows = {r["qtype"]: r for r in d.execute("SELECT * FROM questions WHERE workspace_id = ?", (target,))}
        q = rows["mcq_single"]
        self.assertEqual((q["starred"], q["nature"]), (1, "numerical"))
        new_fig = int(__import__("re").search(r"\[\[fig:(\d+)\|40\]\]", q["text"]).group(1))
        self.assertEqual(d.execute("SELECT workspace_id FROM figures WHERE id = ?", (new_fig,)).fetchone()[0], target)
        self.assertEqual([r[0] for r in d.execute("SELECT t.name FROM question_topics qt JOIN topics t ON t.id = qt.topic_id "
                                                  "WHERE qt.question_id = ?", (q["id"],))], ["Optics"])
        self.assertEqual(engine.ar_parts(rows["assertion_reason"]["extra"]), ("A is true.", "R explains it."))
        self.assertEqual(engine.extra_value(rows["subjective"]["extra"], "marks"), 5)
        again = server.ws_restore(ctx, target)  # nothing twice
        self.assertEqual((again["added"], again["skipped"]), (0, 3))
        bad = Ctx(d, admin)
        bad.raw = b"not a zip"
        with self.assertRaises(server.ApiError):
            server.ws_restore(bad, target)


if __name__ == "__main__":
    unittest.main()
