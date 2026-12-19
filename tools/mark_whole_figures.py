"""Mark questions whose picture is the whole question as printed (its text and diagram, as NTA papers print them),
so papers show only the picture, across the full width, and not the typed text as well. Run it with the app stopped
or running. New PYQs loaded with tools/load_pyq.py are marked by the loader; this is for questions already in a bank.
A teacher can also tick or untick it on each question's picture ("This picture is the whole question").

    python3 tools/mark_whole_figures.py                          list likely ones: PYQs with a picture as wide as the text
    python3 tools/mark_whole_figures.py --apply                  mark the listed ones
    python3 tools/mark_whole_figures.py --question 12 40 --apply mark these questions (ids from the list)
    python3 tools/mark_whole_figures.py --question 12 --undo     show question 12's typed text again
    python3 tools/mark_whole_figures.py --library --question 7 --apply   the same in the shared PYQ library (owner)

Add --institute <code> when there is more than one institute.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import envfile  # noqa: E402

envfile.load()  # the same settings as the app (.env next to it)
import control  # noqa: E402
import db  # noqa: E402
import library  # noqa: E402
import tenancy  # noqa: E402

MIN_SCALE = 90  # a picture this wide (percent of the text width) under a PYQ is most likely the question as printed


def short(text, n=70):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n - 1] + "…"


def bank(conn, a):
    db._add_columns(conn, "figures", (("whole", "INTEGER NOT NULL DEFAULT 0"),))  # an older file
    if a.question:
        marks = "?," * len(a.question)
        rows = conn.execute("SELECT q.id, q.text, q.source_ref, q.figure_id, f.scale, f.whole FROM questions q "
                            f"JOIN figures f ON f.id = q.figure_id WHERE q.id IN ({marks[:-1]})", a.question).fetchall()
        missing = set(a.question) - {r["id"] for r in rows}
        for m in sorted(missing):
            print(f"Question {m}: not found, or it has no picture.")
    else:
        rows = conn.execute("SELECT q.id, q.text, q.source_ref, q.figure_id, f.scale, f.whole FROM questions q "
                            "JOIN figures f ON f.id = q.figure_id WHERE q.source = 'pyq' AND f.whole = ? AND f.scale >= ? "
                            "ORDER BY q.id", (1 if a.undo else 0, MIN_SCALE)).fetchall()
    for r in rows:
        print(f"  question {r['id']:>6}  {short(r['source_ref'], 30):<30}  {'whole' if r['whole'] else 'text + picture'}  "
              f"{short(r['text'])}")
    if not rows:
        print("Nothing to change.")
        return
    if not (a.apply or a.undo):
        print(f"\n{len(rows)} question(s). Add --apply to show only their picture, at full width.")
        return
    whole = 0 if a.undo else 1
    for r in rows:
        conn.execute("UPDATE figures SET whole = ?, scale = CASE WHEN ? = 1 THEN 100 ELSE scale END WHERE id = ?",
                     (whole, whole, r["figure_id"]))
    conn.commit()
    print(f"\n{len(rows)} question(s) now show {'only their picture, at full width' if whole else 'their typed text again'}.")


def lib(a):
    if not a.question:
        sys.exit("Name the library questions with --question (the library has no picture widths to guess from).")
    if not (a.apply or a.undo):
        sys.exit("Add --apply (or --undo).")
    conn = library.open_rw(a.library_file)
    try:
        n = 0
        for qid in a.question:
            cur = conn.execute("UPDATE questions SET figure_whole = ? WHERE id = ? AND figure != ''",
                               (0 if a.undo else 1, qid))
            if not cur.rowcount:
                print(f"Library question {qid}: not found, or it has no picture.")
            n += cur.rowcount
        conn.commit()
    finally:
        conn.close()
    print(f"{n} library question(s) changed.")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--institute", help="institute code (only needed when there is more than one)")
    p.add_argument("--question", type=int, nargs="+", help="question ids")
    p.add_argument("--apply", action="store_true", help="mark them")
    p.add_argument("--undo", action="store_true", help="show their typed text again")
    p.add_argument("--library", action="store_true", help="the shared PYQ library instead of an institute's banks")
    p.add_argument("--library-file", help="library file (default data/library.db)")
    p.add_argument("--data", help="data folder (default QRAFTED_DATA or ./data)")
    a = p.parse_args()
    if a.data:
        tenancy.configure(a.data)
    if a.library:
        return lib(a)
    cc = control.connect()
    control.init(cc)
    slugs = [r["slug"] for r in cc.execute("SELECT slug FROM institutes ORDER BY slug")]
    cc.close()
    slug = a.institute or (slugs[0] if len(slugs) == 1 else None)
    if not slug:
        sys.exit("Add --institute <code>. Institutes: " + (", ".join(slugs) or "none yet"))
    if not tenancy.exists(slug):
        sys.exit(f"No institute called {slug}.")
    conn = tenancy.connect(slug)
    try:
        bank(conn, a)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
