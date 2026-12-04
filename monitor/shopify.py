"""Read-only Admin API. Order identifiers exist only in transient memory."""
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from hashlib import sha256
import math
import operator
import time
from typing import TYPE_CHECKING, Literal, Protocol, TypeGuard
from .core.timegrid import PT, UTC, midnight
from .http import HTTP, ReadFailure, current_read, READ_ERRORS

# Explicit public API, including the cache used by offline adapter contracts.
__all__ = ['API_VERSION', 'PRODUCTS', 'PLACEMENTS', 'NON_WEBSITE',
           'FIELDS', 'ORDERS', 'LINES', 'Channel', 'OrderRow', 'OrderRead',
           'decimal', 'classify', 'throttled', 'Shopify', '_TOKENS']

if TYPE_CHECKING:
    from .http import ReadFailureEntry

    class _Division(Protocol):
        def truediv(self, a: object, b: object, /) -> object: ...

API_VERSION='2026-07'
_TOKENS: dict[tuple[str, bytes], tuple[str, float]]={}
PRODUCTS={'8845892059188','8845892681780','8845892780084'}
PLACEMENTS={('channel:9601076','12875497473'),('channel:6094900','6167201')}
NON_WEBSITE={'1354745','1424624','2329312','3890849'}
FIELDS='''legacyResourceId createdAt sourceName app { id } test tags
lineItems(first: 10) { nodes { product { legacyResourceId } } pageInfo { hasNextPage endCursor } }'''
ORDERS='''query Orders($query: String!, $after: String) {
orders(first: 25, after: $after, query: $query, sortKey: CREATED_AT) {
nodes { id %s } pageInfo { hasNextPage endCursor } } }''' % FIELDS
LINES='''query Lines($id: ID!, $after: String!) { order(id: $id) {
lineItems(first: 100, after: $after) { nodes { product { legacyResourceId } }
pageInfo { hasNextPage endCursor } } } }'''


# Unchecked operations retain Python's native exceptions and failure timing.
# Eager schema validation would reject fields that short-circuiting never reads.
_item: Callable[..., object] = operator.getitem
_setitem: Callable[..., None] = operator.setitem
_iter: Callable[..., Iterator[object]] = iter
_contains: Callable[..., bool] = operator.contains
_sub: Callable[..., object] = operator.sub
_division: "_Division" = operator
_add: Callable[..., object] = operator.add
_ge: Callable[..., object] = operator.ge
_max: Callable[..., object] = max
_methodcaller: Callable[..., Callable[[object], object]] = operator.methodcaller
# Looking up the unchecked method before its arguments preserves failure order.
_method: Callable[..., object] = getattr
_call: Callable[..., object] = operator.call
_fromisoformat: Callable[..., datetime] = datetime.fromisoformat


def _is_dict(value: object) -> TypeGuard[dict[object, object]]:
    return isinstance(value, dict)


def _is_number(value: object) -> TypeGuard[int | float]:
    # Exact builtins only: expiry validation has always rejected bool and subclasses.
    return type(value) in (int, float)


def _get(value: object, *args: object) -> object:
    return _methodcaller('get', *args)(value)


type Channel = Literal['website', 'non_website', 'unclassified']
type OrderRow = tuple[str, int, Channel]


@dataclass(repr=False)
class OrderRead:
    at: int
    success: bool=True
    pagination_complete: bool=True
    orders: list[OrderRow]=field(default_factory=list, repr=False)
    unclassified: int=0

def decimal(value: object) -> str:
    value=str(value).rsplit('/',1)[-1]
    if not value.isdecimal():raise ReadFailure('malformed identifier')
    return str(int(value))


def classify(order: object) -> Channel | None:
    app=decimal(_item(_item(order,'app'),'id')) if _get(order,'app') else ''
    source=_get(order,'sourceName')
    if _item(order,'test') or any(_contains(tag,'Subscription Recurring Order') for tag in _iter(_item(order,'tags'))):return None
    # Tips, custom items and deleted products have no product; they can't be an Eye Gel pack.
    products={decimal(_item(_item(item,'product'),'legacyResourceId')) for item in _iter(_item(_item(order,'lineItems'),'nodes')) if _get(item,'product')}
    if not products & PRODUCTS:return None
    if _contains(PLACEMENTS,(source,app)):return 'website'
    if source=='subscription_contract_checkout_one' or app in NON_WEBSITE:return 'non_website'
    return 'unclassified'


def throttled(response: object) -> object:
    errors: object | list[object]=_get(response,'errors') or []
    if not any(_get(_get(e,'extensions') or {},'code')=='THROTTLED' for e in _iter(errors) if _is_dict(e)):return None
    cost: object | dict[str, object]=_get(_get(response,'extensions') or {},'cost') or {}
    status: object | dict[str, object]=_get(cost,'throttleStatus') or {}
    needed=_sub(_get(cost,'requestedQueryCost') or 0,_get(status,'currentlyAvailable') or 0)
    return _max(1.0,_division.truediv(needed,_get(status,'restoreRate') or 50))


