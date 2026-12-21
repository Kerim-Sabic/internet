# VERA NOC reports

Local, private, offline reports in English and Bosnian (Latin script, ijekavian).
Code: `app/reports/`. Tests: `tests/test_reports.py` (+ `tests/test_reports_support.py`, mock DB and traps).

Nothing is sent anywhere. `generate()` writes one file into the folder it is given and returns its
path. Sharing a file is always a separate, manual step by the user.

## API

```python
from app.reports import generate
path = generate(db, output_dir, start_ms, end_ms, *, report="management", fmt="pdf",
                language="en", site="Vera Italia", record_id=None,
                trading_hours=None, now_ms=None)          # -> pathlib.Path
```

| argument | values |
|---|---|
| `report` | `management`, `technical`, `hourly`, `weekly`, `incident`, `isp`, `intervention`, `staff` |
| `fmt` | `pdf`, `html` (private, human-readable) · `csv`, `json`, `zip` (sanitized) |
| `language` | `en`, `bs` |
| `record_id` | incident id (`incident`) or change-record id (`intervention`); otherwise all in range |
| `trading_hours` | `(open, close)` local hours; default `app.settings.DEFAULTS` (12–21) |
| `now_ms` | for tests / reproducible output; defaults to the clock |

`start_ms`/`end_ms` are UTC Unix ms, half-open, at most 400 days. Invalid arguments raise
`app.reports.ReportError`; a privacy-guard hit raises `app.reports.SanitizeError` and leaves no file.
Files are written to `*.part` and renamed, so a crash never leaves a half file under the final name.

File names carry no site or device name:
`vera-noc_<report>_<lang>_<YYYYmmdd-HHMM>_<YYYYmmdd-HHMM>_<private|sanitized>.<fmt>` (local times).

Only the board's storage contract is used: `db.rollups()`, `db.iter_samples()` (or `db.samples()`),
`db.records()`. No SQL, no other schema. Verified against the real `app.storage.Database` in a
temporary directory (`test_integration_with_real_storage`).

## Reports

| report | content |
|---|---|
| management | Page 1: headline, KPI tiles (Internet availability per connection, measurement coverage, confirmed downtime incl. trading hours, incidents/open), availability timeline with staff-report markers, operational impact, recommended actions. Page 2: incidents, interruptions, limitations, method. |
| technical | Wired vs wireless comparison (availability, coverage, downtime, not measured, trading-hours downtime, gateway latency/loss, direct TCP, DNS, HTTPS, p50/p95, link speed, adapter error increase, site service or both-down), timeline, hourly latency chart, checks by type per connection, interruptions with evidence, Wi-Fi radio, switch/router, Windows events, monitoring health and gaps, incidents, limitations. |
| hourly / weekly | KPI tiles, timeline, downtime bars per hour/day, per-hour (max 8 days) / per-day table, latency chart (hourly), weekday×hour downtime heat map (weekly), actions, incidents. |
| incident | One incident (`record_id`) or all in range: facts, ±30 min timeline, evidence and missing evidence as recorded, action, related interruptions, Windows events (±10 min), staff reports and changes (±30 min). |
| isp | Factual request for investigation. Only interruptions where the **local gateway answered** while **≥2 independent baseline destinations failed** (and none answered) are listed, with local time + UTC offset, UTC, duration, gateway, independent destinations, DNS, WAN/optical (when a router record/sample exists), other connection. Says explicitly that it does not claim where the fault is. Intervals where the gateway also failed are counted and left out. |
| intervention | Each change record: before vs after over equal windows (≤24 h, never past now): availability, coverage, downtime, gateway latency/loss, TCP and DNS latency per connection. |
| staff | Each staff report vs measurements within **±5 minutes** from individual checks: per connection Internet and gateway state with success counts, exact down spans (`down 13:00:00–13:07:00`), POS/printer checks by role, and gaps (> 2 min without an Internet check, or nothing at all). Plus the list of periods without measurements. |

## Facts, not guesses

* Availability = `up_ms / (up_ms + down_ms)` of the derived `internet`/`multi` quorum rollups per path;
  coverage = `observed_ms / period`. No observation → shown as "not measured", never as up or down.
