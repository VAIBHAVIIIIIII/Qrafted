"""Tiers: the owner turns features (add questions, make papers, online tests, results and analysis) on or off per
institute, and the server refuses what is off. Also the institute's own logo on the sign-in page."""
import os
import sqlite3
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import control  # noqa: E402
import printing  # noqa: E402
import server  # noqa: E402
import tenancy  # noqa: E402
from test_institutes import OWNER_PASSWORD, ServerCase, png_bytes, seed  # noqa: E402


class TierRules(unittest.TestCase):
    def test_presets_and_custom(self):
        self.assertEqual(control.tier_and_features("starter"), ("starter", ["papers"]))
        self.assertEqual(control.tier_and_features("standard"), ("standard", ["questions", "papers"]))
        self.assertEqual(control.tier_and_features(None), ("pro", list(control.FEATURES)))
        # features win over the tier, and come back in a fixed order
        self.assertEqual(control.tier_and_features("starter", ["cbt", "papers"]), ("custom", ["papers", "cbt"]))
        self.assertEqual(control.tier_and_features("pro", "analysis,questions"), ("custom", ["questions", "analysis"]))
        self.assertEqual(control.tier_and_features(None, []), ("custom", []))
        with self.assertRaises(control.ControlError):
            control.tier_and_features("gold")
        with self.assertRaises(control.ControlError):
            control.clean_features(["papers", "teleport"])

    def test_bad_stored_value_counts_as_everything(self):
        self.assertEqual(control.stored_features("not json"), list(control.FEATURES))
        self.assertEqual(control.stored_features('["cbt", "papers", "x"]'), ["papers", "cbt"])

    def test_every_listed_route_exists(self):
        registered = {(r.method, r.source) for r in server.ROUTES}
        for key in server._FEATURE_OF:
            self.assertIn(key, registered)


