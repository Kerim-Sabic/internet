"""Shared vocabulary for analysis: statuses, sample classes and evidence gates.

Pure functions only. No database, Qt, socket or clock access.
"""
from __future__ import annotations

from typing import Any

from ..model import UNKNOWN

# Board status vocabulary. Multi-word statuses use a space, as app.monitor writes them.
HEALTHY = "HEALTHY"
OBSERVING = "OBSERVING"
DEGRADED = "DEGRADED"
CONFIRMED = "CONFIRMED FAILURE"
RECOVERING = "RECOVERING"
RECOVERED = "RECOVERED"
INSUFFICIENT = "INSUFFICIENT EVIDENCE"
STATUSES = (HEALTHY, OBSERVING, DEGRADED, CONFIRMED, RECOVERING, RECOVERED, INSUFFICIENT)

# Categorical confidence. Never a percentage.
# Exact user-requested categories, strongest first.
CONF_CONFIRMED, CONF_STRONG, CONF_PLAUSIBLE, CONF_WEAK, CONF_UNKNOWN = (
    "CONFIRMED", "STRONGLY SUPPORTED", "PLAUSIBLE", "WEAK EVIDENCE", "UNKNOWN")
CONFIDENCES = (CONF_CONFIRMED, CONF_STRONG, CONF_PLAUSIBLE, CONF_WEAK, CONF_UNKNOWN)

ACTIVE_SITE = frozenset(("VERIFIED", "PARTIALLY_VERIFIED", "UNVERIFIED"))
FAILURES = frozenset(("TIMEOUT", "CONNECTION_REFUSED", "NETWORK_UNREACHABLE", "HOST_UNREACHABLE",
                      "DNS_FAILURE", "TLS_FAILURE", "UNEXPECTED_RESPONSE"))
PROBE_KINDS = frozenset(("gateway", "tcp", "tcp6", "dns", "https", "device", "system_dns",
                         "internet", "service"))
# ICMP and on-link device checks are downgraded to PARTIALLY_VERIFIED by app.monitor.
LOCAL_KINDS = frozenset(("gateway", "device"))

OK, LATE, FAIL, UNK = "ok", "late", "fail", "unknown"
MAX_TEXT = 220
MAX_LIST = 12


def ts(s: dict) -> int:
    """Observation time: when the check started (the network was in that state from here)."""
    v = s.get("started_ms") or s.get("requested_ms") or s.get("finished_ms") or 0
    return int(v)


def details(s: dict) -> dict:
    d = s.get("details")
    return d if isinstance(d, dict) else {}


def on_site(s: dict) -> bool | None:
    """False when the row was taken on a different or unqualified network.

    None when the row carries no site information (treated as on-site for success but
    never as the only proof of restaurant downtime; see classify()).
    """
    d = details(s)
    st = d.get("site_state")
    if st is None:
        return None
    return st in ACTIVE_SITE


def verified(s: dict) -> bool:
    v = s.get("verification", "")
    if s.get("kind") in LOCAL_KINDS:
        return v in ("VERIFIED", "PARTIALLY_VERIFIED")
    if s.get("kind") == "system_dns" or s.get("path") == "System":
        return v in ("VERIFIED", "PARTIALLY_VERIFIED", "UNVERIFIED") and s.get("outcome") != "TARGET_UNVERIFIED"
    return v == "VERIFIED"


def classify(s: dict) -> str:
    """ok | late | fail | unknown. Only a qualified, baselined, verified failure is 'fail'.

    Absence, unverified targets, off-site rows and monitor errors are 'unknown'.
    """
    out = s.get("outcome", "")
    if out in UNKNOWN or out == "MONITORING_GAP":
        return UNK
    site = on_site(s)
    if site is False:
        return UNK
    if out == "SUCCESS":
        return OK if verified(s) or s.get("kind") in LOCAL_KINDS else UNK
    if out == "LATE_RESPONSE":
        return LATE if verified(s) else UNK
    if out in FAILURES:
        if not verified(s):
            return UNK
        return FAIL
    return UNK


def weak_failure(s: dict) -> bool:
    """A failure outcome that lacks the gates (no baseline, unverified, off-site)."""
    out = s.get("outcome", "")
    return out in FAILURES and (classify(s) != FAIL or not s.get("baseline"))


def clip(text: Any) -> str:
    t = str(text)
    return t if len(t) <= MAX_TEXT else t[:MAX_TEXT - 1] + "…"


def add_unique(items: list, text: str, limit: int = MAX_LIST) -> None:
    text = clip(text)
    if text in items:
        return
    items.append(text)
    if len(items) > limit:
        del items[0:len(items) - limit]


def fmt_s(ms: float | None) -> str:
    if ms is None:
        return "unknown"
    if ms < 1000:
        return f"{ms:.0f} ms"
    s = ms / 1000
    if s < 120:
        return f"{s:.0f} s"
    if s < 7200:
        return f"{s / 60:.0f} min"
    return f"{s / 3600:.1f} h"
