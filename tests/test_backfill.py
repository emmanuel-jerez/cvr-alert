"""Network-blocked backfill tests with fake sources, databases and clocks."""
import argparse
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date,datetime,timedelta
import io
import os
from types import SimpleNamespace
from typing import TYPE_CHECKING, LiteralString, Protocol, TypedDict, Unpack, override
import unittest
from unittest.mock import Mock,patch

from monitor import backfill
from monitor.core.detectors import SourceHealth
from monitor.core.timegrid import PT,checks
from monitor.http import DeliveryFailure,ReadFailure
from monitor.offline import no_network
from monitor.runner import past
from monitor.sources import LiveSource,Snapshot
from monitor.store import PostgresStore
from monitor.core.state import dumps

if TYPE_CHECKING:
    from monitor.shopify import OrderRead
    from monitor.store import Row

    type Slot = tuple[int, str]
    type CacheKey = tuple[int, str, str]
    type Read = Callable[[str, int, OrderRead | None], object]


class Flags(TypedDict, total=False):
    expect_revision: str
    dry_run: bool
    limit: int | None
    horizon_days: int
    start_date: date
    pause: float
    retries: int
    max_queries_per_hour: int
    backoff: float
    max_consecutive_failures: int


class Arguments(argparse.Namespace):
    def __init__(self, **values: Unpack[Flags]) -> None:
        super().__init__(**values)
        self.expect_revision: str
        self.dry_run: bool
        self.limit: int | None
        self.horizon_days: int
        self.start_date: date
        self.pause: float
        self.retries: int
        self.max_queries_per_hour: int
        self.backoff: float
        self.max_consecutive_failures: int


# Partial historical failure metadata is valid for BackfillSource, but is not a
# production ReadFailureEntry. Keep the same dataclass fields and asdict payload.
@dataclass
class FixtureSnapshot:
    health: dict[str, int | float] | None = None
    hourly: dict[str, int | float] | None = None
    ingestion: dict[str, int | float] | None = None
    diagnostics: dict[str, object] = field(default_factory=dict)
    source: SourceHealth | None = None
    capture_available: bool = True
    reconstructed: bool = False
    read_failures: list[Mapping[str, object]] = field(default_factory=list)
    failed_reads: list[str] = field(default_factory=list)


class CallArguments(Protocol):
    @property
    def args(self) -> tuple[object, ...]: ...


def is_postgres_subclass(cls: type[object]) -> bool:
    return issubclass(cls,PostgresStore)


def class_members(cls: type[object]) -> Mapping[str, object]:
    return vars(cls)


def arguments(call: CallArguments) -> tuple[object, ...]:
    return call.args


class EventsMock:
    def __init__(self,read: "Read") -> None:
        self.http: Mock=Mock()
        self.read: Mock=Mock(side_effect=read)


class CursorMock:
    def __init__(self) -> None:self.fetchone: Mock=Mock()


class ConnectionMock:
    def __init__(self) -> None:
        self.execute: Mock=Mock()
        self.close: Mock=Mock()


REVISION='a7fee7f9ffed8687'+'0'*48
PRIVATE='payload-token-person-order-https://private.invalid'


def epoch(value: str) -> float:return datetime.fromisoformat(value).replace(tzinfo=PT).timestamp()


def options(**changes: Unpack[Flags]) -> Arguments:
    values: Flags = {'expect_revision':REVISION[:16],'dry_run':False,'limit':2,'horizon_days':7,
                     'start_date':date(2026,9,16),'pause':5,'retries':1,'max_queries_per_hour':300,
                     'backoff':120,'max_consecutive_failures':3}
    values.update(changes);return Arguments(**values)


class SnapshotChanges(TypedDict, total=False):
    health: dict[str, int | float] | None
    hourly: dict[str, int | float] | None
    ingestion: dict[str, int | float] | None
    diagnostics: dict[str, object]
    source: SourceHealth | None
    capture_available: bool
    reconstructed: bool
    read_failures: list[Mapping[str, object]]
    failed_reads: list[str]


def snapshot(**changes: Unpack[SnapshotChanges]) -> FixtureSnapshot:
    values: SnapshotChanges = {'health':{'orders_3h':2},'hourly':{'cohort':1000},'ingestion':{'tick':1},
                               'source':SourceHealth(1,True,True,1,True,'fixture'),'diagnostics':{'top':PRIVATE}}
    values.update(changes);return FixtureSnapshot(**values)


