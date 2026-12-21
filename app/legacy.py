"""Read-only importer and independent analytics for legacy wireless recordings.

All data handled by this module is strictly separated from live VERA NOC
measurements and explicitly labeled ``LEGACY — WIRELESS MEASUREMENTS``.

Public API:
    - ``LEGACY_LABEL``
    - ``import_recordings(source: pathlib.Path, destination: pathlib.Path) -> dict``
    - ``summary(destination: pathlib.Path) -> dict``
"""
from __future__ import annotations

import csv
import hashlib
import io
import ipaddress
import json
import math
import os
import pathlib
import re
import sqlite3
import statistics
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

LEGACY_LABEL = "LEGACY — WIRELESS MEASUREMENTS"
LEGACY_LABEL_BS = "NASLIJEĐENO — BEŽIČNA MJERENJA"
SCHEMA_VERSION = "1"
SARAJEVO_TZ_NAME = "Europe/Sarajevo"
SARAJEVO_TZ = ZoneInfo(SARAJEVO_TZ_NAME)

DAYTIME_START_HOUR = 6
DAYTIME_END_HOUR = 22  # Exclusive: 06:00-21:59 daytime, 22:00-05:59 night
MIN_INTERVALS_FOR_GAP_ANALYSIS = 5
MIN_GAP_THRESHOLD_SECONDS = 10.0
GAP_CADENCE_MULTIPLIER = 3.0
MAX_EPISODE_DETAIL_ITEMS = 200
MAX_GAP_DETAIL_ITEMS = 200
MAX_LOG_PREVIEW_ITEMS = 50
MAX_CERT_SAMPLE_ITEMS = 100

# Network classification ranges (explicit RFC 1918 + link-local + loopback + RFC 5737 test nets)
_RFC1918_NETS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("fc00::/7"),
)
_LINK_LOCAL_NETS = (
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("fe80::/10"),
)
_LOOPBACK_NETS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
)
_DOC_TEST_NETS = (
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
    ipaddress.ip_network("2001:db8::/32"),
)

# Sensitive file exclusion patterns (checked strictly before opening any file)
_SENSITIVE_FILENAME_RE = re.compile(
    r"(?i)("
    r"wifi[-_\s]*private|wlan[-_\s]*private|"
    r"(?:^|[-_.\s])(private|secret|secrets|password|passwords|passwd|"
    r"credential|credentials|creds|passphrase|psk|wpa[-_]?key|apikey|api[-_]?key|token|tokens)(?:$|[-_.\s])|"
    r"^\.env(?:\.|$)"
    r")"
)
_SENSITIVE_EXTENSIONS = frozenset({".key", ".pem", ".pfx", ".p12", ".ppk", ".kdbx", ".jks", ".crtkey"})

# Sensitive CSV column headers whose values must never be stored
_SENSITIVE_COLUMN_RE = re.compile(
    r"(?i)(?:^|[^a-z0-9])("
    r"password|passwd|pwd|psk|passphrase|secret|token|api[_-]?key|auth[_-]?key|"
    r"credential|cred|private[_-]?key|wifi[_-]?key|wlan[_-]?key|wpa[_-]?key|"
    r"key[_-]?content|bearer|shared[_-]?key|security[_-]?key|network[_-]?key"
    r")(?:$|[^a-z0-9])"
)

# Redaction patterns for free text, error fields, and raw log lines
_SECRET_KV_RE = re.compile(
    r"(?i)\b("
    r"key\s*content|password|passwd|passphrase|psk|wpa[23]?[-_\s]*key|"
    r"shared[-_\s]*secret|secret|api[-_\s]*key|access[-_\s]*token|"
    r"auth[-_\s]*token|token|authorization|credential|wifi[-_\s]*key|network[-_\s]*key"
    r")(\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;|\]}]+)"
)
_BEARER_RE = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9\-._~+/]+=*")
_URL_CRED_RE = re.compile(r"(?i)(https?://)([^/\s:@]+:[^/\s@]+)(@)")

# Folder naming patterns (Network-*/Part-*)
_NETWORK_DIR_RE = re.compile(r"(?i)^network[-_\s].+$")
_PART_DIR_RE = re.compile(r"(?i)^part[-_\s].+$")

# File role matchers
_CANONICAL_SAMPLES_RE = re.compile(r"(?i)^restaurantwatch[-_\s]*live[-_\s]*samples\.csv$")
_EVENTS_FILE_RE = re.compile(r"(?i)^(?:.*[-_\s])?events\.txt$")
_INCIDENTS_FILE_RE = re.compile(r"(?i)^(?:.*[-_\s])?incidents\.txt$")

# Timestamp patterns
_ISO_TS_RE = re.compile(
    r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})"
    r"[T\s](\d{1,2}):(\d{2})(?::(\d{2})(?:[.,](\d{1,6}))?)?"
    r"(?:\s*(Z|UTC|GMT|CET|CEST|[+-]\d{2}:?\d{2}))?$",
    re.IGNORECASE,
)
_DOT_DMY_TS_RE = re.compile(
    r"^(\d{1,2})\.(\d{1,2})\.(\d{4})\.?"
    r"\s+(\d{1,2}):(\d{2})(?::(\d{2})(?:[.,](\d{1,6}))?)?"
    r"(?:\s*(AM|PM))?"
    r"(?:\s*(Z|UTC|GMT|CET|CEST|[+-]\d{2}:?\d{2}))?$",
    re.IGNORECASE,
)
_SEP_DMY_MDY_TS_RE = re.compile(
    r"^(\d{1,2})([/-])(\d{1,2})\2(\d{4})"
    r"[T\s](\d{1,2}):(\d{2})(?::(\d{2})(?:[.,](\d{1,6}))?)?"
    r"(?:\s*(AM|PM))?"
    r"(?:\s*(Z|UTC|GMT|CET|CEST|[+-]\d{2}:?\d{2}))?$",
    re.IGNORECASE,
)
_LOG_LEADING_TS_RE = re.compile(
    r"^\s*[\[\(]?"
    r"("
    r"\d{4}[-/]\d{1,2}[-/]\d{1,2}[T\s]\d{1,2}:\d{2}(?::\d{2}(?:[.,]\d{1,6})?)?(?:\s*(?:Z|UTC|GMT|CET|CEST|[+-]\d{2}:?\d{2}))?"
    r"|"
    r"\d{1,2}\.\d{1,2}\.\d{4}\.?\s+\d{1,2}:\d{2}(?::\d{2}(?:[.,]\d{1,6})?)?(?:\s*(?:AM|PM))?(?:\s*(?:Z|UTC|GMT|CET|CEST|[+-]\d{2}:?\d{2}))?"
    r"|"
    r"\d{1,2}[/-]\d{1,2}[/-]\d{4}\s+\d{1,2}:\d{2}(?::\d{2}(?:[.,]\d{1,6})?)?(?:\s*(?:AM|PM))?(?:\s*(?:Z|UTC|GMT|CET|CEST|[+-]\d{2}:?\d{2}))?"
    r")"
    r"[\]\)]?",
    re.IGNORECASE,
)

# Value classification tokens
_SUCCESS_TOKENS = frozenset({
    "ok", "pass", "passed", "true", "success", "succeeded", "up", "reachable",
    "online", "alive", "valid", "healthy", "yes", "connected",
})
_FAILURE_TOKENS = frozenset({
    "fail", "failed", "failure", "false", "down", "unreachable", "offline",
    "timeout", "timedout", "timed_out", "timed out", "error", "err", "refused",
    "connection_refused", "network_unreachable", "host_unreachable",
    "dns_failure", "tls_failure", "ssl_failure", "cert_failure", "cert_error",
    "nxdomain", "servfail", "unexpected_response", "no", "disconnected", "dead",
    "invalid", "expired", "revoked", "untrusted",
})
_UNKNOWN_TOKENS = frozenset({
    "", "na", "n/a", "none", "null", "nan", "-", "--", "unknown", "skipped",
    "skip", "not_tested", "untested", "unverified", "monitoring_gap", "gap",
    "interface_unavailable", "permission_denied", "probe_error",
    "target_unverified", "self_assigned_address",
})

# Semantic classification regexes
_MICROSOFT_RE = re.compile(
    r"(?i)(?:^|[^a-z0-9])("
    r"microsoft|msft|msftconnecttest|msftncsi|windowsupdate|windows\.com|"
    r"office\.com|office365|live\.com|outlook\.com|azure|login\.microsoftonline"
    r")(?:$|[^a-z0-9])"
)
_CERT_FAILURE_RE = re.compile(
    r"(?i)("
    r"tls[_\s-]*fail|tls[_\s-]*error|tls[_\s-]*handshake|ssl[_\s-]*fail|ssl[_\s-]*error|"
    r"ssl[_\s-]*handshake|cert(?:ificate)?[_\s-]*(?:fail|error|invalid|expired|revok|untrust|mismatch|chain|verif|valid)|"
    r"(?:invalid|expired|revoked|untrusted|self[-_\s]*signed|bad)[_\s-]*cert(?:ificate)?|"
    r"remotecertificate|untrustedroot|authenticationexception|"
    r"certificate_verify_failed|cert_e_|sec_e_|trust_e_|x509|pkix|"
    r"hostname[_\s-]*mismatch|name[_\s-]*mismatch|unable to get local issuer|"
    r"chain[_\s-]*error|revocation[_\s-]*(?:check|offline|fail)|cert_failure|tls_failure"
    r")"
)
_CERT_POSITIVE_RE = re.compile(
    r"(?i)^\s*(?:cert(?:ificate)?\s*[:=]?\s*)?(?:ok|valid|passed|true|trusted|none|no\s+error)\s*$"
)
_DNS_HINT_RE = re.compile(
    r"(?i)(?:^|[^a-z0-9]|router|local|lan|gw|gateway|public|indep|independent|external|system|bare|cloudflare|google|quad9)"
    r"(dns|resolver|nslookup|resolve|doh|dot)(?:$|[^a-z0-9])"
)
_ROUTER_HINT_RE = re.compile(
    r"(?i)(?:^|[^a-z0-9])("
    r"router|gateway|gw|modem|isp[-_]?router|local[-_]?dns|lan[-_]?dns|dhcp[-_]?dns|default[-_]?gw"
    r")(?:$|[^a-z0-9]|dns)"
)
_INDEPENDENT_DNS_HINT_RE = re.compile(
    r"(?i)(?:^|[^a-z0-9])("
    r"independent|indep|public|external|cloudflare|google|quad9|opendns|nextdns|adguard|cf[-_]?dns"
    r")(?:$|[^a-z0-9]|dns)"
)
_LOCAL_HINT_RE = re.compile(
    r"(?i)(?:^|[^a-z0-9])("
    r"gateway|router|gw|lan|local|modem|ap|access[-_]?point|printer|pos|kds|switch|localhost"
    r")(?:$|[^a-z0-9])"
)
_EXTERNAL_HINT_RE = re.compile(
    r"(?i)(?:^|[^a-z0-9])("
    r"external|internet|wan|cloudflare|google|quad9|microsoft|msft|apple|amazon|aws|azure|"
    r"github|fastly|akamai|connectivity|captive|public|opendns|hetzner|example"
    r")(?:$|[^a-z0-9])"
)
_HTTPS_HINT_RE = re.compile(r"(?i)(?:^|[^a-z0-9])(https|http|tls|ssl|cert|certificate|web|url)(?:$|[^a-z0-9])")
_CERT_PROBE_HINT_RE = re.compile(
    r"(?i)(?:^|[^a-z0-9])(cert|certificate|cert_?valid|cert_?validation|x509|tls_?verify|ssl_?verify)(?:$|[^a-z0-9])"
)
_PING_TCP_HINT_RE = re.compile(r"(?i)(?:^|[^a-z0-9])(ping|icmp|tcp|port|connect|socket)(?:$|[^a-z0-9])")
_DOMAIN_RE = re.compile(r"(?i)\b([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.(?:com|net|org|io|ba|eu|de|uk|gov|edu|test|example|cloud|dev|app))\b")
_IPV4_RE = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])")
_UNDERSCORE_IPV4_RE = re.compile(r"(?i)(?:^|[^0-9])(\d{1,3}_\d{1,3}_\d{1,3}_\d{1,3})(?:$|[^0-9])")
_LATENCY_VALUE_RE = re.compile(r"^\s*([+-]?\d+(?:[.,]\d+)?)\s*(ms|msec|s|sec)?\s*$", re.IGNORECASE)

# Metadata columns that are context rather than failure probes
_METADATA_COL_RE = re.compile(
    r"(?i)^("
    r"id|row|row_?id|seq|sequence|index|sample_?id|no|num|number|"
    r"network|part|folder|file|source|host_?name|computer|machine|device_?name|"
    r"adapter|interface|nic|iface|path|medium|connection_?type|"
    r"ssid|bssid|wifi_?ssid|wifi_?bssid|channel|band|freq|frequency|"
    r"rssi|rssi_?dbm|signal|signal_?pct|signal_?percent|signal_?quality|wifi_?signal(?:_?pct)?|wifi_?rssi|wifi_?quality|"
    r"rx_?mbps|tx_?mbps|link_?speed|speed_?mbps|phy|radio|"
    r"rx_?bytes|tx_?bytes|rx_?packets|tx_?packets|rx_?errors|tx_?errors|rx_?discards|tx_?discards|"
    r"notes?|comment|comments|remarks?|tag|tags|label|phase|session|generation|interval_?ms"
    r")$"
)

# Long-format role column matchers
_TS_COL_RE = re.compile(
    r"(?i)^(timestamp|time|datetime|date_?time|ts|recorded_?at|sampled_?at|utc|utc_?time|"
    r"timestamp_?utc|timestamp_?local|local_?time|created_?at|time_?utc|time_?local|epoch|unix_?time|timestamp_?ms)$"
)
_DATE_ONLY_COL_RE = re.compile(r"(?i)^(date|local_?date|utc_?date|datum)$")
_TIME_ONLY_COL_RE = re.compile(r"(?i)^(time|local_?time|utc_?time|vrijeme)$")
_TARGET_COL_RE = re.compile(
    r"(?i)^(target|host|endpoint|probe|destination|dest|server|address|ip|url|service|check|test|probe_?name|target_?name)$"
)
_KIND_COL_RE = re.compile(
    r"(?i)^(kind|type|probe_?type|probe_?kind|category|protocol|test_?type|check_?type)$"
)
_STATUS_COL_RE = re.compile(
    r"(?i)^(status|outcome|result|ok|success|state|reachable|alive|pass|passed|up|connected|is_?ok|is_?up|is_?success)$"
)
_LATENCY_COL_RE = re.compile(
    r"(?i)^(latency|latency_?ms|rtt|rtt_?ms|duration_?ms|elapsed_?ms|time_?ms|response_?time|response_?ms|ping_?ms|ms)$"
)
_ERROR_COL_RE = re.compile(
    r"(?i)^(error|error_?msg|error_?message|err|reason|detail|details|message|failure_?reason|"
    r"tls_?error|cert_?error|certificate_?error|ssl_?error|cert|certificate|tls|ssl|status_?text|http_?status|status_?code|rcode)$"
)
_RESOLVER_COL_RE = re.compile(
    r"(?i)^(resolver|dns_?server|nameserver|name_?server|dns_?resolver|dns_?ip)$"
)

# Wide-format suffix decomposition
_WIDE_SUFFIX_RE = re.compile(
    r"(?i)^(.+?)[_\s.-]+("
    r"ok|up|pass|passed|success|status|outcome|result|state|reachable|alive|"
    r"ms|msec|latency|latency_?ms|rtt|rtt_?ms|duration_?ms|time_?ms|response_?ms|"
    r"error|err|error_?msg|error_?message|reason|detail|details|message|"
    r"cert|certificate|cert_?error|tls_?error|ssl_?error|tls|ssl|http_?status|status_?code|rcode"
    r")$"
)


def _now_utc_ms() -> int:
    return int(time.time() * 1000)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _is_sensitive_file(path: pathlib.Path) -> bool:
    name = path.name
    if path.suffix.lower() in _SENSITIVE_EXTENSIONS:
        return True
    if _SENSITIVE_FILENAME_RE.search(name):
        return True
    # Also exclude files inside clearly private/secret subdirectories
    for part in path.parts[:-1]:
        if re.search(r"(?i)(?:^|[-_.\s])(wifi[-_\s]*private|secrets?|credentials?)(?:$|[-_.\s])", part):
            return True
    return False


def _is_sensitive_column(header: str) -> bool:
    return bool(_SENSITIVE_COLUMN_RE.search(header.strip()))


def _redact_text(text: str) -> str:
    if not text:
        return text
    out = _URL_CRED_RE.sub(r"\1[REDACTED]\3", text)
    out = _SECRET_KV_RE.sub(r"\1\2[REDACTED]", out)
    out = _BEARER_RE.sub(r"\1[REDACTED]", out)
    return out


def _extract_network_part(rel_parts: tuple[str, ...]) -> tuple[str | None, str | None]:
    network_label: str | None = None
    part_label: str | None = None
    for part in rel_parts:
        if network_label is None and _NETWORK_DIR_RE.match(part):
            network_label = part
        elif part_label is None and _PART_DIR_RE.match(part):
            part_label = part
    return network_label, part_label


