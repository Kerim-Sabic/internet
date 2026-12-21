"""Offline tests for app.reports against an in-memory FakeDB (board storage contract)."""
from __future__ import annotations

import csv
import io
import json
import re
import time
import zipfile

import pytest

from app.reports import FORMATS, REPORTS, ReportError, SanitizeError, generate
from app.reports import build, collect, export
from app.reports.text import STRINGS, Text
from tests.test_reports_support import (CHANGE_TS, DAY_START, DEVICE_POS, DEVICE_PRN, GAP, OUT_ISP,
                                        OUT_LOCAL, STAFF_DOWN, STAFF_GAP, TRAPS, FakeDB, fake_db,
                                        local_ms, make_rollups, records, sample)

END = DAY_START + 86_400_000
NOW = END + 3_600_000


def gen(tmp_path, report="management", fmt="pdf", language="en", db=None, **kw):
    return generate(db or fake_db(), tmp_path, DAY_START, END, report=report, fmt=fmt, language=language,
                    now_ms=NOW, **kw)


def load_zip(path):
    with zipfile.ZipFile(path) as z:
        return {n: z.read(n) for n in z.namelist()}


def table(files, name):
    rows = list(csv.DictReader(io.StringIO(files[f"{name}.csv"].decode("utf-8-sig"))))
    return rows


# ---------------------------------------------------------------------------------------
# every report, every format, both languages
# ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("report", REPORTS)
@pytest.mark.parametrize("language", ["en", "bs"])
def test_every_report_renders_pdf_and_html(tmp_path, report, language):
    pdf = gen(tmp_path, report, "pdf", language)
    data = pdf.read_bytes()
    assert data.startswith(b"%PDF-") and b"/FontFile2" in data       # TrueType embedded
    assert b"Segoe" in data or b"Vera" in data
    html = gen(tmp_path, report, "html", language).read_text(encoding="utf-8")
    low = html.lower()
    assert "<script" not in low and " src=" not in low and " href=" not in low and "url(" not in low
    assert "<a " not in low and "@import" not in low
    assert "default-src 'none'" in html
    assert not list(tmp_path.glob("*.part"))


@pytest.mark.parametrize("report", REPORTS)
@pytest.mark.parametrize("fmt", ["csv", "json", "zip"])
def test_every_sanitized_export_is_clean(tmp_path, report, fmt):
    path = gen(tmp_path, report, fmt, "bs", record_id="inc-1" if report == "incident" else None)
    blobs = load_zip(path) if fmt == "zip" else {path.name: path.read_bytes()}
    for name, blob in blobs.items():
        text = blob.decode("utf-8-sig")
        low = text.lower()
        for trap in TRAPS:
            assert trap.lower() not in low, (name, trap)
        assert "192.168." not in text and "@" not in text
        assert not re.search(r"(?i)ssid|token|password|note", text), name
        if name.endswith(".csv"):
            for row in csv.reader(io.StringIO(text)):
                for cell in row:
                    assert not cell.startswith(("=", "+", "@", "\t", "\r")), (name, cell)
                    if cell.startswith("-"):
                        float(cell)


# ---------------------------------------------------------------------------------------
# facts
# ---------------------------------------------------------------------------------------