def expected_slots(tick: int,count: int,kind: str) -> "list[Slot]":
    at=datetime.fromtimestamp(tick,PT);slots: "list[Slot]"=[]
    for i in range(1,count+1):
        prior=at-timedelta(days=i)
        if prior.fold==at.fold:slots.append((int(prior.timestamp()),kind))
    return slots


class CacheReader(Protocol):
    def cache_get(self, tick: int, kind: str, revision: str) -> object: ...


class FakeClock:
    def __init__(self,now: float) -> None:
        self.now: float=now;self.elapsed: float=0;self.waits: list[float]=[]
    def __call__(self) -> float:return self.now
    def monotonic(self) -> float:return self.elapsed
    def sleep(self,seconds: float) -> None:
        self.waits.append(seconds);self.now+=seconds;self.elapsed+=seconds


class FakeCursor:
    rowcount: int=0
    def __init__(self, row: "Callable[[], Row | None]") -> None:self.row: "Callable[[], Row | None]"=row
    def fetchone(self) -> "Row | None":return self.row()
    def fetchall(self) -> "Sequence[Row]":
        row=self.fetchone()
        return [] if row is None else [row]
    def __iter__(self) -> "Iterator[Row]":return iter(self.fetchall())


class FakeStore:
    postgres: bool=True
    # Use the actual production descriptor without applying it to an unrelated class.
    @property
    def clock(self) -> LiteralString:
        store=PostgresStore.__new__(PostgresStore);store.postgres=self.postgres
        return store.clock
    def __init__(self) -> None:
        self.data: "dict[CacheKey, object]"={};self.reads: "list[CacheKey]"=[];self.writes: "list[CacheKey]"=[]
        self.closed: bool=False;self.write_error: Exception | None=None
        self.sql_reads: list[str]=[];self.holder: str='';self.expires_at: float=0
        self.db_clock: Callable[[], float]=lambda:0;self.sql_error: Exception | None=None
    def cache_get(self,tick: int,kind: str,revision: str) -> object:
        self.reads.append((tick,kind,revision));return self.data.get((tick,kind,revision))
    def cache_put(self,tick: int,kind: str,revision: str,payload: object) -> None:
        self.writes.append((tick,kind,revision))
        if self.write_error:raise self.write_error
        _ = self.data.setdefault((tick,kind,revision),payload)
    def sql(self,sql: LiteralString) -> FakeCursor:
        self.sql_reads.append(sql)
        if self.sql_error:raise self.sql_error
        return FakeCursor(lambda:{'active':bool(self.holder and self.expires_at>self.db_clock())})
    def close(self) -> None:self.closed=True


class FakeSource:
    revision: str=REVISION
    def __init__(self,store: "backfill.CachePort") -> None:
        self.store: "backfill.CachePort | None"=store
        self.begins: list[tuple[int, float | None]]=[];self.reads: "list[Slot]"=[]
        self.responses: list[Snapshot | FixtureSnapshot | Exception]=[]
        self.read_failures: list[Mapping[str, object]]=[]
    def begin(self,now: int,deadline: float | None=None) -> None:
        self.begins.append((now,deadline));self.read_failures=[]
    def historical(self,tick: int,hourly: bool=False) -> Snapshot | FixtureSnapshot:
        kind='hourly' if hourly else 'health';self.reads.append((tick,kind))
        value=self.responses.pop(0) if self.responses else snapshot()
        if isinstance(value,Exception):raise value
        if backfill.complete(value,kind):
            if self.store is None:raise AssertionError('fake source requires its cache writer')
            self.store.cache_put(tick,kind,self.revision,asdict(value))
        return value


