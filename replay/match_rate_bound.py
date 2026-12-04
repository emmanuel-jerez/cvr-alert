"""Offline capture-rule sensitivity; never writes the replay of record.

Run: python3 -B -m replay.match_rate_bound
The adopted upper-bound rule and historical alternatives use the shared detector.
"""
import csv
import hashlib
import json
import math
import operator
from collections.abc import Callable, Iterator
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence
    from replay.records import CaptureInput, CaptureCheck, CaptureEpisode, CaptureSummary, MatchRateReport

from monitor.core.detectors import Adopted, Measurement, SourceHealth, wilson_lower_bound
from replay.engine import load_data, run
from monitor.core.timegrid import PT

ROOT = Path(__file__).resolve().parent
LIVE = ROOT / 'data' / 'match-rate-bound-live-measurement-history-2026-09-30.json'
# Explicit parameters preserve the original comparison as live defaults change.
VARIANTS = {
    'current': Adopted(capture_rule='ratio', capture_confidence=.95, capture_floor=.70),
    'lower95-floor70': Adopted(capture_rule='wilson_lower', capture_confidence=.95, capture_floor=.70),
    'lower90-floor70': Adopted(capture_rule='wilson_lower', capture_confidence=.90, capture_floor=.70),
    'lower95-floor75': Adopted(capture_rule='wilson_lower', capture_confidence=.95, capture_floor=.75),
    'lower99-floor80': Adopted(capture_rule='wilson_lower', capture_confidence=.99, capture_floor=.80),
    'upper95-floor70': Adopted(capture_rule='wilson_upper', capture_confidence=.95, capture_floor=.70),
    'upper95-floor75': Adopted(capture_rule='wilson_upper', capture_confidence=.95, capture_floor=.75),
    'upper95-floor78': Adopted(capture_rule='wilson_upper', capture_confidence=.95, capture_floor=.78),
    'upper95-floor80': Adopted(capture_rule='wilson_upper', capture_confidence=.95, capture_floor=.80),
    'upper90-floor75': Adopted(),  # ADOPTED September 30; current means the old ratio rule.
}


# Native JSON operations retain Python's exceptions on malformed values.
json_item: Callable[..., object] = operator.getitem
json_iter: Callable[..., Iterator[object]] = iter
json_length: Callable[..., int] = len


def json_decoder() -> Callable[[str], object]:
    """Stdlib JSON is unchecked; retain a call-time lookup and return only object."""
    return json.loads


def upper_bound(matched: int, orders: int, confidence: float) -> float:
    lower = wilson_lower_bound(orders - matched, orders, confidence)
    if lower is None:
        raise TypeError("unsupported operand type(s) for -: 'int' and 'NoneType'")
    return 1 - lower


def local(tick: int) -> str:
    return datetime.fromtimestamp(tick, PT).isoformat()


def evaluate_capture(row: "CaptureInput", parameters: Adopted) -> "CaptureCheck":
    """Plain per-tick capture check, isolating capture from other health failures.

    Unknown reads and zero orders are not evidence of healthy capture. They
    remain explicit and split firing episodes; operational source rules are
    evaluated separately by the unchanged historical engine.
    """
    n, k = row['orders_3h'], row['matched_orders_3h']
    available = row['capture_state'] == 'available' and n is not None and k is not None
    bound = ratio = None
    fires = False
    if available and n is not None and k is not None and n > 0:
        ratio = k / n
        # Exercise the shared detector; neutralize unrelated measurement inputs.
        health = {'orders_3h':n, 'matched_orders_3h':k, 'buyers_3h':k,
                      'linked_buyers_3h':k, 'pageviews_30m':200}
        tick = row['tick']
        out = Measurement(parameters).evaluate(
            health, SourceHealth(tick, ingestion_probe_at=tick), tick, True, [])
        if 'reasons' not in out:
            raise KeyError('reasons')
        fires = 'capture_below_floor' in out['reasons']
        if parameters.capture_rule == 'ratio':
            bound = wilson_lower_bound(k, n, parameters.capture_confidence)
        else:
            if 'capture_bound' not in out:
                raise KeyError('capture_bound')
            bound = out['capture_bound']
    return {'tick':row['tick'], 'time':local(row['tick']), 'orders':n, 'matched':k,
                'ratio':ratio, 'bound':bound, 'available':available, 'fires':fires,
                'severity':('P1' if n is not None and n >= parameters.capture_p1_orders else 'P2') if fires else None,
                'score':bound if parameters.capture_rule != 'ratio' else ratio}