* Sample classification mirrors `app.storage.summarize`: unknown outcomes, failures of targets
  without a baseline, and unverified tcp/internet/dns/https checks are **unknown**; `LATE_RESPONSE` is
  answered. Same rule for individual-check rescans, so totals and edges agree.
* Interruption edges are rescanned from individual `internet` samples: first failed check to first
  successful check. A gap ends an interval (no assumption that it stayed down). If rescanning is not
  possible the interval is listed "per minute" and the limitation says how many.
* Both connections down: the monitor's site-level `System/service/internet` verdict when recorded,
  otherwise minutes where both paths had a confirmed failure (labelled minute resolution).
* Gateway/device echo loss uses storage's meaning: `loss_n` = echo attempts that answered or timed
  out, `timeouts` = lost ones; loss % = `timeouts / loss_n`.
* Percentiles only for ranges ≤ 6 h (exact, from individual checks). Longer ranges show min/avg/max
  from rollups and say so.
* Every truncation is listed under Limitations.

## Off-site measurements and site verification

* A rollup row with `outside: true` (storage sets it when a check in that minute ran on a
  `WRONG_NETWORK` adapter) is **excluded** from all restaurant figures: that time counts as not
  measured, is reported per connection as "Measured outside the expected site (excluded)"
  (`summary.outside_ms`), and the limitation `outside` states the duration.
* Individual checks with `details.site_state == "WRONG_NETWORK"` are unknown (never failures) for
  interruption edges, evidence and staff windows. An interruption touching off-site minutes or
  off-site checks gets `site = outside` and is **never** an ISP candidate.
* A missing `outside` field is not treated as verification: if any rollup row lacks it, the
  limitation `site_unrecorded` is printed. Evidence intervals record `site` = `confirmed` only when
  every check in the window had `details.site is True`; otherwise `unconfirmed` (or `unknown` at
  minute resolution). The ISP request lists how many intervals lack positive site confirmation.

## Sanitized CSV / JSON / ZIP

`csv` = the report's primary table; `json` = all tables + manifest; `zip` = every table as CSV,
`dataset.json`, `manifest.json` (SHA-256 per file), `README.txt`.

Tables: `summary`, `site`, `incidents`, `interruptions`, `hourly`, `daily`, `targets`, `gaps`,
`events`, `health`, `adapters`, `radio`, `switch`, `router`, `staff`, `changes`, `intervention`,
`excerpt_minutes` (bounded per-minute excerpt ±10 min around interruptions and incidents, ≤ 20 000
rows, flagged in the manifest), `limitations`.

Site and window columns: `summary.outside_ms`, `interruptions.site`
(`confirmed`/`unconfirmed`/`outside`/`unknown`), `staff.reconstructed`, `staff.ethernet_outside`,
`staff.wifi_outside`, `adapters.errors_period` (whole period, from rollups) next to
`adapters.window_start_ms/window_end_ms` for the detail-window values, and `radio` metrics
`*_period` (from rollups) vs `window_start_ms/window_end_ms` (detail window).

Two independent layers:

1. **Fixed schema allowlist** (`export.SCHEMAS`). Each cell is coerced to int, float (finite, 3 dp),
   bool, UTC ms, or a value from a fixed enumeration (connection, check kind, incident domain/status/
   confidence, staff and change categories from `app.settings`, known Windows event providers, link/
   WAN states, limitation codes); anything else becomes `other` or empty. There are **no free-text
   columns**: no notes, titles, evidence, site/device/adapter names, SSID/BSSID, MAC, GUID, addresses,
   URLs or tokens. Nested dicts/lists, NaN/inf, bool-as-int and strings-as-numbers are rejected.
   Targets keep only well-known public resolver literals (1.1.1.1, 8.8.8.8, 9.9.9.9, …); every other
   target becomes a pseudonym like `dns-1`, `device-2`. Incidents get sequence numbers, not ids.
2. **Byte guard** on every produced file: blocks e-mail, MAC (colon, dash, dotted), GUID, hex ids,
   ≥17-digit numbers, IPv4/IPv6 literals outside the allowlist, URLs, UNC/drive paths, secret-like words
   (password, token, ssid, bssid, cookie, …), spreadsheet formula prefixes (`= + @ - | %`, tab/CR), and
   every free-text string and word (≥4 chars) found anywhere in the source records, incidents, events
   and the site name ("taint"). A hit aborts the export with `SanitizeError`.

