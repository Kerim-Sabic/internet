"""English / Bosnian localisation of the shell, overview and topology."""
from __future__ import annotations

import ast
import os
import re
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QPushButton  # noqa: E402

from app.model import STATES  # noqa: E402
from app.ui import i18n, theme  # noqa: E402
from app.ui.i18n import BS, STATUS_BS, lang_of, state_text, status, tr  # noqa: E402
from app.ui.overview import SERIES, ManagerView, OverviewPage, PathPanel  # noqa: E402
from app.ui.shell import GROUPS, PAUSE_LABEL, PAUSED_TEXT, RESUME_LABEL, Shell  # noqa: E402
from app.ui.topology import EDGES, NODES, TopologyCanvas, TopologyPage, evaluate  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
NOW = 1_766_318_400_000
PLACEHOLDER = re.compile(r"\{(\w+)\}")


@pytest.fixture(scope="module")
def app():
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


def literal_keys(path: Path) -> set[str]:
    """Every string literal passed to tr(lang, "...") or to a local t("...") helper."""
    keys = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        arg = None
        if node.func.id == "tr" and len(node.args) >= 2:
            arg = node.args[1]
        elif node.func.id == "t" and node.args:
            arg = node.args[0]
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            keys.add(arg.value)
    return keys


def outside(lang: str, mode: str = "engineer") -> dict:
    return {"now_ms": NOW, "start_ms": NOW - 900_000, "end_ms": NOW, "recording": True, "paused": False,
            "session_ms": 65_000, "db_ok": True, "mode": mode, "seconds": 900, "onsite": False,
            "settings": {"site": "Vera Italia", "site_confirmed": True, "language": lang, "devices": []},
            "paths": {"Ethernet": {"verification": "WRONG_NETWORK", "state": "WRONG_NETWORK", "name": "Ethernet",
                                   "gateway_ms": 1.2, "loss": 0.0, "coverage": 0.0, "https": "Not tested",
                                   "age_s": 0.8, "unknown_ms": 900_000, "details": {}},
                      "Wi-Fi": {"verification": "DISCONNECTED", "absent": True, "details": {}}},
            "summary": {"condition": "Outside site", "headline": "This is a different network",
                        "diagnosis": "The active gateway differs from the expected site.",
                        "confidence": "CONFIRMED", "impact": "No confirmed operational impact.",
                        "action": "Connect to the restaurant network.", "evidence": ["Gateway replied."],
                        "missing": ["Wi-Fi is not connected."], "availability": None, "coverage": 0.0, "loss": 0.0,
                        "internet_ms": None, "active": 0, "last_outage_ms": None, "internet": "Not tested",
                        "pos": "Unconfirmed", "printers": "Unconfirmed"},
            "incidents": [], "staff": [], "changes": [], "latest": [], "series": {}}


# ---------------------------------------------------------------- table

def test_every_translation_keeps_its_placeholders():
    for key, value in BS.items():
        assert set(PLACEHOLDER.findall(key)) == set(PLACEHOLDER.findall(value)), key
        assert value.strip(), key


def test_every_interface_literal_has_a_bosnian_entry():
    missing = set()
    for name in ("shell.py", "overview.py", "topology.py"):
        missing |= {k for k in literal_keys(ROOT / "app" / "ui" / name) if k not in BS}
    allowed = {"{page}"}  # pure pass-through format
    assert missing - allowed == set(), sorted(missing - allowed)


def test_tables_shown_through_tr_are_covered():
    words = {g for g, _ in GROUPS} | {lbl for _, items in GROUPS for _k, lbl, _i in items}
    words |= {cap for _k, cap, _u in SERIES} | {cap for _k, cap in OverviewPage.METRICS}
    words |= {t for _k, t, _i in ManagerView.TILES}
    words |= {cap for k, cap in PathPanel.FIELDS if k != "unknown_ms"} | {"field|Unknown"}
    for n in NODES:
        words |= {n.title, n.subtitle, n.short, n.sub_short}
    words |= {e.medium for e in EDGES if e.medium}
    words |= {PAUSE_LABEL, RESUME_LABEL, PAUSED_TEXT, "Verified traffic", "Planned, not verified",
              "Verified failing"}
    same_in_both = {"Huawei HG8247U", "TL-SG105E", "LAN1", "25 m CAT6", "USB-C"}
    assert {w for w in words if w not in BS} - same_in_both == set()


