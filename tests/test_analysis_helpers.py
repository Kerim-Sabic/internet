"""Deterministic offline simulator for analysis scenarios. No network, no clock, no sleep.

Addresses use documentation/private placeholder ranges only.
"""
from __future__ import annotations

from app.analysis import Engine
from app.model import Sample

T0 = 1_767_000_000_000
TCP = ("192.0.2.10", "198.51.100.10", "203.0.113.10")
IDX = {"Ethernet": 11, "Wi-Fi": 22}
SRC = {"Ethernet": "10.20.0.50", "Wi-Fi": "10.20.0.60"}
GW = "10.20.0.1"


def sample(t, path, kind, target, outcome, *, verification="VERIFIED", latency=5.0, interval=1000,
           baseline=True, generation=1, **details):
    d = {"site_state": "VERIFIED", "site": True, "index": IDX.get(path, 0),
         "source": SRC.get(path, ""), "guid": "guid-" + path}
    d.update(details)
    lat = latency if outcome in ("SUCCESS", "LATE_RESPONSE") else None
    return Sample(t, t, t + 30, 30.0, 0.0, path, kind, target, outcome, verification, lat, d,
                  interval, generation, baseline).to_dict()


class PathState:
    def __init__(self, path):
        self.path = path
        self.present = True
        self.link = True
        self.absent = False
        self.gateway = "SUCCESS"
        self.gateway_ms = 1.0
        self.tcp = {t: "SUCCESS" for t in TCP}
        self.tcp_ms = 12.0
        self.dns = {GW: "SUCCESS", "192.0.2.53": "SUCCESS"}
        self.https = {"Google": "SUCCESS"}
        self.devices = {}
        self.site_state = "VERIFIED"
        self.site = True
        self.speed = 1000
        self.address = SRC[path]
        self.vpn = False
        self.bssid = "aa:aa"
        self.rssi = -55
        self.counter_errors = 0
        self.index = IDX[path]
        self.source = SRC[path]
        self.verification = "VERIFIED"
        self.baseline = True
        self.generation = 1
        self.guid = "guid-" + path
        self.tcp_refused_quorum = False


class Sim:
    def __init__(self, paths=("Ethernet",), engine=None, wifi=False, **kw):
        self.engine = engine or Engine(**kw)
        self.t = T0
        self.p = {name: PathState(name) for name in ("Ethernet", "Wi-Fi")}
        for name in ("Ethernet", "Wi-Fi"):
            self.p[name].present = name in paths
        self.latest: dict[str, dict] = {}
        self.log: list[dict] = []
        self.extra: list[dict] = []
        self.dns_every = 5
        self.feed_lag = 500
        self.quorum = True          # emit the recorder's derived per-path quorum row
        self.epochs = True          # app.monitor writes epoch_ms and session on probe rows
        self.session = "session-a"

    # one second of observations, as the recorder produces them
    def rows(self, tick):
        t = self.t
        out = []
        for name, s in self.p.items():
            if not s.present:
                continue
            out.append(sample(t, name, "link", name, "SUCCESS" if s.link else "INTERFACE_UNAVAILABLE",
                              verification=s.site_state, baseline=s.link, latency=None,
                              up=s.link, absent=s.absent, guid=s.guid, index=s.index,
                              address=s.address, gateway=GW, speed_mbps=s.speed,
                              site_state=s.site_state, vpn_active=s.vpn, ssid="Site", site=s.site,
                              generation=s.generation))
            if not s.link:
                continue
            common = dict(site_state=s.site_state, site=s.site, index=s.index, source=s.source,
                          guid=s.guid, baseline=s.baseline, generation=s.generation)
            if self.epochs:
                common.update(epoch_ms=t, session=self.session)
            gv = "PARTIALLY_VERIFIED" if s.site_state == "VERIFIED" else s.site_state
            out.append(sample(t, name, "gateway", GW, s.gateway, verification=gv,
                              latency=s.gateway_ms, **common))
            down = 0
            for tg, oc in s.tcp.items():
                out.append(sample(t + 50, name, "tcp", tg, oc, verification=s.verification,
                                  latency=s.tcp_ms, **common))
                down += oc != "SUCCESS"
            if s.verification == "VERIFIED" and s.baseline and self.quorum:
                quorum = "SUCCESS" if down < len(s.tcp) else "NETWORK_UNREACHABLE"
                if s.tcp_refused_quorum and down == len(s.tcp):
                    quorum = "NETWORK_UNREACHABLE"
                out.append(sample(t + 60, name, "internet", "multi", quorum, latency=s.tcp_ms,
                                  **{k: v for k, v in common.items() if k != "site_state"}))
            if tick % self.dns_every == 0:
                for srv, oc in s.dns.items():
                    out.append(sample(t + 160, name, "dns", srv, oc, interval=5000, latency=20.0,
                                      roles=["gateway"] if srv == GW else ["cloudflare"], **common))
                for dev, (oc, role) in s.devices.items():
                    out.append(sample(t + 120, name, "device", dev, oc, verification="PARTIALLY_VERIFIED",
                                      interval=5000, latency=2.0, role=role, **common))
            if tick % 15 == 1:
                for svc, oc in s.https.items():
                    out.append(sample(t + 340, name, "https", svc, oc, interval=15000,
                                      latency=80.0, **common))
            if name == "Wi-Fi" and tick % 5 == 0:
                out.append(sample(t + 120, name, "wifi", "association", "SUCCESS", interval=5000,
                                  latency=None, bssid=s.bssid, ssid="Site", rssi_dbm=s.rssi))
            if tick % 10 == 0:
                out.append(sample(t + 50, name, "counters", name, "SUCCESS", interval=10000,
                                  latency=None, delta_state="ok", rx_errors_delta=s.counter_errors,
                                  tx_errors_delta=0, rx_packets_delta=1000, tx_packets_delta=900))
        out.extend(self.extra)
        self.extra = []
        return out

    def run(self, seconds, before=None, shuffle=False):
        for _ in range(seconds):
            tick = (self.t - T0) // 1000
            if before:
                before(self, tick)
            rows = self.rows(tick)
            if shuffle:
                rows = rows[::-1]
            self.feed(rows, self.t + self.feed_lag)
            self.t += 1000
        return self

    def feed(self, rows, now):
        for u in self.engine.feed(rows, now):
            self.latest[u["id"]] = u
            self.log.append(u)

    def idle(self, seconds, step=1000):
        """Advance time with no observations at all (monitor stall)."""
        for _ in range(seconds * 1000 // step):
            self.t += step
            self.feed([], self.t)

    # queries
    def incidents(self, merged=False, **match):
        return [i for i in self.latest.values()
                if (merged or not i.get("merged_into")) and all(i.get(k) == v for k, v in match.items())]

    def one(self, **match):
        found = self.incidents(**match)
        assert len(found) == 1, (match, [(i["type"], i["status"], i["title"]) for i in self.latest.values()])
        return found[0]

    def types(self):
        return sorted({i.get("type") for i in self.latest.values()})

    def at(self, second):
        return T0 + second * 1000
