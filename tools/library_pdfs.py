"""Read a whole folder of past-paper PDFs into the shared PYQ library, one paper after another. Platform owner only.

    sudo -u qrafted python3 /opt/qrafted/tools/library_pdfs.py /path/to/folder --exams JEE_MAIN --dry-run
    sudo -u qrafted python3 /opt/qrafted/tools/library_pdfs.py /path/to/folder --exams JEE_MAIN

Each PDF goes through the same reader as "Upload a paper (PDF)" on the owner page: Gemini reads it, the diagrams
are taken from the paper, and a question goes in only when it is complete. What it cannot finish is listed at the
end, to add by hand.

The exam is given once (--exams). The subject, year, date and shift are worked out from each file name, e.g.
"25-06 MORNING CHEMISTRY 2022.pdf", "2402-Physics-Paper-With-Ans-Solution-Evening.pdf" or
"JEE-Main_Evening-Shift-2_05-04-2024.pdf". Morning is shift 1 and evening shift 2. A file with no subject in its name
is a full paper and is split by subject. For JEE Main, a name with no year takes the year of that month's session
(Feb/Mar 2021, Jun/Jul 2022, Jan/Apr 2023), and the plan marks it "year guessed".

Copies are skipped: the same file twice, or two files for the same paper (same subject, date and shift).

--dry-run only writes the plan (qrafted_plan.csv in the folder, or --plan) and stops. Fix any row there by hand and
run again: an existing plan is used as it is. Papers already read are remembered (data/library/jobs/folder_done.json),
so the command can be stopped and run again. Settings come from /etc/qrafted/env when GEMINI_API_KEY is not set.
"""
import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ai  # noqa: E402
import library  # noqa: E402
import library_import  # noqa: E402
import tenancy  # noqa: E402

PLAN_COLUMNS = ["file", "subject", "year", "date", "shift", "source_ref", "status", "check"]
MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
               "November", "December"]
JEE_MAIN_SESSIONS = {2: 2021, 3: 2021, 6: 2022, 7: 2022, 1: 2023, 4: 2023}
EXAM_NAMES = {"JEE_MAIN": "JEE Main", "JEE_ADV": "JEE Advanced", "MHT_CET": "MHT-CET", "NEET": "NEET"}
SUBJECTS = [("mathematics", r"math"), ("physics", r"phy"), ("chemistry", r"chem"), ("biology", r"bio|botany|zoology")]