def test_figures_match_known_scenario(tmp_path):
    files = load_zip(gen(tmp_path, fmt="zip"))
    summary = {r["path"]: r for r in table(files, "summary")}
    eth, wifi = summary["Ethernet"], summary["Wi-Fi"]
    assert int(eth["downtime_ms"]) == 7 * 60_000            # 13:00-13:07, 14 checks x 30 s
    assert int(wifi["downtime_ms"]) == 11 * 60_000          # plus Wi-Fi 15:00-15:04
    assert int(eth["unknown_ms"]) == 3_600_000              # 02:00-03:00 nothing recorded
    assert float(eth["coverage_pct"]) == pytest.approx(100 * 23 / 24, abs=0.01)
    assert float(eth["availability_pct"]) == pytest.approx(100 * (1380 - 7) / 1380, abs=0.001)
    # storage semantics: loss_n = echo attempts (answered or timed out), timeouts = lost
    assert float(wifi["gateway_loss_pct"]) == pytest.approx(100 * 8 / 2760, abs=0.001)
    assert float(eth["gateway_loss_pct"]) == 0.0
    site = {r["metric"]: float(r["value"]) for r in table(files, "site") if r["value"] != ""}
    assert "service_down_ms" not in site         # monitor's site verdict absent: not invented
    assert site["both_paths_down_ms"] == 7 * 60_000
    assert site["isp_candidates"] == 2 and site["local_gateway_failures"] == 1
    assert site["trading_downtime_ms"] == (7 + 7 + 4) * 60_000   # 12:00-21:00 window


def test_interruptions_are_exact_and_classified(tmp_path):
    files = load_zip(gen(tmp_path, fmt="zip"))
    rows = table(files, "interruptions")
    assert len(rows) == 3
    by = {(r["path"], int(r["start_ms"])): r for r in rows}
    e = by[("Ethernet", OUT_ISP[0])]
    assert int(e["end_ms"]) == OUT_ISP[1] and e["precise"] == "true"
    assert e["gateway"] == "answered" and e["isp_candidate"] == "true"
    assert int(e["direct_failed_targets"]) == 3 and e["other_path"] == "down"
    assert e["wan_los"] == "true" and e["wan_state"] == "down"
    w = by[("Wi-Fi", OUT_LOCAL[0])]
    assert int(w["end_ms"]) == OUT_LOCAL[1] and w["gateway"] == "failed" and w["isp_candidate"] == "false"
    assert w["other_path"] == "up"
    isp = json.loads(gen(tmp_path, "isp", "json").read_bytes())
    isp_rows = isp["tables"]["interruptions"]["rows"]
    assert len(isp_rows) == 2       # local gateway failure left out of the ISP request


def test_isp_report_states_facts_without_attribution(tmp_path):
    html = gen(tmp_path, "isp", "html", "en").read_text(encoding="utf-8")
    assert "13:00:00 UTC+01:00" in html and "12:00:00Z" in html and "13:07:00 UTC+01:00" in html
    assert "does not claim where the fault lies" in html
    assert "15:00:00" not in html          # gateway also failed: excluded
    assert "Interruptions left out of this request: 1" in html
    assert "loss of optical signal reported" in html
    bs = gen(tmp_path, "isp", "html", "bs").read_text(encoding="utf-8")
    assert "Ne tvrdi gdje je kvar" in bs and "14.12.2026. 13:00:00 UTC+01:00" in bs


def test_staff_reconstruction_within_five_minutes(tmp_path):
    files = load_zip(gen(tmp_path, "staff", "zip"))
    rows = {int(r["ts_ms"]): r for r in table(files, "staff")}
    down = rows[STAFF_DOWN]
    assert down["category"] == "POS froze"
    assert int(down["ethernet_internet_failed"]) == 14 and int(down["ethernet_internet_ok"]) == 6
    assert int(down["ethernet_gap_ms"]) == 0
    gap = rows[STAFF_GAP]
    assert gap["ethernet_internet_ok"] == "" and int(gap["ethernet_gap_ms"]) == 600_000
    html = gen(tmp_path, "staff", "html", "en").read_text(encoding="utf-8").replace(" ", " ")
    assert "down 13:00:00–13:07:00" in html
    assert "not measured for 10 min 00 s" in html
    assert "=HYPERLINK" in html             # private report shows the note, escaped as text
    assert "<a " not in html


def test_gaps_are_unknown_not_outage(tmp_path):
    files = load_zip(gen(tmp_path, fmt="zip"))
    gaps = table(files, "gaps")
    assert {(r["path"], int(r["start_ms"]), int(r["end_ms"])) for r in gaps} == \
        {("Ethernet", GAP[0], GAP[1]), ("Wi-Fi", GAP[0], GAP[1])}
    hourly = [r for r in table(files, "hourly") if int(r["hour_ms"]) == GAP[0]]
    assert hourly == []      # no fabricated rows for the gap hour


