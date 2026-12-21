# Analysis (app/analysis/)

Deterministic, bounded streaming incident detection plus time-weighted statistics.
No database, Qt, socket or clock access: the same input rows and `now_ms` values always
give the same output. Owner: investors.

## Public API

```python
from app.analysis import Engine, statistics

engine = Engine(merge_seconds=120, *, stall_seconds=20, unresolved_seconds=300, hold_seconds=0)
updates = engine.feed(rows: list[dict], now_ms: int) -> list[dict]   # upsert each by update["id"]
engine.state() -> dict        # trackers, link state, open incidents, counters (display/diagnostics)
engine.statistics(...)        # same as statistics()

statistics(samples, start_ms, end_ms, *, merge_ms=0, micro_ms=5000, degraded_above_ms=None) -> dict
merge_intervals(intervals, gap_ms=0); subtract_intervals(base, cut); weighted_percentile(pairs, q)
RobustBaseline(alpha=0.05, warmup=20, k=0.5, h=8.0, floor_ms=1.0, rel_floor=0.05)
classify(row) -> "ok" | "late" | "fail" | "unknown"
STATUSES, CONFIDENCES
```

* `rows` are `Sample.to_dict()` rows of one completed batch, any order. Garbage entries are
  skipped; input rows are never mutated.
* `feed` returns only incidents that changed. An ongoing incident is re-emitted when its
  `last_failure_ms` advances (about once per batch). The writer stores each with
  `store_record(conn, "incident", u["start_ms"], u, u["id"])`.
* IDs are `inc-` + 16 hex of SHA-1(finding key, first failure time): stable across runs.

## Incident schema

| Field | Meaning |
|---|---|
| `id`, `title`, `title_bs` | Stable id; English title; Bosnian (ijekavian) title |
| `domain` | internet, wan, gateway, lan, dns, https, wifi, ethernet, device, pos, printer, switch, router, system, monitoring, power |
| `type` | Fine type, e.g. `ethernet_link_loss`, `wifi_link_loss`, `dock_removed`, `wifi_released`, `gateway_unreachable`, `gateway_loss`, `gateway_icmp`, `internet_path`, `internet_loss`, `internet_unverified`, `dual_path_internet` (with `same_gateway_address` bool), `target_refused`, `optical_loss`, `dns_only`, `dns_resolver`, `system_resolver`, `tls`, `application`, `https`, `partial_target`, `pos_unreachable`, `printer_unreachable`, `device_unreachable`, `dhcp`, `no_gateway`, `vpn`, `speed_reduction`, `interface_errors`, `switch_port_errors`, `weak_signal`, `roam_storm`, `latency_shift`, `address_conflict`, `gap`, `stall`, `restart`, `not_recording`, `power`, `clock_step`, `monitor_fault`, `workers_busy`, `computer_load`, `monitor_health`, `port_exhaustion` |
| `status` | `HEALTHY`, `OBSERVING`, `DEGRADED`, `CONFIRMED FAILURE`, `RECOVERING`, `RECOVERED`, `INSUFFICIENT EVIDENCE` (incidents use the last five; trackers use all) |
| `confidence` | `CONFIRMED`, `STRONGLY SUPPORTED`, `PLAUSIBLE`, `WEAK EVIDENCE`, `UNKNOWN` (exact strings, strongest first; `app.analysis.CONFIDENCES`). Never a percentage |
| `paths` | Subset of `Ethernet`, `Wi-Fi`, `System` |
| `evidence`, `contradictions`, `missing`, `alternatives` | Lists of short strings (≤12 each, ≤220 chars) |
| `action`, `next_test` | What to do; what to check next |
| `start_ms` | = first supporting failure (`first_failure_ms`), or onset for warnings |
| `end_ms` | First observation of service returning (`first_recovery_ms`); `None` while open; last failure for interrupted episodes |
| `last_healthy_ms` | Last success before the first failure (onset is after this) |
| `confirmed_ms` | When the confirmation threshold was met (`None` = warning only) |
| `last_failure_ms`, `first_recovery_ms`, `confirmed_recovery_ms` | As named |
| `start_uncertainty_ms`, `end_uncertainty_ms` | `first_failure − last_healthy`, `first_recovery − last_failure` |
| `downtime` | True only if this counts as restaurant downtime (see gates) |
| `downtime_ms`, `downtime_min_ms`, `downtime_max_ms` | Sum over runs of `recovery − first_failure`, bounds `last_failure − first_failure` and `recovery − last_healthy`. 0 unless `downtime` and confirmed. Unknown (gap) time subtracted |
| `observed_failure_ms`, `unknown_ms`, `duration_ms`, `ongoing` | Raw failure span, monitor-gap time inside the episode, episode length |
| `runs` | `[[first_failure, last_failure, recovery or None], …]` (≤33; oldest merged when exceeded, `runs_merged` counts) |
| `interruptions`, `relapses`, `micro` | Number of runs; failures that returned during recovery or within the merge window; `micro` = closed episode shorter than 10 s |
| `interrupted` | Evidence stopped before recovery was observed |
| `merged_into` / `merged_from` | Bookkeeping when a broader cause took over a narrower episode |
| extras | `device`, `role` (devices); `port`, `link` (switch); `gap_reason` (gaps) |

