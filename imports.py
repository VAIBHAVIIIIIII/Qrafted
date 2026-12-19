"""Reading uploaded PDFs, Word files and photos into a review list.

Flow: new_batch -> add_pdf / add_docx / add_image (files are kept in data/uploads/<batch>/) -> the questions are
staged -> the teacher reviews -> save_items puts the approved questions in the bank. Nothing reaches the bank
without that review.

Two ways of reading (import_batches.reader):
- 'text': typed sources (a PDF with a text layer, a .docx) are read with code (parsers.py): questions, options,
  printed answers and solutions, and an answer key or solutions section matched by question number. Gemini is used
  only for topics the keywords cannot settle, in text-only batches.
- 'ai': scans and photos, and (when a Gemini key is set) typed PDFs and Word files too, because Gemini reads
  equations as LaTeX where code sees only pictures (MathType). Gemini reads each page group once (extract_chunk),
  keeping any printed answer and solution and any answer key it sees; keys are matched to questions by number across
  the whole upload. A Word file is turned into a PDF for this (LibreOffice); its real diagrams (not its equation
  objects) are found with code and attached to the questions by number.
Gemini never writes a solution here.

A PDF is cut into chunks of a few pages so each Gemini call stays small, quick and inside the free-tier limits.
Each photo is one chunk. PDF splitting needs the pypdf package (pip install pypdf).
"""
import glob
import hashlib
import io
import json
import os
import re
import shutil
import time

import ai
import db
import tenancy
import engine
import parsers
import syllabus
import figures

PAGES_PER_CHUNK = 3
MAX_PDF_PAGES = 400
MAX_FILES = 80
MAX_PDF_BYTES = 40 * 1024 * 1024
MAX_DOCX_BYTES = 40 * 1024 * 1024
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MAX_IMAGE_BYTES = 12 * 1024 * 1024
PURGE_DAYS = 30


def upload_root():
    inst = tenancy.current_dir()  # the running request's institute folder
    if inst:
        return os.path.join(inst, "uploads")
    return os.environ.get("QRAFTED_UPLOADS") or os.path.join(os.path.dirname(os.path.abspath(db.DB_PATH)), "uploads")


def _dir(batch_id):
    return os.path.join(upload_root(), str(int(batch_id)))


def _image_type(data):
    if data[:3] == b"\xff\xd8\xff":
        return "jpg", "image/jpeg"
    if data[:4] == b"\x89PNG":
        return "png", "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    return None, None


def get_batch(conn, batch_id):
    row = conn.execute("SELECT * FROM import_batches WHERE id = ?", (batch_id,)).fetchone()
    if not row:
        raise engine.EngineError("Upload not found.")
    return row


def _set_option(conn, batch_id, key, value):
    row = conn.execute("SELECT options FROM import_batches WHERE id = ?", (batch_id,)).fetchone()
    try:
        opts = json.loads(row["options"] or "{}") if row else {}
    except ValueError:
        opts = {}
    opts = opts if isinstance(opts, dict) else {}
    opts[key] = value
    conn.execute("UPDATE import_batches SET options = ? WHERE id = ?", (json.dumps(opts), batch_id))


def chunk_layout(batch, chunk):
    """(own pages, lookahead) of one stored chunk: how many of its pages are its own, and whether one more page follows
    only to finish a question that runs over (uploads split before Dec 19 2026 have none). Photos: (0, False)."""
    if batch["kind"] == "photos" or not batch["pages"]:
        return 0, False
    own = max(1, min(PAGES_PER_CHUNK, batch["pages"] - chunk * PAGES_PER_CHUNK))
    look = bool(batch_options(batch).get("overlap")) and chunk * PAGES_PER_CHUNK + own < batch["pages"]
    return own, look


def batch_options(batch):
    """{"topic_id": n} when every question is from one chosen topic; {"route": [workspace ids]} for all subjects."""
    try:
        v = json.loads(batch["options"] or "{}") if "options" in batch.keys() else {}
    except ValueError:
        v = {}
    return v if isinstance(v, dict) else {}


