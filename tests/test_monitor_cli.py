"""CLI dispatch and parsed option parity, without running either command backend."""
import argparse
from collections.abc import Callable, Sequence
from datetime import date
import io
import runpy
import sys
import unittest
from unittest.mock import patch

from monitor.dryrun import NAMES
from monitor.offline import no_network


namespace_fields: Callable[[object], dict[str, object]] = vars


class MonitorCliTests(unittest.TestCase):
    def invoke(self, argv: list[str], code: int = 0) -> tuple[object, str]:
        selected: object = None
        errors = io.StringIO()

        def dry_run(names: Sequence[str]) -> int:
            nonlocal selected
            selected = list(names)
            return code

        def backfill_run(options: argparse.Namespace) -> int:
            nonlocal selected
            selected = namespace_fields(options)
            return code

        with no_network(), patch.object(sys, 'argv', ['monitor', *argv]), \
                patch('sys.stderr', errors), patch('monitor.dryrun.main', dry_run), \
                patch('monitor.backfill.main', backfill_run):
            with self.assertRaises(SystemExit) as exited:
                _ = runpy.run_module('monitor.__main__', run_name='__main__')
        self.assertEqual(exited.exception.code, code)
        return selected, errors.getvalue()

    def test_dry_run_dispatch_and_exit_status(self) -> None:
        for argv, expected in ((['dry-run', '--all'], list(NAMES)),
                               (['dry-run', '--scenario', NAMES[0]], [NAMES[0]])):
            for code in (0, 1):
                with self.subTest(argv=argv, code=code):
                    selected, errors = self.invoke(argv, code)
                    self.assertEqual(selected, expected)
                    self.assertEqual(errors, '')

    def test_backfill_dispatch_preserves_defaults_and_explicit_options(self) -> None:
        prefix = '0123456789ab'
        defaults: dict[str, object] = {
            'command': 'backfill-history', 'expect_revision': prefix,
            'dry_run': False, 'limit': None, 'horizon_days': 7,
            'start_date': date(2026, 9, 16), 'pause': 5, 'retries': 1,
            'max_queries_per_hour': 300, 'backoff': 120,
            'max_consecutive_failures': 3,
        }
        explicit: dict[str, object] = {
            'command': 'backfill-history', 'expect_revision': prefix,
            'dry_run': True, 'limit': 0, 'horizon_days': 2,
            'start_date': date(2026, 9, 20), 'pause': 0.5, 'retries': 0,
            'max_queries_per_hour': 4, 'backoff': 1.5,
            'max_consecutive_failures': 1,
        }
        flags = ['--dry-run', '--limit', '0', '--horizon-days', '2', '--start-date',
                 '2026-09-20', '--pause', '0.5', '--retries', '0',
                 '--max-queries-per-hour', '4', '--backoff', '1.5',
                 '--max-consecutive-failures', '1']
        for extra, expected in (([], defaults), (flags, explicit)):
            for code in (0, 1):
                with self.subTest(extra=extra, code=code):
                    selected, errors = self.invoke(
                        ['backfill-history', '--expect-revision', prefix, *extra], code)
                    self.assertEqual(selected, expected)
                    self.assertEqual(errors, '')

    def test_rejected_arguments_never_dispatch(self) -> None:
        for argv, detail in (([], 'the following arguments are required: command'),
                             (['dry-run'], 'one of the arguments --all --scenario is required'),
                             (['backfill-history'], 'the following arguments are required: --expect-revision')):
            with self.subTest(argv=argv):
                selected, errors = self.invoke(argv, 2)
                self.assertIsNone(selected)
                self.assertIn(detail, errors)
