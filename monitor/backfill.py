"""Operator-only, serial warm-up of hourly and H:05 health aggregate history."""
from collections import deque
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import math
import os
import sys
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import sqlite3
    import psycopg
    from psycopg.rows import DictRow
    import argparse
    from collections.abc import Callable, Iterable, Mapping
    from typing import Literal, LiteralString, Never, Protocol, TextIO, TypeGuard, Unpack, overload
    from .shopify import OrderRead
    from .store import Cursor
    from .sources import AggregateCache

    type Slot = tuple[int, str]
    type Failure = Mapping[str, object]
    CachePort = AggregateCache

    class LeasePort(Protocol):
        @property
        def clock(self) -> LiteralString: ...
        def sql(self, sql: LiteralString) -> Cursor: ...

    class BackfillStore(CachePort, LeasePort, Protocol):
        pass

    class Commands(Protocol):
        def add_parser(self, name: str, *, description: str | None) -> argparse.ArgumentParser: ...

    class Options(Protocol):
        expect_revision: str
        horizon_days: int
        start_date: date
        limit: int | None
        dry_run: bool
        max_queries_per_hour: int
        pause: float
        retries: int
        backoff: float
        max_consecutive_failures: int

    class SnapshotView(Protocol):
        @property
        def health(self) -> object: ...
        @property
        def hourly(self) -> object: ...
        @property
        def ingestion(self) -> object: ...
        @property
        def capture_available(self) -> bool: ...
        @property
        def source(self) -> "SourceView | None": ...
        @property
        def read_failures(self) -> Iterable[Failure]: ...

    class SourceView(Protocol):
        @property
        def ingestion_success(self) -> bool: ...

    class BackfillSource(Protocol):
        revision: str
        @property
        def store(self) -> CachePort | None: ...
        @store.setter
        def store(self, value: "CacheWriter") -> None: ...
        def begin(self, now: int, deadline: float | None = None) -> None: ...
        def historical(self, tick: int, hourly: bool = False) -> SnapshotView: ...

    class EventReader(Protocol):
        @property
        def http(self) -> object: ...
        def read(self, kind: str, cutoff: int, orders: OrderRead | None) -> object: ...

    class ForwardingEvents[**P](Protocol):
        @property
        def http(self) -> object: ...
        def read(self, *args: P.args, **kwargs: P.kwargs) -> object: ...

    class EventsSource(BackfillSource, Protocol):
        events: EventReader

    # Presence-only capability narrowing; the runtime builtin and descriptor reads stay unchanged.
    def hasattr(_source: BackfillSource, _name: Literal['events'], /) -> TypeGuard[EventsSource]: ...

    @overload
    def getattr(source: BackfillSource, name: Literal['read_failures'],
                default: list[Failure], /) -> object: ...
    @overload
    def getattr(error: Exception, name: str, default: object, /) -> object: ...
    # Source read_failures and error metadata remain unchecked; callers keep their native operations.
    def getattr(_source: object, _name: str, _default: object, /) -> object: ...

from .core.timegrid import PT
from .runner import past
from .schedule import schedule
from .sources import LiveSource, PostHog, Snapshot
from .store import PostgresStore


class RevisionMismatch(RuntimeError):
    pass


class UnexpectedShopifyRead(RuntimeError):
    pass


class CacheWriteError(RuntimeError):
    def __init__(self, error: BaseException) -> None:
        super().__init__('aggregate_cache write failed; backfill aborted')
        self.error_class: str=type(error).__name__


class LeaseReadError(RuntimeError):
    def __init__(self, error: BaseException) -> None:
        super().__init__('monitor lease check failed; backfill aborted')
        self.error_class: str=type(error).__name__


class CacheStore(PostgresStore):
    """Inherit production cache methods exactly, without running migration DDL."""
    def __init__(self) -> None:  # pyright: ignore[reportMissingSuperCall]  CacheStore inherits PostgresStore cache methods but its constructor must not run migration DDL
        import psycopg
        from psycopg.rows import dict_row
        if TYPE_CHECKING:
            # psycopg.connect binds the default TupleRow; specialize its identical classmethod for checking.
            connect=psycopg.Connection[DictRow].connect
        else:
            connect=psycopg.connect
        self.connection: "sqlite3.Connection | psycopg.Connection[DictRow]" = connect(os.environ['BACKFILL_DATABASE_URL'],
                                       autocommit=True,row_factory=dict_row,
                                       connect_timeout=10,prepare_threshold=None)
        try:
            _ = self.sql('SELECT payload FROM aggregate_cache LIMIT 0')
        except BaseException:
            self.connection.close()
            raise


