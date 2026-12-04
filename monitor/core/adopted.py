"""Adopted detector parameters, independent of checkpoint and detector code."""
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Adopted:
    """Adopted values; capture amended September 30, 2026."""
    linkage_min: float = .70
    linkage_buyers: int = 10
    source_stale_minutes: int = 10
    latency_min_deliveries: int = 5
    pageview_expected_min: int = 200
    capture_p1_orders: int = 20
    recovery_ticks: int = 3
    delivery_failure_minutes: int = 15
    delivery_failure_attempts: int = 3
    # Ratio and lower-bound modes remain available for historical comparisons.
    capture_rule: str = 'wilson_upper'
    capture_confidence: float = .90
    capture_floor: float = .75

    def __post_init__(self) -> None:
        if self.capture_rule not in ('ratio', 'wilson_lower', 'wilson_upper'):
            raise ValueError('unknown capture rule')
        if not .5 < self.capture_confidence < 1:
            raise ValueError('one-sided confidence must be between .5 and 1')
        if not 0 < self.capture_floor < 1:
            raise ValueError('capture floor must be between 0 and 1')

    def report(self) -> dict[str, dict[str, object]]:
        capture_parameters = ('capture_rule', 'capture_confidence', 'capture_floor')
        adopted_capture = (self.capture_rule, self.capture_confidence, self.capture_floor) == (
            'wilson_upper', .90, .75)
        values: dict[str, object] = asdict(self)
        return {k: {'value': v, 'status': 'EXPERIMENTAL'
                    if k in capture_parameters and not adopted_capture else 'ADOPTED'}
                for k, v in values.items()}


# Preserve CPython keyword-expansion errors and the legacy public class reference.
Adopted.__module__ = "monitor.core.detectors"
