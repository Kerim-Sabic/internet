"""PDF renderer (reportlab Platypus) with embedded local Segoe UI.

Fonts are read from the local Windows font folder and subset-embedded in the PDF, so the
file prints the same everywhere and Bosnian letters (č ć đ š ž) render correctly. Off
Windows, reportlab's bundled Bitstream Vera (which has these glyphs) is used instead.
"""
from __future__ import annotations

import os
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.graphics.shapes import Drawing, Line, Polygon, PolyLine, Rect, String
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (BaseDocTemplate, Flowable, Frame, KeepTogether, PageBreak,
                                PageTemplate, Paragraph, Spacer, Table, TableStyle)

from . import charts as C

MARGIN = 51.0
_FONTS: dict[str, str] | None = None


class FontError(RuntimeError):
    pass


def fonts() -> dict[str, str]:
    """Register and return {'regular','bold','semibold','italic','mono'} font names."""
    global _FONTS
    if _FONTS is not None:
        return _FONTS
    win = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    import reportlab
    rl = Path(reportlab.__file__).parent / "fonts"
    candidates = {
        "regular": [win / "segoeui.ttf", rl / "Vera.ttf"],
        "bold": [win / "segoeuib.ttf", rl / "VeraBd.ttf"],
        "semibold": [win / "seguisb.ttf", win / "segoeuib.ttf", rl / "VeraBd.ttf"],
        "italic": [win / "segoeuii.ttf", rl / "VeraIt.ttf"],
        "mono": [win / "consola.ttf", rl / "Vera.ttf"],
    }
    out = {}
    for role, paths in candidates.items():
        for p in paths:
            if p.is_file():
                name = f"VN-{role}-{p.stem}"
                try:
                    if name not in pdfmetrics.getRegisteredFontNames():
                        font = TTFont(name, str(p))
                        missing = [ch for ch in "čćđšžČĆĐŠŽ–·" if ord(ch) not in font.face.charToGlyph]
                        if missing:
                            continue
                        pdfmetrics.registerFont(font)
                    out[role] = name
                    break
                except Exception:   # unreadable font file: try the next candidate
                    continue
        if role not in out:
            raise FontError("No local font with Bosnian Latin glyphs was found.")
    pdfmetrics.registerFontFamily(out["regular"], normal=out["regular"], bold=out["bold"],
                                  italic=out["italic"], boldItalic=out["bold"])
    _FONTS = out
    return out


def _hex(c: str):
    return colors.HexColor(c)


def drawing(chart) -> Drawing:
    w, h, prims = chart
    f = fonts()
    d = Drawing(w, h)
    for p in prims:
        k = p[0]
        if k == "rect":
            _, x, y, rw, rh, fill, stroke = p
            d.add(Rect(x, h - y - rh, rw, rh, fillColor=_hex(fill),
                       strokeColor=_hex(stroke) if stroke else None, strokeWidth=0.5 if stroke else 0))
        elif k == "line":
            _, x1, y1, x2, y2, color, width = p
            d.add(Line(x1, h - y1, x2, h - y2, strokeColor=_hex(color), strokeWidth=width))
        elif k == "poly":
            _, pts, color, width = p
            flat = [v for x, y in pts for v in (x, h - y)]
            d.add(PolyLine(flat, strokeColor=_hex(color), strokeWidth=width, strokeLineJoin=1))
        elif k == "text":
            _, x, y, text, size, color, anchor, bold = p
            d.add(String(x, h - y, text, fontName=f["semibold" if bold else "regular"], fontSize=size,
                         fillColor=_hex(color), textAnchor=anchor))
        elif k == "tri":
            _, x, y, s, color = p
            d.add(Polygon([x - s / 2, h - (y - s), x + s / 2, h - (y - s), x, h - y],
                          fillColor=_hex(color), strokeColor=None))
    return d


