# Order match-rate confidence-bound replay — September 30, 2026

**No requested lower-bound variant meets the false-alarm goal.** A lower bound below a floor fires more readily as sample size falls. All four variants flag both 9/13 cases. After evaluating the requested higher floors, the recommendation is **one-sided Wilson upper 90%, floor 75%, at least one order, P1 from 20 orders, three healthy ticks to recover**. It meets all three follow-up constraints without relaxation, including firing through 55/80 (68.75%) at daytime volume. The September 30 amendment adopts this rule as the shared live default. Ratio and lower-bound modes remain historical comparisons; `current` below always means the old ratio rule, not the adopted default.

## Reproduction and scope

Run `python3 -B -m replay.match_rate_bound` from the repository root (Python standard library, no network or credentials). It writes this report, [summary JSON](output/match-rate-bound-summary.json), and [episode TSV](output/match-rate-bound-episodes.tsv). The original replay command and its report, evidence JSON and existing TSV files are regenerated separately with the adopted default.

- Historical numerical capture comparisons cover September 15–23: 2,592 five-minute ticks per variant at each availability delay (0, 5 and 15 minutes). They use the immutable health extracts verified against `data/manifest.json`; orders and matched orders remain Eye Gel only.
- The original five rules also run through the full shared historical engine over August 31–September 23 (6,912 ticks each), with all health reasons and three-tick recovery. The five upper variants are capture-only in this comparison; the adopted upper rule also runs through the full engine in the [replay of record](report.md).
- Saved operational history is a counts-only read-only export on September 30: `live:strict` has 529 ticks from September 28 14:40 to September 30 10:40 PT; `shadow:strict` has 886 ticks from September 25 12:50 to September 28 14:35 PT. Namespaces are evaluated separately, with no gaps or duplicate instants. Four live and five shadow rows have unavailable capture; they are excluded from numerical firing and never interpreted as zero or verified healthy. See [provenance](data/match-rate-bound-provenance.md).
- All times here are Pacific (UTC−07:00). The export’s `pt` strings carry a misleading `Z` suffix on Pacific wall times; the replay uses the integer Unix `tick` as the authoritative instant.
- A **capture episode** below is a maximal run of consecutive firing five-minute ticks. Its end is the last firing tick, inclusive; it is not the recovery notification time. Healthy, unavailable, zero-order or missing ticks split runs. Severity changes do not split runs. This same definition makes historical and live comparisons comparable. Full-engine incidents can bridge up to two healthy ticks and include other causes; they are reported separately.
- **Peak** means the smallest decision statistic (ratio for current; bound for Wilson), taking the earliest tie. Orders, matched, ratio and bound are all from that single peak tick. Every episode’s start/end/peak values appear below and at full precision in the TSV/JSON. Bounds shown for the current rule are 95% lower bounds for reference only.

## Why the proposed lower-bound direction fails

For matched count k, orders n, p = k/n, and z = NormalDist().inv_cdf(confidence), the one-sided Wilson lower bound is:

`L = (p + z²/(2n) − z·sqrt(p(1−p)/n + z²/(4n²))) / (1 + z²/n)`

At 95% one-sided confidence z = 1.644854 (not the two-sided 95% value 1.96). An empty sample returns no bound. Because L ≤ p, every existing capture breach with p < 70% also breaches L < 70%; dropping the minimum order count only adds eligibility. Raising confidence makes L smaller, and raising the floor also increases firing. For 9/13, L95 = **46.4774%**, L90 = **51.4665%**, L99 = **37.9250%**. Even 13/13 fires with L99 < 80%. No parameter among the requested lower-bound variants can suppress the known false alarms.

The upper comparators use `U = 1 − L(n−k, n)` and fire when U is below the chosen floor. Equivalently, the one-sided lower bound on the **unmatched** share must exceed one minus that floor. This requires evidence of a shortfall and has the intended small-sample behavior. The September 30 decision amendment explicitly corrects the original lower-bound direction error.

| Variant | Rule | Minimum orders | P1 orders |
|---|---|---:|---:|
| current | matched/orders < 70% | 10 | 20 |
| lower95-floor70 | L95 < 70% | 1 | 20 |
| lower90-floor70 | L90 < 70% | 1 | 20 |
| lower95-floor75 | L95 < 75% | 1 | 20 |
| lower99-floor80 | L99 < 80% | 1 | 20 |
| upper95-floor70 (original comparator) | U95 < 70% | 1 | 20 |
| upper95-floor75 | U95 < 75% | 1 | 20 |
| upper95-floor78 | U95 < 78% | 1 | 20 |
| upper95-floor80 | U95 < 80% | 1 | 20 |
| upper90-floor75 (ADOPTED) | U90 < 75% | 1 | 20 |

The shared detector emits `capture_below_floor`; Wilson results include `capture_rule`, `capture_confidence`, `capture_floor` and `capture_bound` for operators. The adopted parameter report marks upper90-floor75 as ADOPTED. The Slack renderer still accepts the legacy reason identifier on older stored incidents.

## Firing episodes and ticks

Each cell is **episodes / firing ticks**. Counts are capture-only, with no source-failure or recovery-held ticks included.

| Variant | History +0 min | History +5 min | History +15 min | Live | Shadow |
|---|---:|---:|---:|---:|---:|
| current | 2 / 156 | 2 / 157 | 2 / 159 | 1 / 8 | 0 / 0 |
| lower95-floor70 | 15 / 269 | 14 / 277 | 15 / 296 | 3 / 33 | 5 / 25 |
| lower90-floor70 | 7 / 201 | 8 / 205 | 10 / 219 | 2 / 24 | 1 / 14 |
| lower95-floor75 | 26 / 393 | 27 / 410 | 43 / 438 | 3 / 45 | 5 / 59 |
| lower99-floor80 | 46 / 1475 | 48 / 1502 | 58 / 1553 | 26 / 194 | 12 / 185 |
| upper95-floor70 | 1 / 152 | 1 / 152 | 1 / 152 | 0 / 0 | 0 / 0 |
| upper95-floor75 | 1 / 153 | 1 / 153 | 1 / 153 | 0 / 0 | 0 / 0 |
| upper95-floor78 | 1 / 153 | 1 / 154 | 1 / 154 | 0 / 0 | 0 / 0 |
| upper95-floor80 | 1 / 154 | 1 / 155 | 1 / 155 | 0 / 0 | 0 / 0 |
| upper90-floor75 | 1 / 153 | 1 / 153 | 1 / 154 | 0 / 0 | 0 / 0 |

The capture-only baseline has 156 firing ticks at delay 0: 154 on September 15 and two at September 16 00:35–00:40. The saved live baseline fires eight ticks September 30 01:35–02:10; these are the triggering ticks, not the user-reported 01:35–02:25 incident lifecycle.

## Known false alarms

| Variant | Sep 16 00:35, delay 0 (9/13) | Sep 30 01:35 live (9/13) |
|---|---|---|
| current | FIRES; bound 46.4774% | FIRES; bound 46.4774% |
| lower95-floor70 | FIRES; bound 46.4774% | FIRES; bound 46.4774% |
| lower90-floor70 | FIRES; bound 51.4665% | FIRES; bound 51.4665% |
| lower95-floor75 | FIRES; bound 46.4774% | FIRES; bound 46.4774% |
| lower99-floor80 | FIRES; bound 37.9250% | FIRES; bound 37.9250% |
| upper95-floor70 | quiet; bound 85.3585% | quiet; bound 85.3585% |
| upper95-floor75 | quiet; bound 85.3585% | quiet; bound 85.3585% |
| upper95-floor78 | quiet; bound 85.3585% | quiet; bound 85.3585% |
| upper95-floor80 | quiet; bound 85.3585% | quiet; bound 85.3585% |
| upper90-floor75 | quiet; bound 82.6810% | quiet; bound 82.6810% |

The JSON also records the exact historical case tick at delays 5 and 15; delayed inputs can differ from 9/13. The 9/13 case is not substituted into delayed data.

## September 15 defect and detection latency

The engine makes capture available starting **September 15 00:00**, not September 16. Before September 15 it emits `capture_unavailable_order_id_defect`; that earlier unavailable period cannot test numerical match-rate sensitivity. On September 15 the saved counts can be evaluated directly, treating their shortfall as measured. Every variant first fires at **00:00 PT**, with **0/22** at delay 0 and **0/20** at delays 5 and 15; all are P1. Thus the delay from the first evaluable tick is **0 minutes for every variant**. The defect is already present at that boundary: actual latency from defect onset is unknown, not proven zero. In the full engine the measurement incident was already open from the earlier unavailable period.

At daytime volume, the observed September 15 12:00 delay-0 tick is **26/54 = 48.15%**, close to the approximately 46.9% defect magnitude in the background. U95 is **59.15%**, so the original upper95-floor70 comparator also fires P1 at that tick. Its capture episode runs 00:00–12:35 (152 ticks), versus 00:00–12:45 (154 ticks) for current. All three delay runs retain 152 firing ticks for that original comparator. These data show first-tick detection of the existing defect, but cannot establish latency for a newly starting 46.9% defect diluted into a previously healthy three-hour window.

| Upper variant | Sep 15 first fire PT (+0 / +5 / +15 min) | Sep 15 12:00 PT, delay 0 (26/54) |
|---|---|---|
| upper95-floor70 | 00:00 / 00:00 / 00:00 | FIRES P1; U=59.1509% |
| upper95-floor75 | 00:00 / 00:00 / 00:00 | FIRES P1; U=59.1509% |
| upper95-floor78 | 00:00 / 00:00 / 00:00 | FIRES P1; U=59.1509% |
| upper95-floor80 | 00:00 / 00:00 / 00:00 | FIRES P1; U=59.1509% |
| upper90-floor75 | 00:00 / 00:00 / 00:00 | FIRES P1; U=56.7873% |

## Firing thresholds by sample size

Each cell shows the **largest matched count / orders (ratio)** that still fires. The next integer matched count is quiet; comparisons use unrounded bounds and strict `<`. The current ratio rule and original upper comparator are included as references.

| Variant | n=13 | n=20 | n=40 | n=80 | n=150 |
|---|---:|---:|---:|---:|---:|
| current | 9/13 (69.23%) | 13/20 (65.00%) | 27/40 (67.50%) | 55/80 (68.75%) | 104/150 (69.33%) |
| upper95-floor70 | 6/13 (46.15%) | 10/20 (50.00%) | 23/40 (57.50%) | 49/80 (61.25%) | 95/150 (63.33%) |
| upper95-floor75 | 7/13 (53.85%) | 11/20 (55.00%) | 25/40 (62.50%) | 53/80 (66.25%) | 103/150 (68.67%) |
| upper95-floor78 | 7/13 (53.85%) | 12/20 (60.00%) | 26/40 (65.00%) | 56/80 (70.00%) | 108/150 (72.00%) |
| upper95-floor80 | 8/13 (61.54%) | 13/20 (65.00%) | 27/40 (67.50%) | 58/80 (72.50%) | 111/150 (74.00%) |
| upper90-floor75 | 7/13 (53.85%) | 12/20 (60.00%) | 26/40 (65.00%) | 55/80 (68.75%) | 105/150 (70.00%) |

All four higher-floor variants meet the requested minimum daytime firing threshold of about 66% at n=80. **upper90-floor75** matches the current maximum exactly (55/80 = 68.75%) while retaining the 7/13 small-sample cutoff shared with upper95-floor75 and upper95-floor78. upper95-floor75 only reaches 53/80 (66.25%); upper95-floor78 reaches 56/80 (70%) and upper95-floor80 reaches 58/80 (72.5%). The recommended 90% confidence trades stronger evidence requirements for daytime sensitivity at a lower 75% floor. At n=150 its cutoff is 70%, versus 72% for upper95-floor78; it is therefore closer to the current rule over both daytime volumes. No constraint is relaxed. The threshold tends toward 75% as volume increases, so this does not preserve an exact 70% threshold at arbitrarily large volumes.

## Typical samples

| Orders | Matched | Ratio | L90 | L95 | L99 | U95 (diagnostic) |
|---:|---:|---:|---:|---:|---:|---:|
| 13 | 9 | 69.2308% | 51.4665% | 46.4774% | 37.9250% | 85.3585% |
| 15 | 10 | 66.6667% | 50.1220% | 45.5172% | 37.5756% | 82.7225% |
| 20 | 14 | 70.0000% | 55.7675% | 51.6196% | 44.1682% | 83.6141% |
| 40 | 28 | 70.0000% | 60.0763% | 57.1292% | 51.6182% | 80.3367% |
| 80 | 56 | 70.0000% | 63.0856% | 61.0316% | 57.1282% | 77.6599% |
| 13 | 6 | 46.1538% | 29.8837% | 26.1148% | 20.2332% | 67.5180% |
| 20 | 9 | 45.0000% | 31.6694% | 28.4123% | 23.0816% | 62.7792% |

## Overnight behavior and limits

Overnight here means 00:00–05:55 PT. The live export covers two such nights (144 ticks) and shadow covers three (216 ticks).

| Variant | Live overnight firing ticks / 144 | Shadow overnight firing ticks / 216 |
|---|---:|---:|
| current | 8 | 0 |
| lower95-floor70 | 32 | 25 |
| lower90-floor70 | 24 | 14 |
| lower95-floor75 | 42 | 59 |
| lower99-floor80 | 127 | 148 |
| upper95-floor70 | 0 | 0 |
| upper95-floor75 | 0 | 0 |
| upper95-floor78 | 0 | 0 |
| upper95-floor80 | 0 | 0 |
| upper90-floor75 | 0 | 0 |

