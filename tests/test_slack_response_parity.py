"""Characterize public Slack delivery/read outcomes; every transport is a fake."""
import os
import math
import unittest
from collections.abc import Callable, Mapping, Sequence
from email.message import Message
from typing import TYPE_CHECKING, Self, override
from unittest.mock import patch
from urllib.error import HTTPError

from monitor.http import HTTP, DeliveryFailure
from monitor.slack import DryRunNotifier, FailingNotifier, Slack

if TYPE_CHECKING:
    from types import TracebackType
    from monitor.narrowing import JSON
    from monitor.ports import DeadlineNotifier, Notifier


class Responses:
    def __init__(self, responses: "Sequence[JSON | Exception]") -> None:
        self.responses: "list[JSON | Exception]" = list(responses)
        self.calls: list[tuple[str, Mapping[str, object] | None, bool]] = []

    def __call__(self, url: str, body: Mapping[str, object] | None = None,
                 headers: Mapping[str, str] | None = None, form: bool = False) -> "JSON":
        _ = headers
        self.calls.append((url, body, form))
        value = self.responses.pop(0)
        if isinstance(value, Exception):
            raise value
        return value


class RawResponse:
    def __init__(self, raw: bytes) -> None:
        self.raw: bytes = raw

    def __enter__(self) -> Self:
        return self

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None,
                 traceback: "TracebackType | None") -> None:
        _ = kind, error, traceback

    def read(self) -> bytes:
        return self.raw


