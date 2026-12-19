"""Reading typed sources with code, without AI: the text layer of a PDF, a Word .docx file, and plain text.

The result is a list of questions with their options, answers and solutions as printed. An answer key or a
solutions section at the back ("Answer Key", "Hints and Solutions") is matched to the questions by question number.
Nothing here guesses an answer or writes a solution: what the source does not print stays empty for the teacher.

Input to parse() is a list of lines: {"text": str, "images": [bytes], "page": int}. read_pdf_text() and
read_docx() produce such lines.
"""
import io
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
import xml.etree.ElementTree as ET

MAX_QUESTIONS = 2000

# ----------------------------------------------------------------------------------------------
# Patterns
# ----------------------------------------------------------------------------------------------

STARTS = {  # question number styles; the one with the longest consistent run is used for the whole document
    "q": re.compile(r"^\s*Q(?:uestion)?\s*\.?\s*(?:No\.?\s*)?(\d{1,3})\s*[.):\-]?\s+(?=\S)", re.I),
    "dot": re.compile(r"^\s*(\d{1,3})\s*\.\s*(?:(?=\S)(?!\d)|$)"),  # "21." alone on its line counts too (a figure follows)
    "paren": re.compile(r"^\s*(\d{1,3})\s*\)\s*(?=\S)"),
    "bracket": re.compile(r"^\s*\((\d{1,3})\)\s*(?=\S)"),
}
STYLE_ORDER = ("q", "dot", "paren", "bracket")
KEY_HEAD = re.compile(r"^\W*(?:answer\s*keys?|answers?|answer\s*sheet|keys?|key\s+to\s+.{0,40})\W*$", re.I)
SOL_HEAD = re.compile(r"^\W*(?:hints?\s*(?:and|&)\s*solutions?|solutions?|detailed\s+solutions?|explanations?|hints?|"
                      r"solutions?\s+to\s+.{0,40}|hints?\s*(?:and|&)\s*solutions?\s+to\s+.{0,40})\W*$", re.I)
ANSWER_LINE = re.compile(r"^\s*(?:Ans(?:wer)?s?|Correct\s+(?:answer|option|choice)|Key)\s*(?:is)?\s*[.:\-–]*\s*(.+)$", re.I)
SOLUTION_LINE = re.compile(r"^\s*(?:Sol(?:ution)?n?|Explanation|Hint)\s*[.:\-–]+\s*(.*)$", re.I)
INSTRUCTION = re.compile(r"^\s*(?:section|part|exercise|level|single\s+(?:correct|choice)|multiple\s+(?:correct|choice)|"
                         r"one\s+or\s+more|more\s+than\s+one|integer|numerical|matrix|match(?:ing)?\s+(?:the\s+)?(?:column|list)|"
                         r"assertion|directions?)\b", re.I)
PASSAGE_HEAD = re.compile(r"^\s*(?:paragraph|passage|comprehension)\b(.*)$", re.I)
LEVEL_HEAD = re.compile(r"^\W*(?:level|exercise)\s*[-\u2013:#]?\s*(IV|I{1,3}|[1-4])\b", re.I)
_ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4}


def _level_of(lines):
    """The level of the last "Level 2" / "Exercise III" heading among these lines, or 0."""
    found = 0
    for ln in lines:
        m = LEVEL_HEAD.match(ln["text"].strip())
        if m:
            v = m.group(1).lower()
            found = _ROMAN.get(v) or int(v)
    return found
RANGE = re.compile(r"(\d{1,3})\s*(?:to|-|–|and|&)\s*(\d{1,3})")
PAIR = re.compile(r"(?<![\w.])(\d{1,3})\s*(?:[.):\-–]\s*|\s+(?=[(A-Da-d]))\(?\s*"
                  r"([A-Da-d](?:\s*[,&]\s*[A-Da-d])*|-?\d+(?:\.\d+)?(?:\s*,\s*\d+)*)\s*\)?(?![\w])")
TABLE_Q = re.compile(r"^\s*(?:Q\.?\s*No\.?|Que(?:stion)?s?\.?|Q)\s*[.:]?\s*((?:\d{1,3}\s+){1,}\d{1,3})\s*$", re.I)
TABLE_A = re.compile(r"^\s*(?:Ans(?:wer)?s?\.?|Key)\s*[.:]?\s*(.+)$", re.I)
MATRIX_KEY = re.compile(r"^\s*(\d{1,3})\s*[.):]?\s*((?:[A-E]\s*[-\u2192:>]+\s*\(?[P-T]\)?(?:\s*,\s*\(?[P-T]\)?)*\s*[;,]?\s*){2,})")
FIGURE_WORDS = re.compile(r"\b(?:figure|fig\.|diagram|shown\s+(?:in|below|above)|graph|circuit)\b", re.I)
COLUMN = re.compile(r"\b(?:column|list)\s*[-–]?\s*(I{1,2}|1|2)\b", re.I)

OPTION_FORMATS = [  # (name, pattern for one label); labels are tried A..D (or 1..4) in order
    ("(A)", lambda l: r"\(\s*%s\s*\)" % l),
    ("A)", lambda l: r"(?:(?<=\s)|^)%s\s*\)" % l),
    ("A.", lambda l: r"(?:(?<=\s)|^)%s\s*\.\s" % l),
]
LABEL_SETS = [list("ABCD"), list("abcd"), list("1234")]


