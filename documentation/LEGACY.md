# Legacy Wireless Recordings Importer & Analytics

**Primary Label:** `LEGACY — WIRELESS MEASUREMENTS`  
**Secondary Label (Bosnian Latin, ijekavian):** `NASLIJEĐENO — BEŽIČNA MJERENJA`  
**Module:** `app/legacy.py`  
**Tests:** `tests/test_legacy.py`

---

## 1. Purpose and Separation Policy

`app/legacy.py` provides a read-only, idempotent importer and independent recalculation engine for historical wireless (Wi-Fi) recordings (such as `RestaurantWatch-Live Samples.csv`, `Events.txt`, and `Incidents.txt` stored under `Network-*/Part-*` folders, or standalone CSV exports).

Strict isolation rules enforced in code:

1. **Always Separate SQLite Storage:** Legacy data is written exclusively to a dedicated legacy SQLite file (`destination`). If `destination` already exists and contains non-legacy tables (any table without the `legacy_` prefix or missing `legacy_meta`), `import_recordings()` raises `ValueError` and refuses to mix legacy data with live VERA NOC storage.
2. **Always Labeled:** The database metadata, every `import_recordings()` return dictionary, and every `summary()` return dictionary explicitly include `"label": "LEGACY — WIRELESS MEASUREMENTS"`, `"is_legacy": True`, and `"measurement_medium": "wireless_legacy"`.
3. **Read-Only on Originals:** Source files and directories are never modified, renamed, moved, or deleted. Symlinks are not followed during directory traversal.
4. **Zero Credentials or Private Wi-Fi Secrets:** Files matching sensitive patterns — including `WiFi-private.txt` (case-insensitive), credential/password/token/secret files, `.env*`, and key files (`.key`, `.pem`, `.pfx`, `.p12`, `.ppk`, `.kdbx`, `.jks`) — are excluded **before opening or reading a single byte**. Sensitive CSV columns (`password`, `psk`, `passphrase`, `secret`, `token`, `key_content`, etc.) and inline credential patterns in free text (`Key Content : ...`, `password=...`, `token=...`, `Bearer ...`, `https://user:pass@host`) are redacted before storage.
5. **No Pre-Baked Findings:** Every statistic in `summary()` is recalculated directly from raw imported records stored in the legacy SQLite database. No previous historical counts or figures are hardcoded.

---

## 2. Public API

```python
from pathlib import Path
from app.legacy import LEGACY_LABEL, import_recordings, summary
```

### `import_recordings(source: pathlib.Path, destination: pathlib.Path) -> dict`

- **`source`**: Path to a single CSV/log file or a directory tree (e.g., containing `Network-*/Part-*` folders with `RestaurantWatch-Live Samples.csv`, `Events.txt`, and `Incidents.txt`). Raises `FileNotFoundError` if `source` does not exist.
- **`destination`**: Path to the separate legacy SQLite file managed by `app/legacy.py`. Parent directories are created as needed.
- **Returns**: JSON-safe dictionary containing `label`, `status`, `source_kind`, `source_name`, `destination`, file counters (`files_discovered`, `files_imported`, `files_skipped_duplicate`, `files_skipped_sensitive`, `files_skipped_unsupported`), row/measurement/log counts, per-file import details, skipped file details, and `warnings`.

### `summary(destination: pathlib.Path) -> dict`

- Opens `destination` strictly **read-only** (`?mode=ro` SQLite URI).
- If `destination` does not exist, returns a clean JSON-safe dictionary with `"exists": False`, `"status": "not_found"`, and `"label": "LEGACY — WIRELESS MEASUREMENTS"` without creating any file.
- Computes all historical counts and analytical sections independently from the raw database tables and returns a JSON-safe, UI-ready dictionary with human-readable keys and `Europe/Sarajevo` formatted timestamps alongside UTC Unix milliseconds.

---

## 3. Fingerprinting & Idempotency

Idempotency is enforced at two levels:

