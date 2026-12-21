"""Interface-bound network probes for VERA NOC (Windows).

Public API (all timeouts are float seconds, all return app.model.Result and
never raise):

    tcp(adapter, destination, port=443, timeout=1.4)
    dns(adapter, server, domain, qtype="A", timeout=1.8)
    https(adapter, server, url, expected=204, body=None, timeout=5.0)
    system_dns(domain, timeout=2.0)

Adapter-bound probes pin every socket to adapter.index with IP_UNICAST_IF /
IPV6_UNICAST_IF, bind the adapter's own source address, check the route
constrained to that index and source (app.native.route) before and after,
and confirm the effective source. A result is VERIFIED only when all of that
evidence holds; otherwise it fails closed (see documentation/PROBES.md).
"""
from __future__ import annotations

from ._dns import dns
from ._https import https
from ._sysdns import system_dns
from ._tcp import tcp

__all__ = ["tcp", "dns", "https", "system_dns"]