def summarize(rows: "Sequence[CaptureCheck]") -> "CaptureSummary":
    """Consecutive firing ticks only; last tick is inclusive, not recovery time.

    Peak = smallest decision statistic (ratio for current, bound otherwise),
    taking the earliest tie. Counts and ratio/bound all come from that same tick.
    """
    episodes: "list[CaptureEpisode]" = []
    current: "list[CaptureCheck]" = []
    def emit() -> None:
        if current:
            episodes.append({'start':current[0], 'end':current[-1],
                                 'peak':min(current, key=lambda r: r['score']),  # pyright: ignore[reportCallIssue, reportArgumentType]  capture score may be None; the native error is the contract
                                 'ticks':len(current), 'p1_ticks':sum(r['severity'] == 'P1' for r in current)})
    for row in rows:
        if current and (not row['fires'] or row['tick'] - current[-1]['tick'] != 300):
            emit()
            current = []
        if row['fires']:
            current.append(row)
    emit()
    fired = [r for r in rows if r['fires']]
    overnight = [r for r in rows if datetime.fromtimestamp(r['tick'], PT).hour < 6]
    return {'first':rows[0]['time'], 'last':rows[-1]['time'], 'total_ticks':len(rows),
                'unavailable_ticks':sum(not r['available'] for r in rows),
                'zero_order_ticks':sum(r['available'] and r['orders'] == 0 for r in rows),
                'episode_count':len(episodes), 'firing_ticks':len(fired),
                'p1_ticks':sum(r['severity'] == 'P1' for r in fired),
                'overnight_ticks':len(overnight), 'overnight_firing_ticks':sum(r['fires'] for r in overnight),
                'episodes':episodes}


