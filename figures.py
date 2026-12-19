"""Figures: an image a teacher attaches to a question (a diagram, graph or circuit).

Nothing here reads or detects diagrams. The teacher uploads a picture, from a file or the camera, and it is
kept under data/figures/<workspace>/<id>.<ext>, at most 2000 px on the long side, with a white background and no
metadata. A line drawing (a diagram, a circuit, a chemical structure: few colours) is kept as a lossless PNG so thin
lines and small subscripts stay sharp on large screens; a photo becomes a compressed JPEG. Compression needs Pillow
(pip install pillow). Without it the image is stored as it is, as PNG or JPEG, up to 6 MB.

figures.scale is how wide the figure shows, as a percentage of the text width (0 = the default). Widths are relative
so a figure keeps its place and proportions on a phone, a laptop or a computer-based-test screen.
"""
import importlib.util
import io
import os
import re
import time

import db
import tenancy
import engine

MAX_UPLOAD = 6 * 1024 * 1024
MAX_SIDE = 2000
JPEG_QUALITY = 88
INLINE = re.compile(r"\[\[fig:(\d+)")  # a figure placed inside the text
LINE_ART_COLOURS = 4096  # at most this many colours in a small copy: a drawing, kept as PNG


def figures_root():
    """The running request's institute folder comes first, so one institute never writes into another's."""
    inst = tenancy.current_dir()
    if inst:
        return os.path.join(inst, "figures")
    return os.environ.get("QRAFTED_FIGURES") or os.path.join(os.path.dirname(os.path.abspath(db.DB_PATH)), "figures")


def capabilities():
    return {"compress": importlib.util.find_spec("PIL") is not None}


