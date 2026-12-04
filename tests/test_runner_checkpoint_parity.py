"""Checkpoint bytes and delayed malformed-input failures captured before the design change."""
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING
import unittest
from unittest.mock import patch

from golden_support import json_object
from monitor.core.detectors import Calibration, Measurement
from monitor.core.incidents import Incidents
from monitor.core.state import dumps
from monitor.decode import loads
from monitor.dryrun import service
from monitor.fixtures import FixtureSource
from monitor.offline import no_network
from monitor.runner import initial, run
from test_runner_parity import TICK, digest, run_sequence, trace_call

if TYPE_CHECKING:
    from monitor.narrowing import JSON
    from monitor.store import CommitState


class RunnerCheckpointParityTests(unittest.TestCase):
    def test_initial_and_restored_state_bytes(self) -> None:
        state = initial('strict')
        self.assertEqual(digest(state), 'd2f3c6fbc19f44343e7f46d6da275b6697d789616f9b6d5b9ce2ae1a133a9059')
        raw = json_object(loads(dumps(state)))
        for cls, name in ((Measurement, 'measurement'), (Calibration, 'calibration'),
                          (Incidents, 'incidents')):
            restored = cls.from_state(raw[name])
            self.assertEqual(dumps(restored.to_state()), dumps(raw[name]))

    def test_committed_checkpoints_notifications_and_call_order(self) -> None:
        outputs, calls = run_sequence()
        self.assertEqual(digest(outputs), '17c0b7573610df794b2b1b472dc74968cce1ea8106af34bf5e661439032ac6d1')
        self.assertEqual(digest(calls), '1cf922f5b5a122d3e3aea9e2d273d43c6420053aac75f3406cc21934bc31113a')

    def test_unknown_fields_and_unchecked_metadata_survive_commit(self) -> None:
        with no_network(), service() as svc:
            raw = json_object(loads(dumps(initial('strict'))))
            raw['unknown'] = {'numbers': [1, 1.0, True], 'nested': None}
            raw['seq'] = None
            raw['last_midnight'] = []
            calibration = json_object(raw['calibration'])
            data = json_object(calibration['data'])
            data['unknown'] = {'keep': [2, 2.0]}
            with patch.object(svc.store, 'load', return_value=(0, None, raw)):
                result = run(TICK + 300, svc)
            self.assertEqual(result['state'], 'committed')
            stored = json_object(svc.store.load(svc.namespace)[2])
            self.assertEqual(stored['unknown'], raw['unknown'])
            self.assertIsNone(stored['seq'])
            self.assertEqual(stored['last_midnight'], '2026-10-01')
            self.assertEqual(json_object(json_object(stored['calibration'])['data'])['unknown'],
                             data['unknown'])
            self.assertEqual(dumps(stored['unknown']),
                             '{"numbers":[1,1.0,true],"nested":null}')

    def test_loaded_wrapper_version_values(self) -> None:
        for version in (1, 1.0, True):
            with self.subTest(version=version), no_network(), service() as svc:
                raw = json_object(loads(dumps(initial('strict'))))
                raw['version'] = version
                with patch.object(svc.store, 'load', return_value=(0, None, raw)):
                    self.assertEqual(run(TICK + 300, svc)['state'], 'committed')
                self.assertIs(type(json_object(svc.store.load(svc.namespace)[2])['version']), type(version))

    def test_restoration_order_and_commit_wrapper_identity(self) -> None:
        calls: list[str] = []
        with no_network(), service() as svc:
            raw = json_object(loads(dumps(initial('strict'))))
            commit = svc.store.commit

            def capture(namespace: str, holder: str, version: int, tick: int, state: "CommitState",
                        intents: Iterable[Mapping[str, object]], records: Iterable[tuple[int, str, object]],
                        live: bool = False) -> None:
                calls.append('commit')
                self.assertIs(state, raw)
                commit(namespace, holder, version, tick, state, intents, records, live)

            with (patch.object(svc.store, 'load', return_value=(0, None, raw)),
                  patch.object(Measurement, 'from_state', side_effect=trace_call(calls, 'measurement', Measurement.from_state)),
                  patch.object(Calibration, 'from_state', side_effect=trace_call(calls, 'calibration', Calibration.from_state)),
                  patch.object(Incidents, 'from_state', side_effect=trace_call(calls, 'incidents', Incidents.from_state)),
                  patch.object(svc.store, 'commit', side_effect=capture)):
                self.assertEqual(run(TICK + 300, svc)['state'], 'committed')
            self.assertEqual(calls, ['measurement', 'calibration', 'incidents', 'commit'])

    def test_sequence_metadata_is_read_only_when_a_notification_is_built(self) -> None:
        cases: tuple[tuple["JSON", type[Exception], str], ...] = (
            (None, TypeError, "unsupported operand type(s) for +=: 'NoneType' and 'int'"),
            ('bad', TypeError, 'can only concatenate str (not "int") to str'),
            ([], TypeError, "'int' object is not iterable"),
        )
        for seq, error_class, message in cases:
            source = FixtureSource()
            source.change = {'eg_orders_60m': 0}
            with self.subTest(seq=seq), no_network(), service(source) as svc:
                raw = json_object(loads(dumps(initial('strict'))))
                raw['seq'] = seq
                with patch.object(svc.store, 'load', return_value=(0, None, raw)):
                    with self.assertRaises(error_class) as caught:
                        _ = run(TICK + 300, svc)
                self.assertIs(type(caught.exception), error_class)
                self.assertEqual(str(caught.exception), message)
        with no_network(), service() as svc:
            raw = json_object(loads(dumps(initial('strict'))))
            del raw['seq']
            with patch.object(svc.store, 'load', return_value=(0, None, raw)):
                self.assertEqual(run(TICK + 300, svc)['state'], 'committed')
            self.assertNotIn('seq', json_object(svc.store.load(svc.namespace)[2]))

    def test_missing_and_malformed_fields_fail_at_the_original_read(self) -> None:
        cases: tuple[tuple[str, "JSON", type[Exception], str], ...] = (
            ('measurement', None, AttributeError, "'NoneType' object has no attribute 'get'"),
            ('measurement', {}, ValueError, 'unsupported state schema'),
            ('measurement', {'version': 1, 'type': 'Measurement'}, KeyError, "'data'"),
            ('measurement', {'version': 1, 'type': 'Measurement', 'data': None}, TypeError,
             "'NoneType' object is not iterable"),
            ('calibration', None, AttributeError, "'NoneType' object has no attribute 'get'"),
            ('incidents', None, AttributeError, "'NoneType' object has no attribute 'get'"),
            ('last_midnight', 1, TypeError, 'fromisoformat: argument must be str'),
            ('last_midnight', 'bad', ValueError, "Invalid isoformat string: 'bad'"),
        )
        for key, malformed, error_class, message in cases:
            with self.subTest(key=key, value=malformed), no_network(), service() as svc:
                raw = json_object(loads(dumps(initial('strict'))))
                raw[key] = malformed
                with patch.object(svc.store, 'load', return_value=(0, None, raw)):
                    with self.assertRaises(error_class) as caught:
                        _ = run(TICK, svc)
                self.assertIs(type(caught.exception), error_class)
                self.assertEqual(str(caught.exception), message)
                self.assertEqual(svc.store.load(svc.namespace), (0, None, None))
                self.assertTrue(svc.store.acquire('after'))
        for key in ('measurement', 'calibration', 'incidents', 'last_midnight'):
            with self.subTest(missing=key), no_network(), service() as svc:
                raw = json_object(loads(dumps(initial('strict'))))
                del raw[key]
                with patch.object(svc.store, 'load', return_value=(0, None, raw)):
                    with self.assertRaises(KeyError) as caught:
                        _ = run(TICK, svc)
                self.assertEqual(str(caught.exception), repr(key))


if __name__ == '__main__':
    _ = unittest.main()
