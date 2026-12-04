"""Detector record parity captured from the pre-migration implementation."""
import unittest
import dis
import inspect
import sys
from collections.abc import Callable, Mapping
from types import FrameType
from typing import get_args
from monitor.core import detectors


type OpcodeTrace = Callable[[FrameType, str, object], OpcodeTrace | None]


def scenarios() -> list[tuple[str, Mapping[str, object]]]:
    history: list[Mapping[str, int | float] | None] = [{'cohort': 1000, 'converted': 100}] * 14
    row: dict[str, int | float] = {'cohort': 1000, 'converted': 100}
    source = detectors.SourceHealth(1000, ingestion_probe_at=1000)
    health: dict[str, int | float] = {'orders_3h': 100, 'matched_orders_3h': 100,
                                   'buyers_3h': 100, 'linked_buyers_3h': 100,
                                   'pageviews_30m': 1000, 'cart_people_60m': 20, 'eg_orders_60m': 1}
    ingestion: dict[str, int | float] = {name + suffix: value for name in ('pageview', 'purchase', 'cart')
                                       for suffix, value in (('_deliveries', 5), ('_median_lag_seconds', 0))}
    records: list[tuple[str, Mapping[str, object]]] = [
        ('pooled_empty', detectors.pooled([])),
        ('pooled_short', detectors.pooled(history[:7])),
        ('pooled_full', detectors.pooled(history)),
        ('cvr_missing_empty', detectors.cvr(None, [], None)),
        ('cvr_missing_short', detectors.cvr(None, history[:7], 2.5)),
        ('cvr_missing_full', detectors.cvr(None, history, 2.5)),
        ('cvr_held', detectors.cvr(row, history, 2.5, held=True)),
        ('cvr_history', detectors.cvr(row, [], 2.5)),
        ('cvr_volume', detectors.cvr({'cohort': 200, 'converted': 20}, history, 2.5)),
        ('cvr_calibration', detectors.cvr(row, history, None)),
        ('cvr_ok', detectors.cvr(row, history, 2.5)),
        ('cvr_watch', detectors.cvr({'cohort': 1000, 'converted': 60}, history, 2.5)),
        ('cvr_alert', detectors.cvr({'cohort': 1000, 'converted': 50}, history, 2.5)),
        ('traffic_missing', detectors.traffic(None, [])),
        ('traffic_history', detectors.traffic(200, [])),
        ('traffic_volume', detectors.traffic(200, [100] * 7)),
        ('traffic_ok', detectors.traffic(200, [200] * 7)),
        ('traffic_surge', detectors.traffic(500, [200] * 7)),
        ('traffic_collapse', detectors.traffic(80, [200] * 7)),
        ('order_missing', detectors.order_outage(None, source, 1000)),
        ('order_stale', detectors.order_outage(health, source, 1601)),
        ('order_volume', detectors.order_outage(dict(health, cart_people_60m=10), source, 1000)),
        ('order_ok', detectors.order_outage(health, source, 1000)),
        ('order_alert', detectors.order_outage(dict(health, eg_orders_60m=0), source, 1000)),
        ('measurement_missing', detectors.Measurement().evaluate(None, source, 1000, True, [])),
        ('measurement_ok', detectors.Measurement().evaluate(health, source, 1000, True, [1000] * 7, ingestion)),
        ('measurement_ratio', detectors.Measurement(detectors.Adopted(capture_rule='ratio')).evaluate(
            health, source, 1000, True, [1000] * 7, ingestion)),
        ('measurement_alert', detectors.Measurement().evaluate(health, source, 1000, False, [1000] * 7, ingestion)),
        ('watchdog_ok', detectors.watchdog(0, 0)),
        ('watchdog_alert', detectors.watchdog(901, 0)),
    ]
    return records


