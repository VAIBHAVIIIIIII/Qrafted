"""Who may do what: the head admin, exam admins, and permissions given per question bank.

- The head admin (users.role = 'admin') can do everything in the institute and makes the exam admins.
- An exam admin (exam_admins) can do everything in the banks, batches and exams of their exam domain (JEE Main,
  NEET, ...), and gives the permissions there.
- Everyone else gets permissions per bank (one subject of one exam domain), in any combination:
    questions         add, edit and delete questions in the bank
    review_questions  approve or return newly added questions, star questions
    review_papers     approve or return generated papers (approving finalizes them)
    generate          make papers from the bank, for one or more batches
    print             set the printed paper's first page and print finalized papers
  A person's screens show only what their permissions allow.
Printing is never implied: only admins and people given the print permission print papers.
"""
import db

PERMS = db.PERMS
PERM_NAMES = {"questions": "Add and delete questions", "review_questions": "Review new questions",
              "review_papers": "Review papers", "generate": "Generate papers", "print": "Print"}
# the teacher of a bank from before exam domains keeps every permission on it except printing
OWNER_PERMS = tuple(p for p in PERMS if p != "print")
# what lets a person open a bank's questions
VIEW_BANK = ("questions", "review_questions", "review_papers", "generate")


class AccessError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def is_head(user):
    return bool(user) and user["role"] == "admin"


def exam_admin_of(conn, user_id):
    return sorted(r[0] for r in conn.execute("SELECT exam FROM exam_admins WHERE user_id = ?", (user_id,)))


def _bank(conn, ws_id):
    row = conn.execute("SELECT exam, teacher_id FROM workspaces WHERE id = ?", (int(ws_id),)).fetchone()
    if not row:
        raise AccessError(404, "Question bank not found.")
    return row


def bank_exam(conn, ws_id):
    return _bank(conn, ws_id)[0]


def perms_on(conn, user, ws_id):
    """The set of permissions the person has on one bank. The teacher of a bank from before exam domains keeps
    every permission on it."""
    exam, owner = _bank(conn, ws_id)
    if is_head(user) or (exam and exam in exam_admin_of(conn, user["id"])):
        return set(PERMS)
    have = {r[0] for r in conn.execute("SELECT perm FROM grants WHERE user_id = ? AND workspace_id = ?",
                                       (user["id"], int(ws_id)))}
    return have | set(OWNER_PERMS) if owner == user["id"] else have


def need(conn, user, ws_id, *perms):
    """Raise unless the person has at least one of these permissions on the bank. Returns the bank id."""
    have = perms_on(conn, user, ws_id)
    if not have:
        raise AccessError(404, "Question bank not found.")
    if not have & set(perms):
        names = " or ".join(PERM_NAMES[p].lower() for p in perms)
        raise AccessError(403, f"You do not have the permission to {names} in this bank. Ask your admin.")
    return int(ws_id)


def manages_exam(conn, user, exam):
    """The head admin manages every exam domain; an exam admin only theirs."""
    return is_head(user) or (bool(exam) and exam in exam_admin_of(conn, user["id"]))


def managed_exams(conn, user, all_exams):
    """The exam domains this person administers (all of them for the head admin)."""
    if is_head(user):
        return list(all_exams)
    mine = exam_admin_of(conn, user["id"])
    return [e for e in all_exams if e in mine]


def is_admin(conn, user):
    return is_head(user) or bool(exam_admin_of(conn, user["id"]))


def manages_bank(conn, user, ws_id):
    exam = bank_exam(conn, ws_id)
    if is_head(user):
        return True
    return bool(exam) and exam in exam_admin_of(conn, user["id"])


def banks_for(conn, user):
    """{bank id: set of permissions} for every bank the person has any permission on."""
    out = {}
    if is_head(user):
        return {r[0]: set(PERMS) for r in conn.execute("SELECT id FROM workspaces")}
    mine = exam_admin_of(conn, user["id"])
    if mine:
        for r in conn.execute("SELECT id FROM workspaces WHERE exam IN (%s)" % ",".join("?" * len(mine)), mine):
            out[r[0]] = set(PERMS)
    for r in conn.execute("SELECT workspace_id, perm FROM grants WHERE user_id = ?", (user["id"],)):
        out.setdefault(r[0], set()).add(r[1])
    for r in conn.execute("SELECT id FROM workspaces WHERE teacher_id = ?", (user["id"],)):
        out[r[0]] = out.get(r[0], set()) | set(OWNER_PERMS)
    return out


def people_with(conn, ws_id, perm):
    """The ids of the people given this permission on the bank, plus the bank's exam admins (not the head admin)."""
    exam, owner = _bank(conn, ws_id)
    ids = {r[0] for r in conn.execute("SELECT user_id FROM grants WHERE workspace_id = ? AND perm = ?", (int(ws_id), perm))}
    if owner and perm in OWNER_PERMS:
        ids.add(owner)
    if exam:
        ids |= {r[0] for r in conn.execute("SELECT user_id FROM exam_admins WHERE exam = ?", (exam,))}
    return sorted(ids)


def admins_for(conn, exam):
    """Head admins and the exam admins of one exam domain: who hears about submissions and exams."""
    ids = {r[0] for r in conn.execute("SELECT id FROM users WHERE role = 'admin'")}
    if exam:
        ids |= {r[0] for r in conn.execute("SELECT user_id FROM exam_admins WHERE exam = ?", (exam,))}
    return sorted(ids)


def can_finalize(conn, user, paper):
    """Finalizing a paper is the reviewer's: the paper review permission, and never on a paper you made yourself
    (admins excepted, so an exam is never stuck)."""
    if "review_papers" not in perms_on(conn, user, paper["workspace_id"]):
        return False
    return paper.get("created_by") != user["id"] or is_admin(conn, user)


def outside_staff(conn, user, target_id):
    """True when an exam admin may not manage this staff member: they hold permissions in another exam's banks."""
    if is_head(user):
        return False
    mine = set(exam_admin_of(conn, user["id"]))
    rows = conn.execute("SELECT DISTINCT w.exam FROM grants g JOIN workspaces w ON w.id = g.workspace_id WHERE g.user_id = ? "
                        "UNION SELECT exam FROM workspaces WHERE teacher_id = ?", (int(target_id), int(target_id))).fetchall()
    return any(r[0] not in mine for r in rows)


def set_grants(conn, user_id, ws_id, perms):
    perms = [p for p in PERMS if p in set(perms or [])]
    conn.execute("DELETE FROM grants WHERE user_id = ? AND workspace_id = ?", (int(user_id), int(ws_id)))
    conn.executemany("INSERT INTO grants (user_id, workspace_id, perm) VALUES (?, ?, ?)",
                     [(int(user_id), int(ws_id), p) for p in perms])
    return perms
