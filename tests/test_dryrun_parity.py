"""Parity at the offline scenario, fixture-source and network-guard seams."""
from collections.abc import Callable
from contextlib import redirect_stdout
from io import StringIO
import socket
from typing import TYPE_CHECKING
import unittest
from unittest.mock import patch
from urllib.request import OpenerDirector, urlopen

from monitor import dryrun
from monitor.fixtures import FixtureSource
from monitor.offline import no_network

if TYPE_CHECKING:
    from monitor.fixtures import FixtureData
    from monitor.narrowing import JSON
    from monitor.responses import Scalar


class DryRunParityTests(unittest.TestCase):
    def test_scenario_reads_keep_native_result_failures(self) -> None:
        cases: list[tuple[object, type[Exception], str]] = [
            (None, TypeError, "'NoneType' object is not subscriptable"),
            ([], TypeError, 'list indices must be integers or slices, not str'),
            ({'state': 'locked'}, KeyError, "'checks'"),
            ({'checks': None}, TypeError, "'NoneType' object is not iterable"),
            ({'checks': [(0, 'order_outage', {})]}, KeyError, "'state'"),
            ({'checks': []}, StopIteration, ''),
        ]
        for result, exception, message in cases:
            with self.subTest(result=result), patch.object(dryrun, 'run', return_value=result):
                with self.assertRaises(exception) as raised:
                    _ = dryrun.case_zero()
                self.assertEqual(type(raised.exception), exception)
                self.assertEqual(str(raised.exception), message)

    def test_source_scenario_keeps_measurement_field_failure_order(self) -> None:
        cases: list[tuple[object, type[Exception], str]] = [
            ({'checks': [(0, 'measurement', {})]}, KeyError, "'severity'"),
            ({'checks': [(0, 'measurement', {'severity': None})]}, KeyError, "'state'"),
            ({'checks': [(0, 'measurement', None)]}, TypeError,
             "'NoneType' object is not subscriptable"),
            ({'checks': []}, StopIteration, ''),
        ]
        for result, exception, message in cases:
            with self.subTest(result=result), patch.object(dryrun, 'run', return_value=result):
                with self.assertRaises(exception) as raised:
                    _ = dryrun.case_sources()
                self.assertEqual(type(raised.exception), exception)
                self.assertEqual(str(raised.exception), message)

    def test_main_empty_and_unknown_scenarios_keep_output(self) -> None:
        for names, failed, expected in [
            ([], False, '0/0 scenarios passed\n'),
            (['unknown'], True, "FAIL unknown: KeyError: 'unknown'\n0/1 scenarios passed\n"),
        ]:
            output = StringIO()
            with redirect_stdout(output):
                actual = dryrun.main(names)
            self.assertIs(actual, failed)
            self.assertEqual(output.getvalue(), expected)

    def test_watchdog_keeps_uninitialized_timestamp_failure(self) -> None:
        with patch('monitor.watchdog.SimulatedWatchdog.ping'):
            with self.assertRaises(TypeError) as raised:
                _ = dryrun.case_stoppage()
        self.assertEqual(str(raised.exception), "unsupported operand type(s) for +: 'NoneType' and 'int'")

    def test_fixture_snapshot_preserves_records_and_poll_semantics(self) -> None:
        tick = dryrun.instant('2026-09-15T12:05:00')
        health: dict[str, int] = {'orders_3h': 0}
        hourly: dict[str, int] = {'cohort': 0}
        ingestion: dict[str, int | float] = {'purchase_median_lag_seconds': 1.5}
        diagnostics: "dict[Scalar, JSON]" = {'scalar': False, 'unknown': {'extra': 1}}
        data: "FixtureData" = {'health': {tick: health}, 'hourly': {tick: hourly},
                              'ingestion': {tick: ingestion}, 'diagnostics': {tick: diagnostics}}
        source = FixtureSource(data)
        source.begin(tick + 20)
        source.failed = 'posthog'
        source.stale = True
        snap = source.snapshot(tick, True)
        self.assertIs(snap.health, health)
        self.assertIs(snap.hourly, hourly)
        self.assertIs(snap.ingestion, ingestion)
        self.assertIs(snap.diagnostics, diagnostics)
        self.assertEqual(snap.failed_reads, ['posthog:health'])
        self.assertTrue(snap.capture_available)
        if snap.source is None:
            self.fail('fixture source health missing')
        self.assertEqual(snap.source.order_poll_at, tick + 20 - 601)
        self.assertEqual(source.calls, [(tick, True)])
        missing = source.snapshot(tick - 300)
        self.assertIsNone(missing.health)
        self.assertEqual(missing.failed_reads, [])
        self.assertEqual(source.calls, [(tick, True), (tick - 300, False)])

    def test_fixture_malformed_data_keeps_failure_order(self) -> None:
        cases: list[tuple[object, type[Exception], str]] = [
            ([], TypeError, 'list indices must be integers or slices, not str'),
            ({}, KeyError, "'health'"),
            ({'health': None}, AttributeError, "'NoneType' object has no attribute 'get'"),
            ({'health': {}}, KeyError, "'hourly'"),
            ({'health': {}, 'hourly': {}, 'ingestion': {}, 'diagnostics': None},
             AttributeError, "'NoneType' object has no attribute 'get'"),
        ]
        for data, exception, message in cases:
            source = FixtureSource()
            with self.subTest(data=data), patch.object(source, 'data', data):
                with self.assertRaises(exception) as raised:
                    _ = source.snapshot(0)
                self.assertEqual(type(raised.exception), exception)
                self.assertEqual(str(raised.exception), message)
                self.assertEqual(source.calls, [(0, False)])

    def test_network_guard_denies_all_endpoints_and_restores_after_error(self) -> None:
        original = socket.socket
        def open_url() -> None:
            with urlopen('https://example.invalid'):
                pass

        def open_director() -> None:
            with OpenerDirector().open('https://example.invalid'):
                pass

        attempts: list[Callable[[], object]] = [
            lambda: socket.socket(),
            lambda: socket.create_connection(('example.invalid', 80)),
            open_url,
            open_director,
        ]
        with self.assertRaisesRegex(RuntimeError, '^body failure$'):
            with no_network():
                for attempt in attempts:
                    with self.assertRaises(AssertionError) as raised:
                        _ = attempt()
                    self.assertEqual(str(raised.exception), 'network is forbidden in tests and dry-runs')
                with no_network():
                    with self.assertRaises(AssertionError):
                        _ = socket.socket()
                with self.assertRaises(AssertionError):
                    _ = socket.socket()
                raise RuntimeError('body failure')
        self.assertIs(socket.socket, original)
