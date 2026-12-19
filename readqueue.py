"""Reading an upload's pages in the background, on the server.

The screens used to ask for each page group in turn and gave up after a few busy answers from Gemini, so a long
upload often stopped half way, and closing the tab stopped it too. Now one request starts the reading and the server
works through every unread page group on its own:

- a busy, rate-limited or slow answer is waited out and tried again, with longer and longer waits (about 15 minutes
  per page group in all), after the quick retries and fallback models inside ai._call;
- a page group that still fails is set aside and the rest go on; "Read the rest" tries those again;
- a used-up daily quota stops the reading with a clear message (waiting minutes would not help);
- progress (parts read, what it is waiting for) is kept on the upload, so the screens can show it and the teacher can
  leave and come back; if the server restarts, the next look at the progress starts the reading again.

Uploads take turns: at most QRAFTED_UPLOADS_AT_ONCE uploads (default 1) are read at the same time on the server,
the rest wait in line in the order they were started ("queued", with how many are ahead). Twenty past papers
uploaded together are read one after another instead of all asking Gemini at once.

Reading writes nothing while Gemini thinks (imports.extract_chunk does its AI calls first), so the rest of the app
keeps working during a long upload.
"""
import json
import os
import random
import threading
import time
import traceback

import ai
import engine
import imports
import tenancy

BACKOFF = (20, 45, 90, 180, 300, 300)  # seconds between tries of one page group (plus jitter)
MAX_TRIES = len(BACKOFF) + 1

_jobs = {}  # (institute key, batch id) -> Job
_lock = threading.Lock()
_turns = threading.Condition()
_line = []  # jobs waiting for their turn or being read, oldest first
_reading = []  # jobs being read now


def uploads_at_once():
    try:
        return max(1, min(8, int(os.environ.get("QRAFTED_UPLOADS_AT_ONCE") or 1)))
    except ValueError:
        return 1


def _take_turn(job):
    """Wait until this upload may be read (FIFO, uploads_at_once() at a time). False when it was stopped meanwhile."""
    said = None
    with _turns:
        _line.append(job)
        try:
            while True:
                if job.stop.is_set():
                    return False
                waiting = [j for j in _line if j not in _reading]
                if len(_reading) < uploads_at_once() and waiting and waiting[0] is job:
                    _reading.append(job)
                    break
                ahead = len(_reading) + waiting.index(job)
                if ahead != said:
                    said = ahead
                    _turns.release()
                    try:
                        _save(job, state="queued", message=f"Waiting for its turn: {ahead} upload{'s' if ahead != 1 else ''} "
                                                           "ahead of it. It starts on its own.")
                    finally:
                        _turns.acquire()
                _turns.wait(2)
        finally:
            if job not in _reading:
                _line.remove(job)
    if said is not None:
        _save(job, state="reading", message="")
    return True


def _give_turn(job):
    with _turns:
        if job in _reading:
            _reading.remove(job)
        if job in _line:
            _line.remove(job)
        _turns.notify_all()


class Job:
    def __init__(self, key, batch_id, connect, slug=None, on_read=None, sleep=None):
        self.key, self.batch_id, self.connect, self.slug = key, batch_id, connect, slug
        self.on_read = on_read
        self.sleep = sleep
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.queue = []
        self.state = {"state": "reading", "message": "", "failed": [], "retry_at": 0, "errors": {}}

    def wait(self, seconds):
        if self.sleep:
            self.sleep(seconds)
            return not self.stop.is_set()
        return not self.stop.wait(seconds)


def _load(conn, batch_id):
    row = conn.execute("SELECT progress FROM import_batches WHERE id = ?", (batch_id,)).fetchone()
    if not row:
        return None
    try:
        value = json.loads(row["progress"] or "{}")
    except ValueError:
        value = {}
    return value if isinstance(value, dict) else {}


def _save(job, **changes):
    """Write the job's progress to the upload (a tiny transaction of its own)."""
    with job.lock:
        job.state.update(changes, updated=time.time())
        value = json.dumps(job.state)
    try:
        conn = job.connect()
        try:
            conn.execute("UPDATE import_batches SET progress = ? WHERE id = ?", (value, job.batch_id))
            conn.commit()
        finally:
            conn.close()
    except Exception:
        traceback.print_exc()


def running(key, batch_id):
    with _lock:
        job = _jobs.get((key, batch_id))
        return bool(job and not job.stop.is_set())


def start(key, batch_id, connect, slug=None, on_read=None, sleep=None, wait=False):
    """Start reading every unread page group of the upload (page groups that failed before are tried again).
    key: the institute (one reader per upload per institute); connect: opens that institute's database;
    slug: the institute whose folders hold the upload; on_read: called after each page group is read (usage counts).
    Returns False when it is already being read. wait=True runs it in this thread (tests and tools)."""
    with _lock:
        old = _jobs.get((key, batch_id))
        if old and not old.stop.is_set():
            return False
        job = Job(key, batch_id, connect, slug, on_read, sleep)
        _jobs[(key, batch_id)] = job
    conn = connect()
    try:
        batch = imports.get_batch(conn, batch_id)
        done = set(json.loads(batch["done_chunks"]))
        job.queue = [i for i in range(batch["chunks"]) if i not in done]
    finally:
        conn.close()
    _save(job, state="reading", message="", failed=[], retry_at=0, errors={}, started=time.time())
    if wait:  # tests and tools: read now, without waiting for a turn
        _run(job, turn=False)
    else:
        threading.Thread(target=_run, args=(job,), daemon=True, name=f"read-{key}-{batch_id}").start()
    return True


