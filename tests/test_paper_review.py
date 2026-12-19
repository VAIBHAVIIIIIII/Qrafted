"""Reviewing a paper: edit a question from the paper (the bank is fixed), pick a replacement, notes per question."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import access  # noqa: E402
import db  # noqa: E402
import engine  # noqa: E402
import server  # noqa: E402
from test_roles import Ctx, make_institute, mcq, qids  # noqa: E402


class PaperReviewTests(unittest.TestCase):
    def setUp(self):
        self.w = make_institute(12)
        c = self.conn = self.w["conn"]
        self.maker = db.create_user(c, "maker", "Maker", "pass-word-1", "teacher")
        self.rev = db.create_user(c, "rev", "Reviewer", "pass-word-1", "teacher")
        self.other = db.create_user(c, "other", "Other", "pass-word-1", "teacher")
        c.execute("INSERT INTO grants (user_id, workspace_id, perm) VALUES (?, ?, 'generate')", (self.maker, self.w["bank"]))
        c.execute("INSERT INTO grants (user_id, workspace_id, perm) VALUES (?, ?, 'review_papers')", (self.rev, self.w["bank"]))
        c.execute("INSERT INTO grants (user_id, workspace_id, perm) VALUES (?, ?, 'print')", (self.other, self.w["bank"]))
        self.paper = engine.generate_paper(c, self.w["bank"], self.w["tpl"], self.w["topics"], {}, "P", seed=3,
                                           batch_ids=[self.w["a"]], created_by=self.maker)
        c.execute("UPDATE papers SET review_state = 'pending' WHERE id = ?", (self.paper,))
        self.item = c.execute("SELECT id, question_id FROM paper_items WHERE paper_id = ? ORDER BY id LIMIT 1", (self.paper,)).fetchone()
        c.commit()

    def ctx(self, uid, body=None, query=None):
        return Ctx(self.conn, {"id": uid, "role": "teacher", "name": "x"}, body, query)

    def test_the_reviewer_picks_a_replacement_from_a_short_list(self):
        r = server.paper_candidates(self.ctx(self.rev), str(self.paper), str(self.item["id"]))
        cands = r["candidates"]
        self.assertTrue(1 <= len(cands) <= 5)
        self.assertFalse(set(c["ref"] for c in cands) & qids(self.conn, self.paper))  # none already in the paper
        self.assertIn("text", cands[0])
        pick = cands[-1]["ref"]
        server.paper_replace(self.ctx(self.rev, {"item_id": self.item["id"], "choose": pick}), str(self.paper))
        self.assertIn(pick, qids(self.conn, self.paper))
        self.assertNotIn(self.item["question_id"], qids(self.conn, self.paper))

    def test_a_question_already_in_the_paper_cannot_be_chosen(self):
        inside = next(iter(qids(self.conn, self.paper) - {self.item["question_id"]}))
        with self.assertRaises(Exception):
            server.paper_replace(self.ctx(self.rev, {"item_id": self.item["id"], "choose": inside}), str(self.paper))

    def test_editing_from_the_paper_fixes_the_bank_question(self):
        qid = self.item["question_id"]
        got = server.paper_item_question(self.ctx(self.rev), str(self.paper), str(self.item["id"]))["question"]
        body = mcq(got["topic_id"], "Fixed text", got["difficulty"], paper_id=self.paper)
        server.ws_edit_question(self.ctx(self.rev, body), str(self.w["bank"]), str(qid))
        self.assertEqual(self.conn.execute("SELECT text FROM questions WHERE id = ?", (qid,)).fetchone()[0], "Fixed text")

    def test_only_the_papers_maker_or_reviewer_edits_and_only_its_own_questions(self):
        qid = self.item["question_id"]
        outside = next(r[0] for r in self.conn.execute("SELECT id FROM questions WHERE workspace_id = ?", (self.w["bank"],))
                       if r[0] not in qids(self.conn, self.paper))
        with self.assertRaises((server.ApiError, access.AccessError)):  # printing staff
            server.ws_edit_question(self.ctx(self.other, mcq(self.w["topics"][0], "x", paper_id=self.paper)), str(self.w["bank"]), str(qid))
        with self.assertRaises((server.ApiError, access.AccessError)):  # a question that is not in the paper
            server.ws_edit_question(self.ctx(self.rev, mcq(self.w["topics"][0], "x", paper_id=self.paper)), str(self.w["bank"]), str(outside))
        with self.assertRaises((server.ApiError, access.AccessError)):  # no paper given
            server.ws_edit_question(self.ctx(self.rev, mcq(self.w["topics"][0], "x")), str(self.w["bank"]), str(qid))

    def test_notes_on_questions_go_back_with_the_paper(self):
        server.paper_item_note(self.ctx(self.rev, {"note": "Option C is also right"}), str(self.paper), str(self.item["id"]))
        detail = engine.paper_detail(self.conn, self.paper)
        notes = [it["note"] for sec in detail["sections"] for it in sec["items"] if it["note"]]
        self.assertEqual(notes, ["Option C is also right"])
        server.paper_review(self.ctx(self.rev, {"action": "return", "note": ""}), str(self.paper))
        row = self.conn.execute("SELECT review_state, review_note FROM papers WHERE id = ?", (self.paper,)).fetchone()
        self.assertEqual(row["review_state"], "returned")
        self.assertIn("1 question", row["review_note"])
        server.paper_replace(self.ctx(self.maker, {"item_id": self.item["id"]}), str(self.paper))  # replaced: its note goes
        self.assertEqual(self.conn.execute("SELECT note FROM paper_items WHERE id = ?", (self.item["id"],)).fetchone()[0], "")

    def test_returning_with_no_note_at_all_is_refused(self):
        with self.assertRaises(server.ApiError):
            server.paper_review(self.ctx(self.rev, {"action": "return", "note": ""}), str(self.paper))


if __name__ == "__main__":
    unittest.main()
