"""End-to-end scenarios: runner, temporary SQLite, formatter, outbox and fake delivery."""
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
from operator import getitem, sub, lt
from typing import TYPE_CHECKING
from unittest.mock import patch
from .core.timegrid import PT, ticks
from .core.detectors import Calibration, Measurement
from .core.incidents import Incidents
from .store import SQLiteStore
from .runner import Services, run
from .fixtures import FixtureSource
from .slack import DryRunNotifier, FailingNotifier
from .watchdog import SimulatedWatchdog
from .offline import no_network
from .formatting import format_message
from .decode import loads

NAMES: tuple[str, ...]=('sep22-meta-surge','sep10-11-diversion','sep19-strong-day','sep15-invalid-order-ids',
       'zero-orders','delivery-failure','evaluation-stoppage','missed-repeated-cron',
       'crash-restart','source-failure','acknowledgement','kill-switch')
if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Sequence
    from typing import TypedDict
    from .core.detectors import WatchdogFields
    from .ports import AggregateSource
    from .narrowing import JSON
    from .store import NotificationRow
    from .runner import CheckRecord, RunResult
    from .formatting import FormattingValues, FormattingIntent
    from .slack import DryRunMessage
    from .watchdog import WatchdogAlert

    type RecordedMessage = DryRunMessage | WatchdogMessage

    class WatchdogMessage(TypedDict):
        watchdog: WatchdogAlert
        text: str

    class WatchdogFormattingValues(FormattingValues, WatchdogFields, total=False):
        time: int

    class History(TypedDict):
        checks: list[tuple[int, str, JSON]]
        messages: list[RecordedMessage]
        rows: list[NotificationRow]


# Checkpoints and historical JSON keep their native reads and failures.
_item: "Callable[..., object]" = getitem
_subtract: "Callable[..., object]" = sub
_less: "Callable[..., object]" = lt
_absolute: "Callable[..., object]" = abs
_timestamp: "Callable[..., datetime]" = datetime.fromtimestamp

HISTORY: "dict[str, History] | None"=None


def instant(text: str) -> int:
    return int(datetime.fromisoformat(text).replace(tzinfo=PT).timestamp())


@contextmanager
def service(source: "AggregateSource | None" = None, mode: str='strict', min_days: int=7, phi: float | None=None,
            *, watchdog: SimulatedWatchdog | None=None, notifier: DryRunNotifier | None=None,
            store: SQLiteStore | None=None) -> "Generator[Services]":
    with TemporaryDirectory(prefix='cvr-monitor-') as tmp:
        if store is None:store=SQLiteStore(str(Path(tmp)/'state.sqlite'))
        svc=Services(store,source or FixtureSource(),DryRunNotifier() if notifier is None else notifier,SimulatedWatchdog() if watchdog is None else watchdog,
                     namespace='dry-run:'+mode,mode=mode,min_days=min_days,phi_override=phi)
        try:yield svc
        finally:store.close()


def recorded(notifier: DryRunNotifier, watchdog: SimulatedWatchdog) -> "list[RecordedMessage]":
    messages: "list[RecordedMessage]"=list(notifier.messages)
    alerts: "list[WatchdogMessage]"=[watchdog_message(a) for a in watchdog.alerts]
    return messages+alerts


def watchdog_message(alert: "WatchdogAlert") -> "WatchdogMessage":
    values=watchdog_values(alert)
    entry: "FormattingIntent"={'detector':'watchdog','action':'initial','time':alert['time'],
                              'severity':'P1','values':values}
    return {'watchdog':alert,'text':format_message(entry)}


def watchdog_values(alert: "WatchdogAlert") -> "WatchdogFormattingValues":
    return {**alert}


def historical() -> "dict[str, History]":
    global HISTORY
    if HISTORY is not None:return HISTORY
    from replay.engine import load_data, days
    data=load_data(); HISTORY={}  # pyright: ignore[reportConstantRedefinition]  HISTORY is an intentionally mutable public lazy cache that tests patch by name
    for mode,minimum,phi in [('strict',7,None),('any_purchase',7,None),('six-day-strict-counterfactual',6,2.5)]:
        notifier=DryRunNotifier();watchdog=SimulatedWatchdog()
        with service(FixtureSource(data),mode,minimum,phi,notifier=notifier,watchdog=watchdog) as s:  # pyright: ignore[reportArgumentType]  unchecked saved replay diagnostics JSON value; FixtureSource keeps its native failure
            for day in days():
                for at in ticks(day):_ = run(at,s)
            HISTORY[mode]={'checks':s.store.checks(s.namespace),'messages':recorded(notifier,watchdog),'rows':s.store.rows()}
    return HISTORY


