"""Huawei HG8247U evidence from authorised, operator-supplied readings.

VERA NOC never logs into the router.  The operator pastes what the router's
own status pages show (or imports a local screenshot/log file), reviews the
parsed preview, then saves.  Sensitive values (serials, MACs, LOID, account
names, passwords, addresses) are never stored: they are recognised and dropped
or reduced to a class such as 'public IPv4'.

No optical-power or CPU thresholds are assumed.  When the router itself prints
a reference range next to a reading, that text is kept and shown as the
router's own reference.
"""
from __future__ import annotations

import re

from .common import (check_size, ip_class, parse_duration, parse_local_datetime, parse_number,
                     redact, sanitize_note, utc_ms)

SCHEMA = "vera.router.v1"
MODEL = "HG8247U"
MAX_LOG_EVENTS = 300
MAX_LOG_TEXT = 160
MAX_ALARMS = 20

# canonical field -> label wordings (lower case, compared after whitespace folding)
FIELDS = {
    "rx_dbm": ("rx optical power", "rx power", "received optical power", "receive optical power", "optical rx power",
               "rx optical power(dbm)", "rx optical power (dbm)", "input optical power", "rx"),
    "tx_dbm": ("tx optical power", "tx power", "transmit optical power", "transmitted optical power",
               "optical tx power", "tx optical power(dbm)", "tx optical power (dbm)", "output optical power", "tx"),
    "temperature_c": ("working temperature", "temperature", "optical module temperature", "module temperature"),
    "voltage_v": ("working voltage", "supply voltage", "voltage"),
    "bias_ma": ("bias current", "laser bias current", "bias"),
    "optical_status": ("optical signal status", "optical status", "optical signal", "fiber status", "optical link status"),
    "los": ("los", "los alarm", "los status", "los indicator", "loss of signal", "los light"),
    "pon_state": ("ont registration status", "registration status", "pon status", "gpon status", "ont status",
                  "ploam state", "ont state", "authentication status", "pon link status"),
    "uptime": ("system run time", "system running time", "run time", "running time", "uptime", "system uptime",
               "device uptime", "online time of device", "time since boot"),
    "wan_status": ("connection status", "wan status", "wan connection status", "internet status", "wan state",
                   "internet connection status", "link status of wan"),
    "wan_duration": ("online duration", "connection duration", "online time", "wan uptime", "connected time",
                     "connection time", "session duration"),
    "wan_ip": ("ip address", "wan ip", "wan ip address", "ipv4 address", "external ip address"),
    "cpu_pct": ("cpu usage", "cpu utilization", "cpu usage rate", "cpu occupancy", "cpu"),
    "memory_pct": ("memory usage", "memory utilization", "memory usage rate", "memory occupancy", "memory", "ram usage"),
    "alarm": ("alarm", "alarms", "current alarm", "current alarms", "alarm information", "active alarm"),
    "rx_reference": ("rx reference", "rx reference value", "reference value of rx", "rx optical power reference"),
    "tx_reference": ("tx reference", "tx reference value", "reference value of tx", "tx optical power reference"),
}
SENSITIVE = ("sn", "serial", "serial number", "equipment sn", "device sn", "gpon sn", "mac", "mac address",
             "loid", "password", "pwd", "user name", "username", "account", "pppoe account", "pppoe user name",
             "ssid", "wpa", "psk", "pre-shared key", "key", "wlan key", "subnet mask", "gateway", "default gateway",
             "primary dns", "secondary dns", "dns", "dns server", "ipv6 address", "prefix", "ont id", "device id",
             "manufacture info", "manufacturer info", "acs url", "tr069", "lan ip", "hostname", "host name")
SECTIONS = {
    "optical": ("optical information", "optical info", "optical", "pon information", "gpon information"),
    "wan": ("wan information", "wan info", "wan", "internet", "connection information"),
    "lan": ("eth port", "ethernet port", "lan port", "lan information", "user side information", "lan"),
    "device": ("device information", "device info", "system information", "status"),
}
_LOOKUP = {w: k for k, words in FIELDS.items() for w in words}
_KNOWN = sorted((w for w in (*_LOOKUP, *SENSITIVE) if len(w) > 3), key=len, reverse=True)