1. **File-Level Content Fingerprint (`legacy_files.file_sha256`):** Computed as SHA-256 over the raw source bytes. Re-importing the same folder, importing a standalone CSV and later its parent directory, or importing an identical backup copy at another path produces zero duplicates (`files_skipped_duplicate`).
2. **Row/Entry-Level Fingerprint (`row_fingerprint`, `measurement_fingerprint`, `entry_fingerprint`):** Computed from `(logical_key, line_no, sha256(redacted_row_json))`. If a recording file has new rows appended and is re-imported from the same logical path, unchanged prior lines are skipped while newly appended lines are imported seamlessly and grouped under the same `logical_key` series for continuous cadence/episode calculations.

---

## 4. Parsing Robustness

### Encodings & CSV Quirks
- Auto-detects `utf-16` (LE/BE, with or without BOM), `utf-8-sig` (UTF-8 BOM), `utf-8`, `cp1250` (Central European / Bosnian Latin `čćžšđČĆŽŠĐ`), `cp1252`, and falls back to `utf-8` with replacement characters (`utf-8-replace`) when corrupted bytes occur (recording an `encoding_fallback` uncertainty).
- Strips embedded NUL bytes (`\x00`) with an explicit warning.
- Automatically skips PowerShell `Export-Csv` `#TYPE ...` preamble lines and mid-file repeated header rows (tracked in `repeated_headers`).
- Auto-detects delimiters among `,`, `;`, `\t`, and `|` by column-count consistency rather than fragile sniffer heuristics.
- Preserves arbitrary extra columns and ragged trailing cells in `legacy_raw_rows.raw_json` (after secret redaction). Missing cells in short rows are treated as absent (`UNKNOWN`), never as failures.
- Malformed rows (unparseable non-ambiguous timestamps, broken CSV lines, single-blob mismatches) are logged in `legacy_malformed_rows` without aborting the import.

### Wide and Long CSV Layouts
- **Long (tidy) format:** Detected when a target/probe column and an outcome/latency/error column exist. Each row yields one normalized probe observation in `legacy_measurements`.
- **Wide (snapshot-per-row) format:** Detected when multiple target-specific columns exist (either grouped by prefix + suffix such as `RouterDNS_192_168_1_1_OK` / `_Ms` / `_Error` / `_Cert`, or single-cell probe columns such as `Ping 198.51.100.1`). CamelCase/PascalCase compound headers (`RouterDNS`, `PublicDNS`, `MicrosoftHTTPS`) are split safely for semantic matching.
- **Ambiguous columns:** Any column whose header cannot be reliably mapped to a known probe target/role or known metadata field is classified as `ambiguous`, recorded in `legacy_uncertainties`, preserved raw in `raw_json`, and **excluded from definitive failure metrics** rather than guessed.

### Timestamps and `Europe/Sarajevo` Timezone
- Supports ISO 8601 (`YYYY-MM-DD[T ]HH:MM:SS[.fff][Z|±HH:MM]`), Bosnian/European dot dates (`DD.MM.YYYY[.] HH:MM[:SS]`), slash/dash regional variants (`DD/MM/YYYY`, `MM/DD/YYYY` with optional `AM`/`PM`), split `Date` + `Time` columns, and explicit epoch columns.
- **No Guessing on Slash/Dash Date Order:** All slash/dash timestamps in a file are pre-scanned. If any date proves `first > 12` (unambiguous DMY) or `second > 12` (unambiguous MDY), that order is applied consistently. If all dates have both components `<= 12` and distinct (or conflicting), rows are marked `timestamp_ambiguous = 1` and excluded from time-series metrics with an `ambiguous_date_order` uncertainty.
- **Timezone Resolution:** Explicit offsets/`Z`/`UTC`/`CET`/`CEST` and UTC-labeled headers map directly to UTC. Naive local timestamps are interpreted in `ZoneInfo("Europe/Sarajevo")`, with explicit `assumed_sarajevo` provenance and DST fall-back/spring-forward anomaly flagging (`dst_timestamp_warning`).