As a conditional model, exact binomial enumeration for one independent 13-order window gives the probabilities below. The assumed healthy match rate is 86%, 90% or 95%; these are illustrative baseline values, not a fitted same-hour model.

| Variant | Largest matched count that fires, n=13 | P(fire), p=.86 | p=.90 | p=.95 |
|---|---:|---:|---:|---:|
| current | 9 | 9.671777% | 3.416072% | 0.310300% |
| lower95-floor70 | 11 | 56.135194% | 37.865502% | 13.542386% |
| lower90-floor70 | 11 | 56.135194% | 37.865502% | 13.542386% |
| lower95-floor75 | 12 | 85.923980% | 74.581342% | 48.665792% |
| lower99-floor80 | 13 | 100.000000% | 100.000000% | 100.000000% |
| upper95-floor70 | 6 | 0.082980% | 0.009929% | 0.000103% |
| upper95-floor75 | 7 | 0.532527% | 0.092004% | 0.001975% |
| upper95-floor78 | 7 | 0.532527% | 0.092004% | 0.001975% |
| upper95-floor80 | 8 | 2.603652% | 0.646016% | 0.028657% |
| upper90-floor75 | 7 | 0.532527% | 0.092004% | 0.001975% |

Five-minute windows overlap heavily; these probabilities are **not nightly alert rates**, and 95% is not a 5% sequential false-alarm guarantee. Thank-you-page misses may also be correlated. Five operational nights and eight post-defect historical days cannot establish future false-alarm rates. Additional firing episodes from lower bounds are not automatically all proven false alarms; only the two named 9/13 examples have that classification. No service or customer-level investigation was performed.

## Full historical incident-engine cross-check

All causes are enabled; full-history measurements include the 15 days of unavailable capture before September 15. Alert ticks below include every measurement reason; held ticks are recovery holds only. The JSON includes every measurement incident’s start, last breach, recovery and severity.

| Delay min | Variant | Measurement incidents | Alert ticks | Held ticks | CVR held checks |
|---:|---|---:|---:|---:|---:|
| 0 | current | 2 | 4476 | 4 | 357 |
| 0 | lower95-floor70 | 12 | 4589 | 27 | 368 |
| 0 | lower90-floor70 | 6 | 4521 | 14 | 363 |
| 0 | lower95-floor75 | 21 | 4713 | 46 | 377 |
| 0 | lower99-floor80 | 30 | 5795 | 79 | 465 |
| 5 | current | 2 | 4477 | 4 | 357 |
| 5 | lower95-floor70 | 11 | 4597 | 27 | 370 |
| 5 | lower90-floor70 | 6 | 4525 | 14 | 364 |
| 5 | lower95-floor75 | 22 | 4730 | 49 | 383 |
| 5 | lower99-floor80 | 30 | 5822 | 82 | 468 |
| 15 | current | 1 | 6912 | 0 | 552 |
| 15 | lower95-floor70 | 1 | 6912 | 0 | 552 |
| 15 | lower90-floor70 | 1 | 6912 | 0 | 552 |
| 15 | lower95-floor75 | 1 | 6912 | 0 | 552 |
| 15 | lower99-floor80 | 1 | 6912 | 0 | 552 |

The +15-minute full-engine run remains continuously in alert because the induced delivery lag exceeds the existing ten-minute limit. Its single incident therefore conceals numerical capture differences; the capture-only tables above isolate those differences. Neither operational export supplies all inputs needed for a full-engine counterfactual, so it is used only for the requested per-tick capture evaluation.

## Verification

Automated tests cover one-sided known values and empty samples, invalid parameters, adopted upper-bound boundaries, historical ratio compatibility, the minimum and P1/P2 split, confidence/floor changes, three-tick recovery, missing/unavailable input, checkpoint compatibility, episode gaps and peaks, the upper comparator, and saved historical/live case counts. Existing tests check the primary replay TSVs byte for byte. The full offline suite also covers renderer/investigator and monitor behavior; the optional local Postgres integration test is skipped when its local dependencies are absent.

A separate arithmetic audit inverted the binomial score test at each floor, without calling the Wilson bound implementation: all **91,910** dataset/variant tick evaluations reproduce the reported firing and episode counts. Manual review checked the confidence-tail direction, source timestamp interpretation, both 9/13 cases, the September 15 daytime sample and onset limitation. The original replay and new report are regenerated to check artifact stability before committing. No network, credentials, live configuration changes or external messages are involved.

## Every capture episode

All dates/times are Pacific, 2026. A sample cell is **matched/orders; ratio; bound**. The peak tick is included separately. “P1 ticks” uses the unchanged 20-order split. End times are inclusive; no interval duration is inferred by subtracting endpoints.

### historical-delay0 — current

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/22; 0.00%; 0.00% | 09-15 12:45 | 35/51; 68.63%; 57.23% | 09-15 00:00 | 0/22; 0.00%; 0.00% | 154 | 114 |
| 09-16 00:35 | 9/13; 69.23%; 46.48% | 09-16 00:40 | 8/12; 66.67%; 43.15% | 09-16 00:40 | 8/12; 66.67%; 43.15% | 2 | 0 |

### historical-delay0 — lower95-floor70

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/22; 0.00%; 0.00% | 09-15 13:00 | 40/51; 78.43%; 67.66% | 09-15 00:00 | 0/22; 0.00%; 0.00% | 157 | 117 |
| 09-15 23:00 | 18/21; 85.71%; 69.13% | 09-15 23:05 | 18/21; 85.71%; 69.13% | 09-15 23:00 | 18/21; 85.71%; 69.13% | 2 | 2 |
| 09-15 23:40 | 17/20; 85.00%; 67.82% | 09-16 01:50 | 13/15; 86.67%; 66.64% | 09-16 00:40 | 8/12; 66.67%; 43.15% | 27 | 1 |
| 09-16 02:35 | 15/17; 88.24%; 69.94% | 09-16 02:35 | 15/17; 88.24%; 69.94% | 09-16 02:35 | 15/17; 88.24%; 69.94% | 1 | 0 |
| 09-17 01:45 | 15/17; 88.24%; 69.94% | 09-17 01:45 | 15/17; 88.24%; 69.94% | 09-17 01:45 | 15/17; 88.24%; 69.94% | 1 | 0 |
| 09-17 01:55 | 13/15; 86.67%; 66.64% | 09-17 02:20 | 13/15; 86.67%; 66.64% | 09-17 02:10 | 12/14; 85.71%; 64.71% | 6 | 0 |
| 09-17 02:45 | 11/12; 91.67%; 69.88% | 09-17 02:50 | 11/12; 91.67%; 69.88% | 09-17 02:45 | 11/12; 91.67%; 69.88% | 2 | 0 |
| 09-17 20:25 | 33/41; 80.49%; 68.56% | 09-17 20:40 | 34/42; 80.95%; 69.24% | 09-17 20:35 | 33/42; 78.57%; 66.60% | 4 | 4 |
| 09-17 20:50 | 34/42; 80.95%; 69.24% | 09-17 21:30 | 33/41; 80.49%; 68.56% | 09-17 21:00 | 31/39; 79.49%; 67.11% | 9 | 9 |
| 09-18 00:40 | 17/20; 85.00%; 67.82% | 09-18 03:05 | 18/21; 85.71%; 69.13% | 09-18 01:00 | 16/21; 76.19%; 58.51% | 30 | 29 |
| 09-20 01:20 | 11/12; 91.67%; 69.88% | 09-20 01:20 | 11/12; 91.67%; 69.88% | 09-20 01:20 | 11/12; 91.67%; 69.88% | 1 | 0 |
| 09-20 02:45 | 12/14; 85.71%; 64.71% | 09-20 04:50 | 22/26; 84.62%; 69.81% | 09-20 02:50 | 11/14; 78.57%; 56.80% | 26 | 8 |
| 09-20 05:00 | 22/26; 84.62%; 69.81% | 09-20 05:00 | 22/26; 84.62%; 69.81% | 09-20 05:00 | 22/26; 84.62%; 69.81% | 1 | 1 |
| 09-21 11:50 | 32/39; 82.05%; 69.98% | 09-21 11:50 | 32/39; 82.05%; 69.98% | 09-21 11:50 | 32/39; 82.05%; 69.98% | 1 | 1 |
| 09-22 18:25 | 18/21; 85.71%; 69.13% | 09-22 18:25 | 18/21; 85.71%; 69.13% | 09-22 18:25 | 18/21; 85.71%; 69.13% | 1 | 1 |

### historical-delay0 — lower90-floor70

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/22; 0.00%; 0.00% | 09-15 12:55 | 39/53; 73.58%; 65.20% | 09-15 00:00 | 0/22; 0.00%; 0.00% | 156 | 116 |
| 09-15 23:45 | 15/18; 83.33%; 69.42% | 09-16 01:15 | 12/15; 80.00%; 64.13% | 09-16 00:40 | 8/12; 66.67%; 48.18% | 19 | 0 |
| 09-17 20:35 | 33/42; 78.57%; 69.46% | 09-17 20:35 | 33/42; 78.57%; 69.46% | 09-17 20:35 | 33/42; 78.57%; 69.46% | 1 | 1 |
| 09-18 00:45 | 17/21; 80.95%; 67.90% | 09-18 01:15 | 18/22; 81.82%; 69.20% | 09-18 01:00 | 16/21; 76.19%; 62.66% | 7 | 6 |
| 09-18 02:40 | 18/22; 81.82%; 69.20% | 09-18 02:55 | 18/22; 81.82%; 69.20% | 09-18 02:40 | 18/22; 81.82%; 69.20% | 4 | 4 |
| 09-20 02:50 | 11/14; 78.57%; 61.94% | 09-20 03:50 | 14/17; 82.35%; 67.83% | 09-20 02:50 | 11/14; 78.57%; 61.94% | 13 | 0 |
| 09-20 04:05 | 15/18; 83.33%; 69.42% | 09-20 04:05 | 15/18; 83.33%; 69.42% | 09-20 04:05 | 15/18; 83.33%; 69.42% | 1 | 0 |

### historical-delay0 — lower95-floor75

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/22; 0.00%; 0.00% | 09-15 13:20 | 43/51; 84.31%; 74.24% | 09-15 00:00 | 0/22; 0.00%; 0.00% | 161 | 121 |
| 09-15 19:50 | 24/28; 85.71%; 71.71% | 09-15 19:50 | 24/28; 85.71%; 71.71% | 09-15 19:50 | 24/28; 85.71%; 71.71% | 1 | 1 |
| 09-15 22:20 | 23/26; 88.46%; 74.38% | 09-15 22:45 | 21/24; 87.50%; 72.51% | 09-15 22:35 | 21/24; 87.50%; 72.51% | 6 | 6 |
| 09-15 22:55 | 20/23; 86.96%; 71.47% | 09-16 02:40 | 16/18; 88.89%; 71.36% | 09-16 00:40 | 8/12; 66.67%; 43.15% | 46 | 10 |
| 09-17 00:15 | 23/26; 88.46%; 74.38% | 09-17 01:00 | 22/25; 88.00%; 73.48% | 09-17 00:25 | 21/24; 87.50%; 72.51% | 10 | 10 |
| 09-17 01:20 | 19/21; 90.48%; 74.92% | 09-17 02:50 | 11/12; 91.67%; 69.88% | 09-17 02:10 | 12/14; 85.71%; 64.71% | 19 | 2 |
| 09-17 18:55 | 40/48; 83.33%; 72.76% | 09-17 19:05 | 39/46; 84.78%; 74.17% | 09-17 18:55 | 40/48; 83.33%; 72.76% | 3 | 3 |
| 09-17 19:40 | 39/47; 82.98%; 72.23% | 09-17 19:45 | 39/47; 82.98%; 72.23% | 09-17 19:40 | 39/47; 82.98%; 72.23% | 2 | 2 |
| 09-17 20:10 | 36/42; 85.71%; 74.68% | 09-17 21:45 | 36/42; 85.71%; 74.68% | 09-17 20:35 | 33/42; 78.57%; 66.60% | 20 | 20 |
| 09-17 23:05 | 23/26; 88.46%; 74.38% | 09-17 23:15 | 23/26; 88.46%; 74.38% | 09-17 23:05 | 23/26; 88.46%; 74.38% | 3 | 3 |
| 09-18 00:10 | 20/23; 86.96%; 71.47% | 09-18 03:15 | 19/21; 90.48%; 74.92% | 09-18 01:00 | 16/21; 76.19%; 58.51% | 38 | 37 |
| 09-18 03:25 | 19/21; 90.48%; 74.92% | 09-18 03:30 | 19/21; 90.48%; 74.92% | 09-18 03:25 | 19/21; 90.48%; 74.92% | 2 | 2 |
| 09-19 19:45 | 25/29; 86.21%; 72.58% | 09-19 19:45 | 25/29; 86.21%; 72.58% | 09-19 19:45 | 25/29; 86.21%; 72.58% | 1 | 1 |
| 09-20 00:55 | 14/15; 93.33%; 74.92% | 09-20 01:20 | 11/12; 91.67%; 69.88% | 09-20 01:20 | 11/12; 91.67%; 69.88% | 6 | 0 |
| 09-20 02:20 | 13/14; 92.86%; 73.44% | 09-20 05:15 | 27/31; 87.10%; 74.17% | 09-20 02:50 | 11/14; 78.57%; 56.80% | 36 | 13 |
| 09-21 01:05 | 19/21; 90.48%; 74.92% | 09-21 01:15 | 18/20; 90.00%; 73.83% | 09-21 01:10 | 18/20; 90.00%; 73.83% | 3 | 3 |
| 09-21 03:30 | 19/21; 90.48%; 74.92% | 09-21 03:40 | 19/21; 90.48%; 74.92% | 09-21 03:35 | 18/20; 90.00%; 73.83% | 3 | 3 |
| 09-21 11:20 | 37/44; 84.09%; 73.09% | 09-21 12:50 | 41/49; 83.67%; 73.28% | 09-21 11:50 | 32/39; 82.05%; 69.98% | 19 | 19 |
| 09-22 17:50 | 18/20; 90.00%; 73.83% | 09-22 17:55 | 18/20; 90.00%; 73.83% | 09-22 17:50 | 18/20; 90.00%; 73.83% | 2 | 2 |
| 09-22 18:25 | 18/21; 85.71%; 69.13% | 09-22 18:25 | 18/21; 85.71%; 69.13% | 09-22 18:25 | 18/21; 85.71%; 69.13% | 1 | 1 |
| 09-23 05:50 | 32/37; 86.49%; 74.74% | 09-23 05:50 | 32/37; 86.49%; 74.74% | 09-23 05:50 | 32/37; 86.49%; 74.74% | 1 | 1 |
| 09-23 07:00 | 40/47; 85.11%; 74.67% | 09-23 07:00 | 40/47; 85.11%; 74.67% | 09-23 07:00 | 40/47; 85.11%; 74.67% | 1 | 1 |
| 09-23 07:15 | 40/47; 85.11%; 74.67% | 09-23 07:15 | 40/47; 85.11%; 74.67% | 09-23 07:15 | 40/47; 85.11%; 74.67% | 1 | 1 |
| 09-23 07:25 | 39/46; 84.78%; 74.17% | 09-23 07:30 | 39/46; 84.78%; 74.17% | 09-23 07:25 | 39/46; 84.78%; 74.17% | 2 | 2 |
| 09-23 07:40 | 39/46; 84.78%; 74.17% | 09-23 07:40 | 39/46; 84.78%; 74.17% | 09-23 07:40 | 39/46; 84.78%; 74.17% | 1 | 1 |
| 09-23 23:35 | 22/25; 88.00%; 73.48% | 09-23 23:55 | 17/19; 89.47%; 72.65% | 09-23 23:40 | 21/24; 87.50%; 72.51% | 5 | 4 |