def _fold(label: str) -> str:
    return " ".join(re.sub(r"[:：=]+$", "", label.strip().lower()).split())


def parse_state(text: str) -> str | None:
    s = (text or "").strip().lower()
    if not s or s in ("--", "-", "n/a", "na", "none"):
        return None
    if re.search(r"\b(disconnected|not connected|down|failed|fail|no link|unconnected)\b", s):
        return "disconnected"
    if re.search(r"\b(connecting|authenticating|registering|pending)\b", s):
        return "connecting"
    if re.search(r"\b(connected|up|online|normal|ok|succeeded|success)\b", s):
        return "connected"
    return None


def parse_los(text: str) -> bool | None:
    s = (text or "").strip().lower()
    if re.search(r"\b(no alarm|normal|off|none|no|false|0|clear(ed)?|not lit|unlit)\b", s):
        return False
    if re.search(r"\b(alarm|on|yes|true|1|lit|red|blink(ing)?|los)\b", s):
        return True
    return None


def parse_lan_row(text: str) -> tuple[int, dict] | None:
    """'LAN2  Up  1000M  Full' / 'LAN2: Link up, 1000 Mbit/s, full duplex' / 'eth2 down'."""
    m = re.match(r"\s*(?:lan|eth|ge|fe|port)\s*[-_ ]?([1-8])\b[\s:|\t,-]*(.*)$", text, re.I)
    if not m:
        return None
    port, rest = int(m.group(1)), m.group(2)
    rl = rest.lower()
    d: dict = {"link": None, "speed_mbps": None, "duplex": None}
    if re.search(r"\b(link\s*down|down|disconnected|no link|not connected)\b", rl):
        d["link"] = "down"
    elif re.search(r"\b(link\s*up|up|connected)\b", rl) or re.search(r"\b(10|100|1000)\s*m", rl):
        d["link"] = "up"
    sp = re.search(r"\b(10|100|1000|2500)\s*(?:m|mbps|mbit/s|mb/s)\b", rl)
    if sp:
        d["speed_mbps"] = int(sp.group(1))
    if re.search(r"\bfull\b|\bfd\b", rl):
        d["duplex"] = "full"
    elif re.search(r"\bhalf\b|\bhd\b", rl):
        d["duplex"] = "half"
    if d["link"] is None and d["speed_mbps"] is None:
        return None
    return port, d


