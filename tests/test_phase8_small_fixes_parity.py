"""Behavior captured before the Phase 8 small fixes; no external services."""
import hashlib
import io
import itertools
import json
import runpy
import sys
import unittest
from collections import UserDict
from collections.abc import Callable, Sequence
from contextlib import redirect_stderr, redirect_stdout
from typing import TYPE_CHECKING, override
from types import MappingProxyType
from unittest.mock import patch

from monitor import dryrun, runner
from monitor.core.detectors import Measurement
from monitor.runner import json_entry_late, run
from replay.match_rate_bound import build_report, markdown
from replay.reporting import alert_runs
from test_outbox_typing_parity import notification

if TYPE_CHECKING:
    from monitor.core.detectors import LatencyEvidence
    from replay.records import Alert


def cli_arguments() -> list[list[str]]:
    # All scenarios, missing/invalid values, both selectors in either order,
    # repetitions, equals syntax, abbreviations, unknown flags and help exits.
    blocks = [('--all',), ('--scenario',), ('--scenario', 'unknown'),
              ('--scenario=',), ('--all=yes',), ('--unknown',), ('--',),
              ('--a',), ('--s', dryrun.NAMES[0]), ('--help',), ('-h',)]
    blocks += [('--scenario', name) for name in dryrun.NAMES]
    blocks += [(f'--scenario={name}',) for name in dryrun.NAMES]
    cases = [[], ['unknown'], ['--help'], ['-h']]
    for size in range(3):
        cases.extend(['dry-run', *(token for block in parts for token in block)]
                     for parts in itertools.product(blocks, repeat=size))
    # Three occurrences cover last-scenario-wins and repeated-all semantics.
    for name in dryrun.NAMES:
        cases.extend([['dry-run', '--scenario', name, '--scenario', dryrun.NAMES[0], '--scenario', name],
                      ['dry-run', '--all', '--all', '--all'],
                      ['dry-run', '--scenario', name, '--all', '--scenario', name]])
    return cases


def cli_result(argv: list[str], backend_code: int) -> tuple[int, str, str]:
    output = io.StringIO()
    errors = io.StringIO()

    def selected(names: Sequence[str]) -> int:
        print(json.dumps(list(names)))
        return backend_code

    with patch.object(sys, 'argv', ['monitor', *argv]), \
            patch.object(dryrun, 'main', selected), redirect_stdout(output), redirect_stderr(errors):
        try:
            _ = runpy.run_module('monitor.__main__', run_name='__main__')
        except SystemExit as error:
            if not isinstance(error.code, int):
                raise AssertionError('CLI must exit with an integer') from error
            code = error.code
        else:
            raise AssertionError('CLI must exit')
    return code, output.getvalue(), errors.getvalue()


class PayloadProbe:
    def __init__(self, trace: list[str], late: object, time: object) -> None:
        self.trace: list[str] = trace
        self.late: object = late
        self.time: object = time

    def get(self, key: str, default: object) -> object:
        self.trace.append(f'get:{key}:{default}')
        return self.late

    def __getitem__(self, key: str) -> object:
        self.trace.append(f'item:{key}')
        return self.time


class DefaultChecks(dict[str, object]):
    def __missing__(self, key: str) -> object:
        if key == 'checks':
            return [1]
        raise KeyError(key)


class SubscriptionOnly(UserDict[str, object]):
    def __bool__(self) -> bool:
        raise RuntimeError('truthiness must not run')

    @override
    def __contains__(self, key: object) -> bool:
        raise RuntimeError('membership must not run')


