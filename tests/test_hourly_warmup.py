"""Warm mature health/hourly history through real runner/adapters, with no network."""
from contextlib import redirect_stdout
from datetime import datetime, timedelta
import copy
import io
import json
import re
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, TypeGuard, TypedDict, override
from urllib.request import Request
from unittest.mock import patch

from investigator.live import monitor_rows
from monitor.core.detectors import Measurement
from monitor.core.incidents import Incidents
from monitor.core.timegrid import PT
from monitor.dryrun import instant, service
from monitor.http import HTTP, ReadFailure, DeliveryFailure
from monitor.runner import run, past, history_slots, schedule, initial
from monitor.shopify import OrderRead
from monitor.sources import LiveSource, PostHog, Snapshot, COLUMNS
from monitor.store import Conflict, Store, MAX_CACHE_TICKS
from monitor.warmup import warmup
from monitor.decode import loads
from monitor.narrowing import is_object, is_array
from monitor.slack import DryRunNotifier
from investigator.budget import BoundedHTTP
from test_monitor_adapters import Offline


if TYPE_CHECKING:
    from monitor.narrowing import JSON
    from monitor.http import ReadFailureEntry
    from monitor.ports import Store as StorePort
    from monitor.runner import Services, RunResult, CommittedRun
    from monitor.store import Cursor
    from monitor.slack import DryRunMessage
    from investigator.live import HistoryResult, HistoryRow, Unavailable
    from investigator.packet import Window


def required[T](value: T | None) -> T:
    if value is None:raise AssertionError('expected a non-null test value')
    return value


def object_value(value: object) -> Mapping[str, object]:
    if not is_object(value):raise AssertionError('expected an object')
    return value


def array_value(value: object) -> Sequence[object]:
    if not is_array(value):raise AssertionError('expected an array')
    return value


def string_value(value: object) -> str:
    if not isinstance(value,str):raise AssertionError('expected a string')
    return value


def int_value(value: object) -> int:
    if not isinstance(value,int):raise AssertionError('expected an integer')
    return value


def is_counts(value: object) -> TypeGuard[Mapping[str, int]]:
    return is_object(value) and all(isinstance(v,int) for v in value.values())


def counts(value: object) -> Mapping[str, int]:
    if not is_counts(value):raise AssertionError('expected cached counts')
    return value


def is_tuple(value: object) -> TypeGuard[tuple[object, ...]]:
    return isinstance(value,tuple)


def mock_args(call: object) -> tuple[object, ...]:
    if not is_tuple(call) or len(call)!=2 or not is_tuple(call[0]):
        raise AssertionError('expected a recorded mock call')
    return call[0]


def tuple_value(value: object) -> tuple[object, ...]:
    if not is_tuple(value):raise AssertionError('expected a tuple')
    return value


def bytes_value(value: object) -> bytes:
    if not isinstance(value,bytes):raise AssertionError('expected a request body')
    return value


class SeedCalibrationData(TypedDict):
    freezes: list[object]


class SeedCalibrationState(TypedDict):
    data: SeedCalibrationData


class SeedState(TypedDict):
    calibration: SeedCalibrationState


def is_seed_state(value: object) -> TypeGuard[SeedState]:
    # This test seeds initial(), whose calibration has no frozen weeks yet.
    if not is_object(value):return False
    calibration=value.get('calibration')
    if not is_object(calibration):return False
    data=calibration.get('data')
    if not is_object(data):return False
    freezes=data.get('freezes')
    return is_array(freezes) and not freezes


def seed_state(value: object) -> SeedState:
    if not is_seed_state(value):raise AssertionError('expected the initial calibration fixture')
    return value


def history_rows(value: "HistoryResult | Unavailable") -> "list[HistoryRow]":
    if 'rows' not in value:raise AssertionError('expected recorded monitor history')
    return value['rows']


def is_cache_keys(value: object) -> TypeGuard[Sequence[tuple[int, str]]]:
    return is_array(value) and all(is_tuple(key) and len(key)==2
                                  and isinstance(key[0],int) and isinstance(key[1],str) for key in value)


def cache_keys(value: object) -> Sequence[tuple[int, str]]:
    if not is_cache_keys(value):raise AssertionError('expected cache keys')
    return value


def committed(value: "RunResult") -> "CommittedRun":
    if value['state']!='committed':raise AssertionError('expected a committed run')
    return value


def messages(s: "Services") -> "list[DryRunMessage]":
    if not isinstance(s.notifier,DryRunNotifier):raise AssertionError('expected a dry-run notifier')
    return s.notifier.messages


def connection(s: "Services") -> sqlite3.Connection:
    # service() creates SQLiteStore; retain that concrete capability at the test boundary.
    from monitor.store import SQLiteStore
    if not isinstance(s.store,SQLiteStore) or not isinstance(s.store.connection,sqlite3.Connection):
        raise AssertionError('expected a SQLite fixture')
    return s.store.connection


class HistoryBox:
    def __init__(self, s: "Services") -> None:
        from monitor.store import SQLiteStore
        if not isinstance(s.store,SQLiteStore):raise AssertionError('expected a SQLite fixture')
        self.store: Store=s.store;self.namespace: str=s.namespace;self.deadline: float=150
        self.env: Mapping[str,str]={};self.packet: Mapping[str,object] | None=None
        self.http: BoundedHTTP=BoundedHTTP(HTTP(),self.deadline)