### historical-delay0 — lower99-floor80

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/22; 0.00%; 0.00% | 09-15 13:35 | 45/50; 90.00%; 75.94% | 09-15 00:00 | 0/22; 0.00%; 0.00% | 164 | 124 |
| 09-15 14:45 | 42/45; 93.33%; 79.28% | 09-16 03:35 | 21/21; 100.00%; 79.51% | 09-16 00:40 | 8/12; 66.67%; 34.70% | 155 | 112 |
| 09-16 03:45 | 19/19; 100.00%; 77.83% | 09-16 03:55 | 20/20; 100.00%; 78.70% | 09-16 03:45 | 19/19; 100.00%; 77.83% | 3 | 1 |
| 09-16 10:25 | 43/46; 93.48%; 79.68% | 09-16 10:40 | 43/46; 93.48%; 79.68% | 09-16 10:35 | 43/47; 91.49%; 77.27% | 4 | 4 |
| 09-16 11:25 | 45/49; 91.84%; 78.09% | 09-16 11:25 | 45/49; 91.84%; 78.09% | 09-16 11:25 | 45/49; 91.84%; 78.09% | 1 | 1 |
| 09-16 16:00 | 34/36; 94.44%; 78.52% | 09-16 18:30 | 43/46; 93.48%; 79.68% | 09-16 17:00 | 37/41; 90.24%; 74.39% | 31 | 31 |
| 09-16 18:45 | 43/46; 93.48%; 79.68% | 09-16 18:45 | 43/46; 93.48%; 79.68% | 09-16 18:45 | 43/46; 93.48%; 79.68% | 1 | 1 |
| 09-16 21:55 | 37/39; 94.87%; 79.96% | 09-16 22:50 | 35/37; 94.59%; 79.02% | 09-16 22:40 | 35/38; 92.11%; 75.98% | 12 | 12 |
| 09-16 23:10 | 34/36; 94.44%; 78.52% | 09-16 23:10 | 34/36; 94.44%; 78.52% | 09-16 23:10 | 34/36; 94.44%; 78.52% | 1 | 1 |
| 09-16 23:25 | 34/36; 94.44%; 78.52% | 09-17 04:30 | 18/18; 100.00%; 76.88% | 09-17 02:10 | 12/14; 85.71%; 54.77% | 62 | 25 |
| 09-17 10:45 | 48/52; 92.31%; 79.22% | 09-17 13:40 | 41/44; 93.18%; 78.86% | 09-17 11:30 | 47/53; 88.68%; 74.81% | 36 | 36 |
| 09-17 16:30 | 41/44; 93.18%; 78.86% | 09-17 23:30 | 24/25; 96.00%; 76.18% | 09-17 20:35 | 33/42; 78.57%; 61.07% | 85 | 85 |
| 09-17 23:40 | 22/23; 95.65%; 74.51% | 09-18 09:50 | 76/85; 89.41%; 79.16% | 09-18 01:00 | 16/21; 76.19%; 50.81% | 123 | 122 |
| 09-18 10:40 | 72/80; 90.00%; 79.50% | 09-18 10:55 | 74/83; 89.16%; 78.70% | 09-18 10:45 | 72/81; 88.89%; 78.22% | 4 | 4 |
| 09-18 13:05 | 55/60; 91.67%; 79.55% | 09-18 13:30 | 47/51; 92.16%; 78.86% | 09-18 13:15 | 52/57; 91.23%; 78.59% | 6 | 6 |
| 09-18 23:25 | 38/41; 92.68%; 77.52% | 09-18 23:25 | 38/41; 92.68%; 77.52% | 09-18 23:25 | 38/41; 92.68%; 77.52% | 1 | 1 |
| 09-19 00:50 | 28/29; 96.55%; 78.94% | 09-19 05:05 | 43/46; 93.48%; 79.68% | 09-19 01:55 | 20/22; 90.91%; 67.72% | 52 | 52 |
| 09-19 05:30 | 48/52; 92.31%; 79.22% | 09-19 06:05 | 63/70; 90.00%; 78.60% | 09-19 05:40 | 52/59; 88.14%; 75.03% | 8 | 8 |
| 09-19 17:00 | 46/50; 92.00%; 78.48% | 09-19 17:20 | 42/45; 93.33%; 79.28% | 09-19 17:05 | 45/49; 91.84%; 78.09% | 5 | 5 |
| 09-19 17:50 | 39/42; 92.86%; 77.98% | 09-19 17:50 | 39/42; 92.86%; 77.98% | 09-19 17:50 | 39/42; 92.86%; 77.98% | 1 | 1 |
| 09-19 18:35 | 35/37; 94.59%; 79.02% | 09-20 05:40 | 36/39; 92.31%; 76.52% | 09-20 02:50 | 11/14; 78.57%; 47.52% | 134 | 83 |
| 09-20 23:15 | 37/39; 94.87%; 79.96% | 09-20 23:25 | 37/39; 94.87%; 79.96% | 09-20 23:15 | 37/39; 94.87%; 79.96% | 3 | 3 |
| 09-20 23:40 | 35/37; 94.59%; 79.02% | 09-21 00:20 | 32/34; 94.12%; 77.44% | 09-20 23:55 | 29/31; 93.55%; 75.60% | 9 | 9 |
| 09-21 00:35 | 29/30; 96.67%; 79.53% | 09-21 04:15 | 29/30; 96.67%; 79.53% | 09-21 01:10 | 18/20; 90.00%; 65.23% | 45 | 29 |
| 09-21 04:35 | 34/36; 94.44%; 78.52% | 09-21 05:15 | 42/45; 93.33%; 79.28% | 09-21 05:05 | 35/38; 92.11%; 75.98% | 9 | 9 |
| 09-21 06:15 | 48/52; 92.31%; 79.22% | 09-21 06:20 | 50/54; 92.59%; 79.91% | 09-21 06:15 | 48/52; 92.31%; 79.22% | 2 | 2 |
| 09-21 06:45 | 52/57; 91.23%; 78.59% | 09-21 09:40 | 46/50; 92.00%; 78.48% | 09-21 09:20 | 42/48; 87.50%; 72.51% | 36 | 36 |
| 09-21 09:50 | 43/46; 93.48%; 79.68% | 09-21 09:55 | 44/48; 91.67%; 77.69% | 09-21 09:55 | 44/48; 91.67%; 77.69% | 2 | 2 |
| 09-21 10:15 | 47/51; 92.16%; 78.86% | 09-21 15:05 | 74/82; 90.24%; 79.96% | 09-21 11:50 | 32/39; 82.05%; 64.19% | 59 | 59 |
| 09-21 15:15 | 73/81; 90.12%; 79.73% | 09-21 18:55 | 49/53; 92.45%; 79.57% | 09-21 17:05 | 51/60; 85.00%; 71.43% | 45 | 45 |
| 09-21 19:05 | 49/53; 92.45%; 79.57% | 09-21 19:30 | 49/53; 92.45%; 79.57% | 09-21 19:25 | 46/50; 92.00%; 78.48% | 6 | 6 |
| 09-21 21:30 | 62/68; 91.18%; 79.86% | 09-21 21:35 | 59/65; 90.77%; 79.02% | 09-21 21:35 | 59/65; 90.77%; 79.02% | 2 | 2 |
| 09-21 21:45 | 56/61; 91.80%; 79.86% | 09-21 21:45 | 56/61; 91.80%; 79.86% | 09-21 21:45 | 56/61; 91.80%; 79.86% | 1 | 1 |
| 09-21 21:55 | 55/60; 91.67%; 79.55% | 09-21 22:00 | 53/58; 91.38%; 78.92% | 09-21 22:00 | 53/58; 91.38%; 78.92% | 2 | 2 |
| 09-21 22:10 | 50/54; 92.59%; 79.91% | 09-22 03:50 | 19/19; 100.00%; 77.83% | 09-22 03:05 | 9/9; 100.00%; 62.45% | 69 | 31 |
| 09-22 10:55 | 61/67; 91.04%; 79.59% | 09-22 21:20 | 40/43; 93.02%; 78.43% | 09-22 18:25 | 18/21; 85.71%; 60.95% | 126 | 121 |
| 09-22 21:30 | 33/36; 91.67%; 74.84% | 09-23 02:05 | 18/18; 100.00%; 76.88% | 09-22 23:10 | 16/17; 94.12%; 67.74% | 56 | 26 |
| 09-23 02:15 | 21/21; 100.00%; 79.51% | 09-23 02:35 | 20/21; 95.24%; 72.60% | 09-23 02:35 | 20/21; 95.24%; 72.60% | 5 | 5 |
| 09-23 02:45 | 21/21; 100.00%; 79.51% | 09-23 02:45 | 21/21; 100.00%; 79.51% | 09-23 02:45 | 21/21; 100.00%; 79.51% | 1 | 1 |
| 09-23 03:00 | 21/21; 100.00%; 79.51% | 09-23 03:00 | 21/21; 100.00%; 79.51% | 09-23 03:00 | 21/21; 100.00%; 79.51% | 1 | 1 |
| 09-23 05:05 | 41/45; 91.11%; 76.38% | 09-23 08:40 | 50/54; 92.59%; 79.91% | 09-23 05:50 | 32/37; 86.49%; 68.76% | 44 | 44 |
| 09-23 09:10 | 49/53; 92.45%; 79.57% | 09-23 09:50 | 55/60; 91.67%; 79.55% | 09-23 09:25 | 45/51; 88.24%; 73.94% | 9 | 9 |
| 09-23 15:10 | 49/53; 92.45%; 79.57% | 09-23 15:10 | 49/53; 92.45%; 79.57% | 09-23 15:10 | 49/53; 92.45%; 79.57% | 1 | 1 |
| 09-23 15:35 | 49/53; 92.45%; 79.57% | 09-23 15:35 | 49/53; 92.45%; 79.57% | 09-23 15:35 | 49/53; 92.45%; 79.57% | 1 | 1 |
| 09-23 16:45 | 49/53; 92.45%; 79.57% | 09-23 19:05 | 42/45; 93.33%; 79.28% | 09-23 17:30 | 42/48; 87.50%; 72.51% | 29 | 29 |
| 09-23 22:05 | 39/42; 92.86%; 77.98% | 09-23 23:55 | 17/19; 89.47%; 63.83% | 09-23 23:55 | 17/19; 89.47%; 63.83% | 23 | 22 |

### historical-delay0 — upper95-floor70

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/22; 0.00%; 10.95% | 09-15 12:35 | 32/54; 59.26%; 69.56% | 09-15 06:15 | 0/57; 0.00%; 4.53% | 152 | 112 |

### historical-delay0 — upper95-floor75

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/22; 0.00%; 10.95% | 09-15 12:40 | 34/55; 61.82%; 71.80% | 09-15 06:15 | 0/57; 0.00%; 4.53% | 153 | 113 |

### historical-delay0 — upper95-floor78

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/22; 0.00%; 10.95% | 09-15 12:40 | 34/55; 61.82%; 71.80% | 09-15 06:15 | 0/57; 0.00%; 4.53% | 153 | 113 |

### historical-delay0 — upper95-floor80

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/22; 0.00%; 10.95% | 09-15 12:45 | 35/51; 68.63%; 78.15% | 09-15 06:15 | 0/57; 0.00%; 4.53% | 154 | 114 |

### historical-delay0 — upper90-floor75

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/22; 0.00%; 6.95% | 09-15 12:40 | 34/55; 61.82%; 69.76% | 09-15 06:15 | 0/57; 0.00%; 2.80% | 153 | 113 |

