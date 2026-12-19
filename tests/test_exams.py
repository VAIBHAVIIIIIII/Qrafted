"""Phase 5: exam schedule, submission by finalizing, progress, assembly, reminders (sent once, Asia/Kolkata),
notification channels (in-app, web push, e-mail) and isolation between institutes."""
import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import control  # noqa: E402
import db  # noqa: E402
import engine  # noqa: E402
import exams  # noqa: E402
import notify  # noqa: E402
import tenancy  # noqa: E402
import webpush  # noqa: E402
from test_institutes import ServerCase, seed  # noqa: E402

IST = control.IST
TODAY = date(2027, 1, 10)
SPEC = {"difficulty_mix": {"1": 0.3, "2": 0.5, "3": 0.2},
        "sections": [{"name": "Section A", "qtype": "mcq_single", "count": 4, "marks": 4, "negative": 1, "partial": False, "instructions": ""},
                     {"name": "Section B", "qtype": "numerical", "count": 2, "marks": 4, "negative": 0, "partial": False, "instructions": ""}]}


def at(day, hour=10):
    return datetime(day.year, day.month, day.day, hour, 0, tzinfo=IST)


def make_school():
    """One batch with three subject workspaces (three teachers), an admin, and a small format."""
    conn = db.connect(os.path.join(tempfile.mkdtemp(), "s.db"))
    db.init_db(conn, admin_password="admin-pass-1")
    batch = conn.execute("INSERT INTO batches (name) VALUES ('Batch A')").lastrowid
    other_batch = conn.execute("INSERT INTO batches (name) VALUES ('Batch B')").lastrowid
    tpl = conn.execute("INSERT INTO templates (name, spec) VALUES ('Small', ?)", (json.dumps(SPEC),)).lastrowid
    world = {"conn": conn, "batch": batch, "tpl": tpl, "ws": {}, "teacher": {}, "topic": {}}
    for subject in ("Physics", "Chemistry", "Mathematics"):
        teacher = db.create_user(conn, subject.lower(), f"{subject} Teacher", "pw-123456", "teacher")
        sid = conn.execute("INSERT INTO subjects (name) VALUES (?)", (subject,)).lastrowid
        topic = conn.execute("INSERT INTO topics (subject_id, name) VALUES (?, ?)", (sid, f"{subject} topic")).lastrowid
        ws = conn.execute("INSERT INTO workspaces (teacher_id, subject_id, batch_id) VALUES (?, ?, ?)", (teacher, sid, batch)).lastrowid
        for i in range(10):
            engine.add_question(conn, ws, {"topic_id": topic, "qtype": "mcq_single", "difficulty": 1 + i % 3,
                                           "text": f"{subject} MCQ {i}", "opt_a": "a", "opt_b": "b", "opt_c": "c", "opt_d": "d", "answer": "A"})
            engine.add_question(conn, ws, {"topic_id": topic, "qtype": "numerical", "difficulty": 1 + i % 3,
                                           "text": f"{subject} number {i}", "answer": str(i)})
        world["ws"][subject], world["teacher"][subject], world["topic"][subject] = ws, teacher, topic
    world["other_ws"] = conn.execute("INSERT INTO workspaces (teacher_id, subject_id, batch_id) VALUES (?, ?, ?)",
                                     (world["teacher"]["Physics"], 1, other_batch)).lastrowid
    world["admin"] = conn.execute("SELECT id FROM users WHERE role = 'admin'").fetchone()[0]
    conn.commit()
    return world


class ExamWorld(unittest.TestCase):
    def setUp(self):
        self.w = make_school()
        self.conn = self.w["conn"]

    def exam(self, days=10, subjects=("Physics", "Chemistry", "Mathematics"), today=TODAY):
        return exams.create_exam(self.conn, "Unit test 3", (today + timedelta(days=days)).isoformat(), self.w["batch"],
                                 self.w["tpl"], [self.w["ws"][s] for s in subjects], today=today)

    def section(self, exam_id, subject):
        return self.conn.execute("SELECT id FROM exam_sections WHERE exam_id = ? AND workspace_id = ?",
                                 (exam_id, self.w["ws"][subject])).fetchone()[0]

    def submit(self, exam_id, subject, finalize=True):
        ws = self.w["ws"][subject]
        other_tpl = self.conn.execute("SELECT id FROM templates WHERE name = 'JEE Main'").fetchone()[0]
        pid = engine.generate_paper(self.conn, ws, other_tpl, [self.w["topic"][subject]], {}, f"{subject} paper",
                                    exam_section_id=self.section(exam_id, subject))
        if finalize:
            engine.finalize_paper(self.conn, pid)
        return pid