def _classify_file_role(path: pathlib.Path) -> str | None:
    name = path.name
    suffix = path.suffix.lower()
    if _CANONICAL_SAMPLES_RE.match(name) or suffix in {".csv", ".tsv"}:
        return "samples_csv"
    if _EVENTS_FILE_RE.match(name):
        return "events_txt"
    if _INCIDENTS_FILE_RE.match(name):
        return "incidents_txt"
    return None


def _decode_bytes(raw: bytes) -> tuple[str, str, list[str]]:
    """Decode raw bytes safely across UTF-8, UTF-16, CP1250, CP1252, or fallback."""
    warnings: list[str] = []
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        text = raw.decode("utf-16", errors="replace")
        enc = "utf-16"
    elif raw.startswith(b"\xef\xbb\xbf"):
        try:
            text = raw.decode("utf-8-sig")
            enc = "utf-8-sig"
        except UnicodeDecodeError:
            text = raw.decode("utf-8-sig", errors="replace")
            enc = "utf-8-sig-replace"
            warnings.append("Invalid byte sequences encountered in UTF-8-BOM file; replaced.")
    else:
        sample = raw[:4096]
        null_ratio = (sample.count(b"\x00") / len(sample)) if sample else 0.0
        if null_ratio > 0.2:
            # Likely UTF-16 without BOM
            even_nulls = sum(1 for i in range(0, len(sample), 2) if sample[i] == 0)
            odd_nulls = sum(1 for i in range(1, len(sample), 2) if sample[i] == 0)
            enc = "utf-16-le" if odd_nulls >= even_nulls else "utf-16-be"
            text = raw.decode(enc, errors="replace")
            warnings.append(f"Decoded BOM-less UTF-16 stream as {enc}.")
        else:
            try:
                text = raw.decode("utf-8")
                enc = "utf-8"
            except UnicodeDecodeError:
                # Try Central European Windows-1250 (Bosnian/Croatian/Serbian) before CP1252
                decoded = None
                enc = "utf-8-replace"
                for candidate in ("cp1250", "cp1252"):
                    try:
                        decoded = raw.decode(candidate)
                        enc = candidate
                        break
                    except UnicodeDecodeError:
                        continue
                if decoded is not None:
                    text = decoded
                else:
                    text = raw.decode("utf-8", errors="replace")
                    enc = "utf-8-replace"
                    warnings.append("Fallback UTF-8 replacement decoding used due to malformed bytes.")

    if "\x00" in text:
        text = text.replace("\x00", "")
        warnings.append("Embedded NUL bytes stripped during decoding.")
    return text, enc, warnings


def _detect_delimiter(lines: list[str]) -> str:
    """Detect CSV delimiter robustly without relying on fragile csv.Sniffer."""
    candidates = [",", ";", "\t", "|"]
    sample_lines = [ln for ln in lines[:25] if ln.strip() and not ln.lstrip().startswith("#TYPE")]
    if not sample_lines:
        return ","

    best_delim = ","
    best_score = (-1, -1.0, -1)
    for idx, delim in enumerate(candidates):
        counts: list[int] = []
        for ln in sample_lines:
            try:
                row = next(csv.reader([ln], delimiter=delim))
                counts.append(len(row))
            except csv.Error:
                counts.append(1)
        if not counts or counts[0] < 2:
            continue
        header_len = counts[0]
        matching = sum(1 for c in counts if c == header_len)
        consistency = matching / len(counts)
        # Prefer consistent multi-column split; tie-break by candidate order (, > ; > \t > |)
        score = (1 if consistency >= 0.7 else 0, consistency, min(header_len, 20), -idx)
        if score[:3] > best_score[:3] or (score[:3] == best_score[:3] and idx == 0):
            best_score = score[:3]
            best_delim = delim
    return best_delim


def _tz_from_token(token: str | None) -> tuple[timezone | ZoneInfo | None, str | None]:
    if not token:
        return None, None
    t = token.strip().upper()
    if t in {"Z", "UTC", "GMT"}:
        return timezone.utc, "explicit"
    if t == "CET":
        return timezone(timedelta(hours=1)), "explicit"
    if t == "CEST":
        return timezone(timedelta(hours=2)), "explicit"
    m = re.match(r"^([+-])(\d{2}):?(\d{2})$", t)
    if m:
        sign = 1 if m.group(1) == "+" else -1
        hours, mins = int(m.group(2)), int(m.group(3))
        if hours <= 14 and mins < 60:
            offset_sec = sign * (hours * 3600 + mins * 60)
            return timezone(timedelta(seconds=offset_sec)), "explicit"
    return None, None


def _prescan_date_order(raw_values: list[str]) -> str | None:
    """Inspect slash/dash XX/YY/YYYY timestamps across a file to determine DMY vs MDY without guessing."""
    has_first_gt_12 = False
    has_second_gt_12 = False
    has_distinct_le_12 = False
    has_any = False

    for val in raw_values:
        s = val.strip().strip("[]()")
        m = _SEP_DMY_MDY_TS_RE.match(s)
        if not m:
            continue
        has_any = True
        a, b = int(m.group(1)), int(m.group(3))
        if a > 12:
            has_first_gt_12 = True
        if b > 12:
            has_second_gt_12 = True
        if a <= 12 and b <= 12 and a != b:
            has_distinct_le_12 = True

    if not has_any:
        return None
    if has_first_gt_12 and has_second_gt_12:
        return "mixed"
    if has_first_gt_12:
        return "dmy"
    if has_second_gt_12:
        return "mdy"
    if has_distinct_le_12:
        return "ambiguous"
    return "unambiguous_equal"


def _parse_timestamp(
    raw: str,
    *,
    header_hint_utc: bool = False,
    date_order_hint: str | None = None,
    allow_epoch: bool = False,
) -> dict[str, Any]:
    """Parse ISO, European/Bosnian regional, or US regional timestamp with Sarajevo timezone awareness.

    Returns dict with keys:
      ok, utc_ms, sarajevo_iso, sarajevo_hour, day_period, tz_source, ambiguous, warning, format_kind
    """
    result: dict[str, Any] = {
        "ok": False,
        "utc_ms": None,
        "sarajevo_iso": None,
        "sarajevo_hour": None,
        "day_period": None,
        "tz_source": "missing",
        "ambiguous": False,
        "warning": None,
        "format_kind": None,
    }
    s = raw.strip().strip("[]()")
    if not s:
        return result

    # Numeric epoch handling (only when column explicitly indicates epoch/timestamp)
    if allow_epoch and re.match(r"^\d{10,13}(?:\.\d+)?$", s):
        try:
            num = float(s)
            if 1e12 <= num < 1e14:
                dt_utc = datetime.fromtimestamp(num / 1000.0, tz=timezone.utc)
            elif 1e9 <= num < 1e11:
                dt_utc = datetime.fromtimestamp(num, tz=timezone.utc)
            else:
                dt_utc = None
            if dt_utc is not None:
                return _finalize_parsed_dt(dt_utc, tz_source="explicit", format_kind="epoch")
        except (ValueError, OSError, OverflowError):
            return result

    naive: datetime | None = None
    tz_token: str | None = None
    format_kind: str | None = None

    m = _ISO_TS_RE.match(s)
    if m:
        year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hour, minute = int(m.group(4)), int(m.group(5))
        second = int(m.group(6) or 0)
        micro = int((m.group(7) or "").ljust(6, "0")[:6])
        tz_token = m.group(8)
        format_kind = "iso"
        try:
            naive = datetime(year, month, day, hour, minute, second, micro)
        except ValueError:
            return result
    else:
        m = _DOT_DMY_TS_RE.match(s)
        if m:
            day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
            hour, minute = int(m.group(4)), int(m.group(5))
            second = int(m.group(6) or 0)
            micro = int((m.group(7) or "").ljust(6, "0")[:6])
            ampm = m.group(8)
            tz_token = m.group(9)
            hour = _apply_ampm(hour, ampm)
            if hour is None:
                return result
            format_kind = "dmy_dot"
            try:
                naive = datetime(year, month, day, hour, minute, second, micro)
            except ValueError:
                return result
        else:
            m = _SEP_DMY_MDY_TS_RE.match(s)
            if m:
                first, second_num, year = int(m.group(1)), int(m.group(3)), int(m.group(4))
                hour, minute = int(m.group(5)), int(m.group(6))
                second = int(m.group(7) or 0)
                micro = int((m.group(8) or "").ljust(6, "0")[:6])
                ampm = m.group(9)
                tz_token = m.group(10)
                hour = _apply_ampm(hour, ampm)
                if hour is None:
                    return result

                if first > 12 and second_num <= 12:
                    day, month = first, second_num
                    format_kind = "dmy_sep"
                elif second_num > 12 and first <= 12:
                    month, day = first, second_num
                    format_kind = "mdy_sep"
                elif first == second_num and first <= 12:
                    day, month = first, second_num
                    format_kind = "equal_sep"
                elif date_order_hint == "dmy":
                    day, month = first, second_num
                    format_kind = "dmy_sep"
                elif date_order_hint == "mdy":
                    month, day = first, second_num
                    format_kind = "mdy_sep"
                else:
                    # Genuinely ambiguous day/month order: do NOT guess!
                    result["ambiguous"] = True
                    result["tz_source"] = "ambiguous"
                    result["warning"] = f"Ambiguous day/month order in timestamp '{s}'; not guessed."
                    result["format_kind"] = "ambiguous_sep"
                    return result

                try:
                    naive = datetime(year, month, day, hour, minute, second, micro)
                except ValueError:
                    return result

    if naive is None:
        return result

    tz_obj, tz_source = _tz_from_token(tz_token)
    warning: str | None = None
    ambiguous_flag = False

    if tz_obj is not None:
        dt_aware = naive.replace(tzinfo=tz_obj)
        dt_utc = dt_aware.astimezone(timezone.utc)
        assert tz_source is not None
    elif header_hint_utc:
        dt_utc = naive.replace(tzinfo=timezone.utc)
        tz_source = "header_utc"
    else:
        tz_source = "assumed_sarajevo"
        dt0 = naive.replace(tzinfo=SARAJEVO_TZ, fold=0)
        dt1 = naive.replace(tzinfo=SARAJEVO_TZ, fold=1)
        if dt0.utcoffset() != dt1.utcoffset():
            ambiguous_flag = True
            warning = (
                f"Local timestamp '{s}' falls in Europe/Sarajevo DST fall-back overlap hour; "
                "fold=0 (pre-transition offset) used and flagged."
            )
        dt_utc = dt0.astimezone(timezone.utc)
        roundtrip = dt_utc.astimezone(SARAJEVO_TZ).replace(tzinfo=None)
        if roundtrip != naive and not ambiguous_flag:
            ambiguous_flag = True
            warning = (
                f"Local timestamp '{s}' falls in nonexistent Europe/Sarajevo DST spring-forward hour."
            )

    return _finalize_parsed_dt(
        dt_utc,
        tz_source=tz_source,
        format_kind=format_kind,
        ambiguous=ambiguous_flag,
        warning=warning,
    )


def _apply_ampm(hour: int, ampm: str | None) -> int | None:
    if not ampm:
        return hour if 0 <= hour <= 23 else None
    if hour < 1 or hour > 12:
        return None
    u = ampm.upper()
    if u == "AM":
        return 0 if hour == 12 else hour
    if u == "PM":
        return 12 if hour == 12 else hour + 12
    return None


def _finalize_parsed_dt(
    dt_utc: datetime,
    *,
    tz_source: str,
    format_kind: str | None,
    ambiguous: bool = False,
    warning: str | None = None,
) -> dict[str, Any]:
    dt_local = dt_utc.astimezone(SARAJEVO_TZ)
    hour = dt_local.hour
    day_period = "daytime" if DAYTIME_START_HOUR <= hour < DAYTIME_END_HOUR else "night"
    return {
        "ok": True,
        "utc_ms": int(round(dt_utc.timestamp() * 1000)),
        "sarajevo_iso": dt_local.isoformat(timespec="milliseconds"),
        "sarajevo_hour": hour,
        "day_period": day_period,
        "tz_source": tz_source,
        "ambiguous": ambiguous,
        "warning": warning,
        "format_kind": format_kind,
    }


