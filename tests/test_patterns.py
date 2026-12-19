"""Exam packages, built-in patterns, JEE Advanced presets and sections on/off."""
import json
import os
import sys
import tempfile
import unittest
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import control  # noqa: E402
import db  # noqa: E402
import engine  # noqa: E402
import exams as exam_schedule  # noqa: E402
import patterns  # noqa: E402
import tenancy  # noqa: E402
from test_institutes import PASSWORD, ServerCase  # noqa: E402

ADV = patterns._spec_of(patterns.BUILTIN_BY_KEY["jee_adv"])


def counts(secs):
    return [s["count"] if s["on"] else None for s in secs]


def questions(secs):
    return sum(s["count"] * patterns.per_unit(s) for s in secs if s["on"])


def marks(secs):
    return sum(s["count"] * patterns.per_unit(s) * s["marks"] for s in secs if s["on"])


class PresetTests(unittest.TestCase):
    def test_every_official_preset_is_sixty_marks_per_subject(self):
        for i, p in enumerate(ADV["presets"]):
            with self.subTest(p["name"]):
                self.assertEqual(marks(patterns.resolve(ADV, None, i)), 60)

    def test_presets_match_the_official_papers(self):
        by = {p["name"]: counts(patterns.resolve(ADV, None, i)) for i, p in enumerate(ADV["presets"])}
        self.assertEqual(by["2025 Paper 1"], [4, 3, 6, 3, None])
        self.assertEqual(by["2025 Paper 2"], [4, 4, 8, None, None])
        self.assertEqual(by["2024 Paper 2"], [4, 3, 6, None, 2])
        self.assertEqual(by["2022 Paper 1"], [None, 6, 8, 4, None])
        secs = patterns.resolve(ADV, None, 0)
        self.assertEqual((secs[3]["marks"], secs[3]["negative"]), (4, 1))  # 2025 matching lists: +4 / -1
        self.assertEqual((secs[1]["marks"], secs[1]["negative"], secs[1]["partial"]), (4, 2, True))

    def test_switching_sections_off_keeps_the_number_of_questions(self):
        base = patterns.resolve(ADV)
        self.assertEqual(counts(base), [3, 3, 5, 2, 2])
        self.assertEqual(questions(base), 17)
        for on in ([0, 1, 2, 3], [0, 2], [1, 2, 4], [2]):
            with self.subTest(on=on):
                secs = patterns.resolve(ADV, None, None, on)
                self.assertEqual(questions(secs), 17)
                self.assertEqual([s["idx"] for s in secs if s["on"]], on)
                self.assertTrue(all(s["count"] >= 1 for s in secs if s["on"]))
        # a preset's own sections reproduce it exactly; turning one on takes from the others
        self.assertEqual(counts(patterns.resolve(ADV, None, 0, [0, 1, 2, 3])), [4, 3, 6, 3, None])
        more = patterns.resolve(ADV, None, 0, [0, 1, 2, 3, 4])
        self.assertEqual(questions(more), 16)
        self.assertGreaterEqual(more[4]["count"], 1)

    def test_paragraph_sections_count_whole_paragraphs(self):
        self.assertEqual(patterns.balance([None, None, None, None, (2, 2)], 17), [0, 0, 0, 0, 8])
        self.assertEqual(patterns.balance([(4, 1), None, None, None, (2, 2)], 9), [5, 0, 0, 0, 2])

    def test_at_least_one_section_stays_on(self):
        with self.assertRaises(ValueError):
            patterns.clean_layout(ADV, {"on": []})
        with self.assertRaises(ValueError):
            patterns.clean_layout(ADV, {"preset": 99})
        self.assertIsNone(patterns.clean_layout(ADV, {"preset": None, "on": None}))

    def test_subjects_have_their_own_counts_and_marks(self):
        neet = patterns._spec_of(patterns.BUILTIN_BY_KEY["neet"])
        cet = patterns._spec_of(patterns.BUILTIN_BY_KEY["mht_cet"])
        self.assertEqual(patterns.resolve(neet, "physics")[0]["count"], 45)
        self.assertEqual(patterns.resolve(neet, "botany")[0]["count"], 45)  # NEET: Botany 45 and Zoology 45
        self.assertEqual(patterns.resolve(neet, "zoology")[0]["count"], 45)
        self.assertEqual(marks(patterns.resolve(cet, "mathematics")), 100)
        self.assertEqual(marks(patterns.resolve(cet, "physics")), 50)
        self.assertEqual(patterns.resolve(cet, "biology")[0]["count"], 100)


