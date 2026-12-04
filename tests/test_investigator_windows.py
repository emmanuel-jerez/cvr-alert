"""Inspect rendered live SQL without credentials or provider calls."""
from datetime import datetime
import unittest
from unittest.mock import patch
from typing import override

from test_monitor_adapters import present, string_value
from test_investigator_runtime import is_tuple
from investigator.live import breakdown
from investigator.packet import build
from investigator.tools import LiveToolbox
from monitor.offline import no_network
from monitor.shopify import OrderRead


class BreakdownWindowTests(unittest.TestCase):
    @override
    def setUp(self) -> None:
        _ = self.enterContext(no_network())
        _ = self.enterContext(patch('investigator.live.Shopify.read', return_value=OrderRead(0, False, False)))

    def test_midnight_scan_uses_cohort_day(self) -> None:
        packet = build('sep15-invalid-order-ids')
        window = packet['windows']['default']
        self.assertEqual(window, {'start': '2026-09-14T21:00:00-07:00',
                                  'end': '2026-09-15T00:00:00-07:00'})
        box = LiveToolbox(env={key: 'synthetic' for key in LiveToolbox.REQUIRED_ENV}, packet=packet)
        with patch('investigator.live.hogql', return_value=[]) as query:
            _ = breakdown(box, {'dimension': 'utm_campaign', 'window': window})
        call: object = present(query.call_args)
        if not is_tuple(call) or not is_tuple(call[0]):
            self.fail('expected a recorded query call')
        sql = string_value(call[0][1])
        self.assertIn("timestamp >= toDateTime('2026-09-14 07:00:00') AND timestamp < toDateTime('2026-09-15 07:00:00')", sql)
        start, end = (int(datetime.fromisoformat(window[k]).timestamp()) for k in ('start', 'end'))
        self.assertIn(f'ARRAY JOIN [tuple({end}, {start}, {end})] AS g', sql)

    def test_same_day_packet_cutoff_is_preserved(self) -> None:
        for case in ('sep22-meta-surge', 'sep10-11-diversion'):
            packet = build(case)
            box = LiveToolbox(env={key: 'synthetic' for key in LiveToolbox.REQUIRED_ENV}, packet=packet)
            with self.subTest(case=case), patch('investigator.live.hogql', return_value=[]) as query:
                result = breakdown(box,
                                   {'dimension': 'utm_campaign', 'window': packet['windows']['default']})
                self.assertEqual(result['observed_at'], packet['time'])
                at = datetime.fromisoformat(packet['time'])
                start, end = (int(datetime.fromisoformat(packet['windows']['default'][k]).timestamp())
                              for k in ('start', 'end'))
                call: object = present(query.call_args)
                if not is_tuple(call) or not is_tuple(call[0]):
                    self.fail('expected a recorded query call')
                self.assertIn(f'ARRAY JOIN [tuple({int(at.timestamp())}, {start}, {end})] AS g', string_value(call[0][1]))