def guess(name, exams):
    """{subject, year, date (day, month), shift, check} worked out from a file name."""
    stem = os.path.splitext(name)[0]
    stem = re.sub(r"^\d{4,6}-(?=.*\d)", "", stem)        # the number some downloads put in front
    low = stem.lower().replace("+", " ").replace("_", " ")
    out = {"subject": "", "year": "", "day": 0, "month": 0, "shift": "", "check": []}
    for sub, pat in SUBJECTS:
        if re.search(pat, low):
            out["subject"] = sub
            break
    m = re.search(r"shift\s*-?\s*([12])", low)
    if m:
        out["shift"] = m.group(1)
    elif "morning" in low:
        out["shift"] = "1"
    elif "evening" in low:
        out["shift"] = "2"
    work = re.sub(r"shift\s*-?\s*[12]", " ", low)
    year = re.search(r"(?<!\d)(20[12]\d)(?!\d)", work)
    if year:
        out["year"] = year.group(1)
        work = work[:year.start()] + " " + work[year.end():]
    m = re.search(r"(?<!\d)(\d{1,2})\s*[-./ ]\s*(\d{1,2})(?:\s*[-./]\s*(\d{2}))?(?!\d)", work)
    named = re.search(r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?\s*[-. ]?\s*(" + "|".join(MONTHS) + r")[a-z]*", work)
    four = re.search(r"(?<!\d)(\d{2})(\d{2})(?!\d)", work)
    if named:
        out["day"], out["month"] = int(named.group(1)), MONTHS[named.group(2)]
        yy = re.match(r"[\s-]*(\d{2})(?!\d)", work[named.end():])
        if yy and not out["year"]:
            out["year"] = "20" + yy.group(1)
    elif m and 1 <= int(m.group(1)) <= 31 and 1 <= int(m.group(2)) <= 12:
        out["day"], out["month"] = int(m.group(1)), int(m.group(2))
        if m.group(3) and not out["year"]:
            out["year"] = "20" + m.group(3)
    elif four and 1 <= int(four.group(1)) <= 31 and 1 <= int(four.group(2)) <= 12:
        out["day"], out["month"] = int(four.group(1)), int(four.group(2))
    if not named and not out["year"]:
        y2 = re.search(r"(?<!\d)(\d{1,2})\s*[-./ ]\s*(\d{1,2})\s*[-./ ]\s*(\d{2})(?!\d)", low)
        if y2:
            out["year"] = "20" + y2.group(3)
    if not out["year"] and exams == ["JEE_MAIN"] and out["month"] in JEE_MAIN_SESSIONS:
        out["year"] = str(JEE_MAIN_SESSIONS[out["month"]])
        out["check"].append("year guessed")
    if not out["year"]:
        out["check"].append("no year")
    if not out["month"]:
        out["check"].append("no date")
    if not out["shift"]:
        out["check"].append("no shift")
    if not out["subject"]:
        out["check"].append("full paper, split by subject")
    return out


def source_ref(exams, g):
    parts = [" / ".join(EXAM_NAMES.get(e, e) for e in exams) + (f" {g['year']}" if g["year"] else "")]
    if g["month"]:
        parts.append(f"{g['day']} {MONTH_NAMES[g['month'] - 1]}")
    if g["shift"]:
        parts.append(f"Shift {g['shift']}")
    return ", ".join(parts)


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def make_plan(folder, exams):
    names = sorted((n for n in os.listdir(folder) if n.lower().endswith(".pdf")),
                   key=lambda n: (bool(re.search(r"\(\d+\)|copy \d|- copy", n.lower())), n.lower()))
    rows, by_hash, by_paper = [], {}, {}
    for n in names:
        g = guess(n, exams)
        row = {"file": n, "subject": g["subject"], "year": g["year"],
               "date": f"{g['day']:02d}-{g['month']:02d}" if g["month"] else "", "shift": g["shift"],
               "source_ref": source_ref(exams, g), "status": "read", "check": "; ".join(g["check"])}
        digest = _sha(os.path.join(folder, n))
        paper = (g["subject"], g["year"], row["date"], g["shift"]) if g["month"] and g["shift"] and g["year"] else None
        if digest in by_hash:
            row["status"], row["check"] = "skip", f"same file as {by_hash[digest]}"
        elif paper and paper in by_paper:
            row["status"], row["check"] = "skip", f"same paper as {by_paper[paper]}"
        else:
            by_hash[digest] = n
            if paper:
                by_paper[paper] = n
        rows.append(row)
    return rows


def write_plan(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=PLAN_COLUMNS)
        w.writeheader()
        w.writerows(rows)


def read_plan(path):
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return [{k: (r.get(k) or "").strip() for k in PLAN_COLUMNS} for r in csv.DictReader(fh)]


def _load_env(path):
    if os.environ.get("GEMINI_API_KEY") or not os.path.isfile(path):
        return
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _done_path():
    return os.path.join(library_import.jobs_dir(), "folder_done.json")


def _read_done():
    try:
        with open(_done_path(), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _write_done(done):
    os.makedirs(library_import.jobs_dir(), exist_ok=True)
    tmp = _done_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(done, fh, indent=1)
    os.replace(tmp, _done_path())


def run(folder, rows, exams, extract=None, say=print):
    """Read every row marked "read" that is not done yet. Returns the totals."""
    done = _read_done()
    totals = {"papers": 0, "added": 0, "duplicates": 0, "left": [], "failed": []}
    todo = [r for r in rows if r["status"] == "read"]
    for i, r in enumerate(todo, 1):
        path = os.path.join(folder, r["file"])
        if not os.path.isfile(path):
            totals["failed"].append(f"{r['file']}: file not found")
            continue
        digest = _sha(path)
        if digest in done:
            say(f"[{i}/{len(todo)}] {r['file']}: read before, skipped")
            continue
        opts = {"exams": exams, "year": int(r["year"]) if r["year"].isdigit() else None, "source_ref": r["source_ref"],
                "shift": f"Shift {r['shift']}" if r["shift"] else "", "subject": r["subject"]}
        job = {"added": 0, "duplicates": 0, "left": [], "log": []}
        say(f"[{i}/{len(todo)}] {r['file']} ({r['source_ref']}, {r['subject'] or 'all subjects'})")
        try:
            library_import.read_pdf_into_library(path, opts, job, lambda m: say("    " + m), extract=extract)
        except Exception as exc:  # one bad paper never stops the folder
            totals["failed"].append(f"{r['file']}: {exc}")
            say(f"    Stopped: {exc}")
            continue
        totals["papers"] += 1
        totals["added"] += job["added"]
        totals["duplicates"] += job["duplicates"]
        totals["left"] += [f"{r['source_ref']} {x}" for x in job["left"]]
        done[digest] = {"file": r["file"], "added": job["added"], "at": time.strftime("%Y-%m-%d %H:%M")}
        _write_done(done)
        say(f"    {job['added']} added, {job['duplicates']} already there, {len(job['left'])} to add by hand")
    return totals


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read a folder of past-paper PDFs into the shared PYQ library.")
    parser.add_argument("folder", help="folder with the PDFs (subfolders are not read)")
    parser.add_argument("--exams", required=True, help="exam codes for every paper, e.g. JEE_MAIN or NEET")
    parser.add_argument("--plan", help="plan file (default qrafted_plan.csv in the folder)")
    parser.add_argument("--dry-run", action="store_true", help="only write the plan")
    parser.add_argument("--data", help="data folder (default QRAFTED_DATA or ./data)")
    parser.add_argument("--env", default="/etc/qrafted/env", help="settings file read when GEMINI_API_KEY is not set")
    parser.add_argument("--left", help="where to write the questions to add by hand (default left_to_add.txt in the folder)")
    args = parser.parse_args(argv)
    _load_env(args.env)
    if args.data:
        tenancy.configure(args.data)
    elif os.environ.get("QRAFTED_DATA"):
        tenancy.configure(os.environ["QRAFTED_DATA"])
    try:
        exams = library.parse_exams(args.exams)
    except library.LibraryError as exc:
        parser.error(str(exc))
    if not os.path.isdir(args.folder):
        parser.error(f"No folder {args.folder}")
    plan_path = args.plan or os.path.join(args.folder, "qrafted_plan.csv")
    if os.path.isfile(plan_path) and not args.dry_run:
        rows = read_plan(plan_path)
        print(f"Using the plan in {plan_path}")
    else:
        rows = make_plan(args.folder, exams)
        write_plan(plan_path, rows)
        print(f"Plan written to {plan_path}")
    reading = [r for r in rows if r["status"] == "read"]
    print(f"{len(reading)} papers to read, {len(rows) - len(reading)} skipped as copies")
    for r in rows:
        if r["check"] and r["status"] == "read" and r["check"] != "full paper, split by subject":
            print(f"  check: {r['file']}: {r['check']}")
    if args.dry_run:
        return 0
    if not ai.enabled():
        print("Reading a PDF needs Gemini: put GEMINI_API_KEY in /etc/qrafted/env.", file=sys.stderr)
        return 2
    if not shutil.which("pdftotext") or not shutil.which("pdftohtml"):
        print("Reading a PDF needs poppler-utils: sudo apt install -y poppler-utils", file=sys.stderr)
        return 2
    totals = run(args.folder, rows, exams)
    left_path = args.left or os.path.join(args.folder, "left_to_add.txt")
    with open(left_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(totals["left"] + totals["failed"]) + "\n")
    print(f"\nDone: {totals['papers']} papers read, {totals['added']} questions added, "
          f"{totals['duplicates']} already there, {len(totals['left'])} to add by hand, {len(totals['failed'])} papers failed.")
    print(f"The list to add by hand is in {left_path}")
    return 1 if totals["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
