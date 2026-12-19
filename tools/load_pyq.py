"""Load a past-year paper (PDF) into an institute's exam banks, one subject at a time, read by Gemini on the free tier.

    python3 tools/load_pyq.py --institute sunrise --exam JEE_ADV --file 2024_paper1_with_keys.pdf \\
        --ref "JEE Advanced 2024, Paper 1" [--year 2024] [--split auto | --split "physics:1-9,chemistry:10-18,..."] \\
        [--key physics=keys_physics.txt ...] [--dry-run]

1. The PDF is cut into its subjects. --split auto starts a new subject wherever "SECTION 1" begins a page and names
   each part from its words (physics, chemistry, mathematics, biology); or give the pages yourself.
2. Each part becomes an upload in the subject's bank of that exam (JEE Advanced Physics, ...), marked as a PYQ with
   the reference. Gemini reads it a few pages at a time; a rate-limit answer is waited out, never paid around.
   Answers printed in the paper (official papers "with keys") are copied as they are.
3. --key subject=file fills empty answers from a key: lines "number answer" (a table copied from an official key).
4. Questions that are complete (topic, answer, no missing diagram, not a duplicate) are saved to the bank at once,
   paragraphs with all their questions. The rest stay under the bank's Unfinished uploads for a teacher to finish.

Runs again safely: a part already loaded under the same reference is skipped.
"""
import argparse
import html
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ai  # noqa: E402
import envfile  # noqa: E402
import figures  # noqa: E402
import imports  # noqa: E402
import tenancy  # noqa: E402

SUBJECT_WORDS = {
    "physics": r"\b(velocity|acceleration|force|charge|current|magnetic|lens|wavelength|resistance|momentum|frequency|"
               r"capacitor|voltage|photon|gravitational|refractive|oscillat\w*|friction|spring|pendulum|electric field)\b",
    "chemistry": r"\b(mol|moles?|reaction|compounds?|aqueous|enthalpy|oxidation|ions?|acid|pH|isomers?|catalyst|molar|"
                 r"organic|bonds?|hybridi[sz]ation|alkene|alkyl|benzene|electrolysis|equilibrium constant|reagent)\b",
    "mathematics": r"\b(function|matrix|matrices|integral|derivative|lim|real numbers|probability|ellipse|parabola|"
                   r"hyperbola|determinant|vectors?|series|tangent|sequence|polynomial|differentiable|domain)\b",
    "biology": r"\b(cells?|plants?|chromosomes?|enzymes?|species|tissues?|hormones?|DNA|genes?|photosynthesis|organisms?)\b",
}


def page_texts(path):
    n = int(re.search(r"Pages:\s+(\d+)", subprocess.run(["pdfinfo", path], capture_output=True, text=True).stdout).group(1))
    return [subprocess.run(["pdftotext", "-f", str(i), "-l", str(i), "-layout", path, "-"],
                           capture_output=True, text=True).stdout for i in range(1, n + 1)]


def auto_split(texts):
    """[(subject, first page, last page)] from where SECTION 1 starts a page, named by the words in each part."""
    starts = [i for i, t in enumerate(texts) if re.search(r"SECTION\s*1\b", t[:600])] or [0]
    if starts[0] != 0:
        starts[0] = 0
    parts, scores = [], []
    for k, s in enumerate(starts):
        e = (starts[k + 1] if k + 1 < len(starts) else len(texts)) - 1
        words = " ".join(texts[s:e + 1])
        n = max(1, len(words.split()))
        scores.append({sub: len(re.findall(rx, words, re.I)) * 1000 / n for sub, rx in SUBJECT_WORDS.items()})
        parts.append((s + 1, e + 1))
    # each part a different subject: the assignment with the highest total score
    from itertools import permutations
    best = max(permutations(SUBJECT_WORDS, len(parts)), key=lambda subs: sum(sc[x] for sc, x in zip(scores, subs)))
    return [(sub, a, b, {k: round(v) for k, v in sc.items()}) for sub, (a, b), sc in zip(best, parts, scores)]


