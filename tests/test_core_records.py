"""Persisted record parity captured before the Phase 3.2 construction changes."""
import hashlib
import unittest
from datetime import datetime, timedelta
from collections.abc import Callable
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from monitor.core.detectors import Calibration
from monitor.core.incidents import Incidents
from monitor.core.state import dumps, encode

if TYPE_CHECKING:
    from monitor.core.detectors import CvrResult, MeasurementResult, TrafficResult

    class ExtendedCvrResult(CvrResult):
        detector: str
        extra: str


PT = ZoneInfo('America/Los_Angeles')


def is_plain_dict(value: object) -> bool:
    return type(value) is dict


def checkpoint_digest(value: object) -> str:
    return hashlib.sha256(dumps(encode(value)).encode()).hexdigest()


def incident_sequence() -> Incidents:
    incidents = Incidents('strict')
    at = datetime(2026, 9, 22, 7, 5, tzinfo=PT)
    tick = int(at.timestamp())
    collapse: "TrafficResult" = {'state': 'alert', 'direction': 'collapse', 'ratio': .2}
    low: "ExtendedCvrResult" = {'state': 'alert', 'direction': 'low', 'z': -3.,
                                'time': 'overwritten', 'detector': 'overwritten', 'extra': 'retained'}
    worse: "CvrResult" = {'state': 'alert', 'direction': 'low', 'z': -4.}
    surge: "TrafficResult" = {'state': 'alert', 'direction': 'surge', 'ratio': 3.}
    high: "CvrResult" = {'state': 'alert', 'direction': 'high', 'z': 3.}
    p2: "MeasurementResult" = {'state': 'alert', 'severity': None, 'reasons': ['linkage']}
    p1: "MeasurementResult" = {'state': 'alert', 'severity': 'P1', 'reasons': ['source_unavailable']}
    changed: "MeasurementResult" = {'state': 'alert', 'severity': 'P1', 'reasons': ['capture_unavailable']}
    _ = incidents.evaluate('traffic', tick, collapse, at)
    _ = incidents.evaluate('traffic', tick + 3600, collapse, at + timedelta(hours=1))
    _ = incidents.evaluate('cvr', tick + 7200, low)
    _ = incidents.evaluate('cvr', tick + 10800, worse)
    _ = incidents.evaluate('traffic', tick + 14400, surge, at + timedelta(hours=4))
    _ = incidents.evaluate('cvr', tick + 18000, high)
    _ = incidents.evaluate('cvr', tick + 36000, {'state': 'held'})
    _ = incidents.evaluate('cvr', tick + 39600, {'state': 'missing_data'})
    _ = incidents.evaluate('cvr', tick + 43200, {'state': 'watch'})
    _ = incidents.evaluate('cvr', tick + 46800, low)
    _ = incidents.evaluate('measurement', tick, p2)
    _ = incidents.evaluate('measurement', tick + 300, p1)
    _ = incidents.evaluate('measurement', tick + 600, changed)
    _ = incidents.evaluate('measurement', tick + 900, {'state': 'held'})
    _ = incidents.evaluate('measurement', tick + 1200, {'state': 'ok'})
    _ = incidents.evaluate('order_outage', tick, {'state': 'alert', 'severity': 'P1', 'orders_60m': 0})
    _ = incidents.evaluate('order_outage', tick + 300, {'state': 'missing_data'})
    _ = incidents.evaluate('order_outage', tick + 600, {'state': 'ok'})
    _ = incidents.evaluate('watchdog', tick, {'state': 'alert', 'severity': 'P1'})
    _ = incidents.evaluate('watchdog', tick + 300, {'state': 'ok'})
    return incidents


def standalone_traffic_sequence() -> Incidents:
    incidents = Incidents('traffic-only')
    at = datetime(2026, 9, 22, 5, 5, tzinfo=PT)
    tick = int(at.timestamp())
    collapse: "TrafficResult" = {'state': 'alert', 'direction': 'collapse'}
    for hour in (0, 1, 2, 3, 4):
        _ = incidents.evaluate('traffic', tick + hour * 3600, collapse, at + timedelta(hours=hour))
    _ = incidents.evaluate('traffic', tick + 5 * 3600, {'state': 'missing_data'}, at + timedelta(hours=5))
    _ = incidents.evaluate('traffic', tick + 10 * 3600, {'state': 'ok'}, at + timedelta(hours=10))
    return incidents


def calibration_sequence() -> Calibration:
    cal = Calibration()
    monday = datetime(2026, 9, 21, tzinfo=PT)
    _ = cal.midnight(monday)
    thursday = monday + timedelta(days=3)
    for offset in range(20):
        cal.add(thursday - timedelta(minutes=offset + 1),
                {'state': 'ok', 'calibration_eligible': True, 'raw_z': -1 if offset % 2 else 1})
    cal.add(thursday - timedelta(minutes=30), {'state': 'held', 'calibration_eligible': False, 'raw_z': 100})
    cal.add(thursday + timedelta(hours=1), {'state': 'ok', 'calibration_eligible': True, 'raw_z': 10000})
    _ = cal.midnight(thursday)
    _ = cal.midnight(thursday + timedelta(days=1))
    _ = cal.midnight(monday + timedelta(days=7))
    _ = cal.midnight(monday + timedelta(days=28))
    return cal