---

## 5. Legacy SQLite Schema (Version 1)

All tables reside exclusively in the separate legacy database and share the `legacy_` prefix:

| Table | Purpose |
|---|---|
| `legacy_meta` | Key-value identity (`schema_version`, `label`, `label_bs`, `is_legacy`, `measurement_medium`, `timezone_display`, timestamps). |
| `legacy_import_runs` | Audit log of each `import_recordings()` invocation (counts, source fingerprint, warnings). |
| `legacy_files` | Imported file catalog keyed by `file_sha256` (`logical_key`, `file_role`, `network_label`, `part_label`, encoding, delimiter, layout, date order, sanitized headers/column map, valid/malformed/repeated-header counts, UTC ms span). |
| `legacy_skipped_files` | Deduplicated record of skipped files (`sensitive_file_excluded`, `unsupported_file_type`, `unreadable_file`). Sensitive files are recorded by logical key/reason only, never read. |
| `legacy_raw_rows` | Lossless redacted JSON per valid CSV row (`row_fingerprint`, UTC ms, Sarajevo ISO timestamp, timezone source, ambiguity flag, `raw_json`). |
| `legacy_measurements` | Normalized probe observations (`measurement_fingerprint`, UTC ms, Sarajevo ISO/hour/`day_period`, `probe_key`, `target`, `probe_kind`, `scope`, `dns_role`, `is_microsoft_target`, `outcome`, `is_success` (`1`/`0`/`NULL`), `is_cert_failure`, `is_microsoft_cert_failure`, `latency_ms`, redacted `error_text`, `uncertainty_reason`). |
| `legacy_malformed_rows` | Redacted diagnostic entries for malformed CSV rows (`line_no`, `reason`, truncated redacted `raw_preview`). |
| `legacy_log_entries` | Parsed, redacted entries from `Events.txt` and `Incidents.txt` (`log_kind`, line range, parsed timestamp if present, `severity`, keyword flags for Microsoft cert / DNS / external outage mentions, `redacted_text`). Kept strictly separate from CSV probe measurements. |
| `legacy_uncertainties` | Deduplicated catalog of ambiguities, redactions, encoding fallbacks, and timezone assumptions (`category`, `file_id`, `column_name`, `message`, `count`). |

---

## 6. Independent Recalculation Rules

All analytics in `summary(destination)` are computed on demand from the SQLite tables:

1. **Historical Measurement Counts:** Separately reports valid CSV rows (`csv_rows_valid`), malformed rows (`csv_rows_malformed`), and normalized probe observations (`probe_observations_total`, split into `success`, `failure`, and `unknown_or_ambiguous`, plus breakdowns by `scope`, `probe_kind`, and `network`/`part`).
2. **Simultaneous External Failures & Episodes with Duration Bounds:**
   - Requires at least 2 distinct identifiable `scope = "external"` targets with valid timestamps; otherwise returns `status = "insufficient_data"`.
   - Wide rows group by exact timestamp; sequential long-format rows use an adaptive sweep window (`min(5000 ms, 25% of per-target median cadence)` when cadence `>= 4 s`) without allowing the same target twice in one sweep.
   - A snapshot is a simultaneous external failure when `>= 2` external targets have definitive failure (`is_success = 0`) in that snapshot. Also tracks `all_external_failed_snapshots`.
   - Consecutive failing snapshots form an episode **only when not separated by an intra-file monitoring gap**. Episodes are **never bridged across a gap**.
   - **Duration Bounds:**
     - `min_duration_seconds = (end_utc_ms - start_utc_ms) / 1000.0` (0.0 for a single-sample episode).
     - `max_duration_seconds = (right_healthy_ts - left_healthy_ts) / 1000.0` **only when** both immediately adjacent healthy multi-target snapshots exist within the gap threshold (`bounded = True`). Otherwise `max_duration_seconds = None` with `unbounded_start` / `unbounded_end` explicitly set.