# ----------------------------------------------------------------------------------------------
# Small helpers
# ----------------------------------------------------------------------------------------------

def _clean(text):
    text = text.replace(" ", " ").replace("​", "")
    return re.sub(r"[ \t]+", " ", text).strip()


def find_options(body):
    """(stem, [a, b, c, d], label_set) when four labelled options follow each other in order, else None."""
    best = None
    for labels in LABEL_SETS:
        for _, pat in OPTION_FORMATS:
            if labels[0] == "1" and _ == "A.":
                continue  # "1. " inside a stem is too common
            pos, marks = 0, []
            for lab in labels:
                m = re.compile(pat(re.escape(lab)), re.M).search(body, pos)
                if not m:
                    break
                marks.append(m)
                pos = m.end()
            if len(marks) == 4:
                if best is None or marks[0].start() > best[0][0].start():
                    best = (marks, labels)
    if not best:
        return None
    marks, labels = best
    stem = body[:marks[0].start()].strip()
    opts = [body[marks[i].end():(marks[i + 1].start() if i < 3 else len(body))].strip() for i in range(4)]
    if not stem or not all(opts):
        return None
    return stem, [_clean(o.replace("\n", " ")) for o in opts], labels


def answer_letters(raw, numeric_labels=True):
    """'(b)', 'B', 'b, c', 'A and C', '(2)' -> 'B' / 'B,C' / 'A,C'. Empty when it is not an option answer."""
    raw = str(raw or "").strip()
    letters = re.findall(r"(?<![A-Za-z])([A-Da-d])(?![A-Za-z])", raw)
    if letters:
        return ",".join(sorted({c.upper() for c in letters}))
    if numeric_labels:
        digits = re.findall(r"(?<!\d)([1-4])(?![\d.])", raw)
        if digits and len(raw) <= 12:
            return ",".join(sorted({"ABCD"[int(d) - 1] for d in digits}))
    return ""


def answer_number(raw):
    m = re.search(r"-?\d+(?:\.\d+)?", str(raw or ""))
    return m.group(0) if m else ""


def _is_key_line(text):
    """A line that is mostly 'number answer' pairs, like '1. (b)  2. (c)  3. (a)'."""
    pairs = list(PAIR.finditer(text))
    if len(pairs) < 3:
        return False
    covered = sum(len(m.group(0)) for m in pairs)
    return covered >= 0.7 * len(text.replace(" ", "")) or covered >= 0.6 * len(text)


# ----------------------------------------------------------------------------------------------
# Parsing
# ----------------------------------------------------------------------------------------------

def _segments(lines):
    """Split lines into question, key and solution segments by headings (and by blocks of key-like lines)."""
    segs, mode = [], "q"
    cur = {"kind": "q", "lines": []}
    for ln in lines:
        t = ln["text"].strip()
        if t and len(t) <= 60 and KEY_HEAD.match(t):
            segs.append(cur)
            cur, mode = {"kind": "key", "lines": []}, "key"
            continue
        if t and len(t) <= 70 and SOL_HEAD.match(t):
            segs.append(cur)
            cur, mode = {"kind": "sol", "lines": []}, "sol"
            continue
        if mode == "q" and t and _is_key_line(t):
            if cur["kind"] != "key":
                segs.append(cur)
                cur = {"kind": "key", "lines": [], "implicit": True}
            cur["lines"].append(ln)
            continue
        if cur.get("implicit") and t and not _is_key_line(t) and not TABLE_A.match(t) and not TABLE_Q.match(t):
            segs.append(cur)
            cur = {"kind": "q", "lines": []}
        if mode == "key" and t and not cur.get("implicit") and len(t) > 40 and not _is_key_line(t) and not PAIR.search(t):
            segs.append(cur)  # a long line that is not a key: the questions go on
            cur, mode = {"kind": "q", "lines": []}, "q"
        cur["lines"].append(ln)
    segs.append(cur)
    return [s for s in segs if s["lines"]]


def _choose_style(lines):
    """The numbering style with the longest sequence of consecutive question numbers."""
    best, best_run = None, 0
    for style in STYLE_ORDER:
        # The longest unbroken run 1, 2, 3 ... (numbering may restart in each exercise). Option labels such as
        # (1) (2) (3) (4) restart every few lines, so they never beat the real question numbers 1. 2. 3. ... 45.
        run, longest, last = 0, 0, None
        for ln in lines:
            m = STARTS[style].match(ln["text"])
            if not m:
                continue
            n = int(m.group(1))
            run = run + 1 if last is not None and n == last + 1 else 1  # a break starts a new run (any number)
            last = n
            longest = max(longest, run)
        if longest > best_run:
            best, best_run = style, longest
    return best if best_run >= 1 else None


