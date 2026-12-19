"""Saved first pages (Dec 2026).

An exam admin photographs or scans the first page the institute already prints, then marks boxes on it where the
exam's details go: exam name, type of test, date, batch, duration, maximum marks, subjects and instructions. When a
paper is printed, each box is filled from the exam and covers what is under it with white, so a photo of an old,
filled-in paper works too. Each saved first page belongs to one exam (its domain), or to every exam ('').
"""
import io
import json
import time

import engine
import figures

FIELDS = ("exam_name", "test_type", "date", "batch", "duration", "max_marks", "subjects", "instructions", "institute")
# Dec 17: a first page can also be designed on a blank A4 page, like a small Word page: free text, the logo, lines.
EXTRA = ("text", "logo", "line")
A4 = 297 / 210
ALIGNS = ("left", "center", "right")
MAX_BOXES = 20
MAX_IMAGE = 3 * 1024 * 1024  # after compression


class FirstPageError(engine.EngineError):
    pass


def _name(value):
    name = " ".join(str(value or "").split())[:80]
    if not name:
        raise FirstPageError("Give the first page a name, for example Weekly test.")
    return name


def _num(value, lo, hi, label):
    try:
        x = float(value)
    except (TypeError, ValueError):
        raise FirstPageError(f"The {label} of a box must be a number.")
    if x != x or x < lo or x > hi:  # NaN, or off the page
        raise FirstPageError(f"A box is outside the page. Move it back onto the photo.")
    return round(x, 5)


def clean_boxes(boxes):
    if not isinstance(boxes, list) or len(boxes) > MAX_BOXES:
        raise FirstPageError(f"A first page can have at most {MAX_BOXES} boxes.")
    out = []
    for b in boxes:
        if not isinstance(b, dict) or b.get("field") not in FIELDS + EXTRA:
            raise FirstPageError("Each box must say what goes in it.")
        x, y = _num(b.get("x"), 0, 1, "position"), _num(b.get("y"), 0, 1, "position")
        w, h = _num(b.get("w"), 0.01, 1, "width"), _num(b.get("h"), 0.005, 1, "height")
        if x + w > 1.001 or y + h > 1.001:
            raise FirstPageError("A box is outside the page. Move it back onto the photo.")
        try:
            size = int(b.get("size") or 12)
        except (TypeError, ValueError):
            size = 12
        box = {"field": b["field"], "x": x, "y": y, "w": w, "h": h, "size": max(6, min(size, 40)),
               "align": b.get("align") if b.get("align") in ALIGNS else "left", "bold": bool(b.get("bold"))}
        if b.get("border"):
            box["border"] = True
        label = " ".join(str(b.get("label") or "").split())[:60]
        if label and b["field"] in FIELDS and b["field"] != "instructions":
            box["label"] = label  # printed before the value, e.g. "Date:"
        if b["field"] == "text":
            text = str(b.get("text") or "").replace("\r\n", "\n").strip()
            if len(text) > 2000:
                raise FirstPageError("A text box can hold at most 2000 characters.")
            box["text"] = text
        out.append(box)
    return out


def _json(row):
    return {"id": row["id"], "domain": row["domain"], "name": row["name"], "width": row["width"], "height": row["height"],
            "boxes": json.loads(row["boxes"] or "[]"), "instructions": row["instructions"],
            "image_url": f"/api/first-pages/{row['id']}/image?v={int(row['updated_at'])}",
            "used_by": row["used_by"] if "used_by" in row.keys() else 0}


SELECT = ("SELECT f.id, f.domain, f.name, f.width, f.height, f.boxes, f.instructions, f.updated_at, "
          "(SELECT COUNT(*) FROM exams e WHERE e.first_page_id = f.id) AS used_by FROM first_pages f")


def get(conn, fp_id):
    row = conn.execute(SELECT + " WHERE f.id = ?", (int(fp_id),)).fetchone()
    if not row:
        raise FirstPageError("That first page is gone. Pick another.")
    return _json(row)


def list_for(conn, domains=None):
    """Every saved first page, or (domains given) those of these exams plus the ones for every exam."""
    rows = conn.execute(SELECT + " ORDER BY f.domain, f.name, f.id").fetchall()
    return [_json(r) for r in rows if domains is None or r["domain"] == "" or r["domain"] in domains]