def given_split(spec):
    out = []
    for part in spec.split(","):
        sub, pages = part.split(":")
        a, b = pages.split("-")
        out.append((sub.strip().lower(), int(a), int(b), {}))
    return out


def cut(path, first, last):
    from pypdf import PdfReader, PdfWriter
    reader, writer = PdfReader(path), PdfWriter()
    for i in range(first - 1, last):
        writer.add_page(reader.pages[i])
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def bank_for(conn, exam, subject):
    row = conn.execute("SELECT w.id FROM workspaces w JOIN subjects s ON s.id = w.subject_id "
                       "WHERE w.exam = ? AND (s.master_key = ? OR lower(s.name) = ?)", (exam, subject, subject)).fetchone()
    if not row:
        raise SystemExit(f"No {subject} bank for {exam}. Open the app once so the exam banks are made.")
    return row[0]


def read_key(path):
    """{number: answer} from lines like '12  B, D' or '5 [0.45 - 0.55]'."""
    out = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            m = re.match(r"\s*(\d{1,3})\s+(.+?)\s*$", line)
            if m:
                out[m.group(1)] = m.group(2)
    return out


SKIPPED = []


def forget_chunk(conn, batch_id, index):
    """Read a page group again: its staged questions go and it counts as unread."""
    batch = imports.get_batch(conn, batch_id)
    done = [c for c in json.loads(batch["done_chunks"]) if c != index]
    conn.execute("DELETE FROM staged_questions WHERE batch_id = ? AND chunk = ? AND status = 'pending'", (batch_id, index))
    conn.execute("UPDATE import_batches SET done_chunks = ? WHERE id = ?", (json.dumps(done), batch_id))


def extract_all(conn, batch_id, chunks, log, tries_when_empty=3):
    for i in range(chunks):
        empty = 0
        for attempt in range(1, 30):
            try:
                r = imports.extract_chunk(conn, batch_id, i)
                conn.commit()
                if not r["found"] and not r.get("repeat") and empty + 1 < tries_when_empty:
                    empty += 1  # nothing read: often a reply that could not be parsed; read the pages again
                    log(f"    pages part {i + 1}/{chunks}: nothing found, reading again")
                    forget_chunk(conn, batch_id, i)
                    conn.commit()
                    continue
                log(f"    pages part {i + 1}/{chunks}: {r['found']} questions")
                break
            except ai.AiError as exc:
                if "RECITATION" in str(exc) or "blocked" in str(exc).lower():
                    # Gemini declined to copy these pages (its filter on reproducing published text): left to a teacher
                    first = i * imports.PAGES_PER_CHUNK + 1
                    log(f"    pages part {i + 1}/{chunks}: Gemini declined to read it ({exc}); "
                        f"pages {first}-{first + imports.PAGES_PER_CHUNK - 1} of this part are left for a teacher")
                    SKIPPED.append(f"{imports.get_batch(conn, batch_id)['name']}: page part {i + 1}")
                    break
                if "rate limit" in str(exc).lower() or "HTTP 5" in str(exc) or "reach" in str(exc).lower():
                    wait = min(60 * attempt, 600)
                    log(f"    waiting {wait}s ({exc})")
                    time.sleep(wait)
                    continue
                raise
        else:
            raise SystemExit("Gave up after repeated rate limits; run the same command again later to continue.")


def fill_key(conn, batch_id, key):
    n = 0
    for r in conn.execute("SELECT id, data FROM staged_questions WHERE batch_id = ? AND status = 'pending'", (batch_id,)).fetchall():
        it = json.loads(r["data"])
        number = str(it.get("number") or "").strip().lstrip("Qq.").strip()
        if not it.get("answer") and number in key:
            ans = imports._clean_answer(key[number], it["qtype"], len(it.get("left") or []), len(it.get("right") or []))
            if not ans and it["qtype"] == "mcq_single":  # the key says it has more than one answer
                multi = imports._clean_answer(key[number], "mcq_multi")
                if multi:
                    it["qtype"], ans = "mcq_multi", multi
            if ans:
                it.update(answer=ans, answer_from="key")
                conn.execute("UPDATE staged_questions SET data = ? WHERE id = ?", (json.dumps(it), r["id"]))
                n += 1
    return n