class Offline(unittest.TestCase):
    @override
    def __init__(self,methodName: str='runTest') -> None:
        super().__init__(methodName)
        self.now: float=0
        self.clock: FakeClock=FakeClock(0)
        self.store: FakeStore=FakeStore()
        self.source: FakeSource=FakeSource(self.store)
        self.output: io.StringIO=io.StringIO()
        self.live: LiveSource | None=None

    @override
    def setUp(self) -> None:
        # enterContext retains the same network guard and cleanup on every outcome.
        _ = self.enterContext(no_network())
        self.now=epoch('2026-10-01T12:02:00');self.clock=FakeClock(self.now)
        self.store=FakeStore();self.store.db_clock=self.clock
        self.source=FakeSource(self.store);self.output=io.StringIO();self.live=None
    def run_backfill(self,**flags: Unpack[Flags]) -> int:
        return backfill.run(options(**flags),self.store,self.source,clock=self.clock,
                            sleep=self.clock.sleep,monotonic=self.clock.monotonic,output=self.output)
    def only_hourly(self) -> None:
        revision=self.live.revision if self.live is not None else self.source.revision
        work=backfill.plan(self.store,revision,self.now)
        for tick,kind in work.targets:
            if kind=='health':self.store.data[tick,kind,revision]={'cached':True}
    def live_source(self,read: "Read") -> EventsMock:
        events=EventsMock(read)
        self.live=LiveSource(events,backfill.WarehouseOrders(),store=self.store)
        # Preserve the original fake's float epoch values; production's clock
        # annotation is narrower than the timestamp values these tests supply.
        _ = self.enterContext(patch.object(self.live,'clock',self.clock))
        return events
    def live_implementation(self) -> LiveSource:
        if self.live is None:self.fail('live_source must initialize the live implementation')
        return self.live
    def run_live(self,**flags: Unpack[Flags]) -> int:
        live=self.live_implementation()
        with patch('monitor.sources.time.monotonic',self.clock.monotonic):
            return backfill.run(options(**{**flags,'expect_revision':live.revision}),self.store,
                                live,clock=self.clock,sleep=self.clock.sleep,
                                monotonic=self.clock.monotonic,output=self.output)


class PlanningTests(Offline):
    def test_target_union_independently_computed_including_dst(self) -> None:
        for start in ('2026-10-01T12:05:00','2026-10-31T00:00:00','2026-03-07T00:00:00'):
            with self.subTest(start=start):
                now=epoch(start);at=datetime.fromtimestamp(now,PT)
                through=(at+timedelta(days=7)).timestamp();day=at.date();scheduled: list[int]=[];expected: "set[Slot]"=set()
                cutoff=at.date()-timedelta(days=30)
                while day<=datetime.fromtimestamp(through,PT).date():
                    for check in checks(day):
                        tick=int(check.timestamp())
                        if now<=tick<=through:
                            scheduled.append(tick)
                            for slot in expected_slots(tick,7,'health')+expected_slots(tick,14,'hourly'):
                                if slot[0]<=now-86400 and cutoff<=datetime.fromtimestamp(slot[0],PT).date()<at.date():expected.add(slot)
                    day+=timedelta(days=1)
                work=backfill.plan(self.store,REVISION,now,7,cutoff)
                self.assertEqual(work.checks,scheduled);self.assertEqual(work.targets,expected)
                self.assertEqual(set(work.slots),expected);self.assertEqual(len(work.slots),len(expected))

    def test_recorded_slots_equal_past_actual_calls_and_keep_fold_policy(self) -> None:
        for at in (datetime(2026,10,1,13,5,tzinfo=PT),datetime(2026,11,1,1,5,tzinfo=PT,fold=1),
                   datetime(2026,3,9,2,5,tzinfo=PT)):
            for kind,count in (('health',7),('hourly',14)):
                tick=int(at.timestamp());calls: "list[Slot]"=[]
                class HistoricalFake:
                    def historical(self,tick: int,hourly: bool=False) -> Snapshot:
                        calls.append((tick,'hourly' if hourly else 'health'))
                        return Snapshot(health={'tick':tick},hourly={'tick':tick},ingestion={'tick':1},
                                        source=SourceHealth(1,True,True,1,True,'fixture'),diagnostics={'top':PRIVATE})
                rows=past(HistoricalFake(),tick,count,kind)
                self.assertEqual(backfill.requested_slots(tick,count,kind),expected_slots(tick,count,kind))
                self.assertEqual(calls,backfill.requested_slots(tick,count,kind))
                self.assertEqual(rows,[None]*count if at.fold else [{'tick':slot[0]} for slot in calls])

    def test_freshness_exact_24h_cutoff_inclusive_for_both_kinds(self) -> None:
        now=epoch('2026-10-01T12:05:00');cutoff=int(now-86400)
        work=backfill.plan(self.store,REVISION,now)
        for kind in ('health','hourly'):
            self.assertIn((cutoff,kind),work.targets)
            self.assertNotIn((cutoff+3600,kind),work.targets)
            self.assertTrue(all(tick<=cutoff for tick,k in work.targets if k==kind))
        earlier=backfill.plan(self.store,REVISION,now-1)
        for kind in ('health','hourly'):self.assertNotIn((cutoff,kind),earlier.targets)

    def test_prior_date_is_retained_for_warehouse_on_25_hour_day(self) -> None:
        now=epoch('2026-11-01T23:59:00')
        work=backfill.plan(self.store,REVISION,now,7,date(2026,10,1))
        self.assertTrue(all(datetime.fromtimestamp(tick,PT).date()<date(2026,11,1) for tick,_ in work.targets))

    def test_start_date_inclusive_and_no_same_day_slots(self) -> None:
        work=backfill.plan(self.store,REVISION,self.now,7,date(2026,9,25))
        dates={datetime.fromtimestamp(tick,PT).date() for tick,_ in work.targets}
        self.assertEqual(min(dates),date(2026,9,25));self.assertEqual(max(dates),date(2026,9,30))

    def test_cached_exclusion_kind_and_revision_isolation(self) -> None:
        original=backfill.plan(self.store,REVISION,self.now);one,two=original.slots[:2]
        self.store.data[*one,REVISION]={'cached':True}
        self.store.data[*two,'old']={'cached':True}
        work=backfill.plan(self.store,REVISION,self.now)
        self.assertNotIn(one,work.slots);self.assertIn(two,work.slots)
        self.assertIn((one[0],'hourly'),work.slots);self.assertEqual(work.cached,{one})

    def test_health_before_hourly_seven_days_each_check_then_pass_two(self) -> None:
        work=backfill.plan(self.store,REVISION,self.now)
        windows=[([s for s in expected_slots(tick,7,'health') if s in work.targets],
                  [s for s in expected_slots(tick,14,'hourly') if s in work.targets]) for tick in work.checks]
        health,hourly=windows[0]
        self.assertEqual(work.slots[:len(health)],health)
        self.assertEqual(work.slots[len(health):len(health)+7],hourly[:7])
        for slot in hourly[:3]:self.store.data[*slot,REVISION]={'cached':True}
        work=backfill.plan(self.store,REVISION,self.now);covered=set(work.cached);expected: "list[Slot]"=[]
        for health,hourly in windows:
            missing=[s for s in health if s not in covered];expected.extend(missing);covered.update(missing)
            needed=max(0,7-len(covered.intersection(hourly)))
            missing=[s for s in hourly if s not in covered][:needed];expected.extend(missing);covered.update(missing)
        pass_one=len(expected)
        for _,hourly in windows:
            missing=[s for s in hourly if s not in covered];expected.extend(missing);covered.update(missing)
        self.assertEqual(work.slots,expected)
        remaining=windows[0][1][7:14]
        self.assertEqual(work.slots[pass_one:pass_one+len(remaining)],remaining)