### historical-delay5 — current

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/20; 0.00%; 0.00% | 09-15 12:45 | 34/50; 68.00%; 56.47% | 09-15 00:00 | 0/20; 0.00%; 0.00% | 154 | 112 |
| 09-16 00:35 | 9/13; 69.23%; 46.48% | 09-16 00:45 | 7/11; 63.64%; 39.40% | 09-16 00:45 | 7/11; 63.64%; 39.40% | 3 | 0 |

### historical-delay5 — lower95-floor70

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/20; 0.00%; 0.00% | 09-15 13:00 | 39/50; 78.00%; 67.07% | 09-15 00:00 | 0/20; 0.00%; 0.00% | 157 | 115 |
| 09-15 23:00 | 18/21; 85.71%; 69.13% | 09-15 23:10 | 18/21; 85.71%; 69.13% | 09-15 23:00 | 18/21; 85.71%; 69.13% | 3 | 3 |
| 09-15 23:40 | 17/20; 85.00%; 67.82% | 09-16 01:50 | 13/15; 86.67%; 66.64% | 09-16 00:45 | 7/11; 63.64%; 39.40% | 27 | 1 |
| 09-16 02:40 | 15/17; 88.24%; 69.94% | 09-16 02:45 | 15/17; 88.24%; 69.94% | 09-16 02:40 | 15/17; 88.24%; 69.94% | 2 | 0 |
| 09-17 01:45 | 15/17; 88.24%; 69.94% | 09-17 02:20 | 12/14; 85.71%; 64.71% | 09-17 02:10 | 12/14; 85.71%; 64.71% | 8 | 0 |
| 09-17 02:30 | 11/12; 91.67%; 69.88% | 09-17 02:30 | 11/12; 91.67%; 69.88% | 09-17 02:30 | 11/12; 91.67%; 69.88% | 1 | 0 |
| 09-17 02:45 | 10/11; 90.91%; 67.72% | 09-17 02:50 | 11/12; 91.67%; 69.88% | 09-17 02:45 | 10/11; 90.91%; 67.72% | 2 | 0 |
| 09-17 20:30 | 33/41; 80.49%; 68.56% | 09-17 21:30 | 32/40; 80.00%; 67.85% | 09-17 21:00 | 30/38; 78.95%; 66.34% | 13 | 13 |
| 09-18 00:40 | 17/20; 85.00%; 67.82% | 09-18 03:05 | 18/21; 85.71%; 69.13% | 09-18 01:05 | 16/21; 76.19%; 58.51% | 30 | 26 |
| 09-20 01:05 | 11/12; 91.67%; 69.88% | 09-20 01:05 | 11/12; 91.67%; 69.88% | 09-20 01:05 | 11/12; 91.67%; 69.88% | 1 | 0 |
| 09-20 01:20 | 11/12; 91.67%; 69.88% | 09-20 01:20 | 11/12; 91.67%; 69.88% | 09-20 01:20 | 11/12; 91.67%; 69.88% | 1 | 0 |
| 09-20 02:50 | 11/13; 84.62%; 62.53% | 09-20 05:05 | 22/26; 84.62%; 69.81% | 09-20 02:55 | 11/14; 78.57%; 56.80% | 28 | 9 |
| 09-21 11:50 | 32/39; 82.05%; 69.98% | 09-21 12:00 | 32/39; 82.05%; 69.98% | 09-21 11:50 | 32/39; 82.05%; 69.98% | 3 | 3 |
| 09-22 18:30 | 17/20; 85.00%; 67.82% | 09-22 18:30 | 17/20; 85.00%; 67.82% | 09-22 18:30 | 17/20; 85.00%; 67.82% | 1 | 1 |

### historical-delay5 — lower90-floor70

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/20; 0.00%; 0.00% | 09-15 13:00 | 39/50; 78.00%; 69.67% | 09-15 00:00 | 0/20; 0.00%; 0.00% | 157 | 115 |
| 09-15 23:45 | 14/17; 82.35%; 67.83% | 09-16 01:15 | 11/14; 78.57%; 61.94% | 09-16 00:45 | 7/11; 63.64%; 44.44% | 19 | 0 |
| 09-17 21:00 | 30/38; 78.95%; 69.36% | 09-17 21:00 | 30/38; 78.95%; 69.36% | 09-17 21:00 | 30/38; 78.95%; 69.36% | 1 | 1 |
| 09-18 00:50 | 15/19; 78.95%; 64.92% | 09-18 01:20 | 18/22; 81.82%; 69.20% | 09-18 01:05 | 16/21; 76.19%; 62.66% | 7 | 4 |
| 09-18 02:30 | 18/22; 81.82%; 69.20% | 09-18 02:35 | 18/22; 81.82%; 69.20% | 09-18 02:30 | 18/22; 81.82%; 69.20% | 2 | 2 |
| 09-18 02:45 | 17/21; 80.95%; 67.90% | 09-18 02:55 | 17/21; 80.95%; 67.90% | 09-18 02:45 | 17/21; 80.95%; 67.90% | 3 | 3 |
| 09-20 02:50 | 11/13; 84.62%; 68.04% | 09-20 03:55 | 14/17; 82.35%; 67.83% | 09-20 02:55 | 11/14; 78.57%; 61.94% | 14 | 0 |
| 09-20 04:05 | 15/18; 83.33%; 69.42% | 09-20 04:10 | 15/18; 83.33%; 69.42% | 09-20 04:05 | 15/18; 83.33%; 69.42% | 2 | 0 |

### historical-delay5 — lower95-floor75

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/20; 0.00%; 0.00% | 09-15 13:15 | 41/49; 83.67%; 73.28% | 09-15 00:00 | 0/20; 0.00%; 0.00% | 160 | 118 |
| 09-15 19:50 | 23/26; 88.46%; 74.38% | 09-15 19:50 | 23/26; 88.46%; 74.38% | 09-15 19:50 | 23/26; 88.46%; 74.38% | 1 | 1 |
| 09-15 20:00 | 22/25; 88.00%; 73.48% | 09-15 20:00 | 22/25; 88.00%; 73.48% | 09-15 20:00 | 22/25; 88.00%; 73.48% | 1 | 1 |
| 09-15 22:25 | 23/26; 88.46%; 74.38% | 09-15 22:45 | 21/24; 87.50%; 72.51% | 09-15 22:35 | 21/24; 87.50%; 72.51% | 5 | 5 |
| 09-15 23:00 | 18/21; 85.71%; 69.13% | 09-16 02:45 | 15/17; 88.24%; 69.94% | 09-16 00:45 | 7/11; 63.64%; 39.40% | 46 | 9 |
| 09-17 00:15 | 23/26; 88.46%; 74.38% | 09-17 01:00 | 22/25; 88.00%; 73.48% | 09-17 00:25 | 20/23; 86.96%; 71.47% | 10 | 10 |
| 09-17 01:20 | 19/21; 90.48%; 74.92% | 09-17 02:50 | 11/12; 91.67%; 69.88% | 09-17 02:10 | 12/14; 85.71%; 64.71% | 19 | 1 |
| 09-17 18:55 | 40/47; 85.11%; 74.67% | 09-17 19:10 | 39/46; 84.78%; 74.17% | 09-17 19:00 | 40/48; 83.33%; 72.76% | 4 | 4 |
| 09-17 19:20 | 39/46; 84.78%; 74.17% | 09-17 19:20 | 39/46; 84.78%; 74.17% | 09-17 19:20 | 39/46; 84.78%; 74.17% | 1 | 1 |
| 09-17 19:40 | 39/46; 84.78%; 74.17% | 09-17 19:50 | 38/45; 84.44%; 73.64% | 09-17 19:45 | 37/44; 84.09%; 73.09% | 3 | 3 |
| 09-17 20:00 | 36/42; 85.71%; 74.68% | 09-17 21:50 | 35/41; 85.37%; 74.11% | 09-17 21:00 | 30/38; 78.95%; 66.34% | 23 | 23 |
| 09-17 23:05 | 23/26; 88.46%; 74.38% | 09-17 23:20 | 23/26; 88.46%; 74.38% | 09-17 23:15 | 22/25; 88.00%; 73.48% | 4 | 4 |
| 09-18 00:10 | 19/21; 90.48%; 74.92% | 09-18 03:35 | 19/21; 90.48%; 74.92% | 09-18 01:05 | 16/21; 76.19%; 58.51% | 42 | 37 |
| 09-19 02:00 | 19/21; 90.48%; 74.92% | 09-19 02:00 | 19/21; 90.48%; 74.92% | 09-19 02:00 | 19/21; 90.48%; 74.92% | 1 | 1 |
| 09-19 19:50 | 25/29; 86.21%; 72.58% | 09-19 19:50 | 25/29; 86.21%; 72.58% | 09-19 19:50 | 25/29; 86.21%; 72.58% | 1 | 1 |
| 09-20 00:55 | 14/15; 93.33%; 74.92% | 09-20 01:20 | 11/12; 91.67%; 69.88% | 09-20 01:05 | 11/12; 91.67%; 69.88% | 6 | 0 |
| 09-20 02:25 | 13/14; 92.86%; 73.44% | 09-20 05:15 | 25/29; 86.21%; 72.58% | 09-20 02:55 | 11/14; 78.57%; 56.80% | 35 | 11 |
| 09-21 01:05 | 19/21; 90.48%; 74.92% | 09-21 01:15 | 17/19; 89.47%; 72.65% | 09-21 01:15 | 17/19; 89.47%; 72.65% | 3 | 2 |
| 09-21 03:05 | 13/14; 92.86%; 73.44% | 09-21 03:10 | 14/15; 93.33%; 74.92% | 09-21 03:05 | 13/14; 92.86%; 73.44% | 2 | 0 |
| 09-21 03:35 | 18/20; 90.00%; 73.83% | 09-21 03:45 | 19/21; 90.48%; 74.92% | 09-21 03:35 | 18/20; 90.00%; 73.83% | 3 | 3 |
| 09-21 11:20 | 36/42; 85.71%; 74.68% | 09-21 13:00 | 40/47; 85.11%; 74.67% | 09-21 11:50 | 32/39; 82.05%; 69.98% | 21 | 21 |
| 09-22 17:50 | 18/20; 90.00%; 73.83% | 09-22 17:55 | 18/20; 90.00%; 73.83% | 09-22 17:50 | 18/20; 90.00%; 73.83% | 2 | 2 |
| 09-22 18:10 | 14/15; 93.33%; 74.92% | 09-22 18:10 | 14/15; 93.33%; 74.92% | 09-22 18:10 | 14/15; 93.33%; 74.92% | 1 | 0 |
| 09-22 18:30 | 17/20; 85.00%; 67.82% | 09-22 18:30 | 17/20; 85.00%; 67.82% | 09-22 18:30 | 17/20; 85.00%; 67.82% | 1 | 1 |
| 09-23 05:55 | 32/37; 86.49%; 74.74% | 09-23 05:55 | 32/37; 86.49%; 74.74% | 09-23 05:55 | 32/37; 86.49%; 74.74% | 1 | 1 |
| 09-23 07:05 | 40/47; 85.11%; 74.67% | 09-23 07:40 | 38/45; 84.44%; 73.64% | 09-23 07:30 | 37/44; 84.09%; 73.09% | 8 | 8 |
| 09-23 23:30 | 23/26; 88.46%; 74.38% | 09-23 23:55 | 17/19; 89.47%; 72.65% | 09-23 23:40 | 21/24; 87.50%; 72.51% | 6 | 5 |