def _blocks(lines, style, strict=True):
    """Number-started blocks: [{"num", "section", "lines"}], plus the lines before the first block.
    strict: numbers must run on (a solutions section may skip numbers, so it is not strict)."""
    pat = STARTS[style]
    blocks, head, last, section = [], [], None, 0
    for ln in lines:
        m = pat.match(ln["text"]) if style else None
        if m:
            n = int(m.group(1))
            ok = last is None or n in (last + 1, last + 2) or (n == 1 and last >= 1) or (not strict and n > last)
            if ok:
                if last is not None and n == 1:
                    section += 1
                last = n
                blocks.append({"num": n, "section": section,
                               "lines": [dict(ln, text=ln["text"][m.end():])]})
                continue
        (blocks[-1]["lines"] if blocks else head).append(ln)
    return blocks, head


def _split_tail(block_lines):
    """Lines at the end of a block that are instructions or a passage heading belong to what follows."""
    tail = []
    i = len(block_lines)
    while i > 1:
        t = block_lines[i - 1]["text"].strip()
        if not t and not block_lines[i - 1].get("images"):
            i -= 1
            continue
        if (len(t) <= 120 and INSTRUCTION.match(t)) or PASSAGE_HEAD.match(t):
            i -= 1
            continue
        break
    # take from the first passage heading onwards (its text runs to the next question)
    for j in range(1, len(block_lines)):
        if PASSAGE_HEAD.match(block_lines[j]["text"].strip()):
            i = min(i, j)
            break
    return block_lines[:i], block_lines[i:]


def _join(lines, joiner):
    return _clean_lines([ln["text"] for ln in lines], joiner)


def _clean_lines(texts, joiner):
    texts = [_clean(t) for t in texts]
    return joiner.join(t for t in texts if t).strip()


def _matrix(body):
    """Column I / Column II items from a match-the-columns body: (stem, left, right, rest) or None."""
    if len(COLUMN.findall(body)) < 2:
        return None
    first = COLUMN.search(body)
    stem = body[:first.start()].strip()
    marks = list(re.finditer(r"(?:(?<=\s)|^)\(\s*([A-Ea-eP-Tp-t])\s*\)\s*|^\s*([A-EP-T])\s*[.)]\s+", body[first.start():], re.M))
    left, right, last_end = {}, {}, None
    items = []
    for i, m in enumerate(marks):
        lab = (m.group(1) or m.group(2)).upper()
        start = first.start() + m.end()
        end = first.start() + (marks[i + 1].start() if i + 1 < len(marks) else len(body) - first.start())
        items.append((lab, body[start:end]))
    for lab, txt in items:
        txt = COLUMN.sub("", txt).strip()
        (left if lab in "ABCDE" else right).setdefault(lab, _clean(txt.replace("\n", " ")))
    left_items = [left[k] for k in "ABCDE" if k in left]
    right_items = [right[k] for k in "PQRST" if k in right]
    if len(left_items) < 2 or len(right_items) < 2:
        return None
    return stem, left_items, right_items


_STATEMENT = re.compile(r"\s+(?=\(\s*(?:[A-Ea-e]|i{1,3}|iv|v|I{1,3}|IV|V)\s*\)\s)")


def _statement_lines(stem):
    """A stem that lists statements (A) (B) ... or (i) (ii) ... before the real options keeps each on its own line."""
    return _STATEMENT.sub("\n", stem) if len(_STATEMENT.findall(stem)) >= 2 else stem


def _question(block, joiner, hint):
    """Turn one numbered block into a question dict."""
    body_lines, ans_raw, sol_lines, mode = [], "", [], "body"
    images, sol_images = [], []
    for ln in block["lines"]:
        t = ln["text"]
        a = ANSWER_LINE.match(t)
        s = SOLUTION_LINE.match(t)
        if a and mode != "sol" and len(a.group(1)) <= 40:
            ans_raw = a.group(1).strip()
            mode = "ans"
            continue
        if s:
            mode = "sol"
            if s.group(1).strip():
                sol_lines.append(s.group(1))
            sol_images += ln.get("images") or []
            continue
        if mode == "sol" or (mode == "ans" and t.strip()):
            mode = "sol"
            sol_lines.append(t)
            sol_images += ln.get("images") or []
        else:
            body_lines.append(t)
            images += ln.get("images") or []
    body = joiner.join(_clean(t) for t in body_lines if _clean(t))
    q = {"number": block["num"], "section": block["section"], "page": block["lines"][0].get("page", 0),
         "qtype": "", "options": ["", "", "", ""], "left": [], "right": [], "answer_raw": ans_raw,
         "answer_from": "source" if ans_raw else "", "solution": _clean_lines(sol_lines, joiner),
         "solution_from": "source" if sol_lines else "", "images": images, "solution_images": sol_images,
         "passage_key": "", "passage": ""}
    mx = _matrix(body)
    opts = find_options(body)
    if mx and not (opts and answer_letters(ans_raw) and "-" not in ans_raw):
        q["text"], q["left"], q["right"], q["qtype"] = mx[0] or body, mx[1], mx[2], "matrix"
    elif opts:
        q["text"], q["options"] = _statement_lines(opts[0]), opts[1]
        q["numeric_labels"] = opts[2][0] == "1"
        q["qtype"] = "mcq_multi" if hint == "multi" else "mcq_single"
    else:
        q["text"] = body
        q["qtype"] = "numerical"
    return q