class CacheWriter:
    """Keep insert error handling outside the inherited production store methods."""
    def __init__(self,store: "CachePort") -> None:self.store: "CachePort"=store

    def cache_get(self,*args: "Unpack[tuple[int, str, str]]") -> object:return self.store.cache_get(*args)

    def cache_put(self,*args: "Unpack[tuple[int, str, str, object]]") -> None:
        try:self.store.cache_put(*args)
        except Exception as error:raise CacheWriteError(error) from None


class WarehouseOrders:
    deadline: float=float('inf')

    def read(self,*args: object,**kwargs: object) -> "Never":
        _ = args,kwargs
        raise UnexpectedShopifyRead()


class RecordingSource:
    def __init__(self) -> None:self.slots: "list[Slot]"=[]

    def historical(self,tick: int,hourly: bool=False) -> Snapshot:
        self.slots.append((tick,'hourly' if hourly else 'health'))
        return Snapshot()


def requested_slots(tick: int,count: int,kind: str) -> "list[Slot]":
    recorder=RecordingSource()
    _ = past(recorder,tick,count,kind)
    return recorder.slots


@dataclass
class Plan:
    checks: list[int]
    targets: "set[Slot]"
    cached: "set[Slot]"
    slots: "list[Slot]"


DEFAULT_START_DATE=date(2026,9,16)


def plan(store: "CachePort",revision: str,now: float,horizon_days: int=7,start_date: date=DEFAULT_START_DATE) -> Plan:
    at=datetime.fromtimestamp(now,PT)
    through=int((at+timedelta(days=horizon_days)).timestamp())
    upcoming=schedule(now-0.000001,through)
    def eligible(slot: "Slot") -> bool:
        tick,_=slot
        return tick<=now-86400 and start_date<=datetime.fromtimestamp(tick,PT).date()<at.date()
    windows=[([slot for slot in requested_slots(tick,7,'health') if eligible(slot)],
              [slot for slot in requested_slots(tick,14,'hourly') if eligible(slot)]) for tick in upcoming]
    targets={slot for health,hourly in windows for slot in health+hourly}
    cached={slot for slot in sorted(targets) if store.cache_get(*slot,revision) is not None}
    covered=set(cached);ordered: "list[Slot]"=[]
    # For each check, warm all eligible health slots before seven-day hourly coverage.
    for health,hourly in windows:
        for slot in health:
            if slot not in covered:covered.add(slot);ordered.append(slot)
        count=sum(slot in covered for slot in hourly)
        for slot in hourly:
            if count>=7:break
            if slot not in covered:
                covered.add(slot);ordered.append(slot);count+=1
    for _,hourly in windows:
        for slot in hourly:
            if slot not in covered:covered.add(slot);ordered.append(slot)
    return Plan(upcoming,targets,cached,ordered)


def throttle_wait(now: float) -> float:
    at=datetime.fromtimestamp(now,PT)
    seconds=at.minute*60+at.second+at.microsecond/1_000_000
    boundary=seconds%300
    waits=[75-boundary if boundary<75 else 0]
    if 240<=seconds<510:waits.append(510-seconds)
    return max(waits)


class QueryBudget:
    """Conservative rolling-hour cap: charge each attempt's maximum query count.

    Timestamp charges at completion so late requests cannot fall out of the window
    early. Failed/partial attempts consume the full charge; cached rechecks consume 0.
    """
    def __init__(self,maximum: int,clock: "Callable[[], float]") -> None:
        self.maximum: int=maximum;self.clock: "Callable[[], float]"=clock;self.charges: deque[tuple[float, int]]=deque();self.total: int=0

    def wait(self,cost: int) -> float:
        now=self.clock()
        while self.charges and self.charges[0][0]<=now-3600:_ = self.charges.popleft()
        used=sum(cost for _,cost in self.charges)
        for at,charge in self.charges:
            if used+cost<=self.maximum:return 0
            used-=charge
            if used+cost<=self.maximum:return max(0,at+3600-now)
        return 0

    def charge(self,cost: int) -> None:
        self.charges.append((self.clock(),cost));self.total+=cost


def lease_active(store: "LeasePort") -> bool:
    try:
        row=store.sql(f"SELECT holder<>'' AND expires_at>{store.clock} AS active FROM monitor_lease WHERE id=1").fetchone()
        if row is None:raise RuntimeError('monitor lease row missing')
        return bool(row['active'])
    except Exception as error:raise LeaseReadError(error) from None


def wait_for_read(store: "LeasePort",budget: QueryBudget,cost: int,clock: "Callable[[], float]",sleep: "Callable[[float], None]") -> None:
    while True:
        wait=max(throttle_wait(clock()),budget.wait(cost))
        if lease_active(store):wait=max(wait,5)
        if wait<=0:return
        sleep(min(wait,60))


