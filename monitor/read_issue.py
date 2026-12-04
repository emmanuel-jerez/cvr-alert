"""Runtime-only read episodes; replay's measurement detector keeps its contract."""
from typing import TYPE_CHECKING
from .core.state import Stateful
from .http import transient_read

if TYPE_CHECKING:
    from .sources import Snapshot
    from .core.checkpoint_types import MeasurementResult, MonitorReadResult


def complete_evaluation(snapshot: "Snapshot") -> bool:
    return (not snapshot.failed_reads and snapshot.health is not None
            and snapshot.ingestion is not None and snapshot.source is not None)


class MonitorRead(Stateful):
    # Old checkpoints have no episode; restoration bypasses __init__.
    checks: int = 0
    nontransient: bool = False
    held_hourly: int = 0
    healthy_checks: int = 0
    active: bool = False
    last_tick: int | None = None
    reason: str = 'posthog_read_transient'

    def evaluate(self, snapshot: "Snapshot", measurement: "MeasurementResult", tick: int,
                 live_hourly_held: bool | None, independent_measurement: bool) -> "MonitorReadResult":
        complete=complete_evaluation(snapshot)
        if self.last_tick is None or tick>self.last_tick:
            if self.last_tick is not None and tick-self.last_tick>300:self.healthy_checks=0
            if independent_measurement:self.held_hourly=0
            if live_hourly_held is not None:
                self.held_hourly=self.held_hourly+1 if live_hourly_held else 0
            if not complete:
                final=[entry for entry in snapshot.read_failures
                       if not entry['recovered'] and entry['query_kind']!='diagnostics']
                transient=bool(final) and all(
                    entry['detail_code']=='source_budget' or
                    (entry['provider']=='source' and entry['query_kind']=='snapshot') or
                    (entry['provider']=='posthog' and entry['error_class']=='DeliveryFailure'
                     and transient_read(entry['transport_kind'],entry['http_status'])) for entry in final)
                self.checks=min(6,self.checks+1)
                self.nontransient=self.nontransient or not transient
                self.healthy_checks=0
            else:
                self.checks=0;self.nontransient=False
                self.healthy_checks=min(3,self.healthy_checks+1)
            if self.held_hourly>=2:
                self.active=True;self.reason='cvr_checks_paused'
            elif self.checks>=2 and self.nontransient:
                self.active=True;self.reason='read_nontransient'
            elif self.checks>=6:
                self.active=True;self.reason='posthog_read_transient'
            if self.healthy_checks>=3:
                if self.active and self.held_hourly>0:self.held_hourly=0
                self.active=False
            self.last_tick=tick
        state='alert' if self.active and not complete else 'ok' if self.healthy_checks>=3 else 'held'
        # The second held hourly check can itself open an incident, even if its
        # reads completed but the source-only measurement hold has not cleared.
        if self.active and self.held_hourly>=2 and self.healthy_checks<3:state='alert'
        evidence=measurement.get('latency_evidence',{}).get('pageview')
        normal=(snapshot.ingestion is not None and evidence is not None and evidence['state']=='available'
                and 'pageview_ingestion_source_lag' not in measurement.get('reasons',[])
                and not any(not entry['recovered'] and entry['provider']=='posthog' and entry['query_kind']=='ingestion'
                            for entry in snapshot.read_failures)
                and 'posthog:ingestion' not in snapshot.failed_reads)
        return {'state':state,'severity':None,'reasons':[self.reason] if self.active else [], 'checks':self.checks,
                'nontransient':self.nontransient,'held_hourly':self.held_hourly,'healthy_checks':self.healthy_checks,
                'read_failures':snapshot.read_failures,'failed_reads':snapshot.failed_reads,
                'visitor_events_normal':normal}