def _key_entries(lines):
    """[(section, number, raw answer)] from an answer key, in order; a number going back starts a new section."""
    raw = []
    texts = [ln["text"].strip() for ln in lines]
    i = 0
    while i < len(texts):
        tq = TABLE_Q.match(texts[i])
        ta = TABLE_A.match(texts[i + 1]) if tq and i + 1 < len(texts) else None
        if tq and ta:  # Q.No 1 2 3 / Ans b c a
            nums = tq.group(1).split()
            vals = re.findall(r"\(?([A-Da-d](?:,[A-Da-d])*|-?\d+(?:\.\d+)?)\)?", ta.group(1))
            raw += list(zip([int(n) for n in nums], vals))
            i += 2
            continue
        for part in re.split(r"(?=(?<![\w.])\d{1,3}\s*[.):]\s*[A-E]\s*[-\u2192:>])", texts[i]):
            mx = MATRIX_KEY.match(part)
            if mx:  # 8. A-Q,S; B-P,R; C-P,R; D-Q,S
                raw.append((int(mx.group(1)), mx.group(2).strip().rstrip(";")))
            else:
                raw += [(int(m.group(1)), m.group(2)) for m in PAIR.finditer(part)]
        i += 1
    out, section, last = [], 0, None
    for n, val in raw:
        if last is not None and n <= last:
            section += 1
        last = n
        out.append((section, n, val))
    return out


def _solution_entries(lines, joiner):
    style = _choose_style(lines)
    blocks, _ = _blocks(lines, style, strict=False) if style else ([], [])
    out = []
    for b in blocks:
        text = _join(b["lines"], joiner)
        m = SOLUTION_LINE.match(text)
        text = m.group(1) if m else text
        imgs = [img for ln in b["lines"] for img in (ln.get("images") or [])]
        if text or imgs:
            out.append((b["section"], b["num"], text, imgs))
    return out


def _match(questions, entries, apply):
    """Apply key entries [(section, number, ...)] to questions by number. Returns (matched, unmatched): an entry
    for a question that already printed its own answer counts as neither."""
    if not entries:
        return 0, 0
    q_sections = len({q["section"] for q in questions})
    e_sections = len({e[0] for e in entries})
    by_both = {(q["section"], q["number"]): q for q in questions}
    nums = [q["number"] for q in questions]
    by_num = {q["number"]: q for q in questions if nums.count(q["number"]) == 1}
    e_nums = [e[1] for e in entries]
    matched = had = 0
    for e in entries:
        if q_sections == e_sections:
            q = by_both.get((e[0], e[1]))
        elif e_nums.count(e[1]) == 1:
            q = by_num.get(e[1])
        else:
            q = None
        if q is not None:
            if apply(q, e):
                matched += 1
            else:
                had += 1
    return matched, len(entries) - matched - had


def parse(lines, joiner=" "):
    """Parse lines into {"questions": [...], "report": {...}}. joiner: how wrapped lines are joined (" " for PDF
    text, "\\n" for paragraphs of a Word file)."""
    segs = _segments(lines)
    q_lines = [ln for s in segs if s["kind"] == "q" for ln in s["lines"]]
    style = _choose_style(q_lines)
    blocks, head = _blocks(q_lines, style) if style else ([], [])
    questions, hint, passage, n_passages = [], "", None, 0
    level = _level_of(head)  # a combined file: each question takes the level heading above it
    for b in blocks[:MAX_QUESTIONS]:
        own, tail = _split_tail(b["lines"])
        q = _question(dict(b, lines=own), joiner, hint)
        q["level"] = level
        if passage and (passage["range"] is None and passage["left"] > 0 or
                        passage["range"] and passage["range"][0] <= q["number"] <= passage["range"][1]):
            q["passage_key"], q["passage"] = passage["key"], passage["text"]
            if q["qtype"] == "matrix":
                q["qtype"] = "numerical"
            passage["left"] -= 1
        elif passage and passage["range"] and q["number"] > passage["range"][1]:
            passage = None
        questions.append(q)
        # instructions and a passage after this question apply to the ones that follow
        level = _level_of(tail) or level
        tail_text = " ".join(ln["text"] for ln in tail if INSTRUCTION.match(ln["text"].strip()))
        if tail_text:  # a new section: its instructions decide single or multiple correct
            hint = "multi" if re.search(r"one\s+or\s+more|more\s+than\s+one|multiple\s+correct", tail_text, re.I) else ""
        head_i = next((i for i, ln in enumerate(tail) if PASSAGE_HEAD.match(ln["text"].strip())), None)
        if head_i is not None:
            head = tail[head_i]["text"]
            rng = RANGE.search(head)
            text = _join(tail[head_i + 1:], joiner)
            if text:
                n_passages += 1
                passage = {"key": f"P{n_passages}", "text": text, "left": 6,
                           "range": (int(rng.group(1)), int(rng.group(2))) if rng else None}
    # answer keys and solutions printed elsewhere
    keys = [e for s in segs if s["kind"] == "key" for e in _key_entries(s["lines"])]
    sols = [e for s in segs if s["kind"] == "sol" for e in _solution_entries(s["lines"], joiner)]

    def put_answer(q, e):
        if q["answer_raw"]:
            return False
        q["answer_raw"], q["answer_from"] = e[2], "key"
        return True

    def put_solution(q, e):
        if q["solution"] or q["solution_images"]:
            return False
        q["solution"], q["solution_images"], q["solution_from"] = e[2], list(e[3]), "key"
        return True
    keys_matched, keys_left = _match(questions, keys, put_answer)
    sols_matched, sols_left = _match(questions, sols, put_solution)
    for q in questions:
        _finish(q)
    report = {"questions": len(questions), "style": style or "", "answer_key_entries": len(keys),
              "answers_from_key": keys_matched, "answers_unmatched": keys_left,
              "solution_entries": len(sols), "solutions_from_key": sols_matched, "solutions_unmatched": sols_left,
              "with_answer": sum(1 for q in questions if q["answer"]), "with_solution": sum(1 for q in questions if q["solution"]),
              "paragraphs": n_passages}
    return {"questions": questions, "report": report}


