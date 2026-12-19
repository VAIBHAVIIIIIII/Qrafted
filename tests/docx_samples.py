"""Build small .docx files for the tests with the standard library only (no python-docx)."""
import io
import zipfile

NS = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
      'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" '
      'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
      'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
      'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
      'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"')


def run(text, vert=None):
    rpr = f'<w:rPr><w:vertAlign w:val="{vert}"/></w:rPr>' if vert else ""
    return f'<w:r>{rpr}<w:t xml:space="preserve">{text}</w:t></w:r>'


def para(*runs, num=None, lvl=0):
    ppr = f'<w:pPr><w:numPr><w:ilvl w:val="{lvl}"/><w:numId w:val="{num}"/></w:numPr></w:pPr>' if num else ""
    return f"<w:p>{ppr}{''.join(runs)}</w:p>"


def frac(a, b):
    return (f'<m:oMath><m:f><m:num><m:r><m:t>{a}</m:t></m:r></m:num><m:den><m:r><m:t>{b}</m:t></m:r></m:den></m:f>'
            '</m:oMath>')


def picture(rid):
    return (f'<w:r><w:drawing><wp:inline><a:graphic><a:graphicData><pic:pic><pic:blipFill><a:blip r:embed="{rid}"/>'
            '</pic:blipFill></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>')


NUMBERING = ('<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
             '<w:abstractNum w:abstractNumId="0">'
             '<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1."/></w:lvl>'
             '<w:lvl w:ilvl="1"><w:start w:val="1"/><w:numFmt w:val="lowerLetter"/><w:lvlText w:val="(%2)"/></w:lvl>'
             '</w:abstractNum><w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>')


def build(paragraphs, images=None):
    """paragraphs: XML strings; images: {rid: bytes}. Returns the .docx bytes."""
    images = images or {}
    rels = "".join(f'<Relationship Id="{rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
                   f'Target="media/{rid}.png"/>' for rid in images)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        # a complete package (content types and the root relationship), so LibreOffice opens it like a real Word file
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/>'
                   '<Override PartName="/word/document.xml" '
                   'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                   '<Override PartName="/word/numbering.xml" '
                   'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/></Types>')
        z.writestr("_rels/.rels", '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
                   'Target="word/document.xml"/></Relationships>')
        z.writestr("word/document.xml", f'<?xml version="1.0"?><w:document {NS}><w:body>{"".join(paragraphs)}</w:body></w:document>')
        z.writestr("word/numbering.xml", NUMBERING)
        z.writestr("word/_rels/document.xml.rels",
                   f'<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{rels}'
            '<Relationship Id="rIdNum" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering" '
            'Target="numbering.xml"/></Relationships>')
        for rid, data in images.items():
            z.writestr(f"word/media/{rid}.png", data)
    return buf.getvalue()


def sample(png):
    """Two auto-numbered questions with lettered options, an equation, a superscript, a figure, and a solution
    picture in a solutions section."""
    return build([
        para(run("A block slides "), picture("rIdFig"), run(" down the incline shown. Its acceleration is "), frac("g", "2"), run(" when"), num=1),
        para(run("the incline is smooth"), num=1, lvl=1),
        para(run("the incline is rough"), num=1, lvl=1),
        para(run("the block is at rest"), num=1, lvl=1),
        para(run("none of these"), num=1, lvl=1),
        para(run("Answer: (a)")),
        para(run("Find the value of x"), run("2", "superscript"), run(" when x = 3."), num=1),
        para(run("Answer Key")),
        para(run("1. (a)   2. 9")),
        para(run("Solutions")),
        para(run("2. x"), run("2", "superscript"), run(" = 9.")),
        para(picture("rIdSol")),
    ], {"rIdFig": png, "rIdSol": png})