class EventsHTTP:
    """Same synthetic aggregate transport as test_current_reads, with typed boundaries."""
    def __init__(self) -> None:
        self.failures: dict[tuple[int,str],list[Exception]]={}
        self.calls: list[tuple[int,str]]=[]

    def __call__(self, url: str, body: Mapping[str,object], headers: Mapping[str,str]) -> dict[str,"JSON"]:
        _ = url,headers
        sql=string_value(object_value(body['query'])['query'])
        kind=('diagnostics' if ' AS top\n' in sql else 'ingestion' if ' AS pageview_deliveries' in sql
              else 'health' if ' AS cart_people_60m' in sql else 'hourly')
        match=required(re.search(r'arrayJoin\(\[(\d+)\]\)|ARRAY JOIN \[tuple\((\d+),',sql))
        tick=int(match.group(1) or match.group(2))
        self.calls.append((tick,kind));queue=self.failures.get((tick,kind),[])
        if queue:raise queue.pop(0)
        columns=sorted(COLUMNS[kind]);values={c:0 for c in columns};values['tick']=tick
        return {'columns':list(columns),'results':[] if kind=='diagnostics' else [[values[c] for c in columns]]}


class Orders:
    def __init__(self, clock: Callable[[],int]) -> None:
        self.clock: Callable[[],int]=clock;self.deadline: float=float('inf')
    def read(self, cutoff: int, full_day: bool=True, failures: "list[ReadFailureEntry] | None"=None) -> OrderRead:
        _ = cutoff,full_day,failures
        return OrderRead(self.clock())


class RecordingSource:
    def __init__(self) -> None:self.slots: list[tuple[int,str]]=[]
    def historical(self, tick: int, hourly: bool=False) -> Snapshot:
        self.slots.append((tick,'hourly' if hourly else 'health'))
        return Snapshot(hourly={'tick':tick},health={'tick':tick})