CSV writer additionally prefixes any string starting with a formula character with `'`.

Tests plant traps in nested record data, sample details and rollups (SSID/BSSID, MACs, private
addresses, e-mail, phone, password, token, formula payloads, `<script>`, serials, GUIDs, device ids,
a Bosnian personal name) and check every file of every report in every sanitized format, plus a test
that simulates a schema bypass and proves the byte guard still stops it.

## Private PDF / HTML

* PDF: reportlab Platypus, A4, print editorial style (white paper, ink text, teal accent; Ethernet
  `#579DFF`, Wi-Fi `#A78BFA`, healthy/warning/critical from the board palette). Segoe UI (regular,
  semibold, bold, italic) and Consolas are loaded from `%WINDIR%\Fonts` and subset-embedded; Bosnian
  glyphs are verified at load. Off Windows it falls back to reportlab's bundled Bitstream Vera.
* Charts are deterministic vector primitives (`charts.py`) rendered identically to PDF drawings and
  inline SVG: availability strip (red = any confirmed failure in the column, pale = partly measured,
  grey = not measured, triangles = staff reports), grouped downtime bars, hourly latency lines with
  gaps, weekday×hour heat map.
* HTML: one self-contained file, no scripts, no external resources (CSP `default-src 'none'`), all
  text escaped, print CSS for A4. Light "paper" design only (no dark theme, by intent for printing).
* These files contain recorded notes and names; they are private and are not sanitized.

## Performance and bounds

`db.iter_samples()` decodes every sample of every minute it covers whatever filter is passed
(≈ 0.16 s per recorded hour on the QA database), so the report never asks for individual checks over
a long period:

* **one** pass over `db.rollups()` for all whole-period figures (memory O(minutes)); counter
  `errors`, Wi-Fi quality `low/high` and per-minute `bssid` changes come from the same pass, so
  adapter error totals and access-point changes still cover the whole period (BSSID is compared in
  memory and never written anywhere);
* **one** detail pass (no kind/path filter) over the whole period when it is ≤ 6 h, otherwise over its
  **last hour**, clearly labelled in tables and limitations: Wi-Fi signal/channels, link speed,
  adapter counter deltas, percentiles (≤ 6 h only) and sampled Windows events (≤ 6 h only);
* Windows events for longer periods come from `db.records("event")` only;
* interruption edges/evidence and staff ±5 min windows: windows are merged, read once without
  filters, reduced to small tuples, and limited by a time budget;
* before/after scans for interventions are cached and shared between the PDF/HTML and the ZIP.

| bound | value |
|---|---|
| individual checks re-read for interruption edges and evidence | 12 h of recording in total, ≤ 2 h per interruption |
| individual checks re-read for staff ±5 min windows | 12 h of recording in total, ≤ 300 reports |
| detail pass | whole period if ≤ 6 h, else last 1 h |
| percentiles | periods ≤ 6 h, ≤ 400 000 values |
| Windows events | ≤ 20 000 |
| records per kind | ≤ 2 000 |
| hourly table rows | 8 days |
| excerpt rows | 20 000 |

Measured on `qa/synthetic-30d/offline-only.db` (30 days, 27.6 M samples, 1.25 M rollup rows,
`tools.benchmark.START` … +30 days): monthly technical PDF 6.8–7.0 s (was 310–377 s), technical ZIP
7.5 s, management PDF 6.6 s, ISP PDF 6.5 s, staff PDF 6.7 s, hourly PDF 6.7 s, weekly HTML 6.5 s.
Of that, ≈ 4 s is `db.rollups()` itself. The test `test_long_range_reads_samples_only_in_bounded_windows`
fails if a month-long report ever asks `iter_samples` for more than 3 h at once.

## Known limitations

* Incident titles/evidence/actions are shown in the language the analysis engine wrote them.
* Router WAN/optical data appear only if `router` records or samples exist; otherwise said so.
* Staff-report times are as entered; the ±5 min window does not correct for clock skew of the person.
* Windows event providers outside the allowlist appear as `other` in sanitized exports.
* Narrow-screen HTML layout has a responsive CSS rule but was only viewed at desktop width.
