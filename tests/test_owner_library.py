"""The owner's PYQ library screen: add one question, upload a file, browse, tick and delete."""
import json
import os
import sqlite3
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import control  # noqa: E402
import tenancy  # noqa: E402
from test_institutes import OWNER_PASSWORD, ServerCase, png_bytes, seed  # noqa: E402
from test_library import KIN, make_library, num, numerical_template  # noqa: E402


class OwnerLibraryTests(ServerCase):
    def owner(self):
        cc = control.connect()
        control.init(cc)
        control.create_owner(cc, "owner", "Owner", OWNER_PASSWORD)
        cc.commit()
        cc.close()
        o = self.client()
        self.assertEqual(o.json("POST", "/api/owner/login", {"username": "owner", "password": OWNER_PASSWORD})[0], 200)
        return o

    def test_add_upload_browse_and_delete(self):
        o = self.owner()
        # an empty library lists nothing
        self.assertEqual(o.json("GET", "/api/owner/library/questions")[1]["total"], 0)
        topics = o.json("GET", "/api/owner/library/topics?subject=physics")[1]["topics"]
        self.assertIn(KIN, [t["key"] for t in topics])
        import base64
        pic = "data:image/png;base64," + base64.b64encode(png_bytes((10, 200, 10))).decode()
        status, res = o.json("POST", "/api/owner/library/questions", {
            "subject": "physics", "exams": "JEE_MAIN", "topic": KIN, "qtype": "mcq_single", "difficulty": 2,
            "text": "Sample owner question one", "opt_a": "1", "opt_b": "2", "opt_c": "3", "opt_d": "4", "answer": "B",
            "year": "2024", "figure_data": pic})
        self.assertEqual((status, res["result"]), (200, "added"), res)
        # missing exam is refused with a reason
        status, res = o.json("POST", "/api/owner/library/questions", {"subject": "physics", "topic": KIN, "qtype": "numerical",
                                                                      "difficulty": 1, "text": "No exam", "answer": "3"})
        self.assertEqual(status, 400)
        csv_text = ("type,difficulty,question,answer,topic\n"
                    "numerical,easy,Sample csv question A,4,%s\n"
                    "numerical,hard,Sample csv question B,5,%s\n"
                    "numerical,easy,,5,%s\n") % (KIN, KIN, KIN)
        status, res = o.json("POST", "/api/owner/library/upload", {"filename": "p.csv", "text": csv_text, "subject": "physics",
                                                                   "exams": ["JEE_MAIN", "NEET"], "year": "2023"})
        self.assertEqual(status, 200, res)
        self.assertEqual((res["added"], len(res["errors"])), (2, 1))
        self.assertEqual(res["errors"][0]["row"], 4)
        status, lst = o.json("GET", "/api/owner/library/questions?exam=NEET")
        self.assertEqual(lst["total"], 2)
        status, lst = o.json("GET", "/api/owner/library/questions")
        self.assertEqual(lst["total"], 3)
        first = next(q for q in lst["questions"] if q["figure_url"])
        status, body = o.request("GET", first["figure_url"])
        self.assertEqual(status, 200)
        self.assertEqual(o.json("GET", "/api/owner/library")[1]["questions"], 3)
        ids = o.json("GET", "/api/owner/library/questions?ids_only=1&q=csv")[1]["ids"]
        self.assertEqual(len(ids), 2)
        status, res = o.json("POST", "/api/owner/library/delete", {"ids": ids})
        self.assertEqual((res["deleted"], res["kept"]), (2, []))
        self.assertEqual(o.json("GET", "/api/owner/library/questions")[1]["total"], 1)
        # institutes cannot reach these routes
        seed("alpha", "AAA", self.days(200))
        t = self.client()
        t.login("alpha", "teacher")
        for method, path in (("GET", "/api/owner/library/questions"), ("POST", "/api/owner/library/delete"),
                             ("POST", "/api/owner/library/questions")):
            self.assertEqual(t.json(method, path, {"ids": [1]})[0], 401)

    def test_questions_in_an_institutes_paper_are_kept(self):
        seed("alpha", "AAA", self.days(200))
        make_library([num(i) for i in range(4)])
        t = self.client()
        t.login("alpha", "teacher")  # the first request brings the master subjects in
        conn = tenancy.connect("alpha")
        phys = conn.execute("SELECT id FROM subjects WHERE master_key = 'physics'").fetchone()[0]
        teacher = conn.execute("SELECT id FROM users WHERE username = 'teacher'").fetchone()[0]
        batch = conn.execute("SELECT id FROM batches").fetchone()[0]
        ws = conn.execute("INSERT INTO workspaces (teacher_id, subject_id, batch_id) VALUES (?, ?, ?)", (teacher, phys, batch)).lastrowid
        kin = conn.execute("SELECT id FROM topics WHERE master_key = ?", (KIN,)).fetchone()[0]
        tpl = numerical_template(conn, 2)
        conn.commit()
        conn.close()
        status, res = t.json("POST", f"/api/ws/{ws}/generate", {"template_id": tpl, "topic_ids": [kin], "library": True, "title": "L"})
        self.assertEqual(status, 200, res)
        o = self.owner()
        ids = o.json("GET", "/api/owner/library/questions?ids_only=1")[1]["ids"]
        status, res = o.json("POST", "/api/owner/library/delete", {"ids": ids})
        self.assertEqual((res["deleted"], len(res["kept"])), (2, 2))
        lib = sqlite3.connect(os.path.join(self.data, "library.db"))
        self.assertEqual(lib.execute("SELECT COUNT(*) FROM questions").fetchone()[0], 2)
        self.assertNotIn("Sample", json.dumps(o.json("GET", "/api/owner/institutes")[1]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