class SyncTests(unittest.TestCase):
    def old_db(self):
        conn = db.connect(os.path.join(tempfile.mkdtemp(), "old.db"))
        conn.executescript(db.SCHEMA)
        db.migrate(conn)
        old = {"JEE Main style": [("Section A", "mcq_single", 20)], "JEE Advanced style": [("Section 1", "mcq_single", 4)],
               "JEE Advanced with paragraphs and matching": [("Section 1", "mcq_single", 3)],
               "JEE Advanced": [("My own", "numerical", 9)]}
        for name, secs in old.items():
            spec = {"difficulty_mix": {"1": .3, "2": .5, "3": .2}, "sections": [
                {"name": n, "qtype": q, "count": c, "marks": 4, "negative": 1, "partial": False, "instructions": ""} for n, q, c in secs]}
            conn.execute("INSERT INTO templates (name, spec) VALUES (?, ?)", (name, json.dumps(spec)))
        return conn

    def test_old_patterns_become_the_built_ins_in_place(self):
        conn = self.old_db()
        before = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM templates")}
        batch = conn.execute("INSERT INTO batches (name) VALUES ('A')").lastrowid
        conn.execute("INSERT INTO exams (name, exam_date, batch_id, template_id) VALUES ('E', '2099-01-01', ?, ?)",
                     (batch, before["JEE Advanced with paragraphs and matching"]))
        db.init_db(conn, create_admin=False)
        db.init_db(conn, create_admin=False)  # running it again changes nothing
        rows = {r["name"]: (r["id"], json.loads(r["spec"])) for r in conn.execute("SELECT id, name, spec FROM templates")}
        self.assertEqual(rows["JEE Main"][0], before["JEE Main style"])  # same id: exams and papers keep working
        self.assertEqual(rows["JEE Advanced"][0], before["JEE Advanced style"])
        self.assertEqual(rows["JEE Advanced"][1]["builtin"], "jee_adv")
        self.assertEqual(len(rows["JEE Advanced"][1]["sections"]), 5)
        self.assertIn("JEE Advanced (custom)", rows)  # the institute's own pattern of that name is kept, renamed
        self.assertTrue(rows["JEE Advanced with paragraphs and matching"][1]["retired"])  # an exam still uses it
        self.assertIn("NEET", rows)
        self.assertIn("MHT CET", rows)
        self.assertEqual(len(rows), 8)  # six built-in patterns (two boards), no example: only a brand-new institute gets one

    def test_an_unused_old_pattern_goes(self):
        conn = self.old_db()
        db.init_db(conn, create_admin=False)
        names = {r[0] for r in conn.execute("SELECT name FROM templates")}
        self.assertNotIn("JEE Advanced with paragraphs and matching", names)