def styles() -> dict[str, ParagraphStyle]:
    f = fonts()
    ink, muted = _hex(C.INK), _hex(C.MUTED)
    base = ParagraphStyle("body", fontName=f["regular"], fontSize=9.4, leading=13.2, textColor=ink,
                          alignment=TA_LEFT, spaceAfter=5)
    return {
        "body": base,
        "lead": ParagraphStyle("lead", parent=base, fontName=f["semibold"], fontSize=13, leading=17.5,
                               spaceAfter=10),
        "small": ParagraphStyle("small", parent=base, fontSize=8, leading=11, textColor=muted),
        "h1": ParagraphStyle("h1", parent=base, fontName=f["semibold"], fontSize=15.5, leading=20,
                             spaceBefore=6, spaceAfter=8, keepWithNext=1),
        "h2": ParagraphStyle("h2", parent=base, fontName=f["semibold"], fontSize=10.5, leading=14,
                             spaceBefore=12, spaceAfter=5, textColor=_hex("#1B2A3F"), keepWithNext=1),
        "cell": ParagraphStyle("cell", parent=base, fontSize=8, leading=10.2, spaceAfter=0),
        "cellsm": ParagraphStyle("cellsm", parent=base, fontSize=7.1, leading=9, spaceAfter=0),
        "head": ParagraphStyle("head", parent=base, fontName=f["semibold"], fontSize=7.4, leading=9.2,
                               textColor=muted, spaceAfter=0),
        "bullet": ParagraphStyle("bullet", parent=base, leftIndent=11, bulletIndent=0, spaceAfter=3.5),
        "kpi_label": ParagraphStyle("kl", parent=base, fontName=f["semibold"], fontSize=7.4, leading=9.5,
                                    textColor=muted, spaceAfter=3),
        "kpi_name": ParagraphStyle("kn", parent=base, fontSize=7.8, leading=10, textColor=muted, spaceAfter=0),
        "kpi_value": ParagraphStyle("kv", parent=base, fontName=f["semibold"], fontSize=13, leading=16,
                                    spaceAfter=2),
        "kpi_foot": ParagraphStyle("kf", parent=base, fontSize=7, leading=9, textColor=_hex(C.FAINT),
                                   spaceAfter=0),
    }


TONE = {"ok": "#1E7F55", "warn": "#9A6400", "crit": "#C42F3A", "muted": C.MUTED, None: C.INK}


def P(text: str, style) -> Paragraph:
    return Paragraph(escape(str(text)).replace("\n", "<br/>"), style)


class Rule(Flowable):
    def __init__(self, width, color=C.RULE, thick=0.6, space=4):
        super().__init__()
        self.width, self.color, self.thick, self.space = width, color, thick, space

    def wrap(self, aw, ah):
        return self.width, self.space * 2

    def draw(self):
        self.canv.setStrokeColor(_hex(self.color))
        self.canv.setLineWidth(self.thick)
        self.canv.line(0, self.space, self.width, self.space)


def kpi_table(block, st, width):
    cells = []
    for item in block["items"]:
        inner = [P(item["label"].upper(), st["kpi_label"])]
        for name, value, tone in item["rows"]:
            inner.append(P(name, st["kpi_name"]))
            inner.append(Paragraph(f'<font color="{TONE.get(tone, C.INK)}">{escape(value)}</font>',
                                   st["kpi_value"]))
        if item.get("foot"):
            inner.append(P(item["foot"], st["kpi_foot"]))
        cells.append(inner)
    n = len(cells)
    gap = 8
    cw = (width - gap * (n - 1)) / n
    data, widths = [], []
    row = []
    for i, c in enumerate(cells):
        row.append(c)
        widths.append(cw)
        if i < n - 1:
            row.append("")
            widths.append(gap)
    data.append(row)
    t = Table(data, colWidths=widths)
    cmds = [("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 9),
            ("RIGHTPADDING", (0, 0), (-1, -1), 8), ("TOPPADDING", (0, 0), (-1, -1), 8),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]
    for i in range(0, len(widths), 2):
        cmds += [("BACKGROUND", (i, 0), (i, 0), _hex("#F4F7FB")),
                 ("LINEABOVE", (i, 0), (i, 0), 1.6, _hex(C.NET))]
    t.setStyle(TableStyle(cmds))
    return [t, Spacer(1, 6)]


def table(block, st, width):
    small = block.get("small") or len(block["head"]) > 8
    cs = st["cellsm"] if small else st["cell"]
    rel = block.get("widths") or [1] * len(block["head"])
    tot = sum(rel)
    widths = [width * r / tot for r in rel]
    align = (block.get("align") or "").ljust(len(widths), "l")
    data = [[P(h, st["head"]) for h in block["head"]]]
    for r in block["rows"]:
        row = []
        for i, v in enumerate(r):
            s = cs
            if align[i] == "r":
                s = ParagraphStyle(f"{cs.name}r", parent=cs, alignment=2)
            row.append(P(v, s))
        data.append(row)
    t = Table(data, colWidths=widths, repeatRows=1)
    cmds = [("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ("LINEBELOW", (0, 0), (-1, 0), 0.8, _hex(C.INK)),
            ("LINEBELOW", (0, 1), (-1, -1), 0.3, _hex(C.RULE))]
    for i in range(1, len(data)):
        if i % 2 == 0:
            cmds.append(("BACKGROUND", (0, i), (-1, i), _hex("#F7F9FC")))
    t.setStyle(TableStyle(cmds))
    out = [t, Spacer(1, 3 if block.get("note") else 6)]
    if block.get("note"):
        out += [P(block["note"], st["small"]), Spacer(1, 3)]
    return out


def note(block, st, width):
    color = C.NET if block.get("tone") != "warn" else C.WARN
    t = Table([[P(block["text"], st["body"])]], colWidths=[width])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), _hex("#F1FAFB" if color == C.NET else "#FFF8EC")),
                           ("LINEBEFORE", (0, 0), (0, -1), 2.2, _hex(color)),
                           ("LEFTPADDING", (0, 0), (-1, -1), 10), ("TOPPADDING", (0, 0), (-1, -1), 6),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    return [t, Spacer(1, 6)]