def test_hardware_health_events_in_zip(tmp_path):
    files = load_zip(gen(tmp_path, "technical", "zip"))
    adapters = {r["path"]: r for r in table(files, "adapters")}
    assert float(adapters["Ethernet"]["speed_mbps"]) == 1000 and adapters["Ethernet"]["duplex"] == "full"
    assert int(adapters["Ethernet"]["rx_errors"]) > 0
    assert int(adapters["Ethernet"]["errors_period"]) == 27          # whole day from rollups (k=300 fell in the gap)
    assert int(adapters["Ethernet"]["window_end_ms"]) - int(adapters["Ethernet"]["window_start_ms"]) == 3_600_000
    radio = {r["metric"]: float(r["value"]) for r in table(files, "radio") if r["metric"] != "channel"}
    assert radio["access_point_changes_period_minutes"] == 1.0       # whole day, per minute
    assert radio["access_point_changes"] == 0.0                      # detail window: last hour
    assert radio["quality_min_pct_period"] == 80.0 and "rssi_min_dbm" in radio
    sw = table(files, "switch")
    assert [(r["port"], r["link"], r["error_delta"]) for r in sw] == [("3", "up", "5"), ("4", "down", "0")]
    router = table(files, "router")
    assert router == [{"ts_ms": str(OUT_ISP[0] + 60_000), "los": "true", "wan": "down"}]
    ev = table(files, "events")
    assert {(r["provider"], r["event_id"], r["category"]) for r in ev} == \
        {("Microsoft-Windows-WLAN-AutoConfig", "8003", "wlan"), ("other", "7021", "other")}
    assert any(int(r["ok"]) > 0 for r in table(files, "health"))
    targets = {(r["kind"], r["target"]) for r in table(files, "targets")}
    assert ("tcp", "9.9.9.9") in targets and ("tcp", "1.1.1.1") in targets
    assert ("dns", "dns-1") in targets          # private resolver pseudonymised
    assert any(k == "device" and t.startswith("device-") for k, t in targets)
    excerpt = table(files, "excerpt_minutes")
    # bounded excerpt: only around interruptions and incidents (inc-2 is still open until the end)
    assert excerpt and all(int(r["minute_ms"]) >= OUT_ISP[0] - 10 * 60_000 for r in excerpt)
    assert not any(GAP[0] <= int(r["minute_ms"]) < GAP[1] for r in excerpt)
    man = json.loads(files["manifest.json"])
    assert man["format"] == "vera-noc-sanitized/1" and man["timezone"] == "Europe/Sarajevo"
    names = {f["name"] for f in man["files"]}
    assert {"summary.csv", "incidents.csv", "excerpt_minutes.csv", "limitations.csv", "dataset.json"} <= names
    import hashlib
    for f in man["files"]:
        assert hashlib.sha256(files[f["name"]]).hexdigest() == f["sha256"]


def test_incident_report_and_enums(tmp_path):
    html = gen(tmp_path, "incident", "html", "en", record_id="inc-1").read_text(encoding="utf-8")
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html and "<b>bold" not in html
    assert "Wi-Fi gateway unreachable" not in html          # only the requested incident
    files = load_zip(gen(tmp_path, "incident", "zip"))
    inc = table(files, "incidents")
    assert [(r["domain"], r["status"], r["confidence"]) for r in inc] == \
        [("isp", "resolved", "high"), ("wifi", "open", "medium")]
    assert inc[1]["end_ms"] == ""
    missing = gen(tmp_path, "incident", "html", "en", record_id="nope").read_text(encoding="utf-8")
    assert "Incident not found." in missing


