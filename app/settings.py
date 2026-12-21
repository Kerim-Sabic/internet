"""Local-only settings and typed validation at the UI / recorder boundary."""
from __future__ import annotations

import ipaddress
import os
import re
import uuid
from pathlib import Path
from urllib.parse import urlsplit

PATH_LABELS = ("Ethernet", "Wi-Fi", "USB", "Unknown")
ROLES = ("POS", "Kitchen printer", "Bar printer", "Receipt printer", "Printer", "AP",
         "Server", "Workstation", "Other")
STAFF = ("Order failed", "POS froze", "Kitchen ticket missing", "Receipt did not print",
         "Payment issue", "Internet unavailable", "Staff Wi-Fi issue", "Other")
CHANGES = ("Smart switch installed", "25 m cable installed", "POS moved to Ethernet",
           "Cable replaced", "Router replaced", "Access point replaced", "ISP intervention",
           "DNS changed externally", "Firmware updated externally", "Power interruption",
           "Other maintenance")
DEFAULTS = {
    "site": "Vera Italia", "expected_gateway": "192.168.100.1",
    "expected_ssid": "", "site_confirmed": False, "devices": [], "external": False,
    "cloud_url": "", "cloud_status": 200, "mode": "engineer", "language": "en",
    "seconds": 900, "trading_start": 12, "trading_end": 21, "prevent_sleep": False,
    "startup": False, "onboarded": False, "raw_days": 30, "minute_days": 365,
    "summary_days": 1825, "incident_days": 730, "evidence_days": 730,
    "automatic_reports": True, "notify_local": False, "quiet_start": 22, "quiet_end": 8,
    "severity": "confirmed", "cooldown": 600, "remote_enabled": False,
    "ethernet_guid": "", "wifi_guid": "", "merge_seconds": 15,
    "confirmed_links": [], "ipv6": False, "ethernet_network": "", "wifi_network": "",
}
PRIVATE = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def home() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share")
    return base / "VeraNOC"


def clean(text: str, length: int = 80) -> str:
    return " ".join(str(text).split())[:length]


def private_address(text: str) -> str:
    ip = ipaddress.IPv4Address(text.strip())
    if not any(ip in network for network in PRIVATE):
        raise ValueError("Use the confirmed private IPv4 address on the local network.")
    return str(ip)


def device(name: str, role: str, connection: str, address: str, device_id: str = "") -> dict:
    name = clean(name)
    if not name or role not in ROLES or connection not in PATH_LABELS:
        raise ValueError("A device name, role and connection type are required.")
    if connection == "USB":
        address = ""
    else:
        address = private_address(address)
    if device_id and not re.fullmatch(r"[a-f0-9]{32}", device_id):
        raise ValueError("Invalid device ID.")
    return dict(id=device_id or uuid.uuid4().hex, name=name, role=role,
                connection=connection, address=address)


def validate(values: dict) -> dict:
    cfg = {**DEFAULTS, **{k: v for k, v in values.items() if k in DEFAULTS}}
    for key, default in DEFAULTS.items():
        if type(cfg[key]) is not type(default):
            raise ValueError(f"Invalid value for {key}.")
    if cfg["mode"] not in ("manager", "engineer") or cfg["language"] not in ("en", "bs"):
        raise ValueError("Choose a valid mode and language.")
    if cfg["severity"] not in ("confirmed","warning"):
        raise ValueError("Choose a valid notification threshold.")
    for key in ("ethernet_network","wifi_network"):
        if cfg[key] and not re.fullmatch(r"[0-9a-f]{64}",cfg[key]):
            raise ValueError("The stored gateway identity is invalid.")
    if len(cfg["expected_ssid"])>128:
        raise ValueError("The Wi-Fi name is too long.")
    cfg["site"] = clean(cfg["site"], 64)
    cfg["expected_gateway"] = private_address(cfg["expected_gateway"])
    if not cfg["site"]:
        raise ValueError("Enter the site name.")
    if len(cfg["devices"]) > 16:
        raise ValueError("This installation supports up to 16 named devices.")
    devices = [device(d["name"], d["role"], d["connection"], d["address"], d["id"])
               for d in cfg["devices"]]
    active = [d["address"] for d in devices if d["address"]]
    if len({d["id"] for d in devices}) < len(devices) or len(set(active)) < len(active):
        raise ValueError("That device or address is already in the list.")
    cfg["devices"] = devices
    url = cfg["cloud_url"].strip()
    if url:
        u = urlsplit(url)
        if (u.scheme != "https" or not u.hostname or u.port not in (None, 443) or
                u.username is not None or u.password is not None or u.fragment or u.query or
                not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::443)?(?:/[A-Za-z0-9._~/-]*)?", url)
                or len(url) > 300 or "." not in u.hostname):
            raise ValueError("Use an approved HTTPS health URL without tokens, query or credentials.")
        try:
            ipaddress.ip_address(u.hostname)
        except ValueError:
            pass
        else:
            raise ValueError("Health endpoints must have a public DNS name.")
    cfg["cloud_url"] = url
    for key, lo, hi in (("raw_days", 1, 365), ("minute_days", 30, 3650),
                        ("summary_days", 365, 36500), ("incident_days", 30, 36500),
                        ("evidence_days", 30, 36500), ("seconds", 60, 31 * 86400),
                        ("cloud_status", 200, 299), ("merge_seconds", 0, 300),
                        ("quiet_start", 0, 23), ("quiet_end", 0, 23), ("cooldown", 60, 86400),
                        ("trading_start", 0, 23), ("trading_end", 1, 24)):
        if not lo <= cfg[key] <= hi:
            raise ValueError(f"{key} must be between {lo} and {hi}.")
    if cfg["trading_start"] >= cfg["trading_end"]:
        raise ValueError("Closing time must be later than opening time.")
    if cfg["minute_days"] < cfg["raw_days"] or cfg["summary_days"] < cfg["minute_days"]:
        raise ValueError("Retain summaries at least as long as their source observations.")
    return cfg
