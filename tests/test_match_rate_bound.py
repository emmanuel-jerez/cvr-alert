"""Offline order match-rate experiment: math, detector and replay boundaries."""
import json
import hashlib
import unittest
from collections.abc import Mapping
from typing import TYPE_CHECKING, Literal, TypedDict

from monitor.core.detectors import Adopted, Measurement, SourceHealth, wilson_lower_bound
from monitor.decode import loads
from monitor.narrowing import is_object, is_array
from test_replay import missing_key

if TYPE_CHECKING:
    from monitor.core.detectors import MeasurementResult
    from replay.records import CaptureInput, CaptureCheck


class ParameterChanges(TypedDict, total=False):
    capture_rule: str
    capture_confidence: float
    capture_floor: float


class LegacyMeasurementParameters(TypedDict):
    linkage_min: int | float
    linkage_buyers: int
    source_stale_minutes: int
    latency_min_deliveries: int
    pageview_expected_min: int
    capture_p1_orders: int
    recovery_ticks: int
    delivery_failure_minutes: int
    delivery_failure_attempts: int


LegacyEncodedParameters = TypedDict('LegacyEncodedParameters', {
    '$adopted': LegacyMeasurementParameters,
})


class LegacyMeasurementData(TypedDict):
    parameters: LegacyEncodedParameters
    active: bool
    healthy_ticks: int
    severity: Literal['P1', 'P2'] | None
    last_tick: int | None


class LegacyMeasurementState(TypedDict):
    version: int
    type: str
    data: LegacyMeasurementData


def number(value: object) -> int | float:
    if not isinstance(value, (int, float)):
        raise TypeError("expected a numeric test value")
    return value


def mapping(value: object) -> Mapping[str, object]:
    if not is_object(value):
        raise TypeError("expected a test mapping")
    return value


def capture_input(value: object) -> "CaptureInput":
    row = mapping(value)
    tick = row["tick"]
    if not isinstance(tick, int):
        raise TypeError("expected an integer tick")
    n, k, state = row["orders_3h"], row["matched_orders_3h"], row["capture_state"]
    if not isinstance(state, str):
        raise TypeError("expected capture state")
    return {"tick": tick, "orders_3h": None if n is None else number(n),
            "matched_orders_3h": None if k is None else number(k), "capture_state": state}


class WilsonTests(unittest.TestCase):
    def test_one_sided_known_values_and_empty_sample(self) -> None:
        # One-sided z=.95 quantile, not the two-sided 1.96 critical value.
        self.assertAlmostEqual(number(wilson_lower_bound(9, 13)), .46477, places=4)
        self.assertEqual(wilson_lower_bound(0, 10), 0)
        self.assertAlmostEqual(number(wilson_lower_bound(10, 10)), .787058, places=5)
        self.assertIsNone(wilson_lower_bound(0, 0))

    def test_invalid_samples_and_confidence_are_rejected(self) -> None:
        for matched, orders, confidence in ((1, 0, .95), (-1, 10, .95),
                                            (0, -1, .95), (1, 10, .5), (1, 10, 1)):
            with self.subTest(values=(matched, orders, confidence)), self.assertRaises(ValueError):
                _ = wilson_lower_bound(matched, orders, confidence)