## Evidence gates (what can never become an outage)

* A row is a failure only when its outcome is a network failure (TIMEOUT, CONNECTION_REFUSED,
  NETWORK_UNREACHABLE, HOST_UNREACHABLE, DNS_FAILURE, TLS_FAILURE, UNEXPECTED_RESPONSE),
  it is verified (VERIFIED; gateway/device ICMP may be PARTIALLY_VERIFIED as app.monitor
  downgrades them), and `baseline` is True (the same target succeeded under the current adapter
  identity). Everything else, including `model.UNKNOWN`, `TARGET_UNVERIFIED` and missing rows, is
  unknown time.
* `details.site_state` outside VERIFIED/PARTIALLY_VERIFIED/UNVERIFIED (WRONG_NETWORK, VPN,
  DISCONNECTED …) makes the row unknown. A path whose link reports such a state produces no probe
  incidents at all (link/DHCP/VPN findings still appear).
* `downtime` requires rows with `details.site is True` (site confirmed in Settings). An outage on
  an unconfirmed site is still reported, with `downtime=False`.
* Adapter disconnection counts only after that adapter was seen up in this session. An absent
  adapter (`details.absent`) from the start is never an incident.
* Two paths are compared only when both carry VERIFIED rows with different interface indexes AND
  different source addresses, not the same adapter GUID (when both GUIDs are present), the same
  recorder `session` (when both present) and the same `epoch_ms` (when both present). Without epoch
  fields the two paths' latest failures must be within 1.5 s. Two default routes alone prove
  nothing. The reason a comparison was refused is added to `missing` ("Paths not compared: …").
* CONNECTION_REFUSED is a reply from the destination or a device in between. It is reported per
  destination (`target_refused`, never downtime) and never used, alone or together with unanswered
  probes, to infer an Internet outage: any refusal on the path blocks the aggregate verdict.
* The engine re-checks every non-success recorder quorum row (`kind="internet"`) against the raw
  TCP rows of the same path, session, epoch and generation: it stands only with ≥2 distinct
  unanswered destinations (TIMEOUT, NETWORK_UNREACHABLE, HOST_UNREACHABLE), no reply and no refusal.
  Without epoch fields, raw rows within 1.5 s are used. Otherwise the row is treated as unknown
  (`details.quorum_rejected` says why; `engine.stats["quorum_rejected"]` counts them).
* An adapter generation change or recorder session change resets every probe tracker: failure
  runs, recent losses, latency baseline and the open episode. An incident whose episode was cut
  this way ends as INSUFFICIENT EVIDENCE (`interrupted`), never RECOVERED, and a later failure
  under the new identity opens a new incident (relapse merge requires the same identity, stored
  as `identity`).
* Probe failures while Windows reports port exhaustion drop from CONFIRMED/STRONGLY SUPPORTED to PLAUSIBLE.
* The provider (ISP) is never confirmed at fault. The strongest WAN wording is "shared WAN
  suspected"; `missing` always states that a provider-side fault is not proven.

## Hysteresis (per series tracker, app/analysis/tracker.py)

| Interval | Warning (DEGRADED) | Confirmation | Recovery (RECOVERED) |
|---|---|---|---|
| < 4 s | 2 consecutive verified failures, or 3 in the last 20 | 3 consecutive, span ≥ 1 s | 3 consecutive successes spanning ≥ 3 s (or 3 intervals) |
| ≥ 4 s | as above | 2 consecutive | 2 consecutive successes |

* One failure = OBSERVING; it becomes nothing if successes follow (counted as `blips`).
* A failure during RECOVERING returns to CONFIRMED FAILURE in the same episode (relapse,
  run preserved). A new failure within `merge_seconds` after RECOVERED reopens the same incident.
* Warning-only episodes are kept as RECOVERED incidents with `confirmed_ms=None` and
  `micro=True` when short: microinterruptions are preserved, never smoothed away.
