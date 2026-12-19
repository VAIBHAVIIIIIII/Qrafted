"""A practice run of an online test with many students at once (default 1000), against a real Qrafted server.

It makes a throwaway data folder with one institute, a JEE Main exam (Physics, Chemistry, Mathematics: 75
questions, some with pictures), the students and an online test that is open now; starts server.py on it; then
every student, each on their own connection:
  1. signs in (spread over the first part of the run, as students arrive),
  2. opens the test, all at the same moment (the start-time rush),
  3. answers questions and saves every few seconds, loading each question's picture as a real screen would,
  4. submits when the time ends (the test page spreads that over 15 s; --submit-spread 0 sends all at once), and opens the result.
It prints how long each kind of request took (median, 95th and 99th percentile, slowest) and any errors.

    python3 tools/cbt_load_test.py                     # 1000 students, a 3-minute test
    python3 tools/cbt_load_test.py --students 300 --minutes 1
    python3 tools/cbt_load_test.py --save-every 20     # seconds between one student's saves (the screen: about 3-30)

Run it on the server itself (with the real service stopped, or on another port) to see what that machine can take.
Nothing outside the throwaway folder is touched; it is deleted at the end unless --keep is given.
"""
import argparse
import http.client
import json
import os
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from datetime import timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

SLUG = "loadtest"
PASSWORD = "load-pass-1"


def png(seed):
    try:
        from PIL import Image
        import io
        buf = io.BytesIO()
        Image.new("RGB", (900, 500), ((seed * 53) % 255, (seed * 97) % 255, 140)).save(buf, "PNG")
        return buf.getvalue()
    except ImportError:  # a tiny valid PNG
        import base64
        return base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def seed_world(data, students):
    import cbt
    import control
    import db
    import engine
    import exams
    import figures
    import tenancy
    tenancy.configure(data)
    os.environ["QRAFTED_DATA"] = data
    cc = control.connect()
    control.init(cc)
    control.add_institute(cc, SLUG, "Load test institute", (control.today_ist() + timedelta(days=60)).isoformat(), ["JEE_MAIN"])
    cc.commit()
    cc.close()
    tenancy.create(SLUG, "admin", PASSWORD)
    conn = tenancy.connect(SLUG)
    token = tenancy.activate(SLUG)
    try:
        teacher = db.create_user(conn, "teacher", "Teacher", PASSWORD, "teacher")
        batch = conn.execute("INSERT INTO batches (name, exam) VALUES ('JEE 2027', 'JEE_MAIN')").lastrowid
        wss, topics_of = [], {}
        for subject in ("Physics", "Chemistry", "Mathematics"):
            sid = conn.execute("INSERT INTO subjects (name) VALUES (?)", (subject + " load",)).lastrowid
            ws = conn.execute("INSERT INTO workspaces (teacher_id, subject_id, batch_id) VALUES (?, ?, ?)", (teacher, sid, batch)).lastrowid
            topics = [conn.execute("INSERT INTO topics (subject_id, name) VALUES (?, ?)", (sid, f"{subject} topic {i}")).lastrowid for i in range(3)]
            for t in topics:
                for i in range(12):
                    fig = figures.store_figure(conn, ws, png(t * 100 + i)) if i % 3 == 0 else None
                    engine.add_question(conn, ws, {"topic_id": t, "qtype": "mcq_single", "difficulty": 1 + i % 3,
                                                   "text": f"{subject} question {t}-{i}: which is right? $x^2 + {i}$",
                                                   "opt_a": "one", "opt_b": "two", "opt_c": "three", "opt_d": "four",
                                                   "answer": "ABCD"[i % 4], "solution": "Because.", "figure_id": fig})
                for i in range(4):
                    engine.add_question(conn, ws, {"topic_id": t, "qtype": "numerical", "difficulty": 2,
                                                   "text": f"{subject} number {t}-{i}", "answer": str(i + 1)})
            wss.append(ws)
            topics_of[ws] = topics
        tpl = conn.execute("SELECT id FROM templates WHERE name = 'JEE Main'").fetchone()[0]
        eid = exams.create_exam(conn, "Load mock", (control.today_ist() + timedelta(days=1)).isoformat(), batch, tpl, wss)
        conn.execute("UPDATE exams SET domain = 'JEE_MAIN' WHERE id = ?", (eid,))
        for ws in wss:
            sec = conn.execute("SELECT id FROM exam_sections WHERE exam_id = ? AND workspace_id = ?", (eid, ws)).fetchone()[0]
            pid = engine.generate_paper(conn, ws, tpl, topics_of[ws], {}, "Paper", exam_section_id=sec)
            engine.finalize_paper(conn, pid)
        cbt.add_students(conn, batch, [{"roll": f"L{i:05d}", "name": f"Student {i}", "password": PASSWORD} for i in range(students)])
        tid, report = cbt.create_test(conn, eid, {"name": "Load mock", "starts_at": cbt.ist_text(time.time() + 120), "duration_min": 180})
        conn.execute("UPDATE cbt_tests SET starts_at = ? WHERE id = ?", (time.time() - 5, tid))
        key = {it["id"]: it["answer"] for it in cbt.items_of(conn, tid)}
        conn.commit()
    finally:
        tenancy.deactivate(token)
        conn.close()
    return tid, key, report["questions"]


