"""Operator-collected evidence for the site's TL-SG105E switch and Huawei HG8247U router.

There is no automatic integration with either device: neither credentials,
network polling, SNMP nor any vendor API is used (see hardware.CAPABILITIES
and documentation/HARDWARE_CAPABILITIES.md).  Records are produced from
readings a person pasted, typed or imported, and saved through the UI action
contract as kinds 'switch' and 'router'.
"""
from __future__ import annotations

from . import evidence, guide, hardware, router, switch
from .hardware import CAPABILITIES, PORT_PLAN, SOURCES

__all__ = ["evidence", "guide", "hardware", "router", "switch", "CAPABILITIES", "PORT_PLAN", "SOURCES"]