class Shopify:
    def __init__(self, client_id: str, client_secret: str,
                 http: Callable[..., object] | None=None,
                 excluded: Callable[[object], bool] | None=None,
                 clock: Callable[[], int] | None=None) -> None:
        self.http: Callable[..., object]=http or HTTP()
        self.client_id: str=client_id;self.client_secret: str=client_secret
        self.cache_key: tuple[str, bytes]=(client_id,sha256(client_secret.encode()).digest())
        self.token: str | None=None;self.deadline: float=float('inf')
        self.excluded: Callable[[object], bool]=excluded or (lambda order:False)
        self.clock: Callable[[], int]=clock or (lambda:int(datetime.now(UTC).timestamp()))
        self.sleep: Callable[..., None]=time.sleep

    def authenticate(self) -> None:
        now=time.monotonic()
        if now>=self.deadline:raise ReadFailure('order read budget exceeded')
        self.token,expires_at=_TOKENS.get(self.cache_key,(None,0))
        if self.token and now<expires_at:return
        if isinstance(self.http,HTTP):self.http.deadline=self.deadline
        response=self.http('https://beautyco.myshopify.com/admin/oauth/access_token',
                           {'client_id':self.client_id,'client_secret':self.client_secret,'grant_type':'client_credentials'},
                           {},form=True)
        if not _is_dict(response):raise ReadFailure('invalid access token response')
        token=_get(response,'access_token');expires=_get(response,'expires_in')
        if not isinstance(token,str) or not token.strip():raise ReadFailure('invalid access token response')
        if not _is_number(expires) or not math.isfinite(expires) or expires<=0:
            raise ReadFailure('invalid access token expiry')
        self.token=token;_TOKENS[self.cache_key]=(token,now+expires-300)

    def request(self, query: str, variables: Mapping[str, object]) -> object:
        response: object=None
        for attempt in range(4):
            if time.monotonic()>=self.deadline:raise ReadFailure('order read budget exceeded')
            if isinstance(self.http,HTTP):self.http.deadline=self.deadline
            response=self.http('https://beautyco.myshopify.com/admin/api/'+API_VERSION+'/graphql.json',
                               {'query':query,'variables':variables},{'X-Shopify-Access-Token':self.token})
            if not _is_dict(response):raise ReadFailure('order query incomplete')
            wait=throttled(response)
            if wait is None:break
            # Cost-based throttling: wait for the bucket to refill, within the run budget.
            if attempt==3 or _ge(_add(time.monotonic(),wait),self.deadline):raise ReadFailure('order read throttled')
            self.sleep(wait)
        if _get(response,'errors') or not _get(response,'data'):raise ReadFailure('order query incomplete')
        # An unparsed search filter can silently widen or empty the result; never trust it as complete.
        if any(_get(item,'warnings') for item in _iter(_get(_get(response,'extensions',{}),'search',[]) or [])):
            raise ReadFailure('order search filter not understood')
        return _item(response,'data')

    def read(self, cutoff: int, full_day: bool=True,
             failures: "list[ReadFailureEntry] | None"=None) -> OrderRead:
        try:return current_read(lambda:self.read_once(cutoff,full_day),'shopify','orders',failures,self.deadline)
        except READ_ERRORS:return OrderRead(self.clock(),False,False)

    def read_once(self, cutoff: int, full_day: bool) -> OrderRead:
        # Hourly CVR needs the whole Pacific day (plus a 3h lookback across midnight); the
        # five-minute outage/capture/linkage windows need only the trailing 3 hours.
        at=datetime.fromtimestamp(cutoff,PT)
        lower=((midnight(at.date())-timedelta(hours=3)) if full_day else at-timedelta(hours=3)).astimezone(UTC)
        fmt: Callable[[datetime], str]=lambda t:t.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')
        query=f"created_at:>='{fmt(lower)}' created_at:<'{fmt(at)}'"
        result=OrderRead(0); seen: set[object]=set(); orders: dict[str, OrderRow]={}; cursor: object=None
        try:
            self.authenticate()
            while True:
                page=_item(self.request(ORDERS,{'query':query,'after':cursor}),'orders')
                for order in _iter(_item(page,'nodes')):
                    lines=_item(order,'lineItems'); line_seen: set[object]=set()
                    while _item(_item(lines,'pageInfo'),'hasNextPage'):
                        after=_item(_item(lines,'pageInfo'),'endCursor')
                        if not after or after in line_seen:raise ReadFailure('line pagination incomplete')
                        line_seen.add(after)
                        more=_item(_item(self.request(LINES,{'id':_item(order,'id'),'after':after}),'order'),'lineItems')
                        _ = _call(_method(_item(lines,'nodes'),'extend'),_item(more,'nodes')); _setitem(lines,'pageInfo',_item(more,'pageInfo'))
                    oid=decimal(_item(order,'legacyResourceId'))
                    created=int(_fromisoformat(_methodcaller('replace','Z','+00:00')(_item(order,'createdAt'))).timestamp())
                    if not lower.timestamp()<=created<cutoff or self.excluded(order):continue
                    channel=classify(order)
                    if channel:orders[oid]=(oid,created,channel)
                if not _item(_item(page,'pageInfo'),'hasNextPage'):break
                cursor=_item(_item(page,'pageInfo'),'endCursor')
                if not cursor or cursor in seen:raise ReadFailure('order pagination incomplete')
                seen.add(cursor)
            result.orders=list(orders.values())
            result.unclassified=sum(x[2]=='unclassified' for x in result.orders)
        except READ_ERRORS:
            self.token=None;_ = _TOKENS.pop(self.cache_key,None)
            raise
        result.at=self.clock()
        return result