def _sniff(data):
    if data[:4] == b"\x89PNG":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def prepare_image(data):
    """Check an image and compress it. Returns (bytes, ext, width, height)."""
    if not data or len(data) > MAX_UPLOAD:
        raise engine.EngineError("The figure must be an image of at most %d MB." % (MAX_UPLOAD // 1048576))
    ext = _sniff(data)
    if not ext:
        raise engine.EngineError("A figure must be a PNG, JPEG or WebP image.")
    width = height = 0
    if capabilities()["compress"]:
        from PIL import Image, ImageOps
        Image.MAX_IMAGE_PIXELS = 60_000_000
        try:
            img = Image.open(io.BytesIO(data))
            img.load()
        except Exception:
            raise engine.EngineError("That image could not be read. It may be damaged.")
        img = ImageOps.exif_transpose(img)  # phone photos carry their rotation in metadata
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            rgba = img.convert("RGBA")
            flat = Image.new("RGB", rgba.size, "white")  # transparent areas must not turn black in a JPEG
            flat.paste(rgba, mask=rgba.split()[-1])
            img = flat
        else:
            img = img.convert("RGB")
        img.thumbnail((MAX_SIDE, MAX_SIDE))
        probe = img.copy()
        probe.thumbnail((400, 400))
        buf = io.BytesIO()
        if probe.getcolors(LINE_ART_COLOURS) is not None:  # a drawing: lossless, so lines and labels stay crisp
            img.save(buf, "PNG", optimize=True)
            ext = "png"
        else:
            img.save(buf, "JPEG", quality=JPEG_QUALITY, optimize=True)
            ext = "jpg"
        data, (width, height) = buf.getvalue(), img.size
    return data, ext, width, height


def store_figure(conn, ws_id, data):
    """Check an image, compress it, and file it. Returns the new figure id."""
    data, ext, width, height = prepare_image(data)
    cur = conn.execute("INSERT INTO figures (workspace_id, ext, width, height) VALUES (?, ?, ?, ?)",
                       (ws_id, ext, width, height))
    path = file_path(ws_id, cur.lastrowid, ext)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    return cur.lastrowid


def set_scale(conn, fig_id, scale):
    """How wide the figure shows: 10 to 100 percent of the text width (0 = the default)."""
    try:
        scale = int(scale)
    except (TypeError, ValueError):
        raise engine.EngineError("The width is a percentage from 10 to 100.")
    if scale and not 10 <= scale <= 100:
        raise engine.EngineError("The width is a percentage from 10 to 100.")
    conn.execute("UPDATE figures SET scale = ? WHERE id = ?", (scale, int(fig_id)))
    return scale


def set_whole(conn, fig_id, whole):
    """Mark the figure as the whole question as printed (it then shows alone, across the full width), or not."""
    whole = 1 if whole else 0
    conn.execute("UPDATE figures SET whole = ? WHERE id = ?", (whole, int(fig_id)))
    return bool(whole)


def move_figure(conn, fig_id, ws_id):
    """Hand a figure to another workspace (a question read in one bank and saved in another). Its file moves too."""
    row = conn.execute("SELECT * FROM figures WHERE id = ?", (int(fig_id),)).fetchone()
    if not row or row["workspace_id"] == int(ws_id):
        return
    old, new = file_path(row["workspace_id"], row["id"], row["ext"]), file_path(ws_id, row["id"], row["ext"])
    os.makedirs(os.path.dirname(new), exist_ok=True)
    if os.path.isfile(old):
        os.replace(old, new)
    conn.execute("UPDATE figures SET workspace_id = ? WHERE id = ?", (int(ws_id), row["id"]))


def file_path(ws_id, fig_id, ext):
    return os.path.join(figures_root(), str(int(ws_id)), f"{int(fig_id)}.{ext}")


def figure_file(conn, fig_id):
    """(path, mime, workspace_id) for a stored figure, or None."""
    row = conn.execute("SELECT * FROM figures WHERE id = ?", (fig_id,)).fetchone()
    if not row:
        return None
    path = file_path(row["workspace_id"], row["id"], row["ext"])
    if not os.path.isfile(path):
        return None
    return path, {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}[row["ext"]], row["workspace_id"]


def check_owned(conn, fig_id, ws_id):
    """A figure may only be attached to questions of the workspace that owns it."""
    if fig_id in (None, "", 0):
        return None
    try:
        fig_id = int(fig_id)
    except (TypeError, ValueError):
        raise engine.EngineError("That figure is not valid.")
    if not conn.execute("SELECT 1 FROM figures WHERE id = ? AND workspace_id = ?", (fig_id, ws_id)).fetchone():
        raise engine.EngineError("That figure is not available in this workspace.")
    return fig_id


def purge_orphans(conn, min_age_days=2):
    """Delete figures no bank question, pending upload or finalized paper still refers to."""
    import json
    used = {r[0] for r in conn.execute("SELECT figure_id FROM questions WHERE figure_id IS NOT NULL")}
    used |= {r[0] for r in conn.execute("SELECT solution_figure_id FROM questions WHERE solution_figure_id IS NOT NULL")}
    used |= {r[0] for r in conn.execute("SELECT figure_id FROM passages WHERE figure_id IS NOT NULL")}
    used |= {r[0] for r in conn.execute("SELECT figure_id FROM paper_snapshot_figures")}
    # figures placed inside the text: [[fig:<id>|<width>]] in a question, its options or solution, or a paragraph
    for r in conn.execute("SELECT text || opt_a || opt_b || opt_c || opt_d || solution || extra FROM questions "
                          "WHERE (text || opt_a || opt_b || opt_c || opt_d || solution || extra) LIKE '%[[fig:%'"):
        used |= {int(x) for x in INLINE.findall(r[0])}
    for r in conn.execute("SELECT text FROM passages WHERE text LIKE '%[[fig:%'"):
        used |= {int(x) for x in INLINE.findall(r[0])}
    for r in conn.execute("SELECT data FROM staged_questions WHERE status = 'pending'"):
        data = json.loads(r[0])
        used |= {data.get(k) for k in ("figure_id", "solution_figure_id") if data.get(k)}
        used |= {int(x) for x in INLINE.findall(r[0])}
    cutoff = time.time() - min_age_days * 86400
    removed = 0
    for r in conn.execute("SELECT id, workspace_id, ext, created_at FROM figures").fetchall():
        if r["id"] in used or r["created_at"] > cutoff:
            continue
        try:
            os.remove(file_path(r["workspace_id"], r["id"], r["ext"]))
        except OSError:
            pass
        conn.execute("DELETE FROM figures WHERE id = ?", (r["id"],))
        removed += 1
    return removed


# ----------------------------------------------------------------------------------------------
# Papers that print each question as one picture (NTA's JEE Main and NEET): the question's words are read as text,
# so only the drawing part of the picture is kept. Lines of text are bands packed with letter shapes across most of
# the width; wires, plots and the few labels inside a diagram are not. Unsure means unchanged.
# ----------------------------------------------------------------------------------------------

def _bands(dark, width, height):
    """Horizontal bands of rows that hold ink: [(top, bottom)] (gaps of one blank row are bridged)."""
    rows = [any(dark[y * width + x] for x in range(width)) for y in range(height)]
    out, start, blank = [], None, 0
    for y, ink in enumerate(rows + [False, False]):
        if ink:
            if start is None:
                start = y
            blank = 0
        elif start is not None:
            blank += 1
            if blank > 1:
                out.append((start, y - blank))
                start, blank = None, 0
    return out


def _texty(dark, width, top, bottom):
    """A line of text: ink spread over most of the width, broken into many small pieces (letters)."""
    if bottom - top < 4:
        return False  # a rule or a wire
    cols = [any(dark[y * width + x] for y in range(top, bottom + 1)) for x in range(width)]
    first = next((i for i, c in enumerate(cols) if c), None)
    if first is None:
        return False
    last = width - 1 - next(i for i, c in enumerate(reversed(cols)) if c)
    pieces = sum(1 for i in range(first, last + 1) if cols[i] and (i == first or not cols[i - 1]))
    gaps = [n for n in _runs(cols[first:last + 1], False)]
    wide_gap = max(gaps) if gaps else 0
    span = last - first + 1
    # text: a piece (a letter or a short word) every 22 px or so, at least 6 of them, and no wide gap. The last line of
    # a sentence may be short, so the length of the line does not count. A wire is one long piece; labels in a diagram
    # are few and far apart.
    return pieces >= 6 and pieces >= span / 22 and wide_gap <= max(30, 0.08 * width) and bottom - top <= 60


def _runs(values, which):
    n = 0
    for v in values:
        if v == which:
            n += 1
        elif n:
            yield n
            n = 0
    if n:
        yield n


def crop_to_diagram(data):
    """(bytes, kept width share) for a question picture: the drawing without the lines of text above and below it.
    Returns (data, 1.0) unchanged when there is no text to remove, or when what is left would be too small to trust."""
    if not capabilities()["compress"]:
        return data, 1.0
    from PIL import Image
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception:
        return data, 1.0
    rgb = img.convert("RGBA")
    flat = Image.new("RGB", rgb.size, "white")
    flat.paste(rgb, mask=rgb.split()[-1])
    gray = flat.convert("L")
    width, height = gray.size
    if width < 60 or height < 40:
        return data, 1.0
    values = list(gray.get_flattened_data() if hasattr(gray, "get_flattened_data") else gray.getdata())
    edge = 3  # marks touching the very edge (a frame, a scanned border, rounded corners) are not content
    dark = [v < 150 and edge <= i % width < width - edge and edge <= i // width < height - edge for i, v in enumerate(values)]
    bands = _bands(dark, width, height)
    if len(bands) < 2:
        return data, 1.0
    first, last = 0, len(bands) - 1
    while first <= last and _texty(dark, width, *bands[first]):
        first += 1
    while last >= first and _texty(dark, width, *bands[last]):
        last -= 1
    if first > last or (first == 0 and last == len(bands) - 1):
        return data, 1.0  # all text, or nothing to remove
    top, bottom = bands[first][0], bands[last][1]
    if bottom - top < 0.15 * height or bottom - top < 20:
        return data, 1.0
    cols = [x for x in range(width) if any(dark[y * width + x] for y in range(top, bottom + 1))]
    pad = 6
    box = (max(0, cols[0] - pad), max(0, top - pad), min(width, cols[-1] + pad + 1), min(height, bottom + pad + 1))
    out = io.BytesIO()
    flat.crop(box).save(out, "PNG", optimize=True)
    return out.getvalue(), (box[2] - box[0]) / width