def new_batch(conn, ws_id, kind, name, source="new", source_ref="", use_ai=None, topic_id=None, route=None,
              material="", level=0):
    """use_ai: read a PDF or Word file with Gemini (True), with code (False), or Gemini when a key is set (None).
    topic_id: every question is from this topic, so only the difficulty is judged. route: the banks of all the
    exam's subjects; each question is sent to its subject's bank (ws_id is one of them and holds the upload).
    material: the book or module it comes from (Narayana, MTG...); level: its exercise level 1-4 when the whole file
    is one level (Gemini reads a level printed on the page otherwise)."""
    if use_ai is None:
        use_ai = ai.enabled()
    ws = engine.workspace_row(conn, ws_id)
    options = {}
    if topic_id not in (None, "", 0, "0", "any"):
        row = conn.execute("SELECT id FROM topics WHERE id = ? AND subject_id = ? AND active = 1", (int(topic_id), ws["subject_id"])).fetchone()
        if not row:
            raise engine.EngineError("That topic is not in this bank's subject.")
        options["topic_id"] = row["id"]
    elif route:
        ids = sorted({int(w) for w in route} | {int(ws_id)})
        for w in ids:
            engine.workspace_row(conn, w)
        options["route"] = ids
    if engine.clean_material(conn, material):
        options["material"] = engine.clean_material(conn, material)
    if engine.clean_level(level):
        options["level"] = engine.clean_level(level)
    if kind not in ("pdf", "photos", "docx"):
        raise engine.EngineError("Choose a PDF, a Word file or photos.")
    name = (name or "").strip()[:120] or {"photos": "photos", "docx": "upload.docx"}.get(kind, "upload.pdf")
    reader = "ai" if kind == "photos" or (kind in ("pdf", "docx") and use_ai) else ("text" if kind == "docx" else "auto")
    cur = conn.execute(
        "INSERT INTO import_batches (workspace_id, kind, name, source, source_ref, reader, options) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (ws_id, kind, name, "pyq" if source == "pyq" else "new", (source_ref or "").strip()[:200], reader, json.dumps(options)))
    shutil.rmtree(_dir(cur.lastrowid), ignore_errors=True)  # leftovers of a database that was reset
    return cur.lastrowid


def add_pdf(conn, batch_id, data):
    batch = get_batch(conn, batch_id)
    if batch["kind"] != "pdf" or batch["chunks"]:
        raise engine.EngineError("This upload already has its pages.")
    if not data.startswith(b"%PDF"):
        raise engine.EngineError("That file is not a PDF.")
    try:
        from pypdf import PdfReader, PdfWriter
    except ImportError:
        raise engine.EngineError("Reading PDFs needs the pypdf package. On the server run: pip install pypdf")
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise engine.EngineError("This PDF is password protected. Remove the password and upload it again.")
        pages = len(reader.pages)
    except engine.EngineError:
        raise
    except Exception:
        raise engine.EngineError("This PDF could not be opened. It may be damaged.")
    if pages == 0:
        raise engine.EngineError("This PDF has no pages.")
    if pages > MAX_PDF_PAGES:
        raise engine.EngineError(f"This PDF has {pages} pages. Split it into parts of at most {MAX_PDF_PAGES} pages.")
    chunks = _split_pdf(batch_id, reader, pages, PdfWriter, conn)
    conn.execute("UPDATE import_batches SET pages = ?, chunks = ? WHERE id = ?", (pages, chunks, batch_id))
    if batch["reader"] != "auto":
        conn.execute("UPDATE import_batches SET reader = 'ai' WHERE id = ?", (batch_id,))
        return {"pages": pages, "chunks": chunks, "reader": "ai"}
    # A typed PDF is read with code. A scan (little or garbled text), or a typed layout the code cannot follow
    # (too few questions found), goes to Gemini.
    note = ""
    try:
        text = parsers.read_pdf_text(data)
    except Exception:
        text = {"typed": False}
    if text["typed"]:
        parsed = parsers.parse(text["lines"], " ")
        if len(parsed["questions"]) >= max(1, pages // 3):
            found = _stage_parsed(conn, batch_id, parsed, lambda page: min(chunks - 1, max(0, (page - 1) // PAGES_PER_CHUNK)))
            return {"pages": pages, "chunks": chunks, "reader": "text", "found": found, "report": parsed["report"]}
        note = "The PDF has a text layer, but its layout could not be read with code, so AI reads the pages."
    else:
        note = "The PDF is scanned (no usable text layer), so AI reads the pages."
    conn.execute("UPDATE import_batches SET reader = 'ai', report = ? WHERE id = ?", (json.dumps({"note": note}), batch_id))
    return {"pages": pages, "chunks": chunks, "reader": "ai", "note": note}


def _split_pdf(batch_id, reader, pages, writer_cls, conn=None):
    """Cut the PDF into chunks of PAGES_PER_CHUNK pages in the upload folder. Returns how many.
    Each chunk also carries the next page (the lookahead page), so a question whose options or diagram run over the
    page break at the end of the chunk is read whole; the next chunk skips that piece at its top."""
    folder = _dir(batch_id)
    os.makedirs(folder, exist_ok=True)
    chunks = 0
    if conn is not None:
        _set_option(conn, batch_id, "overlap", 1)
    for start in range(0, pages, PAGES_PER_CHUNK):
        writer = writer_cls()
        for i in range(start, min(pages, start + PAGES_PER_CHUNK + (1 if conn is not None else 0))):
            writer.add_page(reader.pages[i])
        with open(os.path.join(folder, f"chunk_{chunks}.pdf"), "wb") as fh:
            writer.write(fh)
        chunks += 1
    return chunks


def _docx_diagrams(conn, ws_id, doc, report):
    """{question number: [[figure id, width], ...]}: the real diagrams of each question of a Word file (equation
    objects left out), filed as figures, for the questions Gemini reads to carry."""
    parsed = parsers.parse(doc["lines"], "\n")
    kinds = doc.get("kinds") or []
    out = {}
    for q in parsed["questions"]:
        found = []
        for value in [q.get("text")] + list(q.get("options") or []) + [q.get("solution") or ""]:
            for m in parsers.IMG_MARK.finditer(value or ""):
                idx, width = int(m.group(1)), int(m.group(2))
                if idx < len(kinds) and kinds[idx] == "picture" and doc["pictures"][idx]:
                    try:
                        found.append([figures.store_figure(conn, ws_id, doc["pictures"][idx]), width])
                    except engine.EngineError:
                        report["skipped_images"] = report.get("skipped_images", 0) + 1
        if found and q.get("number"):
            out.setdefault(str(q["number"]), []).append(found)
    return out


def add_docx(conn, batch_id, data):
    """A Word file is read with code: text, list numbers, equations (as LaTeX), pictures and tables."""
    batch = get_batch(conn, batch_id)
    if batch["kind"] != "docx" or batch["chunks"]:
        raise engine.EngineError("This upload already has its file.")
    if len(data) > MAX_DOCX_BYTES:
        raise engine.EngineError("The Word file must be at most %d MB." % (MAX_DOCX_BYTES // 1048576))
    try:
        doc = parsers.read_docx(data)
    except parsers.DocxError as exc:
        raise engine.EngineError(str(exc))
    except Exception:
        raise engine.EngineError("This Word file could not be read. Open it in Word, save it again as .docx and retry.")
    folder = _dir(batch_id)
    os.makedirs(folder, exist_ok=True)
    if batch["reader"] == "ai":  # Gemini reads the pages (equations as LaTeX); code attaches the diagrams
        pdf = parsers.docx_to_pdf(data)
        if pdf:
            from pypdf import PdfReader, PdfWriter
            reader = PdfReader(io.BytesIO(pdf))
            pages = len(reader.pages)
            if pages > MAX_PDF_PAGES:
                raise engine.EngineError(f"This Word file has {pages} pages. Split it into parts of at most {MAX_PDF_PAGES} pages.")
            chunks = _split_pdf(batch_id, reader, pages, PdfWriter, conn)
            with open(os.path.join(folder, "original.docx"), "wb") as fh:
                fh.write(data)
            report = {"note": "Equations come out as maths you can edit. Diagrams are attached to their questions; check them.", "skipped_images": doc["skipped_images"]}
            report["diagrams"] = _docx_diagrams(conn, batch["workspace_id"], doc, report)
            conn.execute("UPDATE import_batches SET pages = ?, chunks = ?, report = ? WHERE id = ?",
                         (pages, chunks, json.dumps(report), batch_id))
            return {"pages": pages, "chunks": chunks, "reader": "ai", "note": report["note"]}
        conn.execute("UPDATE import_batches SET reader = 'text' WHERE id = ?", (batch_id,))  # no LibreOffice: read with code
    with open(os.path.join(folder, "chunk_0.docx"), "wb") as fh:
        fh.write(data)
    conn.execute("UPDATE import_batches SET pages = 1, chunks = 1, reader = 'text' WHERE id = ?", (batch_id,))
    parsed = parsers.parse(doc["lines"], "\n")
    parsed["report"]["skipped_images"] = doc["skipped_images"]
    parsed["report"]["converted_drawings"] = doc.get("converted_drawings", 0)
    found = _stage_parsed(conn, batch_id, parsed, lambda page: 0, pictures=doc.get("pictures"))
    if not found:
        raise engine.EngineError("No numbered questions were found in this Word file. Number the questions 1, 2, 3 ... "
                                 "(typed or with Word's numbering) and label the options (A) to (D).")
    return {"pages": 1, "chunks": 1, "reader": "text", "found": found, "report": parsed["report"]}


def _store_images(conn, ws_id, images, report):
    """The first picture becomes a figure of the workspace; returns its id (None if there is none or it fails)."""
    for img in images:
        try:
            return figures.store_figure(conn, ws_id, img)
        except engine.EngineError:
            report["skipped_images"] = report.get("skipped_images", 0) + 1
    return None


def _inline_pictures(conn, ws_id, value, pictures, stored, report):
    """Turn the Word file's picture markers ([[img:index:width]]) into figures placed in the text ([[fig:id|width]]),
    so a diagram between two lines of a question stays there. `stored` remembers pictures already filed."""
    if isinstance(value, list):
        return [_inline_pictures(conn, ws_id, v, pictures, stored, report) for v in value]
    if not isinstance(value, str) or "[[img:" not in value:
        return value

    def sub(m):
        idx, width = int(m.group(1)), int(m.group(2))
        if idx not in stored:
            stored[idx] = None
            if pictures and idx < len(pictures) and pictures[idx]:
                try:
                    stored[idx] = figures.store_figure(conn, ws_id, pictures[idx])
                except engine.EngineError:
                    report["skipped_images"] = report.get("skipped_images", 0) + 1
        return f"[[fig:{stored[idx]}|{width}]]" if stored[idx] else ""
    return re.sub(r"\s*" + parsers.IMG_MARK.pattern + r"\s*", lambda m: "\n" + sub(m) + "\n", value).strip()


def _stage_parsed(conn, batch_id, parsed, chunk_of_page, pictures=None):
    """Stage questions read with code (no AI), then match topics. Returns how many were staged."""
    batch = get_batch(conn, batch_id)
    ws = engine.workspace_row(conn, batch["workspace_id"])
    report = parsed["report"]
    opts = batch_options(batch)
    chunks = set()
    for q in parsed["questions"]:
        if not q["text"]:
            continue
        chunk = chunk_of_page(q.get("page") or 1)
        chunks.add(chunk)
        qtype = q["qtype"]
        stored = {}
        for field in ("text", "options", "solution", "passage", "left", "right"):  # Word pictures, kept in place
            q[field] = _inline_pictures(conn, ws["id"], q.get(field), pictures, stored, report)
        figure_id = _store_images(conn, ws["id"], q["images"], report)
        solution_figure_id = _store_images(conn, ws["id"], q["solution_images"], report)
        extra = len(q["images"]) > 1
        item = {
            "text": q["text"], "qtype": qtype,
            "options": coded_options(q["options"]) if qtype in ("mcq_single", "mcq_multi") else ["", "", "", ""],
            "left": q["left"], "right": q["right"],
            "passage_key": f"{chunk}:{q['passage_key']}" if q["passage_key"] else "", "passage": q["passage"],
            "answer": _clean_answer(q["answer"], qtype, len(q["left"]), len(q["right"])),
            "answer_from": q["answer_from"], "solution": q["solution"], "solution_from": q["solution_from"],
            "solution_figure_id": solution_figure_id, "number": q["number"],
            "source_page": max(1, (q.get("page") or 1) - chunk * PAGES_PER_CHUNK),
            "topic_id": None, "difficulty": 2, "difficulty_ai": False,
            "has_figure": q["has_figure"] or extra or (bool(q["images"]) and not figure_id),
            "figure_note": q["figure_note"] or ("More than one picture: only the first is attached" if extra else ""),
            "figure_id": figure_id,
            "material": opts.get("material", ""), "level": q.get("level") or opts.get("level", 0),
        }
        if not item["answer"]:
            item["answer_from"] = ""
        conn.execute("INSERT INTO staged_questions (batch_id, chunk, data) VALUES (?, ?, ?)", (batch_id, chunk, json.dumps(item)))
    for chunk in sorted(chunks):
        _tag_staged(conn, ws, batch_id, chunk)
    _skip_staged_duplicates(conn, batch)
    conn.execute("UPDATE import_batches SET reader = 'text', done_chunks = ?, report = ? WHERE id = ?",
                 (json.dumps(list(range(batch["chunks"] or 1))), json.dumps(report), batch_id))
    return sum(1 for q in parsed["questions"] if q["text"])


def add_image(conn, batch_id, data):
    batch = get_batch(conn, batch_id)
    if batch["kind"] != "photos":
        raise engine.EngineError("This upload takes a PDF, not photos.")
    if batch["chunks"] >= MAX_FILES:
        raise engine.EngineError(f"At most {MAX_FILES} photos per upload.")
    ext, _ = _image_type(data)
    if not ext:
        raise engine.EngineError("Photos must be JPEG, PNG or WebP.")
    folder = _dir(batch_id)
    os.makedirs(folder, exist_ok=True)
    index = batch["chunks"]
    with open(os.path.join(folder, f"chunk_{index}.{ext}"), "wb") as fh:
        fh.write(data)
    conn.execute("UPDATE import_batches SET pages = ?, chunks = ? WHERE id = ?", (index + 1, index + 1, batch_id))
    return {"chunks": index + 1}


def chunk_path(batch_id, index):
    """(path, mime) of one stored chunk, or (None, None)."""
    for path in glob.glob(os.path.join(_dir(batch_id), f"chunk_{int(index)}.*")):
        ext = path.rsplit(".", 1)[-1]
        return path, {"pdf": "application/pdf", "jpg": "image/jpeg", "png": "image/png", "webp": "image/webp",
                      "docx": DOCX_MIME}.get(ext)
    return None, None


def _label(batch, chunk):
    if batch["kind"] == "docx" and batch["reader"] != "ai":
        return "Word file"
    if batch["kind"] == "photos":
        return f"photo {chunk + 1}"
    first = chunk * PAGES_PER_CHUNK + 1
    last = min(batch["pages"], first + PAGES_PER_CHUNK - 1)
    return f"page {first}" if first == last else f"pages {first} to {last}"


def _clean_answer(answer, qtype, n_left=0, n_right=0):
    answer = (answer or "").strip()
    if qtype == "matrix":
        try:
            return engine.parse_matrix_answer(answer, n_left, n_right) if answer else ""
        except engine.EngineError:
            return ""
    if qtype == "numerical":
        try:
            return engine.numeric_answer(answer)
        except ValueError:
            return ""
    if qtype == "integer":
        m = re.fullmatch(r"\s*([+-]?\d+)(?:\.0+)?\s*", answer)
        return str(int(m.group(1))) if m else ""
    letters = sorted({c for c in answer.upper() if c in "ABCD"})
    if qtype == "mcq_single" and len(letters) != 1:
        return ""
    return ",".join(letters)


def _render_pdf_page(data, page, dpi=170, max_side=None):
    """One PDF page drawn as a picture with pdftoppm (poppler-utils), so typed pages with drawn diagrams can be cut
    too. None when pdftoppm is missing or fails."""
    import shutil as _sh
    import subprocess
    import tempfile
    exe = _sh.which("pdftoppm")
    if not exe:
        return None
    from PIL import Image
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "in.pdf")
        with open(src, "wb") as fh:
            fh.write(data)
        try:
            scale = ["-scale-to", str(max_side)] if max_side else []
            subprocess.run([exe, "-f", str(page), "-l", str(page), "-r", str(dpi), *scale, "-png", "-singlefile", src,
                            os.path.join(tmp, "out")], check=True, timeout=60, capture_output=True)
            with Image.open(os.path.join(tmp, "out.png")) as im:
                return im.convert("RGB")
        except Exception:
            return None


def _page_image(mime, data, page):
    """The page as a picture: the photo itself, or one page of a PDF drawn as a picture (or, without pdftoppm, the
    scan inside it). None when there is none."""
    try:
        from PIL import Image, ImageOps
    except ImportError:
        return None
    try:
        if (mime or "").startswith("image/"):
            return ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
        if mime == "application/pdf":
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(data))
            number = max(1, min(len(reader.pages), int(page or 1)))
            drawn = _render_pdf_page(data, number)
            if drawn is not None:
                return drawn
            pg = reader.pages[number - 1]
            pics = sorted(pg.images, key=lambda im: im.image.width * im.image.height, reverse=True)
            if not pics:
                return None
            img = pics[0].image
            box = pg.mediabox
            page_ratio = float(box.height) / float(box.width or 1)
            if abs(img.height / max(1, img.width) - page_ratio) > 0.2 * page_ratio:  # not a scan of the whole page
                return None
            return img.convert("RGB")
    except Exception:  # a page that can't be opened as a picture: the question just keeps "needs a figure"
        return None
    return None


def _trim(img, pad=6):
    """Cut the blank margin around a picture (keeping a few pixels), so a diagram sits tight in its box."""
    from PIL import ImageOps
    gray = ImageOps.invert(img.convert("L")).point(lambda v: 255 if v > 40 else 0)
    box = gray.getbbox()
    if not box:
        return img
    w, h = img.size
    return img.crop((max(0, box[0] - pad), max(0, box[1] - pad), min(w, box[2] + pad), min(h, box[3] + pad)))


def _cut_box(img, box, pad=8):
    """The part of img inside box ([ymin, xmin, ymax, xmax] on 0-1000), trimmed; None when too small."""
    if not box or img is None:
        return None
    y0, x0, y1, x1 = box
    w, h = img.size
    area = (max(0, int(x0 / 1000 * w) - pad), max(0, int(y0 / 1000 * h) - pad),
            min(w, int(x1 / 1000 * w) + pad), min(h, int(y1 / 1000 * h) + pad))
    if area[2] - area[0] < 40 or area[3] - area[1] < 30:
        return None
    out = _trim(img.crop(area))
    return out if out.size[0] >= 30 and out.size[1] >= 20 else None


def _png(img):
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def auto_crop():
    """AI cropping while reading: on unless QRAFTED_AUTO_CROP=0.

    The first try (Dec 17) took each diagram's box from the same call that read three PDF pages and copied every
    question, judged on the PDF rather than on a picture of the page, with a guess of which page it was on. Those boxes
    were often off. Now each page that has diagrams is drawn as a picture (the same picture the review's crop screen
    shows) and Gemini is asked only for the boxes on it. Each crop gets a confidence, shaky ones are flagged for the
    reviewer, and anything not found waits for a hand crop as before."""
    return os.environ.get("QRAFTED_AUTO_CROP", "1") != "0"


def _page_raster(mime, data, page):
    """The page as the crop screen shows it (pdftoppm at 2000 px for a PDF, the photo turned upright), or None."""
    try:
        from PIL import Image, ImageOps
    except ImportError:
        return None
    try:
        if mime == "application/pdf":
            return _render_pdf_page(data, page, max_side=2000)
        if (mime or "").startswith("image/"):
            with Image.open(io.BytesIO(data)) as original:
                original.thumbnail((2000, 2000))
                oriented = ImageOps.exif_transpose(original).convert("RGBA")
                image = Image.new("RGB", oriented.size, "white")
                image.paste(oriented, mask=oriented.getchannel("A"))
                return image
    except Exception:
        return None
    return None


CHECK_BELOW = 0.6  # a crop scoring under this is flagged for the reviewer to check first


def _crop_quality(box, image, crop, question_box, confidence):
    """(score 0-1, reasons) for one AI crop: Gemini's own confidence, less a share for each warning sign."""
    y0, x0, y1, x1 = box
    flags = []
    if min(y0, x0) <= 6 or max(y1, x1) >= 994:
        flags.append("touches the page edge")
    area = (y1 - y0) * (x1 - x0) / 1e6
    if area < 0.004 or crop.size[0] < 50 or crop.size[1] < 40:
        flags.append("very small")
    if area > 0.45:
        flags.append("very large")
    if isinstance(question_box, list) and len(question_box) == 4:
        qy0, qx0, qy1, qx1 = question_box
        q_area = max(1.0, (qy1 - qy0) * (qx1 - qx0))
        inter = max(0, min(y1, qy1) - max(y0, qy0)) * max(0, min(x1, qx1) - max(x0, qx0))
        if inter > 0.85 * q_area:
            flags.append("may include the question text")
        elif inter < 0.5 * (y1 - y0) * (x1 - x0):
            flags.append("outside the question")
    gray = crop.convert("L")
    ink = sum(gray.histogram()[:160]) / max(1, crop.size[0] * crop.size[1])
    if ink < 0.01:
        flags.append("looks empty")
    score = max(0.0, confidence - 0.25 * len(flags))
    return round(score, 2), flags


def _auto_crops(mime, data, own, look, staged):
    """Find and cut the diagrams (question diagrams and picture options) of the questions just read. Adds to each item
    a list of pending crops [(target, png, width)] and the auto_crop summary; writes nothing."""
    pages = {}
    limit = (own + (1 if look else 0)) if own else 1
    for item, row, _ in staged:
        if item.get("passage_key") or not (item.get("needs_crop") or item.get("picture_options")):
            continue
        page = max(1, min(limit, _int(row.get("figure_page"), 1)))
        pages.setdefault(page, []).append((item, row))
    for page, members in pages.items():
        image = _page_raster(mime, data, page)
        if image is None:
            continue
        wanted = [{"number": str(it.get("number") or ""), "start": it.get("text", ""),
                   "what": " and ".join(w for w, on in (("diagram", it.get("has_figure")), ("picture options", it.get("picture_options"))) if on)}
                  for it, _ in members]
        try:
            found = ai.detect_diagrams(_png(image), wanted)
        except ai.AiError:
            continue  # the hand crop stays; reading goes on
        for it, row in members:
            number = ai._number(it.get("number"))
            mine = [d for d in found if number and d["number"] == number]
            if not mine and len(members) == 1:
                mine = found
            best = {}
            for d in mine:
                if d["target"] not in best or d["confidence"] > best[d["target"]]["confidence"]:
                    best[d["target"]] = d
            crops, scores, flags = [], [], []
            for target, d in best.items():
                if target == "Q" and not it.get("has_figure"):
                    continue
                if target != "Q" and not it.get("picture_options"):
                    continue
                crop = _cut_box(image, d["box"], pad=6)
                if crop is None:
                    continue
                score, why = _crop_quality(d["box"], image, crop,
                                           row.get("question_with_options_box") or row.get("question_box"), d["confidence"])
                region = (0, 0, int((d["box"][3] - d["box"][1]) / 1000 * image.size[0]), 0)
                crops.append((target, _png(crop), _fig_width(region, image)))
                scores.append(score)
                flags += why
            if crops:
                it["_crops"] = crops
                it["auto_crop"] = {"confidence": min(scores), "flags": list(dict.fromkeys(flags)),
                                   "check": min(scores) < CHECK_BELOW or bool(flags)}


def _place_crops(conn, ws_id, item):
    """Store the pending AI crops of one item and put them where they belong: the question's diagram (inside the
    text at its [[DIAGRAM]] marker, else after the text) and each picture option."""
    crops = item.pop("_crops", None)
    if not crops:
        return
    fids = []
    for target, png, width in crops:
        try:
            fid = figures.store_figure(conn, ws_id, png)
        except engine.EngineError:
            continue
        fids.append(fid)
        token = f"[[fig:{fid}|{width}]]"
        if target == "Q":
            text = str(item.get("text") or "")
            if DIAGRAM_MARK in text:
                item["text"] = text.replace(DIAGRAM_MARK, token, 1)
            else:
                item.update(figure_id=fid, figure_whole=False, diagram_figure_id=fid)
            item["has_figure"] = False
        else:
            i = "ABCD".index(target)
            options = (list(item.get("options") or []) + [""] * 4)[:4]
            old = str(options[i] or "")
            options[i] = old.replace(DIAGRAM_MARK, token, 1) if DIAGRAM_MARK in old else (
                token if not old.strip() else old.rstrip() + "\n" + token)
            item["options"] = options
    if fids:
        item["auto_crop"] = dict(item.get("auto_crop") or {}, figures=fids)
        item["needs_crop"] = _still_needs_crop(item)
        item["figure_note"] = "Cut out by AI: check it in the preview" + (
            " (" + ", ".join(item["auto_crop"].get("flags") or []) + ")" if item["auto_crop"].get("flags") else "") + "."
    else:
        item.pop("auto_crop", None)


_DRAWING = re.compile(r"\b(?:graph|plot|curve|circuit|diagram|drawing|structure|figure|fig\.?|sketch|image|picture|"
                      r"apparatus|ray|lens|lense|mirror|pulley|block|spring|incline)(?:e?s)?\b", re.I)


def _number_type(qtype, answer, said):
    """integer or numerical for a question with no options. Integer when Gemini read an integer-type section or
    instruction on the page, unless the answer (printed or worked out) is a decimal; numerical otherwise. A whole-number
    answer alone does not make a question integer type: JEE Main's numerical-value questions have whole-number answers
    and papers draw that section from numerical questions."""
    value = str(answer or "").strip()
    if str(said or "").strip().lower() in ("integer", "int", "integer_type"):
        return "numerical" if value and not re.fullmatch(r"[+-]?\d+(?:\.0+)?", value) else "integer"
    return "numerical"


PIPE_ROW = re.compile(r"(?m)^[ \t]*\|.*\|[ \t]*$")
_CODE = r"(?:I{1,3}|IV|V|VI|i{1,3}|iv|v|vi|[1-6]|[A-Fa-fP-Tp-t])"
_GRID = re.compile(r"^\s*\(?(%s)\)?[\s,;]+\(?(%s)\)?[\s,;]+\(?(%s)\)?[\s,;]+\(?(%s)\)?\s*$" % ((_CODE,) * 4))


def _pipe_table(left, right):
    """A two-column pipe table from a matching question's columns (the screens draw it as a table)."""
    rows = ["| Column I | Column II |"]
    for i in range(max(len(left), len(right))):
        a = left[i] if i < len(left) else ""
        b = right[i] if i < len(right) else ""
        rows.append(f"| {'ABCDEF'[i] + '. ' if a else ''}{a} | {'PQRSTU'[i] + '. ' if b else ''}{b} |")
    return "\n".join(rows)


def coded_options(options, text=""):
    """Options printed as a row of codes under headings A B C D ("III II I IV") become "A-III, B-II, C-I, D-IV".
    Only when all four options are such rows; anything else is left as it is."""
    rows = [_GRID.match(str(o or "")) for o in options[:4]]
    if len(rows) < 4 or not all(rows):
        return options
    return [", ".join(f"{h}-{c}" for h, c in zip("ABCD", m.groups())) for m in rows] + list(options[4:])


def _table_not_figure(qtype, left, right, note):
    """True when the "figure" Gemini flagged is only the Column I / Column II table of a matching question, which is
    read as text into its columns. A note that names a real drawing keeps the flag."""
    return qtype == "matrix" and len(left) >= 2 and len(right) >= 2 and not _DRAWING.search(str(note or ""))


_FRAGMENT = re.compile(r"^\s*(?:\(\s*[A-Da-d]\s*\)|[B-D][\).]\s)")


def _is_fragment(row):
    """The tail of a question from the page before (it starts with an option label such as "(C)"): a real question
    never does. It is read whole with the page before it, so this piece is dropped."""
    return bool(_FRAGMENT.match(row.get("text") or ""))


def _norm_topic(name):
    return re.sub(r"[^a-z0-9]+", " ", str(name or "").casefold().replace("&", " and ")).strip()


def _match_topic(topics, name):
    """The (topic id, label, bank) Gemini named: exact, then ignoring case and punctuation, then a close spelling or
    the part after "Subject:"; None when nothing is close."""
    if not isinstance(name, str) or not name.strip():
        return None
    key = name.strip().casefold()
    if key in topics:
        return topics[key]
    normed = {}
    for label, value in topics.items():
        normed.setdefault(_norm_topic(label), value)
        if ":" in label:
            normed.setdefault(_norm_topic(label.split(":", 1)[1]), value)
    n = _norm_topic(name)
    if n in normed:
        return normed[n]
    if ":" in name and _norm_topic(name.split(":", 1)[1]) in normed:
        return normed[_norm_topic(name.split(":", 1)[1])]
    from difflib import get_close_matches
    close = get_close_matches(n, list(normed), n=1, cutoff=0.88)
    return normed[close[0]] if close else None


def _pdf_pages(data, first, count):
    """A PDF of `count` pages of data starting at page `first` (1-based), or None."""
    try:
        from pypdf import PdfReader, PdfWriter
        reader = PdfReader(io.BytesIO(data))
        writer = PdfWriter()
        for i in range(first - 1, min(len(reader.pages), first - 1 + count)):
            writer.add_page(reader.pages[i])
        buf = io.BytesIO()
        writer.write(buf)
        return buf.getvalue()
    except Exception:
        return None


def _read_pages(subject, names, mime, data, own, look):
    """Gemini reads one chunk. When its reply is cut off at the output limit (a dense chunk), each own page is read
    again on its own (with the page after it as lookahead), so no question is lost. Returns (rows, key entries)."""
    kwargs = {"own_pages": own, "lookahead": look} if own else {}
    res = ai.extract_questions(subject, names, mime, data, **kwargs)  # may raise AiError
    if isinstance(res, list):
        return res, []
    rows, keys = res.get("questions") or [], res.get("answer_key") or []
    if not (res.get("truncated") and mime == "application/pdf" and own > 1):
        return rows, keys
    split_rows, split_keys = [], []
    for page in range(1, own + 1):
        more = page < own or look
        part = _pdf_pages(data, page, 2 if more else 1)
        if part is None:
            return rows, keys
        sub = ai.extract_questions(subject, names, mime, part, own_pages=1, lookahead=more)
        for row in sub.get("questions") or []:
            row["figure_page"] = str(int(_int(row.get("figure_page"), 1)) + page - 1)
            for box in ("question_box", "figure_box", "question_with_options_box"):
                row.setdefault(box, [])
            split_rows.append(row)
        split_keys += sub.get("answer_key") or []
    return split_rows, split_keys


def _int(value, default=0):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def extract_chunk(conn, batch_id, index):
    """Have Gemini read one chunk and stage its questions. Safe to call again for a finished chunk, and safe to call for
    several chunks of one upload at once: every AI call (reading, topics) happens before anything is written, so the
    database is never locked while Gemini thinks, and the finished-chunk list is re-read when writing."""
    batch = get_batch(conn, batch_id)
    index = int(index)
    if not 0 <= index < batch["chunks"]:
        raise engine.EngineError("That page group does not exist.")
    done = json.loads(batch["done_chunks"])
    if index in done:
        found = conn.execute("SELECT COUNT(*) FROM staged_questions WHERE batch_id = ? AND chunk = ?",
                             (batch_id, index)).fetchone()[0]
        return {"chunk": index, "chunks": batch["chunks"], "found": found, "repeat": True}
    ws = engine.workspace_row(conn, batch["workspace_id"])
    path, mime = chunk_path(batch_id, index)
    if not path:
        raise engine.EngineError("The stored file for these pages is missing. Upload it again.")
    opts = batch_options(batch)
    fixed = opts.get("topic_id")
    banks = [engine.workspace_row(conn, w) for w in opts.get("route") or []] or [ws]
    many = len(banks) > 1
    topics = {}  # the name Gemini copies (with the subject when there are several) -> (topic id, name, bank)
    for bank in banks:
        for r in syllabus.bank_topics(conn, bank):
            label = f"{bank['subject_name']}: {r['name']}" if many else r["name"]
            topics[label.casefold()] = (r["id"], label, bank["id"])
    subject = ", ".join(b["subject_name"] for b in banks) if many else ws["subject_name"]
    with open(path, "rb") as fh:
        data = fh.read()
    own, look = chunk_layout(batch, index)
    if conn.in_transaction:  # nothing of this request should stay locked while Gemini reads
        conn.commit()
    # one chosen topic: Gemini is not asked to pick one, only to read and judge the difficulty
    rows, key_entries = _read_pages(subject, [] if fixed else [name for _, name, _ in topics.values()], mime, data,
                                    own, look)
    rows = [r for r in rows if not _is_fragment(r)]
    staged = []  # (item, row, cut pictures)
    for row in rows:
        pictures = bool(row.get("option_pictures"))
        has_options = any(row["options"]) or pictures
        left, right = row.get("left") or [], row.get("right") or []
        passage, passage_key = row.get("passage") or "", row.get("passage_key") or ""
        qtype = engine.QTYPE_ALIASES.get(row["qtype"]) or ("matrix" if left and right else
                                                          "mcq_single" if has_options else "numerical")
        if qtype in ("mcq_single", "mcq_multi") and not has_options and not (left and right):
            qtype = "numerical"  # no options on the page: never a choice question (Gemini copied the reply shape)
        worked = row.get("worked_answer") or ""
        if qtype in ("numerical", "integer"):
            qtype = _number_type(qtype, row.get("answer") or worked, row.get("qtype"))
        group = ""
        if passage:  # keys repeat between chunks ("P1"), so they are scoped to the chunk
            group = f"{index}:{passage_key or hashlib.sha1(passage.encode()).hexdigest()[:6]}"
        level = engine.DIFFICULTY_ALIASES.get(row.get("difficulty", ""))
        hint = (row.get("topic") or "").strip()
        named = [m for m in (_match_topic(topics, n) for n in [hint] + list(row.get("topics") or [])) if m]
        named = list(dict.fromkeys(named))
        main = named[0] if named else (None, "", None)
        options = row["options"] if qtype in ("mcq_single", "mcq_multi") else ["", "", "", ""]
        filled = sum(1 for o in options if str(o).strip())
        item = {
            "text": row["text"], "qtype": qtype, "options": options,
            "left": left if qtype == "matrix" else [], "right": right if qtype == "matrix" else [],
            "passage_key": group, "passage": passage,
            "answer": _clean_answer(row.get("answer", ""), qtype, len(left), len(right)), "solution": row.get("solution", ""),
            "answer_from": "source" if row.get("answer") else "", "solution_from": "source" if row.get("solution") else "",
            "number": row.get("number"), "solution_figure_id": None,
            "source_page": row.get("figure_page") or 1,
            "source_question_box": row.get("question_with_options_box") or row.get("question_box") or None,
            "topic_id": fixed or main[0], "ws_id": main[2] if many else None,
            "topic_how": "chosen" if fixed else ("ai" if main[0] else ""), "topic_hint": hint,
            "difficulty": level or 2, "difficulty_ai": bool(level),
            "has_figure": row.get("has_figure", False), "figure_note": row.get("figure_note", ""),
            "figure_id": None, "material": opts.get("material", ""),
            # the level heading the question sits under; 0 means "carried over from the pages before" (_carry_levels)
            "level_printed": engine.clean_level(row.get("level")), "level": engine.clean_level(row.get("level")),
        }
        if not item["answer"] and worked and qtype in ("numerical", "integer") and _clean_answer(worked, qtype):
            # her ask (Dec 19 2026): the answer the reader worked out to tell integer from numerical is kept,
            # marked so review shows it was worked out by AI, not printed
            item.update(answer=_clean_answer(worked, qtype), answer_from="ai")
        if qtype == "matrix" and left and right and sum(1 for o in row["options"] if str(o).strip()) == 4:
            # a matching table with four coded options is a single-choice question: the table stays in the text
            item.update(qtype="mcq_single", options=list(row["options"]), left=[], right=[],
                        text=item["text"].rstrip() + "\n" + _pipe_table(left, right))
            qtype = "mcq_single"
        if qtype in ("mcq_single", "mcq_multi"):
            item["options"] = coded_options(item["options"], item["text"])
        if item["has_figure"] and (_table_not_figure(qtype, left, right, row.get("figure_note")) or
                                   (PIPE_ROW.search(item["text"]) and not _DRAWING.search(str(row.get("figure_note") or "")))):
            item.update(has_figure=False, figure_note="")  # a match-the-columns table is text, read into the columns
        if pictures and qtype in ("mcq_single", "mcq_multi"):
            item.update(picture_options=True, needs_crop=True)  # each picture option is cropped in review
        elif qtype in ("mcq_single", "mcq_multi") and 0 < filled < 4:
            item["options_incomplete"] = filled
        if not fixed:
            item["topics"] = list(dict.fromkeys(t[0] for t in named if t[0] != main[0] and t[2] == main[2]))
        if item["has_figure"] and not group:
            item.update(needs_crop=True, figure_note=(row.get("figure_note") or "").strip())
        staged.append((item, row, None))
    if auto_crop() and ai.enabled():
        _auto_crops(mime, data, own, look, staged)
    units = {}
    for n, (item, _, _) in enumerate(staged):
        units.setdefault(item.get("passage_key") or f"n{n}", []).append(item)
    _tag_units(conn, ws, batch, list(units.values()))

    # Write everything in one short transaction.
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    batch = get_batch(conn, batch_id)
    done = json.loads(batch["done_chunks"])
    if index in done:  # another reader finished this chunk meanwhile
        found = conn.execute("SELECT COUNT(*) FROM staged_questions WHERE batch_id = ? AND chunk = ?",
                             (batch_id, index)).fetchone()[0]
        return {"chunk": index, "chunks": batch["chunks"], "found": found, "repeat": True}
    report = json.loads(batch["report"] or "{}")
    diagrams = report.get("diagrams") or {}  # a Word file read by Gemini: its diagrams, by question number
    for item, row, _ in staged:
        _place_crops(conn, ws["id"], item)
        number = str(row.get("number") or "").strip()
        if diagrams.get(number):  # the diagrams code found under this number in the Word file, in order
            figs = diagrams[number].pop(0)
            item["text"] = (item["text"] + "\n" + "\n".join(f"[[fig:{fid}|{width}]]" for fid, width in figs)).strip()
            item.update(has_figure=False, needs_crop=False,
                        figure_note="Diagram taken from the Word file: check it is in the right place.")
        conn.execute("INSERT INTO staged_questions (batch_id, chunk, data) VALUES (?, ?, ?)",
                     (batch_id, index, json.dumps(item)))
    done.append(index)
    # each entry keeps where it was read (this part, its place on it), so numbering that starts again can be told apart
    entries = json.loads(batch["answer_key"] or "[]") + [dict(e, chunk=index, pos=i, source="pdf")
                                                         for i, e in enumerate(key_entries) if isinstance(e, dict)]
    report["diagrams"] = diagrams
    conn.execute("UPDATE import_batches SET done_chunks = ?, answer_key = ?, report = ? WHERE id = ?",
                 (json.dumps(sorted(set(done))), json.dumps(entries[-2000:]), json.dumps(report), batch_id))
    matched = apply_answer_key(conn, batch_id)
    _carry_levels(conn, batch_id)
    _skip_staged_duplicates(conn, batch)
    return {"chunk": index, "chunks": batch["chunks"], "found": len(staged), "key_matched": matched}


def _carry_levels(conn, batch_id):
    """Give every question read so far the level of the last level heading before it in the file (a combined PDF has
    "Level 1" once, then pages of its questions, then "Level 2" ...). Questions before any heading take the level
    chosen at upload, or none. Runs after each part is read, so parts read out of order still come out right; a level
    the teacher set by hand in review is sent with the save, so it is never overwritten."""
    batch = get_batch(conn, batch_id)
    fallback = batch_options(batch).get("level", 0)
    current = 0
    for r in conn.execute("SELECT id, data FROM staged_questions WHERE batch_id = ? ORDER BY chunk, id", (batch_id,)).fetchall():
        it = json.loads(r["data"])
        if "level_printed" not in it:  # read before Dec 19 2026, or with code: keep what it has
            current = it.get("level") or current
            continue
        if it["level_printed"]:
            current = it["level_printed"]
        level, how = (current, "heading") if current else (fallback, "upload" if fallback else "")
        if it.get("level") != level or it.get("level_how") != how:
            it.update(level=level, level_how=how)
            conn.execute("UPDATE staged_questions SET data = ? WHERE id = ?", (json.dumps(it), r["id"]))


def _norm_section(text):
    """A section heading reduced to what tells it apart: "Level - II" and "LEVEL 2" are the same."""
    t = re.sub(r"[^a-z0-9 ]", " ", str(text or "").lower())
    roman = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8", "ix": "9", "x": "10"}
    return " ".join(roman.get(w, w) for w in t.split())


def _restarts(rows, number):
    """Give each row (in reading order) a section index: a question number not above the one before starts a new
    section, as books number each exercise or level from 1 again. Returns [(index, row)]."""
    out, section, last = [], 0, None
    for row in rows:
        try:
            n = float(number(row))
        except (TypeError, ValueError):
            out.append((section, row))
            continue
        if last is not None and n <= last:
            section += 1
        last = n
        out.append((section, row))
    return out


def apply_answer_key(conn, batch_id):
    """Fill answers and solutions of waiting questions from the answer-key entries read on any page of the upload or
    from an answer-key file added to it. An answer worked out by AI gives way to the key; a printed answer, or one from
    an earlier key, stays.

    Matching, per source (the upload's own pages, then each key file), tries in turn:
    1. the printed section heading and number (the key's "Level 1" with questions under a Level 1 heading),
    2. the section and number counted from where numbering starts again, when both sides have as many sections,
    3. the number alone, when it occurs once.
    Stores what matched and which entries found no question in the upload's report."""
    batch = get_batch(conn, batch_id)
    entries = [e for e in json.loads(batch["answer_key"] or "[]") if isinstance(e, dict)]
    if not entries:
        return 0
    items = [(r["id"], r["status"], json.loads(r["data"])) for r in conn.execute(
        "SELECT id, status, data FROM staged_questions WHERE batch_id = ? ORDER BY chunk, id", (batch_id,))]
    numbered = [(sid, status, it) for sid, status, it in items if str(it.get("number") or "").strip()]
    q_rows = _restarts(numbered, lambda r: r[2]["number"])
    q_sections = len({i for i, _ in q_rows})
    level_of = lambda it: int(it.get("level") or 0)

    def unique(pairs):
        seen = {}
        for key, row in pairs:
            seen.setdefault(key, []).append(row)
        return {k: v[0] for k, v in seen.items() if len(v) == 1}
    # A skipped duplicate still occupies its printed number: it counts for uniqueness, and is never filled.
    by_num = unique((str(r[2]["number"]), r) for _, r in q_rows)
    by_restart = unique(((i, str(r[2]["number"])), r) for i, r in q_rows)
    by_level = unique(((level_of(r[2]), str(r[2]["number"])), r) for _, r in q_rows if level_of(r[2]))

    def level_in(section):
        m = re.search(r"\b(?:level|lvl|exercise|ex)\s*(\d+)\b", _norm_section(section))
        return int(m.group(1)) if m and 0 < int(m.group(1)) <= 4 else 0

    matched, unmatched, filled = 0, [], set()
    groups = {}
    for e in entries:
        groups.setdefault(str(e.get("source") or "pdf"), []).append(e)
    for source in sorted(groups, key=lambda g: (g != "pdf", g)):
        group = sorted(groups[source], key=lambda e: (_int(e.get("chunk"), 0), _int(e.get("pos"), 0)))
        e_rows = _restarts(group, lambda e: e.get("number"))
        e_sections = len({i for i, _ in e_rows})
        e_nums = [str(e.get("number") or "") for _, e in e_rows]
        for idx, e in e_rows:
            num = str(e.get("number") or "")
            lvl = level_in(e.get("section"))
            row = by_level.get((lvl, num)) if lvl else None
            if row is None and e_sections == q_sections and e_sections > 1:
                row = by_restart.get((idx, num))
            if row is None and e_nums.count(num) == 1:
                row = by_num.get(num)
            if row is None:
                unmatched.append((e.get("section") or "", num))
                continue
            sid, status, it = row
            if status != "pending" or sid in filled:
                continue
            changed = False
            if e.get("answer") and (not it.get("answer") or it.get("answer_from") == "ai"):
                ans = _clean_answer(str(e["answer"]), it["qtype"], len(it.get("left") or []), len(it.get("right") or []))
                if not ans and it["qtype"] in ("mcq_single", "mcq_multi"):
                    ans = _clean_answer(parsers.answer_letters(str(e["answer"])), it["qtype"])
                if ans:
                    it.update(answer=ans, answer_from="key")
                    changed = True
            if not it.get("solution") and e.get("solution"):
                it.update(solution=str(e["solution"]).strip(), solution_from="key")
                changed = True
            if changed:
                matched += 1
                filled.add(sid)
                conn.execute("UPDATE staged_questions SET data = ? WHERE id = ?", (json.dumps(it), sid))
    report = json.loads(batch["report"] or "{}")
    from_key = sum(1 for _, status, it in items if status == "pending" and it.get("answer_from") == "key")
    report["answer_key"] = {"entries": len(entries), "answers_from_key": from_key,
                            "unmatched": [f"{sec} Q{n}".strip() if sec else f"Q{n}" for sec, n in unmatched][:40],
                            "unmatched_count": len(unmatched)}
    conn.execute("UPDATE import_batches SET report = ? WHERE id = ?", (json.dumps(report), batch_id))
    return matched


KEY_MAX_PAGES = 40
KEY_PART_PAGES = 5


def read_answer_key_file(name, data):
    """Read a separate answer-key file (PDF, Word or photo) into entries [{section, number, answer, solution}].
    Gemini reads it when a key is set; otherwise a typed PDF or Word file is read with code. No database work here:
    the caller saves the entries (Gemini may take a while)."""
    low = (name or "").lower()
    if data[:4] == b"%PDF" or low.endswith(".pdf"):
        kind = "pdf"
    elif data[:2] == b"PK" or low.endswith(".docx"):
        kind = "docx"
    elif _image_type(data)[0]:
        kind = "image"
    else:
        raise engine.EngineError("Choose the answer key as a PDF, a Word .docx file or a photo.")
    limit = {"pdf": MAX_PDF_BYTES, "docx": MAX_DOCX_BYTES, "image": MAX_IMAGE_BYTES}[kind]
    if len(data) > limit:
        raise engine.EngineError("That answer key file is too large.")
    if kind == "image":
        if not ai.enabled():
            raise engine.EngineError("Reading a photo of an answer key needs reading with AI, which is not switched on for this site yet.")
        return ai.read_answer_key(_image_type(data)[1], data)
    if kind == "docx":
        lines = parsers.read_docx(data)["lines"]
        if ai.enabled():
            return ai.read_answer_key(text="\n".join(ln["text"] for ln in lines if ln.get("text")))
        return _key_from_lines(lines, "\n")
    try:
        from pypdf import PdfReader
        pages = len(PdfReader(io.BytesIO(data)).pages)
    except ImportError:
        raise engine.EngineError("Reading PDFs needs the pypdf package. On the server run: pip install pypdf")
    except Exception:
        raise engine.EngineError("That PDF could not be opened.")
    if pages > KEY_MAX_PAGES:
        raise engine.EngineError(f"The answer key has {pages} pages; up to {KEY_MAX_PAGES} can be added at once. Split it and add the parts.")
    if not ai.enabled():
        text = parsers.read_pdf_text(data)
        if not text["typed"]:
            raise engine.EngineError("This answer key is a scan. Reading scans needs reading with AI, which is not switched on for this site yet.")
        return _key_from_lines(text["lines"], " ")
    out = []
    for first in range(1, pages + 1, KEY_PART_PAGES):
        part = data if pages <= KEY_PART_PAGES else _pdf_pages(data, first, KEY_PART_PAGES)
        if part is None:
            raise engine.EngineError("That PDF could not be split into parts.")
        out += ai.read_answer_key("application/pdf", part)
    return out


def _key_from_lines(lines, joiner):
    """Entries from a typed key file, read with code: the answers ("1. B  2. C" or a Q.No / Ans table) and any
    numbered hints or solutions."""
    out = [{"section": f"#{sec}", "number": str(n), "answer": str(val), "solution": ""}
           for sec, n, val in parsers._key_entries(lines)]
    if not out:
        out = [{"section": f"#{sec}", "number": str(n), "answer": "", "solution": text}
               for sec, n, text, _ in parsers._solution_entries(lines, joiner) if text]
    return out


def add_answer_key(conn, batch_id, entries):
    """Add entries read from a separate answer-key file to the upload and match them. Returns the key report."""
    batch = get_batch(conn, batch_id)
    old = json.loads(batch["answer_key"] or "[]")
    n = len({e.get("source") for e in old if str(e.get("source") or "").startswith("file")}) + 1
    new = [dict(e, chunk=0, pos=i, source=f"file{n}") for i, e in enumerate(entries) if isinstance(e, dict) and e.get("number")]
    if not new:
        raise engine.EngineError("No numbered answers were found in that file.")
    conn.execute("UPDATE import_batches SET answer_key = ? WHERE id = ?", (json.dumps((old + new)[-4000:]), batch_id))
    apply_answer_key(conn, batch_id)
    report = json.loads(get_batch(conn, batch_id)["report"] or "{}").get("answer_key") or {}
    return dict(report, added=len(new))


def _tag_staged(conn, ws, batch_id, index):
    """Tag the waiting questions of one chunk (questions read with code, and older callers)."""
    batch = get_batch(conn, batch_id)
    units, ids = {}, {}
    for r in conn.execute("SELECT id, data FROM staged_questions WHERE batch_id = ? AND chunk = ? AND status = 'pending'",
                          (batch_id, index)):
        it = json.loads(r["data"])
        ids[id(it)] = r["id"]
        units.setdefault(it.get("passage_key") or f'q{r["id"]}', []).append(it)
    _tag_units(conn, ws, batch, list(units.values()))
    for members in units.values():
        for it in members:
            conn.execute("UPDATE staged_questions SET data = ? WHERE id = ?", (json.dumps(it), ids[id(it)]))


def _tag_units(conn, ws, batch, units):
    """Choose one main topic/bank per passage or question (a unit: a list of item dicts, changed in place), with extra
    tags for each related topic, so a question that covers several topics shows under each of them.
    No question is left without a topic: when neither the page, the keywords nor the AI name one, it takes the topic
    of the questions next to it (books keep a chapter together), else the topic used most in this upload, else the
    topic whose name is closest to its words. Those are marked so the review shows the guess."""
    opts = batch_options(batch)
    route = opts.get("route") or []
    banks = [engine.workspace_row(conn, w) for w in route] if len(route) > 1 else [ws]
    rows = {bank["id"]: list(syllabus.bank_topics(conn, bank)) for bank in banks}
    active = {bid: {t["id"] for t in topic_rows} for bid, topic_rows in rows.items()}
    todo = []

    def put(members, tag):
        ids = active[tag["ws_id"]] if tag.get("ws_id") in active else set()
        # One stable passage topic; keep other topics identified for its subquestions, where applicable.
        related = list(dict.fromkeys([tag["topic_id"]] + list(tag.get("also") or [])
                       + [t for it in members for t in [it.get("topic_id")] + (it.get("topics") or [])]))
        for it in members:
            it.update(topic_id=tag["topic_id"], ws_id=tag.get("ws_id") if len(banks) > 1 else None,
                      topic_how=tag["how"], topic_confidence=tag.get("confidence"),
                      topic_unsorted=not tag["topic_id"],
                      topics=[t for t in related if t in ids and t != tag["topic_id"]])

    for members in units:
        if opts.get("topic_id"):
            put(members, {"topic_id": opts["topic_id"], "ws_id": ws["id"], "how": "chosen"})
            continue
        known = [it for it in members if it.get("topic_id") in active.get(it.get("ws_id") or ws["id"], set())]
        if known:
            main = known[0]
            put(members, {"topic_id": main["topic_id"], "ws_id": main.get("ws_id") or ws["id"], "how": "ai"})
        else:
            todo.append(members)
    prompts = [(" ".join([m[0].get("passage") or ""] + [it["text"] for it in m]),
                " ".join(dict.fromkeys(it["topic_hint"] for it in m if it.get("topic_hint")))) for m in todo]
    for members, tag in zip(todo, syllabus.upload_topics(conn, banks, prompts) if todo else []):
        put(members, tag)
    # Never untagged: the nearest tagged neighbour, the upload's usual topic, or the closest name.
    order = [m for m in units if not opts.get("topic_id")]
    for pos, members in enumerate(order):
        if members[0].get("topic_id"):
            continue
        guess = None
        for dist in range(1, len(order)):
            for other in (pos - dist, pos + dist):
                if 0 <= other < len(order) and order[other][0].get("topic_id") and order[other][0].get("topic_how") != "nearby":
                    guess = order[other][0]
                    break
            if guess:
                break
        if guess:
            put(members, {"topic_id": guess["topic_id"], "ws_id": guess.get("ws_id") or ws["id"], "how": "nearby"})
            continue
        usual = _usual_topic(conn, batch, active)
        if usual:
            put(members, {"topic_id": usual[0], "ws_id": usual[1], "how": "nearby"})
            continue
        closest = _closest_topic(" ".join([members[0].get("passage") or ""] + [it["text"] for it in members]), rows)
        if closest:
            put(members, {"topic_id": closest[0], "ws_id": closest[1], "how": "closest"})


def _usual_topic(conn, batch, active):
    """(topic id, bank id) used most by the questions already read from this upload, or None."""
    counts = {}
    for r in conn.execute("SELECT data FROM staged_questions WHERE batch_id = ?", (batch["id"],)):
        it = json.loads(r["data"])
        tid, bid = it.get("topic_id"), it.get("ws_id") or batch["workspace_id"]
        if tid and tid in active.get(bid, set()) and it.get("topic_how") not in ("nearby", "closest"):
            counts[(tid, bid)] = counts.get((tid, bid), 0) + 1
    return max(counts, key=lambda k: (counts[k], -k[0])) if counts else None


def _closest_topic(text, rows):
    """(topic id, bank id) whose chapter and name share the most words with the question; the first topic when none
    shares any. None only when the banks have no topics."""
    words = set(re.findall(r"[a-z]{4,}", (text or "").casefold()))
    best, best_score = None, -1
    for bid, topic_rows in rows.items():
        for t in topic_rows:
            name = " ".join(str(t[k] or "") for k in ("chapter", "name") if k in t.keys())
            tw = set(re.findall(r"[a-z]{4,}", name.casefold()))
            score = sum(1 for w in tw if any(x.startswith(w[:5]) for x in words))
            if score > best_score:
                best, best_score = (t["id"], bid), score
    return best


def _duplicate_key(item, passage=""):
    key = engine.question_key(item)
    return engine.text_key(passage)[:160] + "||" + key if passage else key


def _in_bank(conn, ws, key):
    return conn.execute("SELECT 1 FROM questions WHERE workspace_id = ? AND text_key = ?", (ws, key)).fetchone()


def _skip_duplicate(conn, sid, data):
    conn.execute("UPDATE staged_questions SET status = 'skipped', data = ? WHERE id = ?",
                 (json.dumps(dict(data, skip_reason="duplicate")), sid))
    return {"id": sid, "ok": True, "skipped": "duplicate"}


def _staged_duplicates(conn, batch):
    """Find copies already in the destination, or exact repeats in this upload."""
    routed = len(batch_options(batch).get("route") or []) > 1
    seen = set()
    for row in conn.execute("SELECT id, data FROM staged_questions WHERE batch_id = ? AND status = 'pending' ORDER BY chunk, id",
                            (batch["id"],)).fetchall():
        it = json.loads(row["data"])
        target = it.get("ws_id") if routed else batch["workspace_id"]
        if not target:
            continue
        key = _duplicate_key(it, (it.get("passage") or "") if it.get("passage_key") else "")
        if (target, key) in seen or _in_bank(conn, target, key):
            yield row["id"], it
        else:
            seen.add((target, key))


def _skip_staged_duplicates(conn, batch):
    for sid, it in _staged_duplicates(conn, batch):
        _skip_duplicate(conn, sid, it)


def batch_detail(conn, batch_id):
    batch = get_batch(conn, batch_id)
    duplicates = {sid for sid, _ in _staged_duplicates(conn, batch)}
    items, passage_figures = [], {}
    rows = conn.execute("SELECT id, chunk, data, status FROM staged_questions WHERE batch_id = ? "
                        "ORDER BY chunk, id", (batch_id,))
    for r in rows:
        item = dict(json.loads(r["data"]), id=r["id"], chunk=r["chunk"], label=_label(batch, r["chunk"]))
        group = item.get("passage_key")
        if group and item.get("figure_id") and group not in passage_figures:
            passage_figures[group] = item["figure_id"]
        if r["status"] != "pending" or r["id"] in duplicates:
            continue
        if item.get("qtype") in ("mcq_single", "mcq_multi") and not item.get("picture_options") and \
                not any(str(o or "").strip() for o in item.get("options") or []):
            item["qtype"] = "numerical"  # read before Dec 19 2026 as a choice question with no options
        if batch["kind"] in ("pdf", "photos"):
            item["source_page"] = _diagram_page(batch, r["chunk"], item, None)
            item["source_pages"] = _source_pages(batch, r["chunk"])
        items.append(item)
    for item in items:
        if not item.get("figure_id") and item.get("passage_key") in passage_figures:
            item["figure_id"] = passage_figures[item["passage_key"]]
    figs = {i["figure_id"] for i in items if i.get("figure_id")}
    if figs:  # how each attached figure shows: its width and whether it is the whole question as printed
        shown = {f["id"]: f for f in conn.execute("SELECT id, scale, whole FROM figures WHERE id IN (%s)"
                                                  % ",".join("?" * len(figs)), [int(x) for x in figs])}
        for i in items:
            f = shown.get(i.get("figure_id"))
            if f:
                i.update(figure_scale=f["scale"], figure_whole=bool(f["whole"]))
    counts = {r["status"]: r["n"] for r in conn.execute(
        "SELECT status, COUNT(*) AS n FROM staged_questions WHERE batch_id = ? GROUP BY status", (batch_id,))}
    return {"id": batch["id"], "workspace_id": batch["workspace_id"], "kind": batch["kind"], "name": batch["name"],
            "source": batch["source"], "source_ref": batch["source_ref"], "pages": batch["pages"],
            "chunks": batch["chunks"], "done": json.loads(batch["done_chunks"]), "items": items,
            "reader": batch["reader"], "report": {k: v for k, v in json.loads(batch["report"] or "{}").items() if k != "diagrams"},
            "topic_id": batch_options(batch).get("topic_id"), "route": batch_options(batch).get("route") or [],
            "saved": counts.get("saved", 0), "skipped": counts.get("skipped", 0) + len(duplicates),
            "duplicates_skipped": len(duplicates) + conn.execute("SELECT COUNT(*) FROM staged_questions WHERE batch_id = ? "
                "AND status = 'skipped' AND json_extract(data, '$.skip_reason') = 'duplicate'", (batch_id,)).fetchone()[0]}


def _question_data(it):
    options = list(it.get("options") or []) + [""] * 4
    return {"topic_id": it.get("topic_id"), "qtype": it.get("qtype"), "difficulty": it.get("difficulty"),
            "text": str(it.get("text") or "").replace(DIAGRAM_MARK + "\n", "").replace(DIAGRAM_MARK, ""),
            "answer": it.get("answer"), "solution": it.get("solution"),
            "opt_a": options[0], "opt_b": options[1], "opt_c": options[2], "opt_d": options[3],
            "left": it.get("left"), "right": it.get("right"), "figure_id": it.get("figure_id"),
            "solution_figure_id": it.get("solution_figure_id"), "solution_ai": it.get("solution_ai"),
            "difficulty_ai": it.get("difficulty_ai"), "material": it.get("material", ""), "level": it.get("level", 0)}


def _pending(conn, batch_id, sid):
    return conn.execute("SELECT id FROM staged_questions WHERE id = ? AND batch_id = ? AND status = 'pending'",
                        (sid, batch_id)).fetchone()


def _adopt_figures(conn, data, home, target):
    """Move the pictures a question uses from the bank that read it to the bank it is saved in."""
    if home == target:
        return
    ids = [data.get("figure_id"), data.get("solution_figure_id")]
    for field in ("text", "solution", "passage"):
        ids += re.findall(r"\[\[fig:(\d+)", str(data.get(field) or ""))
    for opt in data.get("options") or []:
        ids += re.findall(r"\[\[fig:(\d+)", str(opt or ""))
    for fid in ids:
        if fid and conn.execute("SELECT 1 FROM figures WHERE id = ? AND workspace_id = ?", (int(fid), home)).fetchone():
            figures.move_figure(conn, int(fid), target)


def save_items(conn, batch_id, items, groups=None, allowed=None):
    """Put the reviewed questions in the bank. items are single questions {id, topic_id, qtype, difficulty,
    difficulty_ai, text, options, left, right, answer, solution, figure_id}. groups are paragraphs
    {topic_id, text, figure_id, items: [...]} saved all together or not at all. Returns one result per
    question; failures are listed, not raised. An item (or group) with starred: true is saved starred."""
    batch = get_batch(conn, batch_id)
    home = batch["workspace_id"]
    route = set(batch_options(batch).get("route") or [])
    allowed = set(allowed) if allowed is not None else route | {home}
    # Serialize the duplicate check and insert with other bank writers.
    conn.execute("UPDATE import_batches SET id = id WHERE id = ?", (batch_id,))
    source, source_ref = batch["source"], batch["source_ref"] or batch["name"]
    results = []

    def bank_for(x):
        """The bank a question goes to: the subject chosen for it (all subjects), else the upload's own bank."""
        try:
            w = int(x.get("ws_id") or 0)
        except (TypeError, ValueError):
            w = 0
        if len(route) > 1 and not w:
            raise engine.EngineError("Choose the subject for this question.")
        w = w if w in route else home
        if w not in allowed:
            raise engine.EngineError("You may not add questions to that subject's bank.")
        return w

    for it in items:
        try:
            sid = int(it.get("id"))
        except (TypeError, ValueError):
            continue
        if not _pending(conn, batch_id, sid):
            results.append({"id": sid, "ok": False, "error": "This question was already handled."})
            continue
        try:
            target = bank_for(it)
            data = _question_data(it)
            staged = json.loads(conn.execute("SELECT data FROM staged_questions WHERE id = ?", (sid,)).fetchone()[0])
            if _in_bank(conn, target, _duplicate_key(data)):
                results.append(_skip_duplicate(conn, sid, staged))
                continue
            _adopt_figures(conn, dict(data, options=it.get("options")), home, target)
            ws = engine.workspace_row(conn, target)
            q = engine.clean_question(conn, ws, data)  # difficulty must be a real level here
            q["difficulty_auto"] = 1 if it.get("difficulty_ai") else 0
            if staged.get("topic_how") in ("keywords", "ai") and q["topic_id"] == staged.get("topic_id"):
                q["topic_auto"] = 1 if staged["topic_how"] == "keywords" else 2
                q["topic_confidence"] = staged.get("topic_confidence")
            q["source"], q["source_ref"] = source, source_ref
            qid = engine._insert_question(conn, target, q)
            extra = it.get("topics") if isinstance(it.get("topics"), list) else staged.get("topics")
            if extra:  # every topic the question covers, so it shows in the bank under each
                engine.set_extra_topics(conn, qid, extra, ws)
            if it.get("starred"):
                conn.execute("UPDATE questions SET starred = 1 WHERE id = ?", (qid,))
            conn.execute("UPDATE staged_questions SET status = 'saved' WHERE id = ?", (sid,))
            results.append({"id": sid, "ok": True})
        except engine.EngineError as exc:
            results.append({"id": sid, "ok": False, "error": str(exc)})
    for g in groups or []:
        members = [it for it in (g.get("items") or []) if str(it.get("id", "")).lstrip("-").isdigit()]
        sids = [int(it["id"]) for it in members]
        if not sids or not all(_pending(conn, batch_id, s) for s in sids):
            results += [{"id": s, "ok": False, "error": "This paragraph was already handled."} for s in sids]
            continue
        try:
            target = bank_for(g)
            passage = (g.get("text") or "").strip()
            seen = set()
            fresh, duplicates = [], []
            for sid, it in zip(sids, members):
                key = _duplicate_key(it, passage)
                if key in seen or _in_bank(conn, target, key):
                    duplicates.append(sid)
                else:
                    fresh.append((sid, it))
                    seen.add(key)
            for sid in duplicates:
                staged = json.loads(conn.execute("SELECT data FROM staged_questions WHERE id = ?", (sid,)).fetchone()[0])
                results.append(_skip_duplicate(conn, sid, staged))
            if not fresh:
                continue
            sids = [sid for sid, _ in fresh]
            qs = [_question_data(it) for _, it in fresh]
            for data in [dict(q, options=it.get("options")) for q, (_, it) in zip(qs, fresh)] + [{"figure_id": g.get("figure_id"), "passage": passage}]:
                _adopt_figures(conn, data, home, target)
            pid = engine.create_passage(conn, target, {
                "topic_id": g.get("topic_id"), "text": g.get("text"), "figure_id": g.get("figure_id"),
                "questions": qs, "source": source, "source_ref": source_ref})
            ws = engine.workspace_row(conn, target)
            qids = [row[0] for row in conn.execute("SELECT id FROM questions WHERE passage_id = ? ORDER BY passage_pos", (pid,))]
            for qid, (sid, it) in zip(qids, fresh):
                staged = json.loads(conn.execute("SELECT data FROM staged_questions WHERE id = ?", (sid,)).fetchone()[0])
                extra = it.get("topics") if isinstance(it.get("topics"), list) else staged.get("topics")
                if extra:
                    engine.set_extra_topics(conn, qid, extra, ws)
            if g.get("starred"):  # a paragraph is starred as a whole
                conn.execute("UPDATE questions SET starred = 1 WHERE passage_id = ?", (pid,))
            for s in sids:
                conn.execute("UPDATE staged_questions SET status = 'saved' WHERE id = ?", (s,))
            results += [{"id": s, "ok": True} for s in sids]
        except engine.EngineError as exc:
            results += [{"id": s, "ok": False, "error": str(exc)} for s in sids]
    return results


def _diagram_target(conn, batch_id, staged_id):
    batch = get_batch(conn, batch_id)
    row = conn.execute(
        "SELECT chunk, data FROM staged_questions WHERE id=? AND batch_id=? AND status='pending'",
        (staged_id, batch_id)).fetchone()
    if row is None:
        raise engine.EngineError("This question was already handled or belongs to another upload.")
    if batch["kind"] not in ("pdf", "photos"):
        raise engine.EngineError("Draw a diagram on a PDF or photo upload, not a Word document.")
    return batch, row["chunk"], json.loads(row["data"])


def _source_pages(batch, chunk):
    if batch["kind"] != "pdf":
        return 1
    own, look = chunk_layout(batch, chunk)
    return own + (1 if look else 0)


def _diagram_page(batch, chunk, item, page):
    limit = _source_pages(batch, chunk)
    implicit = page is None or page == ""
    try:
        n = int(str(item.get("source_page") or 1) if implicit else str(page))
    except (ValueError, TypeError):
        n = 0
    if not 1 <= n <= limit:
        if implicit:
            return 1
        raise engine.EngineError(f"Choose a source page from 1 to {limit}.")
    return n


def _diagram_raster(batch, chunk, page):
    try:
        from PIL import Image, ImageOps
    except ImportError:
        raise engine.EngineError("Drawing a diagram needs Pillow on the server.")
    path, mime = chunk_path(batch["id"], chunk)
    if not path:
        raise engine.EngineError("That source is no longer stored. Upload it again.")
    try:
        with open(path, "rb") as fh:
            data = fh.read(MAX_PDF_BYTES + 1)
        if len(data) > MAX_PDF_BYTES:
            raise engine.EngineError("That source is too large to preview.")
        if mime == "application/pdf":
            image = _render_pdf_page(data, page, max_side=2000)
        elif (mime or "").startswith("image/"):
            with Image.open(io.BytesIO(data)) as original:
                if original.width * original.height > 40_000_000:
                    raise engine.EngineError("That photo is too large to preview. Upload a smaller copy.")
                original.thumbnail((2000, 2000))
                oriented = ImageOps.exif_transpose(original).convert("RGBA")
                image = Image.new("RGB", oriented.size, "white")
                image.paste(oriented, mask=oriented.getchannel("A"))
        else:
            image = None
    except (OSError, Image.DecompressionBombError) as exc:
        raise engine.EngineError("The source page could not be opened.") from exc
    if image is None:
        raise engine.EngineError("The source page could not be rendered. PDF previews need Poppler on the server.")
    return image


def diagram_source(conn, batch_id, staged_id, page=None):
    batch, chunk, item = _diagram_target(conn, batch_id, staged_id)
    return _png(_diagram_raster(batch, chunk, _diagram_page(batch, chunk, item, page)))


def _selection_values(values, count):
    if not isinstance(values, (tuple, list)) or len(values) != count:
        raise engine.EngineError("Draw a valid selection on the source page.")
    if any(type(value) not in (int, float) or not 0 <= value <= 1 for value in values):
        raise engine.EngineError("Keep the selection inside the source page.")
    return values


def _masked_diagram(image, points):
    from PIL import Image, ImageDraw
    if not isinstance(points, list) or not 3 <= len(points) <= 256:
        raise engine.EngineError("Draw a closed outline around the diagram (3 to 256 points).")
    width, height = image.size
    pixels = [(round(x * (width - 1)), round(y * (height - 1))) for x, y in (_selection_values(pt, 2) for pt in points)]
    x0, y0 = min(x for x, _ in pixels), min(y for _, y in pixels)
    x1, y1 = max(x for x, _ in pixels) + 1, max(y for _, y in pixels) + 1
    if min(x1 - x0, y1 - y0) < 8 or (x1 - x0) * (y1 - y0) > .92 * width * height:
        raise engine.EngineError("Draw a tighter outline around just the diagram.")
    mask = Image.new("L", (x1 - x0, y1 - y0))
    ImageDraw.Draw(mask).polygon([(x - x0, y - y0) for x, y in pixels], fill=255)
    if mask.histogram()[255] < 40:
        raise engine.EngineError("That outline is too small. Draw around the whole diagram.")
    cropped = Image.new("RGB", mask.size, "white")
    cropped.paste(image.crop((x0, y0, x1, y1)), (0, 0), mask)
    return cropped, mask, (x0, y0, x1, y1)


def _diagram_candidate(conn, batch, item, image, mask, region, page, selection):
    from difflib import SequenceMatcher
    from math import ceil, floor
    qtype = item.get("qtype")
    if item.get("passage_key") or qtype not in ("mcq_single", "mcq_multi", "integer", "numerical"):
        return None, "Diagram saved. Keep editing the existing text for this question type."
    if not ai.enabled():
        return None, "Diagram saved. AI reading is not configured; your existing text is unchanged."
    if selection is None and str(page) == str(item.get("source_page")):
        box = item.get("source_question_box")
        if isinstance(box, list) and len(box) == 4 and all(type(v) in (int, float) and 0 <= v <= 1000 for v in box):
            top, left, bottom, right = box
            selection = [left / 1000, top / 1000, right / 1000, bottom / 1000]
    if selection is None:
        return None, "Diagram saved. Select this question’s full boundary to re-read its text without nearby questions."
    left, top, right, bottom = _selection_values(selection, 4)
    width, height = image.size
    x0, y0, x1, y1 = floor(left * width), floor(top * height), ceil(right * width), ceil(bottom * height)
    a, b, c, d = region
    if not (x0 <= a < c <= x1 and y0 <= b < d <= y1) or min(x1 - x0, y1 - y0) < 12:
        return None, "Diagram saved. Draw a question boundary that includes the diagram, text and options."
    question = image.crop((x0, y0, x1, y1))
    question.paste("white", (a - x0, b - y0, c - x0, d - y0), mask)
    ws = engine.workspace_row(conn, batch["workspace_id"])
    try:
        result = ai.reread_question_image(ws["subject_name"], _png(question))
    except ai.AiError:
        return None, "Diagram saved, but AI could not re-read the text. Your existing text is unchanged."
    rows = result or []
    if len(rows) == 1:
        row = rows[0]
        old_no, new_no = (str(x or "").strip() for x in (item.get("number"), row.get("number")))
        read_type = engine.QTYPE_ALIASES.get(row.get("qtype"))
        text = (row.get("text") or "").strip()
        similarity = SequenceMatcher(None, engine.text_key(item.get("text") or "")[:2000],
                                     engine.text_key(text)[:2000]).ratio()
        same = (bool(old_no) and old_no == new_no) or (not (old_no and new_no) and similarity >= .35)
        mcq = qtype in ("mcq_single", "mcq_multi")
        options = row.get("options") or []
        if mcq and item.get("picture_options") and len(options) == 4:  # picture options: keep what was cropped
            old = list(item.get("options") or []) + [""] * 4
            options = [o if str(o).strip() else old[i] for i, o in enumerate(options)]
        shape = (read_type in ("mcq_single", "mcq_multi") and len(options) == 4 and
                 (all(options) or item.get("picture_options"))) if mcq else (
            read_type in ("integer", "numerical") and not any(options))
        if same and text and shape:
            return {"text": text, "options": options if mcq else ["", "", "", ""]}, ""
    return None, "Diagram saved. AI could not isolate this question and all its options; your existing text is unchanged."


DIAGRAM_MARK = "[[DIAGRAM]]"


def _still_needs_crop(item):
    """True while a picture option is empty or the question's own diagram is not cropped yet."""
    if item.get("picture_options") and not all(str(o).strip() for o in (item.get("options") or [])[:4]):
        return True
    return bool(item.get("has_figure") and not item.get("figure_id") and "[[fig:" not in str(item.get("text") or ""))


def _fig_width(region, image):
    """How wide an inline picture shows, as a share of the text width (25 to 90), from its share of the page."""
    width = (region[2] - region[0]) / max(1, image.size[0])
    return int(max(25, min(90, round(width * 130 / 5) * 5)))


def save_diagram_lasso(conn, batch_id, staged_id, points, page=None, selection=None, reparse=False, target=None):
    """Crop a diagram the teacher drew (a box or a free outline) from the source page.
    target None: the question's diagram. Where the question's text has the [[DIAGRAM]] marker (a diagram in the
    middle of the text), the picture goes inside the text at that place instead of after it.
    target 0 to 3: a picture for option A to D, placed in that option's text (replacing its marker, or alone)."""
    batch, chunk, item = _diagram_target(conn, batch_id, staged_id)
    page = _diagram_page(batch, chunk, item, page)
    if target is not None and (type(target) is not int or not 0 <= target <= 3):
        raise engine.EngineError("Choose option A, B, C or D.")
    if selection is not None:
        _selection_values(selection, 4)
    image = _diagram_raster(batch, chunk, page)
    diagram, mask, region = _masked_diagram(image, points)
    candidate, warning = _diagram_candidate(conn, batch, item, image, mask, region, page, selection) \
        if reparse and target is None else (None, "")
    # Don't hold a write lock while waiting for OCR; check the item is still pending before attaching.
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    _, _, item = _diagram_target(conn, batch_id, staged_id)
    fid = figures.store_figure(conn, batch["workspace_id"], _png(diagram))
    token = f"[[fig:{fid}|{_fig_width(region, image)}]]"
    out = {"figure_id": fid, "figure_url": f"/api/figures/{fid}", "candidate": candidate, "warning": warning}
    if target is not None:
        options = (list(item.get("options") or []) + [""] * 4)[:4]
        old = str(options[target] or "")
        options[target] = old.replace(DIAGRAM_MARK, token, 1) if DIAGRAM_MARK in old else \
            (token if not old.strip() or old.strip().startswith("[[fig:") else old.rstrip() + "\n" + token)
        item["options"] = options
        out.update(option=target, option_text=options[target], figure_id=None, inline=True)
    else:
        if candidate:  # the re-read text is what the teacher sees next; keep it if they leave the screen
            item.update(text=candidate["text"], options=candidate["options"], options_incomplete=0)
        text = str(item.get("text") or "")
        if DIAGRAM_MARK in text:  # the diagram sits in the middle of the text: put it right there
            item["text"] = text.replace(DIAGRAM_MARK, token, 1)
            item.update(figure_id=None, diagram_figure_id=fid, has_figure=False, figure_note="Diagram placed inside the text by hand.")
            out.update(text=item["text"], figure_id=None, inline=True)
            if candidate:
                candidate["text"] = item["text"]
        else:
            item.update(figure_id=fid, diagram_figure_id=fid, figure_whole=False, figure_scale=0, has_figure=False,
                        figure_note="Diagram selected by hand.")
    item["needs_crop"] = _still_needs_crop(item)
    if item.get("auto_crop"):  # cropped by hand now: the reviewer has seen to it
        item["auto_crop"] = dict(item["auto_crop"], check=False, fixed=True)
    conn.execute("UPDATE staged_questions SET data=? WHERE id=? AND batch_id=? AND status='pending'",
                 (json.dumps(item), staged_id, batch_id))
    out["needs_crop"] = bool(item.get("needs_crop"))
    return out


def remove_auto_crop(conn, batch_id, staged_id):
    """Take out the pictures AI cut for a waiting question: the question waits for a hand crop again (a picture
    that sat inside the text leaves its [[DIAGRAM]] marker behind). Returns the question's new text and options."""
    get_batch(conn, batch_id)
    row = conn.execute("SELECT data FROM staged_questions WHERE id = ? AND batch_id = ? AND status = 'pending'",
                       (staged_id, batch_id)).fetchone()
    if not row:
        raise engine.EngineError("This question was already handled.")
    item = json.loads(row["data"])
    auto = item.get("auto_crop") or {}
    fids = {int(f) for f in auto.get("figures") or []}
    if not fids:
        raise engine.EngineError("This question has no picture cut out by AI.")
    token = lambda fid: re.compile(r"\[\[fig:%d(?:\|\d{1,3})?\]\]" % fid)
    for fid in fids:
        if item.get("figure_id") == fid:
            item.update(figure_id=None, diagram_figure_id=None, has_figure=True)
        if token(fid).search(str(item.get("text") or "")):
            item["text"] = token(fid).sub(DIAGRAM_MARK, str(item["text"]), count=1)
            item["has_figure"] = True
        item["options"] = [token(fid).sub("", str(o or "")).strip() for o in (item.get("options") or [])]
    item.pop("auto_crop", None)
    item["needs_crop"] = True
    item["figure_note"] = "The AI crop was removed: crop it by hand."
    conn.execute("UPDATE staged_questions SET data = ? WHERE id = ?", (json.dumps(item), staged_id))
    return {"text": item["text"], "options": item["options"], "needs_crop": True}


def set_figure(conn, batch_id, staged_id, figure_id, which="question"):
    """Remember the figure (or solution picture) a teacher attached to a waiting question, so it survives leaving
    the review screen."""
    batch = get_batch(conn, batch_id)
    row = conn.execute("SELECT id, data FROM staged_questions WHERE id = ? AND batch_id = ? AND status = 'pending'",
                       (staged_id, batch_id)).fetchone()
    if not row:
        raise engine.EngineError("This question was already handled.")
    item = json.loads(row["data"])
    field = "solution_figure_id" if which == "solution" else "figure_id"
    item[field] = figures.check_owned(conn, figure_id, batch["workspace_id"])
    if field == "figure_id" and item[field]:
        item.update(needs_crop=False, has_figure=False)
    conn.execute("UPDATE staged_questions SET data = ? WHERE id = ?", (json.dumps(item), staged_id))
    return {"figure_id": item[field]}


def skip_items(conn, batch_id, ids):
    get_batch(conn, batch_id)
    clean = [int(i) for i in ids if str(i).isdigit()]
    if clean:
        conn.execute("UPDATE staged_questions SET status = 'skipped' WHERE batch_id = ? AND status = 'pending' "
                     "AND id IN (%s)" % ",".join("?" * len(clean)), [batch_id] + clean)
    return {"skipped": len(clean)}


def discard_batch(conn, batch_id):
    get_batch(conn, batch_id)
    conn.execute("DELETE FROM import_batches WHERE id = ?", (batch_id,))
    shutil.rmtree(_dir(batch_id), ignore_errors=True)


def open_batches(conn, ws_id):
    """Uploads of this workspace that still have unread pages or questions waiting for review."""
    out = []
    for b in conn.execute("SELECT * FROM import_batches WHERE workspace_id = ? ORDER BY id DESC", (ws_id,)):
        pending = conn.execute("SELECT COUNT(*) FROM staged_questions WHERE batch_id = ? AND status = 'pending'",
                               (b["id"],)).fetchone()[0]
        if pending:
            pending -= sum(1 for _ in _staged_duplicates(conn, b))
        unread = b["chunks"] - len(json.loads(b["done_chunks"]))
        if pending or unread > 0:
            out.append({"id": b["id"], "kind": b["kind"], "name": b["name"], "source": b["source"],
                        "pending": pending, "unread": max(unread, 0), "created_at": b["created_at"]})
    return out


def purge_old(conn, days=PURGE_DAYS):
    """Remove uploads older than `days` (files and staged rows). Saved questions are untouched."""
    for r in conn.execute("SELECT id FROM import_batches WHERE created_at < ?", (time.time() - days * 86400,)).fetchall():
        discard_batch(conn, r["id"])


# ----------------------------------------------------------------------------------------------
# Save clean for many uploads at once (the Uploads page)
# ----------------------------------------------------------------------------------------------

NO_OPTION_TYPES = ("integer", "numerical", "matrix", "subjective")


def review_concerns(item, routed=False):
    """Why a staged single question needs a person: the same rules as the review screen's reviewConcerns (app.js)
    on the question as it was read. No reasons = clean: nothing for a person to check."""
    out = []
    text = str(item.get("text") or "").replace(DIAGRAM_MARK, "").strip()
    if not text:
        out.append("no question text")
    if not item.get("topic_id"):
        out.append("no topic")
    elif item.get("topic_unsorted") or item.get("topic_how") in ("nearby", "closest"):
        out.append("topic guessed")
    if routed and not item.get("ws_id"):
        out.append("no subject")
    if item.get("needs_crop") or (not item.get("figure_id") and item.get("has_figure")):
        out.append("diagram to crop")
    if (item.get("auto_crop") or {}).get("check"):
        out.append("AI crop to check")
    qtype = item.get("qtype")
    if qtype not in NO_OPTION_TYPES and sum(1 for o in (item.get("options") or []) if str(o or "").strip()) < 4:
        out.append("options missing")
    if qtype == "matrix" and (not item.get("left") or not item.get("right")):
        out.append("matching lists missing")
    if not str(item.get("answer") or "").strip():
        out.append("no answer")
    elif item.get("answer_from") == "ai":
        out.append("answer worked out by AI")
    if item.get("passage_key"):
        out.append("paragraph")  # a paragraph is saved together with its questions, on the review screen
    return out


def clean_items(conn, batch_id):
    """(items to save, how many need a look) for an upload: its pending single questions with nothing to check,
    shaped as the review screen sends them to save_items."""
    d = batch_detail(conn, batch_id)
    routed = len(d.get("route") or []) > 1
    keep, look = [], 0
    for it in d["items"]:
        if review_concerns(it, routed):
            look += 1
            continue
        keep.append({"id": it["id"], "topic_id": it.get("topic_id"), "ws_id": it.get("ws_id"), "qtype": it.get("qtype"),
                     "difficulty": int(it.get("difficulty") or 1), "difficulty_ai": bool(it.get("difficulty_ai")),
                     "text": it.get("text"), "options": it.get("options"), "left": it.get("left"), "right": it.get("right"),
                     "answer": it.get("answer"), "solution": it.get("solution"), "figure_id": it.get("figure_id"),
                     "solution_figure_id": it.get("solution_figure_id"), "solution_ai": it.get("solution_ai"),
                     "material": it.get("material", ""), "level": it.get("level", 0), "topics": it.get("topics")})
    return keep, look
