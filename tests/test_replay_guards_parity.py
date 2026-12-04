"""Optional replay reads: contracts captured before adding literal-key guards."""
import hashlib
import unittest
from datetime import datetime
from typing import TYPE_CHECKING
from unittest.mock import patch

from monitor.core.detectors import Adopted, Measurement
from monitor.core.timegrid import PT
from replay.engine import run
from replay.match_rate_bound import build_report, evaluate_capture, markdown
from replay.reporting import acceptance

if TYPE_CHECKING:
    from replay.records import CaptureInput, ReplayData, Simulations
    from monitor.core.detectors import MeasurementResult


class ReplayGuardsParityTests(unittest.TestCase):
    def test_capture_missing_fields_keep_failure_order_and_ratio_short_circuit(self) -> None:
        row: "CaptureInput" = {'tick': 0, 'orders_3h': 13, 'matched_orders_3h': 9,
                               'capture_state': 'available'}
        results: "tuple[tuple[MeasurementResult, str], ...]" = (
            ({'state': 'ok'}, 'reasons'), ({'state': 'ok', 'reasons': []}, 'capture_bound'))
        for result, key in results:
            with self.subTest(key=key), patch.object(Measurement, 'evaluate', return_value=result), \
                    self.assertRaises(KeyError) as caught:
                _ = evaluate_capture(row, Adopted())
            self.assertIs(type(caught.exception), KeyError)
            self.assertEqual(caught.exception.args, (key,))
            self.assertEqual(str(caught.exception), repr(key))
        ratio_result: "MeasurementResult" = {'state': 'ok', 'reasons': []}
        with patch.object(Measurement, 'evaluate', return_value=ratio_result):
            out = evaluate_capture(row, Adopted(capture_rule='ratio'))
        self.assertEqual(out, {'tick': 0, 'time': '1969-12-31T16:00:00-08:00',
                              'orders': 13, 'matched': 9, 'ratio': 0.6923076923076923,
                              'bound': 0.5146649231169191, 'available': True,
                              'fires': False, 'severity': None, 'score': 0.6923076923076923})
        nullable_bound: "MeasurementResult" = {'state': 'ok', 'reasons': [], 'capture_bound': None}
        with patch.object(Measurement, 'evaluate', return_value=nullable_bound):
            out = evaluate_capture(row, Adopted())
        self.assertEqual((out['bound'], out['score']), (None, None))
        with patch.object(Measurement, 'evaluate') as evaluate:
            out = evaluate_capture({**row, 'orders_3h': 0, 'matched_orders_3h': 0}, Adopted())
            evaluate.assert_not_called()
        self.assertEqual((out['fires'], out['ratio'], out['bound']), (False, None, None))

    def test_engine_missing_hold_fails_before_outage_or_incident_evaluation(self) -> None:
        at = datetime(2026, 9, 23, 13, 5, tzinfo=PT)
        data: "ReplayData" = {'hourly': {}, 'health': {}, 'ingestion': {}, 'diagnostics': {}}
        result: "MeasurementResult" = {'state': 'missing_data'}
        with patch('replay.engine.days', return_value=[at.date()]), \
                patch('replay.engine.ticks', return_value=[at]), \
                patch.object(Measurement, 'evaluate', return_value=result), \
                patch('replay.engine.order_outage') as outage, \
                patch('replay.engine.Incidents.evaluate') as incident:
            with self.assertRaises(KeyError) as caught:
                _ = run(data)
            outage.assert_not_called()
            incident.assert_not_called()
        self.assertIs(type(caught.exception), KeyError)
        self.assertEqual(caught.exception.args, ('holds_cvr',))
        self.assertEqual(str(caught.exception), "'holds_cvr'")
        with patch('replay.engine.days', return_value=[at.date()]), \
                patch('replay.engine.ticks', return_value=[at]):
            output = run(data)
        self.assertEqual(output['measurement_ticks'], {int(at.timestamp()): True})
        self.assertEqual([check['state'] for check in output['checks']], ['missing_data', 'missing_data'])

    def test_acceptance_first_traffic_breach_retains_time_and_values(self) -> None:
        at = datetime(2026, 9, 10, 13, 5, tzinfo=PT)
        data: "ReplayData" = {'hourly': {}, 'health': {}, 'ingestion': {}, 'diagnostics': {}}
        with patch('replay.engine.days', return_value=[at.date()]), \
                patch('replay.engine.ticks', return_value=[]):
            output = run(data)
        output['incidents'] = [{'id': 'traffic-1', 'mode': 'strict', 'detector': 'traffic',
            'detectors': ['traffic'], 'direction': 'collapse', 'start': int(at.timestamp()),
            'last_breach': int(at.timestamp()), 'severity': 'P2', 'state': 'open', 'channel': 'C0EXAMPLE01',
            'breaches': [{'time': int(at.timestamp()), 'detector': 'traffic', 'state': 'alert',
                          'direction': 'collapse', 'visitors': 30}], 'lifecycle': []}]
        simulations: "Simulations" = {'zero_orders': [], 'watchdog': [], 'source_staleness': []}
        entry = next(row for row in acceptance(output, simulations)
                     if row['case'] == 'Sep 10-11 diversion' and row['detector'] == 'traffic')
        self.assertEqual(entry, {'case': 'Sep 10-11 diversion', 'mode': 'strict', 'detector': 'traffic',
            'expected': 'standalone daytime collapse', 'result': 'fail', 'states': {},
            'incident_ids': ['traffic-1'], 'first': {'time': '2026-09-10T13:05:00-07:00',
                'detector': 'traffic', 'state': 'alert', 'direction': 'collapse', 'visitors': 30}})

    def test_match_rate_narrative_bytes_and_missing_list_failure_order(self) -> None:
        report = build_report()
        self.assertEqual(hashlib.sha256(markdown(report).encode()).hexdigest(),
                         '51f647c4e44ba245a6a0245d967059fa1fdcea76ae340f64221640c59fbca9d1')
        typical_pairs = report.pop('typical_pairs')
        with self.assertRaises(KeyError) as caught:
            _ = markdown(report)
        self.assertIs(type(caught.exception), KeyError)
        self.assertEqual(str(caught.exception), "'typical_pairs'")
        _ = report.pop('binomial_window_probabilities')
        with self.assertRaises(KeyError) as caught:
            _ = markdown(report)
        self.assertIs(type(caught.exception), KeyError)
        self.assertEqual(str(caught.exception), "'binomial_window_probabilities'")
        report['typical_pairs'] = typical_pairs
        # A lower-only narrative skips the earlier threshold comprehension.
        with patch.dict('replay.match_rate_bound.VARIANTS',
                        {'lower95-floor70': Adopted(capture_rule='wilson_lower')}, clear=True):
            with self.assertRaises(KeyError) as caught:
                _ = markdown(report)
        self.assertIs(type(caught.exception), KeyError)
        self.assertEqual(str(caught.exception), "'binomial_window_probabilities'")