class PackageRuleTests(unittest.TestCase):
    def setUp(self):
        tenancy.configure(tempfile.mkdtemp())
        self.cc = control.connect()
        control.init(self.cc)
        self.until = (control.today_ist() + timedelta(days=100)).isoformat()

    def tearDown(self):
        self.cc.close()
        tenancy.configure(None)

    def test_a_package_fixes_its_exams(self):
        control.add_institute(self.cc, "jee", "J", self.until, ["NEET"], access="jee")
        control.add_institute(self.cc, "cet", "C", self.until, [], access="mht_cet")
        control.add_institute(self.cc, "neet", "N", self.until, ["JEE_MAIN"], access="neet")
        control.add_institute(self.cc, "all", "A", self.until, [], access="full")
        lic = {s: control.institute(self.cc, s)["licence"] for s in ("jee", "cet", "neet", "all")}
        self.assertEqual(lic["jee"]["exams"], ["JEE_ADV", "JEE_MAIN"])
        self.assertEqual(lic["cet"]["exams"], ["MHT_CET"])
        self.assertEqual(lic["neet"]["exams"], ["NEET"])
        self.assertEqual(lic["all"]["exams"], sorted(control.EXAMS))
        self.assertEqual([lic[s]["custom_patterns"] for s in ("jee", "cet", "neet", "all")], [False, False, False, True])
        control.update_licence(self.cc, "jee", {"exams": ["NEET"]})  # ignored: the package decides
        self.assertEqual(control.institute(self.cc, "jee")["licence"]["exams"], ["JEE_ADV", "JEE_MAIN"])
        control.update_licence(self.cc, "jee", {"access": "mht_cet"})
        self.assertEqual(control.institute(self.cc, "jee")["licence"]["exams"], ["MHT_CET"])
        control.update_licence(self.cc, "jee", {"access": "neet"})
        self.assertEqual(control.institute(self.cc, "jee")["licence"]["exams"], ["NEET"])
        control.update_licence(self.cc, "jee", {"access": "full", "exams": ["JEE_MAIN"]})
        lic = control.institute(self.cc, "jee")["licence"]
        self.assertEqual((lic["access"], lic["exams"], lic["custom_patterns"]), ("full", ["JEE_MAIN"], True))
        with self.assertRaises(control.ControlError):
            control.update_licence(self.cc, "jee", {"access": "gold"})

    def test_licences_from_before_packages_are_full_access(self):
        self.cc.execute("CREATE TABLE old_licences AS SELECT * FROM licences")
        self.cc.execute("DROP TABLE licences")
        self.cc.execute("""CREATE TABLE licences (institute_id INTEGER PRIMARY KEY, plan TEXT NOT NULL DEFAULT 'yearly',
            valid_until TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active', grace_full_days INTEGER NOT NULL DEFAULT 0,
            read_only_days INTEGER NOT NULL DEFAULT 7, retention_days INTEGER NOT NULL DEFAULT 90,
            updated_at REAL NOT NULL DEFAULT 0)""")
        iid = self.cc.execute("INSERT INTO institutes (slug, name) VALUES ('old', 'Old')").lastrowid
        self.cc.execute("INSERT INTO licences (institute_id, valid_until) VALUES (?, ?)", (iid, self.until))
        control.init(self.cc)
        self.assertEqual(control.institute(self.cc, "old")["licence"]["access"], "full")


def physics_world(template_key):
    """A workspace with a physics (master subject) bank holding every question type and some paragraphs."""
    conn = db.connect(os.path.join(tempfile.mkdtemp(), "t.db"))
    db.init_db(conn)
    teacher = db.create_user(conn, "t1", "Teacher", "pw", "teacher")
    subj = conn.execute("INSERT INTO subjects (name, master_key) VALUES ('Physics', 'physics')").lastrowid
    batch = conn.execute("INSERT INTO batches (name) VALUES ('A')").lastrowid
    topic = conn.execute("INSERT INTO topics (subject_id, name) VALUES (?, 'Mechanics')", (subj,)).lastrowid
    ws = conn.execute("INSERT INTO workspaces (teacher_id, subject_id, batch_id) VALUES (?,?,?)", (teacher, subj, batch)).lastrowid
    for i in range(12):
        lvl = 1 + i % 3
        engine.add_question(conn, ws, {"topic_id": topic, "qtype": "mcq_single", "difficulty": lvl, "text": f"S{i}",
                                       "opt_a": "a", "opt_b": "b", "opt_c": "c", "opt_d": "d", "answer": "A"})
        engine.add_question(conn, ws, {"topic_id": topic, "qtype": "mcq_multi", "difficulty": lvl, "text": f"M{i}",
                                       "opt_a": "a", "opt_b": "b", "opt_c": "c", "opt_d": "d", "answer": "AB"})
        engine.add_question(conn, ws, {"topic_id": topic, "qtype": "numerical", "difficulty": lvl, "text": f"N{i}", "answer": "2"})
    tpl = conn.execute("SELECT id, spec FROM templates").fetchall()
    tpl = next(r["id"] for r in tpl if json.loads(r["spec"]).get("builtin") == template_key)
    return conn, ws, topic, batch, tpl