def _value(field: str, value: str, out: dict, warnings: list[str]) -> None:
    v = value.strip()
    if field in ("rx_dbm", "tx_dbm", "temperature_c", "bias_ma"):
        num = parse_number(v)
        if num is None:
            if v and v not in ("--", "-", "N/A"):
                warnings.append(f"{field}: '{v[:30]}' is not a number; ignored.")
            return
        out.setdefault("optical", {})[field] = num
        ref = re.search(r"(?i)(?:reference|ref\.?|range)[^:\d-]*[:：]?\s*(.+)$", v)
        if ref and field in ("rx_dbm", "tx_dbm"):
            out["optical"][field.replace("dbm", "reference")] = ref.group(1).strip()[:60]
    elif field == "voltage_v":
        num = parse_number(v)
        if num is not None:
            out.setdefault("optical", {})["voltage_v"] = round(num / 1000, 4) if re.search(r"(?i)mv", v) or num > 100 else num
    elif field in ("rx_reference", "tx_reference"):
        out.setdefault("optical", {})[field] = v[:60]
    elif field == "optical_status":
        out.setdefault("optical", {})["status"] = sanitize_note(v, 40)
        if re.search(r"(?i)\blos\b|no signal|no light", v):
            out["los"] = True
    elif field == "los":
        los = parse_los(v)
        if los is not None:
            out["los"] = los
    elif field == "pon_state":
        out["pon_state"] = sanitize_note(v, 80)
        m = re.search(r"\b[Oo]([1-7])\b", v)
        if m:
            out["pon_o_state"] = f"O{m.group(1)}"
    elif field == "uptime":
        sec = parse_duration(v)
        if sec is None:
            warnings.append(f"Uptime '{v[:30]}' not understood; ignored.")
        else:
            out["uptime_s"] = sec
    elif field == "wan_duration":
        sec = parse_duration(v)
        if sec is None:
            warnings.append(f"WAN duration '{v[:30]}' not understood; ignored.")
        else:
            out["wan_session_s"] = sec
    elif field == "wan_status":
        state = parse_state(v)
        if state:
            out["wan"] = state
        out["wan_raw"] = sanitize_note(v, 40)
    elif field == "wan_ip":
        cls = ip_class(v.split("/")[0])
        if cls:
            out["wan_address"] = cls
    elif field in ("cpu_pct", "memory_pct"):
        num = parse_number(v)
        if num is not None and 0 <= num <= 100:
            out[field] = num
        elif v:
            warnings.append(f"{field.split('_')[0].upper()} '{v[:20]}' is not a 0–100 percentage; ignored.")
    elif field == "alarm":
        text = sanitize_note(v, 120)
        if text and text.lower() not in ("none", "no alarm", "--", "-"):
            alarms = out.setdefault("alarms", [])
            if len(alarms) < MAX_ALARMS:
                alarms.append(text)


def parse_readings(text: str) -> dict:
    """Parse pasted router status text into a preview dict.

    Returns {'values': {...}, 'warnings': [...], 'redacted': [labels], 'unrecognised': int}.
    'values' holds only canonical, non-sensitive fields.
    """
    text = check_size(text or "")
    values: dict = {}
    warnings: list[str] = []
    redacted: list[str] = []
    unrecognised = 0
    section = None
    lines = text.replace("\r", "").split("\n")
    i = 0
    while i < len(lines):
        raw = lines[i].strip()
        i += 1
        if not raw:
            continue
        low = _fold(raw)
        if low in {w for words in SECTIONS.values() for w in words}:
            section = next(k for k, words in SECTIONS.items() if low in words)
            continue
        lan = parse_lan_row(raw)
        if lan:
            values.setdefault("lan", {})[str(lan[0])] = lan[1]
            continue
        m = re.match(r"^(.{1,60}?)\s*(?:[:：=]|\t+|\s{2,})\s*(.*)$", raw)
        label_value = (m.group(1), m.group(2)) if m else None
        if label_value is None:
            folded = _fold(raw)
            known = next((w for w in _KNOWN if folded.startswith(w + " ")), None)
            if known:                                   # 'Rx Optical Power -19.20 dBm'
                label_value = (raw[:len(known)], raw[len(known):].strip())
            elif (folded in _LOOKUP or folded in SENSITIVE) and i < len(lines):
                label_value = (raw, lines[i].strip())   # label and value on separate lines
                i += 1
            else:
                unrecognised += 1
                continue
        label, value = _fold(label_value[0]), label_value[1]
        if not value.strip():
            continue                                    # empty template line
        if label in SENSITIVE or any(label.startswith(s + " ") or label.endswith(" " + s) for s in ("sn", "mac", "password", "loid", "key")):
            if label in ("ip address", "ipv4 address") and section == "wan":
                _value("wan_ip", value, values, warnings)
            redacted.append(label_value[0].strip()[:30])
            continue
        field = _LOOKUP.get(label)
        if field is None and label == "status":
            field = {"wan": "wan_status", "optical": "optical_status"}.get(section)
        if field is None and label in ("rx", "tx"):
            field = f"{label}_dbm"
        if field is None:
            unrecognised += 1
            continue
        if field == "wan_ip" and section not in ("wan", None):
            redacted.append(label_value[0].strip()[:30])
            continue
        _value(field, value, values, warnings)
    if values.get("optical", {}).get("rx_dbm") is not None and "los" not in values:
        pass  # an Rx value alone does not prove LOS state; leave unknown
    return {"values": values, "warnings": warnings, "redacted": redacted, "unrecognised": unrecognised}


