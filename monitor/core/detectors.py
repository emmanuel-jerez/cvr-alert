from .state import Stateful
from .adopted import Adopted as Adopted
from .checkpoint_types import (
    DetectorState as DetectorState,
    ResultFields as ResultFields,
    HourlyResultFields as HourlyResultFields,
    Result as Result,
    PooledFields as PooledFields,
    PooledResult as PooledResult,
    CvrFields as CvrFields,
    CvrResult as CvrResult,
    TrafficFields as TrafficFields,
    TrafficResult as TrafficResult,
    OrderOutageFields as OrderOutageFields,
    OrderOutageResult as OrderOutageResult,
    LatencyEvidence as LatencyEvidence,
    MeasurementValues as MeasurementValues,
    MeasurementFields as MeasurementFields,
    MeasurementResult as MeasurementResult,
    WatchdogFields as WatchdogFields,
    WatchdogResult as WatchdogResult,
    CalibrationRecord as CalibrationRecord,
    FreezeAction as FreezeAction,
    CalibrationFreeze as CalibrationFreeze,
)
"""Pure detectors with adopted observation starting values as defaults."""
from dataclasses import dataclass
from datetime import timedelta
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Literal, Unpack, TypeGuard, assert_never

if TYPE_CHECKING:
    from datetime import datetime

import math
import statistics
from ..routing import PRODUCTION_CHANNEL

STATES = frozenset(('ok', 'watch', 'alert', 'held', 'insufficient_history',
                    'insufficient_calibration', 'insufficient_volume', 'missing_data'))


def _check_state(state: object) -> None:
    if state not in STATES:
        raise ValueError(state)


def result(state: object, **values: object) -> dict[str, object]:
    _check_state(state)
    return dict(state=state, **values)


def _cvr_result(state: DetectorState, **values: Unpack[CvrFields]) -> CvrResult:
    _check_state(state)
    return {'state': state, **values}


def _traffic_result(state: DetectorState, **values: Unpack[TrafficFields]) -> TrafficResult:
    _check_state(state)
    return {'state': state, **values}


def _order_outage_result(state: DetectorState, **values: Unpack[OrderOutageFields]) -> OrderOutageResult:
    _check_state(state)
    return {'state': state, **values}


def _measurement_result(state: DetectorState, **values: Unpack[MeasurementFields]) -> MeasurementResult:
    _check_state(state)
    return {'state': state, **values}


def _watchdog_result(state: DetectorState, **values: Unpack[WatchdogFields]) -> WatchdogResult:
    _check_state(state)
    return {'state': state, **values}


def wilson_lower_bound(matched: int | float, orders: int | float, confidence: float=.95) -> float | None:
    """One-sided Wilson score bound; an empty sample has no bound.

    L < floor means insufficient evidence that capture exceeds the floor,
    NOT evidence of a shortfall. Small samples therefore fire more readily.
    """
    if not .5 < confidence < 1:
        raise ValueError('one-sided confidence must be between .5 and 1')
    if not 0 <= matched <= orders:
        raise ValueError('require 0 <= matched <= orders')
    if orders == 0:
        return None
    z = statistics.NormalDist().inv_cdf(confidence)
    ratio = matched / orders
    z2 = z * z
    radius = z * math.sqrt(ratio * (1 - ratio) / orders + z2 / (4 * orders * orders))
    return max(0., (ratio + z2 / (2 * orders) - radius) / (1 + z2 / orders))


def wilson_upper_bound(matched: int | float, orders: int | float, confidence: float=.90) -> float | None:
    """Evidence of a shortfall: U(matched/orders) < floor.

    Equivalently L(unmatched/orders) > 1 - floor. Empty samples have no bound.
    """
    lower = wilson_lower_bound(orders - matched, orders, confidence)
    return None if lower is None else 1 - lower


def pooled(history: Sequence[Mapping[str, int | float] | None], min_days: int=7) -> PooledResult:
    """History is already restricted to same H and preceding 14 Pacific days."""
    usable = [r for r in history if r is not None and r['cohort'] > 0]
    if len(usable) < min_days:
        _check_state('insufficient_history')
        return {'state': 'insufficient_history', 'baseline_days': len(usable), 'p0': None}
    p0 = sum(r['converted'] for r in usable) / sum(r['cohort'] for r in usable)
    _check_state('ok')
    return {'state': 'ok', 'baseline_days': len(usable), 'short_history': len(usable) < 14, 'p0': p0}