def _finish(q):
    """Normalise the answer for the question's type, decide single or multiple correct, flag figures."""
    raw = q.pop("answer_raw")
    numeric_labels = q.pop("numeric_labels", True)
    if q["qtype"] in ("mcq_single", "mcq_multi"):
        q["answer"] = answer_letters(raw, numeric_labels)
        if q["answer"] and "," in q["answer"]:
            q["qtype"] = "mcq_multi"
    elif q["qtype"] == "matrix":
        q["answer"] = raw
    else:
        q["answer"] = answer_number(raw)
    if not q["answer"]:
        q["answer_from"] = ""
    q["has_figure"] = bool(FIGURE_WORDS.search(q["text"])) and not q["images"]
    q["figure_note"] = "The text mentions a figure" if q["has_figure"] else ""


# ----------------------------------------------------------------------------------------------
# PDF text layer
# ----------------------------------------------------------------------------------------------

_PAGE_NO = re.compile(r"^\s*(?:page|pg\.?|p\.)?\s*[-\u2013]?\s*\d{1,4}\s*[-\u2013]?\s*(?:(?:of|/)\s*\d{1,4})?\s*$", re.I)


def drop_page_furniture(lines, edge=2):
    """Remove running headers and footers (the same line at the top or bottom of several pages, page numbers aside)
    and bare page numbers, so a question whose options run onto the next page is joined without them."""
    by_page = {}
    for ln in lines:
        by_page.setdefault(ln["page"], []).append(ln)
    key = lambda t: re.sub(r"\d+", "#", re.sub(r"\s+", " ", t.strip().lower()))
    seen = {}
    for page, items in by_page.items():
        filled = [ln for ln in items if ln["text"].strip()]
        for ln in filled[:edge] + filled[-edge:]:
            seen.setdefault(key(ln["text"]), set()).add(page)
    repeated = {k for k, pages in seen.items() if k and len(pages) >= 2 and len(pages) >= 0.5 * len(by_page)}
    out = []
    for page, items in by_page.items():
        filled = [ln for ln in items if ln["text"].strip()]
        edges = {id(ln) for ln in filled[:edge] + filled[-edge:]}
        for ln in items:
            body = re.match(r"^\s*(?:Q\.?\s*)?\(?\d{1,3}\s*[.)]\s*\S|^\s*\(?[A-Da-d]\s*\)", ln["text"])  # a question or option
            if id(ln) in edges and (_PAGE_NO.match(ln["text"]) or (key(ln["text"]) in repeated and not body)):
                continue
            out.append(ln)
    return out


def read_pdf_text(data):
    """{"pages", "typed", "lines"} from a PDF's text layer. typed is False for scans (little or garbled text)."""
    from pypdf import PdfReader  # imports.add_pdf has already checked that pypdf is there
    reader = PdfReader(io.BytesIO(data))
    lines, good = [], 0
    for page_no, page in enumerate(reader.pages, start=1):
        try:
            text = page.extract_text() or ""
        except Exception:
            text = ""
        letters = sum(c.isalpha() for c in text)
        # a scan has no text layer (or a few stray characters); a short typed page, like an answer key, still counts
        if letters >= 40 and text.count("(cid:") < 5 and text.count("\ufffd") < 5:
            good += 1
        for t in text.splitlines():
            lines.append({"text": t, "images": [], "page": page_no})
    pages = len(reader.pages)
    lines = drop_page_furniture(lines)
    for ln in lines:
        ln["text"] = fix_symbols(ln["text"])
    return {"pages": pages, "typed": pages > 0 and good >= max(1, 0.7 * pages), "lines": lines}


# ----------------------------------------------------------------------------------------------
# Word .docx
# ----------------------------------------------------------------------------------------------

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
V = "{urn:schemas-microsoft-com:vml}"
WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
O = "{urn:schemas-microsoft-com:office:office}"
TEXT_WIDTH_EMU = 5943600  # a Word page's usual text width (6.5 inches): a picture's width is a share of it
IMG_MARK = re.compile(r"\[\[img:(\d+):(\d+)\]\]")


# Word documents typed with the old Symbol font keep Greek letters and maths signs in the private-use area
# (U+F020 to U+F0FF). This turns them into the real characters (Ω instead of \uf057).
_SYMBOL_LETTERS = dict(zip("ABGDEZHQIKLMNXOPRSTUFCYWJabgdezhqiklmnxoprstufcywjv",
                           "ΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩϑαβγδεζηθικλμνξοπρστυφχψωϕϖ"))