_LOG_TS = re.compile(r"^\s*\[?(\d{4}[-/.]\d{1,2}[-/.]\d{1,2}[ T]\d{1,2}:\d{2}(?::\d{2})?)\]?")
_CATS = (
    ("optical", r"\blos\b|optical|ploam|\bpon\b|gpon|\bo[1-7]\b|register|rx power|fiber|fibre"),
    ("wan", r"\bwan\b|pppoe|\bppp\b|dhcp|ipoe|internet|lcp|ipcp|session|lease"),
    ("local", r"\blan\s*\d|\beth\s*\d|link (?:up|down)|port \d|ethernet"),
    ("management", r"reboot|restart|start ?up|power|reset|upgrade|login|logout|cpu|memory|watchdog"),
)


def parse_log(text: str, default_year: int | None = None) -> dict:
    """Router log lines with a leading timestamp -> redacted, categorised events.

    Router timestamps come from the router clock, which may be wrong; every
    event is marked 'router_clock' and treated as such in the UI.
    """
    text = check_size(text or "")
    events = []
    skipped = 0
    for line in text.replace("\r", "").split("\n"):
        if not line.strip():
            continue
        m = _LOG_TS.match(line)
        if not m:
            skipped += 1
            continue
        ts = parse_local_datetime(m.group(1).replace("/", "-").replace(".", "-"))
        if ts is None:
            skipped += 1
            continue
        body = redact(line[m.end():].strip(" -:|\t"))[:MAX_LOG_TEXT]
        low = body.lower()
        category = next((c for c, pat in _CATS if re.search(pat, low)), "other")
        events.append({"ts_ms": ts, "category": category, "text": body,
                       "severity": "warning" if re.search(r"(?i)\b(error|fail|alarm|los|down|critical|warn)", body) else "info"})
    events.sort(key=lambda e: e["ts_ms"])
    dropped = max(0, len(events) - MAX_LOG_EVENTS)
    events = events[-MAX_LOG_EVENTS:]
    warnings = []
    if dropped:
        warnings.append(f"Only the newest {MAX_LOG_EVENTS} log lines are kept ({dropped} older dropped).")
    if skipped:
        warnings.append(f"{skipped} line(s) without a recognised timestamp were skipped.")
    if not events:
        warnings.append("No timestamped log lines found (expected 'YYYY-MM-DD HH:MM:SS message').")
    return {"events": events, "warnings": warnings, "skipped": skipped}


def build_record(values: dict, observed_ms: int, source: str, *, note: str = "",
                 log_events: list[dict] | None = None, entered_ms: int | None = None) -> dict:
    """Record data for kind 'router'.  ts_ms of the record is observed_ms."""
    if source not in ("manual", "paste", "ocr", "log"):
        raise ValueError("Unknown source")
    data = {"schema": SCHEMA, "device": MODEL, "source": source, "observed_ms": int(observed_ms),
            "entered_ms": int(entered_ms or utc_ms()), "note": sanitize_note(note)}
    v = values or {}
    for key in ("wan", "wan_raw", "wan_address", "pon_state", "pon_o_state", "cpu_pct", "memory_pct"):
        if v.get(key) is not None:
            data[key] = v[key]
    if v.get("los") is not None:
        data["los"] = bool(v["los"])
    if v.get("optical"):
        data["optical"] = {k: v["optical"][k] for k in ("rx_dbm", "tx_dbm", "temperature_c", "voltage_v", "bias_ma",
                                                       "status", "rx_reference", "tx_reference") if k in v["optical"]}
    if v.get("lan"):
        data["lan"] = {str(k): {kk: d.get(kk) for kk in ("link", "speed_mbps", "duplex")} for k, d in sorted(v["lan"].items())}
    if v.get("alarms"):
        data["alarms"] = [sanitize_note(a, 120) for a in v["alarms"][:MAX_ALARMS]]
    if v.get("uptime_s") is not None:
        data["uptime_s"] = int(v["uptime_s"])
        data["boot_ms"] = int(observed_ms) - int(v["uptime_s"]) * 1000
    if v.get("wan_session_s") is not None:
        data["wan_session_s"] = int(v["wan_session_s"])
        data["wan_since_ms"] = int(observed_ms) - int(v["wan_session_s"]) * 1000
    if log_events:
        data["log_events"] = [{"ts_ms": int(e["ts_ms"]), "category": e.get("category", "other"),
                               "severity": e.get("severity", "info"), "text": redact(e.get("text", ""))[:MAX_LOG_TEXT]}
                              for e in log_events[-MAX_LOG_EVENTS:]]
        data["log_clock"] = "router_clock"
    return data