class Stats:
    def __init__(self):
        self.lock = threading.Lock()
        self.times, self.errors = {}, {}

    def add(self, kind, seconds, ok, detail=""):
        with self.lock:
            self.times.setdefault(kind, []).append(seconds)
            if not ok:
                self.errors.setdefault(kind, []).append(detail)

    def report(self):
        print(f"\n{'request':<12}{'count':>8}{'errors':>8}{'median':>10}{'p95':>10}{'p99':>10}{'slowest':>10}  (milliseconds)")
        for kind in ("login", "start", "save", "picture", "submit", "result"):
            t = sorted(self.times.get(kind, []))
            if not t:
                continue
            q = lambda p: t[min(len(t) - 1, int(p * len(t)))] * 1000  # noqa: E731
            print(f"{kind:<12}{len(t):>8}{len(self.errors.get(kind, [])):>8}{statistics.median(t) * 1000:>10.0f}"
                  f"{q(.95):>10.0f}{q(.99):>10.0f}{t[-1] * 1000:>10.0f}")
        for kind, errs in self.errors.items():
            print(f"  {kind} errors, first few: {errs[:3]}")


def call(port, method, path, body=None, cookie=None, timeout=60):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    headers = {}
    if cookie:
        headers["Cookie"] = cookie
    data = None
    if method != "GET":
        data = json.dumps(body or {}).encode()
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=data, headers=headers)
    res = conn.getresponse()
    raw = res.read()
    set_cookie = res.getheader("Set-Cookie") or ""
    conn.close()
    return res.status, raw, set_cookie