def cvr(row: Mapping[str, int | float] | None, history: Sequence[Mapping[str, int | float] | None],
        phi: int | float | None, held: bool=False, min_days: int=7) -> CvrResult:
    base = pooled(history, min_days)
    baseline: PooledFields = {'baseline_days': base['baseline_days']}
    if 'short_history' in base:
        baseline['short_history'] = base['short_history']
    baseline['p0'] = base['p0']
    if row is None:
        return _cvr_result('missing_data', **baseline)
    n, k = row['cohort'], row['converted']
    p0 = base['p0']
    values: CvrFields = {'cohort': n, 'converted': k, 'rate': k/n if n else None, 'phi': phi,
                         'baseline_state': base['state'], **baseline}
    # Keep the baseline rate and its expected count together when available.
    prediction = (p0, n*p0) if p0 is not None else None
    expected = prediction[1] if prediction is not None else None
    raw = ((k-prediction[1])/math.sqrt(prediction[1]*(1-prediction[0]))
           if n and prediction is not None and 0<prediction[0]<1 else None)
    values.update(expected=expected, raw_z=raw,
                  calibration_eligible=raw is not None and prediction is not None and prediction[1] >= 5 and not held)
    if held:
        return _cvr_result('held', **values)
    match base['state']:
        case 'insufficient_history':
            return _cvr_result('insufficient_history', **values)
        case 'ok':
            pass
        case _:
            assert_never(base['state'])
    if n < 300:
        return _cvr_result('insufficient_volume', **values)
    # A degenerate baseline cannot produce a finite binomial z.
    if phi is None or raw is None or prediction is None:
        return _cvr_result('insufficient_calibration', **values)
    z = raw/math.sqrt(phi)
    relative = k/n/prediction[0]-1
    values.update(z=z, relative=relative, direction='low' if z<0 else 'high')
    state: DetectorState = 'ok'
    if abs(relative) >= .30:
        if abs(z) >= 3:
            state = 'alert'
        elif abs(z) >= 2.5:
            state = 'watch'
    return _cvr_result(state, **values)


class Calibration(Stateful):
    """Past-only Monday freezes; adopted midnight bootstrap on startup or reset."""
    def __init__(self, bootstrap: bool=True) -> None:
        self.bootstrap: bool = bootstrap
        self.phi: int | float | None = None
        self.records: list[CalibrationRecord] = []
        self.freezes: list[CalibrationFreeze] = []
        self.bootstrap_used: bool = False
        self.regular_freeze_seen: bool = False

    def add(self, instant: "datetime", check: CvrResult) -> None:
        if check.get('calibration_eligible'):
            append = self.records.append
            if 'raw_z' not in check:
                raise KeyError('raw_z')
            append((instant, check['raw_z']))

    def midnight(self, at: "datetime") -> int | float | None:
        # Compare instants, not naive local timestamps across DST.
        lower = at - timedelta(days=14)
        zs = [z for t,z in self.records if lower.timestamp() <= t.timestamp() < at.timestamp()]
        monday = at.weekday() == 0
        bootstrap_now = (self.bootstrap and not self.bootstrap_used and not self.regular_freeze_seen
                         and self.phi is None and len(zs)>=20 and not monday)
        if monday or bootstrap_now:
            action: FreezeAction = 'carry_forward' if self.phi is not None else 'insufficient_calibration'
            if len(zs) >= 20:
                median = statistics.median(zs)  # pyright: ignore[reportUnknownVariableType, reportArgumentType]  calibration raw_z value may be None; the native error is the contract
                self.phi = max(2.5, (1.4826*statistics.median(abs(z-median) for z in zs))**2)  # pyright: ignore[reportUnknownArgumentType]  calibration raw_z value may be None; the native error is the contract
                action = 'bootstrap' if bootstrap_now else 'weekly_freeze'
                self.bootstrap_used |= bootstrap_now
                self.regular_freeze_seen |= monday
            freeze: CalibrationFreeze = {'time': at.isoformat(), 'phi': self.phi,
                                         'eligible_z': len(zs), 'action': action}
            self.freezes.append(freeze)
        return self.phi


def _complete_history(values: Sequence[int | float | None]) -> TypeGuard[Sequence[int | float]]:
    return all(v is not None for v in values)


