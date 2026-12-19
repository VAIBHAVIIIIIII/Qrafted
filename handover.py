"""Clean an institute for handover: everything made while trying Qrafted out goes, the set-up stays.

Run by the platform owner from the owner page (never by the institute's own staff, so nobody there can wipe it or
reset its monthly test count by accident). Take a backup first: this cannot be undone.

Kept: the institute's admin accounts, its banks, subjects and topics, paper formats, first pages, logo and other
print settings, and any batch a bank belongs to.
Removed: every question and paragraph with their pictures, uploads (and their files), papers (finalized too),
exams, online tests and their results, marks, students, the other batches, teacher accounts, notifications and
reminders. The institute's monthly test count and usage figures start again from zero.
"""
import os
import shutil

import readqueue
import tenancy

# Emptied completely.
CLEAR = (
    "questions", "passages", "question_topics", "question_usage", "library_usage", "figures",
    "import_batches", "staged_questions",
    "papers", "paper_items", "paper_snapshots", "paper_snapshot_figures", "paper_batches", "paper_replacements",
    "exams", "exam_sections", "exam_batches",
    "cbt_tests", "cbt_items", "cbt_attempts", "cbt_test_batches", "cbt_figures", "cbt_error_bank_done",
    "paper_tests", "paper_marks",
    "students", "student_sessions",
    "notifications", "reminder_log",
)
# Kept as they are: the set-up.
KEEP = ("subjects", "topics", "workspaces", "templates", "first_pages", "print_assets", "meta")
# Kept in part: admins (and what belongs to them), and batches a bank belongs to.
PARTLY = ("users", "grants", "exam_admins", "sessions", "devices", "push_subscriptions", "student_reviewers",
          "batches", "batch_exams", "taught_chapters")
FOLDERS = ("figures", "uploads", "cbt")


def _tables(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")}


def unclassified(conn):
    """Tables this module does not know: a new table must be put in CLEAR, KEEP or PARTLY before cleaning runs."""
    return sorted(_tables(conn) - set(CLEAR) - set(KEEP) - set(PARTLY))


def counts(conn):
    """What a clean would remove, for the confirm step."""
    one = lambda sql: conn.execute(sql).fetchone()[0]
    have = _tables(conn)
    return {
        "questions": one("SELECT COUNT(*) FROM questions"),
        "papers": one("SELECT COUNT(*) FROM papers"),
        "exams": one("SELECT COUNT(*) FROM exams"),
        "online_tests": one("SELECT COUNT(*) FROM cbt_tests") if "cbt_tests" in have else 0,
        "students": one("SELECT COUNT(*) FROM students") if "students" in have else 0,
        "teachers": one("SELECT COUNT(*) FROM users WHERE role != 'admin'"),
        "uploads": one("SELECT COUNT(*) FROM import_batches"),
    }


def clean(conn, slug, control_conn=None, institute_id=None):
    """Empty one institute's database (conn, already open) and its files. Returns what was removed.

    control_conn and institute_id, when given, also clear the institute's monthly test count and usage figures in
    the platform's control database. The caller commits control_conn; conn is committed here."""
    left = unclassified(conn)
    if left:
        raise RuntimeError("Cleaning stopped: unknown tables " + ", ".join(left) + ". Nothing was removed.")
    removed = counts(conn)
    for (bid,) in conn.execute("SELECT id FROM import_batches").fetchall():
        readqueue.stop(slug, bid)  # a reader still working on an upload must not write after the clean
    have = _tables(conn)
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        for table in CLEAR:
            if table in have:
                conn.execute(f"DELETE FROM {table}")
        gone = "(SELECT id FROM users WHERE role != 'admin')"
        for table in ("grants", "exam_admins", "sessions", "devices", "push_subscriptions", "student_reviewers"):
            if table in have:
                conn.execute(f"DELETE FROM {table} WHERE user_id IN {gone}")
        conn.execute(f"UPDATE workspaces SET teacher_id = NULL WHERE teacher_id IN {gone}")
        conn.execute("DELETE FROM users WHERE role != 'admin'")
        spare = "(SELECT id FROM batches WHERE id NOT IN (SELECT batch_id FROM workspaces WHERE batch_id IS NOT NULL))"
        for table in ("batch_exams", "taught_chapters"):
            if table in have:
                conn.execute(f"DELETE FROM {table} WHERE batch_id IN {spare}")
        conn.execute(f"DELETE FROM batches WHERE id IN {spare}")
        bad = conn.execute("PRAGMA foreign_key_check").fetchall()
        if bad:
            raise RuntimeError("Cleaning stopped: it would leave broken links (%s). Nothing was removed." % bad[0][0])
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
    base = tenancy.institute_dir(slug)
    for folder in FOLDERS:
        path = os.path.join(base, folder)
        if os.path.isdir(path):
            shutil.rmtree(path)
    try:
        conn.execute("VACUUM")  # give the space back, and leave no deleted rows readable in the file
    except Exception:  # someone was using the institute at that moment: the clean itself is already saved
        pass
    if control_conn is not None and institute_id is not None:
        for table in ("test_counts", "usage"):
            control_conn.execute(f"DELETE FROM {table} WHERE institute_id = ?", (institute_id,))
    return removed