def historical_messages(history: "History", dates: tuple[str, ...], detector: str | None=None) -> "list[RecordedMessage]":
    keys: set[str]=set()
    for row in history['rows']:
        entry=loads(row['payload'])
        if _timestamp(_item(entry,'time'),PT).date().isoformat() in dates and (detector is None or _item(entry,'detector')==detector):
            keys.add(row['dedupe_key'])
    return [message for message in history['messages'] if 'key' in message and message['key'] in keys]


def case_history(name: str) -> "list[RecordedMessage]":
    h=historical();messages: "list[RecordedMessage]"=[]
    if name=='sep22-meta-surge':
        t=instant('2026-09-22T13:05:00')
        for mode,buyers,z in [('any_purchase',53,-3.70),('six-day-strict-counterfactual',51,-3.68)]:
            checks=h[mode]['checks'];cv=next(v for at,d,v in checks if at==t and d=='cvr')
            assert _item(cv,'state')=='alert' and (_item(cv,'converted'),_item(cv,'cohort'))==(buyers,3482)
            assert _less(_absolute(_subtract(_item(cv,'z'),z)),.01)
            entries=[loads(r['payload']) for r in h[mode]['rows']]
            first=next(e for e in entries if _item(e,'time')==t and _item(e,'detector')=='cvr' and _item(e,'action')=='initial')
            assert any(_item(e,'incident_id')==_item(first,'incident_id') and _item(e,'detector')=='traffic' for e in entries)
            messages.extend(historical_messages(h[mode],('2026-09-22',)))
        cv=next(v for at,d,v in h['strict']['checks'] if at==t and d=='cvr')
        assert _item(cv,'state')=='insufficient_history'
    elif name=='sep10-11-diversion':
        for mode in ('strict','any_purchase'):
            rows=[(at,d,v) for at,d,v in h[mode]['checks'] if datetime.fromtimestamp(at,PT).day in (10,11) and datetime.fromtimestamp(at,PT).month==9]
            assert not any(_item(v,'state')=='alert' for _at,d,v in rows if d=='cvr')
            assert any(_item(v,'state')=='alert' for _at,d,v in rows if d=='traffic')
            entries=[loads(r['payload']) for r in h[mode]['rows']]
            initial_posts=[e for e in entries if _item(e,'detector')=='traffic' and _item(e,'action')=='initial' and _timestamp(_item(e,'time'),PT).day in (10,11)]
            assert {_timestamp(_item(e,'time'),PT).day for e in initial_posts}=={10,11}
            messages.extend(historical_messages(h[mode],('2026-09-10','2026-09-11')))
    elif name=='sep19-strong-day':
        for mode in ('strict','any_purchase'):
            rows=[v for at,d,v in h[mode]['checks'] if d=='cvr' and datetime.fromtimestamp(at,PT).date().isoformat()=='2026-09-19']
            assert rows and not any(_item(v,'state')=='alert' for v in rows)
            if mode=='any_purchase':assert any(_item(v,'phi') is not None and _item(v,'state')=='ok' for v in rows)
            messages.extend(historical_messages(h[mode],('2026-09-19',)))
    else:
        for mode in ('strict','any_purchase'):
            rows=[(at,d,v) for at,d,v in h[mode]['checks'] if datetime.fromtimestamp(at,PT).date().isoformat()=='2026-09-15']
            assert any(_item(v,'state')=='alert' for _at,d,v in rows if d=='measurement')
            assert any(_item(v,'state')=='held' for _at,d,v in rows if d=='cvr')
            # The open measurement incident predates Sep 15; it stays open.
            messages.extend(historical_messages(h[mode],('2026-09-15',),'measurement'))
    return messages


