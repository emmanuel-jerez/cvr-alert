"""Runner contracts captured before the record-construction follow-up."""
from collections.abc import Callable
from hashlib import sha256
import unittest
from unittest.mock import patch

from monitor.core.detectors import Measurement, SourceHealth
from monitor.core.state import dumps, encode
from monitor.dryrun import instant, service
from monitor.fixtures import FixtureSource, healthy, ingestion
from monitor.offline import no_network
from monitor.runner import initial, measurement_check, run
from monitor.sources import Snapshot

TICK = instant('2026-10-01T12:05:00')


def digest(value: object) -> str:
    return sha256(dumps(encode(value)).encode()).hexdigest()


def trace_call[**P, R](calls: list[str], name: str,
                       call: Callable[P, R]) -> Callable[P, R]:
    def traced(*args: P.args, **kwargs: P.kwargs) -> R:
        calls.append(name)
        return call(*args, **kwargs)
    return traced


def measurement_matrix() -> list[object]:
    outputs: list[object] = []
    for active in (False, True):
        for health_present in (False, True):
            for ingestion_present in (False, True):
                for source_present in (False, True):
                    for capture in (False, True):
                        for failed in (False, True):
                            detector = Measurement()
                            detector.active = active
                            detector.source_only_hold = active
                            snapshot = Snapshot(
                                health=healthy() if health_present else None,
                                ingestion=dict(ingestion()) if ingestion_present else None,
                                source=SourceHealth(TICK, ingestion_probe_at=TICK) if source_present else None,
                                capture_available=capture,
                                failed_reads=['posthog:health'] if failed else [])
                            # Repeat, skip a tick, then supply healthy inputs: source debounce
                            # and isolated recovery must retain their original semantics.
                            for offset in (0, 0, 900):
                                value = measurement_check(detector, snapshot, TICK + offset, TICK, [200] * 7)
                                outputs.append((value, detector.to_state()))
                            value = measurement_check(detector, Snapshot(
                                health=healthy(), ingestion=dict(ingestion()),
                                source=SourceHealth(TICK + 1200, ingestion_probe_at=TICK + 1200)),
                                TICK + 1200, TICK + 1200, [200] * 7)
                            outputs.append((value, detector.to_state()))
    return outputs


def run_sequence() -> tuple[list[object], list[str]]:
    source = FixtureSource()
    calls: list[str] = []
    outputs: list[object] = []
    with no_network(), service(source, phi=2.5) as svc:
        with (patch.object(source, 'begin', trace_call(calls, 'begin', source.begin)),
              patch.object(source, 'snapshot', trace_call(calls, 'snapshot', source.snapshot)),
              patch.object(svc.store, 'acquire', trace_call(calls, 'acquire', svc.store.acquire)),
              patch.object(svc.store, 'load', trace_call(calls, 'load', svc.store.load)),
              patch.object(svc.store, 'commit', trace_call(calls, 'commit', svc.store.commit)),
              patch.object(svc.store, 'release', trace_call(calls, 'release', svc.store.release)),
              patch.object(svc.watchdog, 'ping', trace_call(calls, 'ping', svc.watchdog.ping)),
              patch.object(svc.notifier, 'send', trace_call(calls, 'send', svc.notifier.send))):
            for offset, changed in ((0, False), (0, False), (300, True), (7500, True)):
                if offset == 7500:
                    _ = svc.store.sql("UPDATE dry_notifications SET status='expired' WHERE action='initial'")
                source.change = {'eg_orders_60m': 0} if changed else {}
                outputs.append(run(TICK + offset, svc))
                outputs.append(svc.store.load(svc.namespace))
                outputs.append([row['payload'] for row in svc.store.rows()])
    return outputs, calls


class RunnerParityTests(unittest.TestCase):
    def test_initial_checkpoint_bytes(self) -> None:
        self.assertEqual(digest(initial('strict')), 'd2f3c6fbc19f44343e7f46d6da275b6697d789616f9b6d5b9ce2ae1a133a9059')

    def test_partial_measurement_matrix_bytes_and_state(self) -> None:
        self.assertEqual(digest(measurement_matrix()), '5403e690221b20a254a743d2c3a5824e572165dca396517449d43fe5b2d510de')

    def test_run_records_intents_checkpoints_and_dependency_order(self) -> None:
        outputs, calls = run_sequence()
        self.assertEqual(digest(outputs), '17c0b7573610df794b2b1b472dc74968cce1ea8106af34bf5e661439032ac6d1')
        self.assertEqual(digest(calls), '1cf922f5b5a122d3e3aea9e2d273d43c6420053aac75f3406cc21934bc31113a')

    def test_malformed_measurement_native_exceptions(self) -> None:
        cases: tuple[tuple[str, object, type[Exception], str], ...] = (
            ('health', {}, KeyError, "'orders_3h'"),
            ('health', [], TypeError, 'list indices must be integers or slices, not str'),
            ('ingestion', {}, KeyError, "'pageview_deliveries'"),
            ('ingestion', {'pageview_deliveries': None}, TypeError,
             "'>=' not supported between instances of 'NoneType' and 'int'"),
        )
        for field, malformed, error_class, message in cases:
            with self.subTest(field=field, malformed=malformed):
                snap = Snapshot(health=healthy(), ingestion=dict(ingestion()),
                                source=SourceHealth(TICK, ingestion_probe_at=TICK))
                with patch.object(snap, field, malformed), self.assertRaises(error_class) as error:
                    _ = measurement_check(Measurement(), snap, TICK, TICK, [200] * 7)
                self.assertIs(type(error.exception), error_class)
                self.assertEqual(str(error.exception), message)

    def test_malformed_checkpoints_fail_at_the_same_read(self) -> None:
        cases: tuple[tuple[object, type[Exception], str], ...] = (
            ({'version': 2}, ValueError, 'unsupported runner state'),
            ({'version': 1}, KeyError, "'measurement'"),
            ({'version': 1, 'measurement': None}, AttributeError, "'NoneType' object has no attribute 'get'"),
            ([1], AttributeError, "'list' object has no attribute 'get'"),
        )
        for checkpoint, error_class, message in cases:
            with self.subTest(checkpoint=checkpoint), no_network(), service() as svc:
                with patch.object(svc.store, 'load', return_value=(0, None, checkpoint)):
                    with self.assertRaises(error_class) as error:
                        _ = run(TICK, svc)
                self.assertIs(type(error.exception), error_class)
                self.assertEqual(str(error.exception), message)
                self.assertEqual(svc.store.load(svc.namespace), (0, None, None))

    def test_null_detector_result_keeps_native_recovery_errors(self) -> None:
        for held, error_class, message in (
                (False, TypeError, "'NoneType' object does not support item assignment"),
                (True, AttributeError, "'NoneType' object has no attribute 'get'")):
            with self.subTest(held=held):
                detector = Measurement()
                detector.active = held
                detector.source_only_hold = held
                snap = Snapshot(health=healthy(), ingestion=dict(ingestion()),
                                source=SourceHealth(TICK, ingestion_probe_at=TICK))
                with patch.object(detector, 'evaluate', return_value=None):
                    with self.assertRaises(error_class) as error:
                        _ = measurement_check(detector, snap, TICK, TICK, [200] * 7)
                self.assertIs(type(error.exception), error_class)
                self.assertEqual(str(error.exception), message)


if __name__ == '__main__':
    _ = unittest.main()
