"""Cron wire and authentication parity captured before the small-leftover edits.

Seams: the HTTP handler's statuses, headers, response bytes and safe failure log.
"""
from collections.abc import Generator
from contextlib import contextmanager
from email.message import Message
import io
import os
from typing import TYPE_CHECKING
import unittest
from unittest.mock import patch

from api.cron.tick import authorized, handler
from monitor.offline import no_network
from monitor.runner import Disabled

if TYPE_CHECKING:
    from monitor.runner import RunResult
    from monitor.narrowing import JSON


@contextmanager
def cron_request(authorization: str | None = 'Bearer fixture') -> Generator[
        tuple[handler, io.BytesIO, list[int], list[tuple[str, str]]]]:
    request = handler.__new__(handler)
    request.headers = Message()
    if authorization is not None:
        request.headers['Authorization'] = authorization
    body = io.BytesIO()
    request.wfile = body
    statuses: list[int] = []
    headers: list[tuple[str, str]] = []

    def send_response(code: int, message: str | None = None) -> None:
        _ = message
        statuses.append(code)

    def send_header(keyword: str, value: str) -> None:
        headers.append((keyword, value))

    with no_network(), patch.dict(os.environ, {'CRON_SECRET': 'fixture'}, clear=True), \
            patch.object(request, 'send_response', send_response), \
            patch.object(request, 'send_header', send_header), \
            patch.object(request, 'end_headers'):
        yield request, body, statuses, headers


class SmallRestParityTests(unittest.TestCase):
    def test_authentication_and_rejected_requests(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(authorized('Bearer fixture'))
        with patch.dict(os.environ, {'CRON_SECRET': ''}, clear=True):
            self.assertFalse(authorized('Bearer '))
        for header in (None, '', 'fixture', 'bearer fixture', 'Bearer wrong', 'Bearer fixture '):
            with self.subTest(header=header), cron_request(header) as (request, body, statuses, headers), \
                    patch('api.cron.tick.run') as run:
                request.do_GET()
                run.assert_not_called()
                self.assertEqual((statuses, headers, body.getvalue()), ([401], [], b''))
        with patch.dict(os.environ, {'CRON_SECRET': 'fixture'}, clear=True):
            self.assertTrue(authorized('Bearer fixture'))

    def test_each_run_result_preserves_response_bytes_and_key_order(self) -> None:
        samples: "list[tuple[RunResult, bytes]]" = [
            ({'state': 'locked'}, b'{"state": "locked"}'),
            ({'tick': 123, 'state': 'duplicate'}, b'{"state": "duplicate", "tick": 123}'),
            ({'notifications': 2, 'checks': [], 'tick': 123, 'state': 'committed'},
             b'{"state": "committed", "tick": 123}'),
        ]
        for result, expected in samples:
            with self.subTest(result=result), cron_request() as (request, body, statuses, headers), \
                    patch('api.cron.tick.run', return_value=result):
                request.do_GET()
                self.assertEqual(statuses, [200])
                self.assertEqual(headers, [('Content-Type', 'application/json')])
                self.assertEqual(body.getvalue(), expected)

    def test_disabled_and_failure_responses_keep_safe_logs(self) -> None:
        with cron_request() as (request, body, statuses, headers), \
                patch('api.cron.tick.run', side_effect=Disabled()):
            request.do_GET()
            self.assertEqual((statuses, headers, body.getvalue()),
                             ([503], [('Content-Type', 'application/json')], b'{"state":"disabled"}'))
        for error in (KeyError('secret'), TypeError('secret'), ValueError('secret'), RuntimeError('secret')):
            with self.subTest(error=error), cron_request() as (request, body, statuses, headers), \
                    patch('api.cron.tick.run', side_effect=error), \
                    self.assertLogs('api.cron.tick', level='ERROR') as logs:
                request.do_GET()
                self.assertEqual((statuses, headers, body.getvalue()),
                                 ([500], [('Content-Type', 'application/json')], b'{"state":"failed"}'))
                self.assertEqual(logs.output,
                                 ['ERROR:api.cron.tick:Monitor run failed: ' + type(error).__name__])
                self.assertTrue(all(record.exc_info is None for record in logs.records))

    def test_malformed_run_outputs_keep_native_failures_and_lenient_json(self) -> None:
        # These are unchecked malformed fixtures, not widened typed run records.
        accepted: "list[tuple[JSON, bytes]]" = [
            ({}, b'{}'), ([], b'{}'),
            ({'state': None, 'tick': False}, b'{"state": null, "tick": false}'),
            ({'state': float('nan'), 'tick': float('inf')}, b'{"state": NaN, "tick": Infinity}'),
        ]
        for value, expected in accepted:
            with self.subTest(value=value), cron_request() as (request, body, statuses, headers), \
                    patch('api.cron.tick.run', return_value=value):
                request.do_GET()
                self.assertEqual((statuses, headers, body.getvalue()),
                                 ([200], [('Content-Type', 'application/json')], expected))
        for value in (None, 3, ['state']):
            with self.subTest(value=value), cron_request() as (request, body, statuses, headers), \
                    patch('api.cron.tick.run', return_value=value), \
                    self.assertLogs('api.cron.tick', level='ERROR') as logs:
                request.do_GET()
                self.assertEqual((statuses, headers, body.getvalue()),
                                 ([500], [('Content-Type', 'application/json')], b'{"state":"failed"}'))
                self.assertEqual(logs.output, ['ERROR:api.cron.tick:Monitor run failed: TypeError'])

    def test_non_ascii_authorization_keeps_exact_exception(self) -> None:
        with cron_request('Bearer \ud800') as (request, body, statuses, headers), \
                patch('api.cron.tick.run') as run:
            with self.assertRaises(UnicodeEncodeError) as raised:
                request.do_GET()
            self.assertIs(type(raised.exception), UnicodeEncodeError)
            self.assertEqual(str(raised.exception),
                             "'ascii' codec can't encode character '\\ud800' in position 7: ordinal not in range(128)")
            run.assert_not_called()
            self.assertEqual((statuses, headers, body.getvalue()), ([], [], b''))
