"""Aggregate source port and live composition. No row identifiers leave this module."""
from dataclasses import dataclass, field, asdict
from datetime import datetime
import time
import hashlib
import math
import operator
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Literal, Protocol, TypeGuard, overload
from .queries import TEMPLATE, WAREHOUSE, VIEW, PAGE_SET_REVISION
from src.meta_prefixes import CONFIG
from .http import HTTP, ReadFailure, current_read, READ_ERRORS, posthog_error, DeliveryFailure
from .queries import render
from .core.detectors import SourceHealth
from .core.timegrid import PT, UTC
from .shopify import OrderRead
from . import decode
from .narrowing import is_array

if TYPE_CHECKING:
    from .http import ReadFailureEntry
    from .narrowing import JSON
    from .responses import Scalar

    type NumericRow = dict[str, int] | dict[str, int | float]

    class EventReads(Protocol):
        @property
        def http(self) -> Callable[..., object]: ...
        def read(self, kind: str, cutoff: int, orders: OrderRead | None) -> object: ...

    class OrderReads(Protocol):
        deadline: float
        def read(self, cutoff: int, full_day: bool = True,
                 failures: list[ReadFailureEntry] | None = None) -> OrderRead: ...

    class AggregateCache(Protocol):
        # LiveSource and backfill call these positionally; inventory is a separate capability.
        def cache_get(self, tick: int, kind: str, revision: str, /) -> object: ...
        def cache_put(self, tick: int, kind: str, revision: str, payload: object, /) -> None: ...


# Cache JSON is unchecked: native operations keep malformed-payload failure timing.
_item: Callable[..., object] = operator.getitem
_setitem: Callable[..., None] = operator.setitem
_length: Callable[..., int] = len
_iter: "Callable[..., Iterator[JSON]]" = iter
_integer: Callable[..., int] = int
_set: Callable[..., set[object]] = set
_loads: "Callable[..., JSON]" = decode.loads
_methodcaller: "Callable[[Literal['get'], str], Callable[[JSON], JSON]]" = operator.methodcaller


def _get(value: "JSON", key: str) -> "JSON":
    # JSON object reads return JSON; other envelopes keep their native AttributeError.
    get=_methodcaller('get', key)
    return get(value)


def _schema(columns: "list[JSON]", kind: str) -> TypeGuard[list[str]]:
    # Equality with the fixed schema establishes string keys without a new check.
    return _set(columns)==COLUMNS[kind] and len(_set(columns))==len(columns)


def _numeric(record: "dict[str, JSON]") -> TypeGuard[dict[str, int | float]]:
    return not any(not isinstance(v,(int,float)) or not math.isfinite(v) for v in record.values())


COLUMNS={
    'hourly': set('tick cohort_all cohort excl_meta excl_screen excl_nonus conv_eg conv_any conv_eg_all conv_any_all traffic_all traffic protection_diff late_events_viewer_people'.split()),
    'health': set('tick cart_people_60m pageviews_30m matched_orders_3h buyers_3h linked_buyers_3h pageview_ingested purchase_ingested cart_ingested purchase_events_3h valid_purchase_events_3h eg_orders_60m orders_3h unclassified_orders_3h last_order'.split()),
    'ingestion': {'tick'} | {name+suffix for name in ('pageview','purchase','cart') for suffix in ('_deliveries','_median_lag_seconds')},
    'diagnostics': {'tick','dimension','top'},
}


@dataclass
class Snapshot:
    health: "NumericRow | None"=None
    hourly: "NumericRow | None"=None
    ingestion: dict[str, int | float] | None=None
    diagnostics: "dict[Scalar, JSON]"=field(default_factory=dict)
    source: SourceHealth | None=None
    capture_available: bool=True
    reconstructed: bool=False
    read_failures: "list[ReadFailureEntry]"=field(default_factory=list)
    failed_reads: list[str]=field(default_factory=list)  # Final current-read failures, never recovered attempts.


def historical_complete(value: Snapshot, hourly: bool=False) -> bool:
    """The shared acceptance predicate for durable historical snapshots."""
    return (value.health is not None and value.ingestion is not None and (not hourly or value.hourly is not None)
            and value.capture_available and value.source is not None and value.source.ingestion_success)


