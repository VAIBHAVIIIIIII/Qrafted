"""Load past-year questions into the shared PYQ library (data/library.db). Platform owner only.

    python3 tools/library_load.py --file jee_main_2024.csv --subject physics --exams JEE_MAIN \\
        --ref "JEE Main 2024, 27 Jan, shift 1" --year 2024 [--figures folder]
    python3 tools/library_load.py --file pyqs.json [--figures folder]
    python3 tools/library_load.py --summary

CSV columns: the bank's import columns (type, difficulty, question, option_a..option_d, answer, solution, left,
right, figure) plus topic (a topic id from syllabus/*.txt, a topic name, or "Chapter / Topic"; empty = matched from
the text, and refused if the keywords are not sure), and optionally subject, exams, year, shift, source_ref, solution_figure. Difficulty is
required (no Gemini here). Paragraphs need JSON.

JSON: a list (or {"questions": [...]}) of entries. A single question uses the same names as the CSV (or "qtype",
"text", "options": [4]). A paragraph is {"text": ..., "topic": ..., "questions": [...], "figure": ...}.
Entries may carry subject, exams, year, shift and source_ref; the command-line values are the defaults. An entry
may also name a solution_figure (a picture that is part of its printed solution), from the --figures folder.
figure_whole (yes or 1) says the figure is the whole question as printed (an NTA picture with the text and the
diagram): papers then show the picture alone across the full width, not the typed text as well.

A question already in the library (same subject and text) is not added twice; its exam list is widened instead.
Institutes read the file read-only and never get a copy. Back the file up with the rest of data/.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import library  # noqa: E402
import tenancy  # noqa: E402


def read_entries(path):
    with open(path, encoding="utf-8-sig") as fh:
        return library.parse_entries(fh.read(), path)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Load PYQs into the shared library.")
    parser.add_argument("--file", help="CSV or JSON file")
    parser.add_argument("--subject", help="physics, chemistry, mathematics or biology (default for every row)")
    parser.add_argument("--exams", help="exam codes, e.g. JEE_MAIN or JEE_MAIN,MHT_CET (default for every row)")
    parser.add_argument("--ref", default="", help='where the questions come from, e.g. "JEE Main 2024, 27 Jan, shift 1"')
    parser.add_argument("--year", help="year of the paper")
    parser.add_argument("--shift", default="", help='the sitting, e.g. "27 Jan shift 1"')
    parser.add_argument("--figures", help="folder with the figure files named in the figure column")
    parser.add_argument("--library", help="library file (default data/library.db)")
    parser.add_argument("--data", help="data folder (default QRAFTED_DATA or ./data)")
    parser.add_argument("--summary", action="store_true", help="only print what the library holds")
    args = parser.parse_args(argv)
    if args.data:
        tenancy.configure(args.data)
    if args.summary or not args.file:
        print(json.dumps(library.summary(args.library), indent=2))
        return 0
    try:
        defaults = {"subject": args.subject, "exams": library.parse_exams(args.exams), "source_ref": args.ref, "year": args.year,
                    "shift": args.shift}
    except library.LibraryError as exc:
        parser.error(str(exc))
    conn = library.open_rw(args.library)
    try:
        res = library.load_entries(conn, read_entries(args.file), defaults, args.figures)
    finally:
        conn.close()
    print(f"Added {res['added']}, already there {res['duplicates']}, refused {len(res['errors'])}.")
    first = 2 if not args.file.lower().endswith(".json") else 1  # CSV rows are numbered as in a spreadsheet
    for e in res["errors"][:200]:
        print(f"  {'row' if first == 2 else 'entry'} {e['n'] + first - 1}: {e['error']}")
    return 1 if res["errors"] and not res["added"] else 0


if __name__ == "__main__":
    sys.exit(main())
