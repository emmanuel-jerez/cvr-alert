"""One chronological coordinator; scheduled event cutoffs and real poll clocks are separate."""
from dataclasses import dataclass, asdict
from typing import TYPE_CHECKING, Literal, NotRequired, TypedDict
from datetime import datetime, timedelta
import os
import operator
import time
import uuid
from .core.detectors import Calibration, Measurement, SourceHealth, cvr, order_outage, traffic, result
from .core.incidents import Incidents
from .core.state import restore_runner_checkpoint
from .core.timegrid import PT, midnight
from .schedule import history_slots as history_slots, schedule as schedule
from .store import Conflict, is_runner_checkpoint
from .outbox import drain
from .http import DeliveryFailure
from .read_issue import MonitorRead, complete_evaluation
from .routing import CHANNEL
from .ports import has_begin, has_historical, source_current_tick, source_metric_revision, source_read_failures

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from .ports import AggregateSource, HistoricalSource, Notifier, Store, Watchdog
    from .sources import NumericRow, Snapshot
    from .store import NotificationRow, RunnerCheckpoint
    from .core.checkpoint_types import LoadedRunnerCheckpoint
    from .core.detectors import CvrResult, MeasurementResult, OrderOutageResult, TrafficResult
    from .core.incidents import Breach, Detector, IncidentValue, LifecycleEvent

    type CheckRecord = tuple[int, Detector, IncidentValue | dict[str, object]]

    class LockedRun(TypedDict):
        state: Literal['locked']

    class DuplicateRun(TypedDict):
        state: Literal['duplicate']
        tick: int

    class CommittedRun(TypedDict):
        state: Literal['committed']
        tick: int
        checks: list[CheckRecord]
        notifications: int

    type RunResult = LockedRun | DuplicateRun | CommittedRun

    class NotificationIntent(LifecycleEvent):
        seq: object  # Checkpoint sequence values are not validated before incrementing.
        mode: str
        context: dict[str, object]
        late: bool
        incident_start: int
        previous: "Breach | dict[str, object]"
        key: NotRequired[str]


@dataclass
class Services:
    store: "Store"
    source: "AggregateSource"
    notifier: "Notifier"
    watchdog: "Watchdog"
    namespace: str='dry-run:strict'
    mode: str='strict'
    min_days: int=7
    phi_override: float | None=None
    live: bool=False
    before_commit: "Callable[[], None] | None"=None


def initial(mode: str) -> "RunnerCheckpoint":
    return {'version':1,'measurement':Measurement().to_state(),'calibration':Calibration().to_state(),
            'incidents':Incidents(mode,CHANNEL).to_state(),'last_midnight':None,'seq':0,
            'monitor_read':MonitorRead().to_state()}


def read(source: "AggregateSource", tick: int, hourly: bool=False) -> "Snapshot":
    from .http import ReadFailure, DeliveryFailure
    from .sources import Snapshot
    try:return source.snapshot(tick,hourly)
    except (ReadFailure,DeliveryFailure):
        return Snapshot(source=SourceHealth(0,False,False,0,False,'failed read'),capture_available=False,
                        failed_reads=['source:snapshot'],
                        read_failures=list(source_read_failures(source)) if tick==source_current_tick(source) else [])  # pyright: ignore[reportUnknownArgumentType, reportArgumentType]  unchecked source read_failures attribute value; list keeps its native failure