class AdmissionTests(Offline):
    def test_clock_window_boundaries(self) -> None:
        expected={'12:00:00':75,'12:01:14':1,'12:01:15':0,'12:03:59':0,
                  '12:04:00':270,'12:05:00':210,'12:06:15':135,'12:08:29':1,
                  '12:08:30':0,'12:10:00':75,'12:11:15':0,'00:04:00':270}
        for wall,wait in expected.items():self.assertEqual(backfill.throttle_wait(epoch('2026-10-01T'+wall)),wait)

    def test_active_lease_waits_using_db_clock_then_rechecks_windows(self) -> None:
        self.store.holder=PRIVATE
        self.store.db_clock=lambda:self.clock.now+1_000_000
        self.store.expires_at=self.store.db_clock()+125
        self.assertEqual(self.run_backfill(),0)
        self.assertEqual(self.source.begins[0][0],epoch('2026-10-01T12:08:30'))
        self.assertGreater(len(self.store.sql_reads),2)
        self.assertTrue(all(query.startswith('SELECT ') and 'clock_timestamp()' in query for query in self.store.sql_reads))
        self.assertNotIn(PRIVATE,self.output.getvalue())

    def test_expired_and_empty_leases_do_not_wait(self) -> None:
        for holder,expires in ((PRIVATE,self.now-1),('',self.now+500)):
            self.store.holder=holder;self.store.expires_at=expires
            self.assertFalse(backfill.lease_active(self.store))
        self.assertEqual(self.run_backfill(),0);self.assertEqual(self.clock.waits,[5])

    def test_lease_read_failure_aborts_before_any_source_read(self) -> None:
        self.store.sql_error=PermissionError(PRIVATE)
        self.assertEqual(self.run_backfill(),1)
        self.assertEqual(self.source.reads,[]);self.assertEqual(self.store.writes,[])
        self.assertIn('lease_check_failed',self.output.getvalue());self.assertNotIn(PRIVATE,self.output.getvalue())

    def test_throttle_fresh_deadlines_pause_and_serial_slots(self) -> None:
        self.clock.now=epoch('2026-10-01T12:04:00')
        self.assertEqual(self.run_backfill(),0)
        self.assertEqual(self.source.begins[0],(epoch('2026-10-01T12:08:30'),420))
        self.assertEqual(self.source.begins[1][0]-self.source.begins[0][0],5)
        self.assertTrue(all(backfill.throttle_wait(now)==0 for now,_ in self.source.begins))
        self.assertLessEqual(max(self.clock.waits),60)

    def test_rolling_query_cap_counts_health_attempts_and_retries(self) -> None:
        self.source.responses=[Snapshot(),snapshot(),snapshot()]
        self.assertEqual(self.run_backfill(max_queries_per_hour=4),0)
        self.assertEqual(len(self.source.reads),3)
        self.assertGreaterEqual(self.source.begins[2][0]-self.source.begins[0][0],3600)
        self.assertIn('queries_reserved=6',self.output.getvalue())
        self.assertTrue(all(backfill.throttle_wait(now)==0 for now,_ in self.source.begins))

    def test_hourly_cost_four_and_completion_timestamp_is_conservative(self) -> None:
        self.only_hourly()
        self.assertEqual(self.run_backfill(max_queries_per_hour=4),0)
        self.assertTrue(all(kind=='hourly' for _,kind in self.source.reads))
        self.assertGreaterEqual(self.source.begins[1][0]-self.source.begins[0][0],3600)
        budget=backfill.QueryBudget(4,self.clock.monotonic)
        self.clock.sleep(150);budget.charge(4)
        self.clock.sleep(3450);self.assertEqual(budget.wait(4),150)
        self.clock.sleep(150);self.assertEqual(budget.wait(4),0)

    def test_budget_waits_for_enough_charges_not_just_first_expiry(self) -> None:
        budget=backfill.QueryBudget(6,self.clock.monotonic)
        budget.charge(2);self.clock.sleep(10);budget.charge(4)
        self.assertEqual(budget.wait(4),3600)
        self.clock.sleep(3590);self.assertEqual(budget.wait(4),10)