class CoreRecordParityTests(unittest.TestCase):
    def test_cross_detector_lifecycle_breaches_and_checkpoint_bytes(self) -> None:
        incidents = incident_sequence()
        self.assertEqual([(event['detector'], event['action']) for event in incidents.events],
                         EXPECTED_ACTIONS)
        self.assertEqual(checkpoint_digest(incidents.to_state()), INCIDENT_DIGEST)
        self.assertEqual(checkpoint_digest(Incidents.from_state(incidents.to_state()).to_state()), INCIDENT_DIGEST)
        self.assertTrue(all(is_plain_dict(item) for item in incidents.items))
        self.assertTrue(all(is_plain_dict(event) for event in incidents.events))
        breach = incidents.items[0]['breaches'][1]
        self.assertIs(type(breach), dict)
        self.assertEqual(list(breach), ['state', 'direction', 'z', 'time', 'detector', 'extra'])
        self.assertEqual(breach['detector'], 'cvr')
        self.assertIs(type(breach['time']), int)
        # Lifecycle retains the original detector result; breach is a shallow copy.
        value = incidents.items[0]['lifecycle'][1]['values']
        self.assertEqual(value.get('time'), 'overwritten')
        self.assertEqual(value.get('extra'), 'retained')

    def test_standalone_traffic_daytime_streak_and_recovery_checkpoint(self) -> None:
        incidents = standalone_traffic_sequence()
        self.assertEqual([event['action'] for event in incidents.events], ['initial', 'recovery'])
        self.assertEqual(checkpoint_digest(incidents.to_state()), TRAFFIC_DIGEST)

    def test_calibration_add_bootstrap_weekly_and_carry_checkpoint_bytes(self) -> None:
        cal = calibration_sequence()
        self.assertEqual([freeze['action'] for freeze in cal.freezes],
                         ['insufficient_calibration', 'bootstrap', 'weekly_freeze', 'carry_forward'])
        self.assertEqual([freeze['eligible_z'] for freeze in cal.freezes], [0, 20, 21, 0])
        self.assertTrue(all(is_plain_dict(freeze) for freeze in cal.freezes))
        self.assertTrue(all(type(record) is tuple for record in cal.records))
        self.assertEqual(list(cal.freezes[0]), ['time', 'phi', 'eligible_z', 'action'])
        self.assertEqual(checkpoint_digest(cal.to_state()), CALIBRATION_DIGEST)
        self.assertEqual(checkpoint_digest(Calibration.from_state(cal.to_state()).to_state()), CALIBRATION_DIGEST)
        disabled = Calibration(False)
        disabled.records = cal.records.copy()
        self.assertIsNone(disabled.midnight(datetime(2026, 9, 24, tzinfo=PT)))
        self.assertEqual(disabled.freezes, [])

    def test_calibration_keeps_inclusive_lower_and_exclusive_upper_dst_instants(self) -> None:
        at = datetime(2026, 11, 2, tzinfo=PT)
        lower = at - timedelta(days=14)
        cal = Calibration(False)
        for _ in range(18):
            cal.add(at - timedelta(minutes=1), {'state': 'ok', 'calibration_eligible': True, 'raw_z': 1})
        for instant in (lower, lower - timedelta(seconds=1), at,
                        datetime(2026, 11, 1, 1, 30, tzinfo=PT, fold=1)):
            cal.add(instant, {'state': 'ok', 'calibration_eligible': True, 'raw_z': -1})
        self.assertEqual(cal.midnight(at), 2.5)
        self.assertEqual(cal.freezes[0]['eligible_z'], 20)
        self.assertEqual(checkpoint_digest(cal.to_state()), DST_DIGEST)

    def test_malformed_records_keep_natural_exceptions_and_partial_state(self) -> None:
        incidents = Incidents('malformed')
        self.assertEqual(exception_outcome(incidents.evaluate, 'cvr', 0, {}), (KeyError, "'state'"))
        self.assertEqual(exception_outcome(incidents.evaluate, 'cvr', 0, {'state': 'alert'}),
                         (KeyError, "'direction'"))
        self.assertEqual(incidents.items, [])
        cal = Calibration()
        at = datetime(2026, 9, 21, tzinfo=PT)
        self.assertEqual(exception_outcome(cal.add, at, {'calibration_eligible': True}),
                         (KeyError, "'raw_z'"))
        self.assertEqual(cal.records, [])
        for offset in range(20):
            cal.add(at - timedelta(minutes=offset + 1),
                    {'state': 'ok', 'calibration_eligible': True, 'raw_z': None})
        self.assertEqual(exception_outcome(cal.midnight, at),
                         (TypeError, "'<' not supported between instances of 'NoneType' and 'NoneType'"))
        self.assertEqual(cal.freezes, [])


def exception_outcome(call: Callable[..., object], *args: object) -> tuple[type[Exception], str]:
    try:
        _ = call(*args)
    except Exception as error:
        return type(error), str(error)
    raise AssertionError('expected malformed input to raise')


EXPECTED_ACTIONS: list[tuple[str, str]] = [
    ('traffic', 'initial'), ('cvr', 'attach'), ('cvr', 'thread_update'),
    ('traffic', 'thread_update'), ('cvr', 'initial'), ('cvr', 'recovery'),
    ('cvr', 'recovery'), ('cvr', 'initial'), ('measurement', 'initial'),
    ('measurement', 'escalation'), ('measurement', 'thread_update'),
    ('measurement', 'thread_update'), ('measurement', 'recovery'),
    ('order_outage', 'initial'), ('order_outage', 'recovery'),
    ('watchdog', 'initial'), ('watchdog', 'recovery'),
]
INCIDENT_DIGEST = '6c0326a4510cf1341138c11ea38b2230b31ec85252b31e479d13f76b670ac0b9'
TRAFFIC_DIGEST = 'a37f4ce725757c13d1ca956c04b4d19fee5de41fbbbac00952991b94d94852c0'
CALIBRATION_DIGEST = '9c9753ff4dc35aec1a9a53cd08fb05bf13150f947522a1590bafb2f5fe55869e'
DST_DIGEST = 'b800814eef254b3de4089df03e30aa869ac06567ec2ca51b8a24c603ea3034b4'
