"""Optional-key failures captured before adding in-process dictionary guards."""
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import TYPE_CHECKING
import unittest
from unittest.mock import patch

from monitor.core.detectors import Calibration, Measurement, SourceHealth
from monitor.core.incidents import Incidents
from monitor.core.timegrid import PT
from monitor.dryrun import case_delivery, case_sources, instant, run_checks, service
from monitor.fixtures import FixtureSource, healthy, ingestion
from monitor.runner import measurement_check, run
from monitor.sources import Snapshot
from monitor.watchdog import SimulatedWatchdog

if TYPE_CHECKING:
    from monitor.core.detectors import CvrResult, MeasurementResult
    from monitor.runner import RunResult


class MonitorKeyGuardsParityTests(unittest.TestCase):
    def failure(self, call: Callable[[], object], kind: type[Exception], message: str) -> None:
        with self.assertRaises(kind) as caught:
            _ = call()
        self.assertIs(type(caught.exception), kind)
        self.assertEqual(str(caught.exception), message)

    def test_calibration_eligibility_missing_nullable_and_append_order(self) -> None:
        at = datetime(2026, 10, 6, tzinfo=PT)
        cal = Calibration()
        for eligible in (False, True):
            check: "CvrResult" = {'state': 'ok', 'calibration_eligible': eligible}
            if eligible:
                self.failure(lambda: cal.add(at, check), KeyError, "'raw_z'")
            else:
                cal.add(at, check)
            self.assertEqual(cal.records, [])
        check = {'state': 'ok', 'calibration_eligible': True}
        # A malformed restored records attribute fails before the sample key read.
        with patch.object(cal, 'records', None):
            self.failure(lambda: cal.add(at, check), AttributeError,
                         "'NoneType' object has no attribute 'append'")
        for raw in (None, 0., -3.):
            cal.add(at, {'state': 'ok', 'calibration_eligible': True, 'raw_z': raw})
        self.assertEqual(cal.records, [(at, None), (at, 0.), (at, -3.)])

    def test_incident_direction_failure_precedes_any_mutation(self) -> None:
        incidents = Incidents('parity')
        missing: "CvrResult" = {'state': 'alert'}
        self.failure(lambda: incidents.evaluate('cvr', 0, missing), KeyError, "'direction'")
        self.assertEqual((incidents.items, incidents.events, incidents.last_traffic), ([], [], None))
        _ = incidents.evaluate('cvr', 0, {'state': 'ok'})
        self.assertEqual(incidents.items, [])
        item = incidents.evaluate('cvr', 0, {'state': 'alert', 'direction': 'low'})
        if item is None:
            self.fail('expected CVR incident')
        self.assertEqual((item['direction'], item['last_breach'], len(incidents.events)), ('low', 0, 1))
        # Existing incidents must not be updated by the missing-direction failure.
        before = incidents.to_state()
        self.failure(lambda: incidents.evaluate('cvr', 300, missing), KeyError, "'direction'")
        self.assertEqual(incidents.to_state(), before)

    def test_measurement_missing_reasons_preserves_partial_state(self) -> None:
        snap = Snapshot(health=healthy(), ingestion=ingestion(), source=SourceHealth(300, ingestion_probe_at=300),
                        failed_reads=['posthog:health'])
        detector = Measurement()
        detector.source_failure_checks = 1
        value: "MeasurementResult" = {'state': 'alert'}
        with patch.object(detector, 'evaluate', return_value=value):
            self.failure(lambda: measurement_check(detector, snap, 300, 300, []), KeyError, "'reasons'")
        self.assertEqual((detector.source_failure_tick, detector.source_failure_checks,
                          detector.source_only_hold, detector.active, detector.last_tick),
                         (300, 2, False, False, None))
        self.assertEqual(value, {'state': 'alert'})

    def test_measurement_severity_missing_on_first_independent_breach(self) -> None:
        detector = Measurement()
        value: "MeasurementResult" = {'state': 'alert', 'reasons': ['capture_below_floor']}
        snap = Snapshot(health=healthy(), ingestion=ingestion(), source=SourceHealth(0),
                        failed_reads=['posthog:health'])
        with patch.object(detector, 'evaluate', return_value=value):
            self.failure(lambda: measurement_check(detector, snap, 0, 0, []), KeyError, "'severity'")
        self.assertEqual((detector.active, detector.source_failure_checks, detector.last_tick), (True, 1, None))
        self.assertEqual(value, {'state': 'alert', 'reasons': ['capture_below_floor']})

    def test_measurement_guarded_paths_keep_result_identity_and_key_order(self) -> None:
        detector = Measurement()
        value: "MeasurementResult" = {'state': 'alert', 'reasons': ['capture_below_floor'], 'severity': 'P2'}
        snap = Snapshot(health=healthy(), ingestion=ingestion(), source=SourceHealth(0),
                        failed_reads=['posthog:health'])
        with patch.object(detector, 'evaluate', return_value=value):
            actual = measurement_check(detector, snap, 0, 0, [])
        self.assertIs(actual, value)
        self.assertEqual(actual, {'state': 'alert', 'reasons': ['capture_below_floor'], 'severity': 'P2',
                                 'holds_cvr': True, 'healthy_ticks': 0, 'notification_pending': True,
                                 'source_failure_checks': 1, 'read_failures': [], 'failed_reads': ['posthog:health']})
        self.assertEqual(list(actual), ['state', 'reasons', 'severity', 'holds_cvr', 'healthy_ticks',
                                       'notification_pending', 'source_failure_checks', 'read_failures', 'failed_reads'])
        self.assertEqual((detector.active, detector.severity, detector.last_tick), (True, 'P2', 0))

    def test_runner_missing_hold_fails_after_history_reads_before_commit(self) -> None:
        source = FixtureSource()
        tick = instant('2026-09-24T12:05:00')
        value: "MeasurementResult" = {'state': 'ok'}
        with service(source) as services, patch('monitor.runner.measurement_check', return_value=value):
            self.failure(lambda: run(tick, services), KeyError, "'holds_cvr'")
            self.assertEqual(services.store.load(services.namespace), (0, None, None))
            self.assertEqual(services.store.rows(), [])
            self.assertEqual(source.calls[0], (tick, True))
            self.assertEqual([hourly for _, hourly in source.calls], [True] + [False] * 7 + [True] * 14)
            self.assertTrue(services.store.acquire('after-failure'))
            services.store.release('after-failure')

    def test_dryrun_run_checks_retains_variant_failures_and_identity(self) -> None:
        variants: "list[RunResult]" = [{'state': 'locked'}, {'state': 'duplicate', 'tick': 1}]
        for value in variants:
            self.failure(lambda: run_checks(value), KeyError, "'checks'")
        committed: "RunResult" = {'state': 'committed', 'tick': 1, 'checks': [], 'notifications': 0}
        self.assertIs(run_checks(committed), committed['checks'])

    def test_runner_reconstructed_hold_read_preserves_short_circuit(self) -> None:
        first = instant('2026-09-24T12:05:00')
        tick = first + 7200
        for held in (False, True):
            calls: list[int] = []
            current: "MeasurementResult" = {'state': 'held' if held else 'ok', 'holds_cvr': held}
            old: "MeasurementResult" = {'state': 'ok'}
            def check(detector: Measurement, snap: Snapshot, at: int, now: int,
                      history: Sequence[int | float | None]) -> "MeasurementResult":
                _ = detector, snap, now, history
                calls.append(at)
                return current if at == tick else old
            with service(FixtureSource()) as services:
                _ = run(first, services)
                before = services.store.load(services.namespace)
                with patch('monitor.runner.measurement_check', new=check):
                    if held:
                        self.assertEqual(run(tick, services)['state'], 'committed')
                    else:
                        self.failure(lambda: run(tick, services), KeyError, "'holds_cvr'")
                        self.assertEqual(services.store.load(services.namespace), before)
                self.assertEqual(calls, [tick, first + 3600])
                self.assertEqual(old, {'state': 'ok'})
                self.assertTrue(services.store.acquire('after-reconstruction'))
                services.store.release('after-reconstruction')

    def test_dryrun_source_checks_keep_first_missing_key(self) -> None:
        for key in ('severity', 'notification_pending'):
            value: "MeasurementResult" = {'state': 'held'}
            if key == 'notification_pending':
                value['severity'] = None
            result: "RunResult" = {'state': 'committed', 'tick': 1,
                                   'checks': [(1, 'measurement', value)], 'notifications': 0}
            with patch('monitor.dryrun.run', return_value=result):
                self.failure(case_sources, KeyError, repr(key))

    def test_dryrun_watchdog_index_fails_before_missing_delivery_path(self) -> None:
        for empty in (True, False):
            def fail(watchdog: SimulatedWatchdog, now: int) -> None:
                if not empty:
                    watchdog.alerts.append({'state': 'alert', 'time': now})
            with patch.object(SimulatedWatchdog, 'fail', new=fail):
                self.failure(case_delivery, IndexError if empty else KeyError,
                             'list index out of range' if empty else "'delivery_path'")