SYMBOL_MAP = {0xF000 + ord(k): v for k, v in _SYMBOL_LETTERS.items()}
SYMBOL_MAP.update({0xF000 + code: ch for code, ch in {
    0x20: " ", 0x22: "∀", 0x24: "∃", 0x27: "∋", 0x2A: "∗", 0x2D: "−", 0x40: "≅", 0x5E: "⊥", 0x60: "‾", 0x7E: "∼",
    0xA2: "′", 0xA3: "≤", 0xA5: "∞", 0xA6: "ƒ", 0xAB: "↔", 0xAC: "←", 0xAD: "↑", 0xAE: "→", 0xAF: "↓", 0xB0: "°",
    0xB1: "±", 0xB2: "″", 0xB3: "≥", 0xB4: "×", 0xB5: "∝", 0xB6: "∂", 0xB7: "•", 0xB8: "÷", 0xB9: "≠", 0xBA: "≡",
    0xBB: "≈", 0xBC: "…", 0xC4: "⊗", 0xC5: "⊕", 0xC6: "∅", 0xC7: "∩", 0xC8: "∪", 0xC9: "⊃", 0xCA: "⊇", 0xCC: "⊂",
    0xCD: "⊆", 0xCE: "∈", 0xCF: "∉", 0xD0: "∠", 0xD1: "∇", 0xD5: "∏", 0xD6: "√", 0xD7: "·", 0xD8: "¬", 0xD9: "∧",
    0xDA: "∨", 0xDB: "⇔", 0xDC: "⇐", 0xDD: "⇑", 0xDE: "⇒", 0xDF: "⇓", 0xE5: "∑", 0xF2: "∫"}.items()})


def fix_symbols(text):
    return text.translate(SYMBOL_MAP) if text else text


def _is_vector(blob):
    """EMF or WMF: how Word keeps ChemDraw structures, MathType equations and drawings made in Office."""
    return (blob[:4] == b"\x01\x00\x00\x00" and blob[40:44] == b" EMF") or blob[:4] in (b"\xd7\xcd\xc6\x9a", b"\x01\x00\x09\x00",
                                                                                      b"\x02\x00\x09\x00")