class ScheduleTests(ExamWorld):
    def test_exam_rules(self):
        with self.assertRaises(exams.ExamError):
            self.exam(days=-1)  # in the past
        with self.assertRaises(exams.ExamError):
            exams.create_exam(self.conn, "X", "2027-02-30", self.w["batch"], self.w["tpl"], [self.w["ws"]["Physics"]], today=TODAY)
        with self.assertRaises(exams.ExamError):  # a workspace of another batch
            exams.create_exam(self.conn, "X", "2027-02-01", self.w["batch"], self.w["tpl"], [self.w["other_ws"]], today=TODAY)
        with self.assertRaises(exams.ExamError):
            exams.create_exam(self.conn, "X", "2027-02-01", self.w["batch"], self.w["tpl"], [], today=TODAY)
        e = self.exam()
        info = exams.exam_json(self.conn, exams.exam_row(self.conn, e), TODAY)
        self.assertEqual([s["subject"] for s in info["sections"]], ["Physics", "Chemistry", "Mathematics"])
        self.assertEqual((info["submitted"], info["total"], info["complete"], info["days_left"]), (0, 3, False, 10))
        # each teacher was told about the new exam
        self.assertEqual(notify.unread(self.conn, self.w["teacher"]["Chemistry"]), 1)

    def test_finalizing_submits_with_the_exam_format(self):
        e = self.exam()
        pid = self.submit(e, "Physics", finalize=False)
        paper = self.conn.execute("SELECT template_id, exam_section_id FROM papers WHERE id = ?", (pid,)).fetchone()
        self.assertEqual(paper["template_id"], self.w["tpl"])  # the exam's format, whatever the teacher sent
        self.assertIsNone(self.conn.execute("SELECT paper_id FROM exam_sections WHERE id = ?", (paper["exam_section_id"],)).fetchone()[0])
        engine.finalize_paper(self.conn, pid)
        info = exams.exam_json(self.conn, exams.exam_row(self.conn, e), TODAY)
        self.assertEqual(info["submitted"], 1)
        self.assertEqual(info["sections"][0]["paper_id"], pid)
        self.assertGreaterEqual(notify.unread(self.conn, self.w["admin"]), 1)  # the admin hears about it

    def test_one_paper_per_section(self):
        e = self.exam()
        draft = self.submit(e, "Physics", finalize=False)
        self.submit(e, "Physics")  # another draft for the same section, finalized first
        with self.assertRaises(engine.EngineError):
            engine.finalize_paper(self.conn, draft)
        with self.assertRaises(exams.ExamError):  # no new paper for a submitted section
            self.submit(e, "Physics", finalize=False)
        with self.assertRaises(exams.ExamError):  # nor for a section of another workspace
            engine.generate_paper(self.conn, self.w["ws"]["Chemistry"], self.w["tpl"], [self.w["topic"]["Chemistry"]], {}, "x",
                                  exam_section_id=self.section(e, "Physics"))

    def test_return_section(self):
        e = self.exam()
        self.submit(e, "Physics")
        before = notify.unread(self.conn, self.w["teacher"]["Physics"])
        exams.return_section(self.conn, e, self.section(e, "Physics"), "Too easy")
        self.assertEqual(exams.exam_json(self.conn, exams.exam_row(self.conn, e), TODAY)["submitted"], 0)
        self.assertEqual(notify.unread(self.conn, self.w["teacher"]["Physics"]), before + 1)
        self.submit(e, "Physics")  # a new paper can be made and submitted
        self.assertEqual(exams.exam_json(self.conn, exams.exam_row(self.conn, e), TODAY)["submitted"], 1)