class DetectorBoundTests(unittest.TestCase):
    def severity(self, value: "MeasurementResult") -> Literal['P1', 'P2'] | None:
        if 'severity' not in value:
            missing_key(self, 'severity')
        return value['severity']

    def reasons(self, value: "MeasurementResult") -> list[str]:
        if 'reasons' not in value:
            missing_key(self, 'reasons')
        return value['reasons']

    def capture_rule(self, value: "MeasurementResult") -> str:
        if 'capture_rule' not in value:
            missing_key(self, 'capture_rule')
        return value['capture_rule']

    def capture_confidence(self, value: "MeasurementResult") -> float:
        if 'capture_confidence' not in value:
            missing_key(self, 'capture_confidence')
        return value['capture_confidence']

    def capture_floor(self, value: "MeasurementResult") -> float:
        if 'capture_floor' not in value:
            missing_key(self, 'capture_floor')
        return value['capture_floor']

    def capture_bound(self, value: "MeasurementResult") -> float | None:
        if 'capture_bound' not in value:
            missing_key(self, 'capture_bound')
        return value['capture_bound']

    def holds_cvr(self, value: "MeasurementResult") -> bool:
        if 'holds_cvr' not in value:
            missing_key(self, 'holds_cvr')
        return value['holds_cvr']

    def healthy_ticks(self, value: "MeasurementResult") -> int:
        if 'healthy_ticks' not in value:
            missing_key(self, 'healthy_ticks')
        return value['healthy_ticks']

    def evaluate(self, detector: Measurement, orders: int, matched: int,
                 tick: int = 300, available: bool = True) -> "MeasurementResult":
        row = dict(orders_3h=orders, matched_orders_3h=matched,
                   buyers_3h=matched, linked_buyers_3h=matched, pageviews_30m=200)
        return detector.evaluate(row, SourceHealth(tick, ingestion_probe_at=tick),
                                 tick, available, [200] * 7)

    def test_adopted_upper_bound_volume_boundaries_and_run_log_values(self) -> None:
        for orders, matched, severity in ((13, 9, None), (13, 7, 'P2'),
                                          (54, 26, 'P1'), (80, 55, 'P1'),
                                          (80, 56, None), (1, 0, 'P2'),
                                          (1, 1, None), (0, 0, None)):
            with self.subTest(orders=orders, matched=matched):
                out = self.evaluate(Measurement(), orders, matched)
                self.assertEqual(self.severity(out), severity)
                self.assertEqual(out['state'], 'alert' if severity else 'ok')
                self.assertEqual(self.reasons(out), ['capture_below_floor'] if severity else [])
                self.assertEqual(self.capture_rule(out), 'wilson_upper')
                self.assertEqual(self.capture_confidence(out), .90)
                self.assertEqual(self.capture_floor(out), .75)
                if orders:
                    self.assertEqual(number(self.capture_bound(out)) < .75, bool(severity))
                else:
                    self.assertIsNone(self.capture_bound(out))

    def test_historical_lower_bound_and_ratio_modes_remain_available(self) -> None:
        for orders, matched, severity in ((1, 1, 'P2'), (13, 9, 'P2'), (20, 14, 'P1')):
            with self.subTest(orders=orders):
                out = self.evaluate(Measurement(Adopted(capture_rule='wilson_lower', capture_confidence=.95, capture_floor=.70)), orders, matched)
                self.assertEqual((out['state'], self.severity(out)), ('alert', severity))
                self.assertEqual(self.reasons(out), ['capture_below_floor'])
                self.assertLess(number(self.capture_bound(out)), .70)
        self.assertEqual(self.evaluate(Measurement(Adopted(capture_rule='ratio')), 1, 0)['state'], 'ok')
        self.assertEqual(self.evaluate(Measurement(), 20, 14)['state'], 'ok')
        self.assertNotIn('capture_bound', self.evaluate(Measurement(Adopted(capture_rule='ratio')), 13, 9))

    def test_adopted_capture_recovery_requires_three_consecutive_healthy_ticks(self) -> None:
        detector = Measurement()
        self.assertEqual(self.evaluate(detector, 13, 7)['state'], 'alert')
        for tick, expected in ((600, 'held'), (900, 'held'), (1200, 'ok')):
            out = self.evaluate(detector, 13, 9, tick)
            self.assertEqual(out['state'], expected)
            self.assertEqual(self.holds_cvr(out), expected == 'held')

    def test_confidence_floor_and_severity_are_configurable(self) -> None:
        # 18/20 has L90=.7811, L95=.7383: separates confidence and floor effects.
        for confidence, floor, state in ((.95, .70, 'ok'), (.95, .75, 'alert'),
                                         (.90, .75, 'ok'), (.99, .80, 'alert')):
            detector = Measurement(Adopted(capture_rule='wilson_lower',
                                          capture_confidence=confidence, capture_floor=floor,
                                          capture_p1_orders=40))
            out = self.evaluate(detector, 20, 18)
            self.assertEqual(out['state'], state)
            if state == 'alert':
                self.assertEqual(self.severity(out), 'P2')

    def test_zero_and_unavailable_capture_and_state_roundtrip(self) -> None:
        detector = Measurement()
        self.assertEqual(self.evaluate(detector, 0, 0)['state'], 'ok')
        self.assertIsNone(self.capture_bound(self.evaluate(detector, 0, 0)))
        out = self.evaluate(detector, 13, 9, available=False)
        self.assertEqual(self.reasons(out), ['capture_unavailable_order_id_defect'])
        self.assertEqual(self.severity(out), 'P1')
        self.assertIsNone(self.capture_bound(out))
        restored = Measurement.from_state(detector.to_state())
        self.assertEqual(self.evaluate(restored, 100, 100, 600)['state'], 'held')
        self.assertEqual(self.healthy_ticks(self.evaluate(restored, 100, 100, 1200)), 1)

    def test_legacy_parameter_report_and_old_checkpoint_are_compatible(self) -> None:
        for key, value in (('capture_rule', 'wilson_upper'), ('capture_confidence', .90), ('capture_floor', .75)):
            self.assertEqual(Adopted().report()[key], {'value': value, 'status': 'ADOPTED'})
        self.assertEqual(Adopted(capture_rule='wilson_lower').report()['capture_floor']['status'],
                         'EXPERIMENTAL')
        state = Measurement()
        adopted = state.parameters
        legacy: LegacyMeasurementState = {'version': 1, 'type': type(state).__name__, 'data': {
            'parameters': {'$adopted': {
                'linkage_min': adopted.linkage_min,
                'linkage_buyers': adopted.linkage_buyers,
                'source_stale_minutes': adopted.source_stale_minutes,
                'latency_min_deliveries': adopted.latency_min_deliveries,
                'pageview_expected_min': adopted.pageview_expected_min,
                'capture_p1_orders': adopted.capture_p1_orders,
                'recovery_ticks': adopted.recovery_ticks,
                'delivery_failure_minutes': adopted.delivery_failure_minutes,
                'delivery_failure_attempts': adopted.delivery_failure_attempts,
            }},
            'active': state.active,
            'healthy_ticks': state.healthy_ticks,
            'severity': state.severity,
            'last_tick': state.last_tick,
        }}
        restored = Measurement.from_state(legacy)
        self.assertEqual(self.evaluate(restored, 13, 9)['state'], 'ok')
        self.assertEqual(self.severity(self.evaluate(restored, 13, 7)), 'P2')
        changes_list: list[ParameterChanges] = [{'capture_rule': 'unknown'},
                                                {'capture_confidence': 1}, {'capture_floor': 0}]
        for changes in changes_list:
            with self.assertRaises(ValueError):
                _ = Adopted(**changes)