def sleep_for(seconds: float,sleep: "Callable[[float], None]") -> None:
    while seconds>0:
        wait=min(seconds,60);sleep(wait);seconds-=wait


class ObservedPostHog[**P]:
    """Prior-day current_read() has no diagnostics sink; inspect adapter errors."""
    def __init__(self,events: "ForwardingEvents[P]") -> None:self.events: "ForwardingEvents[P]"=events;self.failures: "list[Failure]"=[]

    @property
    def http(self) -> object:return self.events.http

    def read(self,*args: "P.args",**kwargs: "P.kwargs") -> object:
        try:return self.events.read(*args,**kwargs)
        except Exception as error:
            status=getattr(error,'http_status',getattr(error,'code',None))
            if status in (429,503):
                self.failures.append(dict(http_status=status,retry_after_s=getattr(error,'retry_after',0)))
            raise


def backoff_seconds(entries: "Iterable[Failure]",minimum: float) -> float:
    delays: list[float]=[]
    for entry in entries:
        if entry.get('http_status') in (429,503):
            retry=entry.get('retry_after_s')
            delays.append(max(minimum,retry if isinstance(retry,(int,float)) and math.isfinite(retry) else 0))
    return max(delays,default=0)


def complete(snapshot: "SnapshotView",kind: str) -> bool:
    return (snapshot.health is not None and snapshot.ingestion is not None
            and (kind!='hourly' or snapshot.hourly is not None) and snapshot.capture_available
            and snapshot.source is not None and snapshot.source.ingestion_success)


def run(args: "Options",store: "BackfillStore",source: "BackfillSource",*,clock: "Callable[[], float]"=time.time,sleep: "Callable[[float], None]"=time.sleep,monotonic: "Callable[[], float]"=time.monotonic,output: "TextIO | None"=None) -> int:
    output=output if output is not None else sys.stdout
    if not args.expect_revision or not source.revision.startswith(args.expect_revision):raise RevisionMismatch()
    work=plan(store,source.revision,clock(),args.horizon_days,args.start_date)
    slots=work.slots if args.limit is None else work.slots[:args.limit]
    print(f'plan checks={len(work.checks)} targets={len(work.targets)} missing={len(work.slots)} selected={len(slots)}',file=output)
    for kind in ('health','hourly'):
        count: "Callable[[Iterable[Slot]], int]"=lambda values:sum(slot[1]==kind for slot in values)
        print(f'plan kind={kind} targets={count(work.targets)} already_cached={count(work.cached)} '
              + f'missing={count(work.slots)} selected={count(slots)}',file=output)
    for tick,kind in slots[:5]:print(f'planned_slot={datetime.fromtimestamp(tick,PT).isoformat()} kind={kind}',file=output)
    totals: dict[str, int]=dict(cached=0,already_cached=0,incomplete=0,error=0)
    def counts() -> str:return ' '.join(f'{key}={value}' for key,value in totals.items())
    if args.dry_run:
        print(f'summary dry_run=true processed=0 queries_reserved=0 {counts()}',file=output);return 0
    source.store=CacheWriter(store)
    observed=None
    if hasattr(source,'events'):
        observed=ObservedPostHog(source.events);source.events=observed
    budget=QueryBudget(args.max_queries_per_hour,monotonic)
    abort_reason: str | None=None;consecutive=0
    for index,(tick,kind) in enumerate(slots):
        if index:sleep_for(args.pause,sleep)
        started=monotonic();outcome='incomplete';backoff: float=0
        cost=4 if kind=='hourly' else 2
        for attempt in range(args.retries+1):
            entries: "list[Failure]"=[]
            if observed:observed.failures=[]
            attempted=False
            try:
                if store.cache_get(tick,kind,source.revision) is not None:
                    outcome='already_cached';break
                if attempt:sleep_for(args.pause,sleep)
                wait_for_read(store,budget,cost,clock,sleep)
                source.begin(int(clock()),deadline=monotonic()+150)
                attempted=True
                snap: "SnapshotView"=source.historical(tick,hourly=kind=='hourly')
                entries.extend(snap.read_failures)
                outcome='cached' if complete(snap,kind) else 'incomplete'
            except (CacheWriteError,LeaseReadError) as error:
                outcome='error:'+error.error_class
                abort_reason='aggregate_cache_write_failed' if isinstance(error,CacheWriteError) else 'lease_check_failed'
            except UnexpectedShopifyRead:
                outcome='error:UnexpectedShopifyRead';abort_reason='unexpected_shopify_read'
            except Exception as error:outcome='error:'+type(error).__name__
            finally:
                if attempted:budget.charge(cost)
                entries.extend(getattr(source,'read_failures',[]))  # pyright: ignore[reportArgumentType]  unchecked source read_failures attribute value; list.extend keeps its native failure
                if observed:entries.extend(observed.failures)
            delay=backoff_seconds(entries,args.backoff)
            if delay and not abort_reason:
                sleep_for(delay,sleep);backoff+=delay
            if abort_reason or outcome=='cached':break
        totals[outcome.split(':')[0]]+=1
        consecutive=consecutive+1 if outcome=='incomplete' or outcome.startswith('error:') else 0
        if consecutive>=args.max_consecutive_failures and not abort_reason:abort_reason='consecutive_failures'
        print(f'slot={datetime.fromtimestamp(tick,PT).isoformat()} kind={kind} outcome={outcome} '
              + f'elapsed_s={monotonic()-started:.3f} backoff_s={backoff:g} queries_reserved={budget.total} '
              + f'consecutive_failures={consecutive} {counts()}',file=output,flush=True)
        if abort_reason:
            print(f'aborted: {abort_reason}',file=output);break
    print(f'summary processed={sum(totals.values())} aborted={str(bool(abort_reason)).lower()} '
          + f'queries_reserved={budget.total} {counts()}',file=output)
    return int(bool(abort_reason) or totals['error']>0 or totals['incomplete']>0)


