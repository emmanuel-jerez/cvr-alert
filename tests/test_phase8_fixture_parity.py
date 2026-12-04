"""Replay fixture outputs captured before the Phase 8 typing corrections."""
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
import hashlib
import json
from typing import TYPE_CHECKING
import unittest
from unittest.mock import patch

from monitor.core.detectors import Calibration
from monitor.core.timegrid import midnight
from replay.reporting import alert_runs
from replay.semantics import classify
import test_replay

if TYPE_CHECKING:
    from replay.records import Alert, AlertRun
    from replay.semantics import Classification, Event, Order


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, default=str, separators=(',', ':')).encode()).hexdigest()


class Phase8FixtureParityTests(unittest.TestCase):
    def test_cutoff_fixture_constructor_defaults_and_invalid_method(self) -> None:
        case = test_replay.CutoffTests()
        self.assertNotIn('cut', vars(case))
        self.assertEqual(case.id(), 'test_replay.CutoffTests.runTest')
        with self.assertRaises(ValueError) as error:
            _ = test_replay.CutoffTests('does_not_exist')
        self.assertEqual(str(error.exception),
                         "no such test method in <class 'test_replay.CutoffTests'>: does_not_exist")

    def test_event_values_order_and_malformed_cutoff(self) -> None:
        case = test_replay.CutoffTests()
        case.setUp()
        events = [case.event(), case.event(timestamp=case.cut),
                  case.event(meta=True, screen=True, country='DE'),
                  case.event(event='purchase', order_id='synthetic')]
        self.assertEqual(digest(events), 'b884bd56e322688af256ef2d4ebd0cc6be667d3643f17992b78b6a273233d7ef')
        with patch.object(case, 'cut', None), self.assertRaises(TypeError) as error:
            _ = case.event()
        self.assertEqual(str(error.exception), "unsupported operand type(s) for -: 'NoneType' and 'datetime.timedelta'")

    def test_calibration_state_and_freeze_ignore_fixture_state_field(self) -> None:
        calibration = Calibration()
        at = midnight('2026-09-21')
        test_replay.CalibrationTests().fill(calibration, at)
        phi = calibration.midnight(at)
        self.assertEqual(digest([calibration.to_state(), phi]),
                         '15c0c2c6881f90351591066c09a20f4952459bf14946a334778e6a1c109791c1')
        # Pin the native missing-score failure rather than validating the fixture.
        with self.assertRaises(KeyError) as error:
            calibration.add(at - timedelta(minutes=1), {'state': 'ok', 'calibration_eligible': True})
        self.assertEqual(str(error.exception), "'raw_z'")

    def test_compact_alert_output_values_and_key_order(self) -> None:
        captured: list[list["AlertRun"]] = []

        def record(rows: "Sequence[Alert]") -> "list[AlertRun]":
            result = alert_runs(rows)
            captured.append(result)
            return result

        with patch('replay.reporting.alert_runs', side_effect=record):
            test_replay.CompactEvidenceTests().test_alert_runs_preserve_counts_gaps_keys_and_extrema()
        self.assertEqual(len(captured), 1)
        self.assertEqual(digest(captured[0]),
                         '6fc5b8cc35ff51db4f70d07ba18f41dfdd55b9494559f568ef690bdb5a729213')

    def test_order_arrival_classifications_and_order(self) -> None:
        captured: list["Classification"] = []

        def record(events: "Iterable[Event]", cutoff: datetime,
                   qualifying_orders: "Iterable[Order]" = (),
                   delay_minutes: float = 0) -> "Classification":
            result = classify(events, cutoff, qualifying_orders, delay_minutes)
            captured.append(result)
            return result

        case = test_replay.CutoffTests()
        case.setUp()
        with patch('test_replay.classify', side_effect=record):
            case.test_same_day_order_and_evidence()
        self.assertEqual(len(captured), 4)
        self.assertEqual(digest(captured),
                         '3bf278ad0b190c1c146c9cf0188007c4b82285fa3c5fd8e47b85746aa3205dea')