class ExecutionTests(Offline):
    def test_dry_run_both_kinds_cache_reads_no_provider_writes_or_lease_reads(self) -> None:
        self.assertEqual(self.run_backfill(dry_run=True,limit=None),0)
        self.assertTrue(self.store.reads);self.assertEqual(self.store.writes,[])
        self.assertEqual(self.source.reads,[]);self.assertEqual(self.source.begins,[])
        self.assertEqual(self.store.sql_reads,[]);self.assertEqual(self.clock.waits,[])
        for kind in ('health','hourly'):self.assertIn('plan kind='+kind,self.output.getvalue())
        self.assertIn('summary dry_run=true processed=0',self.output.getvalue())

    def test_revision_mismatch_refuses_before_plan_or_writes(self) -> None:
        with self.assertRaises(backfill.RevisionMismatch):_ = self.run_backfill(expect_revision='bad')
        self.assertEqual(self.store.reads,[]);self.assertEqual(self.store.writes,[])

    def test_first_write_error_aborts_no_retry_or_next_slot(self) -> None:
        self.store.write_error=PermissionError(PRIVATE)
        self.assertEqual(self.run_backfill(limit=10,retries=5),1)
        self.assertEqual(len(self.store.writes),1);self.assertEqual(len(self.source.reads),1)
        text=self.output.getvalue();self.assertIn('outcome=error:PermissionError',text)
        self.assertIn('aggregate_cache_write_failed',text);self.assertNotIn(PRIVATE,text)

    def test_distinct_shopify_error_is_fatal_even_with_many_retries(self) -> None:
        with self.assertRaises(backfill.UnexpectedShopifyRead):_ = backfill.WarehouseOrders().read()
        self.source.responses=[backfill.UnexpectedShopifyRead()]
        self.assertEqual(self.run_backfill(limit=10,retries=5),1)
        self.assertEqual(len(self.source.reads),1);self.assertEqual(self.store.writes,[])
        self.assertIn('unexpected_shopify_read',self.output.getvalue())

    def test_live_path_accident_aborts_without_posthog_or_cache_write(self) -> None:
        events=self.live_source(lambda kind,tick,orders: snapshot())
        self.live_implementation().clock=lambda:int(self.now)-14*86400
        self.assertEqual(self.run_live(limit=10),1)
        events.read.assert_not_called();self.assertEqual(self.store.writes,[])
        self.assertIn('outcome=error:UnexpectedShopifyRead',self.output.getvalue())

    def test_incomplete_retry_bound_and_continue_with_next_slot(self) -> None:
        self.source.responses=[Snapshot(),Snapshot(),snapshot()]
        self.assertEqual(self.run_backfill(),1)
        self.assertEqual(len(self.source.reads),3);self.assertEqual(len(self.store.writes),1)
        self.assertEqual(self.source.reads[0],self.source.reads[1])
        self.assertNotEqual(self.source.reads[1],self.source.reads[2])
        self.assertIn('cached=1 already_cached=0 incomplete=1 error=0',self.output.getvalue())

    def test_consecutive_slot_failures_abort_at_three_not_three_attempts(self) -> None:
        self.source.responses=[Snapshot()]*10
        self.assertEqual(self.run_backfill(limit=10),1)
        self.assertEqual(len(self.source.reads),6);self.assertEqual(self.store.writes,[])
        self.assertIn('summary processed=3 aborted=true',self.output.getvalue())
        self.assertIn('consecutive_failures=3',self.output.getvalue())

    def test_success_resets_failure_streak_and_errors_are_sanitized(self) -> None:
        self.source.responses=[ValueError(PRIVATE),snapshot(),Snapshot(),Snapshot(),Snapshot()]
        self.assertEqual(self.run_backfill(limit=10,retries=0),1)
        self.assertEqual(len(self.source.reads),5)
        text=self.output.getvalue();self.assertIn('outcome=error:ValueError',text)
        self.assertIn('summary processed=5 aborted=true',text);self.assertNotIn(PRIVATE,text)

    def test_concurrent_cron_fill_is_skipped_and_uncharged(self) -> None:
        def wrap_cache_get(store: CacheReader) -> Callable[[int, str, str], object]:
            original=store.cache_get;counts: dict[tuple[int, str], int]={}
            def cache_get(tick: int, kind: str, revision: str) -> object:
                key=(tick,kind);counts[key]=counts.get(key,0)+1
                return {'from_cron':True} if counts[key]>1 else original(tick,kind,revision)
            return cache_get
        _ = self.enterContext(patch.object(self.store,'cache_get',wrap_cache_get(self.store)))
        self.assertEqual(self.run_backfill(),0);self.assertEqual(self.source.reads,[])
        self.assertEqual(self.store.writes,[]);self.assertIn('queries_reserved=0',self.output.getvalue())
        self.assertEqual(self.output.getvalue().count('outcome=already_cached'),2)

    def test_zero_limit_and_aggregate_only_output_includes_kind(self) -> None:
        self.assertEqual(self.run_backfill(limit=0),0);self.assertEqual(self.source.reads,[])
        self.output: io.StringIO=io.StringIO();self.assertEqual(self.run_backfill(),0)
        text=self.output.getvalue()
        for label in ('orders_3h','cohort','diagnostics','top','token','https://',PRIVATE):self.assertNotIn(label,text)
        self.assertEqual(text.count('outcome=cached'),2);self.assertIn('kind=health outcome=',text)
        self.assertIn('elapsed_s=',text);self.assertIn('summary processed=2',text)

    def test_live_source_two_health_four_hourly_queries_warehouse_only(self) -> None:
        def read(kind: str,tick: int,orders: "OrderRead | None") -> object:
            _ = kind
            self.assertIsNone(orders);return {'tick':tick}
        events=self.live_source(read)
        self.assertEqual(self.run_live(limit=1),0)
        self.assertEqual([arguments(call)[0] for call in events.read.call_args_list],['health','ingestion'])
        self.assertEqual(self.store.writes[0][1],'health')
        self.only_hourly();events.read.reset_mock();self.output=io.StringIO()
        self.assertEqual(self.run_live(limit=1),0)
        self.assertEqual([arguments(call)[0] for call in events.read.call_args_list],['health','ingestion','hourly','diagnostics'])
        self.assertEqual(self.store.writes[-1][1],'hourly')

    def test_live_incomplete_snapshot_never_cached(self) -> None:
        def read(kind: str,tick: int,orders: "OrderRead | None") -> object:
            _ = orders
            if kind=='health':raise ReadFailure(PRIVATE)
            return {'tick':tick}
        events=self.live_source(read)
        self.assertEqual(self.run_live(limit=1),1);self.assertEqual(events.read.call_count,4)
        self.assertEqual(self.store.writes,[]);self.assertNotIn(PRIVATE,self.output.getvalue())

    def test_prior_day_429_503_observed_backoff_honors_retry_after(self) -> None:
        for status,retry,expected in ((429,180,180),(503,0,120)):
            with self.subTest(status=status):
                self.store: FakeStore=FakeStore();self.store.db_clock=self.clock;self.output=io.StringIO();calls: list[str]=[]
                def read(kind: str,tick: int,orders: "OrderRead | None") -> object:
                    _ = orders
                    calls.append(kind)
                    if len(calls)==1:raise DeliveryFailure(kind='http',http_status=status,retry_after=retry)
                    return {'tick':tick}
                _ = self.live_source(read)
                self.assertEqual(self.run_live(limit=1),0)
                self.assertEqual(len(calls),4);self.assertEqual(len(self.store.writes),1)
                self.assertIn(f'backoff_s={expected}',self.output.getvalue())
                self.assertEqual(self.live_implementation().read_failures,[])  # Historical reads need the adapter wrapper.

    def test_optional_diagnostic_503_still_backs_off_after_complete_slot(self) -> None:
        def read(kind: str,tick: int,orders: "OrderRead | None") -> object:
            _ = orders
            if kind=='diagnostics':raise DeliveryFailure(kind='http',http_status=503,retry_after=150)
            return {'tick':tick}
        _ = self.live_source(read);self.only_hourly()
        self.assertEqual(self.run_live(limit=1),0)
        self.assertIn('outcome=cached',self.output.getvalue());self.assertIn('backoff_s=150',self.output.getvalue())
        self.assertEqual(len(self.store.writes),1)

    def test_existing_diagnostics_backoff_and_other_status_no_backoff(self) -> None:
        self.source.responses=[snapshot(read_failures=[{'http_status':503,'retry_after_s':240}])]
        self.assertEqual(self.run_backfill(limit=1),0)
        self.assertIn('backoff_s=240',self.output.getvalue())
        self.assertEqual(backfill.backoff_seconds([{'http_status':500,'retry_after_s':240}],120),0)
        self.assertEqual(backfill.backoff_seconds([{'http_status':429,'retry_after_s':float('inf')}],120),120)