* Late rows (older than the tracker's last applied row) are counted (`stats["late"]`) and never
  rewind a decision. Rows are sorted per batch, so out-of-order completion inside a batch is
  harmless.
* Link: Windows media state is direct evidence; a single "down" observation is CONFIRMED and
  needs 3 "up" observations to recover.

## Correlation (app/analysis/rules.py, netrules.py)

Domains are evaluated independently every batch (several incidents can be open at once, e.g. a
printer and a Wi-Fi signal problem). A broader cause suppresses and absorbs narrower findings
on the same path and keeps two of their evidence lines:

`link / dock / DHCP` ⊃ `gateway` ⊃ `internet` ⊃ `DNS, partial targets, HTTPS, devices`;
`shared WAN` ⊃ per-path internet. Hardware readings (router, switch) never absorb or replace
probe-based incidents; they are added as evidence.

* Link loss / dock removed (Ethernet adapter `absent` after up) / Wi-Fi released while wired /
  power-related drop (Windows sleep/power events within 2 min). Driver reset, dock, hot-plug and
  WLAN failure events within ±30 s are added as evidence; a roam within 10 s is noted.
* Gateway: all fresh baselined gateway checks confirmed down. CONFIRMED confidence when Internet
  or local devices on that path also fail; STRONGLY SUPPORTED otherwise. Gateway down while Internet works is
  `gateway_icmp` (DEGRADED, WEAK EVIDENCE, not downtime: ICMP filtering is the likely explanation).
* Internet per path: the recorder's quorum row (`kind="internet"`, `target="multi"`) once it has a
  baseline and its latest row was not rejected (confidence CONFIRMED). Otherwise raw TCP: ≥2
  distinct baselined destinations confirmed down with unanswered failures only, no refusal and no
  reply on the path, same session/epoch (or within one interval + 1.5 s) — confidence STRONGLY
  SUPPORTED with "Based on raw destination checks" in `missing`. A single failed destination is
  never an aggregate outage, whatever the site state: it stays a `partial_target` diagnostic
  (not downtime), with "One destination alone does not establish an Internet outage" when no
  other destination replies.
* Both paths (`dual_path_internet`, domain `wan`, title "Internet unreachable on both paths —
  common upstream suspected"): both paths' Internet confirmed down, neither gateway down, and the
  contemporaneous-evidence rule above holds. A matching gateway address is reported only as
  `same_gateway_address` with the note that it does not show one physical router, a forwarding
  fault or any specific cause; "two separate faults at the same time" is listed as an
  alternative and `missing` says the location is inferred, not observed. The outage itself is confirmed by verified checks; the
  location is a diagnosis and its confidence is at most STRONGLY SUPPORTED, even when a router
  reading shows the WAN disconnected or LOS (those readings are added as evidence). A provider
  (ISP) fault is never stated as definite: `missing` always says it is not proven.
* Hardware readings are observations only. Router: a reading with `los: true` (≤30 min old) gives
  an `optical_loss` incident titled "Router reading shows optical signal loss (LOS)", CONFIRMED as
  an observation, `downtime=False`, start = first LOS reading, `missing` states that only the
  reading times are known. Switch: `error_delta > 0` gives `switch_port_errors` ("bad packets",
  never a CRC rate), DEGRADED, `downtime=False`. Either recovers only when a newer reading shows
  the condition clear (`los: false`, `error_delta: 0`); a reading that ages out (30 min) or a
  missing value closes the incident as INSUFFICIENT EVIDENCE with `interrupted=True`, never as
  recovered. The same applies to Wi-Fi signal and interface-counter readings that stop.
* DNS-only: all baselined resolvers on the path confirmed down while verified TCP works;
  single resolver (with its role) when others answer; Windows resolver (`system_dns`) failing while
  adapter-level DNS answers.
* HTTPS: failing while TCP and DNS work: `tls` (TLS_FAILURE), `application`
  (UNEXPECTED_RESPONSE, e.g. captive portal), `https_dns`.
* Devices (POS/Printer/other by `details.role`): device-specific only while the gateway on the same
  path is not down.
* DHCP / no gateway: link up with self-assigned/no address for ≥2 observations; CONFIRMED and
  downtime only if a valid address was seen earlier. VPN: INSUFFICIENT EVIDENCE, never downtime.
* Degradations (never failures): link speed from ≥1000 to ≤100 Mb/s, interface error counters in
  2 of the last 3 readings, switch port `error_delta` (PLAUSIBLE when Ethernet trouble is within
  10 min of the reading — time coincidence only — WEAK EVIDENCE alone and only if ≥10), RSSI ≤ −75 dBm in 3 consecutive readings,
  ≥4 roams in 5 min, latency CUSUM shift, Windows address conflict.

## Monitor faults

* `gap` rows from app.monitor are point markers at detection time `t` (`details.category` plus
  reason fields). Unobserved span used by the engine and by `statistics()`:

  | category | fields | unobserved span | incident type |
  |---|---|---|---|
  | `restart` | `previous_ms` | `[previous_ms, t]` | `restart` (or `power` near Windows power events) |
  | `recording_resumed` | `previous_ms` | `[previous_ms, t]` | `not_recording` |
  | `scheduler_stall` | `wall_delta_ms`, `monotonic_delta_ms` | `[t − (monotonic − 1000 ms), t]` (one nominal loop tick is observed time) | `stall` |
  | `scheduler_overrun` | `late_ms` | `[t − late_ms, t]` | `stall` |
  | `clock_adjustment` | `wall_delta_ms`, `monotonic_delta_ms` | `[t − (monotonic − 1000 ms), t]`, normally zero; the wall step itself is not unobserved time | `clock_step`; open incidents get "durations spanning the adjustment are approximate" |
  | `worker_error`, `interface_discovery_error`, others | — | none (point) | `monitor_fault` |

  Optional explicit `start_ms`/`end_ms` are honoured if a producer ever supplies them. Overlapping or
  nearby (≤5 s) markers merge into one incident; its `unknown_ms` sums only unobserved spans.
  Unobserved time is subtracted from downtime of open incidents and added to their `unknown_ms`;
  streak timing restarts after a gap with a span, a clock adjustment or a restart (point faults do
  not delay recovery).
* Probe rows whose wall span disagrees with their own monotonic runtime
  (`|(finished_ms − started_ms) − elapsed_ms| > 2.5 s`) are treated as unknown for failure decisions
  (`details.clock_suspect`, `stats["clock_suspect"]`). Derived quorum rows are exempt (their
  `elapsed_ms` is the maximum of the batch).
* Probe rows starting more than 2 s late (`delay_ms`, monotonic lateness against the scheduled due
  time) count with skipped "worker busy" rows toward the `workers_busy` monitoring incident
  (≥6 in a minute).
* Health rows (`outcome` SUCCESS, details `cpu`, `memory`, `available_memory`, `disk_free`,
  `disk_percent`, `battery`, `ac`, `process_rss`, `pid`): CPU ≥ 90 % or memory ≥ 95 % in the last
  three health rows (within 60 s) gives `computer_load` (INSUFFICIENT EVIDENCE) and lowers any
  concurrent `latency_shift` to WEAK EVIDENCE; `ac: false` is mentioned on gap incidents. These are
  monitor-side heuristics about the monitoring computer, not network thresholds.
* `now_ms` moving back by more than 2 s is a clock step (instant monitoring incident).
* No observation for `stall_seconds` → live "Monitoring stalled" incident (INSUFFICIENT
  EVIDENCE) until rows resume.
* If the checks behind an open confirmed incident stop (adapter changed, recorder paused), the
  incident turns INSUFFICIENT EVIDENCE; after `unresolved_seconds` it is closed with
  `interrupted=True`, `end_ms=last_failure_ms` and no recovery time. Recovery is never inferred
  from silence.
* Non-SUCCESS health rows (not produced today) and Windows port exhaustion are monitoring
  incidents (INSUFFICIENT EVIDENCE).

## statistics() for one series

Coverage rule: a row at `t = started_ms` covers `[t, next_t)` when the next row arrives within
1.5 × `interval_ms`, otherwise `[t, t + interval_ms)`. Gap rows cut their interval out as unknown.

Returns `start_ms, end_ms, window_ms, known_ms, unknown_ms, up_ms, degraded_ms, downtime_ms,
availability` (= (up+degraded)/known), `coverage` (= known/window), `loss` (= failed/(ok+late+failed)
checks) as 0..100 or None, `samples, ok, late, failed, unknown` counts, time-weighted `p50, p95, p99`
of successful latencies (lower-weighted convention), `mean, min, max, jitter` (mean absolute
successive difference), `outages, longest_outage_ms, micro` (< `micro_ms`), `outage_list` (≤200,
merged with `merge_ms`), `gap_ms`, `series`, `mixed` (True if more than one path/kind/target was
passed). Failures without baseline, unverified and off-site rows are unknown, as in the engine.
LATE_RESPONSE counts as available but degraded; `degraded_above_ms` adds a latency threshold.

## RobustBaseline

Median/MAD seed over the first 20 values, then EWMA level and EWMA absolute deviation
(σ = max(1.4826·scale, 1 ms, 5 % of level)), values winsorized to ±4σ before updating,
one-sided CUSUM (k = 0.5, h = 8) for upward shifts. The level is frozen while a shift is active;
a shift persisting for `relearn` (900) values becomes the new normal. Reset on adapter generation
change. Used for `latency_shift` (DEGRADED only).

## Bounds and performance

Trackers ≤256 (idle ones evicted), closed incidents kept ≤64 for merging, events ≤96, Wi-Fi/roam/
counter/router/switch rings ≤16 each, switch ports ≤64, evidence lists ≤12, runs ≤33. Work per
batch is O(rows + trackers). Measured: 30 240 one-minute batches (3 simulated weeks) in about
6 s; replaying 3 h of live recorder rows (1 496 batches) took 0.03 s.

## Wording

Evidence is observation first: "The local router on Ethernet replied during the same period; the
failure point appears to be beyond it. The cause is not identified." No string states that a
break, router, forwarding path or provider is the cause.

## Restaurant counts (`downtime`)

`downtime` is True only while every supporting failure row carries `details.site is True` (link
incidents: the last good link row before the drop). Once any confirmed failure evidence in the
episode is not site-qualified, `site_excluded` is set and the episode stays excluded from
`downtime_ms` for good; `missing` says "Not counted as restaurant downtime…".

## Limitations

* Refusal handling depends on the probe reporting CONNECTION_REFUSED distinctly; a refusal mapped
  to another outcome upstream cannot be recognised here.
* Quorum re-check needs the raw TCP rows of that epoch in the same or an earlier batch. If the
  recorder ever wrote a quorum row without its raw rows, the verdict is rejected (conservative).
* Without epoch/session fields, alignment uses sample times (±1.5 s); two separate faults that
  start within that window on both paths cannot be told apart from one common fault.
* Identity resets follow `generation` and `details.session`. A change that the recorder does not
  reflect in either field (for example a silent upstream change) is not detected.
* After an identity change an ongoing outage restarts its warning/confirmation thresholds, so a
  long outage spanning a DHCP renewal appears as an interrupted incident followed by a new one.
* `site_excluded` is per episode and sticky: a brief loss of the site flag during an outage
  excludes the whole episode from restaurant counts (deliberately conservative).

## Assumptions

* `started_ms` is the observation time; `finished_ms` only breaks ties.
* Event rows: category from `details.category` (else `target`); categories per documentation/NATIVE.md
  (`sleep`, `resume`, `power_source`, `dhcp_*`, `wlan_roam`, `driver_reset`, `dock`, `address_conflict`,
  `port_exhaustion`, `source_error`, …) plus recorder categories (`roam`, `link_down`, `dock_removed`,
  `wifi_disconnected_while_wired`, `speed_reduction`).
* Router rows: `los` bool, `wan` string (`down`/`disconnected` mean down). Switch rows: one row per
  port with `port`, `error_delta`, `link` (as app.monitor.equipment emits them). Port-to-adapter
  mapping is unknown to the engine and stated as missing.
* `Sample.elapsed_ms` is the check's own monotonic runtime and `delay_ms` its monotonic start
  lateness (confirmed by the lead from app/collector.py and app/monitor.py).
* The recorder loop cadence is 1 s (`stats.NOMINAL_TICK_MS`); if it changes, the stall span changes
  with it.

## Tests

`tests/test_analysis*.py` (offline, no sleep, documentation-range addresses):
`test_analysis.py` (path outages, hysteresis, relapse, link, dock, gateway, shared WAN,
independence), `test_analysis_services.py` (DNS-only, resolver, TLS, application, partial target,
POS/printer, DHCP, VPN, speed, Wi-Fi signal/roam, interface errors, switch, optical, wrong network,
unconfirmed site, unverified/no-baseline, Windows DNS), `test_analysis_monitor.py` (gaps, power,
clock step, stalls, interrupted evidence, out-of-order, late rows, determinism, latency shift,
jitter, bounded memory over 3 weeks, flapping), `test_analysis_stats.py`,
`test_analysis_shapes.py` (exact app.monitor gap markers, clock adjustment, point faults,
restart/stopped recording, clock-suspect rows, late starts, health load),
`test_analysis_evidence.py` (refusals, single destination, quorum re-check, GUID/index/session/
epoch/alignment for two paths, gateway-address wording, identity resets, site flags),
`test_analysis_integration.py` (real app.monitor/app.policy row builders, Writer.analyze, SQLite
upsert round trip). Run:

```
set QT_QPA_PLATFORM=offscreen & set PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
python -m pytest -q -p no:cacheprovider --basetemp=qa/<name>-<id> tests/test_analysis*.py
```
