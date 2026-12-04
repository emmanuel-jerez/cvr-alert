"""Seams: scenario stdout, SQLite restart failures, fixture snapshot diagnostics.

Expected stdout was captured before changing concrete fake ownership. Existing
goldens cover persisted rows; this test also pins the CLI's ordering and spacing.
"""
from contextlib import redirect_stdout
import hashlib
from io import StringIO
import json
import sqlite3
from typing import TYPE_CHECKING
import unittest
from unittest.mock import patch

from monitor import dryrun
from monitor import runner
from monitor import slack
from monitor.fixtures import FixtureSource
from monitor.slack import DryRunNotifier
from monitor.watchdog import SimulatedWatchdog
from test_runner_parity import trace_call

if TYPE_CHECKING:
    from monitor.fixtures import FixtureData
    from monitor.narrowing import JSON
    from monitor.responses import Scalar
    from monitor.runner import Services


class DryRunServicesParityTests(unittest.TestCase):
    def test_kill_switch_constructs_fakes_during_configuration(self) -> None:
        calls: list[str] = []
        with patch.object(runner, 'configured', trace_call(calls, 'configured', runner.configured)), \
                patch.object(DryRunNotifier, '__init__',
                             trace_call(calls, 'notifier', DryRunNotifier.__init__)), \
                patch.object(SimulatedWatchdog, '__init__',
                             trace_call(calls, 'watchdog', SimulatedWatchdog.__init__)):
            self.assertEqual(dryrun.case_kill(), [])
        self.assertEqual(calls, ['configured', 'notifier', 'watchdog',
                                 'configured', 'configured', 'configured'])

    def test_kill_switch_keeps_notifier_constructor_argument_failures(self) -> None:
        configured = runner.configured
        cases: list[tuple[tuple[object, ...], dict[str, object], str]] = [
            (('unexpected',), {},
             r'^DryRunNotifier\.__init__\(\) takes 1 positional argument but 2 were given$'),
            ((), {'unexpected': True},
             r"^DryRunNotifier\.__init__\(\) got an unexpected keyword argument 'unexpected'$"),
        ]
        for args, kwargs, message in cases:
            def check_configuration() -> "Services":
                # Observe the constructor configured() sees, including the
                # scenario's side_effect, without replacing its argument checks.
                with patch('monitor.slack.DryRunNotifier', wraps=slack.DryRunNotifier) as constructor:
                    self.assertRaisesRegex(TypeError, message, constructor, *args, **kwargs)
                return configured()

            with self.subTest(args=args, kwargs=kwargs), patch.object(runner, 'configured', check_configuration):
                self.assertEqual(dryrun.case_kill(), [])

    def test_all_scenario_stdout_keeps_exact_bytes(self) -> None:
        output = StringIO()
        with redirect_stdout(output):
            failed = dryrun.main(dryrun.NAMES)
        self.assertFalse(failed)
        raw = output.getvalue().encode()
        self.assertEqual(len(raw), 14208)
        self.assertEqual(hashlib.sha256(raw).hexdigest(),
                         'e55c3a81350ca31ac8901229086981c577d546058fd9b0a02496fbb9099b5d89')

    def test_crash_restart_keeps_database_failure_class_and_message(self) -> None:
        connect = sqlite3.connect
        opened: list[str] = []

        def offline_connect(database: str, *, isolation_level: None, timeout: int) -> sqlite3.Connection:
            opened.append(database)
            if len(opened) == 2:
                raise sqlite3.OperationalError('offline restart read failed')
            return connect(database, isolation_level=isolation_level, timeout=timeout)

        with patch('monitor.store.sqlite3.connect', offline_connect):
            with self.assertRaises(sqlite3.OperationalError) as raised:
                _ = dryrun.case_crash()
        self.assertIs(type(raised.exception), sqlite3.OperationalError)
        self.assertEqual(str(raised.exception), 'offline restart read failed')
        self.assertEqual(len(opened), 2)
        self.assertEqual(opened[0], opened[1])

    def test_fixture_diagnostics_keep_json_types_order_and_identity(self) -> None:
        diagnostic: "dict[Scalar, JSON]" = {
            'page': [['/eg41', 2, 0.5]],
            None: False,
            7: {'unknown': [None, 1.0, 1]},
        }
        # Fixture declarations are corrected separately; patching data exercises
        # the already-accepted scalar keys without claiming the old declaration.
        data: "FixtureData" = {'health': {}, 'hourly': {}, 'ingestion': {}, 'diagnostics': {}}
        source = FixtureSource(data)
        with patch.dict(data['diagnostics'], {0: diagnostic}):
            snap = source.snapshot(0)
        self.assertIs(snap.diagnostics, diagnostic)
        self.assertEqual(json.dumps(snap.diagnostics),
                         '{"page": [["/eg41", 2, 0.5]], "null": false, "7": {"unknown": [null, 1.0, 1]}}')
        self.assertEqual(source.snapshot(300).diagnostics, {})

    def test_fixture_malformed_diagnostics_keep_native_failures(self) -> None:
        cases: list[tuple[dict[str, object], type[Exception], str]] = [
            ({'health': {}, 'hourly': {}, 'ingestion': {}}, KeyError, "'diagnostics'"),
            ({'health': {}, 'hourly': {}, 'ingestion': {}, 'diagnostics': []},
             AttributeError, "'list' object has no attribute 'get'"),
        ]
        for data, exception, message in cases:
            source = FixtureSource()
            with self.subTest(data=data), patch.object(source, 'data', data):
                with self.assertRaises(exception) as raised:
                    _ = source.snapshot(0)
            self.assertIs(type(raised.exception), exception)
            self.assertEqual(str(raised.exception), message)


if __name__ == '__main__':
    _ = unittest.main()