def student(n, port, tid, key, stats, plan):
    def timed(kind, method, path, body=None, cookie=None):
        t0 = time.perf_counter()
        try:
            st, raw, sc = call(port, method, path, body, cookie)
        except Exception as exc:  # noqa: BLE001
            stats.add(kind, time.perf_counter() - t0, False, repr(exc))
            return None, None, None
        stats.add(kind, time.perf_counter() - t0, st == 200, f"{st} {raw[:80]!r}")
        return st, raw, sc

    time.sleep(random.uniform(0, plan["login_spread"]))
    st, _raw, sc = timed("login", "POST", "/api/cbt/s/login", {"institute": SLUG, "roll": f"L{n:05d}", "password": PASSWORD})
    if st != 200:
        return
    cookie = sc.split(";")[0]
    plan["logged_in"].wait()  # everyone opens the test at the same moment
    st, raw, _ = timed("start", "POST", f"/api/cbt/s/tests/{tid}/start", cookie=cookie)
    if st != 200:
        return
    paper = json.loads(raw)
    items, base = paper["items"], paper["fig_base"]
    answers, seq, i = {}, 0, 0
    end = time.time() + plan["seconds"]
    while time.time() < end:
        time.sleep(random.uniform(.6, 1.4) * plan["save_every"])
        for _ in range(random.randint(1, 3)):  # a few questions between saves
            if i >= len(items):
                break
            it = items[i]
            if it.get("figure"):
                timed("picture", "GET", base + it["figure"])
            right = random.random() < .6
            answers[str(it["id"])] = key[it["id"]] if right else ("B" if it["qtype"] == "mcq_single" else "99")
            i += 1
        seq += 1
        timed("save", "PUT", f"/api/cbt/s/tests/{tid}/save", {"seq": seq, "answers": answers, "visited": [x["id"] for x in items[:i]],
                                                             "times": {str(x["id"]): 40 for x in items[:i]}}, cookie)
    plan["finish"].wait()  # the time ran out: pages submit within --submit-spread seconds (the test page waits 0-15 s)
    time.sleep(random.random() * plan["submit_spread"])
    timed("submit", "POST", f"/api/cbt/s/tests/{tid}/submit", {"seq": seq + 1, "answers": answers}, cookie)
    timed("result", "GET", f"/api/cbt/s/tests/{tid}/result", cookie=cookie)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--students", type=int, default=1000)
    ap.add_argument("--minutes", type=float, default=3, help="how long students keep answering and saving")
    ap.add_argument("--save-every", type=float, default=10, help="seconds between one student's saves")
    ap.add_argument("--login-spread", type=float, default=30, help="seconds over which students sign in")
    ap.add_argument("--submit-spread", type=float, default=15,
                    help="seconds over which pages submit when the time ends (0: all in the same instant)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--keep", action="store_true", help="keep the throwaway data folder")
    args = ap.parse_args()

    data = tempfile.mkdtemp(prefix="qrafted-load-")
    print(f"Making a test with {args.students} students in {data} ...", flush=True)
    tid, key, n_questions = seed_world(data, args.students)
    env = dict(os.environ, QRAFTED_DATA=data, QRAFTED_REMINDER_MINUTES="0", QRAFTED_INSTITUTE="")
    # The server's request log goes to a file: an unread pipe fills up and then every request waits on it.
    log = open(os.path.join(data, "server.log"), "w")
    server = subprocess.Popen([sys.executable, os.path.join(ROOT, "server.py"), "--port", str(args.port)], env=env,
                              stdout=log, stderr=subprocess.STDOUT, text=True)
    try:
        for _ in range(100):
            try:
                call(args.port, "GET", "/api/cbt/s/me", timeout=2)
                break
            except OSError:
                time.sleep(.2)
        print(f"Server up. {n_questions} questions. Students sign in over {args.login_spread:.0f} s, then all open the test, "
              f"answer for {args.minutes} minutes saving every ~{args.save_every:.0f} s, then submit when the time ends (over {args.submit_spread:.0f} s).", flush=True)
        stats = Stats()
        plan = {"login_spread": args.login_spread, "seconds": args.minutes * 60, "save_every": args.save_every,
                "logged_in": threading.Event(), "finish": threading.Event(), "submit_spread": args.submit_spread}
        threads = [threading.Thread(target=student, args=(n, args.port, tid, key, stats, plan), daemon=True) for n in range(args.students)]
        t0 = time.time()
        for t in threads:
            t.start()
        time.sleep(args.login_spread + 1)
        plan["logged_in"].set()
        time.sleep(args.minutes * 60 + args.save_every * 1.5)
        plan["finish"].set()
        for t in threads:
            t.join(timeout=300)
        took = time.time() - t0
        total = sum(len(v) for v in stats.times.values())
        stats.report()
        print(f"\n{total} requests in {took:.0f} s. Machine: {os.cpu_count()} cores.")
        import tenancy
        import cbt
        tenancy.configure(data)
        conn = tenancy.connect(SLUG)
        done = conn.execute("SELECT COUNT(*), AVG(score) FROM cbt_attempts WHERE submitted_at IS NOT NULL").fetchone()
        conn.close()
        print(f"Submitted and marked: {done[0]} of {args.students} (average score {done[1] or 0:.1f}).")
    finally:
        server.terminate()
        try:
            server.wait(10)
        except subprocess.TimeoutExpired:
            server.kill()
        if not args.keep:
            shutil.rmtree(data, ignore_errors=True)


if __name__ == "__main__":
    main()
