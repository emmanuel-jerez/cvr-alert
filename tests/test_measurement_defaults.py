"""Checkpoint and runner parity captured before the Phase 3.3 defaults change."""
import unittest
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Literal, TypedDict

from monitor.core.detectors import Measurement, SourceHealth
from monitor.core.state import dumps, encode
from monitor.decode import loads
from monitor.narrowing import is_object
from monitor import runner
from monitor.sources import Snapshot


ROOT = Path(__file__).parent
FIELDS = ('source_only_hold', 'source_failure_tick', 'source_failure_checks')
type Input = Literal['healthy', 'failed', 'breach']


def check(detector: Measurement, value: Snapshot, tick: int, now: int,
          history: Sequence[int | float | None]) -> object:
    # The runner seam remains untyped until Phase 4; inspect its output as object.
    return runner.measurement_check(detector, value, tick, now, history)


class CheckOutput(TypedDict):
    result_json: str
    state_json: str


def object_record(value: object) -> Mapping[str, object]:
    if not is_object(value):
        raise ValueError('expected fixture object')
    return value


def legacy_checkpoint(ref: str) -> tuple[Mapping[str, object], int]:
    fixture = object_record(loads((ROOT / 'golden' / f'legacy-{ref}.json').read_text()))
    row = object_record(fixture['checkpoint'])
    text, tick = row['state'], row['tick']
    if not isinstance(text, str) or not isinstance(tick, int):
        raise ValueError('expected checkpoint JSON and tick')
    return object_record(object_record(loads(text))['measurement']), tick


def snapshot(tick: int, kind: Input) -> Snapshot:
    if kind == 'failed':
        return Snapshot(failed_reads=['posthog:health'])
    health: dict[str, int | float] = {
        'orders_3h': 20, 'matched_orders_3h': 0 if kind == 'breach' else 19,
        'buyers_3h': 19, 'linked_buyers_3h': 19, 'pageviews_30m': 200,
    }
    ingestion: dict[str, int | float] = {
        'pageview_deliveries': 0, 'pageview_median_lag_seconds': 0,
        'purchase_deliveries': 0, 'purchase_median_lag_seconds': 0,
        'cart_deliveries': 0, 'cart_median_lag_seconds': 0,
    }
    return Snapshot(health=health, ingestion=ingestion,
                    source=SourceHealth(tick, ingestion_probe_at=tick))


def continue_measurement(state: object, tick: int,
                         steps: Sequence[tuple[int, Input]]) -> list[CheckOutput]:
    detector = Measurement.from_state(state)
    outputs: list[CheckOutput] = []
    for offset, kind in steps:
        at = tick + offset
        value = check(detector, snapshot(at, kind), at, at, [200] * 7)
        saved = detector.to_state()
        outputs.append({'result_json': dumps(encode(value)), 'state_json': dumps(encode(saved))})
        detector = Measurement.from_state(saved)
    return outputs


def capture_sequences() -> dict[str, list[CheckOutput]]:
    outputs: dict[str, list[CheckOutput]] = {}
    for ref in ('4c613e5-parent', 'cd488be-parent'):
        state, tick = legacy_checkpoint(ref)
        outputs[ref + ':healthy'] = continue_measurement(
            state, tick, [(300, 'healthy'), (600, 'healthy'), (900, 'healthy')])
        outputs[ref + ':failed'] = continue_measurement(
            state, tick, [(0, 'failed'), (0, 'failed'), (900, 'failed'),
                          (1200, 'healthy'), (1500, 'healthy'), (1800, 'healthy')])
    # A checkpoint before any source evaluation has no gate fields, like the older fixture.
    state, tick = legacy_checkpoint('4c613e5-parent')
    data = dict(object_record(state['data']))
    data.update(active=False, severity=None, healthy_ticks=0)
    inactive = {**state, 'data': data}
    outputs['inactive:isolated'] = continue_measurement(
        inactive, tick, [(300, 'failed'), (900, 'healthy')])
    outputs['inactive:independent'] = continue_measurement(
        inactive, tick, [(300, 'failed'), (600, 'breach'),
                         (900, 'healthy'), (1200, 'healthy'), (1500, 'healthy')])
    # Persisted non-default values must override class defaults on restore.
    isolated = {**state, 'data': {**data, 'active': True, 'severity': 'P1',
                                 'source_only_hold': True, 'source_failure_tick': tick,
                                 'source_failure_checks': 1}}
    outputs['stored:isolated'] = continue_measurement(isolated, tick, [(300, 'healthy')])
    return outputs


class MeasurementDefaultsParityTests(unittest.TestCase):
    def test_fresh_measurement_encoded_data_and_checkpoint_are_unchanged(self) -> None:
        expected = object_record(loads((ROOT / 'measurement_defaults_expected.json').read_text()))
        detector = Measurement()
        self.assertEqual(dumps(encode(vars(detector))), expected['fresh_data_json'])
        self.assertEqual(dumps(encode(detector.to_state())), expected['fresh_state_json'])
        self.assertEqual(dumps(encode(Measurement.from_state(detector.to_state()).to_state())),
                         expected['fresh_state_json'])

    def test_legacy_checkpoints_keep_missing_fields_when_reencoded(self) -> None:
        expected = object_record(loads((ROOT / 'measurement_defaults_expected.json').read_text()))
        reencoded = object_record(expected['legacy_reencoded'])
        for ref in ('4c613e5-parent', 'cd488be-parent'):
            with self.subTest(ref=ref):
                state, _ = legacy_checkpoint(ref)
                data = object_record(state['data'])
                self.assertNotIn('source_only_hold', data)
                if ref == '4c613e5-parent':
                    for field in FIELDS:
                        self.assertNotIn(field, data)
                saved = Measurement.from_state(state).to_state()
                self.assertEqual(dumps(encode(saved)), reencoded[ref])
                saved_data = object_record(saved['data'])
                for field in FIELDS:
                    if field not in data:
                        self.assertNotIn(field, saved_data)

    def test_runner_results_and_checkpoint_json_match_prechange_capture(self) -> None:
        expected = object_record(loads((ROOT / 'measurement_defaults_expected.json').read_text()))
        sequences = object_record(expected['sequences'])
        for name, outputs in capture_sequences().items():
            with self.subTest(sequence=name):
                # Exact strings pin state, key order, numeric types and encoded checkpoint bytes.
                self.assertEqual(outputs, sequences[name])