def run_checks(value: "RunResult") -> "list[CheckRecord]":
    # Committed runs carry this exact list; other variants keep the native KeyError.
    return value['checks']  # pyright: ignore[reportGeneralTypeIssues, reportUnknownVariableType]  missing checks on locked or duplicate run results keeps its native KeyError (or TypeError on a non-dict) here


def case_zero() -> "list[RecordedMessage]":
    t=instant('2026-09-24T12:00:00')
    source=FixtureSource();notifier=DryRunNotifier();watchdog=SimulatedWatchdog()
    with service(source,notifier=notifier,watchdog=watchdog) as s:
        first=None
        for elapsed in range(0,66*60,300):
            source.change={'eg_orders_60m':1 if elapsed<=3600 else 0}
            out=run(t+elapsed,s)
            value=next(v for _,d,v in run_checks(out) if d=='order_outage')
            if value['state']=='alert' and first is None:first=elapsed
        assert first==3900
        source.change={'eg_orders_60m':0,'cart_people_60m':19}
        out=run(t+4200,s)
        assert next(v for _,d,v in run_checks(out) if d=='order_outage')['state']=='insufficient_volume'
        source.change={'eg_orders_60m':0};source.failed='pagination'
        out=run(t+4500,s)
        assert next(v for _,d,v in run_checks(out) if d=='order_outage')['state']=='missing_data'
        return recorded(notifier,watchdog)


def case_delivery() -> "list[RecordedMessage]":
    t=instant('2026-09-24T12:00:00');messages: "list[RecordedMessage]"=[]
    source=FixtureSource();notifier=DryRunNotifier();watchdog=SimulatedWatchdog()
    with service(source,notifier=notifier,watchdog=watchdog) as s:
        source.change={'eg_orders_60m':0};notifier=FailingNotifier();s.notifier=notifier
        for offset in (0,300,600):_ = run(t+offset,s)
        assert not watchdog.alerts
        _ = run(t+900,s)
        assert watchdog.alerts[-1]['delivery_path']=='independent_watchdog'  # pyright: ignore[reportTypedDictNotRequiredAccess]  missing delivery_path inside the watchdog assertion keeps its native KeyError (or TypeError on a non-dict) here
        assert s.store.rows()[0]['attempts']>=3
        messages+=recorded(notifier,watchdog)
    source=FixtureSource();notifier=DryRunNotifier();watchdog=SimulatedWatchdog()
    with service(source,notifier=notifier,watchdog=watchdog) as s:
        source.change={'eg_orders_60m':0};notifier.lose_response=True
        _ = run(t,s);_ = run(t+300,s)
        assert len(notifier.messages)==1 and s.store.rows()[0]['status']=='sent'
        messages+=recorded(notifier,watchdog)
    return messages


def case_stoppage() -> "list[RecordedMessage]":
    notifier=DryRunNotifier();watchdog=SimulatedWatchdog()
    with service(notifier=notifier,watchdog=watchdog) as s:
        _ = run(instant('2026-09-24T12:00:00'),s);last=watchdog.last
        assert watchdog.check(last+900)['state']=='ok'  # pyright: ignore[reportOptionalOperand, reportUnknownArgumentType]  watchdog last evaluation tick may be None; the native error is the contract
        assert watchdog.check(last+901)['state']=='alert'  # pyright: ignore[reportOptionalOperand, reportUnknownArgumentType]  watchdog last evaluation tick may be None; the native error is the contract
        return recorded(notifier,watchdog)


def case_cron() -> "list[RecordedMessage]":
    t=instant('2026-09-24T12:05:00')
    source=FixtureSource();notifier=DryRunNotifier();watchdog=SimulatedWatchdog()
    with service(source,phi=2.5,notifier=notifier,watchdog=watchdog) as s:
        source.change={'eg_orders_60m':0}
        _ = run(t,s);n=len(notifier.messages)
        assert run(t,s)['state']=='duplicate' and len(notifier.messages)==n
        out=run(t+7200,s)
        assert {at for at,d,_v in run_checks(out) if d=='cvr'}=={t+3600,t+7200}
        assert all(v['state']=='missing_data' for at,d,v in run_checks(out) if d=='measurement' and at<t+7200)
        assert (t+3600,True) in source.calls
        assert s.store.acquire('competitor')
        assert run(t+7500,s)['state']=='locked'
        s.store.release('competitor')
        out=run(t+12*3600,s)
        assert any(v.get('reason')=='outside_six_hourly_catchup' for _at,_d,v in run_checks(out))
        return recorded(notifier,watchdog)