### historical-delay5 — lower99-floor80

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/20; 0.00%; 0.00% | 09-15 13:35 | 45/50; 90.00%; 75.94% | 09-15 00:00 | 0/20; 0.00%; 0.00% | 164 | 122 |
| 09-15 14:50 | 37/40; 92.50%; 77.03% | 09-16 04:15 | 21/21; 100.00%; 79.51% | 09-16 00:45 | 7/11; 63.64%; 31.15% | 162 | 115 |
| 09-16 07:55 | 62/68; 91.18%; 79.86% | 09-16 07:55 | 62/68; 91.18%; 79.86% | 09-16 07:55 | 62/68; 91.18%; 79.86% | 1 | 1 |
| 09-16 10:20 | 43/46; 93.48%; 79.68% | 09-16 10:40 | 41/45; 91.11%; 76.38% | 09-16 10:40 | 41/45; 91.11%; 76.38% | 5 | 5 |
| 09-16 11:30 | 42/46; 91.30%; 76.83% | 09-16 11:40 | 42/45; 93.33%; 79.28% | 09-16 11:30 | 42/46; 91.30%; 76.83% | 3 | 3 |
| 09-16 16:05 | 33/35; 94.29%; 78.00% | 09-16 18:55 | 42/45; 93.33%; 79.28% | 09-16 16:55 | 35/39; 89.74%; 73.26% | 35 | 35 |
| 09-16 20:35 | 41/44; 93.18%; 78.86% | 09-16 20:35 | 41/44; 93.18%; 78.86% | 09-16 20:35 | 41/44; 93.18%; 78.86% | 1 | 1 |
| 09-16 21:55 | 37/39; 94.87%; 79.96% | 09-16 22:50 | 34/36; 94.44%; 78.52% | 09-16 22:40 | 34/37; 91.89%; 75.43% | 12 | 12 |
| 09-16 23:15 | 34/36; 94.44%; 78.52% | 09-16 23:15 | 34/36; 94.44%; 78.52% | 09-16 23:15 | 34/36; 94.44%; 78.52% | 1 | 1 |
| 09-16 23:30 | 31/33; 93.94%; 76.86% | 09-17 04:35 | 18/18; 100.00%; 76.88% | 09-17 02:10 | 12/14; 85.71%; 54.77% | 62 | 23 |
| 09-17 04:50 | 21/21; 100.00%; 79.51% | 09-17 04:50 | 21/21; 100.00%; 79.51% | 09-17 04:50 | 21/21; 100.00%; 79.51% | 1 | 1 |
| 09-17 10:35 | 43/46; 93.48%; 79.68% | 09-17 10:35 | 43/46; 93.48%; 79.68% | 09-17 10:35 | 43/46; 93.48%; 79.68% | 1 | 1 |
| 09-17 10:50 | 45/49; 91.84%; 78.09% | 09-17 13:40 | 40/43; 93.02%; 78.43% | 09-17 11:35 | 46/52; 88.46%; 74.38% | 35 | 35 |
| 09-17 16:35 | 39/42; 92.86%; 77.98% | 09-17 23:30 | 23/24; 95.83%; 75.37% | 09-17 21:00 | 30/38; 78.95%; 60.50% | 84 | 84 |
| 09-17 23:40 | 21/21; 100.00%; 79.51% | 09-18 09:55 | 72/80; 90.00%; 79.50% | 09-18 01:05 | 16/21; 76.19%; 50.81% | 124 | 119 |
| 09-18 10:45 | 70/78; 89.74%; 79.02% | 09-18 11:05 | 72/80; 90.00%; 79.50% | 09-18 11:00 | 73/82; 89.02%; 78.46% | 5 | 5 |
| 09-18 11:15 | 74/82; 90.24%; 79.96% | 09-18 11:20 | 73/81; 90.12%; 79.73% | 09-18 11:20 | 73/81; 90.12%; 79.73% | 2 | 2 |
| 09-18 12:55 | 56/61; 91.80%; 79.86% | 09-18 13:30 | 46/50; 92.00%; 78.48% | 09-18 13:15 | 50/55; 90.91%; 77.89% | 8 | 8 |
| 09-18 23:30 | 36/38; 94.74%; 79.50% | 09-18 23:30 | 36/38; 94.74%; 79.50% | 09-18 23:30 | 36/38; 94.74%; 79.50% | 1 | 1 |
| 09-19 00:50 | 28/29; 96.55%; 78.94% | 09-19 05:10 | 43/46; 93.48%; 79.68% | 09-19 02:00 | 19/21; 90.48%; 66.52% | 53 | 53 |
| 09-19 05:35 | 46/50; 92.00%; 78.48% | 09-19 06:10 | 63/70; 90.00%; 78.60% | 09-19 05:45 | 52/59; 88.14%; 75.03% | 8 | 8 |
| 09-19 17:00 | 46/50; 92.00%; 78.48% | 09-19 17:20 | 42/45; 93.33%; 79.28% | 09-19 17:05 | 44/48; 91.67%; 77.69% | 5 | 5 |
| 09-19 17:55 | 37/40; 92.50%; 77.03% | 09-19 17:55 | 37/40; 92.50%; 77.03% | 09-19 17:55 | 37/40; 92.50%; 77.03% | 1 | 1 |
| 09-19 18:40 | 35/37; 94.59%; 79.02% | 09-20 05:45 | 36/38; 94.74%; 79.50% | 09-20 02:55 | 11/14; 78.57%; 47.52% | 134 | 80 |
| 09-20 23:15 | 37/39; 94.87%; 79.96% | 09-20 23:30 | 36/38; 94.74%; 79.50% | 09-20 23:25 | 36/38; 94.74%; 79.50% | 4 | 4 |
| 09-20 23:40 | 35/37; 94.59%; 79.02% | 09-21 00:20 | 31/33; 93.94%; 76.86% | 09-20 23:55 | 29/31; 93.55%; 75.60% | 9 | 9 |
| 09-21 00:35 | 28/29; 96.55%; 78.94% | 09-21 04:20 | 29/30; 96.67%; 79.53% | 09-21 03:05 | 13/14; 92.86%; 62.81% | 46 | 26 |
| 09-21 04:30 | 29/30; 96.67%; 79.53% | 09-21 04:30 | 29/30; 96.67%; 79.53% | 09-21 04:30 | 29/30; 96.67%; 79.53% | 1 | 1 |
| 09-21 04:40 | 34/36; 94.44%; 78.52% | 09-21 05:20 | 41/44; 93.18%; 78.86% | 09-21 05:10 | 35/38; 92.11%; 75.98% | 9 | 9 |
| 09-21 06:20 | 48/52; 92.31%; 79.22% | 09-21 06:25 | 49/53; 92.45%; 79.57% | 09-21 06:20 | 48/52; 92.31%; 79.22% | 2 | 2 |
| 09-21 06:50 | 51/56; 91.07%; 78.25% | 09-21 09:40 | 44/48; 91.67%; 77.69% | 09-21 09:15 | 40/46; 86.96%; 71.47% | 35 | 35 |
| 09-21 09:50 | 43/46; 93.48%; 79.68% | 09-21 10:00 | 43/46; 93.48%; 79.68% | 09-21 09:50 | 43/46; 93.48%; 79.68% | 3 | 3 |
| 09-21 10:20 | 44/48; 91.67%; 77.69% | 09-21 15:05 | 72/80; 90.00%; 79.50% | 09-21 11:50 | 32/39; 82.05%; 64.19% | 58 | 58 |
| 09-21 15:15 | 73/81; 90.12%; 79.73% | 09-21 18:55 | 46/50; 92.00%; 78.48% | 09-21 18:05 | 42/49; 85.71%; 70.57% | 45 | 45 |
| 09-21 19:10 | 47/51; 92.16%; 78.86% | 09-21 19:30 | 45/49; 91.84%; 78.09% | 09-21 19:25 | 45/49; 91.84%; 78.09% | 5 | 5 |
| 09-21 21:35 | 59/65; 90.77%; 79.02% | 09-21 21:35 | 59/65; 90.77%; 79.02% | 09-21 21:35 | 59/65; 90.77%; 79.02% | 1 | 1 |
| 09-21 21:45 | 56/61; 91.80%; 79.86% | 09-21 22:00 | 53/58; 91.38%; 78.92% | 09-21 22:00 | 53/58; 91.38%; 78.92% | 4 | 4 |
| 09-21 22:10 | 49/53; 92.45%; 79.57% | 09-22 04:00 | 21/21; 100.00%; 79.51% | 09-22 03:00 | 9/9; 100.00%; 62.45% | 71 | 31 |
| 09-22 11:00 | 58/64; 90.62%; 78.72% | 09-22 21:20 | 39/43; 90.70%; 75.42% | 09-22 18:30 | 17/20; 85.00%; 59.46% | 125 | 119 |
| 09-22 21:30 | 33/35; 94.29%; 78.00% | 09-23 02:50 | 21/21; 100.00%; 79.51% | 09-22 23:10 | 16/17; 94.12%; 67.74% | 65 | 31 |
| 09-23 03:00 | 21/21; 100.00%; 79.51% | 09-23 03:10 | 21/21; 100.00%; 79.51% | 09-23 03:00 | 21/21; 100.00%; 79.51% | 3 | 3 |
| 09-23 05:10 | 37/41; 90.24%; 74.39% | 09-23 08:50 | 50/54; 92.59%; 79.91% | 09-23 07:30 | 37/44; 84.09%; 67.69% | 45 | 45 |
| 09-23 09:10 | 49/53; 92.45%; 79.57% | 09-23 09:50 | 52/57; 91.23%; 78.59% | 09-23 09:35 | 44/50; 88.00%; 73.48% | 9 | 9 |
| 09-23 15:15 | 48/52; 92.31%; 79.22% | 09-23 15:15 | 48/52; 92.31%; 79.22% | 09-23 15:15 | 48/52; 92.31%; 79.22% | 1 | 1 |
| 09-23 15:30 | 48/52; 92.31%; 79.22% | 09-23 15:30 | 48/52; 92.31%; 79.22% | 09-23 15:30 | 48/52; 92.31%; 79.22% | 1 | 1 |
| 09-23 15:40 | 49/53; 92.45%; 79.57% | 09-23 15:40 | 49/53; 92.45%; 79.57% | 09-23 15:40 | 49/53; 92.45%; 79.57% | 1 | 1 |
| 09-23 16:50 | 46/50; 92.00%; 78.48% | 09-23 19:10 | 42/45; 93.33%; 79.28% | 09-23 17:35 | 40/46; 86.96%; 71.47% | 29 | 29 |
| 09-23 22:10 | 36/39; 92.31%; 76.52% | 09-23 23:55 | 17/19; 89.47%; 63.83% | 09-23 23:55 | 17/19; 89.47%; 63.83% | 22 | 21 |

### historical-delay5 — upper95-floor70

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/20; 0.00%; 11.92% | 09-15 12:35 | 31/53; 58.49%; 68.95% | 09-15 06:20 | 0/57; 0.00%; 4.53% | 152 | 110 |

### historical-delay5 — upper95-floor75

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/20; 0.00%; 11.92% | 09-15 12:40 | 32/53; 60.38%; 70.66% | 09-15 06:20 | 0/57; 0.00%; 4.53% | 153 | 111 |

### historical-delay5 — upper95-floor78

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/20; 0.00%; 11.92% | 09-15 12:45 | 34/50; 68.00%; 77.69% | 09-15 06:20 | 0/57; 0.00%; 4.53% | 154 | 112 |

### historical-delay5 — upper95-floor80

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/20; 0.00%; 11.92% | 09-15 12:50 | 35/50; 70.00%; 79.41% | 09-15 06:20 | 0/57; 0.00%; 4.53% | 155 | 113 |

### historical-delay5 — upper90-floor75

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/20; 0.00%; 7.59% | 09-15 12:40 | 32/53; 60.38%; 68.55% | 09-15 06:20 | 0/57; 0.00%; 2.80% | 153 | 111 |

### historical-delay15 — current

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/20; 0.00%; 0.00% | 09-15 12:50 | 32/47; 68.09%; 56.18% | 09-15 00:00 | 0/20; 0.00%; 0.00% | 155 | 107 |
| 09-16 00:35 | 9/13; 69.23%; 46.48% | 09-16 00:50 | 7/11; 63.64%; 39.40% | 09-16 00:45 | 7/11; 63.64%; 39.40% | 4 | 0 |

### historical-delay15 — lower95-floor70

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/20; 0.00%; 0.00% | 09-15 13:05 | 37/46; 80.43%; 69.24% | 09-15 00:00 | 0/20; 0.00%; 0.00% | 158 | 110 |
| 09-15 23:10 | 18/21; 85.71%; 69.13% | 09-15 23:20 | 18/21; 85.71%; 69.13% | 09-15 23:10 | 18/21; 85.71%; 69.13% | 3 | 3 |
| 09-15 23:30 | 18/21; 85.71%; 69.13% | 09-16 01:50 | 12/14; 85.71%; 64.71% | 09-16 00:55 | 5/8; 62.50%; 34.80% | 29 | 3 |
| 09-16 02:10 | 11/12; 91.67%; 69.88% | 09-16 02:15 | 11/12; 91.67%; 69.88% | 09-16 02:10 | 11/12; 91.67%; 69.88% | 2 | 0 |
| 09-16 02:50 | 14/16; 87.50%; 68.38% | 09-16 02:55 | 14/16; 87.50%; 68.38% | 09-16 02:50 | 14/16; 87.50%; 68.38% | 2 | 0 |
| 09-17 01:30 | 15/17; 88.24%; 69.94% | 09-17 01:35 | 15/17; 88.24%; 69.94% | 09-17 01:30 | 15/17; 88.24%; 69.94% | 2 | 0 |
| 09-17 01:45 | 15/17; 88.24%; 69.94% | 09-17 02:50 | 10/11; 90.91%; 67.72% | 09-17 01:55 | 11/13; 84.62%; 62.53% | 14 | 0 |
| 09-17 20:00 | 31/38; 81.58%; 69.27% | 09-17 20:00 | 31/38; 81.58%; 69.27% | 09-17 20:00 | 31/38; 81.58%; 69.27% | 1 | 1 |
| 09-17 20:40 | 29/36; 80.56%; 67.74% | 09-17 21:35 | 31/38; 81.58%; 69.27% | 09-17 20:50 | 29/37; 78.38%; 65.53% | 12 | 12 |
| 09-18 00:30 | 18/21; 85.71%; 69.13% | 09-18 03:05 | 16/19; 84.21%; 66.38% | 09-18 01:15 | 16/21; 76.19%; 58.51% | 32 | 21 |
| 09-20 01:05 | 11/12; 91.67%; 69.88% | 09-20 01:20 | 11/12; 91.67%; 69.88% | 09-20 01:15 | 10/11; 90.91%; 67.72% | 4 | 0 |
| 09-20 02:50 | 11/12; 91.67%; 69.88% | 09-20 05:15 | 22/26; 84.62%; 69.81% | 09-20 03:05 | 11/14; 78.57%; 56.80% | 30 | 9 |
| 09-21 12:00 | 30/37; 81.08%; 68.52% | 09-21 12:05 | 30/37; 81.08%; 68.52% | 09-21 12:00 | 30/37; 81.08%; 68.52% | 2 | 2 |
| 09-21 12:25 | 29/36; 80.56%; 67.74% | 09-21 12:40 | 32/39; 82.05%; 69.98% | 09-21 12:25 | 29/36; 80.56%; 67.74% | 4 | 4 |
| 09-22 18:40 | 15/18; 83.33%; 64.82% | 09-22 18:40 | 15/18; 83.33%; 64.82% | 09-22 18:40 | 15/18; 83.33%; 64.82% | 1 | 0 |