MARKER = re.compile(r"^\s*(?:Q\.?\s*(\d{1,3})\b|Question Number\s*:\s*(\d{1,3}))")
# lines of a printed paper that are not the question's own words (NTA's ids and option labels)
NOT_QUESTION_WORDS = re.compile(r"\b(?:question\s*(?:id|type|number)|options?|status|chosen|given\s+answer|"
                                r"marks?|section|single\s+correct|numerical)\b", re.I)
WHOLE_MAX_WORDS = 12  # fewer of its own words in the text than this, and a wide picture: the question is the picture
WHOLE_MIN_SCALE = 60  # how wide (in % of the text width) that picture must be


def diagrams_by_question(part):
    """({question number: [(png or jpeg bytes, width in % of the text width)]}, {question number: words}) for the
    pictures in a PDF part, each given to the question whose marker (Q.5, Question Number : 26) comes before it on the
    page (or on an earlier page), and the number of the question's own words printed as text (a question printed as
    a picture, as NTA does, has almost none)."""
    out, words_of = {}, {}
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "part.pdf")
        with open(src, "wb") as fh:
            fh.write(part)
        subprocess.run(["pdftohtml", "-xml", "-q", "-nodrm", src, os.path.join(tmp, "x")], capture_output=True)
        try:
            xml = open(os.path.join(tmp, "x.xml"), encoding="utf-8", errors="replace").read()
        except OSError:
            return out, words_of
        current = None
        for page in re.findall(r"<page\b(.*?)</page>", xml, re.S):
            width = float((re.search(r'width="(\d+)"', page) or [0, 892])[1])
            items = []
            for m in re.finditer(r'<text top="(\d+)" left="(\d+)"[^>]*>(.*?)</text>', page, re.S):
                words = html.unescape(re.sub(r"<[^>]+>", "", m.group(3)))
                q = MARKER.match(words)
                if q:
                    items.append((int(m.group(1)), 0, q.group(1) or q.group(2)))
                elif not NOT_QUESTION_WORDS.search(words) and len(words.split()) > 3:  # labels like "(2)" don't count
                    items.append((int(m.group(1)), 2, len(words.split())))
            for m in re.finditer(r'<image top="(\d+)" left="(\d+)" width="(\d+)" height="(\d+)" src="([^"]+)"', page):
                items.append((int(m.group(1)), 1, (int(m.group(3)), int(m.group(4)), m.group(5))))
            for _, kind, val in sorted(items, key=lambda x: (x[0], x[1])):
                if kind == 0:
                    current = val
                    words_of.setdefault(current, 0)
                elif kind == 2:
                    if current is not None:
                        words_of[current] = words_of.get(current, 0) + val
                elif current is not None:
                    w, h, name = val
                    if w < 25 or h < 15:  # bullets, rules and logos
                        continue
                    path = name if os.path.isabs(name) else os.path.join(tmp, os.path.basename(name))
                    try:
                        data = open(path, "rb").read()
                    except OSError:
                        continue
                    out.setdefault(current, []).append((data, max(20, min(100, round(100 * w / (width * 0.8))))))
    return out, words_of


def printed_as_picture(pics, words):
    """True when the question itself is a picture (its text and diagram, as NTA prints them): more than three
    pictures under one number, or one wide picture and almost none of the question's words as text."""
    if len(pics) > 3:
        return True
    return words < WHOLE_MAX_WORDS and max(scale for _, scale in pics) >= WHOLE_MIN_SCALE


