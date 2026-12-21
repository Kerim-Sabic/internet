"""Self-contained HTML renderer: same document model and chart primitives as the PDF.

No scripts, no remote assets (CSP forbids them), everything escaped. Print-ready A4.
"""
from __future__ import annotations

import os
from html import escape as _esc
from pathlib import Path

from . import charts as C

TONE = {"ok": "#1E7F55", "warn": "#9A6400", "crit": "#C42F3A", "muted": C.MUTED}


def e(s) -> str:
    return _esc(str(s), quote=True).replace("\n", "<br>")


def svg(chart) -> str:
    w, h, prims = chart
    out = [f'<svg class="chart" viewBox="0 0 {w:.1f} {h:.1f}" width="100%" role="img" '
           f'xmlns="http://www.w3.org/2000/svg">']
    for p in prims:
        k = p[0]
        if k == "rect":
            _, x, y, rw, rh, fill, stroke = p
            s = f' stroke="{e(stroke)}" stroke-width="0.5"' if stroke else ""
            out.append(f'<rect x="{x:.2f}" y="{y:.2f}" width="{rw:.2f}" height="{rh:.2f}" fill="{e(fill)}"{s}/>')
        elif k == "line":
            _, x1, y1, x2, y2, color, width = p
            out.append(f'<line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" '
                       f'stroke="{e(color)}" stroke-width="{width}"/>')
        elif k == "poly":
            _, pts, color, width = p
            d = " ".join(f"{x:.2f},{y:.2f}" for x, y in pts)
            out.append(f'<polyline points="{d}" fill="none" stroke="{e(color)}" stroke-width="{width}" '
                       f'stroke-linejoin="round"/>')
        elif k == "text":
            _, x, y, text, size, color, anchor, bold = p
            wt = ' font-weight="600"' if bold else ""
            out.append(f'<text x="{x:.2f}" y="{y:.2f}" font-size="{size}" fill="{e(color)}" '
                       f'text-anchor="{e(anchor)}"{wt}>{e(text)}</text>')
        elif k == "tri":
            _, x, y, s, color = p
            out.append(f'<polygon points="{x - s / 2:.2f},{y - s:.2f} {x + s / 2:.2f},{y - s:.2f} {x:.2f},{y:.2f}" '
                       f'fill="{e(color)}"/>')
    out.append("</svg>")
    return "".join(out)


def blocks_html(blocks) -> str:
    out = []
    for b in blocks:
        k = b["t"]
        if k == "h1":
            out.append(f"<h2>{e(b['text'])}</h2>")
        elif k == "h2":
            out.append(f"<h3>{e(b['text'])}</h3>")
        elif k in ("p", "lead", "small"):
            out.append(f'<p class="{k}">{e(b["text"])}</p>')
        elif k == "kpis":
            out.append('<div class="kpis">')
            for item in b["items"]:
                out.append(f'<section class="kpi"><h4>{e(item["label"])}</h4>')
                for name, value, tone in item["rows"]:
                    out.append(f'<div class="kn">{e(name)}</div>'
                               f'<div class="kv" style="color:{TONE.get(tone, C.INK)}">{e(value)}</div>')
                if item.get("foot"):
                    out.append(f'<div class="kf">{e(item["foot"])}</div>')
                out.append("</section>")
            out.append("</div>")
        elif k == "table":
            if not b["rows"]:
                continue
            align = (b.get("align") or "").ljust(len(b["head"]), "l")
            cls = ' class="sm"' if b.get("small") or len(b["head"]) > 8 else ""
            out.append(f"<table{cls}><thead><tr>")
            out += [f'<th class="{"r" if align[i] == "r" else ""}">{e(h)}</th>' for i, h in enumerate(b["head"])]
            out.append("</tr></thead><tbody>")
            for r in b["rows"]:
                out.append("<tr>" + "".join(f'<td class="{"r" if align[i] == "r" else ""}">{e(v)}</td>'
                                            for i, v in enumerate(r)) + "</tr>")
            out.append("</tbody></table>")
            if b.get("note"):
                out.append(f'<p class="small">{e(b["note"])}</p>')
        elif k == "bullets":
            out.append("<ul>" + "".join(f"<li>{e(i)}</li>" for i in b["items"]) + "</ul>")
        elif k == "note":
            out.append(f'<p class="note {e(b.get("tone", "info"))}">{e(b["text"])}</p>')
        elif k == "chart":
            out.append(f'<figure>{svg(b["chart"])}</figure>')
        elif k == "break":
            out.append('<div class="pb"></div>')
        elif k == "keep":
            out.append(f'<div class="keep">{blocks_html(b["blocks"])}</div>')
    return "\n".join(out)


