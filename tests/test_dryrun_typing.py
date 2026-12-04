"""Native malformed-history failures captured before the dry-run typing change."""
from typing import TYPE_CHECKING
import unittest
from unittest.mock import patch

from monitor import dryrun
from monitor.runner import configured

if TYPE_CHECKING:
    from monitor.fixtures import FixtureSource
    from monitor.ports import AggregateSource, BeginningSource, Notifier, Watchdog
    from monitor.slack import DryRunNotifier, FailingNotifier
    from monitor.watchdog import SimulatedWatchdog
    from monitor.dryrun import History
    from monitor.narrowing import JSON
    from monitor.runner import Services

    # Construction remains structurally compatible with each capability port.
    aggregate: "AggregateSource" = FixtureSource()
    beginning: "BeginningSource" = FixtureSource()
    notifier: "Notifier" = DryRunNotifier()
    failing_notifier: "Notifier" = FailingNotifier()
    watchdog: "Watchdog" = SimulatedWatchdog()


class DryRunReadParityTests(unittest.TestCase):
    def test_kill_switch_still_rejects_an_enabled_invalid_mode(self) -> None:
        with dryrun.service() as services:
            services.namespace = 'shadow:strict'
            calls = 0
            def ignores_disabled_mode() -> "Services":
                nonlocal calls
                calls += 1
                return configured() if calls == 1 else services
            with patch('monitor.runner.configured', side_effect=ignores_disabled_mode):
                with self.assertRaises(AssertionError) as raised:
                    _ = dryrun.case_kill()
                self.assertEqual(str(raised.exception), 'MONITOR_MODE=None was not disabled')

    def test_history_keeps_an_existing_empty_cache(self) -> None:
        cache: "dict[str, History]" = {}
        with patch.object(dryrun, 'HISTORY', cache):
            self.assertIs(dryrun.historical(), cache)

    def test_history_keeps_native_subscript_and_numeric_failures(self) -> None:
        cases: list[tuple[JSON, type[Exception], str]] = [
            (None, TypeError, "'NoneType' object is not subscriptable"),
            (False, TypeError, "'bool' object is not subscriptable"),
            (0, TypeError, "'int' object is not subscriptable"),
            ([], TypeError, 'list indices must be integers or slices, not str'),
            ({}, KeyError, "'state'"),
            ({'state': 'alert', 'converted': 53, 'cohort': 3482, 'z': 'bad'},
             TypeError, "unsupported operand type(s) for -: 'str' and 'float'"),
        ]
        tick = dryrun.instant('2026-09-22T13:05:00')
        for value, error_class, message in cases:
            history: "dict[str, History]" = {
                mode: {'checks': [(tick, 'cvr', value)], 'messages': [], 'rows': []}
                for mode in ('strict', 'any_purchase', 'six-day-strict-counterfactual')
            }
            with self.subTest(value=value), patch.object(dryrun, 'historical', return_value=history):
                with self.assertRaises(error_class) as raised:
                    _ = dryrun.case_history('sep22-meta-surge')
                self.assertEqual(type(raised.exception), error_class)
                self.assertEqual(str(raised.exception), message)
