# Corrected replay — September 24, 2026

**Step 1 accepted (Sep 24 decision); re-run complete with the adopted settings, including the Sep 30 capture amendment.** See the current plan for rollout status.

Availability is reconstructed. Poll/probe operational history is simulated. All times below are Pacific.

Strict Sep 10–11/19/22 CVR results remain unevaluable as expected under the adopted history policy; comparison runs supplied the accepted Sep 22 historical evidence, and step 4 observation was skipped by the September 28 decision.

## Acceptance (relevant historical expectations)

| Case | Mode | Detector | Result | First/representative time and values |
|---|---|---|---|---|
| Sep 22 Meta surge | strict | cvr | **unevaluable** | 2026-09-22T13:05:00-07:00: cohort=3482; converted=51; p0=None; expected=None; state=insufficient_history; baseline_days=6 |
| Sep 22 Meta surge | strict | traffic | **pass** | 2026-09-22T13:05:00-07:00: visitors=2435; expected=537; ratio=4.534; state=alert |
| Sep 10-11 diversion | strict | cvr | **unevaluable** | 2026-09-10T13:05:00-07:00: cohort=230; converted=0; p0=None; expected=None; state=held; baseline_days=0 |
| Sep 10-11 diversion | strict | traffic | **pass** | 2026-09-10T10:05:00-07:00: visitors=103; expected=550; ratio=0.1873; state=alert |
| Sep 19 strong day | strict | cvr | **unevaluable** | 2026-09-19T13:05:00-07:00: cohort=3046; converted=112; p0=None; expected=None; state=insufficient_history; baseline_days=3 |
| Sep 19 strong day | strict | traffic | **pass** | 2026-09-19T20:05:00-07:00: visitors=226; expected=676; ratio=0.3343; state=alert |
| Sep 15 invalid order IDs | strict | cvr | **pass** | 2026-09-15T01:05:00-07:00: cohort=74; converted=0; p0=None; expected=None; state=held; baseline_days=0 |
| Sep 15 invalid order IDs | strict | measurement | **pass** | 2026-09-15T00:00:00-07:00: orders_3h=22; matched_orders_3h=0; capture=0; state=alert |
| Sep 22 Meta surge | any_purchase | cvr | **pass** | 2026-09-22T13:05:00-07:00: cohort=3482; converted=53; p0=0.0329; z=-3.698; expected=114.5; state=alert; baseline_days=14 |
| Sep 22 Meta surge | any_purchase | traffic | **pass** | 2026-09-22T13:05:00-07:00: visitors=2435; expected=537; ratio=4.534; state=alert |
| Sep 10-11 diversion | any_purchase | cvr | **unevaluable** | 2026-09-10T13:05:00-07:00: cohort=230; converted=9; p0=0.03659; expected=8.416; state=held; baseline_days=10 |
| Sep 10-11 diversion | any_purchase | traffic | **pass** | 2026-09-10T10:05:00-07:00: visitors=103; expected=550; ratio=0.1873; state=alert |
| Sep 19 strong day | any_purchase | cvr | **pass** | 2026-09-19T09:05:00-07:00: cohort=3562; converted=167; p0=0.03755; z=1.853; expected=133.8; state=ok; baseline_days=14 |
| Sep 19 strong day | any_purchase | traffic | **pass** | 2026-09-19T20:05:00-07:00: visitors=226; expected=676; ratio=0.3343; state=alert |
| Sep 15 invalid order IDs | any_purchase | cvr | **pass** | 2026-09-15T01:05:00-07:00: cohort=74; converted=2; p0=0.03438; expected=2.544; state=held; baseline_days=14 |
| Sep 15 invalid order IDs | any_purchase | measurement | **pass** | 2026-09-15T00:00:00-07:00: orders_3h=22; matched_orders_3h=0; capture=0; state=alert |

## Adopted-settings re-run

Bootstrap is on in both primary modes; `bootstrap_off` preserves the comparison. Any-purchase first bootstraps Sep 17 (33 eligible raw z, phi 2.5); strict has no qualifying bootstrap in these dates.

Sep 19 23:35 pageview loss no longer fires: 25/174 is below 15%, but 174 expected is below the adopted minimum of 200.

