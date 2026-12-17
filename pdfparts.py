"""Reading a past-year paper PDF: page texts, splitting it into subjects, cutting pages out, and the diagrams under
each question number. Used by library_import.py when the owner uploads a paper to the PYQ library. Needs
poppler-utils (pdfinfo, pdftotext, pdftohtml) and pypdf."""
import html
import io
import os
import re
import subprocess
import tempfile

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



def cut(path, first, last):
    from pypdf import PdfReader, PdfWriter
    reader, writer = PdfReader(path), PdfWriter()
    for i in range(first - 1, last):
        writer.add_page(reader.pages[i])
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


MARKER = re.compile(r"^\s*(?:Q\.?\s*(\d{1,3})\b|Question Number\s*:\s*(\d{1,3}))")
# lines of a printed paper that are not the question's own words (NTA's ids and option labels)
NOT_QUESTION_WORDS = re.compile(r"\b(?:question\s*(?:id|type|number)|options?|status|chosen|given\s+answer|"
                                r"marks?|section|single\s+correct|numerical)\b", re.I)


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