def test_model_states_and_lead_vocabulary_are_translated():
    for st in STATES:
        nice = st.replace("_", " ").capitalize()
        assert state_text("bs", st) != nice or st == "", st
        assert state_text("en", st) == nice
    for word in ("Working", "Outside site", "Local only", "Observing", "Paused", "No active link", "Check routes",
                 "Verify site", "Recovering", "Degraded", "Unconfirmed", "Reachable", "No reply",
                 "Unverified", "Not tested", "Checks failed", "Passed", "Check results",
                 "USB · outside network"):
        assert status("bs", word) != word, word
        assert status("en", word) == word
        assert word.lower() in STATUS_BS


def test_fallbacks_are_english_and_safe():
    assert tr("bs", "A string nobody translated") == "A string nobody translated"
    assert tr("de", "Overview") == "Overview"
    assert tr("en", "status|Recording") == "Recording" and tr("bs", "status|Recording") == "Snima se"
    assert tr("bs", "Go to {page}", page="Wi-Fi") == "Idi na: Wi-Fi"
    assert tr("bs", "Go to {page}") == "Idi na: {page}"          # missing argument never raises
    assert status("bs", "Some custom text from data") == "Some custom text from data"
    assert status("bs", None) == "" and state_text("bs", None) == ""
    assert lang_of({"settings": {"language": "bs"}}) == "bs"
    assert lang_of({"language": "bs", "settings": {"language": "en"}}) == "bs"
    assert lang_of({"settings": {"language": "xx"}}) == "en" and lang_of(None) == "en" and lang_of({}) == "en"


def test_ijekavian_not_ekavian():
    text = (" ".join(BS.values()) + " " + " ".join(STATUS_BS.values())).lower()
    for ekavian in (r"vreme", "izveštaj", "promen", "prover", r"mesto", r"uvek", r"posle",
                    "sledeć", r"deo", "primeni", "zabelež", "meren", "delimič", r"ovde", "uspel"):
        assert not re.search(ekavian, text), ekavian
    for ijekavian in ("vrijeme", "izvještaj", "promjen", "provjer", "mjeren", "djelimič", "ovdje", "poslije"):
        assert ijekavian in text, ijekavian
    assert "incident" in STATUS_BS and i18n.LANGS == ("en", "bs")


# ---------------------------------------------------------------- shell

def test_shell_switches_language_and_back(app):
    calls = []
    shell = Shell(lambda n, p: calls.append((n, p)))
    shell.navigate("overview")
    shell.refresh(outside("bs"))
    assert shell.lang == "bs"
    assert shell.sidebar.buttons["overview"].text() == "Pregled"
    assert shell.sidebar.buttons["staff"].text() == "Prijave osoblja"
    assert shell.sidebar._group_labels[1].text() == "Infrastruktura"
    assert shell.topbar.report.text() == "Prijavi problem"
    assert shell.topbar.condition.text() == "Izvan lokacije" and shell.topbar.condition.tone() == "warn"
    assert shell.topbar.recording.text().startswith("Snimanje")
    assert shell.subbar.title.text() == "Pregled"
    assert shell.subbar.mode.buttons["manager"].text() == "Menadžer"
    assert shell.sidebar.db_line.text() == "Baza u redu"
    labels = [a[0] for a in shell.recording_actions() if a]
    assert labels == ["Pokreni snimanje", "Zaustavi snimanje", "Pauziraj prikaz uživo", "Pokreni dijagnostiku"]
    titles = [c.title for c in shell.commands()]
    assert "Idi na: Wi-Fi" in titles and "Prijavi problem" in titles
    assert not any("snimanje" in t.lower() and "pauz" in t.lower() for t in titles)  # pause is about the view
    pal = shell.open_palette()
    pal.input.setText("report")          # English words still find the command
    assert pal.visible_titles()[0] == "Prijavi problem"
    pal.input.setText("izvješt")
    assert pal.visible_titles()[0] == "Idi na: Izvještaji"
    pal._run_item(pal.list.item(0))
    assert calls[-1] == ("navigate", {"page": "reports"})
    dlg = shell.show_shortcuts()
    assert dlg.windowTitle() == "Prečice na tastaturi"
    dlg.close()
    rng = shell.open_custom_range()
    assert rng.windowTitle() == "Prilagođeni period"
    rng.close()
    shell.refresh(outside("en"))
    assert shell.lang == "en" and shell.sidebar.buttons["overview"].text() == "Overview"
    assert shell.topbar.report.text() == "Report a problem"
    assert shell.topbar.condition.text() == "Outside site"
    assert [c.title for c in shell.commands()][0] == "Go to Overview"
    shell.deleteLater()