def test_intervention_before_after(tmp_path):
    files = load_zip(gen(tmp_path, "intervention", "zip"))
    rows = table(files, "intervention")
    assert rows and {r["metric"] for r in rows} >= {"availability_pct", "downtime_ms"}
    assert table(files, "changes")[0]["category"] == "Router replaced"
    html = gen(tmp_path, "intervention", "html", "bs").read_text(encoding="utf-8")
    assert "Prije" in html and "Poslije" in html


def test_management_first_page_content(tmp_path):
    html = gen(tmp_path, "management", "html", "bs").read_text(encoding="utf-8")
    for s in ("Dostupnost interneta", "Pokrivenost mjerenjem", "Potvrđeni prekid", "Incidenti",
              "Uticaj na rad", "Preporučene radnje", "99,493 %"):
        assert s in html, s
    en = gen(tmp_path, "management", "html", "en").read_text(encoding="utf-8")
    assert "Send the ISP investigation report" in en and "Check local equipment first" in en


# ---------------------------------------------------------------------------------------
# sanitizer units and nested traps
# ---------------------------------------------------------------------------------------

def test_coercion_rejects_everything_but_schema_types():
    tg = export.Targets()
    assert export.coerce(export.INT, True) is None
    assert export.coerce(export.INT, "5") is None
    assert export.coerce(export.INT, 2 ** 60) is None
    assert export.coerce(export.FLOAT, float("nan")) is None
    assert export.coerce(export.FLOAT, float("inf")) is None
    assert export.coerce(export.MS, -1) is None
    assert export.coerce(("enum", ("up", "down", "other")), {"x": "up"}) == "other"
    assert export.coerce(("enum", ("up", "down", "other")), ["up"]) == "other"
    assert export.coerce(("enum", ("up", "down")), "=1+1") is None
    assert export.coerce(("enum", ("up", "down")), "DOWN") == "down"
    assert export.coerce("target", ("dns", "192.168.1.1"), tg) == "dns-1"
    assert export.coerce("target", ("dns", "8.8.8.8"), tg) == "8.8.8.8"
    assert export.coerce("target", ("tcp", "1.1.1.1:443"), tg) == "1.1.1.1"
    assert export.coerce("target", "raw-string", tg) is None
    rows = export.clean_rows("router", [{"ts_ms": 1, "los": "yes", "wan": {"nested": "x"},
                                         "serial": "SN1"}, "junk", None], tg)
    assert rows == [[1, None, "other"]]


@pytest.mark.parametrize("payload", [
    b"a,b\r\n1,ana@example.com\r\n", b"a\r\n00:11:22:33:44:55\r\n", b"a\r\n0011.2233.4455\r\n",
    b"a\r\n{1d2e3f40-aaaa-bbbb-cccc-0123456789ab}\r\n", b"a\r\n4f1c2b3a9d8e7f6a5b4c\r\n",
    b"a\r\n192.168.1.20\r\n", b"a\r\nfe80::1:2:3\r\n", b"a\r\nhttps://x.example\r\n",
    b"a\r\nmy password\r\n", b"a\r\n=1+1\r\n", b"a\r\n-cmd\r\n", b"a\r\n@SUM(A1)\r\n",
    b"a\r\nWLAN-HOME\r\n", b"a\r\n12345678901234567890\r\n", b"a\r\nC:\\Users\\x\r\n",
])
def test_guard_blocks_identifiers(payload):
    with pytest.raises(SanitizeError):
        export.guard("x.csv", payload, ["WLAN-HOME"])


def test_guard_allows_clean_numbers():
    export.guard("x.csv", b"a,b,c\r\n-67,1.1.1.1,2606:4700:4700::1111\r\n1766300000000,-0.5,true\r\n", [])


def test_nested_traps_never_escape_even_if_schema_is_bypassed(tmp_path, monkeypatch):
    """If a future change leaked a raw string, the byte guard must still stop the export."""
    real = export.clean_rows

    def leaky(name, rows, tg):
        out = real(name, rows, tg)
        if name == "router":
            out.append([1, True, "Ana Anić"])
        return out

    monkeypatch.setattr(export, "clean_rows", leaky)
    with pytest.raises(SanitizeError):
        gen(tmp_path, "technical", "zip")
    assert not list(tmp_path.glob("*.zip")) and not list(tmp_path.glob("*.part"))


