# Statistics: `app/reliability.py`, Analytics and Reliability pages

`app.reliability.analyze(db, start_ms, end_ms, settings) -> dict` computes every figure shown
on the **Analytics** and **Reliability** pages (`app/ui/analytics.py`). It runs only inside
`action('work', ...)`, never on the UI thread. The result is JSON-safe. Percentages are 0–100,
durations are ms, timestamps are UTC ms. Local grouping (weekday, hour, day, trading periods)
uses Europe/Sarajevo.

## What is read

| Source | Bound | Used for |
|---|---|---|
| `db.rollups(start, end)`, streamed once | every minute summary in the range (30 days ≈ 1.25 M rows, about 7 s in a worker) | availability, coverage, downtime, interruptions, heatmaps, daily, periods, baselines, percentiles of 1-minute means, gateway loss, DNS/HTTPS, link changes, interface errors |
| `db.iter_samples(end − 6 h, end)` | the last ≤ 6 h of the range, ≤ 250 000 samples (60 000 per series) | exact p50/p90/p95/p99, jitter, Wi-Fi roams, per-AP quality |
| `db.iter_samples(t, t + 1 min, kind='internet')` | ≤ 24 evenly spaced minutes | proof that the two paths used verified, distinct sources |

The raw archive of a long range is never decompressed. Edge minutes that start inside the
range come from storage's own partial-minute handling, which never guesses.

## Definitions (per series = path × check × target)

- **Observed / up / down**: storage's interval-weighted `observed_ms`, `up_ms` and `down_ms`.
  Each sample counts for at most its own cadence. Samples that are unverified, unknown or not
  yet baselined count as *missing*, never as down.
- **Availability** = up ÷ observed. **Coverage** = observed ÷ range length. **Unknown** = range − observed.
- **Wrong network.** For internet kinds (`internet`, `service`, `tcp`, `dns`, `https`,
  `system_dns`), minute summaries flagged `outside` (site state WRONG_NETWORK) are excluded and
  counted (`outside_rows_excluded`, note `outside`). Local kinds (`gateway`, `device`, `link`,
  `wifi`, `counters`) are kept and marked `local: true`.
- **Interruption**: a run of adjacent minutes with `down_ms > 0`. Its length is the sum of
  `down_ms`. Missing minutes are never bridged: two failures separated by an unobserved minute
  count as two interruptions. Minute resolution means two short failures inside one minute
  count as one. A **micro-interruption** is shorter than 60 s. **Longest** is the largest run
  (with its start).
- **MTBI** (mean time between interruptions) = up time ÷ interruptions.
  **MTTR** = mean interruption length. Both are empty when there was no interruption.
- **Failure-duration distribution**: interruptions binned < 10 s, 10–60 s, 1–5 min, 5–15 min,
  15–60 min, > 1 h.
- **Latency percentiles (whole range)**: p50/p90/p95/p99 of the **1-minute mean** latencies.
  Rollups carry no per-sample distribution, and the UI says so. **Exact percentiles** come from
  the raw subset only.
- **Jitter** (raw subset): mean absolute difference between consecutive successful latencies of
  one series.
- **Degraded**: up time in minutes whose mean latency exceeds
  `median + max(3 × 1.4826 × MAD, 25 % of median, 1 ms)` of that series' minute means. It needs
  at least 30 minutes with latency.
- **Gateway / device loss** = timeouts ÷ (replies + timeouts) for ICMP checks.
  **DNS / HTTPS success** = ok ÷ (ok + failed).
- **Link changes**: up→down transitions between adjacent observed link minutes (minute
  resolution). **Interface errors**: the sum of rx+tx error deltas from counter summaries, also
  per hour.
- **Roams**: BSSID changes between consecutive Wi-Fi samples in the raw subset. When minute
  summaries carry a BSSID, AP changes between minutes are also counted (`roam_minutes`).

## Time views

- **Heatmaps** (weekday × hour, Sarajevo):
  - Internet service, Ethernet internet, Wi-Fi internet: availability.
  - DNS failures and gateway loss: rates.
  - Wi-Fi issues: share of minutes with internet down, gateway loss, an association failure or
    signal quality < 40 %.
  - Ethernet issues: share of minutes with internet down, gateway loss, link down or interface
    errors.

  A cell carries coverage against its calendar length. Coverage below 80 % is hatched, and an
  unobserved cell stays empty. Calendar lengths are computed per UTC hour, which is exact for
  Sarajevo because its offsets are whole hours; the 25-hour DST day is handled.