def test_shell_bosnian_fits_at_minimum_size(app):
    from app.ui.shell import MIN_SIZE
    shell = Shell(lambda n, p: None)
    shell.navigate("overview")
    shell.show()
    shell.resize(*MIN_SIZE)
    app.processEvents()
    v = outside("bs")
    v["paused"] = True
    shell.refresh(v)
    app.processEvents()
    app.processEvents()
    assert shell.topbar.report.text() == "Prijavi" and shell.topbar.paused.text() == "Pauzirano"
    for bar, names in ((shell.topbar, ("site", "condition", "paused", "clock", "recording", "search", "export",
                                       "report")), (shell.subbar, ("title", "ranges", "custom", "mode"))):
        for name in names:
            w = getattr(bar, name)
            assert w.mapTo(shell, w.rect().topRight()).x() <= shell.width(), name
            assert w.width() >= w.minimumSizeHint().width() - 1, name
    shell.hide()
    shell.deleteLater()


# ---------------------------------------------------------------- overview and topology

def texts(widget) -> list[str]:
    return [getattr(w, "fullText", w.text)() for w in widget.findChildren(QLabel)]


def test_overview_engineer_in_bosnian(app):
    page = OverviewPage(lambda n, p: None)
    page.resize(1160, 660)
    page.show()
    page.refresh(outside("bs"))
    app.processEvents()
    m = page.metrics
    assert m["network"].caption.fullText() == "Mreža" and m["network"].value.fullText() == "Izvan lokacije"
    assert m["network"].value.color().name().upper() == theme.C.WARN       # tone comes from the source word
    assert m["pos"].value.fullText() == "Nepotvrđeno" and m["outage"].value.fullText() == "Nema"
    assert m["coverage"].sub.fullText() == "Vrijeme s podacima"
    for key in ("network", "pos", "outage"):
        assert not m[key].value.is_elided(), key
    d = page.diagnosis
    assert d.title_label.text() == "Dijagnoza" and d.confidence.text() == "Pouzdanost: potvrđeno"
    assert d.next_cap.text() == "Sljedeći korak"
    assert d.headline.text() == "This is a different network"   # sentences from the diagnosis layer are data
    eth, wifi = page.panels["Ethernet"], page.panels["Wi-Fi"]
    assert eth.pill.text() == "Pogrešna mreža" and eth.pill.tone() == "warn"
    shown = texts(eth.grid_host)
    assert "Verifikacija" in shown and "Nije testirano" in shown and "Nepoznato" in shown
    assert wifi.pill.text() == "Nije prisutan" and "To nije prekid" in wifi.empty.text()
    assert page.recent_incidents.title_label.text() == "Incidenti"
    assert "Nema zabilježenih incidenata." in texts(page.recent_incidents)
    ev = page.canvas.evaluation()
    assert ev["lang"] == "bs" and ev["site"] == "off" and ev["site_note"].startswith("Izvan lokacije")
    assert {e["state"] for e in ev["edges"].values()} == {"planned"}       # states are never translated
    assert page.layout_pill.text() == "Planirani raspored"
    page.grab()
    page.refresh(outside("en"))
    assert m["network"].caption.fullText() == "Network" and d.title_label.text() == "Diagnosis"
    assert page.recent_incidents.title_label.text() == "Incidents"
    page.close()
    page.deleteLater()