def summary_rows(values: dict) -> list[tuple[str, str, str]]:
    """(plane, label, value text) for a preview table."""
    rows = []
    o = values.get("optical") or {}
    if "rx_dbm" in o:
        rows.append(("optical", "Rx optical power", f"{o['rx_dbm']:.2f} dBm"))
    if "tx_dbm" in o:
        rows.append(("optical", "Tx optical power", f"{o['tx_dbm']:.2f} dBm"))
    for k, label, unit in (("rx_reference", "Rx reference (router's own)", ""), ("tx_reference", "Tx reference (router's own)", ""),
                           ("temperature_c", "Module temperature", " °C"), ("voltage_v", "Supply voltage", " V"),
                           ("bias_ma", "Bias current", " mA"), ("status", "Optical status", "")):
        if k in o:
            rows.append(("optical", label, f"{o[k]}{unit}"))
    if "los" in values:
        rows.append(("optical", "LOS", "ALARM (on)" if values["los"] else "off"))
    if values.get("pon_state"):
        rows.append(("optical", "PON registration", values["pon_state"]))
    if values.get("wan"):
        rows.append(("wan", "WAN state", f"{values['wan']} ({values.get('wan_raw', '')})"))
    if values.get("wan_session_s") is not None:
        rows.append(("wan", "WAN session duration", f"{values['wan_session_s']:,} s"))
    if values.get("wan_address"):
        rows.append(("wan", "WAN address class", values["wan_address"] + " (address not stored)"))
    for port, d in sorted((values.get("lan") or {}).items()):
        txt = d.get("link") or "?"
        if d.get("speed_mbps"):
            txt += f", {d['speed_mbps']}M"
        if d.get("duplex"):
            txt += f" {d['duplex']}"
        rows.append(("local", f"LAN{port}", txt))
    if values.get("uptime_s") is not None:
        rows.append(("management", "Router uptime", f"{values['uptime_s']:,} s"))
    if values.get("cpu_pct") is not None:
        rows.append(("management", "CPU", f"{values['cpu_pct']:g} %"))
    if values.get("memory_pct") is not None:
        rows.append(("management", "Memory", f"{values['memory_pct']:g} %"))
    for a in values.get("alarms") or ():
        rows.append(("management", "Alarm", a))
    return rows


def chronological(records: list[dict]) -> list[dict]:
    items = [r for r in records if isinstance(r.get("data"), dict)][:400]
    return sorted(items, key=lambda r: (r["data"].get("observed_ms", r.get("ts_ms", 0)), r.get("id", "")))