def flow(blocks, st, width) -> list:
    out: list = []
    for b in blocks:
        k = b["t"]
        if k in ("p", "lead", "small", "h1", "h2"):
            out.append(P(b["text"], st["body" if k == "p" else k]))
        elif k == "kpis":
            out += kpi_table(b, st, width)
        elif k == "table":
            if b["rows"]:
                out += table(b, st, width)
        elif k == "bullets":
            for item in b["items"]:
                out.append(Paragraph(escape(str(item)), st["bullet"], bulletText="•"))
        elif k == "note":
            out += note(b, st, width)
        elif k == "chart":
            out += [drawing(b["chart"]), Spacer(1, 8)]
        elif k == "break":
            out.append(PageBreak())
        elif k == "keep":
            out.append(KeepTogether(flow(b["blocks"], st, width)))
    return out


def render(doc: dict, path: Path) -> None:
    f = fonts()
    st = styles()
    width = A4[0] - 2 * MARGIN

    def first(canv, d):
        canv.saveState()
        canv.setFillColor(_hex(C.NET))
        canv.rect(MARGIN, A4[1] - 30, 34, 3, stroke=0, fill=1)
        canv.setFont(f["semibold"], 7.6)
        canv.setFillColor(_hex(C.MUTED))
        canv.drawString(MARGIN + 42, A4[1] - 30, "VERA NOC")
        footer(canv, d)
        canv.restoreState()

    def later(canv, d):
        canv.saveState()
        canv.setFont(f["regular"], 7.4)
        canv.setFillColor(_hex(C.MUTED))
        canv.drawString(MARGIN, A4[1] - 30, f"{doc['title']} · {doc['site']}")
        canv.drawRightString(A4[0] - MARGIN, A4[1] - 30, doc["subtitle"])
        canv.setStrokeColor(_hex(C.RULE))
        canv.setLineWidth(0.5)
        canv.line(MARGIN, A4[1] - 35, A4[0] - MARGIN, A4[1] - 35)
        footer(canv, d)
        canv.restoreState()

    def footer(canv, d):
        canv.setFont(f["regular"], 7)
        canv.setFillColor(_hex(C.FAINT))
        canv.drawString(MARGIN, 26, doc["footer"])
        canv.drawRightString(A4[0] - MARGIN, 26, f"{doc['page_label']} {d.page}")

    frame = Frame(MARGIN, 44, width, A4[1] - 44 - 46, id="f", leftPadding=0, rightPadding=0,
                  topPadding=0, bottomPadding=0)
    tmp = path.with_suffix(path.suffix + ".part")
    d = BaseDocTemplate(str(tmp), pagesize=A4, leftMargin=MARGIN, rightMargin=MARGIN, topMargin=46,
                        bottomMargin=44, title=doc["title"], author="VERA NOC", subject=doc["subtitle"],
                        creator="VERA NOC (local)", producer="VERA NOC", invariant=1,
                        pageTemplates=[PageTemplate("first", [frame], onPage=first, autoNextPageTemplate="later"),
                                       PageTemplate("later", [frame], onPage=later)])
    story: list = [Spacer(1, 6),
                   Paragraph(escape(doc["title"]), ParagraphStyle("t", parent=st["h1"], fontSize=24, leading=29,
                                                                  spaceAfter=3)),
                   P(doc["subtitle"], ParagraphStyle("st", parent=st["body"], fontSize=10.5, textColor=_hex(C.MUTED),
                                                     spaceAfter=6))]
    meta = Table([[P(k.upper(), st["head"]) for k, _ in doc["meta"]],
                  [P(v, st["cell"]) for _, v in doc["meta"]]], colWidths=[width / len(doc["meta"])] * len(doc["meta"]))
    meta.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 1),
                              ("BOTTOMPADDING", (0, 0), (-1, -1), 1)]))
    story += [meta, Rule(width, C.INK, 0.8, 6)]
    story += flow(doc["blocks"], st, width)
    d.build(story)
    os.replace(tmp, path)