def _pdf_first_page(data):
    """The first page of a PDF drawn as a PNG, or an error the admin can act on."""
    import imports
    img = imports._render_pdf_page(data, 1, dpi=150)
    if img is None:
        raise FirstPageError("That PDF could not be read. Try a scan or a photo of the page instead.")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def fit_a4(data):
    """Put the picture on a white A4 page, centred and never stretched. A screenshot or a cropped photo has another
    shape than A4; drawn straight onto the page it came out squeezed or stretched."""
    if not figures.capabilities()["compress"]:
        return data
    from PIL import Image, ImageOps
    try:
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))
        img.load()
    except Exception:
        return data
    w, h = img.size
    if not w or not h or abs(h / w - A4) / A4 < 0.02:
        return data
    if h / w > A4:
        page = (round(h / A4), h)
    else:
        page = (w, round(w * A4))
    flat = img.convert("RGBA")
    out = Image.new("RGB", page, "white")
    out.paste(flat, ((page[0] - w) // 2, 0), flat)  # at the top: a screenshot of a header stays a header
    buf = io.BytesIO()
    out.save(buf, "PNG")
    return buf.getvalue()


def blank_page():
    """A plain white A4 page (210 x 297 pixels; it is drawn at the page's size)."""
    import struct
    import zlib
    w, h = 210, 297
    raw = b"".join(b"\x00" + b"\xff" * (w * 3) for _ in range(h))
    chunk = lambda kind, body: struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def _image(data):
    if data and data[:5] == b"%PDF-":
        data = _pdf_first_page(data)
    try:
        data, ext, width, height = figures.prepare_image(fit_a4(data))
    except engine.EngineError as e:
        raise FirstPageError(str(e).replace("The figure", "The photo").replace("A figure", "The photo"))
    if len(data) > MAX_IMAGE:
        raise FirstPageError("The photo is too large. Try a smaller one, at most 3 MB.")
    return data, {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}[ext], width, height


def create(conn, domain, name, data, user_id=None):
    if not data:  # no upload: design it on a blank page
        data, mime, width, height = blank_page(), "image/png", 210, 297
    else:
        data, mime, width, height = _image(data)
    fp = conn.execute("INSERT INTO first_pages (domain, name, mime, image, width, height, created_by, updated_at) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                      (str(domain or ""), _name(name), mime, data, width, height, user_id, time.time())).lastrowid
    return get(conn, fp)


def update(conn, fp_id, body):
    get(conn, fp_id)
    sets, args = [], []
    if "name" in body:
        sets.append("name = ?"); args.append(_name(body["name"]))
    if "boxes" in body:
        sets.append("boxes = ?"); args.append(json.dumps(clean_boxes(body["boxes"])))
    if "instructions" in body:
        text = str(body.get("instructions") or "").replace("\r\n", "\n").strip()
        if len(text) > 4000:
            raise FirstPageError("The instructions can be at most 4000 characters.")
        sets.append("instructions = ?"); args.append(text)
    if sets:
        conn.execute(f"UPDATE first_pages SET {', '.join(sets)}, updated_at = ? WHERE id = ?", args + [time.time(), int(fp_id)])
    return get(conn, fp_id)


def replace_image(conn, fp_id, data):
    get(conn, fp_id)
    data, mime, width, height = _image(data)
    conn.execute("UPDATE first_pages SET image = ?, mime = ?, width = ?, height = ?, updated_at = ? WHERE id = ?",
                 (data, mime, width, height, time.time(), int(fp_id)))
    return get(conn, fp_id)


def delete(conn, fp_id):
    get(conn, fp_id)
    conn.execute("UPDATE exams SET first_page_id = NULL WHERE first_page_id = ?", (int(fp_id),))  # they print the simple one
    conn.execute("DELETE FROM first_pages WHERE id = ?", (int(fp_id),))


def image(conn, fp_id):
    row = conn.execute("SELECT mime, image FROM first_pages WHERE id = ?", (int(fp_id),)).fetchone()
    return (row["mime"], bytes(row["image"])) if row else None


def domain_of(conn, fp_id):
    row = conn.execute("SELECT domain FROM first_pages WHERE id = ?", (int(fp_id),)).fetchone()
    if not row:
        raise FirstPageError("That first page is gone. Pick another.")
    return row[0]