def attach_diagrams(conn, batch_id, part, log):
    """Give the questions that need a diagram the pictures found under their number."""
    found, words_of = diagrams_by_question(part)
    if not found:
        return 0
    ws = imports.get_batch(conn, batch_id)["workspace_id"]
    n = 0
    for r in conn.execute("SELECT id, data FROM staged_questions WHERE batch_id = ? AND status = 'pending'", (batch_id,)).fetchall():
        it = json.loads(r["data"])
        number = str(it.get("number") or "").strip().lstrip("Qq.").strip()
        pics = found.get(number)
        if not it.get("has_figure") or it.get("figure_id") or not pics:
            continue
        whole = printed_as_picture(pics, words_of.get(number, 0))
        if whole:  # the question as printed: keep the largest picture, shown alone across the full width
            pics = [(max(pics, key=lambda p: len(p[0]))[0], 100)]
        ids = []
        for data, scale in pics:
            # NTA prints each question as one picture (words and diagram): the words are read as text, so only the
            # drawing is kept, or the question would show twice
            data, share = figures.crop_to_diagram(data)
            scale = max(15, min(100, round(scale * share)))
            try:
                fid = figures.store_figure(conn, ws, data)
                figures.set_scale(conn, fid, scale)
                if whole:
                    figures.set_whole(conn, fid, True)
                ids.append((fid, scale))
            except Exception as exc:  # an image the figure code cannot read
                log(f"    picture for question {number} skipped: {exc}")
        if not ids:
            continue
        if len(ids) == 1:
            it["figure_id"] = ids[0][0]
        else:
            it["text"] = it["text"].rstrip() + "\n" + "\n".join(f"[[fig:{fid}|{scale}]]" for fid, scale in ids)
            it["has_figure"] = False
        it["figure_note"] = ("The question as printed in the official paper, shown as a picture in place of the typed text: "
                             "check it belongs here." if whole else
                             "Diagram taken from the official paper by position: check it belongs here.")
        conn.execute("UPDATE staged_questions SET data = ? WHERE id = ?", (json.dumps(it), r["id"]))
        n += 1
    conn.commit()
    return n


def complete(it):
    return bool(it.get("topic_id")) and bool(it.get("answer")) and not it.get("duplicate") and \
        not (it.get("has_figure") and not it.get("figure_id"))


