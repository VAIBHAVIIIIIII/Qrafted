"""Phase 8: backups (consistent while writing, checked, pruned, copied off, restored), the per-institute export,
rate limits, the health check, Caddy's certificate question, and the deployment files."""
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
import zipfile
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
import backups  # noqa: E402
import exporter  # noqa: E402
import ratelimit  # noqa: E402
import server  # noqa: E402
import tenancy  # noqa: E402
from test_institutes import PASSWORD, ServerCase, seed  # noqa: E402
from test_library import make_library, paragraph  # noqa: E402


def read(path):
    with open(path) as fh:
        return fh.read()


class BackupTests(ServerCase):
    def setUp(self):
        super().setUp()
        self.alpha = seed("alpha", "AAA", self.days(200))
        self.beta = seed("beta", "BBB", self.days(200))
        make_library([paragraph(1)])
        self.out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.out, True)

    def test_archive_is_consistent_while_the_server_writes(self):
        stop = threading.Event()
        written = []

        def writer():  # an institute keeps adding rows during the backup
            conn = tenancy.connect("alpha")
            n = 0
            while not stop.is_set():
                conn.execute("INSERT INTO notifications (user_id, title) VALUES (1, ?)", (f"busy {n}",))
                conn.commit()
                written.append(n)
                n += 1
            conn.close()
        t = threading.Thread(target=writer)
        t.start()
        try:
            path = backups.make_archive(self.data, self.out)
        finally:
            stop.set()
            t.join()
        self.assertTrue(written)
        self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")  # holds password hashes: owner-only
        manifest = backups.verify(path)
        self.assertEqual(manifest["institutes"], ["alpha", "beta"])
        for name in ("control.db", "library.db", "institutes/alpha/qrafted.db", "institutes/beta/qrafted.db"):
            self.assertIn(name, manifest["files"])
        self.assertTrue(any(f.startswith("institutes/alpha/figures/") for f in manifest["files"]))
        self.assertFalse(any(f.endswith(("-wal", "-shm")) for f in manifest["files"]))
        # restore into a new folder: the same institutes, questions and pictures
        target = os.path.join(tempfile.mkdtemp(), "data")
        self.addCleanup(shutil.rmtree, os.path.dirname(target), True)
        self.assertIsNone(backups.restore(path, target))
        for slug in ("alpha", "beta"):
            a = sqlite3.connect(os.path.join(self.data, "institutes", slug, "qrafted.db"))
            b = sqlite3.connect(os.path.join(target, "institutes", slug, "qrafted.db"))
            self.assertEqual(a.execute("SELECT COUNT(*), MAX(text) FROM questions").fetchone(),
                             b.execute("SELECT COUNT(*), MAX(text) FROM questions").fetchone())
            a.close()
            b.close()
        with self.assertRaises(backups.BackupError):  # never over existing data without --force
            backups.restore(path, target)
        moved = backups.restore(path, target, force=True)
        self.assertTrue(os.path.isdir(moved))

    def test_one_institute_restore_and_damaged_archives(self):
        path = backups.make_archive(self.data, self.out)
        conn = tenancy.connect("alpha")
        conn.execute("UPDATE questions SET text = 'damaged by mistake'")  # something goes wrong after the backup
        conn.commit()
        conn.close()
        moved = backups.restore(path, self.data, institute="alpha")
        self.assertIn("before-restore", moved)
        self.assertNotIn(os.sep + "institutes" + os.sep, moved)  # kept out of institutes/: never served
        conn = tenancy.connect("alpha")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM questions WHERE text = 'damaged by mistake'").fetchone()[0], 0)
        conn.close()
        with self.assertRaises(backups.BackupError):
            backups.restore(path, self.data, institute="gamma")
        # a damaged file inside, a path that climbs out, a link
        bad = os.path.join(self.out, "bad.tar.gz")
        with tempfile.TemporaryDirectory() as tmp:
            backups.unpack(path, tmp)
            with open(os.path.join(tmp, "institutes", "beta", "qrafted.db"), "r+b") as fh:
                fh.seek(5000)
                fh.write(b"\x00garbage\x00" * 50)
            with tarfile.open(bad, "w:gz") as tar:
                for entry in os.listdir(tmp):
                    tar.add(os.path.join(tmp, entry), arcname=entry)
        with self.assertRaises(backups.BackupError):
            backups.verify(bad)
        for member in ("../evil.txt", "/etc/evil.txt"):
            evil = os.path.join(self.out, "evil.tar.gz")
            with tarfile.open(evil, "w:gz") as tar:
                info = tarfile.TarInfo(member)
                info.size = 1
                tar.addfile(info, fileobj=__import__("io").BytesIO(b"x"))
            with self.assertRaises(backups.BackupError):
                backups.restore(evil, os.path.join(self.out, "nowhere"))
        link = os.path.join(self.out, "link.tar.gz")
        with tarfile.open(link, "w:gz") as tar:
            info = tarfile.TarInfo("control.db")
            info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
            tar.addfile(info)
        with self.assertRaises(backups.BackupError):
            backups.verify(link)
        self.assertFalse(os.path.exists(os.path.join(self.out, "evil.txt")))

    def test_nightly_run_copy_off_and_status(self):
        offsite = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, offsite, True)
        copy = f"{sys.executable} -c \"import shutil, sys; shutil.copy(sys.argv[1], sys.argv[2])\" {{archive}} {offsite}"
        status = backups.run(self.data, self.out, copy_command=copy)
        self.assertTrue(status["ok"], status)
        self.assertTrue(status["copied"])
        self.assertEqual(os.listdir(offsite), [status["archive"]])
        self.assertEqual(backups.last_status(self.out)["archive"], status["archive"])
        failing = backups.run(self.data, self.out, copy_command=f"{sys.executable} -c \"raise SystemExit(3)\"",
                              now=datetime.now(backups.IST) + timedelta(seconds=5))
        self.assertFalse(failing["ok"])
        self.assertFalse(failing["copied"])
        self.assertIn("could not be copied", failing["error"])
        # the tool's exit status tells systemd
        env = dict(os.environ, QRAFTED_DATA=self.data, QRAFTED_BACKUP_DIR=self.out, QRAFTED_BACKUP_COPY="false")
        done = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "backup.py")], env=env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        # the owner panel sees how it went, never the archives
        owner = self.client()
        cc = __import__("control").connect()
        __import__("control").create_owner(cc, "boss", "Boss", "owner-pass-1")
        cc.commit()
        cc.close()
        owner.json("POST", "/api/owner/login", {"username": "boss", "password": "owner-pass-1"})
        os.environ["QRAFTED_BACKUP_DIR"] = self.out
        self.addCleanup(os.environ.pop, "QRAFTED_BACKUP_DIR", None)
        status, res = owner.json("GET", "/api/owner/backup")
        self.assertEqual(status, 200)
        self.assertFalse(res["last"]["ok"])
        self.assertNotIn("archive", res["last"])
        admin = self.client()
        admin.login("alpha", "admin")
        self.assertEqual(admin.json("GET", "/api/owner/backup")[0], 401)

    def test_pruning_keeps_days_and_weeks(self):
        start = datetime(2026, 1, 1, 2, 30)
        names = []
        for d in range(120):
            for hour in (2, 14):  # two archives some days: the newest of the day is kept
                names.append(backups.PREFIX + (start + timedelta(days=d, hours=hour - 2)).strftime("%Y%m%d-%H%M%S") + ".tar.gz")
        keep = backups.to_keep(names, keep_daily=14, keep_weekly=8)
        days = {n[len(backups.PREFIX):len(backups.PREFIX) + 8] for n in keep}
        newest = max(names, key=backups._when)
        self.assertIn(newest, keep)
        self.assertLessEqual(len(keep), 14 + 8)
        self.assertEqual(len(days), len(keep))  # one per day at most
        recent = sorted(names, key=backups._when)[-28:]
        self.assertTrue(all((n in keep) == (n.endswith("143000.tar.gz")) for n in recent))
        for n in names:
            open(os.path.join(self.out, n), "w").close()
        removed = backups.prune(self.out, 14, 8)
        self.assertEqual(len(backups.archives(self.out)), len(keep))
        self.assertEqual(len(removed), len(names) - len(keep))

    def test_institute_export(self):
        out = os.path.join(self.out, "alpha.zip")
        conn = tenancy.connect("alpha")
        token = tenancy.activate("alpha")
        try:
            exporter.institute_export(conn, out, "alpha", "Institute AAA")
        finally:
            tenancy.deactivate(token)
            conn.close()
        with zipfile.ZipFile(out) as z:
            names = z.namelist()
            blob = b"".join(z.read(n) for n in names)
            people = z.read("people.csv").decode()
            papers = json.loads(z.read("papers.json"))
        for want in ("README.txt", "questions/questions.json", "papers.json", "exams.json", "people.csv"):
            self.assertIn(want, names)
        self.assertTrue(any(n.startswith("questions/figures/") for n in names))
        self.assertIn(b"AAA", blob)
        self.assertNotIn(b"BBB", blob)  # only this institute
        self.assertNotIn("pw_hash", people)
        conn = tenancy.connect("alpha")
        for (h,) in conn.execute("SELECT pw_hash FROM users"):
            self.assertNotIn(h.encode(), blob)  # no password hashes anywhere
        conn.close()
        self.assertTrue(papers)
        # the full form is an archive of one institute, restorable with --institute
        full = backups.make_archive(self.data, self.out, only="alpha")
        manifest = backups.verify(full)
        self.assertEqual((manifest["institutes"], manifest["only"]), (["alpha"], "alpha"))
        self.assertNotIn("control.db", manifest["files"])
        with self.assertRaises(backups.BackupError):
            backups.restore(full, os.path.join(self.out, "fresh"))
        done = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "export_institute.py"), "--institute", "alpha",
                               "--out", os.path.join(self.out, "tool.zip"), "--data", self.data], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)


