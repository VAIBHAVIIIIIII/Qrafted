"""Reading and writing a plain spreadsheet without any outside library: CSV text, or an Excel .xlsx file (a zip of
XML parts). Only what a schedule sheet needs: the first sheet's cell values as text, and a small workbook to download."""
import csv
import io
import re
import zipfile
from datetime import date, timedelta
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
      "pr": "http://schemas.openxmlformats.org/package/2006/relationships"}
MAX_ROWS = 2000


class SheetError(ValueError):
    pass


def _col(ref):
    """'C7' -> 2 (column index from 0)."""
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group(0):
        n = n * 26 + ord(ch) - 64
    return n - 1


def _number_text(text):
    try:
        x = float(text)
    except ValueError:
        return text
    return str(int(x)) if x == int(x) else text


def read_xlsx(data):
    """The first sheet of an .xlsx file as a list of rows (lists of strings). Dates stay as Excel serial numbers
    (see excel_date); numbers that are whole come back without '.0'."""
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        names = set(z.namelist())
        shared = []
        if "xl/sharedStrings.xml" in names:
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", NS):
                shared.append("".join(t.text or "" for t in si.iter("{%s}t" % NS["m"])))
        book = ET.fromstring(z.read("xl/workbook.xml"))
        first = book.find("m:sheets/m:sheet", NS)
        rid = first.get("{%s}id" % NS["r"])
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        target = next(r.get("Target") for r in rels.findall("pr:Relationship", NS) if r.get("Id") == rid)
        path = target.lstrip("/") if target.startswith("/") else "xl/" + target
        sheet = ET.fromstring(z.read(path))
    except (zipfile.BadZipFile, KeyError, StopIteration, ET.ParseError, AttributeError):
        raise SheetError("That Excel file could not be read. Save it again as .xlsx or as CSV and upload that.")
    rows = []
    for row in sheet.iter("{%s}row" % NS["m"]):
        cells = {}
        for c in row.findall("m:c", NS):
            kind, v = c.get("t"), c.find("m:v", NS)
            if kind == "s" and v is not None:
                text = shared[int(v.text)] if v.text and int(v.text) < len(shared) else ""
            elif kind == "inlineStr":
                text = "".join(t.text or "" for t in c.iter("{%s}t" % NS["m"]))
            elif v is not None and v.text is not None:
                text = v.text if kind in ("str", "e", "b") else _number_text(v.text)
            else:
                text = ""
            ref = c.get("r")
            cells[_col(ref) if ref else len(cells)] = text.strip()
        if cells:
            rows.append([cells.get(i, "") for i in range(max(cells) + 1)])
        if len(rows) > MAX_ROWS:
            raise SheetError(f"The sheet has more than {MAX_ROWS} rows. Upload a month or two at a time.")
    return rows


def read_csv(text):
    rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(str(text).lstrip("﻿")))]
    if len(rows) > MAX_ROWS:
        raise SheetError(f"The sheet has more than {MAX_ROWS} rows. Upload a month or two at a time.")
    return rows


def read_any(data):
    """Bytes of an .xlsx or a CSV file (told apart by the first bytes, since phones can drop the extension), or CSV text."""
    if isinstance(data, str):
        return read_csv(data)
    if data[:2] == b"PK":
        return read_xlsx(data)
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return read_csv(data.decode(enc))
        except UnicodeDecodeError:
            continue
    raise SheetError("That file is not a CSV or Excel sheet.")


def excel_date(text):
    """An Excel date serial number ('46037') as YYYY-MM-DD, or None when it is not one."""
    if re.fullmatch(r"\d{5}(\.\d+)?", text or ""):
        n = int(float(text))
        if 20000 < n < 80000:
            return (date(1899, 12, 30) + timedelta(days=n)).isoformat()
    return None


def _cell(ref, value):
    if value is None or value == "":
        return ""
    return f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{escape(str(value))}</t></is></c>'


def _ref(col, row):
    name = ""
    col += 1
    while col:
        col, rem = divmod(col - 1, 26)
        name = chr(65 + rem) + name
    return f"{name}{row}"


def write_xlsx(sheets):
    """sheets: [(title, rows, widths)] -> .xlsx bytes. Every cell is text; the first row of each sheet is bold."""
    out = io.BytesIO()
    z = zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED)
    z.writestr("[Content_Types].xml",
               '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
               '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
               '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
               '<Default Extension="xml" ContentType="application/xml"/>'
               '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
               '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
               + "".join(f'<Override PartName="/xl/worksheets/sheet{i + 1}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                         for i in range(len(sheets))) + "</Types>")
    z.writestr("_rels/.rels",
               '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
               '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
               '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
               "</Relationships>")
    z.writestr("xl/workbook.xml",
               '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
               '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
               'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
               + "".join(f'<sheet name="{escape(t[:31])}" sheetId="{i + 1}" r:id="rId{i + 1}"/>' for i, (t, _, _) in enumerate(sheets))
               + "</sheets></workbook>")
    z.writestr("xl/_rels/workbook.xml.rels",
               '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
               '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
               + "".join(f'<Relationship Id="rId{i + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
                         f'Target="worksheets/sheet{i + 1}.xml"/>' for i in range(len(sheets)))
               + f'<Relationship Id="rId{len(sheets) + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
               "</Relationships>")
    z.writestr("xl/styles.xml",
               '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
               '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
               '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
               '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
               '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
               '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
               '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
               '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs>'
               '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
               "</styleSheet>")
    for i, (_, rows, widths) in enumerate(sheets):
        cols = "".join(f'<col min="{j + 1}" max="{j + 1}" width="{w}" customWidth="1"/>' for j, w in enumerate(widths or []))
        body = []
        for r, row in enumerate(rows, start=1):
            cells = "".join(_cell(_ref(c, r), v) for c, v in enumerate(row))
            if r == 1:
                cells = cells.replace('t="inlineStr"', 's="1" t="inlineStr"')
            body.append(f'<row r="{r}">{cells}</row>')
        z.writestr(f"xl/worksheets/sheet{i + 1}.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                   '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
                   + (f"<cols>{cols}</cols>" if cols else "") + "<sheetData>" + "".join(body) + "</sheetData></worksheet>")
    z.close()
    return out.getvalue()