def vector_to_png(blobs):
    """Convert EMF/WMF pictures to PNG with LibreOffice (one run for all of them). Returns {index: png bytes}; a
    picture that cannot be converted (no LibreOffice on the server, or a damaged file) is left out."""
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not blobs or not soffice:
        return {}
    out = {}
    with tempfile.TemporaryDirectory() as tmp:
        names = []
        for i, blob in blobs.items():
            ext = "emf" if blob[40:44] == b" EMF" else "wmf"
            name = os.path.join(tmp, f"p{i}.{ext}")
            with open(name, "wb") as fh:
                fh.write(blob)
            names.append(name)
        try:
            subprocess.run([soffice, "--headless", "--norestore", f"-env:UserInstallation=file://{tmp}/profile",
                            "--convert-to", "png", "--outdir", tmp] + names,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return {}
        for i in blobs:
            path = os.path.join(tmp, f"p{i}.png")
            if os.path.isfile(path):
                with open(path, "rb") as fh:
                    out[i] = fh.read()
    return out
NARY = {"∑": r"\sum", "∏": r"\prod", "∫": r"\int", "∬": r"\iint", "∮": r"\oint"}
ACCENTS = {"⃗": r"\vec", "̂": r"\hat", "̃": r"\tilde", "̇": r"\dot", "¯": r"\bar"}


class DocxError(Exception):
    pass


def _attr(el, name, default=None):
    if el is None:
        return default
    return el.get(M + name, el.get(W + name, default))


def _chr(el, tag, default):
    pr = el.find(M + tag + "Pr") if el is not None else None
    c = pr.find(M + "chr") if pr is not None else None
    return _attr(c, "val", default)


def omml(el):
    """Word's equation markup to LaTeX (the common structures; anything else keeps its text)."""
    tag = el.tag.replace(M, "")
    kids = lambda name: "".join(omml(c) for c in el.findall(M + name))  # noqa: E731
    if tag == "r":
        return "".join(t.text or "" for t in el.iter(M + "t"))
    if tag == "f":
        return r"\frac{%s}{%s}" % (kids("num"), kids("den"))
    if tag == "sSup":
        return "{%s}^{%s}" % (kids("e"), kids("sup"))
    if tag == "sSub":
        return "{%s}_{%s}" % (kids("e"), kids("sub"))
    if tag == "sSubSup":
        return "{%s}_{%s}^{%s}" % (kids("e"), kids("sub"), kids("sup"))
    if tag == "sPre":
        return "{}_{%s}^{%s}{%s}" % (kids("sub"), kids("sup"), kids("e"))
    if tag == "rad":
        deg = kids("deg")
        return (r"\sqrt[%s]{%s}" % (deg, kids("e"))) if deg else (r"\sqrt{%s}" % kids("e"))
    if tag == "d":
        pr = el.find(M + "dPr")
        beg = _attr(pr.find(M + "begChr") if pr is not None else None, "val", "(")
        end = _attr(pr.find(M + "endChr") if pr is not None else None, "val", ")")
        sep = _attr(pr.find(M + "sepChr") if pr is not None else None, "val", ",")
        return beg + sep.join(omml(c) for c in el.findall(M + "e")) + end
    if tag == "nary":
        op = NARY.get(_chr(el, "nary", "∫"), _chr(el, "nary", "∫"))
        sub, sup = kids("sub"), kids("sup")
        return op + (("_{%s}" % sub) if sub else "") + (("^{%s}" % sup) if sup else "") + "{%s}" % kids("e")
    if tag == "acc":
        return "%s{%s}" % (ACCENTS.get(_chr(el, "acc", "̂"), r"\hat"), kids("e"))
    if tag == "bar":
        return r"\overline{%s}" % kids("e")
    if tag == "limLow":
        return "{%s}_{%s}" % (kids("e"), kids("lim"))
    if tag == "limUpp":
        return "{%s}^{%s}" % (kids("e"), kids("lim"))
    if tag == "func":
        return kids("fName") + " " + kids("e")
    if tag == "eqArr":
        return r" \\ ".join(omml(c) for c in el.findall(M + "e"))
    if tag.endswith("Pr"):
        return ""
    return "".join(omml(c) for c in el)


def _run_text(r):
    out = []
    for c in r:
        if c.tag == W + "t":
            out.append(c.text or "")
        elif c.tag == W + "tab":
            out.append(" ")
        elif c.tag in (W + "br", W + "cr"):
            out.append("\n")
        elif c.tag == W + "sym":
            out.append(chr(int(c.get(W + "char", "20"), 16)) if c.get(W + "char") else "")
    text = "".join(out)
    rpr = r.find(W + "rPr")
    va = rpr.find(W + "vertAlign") if rpr is not None else None
    if va is not None and text.strip():
        if va.get(W + "val") == "superscript":
            return "$^{%s}$" % text.strip()
        if va.get(W + "val") == "subscript":
            return "$_{%s}$" % text.strip()
    return text


class _Numbering:
    """Word's automatic list numbers ("1.", "(a)") turned into text, so numbered questions keep their numbers."""
    FORMATS = {
        "decimal": str, "lowerLetter": lambda n: "abcdefghijklmnopqrstuvwxyz"[(n - 1) % 26],
        "upperLetter": lambda n: "ABCDEFGHIJKLMNOPQRSTUVWXYZ"[(n - 1) % 26],
        "lowerRoman": lambda n: ["i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x"][(n - 1) % 10],
        "upperRoman": lambda n: ["I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X"][(n - 1) % 10],
    }

    def __init__(self, xml):
        self.levels, self.nums, self.counters = {}, {}, {}
        if not xml:
            return
        root = ET.fromstring(xml)
        for an in root.findall(W + "abstractNum"):
            aid = an.get(W + "abstractNumId")
            for lvl in an.findall(W + "lvl"):
                fmt = lvl.find(W + "numFmt")
                txt = lvl.find(W + "lvlText")
                start = lvl.find(W + "start")
                self.levels[(aid, lvl.get(W + "ilvl"))] = (
                    fmt.get(W + "val") if fmt is not None else "decimal",
                    txt.get(W + "val") if txt is not None else "%1.",
                    int(start.get(W + "val")) if start is not None else 1)
        for num in root.findall(W + "num"):
            ab = num.find(W + "abstractNumId")
            if ab is not None:
                self.nums[num.get(W + "numId")] = ab.get(W + "val")

    def label(self, num_id, ilvl):
        aid = self.nums.get(num_id)
        if aid is None or (aid, ilvl) not in self.levels:
            return ""
        counters = self.counters.setdefault(num_id, {})
        level = int(ilvl)
        fmt, text, start = self.levels[(aid, ilvl)]
        counters[level] = counters.get(level, start - 1) + 1
        for deeper in [k for k in counters if k > level]:
            del counters[deeper]
        if fmt in ("bullet", "none"):
            return ""

        def sub(m):
            k = int(m.group(1)) - 1
            f = self.levels.get((aid, str(k)), ("decimal", "", 1))[0]
            return self.FORMATS.get(f, str)(counters.get(k, 1))
        return re.sub(r"%(\d)", sub, text) + " "


DOCX_MAX_UNPACKED = 200 * 1024 * 1024


def read_docx(data):
    """{"lines": [...]} from a .docx: paragraphs (with list numbers and equations as LaTeX), table cells, pictures."""
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        # checked before anything is unpacked: a small crafted file can claim to unpack to gigabytes. Python's zip
        # reader stops at each part's stated size, so a part that lies about its size cannot get past this either.
        if sum(i.file_size for i in z.infolist()) > DOCX_MAX_UNPACKED:
            raise DocxError("This Word file is too large once unpacked.")
        doc = z.read("word/document.xml")
    except (zipfile.BadZipFile, KeyError):
        raise DocxError("This is not a Word .docx file. Save it as .docx (Word 2007 or later) and upload it again.")
    rels = {}
    try:
        for rel in ET.fromstring(z.read("word/_rels/document.xml.rels")):
            rels[rel.get("Id")] = rel.get("Target", "")
    except KeyError:
        pass
    try:
        numbering = _Numbering(z.read("word/numbering.xml"))
    except KeyError:
        numbering = _Numbering(None)
    skipped = {"images": 0}
    pictures = []  # every picture in reading order; the text holds [[img:<index>:<width %>]] where it stood
    kinds = []  # "equation" (MathType or Word 2003 equation objects, kept as pictures) or "picture" (a real figure)
    vectors = {}  # index -> EMF/WMF bytes, converted together at the end

    def image(rid):
        target = rels.get(rid, "")
        if not target or target.startswith("http"):
            return None
        path = "word/" + target.lstrip("/") if not target.startswith("word/") else target
        path = path.replace("word/../", "")
        try:
            blob = z.read(path)
        except KeyError:
            return None
        if _is_vector(blob):
            return ("vector", blob)
        if not (blob[:3] == b"\xff\xd8\xff" or blob[:4] == b"\x89PNG" or blob[:4] == b"GIF8" or blob[8:12] == b"WEBP"):
            skipped["images"] += 1
            return None
        return blob

    def place(img, width_pct, kind="picture"):
        """Keep a picture where it stands in the text, as a marker the import turns into a figure."""
        idx = len(pictures)
        kinds.append(kind)
        if isinstance(img, tuple):
            vectors[idx] = img[1]
            img = None
        pictures.append(img)
        return f" [[img:{idx}:{max(15, min(100, int(round(width_pct))))}]] "

    def emu_width(el):
        ext = next(el.iter(WP + "extent"), None)
        try:
            return int(ext.get("cx")) * 100 / TEXT_WIDTH_EMU if ext is not None else 50
        except (TypeError, ValueError):
            return 50

    def vml_width(el):
        shape = next((x for x in el.iter() if x.tag in (V + "shape", V + "rect")), None)
        m = re.search(r"width:\s*([\d.]+)pt", shape.get("style", "")) if shape is not None else None
        return float(m.group(1)) * 100 / 468 if m else 50

    lines = []

    def walk(container):
        for el in container:
            if el.tag == W + "p":
                text, images = _paragraph_text(el)
                for i, t in enumerate(text.split("\n")):
                    lines.append({"text": t, "images": images if i == 0 else [], "page": 0})
            elif el.tag == W + "tbl":
                for row in el.findall(W + "tr"):
                    for cell in row.findall(W + "tc"):
                        walk(cell)
            elif el.tag == W + "sdt":
                content = el.find(W + "sdtContent")
                if content is not None:
                    walk(content)

    def _paragraph_text(p):
        # equations: replace each m:oMath subtree by its LaTeX, so its runs are not read as plain text
        parts, images = [], []
        ppr = p.find(W + "pPr")
        num = ppr.find(W + "numPr") if ppr is not None else None
        if num is not None:
            nid, lvl = num.find(W + "numId"), num.find(W + "ilvl")
            parts.append(numbering.label(nid.get(W + "val") if nid is not None else "",
                                         lvl.get(W + "val") if lvl is not None else "0"))

        def visit(el):
            if el.tag in (M + "oMath", M + "oMathPara"):
                parts.append(" $" + omml(el).strip() + "$ ")
                return
            if el.tag == W + "r":
                parts.append(_run_text(el))
                for blip in el.iter(A + "blip"):
                    img = image(blip.get(R + "embed"))
                    if img:
                        parts.append(place(img, emu_width(el)))
                ole = next(el.iter(O + "OLEObject"), None)
                prog = (ole.get("ProgID") or "") if ole is not None else ""
                kind = "equation" if re.match(r"(Equation|MathType|DSMT)", prog, re.I) else "picture"
                for vimg in el.iter(V + "imagedata"):  # older pictures, and ChemDraw / equation objects (EMF/WMF)
                    img = image(vimg.get(R + "id"))
                    if img:
                        parts.append(place(img, vml_width(el), kind))
                return
            for c in el:
                visit(c)
        for c in p:
            if c.tag != W + "pPr":
                visit(c)
        return re.sub(r"\$\s*\$", "", "".join(parts)), images

    body = ET.fromstring(doc).find(W + "body")
    if body is None:
        raise DocxError("This Word file has no text.")
    walk(body)
    for ln in lines:
        ln["text"] = fix_symbols(ln["text"])
    converted = vector_to_png(vectors)
    for i in vectors:
        pictures[i] = converted.get(i)
    missing = {i for i, p in enumerate(pictures) if p is None}
    if missing:  # a drawing that could not be converted: drop its marker and count it
        skipped["images"] += len(missing)
        for ln in lines:
            ln["text"] = IMG_MARK.sub(lambda m: "" if int(m.group(1)) in missing else m.group(0), ln["text"])
    return {"lines": lines, "skipped_images": skipped["images"], "pictures": pictures, "kinds": kinds,
            "converted_drawings": len(converted)}


def docx_to_pdf(data):
    """The Word file as a PDF (LibreOffice), so Gemini can read its pages, equations included. None if it fails."""
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "upload.docx")
        with open(src, "wb") as fh:
            fh.write(data)
        try:
            subprocess.run([soffice, "--headless", "--norestore", f"-env:UserInstallation=file://{tmp}/profile",
                            "--convert-to", "pdf", "--outdir", tmp, src],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=240, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return None
        out = os.path.join(tmp, "upload.pdf")
        if not os.path.isfile(out):
            return None
        with open(out, "rb") as fh:
            return fh.read()
