"""Verified hardware facts, their primary sources, and the site's planned cabling.

Facts are limited to what the cited vendor documents state.  Where the
documents are silent the capability is recorded as 'not documented' or 'not
verified' for this revision, and the application never assumes it.  Sources were read on 2026-12-21.
"""
from __future__ import annotations

ACCESSED = "2026-12-21"

SOURCES = {
    "S1": {
        "title": "TP-Link support download page, TL-SG105E hardware V5.40 (UAE site)",
        "url": "https://www.tp-link.com/ae/support/download/tl-sg105e/v5.40/",
        "date": f"accessed {ACCESSED}",
    },
    "S2": {
        "title": "TL-SG105E(UN) V5.40 & TL-SG108E(UN) V6.40 & TL-SG116E(UN) V2.40 Datasheet",
        "url": "https://www.tp-link.com/ae/document/123906/",
        "file": ("https://static.tp-link.com/upload/product-overview/2026/202606/20260612/"
                 "TL-SG105E(UN) V5.40&TL-SG108E(UN) V6.40&TL-SG116E(UN) V2.40_Datasheet.pdf"),
        "date": "file Last-Modified 2026-06-12",
    },
    "S3": {
        "title": "Easy Smart Configuration Utility User Guide (1910013735, 86 pages)",
        "url": "https://www.tp-link.com/ae/document/13823/",
        "file": ("https://static.tp-link.com/upload/manual/2025/202510/20251023/"
                 "1910013735_Easy Smart Configuration Utility_UG_1022.pdf"),
        "date": "file Last-Modified 2025-10-23",
    },
}

SWITCH = {
    "model": "TL-SG105E",
    "hardware": "V5.40",
    "name": "5-Port Gigabit Easy Smart Switch",
    "ports": 5,
    # Front view in the datasheet product picture (S2): ports 1..5 left to right,
    # port 5 in its own frame, Power LED to the right of port 5, two LEDs above
    # each jack labelled '1000M' and '10M/100M'.
    "port_order": (1, 2, 3, 4, 5),
    "facts": (
        ("Interfaces", "5 × 10/100/1000 Mbps RJ45, auto MDI/MDI-X, auto-negotiation", "S2"),
        ("Switching capacity / forwarding", "10 Gbps / 7.44 Mpps", "S2"),
        ("MAC table / buffer / jumbo", "2K / 1 Mbit / 16 KB", "S2"),
        ("Power", "External adapter 5 V / 0.6 A, max 2.82 W, fanless", "S2"),
        ("Management", "Web-based GUI and Easy Smart Configuration Utility (the methods the datasheet lists)", "S2"),
        ("Monitoring", "Port Statistics, Port Mirror, Cable Test, Loop Prevention", "S3 p.41"),
        ("Port Statistics fields", "Port, Status, Link Status, TxGoodPkt, TxBadPkt, RxGoodPkt, RxBadPkt; Clear and Refresh buttons", "S3 p.42"),
        ("BadPkt meaning", "Frames > 1518 bytes, < 64 bytes or with bad FCS. With jumbo frames, 1519–10000 byte frames count as Good AND Bad and are forwarded", "S3 p.43"),
        ("Port Setting", "Status Enable/Disable; Speed/Duplex Config and Actual (e.g. 'LinkDown', '1000MF'); Flow Control", "S3 p.32"),
        ("Cable Test", "Per port Test / Test All; result Normal, Close (or Short), Open, Crosstalk; Cable Fault Distance (m)", "S3 p.46–47"),
        ("System Info", "Description, MAC, IP, mask, gateway, firmware and hardware version (the documented page shows no uptime field)", "S3 p.15"),
    ),
}

# What VERA NOC may rely on.  'operator-read' means a person can read it on the
# vendor's own web page.  'not documented' / 'not verified' describe what the cited
# documents for this revision show, not a claim about every firmware.
CAPABILITIES = (
    ("Port counters (TxGoodPkt/TxBadPkt/RxGoodPkt/RxBadPkt)", "operator-read", "Web GUI Monitoring > Port Statistics (S3 p.42)"),
    ("Admin status and link state per port", "operator-read", "Port Statistics Status / Link Status (S3 p.42)"),
    ("Actual speed / duplex", "operator-read", "Switching > Port Setting, 'Actual' column (S3 p.32)"),
    ("Cable diagnostics", "maintenance only", "Monitoring > Cable Test (S3 p.46). The guide does not say whether a test interrupts the link; VERA treats it as disruptive"),
    ("Byte counters / bandwidth", "not documented", "Port Statistics in S3 (p.42) lists packet counters only; VERA derives no bandwidth from packets"),
    ("Separate CRC / FCS counter", "not documented", "BadPkt combines oversize, undersize and bad-FCS frames (S3 p.43), so VERA does not label it CRC"),
    ("Switch uptime / reboot time", "not documented", "The System Info page in S3 (p.15) shows no uptime; a reboot is known only if the operator records it"),
    ("Automated readout (SNMP, syslog, API, CLI)", "not verified", "None is listed in the S2 Management section or in S3; no supported automated readout has been verified for this revision, so VERA uses none"),
    ("Counter width / rollover point", "undocumented", "Not stated in S2 or S3; a decrease is reported as a discontinuity, never guessed"),
    ("Port LED state", "not observed", "LEDs exist on the device (S2 picture) but VERA cannot see them; they are drawn unlit"),
    ("Automatic discovery", "not used", "The vendor Utility searches the network (S3 p.9); VERA does not, by design"),
)