class GenerateTests(unittest.TestCase):
    def test_a_preset_paper_keeps_only_its_sections_and_marks(self):
        conn, ws, topic, _, tpl = physics_world("jee_adv")
        pid = engine.generate_paper(conn, ws, tpl, [topic], {}, "Adv", seed=3, layout={"preset": 1})  # 2025 Paper 2
        spec = json.loads(conn.execute("SELECT spec FROM papers WHERE id = ?", (pid,)).fetchone()["spec"])
        self.assertEqual([s["name"] for s in spec["sections"]], ["Single correct", "One or more correct", "Numerical value"])
        self.assertEqual(spec["preset"], "2025 Paper 2")
        d = engine.paper_detail(conn, pid)
        self.assertEqual([len(s["items"]) for s in d["sections"]], [4, 4, 8])

    def test_counts_follow_the_pattern_section_numbers(self):
        conn, ws, topic, _, tpl = physics_world("jee_adv")
        # sections 0 and 2 on; the teacher asks for 2 single and 3 numerical (keys are the pattern's indexes)
        pid = engine.generate_paper(conn, ws, tpl, [topic], {"0": 2, "2": 3}, "Adv", seed=3,
                                    levels={"2": {"easy": 1, "medium": 1, "hard": 1}}, layout={"on": [0, 2]})
        d = engine.paper_detail(conn, pid)
        self.assertEqual([(s["name"], len(s["items"])) for s in d["sections"]], [("Single correct", 2), ("Numerical value", 3)])
        self.assertEqual(sorted(i["difficulty"] for i in d["sections"][1]["items"]), [1, 2, 3])

    def test_switching_off_without_counts_rebalances(self):
        conn, ws, topic, _, tpl = physics_world("jee_adv")
        pid = engine.generate_paper(conn, ws, tpl, [topic], {}, "Adv", seed=3, layout={"on": [0, 1, 2]})
        d = engine.paper_detail(conn, pid)
        self.assertEqual(sum(len(s["items"]) for s in d["sections"]), 17)

    def test_a_package_without_the_pattern_is_refused(self):
        conn, ws, topic, _, tpl = physics_world("neet")
        with self.assertRaises(engine.EngineError):
            engine.generate_paper(conn, ws, tpl, [topic], {}, "N", allowed=lambda spec: patterns.visible(spec, ["JEE_MAIN"], False))

    def test_an_exam_fixes_the_layout_for_every_subject(self):
        conn, ws, topic, batch, tpl = physics_world("jee_adv")
        day = (control.today_ist() + timedelta(days=9)).isoformat()
        eid = exam_schedule.create_exam(conn, "Mock", day, batch, tpl, [ws], layout={"preset": 1})
        sec = conn.execute("SELECT id FROM exam_sections WHERE exam_id = ?", (eid,)).fetchone()["id"]
        pid = engine.generate_paper(conn, ws, 0, [topic], {}, "Mock", seed=1, exam_section_id=sec, layout={"on": [4]})
        d = engine.paper_detail(conn, pid)
        self.assertEqual([len(s["items"]) for s in d["sections"]], [4, 4, 8])  # the exam's 2025 Paper 2, not the request
        e = exam_schedule.exam_json(conn, exam_schedule.exam_row(conn, eid))
        self.assertEqual((e["preset"], e["marks_per_section"]), ("2025 Paper 2", 60))

    def test_the_maker_can_switch_sections_of_an_exam_paper(self):
        conn, ws, topic, batch, tpl = physics_world("jee_adv")
        day = (control.today_ist() + timedelta(days=9)).isoformat()
        eid = exam_schedule.create_exam(conn, "Mock", day, batch, tpl, [ws], layout={"preset": 1})
        sec = conn.execute("SELECT id FROM exam_sections WHERE exam_id = ?", (eid,)).fetchone()["id"]
        pid = engine.generate_paper(conn, ws, 0, [topic], {}, "Mock", seed=1, exam_section_id=sec, layout={"on": [0, 2]})
        d = engine.paper_detail(conn, pid)
        self.assertEqual(len(d["sections"]), 2)  # the middle section is off
        self.assertEqual(sum(len(s["items"]) for s in d["sections"]), 16)  # its questions are shared by the others


