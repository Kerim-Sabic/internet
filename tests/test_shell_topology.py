"""Topology evaluation and canvas tests: planned vs verified must never be overstated."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtCore import QEvent, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent, QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.ui import theme  # noqa: E402
from app.ui.topology import (EDGE, EDGE_IDS, EDGES, NODE, NODES, TopologyCanvas, TopologyPage,  # noqa: E402
                             _role, evaluate, layout_pill)

NOW = 1_766_318_400_000


@pytest.fixture(scope="module")
def app():
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


def path(verification="VERIFIED", gateway_ms=1.0, internet_ms=20.0, age_s=1.0, **extra) -> dict:
    return {"verification": verification, "gateway_ms": gateway_ms, "internet_ms": internet_ms, "age_s": age_s,
            **extra}


def make(onsite, eth=None, wifi=None, latest=(), devices=None, **settings) -> dict:
    """A view. onsite=None omits the key entirely (older/partial views)."""
    v = {"now_ms": NOW, "settings": {"site_confirmed": True, "external": True, **settings},
         "paths": {k: p for k, p in (("Ethernet", eth), ("Wi-Fi", wifi)) if p is not None},
         "summary": {}, "latest": list(latest)}
    if onsite is not None:
        v["onsite"] = onsite
    if devices is not None:
        v["devices"] = devices
    return v


def device(role, outcome="SUCCESS", verification="VERIFIED", target="d"):
    return {"kind": "device", "path": "Ethernet", "target": target, "outcome": outcome,
            "verification": verification, "baseline": True, "latency_ms": 2.0, "finished_ms": NOW - 1000,
            "details": {"role": role} if role else {}}


def states(ev):
    return {k: v["state"] for k, v in ev["edges"].items()}


# ---------------------------------------------------------------- model

def test_required_layout_present():
    assert NODE["ont"].title == "Huawei HG8247U"
    assert NODE["tl_switch"].title == "TL-SG105E"
    assert EDGE["lan2"].label == "LAN2 · 25 m CAT6" and EDGE["lan2"].a == "ont" and EDGE["lan2"].b == "tl_switch"
    assert EDGE["lan1"].b == "lan_switch"
    assert {EDGE["sw_pos"].b, EDGE["sw_dock"].b} == {"pos", "dock"}
    assert {EDGE["sw_ap"].b, EDGE["sw_printers"].b} == {"ap", "printers"}
    assert EDGE["air"].wireless and EDGE["air"].b == "laptop"
    assert EDGE["usb"].a == "dock" and EDGE["usb"].b == "laptop"


def test_edge_ids_are_the_documented_contract():
    assert EDGE_IDS == ("wan", "lan1", "lan2", "sw_ap", "sw_printers", "sw_pos", "sw_dock", "air", "usb")


def test_short_labels_are_exact():
    assert {n.id: n.short for n in NODES} == {
        "internet": "Internet", "ont": "Huawei", "lan_switch": "Switch", "tl_switch": "TL-SG105E", "ap": "APs",
        "printers": "Printers", "pos": "POS", "dock": "Dock", "laptop": "Laptop"}


@pytest.mark.parametrize("role,expected", [
    ("POS", "pos"), ("Kitchen printer", "printer"), ("Bar printer", "printer"), ("Receipt printer", "printer"),
    ("Printer", "printer"), ("AP", "ap"), ("Server", "server"), ("Workstation", "workstation"), (None, "")])
def test_role_matching_uses_settings_roles(role, expected):
    assert _role(role) == expected


# ---------------------------------------------------------------- on-site rule

@pytest.mark.parametrize("onsite", [False, None, "yes", 1, 0])
def test_only_onsite_true_can_verify(onsite):
    ev = evaluate(make(onsite, path(), path(), latest=[device("POS"), device("Printer")]))
    assert set(states(ev).values()) == {"planned"}
    for nid in ("ont", "pos", "printers", "tl_switch", "lan_switch", "dock", "ap"):
        assert ev["nodes"][nid]["tone"] == "idle"
    assert ev["site"] != "on"


@pytest.mark.parametrize("external", [True, False])
@pytest.mark.parametrize("site_confirmed", [True, False])
def test_external_and_site_confirmed_never_imply_onsite(external, site_confirmed):
    for onsite in (False, None):
        v = make(onsite, path(), path(), external=external, site_confirmed=site_confirmed)
        ev = evaluate(v)
        assert set(states(ev).values()) == {"planned"}, (external, site_confirmed, onsite)
        assert ev["site"] in ("off", "unknown")


def test_outside_site_wording_and_wrong_network():
    v = make(False, eth=path("WRONG_NETWORK", gateway_ms=1.4, internet_ms=None, state="WRONG_NETWORK"),
             wifi={"verification": "DISCONNECTED", "absent": True})
    v["summary"] = {"condition": "Outside site", "internet": "Not tested", "pos": "Unconfirmed",
                    "printers": "Unconfirmed"}
    ev = evaluate(v)
    assert ev["site"] == "off" and ev["site_note"].startswith("Outside site")
    assert set(states(ev).values()) == {"planned"}
    assert ev["nodes"]["laptop"]["tone"] == "warn" and "different network" in ev["nodes"]["laptop"]["status"]
    assert ev["nodes"]["internet"]["tone"] == "idle"
    assert ev["nodes"]["pos"]["status"] == "Not measured here"
    unconfirmed = evaluate(make(False, site_confirmed=False))
    assert unconfirmed["site"] == "unknown" and "not confirmed" in unconfirmed["site_note"].lower()


def test_empty_view_is_all_planned():
    ev = evaluate({})
    assert set(states(ev).values()) == {"planned"}
    assert ev["site"] == "unknown"
    assert all(n["tone"] == "idle" for n in ev["nodes"].values())


def test_onsite_verified_paths_light_their_own_edges_only():
    ev = evaluate(make(True, eth=path()))
    st = states(ev)
    for e in ("lan2", "sw_dock", "usb", "wan"):
        assert st[e] == "verified"
    for e in ("lan1", "sw_ap", "air", "sw_pos", "sw_printers"):
        assert st[e] == "planned"
    assert ev["nodes"]["laptop"]["status"] == "Verified on Ethernet"
    assert ev["nodes"]["tl_switch"]["short"] == "In path"
    both = evaluate(make(True, eth=path(), wifi=path()))
    assert both["nodes"]["laptop"]["short"] == "Both verified"
    assert both["nodes"]["ap"]["short"] == "In path"


@pytest.mark.parametrize("p", [path("PARTIALLY_VERIFIED"), path("UNVERIFIED"), path("WRONG_NETWORK"),
                               path(age_s=300), {}])
def test_unverified_or_stale_paths_stay_planned(p):
    ev = evaluate(make(True, eth=p, wifi=p))
    assert set(states(ev).values()) == {"planned"}


def test_missing_gateway_value_alone_is_not_a_failure():
    ev = evaluate(make(True, wifi=path(gateway_ms=None, internet_ms=None)))
    assert set(states(ev).values()) == {"planned"}


def test_gateway_failure_needs_explicit_verified_evidence():
    fail = {"kind": "gateway", "path": "Wi-Fi", "target": "gw", "outcome": "TIMEOUT", "verification": "VERIFIED",
            "baseline": True, "finished_ms": NOW - 500, "details": {}}
    ev = evaluate(make(True, wifi=path(gateway_ms=None, internet_ms=None), latest=[fail]))
    st = states(ev)
    assert st["lan1"] == st["sw_ap"] == st["air"] == "failing"
    assert st["wan"] == "planned"
    assert "not localised" in ev["edges"]["air"]["reason"]
    no_baseline = evaluate(make(True, wifi=path(gateway_ms=None), latest=[{**fail, "baseline": False}]))
    assert states(no_baseline)["air"] == "planned"


# ---------------------------------------------------------------- devices

def test_verified_device_probe_verifies_its_link():
    ev = evaluate(make(True, latest=[device("POS"), device("Kitchen printer", "TIMEOUT")]))
    st = states(ev)
    assert st["sw_pos"] == "verified"
    assert st["sw_printers"] == "failing"
    assert ev["nodes"]["pos"]["status"] == "Replied" and ev["nodes"]["pos"]["tone"] == "ok"
    assert ev["nodes"]["printers"]["status"] == "No reply" and ev["nodes"]["printers"]["tone"] == "bad"


def test_partially_verified_reply_is_real_but_link_stays_dashed():
    ev = evaluate(make(True, latest=[device("POS", verification="PARTIALLY_VERIFIED")]))
    assert states(ev)["sw_pos"] == "planned"
    assert ev["nodes"]["pos"]["status"] == "Replied" and ev["nodes"]["pos"]["tone"] == "ok"
    assert "partially verified" in ev["edges"]["sw_pos"]["reason"]
    assert ("Source binding", "Partially verified") in ev["nodes"]["pos"]["facts"]


def test_unknown_outcomes_never_count_as_failure():
    ev = evaluate(make(True, latest=[device("POS", outcome="MONITORING_GAP")]))
    assert states(ev)["sw_pos"] == "planned"
    assert ev["nodes"]["pos"]["tone"] == "idle"


def test_role_resolved_from_configured_device_id_and_lead_status():
    by_id = make(True, latest=[device(None, target="till")], devices=[
        {"id": "till", "name": "Till 1", "role": "POS", "status": "Reachable"}])
    ev = evaluate(by_id)
    assert states(ev)["sw_pos"] == "verified"
    assert [d["name"] for d in ev["nodes"]["pos"]["devices"]] == ["Till 1"]
    lead_only = evaluate(make(True, devices=[{"id": "p", "name": "Bar", "role": "Bar printer",
                                              "status": "No reply"}]))
    assert lead_only["nodes"]["printers"]["status"] == "No reply"
    assert states(lead_only)["sw_printers"] == "planned"  # a status string alone never changes a link


def test_configured_devices_fall_back_to_settings():
    v = make(True, devices=None)
    v["settings"]["devices"] = [{"id": "a", "name": "Till 1", "role": "POS", "address": "192.0.2.9"},
                                {"id": "b", "name": "Kitchen", "role": "Kitchen printer"}]
    ev = evaluate(v)
    assert [d["name"] for d in ev["nodes"]["pos"]["devices"]] == ["Till 1"]
    assert [d["name"] for d in ev["nodes"]["printers"]["devices"]] == ["Kitchen"]


# ---------------------------------------------------------------- confirmed cabling

def test_layout_confirmation_uses_confirmed_links_only():
    assert evaluate(make(True))["confirmed"] is False
    part = evaluate(make(True, confirmed_links=["lan2", "bogus", 7]))
    assert part["confirmed_links"] == {"lan2"} and part["confirmed"] is False
    assert layout_pill(part) == ("1/9 links confirmed", "idle")
    full = evaluate(make(False, confirmed_links=list(EDGE_IDS)))
    assert full["confirmed"] is True and layout_pill(full) == ("Cabling confirmed", "ok")
    assert set(states(full).values()) == {"planned"}  # confirmed cabling is not verified traffic
    assert evaluate(make(True, site_confirmed=True, topology_confirmed=True))["confirmed"] is False


def test_garbage_input_is_tolerated():
    v = {"onsite": True, "settings": {"devices": ["x", None], "confirmed_links": "lan2"},
         "paths": {"Ethernet": {"age_s": "n/a"}, "Wi-Fi": None}, "devices": [None, {"role": 3}],
         "latest": [None, 3, {"kind": "device"}, {"kind": "device", "details": {"role": None}},
                    {"kind": "gateway", "path": "Ethernet"}], "summary": []}
    evaluate(v)
    evaluate({"settings": [], "paths": "x", "latest": {}})


# ---------------------------------------------------------------- canvas

@pytest.mark.parametrize("compact,size", [
    (False, (440, 440)), (False, (640, 480)), (False, (1000, 620)), (False, (1600, 900)), (False, (2600, 1500)),
    (True, (420, 440)), (True, (480, 440)), (True, (560, 300)), (True, (640, 300)), (True, (980, 340)),
    (True, (1900, 520))])
def test_canvas_layout_hit_testing_and_no_overlap(app, compact, size):
    c = TopologyCanvas(compact=compact)
    c.resize(*size)
    c.set_view(make(True, path(), path()))
    c.grab()
    rects = {n.id: c.node_rect(n.id) for n in NODES}
    for nid, r in rects.items():
        assert c.item_at(r.center()) == nid
        assert r.left() >= 0 and r.top() >= 0 and r.right() <= size[0] and r.bottom() <= size[1], nid
        for other, r2 in rects.items():
            if other != nid:
                assert not r.intersects(r2), (nid, other)
    assert c.item_at(QPointF(1, size[1] / 2 + 3)) in (None, "internet")


def test_compact_canvas_flows_left_to_right_and_uses_short_labels(app):
    c = TopologyCanvas(compact=True)
    c.resize(640, 300)
    assert c.horizontal()
    order = [c.node_rect(n).center().x() for n in ("internet", "ont", "tl_switch", "pos", "laptop")]
    assert order == sorted(order)
    assert c.node_texts("ont")[0] == "Huawei"
    assert c.edge_label("lan2") == "LAN2" and c.edge_label("wan") == "WAN"
    assert c.heightForWidth(640) == 300 and c.heightForWidth(480) == 440
    c.resize(480, 440)
    assert not c.horizontal()
    tall = TopologyCanvas()
    tall.resize(900, 760)
    assert not tall.horizontal()
    assert tall.node_texts("ont")[0] == "Huawei HG8247U"
    assert tall.edge_label("lan2") == "LAN2 · 25 m CAT6"


def test_canvas_click_and_keyboard_selection(app):
    c = TopologyCanvas()
    c.resize(800, 520)
    got, opened = [], []
    c.selected.connect(got.append)
    c.activated.connect(opened.append)
    r = c.node_rect("pos")
    ev = QMouseEvent(QEvent.Type.MouseButtonPress, r.center(), r.center(), Qt.MouseButton.LeftButton,
                     Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    c.mousePressEvent(ev)
    assert c.selection() == "pos" and got[-1] == "pos"
    c.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier))
    assert c.selection() == "dock"
    c.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
    assert opened == ["dock"]
    c.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
    assert c.selection() is None and got[-1] == ""


@pytest.mark.parametrize("size", [(900, 560), (640, 620)])
def test_edges_are_hittable(app, size):
    c = TopologyCanvas()
    c.resize(*size)
    c.grab()
    for e in EDGES:
        pt = c._paths[e.id].pointAtPercent(0.5)
        assert c.item_at(pt) in (e.id, e.a, e.b)


def test_topology_page_inspector_and_navigation(app):
    calls = []
    page = TopologyPage(lambda n, p: calls.append((n, p)))
    page.resize(1200, 760)
    page.refresh(make(False, path(), path()))
    page.canvas.select("tl_switch")
    insp = page.inspector
    assert insp.item() == "tl_switch"
    assert insp._title.fullText() == "TL-SG105E"
    assert insp._pill.text() == "Not measured here"
    insp._open.click()
    assert calls[-1] == ("navigate", {"page": "switch"})
    page.canvas.select("lan2")
    assert insp._pill.text() == "Planned · not verified"
    page.refresh(make(True, eth=path()))
    assert insp._pill.text() == "Traffic verified"
    page.grab()
