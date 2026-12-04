"""HTTP and RIPEstat seams pinned before the remaining typing follow-up."""
from collections.abc import Mapping
from datetime import date, datetime, timezone, tzinfo
from email.message import Message
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import override
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request

from monitor.http import DeliveryFailure, HTTP, PingHTTP
from src import meta_prefixes


class FrozenDateTime(datetime):
    @classmethod
    @override
    def now(cls, tz: tzinfo | None = None) -> datetime:
        _ = tz
        return datetime(2026, 10, 6, 12, 34, 56, tzinfo=timezone.utc)


class MonitorRestParityTests(unittest.TestCase):
    def test_http_request_bytes_and_decoding(self) -> None:
        cases: list[tuple[Mapping[str, object] | None, bool, bytes | None, str]] = [
            (None, False, None, 'application/json'),
            ({'flag': True, 'n': 1}, False, b'{"flag": true, "n": 1}', 'application/json'),
            ({'flag': True, 'off': False, 'n': 1}, True, b'flag=true&off=false&n=1',
             'application/x-www-form-urlencoded'),
        ]
        responses: list[tuple[bytes, object]] = [(b'', {}), (b'null', None), (b'[1, true]', [1, True])]
        for body, form, expected, content_type in cases:
            for raw, value in responses:
                with self.subTest(body=body, form=form, raw=raw):
                    calls: list[tuple[object, str | None, str | None, float]] = []
                    def open_response(request: Request, *, timeout: float) -> io.BytesIO:
                        calls.append((request.data, request.get_header('Content-type'),
                                      request.get_header('X-test'), timeout))
                        return io.BytesIO(raw)
                    http = HTTP(); http.deadline = 25
                    with patch('monitor.http.urlopen', new=open_response), patch('monitor.http.time.monotonic', return_value=10):
                        result = http('https://example.invalid/', body, {'X-Test': 'yes'}, form)
                    self.assertEqual(result, value)
                    self.assertEqual(calls, [(expected, content_type, 'yes', 15)])

    def test_http_malformed_success_and_form_none(self) -> None:
        for raw in (b'invalid', b'\xff'):
            with self.subTest(raw=raw), patch('monitor.http.urlopen', return_value=io.BytesIO(raw)):
                with self.assertRaises(DeliveryFailure) as caught:
                    _ = HTTP()('https://example.invalid/')
                self.assertIs(type(caught.exception), DeliveryFailure)
                self.assertEqual(str(caught.exception), 'delivery failed')
                self.assertEqual((caught.exception.kind, caught.exception.ambiguous), ('malformed_response', True))
        with patch('monitor.http.urlopen') as opened:
            with self.assertRaises(AttributeError) as error:
                _ = HTTP()('https://example.invalid/', form=True)
            self.assertEqual(str(error.exception), "'NoneType' object has no attribute 'items'")
            opened.assert_not_called()

    def test_http_backend_error_reads_and_ping(self) -> None:
        url = 'https://us.posthog.com/api/projects/194853/query/'
        for status, raw, kind, consumed in ((500, b'{"exception_code":159}', 'posthog_timeout', True),
                                          (429, b'Code: 202', 'posthog_concurrency', True),
                                          (401, b'{"code":159}', 'http', False),
                                          (500, b'null', 'http', True)):
            with self.subTest(status=status, raw=raw):
                headers = Message(); headers['Retry-After'] = '17'
                stream = io.BytesIO(raw)
                failure = HTTPError(url, status, 'provider error', headers, stream)
                with patch('monitor.http.urlopen', side_effect=failure):
                    with self.assertRaises(DeliveryFailure) as caught:
                        _ = HTTP()(url)
                self.assertEqual((caught.exception.kind, caught.exception.http_status,
                                  caught.exception.retry_after, caught.exception.ambiguous),
                                 (kind, status, 17, status >= 500))
                self.assertEqual(stream.tell(), len(raw) if consumed else 0)
                self.assertEqual(str(caught.exception), 'delivery failed')
        calls: list[tuple[str, float]] = []
        def ping_response(request: Request, *, timeout: float) -> io.BytesIO:
            calls.append((request.full_url, timeout))
            return io.BytesIO(b'ignored')
        with patch('monitor.http.urlopen', new=ping_response):
            PingHTTP()('https://example.invalid/ping')
        self.assertEqual(calls, [('https://example.invalid/ping', 5)])

    def refresh(self, raw: bytes, old: object = None) -> tuple[str, list[tuple[str, int]]]:
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / 'config.json'
            if old is not None:
                _ = config.write_text(json.dumps({'prefixes': old}))
            calls: list[tuple[str, int]] = []
            def open_response(url: str, *, timeout: int) -> io.BytesIO:
                calls.append((url, timeout))
                return io.BytesIO(raw)
            with patch.object(meta_prefixes, 'CONFIG', config), patch.object(meta_prefixes, 'datetime', FrozenDateTime), patch.object(meta_prefixes, 'urlopen', new=open_response):
                meta_prefixes.refresh(date(2026, 10, 6))
            return config.read_text(), calls

    def test_refresh_preserves_config_bytes_request_and_numeric_prefixes(self) -> None:
        raw = b'{"status":"ok","data":{"prefixes":[{"prefix":"57.141.1.0/24"},{"prefix":0}],"latest_time":null}}'
        actual, calls = self.refresh(raw, ['57.141.0.0/24'])
        url = 'https://stat.ripe.net/data/announced-prefixes/data.json?resource=AS32934&starttime=2026-06-08T00:00:00&endtime=2026-10-06T12:34:56'
        expected = '{\n  "asn": 32934,\n  "holder": "Meta Platforms (Facebook)",\n  "source": "' + url + '",\n  "source_latest_time": null,\n  "fetched": "2026-10-06",\n  "announced_prefixes": 2,\n  "prefixes": [\n    "0.0.0.0/32",\n    "57.141.0.0/23"\n  ]\n}\n'
        self.assertEqual(actual, expected)
        self.assertEqual(calls, [(url, 60)])

    def test_refresh_malformed_exceptions_and_short_circuit(self) -> None:
        cases: list[tuple[bytes, object, type[Exception], str]] = [
            (b'bad', None, json.JSONDecodeError, 'Expecting value: line 1 column 1 (char 0)'),
            (b'null', None, AttributeError, "'NoneType' object has no attribute 'get'"),
            (b'[]', None, AttributeError, "'list' object has no attribute 'get'"),
            (b'{}', None, RuntimeError, 'RIPEstat returned no prefixes (status None)'),
            (b'{"status":"failed","data":null}', None, RuntimeError, 'RIPEstat returned no prefixes (status failed)'),
            (b'{"status":"ok"}', None, KeyError, "'data'"),
            (b'{"status":"ok","data":null}', None, TypeError, "'NoneType' object is not subscriptable"),
            (b'{"status":"ok","data":{}}', None, KeyError, "'prefixes'"),
            (b'{"status":"ok","data":{"prefixes":[]}}', None, RuntimeError, 'RIPEstat returned no prefixes (status ok)'),
            (b'{"status":"ok","data":{"prefixes":1}}', None, TypeError, "'int' object is not iterable"),
            (b'{"status":"ok","data":{"prefixes":[null]}}', None, TypeError, "'NoneType' object is not subscriptable"),
            (b'{"status":"ok","data":{"prefixes":[{}]}}', None, KeyError, "'prefix'"),
            (b'{"status":"ok","data":{"prefixes":[{"prefix":"bad"}]}}', None, ValueError, "'bad' does not appear to be an IPv4 or IPv6 network"),
            (b'{"status":"ok","data":{"prefixes":[{"prefix":"1.2.3.0/24"}]}}', {}, TypeError, 'can only concatenate list (not "dict") to list'),
        ]
        for raw, old, kind, message in cases:
            with self.subTest(raw=raw, old=old):
                with self.assertRaises(kind) as caught:
                    _ = self.refresh(raw, old)
                self.assertIs(type(caught.exception), kind)
                self.assertEqual(str(caught.exception), message)
