"""Record shapes shared by checkpoint serialization and the pure core."""
from collections.abc import Mapping
from typing import TYPE_CHECKING, Literal, NotRequired, TypedDict

if TYPE_CHECKING:
    from datetime import datetime
    from ..http import ReadFailureEntry


type DetectorState = Literal['ok', 'watch', 'alert', 'held', 'insufficient_history',
                             'insufficient_calibration', 'insufficient_volume', 'missing_data']


class ResultFields(TypedDict):
    reason: NotRequired[str]
    reasons: NotRequired[list[str]]
    severity: NotRequired[Literal['P1', 'P2'] | None]
    metric_revision: NotRequired[str]


class HourlyResultFields(TypedDict):
    reconstructed: NotRequired[bool]
    # Replay mutates hourly result records before rendering.
    time: NotRequired[str]
    tick: NotRequired[int]
    mode: NotRequired[str]
    mode_label: NotRequired[str]
    disruption: NotRequired[str | None]
    baseline_disruptions: NotRequired[list[dict[str, str]]]
    diagnostics: NotRequired[dict[str, object]]


class Result(ResultFields):
    state: DetectorState


class PooledFields(TypedDict):
    baseline_days: NotRequired[int]
    short_history: NotRequired[bool]
    p0: NotRequired[float | None]


class PooledResult(TypedDict):
    state: Literal['ok', 'insufficient_history']
    baseline_days: int
    short_history: NotRequired[bool]
    p0: float | None


class CvrFields(ResultFields, HourlyResultFields, PooledFields):
    cohort: NotRequired[int | float]
    converted: NotRequired[int | float]
    rate: NotRequired[float | None]
    phi: NotRequired[int | float | None]
    baseline_state: NotRequired[DetectorState]
    expected: NotRequired[float | None]
    raw_z: NotRequired[float | None]
    calibration_eligible: NotRequired[bool]
    z: NotRequired[float]
    relative: NotRequired[float]
    direction: NotRequired[Literal['low', 'high']]
    unfiltered: NotRequired[dict[str, int | float]]
    numerator_availability: NotRequired[str]


class CvrResult(Result, CvrFields):
    pass


class TrafficFields(ResultFields, HourlyResultFields):
    visitors: NotRequired[int | float]
    expected: NotRequired[int | float]
    ratio: NotRequired[float]
    direction: NotRequired[Literal['surge', 'collapse'] | None]


class TrafficResult(Result, TrafficFields):
    pass


class OrderOutageFields(ResultFields):
    cart_people_60m: NotRequired[int | float]
    orders_60m: NotRequired[int | float]
    definition: NotRequired[str]
    holds_cvr: NotRequired[bool]


class OrderOutageResult(Result, OrderOutageFields):
    pass


class LatencyEvidence(TypedDict):
    state: Literal['available', 'unavailable']
    deliveries: int | float
    median_lag_seconds: int | float | None


class MeasurementValues(TypedDict):
    reasons: NotRequired[list[str]]
    ingestion: NotRequired[Mapping[str, int | float] | None]
    latency_evidence: NotRequired[dict[str, LatencyEvidence]]
    capture: NotRequired[float | None]
    capture_state: NotRequired[Literal['available', 'unavailable']]
    orders_3h: NotRequired[int | float]
    matched_orders_3h: NotRequired[int | float]
    buyers_3h: NotRequired[int | float]
    linkage: NotRequired[float | None]
    pageviews_30m: NotRequired[int | float]
    pageviews_expected: NotRequired[int | float | None]
    source_health_provenance: NotRequired[str]
    capture_rule: NotRequired[str]
    capture_bound: NotRequired[float | None]
    capture_confidence: NotRequired[float]
    capture_floor: NotRequired[float]


class MeasurementFields(ResultFields, MeasurementValues):
    holds_cvr: NotRequired[bool]
    healthy_ticks: NotRequired[int]
    source_failure_checks: NotRequired[int]
    notification_pending: NotRequired[bool]
    read_failures: NotRequired["list[ReadFailureEntry]"]
    failed_reads: NotRequired[list[str]]


class MeasurementResult(Result, MeasurementFields):
    pass


class MonitorReadFields(ResultFields):
    checks: NotRequired[int]
    nontransient: NotRequired[bool]
    held_hourly: NotRequired[int]
    healthy_checks: NotRequired[int]
    read_failures: NotRequired["list[ReadFailureEntry]"]
    failed_reads: NotRequired[list[str]]
    visitor_events_normal: NotRequired[bool]


class MonitorReadResult(Result, MonitorReadFields):
    pass


class WatchdogFields(ResultFields):
    delivery_path: NotRequired[str]
    channel: NotRequired[str]