class AssemblyTests(ExamWorld):
    def test_assembly_order_numbering_and_key(self):
        e = self.exam()
        self.submit(e, "Physics")
        self.submit(e, "Chemistry")
        with self.assertRaises(exams.ExamError) as ctx:
            exams.assembled(self.conn, e)
        self.assertIn("Mathematics", str(ctx.exception))
        self.submit(e, "Mathematics")
        full = exams.assembled(self.conn, e)
        self.assertEqual([s["subject"] for s in full["subjects"]], ["Physics", "Chemistry", "Mathematics"])
        self.assertEqual([s["subject"] for s in full["sections"]], ["Physics"] * 2 + ["Chemistry"] * 2 + ["Mathematics"] * 2)
        items = [it for sec in full["sections"] for it in sec["items"]]
        self.assertEqual(len(items), 18)  # numbered 1..18 straight through by the screens
        self.assertTrue(all(it["answer"] for it in items))  # one answer key covers every question
        self.assertEqual(full["total_marks"], 3 * 24)
        self.assertTrue(items[0]["text"].startswith("Physics"))
        # the admin reorders the subjects before printing
        secs = [s["section_id"] for s in full["subjects"]]
        exams.reorder(self.conn, e, [secs[2], secs[0], secs[1]])
        again = exams.assembled(self.conn, e)
        self.assertEqual([s["subject"] for s in again["subjects"]], ["Mathematics", "Physics", "Chemistry"])
        self.assertTrue(again["sections"][0]["items"][0]["text"].startswith("Mathematics"))
        with self.assertRaises(exams.ExamError):
            exams.reorder(self.conn, e, secs[:2])

    def test_paragraphs_and_matrix_stay_whole(self):
        conn, ws, topic = self.conn, self.w["ws"]["Physics"], self.w["topic"]["Physics"]
        for k in range(2):
            engine.create_passage(conn, ws, {"topic_id": topic, "text": f"Shared paragraph {k}", "questions": [
                {"qtype": "numerical", "difficulty": 2, "text": f"Part {k}.{j}", "answer": "1"} for j in range(3)]})
        engine.add_question(conn, ws, {"topic_id": topic, "qtype": "matrix", "difficulty": 2, "text": "Match these",
                                       "left": ["a", "b"], "right": ["p", "q"], "answer": "A-P;B-Q"})
        spec = {"difficulty_mix": SPEC["difficulty_mix"], "sections": [
            {"name": "Paragraphs", "qtype": "comprehension", "count": 1, "marks": 3, "negative": 0, "partial": False, "instructions": ""},
            {"name": "Matrix", "qtype": "matrix", "count": 1, "marks": 8, "negative": 0, "partial": False, "instructions": ""}]}
        tpl = conn.execute("INSERT INTO templates (name, spec) VALUES ('Mixed', ?)", (json.dumps(spec),)).lastrowid
        e = exams.create_exam(conn, "Mixed test", "2027-02-01", self.w["batch"], tpl, [ws], today=TODAY)
        sec = self.section(e, "Physics")
        pid = engine.generate_paper(conn, ws, tpl, [topic], {}, "P", exam_section_id=sec)
        engine.finalize_paper(conn, pid)
        full = exams.assembled(conn, e)
        para = full["sections"][0]
        self.assertEqual(len({it["passage_id"] for it in para["items"]}), 1)
        self.assertEqual(len(para["items"]), 3)
        self.assertIn(str(para["items"][0]["passage_id"]), para["passages"])
        mx = full["sections"][1]["items"][0]
        self.assertEqual((mx["qtype"], mx["left"], mx["right"]), ("matrix", ["a", "b"], ["p", "q"]))


