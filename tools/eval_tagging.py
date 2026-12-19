"""Measure how often topic and difficulty tagging is right, before relying on it.

Give it questions whose topic and difficulty your teachers have already checked (a few hundred per subject is
enough to see a difference between models). It tags them the way the app does and compares:

    python3 tools/eval_tagging.py --file checked.csv
    python3 tools/eval_tagging.py --file checked.csv --models gemini-3.5-flash-lite,gemini-3.5-flash,gemini-3.5-pro
    python3 tools/eval_tagging.py --file checked.csv --runs 2      # also: does the model agree with itself?

CSV columns: subject (physics, chemistry, mathematics, biology), question, topic (a topic name or id from
syllabus/*.txt), difficulty (easy, medium, hard; may be empty), and optionally type and option_a..option_d.

What it reports, per model:
- topic: keyword matching alone (free, no AI), Gemini alone, and the app's way (keywords first, Gemini for the rest),
  with how many the app would have put in Unsorted instead of guessing;
- difficulty: exact agreement with your teachers, agreement within one level, and the confusion table;
- with --runs 2 or more, how often the same model gives the same difficulty twice (an upper bound: a model cannot
  agree with your teachers more often than it agrees with itself).
Without GEMINI_API_KEY only keyword matching is measured. Nothing is written to any institute.
"""
import argparse
import csv
import json
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import envfile  # noqa: E402

envfile.load()  # GEMINI_API_KEY (and GEMINI_MODEL) from the .env file next to the app
import ai  # noqa: E402
import syllabus  # noqa: E402

LEVELS = {"easy": 1, "medium": 2, "hard": 3, "1": 1, "2": 2, "3": 3, "e": 1, "m": 2, "h": 3}
NAMES = {1: "easy", 2: "medium", 3: "hard"}


def read_rows(path, master):
    rows, problems = [], []
    by_name = {}
    for t in master["topics"].values():
        by_name[(t["subject"], t["name"].lower())] = t["key"]
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for n, r in enumerate(csv.DictReader(fh), start=2):
            r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
            subject = syllabus.master_subject(r.get("subject", "")) or r.get("subject", "").lower()
            if subject not in master["subjects"]:
                problems.append(f"row {n}: unknown subject {r.get('subject')!r}")
                continue
            topic = r.get("topic", "")
            key = topic if topic in master["topics"] else by_name.get((subject, topic.lower()))
            if not key:
                problems.append(f"row {n}: unknown topic {topic!r} for {subject}")
                continue
            rows.append({"subject": subject, "text": r.get("question", ""), "topic": key,
                         "difficulty": LEVELS.get(r.get("difficulty", "").lower()), "qtype": r.get("type") or "mcq_single",
                         "options": [r.get(f"option_{x}", "") for x in "abcd"]})
    return rows, problems


def pct(a, b):
    return f"{100 * a / b:5.1f}% ({a}/{b})" if b else "   -"


def topic_eval(rows, master, use_ai):
    keyword_right = keyword_sure = ai_right = app_right = app_unsorted = 0
    for subject in sorted({r["subject"] for r in rows}):
        mine = [r for r in rows if r["subject"] == subject]
        keys = {t["key"] for t in master["topics"].values() if t["subject"] == subject}
        listing = [{"id": t["key"], "chapter": t["chapter"], "name": t["name"]}
                   for t in master["topics"].values() if t["subject"] == subject]
        picks = ai.pick_topics(master["subjects"][subject]["name"], listing, [r["text"] for r in mine]) if use_ai else [(None, 0)] * len(mine)
        for r, (ai_key, conf) in zip(mine, picks):
            m = syllabus.match(subject, r["text"], keys, master)
            sure = m["key"] and m["confidence"] >= syllabus.AUTO_CONFIDENCE
            keyword_right += m["key"] == r["topic"]
            keyword_sure += bool(sure)
            ai_right += ai_key == r["topic"]
            if sure:
                app = m["key"]
            elif use_ai and ai_key and conf >= syllabus.AUTO_CONFIDENCE:
                app = ai_key
            else:
                app = None
            app_unsorted += app is None
            app_right += app == r["topic"]
    n = len(rows)
    placed = n - app_unsorted
    return {"keywords": pct(keyword_right, n), "keywords_confident": pct(keyword_sure, n),
            "gemini": pct(ai_right, n) if use_ai else "not run (no GEMINI_API_KEY)",
            "app_correct_of_all": pct(app_right, n), "app_unsorted": pct(app_unsorted, n),
            "app_correct_of_placed": pct(app_right, placed)}


def difficulty_eval(rows, runs):
    rows = [r for r in rows if r["difficulty"]]
    if not rows:
        return {"note": "no difficulty in the file"}
    answers = []
    for _ in range(max(1, runs)):
        got = []
        for subject in sorted({r["subject"] for r in rows}):
            mine = [r for r in rows if r["subject"] == subject]
            got += list(zip(mine, [x["difficulty"] for x in ai.tag_questions(subject, [
                {"topic": "", "qtype": r["qtype"], "text": r["text"], "options": r["options"]} for r in mine])]))
        answers.append(got)
    first = answers[0]
    exact = sum(1 for r, d in first if d == r["difficulty"])
    near = sum(1 for r, d in first if abs(d - r["difficulty"]) <= 1)
    table = Counter((r["difficulty"], d) for r, d in first)
    out = {"exact": pct(exact, len(first)), "within_one_level": pct(near, len(first)),
           "confusion (teacher -> model)": {NAMES[a]: {NAMES[b]: table[(a, b)] for b in (1, 2, 3)} for a in (1, 2, 3)}}
    if len(answers) > 1:
        same = sum(1 for i in range(len(first)) if len({a[i][1] for a in answers}) == 1)
        out["same_answer_every_run"] = pct(same, len(first))
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--file", required=True, help="CSV of checked questions")
    p.add_argument("--models", default="", help="comma-separated Gemini models to compare (default: GEMINI_MODEL)")
    p.add_argument("--runs", type=int, default=1, help="tag difficulty this many times to measure consistency")
    p.add_argument("--json", action="store_true", help="print JSON instead of text")
    a = p.parse_args()
    master = syllabus.load()
    rows, problems = read_rows(a.file, master)
    for line in problems[:20]:
        print("skipped", line, file=sys.stderr)
    if not rows:
        sys.exit("No usable rows.")
    use_ai = ai.enabled()
    models = [m.strip() for m in a.models.split(",") if m.strip()] or [ai.model_name()]
    report = {"questions": len(rows)}
    for model in models if use_ai else ["(keywords only)"]:
        if use_ai:
            os.environ["GEMINI_MODEL"] = model
        entry = {"topic": topic_eval(rows, master, use_ai)}
        if use_ai:
            entry["difficulty"] = difficulty_eval(rows, a.runs)
        report[model] = entry
    if a.json:
        print(json.dumps(report, indent=2))
        return
    print(f"{report['questions']} checked questions")
    for model, entry in report.items():
        if model == "questions":
            continue
        print(f"\n== {model} ==")
        for k, v in entry["topic"].items():
            print(f"  topic  {k:<24} {v}")
        for k, v in (entry.get("difficulty") or {}).items():
            print(f"  level  {k:<24} {v}")


if __name__ == "__main__":
    main()
