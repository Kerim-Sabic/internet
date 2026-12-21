"""Shared helpers for operator-collected equipment evidence.

Nothing here talks to a network or to equipment.  Every value handled by this
package was read by a person from a vendor screen, a file the person chose, or
an optional local OCR pass that the person confirmed.
"""
from __future__ import annotations

import datetime as dt
import ipaddress
import re
import time
from zoneinfo import ZoneInfo

SITE_TZ = ZoneInfo("Europe/Sarajevo")
MAX_IMPORT_BYTES = 1_000_000      # largest pasted text / file accepted
MAX_NOTE = 240                    # characters kept from an operator note
MAX_COUNTER = 2 ** 64 - 1         # counters are non-negative integers below this

SOURCES = {
    "manual": "Manual entry",
    "paste": "Pasted from vendor web page",
    "csv": "CSV file",
    "ocr": "Screenshot, local OCR (operator reviewed)",
    "log": "Router log file",
}


def utc_ms() -> int:
    return time.time_ns() // 1_000_000


def local_dt(ms: int) -> dt.datetime:
    return dt.datetime.fromtimestamp(ms / 1000, SITE_TZ)


def local_text(ms: int | None, seconds: bool = True, date: bool = True) -> str:
    if ms is None:
        return "—"
    fmt = ("%d %b %Y " if date else "") + ("%H:%M:%S" if seconds else "%H:%M")
    return local_dt(ms).strftime(fmt)


def age_text(ms: int | float | None, precise: bool = True) -> str:
    """Compact human duration (non-negative); precise=False drops seconds past one minute."""
    if ms is None:
        return "—"
    s = int(abs(ms) // 1000)
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    if d:
        return f"{d} d {h} h"
    if h:
        return f"{h} h {m:02d} min"
    if m:
        return f"{m} min {s:02d} s" if precise else f"{m} min"
    return f"{s} s"


def relative_text(ms: int, ref_ms: int) -> str:
    diff = ms - ref_ms
    if diff == 0:
        return "at the same second"
    return f"{age_text(diff)} {'after' if diff > 0 else 'before'}"


_DT_PATTERNS = (
    (re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})[ T,]+(\d{1,2}):(\d{2})(?::(\d{2}))?"), "ymd"),
    (re.compile(r"^(\d{1,2})\.(\d{1,2})\.(\d{4})\.?[ T,]+(\d{1,2}):(\d{2})(?::(\d{2}))?"), "dmy"),
)


def parse_local_datetime(text: str) -> int | None:
    """Parse a timestamp; naive values are site-local (Europe/Sarajevo).

    Accepts ISO 8601 (with or without offset), 'YYYY-MM-DD HH:MM[:SS]',
    'YYYY/MM/DD HH:MM:SS' and 'DD.MM.YYYY HH:MM[:SS]'.  Also accepts a bare
    UTC millisecond integer.  Returns UTC milliseconds or None.
    """
    text = (text or "").strip()
    if not text:
        return None
    if re.fullmatch(r"\d{12,14}", text):
        return int(text)
    try:
        iso = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        if iso.tzinfo is None:
            iso = iso.replace(tzinfo=SITE_TZ)
        return int(iso.timestamp() * 1000)
    except ValueError:
        pass
    for pattern, order in _DT_PATTERNS:
        m = pattern.match(text)
        if not m:
            continue
        a, b, c, hh, mm, ss = m.groups()
        y, mo, d = (int(a), int(b), int(c)) if order == "ymd" else (int(c), int(b), int(a))
        try:
            value = dt.datetime(y, mo, d, int(hh), int(mm), int(ss or 0), tzinfo=SITE_TZ)
        except ValueError:
            return None
        return int(value.timestamp() * 1000)
    return None


def parse_count(text) -> int | None:
    """Exact non-negative integer counter from vendor text.

    Accepts thousands separators made of commas, spaces, apostrophes or
    dots in groups of three ('1,234,567', '1 234 567', '1.234.567').  Refuses
    decimals, negatives and anything ambiguous - counters are never rounded.
    """
    if text is None:
        return None
    if isinstance(text, bool):
        return None
    if isinstance(text, int):
        return text if 0 <= text <= MAX_COUNTER else None
    s = str(text).strip().replace(" ", " ").replace(" ", " ")
    if re.fullmatch(r"\d+", s):
        value = int(s)
    elif re.fullmatch(r"\d{1,3}(?:([,' .])\d{3})(?:\1\d{3})*", s):
        value = int(re.sub(r"[,' .]", "", s))
    else:
        return None
    return value if value <= MAX_COUNTER else None