class StoreAndCLITests(Offline):
    def psycopg(self,connection: ConnectionMock) -> tuple[dict[str, SimpleNamespace], Mock, object]:
        row_factory=object();connect=Mock(return_value=connection)
        modules={'psycopg':SimpleNamespace(connect=connect),'psycopg.rows':SimpleNamespace(dict_row=row_factory)}
        return modules,connect,row_factory

    def test_subclass_overrides_only_init_and_production_cache_methods_identical(self) -> None:
        self.assertTrue(is_postgres_subclass(backfill.CacheStore))
        self.assertIs(backfill.CacheStore.cache_get,PostgresStore.cache_get)
        self.assertIs(backfill.CacheStore.cache_put,PostgresStore.cache_put)
        self.assertEqual({key for key,value in class_members(backfill.CacheStore).items() if callable(value)},{'__init__'})
        connection=ConnectionMock();cursor=CursorMock();connection.execute.return_value=cursor
        cursor.fetchone.return_value={'payload':dumps({'count':4})}
        modules,connect,row_factory=self.psycopg(connection)
        with patch.dict('sys.modules',modules),patch.dict(os.environ,{'BACKFILL_DATABASE_URL':PRIVATE},clear=True):
            store=backfill.CacheStore();self.assertEqual(store.cache_get(1,'hourly',REVISION),{'count':4})
            store.cache_put(1,'hourly',REVISION,{'count':4});store.close()
        connect.assert_called_once_with(PRIVATE,autocommit=True,row_factory=row_factory,connect_timeout=10,prepare_threshold=None)
        statements=[arguments(call)[0] for call in connection.execute.call_args_list]
        self.assertEqual(statements,['SELECT payload FROM aggregate_cache LIMIT 0',
            'SELECT payload FROM aggregate_cache WHERE tick=%s AND kind=%s AND revision=%s',
            'BEGIN','INSERT INTO aggregate_cache VALUES (%s,%s,%s,%s) ON CONFLICT(tick,kind,revision) DO NOTHING','COMMIT'])
        self.assertEqual(arguments(connection.execute.call_args_list[3])[1],(1,'hourly',REVISION,dumps({'count':4})))
        connection.close.assert_called_once()

    def test_store_table_read_failure_closes_without_ddl(self) -> None:
        connection=ConnectionMock();connection.execute.side_effect=RuntimeError(PRIVATE)
        modules,_,_=self.psycopg(connection)
        with patch.dict('sys.modules',modules),patch.dict(os.environ,{'BACKFILL_DATABASE_URL':PRIVATE},clear=True):
            with self.assertRaises(RuntimeError):_ = backfill.CacheStore()
        connection.close.assert_called_once()
        connection.execute.assert_called_once_with('SELECT payload FROM aggregate_cache LIMIT 0',())

    def test_production_insert_rollback_then_external_guard_sanitizes(self) -> None:
        store=backfill.CacheStore.__new__(backfill.CacheStore)
        connection=ConnectionMock()
        def execute(query: str,args: object) -> None:
            _ = args
            if query.startswith('INSERT'):raise PermissionError(PRIVATE)
        connection.execute.side_effect=execute
        with patch.object(store,'connection',connection,create=True):
            with self.assertRaises(backfill.CacheWriteError) as error:
                backfill.CacheWriter(store).cache_put(1,'health',REVISION,{'count':4})
        self.assertEqual(error.exception.error_class,'PermissionError');self.assertNotIn(PRIVATE,str(error.exception))
        self.assertEqual(arguments(connection.execute.call_args_list[-1])[0],'ROLLBACK')

    def test_lease_uses_production_database_clock_and_missing_row_refuses(self) -> None:
        store=FakeStore()
        cursor=CursorMock();sql=Mock(return_value=cursor)
        cursor.fetchone.return_value={'active':True}
        with patch.object(store,'sql',sql):
            self.assertTrue(backfill.lease_active(store))
            sql.assert_called_once_with("SELECT holder<>'' AND expires_at>EXTRACT(EPOCH FROM clock_timestamp()) AS active FROM monitor_lease WHERE id=1")
            cursor.fetchone.return_value=None
            with self.assertRaises(backfill.LeaseReadError):_ = backfill.lease_active(store)

    def test_main_dry_run_no_key_network_or_writes_closes_store(self) -> None:
        with patch.dict(os.environ,{},clear=True),patch.object(backfill,'CacheStore',return_value=self.store),patch('sys.stdout',self.output):
            self.assertEqual(backfill.main(options(dry_run=True)),0)
        self.assertTrue(self.store.closed);self.assertEqual(self.store.writes,[]);self.assertEqual(self.store.sql_reads,[])

    def test_main_mismatch_before_connect_and_setup_errors_sanitized(self) -> None:
        with patch.dict(os.environ,{},clear=True),patch.object(backfill,'CacheStore') as constructor,patch('sys.stdout',self.output):
            self.assertEqual(backfill.main(options(expect_revision='bad')),1)
        constructor.assert_not_called();self.assertIn('revision mismatch',self.output.getvalue())
        with patch.object(backfill,'CacheStore',side_effect=RuntimeError(PRIVATE)),patch('sys.stdout',self.output):
            self.assertEqual(backfill.main(options(dry_run=True)),1)
        self.assertIn('error:RuntimeError',self.output.getvalue());self.assertNotIn(PRIVATE,self.output.getvalue())

    def test_parser_defaults_required_revision_new_flags_and_sanitized_validation(self) -> None:
        parser=argparse.ArgumentParser();commands=parser.add_subparsers(dest='command',required=True);backfill.add_parser(commands)
        args=parser.parse_args(['backfill-history','--expect-revision',REVISION[:16]],namespace=Arguments())
        self.assertEqual(args.max_queries_per_hour,300);self.assertEqual(args.backoff,120)
        self.assertEqual(args.max_consecutive_failures,3);self.assertEqual(args.retries,1)
        self.assertEqual(args.horizon_days,7);self.assertEqual(args.start_date,date(2026,9,16))
        for extra in ([],['--expect-revision',REVISION[:16],'--limit','-1'],['--expect-revision',REVISION[:16],'--pause','nan'],
                      ['--expect-revision',REVISION[:16],'--max-queries-per-hour','3'],['--expect-revision',REVISION[:16],'--backoff','-1'],
                      ['--expect-revision',REVISION[:16],'--max-consecutive-failures','0'],['--expect-revision',REVISION[:16],'--start-date',PRIVATE]):
            errors=io.StringIO()
            with patch('sys.stderr',errors),self.assertRaises(SystemExit):_ = parser.parse_args(['backfill-history']+extra)
            self.assertNotIn(PRIVATE,errors.getvalue())

    def test_parser_rejects_too_short_revision_prefix_accepts_twelve_characters(self) -> None:
        parser=argparse.ArgumentParser();commands=parser.add_subparsers(dest='command',required=True);backfill.add_parser(commands)
        errors=io.StringIO()
        with patch('sys.stderr',errors),self.assertRaises(SystemExit) as caught:
            _ = parser.parse_args(['backfill-history','--expect-revision',REVISION[:11]])
        self.assertEqual(caught.exception.code,2)
        self.assertIn('12-64 lowercase hex characters',errors.getvalue())
        args=parser.parse_args(['backfill-history','--expect-revision',REVISION[:12]],namespace=Arguments())
        self.assertEqual(args.expect_revision,REVISION[:12])