class PackageHttpTests(ServerCase):
    def institute(self, slug, access):
        cc = control.connect()
        control.init(cc)
        control.add_institute(cc, slug, slug.title(), self.days(100), [], access=access)
        cc.commit()
        cc.close()
        tenancy.create(slug, "admin", PASSWORD)
        c = self.client()
        status, me = c.login(slug, "admin")
        self.assertEqual(status, 200, me)
        return c, me

    def test_patterns_follow_the_package(self):
        jee, me = self.institute("jeeonly", "jee")
        self.assertEqual((me["licence"]["access"], me["licence"]["custom_patterns"]), ("jee", False))
        status, res = jee.json("GET", "/api/templates")
        self.assertEqual(sorted(t["name"] for t in res["templates"]), ["JEE Advanced", "JEE Main"])
        self.assertFalse(res["custom_patterns"])
        spec = {"sections": [{"name": "A", "qtype": "mcq_single", "count": 5, "marks": 4, "negative": 1}]}
        self.assertEqual(jee.json("POST", "/api/admin/templates", {"name": "Mine", "spec": spec})[0], 403)
        adv = next(t for t in res["templates"] if t["name"] == "JEE Advanced")
        self.assertEqual(jee.json("DELETE", f"/api/admin/templates/{adv['id']}")[0], 403)

        cet, _ = self.institute("cetonly", "mht_cet")
        self.assertEqual([t["name"] for t in cet.json("GET", "/api/templates")[1]["templates"]], ["MHT CET"])
        neet, _ = self.institute("neetonly", "neet")
        self.assertEqual([t["name"] for t in neet.json("GET", "/api/templates")[1]["templates"]], ["NEET"])

        full, _ = self.institute("everything", "full")
        res = full.json("GET", "/api/templates")[1]
        names = [t["name"] for t in res["templates"]]
        self.assertEqual(names[:4], ["JEE Main", "JEE Advanced", "NEET", "MHT CET"])
        self.assertIn("Chapter test (custom example)", names)
        status, made = full.json("POST", "/api/admin/templates", {"name": "Mine", "spec": spec})
        self.assertEqual(status, 200, made)
        builtin = next(t for t in res["templates"] if t["builtin"])
        status, err = full.json("PUT", f"/api/admin/templates/{builtin['id']}", {"name": "X", "spec": spec})
        self.assertEqual(status, 400, err)
        self.assertEqual(full.json("DELETE", f"/api/admin/templates/{builtin['id']}")[0], 400)

    def test_own_formats_keep_exams_time_and_subject_rules(self):
        full, _ = self.institute("everything", "full")
        spec = {"difficulty_mix": {"1": 0.2, "2": 0.5, "3": 0.3}, "exams": ["JEE_MAIN", "NOPE"], "duration_min": 150,
                "sections": [{"name": "A", "qtype": "mcq_single", "count": 20, "marks": 4, "negative": 1},
                             {"name": "Long", "qtype": "subjective", "count": 6, "marks": 5, "attempt": 4},
                             {"name": "Para", "qtype": "comprehension", "count": 2, "marks": 3, "per_unit": 3}],
                "subjects": {"Physics": {"sections": [{"count": 10, "marks": "x"}, {}, {"per_unit": 2}]}}}
        status, made = full.json("POST", "/api/admin/templates", {"name": "Mine", "spec": spec})
        self.assertEqual(status, 200, made)
        res = full.json("GET", "/api/templates")[1]
        mine = next(t for t in res["templates"] if t["id"] == made["id"])
        kept = mine["spec"]
        self.assertEqual((kept["exams"], kept["exam"], kept["duration_min"]), (["JEE_MAIN"], "JEE_MAIN", 150))
        self.assertEqual((kept["sections"][1]["attempt"], kept["sections"][2]["per_unit"]), (4, 3))
        self.assertEqual(kept["subjects"], {"physics": {"sections": [{"count": 10}, {}, {"per_unit": 2}]}})
        self.assertEqual(mine["used"], 0)
        too_many = dict(spec, sections=[dict(spec["sections"][1], attempt=9)])
        self.assertEqual(full.json("PUT", f"/api/admin/templates/{made['id']}", {"name": "Mine", "spec": too_many})[0], 400)
        self.assertEqual(full.json("PUT", f"/api/admin/templates/{made['id']}", {"name": "Mine", "spec": dict(spec, duration_min=5)})[0], 400)
        # Two exams: the format is for both and belongs to neither.
        both = dict(spec, exams=["JEE_MAIN", "NEET"])
        self.assertEqual(full.json("PUT", f"/api/admin/templates/{made['id']}", {"name": "Mine", "spec": both})[0], 200)
        kept = next(t for t in full.json("GET", "/api/templates")[1]["templates"] if t["id"] == made["id"])["spec"]
        self.assertEqual((kept["exams"], kept.get("exam")), (["JEE_MAIN", "NEET"], None))

        # An exam made with it takes its time; while it is used, deleting it says which exams use it.
        conn = tenancy.connect("everything")
        full.json("PUT", f"/api/admin/templates/{made['id']}", {"name": "Mine", "spec": spec})
        batch = conn.execute("INSERT INTO batches (name) VALUES ('B')").lastrowid
        teacher = db.create_user(conn, "t9", "Teacher", "pw", "teacher")
        subj = conn.execute("INSERT INTO subjects (name, master_key) VALUES ('Physics X', 'physics')").lastrowid
        ws = conn.execute("INSERT INTO workspaces (teacher_id, subject_id, batch_id, exam) VALUES (?,?,?, 'JEE_MAIN')",
                          (teacher, subj, batch)).lastrowid
        conn.commit()
        eid = exam_schedule.create_exam(conn, "Unit test 1", self.days(5), batch, made["id"], [ws])
        conn.commit()
        row = conn.execute("SELECT duration, domain FROM exams WHERE id = ?", (eid,)).fetchone()
        self.assertEqual((row["duration"], row["domain"]), ("2 hours 30 minutes", "JEE_MAIN"))
        own = exam_schedule.create_exam(conn, "Unit test 2", self.days(6), batch, made["id"], [ws], duration="1 hour")
        conn.commit()
        self.assertEqual(conn.execute("SELECT duration FROM exams WHERE id = ?", (own,)).fetchone()["duration"], "1 hour")
        conn.close()
        mine = next(t for t in full.json("GET", "/api/templates")[1]["templates"] if t["id"] == made["id"])
        self.assertEqual(mine["used"], 2)
        status, err = full.json("DELETE", f"/api/admin/templates/{made['id']}")
        self.assertEqual(status, 400)
        self.assertIn("Unit test 1, Unit test 2", json.dumps(err))

    def test_duration_text(self):
        self.assertEqual(patterns.duration_text({"duration_min": 180}), "3 hours")
        self.assertEqual(patterns.duration_text({"duration_min": 90}), "1 hour 30 minutes")
        self.assertEqual(patterns.duration_text({}), "")
        self.assertTrue(all(b["spec"]["duration_min"] == 180 for b in patterns.BUILTIN))

    def test_an_exam_cannot_use_a_pattern_outside_the_package(self):
        jee, _ = self.institute("jeeonly", "jee")
        conn = tenancy.connect("jeeonly")
        neet = next(r["id"] for r in conn.execute("SELECT id, spec FROM templates") if json.loads(r["spec"]).get("builtin") == "neet")
        batch = conn.execute("INSERT INTO batches (name) VALUES ('B')").lastrowid
        conn.commit()
        conn.close()
        status, err = jee.json("POST", "/api/admin/exams", {"name": "E", "exam_date": self.days(5), "batch_id": batch,
                                                             "template_id": neet, "workspace_ids": []})
        self.assertEqual(status, 400, err)


if __name__ == "__main__":
    unittest.main()
