"""Offline replay record shapes; all values remain ordinary dictionaries."""
from typing import TYPE_CHECKING, Literal, NotRequired, TypedDict

if TYPE_CHECKING:
    from collections.abc import Mapping
    from monitor.core.detectors import (CalibrationFreeze, DetectorState, MeasurementFields,
                                       OrderOutageFields, PooledFields, WatchdogFields)
    from monitor.core.incidents import Action, Detector, Direction, IncidentItem, LifecycleEvent

    type Number = int | float
    type Outcome = Literal['pass', 'fail', 'unevaluable']

    class HealthData(TypedDict):
        health: dict[int, dict[str, int]]

    class ReplayData(HealthData):
        hourly: dict[int, dict[str, int]]
        ingestion: dict[int, dict[str, Number]]
        diagnostics: dict[int, dict[str, object]]

    class DecisionFields(MeasurementFields, OrderOutageFields, WatchdogFields, PooledFields):
        direction: NotRequired[Direction | None]
        cohort: NotRequired[Number]
        converted: NotRequired[Number]
        rate: NotRequired[float | None]
        phi: NotRequired[Number | None]
        baseline_state: NotRequired[DetectorState]
        expected: NotRequired[Number | None]
        raw_z: NotRequired[float | None]
        calibration_eligible: NotRequired[bool]
        z: NotRequired[float]
        relative: NotRequired[float]
        unfiltered: NotRequired[dict[str, Number]]
        numerator_availability: NotRequired[str]
        visitors: NotRequired[Number]
        ratio: NotRequired[float]
        diagnostics: NotRequired[dict[str, object]]

    class DecisionValues(DecisionFields):
        state: NotRequired[DetectorState]

    class CheckMetadata(TypedDict):
        tick: int
        detector: Detector
        state: DetectorState

    # A five-minute health check has no ISO time field in the saved run.
    class HealthCheck(DecisionFields, CheckMetadata):
        pass

    class TimedHealthCheck(HealthCheck):
        time: str

    class HourlyMetadata(CheckMetadata):
        time: str
        mode: str
        mode_label: str
        disruption: str | None
        baseline_disruptions: list[dict[str, str]]

    # DecisionValues.state is optional, so metadata supplies the required field.
    class HourlyCheck(DecisionFields, HourlyMetadata):
        pass

    class HealthAlert(HealthCheck):
        time: str
        incident_id: str | None

    class HourlyAlert(HourlyCheck):
        incident_id: str | None

    type Alert = HealthAlert | HourlyAlert
    type Check = HealthCheck | HourlyCheck

    class ParameterEntry(TypedDict):
        value: object
        status: str

    class RunResult(TypedDict):
        mode: str
        bootstrap: bool
        parameters: Mapping[str, Mapping[str, object]]
        min_days: int
        phi_by_day: dict[str, Number | None]
        freezes: list[CalibrationFreeze]
        checks: list[HourlyCheck]
        health_checks: list[HealthCheck]
        measurement_ticks: dict[int, bool]
        state_counts: dict[str, dict[DetectorState, int]]
        alerts: list[Alert]
        incidents: list[IncidentItem]
        # These monitor events and their breaches retain integer tick times.
        intended_notifications: list[LifecycleEvent]

    class SimulationCheck(DecisionFields):
        state: DetectorState
        time: NotRequired[str]
        delay_minutes: NotRequired[float]
        seconds_after_last_evaluation: NotRequired[int]
        seconds_since_first_failure: NotRequired[int]

    class SimulationRecord(DecisionValues):
        result: Outcome
        day: NotRequired[str]
        case: NotRequired[str]
        synthetic: NotRequired[bool]
        last_order: NotRequired[str]
        dropped: NotRequired[str]
        first_alert: NotRequired[SimulationCheck | None]
        checks: NotRequired[list[SimulationCheck]]
        condition: NotRequired[str]
        stale_minutes: NotRequired[int]
        at_seconds: NotRequired[int]

    class Simulations(TypedDict):
        zero_orders: list[SimulationRecord]
        watchdog: list[SimulationRecord]
        source_staleness: list[SimulationRecord]

    class CompactFirst(DecisionValues):
        time: NotRequired[str | None]

    class TimedBreach(DecisionFields):
        time: str
        state: DetectorState
        detector: Detector
        tick: NotRequired[int]
        mode: NotRequired[str]
        mode_label: NotRequired[str]
        disruption: NotRequired[str | None]
        baseline_disruptions: NotRequired[list[dict[str, str]]]

    class AcceptanceFields(TypedDict):
        case: str
        mode: str
        detector: Detector
        result: Outcome
        expected: NotRequired[str | None]
        states: NotRequired[dict[DetectorState, int]]
        incident_ids: NotRequired[list[str]]
        reason: NotRequired[str]
        breaches: NotRequired[int]
        baseline_states: NotRequired[dict[DetectorState | None, int]]
        evaluated_checks: NotRequired[int]
        traffic_attached: NotRequired[bool]
        synthetic: NotRequired[bool]
        details: NotRequired[SimulationRecord]
        simulation_reference: NotRequired[str]

    class AcceptanceEntry(AcceptanceFields):
        first: NotRequired[HourlyCheck | TimedHealthCheck | TimedBreach | None]

    class CompactAcceptanceEntry(AcceptanceFields):
        first: NotRequired[CompactFirst | None]

    class NumericPeak(TypedDict):
        min: Number
        max: Number

    class AlertRun(TypedDict):
        detector: Detector
        incident_id: str | None
        direction: Direction | None
        severity: Literal['P1', 'P2'] | None
        state: DetectorState
        first_tick: str
        last_tick: str
        count: int
        cadence_seconds: int
        reasons: list[str]
        first_values: DecisionValues
        last_values: DecisionValues
        peak_values: dict[str, NumericPeak]

    class IncidentBrief(TypedDict):
        id: str
        mode: str
        detector: Detector
        detectors: list[Detector]
        direction: Direction | None
        start: str
        last_breach: str
        severity: Literal['P1', 'P2']
        state: Literal['open', 'recovered']
        channel: str
        last_cvr_breach: NotRequired[str]
        recovered: NotRequired[str]
        breach_count: int
        lifecycle_action_counts: dict[Action, int]

    class ReportLifecycle(TypedDict):
        detector: Detector
        action: Action
        severity: Literal['P1', 'P2']
        state: DetectorState
        incident_id: str
        time: str
        values: DecisionValues

    class IncidentSummary(IncidentBrief):
        first_values: DecisionValues | None
        last_values: DecisionValues | None
        lifecycle: list[ReportLifecycle]

    class CompactRun(TypedDict):
        mode: str
        bootstrap: bool
        min_days: int
        freezes: list[CalibrationFreeze]
        state_counts: dict[str, dict[DetectorState, int]]
        held_cvr: int
        alert_counts: dict[Detector, int]
        alert_runs: list[AlertRun]
        incidents: list[IncidentSummary]

    class SensitivitySummary(TypedDict):
        mode: str
        bootstrap: bool
        min_days: int
        freezes: list[CalibrationFreeze]
        state_counts: dict[str, dict[DetectorState, int]]
        held_cvr: int
        changed_cvr_holds_count: int
        changed_cvr_holds_bounds: list[str]
        alert_counts: dict[Detector, int]
        alert_runs: list[dict[str, object]]
        cvr_alert_runs: list[AlertRun]
        incidents: list[IncidentBrief]
        detail_files: NotRequired[list[str]]
        acceptance: NotRequired[list[CompactAcceptanceEntry]]

    class IncidentReview(TypedDict):
        mode: str
        incident_id: str
        time: str
        assessment: str
        reason: str
        next_check: str

    class ExtractEntry(TypedDict):
        day: str
        kind: str
        delay_minutes: int
        rows: int
        expected_instants: int
        complete: bool
        project: int
        query_sha256: str
        data_sha256: str
        extraction_date: str
        availability: str

    class CaptureInput(TypedDict):
        tick: int
        orders_3h: Number | None
        matched_orders_3h: Number | None
        capture_state: str

    class CaptureCheck(TypedDict):
        tick: int
        time: str
        orders: Number | None
        matched: Number | None
        ratio: float | None
        bound: float | None
        available: bool
        fires: bool
        severity: Literal['P1', 'P2'] | None
        score: float | None

    class CaptureEpisode(TypedDict):
        start: CaptureCheck
        end: CaptureCheck
        peak: CaptureCheck
        ticks: int
        p1_ticks: int

    class CaptureSummary(TypedDict):
        first: str
        last: str
        total_ticks: int
        unavailable_ticks: int
        zero_order_ticks: int
        episode_count: int
        firing_ticks: int
        p1_ticks: int
        overnight_ticks: int
        overnight_firing_ticks: int
        episodes: list[CaptureEpisode]

    class MeasurementEpisode(TypedDict):
        start: str
        last_breach: str
        recovery: str | None
        severity: Literal['P1', 'P2']

    class EngineSummary(TypedDict):
        measurement_episodes: list[MeasurementEpisode]
        alert_ticks: int
        held_ticks: int
        cvr_held_checks: int

    class DefectSummary(TypedDict):
        first: CaptureCheck | None
        minutes_from_day_start: float | None
        daytime: CaptureCheck
        left_censored: bool

    class TypicalPair(TypedDict):
        orders: int
        matched: int
        ratio: float
        lower90: float | None
        lower95: float | None
        lower99: float | None
        upper95: float

    class BinomialWindow(TypedDict):
        variant: str
        orders: int
        largest_firing_matched: int | None
        largest_firing_ratio: float | None
        probabilities: dict[str, float]

    class MatchRateReport(TypedDict):
        adopted_variant: str
        variants: dict[str, dict[str, object]]
        datasets: dict[str, dict[str, CaptureSummary]]
        engine: dict[str, dict[str, EngineSummary]]
        cases: dict[str, dict[str, dict[str, CaptureCheck]]]
        defect: dict[str, dict[str, DefectSummary]]
        live_sha256: str
        typical_pairs: NotRequired[list[TypicalPair]]
        binomial_window_probabilities: NotRequired[list[BinomialWindow]]

    class SettingsCounts(TypedDict):
        held_cvr: int
        incidents: int
        measurement_incidents: int
        measurement_held_ticks: int

    class SettingsComparison(TypedDict):
        before: SettingsCounts
        after: SettingsCounts

    type SettingsReview = dict[str, dict[str, SettingsComparison]]

    class MeasurementSensitivity(TypedDict):
        parameters: Mapping[str, Mapping[str, object]]
        modes: dict[str, SensitivitySummary]

    class ReplaySensitivity(TypedDict):
        bootstrap_off: dict[str, SensitivitySummary]
        availability_delay_minutes: dict[str, dict[str, SensitivitySummary]]
        measurement_sensitivity: dict[str, MeasurementSensitivity]
        six_day_counterfactual: dict[str, SensitivitySummary]

    class NumeratorComparison(TypedDict):
        time: str
        cohort: int
        converted_any: int
        converted_eg: int
        difference: int
        protection_diff: int

    class NumeratorSummary(TypedDict):
        detail_file: str
        checks: int
        difference_check_memberships: int
        max_per_check_difference: int

    class ExtractCompleteness(TypedDict):
        day: str
        complete: bool
        extracts: int
        expected_extracts: int
        rows: int

    class LagIncident(TypedDict):
        start: str
        detectors: list[Detector]
        severity: Literal['P1', 'P2']
        recovered: NotRequired[str]

    class LagCounts(TypedDict):
        held_cvr: int
        measurement_held_ticks: int
        incidents: list[LagIncident]

    class LagBaseline(TypedDict):
        rule: str
        source_evidence_bytes: int
        source_evidence_sha256: str
        delays: dict[str, dict[str, LagCounts]]

    class SeverityChange(TypedDict):
        start: str
        before: Literal['P1', 'P2']
        after: Literal['P1', 'P2']

    class LagComparison(TypedDict):
        before: LagCounts
        after: LagCounts
        removed: list[LagIncident]
        added: list[LagIncident]
        severity_changes: list[SeverityChange]

    class LagReview(TypedDict):
        previous_rule: str
        previous_evidence_bytes: int
        previous_evidence_sha256: str
        delays: dict[str, dict[str, LagComparison]]

    class ReplayReport(TypedDict):
        title: str
        project: int
        timezone: str
        status: str
        assumptions: list[str]
        extraction_completeness: list[ExtractCompleteness]
        validation: dict[str, list[dict[str, str | None]]]
        parameters: Mapping[str, Mapping[str, object]]
        modes: dict[str, CompactRun]
        acceptance: list[CompactAcceptanceEntry]
        sensitivity: ReplaySensitivity
        simulations: Simulations
        numerator_comparison: NumeratorSummary
        lag_rule_review: LagReview
        adopted_settings_review: SettingsReview
        detail_files: dict[str, str]
        actionability_review: list[IncidentReview]
        purchaser_protection_difference_total_check_memberships: int
        open_decisions: list[str]