class WarmupTests(Offline):
    @override
    def __init__(self, methodName: str='runTest') -> None:
        super().__init__(methodName)
        self.tick: int
        self.elapsed: float
        self.stdout: io.StringIO
        self.events: EventsHTTP
        self.source: LiveSource

    @override
    def setUp(self) -> None:
        super().setUp()
        self.tick=instant('2026-10-01T12:10:00');self.elapsed=40
        self.stdout=io.StringIO();self.events=EventsHTTP()
        self.source=LiveSource(PostHog('fixture',self.events),Orders(self.wall),clock=self.wall)
        clock=patch('time.monotonic',side_effect=lambda:self.elapsed)
        _ = clock.start();self.addCleanup(clock.stop)

    def wall(self) -> int:return self.tick+24

    def invoke(self, s: "Services") -> "RunResult":
        self.source.store=s.store
        with redirect_stdout(self.stdout):return run(self.wall(),s,started=0)

    def summary(self) -> Mapping[str,object]:
        return object_value(object_value(loads(self.stdout.getvalue().splitlines()[-1]))['hourly_warmup'])

    def slots(self, s: "Services", kind: str) -> list[int]:
        return [int_value(r['tick']) for r in s.store.sql('SELECT tick FROM aggregate_cache WHERE kind=? AND revision=? ORDER BY tick DESC',
                                             (kind,self.source.revision))
                if datetime.fromtimestamp(int_value(r['tick']),PT).minute==5 and datetime.fromtimestamp(int_value(r['tick']),PT).hour>=1]

    def prime(self, s: "Services", kinds: Sequence[str]=('health',), checks: Sequence[int] | None=None) -> None:
        self.source.store=s.store;self.source.begin(self.wall(),deadline=150)
        for check in checks or schedule(self.tick,self.tick+24*3600):
            for kind in kinds:
                recorder=RecordingSource();_ = past(recorder,check,7 if kind=='health' else 14,kind)
                for slot,_ in recorder.slots:
                    if slot<=self.wall()-86400 and datetime.fromtimestamp(slot,PT).date()<datetime.fromtimestamp(self.tick,PT).date():
                        _ = self.source.historical(slot,kind=='hourly')
        self.events.calls=[]

    def test_cold_cache_refills_health_then_hourly_then_older_hourly_before_next_check(self) -> None:
        with service(self.source) as s:
            health=[instant(f'2026-09-{day:02}T13:05:00') for day in (29,28,27,26,25,24)]
            hourly=[instant(f'2026-09-{day:02}T13:05:00') for day in range(29,16,-1)]
            # Six eligible health days and thirteen hourly days for the first
            # check; yesterday's 13:05 slot is not 24 hours old yet.
            expected=[('health',t) for t in health]+[('hourly',t) for t in hourly]
            expected.append(('health',instant('2026-09-29T14:05:00')))
            attempted: list[tuple[str,int]]=[];cache_put=s.store.cache_put
            def put(tick: int, kind: str, revision: str, payload: object) -> None:
                if datetime.fromtimestamp(tick,PT).minute==5:attempted.append((kind,tick))
                return cache_put(tick,kind,revision,payload)
            with patch.object(s.store,'cache_put',side_effect=put):
                for offset in range(10):
                    self.tick=instant('2026-10-01T12:10:00')+offset*300
                    _ = self.invoke(s)
                    self.assertEqual(attempted,expected[:2*(offset+1)])
                    self.assertEqual(self.summary()['attempted'],2)
            self.assertEqual(set(self.slots(s,'health')) & set(health),set(health))
            self.assertEqual(self.slots(s,'hourly'),hourly)

    def test_freshness_rejects_prior_date_slots_younger_than_24_hours_for_both_kinds(self) -> None:
        with service(self.source) as s:
            self.prime(s,('health',))
            _ = self.invoke(s)
            young=instant('2026-09-30T13:05:00')
            self.assertLess(self.wall()-young,86400)
            for kind in ('health','hourly'):
                self.assertIsNone(s.store.cache_get(young,kind,self.source.revision))
                self.assertTrue(all(t<=self.wall()-86400 for t in self.slots(s,kind)))
            self.assertEqual(self.slots(s,'hourly')[:2],[instant('2026-09-29T13:05:00'),instant('2026-09-28T13:05:00')])

    def test_freshness_accepts_exactly_24_hours_but_not_one_second_younger(self) -> None:
        slot=instant('2026-09-30T13:05:00')
        for age,cached in ((86399,False),(86400,True)):
            with self.subTest(age=age),service(self.source) as s:
                self.source.store=s.store;self.source.begin(self.wall(),deadline=150)
                _ = warmup(self.source,self.tick,slot+age,0)  # pyright: ignore[reportArgumentType]  known warm-up/live-source store capability contract mismatch; see !138
                self.assertEqual(s.store.cache_get(slot,'health',self.source.revision) is not None,cached)

    def test_warmed_set_is_exactly_past_requested_slots_filtered_by_age_and_date(self) -> None:
        with service(self.source) as s:
            self.source.store=s.store;self.source.begin(self.wall(),deadline=150)
            expected: set[tuple[int,str]]=set()
            for check in schedule(self.tick,self.tick+86400):
                for kind,count in (('health',7),('hourly',14)):
                    recorder=RecordingSource();_ = past(recorder,check,count,kind)
                    expected.update((t,k) for t,k in recorder.slots if t<=self.wall()-86400
                                    and datetime.fromtimestamp(t,PT).date()<datetime.fromtimestamp(self.tick,PT).date())
            for _ in range(250):
                value=warmup(self.source,self.tick,self.wall(),0)  # pyright: ignore[reportArgumentType]  known warm-up/live-source store capability contract mismatch; see !138
                self.assertLessEqual(value['attempted'],2)
                if value['skipped_reason']=='cache_complete':break
                self.source.begin(self.wall(),deadline=150)
            else:self.fail('eligible cache did not finish filling')
            actual={(int_value(r['tick']),string_value(r['kind'])) for r in s.store.sql('SELECT tick,kind FROM aggregate_cache')}
            self.assertEqual(actual,expected)
            self.assertEqual(len(actual),437)

    def test_no_warmup_on_hourly_due_duplicate_or_catchup_invocations(self) -> None:
        self.tick=instant('2026-10-01T13:05:00')
        with service(self.source) as s:
            _ = self.invoke(s)
            self.assertEqual(self.summary()['skipped_reason'],'hourly_due')
            self.assertEqual(self.summary()['attempted'],0)
            self.assertTrue(all(datetime.fromtimestamp(t,PT).hour==13 for t in self.slots(s,'hourly')))
            calls=list(self.events.calls);checks=s.store.checks(s.namespace)
            self.assertEqual(self.invoke(s)['state'],'duplicate')
            self.assertEqual(self.summary()['skipped_reason'],'duplicate')
            self.assertEqual(self.events.calls,calls);self.assertEqual(s.store.checks(s.namespace),checks)
        self.tick=instant('2026-10-01T13:00:00')
        with service(self.source) as s:
            _ = self.invoke(s);self.tick+=600;_ = self.invoke(s)
            self.assertEqual(self.summary()['skipped_reason'],'hourly_due')
            self.assertEqual(self.summary()['attempted'],0)
        self.assertEqual(len(self.stdout.getvalue().splitlines()),4)

    def test_rejected_commit_and_locked_invocation_do_not_warm(self) -> None:
        with service(self.source) as s:
            def conflict() -> None:raise Conflict('test')
            s.before_commit=conflict
            with self.assertRaises(Conflict):_ = self.invoke(s)
            self.assertEqual(self.summary()['skipped_reason'],'not_committed')
            self.assertEqual(self.slots(s,'health'),[]);self.assertEqual(self.slots(s,'hourly'),[])
            self.assertEqual(s.store.load(s.namespace),(0,None,None));self.assertEqual(s.store.checks(s.namespace),[])
            self.assertTrue(s.store.acquire('other'));calls=list(self.events.calls)
            self.assertEqual(self.invoke(s)['state'],'locked')
            self.assertEqual(self.summary()['skipped_reason'],'locked');self.assertEqual(self.events.calls,calls)
            s.store.release('other')

    def test_interrupted_delivery_never_starts_warmup_after_commit(self) -> None:
        with service(self.source) as s,patch.object(s.watchdog,'ping',side_effect=RuntimeError('private')):
            with self.assertRaises(RuntimeError):_ = self.invoke(s)
            self.assertEqual(s.store.load(s.namespace)[1],self.tick)
            self.assertEqual(self.summary()['skipped_reason'],'delivery_incomplete')
            self.assertEqual(self.summary()['attempted'],0)
            self.assertEqual(self.slots(s,'health'),[]);self.assertEqual(self.slots(s,'hourly'),[])

    def test_any_current_read_issue_including_recovered_retries_skips_warmup(self) -> None:
        for failures in ([ReadFailure('private')],[DeliveryFailure(kind='timeout')],
                         [DeliveryFailure(kind='connection')]*3):
            with self.subTest(failures=len(failures)),service(self.source) as s:
                self.events=EventsHTTP()
                self.events.failures[self.tick,'health']=list(failures)
                with patch.object(self.source.events,'http',self.events),patch('time.sleep'),patch('monitor.http.random.uniform',return_value=10),self.assertLogs(level='WARNING'):
                    output=self.invoke(s)
                self.assertEqual(self.summary()['skipped_reason'],'current_read_issues')
                self.assertEqual(self.summary()['attempted'],0)
                self.assertEqual(self.slots(s,'health'),[]);self.assertEqual(self.slots(s,'hourly'),[])
                measurement=object_value(next(v for _,name,v in committed(output)['checks'] if name=='measurement'))
                self.assertTrue(measurement['read_failures'])
                if len(failures)==1 and isinstance(failures[0],DeliveryFailure):
                    self.assertEqual(measurement['state'],'ok')
                    self.assertTrue(object_value(array_value(measurement['read_failures'])[0])['recovered'])
                    self.assertEqual(measurement['failed_reads'],[])

    def test_failed_reads_without_diagnostics_also_skip_warmup(self) -> None:
        with service(self.source) as s:
            snapshot=self.source.snapshot
            def read(tick: int, hourly: bool=False) -> Snapshot:
                value=snapshot(tick,hourly)
                if tick==self.tick:value.failed_reads=['posthog:health']
                return value
            with patch.object(self.source,'snapshot',side_effect=read):_ = self.invoke(s)
            self.assertEqual(self.summary()['skipped_reason'],'current_read_issues')
            self.assertEqual(self.summary()['attempted'],0)

    def test_elapsed_and_count_caps_include_handler_start_for_both_kinds(self) -> None:
        for kind in ('health','hourly'):
            queries=2 if kind=='health' else 4
            for initial_elapsed,cost,attempts in ((65,0,0),(64.999,0,2),(40,15,1),(40,0,2)):
                with self.subTest(kind=kind,elapsed=initial_elapsed,cost=cost),service(self.source) as s, \
                        patch.object(self.source.events,'http',self.events):
                    if kind=='hourly':self.prime(s)
                    self.elapsed=initial_elapsed;transport=self.events.__call__
                    def read(url: str, body: Mapping[str,object], headers: Mapping[str,str]) -> dict[str,"JSON"]:
                        value=transport(url,body,headers)
                        if datetime.fromtimestamp(self.events.calls[-1][0],PT).minute==5:self.elapsed+=cost
                        return value
                    with patch.object(self.source.events,'http',read):_ = self.invoke(s)
                    value=self.summary()
                    self.assertEqual(value['attempted'],attempts)
                    self.assertEqual(counts(value['cached'])[kind],attempts)
                    self.assertEqual(sum(counts(value['cached']).values()),attempts)
                    self.assertEqual(value['elapsed_s'],queries*cost*attempts)
                    self.assertEqual(value['skipped_reason'],'elapsed_cap' if self.elapsed>=65 else 'slot_cap')
                    self.assertEqual(self.source.deadline,150)

    def test_cache_lookup_time_prevents_starting_a_slot_at_elapsed_cap(self) -> None:
        self.elapsed=64
        with service(self.source) as s:
            lookup=s.store.cache_existing
            def get(candidates: Iterable[tuple[int,str]], revision: str) -> set[tuple[int,str]]:
                value=lookup(candidates,revision)
                self.elapsed+=1
                return value
            with patch.object(s.store,'cache_existing',side_effect=get):_ = self.invoke(s)
            self.assertEqual(self.summary()['attempted'],0)
            self.assertEqual(self.summary()['skipped_reason'],'elapsed_cap')
            self.assertEqual(self.summary()['elapsed_s'],1)

    def test_same_day_slots_never_warm_and_midnight_has_no_hourly_work(self) -> None:
        self.tick=instant('2026-10-01T23:10:00')
        with service(self.source) as s:
            _ = self.invoke(s)
            self.assertEqual(self.slots(s,'health'),[instant('2026-09-30T01:05:00'),instant('2026-09-29T01:05:00')])
            self.assertTrue(all(datetime.fromtimestamp(t,PT).date()<datetime.fromtimestamp(self.tick,PT).date()
                                for t in self.slots(s,'health')))
        self.tick=instant('2026-10-02T00:05:00')
        with service(self.source) as s:
            _ = self.invoke(s)
            self.assertEqual(self.summary()['attempted'],2)
            self.assertEqual(self.slots(s,'health')[0],instant('2026-09-30T01:05:00'))

    def test_commit_delivery_and_run_log_finish_before_warmup_deadline_exhaustion(self) -> None:
        with service(self.source) as s:
            transport=self.events.__call__;committed_rows: list[dict[str,object]]=[]
            def read(url: str, body: Mapping[str,object], headers: Mapping[str,str]) -> dict[str,"JSON"]:
                value=transport(url,body,headers);slot,kind=self.events.calls[-1]
                if slot==self.tick and kind=='health':
                    results=value['results'];columns=value['columns']
                    if not is_array(results) or not is_array(columns) or not is_array(results[0]):
                        self.fail('expected an aggregate response')
                    results[0][columns.index('cart_people_60m')]=25
                if datetime.fromtimestamp(slot,PT).minute==5:
                    self.assertEqual(s.store.load(s.namespace)[1],self.tick)
                    self.assertEqual(len(messages(s)),1)
                    self.assertTrue(all(row['status']=='sent' for row in s.store.rows()))
                    self.assertFalse(connection(s).in_transaction)
                    committed_rows.extend(dict(r) for r in s.store.sql('SELECT * FROM run_log ORDER BY detector'))
                    self.assertEqual(kind,'health');self.elapsed=self.source.deadline
                return value
            with patch.object(self.source.events,'http',read):output=self.invoke(s)
            self.assertEqual(output['state'],'committed');self.assertEqual(committed(output)['notifications'],1)
            self.assertEqual(self.summary(),dict(candidates=437,missing=437,attempted=1,cached={'health':0,'hourly':0},incomplete=1,
                                                skipped_reason='source_deadline',elapsed_s=110))
            self.assertEqual(committed_rows,[dict(r) for r in s.store.sql('SELECT * FROM run_log ORDER BY detector')])
            self.assertEqual(self.source.read_failures,[])
            self.assertEqual(self.slots(s,'health'),[])

    def test_four_slow_hourly_http_reads_end_at_144_seconds_without_retries(self) -> None:
        with service(self.source) as s:
            self.prime(s);self.elapsed=64;timeouts: list[float]=[]
            def urlopen(request: Request, timeout: float) -> io.BytesIO:
                value=self.events(request.full_url,object_value(loads(bytes_value(request.data))),{})
                if datetime.fromtimestamp(self.events.calls[-1][0],PT).minute==5:
                    self.assertLessEqual(timeout,self.source.deadline-self.elapsed)
                    timeouts.append(timeout);self.elapsed+=20
                return io.BytesIO(json.dumps(value).encode())
            with patch.object(self.source.events,'http',HTTP()),patch('monitor.http.urlopen',side_effect=urlopen):_ = self.invoke(s)
            self.assertEqual(timeouts,[20,20,20,20]);self.assertEqual(self.elapsed,144)
            self.assertEqual(self.summary(),dict(candidates=437,missing=299,attempted=1,cached={'health':0,'hourly':1},incomplete=0,
                                                skipped_reason='elapsed_cap',elapsed_s=80))

    def test_cache_payload_bytes_match_normal_cron_reads_for_both_kinds(self) -> None:
        slot=instant('2026-09-29T13:05:00')
        for kind in ('health','hourly'):
            with self.subTest(kind=kind),service(self.source) as warmed,service(self.source) as normal:
                if kind=='hourly':self.prime(warmed)
                _ = self.invoke(warmed)
                self.source.store=normal.store;self.source.begin(self.wall(),deadline=150)
                _ = past(self.source,instant('2026-10-01T13:05:00'),7 if kind=='health' else 14,kind)
                def payload(store: "StorePort") -> str:
                    return string_value(required(store.sql('SELECT payload FROM aggregate_cache WHERE tick=? AND kind=? AND revision=?',
                                     (slot,kind,self.source.revision)).fetchone())['payload'])
                self.assertEqual(payload(warmed.store),payload(normal.store))
                for field in ('hourly_warmup','read_failures','failed_reads'):
                    self.assertNotIn(field,object_value(loads(payload(warmed.store))))

    def test_warmup_failures_do_not_change_detectors_checkpoint_incidents_or_notifications(self) -> None:
        for failure in (ReadFailure('private payload url secret'),DeliveryFailure(kind='timeout'),
                        RuntimeError('private payload url secret')):
            for kind in ('health','hourly'):
                with self.subTest(kind=kind,failure=type(failure).__name__):
                    outcomes: list[object]=[]
                    for enabled in (False,True):
                        self.events=EventsHTTP()
                        with service(self.source) as s,patch.object(self.source.events,'http',self.events):
                            if kind=='hourly':self.prime(s)
                            state=initial(s.mode);m=Measurement()
                            m.active=True;m.severity='P1';m.healthy_ticks=1;m.last_tick=self.tick-300
                            m.source_failure_checks=2;m.source_failure_tick=self.tick-300
                            state['measurement']=m.to_state();incidents=Incidents(s.mode)
                            _ = incidents.evaluate('measurement',self.tick-300,
                                               {'state':'alert','severity':'P1','reasons':['source_unavailable']})
                            state['incidents']=incidents.to_state()
                            _ = s.store.acquire('seed');s.store.commit(s.namespace,'seed',0,self.tick-300,seed_state(state),[],[]);s.store.release('seed')  # pyright: ignore[reportArgumentType]  known runner checkpoint versus CommitState contract mismatch; see !138
                            transport=self.events.__call__
                            def read(url: str, body: Mapping[str,object], headers: Mapping[str,str]) -> dict[str,"JSON"]:
                                value=transport(url,body,headers);slot,query_kind=self.events.calls[-1]
                                if datetime.fromtimestamp(slot,PT).minute==5:raise failure
                                if slot==self.tick and query_kind=='health':
                                    results=value['results'];columns=value['columns']
                                    if not is_array(results) or not is_array(columns) or not is_array(results[0]):
                                        self.fail('expected an aggregate response')
                                    results[0][columns.index('cart_people_60m')]=25
                                return value
                            self.source.store=s.store if enabled else None
                            with patch.object(self.source.events,'http',read),redirect_stdout(self.stdout):output=run(self.wall(),s,started=0)
                            if enabled:
                                self.assertGreater(int_value(self.summary()['incomplete']),0)
                                self.assertEqual(sum(counts(self.summary()['cached']).values()),0)
                                self.assertNotIn('private',self.stdout.getvalue())
                            calls=[(t,k) for t,k in self.events.calls if datetime.fromtimestamp(t,PT).minute==5]
                            self.assertEqual(len(calls),len(set(calls)))
                            outcomes.append(copy.deepcopy((output,s.store.load(s.namespace),s.store.checks(s.namespace),
                                                           s.store.rows(),messages(s),self.source.read_failures)))
                    self.assertEqual(outcomes[0],outcomes[1])

    def test_one_aggregate_stdout_line_and_unchanged_measurement_shape_and_investigator(self) -> None:
        with service(self.source) as s:
            output=self.invoke(s);lines=self.stdout.getvalue().splitlines()
            self.assertEqual(len(lines),1)
            record=object_value(loads(lines[0]));self.assertEqual(set(record),{'tick','hourly_warmup'})
            self.assertEqual(record['tick'],self.tick)
            self.assertEqual(self.summary(),dict(candidates=437,missing=437,attempted=2,cached={'health':2,'hourly':0},incomplete=0,
                                                skipped_reason='slot_cap',elapsed_s=0))
            self.assertEqual(sorted(committed(output)['checks'],key=lambda r:r[1]),s.store.checks(s.namespace))
            self.assertTrue(all('hourly_warmup' not in object_value(v) for _,_,v in s.store.checks(s.namespace)))
            self.assertEqual({name for _,name,_ in s.store.checks(s.namespace)},{'measurement','order_outage','monitor_read'})
            box=HistoryBox(s)
            window: "Window"={'start':datetime.fromtimestamp(self.tick-300,PT).isoformat(),'end':datetime.fromtimestamp(self.tick+300,PT).isoformat()}
            projected=monitor_rows(box,{'window':window})
            self.assertEqual({r['detector'] for r in history_rows(projected)},{'measurement','order_outage'})

    def test_cache_error_emits_one_class_only_summary(self) -> None:
        with service(self.source) as s:
            with patch.object(s.store,'cache_existing',side_effect=RuntimeError('private url secret')):output=self.invoke(s)
            self.assertEqual(output['state'],'committed');self.assertEqual(s.store.load(s.namespace)[1],self.tick)
            self.assertEqual(self.summary(),dict(candidates=437,missing=0,attempted=0,cached={'health':0,'hourly':0},incomplete=0,
                                                skipped_reason='error',error_class='RuntimeError',elapsed_s=0))
            self.assertEqual(len(self.stdout.getvalue().splitlines()),1)
            self.assertNotIn('private',self.stdout.getvalue());self.assertEqual(self.source.read_failures,[])

    def test_stdout_failure_cannot_change_committed_run(self) -> None:
        with service(self.source) as s,patch('builtins.print',side_effect=OSError('private')):
            output=self.invoke(s)
            self.assertEqual(output['state'],'committed');self.assertEqual(s.store.load(s.namespace)[1],self.tick)
            self.assertEqual(len(self.slots(s,'health')),2)

    def test_full_eligible_cache_skips_network_and_future_revision_refills(self) -> None:
        with service(self.source) as s:
            self.prime(s,('health','hourly'));_ = self.invoke(s)
            self.assertFalse(any(datetime.fromtimestamp(t,PT).minute==5 for t,_ in self.events.calls))
            self.assertEqual(self.summary()['skipped_reason'],'cache_complete')
            self.assertEqual(self.summary()['attempted'],0)
            old=self.source.revision;self.tick+=300;self.source.revision='future-test-revision'
            _ = self.invoke(s)
            self.assertEqual(self.summary()['cached'],{'health':2,'hourly':0})
            for t in self.slots(s,'health'):
                self.assertIsNotNone(s.store.cache_get(t,'health',old))

    def test_complete_cache_uses_one_key_query_and_no_payload_or_historical_reads(self) -> None:
        with service(self.source) as s:
            self.prime(s,('health','hourly'))
            with patch.object(s.store,'sql',wraps=s.store.sql) as queries, \
                    patch.object(s.store,'cache_get',side_effect=AssertionError('payload lookup')), \
                    patch.object(self.source,'historical',wraps=self.source.historical) as history:
                value=warmup(self.source,self.tick,self.wall(),0)  # pyright: ignore[reportArgumentType]  known warm-up/live-source store capability contract mismatch; see !138
            self.assertEqual(value['skipped_reason'],'cache_complete')
            self.assertEqual(value['candidates'],437);self.assertEqual(value['missing'],0)
            self.assertEqual(queries.call_count,1)
            self.assertTrue(string_value(mock_args(queries.call_args)[0]).startswith('SELECT tick,kind FROM aggregate_cache'))
            self.assertNotIn('payload',string_value(mock_args(queries.call_args)[0]))
            self.assertEqual(history.call_count,0)

    def leave_missing(self, s: "Services", count: int) -> list[int]:
        self.prime(s,('health','hourly'))
        check=schedule(self.tick,self.tick+86400)[0]
        slots=[slot for slot in history_slots(check,7) if slot is not None and slot<=self.wall()-86400][:count]
        for slot in slots:
            _ = s.store.sql('DELETE FROM aggregate_cache WHERE tick=? AND kind=? AND revision=?',
                        (slot,'health',self.source.revision))
        self.source.begin(self.wall(),deadline=150)
        return slots

    def test_all_missing_slots_cached_reports_complete_even_at_exact_slot_cap(self) -> None:
        for count in (1,2):
            with self.subTest(count=count),service(self.source) as s:
                _ = self.leave_missing(s,count)
                value=warmup(self.source,self.tick,self.wall(),0)  # pyright: ignore[reportArgumentType]  known warm-up/live-source store capability contract mismatch; see !138
                self.assertEqual(value['missing'],count);self.assertEqual(value['attempted'],count)
                self.assertEqual(value['cached'],{'health':count,'hourly':0})
                self.assertEqual(value['incomplete'],0)
                self.assertEqual(value['skipped_reason'],'cache_complete')

    def test_all_missing_slots_attempted_with_failure_reports_attempts_incomplete(self) -> None:
        for count in (1,2):
            with self.subTest(count=count),service(self.source) as s:
                slots=self.leave_missing(s,count)
                def read(url: str, body: Mapping[str,object], headers: Mapping[str,str]) -> dict[str,"JSON"]:
                    value=self.events(url,body,headers)
                    if self.events.calls[-1][0]==slots[-1]:raise ReadFailure('fixture')
                    return value
                with patch.object(self.source.events,'http',read):
                    value=warmup(self.source,self.tick,self.wall(),0)  # pyright: ignore[reportArgumentType]  known warm-up/live-source store capability contract mismatch; see !138
                self.assertEqual(value['missing'],count);self.assertEqual(value['attempted'],count)
                self.assertEqual(value['cached'],{'health':count-1,'hourly':0})
                self.assertEqual(value['incomplete'],1)
                self.assertEqual(value['skipped_reason'],'attempts_incomplete')

    def test_slot_cap_with_unattempted_missing_slot_reports_slot_cap(self) -> None:
        with service(self.source) as s:
            slots=self.leave_missing(s,3)
            value=warmup(self.source,self.tick,self.wall(),0)  # pyright: ignore[reportArgumentType]  known warm-up/live-source store capability contract mismatch; see !138
            self.assertEqual(value['missing'],3);self.assertEqual(value['attempted'],2)
            self.assertEqual(value['cached'],{'health':2,'hourly':0})
            self.assertEqual(value['incomplete'],0)
            self.assertEqual(value['skipped_reason'],'slot_cap')
            self.assertIsNone(s.store.cache_get(slots[-1],'health',self.source.revision))

    def test_missing_cache_uses_one_inventory_and_no_payload_lookups_for_both_kinds(self) -> None:
        for kind in ('health','hourly'):
            with self.subTest(kind=kind),service(self.source) as s:
                if kind=='hourly':self.prime(s)
                else:self.source.store=s.store;self.source.begin(self.wall(),deadline=150)
                with patch.object(s.store,'cache_existing',wraps=s.store.cache_existing) as inventory, \
                        patch.object(s.store,'sql',wraps=s.store.sql) as queries, \
                        patch.object(s.store,'cache_get',side_effect=AssertionError('payload lookup')):
                    value=warmup(self.source,self.tick,self.wall(),0)  # pyright: ignore[reportArgumentType]  known warm-up/live-source store capability contract mismatch; see !138
                self.assertEqual(inventory.call_count,1)
                selects=[string_value(mock_args(call)[0]) for call in queries.call_args_list
                         if string_value(mock_args(call)[0]).startswith('SELECT')]
                self.assertEqual(len(selects),1);self.assertNotIn('payload',selects[0])
                self.assertEqual(counts(value['cached'])[kind],2)
                self.assertEqual(value['missing'],299 if kind=='hourly' else 437)
                self.assertEqual(value['candidates'],437)

    def test_summary_counts_inventory_before_filling_and_skips_query_when_elapsed(self) -> None:
        with service(self.source) as s:
            with patch.object(s.store,'cache_existing',wraps=s.store.cache_existing) as inventory:
                _ = self.invoke(s)
                self.assertEqual(self.summary()['missing'],437)
                self.tick+=300;_ = self.invoke(s)
                self.assertEqual(self.summary()['missing'],435)
                self.assertEqual(inventory.call_count,2)
                self.tick+=300;self.elapsed=65;_ = self.invoke(s)
                self.assertEqual(inventory.call_count,2)
                self.assertEqual(self.summary()['candidates'],0)
                self.assertEqual(self.summary()['missing'],0)

    def test_dst_collisions_are_inventoried_once_in_first_priority_position(self) -> None:
        self.tick=instant('2026-03-09T14:10:00')
        with service(self.source) as s:
            self.source.store=s.store;self.source.begin(self.wall(),deadline=150)
            with patch.object(s.store,'cache_existing',wraps=s.store.cache_existing) as inventory:
                _ = warmup(self.source,self.tick,self.wall(),0)  # pyright: ignore[reportArgumentType]  known warm-up/live-source store capability contract mismatch; see !138
            candidates=cache_keys(mock_args(inventory.call_args)[0])
            self.assertEqual(len(candidates),len(set(candidates)))
            recorder=RecordingSource()
            for check in schedule(self.tick,self.tick+86400):
                for kind,count in (('health',7),('hourly',14)):_ = past(recorder,check,count,kind)
            eligible=[key for key in recorder.slots if key[0]<=self.wall()-86400
                      and datetime.fromtimestamp(key[0],PT).date()<datetime.fromtimestamp(self.tick,PT).date()]
            self.assertLess(len(candidates),len(eligible))
            self.assertEqual(candidates,list(dict.fromkeys(eligible)))

    def test_folds_spring_gap_and_past_results_are_preserved(self) -> None:
        for at in (datetime(2026,11,1,1,5,tzinfo=PT,fold=0),datetime(2026,11,1,1,5,tzinfo=PT,fold=1),datetime(2026,3,9,2,5,tzinfo=PT)):
            with self.subTest(at=at.isoformat()):
                source=RecordingSource();expected: list[dict[str,int] | None]=[];slots: list[int | None]=[]
                for i in range(1,15):
                    prior=at-timedelta(days=i);slot=int(prior.timestamp()) if prior.fold==at.fold else None
                    slots.append(slot);expected.append({'tick':slot} if slot is not None else None)
                self.assertEqual(past(source,int(at.timestamp()),14,'hourly'),expected)
                self.assertEqual(list(history_slots(int(at.timestamp()),14)),slots)
        self.assertFalse(any(datetime.fromtimestamp(t,PT).hour==2 for t in schedule(instant('2026-03-08T00:00:00'),instant('2026-03-08T23:55:00'))))
        self.tick=int(datetime(2026,11,1,1,10,tzinfo=PT,fold=0).timestamp())
        with service(self.source) as s:
            _ = self.invoke(s)
            self.assertEqual(self.slots(s,'health'),[instant('2026-10-30T02:05:00'),instant('2026-10-29T02:05:00')])