def test_csv_cell_neutralises_formulas():
    assert export.cell("=1+1") == "'=1+1"
    assert export.cell("+1") == "'+1" and export.cell("@x") == "'@x" and export.cell("-x") == "'-x"
    assert export.cell(-5) == "-5" and export.cell(None) == "" and export.cell(True) == "true"


def test_taints_cover_nested_record_text(tmp_path):
    c = build.Ctx(fake_db(), DAY_START, END, "en", "Vera Italia", None, (12, 21), NOW)
    taints = set(export.taint(c))
    for s in ("Vera Italia", "hunter2", "SN12345ABC", "user@isp.example", "CafeNet-Guest"):
        assert any(s in t for t in taints), s


# ---------------------------------------------------------------------------------------
# no fabrication, edge cases
# ---------------------------------------------------------------------------------------

def test_empty_database_reports_unknown_everywhere(tmp_path):
    db = FakeDB([], {})
    for fmt in FORMATS:
        p = gen(tmp_path, "management", fmt, "en", db=db)
        assert p.stat().st_size > 0
    data = json.loads(gen(tmp_path, "management", "json", db=db).read_bytes())
    for row in data["tables"]["summary"]["rows"]:
        cols = data["tables"]["summary"]["columns"]
        r = dict(zip(cols, row))
        assert r["availability_pct"] is None and r["downtime_ms"] is None and r["coverage_pct"] == 0.0
    html = gen(tmp_path, "management", "html", "en", db=db).read_text(encoding="utf-8")
    assert "There are no Internet measurements for this period." in html
    assert "not measured" in html
    codes = {r[0] for r in data["tables"]["limitations"]["rows"]}
    assert "no_rollups" in codes


def test_unknown_outcomes_are_not_downtime(tmp_path):
    s = [sample(DAY_START + i * 30_000, "Ethernet", "internet", "multi",
                "MONITORING_GAP" if 100 <= i < 200 else "SUCCESS", 10.0) for i in range(400)]
    db = FakeDB(s, {})
    c = build.Ctx(db, DAY_START, DAY_START + 400 * 30_000, "en", "x", None, (12, 21), NOW)
    assert c.sc.internet("Ethernet").down_ms == 0
    assert c.outages["Ethernet"] == []
    assert c.sc.coverage("Ethernet") == pytest.approx(75.0, abs=0.5)


def test_fallback_without_rollups_api(tmp_path):
    class NoRollups(FakeDB):
        rollups = None
    db = NoRollups(fake_db()._s, records())
    data = json.loads(gen(tmp_path, "management", "json", db=db).read_bytes())
    r = dict(zip(data["tables"]["summary"]["columns"], data["tables"]["summary"]["rows"][0]))
    assert r["downtime_ms"] == 7 * 60_000
    assert "fallback" in {x[0] for x in data["tables"]["limitations"]["rows"]}


def test_invalid_arguments(tmp_path):
    db = fake_db()
    with pytest.raises(ReportError):
        generate(db, tmp_path, END, DAY_START)
    with pytest.raises(ReportError):
        generate(db, tmp_path, DAY_START, END, report="secret")
    with pytest.raises(ReportError):
        generate(db, tmp_path, DAY_START, END, fmt="xlsx")
    with pytest.raises(ReportError):
        generate(db, tmp_path, DAY_START, END, language="sr")
    with pytest.raises(ReportError):
        generate(db, tmp_path, 0, 500 * 86_400_000)
    with pytest.raises(ReportError):
        generate(db, tmp_path, DAY_START, END, record_id="x" * 500)


def test_filenames_never_carry_site_name(tmp_path):
    p = gen(tmp_path, "management", "zip", site="Ana's Bar <&>")
    assert "Ana" not in p.name and p.name.endswith("_sanitized.zip")
    assert gen(tmp_path, "management", "pdf").name.endswith("_private.pdf")