class ReminderTests(ExamWorld):
    def sent(self, day, hour=10, **kw):
        return exams.run_reminders(self.conn, now=at(day, hour), **kw)

    def test_seven_days_then_the_day_before_once_each(self):
        exam_day = TODAY + timedelta(days=10)
        e = self.exam(days=10)
        self.submit(e, "Chemistry")
        self.assertEqual(self.sent(exam_day - timedelta(days=8)), [])  # not yet
        week = self.sent(exam_day - timedelta(days=7), hour=7)
        self.assertEqual(week, [])  # before 08:00 in India
        week = self.sent(exam_day - timedelta(days=7))
        who = {(r["user_id"], r["kind"]) for r in week}
        self.assertEqual(who, {(self.w["teacher"]["Physics"], "7d"), (self.w["teacher"]["Mathematics"], "7d"),
                               (self.w["admin"], "7d_summary")})  # Chemistry is in: no reminder
        self.assertEqual(self.sent(exam_day - timedelta(days=7), hour=18), [])  # the same day again: nothing
        self.assertEqual(self.sent(exam_day - timedelta(days=5)), [])  # later in the week: nothing
        self.submit(e, "Physics")
        day_before = self.sent(exam_day - timedelta(days=1))
        self.assertEqual({(r["user_id"], r["kind"]) for r in day_before},
                         {(self.w["teacher"]["Mathematics"], "1d"), (self.w["admin"], "1d_summary")})
        self.assertEqual(self.sent(exam_day - timedelta(days=1), hour=20), [])
        self.assertEqual(self.sent(exam_day + timedelta(days=1)), [])  # after the exam: nothing
        notes = notify.listing(self.conn, self.w["teacher"]["Mathematics"])
        self.assertTrue(any("tomorrow" in n["title"] for n in notes))
        summary = [n for n in notify.listing(self.conn, self.w["admin"]) if "missing" in n["title"]]
        self.assertIn("Mathematics (Mathematics Teacher)", summary[0]["body"])

    def test_exam_set_inside_the_week_and_a_missed_day_before(self):
        e = self.exam(days=3)
        first = self.sent(TODAY)
        self.assertEqual({r["kind"] for r in first}, {"7d", "7d_summary"})
        # the server was down the day before: the reminder goes out on the day itself, once
        late = self.sent(TODAY + timedelta(days=3))
        self.assertEqual({r["kind"] for r in late}, {"1d", "1d_summary"})
        self.assertEqual(self.sent(TODAY + timedelta(days=3), hour=15), [])
        # moving the date gives the exam fresh reminders
        exams.update_exam(self.conn, e, exam_date=(TODAY + timedelta(days=20)).isoformat())
        self.assertEqual({r["kind"] for r in self.sent(TODAY + timedelta(days=13))}, {"7d", "7d_summary"})

    def test_channels_push_then_email(self):
        self.exam(days=5)
        teacher = self.w["teacher"]["Physics"]
        self.conn.execute("UPDATE users SET email = 'phys@example.com' WHERE id = ?", (teacher,))
        self.conn.execute("INSERT INTO push_subscriptions (user_id, endpoint, p256dh, auth) VALUES (?, ?, ?, ?)",
                          (self.w["teacher"]["Chemistry"], "https://fcm.googleapis.com/fcm/send/x", "k", "a"))
        pushed, mailed = [], []

        def push_sender(sub, message):
            pushed.append((sub["endpoint"], message["title"]))

        class FakeSMTP:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def login(self, *a):
                pass

            def send_message(self, msg):
                mailed.append((msg["To"], msg["Subject"]))
        old = dict(os.environ)
        os.environ.update(VAPID_PUBLIC_KEY="x", VAPID_PRIVATE_KEY="y", SMTP_HOST="smtp.example.com")
        try:
            sent = self.sent(TODAY, push_sender=push_sender, smtp=FakeSMTP())
        finally:
            os.environ.clear()
            os.environ.update(old)
        by_user = {r["user_id"]: r["channels"] for r in sent}
        self.assertEqual(by_user[self.w["teacher"]["Chemistry"]], ["app", "push"])
        self.assertEqual(by_user[teacher], ["app", "email"])  # no phone subscribed: e-mail is the fallback
        self.assertEqual(by_user[self.w["teacher"]["Mathematics"]], ["app"])  # neither: the in-app list only
        self.assertEqual([m[0] for m in mailed], ["phys@example.com"])
        self.assertIn("Unit test 3", mailed[0][1])
        logged = self.conn.execute("SELECT channels FROM reminder_log WHERE user_id = ?", (teacher,)).fetchone()[0]
        self.assertEqual(logged, "app,email")


