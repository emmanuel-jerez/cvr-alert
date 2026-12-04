"""Pure-core follow-up parity, captured before any runtime edits.

Seams: cvr, traffic, Measurement ingestion/evaluation, Calibration and
Incidents.evaluate. Hashes preserve float spelling, value types and key order.
"""
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
import hashlib
import unittest
from typing import TYPE_CHECKING, override
from zoneinfo import ZoneInfo

from monitor.core.detectors import Adopted, Calibration, Measurement, SourceHealth, cvr, traffic
from monitor.core.incidents import Incidents
from monitor.core.state import dumps

if TYPE_CHECKING:
    from monitor.core.detectors import CvrResult, MeasurementResult


PT = ZoneInfo('America/Los_Angeles')
HEALTH: dict[str, int | float] = {'orders_3h': 20, 'matched_orders_3h': 20,
                                'buyers_3h': 20, 'linked_buyers_3h': 20, 'pageviews_30m': 200}


def digest(value: object) -> str:
    return hashlib.sha256(dumps(value).encode()).hexdigest()


def failure(call: Callable[..., object], *args: object, **kwargs: object) -> tuple[type[Exception], str]:
    # Malformed inputs deliberately fall outside the public annotations.
    try:
        _ = call(*args, **kwargs)
    except Exception as error:
        return type(error), str(error)
    raise AssertionError('expected malformed input to raise')


def invoke(call: Callable[..., object], *args: object) -> object:
    return call(*args)


def cvr_observations() -> list[object]:
    rows: list[Mapping[str, int | float] | None] = [None]
    rows.extend({'cohort': n, 'converted': k} for n, k in (
        (0, 0), (299, 1), (300, 0), (1000, 50), (1000, 60), (1000, 100),
        (1000, 150), (1000., 100.), (True, False)))
    observations: list[object] = []
    for p0 in (0, .005, .1, 1):
        for days in (0, 6, 7, 14):
            history: list[Mapping[str, int | float] | None] = [
                {'cohort': 1000, 'converted': p0 * 1000}] * days
            for row in rows:
                for phi in (None, 2.5):
                    for held in (False, True):
                        observations.append(cvr(row, history, phi, held))
    return observations


def measurement_observations() -> list[object]:
    observations: list[object] = []
    histories: list[Sequence[int | float | None]] = [[], [200] * 6, [200] * 7,
                                                   [200, None, 200, 200, 200, 200, 200], [200.] * 7]
    for rule in ('ratio', 'wilson_lower', 'wilson_upper'):
        for orders, matched, buyers, linked, views in (
            (0, 0, 0, 0, 0), (1, 0, 9, 0, 30), (10, 7, 10, 7, 31),
            (20, 0, 20, 0, 0), (20., 20., 20., 20., 200.)):
            row: dict[str, int | float] = {'orders_3h': orders, 'matched_orders_3h': matched,
                                         'buyers_3h': buyers, 'linked_buyers_3h': linked,
                                         'pageviews_30m': views}
            for history in histories:
                for available in (False, True):
                    monitor = Measurement(Adopted(capture_rule=rule))
                    sequence: list[object] = []
                    for tick, current in ((0, row), (300, HEALTH), (600, None),
                                          (1200, HEALTH), (1500, HEALTH), (1800, HEALTH)):
                        source = SourceHealth(tick, ingestion_probe_at=tick)
                        sequence.append(monitor.evaluate(current, source, tick, available, history))
                        sequence.append(monitor.to_state())
                    observations.append(sequence)
    return observations


