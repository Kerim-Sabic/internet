"""Destination, resolver and host-name policy (pure functions)."""
from __future__ import annotations

import dataclasses
import ipaddress

import pytest

from app.probes import _policy as p
from tests.test_probes_fakes import ETH, WIFI


@pytest.mark.parametrize("text", [
    "1.1.1.1", "9.9.9.9", "8.8.4.4", "2606:4700:4700::1111", "2620:fe::fe",
    "64:ff9b::808:808",            # NAT64 of a public address
])
def test_public(text):
    assert p.public_reason(ipaddress.ip_address(text)) is None


@pytest.mark.parametrize("text,reason", [
    ("0.0.0.0", "unspecified"), ("127.0.0.1", "loopback"), ("127.8.8.8", "loopback"),
    ("10.0.0.1", "non_public"), ("172.16.5.4", "non_public"), ("172.31.255.255", "non_public"),
    ("192.168.0.1", "non_public"), ("100.64.0.1", "non_public"), ("100.127.255.254", "non_public"),
    ("169.254.169.254", "link_local"), ("192.0.0.8", "non_public"), ("192.0.2.1", "non_public"),
    ("198.18.0.1", "non_public"), ("198.51.100.7", "non_public"), ("203.0.113.1", "non_public"),
    ("224.0.0.251", "multicast"), ("239.255.255.250", "multicast"), ("240.0.0.1", "non_public"),
    ("255.255.255.255", "broadcast"), ("192.88.99.1", "non_public"),
    ("::", "unspecified"), ("::1", "loopback"), ("fe80::1", "link_local"),
    ("fc00::1", "non_public"), ("fd12:3456::1", "non_public"), ("ff02::fb", "multicast"),
    ("::ffff:8.8.8.8", "ipv4_mapped"), ("::ffff:10.0.0.1", "ipv4_mapped"),
    ("2001:db8::1", "non_public"), ("64:ff9b::a00:1", "embedded_non_public"),
    ("64:ff9b::7f00:1", "embedded_non_public"), ("64:ff9b:1::1", "non_public"),
    ("2002:c0a8:101::1", "embedded_non_public"), ("2002:808:808::1", "transition_address"),
    ("2001::1", "transition_address"), ("100::1", "non_public"), ("fec0::1", "non_public"),
    ("3fff::1", "non_public"),
])
def test_not_public(text, reason):
    assert p.public_reason(ipaddress.ip_address(text)) == reason


def test_internet_reason_blocks_own_lan_and_gateway():
    lan = dataclasses.replace(ETH, address="81.0.0.20", prefix=24, gateway="81.0.0.1")
    assert p.internet_reason(ipaddress.ip_address("81.0.0.99"), lan) == "on_link"
    assert p.internet_reason(ipaddress.ip_address("81.0.0.1"), lan) == "adapter_neighbour"
    assert p.internet_reason(ipaddress.ip_address("81.0.1.1"), lan) is None
    six = dataclasses.replace(ETH, details={"ipv6": ["2a0a:aaaa:10::20/64"]})
    assert p.internet_reason(ipaddress.ip_address("2a0a:aaaa:10::99"), six) == "on_link"
    assert p.internet_reason(ipaddress.ip_address("2a0a:aaaa:11::1"), six) is None


def test_resolver_reason():
    ip = ipaddress.ip_address
    assert p.resolver_reason(ip("192.168.10.1"), ETH) is None           # configured
    assert p.resolver_reason(ip("1.1.1.1"), ETH) is None                # public
    assert p.resolver_reason(ip("10.20.30.1"), ETH) == "resolver_not_configured_on_adapter"
    assert p.resolver_reason(ip("10.20.30.1"), WIFI) is None
    assert p.resolver_reason(ip("fd00:20::1"), WIFI) is None
    assert p.resolver_reason(ip("127.0.0.1"), dataclasses.replace(ETH, dns=("127.0.0.1",))) \
        == "unsafe_resolver"                                          # even if configured
    assert p.resolver_reason(ip("::ffff:1.1.1.1"), ETH) == "unsafe_resolver"
    assert p.resolver_reason(ip("255.255.255.255"), ETH) == "unsafe_resolver"


@pytest.mark.parametrize("host,reason", [
    ("check.vera-noc.net", None), ("www.msftconnecttest.com", None), ("a-b.c.io", None),
    ("", "invalid_host"), ("localhost", "single_label_host"), ("intranet", "single_label_host"),
    ("printer.local", "local_host_name"), ("nas.home.arpa", "local_host_name"),
    ("x.localhost", "local_host_name"), ("svc.internal", "local_host_name"),
    ("box.lan", "local_host_name"), ("1.1.1.1", "ip_literal_host"),
    ("2606:4700:4700::1111", "ip_literal_host"), ("-bad.net", "invalid_host"),
    ("bad_.net", "invalid_host"), ("a" * 64 + ".net", "invalid_host"),
    ("x" * 250 + ".net", "invalid_host"), ("ex ample.net", "invalid_host"),
])
def test_hostname_reason(host, reason):
    assert p.hostname_reason(host) == reason


def test_parse_and_compare():
    assert str(p.parse_ip("[fe80::1%11]")) == "fe80::1"
    assert p.parse_ip("1.1.1.1:53") is None and p.parse_ip(None) is None
    assert p.parse_ip("x" * 100) is None
    assert p.same_ip("2606:4700:4700:0::1111", "2606:4700:4700::1111")
    assert p.same_ip("fe80::1%11", "fe80::1")
    assert not p.same_ip("1.1.1.1", "1.0.0.1") and not p.same_ip("", "")