### historical-delay15 — lower90-floor70

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/20; 0.00%; 0.00% | 09-15 13:00 | 35/46; 76.09%; 67.22% | 09-15 00:00 | 0/20; 0.00%; 0.00% | 157 | 109 |
| 09-15 23:45 | 14/17; 82.35%; 67.83% | 09-16 01:25 | 11/13; 84.62%; 68.04% | 09-16 00:55 | 5/8; 62.50%; 40.28% | 21 | 0 |
| 09-17 01:55 | 11/13; 84.62%; 68.04% | 09-17 02:00 | 11/13; 84.62%; 68.04% | 09-17 01:55 | 11/13; 84.62%; 68.04% | 2 | 0 |
| 09-17 20:50 | 29/37; 78.38%; 68.60% | 09-17 21:15 | 30/38; 78.95%; 69.36% | 09-17 20:50 | 29/37; 78.38%; 68.60% | 6 | 6 |
| 09-18 00:50 | 14/17; 82.35%; 67.83% | 09-18 01:30 | 17/21; 80.95%; 67.90% | 09-18 01:15 | 16/21; 76.19%; 62.66% | 9 | 4 |
| 09-18 02:30 | 18/22; 81.82%; 69.20% | 09-18 02:35 | 17/21; 80.95%; 67.90% | 09-18 02:35 | 17/21; 80.95%; 67.90% | 2 | 2 |
| 09-18 02:55 | 16/20; 80.00%; 66.47% | 09-18 02:55 | 16/20; 80.00%; 66.47% | 09-18 02:55 | 16/20; 80.00%; 66.47% | 1 | 1 |
| 09-20 03:00 | 11/13; 84.62%; 68.04% | 09-20 04:20 | 15/18; 83.33%; 69.42% | 09-20 03:05 | 11/14; 78.57%; 61.94% | 17 | 0 |
| 09-20 04:40 | 18/22; 81.82%; 69.20% | 09-20 04:50 | 18/22; 81.82%; 69.20% | 09-20 04:40 | 18/22; 81.82%; 69.20% | 3 | 3 |
| 09-22 18:40 | 15/18; 83.33%; 69.42% | 09-22 18:40 | 15/18; 83.33%; 69.42% | 09-22 18:40 | 15/18; 83.33%; 69.42% | 1 | 0 |

### historical-delay15 — lower95-floor75

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/20; 0.00%; 0.00% | 09-15 13:20 | 40/47; 85.11%; 74.67% | 09-15 00:00 | 0/20; 0.00%; 0.00% | 161 | 113 |
| 09-15 19:50 | 23/26; 88.46%; 74.38% | 09-15 19:50 | 23/26; 88.46%; 74.38% | 09-15 19:50 | 23/26; 88.46%; 74.38% | 1 | 1 |
| 09-15 20:30 | 19/21; 90.48%; 74.92% | 09-15 20:35 | 19/21; 90.48%; 74.92% | 09-15 20:30 | 19/21; 90.48%; 74.92% | 2 | 2 |
| 09-15 21:00 | 21/24; 87.50%; 72.51% | 09-15 21:00 | 21/24; 87.50%; 72.51% | 09-15 21:00 | 21/24; 87.50%; 72.51% | 1 | 1 |
| 09-15 22:35 | 21/24; 87.50%; 72.51% | 09-15 22:45 | 21/24; 87.50%; 72.51% | 09-15 22:35 | 21/24; 87.50%; 72.51% | 3 | 3 |
| 09-15 23:00 | 18/20; 90.00%; 73.83% | 09-16 02:55 | 14/16; 87.50%; 68.38% | 09-16 00:55 | 5/8; 62.50%; 34.80% | 48 | 9 |
| 09-17 00:15 | 23/26; 88.46%; 74.38% | 09-17 01:00 | 22/25; 88.00%; 73.48% | 09-17 00:25 | 20/23; 86.96%; 71.47% | 10 | 10 |
| 09-17 01:20 | 19/21; 90.48%; 74.92% | 09-17 02:50 | 10/11; 90.91%; 67.72% | 09-17 01:55 | 11/13; 84.62%; 62.53% | 19 | 1 |
| 09-17 03:30 | 8/8; 100.00%; 74.73% | 09-17 03:35 | 8/8; 100.00%; 74.73% | 09-17 03:30 | 8/8; 100.00%; 74.73% | 2 | 0 |
| 09-17 17:05 | 35/41; 85.37%; 74.11% | 09-17 17:05 | 35/41; 85.37%; 74.11% | 09-17 17:05 | 35/41; 85.37%; 74.11% | 1 | 1 |
| 09-17 18:55 | 39/46; 84.78%; 74.17% | 09-17 19:00 | 39/46; 84.78%; 74.17% | 09-17 18:55 | 39/46; 84.78%; 74.17% | 2 | 2 |
| 09-17 19:10 | 39/46; 84.78%; 74.17% | 09-17 19:25 | 39/46; 84.78%; 74.17% | 09-17 19:20 | 37/44; 84.09%; 73.09% | 4 | 4 |
| 09-17 19:55 | 35/41; 85.37%; 74.11% | 09-17 21:50 | 32/38; 84.21%; 72.26% | 09-17 20:50 | 29/37; 78.38%; 65.53% | 24 | 24 |
| 09-17 22:30 | 32/37; 86.49%; 74.74% | 09-17 22:30 | 32/37; 86.49%; 74.74% | 09-17 22:30 | 32/37; 86.49%; 74.74% | 1 | 1 |
| 09-17 23:05 | 23/26; 88.46%; 74.38% | 09-17 23:20 | 22/25; 88.00%; 73.48% | 09-17 23:15 | 22/25; 88.00%; 73.48% | 4 | 4 |
| 09-18 00:15 | 19/21; 90.48%; 74.92% | 09-18 03:40 | 18/20; 90.00%; 73.83% | 09-18 01:15 | 16/21; 76.19%; 58.51% | 42 | 26 |
| 09-19 02:00 | 19/21; 90.48%; 74.92% | 09-19 02:00 | 19/21; 90.48%; 74.92% | 09-19 02:00 | 19/21; 90.48%; 74.92% | 1 | 1 |
| 09-19 03:45 | 23/26; 88.46%; 74.38% | 09-19 03:45 | 23/26; 88.46%; 74.38% | 09-19 03:45 | 23/26; 88.46%; 74.38% | 1 | 1 |
| 09-19 04:00 | 22/25; 88.00%; 73.48% | 09-19 04:10 | 22/25; 88.00%; 73.48% | 09-19 04:00 | 22/25; 88.00%; 73.48% | 3 | 3 |
| 09-19 20:00 | 25/29; 86.21%; 72.58% | 09-19 20:00 | 25/29; 86.21%; 72.58% | 09-19 20:00 | 25/29; 86.21%; 72.58% | 1 | 1 |
| 09-19 20:35 | 23/26; 88.46%; 74.38% | 09-19 20:35 | 23/26; 88.46%; 74.38% | 09-19 20:35 | 23/26; 88.46%; 74.38% | 1 | 1 |
| 09-19 20:45 | 23/26; 88.46%; 74.38% | 09-19 20:45 | 23/26; 88.46%; 74.38% | 09-19 20:45 | 23/26; 88.46%; 74.38% | 1 | 1 |
| 09-19 21:30 | 23/26; 88.46%; 74.38% | 09-19 21:30 | 23/26; 88.46%; 74.38% | 09-19 21:30 | 23/26; 88.46%; 74.38% | 1 | 1 |
| 09-20 00:20 | 14/15; 93.33%; 74.92% | 09-20 00:30 | 14/15; 93.33%; 74.92% | 09-20 00:20 | 14/15; 93.33%; 74.92% | 3 | 0 |
| 09-20 00:40 | 14/15; 93.33%; 74.92% | 09-20 00:45 | 14/15; 93.33%; 74.92% | 09-20 00:40 | 14/15; 93.33%; 74.92% | 2 | 0 |
| 09-20 00:55 | 14/15; 93.33%; 74.92% | 09-20 01:20 | 11/12; 91.67%; 69.88% | 09-20 01:15 | 10/11; 90.91%; 67.72% | 6 | 0 |
| 09-20 02:35 | 12/13; 92.31%; 71.77% | 09-20 05:15 | 22/26; 84.62%; 69.81% | 09-20 03:05 | 11/14; 78.57%; 56.80% | 33 | 9 |
| 09-21 01:15 | 17/19; 89.47%; 72.65% | 09-21 01:15 | 17/19; 89.47%; 72.65% | 09-21 01:15 | 17/19; 89.47%; 72.65% | 1 | 0 |
| 09-21 03:00 | 13/14; 92.86%; 73.44% | 09-21 03:20 | 13/14; 92.86%; 73.44% | 09-21 03:05 | 12/13; 92.31%; 71.77% | 5 | 0 |
| 09-21 03:45 | 18/20; 90.00%; 73.83% | 09-21 03:55 | 19/21; 90.48%; 74.92% | 09-21 03:45 | 18/20; 90.00%; 73.83% | 3 | 3 |
| 09-21 11:20 | 35/41; 85.37%; 74.11% | 09-21 11:25 | 36/42; 85.71%; 74.68% | 09-21 11:20 | 35/41; 85.37%; 74.11% | 2 | 2 |
| 09-21 11:35 | 36/42; 85.71%; 74.68% | 09-21 12:50 | 37/44; 84.09%; 73.09% | 09-21 12:25 | 29/36; 80.56%; 67.74% | 16 | 16 |
| 09-21 13:00 | 35/41; 85.37%; 74.11% | 09-21 13:10 | 39/46; 84.78%; 74.17% | 09-21 13:05 | 36/43; 83.72%; 72.52% | 3 | 3 |
| 09-22 03:00 | 8/8; 100.00%; 74.73% | 09-22 03:10 | 8/8; 100.00%; 74.73% | 09-22 03:05 | 7/7; 100.00%; 72.12% | 3 | 0 |
| 09-22 12:50 | 55/66; 83.33%; 74.51% | 09-22 12:50 | 55/66; 83.33%; 74.51% | 09-22 12:50 | 55/66; 83.33%; 74.51% | 1 | 1 |
| 09-22 14:45 | 40/47; 85.11%; 74.67% | 09-22 14:45 | 40/47; 85.11%; 74.67% | 09-22 14:45 | 40/47; 85.11%; 74.67% | 1 | 1 |
| 09-22 17:50 | 18/20; 90.00%; 73.83% | 09-22 17:55 | 18/20; 90.00%; 73.83% | 09-22 17:50 | 18/20; 90.00%; 73.83% | 2 | 2 |
| 09-22 18:10 | 14/15; 93.33%; 74.92% | 09-22 18:20 | 13/14; 92.86%; 73.44% | 09-22 18:20 | 13/14; 92.86%; 73.44% | 3 | 0 |
| 09-22 18:35 | 14/15; 93.33%; 74.92% | 09-22 18:40 | 15/18; 83.33%; 64.82% | 09-22 18:40 | 15/18; 83.33%; 64.82% | 2 | 0 |
| 09-23 02:15 | 13/14; 92.86%; 73.44% | 09-23 02:15 | 13/14; 92.86%; 73.44% | 09-23 02:15 | 13/14; 92.86%; 73.44% | 1 | 0 |
| 09-23 06:05 | 31/36; 86.11%; 74.10% | 09-23 06:05 | 31/36; 86.11%; 74.10% | 09-23 06:05 | 31/36; 86.11%; 74.10% | 1 | 1 |
| 09-23 07:10 | 36/42; 85.71%; 74.68% | 09-23 07:55 | 35/41; 85.37%; 74.11% | 09-23 07:40 | 34/41; 82.93%; 71.31% | 10 | 10 |
| 09-23 23:30 | 23/26; 88.46%; 74.38% | 09-23 23:55 | 17/19; 89.47%; 72.65% | 09-23 23:40 | 20/23; 86.96%; 71.47% | 6 | 5 |