class SlackResponseParityTests(unittest.TestCase):
    @override
    def setUp(self) -> None:
        previous = dict(os.environ)

        def restore_env() -> None:
            os.environ.clear()
            os.environ.update(previous)

        self.addCleanup(restore_env)
        os.environ.clear()
        os.environ.update({'MONITOR_MODE': 'live', 'MONITOR_POSTING_ENABLED': 'true'})
        # Catch accidental network access even if a test stops injecting its fake.
        network = patch('monitor.http.urlopen', side_effect=AssertionError('network forbidden'))
        _ = network.start()
        self.addCleanup(network.stop)

    def outcome(self, response: "JSON", operation: Callable[[Slack], object]) -> tuple[object, ...]:
        http = Responses([response])
        try:
            result = operation(Slack('fixture', http))
        except Exception as error:
            fields = ((error.ambiguous, error.retry_after, error.kind, error.http_status, error.error)
                      if isinstance(error, DeliveryFailure) else ())
            self.assertEqual(len(http.calls), 1)
            return (type(error), str(error), *fields)
        self.assertEqual(len(http.calls), 1)
        return (result,)

    def test_send_accepts_truthy_ok_and_unchecked_timestamps(self) -> None:
        timestamps: "list[JSON]" = ['123.0', 1, True, 1.5, [1], {'x': 1}]
        accepted: "list[JSON]" = [True, 1, 'yes', [1]]
        for ts in timestamps:
            for ok in accepted:
                with self.subTest(ts=ts, ok=ok):
                    http = Responses([{'ok': ok, 'ts': ts}])
                    self.assertIs(Slack('fixture', http).send('key', 'text'), ts)
                    self.assertEqual(len(http.calls), 1)

    def test_missing_and_falsy_timestamps_remain_ambiguous(self) -> None:
        bodies: "list[JSON]" = [{'ok': True}]
        timestamps: "list[JSON]" = [None, False, 0, '', [], {}]
        bodies.extend({'ok': True, 'ts': ts} for ts in timestamps)
        for body in bodies:
            with self.subTest(body=body):
                self.assertEqual(self.outcome(body, lambda s: s.send('key', 'text')),
                                 (DeliveryFailure, 'delivery failed', True, 0, 'connection', None, None))

    def test_rejections_preserve_error_values_and_do_not_retry(self) -> None:
        codes: "list[JSON]" = ['invalid_auth', 'internal_error', 'ratelimited', 'rate_limited', None, 1, []]
        for code in codes:
            with self.subTest(code=code):
                self.assertEqual(self.outcome({'ok': False, 'error': code}, lambda s: s.send('key', 'text')),
                                 (DeliveryFailure, 'delivery failed', False, 0, 'connection', None, code))
        rejected: "list[JSON]" = [None, False, 0, '', [], {}]
        for ok in rejected:
            self.assertEqual(self.outcome({'ok': ok}, lambda s: s.lookup('key')),
                             (DeliveryFailure, 'delivery failed', False, 0, 'connection', None, None))

    def test_non_dict_bodies_keep_natural_get_errors_on_all_operations(self) -> None:
        operations: list[Callable[[Slack], object]] = [lambda s: s.send('key', 'text'),
                                                     lambda s: s.lookup('key'), lambda s: s.acknowledged('1.0')]
        cases: "list[tuple[JSON, str]]" = [(None, "'NoneType' object has no attribute 'get'"),
                                          ([], "'list' object has no attribute 'get'"),
                                          ('body', "'str' object has no attribute 'get'"),
                                          (1, "'int' object has no attribute 'get'"),
                                          (True, "'bool' object has no attribute 'get'")]
        for body, message in cases:
            for operation in operations:
                with self.subTest(body=body, operation=operation):
                    self.assertEqual(self.outcome(body, operation), (AttributeError, message))

    def test_lookup_keeps_unchecked_timestamps_and_missing_key_error(self) -> None:
        timestamps: "list[JSON]" = [None, False, 0, '', [1], {'x': 1}, '123.0']
        for ts in timestamps:
            body: "JSON" = {'ok': True, 'messages': [{'ts': ts, 'metadata': {'event_payload': {'dedupe_key': 'key'}}}]}
            http = Responses([body])
            self.assertIs(Slack('fixture', http).lookup('key'), ts)
        self.assertEqual(self.outcome({'ok': True, 'messages': [{'metadata': {'event_payload': {'dedupe_key': 'key'}}}]},
                                     lambda s: s.lookup('key')), (KeyError, "'ts'"))
        self.assertEqual(self.outcome({'ok': True}, lambda s: s.lookup('key')), (None,))

    def test_lookup_malformed_values_raise_where_the_original_read_did(self) -> None:
        cases: "list[tuple[JSON, type[Exception], str]]" = [
            ({'ok': True, 'messages': None}, TypeError, "'NoneType' object is not iterable"),
            ({'ok': True, 'messages': [1]}, AttributeError, "'int' object has no attribute 'get'"),
            ({'ok': True, 'messages': [{'metadata': None}]}, AttributeError, "'NoneType' object has no attribute 'get'"),
            ({'ok': True, 'messages': [{'metadata': {'event_payload': []}}]}, AttributeError, "'list' object has no attribute 'get'"),
            ({'ok': True, 'response_metadata': None}, AttributeError, "'NoneType' object has no attribute 'get'"),
            ({'ok': True, 'response_metadata': {'next_cursor': [1]}}, TypeError, "unhashable type: 'list'"),
        ]
        for body, exception, message in cases:
            with self.subTest(body=body):
                self.assertEqual(self.outcome(body, lambda s: s.lookup('key')), (exception, message))

    def test_lookup_reads_pages_before_reporting_absence_and_detects_cycles(self) -> None:
        http = Responses([{'ok': True, 'response_metadata': {'next_cursor': 'next'}},
                          {'ok': True, 'messages': [], 'response_metadata': {'next_cursor': 'next'}}])
        with self.assertRaises(DeliveryFailure) as caught:
            _ = Slack('fixture', http).lookup('key', parent='1.0')
        self.assertEqual((type(caught.exception), str(caught.exception), caught.exception.ambiguous),
                         (DeliveryFailure, 'delivery failed', False))
        self.assertEqual(len(http.calls), 2)
        self.assertEqual(http.calls[1][1], {'channel': 'C0EXAMPLE01', 'limit': 100, 'include_all_metadata': True,
                                          'ts': '1.0', 'cursor': 'next'})

    def test_acknowledgements_keep_checks_comparison_errors_and_short_circuiting(self) -> None:
        malformed: "list[JSON]" = [None, [], '', 0]
        for message in malformed:
            self.assertEqual(self.outcome({'ok': True, 'message': message}, lambda s: s.acknowledged('1.0')),
                             (DeliveryFailure, 'delivery failed', False, 0, 'connection', None, None))
        cases: "list[tuple[JSON, tuple[object, ...]]]" = [
            ({}, (False,)), ({'reactions': [{'name': 'eyes', 'count': True}]}, (True,)),
            ({'reactions': [{'name': 'other', 'count': None}]}, (False,)),
            ({'reactions': [{'name': 'white_check_mark', 'count': 1}, None]}, (True,)),
            ({'reactions': None}, (TypeError, "'NoneType' object is not iterable")),
            ({'reactions': [None]}, (AttributeError, "'NoneType' object has no attribute 'get'")),
            ({'reactions': [{'name': 'eyes', 'count': None}]},
             (TypeError, "'>' not supported between instances of 'NoneType' and 'int'")),
            ({'reactions': [{'name': 'eyes', 'count': '1'}]},
             (TypeError, "'>' not supported between instances of 'str' and 'int'")),
        ]
        for message, expected in cases:
            with self.subTest(message=message):
                self.assertEqual(self.outcome({'ok': True, 'message': message}, lambda s: s.acknowledged('1.0')), expected)

    def test_http_errors_and_retry_after_reach_delivery_unchanged_without_retry(self) -> None:
        for status in (400, 401, 403, 429, 500, 503):
            for header, seconds in (('12', 12), ('-1', 0), ('invalid', 0),
                                    ('Thu, 01 Jan 1970 00:00:30 GMT', 20)):
                for read in (False, True):
                    with self.subTest(status=status, header=header, read=read):
                        headers = Message()
                        headers['Retry-After'] = header
                        calls: list[object] = []

                        def open_response(request: object, *, timeout: float) -> object:
                            _ = timeout
                            calls.append(request)
                            raise HTTPError('https://slack.com/api/fake', status, 'fixture', headers, None)

                        with patch('monitor.http.urlopen', side_effect=open_response), patch('monitor.http.time.time', return_value=10):
                            client = Slack('fixture', HTTP())
                            with self.assertRaises(DeliveryFailure) as caught:
                                if read:
                                    _ = client.lookup('key')
                                else:
                                    _ = client.send('key', 'text', blocks=[])
                        failure = caught.exception
                        self.assertEqual((type(failure), str(failure), failure.ambiguous, failure.retry_after,
                                          failure.kind, failure.http_status, failure.error),
                                         (DeliveryFailure, 'delivery failed', status >= 500, seconds, 'http', status, None))
                        self.assertEqual(len(calls), 1)

    def test_raw_http_json_preserves_nonfinite_values_and_malformed_failures(self) -> None:
        for raw in (b'{"ok":true,"ts":NaN}', b'{"ok":true,"ts":Infinity}', b'{"ok":true,"ts":1e400}'):
            with self.subTest(raw=raw), patch('monitor.http.urlopen', return_value=RawResponse(raw)):
                ts = Slack('fixture', HTTP()).send('key', 'text')
                self.assertIsInstance(ts, float)
                if isinstance(ts, float):
                    self.assertTrue(math.isnan(ts) if raw.endswith(b'NaN}') else math.isinf(ts))
        for raw, ambiguous, kind in ((b'', False, 'connection'), (b'not json', True, 'malformed_response'),
                                     (b'\xff', True, 'malformed_response')):
            with self.subTest(raw=raw), patch('monitor.http.urlopen', return_value=RawResponse(raw)):
                with self.assertRaises(DeliveryFailure) as caught:
                    _ = Slack('fixture', HTTP()).send('key', 'text')
                failure = caught.exception
                self.assertEqual((type(failure), str(failure), failure.ambiguous, failure.kind),
                                 (DeliveryFailure, 'delivery failed', ambiguous, kind))

    def test_gates_and_deadline_prevent_transport_calls(self) -> None:
        http = Responses([])
        client = Slack('fixture', http)
        client.deadline = 0
        with self.assertRaises(DeliveryFailure) as caught:
            _ = client.send('key', 'text')
        self.assertFalse(caught.exception.ambiguous)
        client.deadline = float('inf')
        os.environ['MONITOR_POSTING_ENABLED'] = 'false'
        with self.assertRaises(DeliveryFailure):
            _ = client.lookup('key')
        self.assertEqual(http.calls, [])
        with self.assertRaisesRegex(RuntimeError, '^live Slack disabled$'):
            _ = Slack('fixture', http)

    def test_adapters_conform_and_dry_run_records_and_loss_are_unchanged(self) -> None:
        live: "DeadlineNotifier" = Slack('fixture', Responses([{'ok': True, 'ts': '1.0'}]))
        dry = DryRunNotifier()
        notifier: "Notifier" = dry
        self.assertEqual(live.send('key', 'text'), '1.0')
        self.assertEqual(notifier.send('key', 'text', blocks=[]), '1.000000')
        self.assertEqual(dry.messages, [{'key': 'key', 'text': 'text', 'parent': None, 'ts': '1.000000', 'blocks': []}])
        dry.lose_response = True
        with self.assertRaises(DeliveryFailure) as caught:
            _ = notifier.send('lost', 'text', parent='1.000000')
        self.assertTrue(caught.exception.ambiguous)
        self.assertEqual(notifier.lookup('lost'), '2.000000')
        self.assertFalse(dry.lose_response)
        dry.acks.add('1.000000')
        self.assertTrue(notifier.acknowledged('1.000000'))
        failing: "Notifier" = FailingNotifier()
        with self.assertRaises(DeliveryFailure) as caught:
            _ = failing.send('key', 'text')
        self.assertFalse(caught.exception.ambiguous)