def latest_values(records: list[dict]) -> dict:
    """Most recent known value per field with the observation it came from."""
    out: dict = {}
    for rec in chronological(records):
        d = rec["data"]
        t = d.get("observed_ms")
        for key in ("wan", "wan_raw", "wan_address", "los", "pon_state", "pon_o_state", "cpu_pct", "memory_pct",
                    "uptime_s", "boot_ms", "wan_session_s", "wan_since_ms", "alarms"):
            if d.get(key) is not None:
                out[key] = {"value": d[key], "observed_ms": t, "source": d.get("source")}
        for key, val in (d.get("optical") or {}).items():
            out[f"optical.{key}"] = {"value": val, "observed_ms": t, "source": d.get("source")}
        for port, val in (d.get("lan") or {}).items():
            out[f"lan.{port}"] = {"value": val, "observed_ms": t, "source": d.get("source")}
    return out


def events(records: list[dict]) -> list[dict]:
    """Timeline events derived from router records (all planes)."""
    out = []
    chain = chronological(records)
    prev_lan: dict[str, tuple[str, int]] = {}
    prev_wan: tuple[str, int] | None = None
    seen_boot: set[int] = set()
    seen_wan: set[int] = set()
    for rec in chain:
        d = rec["data"]
        t = d.get("observed_ms")
        src = d.get("source")
        if d.get("boot_ms") is not None and d["boot_ms"] // 60000 not in seen_boot:
            seen_boot.add(d["boot_ms"] // 60000)
            out.append({"ts_ms": d["boot_ms"], "plane": "management", "title": "Router boot (derived from uptime)",
                        "detail": f"uptime {d['uptime_s']:,} s at {t}", "severity": "info", "derived": True, "source": src})
        if d.get("wan_since_ms") is not None and d["wan_since_ms"] // 60000 not in seen_wan:
            seen_wan.add(d["wan_since_ms"] // 60000)
            out.append({"ts_ms": d["wan_since_ms"], "plane": "wan", "title": "Router WAN session started (derived)",
                        "detail": f"session {d['wan_session_s']:,} s at observation", "severity": "info", "derived": True, "source": src})
        if d.get("los") is not None:
            out.append({"ts_ms": t, "plane": "optical", "title": "LOS alarm reported" if d["los"] else "LOS off",
                        "severity": "critical" if d["los"] else "ok", "derived": False, "source": src})
        if (d.get("optical") or {}).get("rx_dbm") is not None:
            out.append({"ts_ms": t, "plane": "optical", "title": f"Rx {d['optical']['rx_dbm']:.2f} dBm",
                        "severity": "neutral", "derived": False, "source": src})
        if d.get("wan"):
            sev = {"connected": "ok", "disconnected": "critical", "connecting": "warning"}.get(d["wan"], "neutral")
            changed = prev_wan is not None and prev_wan[0] != d["wan"]
            out.append({"ts_ms": t, "plane": "wan", "title": f"WAN {d['wan']}" + (" (changed)" if changed else ""),
                        "severity": sev, "derived": False, "source": src,
                        "start_ms": prev_wan[1] if changed else None})
            prev_wan = (d["wan"], t)
        for port, val in (d.get("lan") or {}).items():
            link = val.get("link")
            if not link:
                continue
            p = prev_lan.get(port)
            if p and p[0] != link:
                out.append({"ts_ms": t, "start_ms": p[1], "plane": "local", "title": f"LAN{port} {p[0]} → {link}",
                            "severity": "critical" if link == "down" else "ok", "derived": False, "source": src})
            elif not p:
                out.append({"ts_ms": t, "plane": "local", "title": f"LAN{port} {link}",
                            "severity": "neutral" if link == "up" else "warning", "derived": False, "source": src})
            prev_lan[port] = (link, t)
        for a in d.get("alarms") or ():
            out.append({"ts_ms": t, "plane": "management", "title": f"Alarm: {a[:60]}", "severity": "warning",
                        "derived": False, "source": src})
        for e in d.get("log_events") or ():
            out.append({"ts_ms": e["ts_ms"], "plane": e["category"] if e["category"] != "other" else "management",
                        "title": e["text"][:80], "severity": e.get("severity", "info"), "derived": False,
                        "source": "log", "router_clock": True})
    out.sort(key=lambda e: e["ts_ms"])
    return out