class RateLimitTests(ServerCase):
    def test_limiter_window(self):
        lim = ratelimit.Limiter()
        os.environ["QRAFTED_RATE_LOGIN_IP"] = "3/10"
        self.addCleanup(os.environ.pop, "QRAFTED_RATE_LOGIN_IP", None)
        for t in (0, 1, 2):
            lim.hit("login_ip", "1.2.3.4", now=t)
        with self.assertRaises(ratelimit.Limited) as ctx:
            lim.hit("login_ip", "1.2.3.4", now=3)
        self.assertEqual(ctx.exception.retry_after, 7)
        lim.hit("login_ip", "5.6.7.8", now=3)  # another address has its own count
        lim.hit("login_ip", "1.2.3.4", now=10.5)  # the window slid past the first one

    def test_client_address_behind_the_proxy(self):
        self.assertEqual(ratelimit.client_ip("127.0.0.1", "9.9.9.9"), "127.0.0.1")  # proxy not trusted: ignored
        os.environ["QRAFTED_TRUST_PROXY"] = "1"
        self.addCleanup(os.environ.pop, "QRAFTED_TRUST_PROXY", None)
        self.assertEqual(ratelimit.client_ip("127.0.0.1", "6.6.6.6, 9.9.9.9"), "9.9.9.9")  # the proxy's own entry
        self.assertEqual(ratelimit.client_ip("203.0.113.5", "9.9.9.9"), "203.0.113.5")  # not from this machine
        self.assertEqual(ratelimit.client_ip("127.0.0.1", "not-an-ip"), "127.0.0.1")

    def test_login_limits_over_http(self):
        seed("alpha", "AAA", self.days(200))
        os.environ.update(QRAFTED_RATE_LOGIN_USER="4/600", QRAFTED_RATE_LOGIN_IP="6/600", QRAFTED_TRUST_PROXY="1")
        for k in ("QRAFTED_RATE_LOGIN_USER", "QRAFTED_RATE_LOGIN_IP", "QRAFTED_RATE_TRUST_PROXY", "QRAFTED_TRUST_PROXY"):
            self.addCleanup(os.environ.pop, k, None)
        c = self.client()
        wrong = {"institute": "alpha", "username": "teacher", "password": "wrong-pass"}
        codes = [c.request("POST", "/api/login", wrong, headers={"X-Forwarded-For": "198.51.100.7"})[0] for _ in range(5)]
        self.assertEqual(codes, [401, 401, 401, 401, 429])  # this username from this address: 4 tries
        # the real person at another address can still sign in: wrong passwords can't lock an account
        right = dict(wrong, password=PASSWORD)
        self.assertEqual(c.request("POST", "/api/login", right, headers={"X-Forwarded-For": "198.51.100.8"})[0], 200)
        # another username from the same address: the address's own limit (6) comes next
        other = dict(wrong, username="admin")
        codes = [c.request("POST", "/api/login", other, headers={"X-Forwarded-For": "198.51.100.7"})[0] for _ in range(3)]
        self.assertEqual(codes, [401, 429, 429])
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", self.port)
        conn.request("POST", "/api/login", json.dumps(other), {"Content-Type": "application/json", "X-Forwarded-For": "198.51.100.7"})
        res = conn.getresponse()
        body = json.loads(res.read())
        self.assertEqual((res.status, body["code"]), (429, "rate_limited"))
        self.assertGreater(int(res.getheader("Retry-After")), 0)
        conn.close()
        # another address (here, this machine without the proxy header) is not affected
        self.assertEqual(self.client().login("alpha", "admin")[0], 200)

    def test_api_and_upload_limits(self):
        seed("alpha", "AAA", self.days(200))
        os.environ.update(QRAFTED_RATE_API_IP="5/600")
        self.addCleanup(os.environ.pop, "QRAFTED_RATE_API_IP", None)
        c = self.client()
        codes = [c.request("GET", "/api/health")[0] for _ in range(6)]
        self.assertEqual(codes, [200] * 5 + [429])
        self.assertEqual(c.request("GET", "/")[0], 200)  # the page itself is not counted
        os.environ.pop("QRAFTED_RATE_API_IP")
        ratelimit.LIMITER.reset()
        os.environ["QRAFTED_RATE_UPLOAD_IP"] = "2/600"
        self.addCleanup(os.environ.pop, "QRAFTED_RATE_UPLOAD_IP", None)
        c.login("alpha", "teacher")
        codes = [c.request("POST", "/api/ws/1/figures", raw=b"not an image")[0] for _ in range(3)]
        self.assertEqual(codes[-1], 429)
        self.assertNotIn(429, codes[:2])