def build_report() -> "MatchRateReport":
    report: "MatchRateReport" = {'adopted_variant':'upper90-floor75', 'variants':{name: {**asdict(p), 'comparator':'upper' if name.startswith('upper') else
                                     'ratio' if name == 'current' else 'lower'}
                            for name, p in VARIANTS.items()}, 'datasets':{}, 'engine':{}, 'cases':{}, 'defect':{},
                  'live_sha256':hashlib.sha256(LIVE.read_bytes()).hexdigest()}
    inputs: dict[str, list[object]] = {}
    for delay in (0, 5, 15):
        data = load_data(delay)
        # Capture becomes measurable on Sep 15. Earlier unavailable capture is
        # retained in full-engine results but cannot compare numerical bounds.
        inputs[f'historical-delay{delay}'] = [{**row, 'capture_state':'available'}
            for tick, row in sorted(data['health'].items()) if local(tick)[:10] >= '2026-09-15']
        report['engine'][str(delay)] = {}
        for name, parameters in VARIANTS.items():
            if name.startswith('upper'):
                continue
            result = run(data, parameters=parameters)
            measurement = [r for r in result['health_checks'] if r['detector'] == 'measurement']
            report['engine'][str(delay)][name] = {
                'measurement_episodes':[{'start':local(i['start']), 'last_breach':local(i['last_breach']),
                                          'recovery':local(i['recovered']) if 'recovered' in i else None,
                                          'severity':i['severity']} for i in result['incidents']
                                      if i['detector'] == 'measurement'],
                'alert_ticks':sum(r['state'] == 'alert' for r in measurement),
                'held_ticks':sum(r['state'] == 'held' for r in measurement),
                'cvr_held_checks':result['state_counts']['cvr'].get('held', 0)}
    # The saved export is unchecked JSON, not a declared replay record.
    export = json_decoder()(LIVE.read_text())
    if json_item(export, 'truncated') or json_item(export, 'row_count') != json_length(json_item(export, 'rows')):
        raise ValueError('incomplete saved history')
    for namespace in ('live:strict', 'shadow:strict'):
        inputs[namespace] = sorted((r for r in json_iter(json_item(export, 'rows'))  # pyright: ignore[reportCallIssue]  unchecked saved history export tick value; sorted keeps its native failure
                                    if json_item(r, 'namespace') == namespace),
                                   key=lambda r: json_item(r, 'tick'))  # pyright: ignore[reportArgumentType]  unchecked saved history export tick value; sorted keeps its native failure
    for dataset, rows in inputs.items():
        if len({json_item(r, 'tick') for r in rows}) != len(rows):
            raise ValueError('duplicate tick: ' + dataset)
        report['datasets'][dataset] = {}
        for name, parameters in VARIANTS.items():
            checks = [evaluate_capture(r, parameters) for r in rows]  # pyright: ignore[reportArgumentType]  unchecked saved history export row value; evaluate_capture keeps its native failure
            report['datasets'][dataset][name] = summarize(checks)
            for target in ('2026-09-16T00:35', '2026-09-30T01:35'):
                found = next((r for r in checks if r['time'].startswith(target)), None)
                if found:
                    report['cases'].setdefault(dataset, {}).setdefault(target, {})[name] = found
            if dataset.startswith('historical'):
                day = [r for r in checks if r['time'].startswith('2026-09-15')]
                first = next((r for r in day if r['fires']), None)
                report['defect'].setdefault(dataset, {})[name] = {
                    'first':first, 'minutes_from_day_start':(first['tick'] - day[0]['tick']) / 60 if first else None,
                    'daytime':next(r for r in day if r['time'].startswith('2026-09-15T12:00')),
                    'left_censored':bool(first and first['tick'] == day[0]['tick'])}
    report['typical_pairs'] = [{'orders':n, 'matched':k, 'ratio':k/n,
        'lower90':wilson_lower_bound(k,n,.90), 'lower95':wilson_lower_bound(k,n,.95),
        'lower99':wilson_lower_bound(k,n,.99), 'upper95':upper_bound(k,n,.95)}
        for n,k in ((13,9),(15,10),(20,14),(40,28),(80,56),(13,6),(20,9))]
    # Exact enumeration, conditional on independent binomial orders within ONE
    # window. Overlapping five-minute windows are not independent trials.
    report['binomial_window_probabilities'] = []
    for name, parameters in VARIANTS.items():
        for n in (13, 20, 40, 80, 150):
            firing_k = [k for k in range(n+1) if evaluate_capture(
                {'tick':0, 'orders_3h':n, 'matched_orders_3h':k, 'capture_state':'available'},
                parameters)['fires']]
            report['binomial_window_probabilities'].append({'variant':name, 'orders':n,
                'largest_firing_matched':max(firing_k, default=None),
                'largest_firing_ratio':max(firing_k)/n if firing_k else None, 'probabilities':{str(p):
                    sum(math.comb(n,k)*p**k*(1-p)**(n-k) for k in firing_k) for p in (.86,.90,.95)}})
    return report


