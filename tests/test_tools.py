import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
import engine  # noqa: E402
import backup_export  # noqa: E402
from test_engine import make_world  # noqa: E402


class BackupTests(unittest.TestCase):
    def test_export_and_restore_round_trip(self):
        conn, ws, topics, _ = make_world(n_per_topic=3)
        engine.import_csv(conn, ws, "topic,type,difficulty,question,option_a,option_b,option_c,option_d,answer,solution\n"
                          "Kinematics,single,hard,Round trip $x^2$ question?,1,2,3,4,C,\n", source="pyq", source_ref="JEE Main 2021")
        out = tempfile.mkdtemp()
        files = backup_export.export_all(conn, out)
        self.assertTrue(any(f.endswith("questions.json") for f in files))
        data = json.load(open(os.path.join(out, "questions.json"), encoding="utf-8"))
        total = sum(len(w["questions"]) for w in data)
        self.assertEqual(total, conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0])
        self.assertFalse(any(f.endswith(".db") for f in os.listdir(out)))  # never the password hashes
        # restore into another batch's workspace
        batch2 = conn.execute("INSERT INTO batches (name) VALUES ('B')").lastrowid
        teacher = conn.execute("SELECT teacher_id, subject_id FROM workspaces WHERE id = ?", (ws,)).fetchone()
        ws2 = conn.execute("INSERT INTO workspaces (teacher_id, subject_id, batch_id) VALUES (?,?,?)",
                           (teacher["teacher_id"], teacher["subject_id"], batch2)).lastrowid
        csv_path = [f for f in files if f.endswith(".csv")][0]
        res = engine.import_csv(conn, ws2, open(csv_path, encoding="utf-8").read())
        self.assertEqual(res["errors"], [])
        self.assertEqual(res["added"], total)
        row = conn.execute("SELECT source, source_ref, difficulty FROM questions WHERE workspace_id = ? AND text LIKE 'Round trip%'", (ws2,)).fetchone()
        self.assertEqual((row[0], row[1], row[2]), ("pyq", "JEE Main 2021", 3))

    def test_database_copy(self):
        conn, ws, topics, _ = make_world(n_per_topic=1)
        target = os.path.join(tempfile.mkdtemp(), "copy.db")
        backup_export.copy_database(conn, target)
        self.assertGreater(os.path.getsize(target), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class PyqPictureTests(unittest.TestCase):
    def test_a_question_printed_as_a_picture_is_recognised(self):
        import load_pyq
        wide, narrow = (b"x", 100), (b"y", 40)
        self.assertTrue(load_pyq.printed_as_picture([wide], 0))  # NTA: the question is the picture
        self.assertTrue(load_pyq.printed_as_picture([narrow] * 4, 50))  # printed in pieces
        self.assertFalse(load_pyq.printed_as_picture([wide], 40))  # typed question with a wide diagram
        self.assertFalse(load_pyq.printed_as_picture([narrow], 0))  # a small diagram