def measurement_check(detector: Measurement, snapshot: "Snapshot", tick: int, now: int,
                      history: "Sequence[int | float | None]") -> "MeasurementResult":
    was_active=detector.active
    # Older checkpoints cannot prove a hold was source-only; retain normal recovery.
    source_only_hold=was_active and detector.source_only_hold
    source=snapshot.source
    complete=snapshot.health is not None and snapshot.ingestion is not None and source is not None
    failed=bool(snapshot.failed_reads) or not complete
    value: "MeasurementResult | None"=None
    # Health rules do not require ingestion; missing ingestion means unavailable lag evidence.
    if snapshot.health is not None and source is not None and (not failed or snapshot.capture_available):
        # ingestion_success historically summarizes all required aggregate reads. Explicit
        # failed_reads now owns that failure; a successful ingestion probe can still be stale.
        ingestion_ok=source.ingestion_success or any(r.startswith('posthog:') for r in snapshot.failed_reads)
        checked=SourceHealth(source.order_poll_at,source.order_poll_success,
                             source.pagination_complete,source.ingestion_probe_at,ingestion_ok,source.provenance)
        failures=checked.failures(now,detector.parameters.source_stale_minutes)
        checked=SourceHealth(checked.order_poll_at,checked.order_poll_success and 'order_source_unavailable' not in failures,
                             checked.pagination_complete,checked.ingestion_probe_at,
                             checked.ingestion_success and 'event_ingestion_source_unavailable' not in failures,checked.provenance)
        value=detector.evaluate(snapshot.health,checked,tick,snapshot.capture_available,history,snapshot.ingestion)
        if not snapshot.capture_available:
            value['reasons']=[r.replace('capture_unavailable_order_id_defect','capture_unavailable_read') for r in value.get('reasons',[])]
        if not failed:
            detector.source_failure_checks=0;detector.source_failure_tick=None
            if source_only_hold and not value.get('reasons') and value['state'] in ('held','ok'):
                detector.active=False;detector.severity=None
                value.update(state='ok',holds_cvr=False,severity=None)
            detector.source_only_hold=False
            value['read_failures']=snapshot.read_failures
            value['failed_reads']=snapshot.failed_reads
            return value
    elif snapshot.ingestion is not None:
        # Lag is independently usable even when the health/order read failed. The gate
        # below owns lifecycle updates for this partial-input evaluation.
        reasons,latency_evidence=detector.ingestion_lag(snapshot.ingestion)
        value={'state':'alert' if reasons else 'held','severity':'P1' if reasons else None,
               'reasons':reasons,'ingestion':snapshot.ingestion,'latency_evidence':latency_evidence,
               'capture_state':'unavailable','source_health_provenance':'failed or incomplete health read'}
    # Every remaining path has an explicit read failure or an incomplete snapshot.
    # Missing ticks do not prove source recovery; only an actual complete check resets this.
    previous=detector.source_failure_tick
    count=detector.source_failure_checks
    if previous is None or tick>previous:count=min(2,count+1)
    detector.source_failure_tick=tick;detector.source_failure_checks=count
    if value is None:
        value={'state':'held','capture_state':'unavailable',
               'source_health_provenance':'failed or incomplete current read'}
    # Eligibility lasts for the entire hold: an independent breach or confirmed
    # source failure permanently restores three-check recovery for this episode.
    detector.source_only_hold=count<2 and value['state']!='alert' and (not was_active or source_only_hold)
    if value['state']!='alert':
        value.update(state='held',severity=None,reasons=[])
    elif count>=2 and 'reasons' not in value:
        raise KeyError('reasons')
    # An independent breach still alerts immediately at its own severity.
    detector.active=True
    if 'severity' not in value:
        raise KeyError('severity')
    detector.severity=value['severity'];detector.healthy_ticks=0;detector.last_tick=tick
    value.update(holds_cvr=True,healthy_ticks=0,notification_pending=count<2,source_failure_checks=count)
    value['read_failures']=snapshot.read_failures
    value['failed_reads']=snapshot.failed_reads
    return value


def history_read(source: "AggregateSource | HistoricalSource", tick: int, hourly: bool) -> "Snapshot":
    from .http import ReadFailure, DeliveryFailure
    from .sources import Snapshot
    try:
        return source.historical(tick,hourly) if has_historical(source) else read(source,tick,hourly)  # pyright: ignore[reportArgumentType]  checker cannot narrow the historical capability's false branch without TypeIs, which section 6 bans
    except (ReadFailure,DeliveryFailure):
        return Snapshot()


def past(source: "AggregateSource | HistoricalSource", tick: int, count: int,
         kind: str) -> "list[NumericRow | None]":
    rows: "list[NumericRow | None]"=[]
    for slot in history_slots(tick,count):
        if slot is None:
            rows.append(None);continue
        snap=history_read(source,slot,kind=='hourly')
        rows.append(snap.hourly if kind=='hourly' else snap.health)
    return rows


def compact_incidents(incidents: Incidents) -> None:
    # Lifecycle history is durable in outbox/run_log; core needs only last breaches.
    incidents.events=[]
    for item in incidents.items:
        item['lifecycle']=[]
        by_detector={b['detector']:b for b in item['breaches']}
        item['breaches']=list(by_detector.values())