class WebPushTests(unittest.TestCase):
    def test_rfc8291_example(self):
        from cryptography.hazmat.backends import default_backend
        from cryptography.hazmat.primitives.asymmetric import ec
        key = ec.derive_private_key(int.from_bytes(webpush.unb64u("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"),
                                    ec.SECP256R1(), default_backend())
        out = webpush.encrypt(b"When I grow up, I want to be a watermelon",
                              "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
                              "BTBZMqHH6r4Tts7J_aSIgg", salt=webpush.unb64u("DGv6ra1nlYgDCS1FRnbzlw"), server_key=key)
        self.assertEqual(webpush.b64u(out), "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6Tlz"
                         "AC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")

    def test_vapid_signature_verifies(self):
        from cryptography.hazmat.backends import default_backend
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
        pub, priv = webpush.generate_vapid_keys()
        old = dict(os.environ)
        os.environ.update(VAPID_PUBLIC_KEY=pub, VAPID_PRIVATE_KEY=priv, VAPID_SUBJECT="mailto:ops@example.com")
        try:
            header = webpush.vapid_header("https://fcm.googleapis.com/fcm/send/abc", now=1000)
        finally:
            os.environ.clear()
            os.environ.update(old)
        token = header.split("t=")[1].split(",")[0]
        head, body, sig = token.split(".")
        claims = json.loads(webpush.unb64u(body))
        self.assertEqual((claims["aud"], claims["sub"], claims["exp"]), ("https://fcm.googleapis.com", "mailto:ops@example.com", 1000 + 43200))
        raw = webpush.unb64u(sig)
        key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), webpush.unb64u(pub))
        key.verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
                   f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256()))  # raises if wrong
        self.assertTrue(header.endswith("k=" + pub))

    def test_only_browser_push_services(self):
        good = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc",
                "keys": {"p256dh": "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
                         "auth": "BTBZMqHH6r4Tts7J_aSIgg"}}
        self.assertEqual(webpush.check_subscription(good)[0], good["endpoint"])
        for bad in ("http://fcm.googleapis.com/x", "https://127.0.0.1/x", "https://evil.example/fcm.googleapis.com",
                    "https://fcm.googleapis.com.evil.example/x", "https://user@fcm.googleapis.com/x",
                    "https://fcm.googleapis.com:8443/x", "file:///etc/passwd"):
            with self.assertRaises(webpush.PushError, msg=bad):
                webpush.check_subscription(dict(good, endpoint=bad))
        with self.assertRaises(webpush.PushError):
            webpush.check_subscription(dict(good, keys={"p256dh": "AAAA", "auth": "BBBB"}))
        self.assertTrue(webpush.check_endpoint("https://web.push.apple.com/abc"))

    def test_gone_subscription_is_removed(self):
        conn = make_school()["conn"]
        uid = conn.execute("SELECT id FROM users WHERE role = 'teacher'").fetchone()[0]
        conn.execute("INSERT INTO push_subscriptions (user_id, endpoint, p256dh, auth) VALUES (?, ?, 'k', 'a')",
                     (uid, "https://fcm.googleapis.com/fcm/send/old"))

        def gone(sub, message):
            raise webpush.Gone("410")
        old = dict(os.environ)
        os.environ.update(VAPID_PUBLIC_KEY="x", VAPID_PRIVATE_KEY="y")
        try:
            self.assertFalse(notify.send_push(conn, uid, {"title": "t"}, gone))
        finally:
            os.environ.clear()
            os.environ.update(old)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM push_subscriptions").fetchone()[0], 0)