def test_overview_manager_in_bosnian(app):
    calls = []
    page = OverviewPage(lambda n, p: calls.append((n, p)))
    page.resize(1160, 660)
    page.show()
    v = outside("bs", "manager")
    v["paused"] = True
    page.refresh(v)
    app.processEvents()
    mv = page.manager
    assert mv.condition.text() == "Izvan lokacije" and mv.condition.tone() == "warn"
    assert mv.tiles["internet"].status_text() == "Nije testirano"
    assert mv.tiles["pos"].title.fullText() == "POS / kasa" and mv.tiles["pos"].status_text() == "Nepotvrđeno"
    assert mv.tiles["printers"].title.fullText() == "Štampači računa"
    assert mv.tiles["wifi"].status_text() == "Nije prisutan"
    rec = mv.tiles["recording"]
    assert rec.status_text() == "Snima se" and rec.tone() == "ok" and "prikaz pauziran" in rec.sub.fullText()
    buttons = {b.text(): b for b in mv.findChildren(QPushButton)}
    for text in ("Prijavi problem", "Današnji sažetak", "Incidenti"):
        assert text in buttons, text
    buttons["Prijavi problem"].click()
    buttons["Današnji sažetak"].click()
    assert calls == [("report", {}), ("today", {})]
    assert mv.updated.text().startswith("Ažurirano u ")
    for tile in mv.tiles.values():
        assert not tile.status.is_elided()
    page.grab()
    page.close()
    page.deleteLater()


def test_topology_in_bosnian(app):
    v = outside("bs")
    v["onsite"] = True
    v["paths"]["Ethernet"] = {"verification": "VERIFIED", "gateway_ms": 1.0, "internet_ms": 20.0, "age_s": 1.0}
    v["latest"] = [{"kind": "device", "target": "d", "outcome": "SUCCESS", "verification": "PARTIALLY_VERIFIED",
                    "latency_ms": 2.0, "finished_ms": NOW - 1000, "details": {"role": "POS"}}]
    ev = evaluate(v)
    assert ev["edges"]["lan2"]["state"] == "verified" and ev["edges"]["sw_pos"]["state"] == "planned"
    assert ev["nodes"]["tl_switch"]["status"] == "Prenosi Ethernet saobraćaj"
    assert ev["nodes"]["pos"]["status"] == "Odgovorio" and ev["nodes"]["pos"]["tone"] == "ok"
    assert "djelimično verifikovano" in ev["edges"]["sw_pos"]["reason"]
    assert ev["nodes"]["laptop"]["status"] == "Verifikovano: Ethernet"
    c = TopologyCanvas(compact=True)
    c.resize(640, 300)
    c.set_view(v)
    assert c.node_texts("printers")[0] in ("Štampači računa", "Štampači")
    assert c.node_texts("ont")[0] == "Huawei"
    c.grab()
    page = TopologyPage(lambda n, p: None)
    page.resize(1200, 760)
    page.refresh(v)
    page.canvas.select("lan2")
    assert page.inspector._pill.text() == "Saobraćaj verifikovan"
    assert page.inspector._open.text() == "Otvori: Ethernet"
    assert page._layout_pill.text() == "Planirani raspored"
    page.grab()
    en = evaluate({**v, "settings": {**v["settings"], "language": "en"}})
    assert en["nodes"]["pos"]["status"] == "Replied" and en["edges"] .keys() == ev["edges"].keys()
    assert {k: e["state"] for k, e in en["edges"].items()} == {k: e["state"] for k, e in ev["edges"].items()}