# Native operations apply only to unchecked notification JSON, never typed rows.
_late: "Callable[..., object]" = operator.methodcaller('get', 'late', False)
_item: "Callable[..., object]" = operator.getitem
_subtract: "Callable[..., object]" = operator.sub
_greater: "Callable[..., object]" = operator.gt


def json_entry_late(row: "NotificationRow", tick: int) -> object:
    # Late when flagged at evaluation, or still unsent more than two hours after its breach.
    import json
    loads: "Callable[..., object]"=json.loads
    payload=loads(row['payload'])
    return _late(payload) or (row['status']=='pending' and _greater(_subtract(tick,_item(payload,'time')),7200))


def run(now: datetime | int | float, services: Services | None=None,
        started: float | None=None) -> "RunResult":
    # The run budget counts from handler entry, so cold start and the database connect are included.
    start=started if started is not None else time.monotonic()
    owned=services is None
    services=services or configured()
    s=services; now=int(now.timestamp()) if isinstance(now,datetime) else int(now)
    tick=now//300*300; holder=uuid.uuid4().hex
    from .sources import LiveSource
    from .warmup import summary, warmup, emit_summary
    warming=isinstance(s.source,LiveSource) and s.source.store is not None
    warmup_summary=summary('not_committed') if warming else None
    acquired=False
    try:
        if not s.store.acquire(holder):
            if warming:warmup_summary=summary('locked')
            return {'state':'locked'}
        acquired=True
        version,last,state=s.store.load(s.namespace)
        if last is not None and tick<=last:
            drain(s.store,s.notifier,s.watchdog,now,s.live,start+225,wall(s))
            if warming:warmup_summary=summary('duplicate')
            return {'state':'duplicate','tick':tick}
        if isinstance(s.source,LiveSource):s.source.begin(now,deadline=start+150)
        elif has_begin(s.source):s.source.begin(now)
        if state:
            if not is_runner_checkpoint(state):raise ValueError('unsupported runner state')
        else:
            state=initial(s.mode)
            if state.get('version')!=1:raise ValueError('unsupported runner state')
        m,cal,incidents,state=restore_runner_checkpoint(state,Measurement,Calibration,Incidents)
        read_state=state.get('monitor_read')
        monitor_read=MonitorRead.from_state(read_state) if read_state is not None else MonitorRead()
        records: "list[CheckRecord]"=[]; contexts: dict[int, dict[str, object]]={}
        metric_revision=source_metric_revision(s.source)
        incidents.channel=CHANNEL
        previous=last if last is not None else tick-300
        due=schedule(previous,tick); recent=due[-6:]
        for missing in range(previous+300,tick,300):
            for name in ('measurement','order_outage','monitor_read'):
                records.append((missing,name,result('missing_data',reason='missed_cron',holds_cvr=True,
                                                    **(dict(read_failures=[]) if name=='measurement' else {}))))
        if tick-previous>300:m.healthy_ticks=0;m.last_tick=None
        current=read(s.source,tick, tick in recent)
        ph=[r['pageviews_30m'] if r else None for r in past(s.source,tick,7,'health')]
        mv=measurement_check(m,current,tick,now,ph)
        ov: "OrderOutageResult"=order_outage(current.health,current.source,tick)
        if current.source and current.source.failures(now,10):
            ov={'state':'missing_data','reason':'source_not_complete_and_fresh'}
        current_checks: "tuple[tuple[Detector, IncidentValue], ...]"=(('measurement',mv),('order_outage',ov))
        for name,value in current_checks:
            records.append((tick,name,value));_ = incidents.evaluate(name,tick,value,datetime.fromtimestamp(tick,PT))
        contexts[tick]=dict(health=current.health,measurement=mv,diagnostics=current.diagnostics,
                            source=asdict(current.source) if current.source else {},observed_at=now)
        independent_measurement=any(i['state']=='open' and i['detector']=='measurement'
                                    and any(b.get('reasons')!=['source_unavailable'] for b in i['breaches'])
                                    for i in incidents.items)
        live_hourly_held: bool | None=None
        for at_tick in due:
            at=datetime.fromtimestamp(at_tick,PT)
            if at_tick not in recent:
                for name in ('cvr','traffic'):
                    missed: "CvrResult | TrafficResult"={'state':'missing_data','reason':'outside_six_hourly_catchup'}
                    records.append((at_tick,name,missed));_ = incidents.evaluate(name,at_tick,missed,at)
                continue
            advance_calibration(cal,state,at)
            snap=current if at_tick==tick else read(s.source,at_tick,True)
            history=past(s.source,at_tick,14,'hourly')
            field='conv_any' if s.mode=='any_purchase' else 'conv_eg'
            start_day=datetime(2026,8,31,tzinfo=PT).date() if field=='conv_any' else datetime(2026,9,16,tzinfo=PT).date()
            baseline=[dict(cohort=r['cohort'],converted=r[field]) if r and (at-timedelta(days=i+1)).date()>=start_day else None for i,r in enumerate(history)]
            if 'holds_cvr' not in mv:
                raise KeyError('holds_cvr')
            held=mv['holds_cvr']
            if at_tick!=tick:
                hp=[r['pageviews_30m'] if r else None for r in past(s.source,at_tick,7,'health')]
                old=measurement_check(Measurement(),snap,at_tick,now,hp)
                if not held:
                    if 'holds_cvr' not in old:
                        raise KeyError('holds_cvr')
                    held=old['holds_cvr']
            row=snap.hourly
            cv=cvr(dict(cohort=row['cohort'],converted=row[field]) if row else None,baseline,
                   s.phi_override if s.phi_override is not None else cal.phi,held,s.min_days)
            if at_tick==tick and not snap.reconstructed:
                live_hourly_held=(cv['state']=='held' or
                                 (cv['state']=='missing_data' and not complete_evaluation(current))) and not independent_measurement
            cal.add(at,cv)
            tr=traffic(row['traffic'] if row else None,[r['traffic'] if r else None for r in history[:7]])
            if row:cv['unfiltered']={k:row[k] for k in ('cohort_all','conv_eg_all','conv_any_all','excl_meta','excl_screen','excl_nonus','protection_diff') if k in row}
            context: dict[str, object]=dict(health=snap.health,measurement=mv,cvr=cv,traffic=tr,diagnostics=snap.diagnostics,
                         source=asdict(snap.source) if snap.source else {},observed_at=now)
            if incidents.last_traffic:
                context['traffic_previous']=dict(incidents.last_traffic[1],time=incidents.last_traffic[0])
            contexts[at_tick]=context
            hourly_checks: "tuple[tuple[Detector, CvrResult | TrafficResult], ...]"=(('cvr',cv),('traffic',tr))
            for name,value in hourly_checks:
                value['reconstructed']=at_tick!=tick or snap.reconstructed
                records.append((at_tick,name,value));_ = incidents.evaluate(name,at_tick,value,at)
        rv=monitor_read.evaluate(current,mv,tick,live_hourly_held,independent_measurement)
        records.append((tick,'monitor_read',rv))
        _ = incidents.evaluate('monitor_read',tick,rv,datetime.fromtimestamp(tick,PT))
        advance_calibration(cal,state,datetime.fromtimestamp(tick,PT))
        existing=s.store.rows(s.live)
        for item in incidents.items:
            ident=s.namespace+':'+item['id']
            old=[r for r in existing if r['incident_id']==ident and r['action']=='initial']
            if (item['detector']!='monitor_read' and item['state']=='open' and item['last_breach']==tick and old
                    and all(r['status']=='expired' or json_entry_late(r,tick) for r in old)):
                breach=item['breaches'][-1]
                incidents.events.insert(0,{'time':tick,'detector':breach['detector'],'action':'initial',
                                           'severity':item['severity'],'state':'alert','values':breach,'incident_id':item['id']})
        intents: "list[NotificationIntent]"=[]
        for event in incidents.events:
            state['seq']+=1  # pyright: ignore[reportTypedDictNotRequiredAccess, reportOperatorIssue]  missing checkpoint seq keeps its native KeyError (or TypeError on a non-dict) here; unchecked stored checkpoint seq value; increment keeps its native failure
            item=next(i for i in incidents.items if i['id']==event['incident_id'])
            previous_breaches=[b for b in item['breaches'] if b['detector']==event['detector'] and b['time']<event['time']]
            entry: "NotificationIntent"={**event,'seq':state['seq'],'mode':s.mode,'context':contexts.get(event['time'],{}),'late':now-event['time']>7200,  # pyright: ignore[reportTypedDictNotRequiredAccess]  seq is never missing here because it was assigned just above
                                         'incident_start':item['start'],'previous':previous_breaches[-1] if previous_breaches else {}}
            entry['incident_id']=s.namespace+':'+event['incident_id']
            entry['key']=f"{entry['incident_id']}:{entry['action']}:{entry['seq']}"
            intents.append(entry)
        compact_incidents(incidents)
        # Only the trailing calibration interval is needed after committed freezes.
        cutoff=midnight(datetime.fromtimestamp(tick,PT).date())-timedelta(days=14)
        cal.records=[r for r in cal.records if r[0].timestamp()>=cutoff.timestamp()]
        state.update(measurement=m.to_state(),calibration=cal.to_state(),incidents=incidents.to_state(),
                     monitor_read=monitor_read.to_state())
        if metric_revision:
            for _,_,value in records:value['metric_revision']=metric_revision  # pyright: ignore[reportGeneralTypeIssues]  unchecked source metric_revision attribute value; Store.commit keeps its native failure
        if s.before_commit:s.before_commit()
        if time.monotonic()-start>210:raise Conflict('run budget exceeded before commit')
        s.store.commit(s.namespace,holder,version,tick,state,intents,records,s.live)  # pyright: ignore[reportArgumentType]  known runner checkpoint versus CommitState contract mismatch; see !138
        if warming:warmup_summary=summary('delivery_incomplete')
        delivered_at=int(time.time()) if s.live else now
        try:s.watchdog.ping(delivered_at)
        except DeliveryFailure:pass
        drain(s.store,s.notifier,s.watchdog,delivered_at,s.live,start+225,wall(s))
        # Optional cache work follows the durable commit AND delivery. It cannot
        # change this evaluation, the checkpoint, or the delivery allowance.
        if warming:
            warmup_summary=warmup(s.source,tick,now,start,hourly_due=bool(due),  # pyright: ignore[reportArgumentType]  known warm-up/live-source store capability contract mismatch; see !138
                                  current_read_issues=bool(current.read_failures or current.failed_reads))
        return {'state':'committed','tick':tick,'checks':records,'notifications':len(intents)}
    finally:
        if warmup_summary is not None:emit_summary(tick,warmup_summary)
        if acquired:s.store.release(holder)
        if owned:s.store.close()