# Literal key sequences captured from HEAD before the construction changes.
EXPECTED_KEYS: dict[str, list[str]] = {'pooled_empty': ['state', 'baseline_days', 'p0'],
 'pooled_short': ['state', 'baseline_days', 'short_history', 'p0'],
 'pooled_full': ['state', 'baseline_days', 'short_history', 'p0'],
 'cvr_missing_empty': ['state', 'baseline_days', 'p0'],
 'cvr_missing_short': ['state', 'baseline_days', 'short_history', 'p0'],
 'cvr_missing_full': ['state', 'baseline_days', 'short_history', 'p0'],
 'cvr_held': ['state',
              'cohort',
              'converted',
              'rate',
              'phi',
              'baseline_state',
              'baseline_days',
              'short_history',
              'p0',
              'expected',
              'raw_z',
              'calibration_eligible'],
 'cvr_history': ['state',
                 'cohort',
                 'converted',
                 'rate',
                 'phi',
                 'baseline_state',
                 'baseline_days',
                 'p0',
                 'expected',
                 'raw_z',
                 'calibration_eligible'],
 'cvr_volume': ['state',
                'cohort',
                'converted',
                'rate',
                'phi',
                'baseline_state',
                'baseline_days',
                'short_history',
                'p0',
                'expected',
                'raw_z',
                'calibration_eligible'],
 'cvr_calibration': ['state',
                     'cohort',
                     'converted',
                     'rate',
                     'phi',
                     'baseline_state',
                     'baseline_days',
                     'short_history',
                     'p0',
                     'expected',
                     'raw_z',
                     'calibration_eligible'],
 'cvr_ok': ['state',
            'cohort',
            'converted',
            'rate',
            'phi',
            'baseline_state',
            'baseline_days',
            'short_history',
            'p0',
            'expected',
            'raw_z',
            'calibration_eligible',
            'z',
            'relative',
            'direction'],
 'cvr_watch': ['state',
               'cohort',
               'converted',
               'rate',
               'phi',
               'baseline_state',
               'baseline_days',
               'short_history',
               'p0',
               'expected',
               'raw_z',
               'calibration_eligible',
               'z',
               'relative',
               'direction'],
 'cvr_alert': ['state',
               'cohort',
               'converted',
               'rate',
               'phi',
               'baseline_state',
               'baseline_days',
               'short_history',
               'p0',
               'expected',
               'raw_z',
               'calibration_eligible',
               'z',
               'relative',
               'direction'],
 'traffic_missing': ['state'],
 'traffic_history': ['state', 'visitors'],
 'traffic_volume': ['state', 'visitors', 'expected'],
 'traffic_ok': ['state', 'visitors', 'expected', 'ratio', 'direction'],
 'traffic_surge': ['state', 'visitors', 'expected', 'ratio', 'direction'],
 'traffic_collapse': ['state', 'visitors', 'expected', 'ratio', 'direction'],
 'order_missing': ['state'],
 'order_stale': ['state', 'reason'],
 'order_volume': ['state', 'cart_people_60m', 'orders_60m'],
 'order_ok': ['state', 'severity', 'cart_people_60m', 'orders_60m', 'definition'],
 'order_alert': ['state', 'severity', 'cart_people_60m', 'orders_60m', 'definition'],
 'measurement_missing': ['state', 'holds_cvr', 'reason'],
 'measurement_ok': ['state',
                    'holds_cvr',
                    'severity',
                    'healthy_ticks',
                    'reasons',
                    'ingestion',
                    'latency_evidence',
                    'capture',
                    'capture_state',
                    'orders_3h',
                    'matched_orders_3h',
                    'buyers_3h',
                    'linkage',
                    'pageviews_30m',
                    'pageviews_expected',
                    'source_health_provenance',
                    'capture_rule',
                    'capture_bound',
                    'capture_confidence',
                    'capture_floor'],
 'measurement_ratio': ['state',
                       'holds_cvr',
                       'severity',
                       'healthy_ticks',
                       'reasons',
                       'ingestion',
                       'latency_evidence',
                       'capture',
                       'capture_state',
                       'orders_3h',
                       'matched_orders_3h',
                       'buyers_3h',
                       'linkage',
                       'pageviews_30m',
                       'pageviews_expected',
                       'source_health_provenance'],
 'measurement_alert': ['state',
                       'holds_cvr',
                       'severity',
                       'healthy_ticks',
                       'reasons',
                       'ingestion',
                       'latency_evidence',
                       'capture',
                       'capture_state',
                       'orders_3h',
                       'matched_orders_3h',
                       'buyers_3h',
                       'linkage',
                       'pageviews_30m',
                       'pageviews_expected',
                       'source_health_provenance',
                       'capture_rule',
                       'capture_bound',
                       'capture_confidence',
                       'capture_floor'],
 'watchdog_ok': ['state', 'reasons', 'severity', 'delivery_path', 'channel'],
 'watchdog_alert': ['state', 'reasons', 'severity', 'delivery_path', 'channel']}