def case_crash() -> "list[RecordedMessage]":
    t=instant('2026-09-24T12:00:00')
    source=FixtureSource();notifier=DryRunNotifier();watchdog=SimulatedWatchdog()
    with TemporaryDirectory(prefix='cvr-monitor-') as tmp:
        store=SQLiteStore(str(Path(tmp)/'state.sqlite'))
        with service(source,notifier=notifier,watchdog=watchdog,store=store) as s:
            source.change={'eg_orders_60m':0}
            def crash() -> None:raise RuntimeError('simulated process death before commit')
            s.before_commit=crash
            try:_ = run(t,s)
            except RuntimeError:pass
            else:raise AssertionError('crash not injected')
            assert s.store.load(s.namespace)==(0,None,None) and not s.store.rows()
            s.before_commit=None;_ = run(t,s)
            state=s.store.load(s.namespace)[2]
            for cls,key in ((Measurement,'measurement'),(Calibration,'calibration'),(Incidents,'incidents')):
                assert cls.from_state(loads(json.dumps(_item(state,key)))).to_state()==_item(state,key)
            path=_item(store.connection.execute('PRAGMA database_list').fetchone(),'file')
            s.store.close();s.store=SQLiteStore(path)  # pyright: ignore[reportArgumentType]  unchecked SQLite PRAGMA database_list file column value; SQLiteStore keeps its native failure
            _ = run(t,s);_ = run(t+300,s)
            assert len(notifier.messages)==1
            return recorded(notifier,watchdog)


def case_sources() -> "list[RecordedMessage]":
    t=instant('2026-09-24T12:05:00');messages: "list[RecordedMessage]"=[]
    for failure in ('posthog','shopify','pagination','stale','aggregate'):
        source=FixtureSource();notifier=DryRunNotifier();watchdog=SimulatedWatchdog()
        with service(source,phi=2.5,notifier=notifier,watchdog=watchdog) as s:
            source.failed=failure if failure!='stale' else None;source.stale=failure=='stale'
            if failure=='aggregate':
                from .sources import Snapshot
                source_snapshot=source.snapshot
                original: "Callable[[int, bool], Snapshot]"=source.snapshot
                source.snapshot=lambda tick,hourly=False: Snapshot(hourly=original(tick,hourly).hourly) if source.failed else source_snapshot(tick,hourly)
            out=run(t,s)
            m=next(v for _,d,v in run_checks(out) if d=='measurement')
            assert m['severity']==('P1' if failure=='stale' else None) and m['state']==('alert' if failure=='stale' else 'held')  # pyright: ignore[reportTypedDictNotRequiredAccess]  missing severity inside the measurement assertion keeps its native KeyError (or TypeError on a non-dict) here
            recovery_start=t
            if failure!='stale':
                assert m['notification_pending'] and not s.store.rows()  # pyright: ignore[reportGeneralTypeIssues, reportTypedDictNotRequiredAccess]  missing notification_pending inside the measurement assertion keeps its native KeyError (or TypeError on a non-dict) here
                out2=run(t+300,s);recovery_start=t+300
                assert next(v for _,d,v in run_checks(out2) if d=='measurement')['state']=='held'
                assert next(v for _,d,v in run_checks(out2) if d=='monitor_read')['state']=='alert'
            assert next(v for _,d,v in run_checks(out) if d=='cvr')['state']=='held'
            source.failed=None;source.stale=False
            for offset,expected in ((300,'held'),(600,'held'),(900,'ok')):
                out=run(recovery_start+offset,s)
                assert next(v for _,d,v in run_checks(out) if d=='measurement')['state']==expected
            assert any('resolved' in m['text'] for m in notifier.messages)
            messages+=recorded(notifier,watchdog)
    return messages