def traffic(value: int | float | None, previous_seven: Sequence[int | float | None]) -> TrafficResult:
    if value is None:
        return _traffic_result('missing_data')
    if len(previous_seven) != 7 or not _complete_history(previous_seven):
        return _traffic_result('insufficient_history', visitors=value)
    expected = statistics.median(previous_seven)
    if expected < 150:
        return _traffic_result('insufficient_volume', visitors=value, expected=expected)
    ratio = value/expected
    return _traffic_result('alert' if ratio>=2.5 or ratio<=.4 else 'ok', visitors=value,
                  expected=expected, ratio=ratio, direction='surge' if ratio>=2.5 else 'collapse' if ratio<=.4 else None)


@dataclass(frozen=True)
class SourceHealth:
    """Source probe/poll telemetry; NEVER synthesized from last order/event time.

    History has no such telemetry. The replay explicitly simulates successful
    complete reads and ingestion probes, and separately injects failed/stale ones.
    """
    order_poll_at: int
    order_poll_success: bool = True
    pagination_complete: bool = True
    ingestion_probe_at: int = 0
    ingestion_success: bool = True
    provenance: str = 'SIMULATED successful polling and ingestion probes'

    def failures(self, tick: int, minutes: int) -> list[str]:
        failures: list[str] = []
        if not self.order_poll_success or not self.pagination_complete or tick-self.order_poll_at>minutes*60:
            failures.append('order_source_unavailable')
        if not self.ingestion_success or tick-self.ingestion_probe_at>minutes*60:
            failures.append('event_ingestion_source_unavailable')
        return failures


ORDER_OUTAGE_PARAMETERS=Adopted()


def order_outage(row: Mapping[str, int | float] | None, source: SourceHealth | None, tick: int,
                 parameters: Adopted=ORDER_OUTAGE_PARAMETERS) -> OrderOutageResult:
    if row is None or source is None:
        return _order_outage_result('missing_data')
    if not source.order_poll_success or not source.pagination_complete or tick-source.order_poll_at>parameters.source_stale_minutes*60:
        return _order_outage_result('missing_data', reason='order_read_not_complete_and_fresh')
    n, orders = row['cart_people_60m'], row['eg_orders_60m']
    if n < 20:
        return _order_outage_result('insufficient_volume', cart_people_60m=n, orders_60m=orders)
    return _order_outage_result('alert' if orders==0 else 'ok', severity='P1' if orders==0 else None,
                  cart_people_60m=n, orders_60m=orders, definition='cart-activity proxy; not confirmed checkout failure')


MEASUREMENT_PARAMETERS=Adopted()