def parse_number(text) -> float | None:
    """Decimal value such as '-19.20', '-19,20' or '45'.  None if not a number."""
    if text is None:
        return None
    m = re.search(r"[-+−]?\d+(?:[.,]\d+)?", str(text))
    if not m:
        return None
    value = float(m.group(0).replace("−", "-").replace(",", "."))
    return value


_UNITS = {"d": 86400, "day": 86400, "days": 86400, "dan": 86400, "dana": 86400,
          "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600, "sat": 3600, "sati": 3600, "sata": 3600,
          "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60, "minuta": 60, "minute(s)": 60,
          "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1, "sekundi": 1, "sekunde": 1}


def parse_duration(text: str) -> int | None:
    """Uptime-style durations to whole seconds.

    '3 days 4 hours 5 minutes 6 seconds', '3d 4h 5m 6s', '1 day, 02:03:04',
    '76:12:05', '12:05', '93784 s', '93784'.
    """
    if text is None:
        return None
    s = str(text).strip().lower().replace(",", " ")
    if not s:
        return None
    if re.fullmatch(r"\d+", s):
        return int(s)
    total = 0
    found = False
    clock = re.search(r"(\d+):(\d{2})(?::(\d{2}))?", s)
    if clock:
        a, b, c = clock.groups()
        total += int(a) * 3600 + int(b) * 60 + int(c) if c is not None else int(a) * 60 + int(b)
        s = s[:clock.start()] + " " + s[clock.end():]
        found = True
    for num, unit in re.findall(r"(\d+)\s*([a-z()]+)", s):
        if unit in _UNITS:
            total += int(num) * _UNITS[unit]
            found = True
        elif unit.rstrip("s") in _UNITS:
            total += int(num) * _UNITS[unit.rstrip("s")]
            found = True
    return total if found else None


# --- redaction -------------------------------------------------------------

_MAC = re.compile(r"\b[0-9A-Fa-f]{2}(?:[:-][0-9A-Fa-f]{2}){5}\b|\b[0-9A-Fa-f]{4}(?:\.[0-9A-Fa-f]{4}){2}\b")
_IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_IPV6 = re.compile(r"(?<![\w:])[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?:%\w+)?(?![\w:])")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
_LONGHEX = re.compile(r"\b(?=[0-9]*[A-Fa-f])[0-9A-Fa-f]{12,}\b")
_SECRET = re.compile(r"(?i)\b(pass(?:word)?|pwd|lozinka|psk|key|secret|token|user(?:name)?|account|loid|sn|serial|pppoe)\b\s*[:=]\s*\S+")


def ip_class(text: str) -> str | None:
    """'private', 'cgnat', 'link-local', 'public' or None; the address itself is never kept."""
    try:
        ip = ipaddress.ip_address(str(text).strip())
    except ValueError:
        return None
    if ip.version == 4 and ip in ipaddress.ip_network("100.64.0.0/10"):
        return "cgnat"
    if ip.is_link_local:
        return "link-local"
    if ip.is_unspecified:
        return "none"
    if ip.is_private:
        return "private"
    return "public"


def _ipv6_sub(m: re.Match) -> str:
    try:
        ipaddress.IPv6Address(m.group(0).split("%")[0])
    except ValueError:
        return m.group(0)          # e.g. a clock time such as 12:05:33
    return "[IPv6 removed]"


def redact(text: str) -> str:
    """Remove MACs, IP addresses, e-mails, serial-like hex and labelled secrets."""
    s = str(text)
    s = _SECRET.sub(lambda m: f"{m.group(1)}: [removed]", s)
    s = _EMAIL.sub("[e-mail removed]", s)
    s = _MAC.sub("[MAC removed]", s)
    s = _IPV4.sub(lambda m: f"[{ip_class(m.group(0)) or 'address'} IPv4]", s)
    s = _IPV6.sub(_ipv6_sub, s)
    s = _LONGHEX.sub("[id removed]", s)
    return s


def sanitize_note(text: str, length: int = MAX_NOTE) -> str:
    return redact(" ".join(str(text or "").split()))[:length]


def check_size(text: str) -> str:
    if len(text.encode("utf-8", "ignore")) > MAX_IMPORT_BYTES:
        raise ValueError("The imported text is larger than 1 MB; paste only the relevant table.")
    return text


def fmt_int(value: int | None) -> str:
    return "—" if value is None else f"{value:,}"


def fmt_ratio(bad: int | None, good: int | None) -> str:
    """Exact ratio text 'bad / total' plus a percentage, or '—' when unknown."""
    if bad is None or good is None:
        return "—"
    total = bad + good
    if total == 0:
        return "0 / 0"
    pct = 100.0 * bad / total
    pct_text = f"{pct:.4f}%" if 0 < pct < 0.01 else f"{pct:.3g}%"
    return f"{bad:,} / {total:,} ({pct_text})"