| Delay (minutes) | Mode | Incidents before → after | Measurement incidents before → after | Hourly CVR holds before → after |
|---|---|---|---|---|
| 0 | strict | 6 → 5 | 2 → 1 | 357 → 357 |
| 0 | any_purchase | 6 → 5 | 2 → 1 | 357 → 357 |
| 5 | strict | 6 → 5 | 2 → 1 | 357 → 357 |
| 5 | any_purchase | 6 → 5 | 2 → 1 | 357 → 357 |
| 15 | strict | 5 → 5 | 1 → 1 | 552 → 552 |
| 15 | any_purchase | 5 → 5 | 1 → 1 | 552 → 552 |

Before varies bootstrap off, pageview minimum 100 and capture P1 from 10 orders, with the same saved median-lag aggregates and the adopted upper-bound capture rule in both runs. It is not a snapshot of the old ratio rule.

## Six-day counterfactual

Comparison run accepted for Sep 22 historical acceptance; the strict seven-day metric applies going forward.

| Run | First Sep 22 CVR alert | Buyers / cohort | z | Traffic attached |
|---|---|---|---|---|
| six_day_floor_phi | 2026-09-22T13:05:00-07:00 | 51/3,482 | -3.68 | True |
| six_day_any_purchase_prior_freeze_phi | 2026-09-22T13:05:00-07:00 | 51/3,482 | -3.68 | True |
| six_day_any_purchase_no_bootstrap_prior_freeze_phi | 2026-09-22T13:05:00-07:00 | 51/3,482 | -3.68 | True |

## Source-latency review

Use the exact median of trailing-15-minute deliveries per source, with at least five deliveries. Fewer deliveries are unavailable latency evidence, not failure. Client-derived timestamps remain a limitation.

The saved before snapshot uses the superseded latest-event rule and previous defaults. The after run uses all adopted settings, so changes also include the pageview minimum, capture bound and capture severity. This is not an isolated latency-rule comparison.

| Delay (minutes) | Mode | Incidents before → after | CVR holds before → after (of 552) | Measurement-held five-minute ticks before → after |
|---|---|---|---|---|
| 0 | strict | 9 → 5 | 357 → 357 | 4492 → 4475 |
| 0 | any_purchase | 9 → 5 | 357 → 357 | 4492 → 4475 |
| 5 | strict | 10 → 5 | 358 → 357 | 4497 → 4475 |
| 5 | any_purchase | 10 → 5 | 358 → 357 | 4497 → 4475 |
| 15 | strict | 5 → 5 | 552 → 552 | 6912 → 6912 |
| 15 | any_purchase | 5 → 5 | 552 → 552 | 6912 → 6912 |

Removed incidents (no added incidents in these runs):

- Delay 0, strict: 2026-09-16T00:35:00-07:00 P1 measurement, 2026-09-16T07:15:00-07:00 P1 measurement, 2026-09-19T23:35:00-07:00 P2 measurement, 2026-09-21T13:30:00-07:00 P1 measurement.
- Delay 0, any_purchase: 2026-09-16T00:35:00-07:00 P1 measurement, 2026-09-16T07:15:00-07:00 P1 measurement, 2026-09-19T23:35:00-07:00 P2 measurement, 2026-09-21T13:30:00-07:00 P1 measurement.
- Delay 5, strict: 2026-09-16T00:35:00-07:00 P1 measurement, 2026-09-16T07:20:00-07:00 P1 measurement, 2026-09-19T23:45:00-07:00 P2 measurement, 2026-09-20T12:05:00-07:00 P1 measurement, 2026-09-21T13:35:00-07:00 P1 measurement.
- Delay 5, any_purchase: 2026-09-16T00:35:00-07:00 P1 measurement, 2026-09-16T07:20:00-07:00 P1 measurement, 2026-09-19T23:45:00-07:00 P2 measurement, 2026-09-20T12:05:00-07:00 P1 measurement, 2026-09-21T13:35:00-07:00 P1 measurement.
- Delay 15, strict: none.
- Delay 15, any_purchase: none.

The Sep 16 00:35 capture incident is removed at delays 0 and 5 by the September 30 upper-bound amendment. Full before/after lists are in `lag_rule_review` in the JSON. Relative to the previous ratio default, Sep 15 detection remains at the first evaluable tick and at 26/54; recovery moves from 13:00 to 12:55 PT in both primary modes. The strict mode still has no CVR alerts; the any-purchase Sep 22 CVR incident and primary hourly checks are unchanged.

