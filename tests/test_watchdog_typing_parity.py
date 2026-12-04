"""Watchdog adapter parity captured before the Phase 4 record rewrites."""
import json
from collections.abc import Generator
from contextlib import contextmanager
from http.client import HTTPException, InvalidURL
import unittest
from typing import TYPE_CHECKING
from unittest.mock import patch
from urllib.request import Request

from monitor.http import DeliveryFailure, PingHTTP
from monitor.offline import no_network
from monitor.watchdog import Heartbeat, SimulatedWatchdog

if TYPE_CHECKING:
    from monitor.ports import Watchdog


class WatchdogParityTests(unittest.TestCase):
    def test_ping_http_sends_descriptive_user_agent(self) -> None:
        requests: list[Request] = []
        reads: list[bool] = []

        class Response:
            def read(self) -> bytes:
                reads.append(True)
                return b'ok'

        @contextmanager
        def request(value: Request, timeout: int) -> Generator[Response]:
            self.assertEqual(timeout, 5)
            requests.append(value)
            yield Response()

        with no_network(), patch('monitor.http.urlopen', side_effect=request):
            for signal in ('ping', 'fail'):
                url = f'https://example.invalid/{signal}'
                PingHTTP()(url)
                self.assertEqual(requests[-1].full_url, url)
                self.assertEqual(requests[-1].get_method(), 'GET')
                self.assertEqual(requests[-1].get_header('User-agent'), 'cvr-alert-monitor/1 (watchdog)')
        self.assertEqual(reads, [True, True])

    def test_ping_http_contains_transport_and_response_failures_without_logging_secrets(self) -> None:
        for error in (InvalidURL('private-token'), HTTPException('private-token'), RuntimeError('private-token')):
            for stage in ('open', 'read', 'close'):
                class Response:
                    def read(self) -> bytes:
                        if stage=='read':raise error
                        return b''

                @contextmanager
                def request(value: object, timeout: int) -> Generator[Response]:
                    _ = value, timeout
                    if stage=='open':raise error
                    yield Response()
                    if stage=='close':raise error

                with self.subTest(error=type(error).__name__,stage=stage), no_network(), \
                        patch('monitor.http.urlopen',side_effect=request), \
                        self.assertLogs('monitor.http',level='ERROR') as logs:
                    with self.assertRaises(DeliveryFailure) as raised:
                        PingHTTP()('https://example.invalid/private-token')
                    self.assertEqual(str(raised.exception),'delivery failed')
                    self.assertEqual(logs.output,[f'ERROR:monitor.http:Watchdog signal failed: {type(error).__name__}'])
                    self.assertTrue(all(record.exc_info is None for record in logs.records))

    def test_simulated_alert_records_and_recovery(self) -> None:
        watchdog = SimulatedWatchdog()
        port: "Watchdog" = watchdog
        port.ping(0)
        self.assertEqual(watchdog.check(900)['state'], 'ok')
        self.assertEqual(watchdog.alerts, [])
        value = watchdog.check(901)
        self.assertEqual(list(value), ['state', 'reasons', 'severity', 'delivery_path', 'channel'])
        self.assertIsNot(value, watchdog.alerts[0])
        port.fail(1200)
        self.assertEqual(watchdog.last, 0)
        self.assertEqual(watchdog.signals, [('ping', 0), ('fail', 1200)])
        self.assertEqual(json.dumps(watchdog.alerts),
                         '[{"state": "alert", "reasons": ["evaluation_stopped"], "severity": "P1", ' +
                         '"delivery_path": "independent_watchdog", "channel": "C0EXAMPLE01", ' +
                         '"time": 901, "seconds_since_evaluation": 901}, ' +
                         '{"state": "alert", "reasons": ["persistent_delivery_failure"], "severity": "P1", ' +
                         '"delivery_path": "independent_watchdog", "channel": "C0EXAMPLE01", "time": 1200}]')
        for alert in watchdog.alerts:
            self.assertIs(type(alert), dict)
        port.ping(1500)
        self.assertEqual(watchdog.check(1500)['state'], 'ok')
        self.assertEqual(len(watchdog.alerts), 2)
        self.assertEqual(watchdog.last, 1500)
        self.assertEqual(watchdog.signals, [('ping', 0), ('fail', 1200), ('ping', 1500)])

    def test_no_evaluation_keeps_null_elapsed_time_and_repeated_alerts(self) -> None:
        watchdog = SimulatedWatchdog()
        _ = watchdog.check(900)
        _ = watchdog.check(901)
        self.assertEqual(json.dumps(watchdog.alerts),
                         '[{"state": "alert", "reasons": ["evaluation_stopped"], "severity": "P1", ' +
                         '"delivery_path": "independent_watchdog", "channel": "C0EXAMPLE01", ' +
                         '"time": 900, "seconds_since_evaluation": null}, ' +
                         '{"state": "alert", "reasons": ["evaluation_stopped"], "severity": "P1", ' +
                         '"delivery_path": "independent_watchdog", "channel": "C0EXAMPLE01", ' +
                         '"time": 901, "seconds_since_evaluation": null}]')
        self.assertIsNone(watchdog.last)
        self.assertEqual(watchdog.signals, [])

    def test_heartbeat_optional_urls_and_protocol(self) -> None:
        urls: list[str] = []

        def http(url: str) -> None:
            urls.append(url)

        with no_network():
            for url, fail_url, expected in (
                (None, None, []), ('', '', []),
                ('fixture-ping', None, ['fixture-ping']),
                (None, 'fixture-fail', ['fixture-fail']),
                ('fixture-ping', 'fixture-fail', ['fixture-ping', 'fixture-fail']),
            ):
                with self.subTest(url=url, fail_url=fail_url):
                    urls.clear()
                    port: "Watchdog" = Heartbeat(url, fail_url, http)
                    self.assertIsNone(port.ping(1))
                    self.assertIsNone(port.fail(2))
                    self.assertEqual(urls, expected)

    def test_heartbeat_preserves_transport_exception(self) -> None:
        for error in (DeliveryFailure(False), ValueError('fixture transport failure')):
            with self.subTest(error=type(error).__name__):
                def http(url: str) -> None:
                    _ = url
                    raise error

                port: "Watchdog" = Heartbeat('fixture-ping', 'fixture-fail', http)
                for send in (port.ping, port.fail):
                    with self.assertRaises(type(error)) as raised:
                        send(0)
                    self.assertIs(raised.exception, error)
                    self.assertEqual(str(raised.exception), str(error))