def test_dst_change_hours_and_days():
    t = Text("en")
    start = local_ms(2026, 10, 25)            # DST ends: 25-hour day
    c = type("C", (), {"start": start, "end": local_ms(2026, 10, 26)})()
    assert len(build.buckets(c, "hour")) == 25
    assert len(build.buckets(c, "day")) == 1
    assert t.dt(local_ms(2026, 10, 25, 1)).endswith("UTC+02:00")
    assert t.dt(local_ms(2026, 10, 25, 5)).endswith("UTC+01:00")


# ---------------------------------------------------------------------------------------
# language
# ---------------------------------------------------------------------------------------

def test_bilingual_strings_complete_and_ijekavian():
    bad = []
    for key, (en, bs) in STRINGS.items():
        assert en.strip() and bs.strip(), key
        assert set(re.findall(r"{(\w+)}", en)) == set(re.findall(r"{(\w+)}", bs)), key
        for word in ("vreme ", "merenj", "izmeren", "posle", "primer", "nedelj"):
            if word in bs.lower():
                bad.append((key, word))
    assert not bad
    t = Text("bs")
    assert t.pct(99.4927) == "99,493 %" and t.num(12345.6) == "12.345,6"
    assert Text("en").num(12345.6) == "12,345.6"


# ---------------------------------------------------------------------------------------
# scale: 30 days of minute rollups, streamed
# ---------------------------------------------------------------------------------------