## Every incident in the two main modes

| Mode | ID | Opened | Detector(s) | Severity | Recovery |
|---|---|---|---|---|---|
| strict | strict-001 | 2026-08-31T00:00:00-07:00 | measurement | P1 | 2026-09-15T12:55:00-07:00 |
| strict | strict-002 | 2026-09-10T10:05:00-07:00 | traffic | P2 | 2026-09-11T03:05:00-07:00 |
| strict | strict-003 | 2026-09-11T08:05:00-07:00 | traffic | P2 | 2026-09-11T14:05:00-07:00 |
| strict | strict-004 | 2026-09-19T20:05:00-07:00 | traffic | P2 | 2026-09-20T03:05:00-07:00 |
| strict | strict-005 | 2026-09-22T18:05:00-07:00 | traffic | P2 | 2026-09-23T03:05:00-07:00 |
| any_purchase | any_purchase-001 | 2026-08-31T00:00:00-07:00 | measurement | P1 | 2026-09-15T12:55:00-07:00 |
| any_purchase | any_purchase-002 | 2026-09-10T10:05:00-07:00 | traffic | P2 | 2026-09-11T03:05:00-07:00 |
| any_purchase | any_purchase-003 | 2026-09-11T08:05:00-07:00 | traffic | P2 | 2026-09-11T14:05:00-07:00 |
| any_purchase | any_purchase-004 | 2026-09-19T20:05:00-07:00 | traffic | P2 | 2026-09-20T03:05:00-07:00 |
| any_purchase | any_purchase-005 | 2026-09-22T13:05:00-07:00 | cvr, traffic | P2 | 2026-09-22T21:05:00-07:00 |

The compact JSON groups all alert ticks into consecutive runs with counts, first/last times and peak values, and retains every primary incident lifecycle action. Per-check values and states are generated in `output/*-checks.tsv`: every primary tick and hourly checks for sensitivity scenarios; sensitivity lifecycle actions have separate TSVs. Traffic flags without an incident ID do not imply a standalone post. All intended destinations are C0EXAMPLE01; nothing was sent.

## Simulations

- zero_orders: 2026-09-16 — pass; 2026-09-16T13:00:00-07:00 delay 60.97 minutes
- zero_orders: 2026-09-19 — pass; 2026-09-19T13:00:00-07:00 delay 62.95 minutes
- zero_orders: 2026-09-22 — pass; 2026-09-22T13:00:00-07:00 delay 62.42 minutes
- zero_orders: 2026-09-23 — pass; 2026-09-23T13:00:00-07:00 delay 63.37 minutes
- zero_orders: insufficient_volume — pass;  
- zero_orders: incomplete_order_read — pass;  
- watchdog: evaluation_stoppage — pass;  
- watchdog: persistent_slack_delivery_failure — pass;  
- source_staleness: 5 — pass;  
- source_staleness: 10 — pass;  
- source_staleness: 20 — pass;  

## Incident actionability review

- strict-001: **actionable measurement defect**. Order IDs/products are undefined in the historical purchase feed; Eye Gel capture and CVR cannot be trusted. Persistent episode is grouped, not thousands of new posts. Analytics owner: validate purchase order-ID capture; keep CVR held.
- strict-002: **actionable routing/diversion diagnostic**. Two consecutive daytime collapse hours coincide with the documented /eg10-general diversion. A recovered six-hour gap permits the second incident. Funnel/media owner: check destination routing and campaign URLs.
- strict-003: **actionable routing/diversion diagnostic**. Two consecutive daytime collapse hours coincide with the documented /eg10-general diversion. A recovered six-hour gap permits the second incident. Funnel/media owner: check destination routing and campaign URLs.
- strict-004: **delivery-change diagnostic; owner actionability review needed**. Two consecutive daytime collapse hours meet the fixed rule. September 19 was a strong day; September 22 followed a surge. Neither proves an outage. Media buyer: confirm whether reduced delivery was intentional.
- strict-005: **delivery-change diagnostic; owner actionability review needed**. Two consecutive daytime collapse hours meet the fixed rule. September 19 was a strong day; September 22 followed a surge. Neither proves an outage. Media buyer: confirm whether reduced delivery was intentional.
- any_purchase-001: **actionable measurement defect**. Order IDs/products are undefined in the historical purchase feed; Eye Gel capture and CVR cannot be trusted. Persistent episode is grouped, not thousands of new posts. Analytics owner: validate purchase order-ID capture; keep CVR held.
- any_purchase-002: **actionable routing/diversion diagnostic**. Two consecutive daytime collapse hours coincide with the documented /eg10-general diversion. A recovered six-hour gap permits the second incident. Funnel/media owner: check destination routing and campaign URLs.
- any_purchase-003: **actionable routing/diversion diagnostic**. Two consecutive daytime collapse hours coincide with the documented /eg10-general diversion. A recovered six-hour gap permits the second incident. Funnel/media owner: check destination routing and campaign URLs.
- any_purchase-004: **delivery-change diagnostic; owner actionability review needed**. Two consecutive daytime collapse hours meet the fixed rule. September 19 was a strong day; September 22 followed a surge. Neither proves an outage. Media buyer: confirm whether reduced delivery was intentional.
- any_purchase-005: **actionable campaign diagnostic**. CVR dilution coincides with a 4.53x traffic surge; 2,828 cohort people carry Scaling - EyeG - Bidcap. Does not establish site failure or lost sales. Media buyer: inspect campaign delivery and placements.

