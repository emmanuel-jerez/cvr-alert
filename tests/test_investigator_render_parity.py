"""Renderer parity captured before narrowing validated answers and timestamps."""
from datetime import datetime
from pathlib import Path
import unittest

from investigator.render import reply_document
from test_investigator_schema import golden_answer, golden_log


GOLDEN = Path(__file__).parent / 'golden' / 'scripted'
STAMP = '2026-09-24T13:05:00-07:00'


class RenderParityTests(unittest.TestCase):
    def test_one_shot_log_keeps_cited_answer_and_golden_reply(self) -> None:
        # A second validation would exhaust the iterator and reject its citations.
        document = reply_document(golden_answer(), iter(golden_log()), {'time': STAMP}, {})
        self.assertEqual(document.text(), (GOLDEN / 'sep22-meta-surge-reply.txt').read_text())

    def test_invalid_answers_keep_ordered_problem_message(self) -> None:
        cases: tuple[tuple[object, str], ...] = (
            (None, 'Cannot render invalid investigation: $: expected object'),
            ({'summary': 7, 'likely': [], 'undetermined': [], 'actions': []},
             'Cannot render invalid investigation: $.summary: expected string; ' +
             'likely and undetermined cannot both be empty'),
        )
        for answer, message in cases:
            with self.subTest(answer=answer), self.assertRaises(ValueError) as caught:
                _ = reply_document(answer, iter(golden_log()), {'time': STAMP}, {})
            self.assertIs(type(caught.exception), ValueError)
            self.assertEqual(str(caught.exception), message)

    def test_nondict_answer_does_not_consume_execution_log(self) -> None:
        entry: dict[str, object] = {}
        entries = iter([entry])
        with self.assertRaises(ValueError) as caught:
            _ = reply_document(None, entries, {}, {})
        self.assertEqual(str(caught.exception), 'Cannot render invalid investigation: $: expected object')
        self.assertIs(next(entries), entry)

    def test_timestamp_selection_preserves_falsey_fallback(self) -> None:
        falsey: tuple[object, ...] = (None, False, 0, '', [], {})
        expected = (GOLDEN / 'sep22-meta-surge-reply.txt').read_text()
        for checked_at in falsey:
            with self.subTest(checked_at=checked_at):
                document = reply_document(golden_answer(), iter(golden_log()),
                                          {'time': STAMP}, {'checked_at': checked_at})
                self.assertEqual(document.text(), expected)
        document = reply_document(golden_answer(), iter(golden_log()), {}, {'checked_at': STAMP})
        self.assertEqual(document.text(), expected)

    def test_malformed_timestamps_keep_exact_native_exceptions(self) -> None:
        values: tuple[object, ...] = (None, False, 0, True, 7, 1.5, b'time', [], ['time'], {},
                                     {'time': STAMP}, datetime(2026, 9, 24), '', 'invalid', '2026-99-24')
        for value in values:
            for source in ('checked_at', 'packet'):
                # Truthy checked_at wins; otherwise a malformed packet supplies the value.
                meta: dict[str, object] = {'checked_at': value} if source == 'checked_at' else {}
                packet: dict[str, object] = {'time': value}
                if source == 'checked_at' and value:
                    packet = {}
                with self.subTest(value=value, source=source):
                    expected_type = ValueError if isinstance(value, str) else TypeError
                    message = (f'Invalid isoformat string: {value!r}' if isinstance(value, str)
                               else 'fromisoformat: argument must be str')
                    if value == '2026-99-24':
                        message = 'month must be in 1..12'
                    with self.assertRaises(expected_type) as caught:
                        _ = reply_document(golden_answer(), iter(golden_log()), packet, meta)
                    self.assertIs(type(caught.exception), expected_type)
                    self.assertEqual(str(caught.exception), message)

    def test_missing_packet_time_keeps_key_error(self) -> None:
        with self.assertRaises(KeyError) as caught:
            _ = reply_document(golden_answer(), iter(golden_log()), {}, {})
        self.assertIs(type(caught.exception), KeyError)
        self.assertEqual(str(caught.exception), "'time'")
