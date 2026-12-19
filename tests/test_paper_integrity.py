"""Approval keeps incomplete exams out of printing and freezes the issued paper."""
import os
import sys
import unittest
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_institutes import ServerCase, png_bytes, seed  # noqa: E402
import engine  # noqa: E402
import figures  # noqa: E402
import tenancy  # noqa: E402


class PaperIntegrityTests(ServerCase):
    def setUp(self):
        super().setUp()
        self.seeded = seed("integrity", "Integrity", (self.today + timedelta(days=90)).isoformat())
        self.admin = self.client()
        self.assertEqual(self.admin.login("integrity", "admin")[0], 200)
        self.conn = tenancy.connect("integrity")
        self.addCleanup(self.conn.close)
        self.ws = self.seeded["ws"]
        self.topics = [r[0] for r in self.conn.execute("SELECT DISTINCT topic_id FROM questions WHERE workspace_id = ?", (self.ws,))]
        self.exam, self.section = self.conn.execute("SELECT exam_id, id FROM exam_sections").fetchone()

    def make_paper(self, count):
        status, out = self.admin.json("POST", f"/api/ws/{self.ws}/generate", {
            "exam_section_id": self.section, "topic_ids": self.topics, "counts": {"0": count, "1": 0},
        })
        self.assertEqual(status, 200, out)
        return out["paper_id"]

    def edit_question(self, qid, **changes):
        updates = ", ".join(f"{key} = ?" for key in changes)
        self.conn.execute(f"UPDATE questions SET {updates} WHERE id = ?", (*changes.values(), qid))
        self.conn.commit()

    def test_unready_section_cannot_reach_printing(self):
        short = self.make_paper(29)
        code, error = self.admin.json("POST", f"/api/papers/{short}/review", {"action": "approve"})
        self.assertEqual(code, 400, error)
        self.assertIn("28 of 29 questions", error["error"])
        self.assertIsNone(self.conn.execute("SELECT paper_id FROM exam_sections WHERE id = ?", (self.section,)).fetchone()[0])
        self.assertEqual(self.admin.json("GET", f"/api/papers/{short}?print=1")[0], 403)

        paper = self.make_paper(1)
        qid = self.conn.execute("SELECT question_id FROM paper_items WHERE paper_id = ?", (paper,)).fetchone()[0]
        self.edit_question(qid, answer="")
        code, error = self.admin.json("POST", f"/api/papers/{paper}/finalize")
        self.assertEqual(code, 400, error)
        self.assertIn("Missing answer keys", error["error"])
        self.assertIsNone(self.conn.execute("SELECT paper_id FROM exam_sections WHERE id = ?", (self.section,)).fetchone()[0])

        self.edit_question(qid, answer="A")
        code, result = self.admin.json("POST", f"/api/papers/{paper}/review", {"action": "approve"})
        self.assertEqual(code, 200, result)
        self.assertEqual(self.admin.json("GET", f"/api/papers/{paper}?print=1")[0], 200)
        self.assertEqual(self.admin.json("GET", f"/api/exams/{self.exam}/paper")[0], 200)

    def test_finalized_reprint_keeps_old_question_key_and_asset(self):
        paper = self.make_paper(1)
        qid = self.conn.execute("SELECT question_id FROM paper_items WHERE paper_id = ?", (paper,)).fetchone()[0]
        active = tenancy.activate("integrity")
        try:
            fid = figures.store_figure(self.conn, self.ws, png_bytes((45, 65, 140)))
            figures.set_whole(self.conn, fid, True)
            figures.set_scale(self.conn, fid, 65)
            old_href = f"/api/figures/{fid}"
            self.edit_question(qid, text=f"Approved stem [[fig:{fid}|70]]", answer="B", solution="Approved key", figure_id=fid)
            code, result = self.admin.json("POST", f"/api/papers/{paper}/finalize")
            self.assertEqual(code, 200, result)
            code, before = self.admin.json("GET", f"/api/papers/{paper}?print=1")
            self.assertEqual(code, 200)
            old_item = before["sections"][0]["items"][0]
            self.assertEqual(old_item["figure_url"], old_href)
            self.assertEqual(old_item["answer"], "B")

            self.edit_question(qid, text="Rewritten stem", answer="C", solution="Rewritten key", figure_id=None)
            figures.set_scale(self.conn, fid, 100)
            figures.set_whole(self.conn, fid, False)
            figures.purge_orphans(self.conn, min_age_days=0)
            self.conn.commit()

            code, after = self.admin.json("GET", f"/api/papers/{paper}?print=1")
            self.assertEqual(code, 200)
            self.assertEqual(after["sections"], before["sections"])
            self.assertEqual(self.admin.request("GET", old_href)[0], 200)
            code, exam = self.admin.json("GET", f"/api/exams/{self.exam}/paper")
            self.assertEqual(code, 200)
            self.assertEqual(exam["sections"][0]["items"][0], old_item)
        finally:
            tenancy.deactivate(active)

    def test_upgrade_preserves_existing_finalized_paper_as_it_is(self):
        paper = self.seeded["paper"]
        self.conn.execute("DELETE FROM paper_snapshots WHERE paper_id = ?", (paper,))
        self.conn.execute("DELETE FROM paper_snapshot_figures WHERE paper_id = ?", (paper,))
        self.conn.commit()
        before = engine.paper_detail(self.conn, paper)["sections"]
        engine.backfill_paper_snapshots(self.conn)
        self.conn.commit()
        self.conn.execute("UPDATE questions SET solution = 'Edited after upgrade'")
        self.conn.commit()
        self.assertEqual(engine.paper_detail(self.conn, paper)["sections"], before)


if __name__ == "__main__":
    unittest.main()