def _extract_ip(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    if not text:
        return None
    m = _IPV4_RE.search(text)
    if m:
        try:
            return ipaddress.ip_address(m.group(1))
        except ValueError:
            pass
    m_us = _UNDERSCORE_IPV4_RE.search(text)
    if m_us:
        candidate = m_us.group(1).replace("_", ".")
        try:
            return ipaddress.ip_address(candidate)
        except ValueError:
            pass
    # IPv6 literals inside tokens
    for tok in re.split(r"[\s,;/()\[\]]+", text):
        if ":" in tok and tok.count(":") >= 2:
            clean = tok.strip("[]")
            try:
                return ipaddress.ip_address(clean)
            except ValueError:
                continue
    return None


def _classify_ip_scope(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str:
    if any(ip in net for net in _RFC1918_NETS):
        return "rfc1918"
    if any(ip in net for net in _LINK_LOCAL_NETS):
        return "link_local"
    if any(ip in net for net in _LOOPBACK_NETS):
        return "loopback"
    if any(ip in net for net in _DOC_TEST_NETS):
        return "public"
    if ip.is_global:
        return "public"
    return "other_non_global"


def _normalize_ident(text: str) -> str:
    """Split CamelCase/PascalCase tokens so compound headers like RouterDNS or MicrosoftHTTPS match cleanly."""
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", s)
    return s


def _classify_probe_target(
    probe_key: str,
    *,
    kind_hint: str = "",
    target_hint: str = "",
    resolver_hint: str = "",
) -> dict[str, Any]:
    """Classify a probe column or long-format row strictly without guessing ambiguous targets."""
    norm_probe = _normalize_ident(probe_key)
    norm_kind = _normalize_ident(kind_hint)
    norm_target = _normalize_ident(target_hint)
    norm_resolver = _normalize_ident(resolver_hint)
    combined = " ".join(p for p in (norm_probe, norm_kind, norm_target, norm_resolver) if p).strip()
    target_text = target_hint.strip() or probe_key.strip()
    is_microsoft = bool(_MICROSOFT_RE.search(combined))

    resolver_ip = _extract_ip(resolver_hint) if resolver_hint else None
    target_ip = _extract_ip(target_hint or probe_key)
    effective_ip = resolver_ip or target_ip

    is_dns = bool(_DNS_HINT_RE.search(norm_kind) or _DNS_HINT_RE.search(norm_probe) or resolver_hint.strip())
    is_https = bool(_HTTPS_HINT_RE.search(norm_kind) or _HTTPS_HINT_RE.search(norm_probe) or "https://" in target_text.lower())

    dns_role: str | None = None
    uncertainty: str | None = None

    if is_dns:
        probe_kind = "dns"
        # Determine router_dns vs independent_dns vs unclassified_dns strictly
        if _ROUTER_HINT_RE.search(combined):
            dns_role = "router_dns"
            scope = "local"
        elif _INDEPENDENT_DNS_HINT_RE.search(combined):
            dns_role = "independent_dns"
            scope = "external"
        elif effective_ip is not None:
            ip_cat = _classify_ip_scope(effective_ip)
            if ip_cat in {"rfc1918", "link_local"}:
                dns_role = "router_dns"
                scope = "local"
            elif ip_cat == "public":
                dns_role = "independent_dns"
                scope = "external"
            elif ip_cat == "loopback":
                dns_role = "unclassified_dns"
                scope = "unknown"
                uncertainty = f"DNS probe '{probe_key}' targets loopback ({effective_ip}); not assumed router or independent DNS."
            else:
                dns_role = "unclassified_dns"
                scope = "unknown"
                uncertainty = f"DNS probe '{probe_key}' has non-global IP ({effective_ip}); DNS role uncertain."
        else:
            dns_role = "unclassified_dns"
            scope = "unknown"
            uncertainty = f"DNS probe '{probe_key}' does not specify whether resolver is router/local or independent."

        return {
            "probe_kind": probe_kind,
            "scope": scope,
            "dns_role": dns_role,
            "is_microsoft": is_microsoft,
            "uncertainty": uncertainty,
            "target": target_text,
        }

    # Non-DNS classification
    if effective_ip is not None:
        ip_cat = _classify_ip_scope(effective_ip)
        if ip_cat in {"rfc1918", "link_local", "loopback"}:
            probe_kind = "gateway" if _LOCAL_HINT_RE.search(combined) else "local"
            return {
                "probe_kind": probe_kind,
                "scope": "local",
                "dns_role": None,
                "is_microsoft": is_microsoft,
                "uncertainty": None,
                "target": target_text,
            }
        if ip_cat == "public":
            probe_kind = "https" if is_https else "external"
            return {
                "probe_kind": probe_kind,
                "scope": "external",
                "dns_role": None,
                "is_microsoft": is_microsoft,
                "uncertainty": None,
                "target": target_text,
            }

    if _LOCAL_HINT_RE.search(combined) and not _EXTERNAL_HINT_RE.search(combined):
        return {
            "probe_kind": "gateway" if re.search(r"(?i)(gateway|router|gw)", combined) else "local",
            "scope": "local",
            "dns_role": None,
            "is_microsoft": is_microsoft,
            "uncertainty": None,
            "target": target_text,
        }

    if _EXTERNAL_HINT_RE.search(combined) or is_microsoft or _DOMAIN_RE.search(combined):
        probe_kind = "https" if is_https else "external"
        return {
            "probe_kind": probe_kind,
            "scope": "external",
            "dns_role": None,
            "is_microsoft": is_microsoft,
            "uncertainty": None,
            "target": target_text,
        }

    if is_https:
        return {
            "probe_kind": "https",
            "scope": "unknown",
            "dns_role": None,
            "is_microsoft": is_microsoft,
            "uncertainty": f"HTTPS/TLS probe '{probe_key}' lacks identifiable external/local target; scope left unknown.",
            "target": target_text,
        }

    return {
        "probe_kind": "ambiguous",
        "scope": "unknown",
        "dns_role": None,
        "is_microsoft": is_microsoft,
        "uncertainty": f"Target/column '{probe_key}' cannot be reliably classified as local, external, or DNS; not guessed.",
        "target": target_text,
    }


def _parse_latency(raw: str | None) -> float | None:
    if raw is None:
        return None
    s = raw.strip()
    if not s:
        return None
    m = _LATENCY_VALUE_RE.match(s)
    if not m:
        return None
    val = float(m.group(1).replace(",", "."))
    if math.isnan(val) or math.isinf(val) or val < 0:
        return None
    unit = (m.group(2) or "ms").lower()
    if unit in {"s", "sec"}:
        val *= 1000.0
    return round(val, 3)


def _interpret_probe_values(
    *,
    status_raw: str | None,
    latency_raw: str | None,
    error_raw: str | None,
    cert_raw: str | None,
    allow_numeric_bool: bool,
    single_cell_mode: bool,
    is_microsoft: bool,
    is_dns: bool,
    is_cert_specific_probe: bool = False,
) -> dict[str, Any]:
    """Interpret outcome, latency, and cert failure strictly without treating absence as failure."""
    status_s = (status_raw or "").strip()
    error_s = _redact_text((error_raw or "").strip())
    cert_s = _redact_text((cert_raw or "").strip())
    combined_err = " | ".join(p for p in (error_s, cert_s) if p)

    latency_ms = _parse_latency(latency_raw)
    outcome = "UNKNOWN"
    is_success: int | None = None
    uncertainty: str | None = None

    # Check certificate / TLS failure text first
    def _has_cert_failure_text(txt: str) -> bool:
        if not txt or _CERT_POSITIVE_RE.match(txt):
            return False
        return bool(_CERT_FAILURE_RE.search(txt))

    is_cert_failure = _has_cert_failure_text(combined_err) or _has_cert_failure_text(status_s)

    low_status = status_s.lower()
    if low_status in _UNKNOWN_TOKENS:
        # Check if error/cert explicitly reports failure when status cell is blank
        if is_cert_failure:
            outcome = "TLS_FAILURE"
            is_success = 0
        elif error_s and error_s.lower() not in _UNKNOWN_TOKENS and error_s.lower() not in _SUCCESS_TOKENS:
            outcome = "DNS_FAILURE" if is_dns else ("TIMEOUT" if "timeout" in error_s.lower() else "FAILURE")
            is_success = 0
        elif latency_ms is not None and not status_s:
            # Latency-only cell/column
            if latency_ms > 0:
                outcome = "SUCCESS"
                is_success = 1
            else:
                outcome = "AMBIGUOUS"
                is_success = None
                uncertainty = "Zero latency without explicit status column is ambiguous; not treated as success or failure."
        else:
            outcome = "UNKNOWN"
            is_success = None
    elif low_status in _SUCCESS_TOKENS:
        outcome = "SUCCESS"
        is_success = 1
    elif low_status in _FAILURE_TOKENS:
        if is_cert_failure or is_cert_specific_probe or "tls" in low_status or "ssl" in low_status or "cert" in low_status:
            outcome = "TLS_FAILURE"
            is_cert_failure = True
        elif "dns" in low_status or "nxdomain" in low_status or "servfail" in low_status or is_dns:
            outcome = "DNS_FAILURE" if ("dns" in low_status or "nxdomain" in low_status or "servfail" in low_status) else "FAILURE"
        elif "timeout" in low_status or "timed" in low_status:
            outcome = "TIMEOUT"
        else:
            outcome = "FAILURE"
        is_success = 0
    elif allow_numeric_bool and low_status in {"1", "0"}:
        if low_status == "1":
            outcome = "SUCCESS"
            is_success = 1
        else:
            if is_cert_specific_probe:
                is_cert_failure = True
            outcome = "TLS_FAILURE" if is_cert_failure else ("DNS_FAILURE" if is_dns else "FAILURE")
            is_success = 0
    elif re.match(r"^[1-5]\d\d$", low_status):
        # HTTP status code
        code = int(low_status)
        if 200 <= code < 400:
            outcome = "SUCCESS"
            is_success = 1
        else:
            outcome = "FAILURE"
            is_success = 0
    elif is_cert_failure:
        outcome = "TLS_FAILURE"
        is_success = 0
    elif any(tok in low_status for tok in ("timeout", "timed out", "timedout")):
        outcome = "TIMEOUT"
        is_success = 0
    elif any(tok in low_status for tok in ("nxdomain", "servfail", "dns fail", "dns error", "name not resolved")):
        outcome = "DNS_FAILURE"
        is_success = 0
    elif any(tok in low_status for tok in ("fail", "error", "unreachable", "refused", "down", "exception")):
        outcome = "FAILURE"
        is_success = 0
    elif single_cell_mode and _LATENCY_VALUE_RE.match(status_s):
        parsed_lat = _parse_latency(status_s)
        if parsed_lat is not None:
            latency_ms = parsed_lat
            if parsed_lat > 0:
                outcome = "SUCCESS"
                is_success = 1
            else:
                outcome = "AMBIGUOUS"
                is_success = None
                uncertainty = f"Zero numeric value '{status_s}' in single-cell probe column is ambiguous."
    else:
        outcome = "AMBIGUOUS"
        is_success = None
        uncertainty = f"Unrecognized status/value '{_redact_text(status_s[:60])}'; not guessed."

    # Guard: if outcome is SUCCESS, cert failure cannot be true unless contradictory error present
    if is_success == 1 and is_cert_failure:
        outcome = "TLS_FAILURE"
        is_success = 0

    is_ms_cert_fail = bool(is_microsoft and is_cert_failure and is_success == 0)
    return {
        "outcome": outcome,
        "is_success": is_success,
        "latency_ms": latency_ms,
        "is_cert_failure": is_cert_failure and is_success == 0,
        "is_microsoft_cert_failure": is_ms_cert_fail,
        "error_text": combined_err or (status_s if is_success == 0 and status_s.lower() not in _FAILURE_TOKENS else None),
        "uncertainty": uncertainty,
    }


def _analyze_csv_headers(headers: list[str]) -> dict[str, Any]:
    """Inspect CSV headers to determine layout (wide vs long), timestamp cols, redactions, and ambiguities."""
    cleaned = [h.strip() for h in headers]
    redacted_cols: list[str] = []
    metadata_cols: list[str] = []
    ambiguous_cols: list[str] = []

    ts_col: str | None = None
    ts_header_utc = False
    ts_allow_epoch = False
    date_col: str | None = None
    time_col: str | None = None

    # Long-format candidate roles
    long_roles: dict[str, str] = {}

    # Detect split Date + Time columns first so bare "Time" is not mistaken for a full timestamp
    has_date_col = any(h and not _is_sensitive_column(h) and _DATE_ONLY_COL_RE.match(h) for h in cleaned)
    has_time_col = any(h and not _is_sensitive_column(h) and _TIME_ONLY_COL_RE.match(h) for h in cleaned)

    for h in cleaned:
        if not h:
            continue
        if _is_sensitive_column(h):
            redacted_cols.append(h)
            continue
        if has_date_col and has_time_col:
            if date_col is None and _DATE_ONLY_COL_RE.match(h):
                date_col = h
                continue
            if time_col is None and _TIME_ONLY_COL_RE.match(h):
                time_col = h
                continue
        if ts_col is None and _TS_COL_RE.match(h):
            ts_col = h
            low = h.lower()
            ts_header_utc = "utc" in low or "gmt" in low
            ts_allow_epoch = any(k in low for k in ("epoch", "unix", "_ms"))
            continue
        if date_col is None and _DATE_ONLY_COL_RE.match(h):
            date_col = h
            continue
        if time_col is None and _TIME_ONLY_COL_RE.match(h):
            time_col = h
            continue

    # Fallback timestamp detection for headers like "Timestamp (Europe/Sarajevo)" or "Sample Time"
    if ts_col is None and not (date_col and time_col):
        for h in cleaned:
            if not h or h in redacted_cols:
                continue
            low = h.lower()
            if any(k in low for k in ("timestamp", "datetime", "date_time", "recorded_at", "sample_time")):
                ts_col = h
                ts_header_utc = "utc" in low or "gmt" in low
                ts_allow_epoch = any(k in low for k in ("epoch", "unix", "_ms"))
                break

    ts_related = {c for c in (ts_col, date_col, time_col) if c}

    # Check long-format core roles
    for h in cleaned:
        if not h or h in redacted_cols or h in ts_related:
            continue
        if "target" not in long_roles and _TARGET_COL_RE.match(h):
            long_roles["target"] = h
        elif "kind" not in long_roles and _KIND_COL_RE.match(h):
            long_roles["kind"] = h
        elif "status" not in long_roles and _STATUS_COL_RE.match(h):
            long_roles["status"] = h
        elif "latency" not in long_roles and _LATENCY_COL_RE.match(h):
            long_roles["latency"] = h
        elif "error" not in long_roles and _ERROR_COL_RE.match(h):
            long_roles["error"] = h
        elif "resolver" not in long_roles and _RESOLVER_COL_RE.match(h):
            long_roles["resolver"] = h

    is_long = "target" in long_roles and ("status" in long_roles or "latency" in long_roles or "error" in long_roles)

    wide_groups: dict[str, dict[str, str]] = {}
    column_map: dict[str, dict[str, Any]] = {}

    for h in cleaned:
        if not h:
            continue
        if h in redacted_cols:
            column_map[h] = {"role": "redacted_sensitive"}
        elif h == ts_col:
            column_map[h] = {"role": "timestamp", "utc_hint": ts_header_utc}
        elif h == date_col:
            column_map[h] = {"role": "date_part"}
        elif h == time_col:
            column_map[h] = {"role": "time_part"}

    if is_long:
        assigned_long = set(long_roles.values())
        for role_name, col_name in long_roles.items():
            column_map[col_name] = {"role": f"long_{role_name}"}
        for h in cleaned:
            if not h or h in column_map:
                continue
            if _METADATA_COL_RE.match(h):
                metadata_cols.append(h)
                column_map[h] = {"role": "metadata"}
            else:
                # Extra columns in a long CSV are preserved in raw_json; note if unrecognized
                column_map[h] = {"role": "extra_preserved"}
        layout = "long"
    else:
        # Wide format grouping
        for h in cleaned:
            if not h or h in column_map:
                continue
            if _METADATA_COL_RE.match(h):
                metadata_cols.append(h)
                column_map[h] = {"role": "metadata"}
                continue

            m = _WIDE_SUFFIX_RE.match(h)
            if m:
                prefix = m.group(1).strip()
                suffix = m.group(2).lower()
                subrole = _classify_wide_suffix(suffix)
                # Ensure the prefix is meaningfully identifiable as a probe (or has explicit probe hint)
                cls = _classify_probe_target(prefix)
                if cls["probe_kind"] == "ambiguous" and not (_PING_TCP_HINT_RE.search(prefix) or _DNS_HINT_RE.search(prefix) or _HTTPS_HINT_RE.search(prefix)):
                    ambiguous_cols.append(h)
                    column_map[h] = {"role": "ambiguous", "reason": cls["uncertainty"]}
                else:
                    grp = wide_groups.setdefault(prefix, {})
                    if subrole not in grp:
                        grp[subrole] = h
                    column_map[h] = {
                        "role": f"wide_{subrole}",
                        "group": prefix,
                        "probe_kind": cls["probe_kind"],
                        "scope": cls["scope"],
                        "dns_role": cls["dns_role"],
                        "is_microsoft": cls["is_microsoft"],
                    }
            else:
                # Single-column probe candidate (e.g., "Ping 1.1.1.1", "DNS 192.168.1.1", "HTTPS www.microsoft.com")
                cls = _classify_probe_target(h)
                if cls["probe_kind"] != "ambiguous":
                    grp = wide_groups.setdefault(h, {})
                    grp["single"] = h
                    column_map[h] = {
                        "role": "wide_single",
                        "group": h,
                        "probe_kind": cls["probe_kind"],
                        "scope": cls["scope"],
                        "dns_role": cls["dns_role"],
                        "is_microsoft": cls["is_microsoft"],
                    }
                else:
                    ambiguous_cols.append(h)
                    column_map[h] = {"role": "ambiguous", "reason": cls["uncertainty"]}

        layout = "wide" if wide_groups else "ambiguous"

    return {
        "layout": layout,
        "ts_col": ts_col,
        "ts_header_utc": ts_header_utc,
        "ts_allow_epoch": ts_allow_epoch,
        "date_col": date_col,
        "time_col": time_col,
        "long_roles": long_roles,
        "wide_groups": wide_groups,
        "redacted_cols": redacted_cols,
        "metadata_cols": metadata_cols,
        "ambiguous_cols": ambiguous_cols,
        "column_map": column_map,
    }


def _classify_wide_suffix(suffix: str) -> str:
    s = suffix.lower()
    if s in {"ok", "up", "pass", "passed", "success", "status", "outcome", "result", "state", "reachable", "alive"}:
        return "status"
    if s in {"ms", "msec", "latency", "latency_ms", "rtt", "rtt_ms", "duration_ms", "time_ms", "response_ms"}:
        return "latency"
    if s in {"cert", "certificate", "cert_error", "tls_error", "ssl_error", "tls", "ssl"}:
        return "cert"
    return "error"


def _connect_legacy_db(destination: pathlib.Path, *, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        uri = f"{destination.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        conn.row_factory = sqlite3.Row
        return conn

    destination.parent.mkdir(parents=True, exist_ok=True)
    existed = destination.exists() and destination.stat().st_size > 0
    conn = sqlite3.connect(str(destination))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")

    if existed:
        tables = [
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        if tables:
            non_legacy = [t for t in tables if not t.startswith("legacy_")]
            if non_legacy or "legacy_meta" not in tables:
                conn.close()
                raise ValueError(
                    "Destination SQLite database contains non-legacy tables; "
                    "legacy wireless recordings must remain in a separate SQLite file."
                )
            meta = dict(conn.execute("SELECT key, value FROM legacy_meta").fetchall())
            if meta.get("label") != LEGACY_LABEL or meta.get("is_legacy") != "true":
                conn.close()
                raise ValueError(
                    "Destination SQLite database is not a valid VERA NOC legacy wireless database."
                )

    _ensure_schema(conn)
    return conn


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS legacy_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS legacy_import_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_utc_ms INTEGER NOT NULL,
            finished_utc_ms INTEGER NOT NULL,
            source_kind TEXT NOT NULL,
            source_name TEXT NOT NULL,
            source_fingerprint TEXT NOT NULL,
            files_discovered INTEGER NOT NULL,
            files_imported INTEGER NOT NULL,
            files_skipped_duplicate INTEGER NOT NULL,
            files_skipped_sensitive INTEGER NOT NULL,
            files_skipped_unsupported INTEGER NOT NULL,
            rows_imported INTEGER NOT NULL,
            measurements_imported INTEGER NOT NULL,
            malformed_rows INTEGER NOT NULL,
            log_entries_imported INTEGER NOT NULL,
            warnings_json TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS legacy_files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_sha256 TEXT NOT NULL UNIQUE,
            logical_key TEXT NOT NULL,
            filename TEXT NOT NULL,
            file_role TEXT NOT NULL,
            network_label TEXT,
            part_label TEXT,
            size_bytes INTEGER NOT NULL,
            encoding_used TEXT NOT NULL,
            delimiter TEXT,
            layout_detected TEXT NOT NULL,
            date_order_detected TEXT,
            headers_json TEXT NOT NULL,
            column_map_json TEXT NOT NULL,
            total_lines INTEGER NOT NULL,
            valid_rows INTEGER NOT NULL,
            malformed_rows INTEGER NOT NULL,
            repeated_headers INTEGER NOT NULL,
            imported_utc_ms INTEGER NOT NULL,
            first_ts_utc_ms INTEGER,
            last_ts_utc_ms INTEGER
        );

        CREATE TABLE IF NOT EXISTS legacy_skipped_files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            logical_key TEXT NOT NULL,
            filename TEXT NOT NULL,
            reason TEXT NOT NULL,
            first_seen_utc_ms INTEGER NOT NULL,
            last_seen_utc_ms INTEGER NOT NULL,
            UNIQUE(logical_key, reason)
        );

        CREATE TABLE IF NOT EXISTS legacy_raw_rows (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_id INTEGER NOT NULL REFERENCES legacy_files(id),
            line_no INTEGER NOT NULL,
            row_fingerprint TEXT NOT NULL UNIQUE,
            timestamp_utc_ms INTEGER,
            timestamp_sarajevo TEXT,
            timestamp_raw TEXT,
            timestamp_tz_source TEXT NOT NULL,
            timestamp_ambiguous INTEGER NOT NULL DEFAULT 0,
            row_layout TEXT NOT NULL,
            raw_json TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS legacy_measurements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_id INTEGER NOT NULL REFERENCES legacy_files(id),
            raw_row_id INTEGER NOT NULL REFERENCES legacy_raw_rows(id),
            measurement_fingerprint TEXT NOT NULL UNIQUE,
            timestamp_utc_ms INTEGER,
            timestamp_sarajevo TEXT,
            sarajevo_hour INTEGER,
            day_period TEXT,
            network_label TEXT,
            part_label TEXT,
            probe_key TEXT NOT NULL,
            target TEXT,
            probe_kind TEXT NOT NULL,
            scope TEXT NOT NULL,
            dns_role TEXT,
            is_microsoft_target INTEGER NOT NULL DEFAULT 0,
            outcome TEXT NOT NULL,
            is_success INTEGER,
            is_cert_failure INTEGER NOT NULL DEFAULT 0,
            is_microsoft_cert_failure INTEGER NOT NULL DEFAULT 0,
            latency_ms REAL,
            error_text TEXT,
            uncertainty_reason TEXT,
            details_json TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS legacy_malformed_rows (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_id INTEGER NOT NULL REFERENCES legacy_files(id),
            line_no INTEGER NOT NULL,
            reason TEXT NOT NULL,
            raw_preview TEXT NOT NULL,
            row_fingerprint TEXT NOT NULL UNIQUE
        );

        CREATE TABLE IF NOT EXISTS legacy_log_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_id INTEGER NOT NULL REFERENCES legacy_files(id),
            entry_fingerprint TEXT NOT NULL UNIQUE,
            log_kind TEXT NOT NULL,
            line_start INTEGER NOT NULL,
            line_end INTEGER NOT NULL,
            timestamp_utc_ms INTEGER,
            timestamp_sarajevo TEXT,
            day_period TEXT,
            severity TEXT NOT NULL,
            mentions_microsoft_cert INTEGER NOT NULL DEFAULT 0,
            mentions_dns INTEGER NOT NULL DEFAULT 0,
            mentions_external_outage INTEGER NOT NULL DEFAULT 0,
            redacted_text TEXT NOT NULL,
            metadata_json TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS legacy_uncertainties (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_id INTEGER REFERENCES legacy_files(id),
            uncertainty_key TEXT NOT NULL UNIQUE,
            category TEXT NOT NULL,
            column_name TEXT,
            message TEXT NOT NULL,
            count INTEGER NOT NULL DEFAULT 1
        );

        CREATE INDEX IF NOT EXISTS idx_legacy_raw_file_ts ON legacy_raw_rows(file_id, timestamp_utc_ms);
        CREATE INDEX IF NOT EXISTS idx_legacy_meas_file_ts ON legacy_measurements(file_id, timestamp_utc_ms);
        CREATE INDEX IF NOT EXISTS idx_legacy_meas_scope ON legacy_measurements(scope, is_success, timestamp_utc_ms);
        CREATE INDEX IF NOT EXISTS idx_legacy_meas_dns ON legacy_measurements(dns_role, is_success);
        CREATE INDEX IF NOT EXISTS idx_legacy_meas_mscert ON legacy_measurements(is_microsoft_cert_failure);
        """
    )
    now_ms = _now_utc_ms()
    meta_defaults = {
        "schema_version": SCHEMA_VERSION,
        "label": LEGACY_LABEL,
        "label_bs": LEGACY_LABEL_BS,
        "is_legacy": "true",
        "measurement_medium": "wireless_legacy",
        "timezone_display": SARAJEVO_TZ_NAME,
        "created_utc_ms": str(now_ms),
    }
    for k, v in meta_defaults.items():
        conn.execute("INSERT OR IGNORE INTO legacy_meta (key, value) VALUES (?, ?)", (k, v))
    conn.execute("INSERT OR REPLACE INTO legacy_meta (key, value) VALUES ('updated_utc_ms', ?)", (str(now_ms),))


def _record_uncertainty(
    conn: sqlite3.Connection,
    *,
    file_id: int | None,
    category: str,
    message: str,
    column_name: str | None = None,
    increment: int = 1,
) -> None:
    key = _sha256_text(f"{file_id}|{category}|{column_name or ''}|{message}")
    conn.execute(
        """
        INSERT INTO legacy_uncertainties (file_id, uncertainty_key, category, column_name, message, count)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(uncertainty_key) DO UPDATE SET count = count + excluded.count
        """,
        (file_id, key, category, column_name, message, increment),
    )


def _record_skipped_file(
    conn: sqlite3.Connection,
    *,
    logical_key: str,
    filename: str,
    reason: str,
    now_ms: int,
) -> None:
    conn.execute(
        """
        INSERT INTO legacy_skipped_files (logical_key, filename, reason, first_seen_utc_ms, last_seen_utc_ms)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(logical_key, reason) DO UPDATE SET last_seen_utc_ms = excluded.last_seen_utc_ms
        """,
        (logical_key, filename, reason, now_ms, now_ms),
    )


def _discover_sources(source: pathlib.Path) -> tuple[str, list[dict[str, Any]]]:
    """Discover files under source without modifying anything or following escaping symlinks."""
    resolved_root = source.resolve()
    items: list[dict[str, Any]] = []

    if source.is_file():
        # Extract Network-*/Part-* from immediate parent chain if present
        parent_parts = tuple(p.name for p in list(resolved_root.parents)[:3][::-1]) + (resolved_root.name,)
        net_label, part_label = _extract_network_part(parent_parts[:-1])
        logical_parts = [p for p in (net_label, part_label, resolved_root.name) if p]
        items.append({
            "path": resolved_root,
            "logical_key": "/".join(logical_parts),
            "filename": resolved_root.name,
            "network_label": net_label,
            "part_label": part_label,
        })
        return "file", items

    for dirpath, dirnames, filenames in os.walk(resolved_root, followlinks=False):
        dirnames.sort()
        filenames.sort()
        cur_dir = pathlib.Path(dirpath)
        for fname in filenames:
            fpath = cur_dir / fname
            if fpath.is_symlink():
                # Never follow symlinks that could escape source
                continue
            rel = fpath.relative_to(resolved_root)
            rel_parts = rel.parts
            net_label, part_label = _extract_network_part(rel_parts[:-1])
            items.append({
                "path": fpath,
                "logical_key": "/".join(rel_parts),
                "filename": fname,
                "network_label": net_label,
                "part_label": part_label,
            })
    return "directory", items


def _import_csv_file(
    conn: sqlite3.Connection,
    *,
    path: pathlib.Path,
    raw_bytes: bytes,
    file_sha256: str,
    logical_key: str,
    network_label: str | None,
    part_label: str | None,
    now_ms: int,
) -> dict[str, Any]:
    text, encoding_used, enc_warnings = _decode_bytes(raw_bytes)
    lines = text.splitlines()
    delimiter = _detect_delimiter(lines)

    # Locate header line (skipping blank lines and PowerShell #TYPE headers)
    header_idx: int | None = None
    for idx, ln in enumerate(lines):
        stripped = ln.strip()
        if not stripped or stripped.startswith("#TYPE"):
            continue
        header_idx = idx
        break

    if header_idx is None:
        # Empty CSV file
        cur = conn.execute(
            """
            INSERT INTO legacy_files (
                file_sha256, logical_key, filename, file_role, network_label, part_label,
                size_bytes, encoding_used, delimiter, layout_detected, date_order_detected,
                headers_json, column_map_json, total_lines, valid_rows, malformed_rows,
                repeated_headers, imported_utc_ms, first_ts_utc_ms, last_ts_utc_ms
            ) VALUES (?, ?, ?, 'samples_csv', ?, ?, ?, ?, ?, 'ambiguous', NULL, '[]', '{}', ?, 0, 0, 0, ?, NULL, NULL)
            """,
            (file_sha256, logical_key, path.name, network_label, part_label, len(raw_bytes), encoding_used, delimiter, len(lines), now_ms),
        )
        file_id = int(cur.lastrowid)
        _record_uncertainty(
            conn,
            file_id=file_id,
            category="empty_file",
            message=f"CSV file '{logical_key}' contains no header or data rows.",
        )
        return {"rows_imported": 0, "measurements_imported": 0, "malformed_rows": 0, "warnings": enc_warnings + ["Empty CSV file."]}

    # Parse remaining content via csv.reader on newline-joined slice starting at header_idx
    # Keep track of physical line numbers accurately by parsing with a line-tracking wrapper
    csv_body = "\n".join(lines[header_idx:])
    reader = csv.reader(io.StringIO(csv_body), delimiter=delimiter)

    try:
        raw_headers = next(reader)
    except (StopIteration, csv.Error):
        raw_headers = []

    headers = [h.strip() for h in raw_headers]
    if not headers or all(not h for h in headers):
        cur = conn.execute(
            """
            INSERT INTO legacy_files (
                file_sha256, logical_key, filename, file_role, network_label, part_label,
                size_bytes, encoding_used, delimiter, layout_detected, date_order_detected,
                headers_json, column_map_json, total_lines, valid_rows, malformed_rows,
                repeated_headers, imported_utc_ms, first_ts_utc_ms, last_ts_utc_ms
            ) VALUES (?, ?, ?, 'samples_csv', ?, ?, ?, ?, ?, 'ambiguous', NULL, '[]', '{}', ?, 0, 1, 0, ?, NULL, NULL)
            """,
            (file_sha256, logical_key, path.name, network_label, part_label, len(raw_bytes), encoding_used, delimiter, len(lines), now_ms),
        )
        file_id = int(cur.lastrowid)
        _record_uncertainty(
            conn,
            file_id=file_id,
            category="malformed_header",
            message=f"CSV file '{logical_key}' has an empty or unreadable header.",
        )
        return {"rows_imported": 0, "measurements_imported": 0, "malformed_rows": 1, "warnings": enc_warnings + ["Unreadable CSV header."]}

    # Deduplicate duplicate header names safely
    seen_headers: Counter[str] = Counter()
    unique_headers: list[str] = []
    for h in headers:
        base = h or "unnamed_col"
        seen_headers[base] += 1
        unique_headers.append(base if seen_headers[base] == 1 else f"{base}__{seen_headers[base]}")

    schema_info = _analyze_csv_headers(unique_headers)
    safe_headers = [
        ("[REDACTED_COLUMN]" if h in schema_info["redacted_cols"] else h)
        for h in unique_headers
    ]

    # Collect parsed rows with line numbers (using reader.line_num offset by header_idx)
    parsed_rows: list[tuple[int, list[str] | None, str | None]] = []
    prev_line_num = reader.line_num
    while True:
        try:
            row = next(reader)
        except StopIteration:
            break
        except csv.Error as exc:
            err_line = header_idx + prev_line_num + 1
            raw_ln = lines[err_line - 1] if 0 <= err_line - 1 < len(lines) else ""
            parsed_rows.append((err_line, None, f"csv_parse_error: {exc} | {raw_ln}"))
            break
        line_no = header_idx + reader.line_num
        prev_line_num = reader.line_num
        parsed_rows.append((line_no, row, None))

    # Pre-scan raw timestamps for slash/dash date order disambiguation
    ts_col = schema_info["ts_col"]
    date_col = schema_info["date_col"]
    time_col = schema_info["time_col"]
    ts_idx = unique_headers.index(ts_col) if ts_col in unique_headers else None
    date_idx = unique_headers.index(date_col) if date_col in unique_headers else None
    time_idx = unique_headers.index(time_col) if time_col in unique_headers else None

    prescan_values: list[str] = []
    for _, row, err in parsed_rows:
        if err or not row:
            continue
        if ts_idx is not None and ts_idx < len(row):
            prescan_values.append(row[ts_idx])
        elif date_idx is not None and time_idx is not None and max(date_idx, time_idx) < len(row):
            prescan_values.append(f"{row[date_idx].strip()} {row[time_idx].strip()}")

    date_order_detected = _prescan_date_order(prescan_values)

    cur = conn.execute(
        """
        INSERT INTO legacy_files (
            file_sha256, logical_key, filename, file_role, network_label, part_label,
            size_bytes, encoding_used, delimiter, layout_detected, date_order_detected,
            headers_json, column_map_json, total_lines, valid_rows, malformed_rows,
            repeated_headers, imported_utc_ms, first_ts_utc_ms, last_ts_utc_ms
        ) VALUES (?, ?, ?, 'samples_csv', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, ?, NULL, NULL)
        """,
        (
            file_sha256,
            logical_key,
            path.name,
            network_label,
            part_label,
            len(raw_bytes),
            encoding_used,
            delimiter,
            schema_info["layout"],
            date_order_detected,
            json.dumps(safe_headers, ensure_ascii=False),
            json.dumps(schema_info["column_map"], ensure_ascii=False),
            len(lines),
            now_ms,
        ),
    )
    file_id = int(cur.lastrowid)

    file_warnings = list(enc_warnings)
    for w in enc_warnings:
        _record_uncertainty(conn, file_id=file_id, category="encoding_fallback", message=w)
    for col in schema_info["redacted_cols"]:
        _record_uncertainty(
            conn,
            file_id=file_id,
            category="sensitive_column_redacted",
            column_name="[REDACTED_COLUMN]",
            message=f"Sensitive credential-like column redacted during import of '{logical_key}'.",
        )
    for col in schema_info["ambiguous_cols"]:
        reason = schema_info["column_map"].get(col, {}).get("reason", "Ambiguous column not guessed.")
        _record_uncertainty(
            conn,
            file_id=file_id,
            category="ambiguous_column",
            column_name=col,
            message=reason,
        )
    if date_order_detected in {"ambiguous", "mixed"}:
        msg = (
            f"Slash/dash date order in '{logical_key}' is {date_order_detected} "
            "(all dates <= 12 or conflicting); ambiguous rows are not guessed."
        )
        file_warnings.append(msg)
        _record_uncertainty(conn, file_id=file_id, category="ambiguous_date_order", message=msg)
    if ts_idx is None and not (date_idx is not None and time_idx is not None):
        msg = f"No recognizable timestamp column found in '{logical_key}'; time-based metrics exclude these rows."
        file_warnings.append(msg)
        _record_uncertainty(conn, file_id=file_id, category="missing_timestamp_column", message=msg)

    rows_imported = 0
    measurements_imported = 0
    malformed_count = 0
    repeated_headers = 0
    first_ts: int | None = None
    last_ts: int | None = None

    uncertainty_counts: Counter[tuple[str, str | None, str]] = Counter()

    for line_no, row, err in parsed_rows:
        if err is not None:
            malformed_count += 1
            preview = _redact_text(err)[:240]
            rfp = _sha256_text(f"{logical_key}|{line_no}|malformed|{preview}")
            conn.execute(
                """
                INSERT OR IGNORE INTO legacy_malformed_rows (file_id, line_no, reason, raw_preview, row_fingerprint)
                VALUES (?, ?, ?, ?, ?)
                """,
                (file_id, line_no, "csv_parse_error", preview, rfp),
            )
            continue

        assert row is not None
        if not any(cell.strip() for cell in row):
            continue

        # Detect repeated header row mid-file (common when CSV files are concatenated)
        stripped_row = [c.strip() for c in row]
        if stripped_row == headers:
            repeated_headers += 1
            continue

        # Detect severely malformed row: single unsplit blob when header has >= 3 cols and no timestamp
        if len(row) == 1 and len(unique_headers) >= 3:
            malformed_count += 1
            preview = _redact_text(row[0])[:240]
            rfp = _sha256_text(f"{logical_key}|{line_no}|single_field|{preview}")
            conn.execute(
                """
                INSERT OR IGNORE INTO legacy_malformed_rows (file_id, line_no, reason, raw_preview, row_fingerprint)
                VALUES (?, ?, ?, ?, ?)
                """,
                (file_id, line_no, "column_count_mismatch_single_field", preview, rfp),
            )
            continue

        # Build safe raw dict preserving arbitrary extra columns and redacting sensitive ones
        row_dict: dict[str, Any] = {}
        extra_cells: list[str] = []
        for idx, val in enumerate(row):
            if idx < len(unique_headers):
                h = unique_headers[idx]
                if h in schema_info["redacted_cols"]:
                    row_dict["[REDACTED_COLUMN]"] = "[REDACTED]"
                else:
                    row_dict[h] = _redact_text(val.strip())
            else:
                extra_cells.append(_redact_text(val.strip()))
        if extra_cells:
            row_dict["_extra_columns"] = extra_cells
            uncertainty_counts[("ragged_extra_columns", None, f"Rows in '{logical_key}' had extra columns beyond header; preserved in raw_json.")] += 1
        if len(row) < len(unique_headers):
            uncertainty_counts[("ragged_short_row", None, f"Rows in '{logical_key}' had fewer columns than header; missing values treated as absent, not failure.")] += 1

        # Timestamp extraction
        raw_ts = ""
        if ts_col is not None:
            raw_ts = str(row_dict.get(ts_col, ""))
        elif date_col is not None and time_col is not None:
            d_part = str(row_dict.get(date_col, "")).strip()
            t_part = str(row_dict.get(time_col, "")).strip()
            raw_ts = f"{d_part} {t_part}".strip() if (d_part and t_part) else ""

        ts_info = _parse_timestamp(
            raw_ts,
            header_hint_utc=schema_info["ts_header_utc"],
            date_order_hint=date_order_detected,
            allow_epoch=schema_info["ts_allow_epoch"],
        )

        # If a timestamp column exists, has non-empty text, is NOT date-order ambiguous, and completely failed to parse -> malformed row
        if (ts_col is not None or (date_col and time_col)) and raw_ts and not ts_info["ok"] and not ts_info["ambiguous"]:
            malformed_count += 1
            preview = _redact_text(delimiter.join(row))[:240]
            rfp = _sha256_text(f"{logical_key}|{line_no}|bad_ts|{preview}")
            conn.execute(
                """
                INSERT OR IGNORE INTO legacy_malformed_rows (file_id, line_no, reason, raw_preview, row_fingerprint)
                VALUES (?, ?, ?, ?, ?)
                """,
                (file_id, line_no, f"unparseable_timestamp: {raw_ts[:64]}", preview, rfp),
            )
            continue

        if ts_info["warning"]:
            cat = "ambiguous_date_order" if ts_info["format_kind"] == "ambiguous_sep" else "dst_timestamp_warning"
            uncertainty_counts[(cat, ts_col, ts_info["warning"])] += 1
        if ts_info["tz_source"] == "assumed_sarajevo":
            uncertainty_counts[(
                "assumed_timezone",
                ts_col,
                f"Naive timestamps in '{logical_key}' interpreted in Europe/Sarajevo local timezone.",
            )] += 1

        ts_ms = ts_info["utc_ms"]
        if ts_ms is not None:
            first_ts = ts_ms if first_ts is None else min(first_ts, ts_ms)
            last_ts = ts_ms if last_ts is None else max(last_ts, ts_ms)

        raw_json_str = json.dumps(row_dict, ensure_ascii=False, sort_keys=True)
        row_fp = _sha256_text(f"{logical_key}|{line_no}|{_sha256_text(raw_json_str)}")

        row_cur = conn.execute(
            """
            INSERT OR IGNORE INTO legacy_raw_rows (
                file_id, line_no, row_fingerprint, timestamp_utc_ms, timestamp_sarajevo,
                timestamp_raw, timestamp_tz_source, timestamp_ambiguous, row_layout, raw_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                file_id,
                line_no,
                row_fp,
                ts_ms,
                ts_info["sarajevo_iso"],
                raw_ts or None,
                ts_info["tz_source"],
                1 if ts_info["ambiguous"] else 0,
                schema_info["layout"],
                raw_json_str,
            ),
        )
        if row_cur.rowcount == 0:
            # Already imported row (row-level idempotency for appended files)
            continue

        raw_row_id = int(row_cur.lastrowid)
        rows_imported += 1

        # Derive normalized measurements from this row
        derived = _derive_row_measurements(
            row_dict=row_dict,
            schema_info=schema_info,
            ts_info=ts_info,
            network_label=network_label,
            part_label=part_label,
        )
        for idx_m, m_item in enumerate(derived):
            meas_fp = _sha256_text(f"{row_fp}|{idx_m}|{m_item['probe_key']}")
            m_cur = conn.execute(
                """
                INSERT OR IGNORE INTO legacy_measurements (
                    file_id, raw_row_id, measurement_fingerprint,
                    timestamp_utc_ms, timestamp_sarajevo, sarajevo_hour, day_period,
                    network_label, part_label, probe_key, target, probe_kind, scope,
                    dns_role, is_microsoft_target, outcome, is_success,
                    is_cert_failure, is_microsoft_cert_failure, latency_ms,
                    error_text, uncertainty_reason, details_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    file_id,
                    raw_row_id,
                    meas_fp,
                    ts_ms,
                    ts_info["sarajevo_iso"],
                    ts_info["sarajevo_hour"],
                    ts_info["day_period"],
                    network_label,
                    part_label,
                    m_item["probe_key"],
                    m_item["target"],
                    m_item["probe_kind"],
                    m_item["scope"],
                    m_item["dns_role"],
                    1 if m_item["is_microsoft_target"] else 0,
                    m_item["outcome"],
                    m_item["is_success"],
                    1 if m_item["is_cert_failure"] else 0,
                    1 if m_item["is_microsoft_cert_failure"] else 0,
                    m_item["latency_ms"],
                    m_item["error_text"],
                    m_item["uncertainty_reason"],
                    json.dumps(m_item["details"], ensure_ascii=False),
                ),
            )
            if m_cur.rowcount > 0:
                measurements_imported += 1
            if m_item["uncertainty_reason"]:
                cat = "ambiguous_dns_role" if m_item["dns_role"] == "unclassified_dns" else "ambiguous_measurement"
                uncertainty_counts[(cat, m_item["probe_key"], m_item["uncertainty_reason"])] += 1

    for (cat, col_name, msg), cnt in uncertainty_counts.items():
        _record_uncertainty(conn, file_id=file_id, category=cat, column_name=col_name, message=msg, increment=cnt)

    conn.execute(
        """
        UPDATE legacy_files
        SET valid_rows = ?, malformed_rows = ?, repeated_headers = ?,
            first_ts_utc_ms = ?, last_ts_utc_ms = ?
        WHERE id = ?
        """,
        (rows_imported, malformed_count, repeated_headers, first_ts, last_ts, file_id),
    )

    return {
        "rows_imported": rows_imported,
        "measurements_imported": measurements_imported,
        "malformed_rows": malformed_count,
        "repeated_headers": repeated_headers,
        "warnings": file_warnings,
    }


def _derive_row_measurements(
    *,
    row_dict: dict[str, Any],
    schema_info: dict[str, Any],
    ts_info: dict[str, Any],
    network_label: str | None,
    part_label: str | None,
) -> list[dict[str, Any]]:
    layout = schema_info["layout"]
    out: list[dict[str, Any]] = []

    if layout == "long":
        roles = schema_info["long_roles"]
        target_val = str(row_dict.get(roles.get("target", ""), "")).strip()
        kind_val = str(row_dict.get(roles.get("kind", ""), "")).strip()
        resolver_val = str(row_dict.get(roles.get("resolver", ""), "")).strip()
        status_val = str(row_dict.get(roles.get("status", ""), "")) if "status" in roles else None
        latency_val = str(row_dict.get(roles.get("latency", ""), "")) if "latency" in roles else None
        error_val = str(row_dict.get(roles.get("error", ""), "")) if "error" in roles else None

        if not target_val and not kind_val and not status_val:
            return out

        probe_key = f"{kind_val}:{target_val or resolver_val}" if kind_val else (target_val or resolver_val or "unnamed_probe")
        cls = _classify_probe_target(
            probe_key,
            kind_hint=kind_val,
            target_hint=target_val,
            resolver_hint=resolver_val,
        )
        interp = _interpret_probe_values(
            status_raw=status_val,
            latency_raw=latency_val,
            error_raw=error_val,
            cert_raw=None,
            allow_numeric_bool=True,
            single_cell_mode=False,
            is_microsoft=cls["is_microsoft"],
            is_dns=(cls["probe_kind"] == "dns"),
            is_cert_specific_probe=bool(_CERT_PROBE_HINT_RE.search(f"{kind_val} {target_val}")),
        )
        unc_parts = [u for u in (cls["uncertainty"], interp["uncertainty"]) if u]
        out.append({
            "probe_key": probe_key,
            "target": cls["target"],
            "probe_kind": cls["probe_kind"],
            "scope": cls["scope"],
            "dns_role": cls["dns_role"],
            "is_microsoft_target": cls["is_microsoft"],
            "outcome": interp["outcome"],
            "is_success": interp["is_success"],
            "is_cert_failure": interp["is_cert_failure"],
            "is_microsoft_cert_failure": interp["is_microsoft_cert_failure"],
            "latency_ms": interp["latency_ms"],
            "error_text": interp["error_text"],
            "uncertainty_reason": "; ".join(unc_parts) if unc_parts else None,
            "details": {
                "layout": "long",
                "kind_raw": kind_val or None,
                "resolver_raw": resolver_val or None,
            },
        })
        return out

    if layout == "wide":
        for group_name, cols in schema_info["wide_groups"].items():
            cls = _classify_probe_target(group_name)
            single_col = cols.get("single")
            status_col = cols.get("status")
            latency_col = cols.get("latency")
            error_col = cols.get("error")
            cert_col = cols.get("cert")

            status_raw = str(row_dict.get(single_col, "")) if single_col else (str(row_dict.get(status_col, "")) if status_col else None)
            latency_raw = str(row_dict.get(latency_col, "")) if latency_col else None
            error_raw = str(row_dict.get(error_col, "")) if error_col else None
            cert_raw = str(row_dict.get(cert_col, "")) if cert_col else None

            # Skip completely blank probe group on this row? Still emit UNKNOWN?
            # Emitting UNKNOWN only if at least one column in group exists is informative,
            # or skip if every cell in this group is empty so we don't inflate total counts with blank cells.
            all_vals = [v for v in (status_raw, latency_raw, error_raw, cert_raw) if v is not None and v.strip() != ""]
            if not all_vals:
                continue

            allow_num_bool = bool(status_col is not None)
            interp = _interpret_probe_values(
                status_raw=status_raw,
                latency_raw=latency_raw,
                error_raw=error_raw,
                cert_raw=cert_raw,
                allow_numeric_bool=allow_num_bool,
                single_cell_mode=bool(single_col is not None),
                is_microsoft=cls["is_microsoft"],
                is_dns=(cls["probe_kind"] == "dns"),
                is_cert_specific_probe=bool(_CERT_PROBE_HINT_RE.search(group_name)),
            )
            unc_parts = [u for u in (cls["uncertainty"], interp["uncertainty"]) if u]
            out.append({
                "probe_key": group_name,
                "target": cls["target"],
                "probe_kind": cls["probe_kind"],
                "scope": cls["scope"],
                "dns_role": cls["dns_role"],
                "is_microsoft_target": cls["is_microsoft"],
                "outcome": interp["outcome"],
                "is_success": interp["is_success"],
                "is_cert_failure": interp["is_cert_failure"],
                "is_microsoft_cert_failure": interp["is_microsoft_cert_failure"],
                "latency_ms": interp["latency_ms"],
                "error_text": interp["error_text"],
                "uncertainty_reason": "; ".join(unc_parts) if unc_parts else None,
                "details": {
                    "layout": "wide",
                    "columns": cols,
                },
            })
    return out


def _import_text_log_file(
    conn: sqlite3.Connection,
    *,
    path: pathlib.Path,
    raw_bytes: bytes,
    file_sha256: str,
    file_role: str,
    logical_key: str,
    network_label: str | None,
    part_label: str | None,
    now_ms: int,
) -> dict[str, Any]:
    text, encoding_used, enc_warnings = _decode_bytes(raw_bytes)
    lines = text.splitlines()
    log_kind = "event" if file_role == "events_txt" else "incident"

    # Pre-scan leading timestamps for date order
    ts_samples: list[str] = []
    for ln in lines:
        m = _LOG_LEADING_TS_RE.match(ln)
        if m:
            ts_samples.append(m.group(1))
    date_order_detected = _prescan_date_order(ts_samples)

    cur = conn.execute(
        """
        INSERT INTO legacy_files (
            file_sha256, logical_key, filename, file_role, network_label, part_label,
            size_bytes, encoding_used, delimiter, layout_detected, date_order_detected,
            headers_json, column_map_json, total_lines, valid_rows, malformed_rows,
            repeated_headers, imported_utc_ms, first_ts_utc_ms, last_ts_utc_ms
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, 'text', ?, '[]', '{}', ?, 0, 0, 0, ?, NULL, NULL)
        """,
        (
            file_sha256,
            logical_key,
            path.name,
            file_role,
            network_label,
            part_label,
            len(raw_bytes),
            encoding_used,
            date_order_detected,
            len(lines),
            now_ms,
        ),
    )
    file_id = int(cur.lastrowid)
    for w in enc_warnings:
        _record_uncertainty(conn, file_id=file_id, category="encoding_fallback", message=w)

    # Group lines into entries:
    # - Each timestamped line starts a new entry; non-timestamped continuation lines attach to it if indented or non-blank.
    # - Blank lines flush entries.
    entries: list[tuple[int, int, str, str | None]] = []
    cur_start: int | None = None
    cur_lines: list[str] = []
    cur_ts_raw: str | None = None

    def flush() -> None:
        nonlocal cur_start, cur_lines, cur_ts_raw
        if cur_start is not None and cur_lines:
            entries.append((cur_start, cur_start + len(cur_lines) - 1, "\n".join(cur_lines), cur_ts_raw))
        cur_start = None
        cur_lines = []
        cur_ts_raw = None

    for idx, ln in enumerate(lines, start=1):
        if not ln.strip():
            flush()
            continue
        m_ts = _LOG_LEADING_TS_RE.match(ln)
        if m_ts:
            flush()
            cur_start = idx
            cur_ts_raw = m_ts.group(1)
            cur_lines = [ln]
        elif cur_start is not None and (ln.startswith((" ", "\t")) or (log_kind == "incident" and ":" in ln and not _LOG_LEADING_TS_RE.match(ln))):
            cur_lines.append(ln)
        else:
            flush()
            cur_start = idx
            cur_ts_raw = None
            cur_lines = [ln]
    flush()

    imported = 0
    first_ts: int | None = None
    last_ts: int | None = None

    for l_start, l_end, raw_entry, ts_raw in entries:
        redacted = _redact_text(raw_entry)
        ts_info = _parse_timestamp(ts_raw, date_order_hint=date_order_detected) if ts_raw else {"ok": False, "utc_ms": None, "sarajevo_iso": None, "day_period": None}
        ts_ms = ts_info["utc_ms"] if ts_info["ok"] else None
        if ts_ms is not None:
            first_ts = ts_ms if first_ts is None else min(first_ts, ts_ms)
            last_ts = ts_ms if last_ts is None else max(last_ts, ts_ms)

        low = redacted.lower()
        if any(k in low for k in ("critical", "fatal", "outage", "severe")):
            severity = "critical"
        elif any(k in low for k in ("error", "fail", "exception", "denied", "untrusted", "expired")):
            severity = "error"
        elif any(k in low for k in ("warn", "degraded", "retry", "timeout", "loss")):
            severity = "warning"
        elif any(k in low for k in ("info", "started", "resumed", "recovered", "ok")):
            severity = "info"
        else:
            severity = "unknown"

        mentions_ms_cert = int(bool(_MICROSOFT_RE.search(redacted) and _CERT_FAILURE_RE.search(redacted)))
        mentions_dns = int(bool(_DNS_HINT_RE.search(redacted)))
        mentions_ext = int(bool(
            re.search(r"(?i)(external|internet|wan|all targets|simultaneous|outage|offline|unreachable)", redacted)
        ))

        efp = _sha256_text(f"{logical_key}|{l_start}|{l_end}|{_sha256_text(redacted)}")
        c = conn.execute(
            """
            INSERT OR IGNORE INTO legacy_log_entries (
                file_id, entry_fingerprint, log_kind, line_start, line_end,
                timestamp_utc_ms, timestamp_sarajevo, day_period, severity,
                mentions_microsoft_cert, mentions_dns, mentions_external_outage,
                redacted_text, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                file_id,
                efp,
                log_kind,
                l_start,
                l_end,
                ts_ms,
                ts_info.get("sarajevo_iso") if ts_info["ok"] else None,
                ts_info.get("day_period") if ts_info["ok"] else None,
                severity,
                mentions_ms_cert,
                mentions_dns,
                mentions_ext,
                redacted,
                json.dumps({"network": network_label, "part": part_label}, ensure_ascii=False),
            ),
        )
        if c.rowcount > 0:
            imported += 1

    conn.execute(
        """
        UPDATE legacy_files
        SET valid_rows = ?, first_ts_utc_ms = ?, last_ts_utc_ms = ?
        WHERE id = ?
        """,
        (imported, first_ts, last_ts, file_id),
    )
    return {"log_entries_imported": imported, "warnings": enc_warnings}


def import_recordings(source: pathlib.Path, destination: pathlib.Path) -> dict[str, Any]:
    """Read-only, idempotent importer for historical legacy wireless recordings.

    Args:
        source: Path to a single CSV/log recording file or a directory tree
            (e.g., containing ``Network-*/Part-*`` with ``RestaurantWatch-Live Samples.csv``,
            ``Events.txt``, and ``Incidents.txt``). Never modified.
        destination: Path to a dedicated legacy SQLite database file managed
            exclusively by this module.

    Returns:
        JSON-safe dictionary describing the import run, counts, skipped files,
        and warnings/uncertainties.
    """
    src = pathlib.Path(source)
    dst = pathlib.Path(destination)
    started_ms = _now_utc_ms()

    if not src.exists():
        raise FileNotFoundError(f"Legacy recording source does not exist: {src}")

    source_kind, discovered = _discover_sources(src)
    conn = _connect_legacy_db(dst, readonly=False)

    files_imported = 0
    files_skipped_duplicate = 0
    files_skipped_sensitive = 0
    files_skipped_unsupported = 0
    rows_imported = 0
    measurements_imported = 0
    malformed_rows = 0
    log_entries_imported = 0
    warnings: list[str] = []
    file_hashes_for_run: list[str] = []
    imported_files_detail: list[dict[str, Any]] = []
    skipped_files_detail: list[dict[str, Any]] = []

    try:
        with conn:
            for item in discovered:
                fpath: pathlib.Path = item["path"]
                logical_key: str = item["logical_key"]
                fname: str = item["filename"]
                net_label: str | None = item["network_label"]
                part_label: str | None = item["part_label"]

                # 1. Strictly exclude sensitive files BEFORE opening/reading a single byte
                if _is_sensitive_file(fpath):
                    files_skipped_sensitive += 1
                    _record_skipped_file(
                        conn,
                        logical_key=logical_key,
                        filename=fname,
                        reason="sensitive_file_excluded",
                        now_ms=started_ms,
                    )
                    skipped_files_detail.append({"logical_key": logical_key, "reason": "sensitive_file_excluded"})
                    file_hashes_for_run.append(f"sensitive:{logical_key}")
                    continue

                # 2. Check supported file role
                role = _classify_file_role(fpath)
                if role is None:
                    files_skipped_unsupported += 1
                    _record_skipped_file(
                        conn,
                        logical_key=logical_key,
                        filename=fname,
                        reason="unsupported_file_type",
                        now_ms=started_ms,
                    )
                    skipped_files_detail.append({"logical_key": logical_key, "reason": "unsupported_file_type"})
                    continue

                # 3. Read raw bytes read-only and compute content fingerprint
                try:
                    raw_bytes = fpath.read_bytes()
                except OSError as exc:
                    warnings.append(f"Could not read '{logical_key}': {exc}")
                    _record_skipped_file(
                        conn,
                        logical_key=logical_key,
                        filename=fname,
                        reason="unreadable_file",
                        now_ms=started_ms,
                    )
                    skipped_files_detail.append({"logical_key": logical_key, "reason": "unreadable_file"})
                    continue

                file_sha = _sha256_bytes(raw_bytes)
                file_hashes_for_run.append(file_sha)

                # 4. File-level idempotency check
                existing = conn.execute(
                    "SELECT id, logical_key FROM legacy_files WHERE file_sha256 = ?",
                    (file_sha,),
                ).fetchone()
                if existing is not None:
                    files_skipped_duplicate += 1
                    skipped_files_detail.append({
                        "logical_key": logical_key,
                        "reason": "already_imported",
                        "file_sha256": file_sha,
                    })
                    continue

                # 5. Parse & store according to role
                if role == "samples_csv":
                    res = _import_csv_file(
                        conn,
                        path=fpath,
                        raw_bytes=raw_bytes,
                        file_sha256=file_sha,
                        logical_key=logical_key,
                        network_label=net_label,
                        part_label=part_label,
                        now_ms=started_ms,
                    )
                    files_imported += 1
                    rows_imported += res["rows_imported"]
                    measurements_imported += res["measurements_imported"]
                    malformed_rows += res["malformed_rows"]
                    warnings.extend(res["warnings"])
                    imported_files_detail.append({
                        "logical_key": logical_key,
                        "role": role,
                        "file_sha256": file_sha,
                        "rows_imported": res["rows_imported"],
                        "measurements_imported": res["measurements_imported"],
                        "malformed_rows": res["malformed_rows"],
                    })
                else:
                    res = _import_text_log_file(
                        conn,
                        path=fpath,
                        raw_bytes=raw_bytes,
                        file_sha256=file_sha,
                        file_role=role,
                        logical_key=logical_key,
                        network_label=net_label,
                        part_label=part_label,
                        now_ms=started_ms,
                    )
                    files_imported += 1
                    log_entries_imported += res["log_entries_imported"]
                    warnings.extend(res["warnings"])
                    imported_files_detail.append({
                        "logical_key": logical_key,
                        "role": role,
                        "file_sha256": file_sha,
                        "log_entries_imported": res["log_entries_imported"],
                    })

            finished_ms = _now_utc_ms()
            source_fp = _sha256_text("|".join(sorted(file_hashes_for_run))) if file_hashes_for_run else _sha256_text(src.name)
            conn.execute(
                """
                INSERT INTO legacy_import_runs (
                    started_utc_ms, finished_utc_ms, source_kind, source_name, source_fingerprint,
                    files_discovered, files_imported, files_skipped_duplicate,
                    files_skipped_sensitive, files_skipped_unsupported,
                    rows_imported, measurements_imported, malformed_rows,
                    log_entries_imported, warnings_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    started_ms,
                    finished_ms,
                    source_kind,
                    src.name,
                    source_fp,
                    len(discovered),
                    files_imported,
                    files_skipped_duplicate,
                    files_skipped_sensitive,
                    files_skipped_unsupported,
                    rows_imported,
                    measurements_imported,
                    malformed_rows,
                    log_entries_imported,
                    json.dumps(warnings, ensure_ascii=False),
                ),
            )
            conn.execute(
                "INSERT OR REPLACE INTO legacy_meta (key, value) VALUES ('updated_utc_ms', ?)",
                (str(finished_ms),),
            )
    finally:
        conn.close()

    return {
        "label": LEGACY_LABEL,
        "label_bs": LEGACY_LABEL_BS,
        "is_legacy": True,
        "status": "ok",
        "source_kind": source_kind,
        "source_name": src.name,
        "destination": str(dst),
        "files_discovered": len(discovered),
        "files_imported": files_imported,
        "files_skipped_duplicate": files_skipped_duplicate,
        "files_skipped_sensitive": files_skipped_sensitive,
        "files_skipped_unsupported": files_skipped_unsupported,
        "rows_imported": rows_imported,
        "measurements_imported": measurements_imported,
        "malformed_rows": malformed_rows,
        "log_entries_imported": log_entries_imported,
        "imported_files": imported_files_detail,
        "skipped_files": skipped_files_detail,
        "warnings": warnings,
    }


def _ms_to_sarajevo_iso(ts_ms: int | None) -> str | None:
    if ts_ms is None:
        return None
    dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).astimezone(SARAJEVO_TZ)
    return dt.isoformat(timespec="milliseconds")


def _compute_rate_pct(failures: int, total_definitive: int) -> float | None:
    if total_definitive <= 0:
        return None
    return round((failures / total_definitive) * 100.0, 2)


def _compute_file_cadence_and_gaps(
    conn: sqlite3.Connection,
    csv_files: list[sqlite3.Row],
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Independently compute cadence and intra/inter-file gaps only where adequate raw data exists."""
    # Group file_ids by logical_key so appended re-imports of the same recording remain continuous
    series_map: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for frow in csv_files:
        series_map[str(frow["logical_key"])].append(frow)

    per_series_info: dict[str, dict[str, Any]] = {}
    intra_gaps: list[dict[str, Any]] = []
    per_file_summary: list[dict[str, Any]] = []
    file_spans: list[dict[str, Any]] = []

    files_evaluated = 0
    files_insufficient = 0

    for logical_key in sorted(series_map.keys()):
        frows = series_map[logical_key]
        fids = [int(r["id"]) for r in frows]
        placeholders = ",".join("?" for _ in fids)
        net_label = frows[0]["network_label"]
        part_label = frows[0]["part_label"]

        ts_rows = conn.execute(
            f"""
            SELECT DISTINCT timestamp_utc_ms
            FROM legacy_raw_rows
            WHERE file_id IN ({placeholders}) AND timestamp_utc_ms IS NOT NULL
            ORDER BY timestamp_utc_ms ASC
            """,
            fids,
        ).fetchall()
        timestamps = [int(r["timestamp_utc_ms"]) for r in ts_rows]
        deltas_ms = [timestamps[i + 1] - timestamps[i] for i in range(len(timestamps) - 1) if timestamps[i + 1] > timestamps[i]]

        if timestamps:
            file_spans.append({
                "logical_key": logical_key,
                "network": net_label,
                "part": part_label,
                "first_utc_ms": timestamps[0],
                "last_utc_ms": timestamps[-1],
            })

        if len(deltas_ms) < MIN_INTERVALS_FOR_GAP_ANALYSIS:
            files_insufficient += 1
            info = {
                "adequate": False,
                "median_interval_s": None,
                "gap_threshold_s": None,
                "positive_intervals": len(deltas_ms),
                "gap_count": 0,
            }
            per_series_info[logical_key] = info
            per_file_summary.append({
                "logical_key": logical_key,
                "status": "insufficient_data",
                "positive_intervals": len(deltas_ms),
                "required_intervals": MIN_INTERVALS_FOR_GAP_ANALYSIS,
                "median_interval_seconds": None,
                "gap_threshold_seconds": None,
                "gap_count": 0,
            })
            continue

        files_evaluated += 1
        median_ms = statistics.median(deltas_ms)
        median_s = round(median_ms / 1000.0, 3)
        threshold_s = round(max(GAP_CADENCE_MULTIPLIER * median_s, MIN_GAP_THRESHOLD_SECONDS), 3)
        threshold_ms = threshold_s * 1000.0

        file_gap_count = 0
        for i in range(len(timestamps) - 1):
            delta_ms = timestamps[i + 1] - timestamps[i]
            if delta_ms > threshold_ms:
                file_gap_count += 1
                intra_gaps.append({
                    "logical_key": logical_key,
                    "network": net_label,
                    "part": part_label,
                    "start_utc_ms": timestamps[i],
                    "end_utc_ms": timestamps[i + 1],
                    "start_sarajevo": _ms_to_sarajevo_iso(timestamps[i]),
                    "end_sarajevo": _ms_to_sarajevo_iso(timestamps[i + 1]),
                    "duration_seconds": round(delta_ms / 1000.0, 3),
                    "expected_cadence_seconds": median_s,
                    "threshold_seconds": threshold_s,
                })

        info = {
            "adequate": True,
            "median_interval_s": median_s,
            "gap_threshold_s": threshold_s,
            "positive_intervals": len(deltas_ms),
            "gap_count": file_gap_count,
        }
        per_series_info[logical_key] = info
        per_file_summary.append({
            "logical_key": logical_key,
            "status": "ok",
            "positive_intervals": len(deltas_ms),
            "median_interval_seconds": median_s,
            "gap_threshold_seconds": threshold_s,
            "gap_count": file_gap_count,
        })

    # Inter-file boundaries (ordered chronologically; reported separately from intra-file gaps)
    file_spans.sort(key=lambda x: (x["first_utc_ms"], x["last_utc_ms"]))
    inter_boundaries: list[dict[str, Any]] = []
    for i in range(len(file_spans) - 1):
        a = file_spans[i]
        b = file_spans[i + 1]
        diff_ms = b["first_utc_ms"] - a["last_utc_ms"]
        inter_boundaries.append({
            "from_file": a["logical_key"],
            "to_file": b["logical_key"],
            "from_end_sarajevo": _ms_to_sarajevo_iso(a["last_utc_ms"]),
            "to_start_sarajevo": _ms_to_sarajevo_iso(b["first_utc_ms"]),
            "separation_seconds": round(diff_ms / 1000.0, 3),
            "overlaps": diff_ms < 0,
        })

    total_gap_s = round(sum(g["duration_seconds"] for g in intra_gaps), 3)
    longest_gap_s = max((g["duration_seconds"] for g in intra_gaps), default=None)

    gaps_section = {
        "status": "ok" if files_evaluated > 0 else "insufficient_data",
        "reason": None if files_evaluated > 0 else (
            f"No CSV file has at least {MIN_INTERVALS_FOR_GAP_ANALYSIS} positive timestamp intervals for cadence estimation."
        ),
        "note": "Gaps represent unobserved recording intervals and are never counted as outages.",
        "files_evaluated": files_evaluated,
        "files_insufficient_data": files_insufficient,
        "intra_file_gap_count": len(intra_gaps),
        "total_intra_file_gap_seconds": total_gap_s,
        "longest_intra_file_gap_seconds": longest_gap_s,
        "intra_file_gaps": intra_gaps[:MAX_GAP_DETAIL_ITEMS],
        "intra_file_gaps_truncated": len(intra_gaps) > MAX_GAP_DETAIL_ITEMS,
        "inter_file_boundaries": inter_boundaries[:MAX_GAP_DETAIL_ITEMS],
        "per_file_cadence": per_file_summary,
    }
    return per_series_info, gaps_section


def _build_external_snapshots_for_file(
    rows: list[sqlite3.Row],
    layout: str,
) -> tuple[list[dict[str, Any]], str, int]:
    """Group external definitive measurements in one file into sampling snapshots."""
    if not rows:
        return [], "none", 0

    # Check if wide layout or if distinct targets already share exact timestamps
    exact_groups: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for r in rows:
        exact_groups[int(r["timestamp_utc_ms"])].append(r)

    has_multi_at_exact = any(len({r["probe_key"] for r in grp}) >= 2 for grp in exact_groups.values())
    if layout == "wide" or has_multi_at_exact:
        snapshots: list[dict[str, Any]] = []
        for ts_ms in sorted(exact_groups.keys()):
            grp = exact_groups[ts_ms]
            by_target: dict[str, int] = {}
            day_period = grp[0]["day_period"]
            for r in grp:
                pk = str(r["probe_key"])
                val = int(r["is_success"])
                # If repeated within exact same timestamp, failure takes precedence only if all failed? Keep latest or min
                by_target[pk] = min(by_target[pk], val) if pk in by_target else val
            tested = sorted(by_target.keys())
            failed = sorted(k for k, v in by_target.items() if v == 0)
            snapshots.append({
                "ts_start_ms": ts_ms,
                "ts_end_ms": ts_ms,
                "day_period": day_period,
                "tested": tested,
                "failed": failed,
            })
        return snapshots, "exact_timestamp", 0

    # Sequential long-format sweep grouping: estimate per-target median cadence
    per_target_ts: dict[str, list[int]] = defaultdict(list)
    for r in rows:
        per_target_ts[str(r["probe_key"])].append(int(r["timestamp_utc_ms"]))
    cadence_deltas: list[int] = []
    for ts_list in per_target_ts.values():
        ts_list.sort()
        for i in range(len(ts_list) - 1):
            d = ts_list[i + 1] - ts_list[i]
            if d > 0:
                cadence_deltas.append(d)

    if cadence_deltas:
        median_target_cadence_ms = statistics.median(cadence_deltas)
        sweep_window_ms = min(5000, int(0.25 * median_target_cadence_ms)) if median_target_cadence_ms >= 4000 else 0
    else:
        sweep_window_ms = 0

    sorted_rows = sorted(rows, key=lambda r: (int(r["timestamp_utc_ms"]), str(r["probe_key"])))
    snapshots = []
    cur_start: int | None = None
    cur_end: int | None = None
    cur_day: str | None = None
    cur_targets: dict[str, int] = {}

    def flush_snap() -> None:
        nonlocal cur_start, cur_end, cur_day, cur_targets
        if cur_start is not None and cur_end is not None and cur_targets:
            snapshots.append({
                "ts_start_ms": cur_start,
                "ts_end_ms": cur_end,
                "day_period": cur_day,
                "tested": sorted(cur_targets.keys()),
                "failed": sorted(k for k, v in cur_targets.items() if v == 0),
            })
        cur_start = None
        cur_end = None
        cur_day = None
        cur_targets = {}

    for r in sorted_rows:
        ts_ms = int(r["timestamp_utc_ms"])
        pk = str(r["probe_key"])
        val = int(r["is_success"])
        if (
            cur_start is None
            or pk in cur_targets
            or (ts_ms - cur_start) > sweep_window_ms
        ):
            flush_snap()
            cur_start = ts_ms
            cur_end = ts_ms
            cur_day = r["day_period"]
            cur_targets = {pk: val}
        else:
            cur_end = max(cur_end or ts_ms, ts_ms)
            cur_targets[pk] = val
    flush_snap()

    mode = "sweep_window" if sweep_window_ms > 0 else "exact_timestamp"
    return snapshots, mode, sweep_window_ms


def _compute_simultaneous_external(
    conn: sqlite3.Connection,
    csv_files: list[sqlite3.Row],
    per_series_cadence: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, int]]:
    """Compute simultaneous external failures and episodes with explicit duration bounds."""
    ext_targets_rows = conn.execute(
        """
        SELECT DISTINCT probe_key
        FROM legacy_measurements
        WHERE scope = 'external' AND is_success IS NOT NULL AND timestamp_utc_ms IS NOT NULL
        ORDER BY probe_key ASC
        """
    ).fetchall()
    external_targets = [str(r["probe_key"]) for r in ext_targets_rows]

    day_night_sim_counts = {"daytime": 0, "night": 0}

    if len(external_targets) < 2:
        return (
            {
                "status": "insufficient_data",
                "reason": "At least 2 distinct identifiable external targets with valid timestamps are required.",
                "distinct_external_targets": len(external_targets),
                "external_targets": external_targets,
                "snapshots_with_multiple_external_targets": 0,
                "simultaneous_failure_snapshots": 0,
                "all_external_failed_snapshots": 0,
                "episode_count": 0,
                "bounded_episode_count": 0,
                "unbounded_episode_count": 0,
                "total_min_duration_seconds": 0.0,
                "total_max_duration_seconds_bounded_only": None,
                "longest_episode_min_duration_seconds": None,
                "longest_episode_max_duration_seconds": None,
                "episodes": [],
            },
            day_night_sim_counts,
        )

    series_map: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for frow in csv_files:
        series_map[str(frow["logical_key"])].append(frow)

    multi_target_snapshots = 0
    sim_failure_snapshots = 0
    all_failed_snapshots = 0
    episodes: list[dict[str, Any]] = []
    grouping_modes: set[str] = set()

    for logical_key in sorted(series_map.keys()):
        frows = series_map[logical_key]
        fids = [int(r["id"]) for r in frows]
        placeholders = ",".join("?" for _ in fids)
        layout = str(frows[0]["layout_detected"])
        net_label = frows[0]["network_label"]
        part_label = frows[0]["part_label"]

        rows = conn.execute(
            f"""
            SELECT timestamp_utc_ms, day_period, probe_key, is_success
            FROM legacy_measurements
            WHERE file_id IN ({placeholders}) AND scope = 'external' AND is_success IS NOT NULL AND timestamp_utc_ms IS NOT NULL
            ORDER BY timestamp_utc_ms ASC
            """,
            fids,
        ).fetchall()
        if not rows:
            continue

        snapshots, mode, sweep_ms = _build_external_snapshots_for_file(rows, layout)
        grouping_modes.add(f"{mode}({sweep_ms}ms)" if mode == "sweep_window" else mode)
        cadence_info = per_series_cadence.get(logical_key, {})
        gap_threshold_s: float | None = cadence_info.get("gap_threshold_s")

        # Mark each snapshot
        annotated: list[dict[str, Any]] = []
        for s in snapshots:
            n_tested = len(s["tested"])
            n_failed = len(s["failed"])
            is_multi = n_tested >= 2
            is_sim_fail = n_failed >= 2
            is_all_fail = is_multi and (n_failed == n_tested)
            if is_multi:
                multi_target_snapshots += 1
            if is_sim_fail:
                sim_failure_snapshots += 1
                dp = s["day_period"]
                if dp in day_night_sim_counts:
                    day_night_sim_counts[dp] += 1
            if is_all_fail:
                all_failed_snapshots += 1
            annotated.append({
                **s,
                "is_multi": is_multi,
                "is_sim_fail": is_sim_fail,
                "is_all_fail": is_all_fail,
            })

        # Extract episodes, NEVER bridging across an intra-file monitoring gap
        i = 0
        n = len(annotated)
        while i < n:
            if not annotated[i]["is_sim_fail"]:
                i += 1
                continue

            ep_start_idx = i
            ep_end_idx = i
            while ep_end_idx + 1 < n and annotated[ep_end_idx + 1]["is_sim_fail"]:
                delta_s = (annotated[ep_end_idx + 1]["ts_start_ms"] - annotated[ep_end_idx]["ts_end_ms"]) / 1000.0
                if gap_threshold_s is not None and delta_s > gap_threshold_s:
                    # Split episode at monitoring gap — never treat gap as outage
                    break
                ep_end_idx += 1

            ep_snaps = annotated[ep_start_idx : ep_end_idx + 1]
            start_ms = ep_snaps[0]["ts_start_ms"]
            end_ms = ep_snaps[-1]["ts_end_ms"]
            min_dur_s = round(max(0.0, (end_ms - start_ms) / 1000.0), 3)

            # Determine left and right healthy brackets (strictly without crossing a gap)
            left_ok = False
            left_ts_ms: int | None = None
            if ep_start_idx > 0 and gap_threshold_s is not None:
                prev_snap = annotated[ep_start_idx - 1]
                left_delta_s = (start_ms - prev_snap["ts_end_ms"]) / 1000.0
                if not prev_snap["is_sim_fail"] and prev_snap["is_multi"] and left_delta_s <= gap_threshold_s:
                    left_ok = True
                    left_ts_ms = prev_snap["ts_end_ms"]

            right_ok = False
            right_ts_ms: int | None = None
            if ep_end_idx + 1 < n and gap_threshold_s is not None:
                next_snap = annotated[ep_end_idx + 1]
                right_delta_s = (next_snap["ts_start_ms"] - end_ms) / 1000.0
                if not next_snap["is_sim_fail"] and next_snap["is_multi"] and right_delta_s <= gap_threshold_s:
                    right_ok = True
                    right_ts_ms = next_snap["ts_start_ms"]

            bounded = left_ok and right_ok
            max_dur_s = (
                round(max(min_dur_s, (right_ts_ms - left_ts_ms) / 1000.0), 3)
                if (bounded and left_ts_ms is not None and right_ts_ms is not None)
                else None
            )

            periods = {s["day_period"] for s in ep_snaps if s["day_period"]}
            ep_period = next(iter(periods)) if len(periods) == 1 else ("spans_day_and_night" if len(periods) > 1 else "unknown")
            targets_aff = sorted({t for s in ep_snaps for t in s["failed"]})

            episodes.append({
                "logical_key": logical_key,
                "network": net_label,
                "part": part_label,
                "start_utc_ms": start_ms,
                "end_utc_ms": end_ms,
                "start_sarajevo": _ms_to_sarajevo_iso(start_ms),
                "end_sarajevo": _ms_to_sarajevo_iso(end_ms),
                "sample_count": len(ep_snaps),
                "min_duration_seconds": min_dur_s,
                "max_duration_seconds": max_dur_s,
                "bounded": bounded,
                "unbounded_start": not left_ok,
                "unbounded_end": not right_ok,
                "cadence_adequate_for_bounds": gap_threshold_s is not None,
                "all_external_failed": all(s["is_all_fail"] for s in ep_snaps),
                "max_concurrent_failed_targets": max(len(s["failed"]) for s in ep_snaps),
                "targets_affected": targets_aff,
                "day_period": ep_period,
            })
            i = ep_end_idx + 1

    if multi_target_snapshots == 0:
        return (
            {
                "status": "insufficient_data",
                "reason": "External targets were never observed together in the same snapshot/sweep.",
                "distinct_external_targets": len(external_targets),
                "external_targets": external_targets,
                "snapshots_with_multiple_external_targets": 0,
                "simultaneous_failure_snapshots": 0,
                "all_external_failed_snapshots": 0,
                "episode_count": 0,
                "bounded_episode_count": 0,
                "unbounded_episode_count": 0,
                "total_min_duration_seconds": 0.0,
                "total_max_duration_seconds_bounded_only": None,
                "longest_episode_min_duration_seconds": None,
                "longest_episode_max_duration_seconds": None,
                "episodes": [],
            },
            day_night_sim_counts,
        )

    bounded_eps = [e for e in episodes if e["bounded"] and e["max_duration_seconds"] is not None]
    total_min_s = round(sum(e["min_duration_seconds"] for e in episodes), 3)
    total_max_bounded_s = (
        round(sum(float(e["max_duration_seconds"]) for e in bounded_eps), 3)
        if bounded_eps
        else None
    )
    longest_min_s = max((e["min_duration_seconds"] for e in episodes), default=None)
    longest_max_s = max((float(e["max_duration_seconds"]) for e in bounded_eps), default=None)

    return (
        {
            "status": "ok",
            "reason": None,
            "grouping_modes": sorted(grouping_modes),
            "distinct_external_targets": len(external_targets),
            "external_targets": external_targets,
            "snapshots_with_multiple_external_targets": multi_target_snapshots,
            "simultaneous_failure_snapshots": sim_failure_snapshots,
            "all_external_failed_snapshots": all_failed_snapshots,
            "episode_count": len(episodes),
            "bounded_episode_count": len(bounded_eps),
            "unbounded_episode_count": len(episodes) - len(bounded_eps),
            "total_min_duration_seconds": total_min_s,
            "total_max_duration_seconds_bounded_only": total_max_bounded_s,
            "longest_episode_min_duration_seconds": longest_min_s,
            "longest_episode_max_duration_seconds": longest_max_s,
            "episodes": episodes[:MAX_EPISODE_DETAIL_ITEMS],
            "episodes_truncated": len(episodes) > MAX_EPISODE_DETAIL_ITEMS,
        },
        day_night_sim_counts,
    )


def _compute_dns_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    def role_stats(role: str) -> dict[str, Any]:
        row = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN is_success = 1 THEN 1 ELSE 0 END) AS succ,
                SUM(CASE WHEN is_success = 0 THEN 1 ELSE 0 END) AS fail,
                SUM(CASE WHEN is_success IS NULL THEN 1 ELSE 0 END) AS unk
            FROM legacy_measurements
            WHERE dns_role = ?
            """,
            (role,),
        ).fetchone()
        total = int(row["total"] or 0)
        succ = int(row["succ"] or 0)
        fail = int(row["fail"] or 0)
        unk = int(row["unk"] or 0)
        definitive = succ + fail
        return {
            "status": "ok" if definitive > 0 else "insufficient_data",
            "total": total,
            "definitive": definitive,
            "success": succ,
            "failures": fail,
            "unknown_or_ambiguous": unk,
            "failure_rate_pct": _compute_rate_pct(fail, definitive),
        }

    router_stats = role_stats("router_dns")
    indep_stats = role_stats("independent_dns")
    unclass_stats = role_stats("unclassified_dns")

    # Co-observed timestamps (same file & timestamp) for router vs independent DNS
    co_rows = conn.execute(
        """
        SELECT
            file_id,
            timestamp_utc_ms,
            MIN(CASE WHEN dns_role = 'router_dns' THEN is_success END) AS router_ok,
            MIN(CASE WHEN dns_role = 'independent_dns' THEN is_success END) AS indep_ok
        FROM legacy_measurements
        WHERE dns_role IN ('router_dns', 'independent_dns')
          AND is_success IS NOT NULL
          AND timestamp_utc_ms IS NOT NULL
        GROUP BY file_id, timestamp_utc_ms
        HAVING router_ok IS NOT NULL AND indep_ok IS NOT NULL
        """
    ).fetchall()

    both_ok = router_only = indep_only = both_fail = 0
    for r in co_rows:
        rk, ik = int(r["router_ok"]), int(r["indep_ok"])
        if rk == 1 and ik == 1:
            both_ok += 1
        elif rk == 0 and ik == 1:
            router_only += 1
        elif rk == 1 and ik == 0:
            indep_only += 1
        else:
            both_fail += 1

    any_dns = (router_stats["definitive"] + indep_stats["definitive"] + unclass_stats["total"]) > 0
    return {
        "status": "ok" if (router_stats["definitive"] > 0 or indep_stats["definitive"] > 0) else "insufficient_data",
        "router_dns": router_stats,
        "independent_dns": indep_stats,
        "unclassified_dns": {
            "total": unclass_stats["total"],
            "success": unclass_stats["success"],
            "failures": unclass_stats["failures"],
            "unknown_or_ambiguous": unclass_stats["unknown_or_ambiguous"],
            "note": (
                "DNS observations without clear router/local vs independent/public resolver identity are kept separate and not guessed."
                if unclass_stats["total"] > 0
                else None
            ),
        },
        "comparison": {
            "status": "ok" if len(co_rows) > 0 else "insufficient_data",
            "co_observed_snapshots": len(co_rows),
            "both_ok": both_ok,
            "router_only_failed": router_only,
            "independent_only_failed": indep_only,
            "both_failed": both_fail,
        },
        "has_any_dns_data": any_dns,
    }


def _compute_microsoft_cert_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    ms_row = conn.execute(
        """
        SELECT
            COUNT(*) AS total,
            SUM(CASE WHEN is_success = 1 THEN 1 ELSE 0 END) AS succ,
            SUM(CASE WHEN is_microsoft_cert_failure = 1 THEN 1 ELSE 0 END) AS cert_fail,
            SUM(CASE WHEN is_success = 0 AND is_microsoft_cert_failure = 0 THEN 1 ELSE 0 END) AS other_fail
        FROM legacy_measurements
        WHERE is_microsoft_target = 1
        """
    ).fetchone()
    non_ms_cert = conn.execute(
        """
        SELECT COUNT(*) AS cnt
        FROM legacy_measurements
        WHERE is_microsoft_target = 0 AND is_cert_failure = 1 AND is_success = 0
        """
    ).fetchone()

    cert_samples = conn.execute(
        """
        SELECT f.logical_key, m.timestamp_utc_ms, m.timestamp_sarajevo, m.day_period,
               m.probe_key, m.target, m.outcome, m.error_text
        FROM legacy_measurements m
        JOIN legacy_files f ON f.id = m.file_id
        WHERE m.is_microsoft_cert_failure = 1
        ORDER BY m.timestamp_utc_ms ASC
        LIMIT ?
        """,
        (MAX_CERT_SAMPLE_ITEMS,),
    ).fetchall()

    log_mentions = conn.execute(
        """
        SELECT f.logical_key, e.log_kind, e.line_start, e.timestamp_utc_ms,
               e.timestamp_sarajevo, e.severity, e.redacted_text
        FROM legacy_log_entries e
        JOIN legacy_files f ON f.id = e.file_id
        WHERE e.mentions_microsoft_cert = 1
        ORDER BY e.timestamp_utc_ms ASC, e.id ASC
        LIMIT ?
        """,
        (MAX_LOG_PREVIEW_ITEMS,),
    ).fetchall()

    events_cnt = sum(1 for r in log_mentions if r["log_kind"] == "event")
    incidents_cnt = sum(1 for r in log_mentions if r["log_kind"] == "incident")

    ms_total = int(ms_row["total"] or 0)
    ms_cert_fail = int(ms_row["cert_fail"] or 0)
    ms_other_fail = int(ms_row["other_fail"] or 0)
    ms_succ = int(ms_row["succ"] or 0)
    non_ms_cert_cnt = int(non_ms_cert["cnt"] or 0)

    has_evidence = ms_total > 0 or len(log_mentions) > 0
    return {
        "status": "ok" if has_evidence else "insufficient_data",
        "reason": None if has_evidence else "No Microsoft targets or Microsoft certificate log entries found in imported recordings.",
        "microsoft_observations_total": ms_total,
        "microsoft_success": ms_succ,
        "microsoft_cert_validation_failures": ms_cert_fail,
        "microsoft_other_or_unspecified_failures": ms_other_fail,
        "non_microsoft_or_unspecified_cert_failures": non_ms_cert_cnt,
        "log_mentions": {
            "events_count": events_cnt,
            "incidents_count": incidents_cnt,
            "entries": [
                {
                    "logical_key": r["logical_key"],
                    "log_kind": r["log_kind"],
                    "line_start": int(r["line_start"]),
                    "timestamp_sarajevo": r["timestamp_sarajevo"],
                    "severity": r["severity"],
                    "text": r["redacted_text"][:240],
                }
                for r in log_mentions
            ],
        },
        "failure_samples": [
            {
                "logical_key": r["logical_key"],
                "timestamp_utc_ms": r["timestamp_utc_ms"],
                "timestamp_sarajevo": r["timestamp_sarajevo"],
                "day_period": r["day_period"],
                "probe_key": r["probe_key"],
                "target": r["target"],
                "outcome": r["outcome"],
                "error_text": r["error_text"],
            }
            for r in cert_samples
        ],
    }


def _compute_daytime_vs_night(
    conn: sqlite3.Connection,
    day_night_sim_counts: dict[str, int],
) -> dict[str, Any]:
    def period_stats(period: str) -> dict[str, Any]:
        row_cnt = conn.execute(
            """
            SELECT COUNT(DISTINCT raw_row_id) AS rows_cnt,
                   COUNT(*) AS obs_total,
                   SUM(CASE WHEN is_success IS NOT NULL THEN 1 ELSE 0 END) AS obs_def,
                   SUM(CASE WHEN is_success = 0 THEN 1 ELSE 0 END) AS failures,
                   SUM(CASE WHEN dns_role = 'router_dns' AND is_success = 0 THEN 1 ELSE 0 END) AS router_dns_fail,
                   SUM(CASE WHEN dns_role = 'independent_dns' AND is_success = 0 THEN 1 ELSE 0 END) AS indep_dns_fail,
                   SUM(CASE WHEN is_microsoft_cert_failure = 1 THEN 1 ELSE 0 END) AS ms_cert_fail
            FROM legacy_measurements
            WHERE day_period = ?
            """,
            (period,),
        ).fetchone()
        obs_def = int(row_cnt["obs_def"] or 0)
        failures = int(row_cnt["failures"] or 0)
        return {
            "rows": int(row_cnt["rows_cnt"] or 0),
            "probe_observations": int(row_cnt["obs_total"] or 0),
            "definitive_observations": obs_def,
            "failures": failures,
            "failure_rate_pct": _compute_rate_pct(failures, obs_def),
            "simultaneous_external_failure_snapshots": day_night_sim_counts.get(period, 0),
            "router_dns_failures": int(row_cnt["router_dns_fail"] or 0),
            "independent_dns_failures": int(row_cnt["indep_dns_fail"] or 0),
            "microsoft_cert_failures": int(row_cnt["ms_cert_fail"] or 0),
        }

    day = period_stats("daytime")
    night = period_stats("night")
    unassigned = int(
        conn.execute("SELECT COUNT(*) FROM legacy_measurements WHERE day_period IS NULL").fetchone()[0]
    )
    both_observed = day["probe_observations"] > 0 and night["probe_observations"] > 0
    any_observed = day["probe_observations"] > 0 or night["probe_observations"] > 0

    note = None
    if any_observed and not both_observed:
        missing_period = "night" if day["probe_observations"] > 0 else "daytime"
        note = f"No observations recorded during {missing_period} (Europe/Sarajevo); do not interpret absence as health or outage."

    return {
        "status": "ok" if any_observed else "insufficient_data",
        "timezone": SARAJEVO_TZ_NAME,
        "definition": "Daytime 06:00-21:59 Europe/Sarajevo; Night 22:00-05:59 Europe/Sarajevo",
        "both_periods_observed": both_observed,
        "note": note,
        "daytime": day,
        "night": night,
        "unassigned_timestamp_observations": unassigned,
    }


def _empty_summary(destination: pathlib.Path, status: str) -> dict[str, Any]:
    return {
        "label": LEGACY_LABEL,
        "label_bs": LEGACY_LABEL_BS,
        "is_legacy": True,
        "separate_from_live": True,
        "measurement_medium": "wireless_legacy",
        "timezone": SARAJEVO_TZ_NAME,
        "exists": status != "not_found",
        "status": status,
        "database": {
            "path": str(destination),
            "schema_version": SCHEMA_VERSION,
        },
        "inventory": {
            "files_imported": 0,
            "csv_files_imported": 0,
            "event_files_imported": 0,
            "incident_files_imported": 0,
            "files_skipped_sensitive": 0,
            "files_skipped_unsupported": 0,
            "networks": [],
            "parts": [],
            "files": [],
        },
        "time_range": {
            "first_utc_ms": None,
            "last_utc_ms": None,
            "first_sarajevo": None,
            "last_sarajevo": None,
            "observed_span_seconds": None,
            "assumed_sarajevo_rows": 0,
            "explicit_timezone_rows": 0,
            "ambiguous_timestamp_rows": 0,
        },
        "measurements": {
            "csv_rows_valid": 0,
            "csv_rows_malformed": 0,
            "probe_observations_total": 0,
            "probe_observations_definitive": 0,
            "probe_observations_success": 0,
            "probe_observations_failure": 0,
            "probe_observations_unknown_or_ambiguous": 0,
            "by_scope": {},
            "by_probe_kind": {},
            "by_network_part": [],
        },
        "simultaneous_external_failures": {
            "status": "insufficient_data",
            "reason": "No legacy recordings imported.",
            "distinct_external_targets": 0,
            "external_targets": [],
            "snapshots_with_multiple_external_targets": 0,
            "simultaneous_failure_snapshots": 0,
            "all_external_failed_snapshots": 0,
            "episode_count": 0,
            "bounded_episode_count": 0,
            "unbounded_episode_count": 0,
            "total_min_duration_seconds": 0.0,
            "total_max_duration_seconds_bounded_only": None,
            "longest_episode_min_duration_seconds": None,
            "longest_episode_max_duration_seconds": None,
            "episodes": [],
        },
        "dns": {
            "status": "insufficient_data",
            "router_dns": {"status": "insufficient_data", "total": 0, "definitive": 0, "success": 0, "failures": 0, "unknown_or_ambiguous": 0, "failure_rate_pct": None},
            "independent_dns": {"status": "insufficient_data", "total": 0, "definitive": 0, "success": 0, "failures": 0, "unknown_or_ambiguous": 0, "failure_rate_pct": None},
            "unclassified_dns": {"total": 0, "success": 0, "failures": 0, "unknown_or_ambiguous": 0, "note": None},
            "comparison": {"status": "insufficient_data", "co_observed_snapshots": 0, "both_ok": 0, "router_only_failed": 0, "independent_only_failed": 0, "both_failed": 0},
            "has_any_dns_data": False,
        },
        "microsoft_certificate_validation": {
            "status": "insufficient_data",
            "reason": "No legacy recordings imported.",
            "microsoft_observations_total": 0,
            "microsoft_success": 0,
            "microsoft_cert_validation_failures": 0,
            "microsoft_other_or_unspecified_failures": 0,
            "non_microsoft_or_unspecified_cert_failures": 0,
            "log_mentions": {"events_count": 0, "incidents_count": 0, "entries": []},
            "failure_samples": [],
        },
        "daytime_vs_night": {
            "status": "insufficient_data",
            "timezone": SARAJEVO_TZ_NAME,
            "definition": "Daytime 06:00-21:59 Europe/Sarajevo; Night 22:00-05:59 Europe/Sarajevo",
            "both_periods_observed": False,
            "note": None,
            "daytime": {"rows": 0, "probe_observations": 0, "definitive_observations": 0, "failures": 0, "failure_rate_pct": None, "simultaneous_external_failure_snapshots": 0, "router_dns_failures": 0, "independent_dns_failures": 0, "microsoft_cert_failures": 0},
            "night": {"rows": 0, "probe_observations": 0, "definitive_observations": 0, "failures": 0, "failure_rate_pct": None, "simultaneous_external_failure_snapshots": 0, "router_dns_failures": 0, "independent_dns_failures": 0, "microsoft_cert_failures": 0},
            "unassigned_timestamp_observations": 0,
        },
        "gaps": {
            "status": "insufficient_data",
            "reason": "No legacy recordings imported.",
            "note": "Gaps represent unobserved recording intervals and are never counted as outages.",
            "files_evaluated": 0,
            "files_insufficient_data": 0,
            "intra_file_gap_count": 0,
            "total_intra_file_gap_seconds": 0.0,
            "longest_intra_file_gap_seconds": None,
            "intra_file_gaps": [],
            "intra_file_gaps_truncated": False,
            "inter_file_boundaries": [],
            "per_file_cadence": [],
        },
        "logs": {
            "events_count": 0,
            "incidents_count": 0,
            "mentions_microsoft_cert": 0,
            "mentions_dns": 0,
            "mentions_external_outage": 0,
            "recent_incidents": [],
        },
        "uncertainties": [],
        "limitations": [
            "Legacy wireless recordings are historical Wi-Fi measurements and are never merged with live Ethernet/Wi-Fi VERA NOC evidence.",
            "Absence of data or monitoring gaps are never treated as outages.",
        ],
    }


def summary(destination: pathlib.Path) -> dict[str, Any]:
    """Compute an independent, JSON-safe summary from a legacy wireless SQLite database.

    Opens ``destination`` strictly read-only. If the database does not exist,
    returns a structured JSON-safe ``status="not_found"`` summary without creating files.
    """
    dst = pathlib.Path(destination)
    if not dst.exists():
        return _empty_summary(dst, status="not_found")

    conn = _connect_legacy_db(dst, readonly=True)
    try:
        tables = {
            r["name"]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        if "legacy_meta" not in tables:
            raise ValueError(f"SQLite file '{dst}' is not a valid VERA NOC legacy wireless database.")

        meta = dict(conn.execute("SELECT key, value FROM legacy_meta").fetchall())
        if meta.get("label") != LEGACY_LABEL or meta.get("is_legacy") != "true":
            raise ValueError(f"SQLite file '{dst}' does not match expected legacy metadata.")

        all_files = conn.execute("SELECT * FROM legacy_files ORDER BY logical_key ASC").fetchall()
        if not all_files:
            out = _empty_summary(dst, status="empty")
            skipped_rows = conn.execute(
                "SELECT reason, COUNT(*) AS cnt FROM legacy_skipped_files GROUP BY reason"
            ).fetchall()
            skip_map = {r["reason"]: int(r["cnt"]) for r in skipped_rows}
            out["inventory"]["files_skipped_sensitive"] = skip_map.get("sensitive_file_excluded", 0)
            out["inventory"]["files_skipped_unsupported"] = skip_map.get("unsupported_file_type", 0)
            return out

        csv_files = [f for f in all_files if f["file_role"] == "samples_csv"]
        event_files = [f for f in all_files if f["file_role"] == "events_txt"]
        incident_files = [f for f in all_files if f["file_role"] == "incidents_txt"]

        skipped_rows = conn.execute(
            "SELECT reason, COUNT(*) AS cnt FROM legacy_skipped_files GROUP BY reason"
        ).fetchall()
        skip_map = {r["reason"]: int(r["cnt"]) for r in skipped_rows}

        networks = sorted({str(f["network_label"]) for f in all_files if f["network_label"]})
        parts = sorted({str(f["part_label"]) for f in all_files if f["part_label"]})

        # Time range and timezone provenance
        tr_row = conn.execute(
            """
            SELECT
                MIN(timestamp_utc_ms) AS min_ts,
                MAX(timestamp_utc_ms) AS max_ts,
                SUM(CASE WHEN timestamp_tz_source = 'assumed_sarajevo' THEN 1 ELSE 0 END) AS assumed_tz,
                SUM(CASE WHEN timestamp_tz_source IN ('explicit', 'header_utc') THEN 1 ELSE 0 END) AS explicit_tz,
                SUM(CASE WHEN timestamp_ambiguous = 1 THEN 1 ELSE 0 END) AS ambig_ts
            FROM legacy_raw_rows
            """
        ).fetchone()
        min_ts = tr_row["min_ts"]
        max_ts = tr_row["max_ts"]
        span_s = round((max_ts - min_ts) / 1000.0, 3) if (min_ts is not None and max_ts is not None) else None

        # Measurement counts
        csv_valid_rows = int(conn.execute("SELECT COUNT(*) FROM legacy_raw_rows").fetchone()[0])
        csv_malformed_rows = int(conn.execute("SELECT COUNT(*) FROM legacy_malformed_rows").fetchone()[0])

        meas_totals = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN is_success IS NOT NULL THEN 1 ELSE 0 END) AS def_cnt,
                SUM(CASE WHEN is_success = 1 THEN 1 ELSE 0 END) AS succ_cnt,
                SUM(CASE WHEN is_success = 0 THEN 1 ELSE 0 END) AS fail_cnt,
                SUM(CASE WHEN is_success IS NULL THEN 1 ELSE 0 END) AS unk_cnt
            FROM legacy_measurements
            """
        ).fetchone()

        by_scope: dict[str, dict[str, int]] = {}
        for r in conn.execute(
            """
            SELECT scope, COUNT(*) AS total,
                   SUM(CASE WHEN is_success = 1 THEN 1 ELSE 0 END) AS succ,
                   SUM(CASE WHEN is_success = 0 THEN 1 ELSE 0 END) AS fail,
                   SUM(CASE WHEN is_success IS NULL THEN 1 ELSE 0 END) AS unk
            FROM legacy_measurements
            GROUP BY scope
            """
        ).fetchall():
            by_scope[str(r["scope"])] = {
                "total": int(r["total"]),
                "success": int(r["succ"] or 0),
                "failures": int(r["fail"] or 0),
                "unknown_or_ambiguous": int(r["unk"] or 0),
            }

        by_kind: dict[str, dict[str, int]] = {}
        for r in conn.execute(
            """
            SELECT probe_kind, COUNT(*) AS total,
                   SUM(CASE WHEN is_success = 1 THEN 1 ELSE 0 END) AS succ,
                   SUM(CASE WHEN is_success = 0 THEN 1 ELSE 0 END) AS fail,
                   SUM(CASE WHEN is_success IS NULL THEN 1 ELSE 0 END) AS unk
            FROM legacy_measurements
            GROUP BY probe_kind
            """
        ).fetchall():
            by_kind[str(r["probe_kind"])] = {
                "total": int(r["total"]),
                "success": int(r["succ"] or 0),
                "failures": int(r["fail"] or 0),
                "unknown_or_ambiguous": int(r["unk"] or 0),
            }

        by_net_part = [
            {
                "network": r["network_label"] or "unassigned",
                "part": r["part_label"] or "unassigned",
                "observations": int(r["total"]),
                "failures": int(r["fail"] or 0),
            }
            for r in conn.execute(
                """
                SELECT network_label, part_label, COUNT(*) AS total,
                       SUM(CASE WHEN is_success = 0 THEN 1 ELSE 0 END) AS fail
                FROM legacy_measurements
                GROUP BY network_label, part_label
                ORDER BY network_label ASC, part_label ASC
                """
            ).fetchall()
        ]

        # Independent recalculations
        per_file_cadence, gaps_section = _compute_file_cadence_and_gaps(conn, csv_files)
        sim_ext_section, day_night_sim = _compute_simultaneous_external(conn, csv_files, per_file_cadence)
        dns_section = _compute_dns_summary(conn)
        ms_cert_section = _compute_microsoft_cert_summary(conn)
        day_night_section = _compute_daytime_vs_night(conn, day_night_sim)

        # Logs summary
        log_totals = conn.execute(
            """
            SELECT
                SUM(CASE WHEN log_kind = 'event' THEN 1 ELSE 0 END) AS events_cnt,
                SUM(CASE WHEN log_kind = 'incident' THEN 1 ELSE 0 END) AS incidents_cnt,
                SUM(mentions_microsoft_cert) AS ms_cert,
                SUM(mentions_dns) AS dns_m,
                SUM(mentions_external_outage) AS ext_m
            FROM legacy_log_entries
            """
        ).fetchone()
        recent_incidents = conn.execute(
            """
            SELECT f.logical_key, e.line_start, e.timestamp_sarajevo, e.severity, e.redacted_text
            FROM legacy_log_entries e
            JOIN legacy_files f ON f.id = e.file_id
            WHERE e.log_kind = 'incident'
            ORDER BY e.timestamp_utc_ms DESC, e.id DESC
            LIMIT ?
            """,
            (MAX_LOG_PREVIEW_ITEMS,),
        ).fetchall()

        # Uncertainties
        unc_rows = conn.execute(
            """
            SELECT u.category, u.column_name, u.message, u.count, f.logical_key
            FROM legacy_uncertainties u
            LEFT JOIN legacy_files f ON f.id = u.file_id
            ORDER BY u.id ASC
            """
        ).fetchall()
        uncertainties = [
            {
                "category": r["category"],
                "file": r["logical_key"],
                "column": r["column_name"],
                "count": int(r["count"]),
                "message": r["message"],
            }
            for r in unc_rows
        ]

        limitations = [
            "All measurements in this database are historical wireless (Wi-Fi) recordings labeled 'LEGACY — WIRELESS MEASUREMENTS' and are strictly separated from live VERA NOC evidence.",
            "Wireless recordings cannot isolate ISP/WAN faults from local Wi-Fi radio interference without separate wired verification.",
            "Discrete polling produces duration bounds [min, max] for episodes; episodes touching a recording boundary or monitoring gap have unbounded maximum durations.",
            "Unobserved monitoring gaps and empty/missing cells are never counted as outages.",
            "Ambiguous columns, unrecognized status values, unclassified DNS resolvers, and ambiguous slash/dash date orders are preserved raw and excluded from definitive failure counts rather than guessed.",
        ]

        return {
            "label": LEGACY_LABEL,
            "label_bs": LEGACY_LABEL_BS,
            "is_legacy": True,
            "separate_from_live": True,
            "measurement_medium": "wireless_legacy",
            "timezone": SARAJEVO_TZ_NAME,
            "exists": True,
            "status": "ok",
            "database": {
                "path": str(dst),
                "schema_version": meta.get("schema_version", SCHEMA_VERSION),
                "updated_utc_ms": int(meta["updated_utc_ms"]) if "updated_utc_ms" in meta else None,
            },
            "inventory": {
                "files_imported": len(all_files),
                "csv_files_imported": len(csv_files),
                "event_files_imported": len(event_files),
                "incident_files_imported": len(incident_files),
                "files_skipped_sensitive": skip_map.get("sensitive_file_excluded", 0),
                "files_skipped_unsupported": skip_map.get("unsupported_file_type", 0),
                "networks": networks,
                "parts": parts,
                "files": [
                    {
                        "logical_key": f["logical_key"],
                        "filename": f["filename"],
                        "role": f["file_role"],
                        "network": f["network_label"],
                        "part": f["part_label"],
                        "layout": f["layout_detected"],
                        "encoding": f["encoding_used"],
                        "delimiter": f["delimiter"],
                        "date_order": f["date_order_detected"],
                        "valid_rows": int(f["valid_rows"]),
                        "malformed_rows": int(f["malformed_rows"]),
                        "repeated_headers": int(f["repeated_headers"]),
                        "first_sarajevo": _ms_to_sarajevo_iso(f["first_ts_utc_ms"]),
                        "last_sarajevo": _ms_to_sarajevo_iso(f["last_ts_utc_ms"]),
                    }
                    for f in all_files
                ],
            },
            "time_range": {
                "first_utc_ms": min_ts,
                "last_utc_ms": max_ts,
                "first_sarajevo": _ms_to_sarajevo_iso(min_ts),
                "last_sarajevo": _ms_to_sarajevo_iso(max_ts),
                "observed_span_seconds": span_s,
                "assumed_sarajevo_rows": int(tr_row["assumed_tz"] or 0),
                "explicit_timezone_rows": int(tr_row["explicit_tz"] or 0),
                "ambiguous_timestamp_rows": int(tr_row["ambig_ts"] or 0),
            },
            "measurements": {
                "csv_rows_valid": csv_valid_rows,
                "csv_rows_malformed": csv_malformed_rows,
                "probe_observations_total": int(meas_totals["total"] or 0),
                "probe_observations_definitive": int(meas_totals["def_cnt"] or 0),
                "probe_observations_success": int(meas_totals["succ_cnt"] or 0),
                "probe_observations_failure": int(meas_totals["fail_cnt"] or 0),
                "probe_observations_unknown_or_ambiguous": int(meas_totals["unk_cnt"] or 0),
                "by_scope": by_scope,
                "by_probe_kind": by_kind,
                "by_network_part": by_net_part,
            },
            "simultaneous_external_failures": sim_ext_section,
            "dns": dns_section,
            "microsoft_certificate_validation": ms_cert_section,
            "daytime_vs_night": day_night_section,
            "gaps": gaps_section,
            "logs": {
                "events_count": int(log_totals["events_cnt"] or 0),
                "incidents_count": int(log_totals["incidents_cnt"] or 0),
                "mentions_microsoft_cert": int(log_totals["ms_cert"] or 0),
                "mentions_dns": int(log_totals["dns_m"] or 0),
                "mentions_external_outage": int(log_totals["ext_m"] or 0),
                "recent_incidents": [
                    {
                        "logical_key": r["logical_key"],
                        "line_start": int(r["line_start"]),
                        "timestamp_sarajevo": r["timestamp_sarajevo"],
                        "severity": r["severity"],
                        "text": r["redacted_text"][:240],
                    }
                    for r in recent_incidents
                ],
            },
            "uncertainties": uncertainties,
            "limitations": limitations,
        }
    finally:
        conn.close()