- **Daily**: availability, coverage, downtime and down-minutes per local day, for each path and
  for the either-path service.
- **Trading hours** come from settings `trading_start` and `trading_end` (default 12–21).
  **Busy periods** (non-overlapping, covering the day once): Overnight 00–06,
  Before opening 06–start, Lunch start–15, Afternoon 15–18, Evening 18–end,
  After closing end–24. Each is clipped to the trading hours. **Inside / outside trading**
  splits the same figures in two.

## Baselines and change indicators (no forecasting)

Series:
- per path: Internet latency, Internet availability, Gateway latency, Gateway loss;
- DNS latency, combining the resolvers per minute.

Windows ending at the range end: 5 min, 30 min, 6 h, 24 h and 7 days, each only if it fits in
the range.

- **Current** is the median of the minute values in the window. For availability and loss it is
  their mean.
- **Usual** comes from the same clock window on each of up to 7 earlier days inside the range.
  For the 7-day window it is the week before.
- **Robust z** = (current − usual) ÷ scale, where scale = 1.4826 × MAD floored at
  max(5 % of median, 0.5 ms) for latency and at 1 percentage point for availability and loss.
- A result of **Insufficient data** is given when the window has fewer than
  max(3, half its minutes) values or the reference has fewer than max(30, that) values.
- |z| ≥ 3 is labelled **Worse / Better than usual** (availability: lower is worse);
  otherwise **Within usual range**.
- **EWMA**: exponentially weighted mean of minute values over the last 150 min,
  half-life 15 min.

## Conditional failure and dual-path correlation

- **Same path**: the share of observed minutes with internet down, compared with the share of
  minutes with gateway packet loss where internet was also down. No source evidence is needed.
- **Both paths at once** is shown only when every one of ≥ 3 sampled minutes that had both
  paths shows VERIFIED internet samples with distinct `source` and distinct interface `index`,
  and ≥ 60 minutes were observed on both paths. Otherwise the result is "not shown" with the
  reason.
  - It reports P(Wi-Fi down | Ethernet down), P(Ethernet down | Wi-Fi down), the overlap
    expected under independence, and the ratio of observed to expected (lift).
  - Overlap is minute-level, and this is an association, not causation.

## Coverage caveats (`notes`, worded by the UI in English or Bosnian)

`low_coverage` (internet coverage < 80 %), `no_internet`, `outside`, `raw_truncated`.

## UI contract

- `AnalyticsPage(action)` and `ReliabilityPage(action)` both expose `refresh(view)`.
  They use `start_ms`, `end_ms`, `settings.trading_*` and `settings.language`/`language`;
  AnalyticsPage also passes the view to `ChartPanel.refresh`.
- Both pages share one `Store`. A live range is bucketed: recalculation happens at most once a
  minute for ranges ≤ 6 h, every 5 min for ranges ≤ 7 d, and every 15 min beyond that.
  "Recalculate" forces it.
- The cache key uses the window length from `view['seconds']` when it is within 5 s of the
  measured length, otherwise the length rounded to whole seconds. Millisecond jitter between
  the clock reads that set `start_ms` and `end_ms` therefore never triggers a recalculation.
  The key is a pure function of the view, with no wall-clock dependence.
- A request with no answer after 180 s may be replaced.
- An empty range shows an explicit empty state. A failed calculation shows its error. Nothing is
  simulated.

## Tests

- `tests/test_reliability.py` checks the figures on small generated databases: downtime,
  micro-interruptions, unknown versus down, wrong network, loss, DNS, conditional failure,
  degraded minutes, Sarajevo DST calendar, trading periods, baselines, raw subset, distinct-source
  gating, and empty/edge cases.
- It also checks the read-only 30-day synthetic database: 6 × 5-minute outages per path,
  30 missing minutes, and the file left unchanged.
- `tests/test_reliability_ui.py` uses offscreen Qt with a synchronous fake worker. It covers:
  - one shared calculation for both pages, and live bucketing;
  - filters, sorting, Bosnian text;
  - empty, waiting and error states, and stale-request replacement;
  - heatmap keyboard navigation and descriptions.

  `VERA_SHOTS=1` renders both pages at 1366×768 against the synthetic database.
