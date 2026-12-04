# Corrected replay

Plan step 1 is accepted, including the September 24 re-run with the adopted settings as defaults. Sep 22 historical acceptance uses the any-purchase and six-day comparison runs; strict seven-day Eye Gel acceptance was to be tested in step 4, which the September 28 go-live decision skipped. Step 2 implementation is in [monitor/](../monitor/README.md); the replay uses its shared pure core. Vercel and Neon are provisioned; the service ran in shadow mode on Vercel; production posting is enabled after the go-live MR ([deployed verification](../monitor/README.md#deployed-shadow-verification)). The separate Slack adapter test is recorded in [service verification](../monitor/README.md#slack-bot-verification).

```sh
python3 replay/replay.py
python3 -B -m unittest discover -s tests -p 'test_*.py'
```

The command reads saved aggregate extracts and deterministically writes [report.md](report.md), per-check TSV detail in `output/`, and compact [`evidence/corrected-replay-2026-09-24.json`](../evidence/corrected-replay-2026-09-24.json). It needs only Python's standard library, no credentials or network.

## Adopted order match-rate bound and historical comparison (September 30)

The [decision amendment](../docs/decisions.md#september-30-2026-later-order-match-rate-replaces-tracking-issue) adopts `Adopted(capture_rule='wilson_upper', capture_confidence=.90, capture_floor=.75)`: fire when the one-sided 90% upper Wilson bound on matched/orders is below 75%, with ≥1 order, P1 at ≥20 orders and P2 otherwise. Recovery remains three healthy ticks. The original "lower bound" wording had the wrong direction; every tested lower-bound variant retained the two 9/13 false alarms. The adopted upper bound suppresses both and still fires through 55/80 (68.75%). The replay of record uses the adopted default; production deployment is not verified here.

Run `python3 -B -m replay.match_rate_bound` for the reproducible [comparison report](match-rate-bound-report.md). `current` explicitly retains the **old ratio rule**, not today's default; `upper90-floor75` is labeled **ADOPTED**. Explicit parameters preserve all four lower and five upper comparisons across historical delays 0/5/15 minutes and saved live/shadow counts. All numerical capture checks use the shared detector. The command writes only that report and `output/match-rate-bound-*`; regenerate the replay of record separately with `python3 replay/replay.py`. [Export provenance](data/match-rate-bound-provenance.md) documents the unchanged counts-only operational history. No network or credentials are used.

## Replay of record outputs

The JSON is intentionally compact (about 708 KB): status, assumptions/adopted parameters, acceptance, primary incidents with **every lifecycle action and key values**, all alert ticks grouped into consecutive runs (detector/incident/direction/severity, first/last tick, count, min/max peak values), freezes, sensitivity summaries, simulations, validation, extraction completeness and open decisions. It does not contain per-five-minute alert rows. Runs split at nonconsecutive scheduled ticks or changed grouping keys; summed run counts equal all alert counts. Reason changes remain in the run reason union and lifecycle actions.

Per-check detail stays in generated `replay/output/*.tsv`: `strict-checks.tsv` and `any_purchase-checks.tsv` contain every primary hourly and five-minute state/value; named sensitivity `*-checks.tsv` files contain hourly checks, and `*-lifecycle.tsv` files retain their incident actions. `numerator-comparison.tsv` contains the September 16–23 per-check numerator comparison. Sensitivity alert runs, including five-minute measurement alerts, remain summarized in the JSON. The small `data/lag-rule-review-baseline.json` preserves only the superseded run's incident/hold summary and source hash for the before/after comparison; it never feeds detection. Offline reproduction is byte-identical.

## Inputs and extraction

- `queries.sql`: read-only HogQL, executed through the PostHog tool in project 194853 on September 24. `extract.py` renders its named sections, timezone-aware UTC bounds, and tick grids. Its `diagnostics_tail` section is the grouped top-five page/campaign SELECT appended to the same hourly person/cohort CTE; it exports only counts and labels.
- `data/`: August 31–September 23, complete Pacific days. Each day has hourly, five-minute health and ingestion extracts at availability delays of 0, 5 and 15 minutes, plus base-case diagnostics: ten extracts/day. The first rolling windows include preceding-day lookback.
- `data/manifest.json`: expected/actual rows, per-day completeness, project, extraction date and SQL/data SHA-256 hashes. `query_sha256` is the hash of the HogQL exactly as executed, so `queries.sql` must stay byte-identical; its one remaining `PROPOSED` comment (ingestion section) is a historical artifact of that execution, not a current status. Every expected instant is checked for uniqueness. Successful empty windows use SQL grid rows containing zero; a missing file/row is never treated as zero. SQL results stay below the 500-row tool limit (23 hourly, 46 diagnostic or 288 five-minute rows/day in this range).
- `data/*validation*.tsv`: daily reconciliation, order-ID/products defects, unclassified placements and controlled-test exclusion. These are counts only. Validation SQL and instructions are in the evidence SQL file.

For example, `python3 replay/extract.py hourly 2026-09-22 0` prints the exact SQL to run read-only. `extract.py import` accepts the aggregate tool result and rejects incomplete or malformed output. Re-extraction requires the PostHog tool; the offline report never accesses it.

All distinct cohort, cart, buyer and order counts are computed inside their full rolling windows. They are **not** sums of bucket-level distinct counts. Orders are deduplicated by decimal ID inside HogQL. Person/order identifiers, IPs, emails, full URLs containing query strings, and row-level purchase data are never exported. Diagnostic page URLs have query/fragment/trailing slashes removed; campaign labels have control/delimiter characters removed.

## Time, availability and exclusion

Checks occur at H:05 for H=1…23. UTC instants are generated using `zoneinfo.America/Los_Angeles`: spring-forward 02:05 is absent, and fall-back 01:05 has two distinct instants. Each cohort uses the civil-clock `[max(midnight, H−3:00), H:00)` boundaries; DST can change the elapsed span. Baseline fold matching is PROPOSED: require the same fold, with missing repeated-hour history remaining insufficient. It does not affect these August–September results. **No 00:05 check exists; first views from 23:00–24:00 never enter a CVR cohort.**

An event is visible only when both its event timestamp and its ingestion `created_at` (plus sensitivity delay) are strictly before the cutoff. Purchases, matched orders and exclusion evidence must be on the cohort's Pacific day. Country uses `argMin` on `(timestamp, uuid)`. Any visible same-day browser purchase protects the person from exclusion in every mode; the report includes the per-check difference from qualifying-order-only protection (20 check memberships in the base extraction, not 20 distinct people).

**Availability is reconstructed, not proven.** Order creation plus delay assumes the live Admin API could return the order then; warehouse sync time is not used as the live path. Current order attributes, identity resolution and the current Meta prefix list may differ from historical state. The documented canceled/voided USD 32.16 September 21 test passed the old qualification. It is explicitly excluded by its documented purchase signature in both reconciliation queries and the replay; the aggregate verification returns zero remaining orders. Canceled/refunded non-test orders still qualify at creation. Six unclassified placements are reported and excluded.

## Modes and calibration

- **`strict` is the result of record:** Eye Gel-only numerator, history from September 16, minimum seven prior days. September 22 has six prior days; September 23 can produce raw z but has no earlier valid strict calibration freeze. Strict generates no CVR alerts in this history.
- **`any_purchase` is a comparison accepted for Sep 22 historical acceptance:** same timing, exclusions, measurement holds and other detectors; only numerator/history differ. History begins August 31. Invalid IDs before September 15 still make capture unavailable and hold CVR. Bootstrap is on by default. The first qualifying Monday freeze is September 21 (122 eligible prior raw z, phi 2.5). The September 22 comparison incident begins 13:05: 53/3,482, expected 3.290%, z −3.70; traffic and cohort diagnostics attach to it.
- **Adopted bootstrap, on in both primary modes:** first midnight with at least 20 eligible past raw z, before the first qualifying Monday freeze, then held until the next Monday. Any-purchase bootstraps September 17 (33 z, phi 2.5); this makes September 19 evaluable with no CVR alert. Strict does not bootstrap within the extracted range. The same startup rule applies after restarts/baseline resets. The `bootstrap_off` comparison leaves September 19 without any-purchase calibration.
- **Six-day counterfactual, accepted for Sep 22 historical comparison:** strict numerator with six-day history plus floor phi 2.5, or phi from the any-purchase past-only freeze (also reported without bootstrap). All three give September 22 13:05: 51/3,482 = 1.465%, expected 3.198%, z −3.68, with additional breaches at 14:05 and 15:05 in the same incident. The strict seven-day metric remains the production metric.

Raw z needs seven prior same-hour days with nonempty cohorts (six only in the labeled counterfactual). Seven–13 days is short history; 14 is full. Phi uses eligible raw z from the 14 Pacific days before the freeze: expected >=5, p0 strictly between zero and one, and not measurement-held. It is `max(2.5, (1.4826*MAD)^2)`. Mondays freeze at 00:00 Pacific; fewer than 20 scores carries the previous phi or yields `insufficient_calibration`. Current/future checks never enter a freeze.

## Detectors and adopted parameters

These defaults are **adopted values** from September 24, with capture amended September 30:

| Choice | Adopted default |
|---|---|
| Capture | One-sided Wilson upper90 <75% over 3h; ≥1 qualifying order; zero orders have no bound |
| Linkage | <70% with >=10 matched buyers over 3h |
| Source staleness | Failed/incomplete read/probe, or age >10 minutes |
| Delivered-event ingestion lag | Exact median of second-resolution ingestion lag across trailing-15-minute deliveries per pageview/purchase/cart source, including modeled delay; require >=5 deliveries, stale if median >10 minutes. Even counts average the middle pair; fewer than five = unavailable latency evidence |
| Pageview-loss minimum | Prior-seven-day same-clock median >=200 pageviews/30m; plan ratio <=15% |
| Measurement recovery | Three consecutive healthy five-minute ticks; missing ticks reset the streak |
| Measurement severity | Capture unavailable or source unavailable/lagging: P1. Capture bound below floor with >=20 qualifying orders over 3h: P1; with 1–19: P2. Linkage/pageview loss: P2; pageview loss requests site/ads/tracking availability checks |
| Persistent delivery failure | >=3 failed attempts spanning >=15 minutes |
| Thread updates | Changed reasons/direction or CVR absolute z worsening by >=1 |

Capture is ID-based only. Before September 15 the order-ID defect makes it `unavailable`, a measurement failure in **all** modes; no count-based substitute is used. The ingestion extracts export counts and scalar medians only; arrays used to calculate exact medians remain inside HogQL. All 24 days × three delays were re-extracted for this rule with SQL/data hash and grid validation. Delivery windows impose no lower bound on client timestamps, so older queued events remain in the sample. Since event timestamps are client-derived, one queued/offline event can be very late while the pipeline is healthy; the superseded latest-event rule was inappropriate. Fewer than five purchase/cart deliveries are unavailable latency evidence, never proof of a failed source.

Operational poll success, pagination completeness and ingestion probes are explicitly **simulated successful at every historical tick**, independently of latest order/event timestamps. Fault simulations cover failure/staleness. Historical rows cannot prove that a real service would have completed those reads or detected complete ingestion stoppage. No historical watchdog or Slack delivery success is claimed.

Measurement runs before CVR at coincident ticks. Traffic requires all seven prior same-hour observations, never substitutes zero, and flags known disruption days in the baseline. Same-direction CVR breaches within six hours of the last CVR breach form one incident. Recovery requires an evaluable check at least six hours later; held/missing checks never establish recovery. A traffic breach attaches to an open CVR incident. Standalone traffic requires two consecutive collapse hours, both starting 06:00–21:00. A CVR breach within six hours links a prior standalone traffic incident. Notification actions are records only.

## Sensitivity and simulations

Base runs hold **357/552** hourly CVR checks in each mode. The adopted-settings re-run leaves these holds unchanged at all delays: **357→357** at 0 and +5 minutes, **552→552** at +15 minutes. The latter holds every check because sufficient pageview deliveries have median modeled lag above the adopted ten-minute limit. +5 minutes retains the three September 22 any-purchase breaches. This is an assumption-sensitive result, not evidence of historical source failure.

The adopted-settings comparison varies bootstrap, pageview minimum and capture severity, while both sides now use the adopted upper-bound rule. It reduces total incidents **6→5** and measurement incidents **2→1** per mode at 0 and +5 minutes; +15 minutes remains **5 total / 1 measurement**. Sep 19 23:35 pageview loss (25 vs 174 expected) does not fire under the 200 minimum; its +5-minute counterpart at 23:45 also disappears. Measurement-held five-minute ticks change **4,478→4,475 / 4,479→4,475 / 6,912→6,912** at 0/+5/+15 minutes. These comparisons are reproduced under `adopted_settings_review` in the JSON.

Relative to the previous ratio default, upper90-floor75 removes the Sep 16 00:35 capture incident (9/13) in both primary modes. September 15 detection is unchanged at 00:00 and at 26/54, with one fewer firing tick and recovery at **12:55 instead of 13:00 PT**. Each mode has **five incidents**, **4,473 measurement alert ticks** (previously 4,476) and **two recovery-held ticks** (previously four). Primary hourly CVR, traffic, order-outage checks and calibration freezes are unchanged. Any-purchase retains its three September 22 CVR breaches and 13:05 incident; subsequent incident IDs are renumbered after removing the capture incident. In the six-recovery-tick and more-holding sensitivity runs, September 16 01:05 is no longer held: any-purchase becomes `insufficient_volume`, strict becomes `insufficient_history`. At +15-minute delay the persistent ingestion-lag incident remains active; only capture reasons and their thread updates change.

The older `lag_rule_review` snapshot remains the before evidence for the superseded latest-event latency rule. Its comparison with current output also includes the subsequently adopted bootstrap, capture bound/severity and pageview minimum; it does not isolate the latency-rule change:

| Availability delay | Incidents per mode, before → after | Hourly CVR holds per mode, before → after | Measurement-held five-minute ticks per mode, before → after |
|---|---|---|---|
| 0 min | 9 → 5 | 357 → 357 | 4,492 → 4,475 |
| +5 min | 10 → 5 | 358 → 357 | 4,497 → 4,475 |
| +15 min | 5 → 5 | 552 → 552 | 6,912 → 6,912 |

At delay 0, the median rule removes the Sep 16 07:15 and Sep 21 13:30 P1 latency incidents; the respective windows have **4-second medians with nine and eight purchase deliveries**. At +5 minutes, the removed latency P1s start Sep 16 07:20, Sep 20 12:05 and Sep 21 13:35. The pageview-loss incidents also disappear under the 200 minimum, and the Sep 16 00:35 capture incident disappears under the upper-bound rule. At +15 minutes no incidents are added or removed. Full per-mode before/after lists and separate severity changes are in the JSON.

Less-holding measurement values (50%/20 buyers, 20-minute stale, pageview minimum 400, one recovery tick) hold **357**. More-holding values (80%/5 buyers, five-minute stale, pageview minimum 100, six recovery ticks) hold **358**. One-at-a-time choices bracket the adopted pageview minimum (100/400) and capture P1 order count (10/40). Hourly holds stay unchanged except six recovery ticks (+1); severity labels do not independently control holds. The JSON summarizes changed-hold bounds/counts, incidents and alert runs; sensitivity per-check detail remains in `output/`. These runs are comparisons, not threshold recommendations.

Synthetic zero-order faults use the last observed order before noon on September 16, 19, 22 and 23. All later orders are dropped. Before that last order leaves the window, a synthetic nonzero sentinel is sufficient for the detector; after 60 minutes, zero is exact without exporting order rows. Real rolling cart counts produce P1 at 13:00 on all four dates, respectively 60.97, 62.95, 62.42 and 63.37 minutes later (52, 114, 160 and 41 cart adders). The 19-adder case stays `insufficient_volume`; incomplete pagination stays `missing_data`. The guarantee is conditional on sufficient cart activity and complete fresh reads.

The watchdog alerts at 15 minutes +1 second after evaluation stops and after three or more delivery failures spanning 15 minutes. Its output uses its own delivery path into C0EXAMPLE01. These are offline simulations, not messages or proof of production scheduling/delivery.

## What this does not yet satisfy

- DST baseline fold matching is PROPOSED, not decided; the extracted dates contain no transition.
- Every incident has an evidence-based actionability review in the report. Owner actionability review remains for night-time delivery changes; step 4 observation was skipped. The September 30 capture amendment targets the replay-confirmed small-sample false alarms.
- This replay does not verify live Admin API pagination/freshness, bot, scheduler, watchdog delivery, availability checks or Slack posting. The service and offline adapter tests live in [monitor/](../monitor/README.md); remaining live verification is tracked in [its limitations](../monitor/README.md#what-this-does-not-yet-satisfy).
- Future historical corrections to identity/order attributes cannot be reconstructed from these aggregate snapshots. Delivered-event latency uses a trailing-15-minute arrival window without a lower bound on client event timestamps; operational ingestion-probe history remains simulated.