class ReplayBoundTests(unittest.TestCase):
    def first_check(self, value: "CaptureCheck | None") -> "CaptureCheck":
        if value is None:
            self.fail('missing first capture check')
        return value

    def test_match_rate_records_keep_pre_migration_values_and_key_order(self) -> None:
        from replay.match_rate_bound import build_report
        # Captured before the TypedDict construction change, without sorting keys.
        payload = json.dumps(build_report(), separators=(',', ':'), allow_nan=False).encode()
        self.assertEqual(hashlib.sha256(payload).hexdigest(),
                         'a7d72041a9591da198aed4730aa3846c50c8a327700904e0db25e7a357dcd9ce')

    def test_higher_floor_report_covers_all_delays_and_reproduces_saved_artifacts(self) -> None:
        from replay.match_rate_bound import ROOT, build_report, markdown
        report = build_report()
        expected_ticks = {'upper95-floor75': (153, 153, 153),
                          'upper95-floor78': (153, 154, 154),
                          'upper95-floor80': (154, 155, 155),
                          'upper90-floor75': (153, 153, 154)}
        for name, counts in expected_ticks.items():
            for delay, count in zip((0, 5, 15), counts):
                dataset = f'historical-delay{delay}'
                summary = report['datasets'][dataset][name]
                self.assertEqual((summary['episode_count'], summary['firing_ticks']), (1, count))
                defect = report['defect'][dataset][name]
                self.assertEqual(self.first_check(defect['first'])['time'], '2026-09-15T00:00:00-07:00')
                self.assertTrue(defect['left_censored'])
            daytime = report['defect']['historical-delay0'][name]['daytime']
            self.assertEqual((daytime['matched'], daytime['orders'], daytime['fires']), (26, 54, True))
            for dataset in ('live:strict', 'shadow:strict'):
                self.assertEqual(report['datasets'][dataset][name]['firing_ticks'], 0)
        self.assertEqual(report, loads((ROOT / 'output/match-rate-bound-summary.json').read_text()))
        self.assertEqual(markdown(report), (ROOT / 'match-rate-bound-report.md').read_text())

    def test_higher_upper_floors_preserve_small_samples_and_daytime_sensitivity(self) -> None:
        from replay.match_rate_bound import VARIANTS, evaluate_capture
        thresholds = {'upper95-floor75': (7, 11, 25, 53, 103),
                      'upper95-floor78': (7, 12, 26, 56, 108),
                      'upper95-floor80': (8, 13, 27, 58, 111),
                      'upper90-floor75': (7, 12, 26, 55, 105)}
        for name, maxima in thresholds.items():
            for n, maximum in zip((13, 20, 40, 80, 150), maxima):
                for k, fires in ((maximum, True), (maximum + 1, False)):
                    with self.subTest(variant=name, n=n, k=k):
                        row: "CaptureInput" = {'tick': 0, 'orders_3h': n, 'matched_orders_3h': k, 'capture_state': 'available'}
                        self.assertEqual(evaluate_capture(row, VARIANTS[name])['fires'], fires)

    def test_upper_comparator_suppresses_small_miss_but_detects_large_shortfall(self) -> None:
        from replay.match_rate_bound import evaluate_capture
        parameters = Adopted(capture_rule='wilson_upper', capture_confidence=.95, capture_floor=.70)
        for n, k, fires in ((13, 9, False), (13, 7, False), (13, 6, True),
                            (20, 9, True), (54, 26, True), (0, 0, False)):
            row: "CaptureInput" = {'tick': 0, 'orders_3h': n, 'matched_orders_3h': k, 'capture_state': 'available'}
            out = evaluate_capture(row, parameters)
            self.assertEqual(out['fires'], fires)
            if (n, k) == (13, 9):
                self.assertAlmostEqual(number(out['bound']), .853585, places=5)
        out = evaluate_capture({**row, 'orders_3h': 13, 'matched_orders_3h': 0,
                                'capture_state': 'unavailable'}, parameters)
        self.assertFalse(out['fires'])
        self.assertIsNone(out['bound'])

    def test_episodes_split_on_healthy_missing_and_gaps_and_keep_peak_tuple(self) -> None:
        from replay.match_rate_bound import evaluate_capture, summarize
        def check(tick: int, n: int | None, k: int | None, available: bool = True) -> "CaptureCheck":
            return evaluate_capture({'tick': tick, 'orders_3h': n, 'matched_orders_3h': k,
                                     'capture_state': 'available' if available else 'unavailable'},
                                    Adopted(capture_rule='ratio'))
        rows = [check(0, 13, 9), check(300, 20, 9), check(600, 20, 20),
                check(900, 13, 9), check(1200, None, None, False),
                check(1500, 13, 9), check(2100, 13, 9), check(2400, 0, 0)]
        summary = summarize(rows)
        self.assertEqual(summary['firing_ticks'], 5)
        self.assertEqual(summary['episode_count'], 4)
        self.assertEqual(summary['unavailable_ticks'], 1)
        self.assertEqual(summary['zero_order_ticks'], 1)
        self.assertEqual(summary['episodes'][0]['peak']['orders'], 20)
        self.assertEqual(summary['episodes'][0]['peak']['matched'], 9)
        self.assertEqual(summary['episodes'][0]['peak']['ratio'], .45)

    def test_saved_history_known_false_alarm_uses_epoch_and_excludes_unknowns(self) -> None:
        from replay.match_rate_bound import LIVE, VARIANTS, evaluate_capture, summarize
        data = mapping(loads(LIVE.read_text()))
        saved = data['rows']
        if not is_array(saved):
            raise TypeError('expected history rows')
        rows = sorted((capture_input(r) for r in saved if mapping(r)['namespace'] == 'live:strict'),
                      key=lambda r: r['tick'])
        expected = {'current': (1, 8), 'lower95-floor70': (3, 33),
                    'lower90-floor70': (2, 24), 'lower95-floor75': (3, 45),
                    'lower99-floor80': (26, 194), 'upper95-floor70': (0, 0),
                    'upper95-floor75': (0, 0), 'upper95-floor78': (0, 0),
                    'upper95-floor80': (0, 0), 'upper90-floor75': (0, 0)}
        for name, parameters in VARIANTS.items():
            checks = [evaluate_capture(r, parameters) for r in rows]
            summary = summarize(checks)
            self.assertEqual(summary['total_ticks'], 529)
            self.assertEqual(summary['unavailable_ticks'], 4)
            self.assertEqual((summary['episode_count'], summary['firing_ticks']), expected[name])
            case = next(r for r in checks if r['time'] == '2026-09-30T01:35:00-07:00')
            self.assertEqual((case['orders'], case['matched']), (13, 9))
            self.assertEqual(case['fires'], not name.startswith('upper'))

    def test_historical_counts_preserve_false_alarm_and_measured_defect(self) -> None:
        from replay.engine import load_data
        from replay.match_rate_bound import VARIANTS, evaluate_capture, local, summarize
        rows: "list[CaptureInput]" = [capture_input({**r, 'capture_state': 'available'})
                for t, r in sorted(load_data()['health'].items())
                if local(t)[:10] >= '2026-09-15']
        expected = {'current': (2, 156), 'lower95-floor70': (15, 269),
                    'lower90-floor70': (7, 201), 'lower95-floor75': (26, 393),
                    'lower99-floor80': (46, 1475), 'upper95-floor70': (1, 152),
                    'upper95-floor75': (1, 153), 'upper95-floor78': (1, 153),
                    'upper95-floor80': (1, 154), 'upper90-floor75': (1, 153)}
        for name, parameters in VARIANTS.items():
            checks = [evaluate_capture(r, parameters) for r in rows]
            summary = summarize(checks)
            self.assertEqual((summary['episode_count'], summary['firing_ticks']), expected[name])
            first = next(r for r in checks if r['fires'])
            self.assertEqual((first['time'], first['orders'], first['matched']),
                             ('2026-09-15T00:00:00-07:00', 22, 0))
            daytime = next(r for r in checks if r['time'] == '2026-09-15T12:00:00-07:00')
            self.assertEqual((daytime['orders'], daytime['matched'], daytime['fires']), (54, 26, True))
            case = next(r for r in checks if r['time'] == '2026-09-16T00:35:00-07:00')
            self.assertEqual((case['orders'], case['matched']), (13, 9))
            self.assertEqual(case['fires'], not name.startswith('upper'))


if __name__ == '__main__':
    _ = unittest.main()