class CacheInventoryTests(Offline):
    def test_inventory_filters_revision_and_exact_pairs_with_sqlite_and_postgres_placeholders(self) -> None:
        for postgres in (False,True):
            with self.subTest(postgres=postgres),service() as s:
                revision="revision' OR 1=1 --"
                for tick,kind,rev in ((1,'health',revision),(1,'hourly','old'),(2,'hourly',revision),
                                      (3,'health',revision),(4,'health',revision)):
                    s.store.cache_put(tick,kind,rev,{'unused_payload':True})
                # Exercise Store.sql's actual %s translation through an offline
                # bridge, executing the resulting statement on SQLite.
                calls: list[tuple[str,Sequence[object]]]=[]
                class Connection:
                    def execute(self, sql: str, args: Sequence[object]) -> "Cursor":
                        calls.append((sql,args))
                        return connection(s).execute(sql.replace('%s','?'),args)
                store=Store();store.postgres=postgres
                with patch.object(store,'connection',Connection(),create=True):
                    result=store.cache_existing([(1,'health'),(1,'hourly'),(2,'hourly'),(3,'hourly'),
                                             (99,'health'),(1,'health')],revision)
                self.assertEqual(result,{(1,'health'),(2,'hourly')})
                self.assertEqual(len(calls),1);sql,args=calls[0]
                self.assertNotIn('payload',sql);self.assertNotIn(revision,sql)
                marker='%s' if postgres else '?'
                self.assertEqual(sql.count(marker),5)
                self.assertEqual(args,(revision,1,2,3,99))
                self.assertEqual(required(s.store.sql('SELECT count(*) AS n FROM aggregate_cache').fetchone())['n'],5)

    def test_inventory_empty_duplicate_and_maximum_parameters_are_bounded(self) -> None:
        with service() as s,patch.object(s.store,'sql',wraps=s.store.sql) as query:
            self.assertEqual(s.store.cache_existing([], 'rev'),set());self.assertEqual(query.call_count,0)
            keys=[(t,'health') for t in range(MAX_CACHE_TICKS)]
            self.assertEqual(s.store.cache_existing(keys+keys,'rev'),set())
            self.assertEqual(query.call_count,1)
            self.assertEqual(len(tuple_value(mock_args(query.call_args)[1])),513)
            with self.assertRaises(ValueError):_ = s.store.cache_existing(keys+[(MAX_CACHE_TICKS,'health')],'rev')
            self.assertEqual(query.call_count,1)