### historical-delay15 — lower99-floor80

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/20; 0.00%; 0.00% | 09-15 13:35 | 43/48; 89.58%; 75.05% | 09-15 00:00 | 0/20; 0.00%; 0.00% | 164 | 116 |
| 09-15 14:50 | 35/37; 94.59%; 79.02% | 09-16 04:25 | 21/21; 100.00%; 79.51% | 09-16 00:55 | 5/8; 62.50%; 26.29% | 164 | 111 |
| 09-16 06:25 | 55/60; 91.67%; 79.55% | 09-16 06:25 | 55/60; 91.67%; 79.55% | 09-16 06:25 | 55/60; 91.67%; 79.55% | 1 | 1 |
| 09-16 07:25 | 60/66; 90.91%; 79.31% | 09-16 07:40 | 60/66; 90.91%; 79.31% | 09-16 07:25 | 60/66; 90.91%; 79.31% | 4 | 4 |
| 09-16 08:00 | 61/67; 91.04%; 79.59% | 09-16 08:05 | 60/66; 90.91%; 79.31% | 09-16 08:05 | 60/66; 90.91%; 79.31% | 2 | 2 |
| 09-16 10:30 | 39/42; 92.86%; 77.98% | 09-16 10:40 | 38/41; 92.68%; 77.52% | 09-16 10:40 | 38/41; 92.68%; 77.52% | 3 | 3 |
| 09-16 10:50 | 41/44; 93.18%; 78.86% | 09-16 10:50 | 41/44; 93.18%; 78.86% | 09-16 10:50 | 41/44; 93.18%; 78.86% | 1 | 1 |
| 09-16 11:10 | 43/46; 93.48%; 79.68% | 09-16 11:20 | 42/45; 93.33%; 79.28% | 09-16 11:15 | 41/44; 93.18%; 78.86% | 3 | 3 |
| 09-16 11:30 | 41/44; 93.18%; 78.86% | 09-16 12:15 | 41/44; 93.18%; 78.86% | 09-16 11:40 | 36/40; 90.00%; 73.83% | 10 | 10 |
| 09-16 12:25 | 43/46; 93.48%; 79.68% | 09-16 12:25 | 43/46; 93.48%; 79.68% | 09-16 12:25 | 43/46; 93.48%; 79.68% | 1 | 1 |
| 09-16 16:15 | 33/35; 94.29%; 78.00% | 09-16 18:55 | 41/44; 93.18%; 78.86% | 09-16 17:05 | 33/37; 89.19%; 72.02% | 33 | 33 |
| 09-16 19:45 | 36/38; 94.74%; 79.50% | 09-16 19:45 | 36/38; 94.74%; 79.50% | 09-16 19:45 | 36/38; 94.74%; 79.50% | 1 | 1 |
| 09-16 20:35 | 37/39; 94.87%; 79.96% | 09-16 20:35 | 37/39; 94.87%; 79.96% | 09-16 20:35 | 37/39; 94.87%; 79.96% | 1 | 1 |
| 09-16 20:45 | 38/41; 92.68%; 77.52% | 09-16 20:45 | 38/41; 92.68%; 77.52% | 09-16 20:45 | 38/41; 92.68%; 77.52% | 1 | 1 |
| 09-16 21:55 | 37/39; 94.87%; 79.96% | 09-16 22:50 | 32/34; 94.12%; 77.44% | 09-16 22:30 | 33/36; 91.67%; 74.84% | 12 | 12 |
| 09-16 23:25 | 32/34; 94.12%; 77.44% | 09-16 23:25 | 32/34; 94.12%; 77.44% | 09-16 23:25 | 32/34; 94.12%; 77.44% | 1 | 1 |
| 09-16 23:35 | 29/30; 96.67%; 79.53% | 09-17 05:00 | 21/21; 100.00%; 79.51% | 09-17 01:55 | 11/13; 84.62%; 52.39% | 66 | 25 |
| 09-17 10:45 | 42/45; 93.33%; 79.28% | 09-17 10:45 | 42/45; 93.33%; 79.28% | 09-17 10:45 | 42/45; 93.33%; 79.28% | 1 | 1 |
| 09-17 10:55 | 43/46; 93.48%; 79.68% | 09-17 13:40 | 37/40; 92.50%; 77.03% | 09-17 12:35 | 38/43; 88.37%; 72.54% | 34 | 34 |
| 09-17 16:40 | 37/39; 94.87%; 79.96% | 09-17 23:30 | 22/23; 95.65%; 74.51% | 09-17 20:50 | 29/37; 78.38%; 59.61% | 83 | 83 |
| 09-17 23:40 | 19/19; 100.00%; 77.83% | 09-18 09:55 | 70/78; 89.74%; 79.02% | 09-18 01:00 | 14/18; 77.78%; 50.36% | 124 | 99 |
| 09-18 10:05 | 67/74; 90.54%; 79.65% | 09-18 10:10 | 66/73; 90.41%; 79.40% | 09-18 10:10 | 66/73; 90.41%; 79.40% | 2 | 2 |
| 09-18 10:55 | 67/74; 90.54%; 79.65% | 09-18 11:30 | 71/79; 89.87%; 79.26% | 09-18 11:10 | 69/78; 88.46%; 77.45% | 8 | 8 |
| 09-18 12:55 | 56/61; 91.80%; 79.86% | 09-18 13:35 | 43/46; 93.48%; 79.68% | 09-18 13:15 | 48/53; 90.57%; 77.15% | 9 | 9 |
| 09-18 14:25 | 40/43; 93.02%; 78.43% | 09-18 14:25 | 40/43; 93.02%; 78.43% | 09-18 14:25 | 40/43; 93.02%; 78.43% | 1 | 1 |
| 09-18 15:05 | 42/45; 93.33%; 79.28% | 09-18 15:05 | 42/45; 93.33%; 79.28% | 09-18 15:05 | 42/45; 93.33%; 79.28% | 1 | 1 |
| 09-18 23:40 | 32/34; 94.12%; 77.44% | 09-18 23:40 | 32/34; 94.12%; 77.44% | 09-18 23:40 | 32/34; 94.12%; 77.44% | 1 | 1 |
| 09-19 00:50 | 27/28; 96.43%; 78.31% | 09-19 05:20 | 42/45; 93.33%; 79.28% | 09-19 04:00 | 22/25; 88.00%; 65.95% | 55 | 49 |
| 09-19 05:30 | 43/46; 93.48%; 79.68% | 09-19 05:35 | 43/46; 93.48%; 79.68% | 09-19 05:30 | 43/46; 93.48%; 79.68% | 2 | 2 |
| 09-19 05:45 | 46/50; 92.00%; 78.48% | 09-19 06:20 | 61/68; 89.71%; 78.02% | 09-19 05:55 | 50/57; 87.72%; 74.25% | 8 | 8 |
| 09-19 16:55 | 48/52; 92.31%; 79.22% | 09-19 17:20 | 39/42; 92.86%; 77.98% | 09-19 17:05 | 44/48; 91.67%; 77.69% | 6 | 6 |
| 09-19 17:55 | 36/38; 94.74%; 79.50% | 09-19 17:55 | 36/38; 94.74%; 79.50% | 09-19 17:55 | 36/38; 94.74%; 79.50% | 1 | 1 |
| 09-19 18:05 | 36/38; 94.74%; 79.50% | 09-19 18:05 | 36/38; 94.74%; 79.50% | 09-19 18:05 | 36/38; 94.74%; 79.50% | 1 | 1 |
| 09-19 18:50 | 27/29; 93.10%; 74.20% | 09-20 05:45 | 31/33; 93.94%; 76.86% | 09-20 03:05 | 11/14; 78.57%; 47.52% | 132 | 75 |
| 09-20 09:30 | 54/59; 91.53%; 79.24% | 09-20 09:30 | 54/59; 91.53%; 79.24% | 09-20 09:30 | 54/59; 91.53%; 79.24% | 1 | 1 |
| 09-20 23:15 | 37/39; 94.87%; 79.96% | 09-21 00:20 | 30/32; 93.75%; 76.25% | 09-20 23:55 | 28/30; 93.33%; 74.92% | 14 | 14 |
| 09-21 00:35 | 28/29; 96.55%; 78.94% | 09-21 04:40 | 29/30; 96.67%; 79.53% | 09-21 03:05 | 12/13; 92.31%; 60.81% | 50 | 22 |
| 09-21 04:50 | 32/34; 94.12%; 77.44% | 09-21 05:30 | 41/44; 93.18%; 78.86% | 09-21 05:20 | 34/37; 91.89%; 75.43% | 9 | 9 |
| 09-21 05:40 | 43/46; 93.48%; 79.68% | 09-21 05:40 | 43/46; 93.48%; 79.68% | 09-21 05:40 | 43/46; 93.48%; 79.68% | 1 | 1 |
| 09-21 06:50 | 49/53; 92.45%; 79.57% | 09-21 09:55 | 43/46; 93.48%; 79.68% | 09-21 09:25 | 37/42; 88.10%; 71.97% | 38 | 38 |
| 09-21 10:10 | 41/44; 93.18%; 78.86% | 09-21 10:10 | 41/44; 93.18%; 78.86% | 09-21 10:10 | 41/44; 93.18%; 78.86% | 1 | 1 |
| 09-21 10:20 | 42/45; 93.33%; 79.28% | 09-21 15:05 | 68/76; 89.47%; 78.51% | 09-21 12:25 | 29/36; 80.56%; 61.71% | 58 | 58 |
| 09-21 15:20 | 68/75; 90.67%; 79.90% | 09-21 18:55 | 44/48; 91.67%; 77.69% | 09-21 18:00 | 37/43; 86.05%; 69.75% | 44 | 44 |
| 09-21 19:05 | 42/45; 93.33%; 79.28% | 09-21 19:10 | 43/46; 93.48%; 79.68% | 09-21 19:05 | 42/45; 93.33%; 79.28% | 2 | 2 |
| 09-21 19:20 | 44/48; 91.67%; 77.69% | 09-21 19:40 | 42/45; 93.33%; 79.28% | 09-21 19:25 | 42/46; 91.30%; 76.83% | 5 | 5 |
| 09-21 21:15 | 56/61; 91.80%; 79.86% | 09-21 21:15 | 56/61; 91.80%; 79.86% | 09-21 21:15 | 56/61; 91.80%; 79.86% | 1 | 1 |
| 09-21 21:35 | 55/60; 91.67%; 79.55% | 09-21 21:35 | 55/60; 91.67%; 79.55% | 09-21 21:35 | 55/60; 91.67%; 79.55% | 1 | 1 |
| 09-21 21:45 | 56/61; 91.80%; 79.86% | 09-22 04:10 | 21/21; 100.00%; 79.51% | 09-22 03:05 | 7/7; 100.00%; 56.40% | 78 | 34 |
| 09-22 11:00 | 54/59; 91.53%; 79.24% | 09-23 03:20 | 21/21; 100.00%; 79.51% | 09-22 18:40 | 15/18; 83.33%; 56.12% | 197 | 143 |
| 09-23 05:15 | 33/35; 94.29%; 78.00% | 09-23 09:55 | 50/54; 92.59%; 79.91% | 09-23 07:40 | 34/41; 82.93%; 65.68% | 57 | 57 |
| 09-23 10:45 | 49/53; 92.45%; 79.57% | 09-23 10:45 | 49/53; 92.45%; 79.57% | 09-23 10:45 | 49/53; 92.45%; 79.57% | 1 | 1 |
| 09-23 13:40 | 43/46; 93.48%; 79.68% | 09-23 13:40 | 43/46; 93.48%; 79.68% | 09-23 13:40 | 43/46; 93.48%; 79.68% | 1 | 1 |
| 09-23 13:50 | 43/46; 93.48%; 79.68% | 09-23 13:50 | 43/46; 93.48%; 79.68% | 09-23 13:50 | 43/46; 93.48%; 79.68% | 1 | 1 |
| 09-23 14:10 | 50/54; 92.59%; 79.91% | 09-23 14:10 | 50/54; 92.59%; 79.91% | 09-23 14:10 | 50/54; 92.59%; 79.91% | 1 | 1 |
| 09-23 15:25 | 46/50; 92.00%; 78.48% | 09-23 15:25 | 46/50; 92.00%; 78.48% | 09-23 15:25 | 46/50; 92.00%; 78.48% | 1 | 1 |
| 09-23 15:40 | 48/52; 92.31%; 79.22% | 09-23 15:40 | 48/52; 92.31%; 79.22% | 09-23 15:40 | 48/52; 92.31%; 79.22% | 1 | 1 |
| 09-23 16:55 | 41/44; 93.18%; 78.86% | 09-23 19:25 | 42/45; 93.33%; 79.28% | 09-23 18:25 | 35/40; 87.50%; 70.77% | 31 | 31 |
| 09-23 22:10 | 36/38; 94.74%; 79.50% | 09-23 23:55 | 17/19; 89.47%; 63.83% | 09-23 23:40 | 20/23; 86.96%; 63.62% | 22 | 21 |

### historical-delay15 — upper95-floor70

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/20; 0.00%; 11.92% | 09-15 12:35 | 29/51; 56.86%; 67.64% | 09-15 07:30 | 0/55; 0.00%; 4.69% | 152 | 104 |

### historical-delay15 — upper95-floor75

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/20; 0.00%; 11.92% | 09-15 12:40 | 31/52; 59.62%; 70.06% | 09-15 07:30 | 0/55; 0.00%; 4.69% | 153 | 105 |

### historical-delay15 — upper95-floor78

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/20; 0.00%; 11.92% | 09-15 12:45 | 31/47; 65.96%; 76.18% | 09-15 07:30 | 0/55; 0.00%; 4.69% | 154 | 106 |

### historical-delay15 — upper95-floor80

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/20; 0.00%; 11.92% | 09-15 12:50 | 32/47; 68.09%; 78.02% | 09-15 07:30 | 0/55; 0.00%; 4.69% | 155 | 107 |

### historical-delay15 — upper90-floor75

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-15 00:00 | 0/20; 0.00%; 7.59% | 09-15 12:45 | 31/47; 65.96%; 74.14% | 09-15 07:30 | 0/55; 0.00%; 2.90% | 154 | 106 |

### live:strict — current

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-30 01:35 | 9/13; 69.23%; 46.48% | 09-30 02:10 | 10/15; 66.67%; 45.52% | 09-30 01:50 | 9/14; 64.29%; 42.55% | 8 | 0 |

### live:strict — lower95-floor70

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-29 23:45 | 25/30; 83.33%; 69.51% | 09-29 23:45 | 25/30; 83.33%; 69.51% | 09-29 23:45 | 25/30; 83.33%; 69.51% | 1 | 1 |
| 09-30 00:15 | 19/23; 82.61%; 66.41% | 09-30 02:35 | 13/15; 86.67%; 66.64% | 09-30 01:50 | 9/14; 64.29%; 42.55% | 29 | 9 |
| 09-30 02:45 | 11/12; 91.67%; 69.88% | 09-30 02:55 | 11/12; 91.67%; 69.88% | 09-30 02:50 | 11/13; 84.62%; 62.53% | 3 | 0 |

### live:strict — lower90-floor70

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-30 00:30 | 17/21; 80.95%; 67.90% | 09-30 02:20 | 13/16; 81.25%; 66.08% | 09-30 01:50 | 9/14; 64.29%; 47.19% | 23 | 6 |
| 09-30 02:50 | 11/13; 84.62%; 68.04% | 09-30 02:50 | 11/13; 84.62%; 68.04% | 09-30 02:50 | 11/13; 84.62%; 68.04% | 1 | 0 |