3. **Router DNS vs Independent DNS Failures:**
   - `router_dns`: DNS probes targeting router/gateway/local keywords or RFC 1918 / link-local IPs.
   - `independent_dns`: DNS probes targeting public/independent resolver keywords or global public IPs.
   - `unclassified_dns`: DNS probes lacking clear resolver identity (e.g., bare `DNS_OK` or loopback stub); never guessed into router or independent counts.
   - Includes a co-observed snapshot matrix (`both_ok`, `router_only_failed`, `independent_only_failed`, `both_failed`) when both roles were measured at the same timestamp.
4. **Microsoft Certificate Validation Failures:**
   - Counted in `microsoft_cert_validation_failures` only when the target is explicitly Microsoft-related **and** either the error/status explicitly reports a TLS/certificate validation error (excluding positive phrases like `Cert: OK`) or the probe column itself explicitly tests certificate validation.
   - Generic Microsoft failures without certificate error detail (e.g., `Timeout`, HTTP `503`) are tracked separately under `microsoft_other_or_unspecified_failures`.
   - Certificate failures on non-Microsoft or unspecified targets are tracked under `non_microsoft_or_unspecified_cert_failures`.
   - Mentions in `Events.txt` and `Incidents.txt` are reported separately under `log_mentions` and never conflated with CSV probe counts.
5. **Daytime vs Night (`Europe/Sarajevo`):**
   - **Daytime:** `06:00–21:59` local Sarajevo time (CET `+01:00` / CEST `+02:00` handled via `zoneinfo.ZoneInfo("Europe/Sarajevo")`).
   - **Night:** `22:00–05:59` local Sarajevo time.
   - Explicitly flags `both_periods_observed` and emits a note if one period has zero observations so absence is never mistaken for health or outage.
6. **Monitoring Gaps:**
   - Evaluated per logical CSV recording series **only when at least 5 positive timestamp intervals exist**; otherwise that series is marked `insufficient_data`.
   - Expected cadence is the median positive interval (`median_interval_seconds`); an intra-file gap is flagged when `delta > max(3.0 * median_interval_seconds, 10.0)`.
   - Inter-file boundaries (time between separate parts/files) are reported separately under `inter_file_boundaries`.
   - Gaps are strictly labeled as unobserved intervals and never counted as outages.

---

## 7. Known Limitations

1. **Wireless Confounding:** Historical recordings were captured over Wi-Fi. Simultaneous external failures in wireless recordings cannot by themselves distinguish upstream ISP outages from local Wi-Fi link drops unless corroborated by local gateway reachability and/or live wired Ethernet monitoring.
2. **Discrete Sampling Uncertainty:** Polling scripts observe connectivity only at sample instants. Outage episodes therefore carry `[min, max]` duration bounds, and episodes touching a file start, file end, or monitoring gap cannot have a finite upper duration bound.
3. **Header-Dependent Semantics:** Legacy CSV formats vary across script versions. Unrecognized or ambiguous column names, ambiguous slash/dash dates, zero-latency cells without status columns, and unspecified DNS resolvers are intentionally excluded from definitive counts and surfaced under `uncertainties` rather than guessed.
4. **Heuristic Text Log Parsing:** `Events.txt` and `Incidents.txt` are semi-structured free text; keyword tagging (`mentions_microsoft_cert`, `mentions_dns`, `mentions_external_outage`) is auxiliary context and never treated as primary probe telemetry.
5. **DST Fall-Back Ambiguity:** Naive local timestamps occurring during the autumn Europe/Sarajevo clock change (`02:00–03:00`) are inherently ambiguous without an explicit UTC offset; `fold=0` is applied deterministically and the row is flagged in `uncertainties`.
6. **Existing Historical Folders Not Bundled:** No real historical recording folders exist in the repository; all verification tests run offline on synthetic temporary fixtures.