class ExamHttpTests(ServerCase):
    def test_exam_flow_and_roles(self):
        info = seed("alpha", "AAA", self.days(200))
        seed("beta", "BBB", self.days(200))
        admin, teacher = self.client(), self.client()
        admin.login("alpha", "admin")
        teacher.login("alpha", "teacher")
        conn = tenancy.connect("alpha")
        batch = conn.execute("SELECT batch_id FROM workspaces WHERE id = ?", (info["ws"],)).fetchone()[0]
        tpl = conn.execute("SELECT id FROM templates WHERE name LIKE 'JEE Main%'").fetchone()[0]
        topics = [r[0] for r in conn.execute("SELECT id FROM topics WHERE name LIKE 'Topic % AAA'")]
        conn.close()
        day = (self.today + timedelta(days=5)).isoformat()
        body = {"name": "Mock AAA", "exam_date": day, "batch_id": batch, "template_id": tpl, "workspace_ids": [info["ws"]]}
        self.assertEqual(teacher.json("POST", "/api/admin/exams", body)[0], 403)  # admins only
        status, res = admin.json("POST", "/api/admin/exams", body)
        self.assertEqual(status, 200, res)
        eid = res["id"]
        status, mine = teacher.json("GET", "/api/my/exams")
        self.assertIn("Mock AAA", [s["exam"] for s in mine["sections"]])
        self.assertIn("Mock AAA", [s["exam"] for s in admin.json("GET", "/api/my/exams")[1]["sections"]])  # the head admin may make any
        sec = next(s["id"] for s in mine["sections"] if s["exam"] == "Mock AAA")
        status, res = teacher.json("POST", f"/api/ws/{info['ws']}/generate", {"template_id": tpl, "topic_ids": topics, "exam_section_id": sec})
        self.assertEqual(status, 200, res)
        pid = res["paper_id"]
        self.assertEqual(admin.json("GET", f"/api/admin/exams/{eid}/paper")[0], 409)  # not in yet
        self.assertEqual(admin.json("GET", f"/api/papers/{pid}")[0], 200)  # the head admin may open every bank and paper
        status, paper = teacher.json("GET", f"/api/papers/{pid}")
        self.assertEqual(paper["exam"]["name"], "Mock AAA")
        self.assertEqual(teacher.json("POST", f"/api/papers/{pid}/finalize", {})[0], 403)  # not their own paper
        self.assertEqual(teacher.json("GET", f"/api/papers/{pid}?print=1")[0], 403)  # paper makers do not print
        self.assertEqual(admin.json("POST", f"/api/papers/{pid}/finalize", {})[0], 200)
        status, e = admin.json("GET", f"/api/admin/exams/{eid}")
        self.assertTrue(e["complete"])
        self.assertEqual(admin.json("DELETE", f"/api/admin/templates/{tpl}")[0], 400)  # in use by the exam
        status, full = admin.json("GET", f"/api/admin/exams/{eid}/paper")
        self.assertEqual(status, 200)
        self.assertEqual(len(full["subjects"]), 1)
        self.assertEqual(teacher.json("GET", f"/api/admin/exams/{eid}/paper")[0], 403)
        # notifications are per person
        status, notes = admin.json("GET", "/api/notifications")
        self.assertTrue(any("is in for Mock AAA" in n["title"] for n in notes["items"]))
        status, tnotes = teacher.json("GET", "/api/notifications")
        self.assertFalse(any("is in for" in n["title"] for n in tnotes["items"]))
        self.assertEqual(admin.json("POST", "/api/notifications/read", {})[1]["unread"], 0)
        self.assertEqual(admin.json("GET", "/api/me")[1]["user"]["unread"], 0)
        # read-only week: exams cannot be made, notifications can still be read
        self.set_licence("alpha", valid_until=self.days(-2))
        self.assertEqual(admin.json("POST", "/api/admin/exams", dict(body, name="Late"))[0], 403)
        self.assertEqual(admin.json("POST", "/api/notifications/read", {})[0], 200)
        self.assertEqual(admin.json("GET", f"/api/admin/exams/{eid}/paper")[0], 200)

    def test_push_subscription_routes(self):
        seed("alpha", "AAA", self.days(200))
        t = self.client()
        t.login("alpha", "teacher")
        sub = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc",
               "keys": {"p256dh": "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
                        "auth": "BTBZMqHH6r4Tts7J_aSIgg"}}
        self.assertEqual(t.json("GET", "/api/push/key")[1], {"enabled": False, "public_key": ""})
        self.assertEqual(t.json("POST", "/api/push/subscribe", {"subscription": sub})[0], 400)  # not set up
        pub, priv = webpush.generate_vapid_keys()
        old = dict(os.environ)
        os.environ.update(VAPID_PUBLIC_KEY=pub, VAPID_PRIVATE_KEY=priv)
        try:
            self.assertEqual(t.json("GET", "/api/push/key")[1]["public_key"], pub)
            self.assertEqual(t.json("POST", "/api/push/subscribe", {"subscription": sub})[0], 200)
            bad = dict(sub, endpoint="https://127.0.0.1:9/steal")
            self.assertEqual(t.json("POST", "/api/push/subscribe", {"subscription": bad})[0], 400)
        finally:
            os.environ.clear()
            os.environ.update(old)
        conn = tenancy.connect("alpha")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM push_subscriptions").fetchone()[0], 1)
        conn.close()
        self.assertEqual(t.json("POST", "/api/push/unsubscribe", {"endpoint": sub["endpoint"]})[0], 200)

    def test_reminder_pass_skips_inactive_institutes(self):
        a = seed("alpha", "AAA", self.days(200))
        b = seed("beta", "BBB", self.days(-2))  # read-only week
        for slug, info in (("alpha", a), ("beta", b)):
            conn = tenancy.connect(slug)
            batch = conn.execute("SELECT batch_id FROM workspaces WHERE id = ?", (info["ws"],)).fetchone()[0]
            tpl = conn.execute("SELECT id FROM templates LIMIT 1").fetchone()[0]
            exams.create_exam(conn, "Soon", (self.today + timedelta(days=3)).isoformat(), batch, tpl, [info["ws"]], today=self.today)
            conn.commit()
            conn.close()
        now = datetime.now(IST).replace(hour=12)
        first = exams.reminder_pass(now=now)
        self.assertNotIn("beta", first)
        self.assertGreaterEqual(first["alpha"], 2)  # the teacher and the admin
        self.assertEqual(exams.reminder_pass(now=now)["alpha"], 0)  # sent once


if __name__ == "__main__":
    unittest.main()
