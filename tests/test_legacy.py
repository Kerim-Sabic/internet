"""Offline synthetic tests for app.legacy (LEGACY — WIRELESS MEASUREMENTS)."""
from __future__ import annotations

import hashlib
import json
import pathlib
import sqlite3

import pytest

from app.legacy import LEGACY_LABEL, import_recordings, summary


def _snapshot_tree(root: pathlib.Path) -> dict[str, tuple[int, int, str]]:
    """Record (size, mtime_ns, sha256) for every file under root to prove read-only behavior."""
    snap: dict[str, tuple[int, int, str]] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            st = p.stat()
            snap[str(p.relative_to(root))] = (st.st_size, st.st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
    return snap


def test_folder_import_readonly_secrets_excluded_and_labeled(tmp_path: pathlib.Path) -> None:
    root = tmp_path / "recordings"
    part1 = root / "Network-Alpha" / "Part-01"
    part1.mkdir(parents=True)

    # Sensitive files that MUST NEVER be read or stored
    (part1 / "WiFi-private.txt").write_text(
        "SSID: TestNet\nKey Content : CANARY_WIFI_SECRET_7741\nPassword: CANARY_PRIVATE_PASS_9982\n",
        encoding="utf-8",
    )
    (part1 / "router_credentials.txt").write_text(
        "admin_password=CANARY_CRED_FILE_5512\n",
        encoding="utf-8",
    )
    (part1 / "notes.bin").write_bytes(b"\x01\x02\x03")

    # CSV with a sensitive column AND inline secret text in notes
    csv_text = "\n".join([
        "Timestamp,Gateway_OK,External_A_198_51_100_1_OK,External_B_203_0_113_1_OK,RouterDNS_192_168_1_1_OK,PublicDNS_198_51_100_53_OK,Microsoft_HTTPS_OK,Microsoft_HTTPS_Error,WiFi_Password,Notes",
        "2026-03-10 08:00:00,OK,OK,OK,OK,OK,OK,Cert: OK,CANARY_CSV_PW_1111,normal check",
        "2026-03-10 08:00:10,OK,FAIL,FAIL,FAIL,OK,FAIL,RemoteCertificateChainErrors,CANARY_CSV_PW_2222,token=CANARY_INLINE_TOK_3333",
        "2026-03-10 08:00:20,OK,OK,OK,OK,OK,OK,,CANARY_CSV_PW_4444,ok",
    ])
    (part1 / "RestaurantWatch-Live Samples.csv").write_text(csv_text, encoding="utf-8")

    (part1 / "Events.txt").write_text(
        "2026-03-10 08:00:10 [ERROR] TLS certificate validation failed for www.microsoft.com (Key Content : CANARY_EVENT_KEY_6611)\n"
        "2026-03-10 08:00:20 [INFO] Connectivity restored; Bearer CANARY_BEARER_8822\n",
        encoding="utf-8",
    )
    (part1 / "Incidents.txt").write_text(
        "2026-03-10 08:00:10 [CRITICAL] Simultaneous external outage observed; password=CANARY_INC_PW_7733\n"
        "  Detail: Microsoft X509 certificate error noted during event.\n",
        encoding="utf-8",
    )

    before_snap = _snapshot_tree(root)
    db_path = tmp_path / "legacy_out" / "legacy.sqlite3"

    res = import_recordings(root, db_path)
    after_snap = _snapshot_tree(root)

    # 1. Source directory completely untouched
    assert before_snap == after_snap

    # 2. Strict JSON-safety and exact label
    res_json = json.dumps(res, allow_nan=False)
    assert res["label"] == LEGACY_LABEL
    assert res["is_legacy"] is True
    assert res["files_imported"] == 3  # CSV + Events.txt + Incidents.txt
    assert res["files_skipped_sensitive"] == 2  # WiFi-private.txt + router_credentials.txt
    assert res["files_skipped_unsupported"] == 1  # notes.bin
    assert res["rows_imported"] == 3
    assert res["log_entries_imported"] == 3

    summ = summary(db_path)
    summ_json = json.dumps(summ, allow_nan=False)
    assert summ["label"] == LEGACY_LABEL
    assert summ["separate_from_live"] is True
    assert summ["inventory"]["networks"] == ["Network-Alpha"]
    assert summ["inventory"]["parts"] == ["Part-01"]
    assert summ["inventory"]["files_skipped_sensitive"] == 2
    assert summ["microsoft_certificate_validation"]["microsoft_cert_validation_failures"] == 1
    assert summ["microsoft_certificate_validation"]["log_mentions"]["events_count"] == 1
    assert summ["microsoft_certificate_validation"]["log_mentions"]["incidents_count"] == 1

    # 3. Zero secrets anywhere in return values, summary, OR raw SQLite file bytes
    raw_db_bytes = db_path.read_bytes()
    for canary in (
        "CANARY_WIFI_SECRET_7741",
        "CANARY_PRIVATE_PASS_9982",
        "CANARY_CRED_FILE_5512",
        "CANARY_CSV_PW_1111",
        "CANARY_CSV_PW_2222",
        "CANARY_CSV_PW_4444",
        "CANARY_INLINE_TOK_3333",
        "CANARY_EVENT_KEY_6611",
        "CANARY_BEARER_8822",
        "CANARY_INC_PW_7733",
    ):
        assert canary not in res_json
        assert canary not in summ_json
        assert canary.encode("utf-8") not in raw_db_bytes


def test_idempotency_reimport_direct_copy_and_append(tmp_path: pathlib.Path) -> None:
    root = tmp_path / "src"
    part = root / "Network-1" / "Part-1"
    part.mkdir(parents=True)
    csv_file = part / "RestaurantWatch-Live Samples.csv"
    header = "Timestamp,External_A_198_51_100_1_OK,External_B_203_0_113_1_OK"
    rows = [
        header,
        "2026-04-01 10:00:00,OK,OK",
        "2026-04-01 10:00:10,FAIL,FAIL",
        "2026-04-01 10:00:20,OK,OK",
    ]
    csv_file.write_text("\n".join(rows) + "\n", encoding="utf-8")
    db_path = tmp_path / "legacy.db"

    # First import: single CSV directly
    r1 = import_recordings(csv_file, db_path)
    assert r1["files_imported"] == 1
    assert r1["rows_imported"] == 3
    s1 = summary(db_path)

    # Second import: parent directory (contains same CSV) -> idempotent!
    r2 = import_recordings(root, db_path)
    assert r2["files_imported"] == 0
    assert r2["files_skipped_duplicate"] == 1
    assert r2["rows_imported"] == 0
    s2 = summary(db_path)
    assert s2["measurements"] == s1["measurements"]

    # Third import: copied folder at another path -> still idempotent by content SHA-256!
    copy_dir = tmp_path / "backup_copy" / "Network-1" / "Part-1"
    copy_dir.mkdir(parents=True)
    (copy_dir / "RestaurantWatch-Live Samples.csv").write_bytes(csv_file.read_bytes())
    r3 = import_recordings(tmp_path / "backup_copy", db_path)
    assert r3["files_imported"] == 0
    assert r3["files_skipped_duplicate"] == 1

    # Fourth import: append 3 more rows to the original logical file -> only new rows added!
    appended = rows + [
        "2026-04-01 10:00:30,OK,OK",
        "2026-04-01 10:00:40,OK,OK",
        "2026-04-01 10:00:50,OK,OK",
    ]
    csv_file.write_text("\n".join(appended) + "\n", encoding="utf-8")
    r4 = import_recordings(root, db_path)
    assert r4["files_imported"] == 1
    assert r4["rows_imported"] == 3  # Only the 3 newly appended rows!
    s4 = summary(db_path)
    assert s4["measurements"]["csv_rows_valid"] == 6
    assert s4["gaps"]["status"] == "ok"  # 5 intervals now across continuous logical_key!


def test_separate_sqlite_enforcement_and_missing_db_summary(tmp_path: pathlib.Path) -> None:
    # Missing DB summary returns clean JSON-safe empty status and creates no file
    missing = tmp_path / "does_not_exist.db"
    s_missing = summary(missing)
    json.dumps(s_missing, allow_nan=False)
    assert s_missing["exists"] is False
    assert s_missing["status"] == "not_found"
    assert s_missing["label"] == LEGACY_LABEL
    assert not missing.exists()

    # Existing non-legacy SQLite DB must be rejected
    live_db = tmp_path / "live_noc.db"
    conn = sqlite3.connect(str(live_db))
    conn.execute("CREATE TABLE samples (id INTEGER PRIMARY KEY, outcome TEXT)")
    conn.commit()
    conn.close()

    csv_file = tmp_path / "sample.csv"
    csv_file.write_text("Timestamp,External_198_51_100_1_OK\n2026-04-01 10:00:00,OK\n", encoding="utf-8")

    with pytest.raises(ValueError, match="separate SQLite file"):
        import_recordings(csv_file, live_db)


def test_wide_analytics_episodes_bounds_gaps_dns_microsoft_and_sarajevo_day_night(tmp_path: pathlib.Path) -> None:
    root = tmp_path / "wide_suite"
    p1 = root / "Network-1" / "Part-1"
    p2 = root / "Network-1" / "Part-2"
    p1.mkdir(parents=True)
    p2.mkdir(parents=True)

    # Part-1: 10s cadence in winter CET (+01:00) with:
    # - Bounded episode: 2 consecutive simultaneous external failures at 21:59:10 and 21:59:20
    #   (healthy at 21:59:00 and 21:59:30 -> min=10s, max=30s)
    # - Monitoring gap of 300s between 21:59:40 and 22:04:40 (must NOT bridge failures!)
    # - Failure right BEFORE gap at 21:59:40 (unbounded end) and failure right AFTER gap at 22:04:40 (unbounded start)
    #   -> MUST be split into TWO separate unbounded episodes!
    # - Router DNS vs Independent DNS co-observed matrix
    # - Microsoft cert failure vs Microsoft non-cert timeout failure
    header = (
        "TimestampUTC,Gateway_192_168_1_1_OK,ExtA_198_51_100_10_OK,ExtB_203_0_113_10_OK,"
        "RouterDNS_192_168_1_1_OK,IndepDNS_198_51_100_53_OK,Microsoft_HTTPS_OK,Microsoft_HTTPS_Error"
    )
    # Note: In winter (Jan 15), Sarajevo is UTC+1:
    # 20:59:00Z = 21:59:00+01:00 (daytime)
    # 21:04:40Z = 22:04:40+01:00 (night)
    part1_rows = [
        header,
        "2026-01-15T20:58:50Z,OK,OK,OK,OK,OK,OK,Cert: OK",
        "2026-01-15T20:59:00Z,OK,OK,OK,FAIL,OK,OK,",                         # router-only DNS fail (day)
        "2026-01-15T20:59:10Z,OK,FAIL,FAIL,FAIL,FAIL,FAIL,CERT_E_EXPIRED",    # ep1 start + both DNS fail + MS cert fail (day)
        "2026-01-15T20:59:20Z,OK,FAIL,FAIL,OK,FAIL,FAIL,Timeout",             # ep1 end + indep-only DNS fail + MS non-cert fail (day)
        "2026-01-15T20:59:30Z,OK,OK,OK,OK,OK,OK,",                            # healthy right bracket for ep1 (day)
        "2026-01-15T20:59:40Z,OK,FAIL,FAIL,OK,OK,OK,",                        # ep2 right before gap -> unbounded_end (day)
        # 300-second monitoring gap here (must split ep2 and ep3!)
        "2026-01-15T21:04:40Z,OK,FAIL,FAIL,FAIL,OK,FAIL,UntrustedRoot",       # ep3 right after gap -> unbounded_start (night!) + MS cert fail
        "2026-01-15T21:04:50Z,OK,OK,OK,OK,OK,OK,",                            # healthy after ep3 (night)
        "2026-01-15T21:05:00Z,OK,OK,OK,OK,OK,OK,",                            # night
    ]
    (p1 / "RestaurantWatch-Live Samples.csv").write_text("\n".join(part1_rows) + "\n", encoding="utf-8")

    # Part-2: Summer CEST (+02:00) timestamp check:
    # 2026-07-15T20:15:00Z = 22:15:00+02:00 (night in Sarajevo!)
    part2_rows = [
        "TimestampUTC,ExtA_198_51_100_10_OK,ExtB_203_0_113_10_OK",
        "2026-07-15T20:15:00Z,OK,OK",
        "2026-07-15T20:15:10Z,OK,OK",
    ]
    (p2 / "RestaurantWatch-Live Samples.csv").write_text("\n".join(part2_rows) + "\n", encoding="utf-8")

    db_path = tmp_path / "wide.db"
    import_recordings(root, db_path)
    s = summary(db_path)
    json.dumps(s, allow_nan=False)

    # Check gap detection
    assert s["gaps"]["status"] == "ok"
    assert s["gaps"]["files_evaluated"] == 1
    assert s["gaps"]["files_insufficient_data"] == 1  # Part-2 has only 1 interval
    assert s["gaps"]["intra_file_gap_count"] == 1
    assert s["gaps"]["intra_file_gaps"][0]["duration_seconds"] == 300.0
    assert len(s["gaps"]["inter_file_boundaries"]) == 1

    # Check simultaneous external failure episodes & bounds
    sim = s["simultaneous_external_failures"]
    assert sim["status"] == "ok"
    assert sim["simultaneous_failure_snapshots"] == 4
    assert sim["episode_count"] == 3  # ep1 (bounded), ep2 (pre-gap), ep3 (post-gap)
    assert sim["bounded_episode_count"] == 1
    assert sim["unbounded_episode_count"] == 2

    ep1, ep2, ep3 = sim["episodes"]
    assert ep1["sample_count"] == 2
    assert ep1["min_duration_seconds"] == 10.0
    assert ep1["max_duration_seconds"] == 30.0
    assert ep1["bounded"] is True

    assert ep2["sample_count"] == 1
    assert ep2["min_duration_seconds"] == 0.0
    assert ep2["max_duration_seconds"] is None
    assert ep2["unbounded_end"] is True
    assert ep2["unbounded_start"] is False

    assert ep3["sample_count"] == 1
    assert ep3["min_duration_seconds"] == 0.0
    assert ep3["max_duration_seconds"] is None
    assert ep3["unbounded_start"] is True
    assert ep3["unbounded_end"] is False

    # Check DNS breakdown
    dns = s["dns"]
    assert dns["router_dns"]["failures"] == 3
    assert dns["independent_dns"]["failures"] == 2
    assert dns["comparison"]["co_observed_snapshots"] == 9
    assert dns["comparison"]["both_ok"] == 5
    assert dns["comparison"]["router_only_failed"] == 2
    assert dns["comparison"]["independent_only_failed"] == 1
    assert dns["comparison"]["both_failed"] == 1

    # Check Microsoft cert validation vs other MS failure
    ms = s["microsoft_certificate_validation"]
    assert ms["microsoft_cert_validation_failures"] == 2
    assert ms["microsoft_other_or_unspecified_failures"] == 1
    assert ms["microsoft_success"] == 6

    # Check Sarajevo Daytime vs Night (incl. summer CEST 20:15Z -> 22:15+02:00 = night)
    dn = s["daytime_vs_night"]
    assert dn["both_periods_observed"] is True
    assert dn["daytime"]["rows"] == 6
    assert dn["night"]["rows"] == 5  # 3 from Part-1 night + 2 from Part-2 CEST night
    assert dn["daytime"]["simultaneous_external_failure_snapshots"] == 3
    assert dn["night"]["simultaneous_external_failure_snapshots"] == 1
    assert dn["daytime"]["microsoft_cert_failures"] == 1
    assert dn["night"]["microsoft_cert_failures"] == 1


def test_long_format_sequential_sweeps_and_extra_columns(tmp_path: pathlib.Path) -> None:
    csv_path = tmp_path / "long_samples.csv"
    # Sequential probes 1s apart within 30s sweeps
    lines = [
        "Timestamp,Kind,Target,Resolver,Outcome,LatencyMs,Error,CustomTag",
        # Sweep 1 (09:00:00 - 09:00:02): healthy
        "15.03.2026. 09:00:00,tcp,198.51.100.1,,SUCCESS,14.2,,tagA",
        "15.03.2026. 09:00:01,tcp,203.0.113.1,,SUCCESS,18.4,,tagB",
        "15.03.2026. 09:00:02,dns,example.test,192.168.1.1,SUCCESS,3.1,,tagC",
        # Sweep 2 (09:00:30 - 09:00:32): simultaneous external failure + router DNS ok + MS cert fail
        "15.03.2026. 09:00:30,tcp,198.51.100.1,,TIMEOUT,,timed out,tagD",
        "15.03.2026. 09:00:31,https,https://www.msftconnecttest.com/connecttest.txt,,TLS_FAILURE,,CERTIFICATE_VERIFY_FAILED,tagE",
        "15.03.2026. 09:00:32,dns,example.test,192.168.1.1,SUCCESS,2.8,,tagF",
        # Sweep 3 (09:01:00 - 09:01:02): healthy
        "15.03.2026. 09:01:00,tcp,198.51.100.1,,SUCCESS,13.9,,tagG",
        "15.03.2026. 09:01:01,https,https://www.msftconnecttest.com/connecttest.txt,,SUCCESS,42.0,,tagH",
        # Sweep 4-6 to establish cadence
        "15.03.2026. 09:01:30,tcp,198.51.100.1,,SUCCESS,14.0,,tagI",
        "15.03.2026. 09:02:00,tcp,198.51.100.1,,SUCCESS,14.1,,tagJ",
        "15.03.2026. 09:02:30,tcp,198.51.100.1,,SUCCESS,14.2,,tagK",
        "15.03.2026. 09:03:00,tcp,198.51.100.1,,SUCCESS,14.3,,tagL",
    ]
    csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    db_path = tmp_path / "long.db"
    res = import_recordings(csv_path, db_path)
    assert res["rows_imported"] == 12
    assert res["measurements_imported"] == 12

    s = summary(db_path)
    json.dumps(s, allow_nan=False)
    assert s["inventory"]["files"][0]["layout"] == "long"
    assert s["simultaneous_external_failures"]["status"] == "ok"
    assert s["simultaneous_external_failures"]["simultaneous_failure_snapshots"] == 1
    assert s["simultaneous_external_failures"]["episode_count"] == 1
    assert s["microsoft_certificate_validation"]["microsoft_cert_validation_failures"] == 1

    # Verify arbitrary extra column was preserved in legacy_raw_rows
    conn = sqlite3.connect(str(db_path))
    raw_first = json.loads(conn.execute("SELECT raw_json FROM legacy_raw_rows ORDER BY id ASC LIMIT 1").fetchone()[0])
    conn.close()
    assert raw_first["CustomTag"] == "tagA"


def test_ambiguous_columns_dns_dates_and_insufficient_data_not_guessed(tmp_path: pathlib.Path) -> None:
    csv_path = tmp_path / "ambiguous.csv"
    # All slash dates <= 12 -> day/month order is genuinely ambiguous!
    # MysteryMetric and CheckX are ambiguous columns; BareDNS_OK does not specify router vs independent!
    # External_198_51_100_1_OK is only 1 external target -> simultaneous external failures must be insufficient_data!
    lines = [
        "Timestamp,External_198_51_100_1_OK,BareDNS_OK,MysteryMetric,CheckX_Status",
        "03/04/2026 10:00:00,OK,FAIL,42,BAD",
        "04/05/2026 10:01:00,,FAIL,0,WEIRD",
        "05/06/2026 10:02:00,FAIL,OK,7,OK",
    ]
    csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    db_path = tmp_path / "ambig.db"
    import_recordings(csv_path, db_path)
    s = summary(db_path)
    json.dumps(s, allow_nan=False)

    # Ambiguous slash dates must NOT be guessed
    assert s["time_range"]["ambiguous_timestamp_rows"] == 3
    assert s["time_range"]["first_utc_ms"] is None

    # Simultaneous external failures & gaps must report insufficient_data
    assert s["simultaneous_external_failures"]["status"] == "insufficient_data"
    assert s["gaps"]["status"] == "insufficient_data"

    # BareDNS_OK must go to unclassified_dns, NOT router_dns or independent_dns
    assert s["dns"]["router_dns"]["total"] == 0
    assert s["dns"]["independent_dns"]["total"] == 0
    assert s["dns"]["unclassified_dns"]["total"] == 3
    assert s["dns"]["unclassified_dns"]["failures"] == 2

    # Uncertainties must explicitly document ambiguous columns, date order, and DNS role
    cats = {u["category"] for u in s["uncertainties"]}
    assert "ambiguous_column" in cats
    assert "ambiguous_date_order" in cats
    assert "ambiguous_dns_role" in cats


def test_encodings_powershell_type_headers_repeated_headers_and_malformed_rows(tmp_path: pathlib.Path) -> None:
    root = tmp_path / "messy"
    root.mkdir()

    # 1. UTF-8-BOM + PowerShell #TYPE header + repeated header + malformed timestamp + ragged rows + missing cells
    p_bom = root / "Network-B" / "Part-01"
    p_bom.mkdir(parents=True)
    bom_content = (
        "#TYPE System.Management.Automation.PSCustomObject\n"
        "Timestamp,ExtA_198_51_100_1_OK,ExtB_203_0_113_1_OK,Notes\n"
        "2026-05-01 12:00:00,OK,OK,first\n"
        "Timestamp,ExtA_198_51_100_1_OK,ExtB_203_0_113_1_OK,Notes\n"  # repeated header
        "NOT_A_DATE,FAIL,FAIL,bad ts\n"                                # malformed timestamp
        "single_corrupt_blob_without_commas\n"                         # malformed single field
        "2026-05-01 12:00:10,OK,,short_missing_cell\n"                 # empty cell = absent, NOT failure!
        "2026-05-01 12:00:20,OK,OK,extra,unexpected_extra_col\n"       # ragged extra column
    )
    (p_bom / "RestaurantWatch-Live Samples.csv").write_bytes(b"\xef\xbb\xbf" + bom_content.encode("utf-8"))

    # 2. UTF-16LE with BOM + semicolon delimiter + regional DMY slash disambiguated (15/05/2026)
    p_u16 = root / "Network-B" / "Part-02"
    p_u16.mkdir(parents=True)
    u16_content = (
        "Timestamp;ExtA_198_51_100_1_OK;ExtB_203_0_113_1_OK;Microsoft_Cert_OK\n"
        "15/05/2026 14:00:00;OK;OK;True\n"
        "03/05/2026 14:00:10;OK;OK;False\n"  # Disambiguated DMY -> May 3, 2026!
    )
    (p_u16 / "RestaurantWatch-Live Samples.csv").write_bytes(u16_content.encode("utf-16"))

    # 3. CP1250 (Bosnian Latin diacritics) in Events.txt and CSV
    p_cp = root / "Network-B" / "Part-03"
    p_cp.mkdir(parents=True)
    cp_events = "15.05.2026. 14:05:00 [WARN] Bežična veza oslabila — provjera čćžšđČĆŽŠĐ\n"
    (p_cp / "Events.txt").write_bytes(cp_events.encode("cp1250"))

    db_path = tmp_path / "messy.db"
    res = import_recordings(root, db_path)
    assert res["files_imported"] == 3
    assert res["malformed_rows"] == 2  # bad ts + single corrupt blob
    assert res["rows_imported"] == 5   # 3 valid in Part-01 + 2 valid in Part-02
    assert res["log_entries_imported"] == 1

    s = summary(db_path)
    json.dumps(s, allow_nan=False)
    assert s["measurements"]["csv_rows_malformed"] == 2
    assert s["measurements"]["csv_rows_valid"] == 5
    # Empty cell in Part-01 must NOT be counted as failure; only Microsoft_Cert_OK=False in Part-02 failed
    assert s["measurements"]["probe_observations_failure"] == 1
    assert s["microsoft_certificate_validation"]["microsoft_cert_validation_failures"] == 1

    # Verify Part-01 repeated header was skipped cleanly and Part-02 date order was disambiguated as DMY
    file_by_key = {f["logical_key"]: f for f in s["inventory"]["files"]}
    assert file_by_key["Network-B/Part-01/RestaurantWatch-Live Samples.csv"]["repeated_headers"] == 1
    assert file_by_key["Network-B/Part-02/RestaurantWatch-Live Samples.csv"]["date_order"] == "dmy"
    assert file_by_key["Network-B/Part-02/RestaurantWatch-Live Samples.csv"]["delimiter"] == ";"
    assert file_by_key["Network-B/Part-03/Events.txt"]["encoding"] == "cp1250"


def test_regional_mdy_ampm_and_split_date_time_columns(tmp_path: pathlib.Path) -> None:
    csv_path = tmp_path / "split_dt.csv"
    lines = [
        "Date,Time,ExtA_198_51_100_1_OK,ExtB_203_0_113_1_OK",
        "03/15/2026,02:30:00 PM,OK,OK",
        "03/15/2026,11:15:00 PM,FAIL,FAIL",
    ]
    csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    db_path = tmp_path / "split_dt.db"
    res = import_recordings(csv_path, db_path)
    assert res["rows_imported"] == 2

    s = summary(db_path)
    json.dumps(s, allow_nan=False)
    assert s["inventory"]["files"][0]["date_order"] == "mdy"
    assert s["daytime_vs_night"]["daytime"]["rows"] == 1  # 14:30 Sarajevo
    assert s["daytime_vs_night"]["night"]["rows"] == 1    # 23:15 Sarajevo
    assert s["daytime_vs_night"]["night"]["simultaneous_external_failure_snapshots"] == 1


def test_edge_cases_dst_latency_only_http_codes_non_ms_cert_and_missing_source(tmp_path: pathlib.Path) -> None:
    # 1. Missing source raises FileNotFoundError
    db_missing_src = tmp_path / "missing_src.db"
    with pytest.raises(FileNotFoundError):
        import_recordings(tmp_path / "nonexistent_malik_folder", db_missing_src)
    assert not db_missing_src.exists()

    # 2. Direct WiFi-private.txt import is strictly refused/skipped without reading
    priv = tmp_path / "WiFi-private.txt"
    priv.write_text("Key Content : NEVER_READ_ME_9999\n", encoding="utf-8")
    db_priv = tmp_path / "priv_only.db"
    r_priv = import_recordings(priv, db_priv)
    assert r_priv["files_imported"] == 0
    assert r_priv["files_skipped_sensitive"] == 1
    assert b"NEVER_READ_ME_9999" not in db_priv.read_bytes()
    s_priv = summary(db_priv)
    assert s_priv["status"] == "empty"
    assert s_priv["inventory"]["files_skipped_sensitive"] == 1
    assert s_priv["simultaneous_external_failures"]["status"] == "insufficient_data"

    # 3. DST fall-back overlap hour in Europe/Sarajevo + single-cell latency + 1/0 booleans + HTTP codes + non-MS cert failure
    # 2026-10-25 02:30:00 is inside Europe/Sarajevo DST fall-back overlap hour (02:00-03:00 occurs twice)
    csv_path = tmp_path / "edge.csv"
    lines = [
        "Timestamp,Ping_198_51_100_1,ExtB_203_0_113_1_OK,Microsoft_HTTPS_Status,SomeExternal_example_com_Error",
        "2026-10-25 02:30:00,14.5 ms,1,204,",
        "2026-10-25 10:00:00,0,1,200,",
        "2026-10-25 10:00:10,TIMEOUT,0,503,X509_CERT_EXPIRED",
    ]
    csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    db_edge = tmp_path / "edge.db"
    import_recordings(csv_path, db_edge)

    # Verify summary() is strictly read-only on db_edge
    before_db = (db_edge.stat().st_size, hashlib.sha256(db_edge.read_bytes()).hexdigest())
    s = summary(db_edge)
    after_db = (db_edge.stat().st_size, hashlib.sha256(db_edge.read_bytes()).hexdigest())
    assert before_db == after_db
    json.dumps(s, allow_nan=False)

    # DST overlap hour flagged as ambiguous timestamp warning
    assert s["time_range"]["ambiguous_timestamp_rows"] == 1
    assert any(u["category"] == "dst_timestamp_warning" for u in s["uncertainties"])

    # Zero latency in single-cell column treated as AMBIGUOUS (not failure, not success)
    assert s["measurements"]["probe_observations_unknown_or_ambiguous"] == 1

    # Non-Microsoft cert failure kept separate from Microsoft cert failures
    ms = s["microsoft_certificate_validation"]
    assert ms["microsoft_cert_validation_failures"] == 0
    assert ms["microsoft_other_or_unspecified_failures"] == 1  # HTTP 503 without cert error
    assert ms["non_microsoft_or_unspecified_cert_failures"] == 1


def test_daytime_only_note_and_corrupt_bytes_with_nuls(tmp_path: pathlib.Path) -> None:
    csv_path = tmp_path / "corrupt_daytime.csv"
    raw = (
        b"Timestamp,ExtA_198_51_100_1_OK,ExtB_203_0_113_1_OK,Notes\n"
        b"2026-06-10 12:00:00,OK,OK,clean\x00nul\n"
        b"2026-06-10 12:00:10,OK,OK,badbytes_\x81\x8d\x90_here\n"
    )
    csv_path.write_bytes(raw)
    db_path = tmp_path / "corrupt.db"
    res = import_recordings(csv_path, db_path)
    assert res["rows_imported"] == 2

    s = summary(db_path)
    json.dumps(s, allow_nan=False)
    assert s["inventory"]["files"][0]["encoding"] == "utf-8-replace"
    assert s["daytime_vs_night"]["both_periods_observed"] is False
    assert s["daytime_vs_night"]["night"]["probe_observations"] == 0
    assert s["daytime_vs_night"]["note"] is not None
    assert "night" in s["daytime_vs_night"]["note"].lower()
    assert any(u["category"] == "encoding_fallback" for u in s["uncertainties"])