class CoreLogicParityTests(unittest.TestCase):
    def test_cvr_arithmetic_degenerate_baselines_and_gates(self) -> None:
        observations = cvr_observations()
        self.assertEqual(len(observations), 640)
        self.assertEqual(digest(observations), '497432a655a4a41f03aeaaf772d47a4268dd7ae7d6d1a1496f614ff65de8a492')

    def test_measurement_rules_recovery_gaps_and_missing_history(self) -> None:
        observations = measurement_observations()
        self.assertEqual(len(observations), 150)
        self.assertEqual(digest(observations), 'fa2278d85237748f0326fe566e10d4fde9a3364f45beb80d4e0386ef912130d9')

    def test_traffic_history_missing_values_even_median_and_boundary_ratios(self) -> None:
        histories: list[Sequence[int | float | None]] = [[], [200] * 6, [200] * 8,
            [149] * 7, [150] * 7, [200] * 7, [200.] * 7,
            [None, 200, 200, 200, 200, 200, 200], [100, 150, 200, 250, 300, 350, 400]]
        observations = [traffic(value, history) for history in histories
                        for value in (None, 0, 60, 80, 200, 375, 500., True)]
        self.assertEqual(digest(observations), '6068a7c6a5c96baed25a9b18db7658cd5616ca69764ecc1842ebfb5d05543936')

    def test_ingestion_availability_threshold_lag_boundary_and_read_order(self) -> None:
        class RecordingIngestion(dict[str, int | float]):
            def __init__(self, values: Mapping[str, int | float]) -> None:
                super().__init__(values)
                self.reads: list[str] = []

            @override
            def __getitem__(self, key: str) -> int | float:
                self.reads.append(key)
                return super().__getitem__(key)

        observations: list[object] = [Measurement().ingestion_lag(None)]
        for count in (0, 4, 5, 6):
            for lag in (-1, 600, 600.0000000000001):
                values = RecordingIngestion({name + suffix: value
                    for name in ('pageview', 'purchase', 'cart')
                    for suffix, value in (('_deliveries', count), ('_median_lag_seconds', lag))})
                observations.append(Measurement().ingestion_lag(values))
                observations.append(values.reads)
        self.assertEqual(digest(observations), '6ec5948c6d5e1bea6516a46b67875cfe5687aa738104dd7a1f7cdb00381addf5')

    def test_malformed_detector_inputs_keep_natural_exceptions(self) -> None:
        history = [{'cohort': 1000, 'converted': 100}] * 14
        cases: list[tuple[Callable[..., object], tuple[object, ...], type[Exception], str]] = [
            (cvr, ({}, history, 2.5), KeyError, "'cohort'"),
            (cvr, ({'cohort': 1000}, history, 2.5), KeyError, "'converted'"),
            (cvr, ({'cohort': 1000, 'converted': 50}, history, -1), ValueError, 'math domain error'),
            (cvr, ({'cohort': 1000, 'converted': 50}, history, 0), ZeroDivisionError, 'float division by zero'),
            (traffic, (200, ['x'] * 7), TypeError, "'<' not supported between instances of 'str' and 'int'"),
            (Measurement().ingestion_lag, ({'pageview_deliveries': 5},), KeyError, "'pageview_median_lag_seconds'"),
            (Measurement(Adopted(latency_min_deliveries=0)).ingestion_lag, (None,), TypeError,
             "'NoneType' object is not subscriptable"),
            (Measurement().ingestion_lag, ({'pageview_deliveries': 5, 'pageview_median_lag_seconds': None},),
             TypeError, "'>' not supported between instances of 'NoneType' and 'int'"),
        ]
        for call, args, error, message in cases:
            with self.subTest(call=call, args=args):
                self.assertEqual(failure(call, *args), (error, message))
        source = SourceHealth(0, ingestion_probe_at=0)
        monitor = Measurement()
        self.assertEqual(failure(monitor.evaluate, {'orders_3h': 1}, source, 0, True, []),
                         (KeyError, "'matched_orders_3h'"))
        self.assertEqual((monitor.active, monitor.healthy_ticks, monitor.last_tick), (False, 0, None))

    def test_calibration_nullable_samples_fail_without_freezing_or_filtering(self) -> None:
        at = datetime(2026, 9, 21, tzinfo=PT)
        cal = Calibration()
        self.assertEqual(failure(cal.add, at, {'state': 'ok', 'calibration_eligible': True}),
                         (KeyError, "'raw_z'"))
        for offset in range(20):
            check: "CvrResult" = {'state': 'ok', 'calibration_eligible': True,
                                  'raw_z': None if offset == 0 else offset}
            cal.add(at - timedelta(minutes=offset + 1), check)
        self.assertEqual(failure(cal.midnight, at),
                         (TypeError, "'<' not supported between instances of 'int' and 'NoneType'"))
        self.assertEqual((cal.phi, cal.freezes, len(cal.records)), (None, [], 20))

    def test_incident_missing_cvr_fields_preserve_keyerrors_and_partial_state(self) -> None:
        incidents = Incidents('parity')
        self.assertEqual(failure(incidents.evaluate, 'cvr', 0, {'state': 'alert'}),
                         (KeyError, "'direction'"))
        self.assertEqual(incidents.items, [])
        cvr_value: "CvrResult" = {'state': 'alert', 'direction': 'low', 'z': -3.}
        item = incidents.evaluate('cvr', 0, cvr_value)
        if item is None:
            self.fail('CVR alert did not create an incident')
        del item['last_cvr_breach']
        self.assertEqual(failure(incidents.evaluate, 'cvr', 3600, cvr_value),
                         (KeyError, "'last_cvr_breach'"))
        self.assertEqual(failure(incidents.evaluate, 'cvr', 21600, {'state': 'ok'}),
                         (KeyError, "'last_cvr_breach'"))
        self.assertEqual((item['last_breach'], len(item['breaches']), len(incidents.events)), (0, 1, 1))

    def test_incident_shared_fallback_and_mismatched_result_direction_remain_accepted(self) -> None:
        incidents = Incidents('fallback')
        value: "MeasurementResult" = {'state': 'alert', 'severity': 'P1'}
        self.assertEqual(failure(incidents.evaluate, 'cvr', 0, value), (KeyError, "'direction'"))
        _ = incidents.evaluate('cvr', 0, {'state': 'alert', 'direction': 'surge'})
        _ = incidents.evaluate('traffic', 3600, {'state': 'alert', 'direction': 'collapse'})
        # Unexpected detector names retain the ordinary non-CVR lifecycle fallback.
        _ = invoke(incidents.evaluate, 'unexpected', 0, {'state': 'alert'})
        _ = invoke(incidents.evaluate, 'unexpected', 300, {'state': 'ok'})
        self.assertEqual(digest(incidents.to_state()), '2532f76e3f8cd587f71fb028a81fd308d2db16b88fbf83a3f3aa3d90da1e1645')
