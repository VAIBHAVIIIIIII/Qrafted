"""Cut questions' pictures down to their diagram, for questions loaded from papers that print each question as one
picture (NTA's JEE Main and NEET): the words are already in the question text, so the picture showed them twice.

    python3 tools/fix_question_pictures.py --institute sunrise --dry-run --out ~/check    # see what would change
    python3 tools/fix_question_pictures.py --institute sunrise                            # change it

Only pictures with lines of text above or below a drawing change; a picture that is just a diagram is left alone.
The old picture is kept until the nightly clean-up, so nothing is lost if you run it twice. --all also looks at
questions that are not past-year questions.
"""
import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import envfile  # noqa: E402

envfile.load()
import figures  # noqa: E402
import tenancy  # noqa: E402

TOKEN = re.compile(r"\[\[fig:(\d+)(?:\|(\d{1,3}))?\]\]")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--institute", required=True)
    p.add_argument("--dry-run", action="store_true", help="change nothing, only report")
    p.add_argument("--out", help="also write each picture before and after into this folder, to look at")
    p.add_argument("--all", action="store_true", help="also questions that are not past-year questions")
    a = p.parse_args()
    if not tenancy.exists(a.institute):
        sys.exit(f"No institute {a.institute}.")
    if a.out:
        os.makedirs(a.out, exist_ok=True)
    conn = tenancy.connect(a.institute)
    active = tenancy.activate(a.institute)
    changed = looked = 0
    try:
        where = "" if a.all else "WHERE q.source = 'pyq'"
        rows = conn.execute(f"SELECT q.id, q.workspace_id, q.figure_id, q.text FROM questions q {where} ORDER BY q.id").fetchall()

        def cut(fid, scale):
            nonlocal looked
            found = figures.figure_file(conn, fid)
            if not found:
                return None
            looked += 1
            data = open(found[0], "rb").read()
            out, share = figures.crop_to_diagram(data)
            if share >= 0.999 and out == data:
                return None
            new_scale = max(15, min(100, round((scale or 60) * share)))
            if a.out:
                open(os.path.join(a.out, f"fig{fid}_before.{found[0].rsplit('.', 1)[-1]}"), "wb").write(data)
                open(os.path.join(a.out, f"fig{fid}_after.png"), "wb").write(out)
            if a.dry_run:
                return fid, new_scale
            new = figures.store_figure(conn, found[2], out)
            figures.set_scale(conn, new, new_scale)
            return new, new_scale

        for r in rows:
            if r["figure_id"]:
                old_scale = conn.execute("SELECT scale FROM figures WHERE id = ?", (r["figure_id"],)).fetchone()[0]
                res = cut(r["figure_id"], old_scale)
                if res:
                    changed += 1
                    if not a.dry_run:
                        conn.execute("UPDATE questions SET figure_id = ? WHERE id = ?", (res[0], r["id"]))
            if "[[fig:" in (r["text"] or ""):
                text, edits = r["text"], 0
                for m in list(TOKEN.finditer(r["text"])):
                    res = cut(int(m.group(1)), int(m.group(2) or 50))
                    if res:
                        edits += 1
                        text = text.replace(m.group(0), f"[[fig:{res[0]}|{res[1]}]]", 1)
                if edits:
                    changed += edits
                    if not a.dry_run:
                        conn.execute("UPDATE questions SET text = ? WHERE id = ?", (text, r["id"]))
        if not a.dry_run:
            conn.commit()
    finally:
        tenancy.deactivate(active)
        conn.close()
    verb = "would be cut" if a.dry_run else "cut down to their diagram"
    print(f"Looked at {looked} pictures: {changed} {verb}." + (f" Before and after: {a.out}" if a.out else ""))


if __name__ == "__main__":
    main()
