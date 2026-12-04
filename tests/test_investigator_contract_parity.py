"""Intent/window observations captured before the Phase 8 declaration changes."""
from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
from typing import TYPE_CHECKING
import unittest
from unittest.mock import patch

from investigator.__main__ import main
from investigator.packet import live
from investigator.tools import window_bounds
from monitor.formatting import format_message
from test_investigator_packet import intent, packet_json, SNAPSHOT
from test_formatting_parity import delete_item

if TYPE_CHECKING:
    from investigator.packet import Window


class InvestigatorContractParityTests(unittest.TestCase):
    def test_packet_bytes_and_fixed_clock_cli(self) -> None:
        self.assertEqual(packet_json(), SNAPSHOT.read_text())
        output = StringIO()
        with patch('time.time', return_value=1790186700), redirect_stdout(output):
            self.assertEqual(main(['packet', '--case', 'sep22-meta-surge']), 0)
        self.assertEqual(sha256(output.getvalue().encode()).hexdigest(),
                         '91d4cd4583bc3653ecbb02b7fd3a301d0fbe9dbd243bec94419b5c7513692e2c')

    def test_delivery_reads_and_nullable_severity_keep_failures(self) -> None:
        for field in ('action', 'severity', 'incident_id', 'mode'):
            entry = intent('measurement')
            delete_item(entry, field)
            with self.subTest(missing=field), self.assertRaises(KeyError) as caught:
                _ = live(entry)
            self.assertIs(type(caught.exception), KeyError)
            self.assertEqual(str(caught.exception), repr(field))
        entry = intent('measurement')
        with patch.dict(entry, severity=None):
            self.assertTrue(format_message(entry).startswith('🧪 *Low order match rate · Eye Gel*'))
            with self.assertRaises(ValueError) as caught:
                _ = live(entry)
            self.assertIs(type(caught.exception), ValueError)
            self.assertEqual(str(caught.exception), 'malformed investigator packet: severity')

    def test_window_reads_keep_bounds_order_and_native_errors(self) -> None:
        window: "Window" = {'start': '2026-09-22T10:00:00-07:00',
                            'end': '2026-09-22T13:00:00-07:00'}
        before = list(window.items())
        self.assertEqual(tuple(bound.isoformat() for bound in window_bounds(window)),
                         tuple(window.values()))
        self.assertEqual(list(window.items()), before)
        malformed: tuple[tuple[dict[str, str], type[Exception], str], ...] = (
            ({'end': 'x'}, KeyError, "'start'"),
            ({'start': 'bad', 'end': 'bad'}, ValueError, "Invalid isoformat string: 'bad'"),
            ({'start': '2026-09-22T10:00:00', 'end': '2026-09-22T13:00:00'},
             ValueError, 'window must use Pacific ISO offsets'),
            ({'start': '2026-09-22T13:00:00-07:00', 'end': '2026-09-22T13:00:00-07:00'},
             ValueError, 'window must be ordered and at most seven days'),
        )
        for value, error, message in malformed:
            with self.subTest(window=value), self.assertRaises(error) as caught:
                _ = window_bounds(value)
            self.assertIs(type(caught.exception), error)
            self.assertEqual(str(caught.exception), message)