class DetectorResultParity(unittest.TestCase):
    def test_detector_records_remain_plain_dicts_in_original_key_order(self) -> None:
        for name, record in scenarios():
            with self.subTest(case=name):
                self.assertIs(type(record), dict)
                keys: list[str] = list(record)
                self.assertEqual(keys, EXPECTED_KEYS[name])

    def test_invalid_states_keep_exact_exception_classes_and_messages(self) -> None:
        cases: list[tuple[object, type[Exception], str]] = [
            ('healthy', ValueError, 'healthy'),
            ('', ValueError, ''),
            (None, ValueError, 'None'),
            (7, ValueError, '7'),
            ([], TypeError, "unhashable type: 'list'"),
            ({}, TypeError, "unhashable type: 'dict'"),
        ]
        for state, error_type, message in cases:
            with self.subTest(state=state):
                with self.assertRaises(error_type) as caught:
                    _ = detectors.result(state)
                self.assertIs(type(caught.exception), error_type)
                self.assertEqual(str(caught.exception), message)

    def test_generic_result_keeps_keyword_order_and_value_identity(self) -> None:
        reasons = ['source_unavailable']
        record = detectors.result('alert', severity='P1', reasons=reasons, healthy_ticks=0)
        keys: list[str] = list(record)
        expected_keys: list[str] = ['state', 'severity', 'reasons', 'healthy_ticks']
        self.assertEqual(keys, expected_keys)
        self.assertIs(record['reasons'], reasons)
        self.assertIs(type(record['healthy_ticks']), int)

    def test_typed_constructors_reject_invalid_state_before_building_record(self) -> None:
        namespace = dict[str, object](vars(detectors))
        for name in ('_cvr_result', '_traffic_result', '_order_outage_result',
                     '_measurement_result', '_watchdog_result'):
            with self.subTest(constructor=name):
                # Deliberately exercise invalid runtime input outside the Literal contract.
                constructor = namespace[name]
                if not callable(constructor):
                    self.fail(f'{name} is not callable')
                instructions: dict[int, str] = {}
                built_maps: list[str] = []

                def trace(frame: FrameType, event: str, _argument: object) -> OpcodeTrace | None:
                    if frame.f_code.co_name != name:
                        return None
                    if event == 'call':
                        instructions.update((instruction.offset, instruction.opname)
                                            for instruction in dis.get_instructions(frame.f_code))
                        frame.f_trace_opcodes = True
                    elif event == 'opcode':
                        opname = instructions[frame.f_lasti]
                        if opname in ('BUILD_MAP', 'BUILD_CONST_KEY_MAP', 'MAP_ADD'):
                            built_maps.append(opname)
                    return trace

                tracing_frame = inspect.currentframe()
                if tracing_frame is None:
                    self.fail('opcode tracing requires a Python frame')
                previous_opcodes = tracing_frame.f_trace_opcodes
                # Python 3.12 requires opcode tracing to be enabled before settrace.
                tracing_frame.f_trace_opcodes = True
                previous_trace = sys.gettrace()
                try:
                    sys.settrace(trace)
                    with self.assertRaises(ValueError) as caught:
                        _ = constructor('healthy')
                finally:
                    sys.settrace(previous_trace)
                    tracing_frame.f_trace_opcodes = previous_opcodes
                self.assertIs(type(caught.exception), ValueError)
                self.assertEqual(str(caught.exception), 'healthy')
                self.assertEqual(caught.exception.args, ('healthy',))
                self.assertFalse(built_maps, 'record construction ran before state validation')

    def test_state_literal_matches_runtime_states(self) -> None:
        read_attribute: Callable[[object, str], object] = getattr
        literal_states: frozenset[object] = frozenset(get_args(read_attribute(detectors.DetectorState, '__value__')))
        self.assertEqual(literal_states, detectors.STATES)


if __name__ == '__main__':
    _ = unittest.main()