def test_thirty_days_streams_rollups_fast(tmp_path):
    start = local_ms(2026, 11, 1)
    end = start + 30 * 86_400_000
    kinds = [("internet", "multi"), ("gateway", "192.168.100.1"), ("tcp", "1.1.1.1"), ("tcp", "8.8.8.8"),
             ("tcp", "9.9.9.9"), ("dns", "1.1.1.1"), ("https", "1.1.1.1"), ("device", DEVICE_PRN)]

    def rollups(a, b):
        m = max(a, start) // 60_000 * 60_000
        while m < min(b, end):
            for path in ("Ethernet", "Wi-Fi"):
                down = path == "Wi-Fi" and (m // 60_000) % 1440 == 600     # one minute a day
                for kind, target in kinds:
                    f = 60 if down and kind in ("internet", "tcp") else 0
                    yield dict(minute_ms=m, path=path, kind=kind, target=target, n=60, ok=60 - f, failed=f,
                               missing=0, verified=60, latency_min=5.0, latency_max=9.0,
                               latency_sum=(60 - f) * 7.0, latency_count=60 - f, observed_ms=60_000,
                               up_ms=(60 - f) * 1000, down_ms=f * 1000, loss_n=f, timeouts=f)
            m += 60_000

    db = FakeDB([], {}, rollups=rollups)
    t0 = time.perf_counter()
    p = generate(db, tmp_path, start, end, report="management", fmt="json", now_ms=end)
    elapsed = time.perf_counter() - t0
    data = json.loads(p.read_bytes())
    r = {row[0]: dict(zip(data["tables"]["summary"]["columns"], row)) for row in data["tables"]["summary"]["rows"]}
    assert r["Wi-Fi"]["downtime_ms"] == 30 * 60_000 and r["Ethernet"]["downtime_ms"] == 0
    assert r["Ethernet"]["coverage_pct"] == 100.0
    assert len(data["tables"]["interruptions"]["rows"]) == 30
    assert elapsed < 60, elapsed
    pdf = generate(db, tmp_path, start, end, report="weekly", fmt="pdf", now_ms=end)
    assert pdf.read_bytes().startswith(b"%PDF")


# ---------------------------------------------------------------------------------------
# semantics shared with app.storage, site-level service verdict
# ---------------------------------------------------------------------------------------

def test_classify_mirrors_storage_rules():
    base = dict(kind="tcp", verification="VERIFIED", baseline=True)
    assert collect.classify(dict(base, outcome="SUCCESS")) == collect.OK
    assert collect.classify(dict(base, outcome="LATE_RESPONSE")) == collect.OK
    assert collect.classify(dict(base, outcome="TIMEOUT")) == collect.FAIL
    assert collect.classify(dict(base, outcome="TIMEOUT", baseline=False)) == collect.UNK
    assert collect.classify(dict(base, outcome="TIMEOUT", verification="UNVERIFIED")) == collect.UNK
    assert collect.classify(dict(base, outcome="MONITORING_GAP")) == collect.UNK
    assert collect.classify(dict(base, kind="gateway", outcome="TIMEOUT", verification="UNVERIFIED")) == collect.FAIL


def test_site_service_verdict_used_when_recorded(tmp_path):
    s = list(fake_db()._s)
    t = OUT_ISP[0] - 5 * 60_000
    while t < OUT_ISP[1] + 5 * 60_000:
        down = OUT_ISP[0] <= t < OUT_ISP[1]
        s.append(sample(t, "System", "service", "internet", "NETWORK_UNREACHABLE" if down else "SUCCESS"))
        t += 30_000
    db = FakeDB(s, records())
    data = json.loads(gen(tmp_path, "management", "json", db=db).read_bytes())
    site = dict(data["tables"]["site"]["rows"])
    assert site["service_down_ms"] == 7 * 60_000 and site["both_paths_down_ms"] == 7 * 60_000
    html = gen(tmp_path, "technical", "html", "en", db=db).read_text(encoding="utf-8")
    assert "Site Internet service (either connection)" in html


# ---------------------------------------------------------------------------------------
# small integration with the real SQLite storage (temporary directory only)
# ---------------------------------------------------------------------------------------

def test_integration_with_real_storage(tmp_path):
    storage = pytest.importorskip("app.storage")
    db = storage.Database(tmp_path / "rec" / "vera.db").initialize()
    lo, hi = OUT_ISP[0] - 3_600_000, OUT_ISP[0] + 3_600_000
    rows = [dict(r, details=dict(r["details"])) for r in fake_db()._s if lo <= r["requested_ms"] < hi]
    with db.transaction() as conn:
        storage.Database.write(conn, rows)
    db.compact(hi - 10 * 60_000, limit=10_000)        # last 10 minutes stay in the hot table
    for kind, recs in records().items():
        for r in recs:
            db.add_record(kind, r["ts_ms"], r["data"], record_id=r["id"])
    out = tmp_path / "reports"
    z = generate(db, out, lo, hi, report="technical", fmt="zip", language="bs", now_ms=hi)
    files = load_zip(z)
    summary = {r["path"]: r for r in table(files, "summary")}
    assert int(summary["Ethernet"]["downtime_ms"]) == 7 * 60_000
    assert float(summary["Ethernet"]["coverage_pct"]) == pytest.approx(100.0, abs=0.01)
    inter = table(files, "interruptions")
    assert {(r["path"], int(r["start_ms"]), int(r["end_ms"])) for r in inter} ==         {("Ethernet", OUT_ISP[0], OUT_ISP[1]), ("Wi-Fi", OUT_ISP[0], OUT_ISP[1])}
    blob = b"".join(files.values()).decode("utf-8", "replace").lower()
    for trap in TRAPS:
        assert trap.lower() not in blob, trap
    assert "bssid" not in blob          # storage puts bssid into wifi rollups; never exported
    for rep in ("management", "isp", "staff"):
        p = generate(db, out, lo, hi, report=rep, fmt="pdf", language="bs", now_ms=hi)
        assert p.read_bytes().startswith(b"%PDF")


# ---------------------------------------------------------------------------------------
# off-site measurements (site_state WRONG_NETWORK / rollup 'outside')
# ---------------------------------------------------------------------------------------

OFF = (local_ms(2026, 12, 14, 18, 0), local_ms(2026, 12, 14, 19, 0))


def _offsite_samples(site_true=False):
    out = []
    for s in fake_db()._s:
        s = dict(s, details=dict(s["details"]))
        if site_true:
            s["details"]["site"] = True
        if s["path"] == "Wi-Fi" and OFF[0] <= s["started_ms"] < OFF[1]:
            s["details"]["site_state"] = "WRONG_NETWORK"
            s["details"]["site"] = False
            if s["kind"] in ("tcp", "internet", "dns", "https", "gateway"):
                s["outcome"], s["latency_ms"] = "TIMEOUT", None     # would look like an outage
        out.append(s)
    return out


def test_outside_minutes_are_excluded_not_downtime(tmp_path):
    s = _offsite_samples()
    db = FakeDB(s, records(), rollups=make_rollups(s))
    files = load_zip(gen(tmp_path, "technical", "zip", db=db))
    summary = {r["path"]: r for r in table(files, "summary")}
    assert int(summary["Wi-Fi"]["outside_ms"]) == 3_600_000 and int(summary["Ethernet"]["outside_ms"]) == 0
    assert int(summary["Wi-Fi"]["downtime_ms"]) == 11 * 60_000          # unchanged by the off-site hour
    assert int(summary["Wi-Fi"]["unknown_ms"]) == 2 * 3_600_000           # night gap + off-site hour
    inter = table(files, "interruptions")
    assert not any(OFF[0] <= int(r["start_ms"]) < OFF[1] for r in inter)
    codes = {r["code"] for r in table(files, "limitations")}
    assert "outside" in codes and "site_unrecorded" not in codes
    html = gen(tmp_path, "technical", "html", "en", db=db).read_text(encoding="utf-8")
    assert "outside the expected site network" in html


def test_old_rollups_without_site_field_are_caveated_and_raw_offsite_never_isp(tmp_path):
    s = _offsite_samples()
    db = FakeDB(s, records(), rollups=make_rollups(s, site_field=False))
    files = load_zip(gen(tmp_path, "isp", "zip", db=db))
    codes = {r["code"] for r in table(files, "limitations")}
    assert "site_unrecorded" in codes
    rows = table(files, "interruptions")
    assert all(not (OFF[0] <= int(r["start_ms"]) < OFF[1]) for r in rows)   # off-site never ISP evidence
    every = load_zip(gen(tmp_path, "technical", "zip", db=db))
    off = [r for r in table(every, "interruptions") if OFF[0] <= int(r["start_ms"]) < OFF[1]]
    assert off and all(r["site"] == "outside" and r["isp_candidate"] == "false" for r in off)


def test_isp_site_caveat_only_without_positive_confirmation(tmp_path):
    html = gen(tmp_path, "isp", "html", "en").read_text(encoding="utf-8")
    assert "without positive confirmation of the site network: 2" in html     # details.site absent
    s = _offsite_samples(site_true=True)
    db = FakeDB(s, records(), rollups=make_rollups(s))
    html = gen(tmp_path, "isp", "html", "en", db=db).read_text(encoding="utf-8")
    assert "without positive confirmation" not in html
    rows = load_zip(gen(tmp_path, "isp", "zip", db=db))
    assert {r["site"] for r in table(rows, "interruptions")} == {"confirmed"}


def test_long_range_reads_samples_only_in_bounded_windows(tmp_path):
    """A month-long report must not iterate individual samples over the whole month."""
    class Counting(FakeDB):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self.spans = []

        def iter_samples(self, start_ms, end_ms, **kw):
            self.spans.append(end_ms - start_ms)
            return super().iter_samples(start_ms, end_ms, **kw)

    base = fake_db()
    db = Counting(base._s, records(), rollups=base._r)
    start = DAY_START - 14 * 86_400_000
    for fmt in ("pdf", "zip"):
        generate(db, tmp_path, start, start + 30 * 86_400_000, report="technical", fmt=fmt,
                 now_ms=start + 30 * 86_400_000)
    assert db.spans and max(db.spans) <= 3 * 3_600_000
    assert sum(db.spans) <= 2 * (12 + 12 + 1) * 3_600_000