class OpsTests(ServerCase):
    def test_health_and_certificate_question(self):
        seed("alpha", "AAA", self.days(200))
        c = self.client()
        self.assertEqual(c.json("GET", "/api/health"), (200, {"ok": True}))
        server.BASE_DOMAIN = "papers.test"
        ask = lambda name, **kw: c.request("GET", "/api/internal/tls-check?domain=" + name, **kw)[0]  # noqa: E731
        self.assertEqual(ask("papers.test"), 200)
        self.assertEqual(ask("alpha.papers.test"), 200)
        self.assertEqual(ask("ALPHA.papers.test."), 200)
        self.assertEqual(ask("gamma.papers.test"), 404)  # no such institute
        self.assertEqual(ask("alpha.evil.test"), 404)
        self.assertEqual(ask("x.alpha.papers.test"), 404)
        self.assertEqual(ask("alpha.papers.test", headers={"X-Forwarded-For": "9.9.9.9"}), 404)  # forwarded: a visitor
        server.BASE_DOMAIN = ""
        self.assertEqual(ask("alpha.papers.test"), 404)

    def test_deploy_files(self):
        d = os.path.join(ROOT, "deploy")
        unit = read(os.path.join(d, "qrafted.service"))
        for key in ("User=qrafted", "EnvironmentFile=/etc/qrafted/env", "ProtectSystem=strict", "NoNewPrivileges=yes",
                    "ReadWritePaths=/var/lib/qrafted", "--host 127.0.0.1", "UMask=0077"):
            self.assertIn(key, unit)
        timer = read(os.path.join(d, "qrafted-backup.timer"))
        self.assertIn("Asia/Kolkata", timer)
        self.assertIn("Persistent=true", timer)
        self.assertIn("tools/backup.py", read(os.path.join(d, "qrafted-backup.service")))
        caddy = read(os.path.join(d, "Caddyfile"))
        self.assertIn("ask http://127.0.0.1:8000/api/internal/tls-check", caddy)
        self.assertIn("respond @internal 404", caddy)
        self.assertIn("location /api/internal/ { return 404; }", read(os.path.join(d, "nginx.conf.example")))
        env = read(os.path.join(d, "env.example"))
        for line in env.splitlines():
            if re.match(r"(GEMINI_API_KEY|VAPID_PRIVATE_KEY|SMTP_PASSWORD)=", line):
                self.assertEqual(line.split("=", 1)[1], "", line)  # no secret in the example
        self.assertEqual(subprocess.run(["bash", "-n", os.path.join(d, "install.sh")]).returncode, 0)
        ignored = read(os.path.join(ROOT, ".gitignore"))
        for pattern in ("data/", "backups/", ".env"):
            self.assertIn(pattern, ignored)


if __name__ == "__main__":
    unittest.main()