def stop(key, batch_id):
    with _lock:
        job = _jobs.get((key, batch_id))
    if job:
        job.stop.set()


def _next(job):
    with job.lock:
        return job.queue.pop(0) if job.queue and not job.stop.is_set() else None


def _run(job, turn=True):
    token = tenancy.activate(job.slug) if job.slug else None
    if turn and not _take_turn(job):
        if token is not None:
            tenancy.deactivate(token)
        return
    try:
        workers = max(1, min(ai.parallel_reads(), len(job.queue) or 1))
        threads = [threading.Thread(target=_worker, args=(job,), daemon=True) for _ in range(workers - 1)]
        for t in threads:
            t.start()
        _worker(job)
        for t in threads:
            t.join()
        if job.state.get("state") != "stopped":
            failed = sorted(job.state.get("failed") or [])
            message = ("" if not failed else f"{len(failed)} part{'s' if len(failed) != 1 else ''} could not be read. "
                       "Press Read the rest to try them again.")
            _save(job, state="done", message=message, retry_at=0)
    except Exception:
        traceback.print_exc()
        _save(job, state="stopped", message="Reading stopped because of an error on the server. Press Read the rest to go on.")
    finally:
        job.stop.set()
        if turn:
            _give_turn(job)
        if token is not None:
            tenancy.deactivate(token)


def _worker(job):
    token = tenancy.activate(job.slug) if job.slug else None
    try:
        while True:
            chunk = _next(job)
            if chunk is None:
                return
            _read_one(job, chunk)
    finally:
        if token is not None:
            tenancy.deactivate(token)


def _read_one(job, chunk):
    for attempt in range(1, MAX_TRIES + 1):
        if job.stop.is_set():
            return
        conn = job.connect()
        try:
            imports.extract_chunk(conn, job.batch_id, chunk)
            conn.commit()
            if job.on_read:
                try:
                    job.on_read()
                except Exception:
                    traceback.print_exc()
            _save(job, message="", retry_at=0)
            return
        except ai.Busy as exc:
            conn.rollback()
            if exc.daily:
                job.stop.set()
                with job.lock:
                    job.queue.clear()
                _save(job, state="stopped", message=str(exc), retry_at=0)
                return
            if attempt == MAX_TRIES:
                break
            pause = max(BACKOFF[attempt - 1] * (1 + 0.3 * random.random()), min(exc.wait, 600))
            _save(job, message=f"We are busy. Part {chunk + 1} tries again in {int(pause)} seconds (try {attempt + 1} of {MAX_TRIES}).",
                  retry_at=time.time() + pause)
            if not job.wait(pause):
                return
            continue
        except (ai.AiError, engine.EngineError) as exc:
            conn.rollback()
            if "not found" in str(exc).lower() and "upload" in str(exc).lower():  # the upload was discarded
                job.stop.set()
                return
            if isinstance(exc, ai.NotSetUp):  # no key, or a refused one: trying again will not help
                job.stop.set()
                with job.lock:
                    job.queue.clear()
                _save(job, state="stopped", message=str(exc), retry_at=0)
                return
            _fail(job, chunk, str(exc))
            return
        except Exception:
            conn.rollback()
            traceback.print_exc()
            _fail(job, chunk, "Something went wrong on the server while reading these pages.")
            return
        finally:
            conn.close()
    _fail(job, chunk, "We stayed busy too long. Try this part again later.")


def _fail(job, chunk, why):
    with job.lock:
        failed = sorted(set(job.state.get("failed") or []) | {chunk})
        errors = dict(job.state.get("errors") or {}, **{str(chunk): why[:200]})
    _save(job, failed=failed, errors=errors, retry_at=0)


def progress(conn, batch_id, key=None, restart=None):
    """What the screens show while an upload is read: {state, message, chunks, done, failed, retry_in, found,
    running}. state: idle (nothing started), reading, done or stopped. restart: called when the upload says it is
    being read but no reader is running (the server restarted); it starts the reader again."""
    batch = imports.get_batch(conn, batch_id)
    value = _load(conn, batch_id) or {}
    done = json.loads(batch["done_chunks"])
    alive = running(key, batch_id) if key is not None else False
    state = value.get("state") or "idle"
    if state == "queued":  # waiting for its turn counts as being read
        state = "reading" if not alive else "queued"
    if state in ("reading", "queued") and not alive and restart and len(done) < batch["chunks"]:
        restart()
        alive = True
    elif state in ("reading", "queued") and not alive:
        state = "done" if len(done) >= batch["chunks"] else "stopped"
    found = conn.execute("SELECT COUNT(*) FROM staged_questions WHERE batch_id = ? AND status = 'pending'",
                         (batch_id,)).fetchone()[0]
    retry_at = value.get("retry_at") or 0
    return {"state": state, "message": value.get("message") or "", "chunks": batch["chunks"], "done": done,
            "failed": value.get("failed") or [], "found": found, "running": alive,
            "retry_in": max(0, int(retry_at - time.time())) if retry_at else 0}