class SmallFixesParityTests(unittest.TestCase):
    def failure(self, operation: Callable[[], object], error: type[Exception], message: str) -> None:
        with self.assertRaises(error) as caught:
            _ = operation()
        self.assertIs(type(caught.exception), error)
        self.assertEqual(str(caught.exception), message)

    def test_cli_every_argument_equivalence_class_exit_and_output(self) -> None:
        captured = [(argv, code, cli_result(argv, code))
                    for argv in cli_arguments() for code in (0, 1)]
        digest = hashlib.sha256(json.dumps(captured).encode()).hexdigest()
        self.assertEqual(digest, '8ec414dfb7cd39840981dd2f4934fd91d5af93b0e3648245f91677a5231813e7')

    def test_real_run_variants_and_checks_identity(self) -> None:
        with dryrun.service() as services:
            committed = run(0, services)
            if committed['state'] != 'committed':
                self.fail('first run must commit')
            self.assertIs(dryrun.run_checks(committed), committed['checks'])
            duplicate = run(0, services)
            self.assertEqual(duplicate, {'state': 'duplicate', 'tick': 0})
            self.assertNotIn('checks', duplicate)
            self.failure(lambda: dryrun.run_checks(duplicate), KeyError, "'checks'")
            self.assertTrue(services.store.acquire('competitor'))
            locked = run(300, services)
            self.assertEqual(locked, {'state': 'locked'})
            self.assertNotIn('checks', locked)
            self.failure(lambda: dryrun.run_checks(locked), KeyError, "'checks'")
            services.store.release('competitor')

    def test_malformed_run_results_keep_checks_failure_order(self) -> None:
        cases: list[tuple[object, type[Exception], str]] = [
            (None, TypeError, "'NoneType' object is not subscriptable"),
            ([], TypeError, 'list indices must be integers or slices, not str'),
            ({}, KeyError, "'checks'"),
            ({'state': 'committed'}, KeyError, "'checks'"),
            ({'checks': None}, TypeError, "'NoneType' object is not iterable"),
            ({'checks': []}, StopIteration, ''),
            ({'checks': [(0, 'order_outage', {})]}, KeyError, "'state'"),
        ]
        for result, error, message in cases:
            with self.subTest(result=result), patch.object(dryrun, 'run', return_value=result):
                self.failure(dryrun.case_zero, error, message)

    def test_checks_native_read_acceptance_and_failure_messages(self) -> None:
        checks = [1]
        successes: list[object] = [
            {'state': state, 'checks': checks}
            for state in ('locked', 'duplicate', 'committed', 'unknown', None)
        ]
        successes += [UserDict({'checks': checks}), MappingProxyType({'checks': checks}),
                      SubscriptionOnly({'checks': checks})]
        for result in successes:
            with self.subTest(result=result), patch.object(runner, 'run', return_value=result):
                self.assertIs(dryrun.run_checks(runner.run(0)), checks)
        for result in (DefaultChecks(), DefaultChecks({'other': True})):
            with self.subTest(result=result), patch.object(runner, 'run', return_value=result):
                self.assertEqual(dryrun.run_checks(runner.run(0)), [1])
        failures: list[tuple[object, type[Exception], str]] = [
            (None, TypeError, "'NoneType' object is not subscriptable"),
            (0, TypeError, "'int' object is not subscriptable"),
            (5, TypeError, "'int' object is not subscriptable"),
            (False, TypeError, "'bool' object is not subscriptable"),
            (True, TypeError, "'bool' object is not subscriptable"),
            (1.5, TypeError, "'float' object is not subscriptable"),
            ([], TypeError, 'list indices must be integers or slices, not str'),
            ([1], TypeError, 'list indices must be integers or slices, not str'),
            ((), TypeError, 'tuple indices must be integers or slices, not str'),
            ((1,), TypeError, 'tuple indices must be integers or slices, not str'),
            ('', TypeError, "string indices must be integers, not 'str'"),
            ('checks', TypeError, "string indices must be integers, not 'str'"),
            ({}, KeyError, "'checks'"),
            ({'state': 'locked'}, KeyError, "'checks'"),
            (UserDict(), KeyError, "'checks'"),
            (MappingProxyType({}), KeyError, "'checks'"),
        ]
        for result, error, message in failures:
            with self.subTest(result=result), patch.object(runner, 'run', return_value=result):
                self.failure(lambda: dryrun.run_checks(runner.run(0)), error, message)

    def test_late_payload_native_failures_and_short_circuits(self) -> None:
        for payload, error, message in (
            ('null', AttributeError, "'NoneType' object has no attribute 'get'"),
            ('[]', AttributeError, "'list' object has no attribute 'get'"),
            ('"x"', AttributeError, "'str' object has no attribute 'get'"),
            ('{}', KeyError, "'time'"),
            ('{"time":null}', TypeError, "unsupported operand type(s) for -: 'int' and 'NoneType'"),
            ('{"time":"x"}', TypeError, "unsupported operand type(s) for -: 'int' and 'str'"),
            ('{"time":[]}', TypeError, "unsupported operand type(s) for -: 'int' and 'list'"),
            ('{', json.JSONDecodeError, 'Expecting property name enclosed in double quotes: line 1 column 2 (char 1)'),
        ):
            row = notification()
            row['payload'] = payload
            with self.subTest(payload=payload):
                self.failure(lambda: json_entry_late(row, 8000), error, message)
        for status in ('pending', 'sent', 'expired'):
            for late in (False, None, 0, [], True, 'yes', [1]):
                for time in (0, 800, 801):
                    row = notification(status=status, payload={'late': late, 'time': time})
                    self.assertEqual(json_entry_late(row, 8000), late or (status == 'pending' and 8000-time > 7200))
            row = notification(status=status, payload={})
            if status != 'pending':
                self.assertIs(json_entry_late(row, 8000), False)

    def test_late_payload_decoder_lookup_and_operation_order(self) -> None:
        trace: list[str] = []
        probe = PayloadProbe(trace, False, None)

        def decode(raw: str) -> object:
            trace.append('decode:' + raw)
            return probe

        row = notification(payload={})
        with patch.object(json, 'loads', decode):
            self.failure(lambda: json_entry_late(row, 8000), TypeError,
                         "unsupported operand type(s) for -: 'int' and 'NoneType'")
            self.assertEqual(trace, ['decode:{}', 'get:late:False', 'item:time'])
            trace.clear()
            marker = ['unchecked truthy value']
            probe.late = marker
            self.assertIs(json_entry_late(row, 8000), marker)
            self.assertEqual(trace, ['decode:{}', 'get:late:False'])
            trace.clear()
            probe.late = False
            row['status'] = 'sent'
            self.assertIs(json_entry_late(row, 8000), False)
            self.assertEqual(trace, ['decode:{}', 'get:late:False'])

    def test_threshold_comprehension_failure_precedence_and_narrative(self) -> None:
        report = build_report()
        self.assertEqual(hashlib.sha256(markdown(report).encode()).hexdigest(),
                         '51f647c4e44ba245a6a0245d967059fa1fdcea76ae340f64221640c59fbca9d1')
        _ = report.pop('typical_pairs')
        _ = report.pop('binomial_window_probabilities')
        self.failure(lambda: markdown(report), KeyError, "'binomial_window_probabilities'")
        report['binomial_window_probabilities'] = []
        self.failure(lambda: markdown(report), KeyError, '13')
        with patch.dict(report, {'binomial_window_probabilities': None}):
            self.failure(lambda: markdown(report), TypeError, "'NoneType' object is not iterable")
        with patch.dict(report, {'binomial_window_probabilities': [{}]}):
            self.failure(lambda: markdown(report), KeyError, "'variant'")
        with patch.dict(report, {'binomial_window_probabilities': [{'variant': 'current'}]}):
            self.failure(lambda: markdown(report), KeyError, "'orders'")

    def test_latency_is_plain_dict_and_get_value_preserves_peaks(self) -> None:
        _, evidence = Measurement().ingestion_lag({'pageview_deliveries': 0, 'cart_deliveries': 0,
                                                   'purchase_deliveries': 5,
                                                   'purchase_median_lag_seconds': 12})
        for latency in evidence.values():
            self.assertIs(type(latency), dict)
        for value in (None, 0, -2, 1.5, True, float('inf')):
            latency: "LatencyEvidence" = {'state': 'available', 'deliveries': 5, 'median_lag_seconds': value}
            row: "Alert" = {'tick': 0, 'time': 't', 'detector': 'measurement', 'state': 'alert', 'incident_id': None,
                            'latency_evidence': {'purchase': latency}}
            peaks = alert_runs([row])[0]['peak_values']
            self.assertEqual(peaks.get('purchase_median_lag_seconds'),
                             None if value is None else {'min': value, 'max': value})
            with patch.dict(latency, {}, clear=True):
                self.assertNotIn('purchase_median_lag_seconds', alert_runs([row])[0]['peak_values'])
            with patch.dict(row, {'latency_evidence': {'purchase': None}}):
                self.failure(lambda: alert_runs([row]), AttributeError,
                             "'NoneType' object has no attribute 'get'")
