"""Gemini calls: a busy, overloaded or rate-limited service is tried again, then the fallback model; a wrong key fails
at once. A small local server stands in for Gemini."""
import io
import json
import os
import sys
import threading
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ai  # noqa: E402

ANSWER = {"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}, "finishReason": "STOP"}]}


class Fake(BaseHTTPRequestHandler):
    plan = []  # status codes to answer with, in order; then 200
    seen = []

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        Fake.seen.append(self.path.split("/")[-1].split(":")[0])
        code = Fake.plan.pop(0) if Fake.plan else 200
        error = {"message": "busy"}
        if isinstance(code, tuple):  # (status, error body)
            code, error = code
        body = json.dumps(ANSWER if code == 200 else {"error": error}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class RetryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        self.old = (ai.API_ROOT, os.environ.get("GEMINI_API_KEY"), os.environ.get("GEMINI_FALLBACK_MODEL"), os.environ.get("GEMINI_MODEL"))
        ai.API_ROOT = f"http://127.0.0.1:{self.server.server_port}/v1beta/models"
        os.environ["GEMINI_API_KEY"] = "test-key"
        os.environ["GEMINI_MODEL"] = "main-model"
        os.environ["GEMINI_FALLBACK_MODEL"] = "none"
        Fake.plan, Fake.seen = [], []
        self.waits = []

    def tearDown(self):
        ai.API_ROOT = self.old[0]
        for name, value in zip(("GEMINI_API_KEY", "GEMINI_FALLBACK_MODEL", "GEMINI_MODEL"), self.old[1:]):
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def call(self):
        return ai._call("hello", sleep=self.waits.append)

    def test_busy_then_answers(self):
        Fake.plan = [503, 429]
        self.assertEqual(json.loads(self.call()), {"ok": True})
        self.assertEqual(len(Fake.seen), 3)
        self.assertEqual(len(self.waits), 2)

    def test_falls_back_to_the_second_model(self):
        os.environ["GEMINI_FALLBACK_MODEL"] = "backup-model"
        Fake.plan = [503, 503, 503, 503]
        self.assertEqual(json.loads(self.call()), {"ok": True})
        self.assertEqual(Fake.seen, ["main-model"] * 4 + ["backup-model"])

    def test_gives_up_with_a_clear_message(self):
        Fake.plan = [503] * 10
        with self.assertRaises(ai.AiError) as err:
            self.call()
        self.assertIn("busy", str(err.exception))
        self.assertEqual(len(Fake.seen), 4)

    def test_a_wrong_key_is_not_retried(self):
        Fake.plan = [403]
        with self.assertRaises(ai.AiError):
            self.call()
        self.assertEqual(len(Fake.seen), 1)


class FallbackTests(RetryTests):
    """Dec 19 2026: backup models by default, a daily quota moves on at once, a model the key can't use is skipped."""

    def test_default_backups_are_tried(self):
        os.environ.pop("GEMINI_FALLBACK_MODEL", None)
        Fake.plan = [503] * 4
        self.assertEqual(json.loads(self.call()), {"ok": True})
        self.assertEqual(Fake.seen, ["main-model"] * 4 + [ai.DEFAULT_FALLBACKS[0]])

    def test_a_list_of_backups_and_a_missing_model(self):
        os.environ["GEMINI_FALLBACK_MODEL"] = "gone-model, backup-model"
        Fake.plan = [503] * 4 + [404]
        self.assertEqual(json.loads(self.call()), {"ok": True})
        self.assertEqual(Fake.seen, ["main-model"] * 4 + ["gone-model", "backup-model"])

    def test_a_daily_quota_moves_to_the_next_model_without_waiting(self):
        os.environ["GEMINI_FALLBACK_MODEL"] = "backup-model"
        daily = (429, {"message": "Quota exceeded", "details": [{"violations": [
            {"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}]})
        Fake.plan = [daily]
        self.assertEqual(json.loads(self.call()), {"ok": True})
        self.assertEqual(Fake.seen, ["main-model", "backup-model"])
        self.assertEqual(self.waits, [])

    def test_every_daily_quota_used_up_says_so(self):
        os.environ["GEMINI_FALLBACK_MODEL"] = "backup-model"
        daily = (429, {"message": "You exceeded your current quota: requests per day"})
        Fake.plan = [daily, daily]
        with self.assertRaises(ai.Busy) as err:
            self.call()
        self.assertTrue(err.exception.daily)
        self.assertIn("reading limit", str(err.exception))

    def test_gemini_retry_delay_is_respected(self):
        Fake.plan = [(429, {"message": "slow down", "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo",
                                                                  "retryDelay": "37s"}]})]
        self.call()
        self.assertEqual(self.waits, [37])

    def test_a_missing_main_model_is_a_clear_error(self):
        Fake.plan = [404]
        with mock.patch("sys.stderr", new_callable=io.StringIO) as log, self.assertRaises(ai.NotSetUp) as err:
            self.call()
        self.assertIn("not working on this server", str(err.exception))
        self.assertNotIn("GEMINI", str(err.exception))  # the screens never name the vendor or its settings
        self.assertIn("GEMINI_MODEL", log.getvalue())  # the owner finds the cause in the server log

    def test_cut_off_reply_is_reported(self):
        info = {}
        Fake.plan = []
        ai._call("x", info=info)
        self.assertEqual(info["finish"], "STOP")


if __name__ == "__main__":
    unittest.main()