ROUTER = {
    "model": "HG8247U",
    "vendor": "Huawei",
    "kind": "GPON optical network terminal / router",
    "note": ("No Huawei document was consulted for this module. Every router value is an "
             "authorised reading that the operator pasted, typed or imported from a local "
             "screenshot or log file. Port count, label wording and alarm names are not "
             "assumed; the parser recognises common wordings and the operator confirms the "
             "preview before anything is saved."),
}

ROUTER_CAPABILITIES = (
    ("Optical Rx / Tx power (dBm), LOS, PON registration", "operator-read", "Pasted readings or local screenshot"),
    ("WAN state and session duration", "operator-read", "Pasted readings; session start is derived from the observation time"),
    ("Router uptime", "operator-read", "Pasted readings; boot time is derived from the observation time"),
    ("LAN1 / LAN2 link, speed, duplex", "operator-read", "Pasted readings"),
    ("CPU / memory / alarms", "operator-read", "Pasted readings"),
    ("Optical power thresholds", "not assumed", "Only a reference range printed by the router itself is shown, labelled as such"),
    ("TR-069, SNMP, telnet, HTTP API", "not used", "No access, no credentials, no automatic polling"),
)

# Planned cabling supplied for this site.  'planned' means not yet confirmed on
# site by the operator; the UI says so wherever the plan is shown.
PORT_PLAN = (
    {"port": 1, "role": "Uplink", "peer": "Huawei HG8247U LAN2", "cable": "CAT6 S/FTP", "length_m": 25.0, "status": "planned"},
    {"port": 2, "role": "POS", "peer": "POS terminal", "cable": "patch", "length_m": 0.5, "status": "planned"},
    {"port": 3, "role": "Monitoring", "peer": "Surface dock (this PC)", "cable": "patch", "length_m": 0.5, "status": "planned"},
    {"port": 4, "role": "Spare", "peer": "", "cable": "", "length_m": None, "status": "planned"},
    {"port": 5, "role": "Spare", "peer": "", "cable": "", "length_m": None, "status": "planned"},
)

PLANES = {
    "management": "Management plane: what the device's own admin page reports about itself (status, uptime, CPU). Reachable management does not prove forwarding.",
    "forwarding": "Forwarding plane: packets the switch counted as transmitted or received per port.",
    "local": "Local links: Ethernet link state between neighbouring devices (switch ports, router LAN ports).",
    "optical": "Optical: GPON fibre signal at the router (LOS, PON registration, Rx/Tx dBm).",
    "wan": "WAN: the provider session/IP service on top of the optical link.",
}


# Topology edge ids (app.ui.topology) whose on-site confirmation also confirms a port's cabling.
CONFIRM_EDGES = {1: "lan2", 2: "sw_pos", 3: "sw_dock"}


def port_plan(settings: dict | None = None) -> list[dict]:
    """The planned port map.

    settings['confirmed_links'] (topology edge ids confirmed by the operator) marks
    ports 01–03 'confirmed'; settings['switch_plan'] may replace entries explicitly.
    """
    plan = {p["port"]: dict(p) for p in PORT_PLAN}
    confirmed = {str(x) for x in ((settings or {}).get("confirmed_links") or ())}
    for port, edge in CONFIRM_EDGES.items():
        if edge in confirmed:
            plan[port]["status"] = "confirmed"
    for item in (settings or {}).get("switch_plan") or ():
        try:
            port = int(item.get("port"))
        except (TypeError, ValueError, AttributeError):
            continue
        if port in plan:
            for key in ("role", "peer", "cable", "length_m", "status"):
                if key in item:
                    plan[port][key] = item[key]
    return [plan[p] for p in SWITCH["port_order"]]


def source_line(key: str) -> str:
    s = SOURCES[key]
    return f"[{key}] {s['title']} — {s['url']} ({s['date']})"
