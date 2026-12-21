"""Local, private VERA NOC reports.

generate(db, output_dir, start_ms, end_ms, *, report, fmt, language, site, record_id) -> Path

* report: management | technical | hourly | weekly | incident | isp | intervention | staff
* fmt: pdf | html (private, human-readable, may contain recorded notes)
         csv | json | zip (sanitized: fixed schema, numbers and fixed enumerations only)
* language: en | bs (Bosnian, Latin script, ijekavian)

Runs offline, writes one file atomically into output_dir and returns its path. Nothing is
sent or shared. Uses only the public Database API (rollups, iter_samples, records).
"""
from __future__ import annotations

import time
from pathlib import Path

from . import build, export
from .export import SanitizeError
from .text import Text

REPORTS = tuple(build.BUILDERS)
FORMATS = ("pdf", "html", "csv", "json", "zip")
MAX_RANGE_MS = 400 * 86_400_000

__all__ = ["generate", "REPORTS", "FORMATS", "ReportError", "SanitizeError"]


class ReportError(ValueError):
    pass


def _trading() -> tuple[int, int]:
    try:
        from app.settings import DEFAULTS
        return int(DEFAULTS["trading_start"]), int(DEFAULTS["trading_end"])
    except Exception:
        return 12, 21


def filename(report: str, fmt: str, language: str, start_ms: int, end_ms: int) -> str:
    t = Text(language)
    a = t.local(start_ms).strftime("%Y%m%d-%H%M")
    b = t.local(end_ms).strftime("%Y%m%d-%H%M")
    tag = "sanitized" if fmt in ("csv", "json", "zip") else "private"
    return f"vera-noc_{report}_{language}_{a}_{b}_{tag}.{fmt}"


def generate(db, output_dir: Path, start_ms: int, end_ms: int, *, report: str = "management",
             fmt: str = "pdf", language: str = "en", site: str = "Vera Italia",
             record_id: str | None = None, trading_hours: tuple[int, int] | None = None,
             now_ms: int | None = None) -> Path:
    if report not in REPORTS:
        raise ReportError(f"report must be one of {', '.join(REPORTS)}")
    if fmt not in FORMATS:
        raise ReportError(f"fmt must be one of {', '.join(FORMATS)}")
    if language not in ("en", "bs"):
        raise ReportError("language must be 'en' or 'bs'")
    for v in (start_ms, end_ms):
        if isinstance(v, bool) or not isinstance(v, int):
            raise ReportError("start_ms and end_ms must be integer UTC milliseconds")
    if not 0 <= start_ms < end_ms or end_ms - start_ms > MAX_RANGE_MS:
        raise ReportError("invalid time range (start < end, at most 400 days)")
    if record_id is not None and (not isinstance(record_id, str) or len(record_id) > 128):
        raise ReportError("record_id must be a short string")
    trading = trading_hours or _trading()
    if not (0 <= trading[0] < trading[1] <= 24):
        raise ReportError("trading_hours must be (open, close) hours with open < close")
    now = now_ms if now_ms is not None else time.time_ns() // 1_000_000
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / filename(report, fmt, language, start_ms, end_ms)
    c = build.Ctx(db, start_ms, end_ms, language, site, record_id, trading, now)
    if fmt in ("csv", "json", "zip"):
        export.write(c, report, fmt, path, now)
        return path
    doc = build.BUILDERS[report](c)
    doc["page_label"] = c.t("page")
    if fmt == "pdf":
        from . import pdf
        pdf.render(doc, path)
    else:
        from . import html
        html.render(doc, path)
    return path
