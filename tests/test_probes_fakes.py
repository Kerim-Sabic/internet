"""Offline fakes shared by the probe tests (no test functions here).

FakeBackend replaces app.probes._core.backend: a scripted route table, a
manual clock and FakeSocket objects that emulate the Windows socket-option
semantics observed on Windows 11 (IP_UNICAST_IF is set in network byte order
and read back in host byte order; IPV6_UNICAST_IF is host order both ways).
No packet ever leaves the process.
"""
from __future__ import annotations

import socket
import struct
from collections import deque

from app.model import Adapter

ETH = Adapter(path="Ethernet", index=11, guid="{00000000-0000-4000-8000-000000000011}",
              name="Ethernet", up=True, address="192.168.10.20", prefix=24,
              gateway="192.168.10.1", dns=("192.168.10.1",), state="PARTIALLY_VERIFIED",
              details={"ipv6": ["2a0a:aaaa:10::20/64", "fe80::11%11"], "gateway6": "fe80::1"})
WIFI = Adapter(path="Wi-Fi", index=17, guid="{00000000-0000-4000-8000-000000000017}",
               name="Wi-Fi", up=True, address="10.20.30.40", prefix=24,
               gateway="10.20.30.1", dns=("10.20.30.1", "fd00:20::1"),
               state="PARTIALLY_VERIFIED",
               details={"ipv6": ["2a0a:bbbb:17::40/64", "fd00:20::40/64", "fe80::17"],
                        "gateway6": "fe80::1"})

# Real, public, non-documentation addresses are needed because probes refuse
# documentation ranges. Nothing is ever sent to them: all sockets are fake.
PUBLIC4 = "1.1.1.1"
PUBLIC4_B = "9.9.9.9"
PUBLIC6 = "2606:4700:4700::1111"


class Timeout(socket.timeout):
    pass


def oserror(winerror: int) -> OSError:
    exc = OSError(winerror, "fake")
    exc.winerror = winerror
    return exc


class FakeSocket:
    def __init__(self, net: "FakeBackend", family: int, kind: int):
        self.net = net
        self.family = family
        self.type = kind
        self.opts: dict = {}
        self.bound = None
        self.peer = None
        self.timeouts: list = []
        self.sent: list[bytes] = []
        self.inbox: deque = deque()
        self.closed = False
        self.effective = None

    # options -------------------------------------------------------------
    def setsockopt(self, level, option, value):
        hook = self.net.setsockopt_hook
        if hook:
            hook(self, level, option, value)
        self.opts[(level, option)] = value

    def getsockopt(self, level, option, size=None):
        if self.net.getsockopt_hook:
            return self.net.getsockopt_hook(self, level, option, size)
        value = self.opts.get((level, option), struct.pack("=I", 0))
        if (level, option) == (0, 31) and isinstance(value, bytes):
            return struct.pack("=I", struct.unpack("!I", value)[0])
        if isinstance(value, int):
            return value
        return value

    # addressing ----------------------------------------------------------
    def bind(self, address):
        if self.net.bind_error is not None:
            raise self.net.bind_error
        self.bound = address

    def connect(self, address):
        self.peer = address
        self.net.connects.append((self, address))
        handler = self.net.on_connect
        if handler:
            handler(self, address)

    def getsockname(self):
        if self.net.sockname_error is not None:
            raise self.net.sockname_error
        if self.net.effective_source is not None:
            host = self.net.effective_source
        elif self.bound:
            host = self.bound[0]
        else:
            host = "0.0.0.0" if self.family == socket.AF_INET else "::"
        return (host, 50000) if self.family == socket.AF_INET else (host, 50000, 0, 0)

    def settimeout(self, value):
        self.timeouts.append(value)

    # data ----------------------------------------------------------------
    def send(self, data):
        self.sendall(data)
        return len(data)

    def sendall(self, data):
        self.sent.append(bytes(data))
        handler = self.net.on_send
        if handler:
            handler(self, bytes(data))

    def recv(self, size):
        while self.inbox:
            item = self.inbox.popleft()
            if isinstance(item, float):        # advance the clock, then continue
                self.net.now += item
                continue
            if isinstance(item, BaseException):
                raise item
            if len(item) > size:
                self.inbox.appendleft(item[size:])
                item = item[:size]
            return item
        if self.type == socket.SOCK_STREAM and self.net.eof_when_empty:
            return b""
        self.net.now += self.timeouts[-1] if self.timeouts and self.timeouts[-1] else 0
        raise Timeout("timed out")

    def recvfrom(self, size):
        return self.recv(size), self.peer

    def close(self):
        self.closed = True


class FakeBackend:
    def __init__(self):
        self.now = 1000.0
        self.sockets: list[FakeSocket] = []
        self.connects: list = []
        self.route_calls: list = []
        self.route_fn = self.default_route
        self.setsockopt_hook = None
        self.getsockopt_hook = None
        self.bind_error = None
        self.sockname_error = None
        self.effective_source = None
        self.on_connect = None
        self.on_send = None
        self.eof_when_empty = True
        self.is_supported = True
        self.ctx = None

    @staticmethod
    def default_route(adapter, destination, source):
        hop = adapter.gateway if ":" not in destination else "fe80::1"
        return {"ok": True, "index": adapter.index, "source": source, "next_hop": hop,
                "reason": ""}

    # Backend interface ---------------------------------------------------
    def supported(self):
        return self.is_supported

    def route(self, adapter, destination, source):
        self.route_calls.append((adapter.index, destination, source))
        return self.route_fn(adapter, destination, source)

    def socket(self, family, kind):
        sock = FakeSocket(self, family, kind)
        self.sockets.append(sock)
        return sock

    def clock(self):
        return self.now

    def ssl_context(self):
        return self.ctx


def install(monkeypatch) -> FakeBackend:
    from app.probes import _core
    fake = FakeBackend()
    monkeypatch.setattr(_core, "backend", fake)
    return fake