class PostHog:
    def __init__(self, token: str, http: "Callable[..., JSON] | None"=None) -> None:
        self.token: str=token;self.http: "Callable[..., JSON]"=http or HTTP()

    @overload
    def read(self, kind: Literal['health', 'hourly', 'ingestion'], cutoff: int,
             orders: OrderRead | None) -> dict[str, int | float]: ...
    @overload
    def read(self, kind: Literal['diagnostics'], cutoff: int,
             orders: OrderRead | None) -> "dict[Scalar, JSON]": ...
    @overload
    def read(self, kind: str, cutoff: int,
             orders: OrderRead | None) -> "dict[str, int | float] | dict[Scalar, JSON]": ...

    def read(self, kind: str, cutoff: int, orders: OrderRead | None) -> "dict[str, int | float] | dict[Scalar, JSON]":
        response=self.http('https://us.posthog.com/api/projects/194853/query/',
                           {'query':render(kind,cutoff,orders),'refresh':'force_blocking'},
                           {'Authorization':'Bearer '+self.token})
        rows=_get(response,'results'); columns=_get(response,'columns')
        # Successful result envelopes may carry informational text about earlier errors.
        if _get(response,'error') or not is_array(rows) or not is_array(columns):
            backend=posthog_error(response)
            if backend:raise DeliveryFailure(kind=backend)
        if _get(response,'error') or _get(response,'hasMore') or _get(response,'has_more') or _get(response,'is_cached'):
            raise ReadFailure('event query incomplete or cached')
        if not is_array(rows) or not is_array(columns):raise ReadFailure('event query incomplete')
        if not _schema(columns,kind):raise ReadFailure('unexpected aggregate schema')
        if any(_length(row)!=len(columns) for row in rows):raise ReadFailure('event query malformed')
        records=[dict(zip(columns,_iter(row))) for row in rows]
        if kind=='diagnostics':
            diagnostics: "dict[Scalar, JSON]"={}
            for record in records:
                _setitem(diagnostics,record['dimension'],_loads(record['top']))
            return diagnostics
        if len(records)!=1 or _integer(records[0]['tick'])!=cutoff:raise ReadFailure('event grid incomplete')
        record=records[0]
        if not _numeric(record):raise ReadFailure('invalid aggregate value')
        if any(v<0 for k,v in record.items() if not k.endswith('_lag_seconds')):raise ReadFailure('negative count')
        # msgspec rejects float subclasses accepted by the existing isinstance check.
        # Builtin JSON numbers have parity; retain the checked original for subclasses.
        if all(type(v) in (bool,int,float) for v in record.values()):
            # Keep the JSON view for validators; the numeric guard narrowed record only.
            raw=records[0]
            if kind=='health':_ = decode.health(raw,error=lambda _:ReadFailure('unexpected aggregate schema'))
            elif kind=='hourly':_ = decode.hourly(raw,error=lambda _:ReadFailure('unexpected aggregate schema'))
            else:_ = decode.ingestion(raw,error=lambda _:ReadFailure('unexpected aggregate schema'))
        return record


class LiveSource:
    def __init__(self, events: "EventReads", orders: "OrderReads",
                 clock: Callable[[], int] | None=None, store: "AggregateCache | None"=None) -> None:
        self.events: "EventReads"=events;self.orders: "OrderReads"=orders
        self.clock: Callable[[], int]=clock or (lambda:int(datetime.now(UTC).timestamp()))
        self.cache: dict[tuple[int, bool], Snapshot]={};self.store: "AggregateCache | None"=store
        self.deadline: float=float('inf');self.current_tick: int | None=None;self.read_failures: "list[ReadFailureEntry]"=[]
        self.revision: str=hashlib.sha256(TEMPLATE.read_bytes()+WAREHOUSE.read_bytes()+VIEW.read_bytes()+CONFIG.read_bytes()).hexdigest()
        self.metric_revision: str=PAGE_SET_REVISION

    def begin(self, now: int, deadline: float | None=None) -> None:
        self.cache={};self.deadline=min(time.monotonic()+150,deadline) if deadline is not None else time.monotonic()+150
        self.current_tick=now//300*300;self.read_failures=[]
        self.orders.deadline=self.deadline
        if isinstance(self.events.http,HTTP):self.events.http.deadline=self.deadline

    def historical(self, tick: int, hourly: bool=False, *, cache_known_missing: bool=False) -> Snapshot:
        kind='hourly' if hourly else 'health'
        # Warm-up already inventoried these keys; avoid another payload lookup.
        saved=self.store.cache_get(tick,kind,self.revision) if self.store and not cache_known_missing else None
        if saved:
            _setitem(saved,'source',SourceHealth(**_item(saved,'source')))  # pyright: ignore[reportCallIssue]  unchecked cached source kwargs value; SourceHealth keeps its native failure
            return Snapshot(**saved)  # pyright: ignore[reportCallIssue]  unchecked cached snapshot kwargs value; Snapshot keeps its native failure
        value=self.snapshot(tick,hourly)
        if not historical_complete(value,hourly):return Snapshot()
        if self.store:
            payload: dict[str, object]=asdict(value);_ = payload.pop('read_failures');_ = payload.pop('failed_reads')
            self.store.cache_put(tick,kind,self.revision,payload)
        return value

    def snapshot(self, tick: int, hourly: bool=False) -> Snapshot:
        # Cache only aggregate historical inputs within this invocation.
        key=(tick,hourly)
        if key in self.cache:return self.cache[key]
        failures=self.read_failures if tick==self.current_tick else None
        def budget() -> None:
            if time.monotonic()>=self.deadline:raise ReadFailure('source budget exhausted')
        current_read(budget,'source','snapshot',failures,self.deadline)
        now=self.clock()
        # Prior Pacific days read orders from the warehouse inside HogQL; today uses the live Admin API.
        warehouse=datetime.fromtimestamp(tick,PT).date()<datetime.fromtimestamp(now,PT).date()
        orders=OrderRead(now) if warehouse else self.orders.read(tick,hourly,**(dict(failures=self.read_failures) if tick==self.current_tick else {}))
        result=Snapshot(reconstructed=tick<now-60,read_failures=self.read_failures if tick==self.current_tick else [])
        ok=True
        for kind in (('health','ingestion','hourly','diagnostics') if hourly else ('health','ingestion')):
            try:
                def fetch() -> object:
                    budget()
                    return self.events.read(kind,tick,None if warehouse else orders)
                value=current_read(fetch,'posthog',kind,failures,self.deadline)
                setattr(result,kind,value)
            except READ_ERRORS:
                # Top pages/campaigns are message context only; losing them is not a source failure.
                if kind!='diagnostics':
                    ok=False
                    if tick==self.current_tick:result.failed_reads.append('posthog:'+kind)
        result.source=SourceHealth(orders.at,orders.success,orders.pagination_complete,self.clock(),ok,'actual API poll times; historical availability reconstructed')
        result.capture_available=orders.success and orders.pagination_complete and result.health is not None
        if not orders.success or not orders.pagination_complete:
            if tick==self.current_tick:result.failed_reads.append('shopify:orders')
            result.health=None;result.hourly=None
        self.cache[key]=result
        return result