class Measurement(Stateful):
    source_only_hold: bool = False
    source_failure_tick: int | None = None
    source_failure_checks: int = 0

    def __init__(self, parameters: Adopted=MEASUREMENT_PARAMETERS) -> None:
        self.parameters: Adopted = parameters
        self.active: bool = False
        self.healthy_ticks: int = 0
        self.severity: Literal['P1', 'P2'] | None = None
        self.last_tick: int | None = None

    def ingestion_lag(self, ingestion: Mapping[str, int | float] | None) -> tuple[list[str], dict[str, LatencyEvidence]]:
        """Independent lag evidence; does not advance detector lifecycle."""
        p = self.parameters
        reasons: list[str] = []
        # Adopted: median across trailing-15-minute deliveries, >=5 per source.
        # Client timestamps can be queued/offline: one late event must not page.
        latency_evidence: dict[str, LatencyEvidence] = {}
        for name in ('pageview','purchase','cart'):
            count = ingestion[name+'_deliveries'] if ingestion is not None else 0
            available = count >= p.latency_min_deliveries
            median = ingestion[name+'_median_lag_seconds'] if available else None  # pyright: ignore[reportUnknownVariableType, reportOptionalSubscript]  ingestion is never None here because available requires the delivery count read from ingestion
            latency_evidence[name] = {'state': 'available' if available else 'unavailable',
                                      'deliveries': count, 'median_lag_seconds': median}
            if available and median > p.source_stale_minutes*60:  # pyright: ignore[reportOptionalOperand]  ingestion median is never None here because available selects its ingestion row value
                reasons.append(name+'_ingestion_source_lag')
        return reasons, latency_evidence

    def evaluate(self, row: Mapping[str, int | float] | None, source: SourceHealth | None, tick: int,
                 capture_available: bool, pageview_history: Sequence[int | float | None],
                 ingestion: Mapping[str, int | float] | None=None) -> MeasurementResult:
        if row is None or source is None:
            self.healthy_ticks = 0
            self.last_tick = tick
            return _measurement_result('missing_data', holds_cvr=True, reason='missing_measurement_input')
        p = self.parameters
        reasons = source.failures(tick, p.source_stale_minutes)
        lag_reasons, latency_evidence = self.ingestion_lag(ingestion)
        reasons.extend(lag_reasons)
        orders, matched = row['orders_3h'], row['matched_orders_3h']
        buyers, linked = row['buyers_3h'], row['linked_buyers_3h']
        capture = matched/orders if capture_available and orders else None
        linkage = linked/buyers if buyers else None
        capture_state: Literal['available', 'unavailable'] = 'available' if capture_available else 'unavailable'
        bound = wilson_upper_bound if p.capture_rule == 'wilson_upper' else wilson_lower_bound
        capture_bound = (bound(matched, orders, p.capture_confidence)
                         if p.capture_rule != 'ratio' and capture_available else None)
        if not capture_available:
            reasons.append('capture_unavailable_order_id_defect')
        elif ((p.capture_rule == 'ratio' and orders>=10 and capture<.70)  # pyright: ignore[reportOptionalOperand]  capture is never None here because capture_available is true and orders >= 10
              or (p.capture_rule != 'ratio' and orders>=1 and capture_bound<p.capture_floor)):  # pyright: ignore[reportOptionalOperand]  capture_bound is never None here because capture_rule != 'ratio' selects the bound with capture available
            reasons.append('capture_below_floor')
        if buyers>=p.linkage_buyers and linkage<p.linkage_min:  # pyright: ignore[reportOptionalOperand]  linkage is never None here because buyers >= linkage_buyers (10) ensures a nonzero denominator
            reasons.append('degraded_linkage')
        expected = (statistics.median(pageview_history) if len(pageview_history)==7
                    and _complete_history(pageview_history) else None)
        if expected is not None and expected>=p.pageview_expected_min and row['pageviews_30m']<=expected*.15:
            reasons.append('pageview_loss_availability_check')
        values: MeasurementValues = {'reasons': reasons, 'ingestion': ingestion, 'latency_evidence': latency_evidence,
                                    'capture': capture, 'capture_state': capture_state, 'orders_3h': orders,
                                    'matched_orders_3h': matched, 'buyers_3h': buyers, 'linkage': linkage,
                                    'pageviews_30m': row['pageviews_30m'], 'pageviews_expected': expected,
                                    'source_health_provenance': source.provenance}
        if p.capture_rule != 'ratio':
            values.update(capture_rule=p.capture_rule, capture_bound=capture_bound,
                          capture_confidence=p.capture_confidence, capture_floor=p.capture_floor)
        if reasons:
            self.active = True
            self.healthy_ticks = 0
            # Capture severity depends on order volume; unavailable capture/source stays P1.
            urgent = ('capture_unavailable_order_id_defect' in reasons
                      or any('source' in x for x in reasons)
                      or ('capture_below_floor' in reasons and orders >= p.capture_p1_orders))
            self.severity = 'P1' if urgent else 'P2'
            state: DetectorState = 'alert'
        else:
            consecutive = self.last_tick is not None and tick-self.last_tick == 300
            self.healthy_ticks = self.healthy_ticks+1 if consecutive else 1
            if self.active and self.healthy_ticks>=p.recovery_ticks:
                self.active = False
            state = 'held' if self.active else 'ok'
        self.last_tick = tick
        return _measurement_result(state, holds_cvr=self.active, severity=self.severity if self.active else None,
                      healthy_ticks=self.healthy_ticks, **values)


WATCHDOG_PARAMETERS=Adopted()


def watchdog(now: int, last_evaluation: int | None, failed_since: int | None=None,
             failed_attempts: int=0, parameters: Adopted=WATCHDOG_PARAMETERS) -> WatchdogResult:
    reasons: list[str] = []
    if last_evaluation is None or now-last_evaluation>900:
        reasons.append('evaluation_stopped')
    if (failed_since is not None and now-failed_since>=parameters.delivery_failure_minutes*60
            and failed_attempts>=parameters.delivery_failure_attempts):
        reasons.append('persistent_delivery_failure')
    return _watchdog_result('alert' if reasons else 'ok', reasons=reasons, severity='P1' if reasons else None,
                  delivery_path='independent_watchdog', channel=PRODUCTION_CHANNEL)
