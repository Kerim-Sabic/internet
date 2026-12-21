"""TL-SG105E V5.40 port-statistics evidence: parsing, snapshots, exact deltas.

No supported automated readout has been verified for this revision (see
hardware.CAPABILITIES), so VERA uses none.  An
operator reads Monitoring > Port Statistics on the switch's own web page and
pastes, types or imports what is shown.  This module turns those readings into
bounded 'switch' records and compares snapshots without inventing anything:

* Counters are exact integers.  A delta is only given when both values are
  known and no reset could have happened in between.
* A decrease is a discontinuity (Clear, reboot, rollover or entry error).  The
  counter width is undocumented, so a rollover is never assumed.
* BadPkt combines oversize, undersize and bad-FCS frames (user guide p.43) and
  the documented counters are packets, not bytes, so no CRC rate and no
  bandwidth is ever derived.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import asdict, dataclass

from .common import (MAX_NOTE, check_size, fmt_int, parse_count, parse_local_datetime,
                     sanitize_note, utc_ms)

SCHEMA = "vera.switch.v1"
MODEL = "TL-SG105E"
PORTS = (1, 2, 3, 4, 5)
COUNTERS = ("tx_good", "tx_bad", "rx_good", "rx_bad")
LABELS = {"tx_good": "TxGoodPkt", "tx_bad": "TxBadPkt", "rx_good": "RxGoodPkt", "rx_bad": "RxBadPkt"}
EVENTS = {
    None: "No action recorded",
    "clear": "Counters cleared (Clear button) before this reading",
    "reboot": "Switch rebooted or power-cycled before this reading",
    "cable_test": "Cable Test run (maintenance)",
}
CABLE_RESULTS = {"normal": "Normal", "short": "Close (or Short)", "open": "Open", "crosstalk": "Crosstalk"}
MAX_SNAPSHOTS = 200          # per import
MAX_HISTORY = 400            # records analysed by the page


@dataclass(slots=True)
class PortReading:
    port: int
    admin: str | None = None        # 'enabled' | 'disabled'
    link: str | None = None         # 'up' | 'down'
    speed_mbps: int | None = None
    duplex: str | None = None       # 'full' | 'half'
    link_raw: str | None = None
    tx_good: int | None = None
    tx_bad: int | None = None
    rx_good: int | None = None
    rx_bad: int | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(slots=True)
class ParseResult:
    readings: list[PortReading]
    warnings: list[str]
    ignored: int = 0
    observed_ms: int | None = None
    event: str | None = None

    @property
    def ok(self) -> bool:
        return bool(self.readings)


# --- field parsers ------------------------------------------------------------

_LINK_DOWN = re.compile(r"\blink\s*-?\s*down\b|\bdown\b|\bno\s+link\b", re.I)
_LINK_SPEED = re.compile(r"\b(10|100|1000)\s*m(?:bps|b/s|bit/s)?\s*[-/_ ]?\s*(full|half|fd|hd|f|h)\b(?:\s*-?\s*duplex)?", re.I)
_LINK_UP = re.compile(r"\blink\s*-?\s*up\b|\bup\b|\blinked\b", re.I)


def parse_link(text: str | None) -> tuple[str | None, int | None, str | None]:
    """'Link Down' -> ('down', None, None); '1000M Full' / '1000MF' -> ('up', 1000, 'full')."""
    if not text:
        return None, None, None
    s = str(text).strip()
    m = _LINK_SPEED.search(s)
    if m:
        duplex = "full" if m.group(2).lower().startswith("f") else "half"
        return "up", int(m.group(1)), duplex
    if _LINK_DOWN.search(s):
        return "down", None, None
    if _LINK_UP.search(s):
        return "up", None, None
    return None, None, None


def parse_admin(text: str | None) -> str | None:
    s = (text or "").strip().lower()
    if re.fullmatch(r"enabled?|on", s):
        return "enabled"
    if re.fullmatch(r"disabled?|off", s):
        return "disabled"
    return None


def link_text(p: dict | PortReading | None) -> str:
    if p is None:
        return "No reading"
    d = p if isinstance(p, dict) else p.to_dict()
    if d.get("link") == "down":
        return "Link down"
    if d.get("link") == "up":
        if d.get("speed_mbps"):
            return f"{d['speed_mbps']}M {(d.get('duplex') or '?').capitalize()}"
        return "Link up"
    return "Unknown"


_OCR_DIGIT = str.maketrans({"O": "0", "o": "0", "l": "1", "I": "1", "|": "1", "S": "5", "B": "8"})


def _ocr_fix(text: str) -> str:
    """Repair common OCR confusions in port labels, link speeds and number-like tokens only."""
    text = re.sub(r"\b([1lI|])\s?([0OoD]{1,3})\s?M\b", lambda m: "1" + "0" * len(m.group(2)) + "M", text)
    text = re.sub(r"(?i)\bFu[l1I|n]{1,2}\b", "Full", text)
    text = re.sub(r"(?i)\bHa[l1I|]f\b", "Half", text)
    text = re.sub(r"(?i)\bport\s*([lI|])\b", "port 1", text)
    text = re.sub(r"(?i)\bport\s*([0-9OolI|SB])\b", lambda m: "port " + m.group(1).translate(_OCR_DIGIT), text)
    return re.sub(r"(?<![A-Za-z])[0-9][0-9OolI|]*(?![A-Za-z])",
                  lambda m: m.group(0).translate(_OCR_DIGIT), text)


def _row(port: int, body: str, tabs: bool) -> tuple[PortReading, list[str]]:
    warn: list[str] = []
    r = PortReading(port=port)
    s = body
    m = re.search(r"\b(enabled?|disabled?)\b", s, re.I)
    if m:
        r.admin = parse_admin(m.group(1))
        s = s[:m.start()] + "\t" + s[m.end():]
    for pattern in (_LINK_SPEED, _LINK_DOWN, _LINK_UP):
        m = pattern.search(s)
        if m:
            r.link_raw = " ".join(m.group(0).split())
            r.link, r.speed_mbps, r.duplex = parse_link(m.group(0))
            s = s[:m.start()] + "\t" + s[m.end():]
            break
    tokens = [t for t in (re.split(r"\t|;", s) if tabs else s.split()) for t in [t.strip()] if t]
    numbers = [parse_count(t) for t in tokens]
    if any(n is None for n in numbers):
        warn.append(f"Port {port}: unrecognised text ignored ({', '.join(t for t, n in zip(tokens, numbers) if n is None)[:60]}).")
    values = [n for n in numbers if n is not None]
    if len(values) == 4:
        r.tx_good, r.tx_bad, r.rx_good, r.rx_bad = values
    elif values:
        warn.append(f"Port {port}: expected 4 counters (TxGoodPkt, TxBadPkt, RxGoodPkt, RxBadPkt), "
                    f"found {len(values)}; counters left empty — enter them manually.")
    if r.admin is None and r.link is None and not values:
        warn.append(f"Port {port}: nothing recognised.")
    return r, warn


def parse_table(text: str, *, ocr: bool = False) -> ParseResult:
    """Parse text copied from Monitoring > Port Statistics (or an OCR of it).

    Rows may be tab separated (browser copy) or space separated (OCR), and a
    browser may put every cell on its own line; rows are anchored on 'port N'.
    """
    text = check_size(text or "")
    if ocr:
        text = _ocr_fix(text)
    warnings: list[str] = []
    tabs = "\t" in text or ";" in text
    anchors = list(re.finditer(r"(?im)\bport\s*0?(\d{1,2})\b", text))
    rows: list[tuple[int, str]] = []
    if anchors:
        for i, m in enumerate(anchors):
            end = anchors[i + 1].start() if i + 1 < len(anchors) else len(text)
            body = text[m.end():end]
            body = re.split(r"(?i)\b(?:clear|refresh)\b", body)[0]
            rows.append((int(m.group(1)), body.replace("\r", "").replace("\n", "\t" if tabs else " ")))
    else:
        for line in text.splitlines():
            m = re.match(r"\s*0?(\d{1,2})(?:[\t;,]|\s{1,})(.*)$", line)
            if m and re.search(r"(?i)enable|disable|link|down|\bup\b|\d+\s*m", m.group(2)):
                rows.append((int(m.group(1)), m.group(2)))
    readings: dict[int, PortReading] = {}
    ignored = 0
    for port, body in rows:
        if port not in PORTS:
            warnings.append(f"'port {port}' ignored: the {MODEL} has ports 1–5.")
            ignored += 1
            continue
        if port in readings:
            warnings.append(f"Port {port} appears twice; the first row is kept.")
            ignored += 1
            continue
        reading, warn = _row(port, body, tabs)
        if reading.admin is None and reading.link is None and reading.tx_good is None and reading.rx_good is None:
            warnings += warn
            continue
        readings[port] = reading
        warnings += warn
    if not readings:
        warnings.append("No port rows found. Copy the whole Port Statistics table, including 'port 1' … 'port 5'.")
    return ParseResult([readings[p] for p in sorted(readings)], warnings, ignored)


_HEADERS = {
    "port": ("port", "port no", "port number", "port_no"),
    "admin": ("status", "admin", "admin status", "state"),
    "link": ("link status", "link", "link_status", "speed/duplex", "actual", "oper"),
    "tx_good": ("txgoodpkt", "tx good", "tx_good", "txgood"),
    "tx_bad": ("txbadpkt", "tx bad", "tx_bad", "txbad"),
    "rx_good": ("rxgoodpkt", "rx good", "rx_good", "rxgood"),
    "rx_bad": ("rxbadpkt", "rx bad", "rx_bad", "rxbad"),
    "observed": ("observed", "observed_at", "time", "timestamp", "date", "observed_ms", "datetime"),
    "event": ("event", "action"),
}


def parse_csv(text: str) -> tuple[list[ParseResult], list[str]]:
    """CSV with a header row.  Rows sharing an 'observed' time form one snapshot.

    Rows without an 'observed' column go into one snapshot whose time the
    operator sets in the import dialog (ParseResult.observed_ms is None).
    """
    text = check_size(text or "")
    sample = text[:4096]
    delim = max((",", ";", "\t"), key=sample.count)
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    warnings: list[str] = []
    try:
        header = next(reader)
    except StopIteration:
        return [], ["The CSV file is empty."]
    names = [" ".join(h.strip().lower().split()) for h in header]
    col = {}
    for key, options in _HEADERS.items():
        for i, n in enumerate(names):
            if n in options and key not in col:
                col[key] = i
    if "port" not in col:
        return [], ["The CSV needs a 'Port' column (and ideally Status, Link Status, TxGoodPkt, TxBadPkt, RxGoodPkt, RxBadPkt, Observed)."]
    groups: dict[int | None, dict[int, PortReading]] = {}
    events: dict[int | None, str | None] = {}
    for line_no, row in enumerate(reader, start=2):
        if not any(c.strip() for c in row):
            continue
        cell = lambda k: row[col[k]].strip() if k in col and col[k] < len(row) else ""  # noqa: E731
        m = re.search(r"\d+", cell("port"))
        port = int(m.group(0)) if m else None
        if port not in PORTS:
            warnings.append(f"Line {line_no}: port '{cell('port')}' ignored (ports 1–5).")
            continue
        observed = None
        if "observed" in col:
            observed = parse_local_datetime(cell("observed"))
            if observed is None:
                warnings.append(f"Line {line_no}: time '{cell('observed')[:30]}' not understood; row skipped.")
                continue
        r = PortReading(port=port, admin=parse_admin(cell("admin")))
        r.link, r.speed_mbps, r.duplex = parse_link(cell("link"))
        r.link_raw = cell("link")[:24] or None
        for k in COUNTERS:
            raw = cell(k)
            r_val = parse_count(raw) if raw else None
            if raw and r_val is None:
                warnings.append(f"Line {line_no}: {LABELS[k]} '{raw[:20]}' is not an exact non-negative integer; left empty.")
            setattr(r, k, r_val)
        group = groups.setdefault(observed, {})
        if port in group:
            warnings.append(f"Line {line_no}: port {port} repeated for the same time; first row kept.")
            continue
        group[port] = r
        ev = cell("event").lower()
        if ev in ("clear", "reboot", "cable_test"):
            events[observed] = ev
        if len(groups) > MAX_SNAPSHOTS:
            warnings.append(f"Only the first {MAX_SNAPSHOTS} snapshots are imported.")
            groups.pop(observed)
            break
    results = []
    for observed in sorted(groups, key=lambda k: (k is not None, k or 0)):
        results.append(ParseResult([groups[observed][p] for p in sorted(groups[observed])], [], 0,
                                   observed, events.get(observed)))
    return results, warnings


def parse_cable_test(text: str) -> tuple[list[dict], list[str]]:
    """Rows of Monitoring > Cable Test: 'port 1  Normal  25'."""
    text = check_size(text or "")
    out: dict[int, dict] = {}
    warnings = []
    for m in re.finditer(r"(?im)^\s*(?:port\s*)?0?([1-9]\d?)\b[\s\t;,]*(normal|close\s*\(or\s*short\)|close|short|open|crosstalk|cross\s*talk|---)?[\s\t;,]*([\d.,]+|---)?", text):
        port = int(m.group(1))
        if port not in PORTS:
            continue
        raw = (m.group(2) or "").lower().replace(" ", "")
        if not raw or raw == "---":
            continue
        result = ("short" if raw.startswith(("close", "short")) else "crosstalk" if raw.startswith("cross")
                  else raw)
        dist = m.group(3)
        distance = None
        if dist and dist != "---":
            try:
                distance = float(dist.replace(",", "."))
            except ValueError:
                warnings.append(f"Port {port}: distance '{dist}' not understood.")
        out[port] = {"port": port, "result": result, "distance_m": distance}
    if not out:
        warnings.append("No cable test results found (expected rows like 'port 1  Normal  25').")
    return [out[p] for p in sorted(out)], warnings


# --- records ------------------------------------------------------------------

def is_snapshot(data: dict) -> bool:
    return bool(data.get("ports"))


def build_record(readings: list[PortReading] | list[dict], observed_ms: int, source: str, *,
                 event: str | None = None, note: str = "", previous: dict | None = None,
                 previous_id: str | None = None, cable_test: list[dict] | None = None,
                 entered_ms: int | None = None, hardware: str = "V5.40", edited: bool = False) -> dict:
    """Record data for kind 'switch'.  ts_ms of the record is observed_ms.

    Each port carries 'error_delta' (TxBadPkt + RxBadPkt increase since the
    previous snapshot) for the analysis engine, or None when it is not exact.
    """
    if source not in ("manual", "paste", "csv", "ocr"):
        raise ValueError("Unknown source")
    if event not in EVENTS:
        raise ValueError("Unknown event")
    ports = []
    for r in readings:
        d = r.to_dict() if isinstance(r, PortReading) else dict(r)
        if d.get("port") not in PORTS:
            raise ValueError("Ports must be 1–5")
        for k in COUNTERS:
            if d.get(k) is not None and parse_count(d[k]) is None:
                raise ValueError(f"{LABELS[k]} must be an exact non-negative integer")
        d = {k: d.get(k) for k in PortReading.__slots__}
        if d["link_raw"]:
            d["link_raw"] = str(d["link_raw"])[:24]
        ports.append(d)
    ports.sort(key=lambda p: p["port"])
    data = {
        "schema": SCHEMA, "device": MODEL, "hardware": hardware, "source": source,
        "observed_ms": int(observed_ms), "entered_ms": int(entered_ms or utc_ms()),
        "event": event, "note": sanitize_note(note, MAX_NOTE), "edited": bool(edited), "ports": ports,
    }
    if cable_test:
        data["cable_test"] = [{"port": int(c["port"]), "result": c["result"],
                               "distance_m": c.get("distance_m")} for c in cable_test
                              if int(c["port"]) in PORTS and c.get("result") in CABLE_RESULTS]
    if previous and is_snapshot(previous) and previous.get("observed_ms", 0) < observed_ms:
        cmp = compare(previous, data)
        data["prev_ms"] = previous["observed_ms"]
        if previous_id:
            data["prev_id"] = previous_id
        by_port = {c["port"]: c for c in cmp["ports"]}
        for p in data["ports"]:
            c = by_port.get(p["port"])
            p["error_delta"] = c["error_delta"] if c else None
            p["delta"] = ({k: c["counters"][k]["delta"] for k in COUNTERS} if c else None)
            p["discontinuity"] = c["discontinuity"] if c else None
    else:
        for p in data["ports"]:
            p["error_delta"] = None
            p["delta"] = None
            p["discontinuity"] = None
    return data


def previous_snapshot(records: list[dict], observed_ms: int) -> dict | None:
    """Newest record (storage dict) with a port snapshot observed before observed_ms."""
    best = None
    for rec in records:
        d = rec.get("data") or {}
        t = d.get("observed_ms", rec.get("ts_ms"))
        if is_snapshot(d) and t is not None and t < observed_ms and (best is None or t > best[0]):
            best = (t, rec)
    return best[1] if best else None


# --- comparison ---------------------------------------------------------------

def _port_map(data: dict) -> dict[int, dict]:
    return {p["port"]: p for p in data.get("ports") or () if p.get("port") in PORTS}


def compare(a: dict, b: dict, between: list[dict] | tuple = ()) -> dict:
    """Exact comparison of two snapshots (record data dicts), a earlier than b.

    between: data of snapshots/annotations observed strictly between a and b;
    an operator-recorded Clear or reboot there (or on b) invalidates deltas.
    """
    if a.get("observed_ms", 0) > b.get("observed_ms", 0):
        a, b = b, a
    resets = [d.get("event") for d in (*between, b) if d.get("event") in ("clear", "reboot")]
    pa, pb = _port_map(a), _port_map(b)
    rows = []
    decreased = increased_or_same = 0
    for port in PORTS:
        x, y = pa.get(port), pb.get(port)
        counters = {}
        for k in COUNTERS:
            va = x.get(k) if x else None
            vb = y.get(k) if y else None
            entry = {"a": va, "b": vb, "delta": None, "status": "missing", "since_reset": None}
            if va is not None and vb is not None:
                if resets:
                    entry.update(status="reset", since_reset=vb)
                elif vb >= va:
                    entry.update(status="ok", delta=vb - va)
                    increased_or_same += 1 if va else 0
                else:
                    entry.update(status="decreased")
                    decreased += 1
            elif vb is not None and resets:
                entry.update(status="reset", since_reset=vb)
            counters[k] = entry
        tb, rb = counters["tx_bad"]["delta"], counters["rx_bad"]["delta"]
        error_delta = tb + rb if tb is not None and rb is not None else None
        link_a = x.get("link") if x else None
        link_b = y.get("link") if y else None
        notes = []
        if x is None or y is None:
            notes.append("Port missing from " + ("both snapshots" if x is None and y is None
                                                  else "snapshot A" if x is None else "snapshot B"))
        if link_a and link_b and link_a != link_b:
            notes.append(f"Link {link_a} → {link_b} somewhere in this interval")
        elif x and y and link_a == link_b == "up" and (x.get("speed_mbps"), x.get("duplex")) != (y.get("speed_mbps"), y.get("duplex")) \
                and x.get("speed_mbps") and y.get("speed_mbps"):
            notes.append(f"Negotiated {link_text(x)} → {link_text(y)}")
        if x and y and x.get("admin") and y.get("admin") and x["admin"] != y["admin"]:
            notes.append(f"Admin {x['admin']} → {y['admin']}")
        rows.append({
            "port": port, "a": x, "b": y, "counters": counters, "error_delta": error_delta,
            "tx": (counters["tx_bad"]["delta"], counters["tx_good"]["delta"]),
            "rx": (counters["rx_bad"]["delta"], counters["rx_good"]["delta"]),
            "link_a": link_a, "link_b": link_b,
            "link_changed": bool(link_a and link_b and link_a != link_b),
            "notes": notes, "discontinuity": None,
        })
    if resets:
        kind = "operator_reboot" if "reboot" in resets else "operator_clear"
        text = ("Operator recorded a switch reboot in this interval: counters restarted, deltas are not exact. "
                "Values in B count only since the reset." if kind == "operator_reboot" else
                "Operator recorded Clear in this interval: deltas are not exact. Values in B count only since the Clear.")
    elif decreased and increased_or_same == 0:
        kind = "all_decreased"
        text = ("Every non-zero counter went down: consistent with Clear or a switch reboot/power loss. "
                "The documented switch pages show no uptime, so the two cannot be told apart from snapshots.")
    elif decreased:
        kind = "partial_decrease"
        text = ("Some counters went down while others rose: rollover, reset or an entry error. "
                "The counter width is not documented, so no rollover correction is applied.")
    else:
        kind, text = None, ""
    for row in rows:
        if kind and any(c["status"] in ("decreased", "reset") for c in row["counters"].values()):
            row["discontinuity"] = kind
    return {
        "a_ms": a.get("observed_ms"), "b_ms": b.get("observed_ms"),
        "elapsed_ms": (b.get("observed_ms") or 0) - (a.get("observed_ms") or 0),
        "ports": rows, "discontinuity": kind, "discontinuity_text": text,
        "sources": (a.get("source"), b.get("source")),
    }


# --- whole-history analysis -----------------------------------------------------

def chronological(records: list[dict]) -> list[dict]:
    """Storage dicts -> [{'id','ts_ms','data'}] oldest first, bounded."""
    items = [r for r in records if isinstance(r.get("data"), dict)][:MAX_HISTORY]
    return sorted(items, key=lambda r: (r["data"].get("observed_ms", r.get("ts_ms", 0)), r.get("id", "")))


def analyze(records: list[dict]) -> dict:
    """Consecutive comparisons, latest per-port state and link events."""
    chain = chronological(records)
    snaps = [r for r in chain if is_snapshot(r["data"])]
    pairs = []
    for i in range(1, len(snaps)):
        a, b = snaps[i - 1], snaps[i]
        ta, tb = a["data"]["observed_ms"], b["data"]["observed_ms"]
        between = [r["data"] for r in chain if ta < r["data"].get("observed_ms", 0) < tb and not is_snapshot(r["data"])]
        pairs.append({"a": a, "b": b, "cmp": compare(a["data"], b["data"], between)})
    latest: dict[int, dict] = {}
    for rec in snaps:
        for p in rec["data"]["ports"]:
            latest[p["port"]] = {"reading": p, "record": rec}
    events = []
    for pair in pairs:
        c = pair["cmp"]
        for row in c["ports"]:
            if row["link_changed"]:
                events.append({"port": row["port"], "kind": "link", "from": row["link_a"], "to": row["link_b"],
                               "start_ms": c["a_ms"], "end_ms": c["b_ms"]})
            elif any(n.startswith("Negotiated") for n in row["notes"]):
                events.append({"port": row["port"], "kind": "speed", "text": row["notes"][-1],
                               "start_ms": c["a_ms"], "end_ms": c["b_ms"]})
            if row["error_delta"]:
                events.append({"port": row["port"], "kind": "errors", "count": row["error_delta"],
                               "start_ms": c["a_ms"], "end_ms": c["b_ms"]})
        if c["discontinuity"]:
            events.append({"port": None, "kind": "discontinuity", "text": c["discontinuity_text"],
                           "type": c["discontinuity"], "start_ms": c["a_ms"], "end_ms": c["b_ms"]})
    for rec in chain:
        d = rec["data"]
        if d.get("event") in ("clear", "reboot", "cable_test"):
            events.append({"port": None, "kind": d["event"], "start_ms": d["observed_ms"], "end_ms": d["observed_ms"],
                           "text": EVENTS[d["event"]]})
    events.sort(key=lambda e: (e["start_ms"], e["end_ms"]))
    return {"chain": chain, "snapshots": snaps, "pairs": pairs, "latest": latest, "events": events}


def port_history(analysis: dict, port: int) -> list[dict]:
    """Newest first rows for one port: reading + exact deltas from the previous snapshot."""
    rows = []
    pair_by_b = {p["b"].get("id", id(p["b"])): p for p in analysis["pairs"]}
    for rec in analysis["snapshots"]:
        reading = next((p for p in rec["data"]["ports"] if p["port"] == port), None)
        pair = pair_by_b.get(rec.get("id", id(rec)))
        row = next((r for r in pair["cmp"]["ports"] if r["port"] == port), None) if pair else None
        rows.append({
            "observed_ms": rec["data"]["observed_ms"], "source": rec["data"].get("source"),
            "event": rec["data"].get("event"), "reading": reading, "compare": row,
            "discontinuity": row["discontinuity"] if row else None,
        })
    return list(reversed(rows))


def snapshot_label(rec: dict) -> str:
    from .common import local_text, SOURCES
    d = rec["data"]
    src = SOURCES.get(d.get("source"), d.get("source") or "?").split(" (")[0].split(",")[0]
    ev = {"clear": " · after Clear", "reboot": " · after reboot", "cable_test": " · cable test"}.get(d.get("event"), "")
    return f"{local_text(d.get('observed_ms'), seconds=True)} · {src}{ev}"


def to_csv(records: list[dict]) -> str:
    """Export snapshots back to CSV (exact values, no notes)."""
    from .common import local_dt
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Observed", "Port", "Status", "Link Status", "TxGoodPkt", "TxBadPkt", "RxGoodPkt", "RxBadPkt", "Event", "Source"])
    for rec in chronological(records):
        d = rec["data"]
        for p in d.get("ports") or ():
            w.writerow([local_dt(d["observed_ms"]).isoformat(timespec="seconds"), p["port"],
                        {"enabled": "Enable", "disabled": "Disable"}.get(p.get("admin"), ""),
                        p.get("link_raw") or link_text(p) if p.get("link") else "",
                        *("" if p.get(k) is None else p[k] for k in COUNTERS), d.get("event") or "", d.get("source")])
    return out.getvalue()


__all__ = ["PortReading", "ParseResult", "parse_table", "parse_csv", "parse_cable_test", "parse_link",
           "parse_admin", "build_record", "compare", "analyze", "port_history", "previous_snapshot",
           "link_text", "snapshot_label", "to_csv", "fmt_int", "COUNTERS", "LABELS", "EVENTS", "PORTS"]