def nonnegative_int(value: str) -> int:
    import argparse
    try:
        number=int(value)
        if number>=0:return number
    except ValueError:pass
    raise argparse.ArgumentTypeError('must be a nonnegative integer')


def positive_int(value: str) -> int:
    import argparse
    number=nonnegative_int(value)
    if number:return number
    raise argparse.ArgumentTypeError('must be a positive integer')


def query_limit(value: str) -> int:
    import argparse
    number=nonnegative_int(value)
    if number>=4:return number
    raise argparse.ArgumentTypeError('must allow at least four queries per hour')


def nonnegative_seconds(value: str) -> float:
    import argparse
    try:
        number=float(value)
        if math.isfinite(number) and number>=0:return number
    except ValueError:pass
    raise argparse.ArgumentTypeError('must be finite nonnegative seconds')


def revision_prefix(value: str) -> str:
    import argparse
    if 12<=len(value)<=64 and all(char in '0123456789abcdef' for char in value):return value
    raise argparse.ArgumentTypeError('must be a SHA256 prefix of 12-64 lowercase hex characters')


def start_date(value: str) -> date:
    import argparse
    try:return date.fromisoformat(value)
    except ValueError:raise argparse.ArgumentTypeError('must be an ISO date (YYYY-MM-DD)') from None


def add_parser(commands: "Commands") -> None:
    parser=commands.add_parser('backfill-history',description=__doc__)
    _ = parser.add_argument('--expect-revision',required=True,type=revision_prefix,
                        help='deployed SHA256 revision prefix (12-64 lowercase hex characters)')
    _ = parser.add_argument('--dry-run',action='store_true')
    _ = parser.add_argument('--limit',type=nonnegative_int)
    _ = parser.add_argument('--horizon-days',type=nonnegative_int,default=7)
    _ = parser.add_argument('--start-date',type=start_date,default=DEFAULT_START_DATE)
    _ = parser.add_argument('--pause',type=nonnegative_seconds,default=5)
    _ = parser.add_argument('--retries',type=nonnegative_int,default=1)
    _ = parser.add_argument('--max-queries-per-hour',type=query_limit,default=300)
    _ = parser.add_argument('--backoff',type=nonnegative_seconds,default=120)
    _ = parser.add_argument('--max-consecutive-failures',type=positive_int,default=3)


def main(args: "Options") -> int:
    store=None
    try:
        source=LiveSource(PostHog(''),WarehouseOrders())
        if not source.revision.startswith(args.expect_revision):raise RevisionMismatch()
        token='' if args.dry_run else os.environ['POSTHOG_API_KEY']
        store=CacheStore()
        source=LiveSource(PostHog(token),WarehouseOrders(),store=CacheWriter(store))
        return run(args,store,source)
    except RevisionMismatch:
        print('aborted: revision mismatch; use the revision deployed in Production');return 1
    except Exception as error:
        print(f'aborted: cache/source setup error:{type(error).__name__}; '
              + 'requires existing aggregate_cache/monitor_lease, BACKFILL_DATABASE_URL and POSTHOG_API_KEY (except dry-run)')
        return 1
    finally:
        if store is not None:
            try:store.close()
            except Exception as error:print(f'cache close error:{type(error).__name__}')
