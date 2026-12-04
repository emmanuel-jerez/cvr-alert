# Corrected replay

## What this is

A "rehearsal" of the alert rules on past data. It runs the monitor's real detection rules over three weeks of saved history (August 31 to September 23, 2026) and records which alerts would have fired.

**Key terms**

- **CVR (conversion rate):** the share of visitors who buy.
- **Replay:** re-running the rules on old data, as if the monitor had been live then.
- **False alarm:** an alert that fires when nothing is actually wrong.

## Why it exists

Before turning the monitor on, the team needed proof that its rules catch real problems without crying wolf. The replay answered three questions:

- Would it have caught the known September 22 conversion drop?
- How many false alarms would it have raised?
- How sensitive are the results to each setting?

The settings it supported were adopted on September 24, 2026. Later rule changes, such as the September 30 order match-rate rule, were also tested here first.

## What it produces

Reports for the people who decide on the rules, not Slack messages:

- [report.md](report.md): the main results, with a review of every incident it found.
- [match-rate-bound-report.md](match-rate-bound-report.md): a comparison of options for the order match-rate rule (the share of Shopify orders that also appear as purchases in web analytics).

## How it works

1. Saved, aggregate-only numbers (counts, never personal data) were exported from PostHog for each day.
2. The replay feeds them, tick by tick, through the same detection code the live monitor uses.
3. It records every check, incident and alert.
4. It repeats the run with different settings and data delays to see how much the results change.
5. It writes the reports. Running it again on the same data gives exactly the same output.

## Key results

- **Main mode (Eye Gel orders only):** no conversion alerts in this history. Eye Gel order data is only valid from September 16, so there was too little history to judge September 22 this way.
- **Comparison modes:** counting any purchase, or allowing six days of history, both catch the September 22 drop at 13:05 Pacific (about 1.5% conversion against about 3.2% expected).
- **Order match-rate rule:** the adopted rule removes two small-sample false alarms (9 of 13 orders matched) and still fires on real problems.
- **Checkout outage test:** simulated zero-order outages are caught about an hour later, when there is enough cart activity.

---

## For developers

### Run it

```sh
python3 replay/replay.py
python3 -B -m replay.match_rate_bound
python3 -B -m unittest discover -s tests -p 'test_*.py'
```

Needs only the Python standard library; no credentials or network. `replay.py` reads saved extracts from `replay/data/` and writes `report.md`, per-check TSV detail in `replay/output/`, and a compact JSON summary under `evidence/`. `match_rate_bound` writes only `match-rate-bound-report.md` and `output/match-rate-bound-*`.

> This copy of the repository doesn't include `replay/data/`, `replay/output/` or `evidence/`. The committed reports are kept, but the replay can't be re-run here without the saved extracts.

The replay uses the monitor's shared pure core (`monitor/core/`). `replay/` itself stays stdlib-only.

### Modes and calibration

- **`strict` (result of record):** Eye Gel-only numerator, history from September 16, at least seven prior days. September 22 has only six.
- **`any_purchase` (comparison):** same rules, but any purchase counts and history starts August 31. Its September 22 incident starts at 13:05: 53 of 3,482, expected 3.290%, z −3.70.
- **Six-day counterfactual (comparison):** strict numerator with six days of history. September 22 13:05: 51 of 3,482 = 1.465%, expected 3.198%, z −3.68.
- **Bootstrap (adopted):** calibration starts at the first midnight with at least 20 eligible past z-scores, held until the next Monday freeze. `bootstrap_off` is kept as a comparison.

Raw z needs seven prior same-hour days with nonempty cohorts (7–13 days is short history; 14 is full). The noise factor phi is `max(2.5, (1.4826*MAD)^2)` over eligible scores from the 14 days before the Monday 00:00 Pacific freeze. Fewer than 20 scores carries the previous phi or gives `insufficient_calibration`.

### Adopted settings

| Choice | Adopted default |
|---|---|
| Order match rate (capture) | One-sided 90% upper Wilson bound below 75% over 3h, at least 1 qualifying order (`Adopted(capture_rule='wilson_upper', capture_confidence=.90, capture_floor=.75)`) |
| Linkage | Below 70% with at least 10 matched buyers over 3h |
| Source staleness | Failed or incomplete read, or age over 10 minutes |
| Ingestion lag | Median delivery lag over the trailing 15 minutes per source, at least 5 deliveries, stale if over 10 minutes. Fewer deliveries means no evidence, not failure |
| Page-view loss minimum | Prior-seven-day same-clock median of at least 200 page views per 30 minutes |
| Measurement recovery | Three healthy five-minute ticks in a row; missing ticks reset the streak |
| Measurement severity | Unavailable or lagging data: P1. Match rate below floor: P1 with 20+ orders, P2 with 1–19. Linkage or page-view loss: P2 |
| Persistent delivery failure | 3+ failed attempts spanning 15+ minutes |
| Thread updates | Changed reasons or direction, or CVR absolute z worse by at least 1 |

Measurement runs before CVR at the same tick. Same-direction CVR breaches within six hours form one incident; recovery needs an evaluable check at least six hours later. Traffic needs all seven prior same-hour values. A traffic breach attaches to an open CVR incident; standalone traffic needs two collapse hours in a row, both starting 06:00–21:00.

### Time and data rules

- Checks run at H:05 for H = 1…23 Pacific, using `zoneinfo` for daylight saving. There is no 00:05 check, so first views from 23:00–24:00 never enter a CVR cohort.
- An event counts only when its timestamp and ingestion time (plus any modeled delay) are before the cutoff.
- Distinct counts are computed over full rolling windows, never summed from buckets. Orders are deduplicated by decimal ID.
- No personal identifiers, IPs, emails, full URLs with query strings or row-level purchases are exported.
- The documented September 21 test order is excluded. Canceled or refunded orders still count at creation.
- **Availability is reconstructed, not proven.** Poll success and ingestion probes are simulated as successful at every historical tick; fault simulations cover failure cases.

### Inputs and re-extraction

- `queries.sql`: the read-only HogQL run on September 24. It must stay byte-identical, because the manifest stores its hash.
- `extract.py`: renders the SQL for a section, day and delay, and imports tool results. For example, `python3 replay/extract.py hourly 2026-09-22 0` prints the exact SQL. Re-extraction needs PostHog access; the offline replay never uses it.
- The saved data covers complete Pacific days August 31–September 23, at delays of 0, 5 and 15 minutes, with a manifest of expected rows and SHA-256 hashes. A missing file or row is never treated as zero.

### Sensitivity results

- Base runs hold 357 of 552 hourly CVR checks per mode at 0 and +5 minutes. At +15 minutes all 552 are held, because modeled lag exceeds the 10-minute limit. This is an artifact of the assumed delay, not evidence of a real failure.
- The adopted settings reduce incidents from 6 to 5 per mode at 0 and +5 minutes.
- Compared with the old ratio rule, the adopted match-rate rule removes the September 16 00:35 false alarm (9 of 13) in both modes. September 15 detection is unchanged.
- Looser and stricter measurement settings change holds by at most one check. These are comparisons, not threshold recommendations.

### What this does not yet satisfy

- How baselines match the repeated daylight-saving hour is not decided. The data contains no transition.
- The replay can't verify live Shopify pagination, Slack posting, scheduling or watchdog delivery. Those are covered in [monitor/](../monitor/README.md).
- Later corrections to order or identity data can't be reconstructed from these saved aggregates.