class OldControlDatabase(unittest.TestCase):
    def test_licences_from_before_tiers_keep_every_feature(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript("""
            CREATE TABLE institutes (id INTEGER PRIMARY KEY, slug TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
                contact TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL DEFAULT 0);
            CREATE TABLE licences (institute_id INTEGER PRIMARY KEY, plan TEXT NOT NULL DEFAULT 'yearly',
                access TEXT NOT NULL DEFAULT 'full', valid_until TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active',
                grace_full_days INTEGER NOT NULL DEFAULT 0, read_only_days INTEGER NOT NULL DEFAULT 7,
                retention_days INTEGER NOT NULL DEFAULT 90, updated_at REAL NOT NULL DEFAULT 0, paper_cap INTEGER);
            CREATE TABLE entitlements (institute_id INTEGER NOT NULL, exam TEXT NOT NULL, PRIMARY KEY (institute_id, exam));
            INSERT INTO institutes (id, slug, name) VALUES (1, 'old', 'Old Institute');
            INSERT INTO licences (institute_id, valid_until) VALUES (1, '2030-01-01');
            INSERT INTO entitlements VALUES (1, 'NEET');
        """)
        control.init(conn)
        inst = control.institute(conn, "old")
        self.assertEqual(inst["licence"]["features"], list(control.FEATURES))
        self.assertEqual(inst["licence"]["tier"], "pro")


class TierServerTests(ServerCase):
    def setUp(self):
        super().setUp()
        self.seeded = seed("tiny", "AAA", self.days(100))

    def ws_id(self, slug):
        return self.seeded["ws"]

    def admin(self, slug="tiny"):
        c = self.client()
        status, _ = c.login(slug, "admin")
        self.assertEqual(status, 200)
        return c

    def test_new_institutes_get_pro(self):
        c = self.admin()
        _, me = c.json("GET", "/api/me")
        self.assertEqual(me["licence"]["features"], list(control.FEATURES))
        self.assertEqual(me["licence"]["tier"], "pro")

    def test_starter_cannot_add_questions_but_can_view_and_make_papers(self):
        self.set_licence("tiny", tier="starter")
        c = self.admin()
        _, me = c.json("GET", "/api/me")
        self.assertEqual(me["licence"]["features"], ["papers"])
        self.assertEqual(me["licence"]["tier_name"], "Starter")
        ws = self.ws_id("tiny")
        status, body = c.json("POST", f"/api/ws/{ws}/questions", {"text": "New", "qtype": "numerical", "answer": "1"})
        self.assertEqual(status, 403)
        self.assertEqual(body.get("code"), "feature_off")
        self.assertIn("Add questions", body["error"])
        status, body = c.json("GET", f"/api/ws/{ws}/imports")
        self.assertEqual(body.get("code"), "feature_off")
        status, _ = c.json("GET", f"/api/ws/{ws}/questions")
        self.assertEqual(status, 200)  # the bank can still be read
        status, body = c.json("POST", f"/api/ws/{ws}/generate", {})
        self.assertNotEqual(body.get("code"), "feature_off")

    def test_papers_off_blocks_generating(self):
        self.set_licence("tiny", features=["questions"])
        c = self.admin()
        status, body = c.json("POST", f"/api/ws/{self.ws_id('tiny')}/generate", {})
        self.assertEqual((status, body.get("code")), (403, "feature_off"))

    def test_online_tests_and_analysis(self):
        self.set_licence("tiny", features=["questions", "papers", "cbt"])
        c = self.admin()
        status, _ = c.json("GET", "/api/admin/cbt")
        self.assertEqual(status, 200)
        status, _ = c.json("GET", "/api/admin/students")
        self.assertEqual(status, 200)  # students are part of online tests
        status, body = c.json("GET", "/api/admin/cbt/1/results")
        self.assertEqual((status, body.get("code")), (403, "feature_off"))
        status, body = c.json("GET", "/api/admin/students/1/profile")
        self.assertEqual(body.get("code"), "feature_off")

        self.set_licence("tiny", tier="standard")
        status, body = c.json("GET", "/api/admin/cbt")
        self.assertEqual((status, body.get("code")), (403, "feature_off"))
        status, body = c.json("GET", "/api/admin/students")
        self.assertEqual(body.get("code"), "feature_off")

    def test_students_cannot_sign_in_without_online_tests(self):
        self.set_licence("tiny", tier="standard")
        s = self.client()
        status, body = s.json("POST", "/api/cbt/s/login", {"institute": "tiny", "roll": "1", "password": "whatever-1"})
        self.assertEqual((status, body.get("code")), (403, "feature_off"))
        status, _ = s.json("GET", "/api/cbt/s/me")
        self.assertEqual(status, 200)

    def test_owner_sets_tier_and_features(self):
        cc = control.connect()
        control.init(cc)
        control.create_owner(cc, "owner", "Owner", OWNER_PASSWORD)
        cc.commit()
        cc.close()
        o = self.client()
        status, _ = o.json("POST", "/api/owner/login", {"username": "owner", "password": OWNER_PASSWORD})
        self.assertEqual(status, 200)
        _, me = o.json("GET", "/api/owner/me")
        self.assertEqual([t["code"] for t in me["tiers"]], ["starter", "standard", "pro"])
        self.assertEqual([f["code"] for f in me["features"]], list(control.FEATURES))
        status, body = o.json("PUT", "/api/owner/institutes/tiny/licence", {"tier": "standard"})
        self.assertEqual(status, 200)
        self.assertEqual(body["institute"]["licence"]["features"], ["questions", "papers"])
        status, body = o.json("PUT", "/api/owner/institutes/tiny/licence", {"features": ["papers", "analysis"]})
        self.assertEqual(body["institute"]["licence"]["tier"], "custom")
        _, hist = o.json("GET", "/api/owner/institutes/tiny/history")
        self.assertEqual(hist["history"][0]["detail"]["features"], ["papers", "analysis"])
        status, body = o.json("POST", "/api/owner/institutes", {
            "name": "Starter Classes", "slug": "starter-classes", "valid_until": self.days(30), "exams": ["NEET"],
            "tier": "starter"})
        self.assertEqual(status, 200, body)
        cc = control.connect()
        self.assertEqual(control.institute(cc, "starter-classes")["licence"]["features"], ["papers"])
        cc.close()


class LogoTests(ServerCase):
    def test_qrafted_logo_then_the_institutes_own(self):
        seed("tiny", "AAA", self.days(100))
        c = self.client()
        with open(os.path.join(server.STATIC_DIR, "brand", "logo.png"), "rb") as fh:
            default = fh.read()
        status, data = c.request("GET", "/brand/logo.png")
        self.assertEqual((status, data), (200, default))  # the only institute, no logo yet
        conn = tenancy.connect("tiny")
        printing.set_logo(conn, png_bytes((10, 200, 10)))
        conn.commit()
        own = printing.logo(conn)[1]
        conn.close()
        status, data = c.request("GET", "/brand/logo.png")
        self.assertEqual((status, data), (200, own))


if __name__ == "__main__":
    unittest.main()