class WatchdogResult(Result, WatchdogFields):
    pass


type CalibrationRecord = tuple[datetime, int | float | None]
type FreezeAction = Literal['carry_forward', 'insufficient_calibration', 'bootstrap', 'weekly_freeze']


class CalibrationFreeze(TypedDict):
    time: str
    phi: int | float | None
    eligible_z: int
    action: FreezeAction


type Detector = Literal['cvr', 'traffic', 'measurement', 'order_outage', 'watchdog', 'monitor_read']
type Direction = Literal['low', 'high', 'surge', 'collapse']
type IncidentValue = CvrResult | TrafficResult | MeasurementResult | OrderOutageResult | WatchdogResult | MonitorReadResult
type Action = Literal['initial', 'attach', 'escalation', 'thread_update', 'recovery']


class Breach(MeasurementFields, OrderOutageFields, WatchdogFields, PooledFields, MonitorReadFields):
    # Hourly result `time` is text; the copied breach overwrites it with a tick.
    time: int
    detector: Detector
    state: DetectorState
    direction: NotRequired[Direction | None]
    z: NotRequired[float]
    cohort: NotRequired[int | float]
    converted: NotRequired[int | float]
    rate: NotRequired[float | None]
    phi: NotRequired[int | float | None]
    baseline_state: NotRequired[DetectorState]
    expected: NotRequired[int | float | None]
    raw_z: NotRequired[float | None]
    calibration_eligible: NotRequired[bool]
    relative: NotRequired[float]
    unfiltered: NotRequired[dict[str, int | float]]
    numerator_availability: NotRequired[str]
    visitors: NotRequired[int | float]
    ratio: NotRequired[float]
    reconstructed: NotRequired[bool]
    tick: NotRequired[int]
    mode: NotRequired[str]
    mode_label: NotRequired[str]
    disruption: NotRequired[str | None]
    baseline_disruptions: NotRequired[list[dict[str, str]]]
    diagnostics: NotRequired[dict[str, object]]


class LifecycleEvent(TypedDict):
    time: int
    detector: Detector
    action: Action
    severity: Literal['P1', 'P2'] | None
    state: "DetectorState"
    # The runner can recreate an expired initial notification from the last breach.
    values: "IncidentValue | Breach"
    incident_id: str


class IncidentItemFields(TypedDict):
    id: str
    mode: str
    detectors: list[Detector]
    direction: Direction | None
    start: int
    last_breach: int
    state: Literal['open', 'recovered']
    channel: str
    breaches: "list[Breach]"
    lifecycle: list[LifecycleEvent]
    last_cvr_breach: NotRequired[int]
    recovered: NotRequired[int]


class PriorityIncidentItem(IncidentItemFields):
    detector: Literal['cvr', 'traffic', 'measurement', 'order_outage', 'watchdog']
    severity: Literal['P1', 'P2']


class MonitorReadIncidentItem(IncidentItemFields):
    detector: Literal['monitor_read']
    severity: None


type IncidentItem = PriorityIncidentItem | MonitorReadIncidentItem



EncodedDatetime = TypedDict('EncodedDatetime', {
    '$datetime': str, 'zone': str | None, 'fold': int,
})
EncodedCalibrationRecord = TypedDict('EncodedCalibrationRecord', {
    '$tuple': list[EncodedDatetime | int | float | None],
})


class CalibrationData(TypedDict):
    bootstrap: bool
    phi: int | float | None
    records: list[EncodedCalibrationRecord]
    freezes: "list[CalibrationFreeze]"
    bootstrap_used: bool
    regular_freeze_seen: bool


class CalibrationState(TypedDict):
    version: int
    type: str
    data: CalibrationData


# The store reads only calibration freezes; other checkpoint fields are serialized verbatim.
class CommitState(TypedDict):
    calibration: "CalibrationState"


class EncodedState(TypedDict):
    # These envelope fields are constructed directly; encode does not certify data's schema.
    version: int
    type: str
    data: object


class RunnerCheckpoint(TypedDict):
    # initial() constructs this wrapper from encoded core instances, without schema validation.
    version: int
    measurement: EncodedState
    calibration: EncodedState
    incidents: EncodedState
    monitor_read: NotRequired[EncodedState]
    last_midnight: str | None
    seq: int


class LoadedRunnerCheckpoint(TypedDict):
    # The version check establishes no schema for the remaining database JSON.
    version: object
    measurement: NotRequired[object]
    calibration: NotRequired[object]
    incidents: NotRequired[object]
    monitor_read: NotRequired[object]
    last_midnight: NotRequired[object]
    seq: NotRequired[object]