def save_complete(conn, batch_id):
    # a question number already saved from this upload (a page part read twice) is not saved again
    saved = {str(json.loads(r[0]).get("number") or "").strip() for r in conn.execute(
        "SELECT data FROM staged_questions WHERE batch_id = ? AND status = 'saved'", (batch_id,))} - {""}
    again = [it["id"] for it in imports.batch_detail(conn, batch_id)["items"] if str(it.get("number") or "").strip() in saved]
    if again:
        imports.skip_items(conn, batch_id, again)
    items = imports.batch_detail(conn, batch_id)["items"]
    singles = [it for it in items if not it.get("passage_key") and complete(it)]
    groups = {}
    for it in items:
        if it.get("passage_key"):
            groups.setdefault(it["passage_key"], []).append(it)
    whole = [{"topic_id": g[0]["topic_id"], "text": g[0]["passage"], "figure_id": None, "items": g}
             for g in groups.values() if all(complete(x) for x in g) and 1 <= len(g) <= 6]
    res = imports.save_items(conn, batch_id, singles, whole)
    conn.commit()
    left = len(items) - sum(1 for r in res if r["ok"])
    return sum(1 for r in res if r["ok"]), left, [r["error"] for r in res if not r["ok"]][:5]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--institute", required=True)
    ap.add_argument("--exam", required=True, help="JEE_MAIN, JEE_ADV, NEET, MHT_CET, ...")
    ap.add_argument("--file", required=True)
    ap.add_argument("--ref", required=True, help='for example "JEE Advanced 2024, Paper 1"')
    ap.add_argument("--split", default="auto")
    ap.add_argument("--key", action="append", default=[], help="subject=path of a key (number answer per line)")
    ap.add_argument("--only", help="load only this subject")
    ap.add_argument("--dry-run", action="store_true", help="show the split and stop")
    ap.add_argument("--finish", action="store_true",
                    help="for a paper loaded before: read empty page parts again, attach diagrams, save what is complete")
    args = ap.parse_args()
    envfile.load()
    log = lambda m: print(m, flush=True)  # noqa: E731

    texts = page_texts(args.file)
    parts = auto_split(texts) if args.split == "auto" else given_split(args.split)
    for sub, a, b, score in parts:
        log(f"{sub}: pages {a}-{b} {score or ''}")
    if len({p[0] for p in parts}) != len(parts):
        raise SystemExit("Two parts got the same subject. Give the pages with --split.")
    if args.dry_run:
        return
    if not ai.enabled():
        raise SystemExit("No Gemini key: put GEMINI_API_KEY in .env first.")
    keys = {k.split("=", 1)[0].lower(): read_key(k.split("=", 1)[1]) for k in args.key}

    conn = tenancy.connect(args.institute)
    tenancy.activate(args.institute)

    def finish(batch, part, sub):
        n = attach_diagrams(conn, batch, part, log)
        if n:
            log(f"    {n} diagrams attached from the paper")
        if sub in keys:
            log(f"    {fill_key(conn, batch, keys[sub])} answers filled from the key")
            conn.commit()
        saved, left, errors = save_complete(conn, batch)
        log(f"    saved {saved}; {left} left under Unfinished uploads" + (f" ({'; '.join(errors)})" if errors else ""))

    for sub, a, b, _ in parts:
        if args.only and sub != args.only:
            continue
        ws = bank_for(conn, args.exam, sub)
        ref = args.ref
        part = cut(args.file, a, b)
        old = conn.execute("SELECT id, chunks FROM import_batches WHERE workspace_id = ? AND source_ref = ?", (ws, ref)).fetchone()
        loaded = old and conn.execute("SELECT 1 FROM questions WHERE workspace_id = ? AND source_ref = ?", (ws, ref)).fetchone()
        if loaded and not args.finish:
            log(f"{sub}: already loaded as '{ref}', skipped (use --finish to read empty parts again and attach diagrams)")
            continue
        if old:
            batch, chunks = old["id"], old["chunks"]
            if args.finish:
                # a page part that gave fewer questions than its Q.n markers (or none) is read again
                marks = [len({m.group(1) or m.group(2) for t in texts[a - 1 + c * imports.PAGES_PER_CHUNK:
                                                                  a - 1 + (c + 1) * imports.PAGES_PER_CHUNK]
                              for m in (MARKER.match(line) for line in t.splitlines()) if m}) for c in range(chunks)]
                got = [conn.execute("SELECT COUNT(*) FROM staged_questions WHERE batch_id = ? AND chunk = ?",
                                    (batch, c)).fetchone()[0] for c in range(chunks)]
                empty = [c for c in range(chunks) if got[c] == 0 or got[c] < marks[c]]
                for c in empty:
                    forget_chunk(conn, batch, c)
                conn.commit()
                log(f"{sub}: finishing upload {batch}" + (f", reading parts {[c + 1 for c in empty]} again" if empty else ""))
            else:
                log(f"{sub}: continuing upload {batch}")
        else:
            batch = imports.new_batch(conn, ws, "pdf", f"{ref} ({sub})", "pyq", ref, use_ai=True)
            chunks = imports.add_pdf(conn, batch, part)["chunks"]
            conn.commit()
            log(f"{sub}: upload {batch}, {chunks} page parts")
        extract_all(conn, batch, chunks, log)
        finish(batch, part, sub)
    if SKIPPED:
        log("Page parts Gemini declined to read (add these questions by hand): " + "; ".join(SKIPPED))
    conn.close()


if __name__ == "__main__":
    main()