def case_ack() -> "list[RecordedMessage]":
    t=instant('2026-09-24T12:00:00')
    source=FixtureSource();notifier=DryRunNotifier();watchdog=SimulatedWatchdog()
    with service(source,notifier=notifier,watchdog=watchdog) as s:
        source.change={'orders_3h':10,'matched_orders_3h':0};_ = run(t,s)
        notifier.acks.add(notifier.messages[0]['ts'])
        source.change={'orders_3h':10,'matched_orders_3h':0,'linked_buyers_3h':0};_ = run(t+300,s)
        source.change={'orders_3h':10,'matched_orders_3h':0};_ = run(t+600,s)
        assert any(r['status']=='suppressed' for r in s.store.rows())
        source.change={'orders_3h':20,'matched_orders_3h':0};_ = run(t+900,s)
        assert any(':escalation:' in m['key'] and m['text'].startswith('🚨 ACTION NEEDED:') and m.get('broadcast') for m in notifier.messages)
        source.change={}
        for offset in (1200,1500,1800):_ = run(t+offset,s)
        assert any('resolved' in m['text'] for m in notifier.messages)
        return recorded(notifier,watchdog)


def case_kill() -> "list[RecordedMessage]":
    from .runner import configured, Disabled
    from .store import SQLiteStore
    from .slack import DryRunNotifier
    env={'MONITOR_MODE':'live','SLACK_BOT_TOKEN':'fixture-only','DATABASE_URL':'fixture-only',
         'POSTHOG_API_KEY':'fixture-only','SHOPIFY_CLIENT_ID':'fixture-only','SHOPIFY_CLIENT_SECRET':'fixture-only'}
    notifiers: list[DryRunNotifier]=[];watchdogs: list[SimulatedWatchdog]=[]
    def captured[**P, T](construct: "Callable[P, T]", instances: list[T]) -> "Callable[P, T]":
        def create(*args: P.args, **kwargs: P.kwargs) -> T:
            instance=construct(*args,**kwargs)
            instances.append(instance)
            return instance
        return create
    def fixture_store(_dsn: object) -> SQLiteStore:
        return SQLiteStore()
    def fixture_source(*_args: object, **_kwargs: object) -> FixtureSource:
        return FixtureSource()
    def fixture_watchdog(*_args: object) -> SimulatedWatchdog:
        return SimulatedWatchdog()
    with patch.dict(os.environ,env,clear=True):
        with patch('monitor.slack.Slack',side_effect=AssertionError('constructed live Slack')):
            # Credentials present, posting flag absent: shadow run, dry table only, no Slack client.
            with patch('monitor.store.PostgresStore',side_effect=fixture_store),\
                 patch('monitor.sources.LiveSource',side_effect=fixture_source),\
                 patch('monitor.watchdog.Heartbeat',side_effect=captured(fixture_watchdog,watchdogs)),\
                 patch('monitor.slack.DryRunNotifier',side_effect=captured(DryRunNotifier,notifiers)):
                s=configured()
            try:
                assert not s.live and s.namespace=='shadow:strict' and isinstance(s.notifier,DryRunNotifier)
                _ = run(instant('2026-09-24T12:00:00'),s)
                assert s.store.rows(True)==[]
                out=recorded(notifiers[0],watchdogs[0])
            finally:s.store.close()
            def require_disabled(mode: str | None) -> None:
                with patch.dict(os.environ,{'MONITOR_MODE':mode} if mode else {},clear=True):
                    try:_ = configured()
                    except Disabled:return
                    raise AssertionError(f'MONITOR_MODE={mode!r} was not disabled')
            for mode in (None,'Live','dry-run'):
                require_disabled(mode)
            return out


def execute(name: str) -> "list[RecordedMessage]":
    if name in NAMES[:4]:return case_history(name)
    return dict(zip(NAMES[4:],(case_zero,case_delivery,case_stoppage,case_cron,case_crash,case_sources,case_ack,case_kill)))[name]()


def main(names: "Sequence[str]") -> bool:
    failures: list[str]=[]
    with no_network():
        for name in names:
            try:
                messages=execute(name)
                for message in messages:
                    print(message['text'])
                    print()
                print('PASS '+name)
            except Exception as error:
                print('FAIL '+name+': '+type(error).__name__+': '+str(error));failures.append(name)
    print(f'{len(names)-len(failures)}/{len(names)} scenarios passed')
    return bool(failures)