## Adopted parameters and limits

- linkage_min: {'value': 0.7, 'status': 'ADOPTED'}
- linkage_buyers: {'value': 10, 'status': 'ADOPTED'}
- source_stale_minutes: {'value': 10, 'status': 'ADOPTED'}
- latency_min_deliveries: {'value': 5, 'status': 'ADOPTED'}
- pageview_expected_min: {'value': 200, 'status': 'ADOPTED'}
- capture_p1_orders: {'value': 20, 'status': 'ADOPTED'}
- recovery_ticks: {'value': 3, 'status': 'ADOPTED'}
- delivery_failure_minutes: {'value': 15, 'status': 'ADOPTED'}
- delivery_failure_attempts: {'value': 3, 'status': 'ADOPTED'}
- capture_rule: {'value': 'wilson_upper', 'status': 'ADOPTED'}
- capture_confidence: {'value': 0.9, 'status': 'ADOPTED'}
- capture_floor: {'value': 0.75, 'status': 'ADOPTED'}
- ingestion_lag: {'status': 'ADOPTED', 'value': 'exact median (mean of middle pair for even counts) across trailing-15-minute deliveries per pageview/purchase/cart source, requiring >=5 deliveries; median > source_stale_minutes; fewer deliveries = unavailable latency evidence, not failure; client-derived timestamps limit causal interpretation'}
- measurement_severity: {'status': 'ADOPTED', 'value': 'P1 capture unavailable, capture bound below floor with >=20 orders, or unavailable/lagging source; P2 capture bound below floor with 1–19 orders, degraded linkage or pageview loss; loss prompts site/ads/tracking availability check'}
- capture_severity: {'status': 'ADOPTED', 'value': 'one-sided Wilson upper90 <75% with >=1 qualifying order over 3h: P1 with >=20 orders, P2 with 1–19; unavailable capture stays P1'}
- bootstrap: {'status': 'ADOPTED', 'value': 'first midnight with >=20 eligible prior raw z, before a qualifying Monday freeze; hold until next Monday; on by default, including after restarts/baseline resets'}
- dst_baseline_fold: {'status': 'PROPOSED, not decided', 'value': 'require matching fold; missing repeated-hour history stays insufficient; no DST transition in extracted dates'}
- thread_updates: {'status': 'ADOPTED', 'value': 'changed measurement reasons/traffic direction or CVR |z| worsening by at least 1'}
- history_bridge: {'status': 'comparison; used for Sep 22 historical acceptance (Sep 24 decision); not the production metric', 'value': 'any_purchase comparison from Aug31; comparison run accepted for Sep 22 historical acceptance; the strict seven-day metric applies going forward'}
- six_day_counterfactual: {'status': 'comparison; used for Sep 22 historical acceptance (Sep 24 decision); not the production metric', 'value': 'strict numerator, min6 history, floor or past-frozen any_purchase phi'}

## Open decisions

- DST baseline fold matching: proposed, not decided; no transition in the extracted dates.

See `replay/README.md` for extraction, assumptions, sensitivities, and reproduction.