CSS = """
:root{color-scheme:light}
*{box-sizing:border-box}
html{background:#E9EDF2}
body{margin:0;font-family:"Segoe UI",system-ui,-apple-system,"Helvetica Neue",Arial,sans-serif;color:#141C28;
font-size:13px;line-height:1.45;-webkit-print-color-adjust:exact;print-color-adjust:exact}
main{max-width:794px;margin:24px auto;background:#fff;padding:44px 52px 40px;border-radius:6px;
box-shadow:0 1px 3px rgba(20,28,40,.12)}
.kicker{display:flex;align-items:center;gap:8px;font-size:10px;font-weight:600;letter-spacing:.08em;color:#5B6678}
.kicker:before{content:"";display:block;width:34px;height:3px;background:#4CC9D9}
h1{font-size:30px;line-height:1.15;font-weight:600;margin:14px 0 4px;letter-spacing:-.01em}
.sub{color:#5B6678;font-size:14px;margin:0 0 12px}
.meta{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;padding-bottom:10px;border-bottom:1.2px solid #141C28;
margin-bottom:14px}
.meta dt{font-size:9.5px;font-weight:600;color:#5B6678;text-transform:uppercase;letter-spacing:.04em}
.meta dd{margin:0;font-size:12px}
h2{font-size:20px;font-weight:600;margin:26px 0 10px}
h3{font-size:14px;font-weight:600;margin:20px 0 7px;color:#1B2A3F}
p{margin:0 0 8px}
p.lead{font-size:17px;font-weight:600;line-height:1.35;margin:4px 0 14px}
p.small{font-size:11px;color:#5B6678}
p.note{background:#F1FAFB;border-left:3px solid #4CC9D9;padding:8px 12px;border-radius:0 6px 6px 0}
p.note.warn{background:#FFF8EC;border-left-color:#F5B84B}
.kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:6px 0 10px}
.kpi{background:#F4F7FB;border-top:2px solid #4CC9D9;border-radius:0 0 6px 6px;padding:10px 12px}
.kpi h4{margin:0 0 4px;font-size:9.5px;font-weight:600;color:#5B6678;text-transform:uppercase;letter-spacing:.04em}
.kn{font-size:10.5px;color:#5B6678}.kv{font-size:18px;font-weight:600;line-height:1.25;margin-bottom:3px}
.kf{font-size:9.5px;color:#8A95A6}
table{width:100%;border-collapse:collapse;font-size:11px;margin:4px 0 12px}
table.sm{font-size:10px}
th{font-size:10px;font-weight:600;color:#5B6678;text-align:left;border-bottom:1.1px solid #141C28;padding:4px 5px;
vertical-align:bottom}
td{padding:4px 5px;border-bottom:.5px solid #D5DCE6;vertical-align:top}
tbody tr:nth-child(even) td{background:#F7F9FC}
.r{text-align:right;font-variant-numeric:tabular-nums}
ul{margin:0 0 8px;padding-left:18px}li{margin-bottom:4px}
figure{margin:6px 0 12px}
.chart text{font-family:"Segoe UI",system-ui,sans-serif}
footer{margin-top:24px;padding-top:8px;border-top:.5px solid #D5DCE6;font-size:10px;color:#8A95A6}
.keep{break-inside:avoid}
@media (max-width:700px){main{margin:0;padding:22px 16px;border-radius:0}.kpis{grid-template-columns:1fr 1fr}
.meta{grid-template-columns:1fr}table{display:block;overflow-x:auto}}
@media print{html{background:#fff}main{margin:0;max-width:none;box-shadow:none;padding:0}.pb{break-after:page}
table{break-inside:auto}tr{break-inside:avoid}thead{display:table-header-group}}
@page{size:A4;margin:16mm 18mm}
"""


def render(doc: dict, path: Path) -> None:
    meta = "".join(f"<div><dt>{e(k)}</dt><dd>{e(v)}</dd></div>" for k, v in doc["meta"])
    html = f"""<!doctype html>
<html lang="{e(doc['lang'])}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:">
<meta name="referrer" content="no-referrer">
<title>{e(doc['title'])}</title>
<style>{CSS}</style>
</head>
<body><main>
<div class="kicker">VERA NOC</div>
<h1>{e(doc['title'])}</h1>
<p class="sub">{e(doc['subtitle'])}</p>
<dl class="meta">{meta}</dl>
{blocks_html(doc['blocks'])}
<footer>{e(doc['footer'])}</footer>
</main></body></html>
"""
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_text(html, encoding="utf-8", newline="\n")
    os.replace(tmp, path)