def wall(s: Services) -> "Callable[[], int] | None":
    return (lambda:int(time.time())) if s.live else None


def advance_calibration(cal: Calibration, state: "RunnerCheckpoint | LoadedRunnerCheckpoint", at: datetime) -> None:
    last=state['last_midnight']  # pyright: ignore[reportTypedDictNotRequiredAccess]  missing last_midnight keeps its native KeyError (or TypeError on a non-dict) here
    day=datetime.fromisoformat(last).date()+timedelta(days=1) if last else at.date()  # pyright: ignore[reportArgumentType]  unchecked stored checkpoint last_midnight value; datetime.fromisoformat keeps its native failure
    while day<=at.date():
        _ = cal.midnight(midnight(day));state['last_midnight']=day.isoformat();day+=timedelta(days=1)


class Disabled(RuntimeError):
    pass


def configured() -> Services:
    """MONITOR_MODE=live reads real sources into Postgres. Slack posting additionally needs
    MONITOR_POSTING_ENABLED=true; without it the run is a shadow run whose notifications are
    recorded in the dry table only. Anything else is disabled: never fixture data on a host."""
    from .store import PostgresStore
    from .sources import LiveSource, PostHog
    from .shopify import Shopify
    from .slack import enabled, Slack, DryRunNotifier
    from .watchdog import Heartbeat
    if os.environ.get('MONITOR_MODE')!='live':raise Disabled('MONITOR_MODE is not live')
    posting=enabled();store=PostgresStore(os.environ['DATABASE_URL'])
    return Services(store,
                    LiveSource(PostHog(os.environ['POSTHOG_API_KEY']),Shopify(os.environ['SHOPIFY_CLIENT_ID'],os.environ['SHOPIFY_CLIENT_SECRET']),store=store),
                    Slack(os.environ['SLACK_BOT_TOKEN']) if posting else DryRunNotifier(),
                    Heartbeat(os.environ.get('WATCHDOG_URL'),os.environ.get('WATCHDOG_FAIL_URL')) if posting else Heartbeat(),
                    namespace='live:strict' if posting else 'shadow:strict',live=posting)