### live:strict — lower95-floor75

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-29 03:10 | 14/15; 93.33%; 74.92% | 09-29 03:25 | 14/15; 93.33%; 74.92% | 09-29 03:20 | 13/14; 92.86%; 73.44% | 4 | 0 |
| 09-29 23:40 | 26/30; 86.67%; 73.40% | 09-29 23:50 | 24/28; 85.71%; 71.71% | 09-29 23:45 | 25/30; 83.33%; 69.51% | 3 | 3 |
| 09-30 00:05 | 23/26; 88.46%; 74.38% | 09-30 03:10 | 12/13; 92.31%; 71.77% | 09-30 01:50 | 9/14; 64.29%; 42.55% | 38 | 11 |

### live:strict — lower99-floor80

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-28 17:15 | 50/54; 92.59%; 79.91% | 09-28 17:15 | 50/54; 92.59%; 79.91% | 09-28 17:15 | 50/54; 92.59%; 79.91% | 1 | 1 |
| 09-28 22:45 | 43/46; 93.48%; 79.68% | 09-28 22:50 | 43/46; 93.48%; 79.68% | 09-28 22:45 | 43/46; 93.48%; 79.68% | 2 | 2 |
| 09-28 23:35 | 37/39; 94.87%; 79.96% | 09-28 23:35 | 37/39; 94.87%; 79.96% | 09-28 23:35 | 37/39; 94.87%; 79.96% | 1 | 1 |
| 09-28 23:50 | 28/29; 96.55%; 78.94% | 09-29 00:40 | 23/24; 95.83%; 75.37% | 09-29 00:30 | 23/24; 95.83%; 75.37% | 11 | 11 |
| 09-29 00:50 | 21/21; 100.00%; 79.51% | 09-29 05:45 | 47/51; 92.16%; 78.86% | 09-29 03:20 | 13/14; 92.86%; 62.81% | 60 | 37 |
| 09-29 06:10 | 53/58; 91.38%; 78.92% | 09-29 06:10 | 53/58; 91.38%; 78.92% | 09-29 06:10 | 53/58; 91.38%; 78.92% | 1 | 1 |
| 09-29 10:00 | 79/89; 88.76%; 78.66% | 09-29 10:00 | 79/89; 88.76%; 78.66% | 09-29 10:00 | 79/89; 88.76%; 78.66% | 1 | 1 |
| 09-29 10:10 | 81/91; 89.01%; 79.09% | 09-29 10:10 | 81/91; 89.01%; 79.09% | 09-29 10:10 | 81/91; 89.01%; 79.09% | 1 | 1 |
| 09-29 10:55 | 82/92; 89.13%; 79.30% | 09-29 10:55 | 82/92; 89.13%; 79.30% | 09-29 10:55 | 82/92; 89.13%; 79.30% | 1 | 1 |
| 09-29 11:10 | 77/86; 89.53%; 79.39% | 09-29 11:20 | 78/88; 88.64%; 78.44% | 09-29 11:20 | 78/88; 88.64%; 78.44% | 3 | 3 |
| 09-29 11:30 | 79/88; 89.77%; 79.82% | 09-29 11:30 | 79/88; 89.77%; 79.82% | 09-29 11:30 | 79/88; 89.77%; 79.82% | 1 | 1 |
| 09-29 11:40 | 80/90; 88.89%; 78.88% | 09-29 12:25 | 73/81; 90.12%; 79.73% | 09-29 11:55 | 74/84; 88.10%; 77.50% | 10 | 10 |
| 09-29 15:40 | 67/74; 90.54%; 79.65% | 09-29 16:00 | 67/74; 90.54%; 79.65% | 09-29 15:55 | 67/75; 89.33%; 78.25% | 5 | 5 |
| 09-29 16:15 | 66/73; 90.41%; 79.40% | 09-29 16:30 | 65/72; 90.28%; 79.14% | 09-29 16:20 | 65/72; 90.28%; 79.14% | 4 | 4 |
| 09-29 16:50 | 62/69; 89.86%; 78.31% | 09-29 17:40 | 68/76; 89.47%; 78.51% | 09-29 16:55 | 61/68; 89.71%; 78.02% | 11 | 11 |
| 09-29 21:45 | 55/61; 90.16%; 77.78% | 09-29 21:45 | 55/61; 90.16%; 77.78% | 09-29 21:45 | 55/61; 90.16%; 77.78% | 1 | 1 |
| 09-29 21:55 | 56/61; 91.80%; 79.86% | 09-29 21:55 | 56/61; 91.80%; 79.86% | 09-29 21:55 | 56/61; 91.80%; 79.86% | 1 | 1 |
| 09-29 22:05 | 47/51; 92.16%; 78.86% | 09-29 22:05 | 47/51; 92.16%; 78.86% | 09-29 22:05 | 47/51; 92.16%; 78.86% | 1 | 1 |
| 09-29 22:20 | 43/46; 93.48%; 79.68% | 09-29 22:20 | 43/46; 93.48%; 79.68% | 09-29 22:20 | 43/46; 93.48%; 79.68% | 1 | 1 |
| 09-29 23:05 | 36/38; 94.74%; 79.50% | 09-30 03:35 | 21/21; 100.00%; 79.51% | 09-30 01:50 | 9/14; 64.29%; 34.69% | 55 | 24 |
| 09-30 03:50 | 23/25; 92.00%; 70.86% | 09-30 04:15 | 29/30; 96.67%; 79.53% | 09-30 03:50 | 23/25; 92.00%; 70.86% | 6 | 6 |
| 09-30 04:50 | 37/39; 94.87%; 79.96% | 09-30 04:50 | 37/39; 94.87%; 79.96% | 09-30 04:50 | 37/39; 94.87%; 79.96% | 1 | 1 |
| 09-30 05:05 | 47/51; 92.16%; 78.86% | 09-30 05:35 | 56/61; 91.80%; 79.86% | 09-30 05:10 | 48/53; 90.57%; 77.15% | 7 | 7 |
| 09-30 06:00 | 67/74; 90.54%; 79.65% | 09-30 06:05 | 69/77; 89.61%; 78.77% | 09-30 06:05 | 69/77; 89.61%; 78.77% | 2 | 2 |
| 09-30 06:25 | 72/80; 90.00%; 79.50% | 09-30 06:45 | 77/86; 89.53%; 79.39% | 09-30 06:35 | 76/85; 89.41%; 79.16% | 5 | 5 |
| 09-30 07:45 | 90/101; 89.11%; 79.82% | 09-30 07:45 | 90/101; 89.11%; 79.82% | 09-30 07:45 | 90/101; 89.11%; 79.82% | 1 | 1 |

### live:strict — upper95-floor70

No capture episodes.

### live:strict — upper95-floor75

No capture episodes.

### live:strict — upper95-floor78

No capture episodes.

### live:strict — upper95-floor80

No capture episodes.

### live:strict — upper90-floor75

No capture episodes.

### shadow:strict — current

No capture episodes.

### shadow:strict — lower95-floor70

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-27 02:10 | 23/28; 82.14%; 67.59% | 09-27 02:10 | 23/28; 82.14%; 67.59% | 09-27 02:10 | 23/28; 82.14%; 67.59% | 1 | 1 |
| 09-27 02:30 | 22/26; 84.62%; 69.81% | 09-27 02:35 | 20/24; 83.33%; 67.62% | 09-27 02:35 | 20/24; 83.33%; 67.62% | 2 | 2 |
| 09-27 02:50 | 18/21; 85.71%; 69.13% | 09-27 02:55 | 18/21; 85.71%; 69.13% | 09-27 02:50 | 18/21; 85.71%; 69.13% | 2 | 2 |
| 09-27 03:25 | 18/21; 85.71%; 69.13% | 09-27 03:25 | 18/21; 85.71%; 69.13% | 09-27 03:25 | 18/21; 85.71%; 69.13% | 1 | 1 |
| 09-28 01:55 | 11/13; 84.62%; 62.53% | 09-28 03:25 | 11/12; 91.67%; 69.88% | 09-28 02:40 | 4/5; 80.00%; 43.53% | 19 | 0 |

### shadow:strict — lower90-floor70

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-28 01:55 | 11/13; 84.62%; 68.04% | 09-28 03:00 | 7/9; 77.78%; 56.61% | 09-28 02:40 | 4/5; 80.00%; 51.35% | 14 | 0 |

### shadow:strict — lower95-floor75

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-26 02:15 | 25/29; 86.21%; 72.58% | 09-26 02:35 | 28/32; 87.50%; 74.89% | 09-26 02:15 | 25/29; 86.21%; 72.58% | 5 | 5 |
| 09-26 03:35 | 30/35; 85.71%; 73.43% | 09-26 03:40 | 32/37; 86.49%; 74.74% | 09-26 03:35 | 30/35; 85.71%; 73.43% | 2 | 2 |
| 09-27 01:15 | 28/32; 87.50%; 74.89% | 09-27 01:15 | 28/32; 87.50%; 74.89% | 09-27 01:15 | 28/32; 87.50%; 74.89% | 1 | 1 |
| 09-27 01:35 | 27/31; 87.10%; 74.17% | 09-27 03:25 | 18/21; 85.71%; 69.13% | 09-27 02:10 | 23/28; 82.14%; 67.59% | 23 | 23 |
| 09-28 01:25 | 14/15; 93.33%; 74.92% | 09-28 03:40 | 14/15; 93.33%; 74.92% | 09-28 02:40 | 4/5; 80.00%; 43.53% | 28 | 0 |

### shadow:strict — lower99-floor80

| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |
|---|---|---|---|---|---|---:|---:|
| 09-25 23:10 | 68/75; 90.67%; 79.90% | 09-26 00:10 | 46/50; 92.00%; 78.48% | 09-26 00:05 | 49/55; 89.09%; 75.62% | 13 | 13 |
| 09-26 01:20 | 27/28; 96.43%; 78.31% | 09-26 04:40 | 58/64; 90.62%; 78.72% | 09-26 02:15 | 25/29; 86.21%; 65.70% | 41 | 41 |
| 09-26 23:15 | 78/87; 89.66%; 79.61% | 09-26 23:15 | 78/87; 89.66%; 79.61% | 09-26 23:15 | 78/87; 89.66%; 79.61% | 1 | 1 |
| 09-26 23:35 | 60/68; 88.24%; 76.23% | 09-26 23:35 | 60/68; 88.24%; 76.23% | 09-26 23:35 | 60/68; 88.24%; 76.23% | 1 | 1 |
| 09-27 00:35 | 42/45; 93.33%; 79.28% | 09-27 04:15 | 37/39; 94.87%; 79.96% | 09-27 02:35 | 20/24; 83.33%; 60.08% | 45 | 45 |
| 09-27 04:35 | 48/53; 90.57%; 77.15% | 09-27 04:50 | 56/63; 88.89%; 76.45% | 09-27 04:50 | 56/63; 88.89%; 76.45% | 4 | 4 |
| 09-27 13:10 | 89/100; 89.00%; 79.63% | 09-27 13:10 | 89/100; 89.00%; 79.63% | 09-27 13:10 | 89/100; 89.00%; 79.63% | 1 | 1 |
| 09-27 14:40 | 79/88; 89.77%; 79.82% | 09-27 14:50 | 76/85; 89.41%; 79.16% | 09-27 14:50 | 76/85; 89.41%; 79.16% | 3 | 3 |
| 09-27 23:10 | 35/37; 94.59%; 79.02% | 09-27 23:25 | 34/36; 94.44%; 78.52% | 09-27 23:20 | 34/36; 94.44%; 78.52% | 4 | 4 |
| 09-27 23:50 | 28/29; 96.55%; 78.94% | 09-28 04:30 | 28/29; 96.55%; 78.94% | 09-28 02:40 | 4/5; 80.00%; 31.62% | 57 | 17 |
| 09-28 12:30 | 54/59; 91.53%; 79.24% | 09-28 12:40 | 55/60; 91.67%; 79.55% | 09-28 12:35 | 53/58; 91.38%; 78.92% | 3 | 3 |
| 09-28 12:50 | 53/58; 91.38%; 78.92% | 09-28 13:45 | 55/60; 91.67%; 79.55% | 09-28 13:20 | 52/58; 89.66%; 76.75% | 12 | 12 |

### shadow:strict — upper95-floor70

No capture episodes.

### shadow:strict — upper95-floor75

No capture episodes.

### shadow:strict — upper95-floor78

No capture episodes.

### shadow:strict — upper95-floor80

No capture episodes.

### shadow:strict — upper90-floor75

No capture episodes.

## Adopted rule (September 30 amendment)

The user approved the replay recommendation, correcting the original lower-bound direction error. The shared default is **upper90-floor75: U90(matched/orders) < 0.75** (equivalently **L90(unmatched/orders) > 0.25**), with **n ≥ 1**, **P1 at n ≥ 20**, **P2 otherwise**, and **three consecutive healthy ticks for recovery**. This adopted variant suppresses both 9/13 false alarms, yields **1 episode / 153, 153, 154 ticks** at delays 0, 5, 15 minutes respectively, and **0 / 0** in both operational namespaces. It detects the September 15 shortfall at the first evaluable tick and at daytime 26/54 volume; onset latency remains unknown. At n=80 it fires through **55/80 (68.75%)**, exactly matching the current largest firing count and satisfying the ≥about-66% requirement. **All three constraints are met; none is relaxed.** At n=13 it requires at most **7 matches**, rather than the current 9, with a modeled per-window healthy firing probability of **0.001975%–0.532527%** for p=.95–.86 (current: 0.310300%–9.671777%). Overnight false alarms should therefore be much rarer for ordinary small-sample misses, although correlated misses and repeated overlapping checks preclude a nightly guarantee. This report and the offline replay verify the adopted code defaults; production deployment is not verified here.
