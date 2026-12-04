"""Pin cron projection reads and detector defaults before Phase 8 preparation."""
from typing import override
import unittest
from unittest.mock import patch

from monitor.core.detectors import Adopted, Measurement, SourceHealth, order_outage, watchdog
from monitor.fixtures import healthy, ingestion
import test_small_rest_parity


class ObservedResult(dict[str, object]):
    def __init__(self, calls: list[tuple[str, object]]) -> None:
        super().__init__(state='duplicate', tick=123)
        self.calls: list[tuple[str, object]] = calls

    @override
    def __contains__(self, key: object) -> bool:
        self.calls.append(('contains', key))
        return super().__contains__(key)

    @override
    def __getitem__(self, key: str) -> object:
        self.calls.append(('getitem', key))
        return super().__getitem__(key)


class Phase8MonitorParityTests(unittest.TestCase):
    # Reuse the request helper; the original cron parity cases run in their own class.
    def test_cron_projection_preserves_membership_and_lookup_order(self) -> None:
        calls: list[tuple[str, object]] = []
        result = ObservedResult(calls)
        with test_small_rest_parity.cron_request() as (request, body, statuses, headers), \
                patch('api.cron.tick.run', return_value=result):
            request.do_GET()
        self.assertEqual(calls, [('contains', 'state'), ('getitem', 'state'),
                                 ('contains', 'tick'), ('getitem', 'tick')])
        self.assertEqual((statuses, headers, body.getvalue()),
                         ([200], [('Content-Type', 'application/json')],
                          b'{"state": "duplicate", "tick": 123}'))

    def test_measurement_defaults_are_shared_and_not_checkpoint_fields(self) -> None:
        first, second = Measurement(), Measurement()
        self.assertIs(first.parameters, second.parameters)
        self.assertEqual(first.parameters, Adopted())
        self.assertEqual(first.to_state(), second.to_state())
        self.assertEqual(first.evaluate(healthy(), SourceHealth(0), 0, True,
                                        [200] * 7, ingestion()),
                         second.evaluate(healthy(), SourceHealth(0), 0, True,
                                         [200] * 7, ingestion()))

    def test_default_detectors_keep_values_and_malformed_read_failures(self) -> None:
        self.assertEqual(order_outage(healthy(), SourceHealth(0), 0),
                         {'state': 'ok', 'severity': None, 'cart_people_60m': 30,
                          'orders_60m': 5,
                          'definition': 'cart-activity proxy; not confirmed checkout failure'})
        self.assertEqual(watchdog(901, 0),
                         {'state': 'alert', 'reasons': ['evaluation_stopped'], 'severity': 'P1',
                          'delivery_path': 'independent_watchdog', 'channel': 'C0EXAMPLE01'})
        with self.assertRaises(KeyError) as raised:
            _ = order_outage({}, SourceHealth(0), 0)
        self.assertIs(type(raised.exception), KeyError)
        self.assertEqual(str(raised.exception), "'cart_people_60m'")
        detector = Measurement()
        with patch.object(detector, 'parameters', None):
            with self.assertRaises(AttributeError) as missing:
                _ = detector.evaluate(healthy(), SourceHealth(0), 0, True, [200] * 7, ingestion())
        self.assertIs(type(missing.exception), AttributeError)
        self.assertEqual(str(missing.exception), "'NoneType' object has no attribute 'source_stale_minutes'")