def main() -> None:
    report = build_report()
    output = ROOT / 'output'
    output.mkdir(exist_ok=True)
    path = output / 'match-rate-bound-summary.json'
    _ = path.write_text(json.dumps(report, separators=(',', ':'), sort_keys=True, allow_nan=False) + '\n')
    episodes: list[dict[str, object]] = []
    for dataset, variants in report['datasets'].items():
        for name, summary in variants.items():
            for episode in summary['episodes']:
                row: dict[str, object] = {'dataset':dataset, 'variant':name, 'ticks':episode['ticks'], 'p1_ticks':episode['p1_ticks']}
                for point in ('start', 'end', 'peak'):
                    row.update({point + '_' + key: episode[point][key]
                                for key in ('time', 'orders', 'matched', 'ratio', 'bound')})
                episodes.append(row)
    with (output / 'match-rate-bound-episodes.tsv').open('w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=list(episodes[0]), delimiter='\t', lineterminator='\n')
        writer.writeheader()
        writer.writerows(episodes)
    _ = (ROOT / 'match-rate-bound-report.md').write_text(markdown(report))
    for dataset, variants in report['datasets'].items():
        for name, summary in variants.items():
            print(dataset, name, 'episodes', summary['episode_count'], 'ticks', summary['firing_ticks'])
    print('Saved', path)


def markdown(report: "MatchRateReport") -> str:
    """Keep the narrative and every numerical table reproducible together."""
    names = list(VARIANTS)
    lines = ['# Order match-rate confidence-bound replay — September 30, 2026', '',
        '**No requested lower-bound variant meets the false-alarm goal.** A lower bound below a floor '
        + 'fires more readily as sample size falls. All four variants flag both 9/13 cases. '
        + 'After evaluating the requested higher floors, the recommendation is **one-sided Wilson upper 90%, '
        + 'floor 75%, at least one order, P1 from 20 orders, three healthy ticks to recover**. '
        + 'It meets all three follow-up constraints without relaxation, including firing through '
        + '55/80 (68.75%) at daytime volume. The September 30 amendment adopts this rule as the '
        + 'shared live default. Ratio and lower-bound modes remain historical comparisons; '
        + '`current` below always means the old ratio rule, not the adopted default.', '',
        '## Reproduction and scope', '',
        'Run `python3 -B -m replay.match_rate_bound` from the repository root (Python standard library, '
        + 'no network or credentials). It writes this report, '
        + '[summary JSON](output/match-rate-bound-summary.json), and '
        + '[episode TSV](output/match-rate-bound-episodes.tsv). The original replay command and its '
        + 'report, evidence JSON and existing TSV files are regenerated separately with the adopted default.', '',
        '- Historical numerical capture comparisons cover September 15–23: 2,592 five-minute ticks '
        + 'per variant at each availability delay (0, 5 and 15 minutes). They use the immutable health '
        + 'extracts verified against `data/manifest.json`; orders and matched orders remain Eye Gel only.',
        '- The original five rules also run through the full shared historical engine over '
        + 'August 31–September 23 (6,912 ticks each), with all health reasons and three-tick recovery. '
        + 'The five upper variants are capture-only in this comparison; the adopted upper rule also runs '
        + 'through the full engine in the [replay of record](report.md).',
        '- Saved operational history is a counts-only read-only export on September 30: '
        + '`live:strict` has 529 ticks from September 28 14:40 to September 30 10:40 PT; '
        + '`shadow:strict` has 886 ticks from September 25 12:50 to September 28 14:35 PT. '
        + 'Namespaces are evaluated separately, with no gaps or duplicate instants. '
        + 'Four live and five shadow rows have unavailable capture; they are excluded from numerical '
        + 'firing and never interpreted as zero or verified healthy. See [provenance](data/match-rate-bound-provenance.md).',
        '- All times here are Pacific (UTC−07:00). The export’s `pt` strings carry a misleading `Z` '
        + 'suffix on Pacific wall times; the replay uses the integer Unix `tick` as the authoritative instant.',
        '- A **capture episode** below is a maximal run of consecutive firing five-minute ticks. '
        + 'Its end is the last firing tick, inclusive; it is not the recovery notification time. '
        + 'Healthy, unavailable, zero-order or missing ticks split runs. Severity changes do not split runs. '
        + 'This same definition makes historical and live comparisons comparable. Full-engine incidents '
        + 'can bridge up to two healthy ticks and include other causes; they are reported separately.',
        '- **Peak** means the smallest decision statistic (ratio for current; bound for Wilson), '
        + 'taking the earliest tie. Orders, matched, ratio and bound are all from that single peak tick. '
        + 'Every episode’s start/end/peak values appear below and at full precision in the TSV/JSON. '
        + 'Bounds shown for the current rule are 95% lower bounds for reference only.', '',
        '## Why the proposed lower-bound direction fails', '',
        'For matched count k, orders n, p = k/n, and z = NormalDist().inv_cdf(confidence), the '
        + 'one-sided Wilson lower bound is:', '',
        '`L = (p + z²/(2n) − z·sqrt(p(1−p)/n + z²/(4n²))) / (1 + z²/n)`', '',
        'At 95% one-sided confidence z = 1.644854 (not the two-sided 95% value 1.96). '
        + 'An empty sample returns no bound. Because L ≤ p, every existing capture breach with '
        + 'p < 70% also breaches L < 70%; dropping the minimum order count only adds eligibility. '
        + 'Raising confidence makes L smaller, and raising the floor also increases firing. '
        + 'For 9/13, L95 = **46.4774%**, L90 = **51.4665%**, L99 = **37.9250%**. '
        + 'Even 13/13 fires with L99 < 80%. No parameter among the requested lower-bound variants can suppress '
        + 'the known false alarms.', '',
        'The upper comparators use `U = 1 − L(n−k, n)` and fire when U is below the chosen floor. '
        + 'Equivalently, the one-sided lower bound on the **unmatched** share must exceed one minus that floor. '
        + 'This requires evidence of a shortfall and has the intended small-sample behavior. '
        + 'The September 30 decision amendment explicitly corrects the original lower-bound direction error.', '',
        '| Variant | Rule | Minimum orders | P1 orders |', '|---|---|---:|---:|',
        '| current | matched/orders < 70% | 10 | 20 |',
        '| lower95-floor70 | L95 < 70% | 1 | 20 |',
        '| lower90-floor70 | L90 < 70% | 1 | 20 |',
        '| lower95-floor75 | L95 < 75% | 1 | 20 |',
        '| lower99-floor80 | L99 < 80% | 1 | 20 |',
        '| upper95-floor70 (original comparator) | U95 < 70% | 1 | 20 |',
        '| upper95-floor75 | U95 < 75% | 1 | 20 |',
        '| upper95-floor78 | U95 < 78% | 1 | 20 |',
        '| upper95-floor80 | U95 < 80% | 1 | 20 |',
        '| upper90-floor75 (ADOPTED) | U90 < 75% | 1 | 20 |', '',
        'The shared detector emits `capture_below_floor`; Wilson results include `capture_rule`, '
        + '`capture_confidence`, `capture_floor` and `capture_bound` for operators. The adopted '
        + 'parameter report marks upper90-floor75 as ADOPTED. The Slack renderer still accepts '
        + 'the legacy reason identifier on older stored incidents.', '',
        '## Firing episodes and ticks', '',
        'Each cell is **episodes / firing ticks**. Counts are capture-only, with no source-failure '
        + 'or recovery-held ticks included.', '',
        '| Variant | History +0 min | History +5 min | History +15 min | Live | Shadow |',
        '|---|---:|---:|---:|---:|---:|']
    datasets = ['historical-delay0', 'historical-delay5', 'historical-delay15', 'live:strict', 'shadow:strict']
    for name in names:
        cells = [f"{report['datasets'][d][name]['episode_count']} / {report['datasets'][d][name]['firing_ticks']}"
                 for d in datasets]
        lines.append('| ' + name + ' | ' + ' | '.join(cells) + ' |')
    lines += ['', 'The capture-only baseline has 156 firing ticks at delay 0: 154 on September 15 '
              + 'and two at September 16 00:35–00:40. The saved live baseline fires eight ticks '
              + 'September 30 01:35–02:10; these are the triggering ticks, not the user-reported '
              + '01:35–02:25 incident lifecycle.', '',
              '## Known false alarms', '',
              '| Variant | Sep 16 00:35, delay 0 (9/13) | Sep 30 01:35 live (9/13) |',
              '|---|---|---|']
    for name in names:
        cells: list[str] = []
        for dataset, target in (('historical-delay0', '2026-09-16T00:35'), ('live:strict', '2026-09-30T01:35')):
            row = report['cases'][dataset][target][name]
            cells.append(f"{'FIRES' if row['fires'] else 'quiet'}; bound {row['bound']:.4%}")
        lines.append('| ' + name + ' | ' + ' | '.join(cells) + ' |')
    lines += ['', 'The JSON also records the exact historical case tick at delays 5 and 15; '
              + 'delayed inputs can differ from 9/13. The 9/13 case is not substituted into delayed data.', '',
              '## September 15 defect and detection latency', '',
              'The engine makes capture available starting **September 15 00:00**, not September 16. '
              + 'Before September 15 it emits `capture_unavailable_order_id_defect`; that earlier '
              + 'unavailable period cannot test numerical match-rate sensitivity. On September 15 '
              + 'the saved counts can be evaluated directly, treating their shortfall as measured. '
              + 'Every variant first fires at **00:00 PT**, with **0/22** at delay 0 and **0/20** '
              + 'at delays 5 and 15; all are P1. Thus the delay from the first evaluable tick is '
              + '**0 minutes for every variant**. The defect is already present at that boundary: '
              + 'actual latency from defect onset is unknown, not proven zero. In the full engine '
              + 'the measurement incident was already open from the earlier unavailable period.', '',
              'At daytime volume, the observed September 15 12:00 delay-0 tick is **26/54 = 48.15%**, '
              + 'close to the approximately 46.9% defect magnitude in the background. U95 is '
              + '**59.15%**, so the original upper95-floor70 comparator also fires P1 at that tick. Its capture '
              + 'episode runs 00:00–12:35 (152 ticks), versus 00:00–12:45 (154 ticks) for current. '
              + 'All three delay runs retain 152 firing ticks for that original comparator. '
              + 'These data show first-tick detection of the existing defect, but cannot establish '
              + 'latency for a newly starting 46.9% defect diluted into a previously healthy three-hour window.', '',
              '| Upper variant | Sep 15 first fire PT (+0 / +5 / +15 min) | Sep 15 12:00 PT, delay 0 (26/54) |',
              '|---|---|---|']
    for name in names:
        if not name.startswith('upper'):
            continue
        first_times: list[str] = [report['defect'][f'historical-delay{d}'][name]['first']['time'][11:16]  # pyright: ignore[reportOptionalSubscript]  first capture check may be None; the native error is the contract
                       for d in (0, 5, 15)]
        daytime = report['defect']['historical-delay0'][name]['daytime']
        lines.append(f"| {name} | {' / '.join(first_times)} | "
                     + f"{'FIRES P1' if daytime['fires'] else 'quiet'}; U={daytime['bound']:.4%} |")
    lines += ['', '## Firing thresholds by sample size', '',
              'Each cell shows the **largest matched count / orders (ratio)** that still fires. '
              + 'The next integer matched count is quiet; comparisons use unrounded bounds and strict `<`. '
              + 'The current ratio rule and original upper comparator are included as references.', '',
              '| Variant | n=13 | n=20 | n=40 | n=80 | n=150 |',
              '|---|---:|---:|---:|---:|---:|']
    for name in names:
        if name != 'current' and not name.startswith('upper'):
            continue
        if 'binomial_window_probabilities' not in report:
            raise KeyError('binomial_window_probabilities')
        thresholds = {r['orders']: r for r in report['binomial_window_probabilities'] if r['variant'] == name}
        cells = [f"{thresholds[n]['largest_firing_matched']}/{n} "
                 + f"({thresholds[n]['largest_firing_ratio']:.2%})" for n in (13, 20, 40, 80, 150)]
        lines.append('| ' + name + ' | ' + ' | '.join(cells) + ' |')
    lines += ['', 'All four higher-floor variants meet the requested minimum daytime firing threshold '
              + 'of about 66% at n=80. **upper90-floor75** matches the current maximum exactly '
              + '(55/80 = 68.75%) while retaining the 7/13 small-sample cutoff shared with '
              + 'upper95-floor75 and upper95-floor78. upper95-floor75 only reaches 53/80 (66.25%); '
              + 'upper95-floor78 reaches 56/80 (70%) and upper95-floor80 reaches 58/80 (72.5%). '
              + 'The recommended 90% confidence trades stronger evidence requirements for daytime '
              + 'sensitivity at a lower 75% floor. At n=150 its cutoff is 70%, versus 72% for '
              + 'upper95-floor78; it is therefore closer to the current rule over both daytime volumes. '
              + 'No constraint is relaxed. The threshold tends toward 75% as volume increases, '
              + 'so this does not preserve an exact 70% threshold at arbitrarily large volumes.', '',
              '## Typical samples', '',
              '| Orders | Matched | Ratio | L90 | L95 | L99 | U95 (diagnostic) |',
              '|---:|---:|---:|---:|---:|---:|---:|']
    if 'typical_pairs' not in report:
        raise KeyError('typical_pairs')
    for row in report['typical_pairs']:
        lines.append(f"| {row['orders']} | {row['matched']} | " + ' | '.join(
            f"{row[key]:.4%}" for key in ('ratio', 'lower90', 'lower95', 'lower99', 'upper95')) + ' |')
    lines += ['', '## Overnight behavior and limits', '',
              'Overnight here means 00:00–05:55 PT. The live export covers two such nights '
              + '(144 ticks) and shadow covers three (216 ticks).', '',
              '| Variant | Live overnight firing ticks / 144 | Shadow overnight firing ticks / 216 |',
              '|---|---:|---:|']
    for name in names:
        lines.append(f"| {name} | {report['datasets']['live:strict'][name]['overnight_firing_ticks']} | "
                     + f"{report['datasets']['shadow:strict'][name]['overnight_firing_ticks']} |")
    lines += ['', 'As a conditional model, exact binomial enumeration for one independent '
              + '13-order window gives the probabilities below. The assumed healthy match rate is '
              + '86%, 90% or 95%; these are illustrative baseline values, not a fitted same-hour model.', '',
              '| Variant | Largest matched count that fires, n=13 | P(fire), p=.86 | p=.90 | p=.95 |',
              '|---|---:|---:|---:|---:|']
    if 'binomial_window_probabilities' not in report:
        raise KeyError('binomial_window_probabilities')
    for row in report['binomial_window_probabilities']:
        if row['orders'] == 13:
            lines.append(f"| {row['variant']} | {row['largest_firing_matched']} | " + ' | '.join(
                f"{row['probabilities'][str(p)]:.6%}" for p in (.86, .90, .95)) + ' |')
    lines += ['', 'Five-minute windows overlap heavily; these probabilities are **not nightly alert '
              + 'rates**, and 95% is not a 5% sequential false-alarm guarantee. Thank-you-page misses '
              + 'may also be correlated. Five operational nights and eight post-defect historical '
              + 'days cannot establish future false-alarm rates. Additional firing episodes from '
              + 'lower bounds are not automatically all proven false alarms; only the two named '
              + '9/13 examples have that classification. No service or customer-level investigation '
              + 'was performed.', '',
              '## Full historical incident-engine cross-check', '',
              'All causes are enabled; full-history measurements include the 15 days of unavailable '
              + 'capture before September 15. Alert ticks below include every measurement reason; '
              + 'held ticks are recovery holds only. The JSON includes every measurement incident’s '
              + 'start, last breach, recovery and severity.', '',
              '| Delay min | Variant | Measurement incidents | Alert ticks | Held ticks | CVR held checks |',
              '|---:|---|---:|---:|---:|---:|']
    for delay in ('0', '5', '15'):
        for name in report['engine'][delay]:
            row = report['engine'][delay][name]
            lines.append(f"| {delay} | {name} | {len(row['measurement_episodes'])} | {row['alert_ticks']} | "
                         + f"{row['held_ticks']} | {row['cvr_held_checks']} |")
    lines += ['', 'The +15-minute full-engine run remains continuously in alert because the '
              + 'induced delivery lag exceeds the existing ten-minute limit. Its single incident '
              + 'therefore conceals numerical capture differences; the capture-only tables above '
              + 'isolate those differences. Neither operational export supplies all inputs needed '
              + 'for a full-engine counterfactual, so it is used only for the requested per-tick '
              + 'capture evaluation.', '',
              '## Verification', '',
              'Automated tests cover one-sided known values and empty samples, invalid parameters, '
              + 'adopted upper-bound boundaries, historical ratio compatibility, the minimum and P1/P2 split, confidence/floor '
              + 'changes, three-tick recovery, missing/unavailable input, checkpoint compatibility, '
              + 'episode gaps and peaks, the upper comparator, and saved historical/live case counts. '
              + 'Existing tests check the primary replay TSVs byte for byte. The full offline suite '
              + 'also covers renderer/investigator and monitor behavior; the optional local Postgres '
              + 'integration test is skipped when its local dependencies are absent.', '',
              'A separate arithmetic audit inverted the binomial score test at each floor, '
              + 'without calling the Wilson bound implementation: all **91,910** dataset/variant '
              + 'tick evaluations reproduce the reported firing and episode counts. Manual review '
              + 'checked the confidence-tail direction, source timestamp interpretation, both 9/13 '
              + 'cases, the September 15 daytime sample and onset limitation. The original replay '
              + 'and new report are regenerated to check artifact stability before committing. '
              + 'No network, credentials, live configuration changes or external messages are involved.', '',
              '## Every capture episode', '',
              'All dates/times are Pacific, 2026. A sample cell is **matched/orders; ratio; bound**. '
              + 'The peak tick is included separately. “P1 ticks” uses the unchanged 20-order split. '
              + 'End times are inclusive; no interval duration is inferred by subtracting endpoints.', '']
    def sample(row: "CaptureCheck") -> str:
        return f"{row['matched']}/{row['orders']}; {row['ratio']:.2%}; {row['bound']:.2%}"
    def stamp(row: "CaptureCheck") -> str:
        return row['time'][5:16].replace('T', ' ')
    for dataset in datasets:
        for name in names:
            summary = report['datasets'][dataset][name]
            lines += [f'### {dataset} — {name}', '']
            if not summary['episodes']:
                lines += ['No capture episodes.', '']
                continue
            lines += ['| Start PT | Start sample | End PT | End sample | Peak PT | Peak sample | Ticks | P1 ticks |',
                      '|---|---|---|---|---|---|---:|---:|']
            for e in summary['episodes']:
                lines.append(f"| {stamp(e['start'])} | {sample(e['start'])} | {stamp(e['end'])} | "
                             + f"{sample(e['end'])} | {stamp(e['peak'])} | {sample(e['peak'])} | "
                             + f"{e['ticks']} | {e['p1_ticks']} |")
            lines.append('')
    lines += ['## Adopted rule (September 30 amendment)', '',
              'The user approved the replay recommendation, correcting the original lower-bound direction error. '
              + 'The shared default is **upper90-floor75: U90(matched/orders) < 0.75** '
              + '(equivalently **L90(unmatched/orders) > 0.25**), with **n ≥ 1**, **P1 at n ≥ 20**, '
              + '**P2 otherwise**, and **three consecutive healthy ticks for recovery**. This '
              + 'adopted variant suppresses both 9/13 false alarms, yields **1 episode / 153, 153, 154 ticks** '
              + 'at delays 0, 5, 15 minutes respectively, and **0 / 0** in both operational namespaces. It '
              + 'detects the September 15 shortfall at the first evaluable tick and at daytime '
              + '26/54 volume; onset latency remains unknown. At n=80 it fires through **55/80 (68.75%)**, '
              + 'exactly matching the current largest firing count and satisfying the ≥about-66% requirement. '
              + '**All three constraints are met; none is relaxed.** At n=13 it requires at most **7 matches**, '
              + 'rather than the current 9, with a modeled per-window healthy firing probability '
              + 'of **0.001975%–0.532527%** for p=.95–.86 (current: 0.310300%–9.671777%). Overnight false alarms should therefore '
              + 'be much rarer for ordinary small-sample misses, although correlated misses and '
              + 'repeated overlapping checks preclude a nightly guarantee. This report and the offline replay '
              + 'verify the adopted code defaults; production deployment is not verified here.', '']
    return '\n'.join(lines)


if __name__ == '__main__':
    main()
