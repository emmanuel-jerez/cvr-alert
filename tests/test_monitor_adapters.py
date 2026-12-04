"""Offline adapter contracts; synthetic identifiers are generated only in memory."""
from email.message import Message
import copy
from datetime import datetime
import io
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch, call
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Concatenate, Protocol, TypedDict, Unpack, override
from monitor.decode import loads
from monitor.narrowing import is_object
from monitor.offline import no_network
from monitor.shopify import Shopify, OrderRead, classify, PRODUCTS, API_VERSION, _TOKENS
from monitor.queries import render
from monitor.sources import PostHog, LiveSource, COLUMNS
from monitor.http import ReadFailure, DeliveryFailure
from monitor.slack import Slack, enabled
from monitor.dryrun import instant
from monitor.core.timegrid import PT

if TYPE_CHECKING:
    from monitor.narrowing import JSON
    from monitor.http import ReadFailureEntry
    from monitor.formatting import FormattingIntent
    from monitor.shopify import OrderRow


class PageInfo(TypedDict):
    hasNextPage: bool
    endCursor: str | None


class Product(TypedDict):
    legacyResourceId: str


class LineItem(TypedDict):
    product: Product | None


class Lines(TypedDict):
    nodes: list[LineItem]
    pageInfo: PageInfo


class App(TypedDict):
    id: str


class OrderChanges(TypedDict, total=False):
    id: str
    legacyResourceId: str
    createdAt: str
    sourceName: str
    app: App
    test: bool
    tags: list[str]
    lineItems: Lines
    cancelledAt: str
    refunded: bool


class FixtureOrder(TypedDict):
    id: str
    legacyResourceId: str
    createdAt: str
    sourceName: str
    app: App
    test: bool
    tags: list[str]
    lineItems: Lines


class SlackHTTP(Protocol):
    def __call__(self, url: str, body: Mapping[str, object],
                 headers: Mapping[str, str], *, form: bool=False) -> "JSON": ...


def object_value(value: object) -> Mapping[str, object]:
    if not is_object(value):
        raise AssertionError(f'expected object, got {type(value).__name__}')
    return value


def string_value(value: object) -> str:
    if not isinstance(value, str):
        raise AssertionError(f'expected string, got {type(value).__name__}')
    return value


def present[T](value: T | None) -> T:
    if value is None:
        raise AssertionError('expected a populated adapter result')
    return value


class BytesFile:
    def __init__(self, content: bytes) -> None:
        self.content: bytes=content

    def read_bytes(self) -> bytes:
        return self.content


def json_http(response: "JSON") -> SlackHTTP:
    def request(url: str, body: Mapping[str, object],
                headers: Mapping[str, str], *, form: bool=False) -> "JSON":
        _ = url, body, headers, form
        return response
    return request


class RecordedRead:
    """Record provider calls while keeping their results out of Mock's Any API."""
    def __init__(self) -> None:
        self.call_args_list: list[object]=[]

    @property
    def call_count(self) -> int:
        return len(self.call_args_list)

    def record(self, *args: object, **kwargs: object) -> None:
        self.call_args_list.append(call(*args,**kwargs))

    def reset_mock(self) -> None:
        self.call_args_list.clear()

    def assert_not_called(self) -> None:
        unittest.TestCase().assertEqual(self.call_args_list,[])

    def assert_called_once_with(self, *args: object, **kwargs: object) -> None:
        unittest.TestCase().assertEqual(self.call_args_list,[call(*args,**kwargs)])


def recorded[S: RecordedRead, **P, T](
    function: Callable[Concatenate[S, P], T],
) -> Callable[Concatenate[S, P], T]:
    def invoke(self: S, /, *args: P.args, **kwargs: P.kwargs) -> T:
        # Record before binding defaults, preserving positional/keyword assertions.
        self.record(*args,**kwargs)
        return function(self,*args,**kwargs)
    return invoke


class EventRead(RecordedRead):
    @override
    def __init__(self) -> None:
        super().__init__()
        self.side_effect: Callable[[str, int, OrderRead | None], object] | None=None

    @recorded
    def __call__(self, kind: str, cutoff: int, orders: OrderRead | None) -> object:
        return self.side_effect(kind,cutoff,orders) if self.side_effect is not None else None


class OrderReader(RecordedRead):
    @override
    def __init__(self) -> None:
        super().__init__()
        self.return_value: OrderRead=OrderRead(0)

    @recorded
    def __call__(self, cutoff: int, full_day: bool=True,
                 failures: "list[ReadFailureEntry] | None"=None) -> OrderRead:
        _ = cutoff, full_day, failures
        return self.return_value


class EventFake:
    def __init__(self) -> None:
        self.read: EventRead=EventRead()

    def http(self, *args: object, **kwargs: object) -> None:
        _ = args, kwargs


class OrderFake:
    def __init__(self) -> None:
        self.read: OrderReader=OrderReader()
        self.deadline: float=float('inf')


class QueryOrderRows:
    def __init__(self, orders: list[tuple[object, object, object]]) -> None:
        self.orders: list[tuple[object, object, object]]=orders


class Offline(unittest.TestCase):
    @override
    def setUp(self) -> None:
        _TOKENS.clear();self.addCleanup(_TOKENS.clear)
        self.enterContext(no_network())


def order(index: int=1, **changes: Unpack[OrderChanges]) -> FixtureOrder:
    # Synthetic decimal IDs never saved as fixtures or written to test output.
    oid=str(10**12+index)
    value: FixtureOrder={'id':'gid://shopify/Order/'+oid,'legacyResourceId':oid,'createdAt':'2026-09-24T19:00:00Z',
               'sourceName':'channel:9601076','app':{'id':'gid://shopify/App/12875497473'},'test':False,'tags':[],
               'lineItems':{'nodes':[{'product':{'legacyResourceId':sorted(PRODUCTS)[0]}}],
                          'pageInfo':{'hasNextPage':False,'endCursor':None}}}
    value.update(changes);return value


def token_http(http: Callable[..., object]) -> Callable[..., object]:
    def request(url: str, *args: object, **kwargs: object) -> object:
        return ({'access_token':'fixture-token','expires_in':86399}
                if url.endswith('/oauth/access_token') else http(url,*args,**kwargs))
    return request


class ShopifyTests(Offline):
    def page(self) -> object:
        return {'data':{'orders':{'nodes':[],'pageInfo':{'hasNextPage':False,'endCursor':None}}}}

    def test_client_credentials_form_and_graphql_token(self) -> None:
        calls: list[tuple[str, Mapping[str, object], Mapping[str, object], bool]]=[]
        def http(url: str,body: Mapping[str, object],headers: Mapping[str, object],form: bool=False) -> object:
            calls.append((url,body,headers,form))
            return {'access_token':'fixture-token','expires_in':86399} if form else self.page()
        shop=Shopify('fixture-id','fixture-secret',http)
        self.assertTrue(shop.read(instant('2026-09-24T13:05:00')).success)
        self.assertEqual(calls[0],('https://beautyco.myshopify.com/admin/oauth/access_token',
                         {'client_id':'fixture-id','client_secret':'fixture-secret','grant_type':'client_credentials'},{},True))
        self.assertEqual(calls[1][0],'https://beautyco.myshopify.com/admin/api/'+API_VERSION+'/graphql.json')
        self.assertEqual(calls[1][2],{'X-Shopify-Access-Token':'fixture-token'});self.assertFalse(calls[1][3])
        self.assertNotIn('fixture-secret',repr(shop));self.assertNotIn('fixture-token',repr(shop))

    def test_token_reused_across_reads(self) -> None:
        calls: list[str]=[]
        def http(url: str,*args: object,**kwargs: object) -> object:
            _ = args, kwargs
            calls.append(url)
            return {'access_token':'fixture-token','expires_in':86399} if url.endswith('/access_token') else self.page()
        shop=Shopify('fixture-id','fixture-secret',http);t=instant('2026-09-24T13:05:00')
        with patch('monitor.shopify.time.monotonic',return_value=100):
            self.assertTrue(shop.read(t).success);self.assertTrue(shop.read(t+300).success)
        self.assertEqual(sum(url.endswith('/access_token') for url in calls),1);self.assertEqual(len(calls),3)

    def test_token_shared_across_instances_with_same_credentials(self) -> None:
        calls: list[str]=[];headers: list[Mapping[str, object]]=[]
        def http(url: str,body: Mapping[str, object],head: Mapping[str, object],form: bool=False) -> object:
            _ = body
            calls.append(url)
            if form:return {'access_token':'fixture-token','expires_in':86399}
            headers.append(head);return self.page()
        t=instant('2026-09-24T13:05:00')
        self.assertTrue(Shopify('fixture-id','fixture-secret',http).read(t).success)
        self.assertTrue(Shopify('fixture-id','fixture-secret',http).read(t+300).success)
        self.assertEqual(sum(url.endswith('/access_token') for url in calls),1);self.assertEqual(len(calls),3)
        self.assertEqual(headers,[{'X-Shopify-Access-Token':'fixture-token'}]*2)

    def test_token_cache_separates_clients_and_rotated_secrets(self) -> None:
        calls: list[str]=[]
        def http(url: str,*args: object,**kwargs: object) -> object:
            _ = args, kwargs
            calls.append(url)
            return {'access_token':'fixture-token','expires_in':86399} if url.endswith('/access_token') else self.page()
        t=instant('2026-09-24T13:05:00')
        for client,secret in (('fixture-id','fixture-secret'),('other-id','fixture-secret'),('fixture-id','rotated-secret')):
            self.assertTrue(Shopify(client,secret,http).read(t).success)
        self.assertEqual(sum(url.endswith('/access_token') for url in calls),3)

    def test_token_refetched_at_safety_margin_and_after_expiry(self) -> None:
        for elapsed in (86399-300,86400):
            with self.subTest(elapsed=elapsed):
                _TOKENS.clear()
                tokens: list[str]=[];headers: list[Mapping[str, object]]=[]
                def http(url: str,body: Mapping[str, object],head: Mapping[str, object],form: bool=False) -> object:
                    _ = url, body
                    if form:
                        tokens.append('fixture-token-'+str(len(tokens)))
                        return {'access_token':tokens[-1],'expires_in':86399}
                    headers.append(head);return self.page()
                shop=Shopify('fixture-id','fixture-secret',http);t=instant('2026-09-24T13:05:00')
                with patch('monitor.shopify.time.monotonic',return_value=100) as clock:
                    self.assertTrue(shop.read(t).success)
                    clock.return_value=100+86399-301;self.assertTrue(shop.read(t).success)
                    clock.return_value=100+elapsed;self.assertTrue(shop.read(t).success)
                self.assertEqual(len(tokens),2)
                self.assertEqual([h['X-Shopify-Access-Token'] for h in headers],[tokens[0],tokens[0],tokens[1]])

    def test_token_failure_or_malformed_response_is_not_zero(self) -> None:
        responses: list[object]=[DeliveryFailure(),{},None,[],{'access_token':'','expires_in':86399}]
        responses.extend({'access_token':'fixture-token','expires_in':v} for v in (None,0,-1,'86399',True,float('inf'),float('nan'),10**400))
        for response in responses:
            with self.subTest(response=type(response).__name__):
                calls: list[str]=[]
                def http(url: str,*args: object,**kwargs: object) -> object:
                    _ = args, kwargs
                    calls.append(url)
                    if isinstance(response,DeliveryFailure):raise response
                    return response
                shop=Shopify('fixture-id','fixture-secret',http)
                result=shop.read(instant('2026-09-24T13:05:00'))
                self.assertFalse(result.success);self.assertFalse(result.pagination_complete);self.assertEqual(result.orders,[])
                self.assertEqual(calls,['https://beautyco.myshopify.com/admin/oauth/access_token'])

    def test_failed_read_drops_cached_token(self) -> None:
        tokens: list[str]=[];headers: list[Mapping[str, object]]=[];pages=[self.page(),{'errors':[{'message':'redacted'}]},self.page()]
        def http(url: str,body: Mapping[str, object],head: Mapping[str, object],form: bool=False) -> object:
            _ = url, body
            if form:
                tokens.append('fixture-token-'+str(len(tokens)))
                return {'access_token':tokens[-1],'expires_in':86399}
            headers.append(head);return pages.pop(0)
        shop=Shopify('fixture-id','fixture-secret',http);t=instant('2026-09-24T13:05:00')
        self.assertTrue(shop.read(t).success)
        result=shop.read(t)
        self.assertFalse(result.success);self.assertFalse(result.pagination_complete);self.assertEqual(result.orders,[])
        self.assertTrue(shop.read(t).success);self.assertEqual(len(tokens),2)
        self.assertEqual([h['X-Shopify-Access-Token'] for h in headers],[tokens[0],tokens[0],tokens[1]])

    def test_failed_read_invalidates_token_for_other_instances(self) -> None:
        tokens: list[str]=[];headers: list[Mapping[str, object]]=[];pages=[self.page(),self.page(),{'errors':[{'message':'redacted'}]},self.page()]
        def http(url: str,body: Mapping[str, object],head: Mapping[str, object],form: bool=False) -> object:
            _ = url, body
            if form:
                tokens.append('fixture-token-'+str(len(tokens)))
                return {'access_token':tokens[-1],'expires_in':86399}
            headers.append(head);return pages.pop(0)
        first=Shopify('fixture-id','fixture-secret',http);second=Shopify('fixture-id','fixture-secret',http)
        t=instant('2026-09-24T13:05:00')
        self.assertTrue(first.read(t).success);self.assertTrue(second.read(t).success)
        self.assertFalse(first.read(t).success);self.assertTrue(second.read(t).success)
        self.assertEqual(len(tokens),2)
        self.assertEqual([h['X-Shopify-Access-Token'] for h in headers],[tokens[0],tokens[0],tokens[0],tokens[1]])

    def test_malformed_graphql_response_clears_shared_token(self) -> None:
        responses: tuple[object, ...]=(None,[])
        for response in responses:
            with self.subTest(response=response):
                calls: list[str]=[]
                def http(url: str,*args: object,**kwargs: object) -> object:
                    _ = args, kwargs
                    calls.append(url)
                    return {'access_token':'fixture-token','expires_in':86399} if url.endswith('/access_token') else response
                result=Shopify('fixture-id','fixture-secret',http).read(instant('2026-09-24T13:05:00'))
                self.assertFalse(result.success);self.assertFalse(result.pagination_complete);self.assertEqual(result.orders,[])
                self.assertEqual(len(calls),2);self.assertFalse(_TOKENS)

    def test_token_acquisition_respects_deadline(self) -> None:
        from monitor.http import HTTP
        t=instant('2026-09-24T13:05:00');calls: list[tuple[object, ...]]=[]
        def record_http(*args: object, **kwargs: object) -> None:
            _ = kwargs
            calls.append(args)
        shop=Shopify('fixture-id','fixture-secret',record_http);shop.deadline=100
        with patch('monitor.shopify.time.monotonic',return_value=100):
            self.assertFalse(shop.read(t).success)
        self.assertEqual(calls,[])
        http=HTTP();shop=Shopify('fixture-id','fixture-secret',http);shop.deadline=120
        def request(*args: object,**kwargs: object) -> None:
            _ = args, kwargs
            self.assertEqual(http.deadline,120)
            raise DeliveryFailure()
        with patch('monitor.shopify.time.monotonic',return_value=100),patch.object(HTTP,'__call__',side_effect=request) as call:
            result=shop.read(t)
        self.assertFalse(result.success);self.assertFalse(result.pagination_complete);self.assertEqual(result.orders,[])
        call.assert_called_once()

    def test_all_classification_rules(self) -> None:
        self.assertEqual(classify(order()),'website')
        self.assertEqual(classify(order(sourceName='channel:6094900',app={'id':'gid://shopify/App/6167201'})),'website')
        self.assertIsNone(classify(order(test=True)))
        self.assertIsNone(classify(order(tags=['Subscription Recurring Order'])))
        self.assertEqual(classify(order(app={'id':'gid://shopify/App/1354745'})),'non_website')
        self.assertEqual(classify(order(sourceName='subscription_contract_checkout_one')),'non_website')
        self.assertEqual(classify(order(sourceName='unknown')),'unclassified')
        self.assertEqual(classify(order(cancelledAt='yesterday',refunded=True)),'website')
        value=order();value['lineItems']['nodes']=[];self.assertIsNone(classify(value))
        value['lineItems']['nodes']=[{'product':None}];self.assertIsNone(classify(value))
        value['lineItems']['nodes']=[{'product':None},{'product':{'legacyResourceId':'8845892059188'}}]
        self.assertEqual(classify(value),'website')
        self.assertIsNone(classify(order(tags=['Subscription Recurring Order - Loop'])))

    def test_both_pagination_levels_dedup_bounds_and_actual_poll(self) -> None:
        calls: list[Mapping[str, object]]=[];a=order();a['lineItems']['nodes']=[]
        a['lineItems']['pageInfo']={'hasNextPage':True,'endCursor':'line-next'}
        cutoff=instant('2026-09-24T13:05:00')
        def http(url: str,body: Mapping[str, object],headers: Mapping[str, object]) -> object:
            _ = headers
            calls.append(body)
            self.assertIn(API_VERSION,url)
            if 'query Lines' in string_value(body['query']):
                return {'data':{'order':{'lineItems':order()['lineItems']}}}
            if object_value(body['variables'])['after'] is None:
                return {'data':{'orders':{'nodes':[copy.deepcopy(a)],'pageInfo':{'hasNextPage':True,'endCursor':'order-next'}}}}
            return {'data':{'orders':{'nodes':[order(),order(2,sourceName='unknown'),order(3,createdAt='2026-09-24T20:05:00Z')],
                                      'pageInfo':{'hasNextPage':False,'endCursor':None}}}}
        result=Shopify('fixture-id','fixture-secret',token_http(http),clock=lambda:cutoff+42).read(cutoff)
        self.assertTrue(result.pagination_complete);self.assertTrue(result.success)
        self.assertEqual(len(result.orders),2);self.assertEqual(result.unclassified,1);self.assertEqual(result.at,cutoff+42)
        self.assertEqual(len(calls),3)
        self.assertIn('2026-09-24T04:00:00Z',string_value(object_value(calls[0]['variables'])['query']))
        self.assertIn('sortKey: CREATED_AT',string_value(calls[0]['query']))
        self.assertIn('orders(first: 25',string_value(calls[0]['query']))
        self.assertIn('lineItems(first: 10)',string_value(calls[0]['query']))

    def test_truncated_or_failed_line_page_is_not_zero(self) -> None:
        a=order();a['lineItems']['pageInfo']={'hasNextPage':True,'endCursor':None}
        def http(*args: object) -> object:
            _ = args
            return {'data':{'orders':{'nodes':[a],'pageInfo':{'hasNextPage':False,'endCursor':None}}}}
        result=Shopify('fixture-id','fixture-secret',token_http(http)).read(instant('2026-09-24T13:05:00'))
        self.assertFalse(result.pagination_complete);self.assertFalse(result.success)

    def test_failed_order_page_and_exclusion_hook(self) -> None:
        result=Shopify('fixture-id','fixture-secret',token_http(lambda *args:{'errors':[{'message':'redacted'}]})).read(instant('2026-09-24T13:05:00'))
        self.assertFalse(result.success)
        response={'data':{'orders':{'nodes':[order()],'pageInfo':{'hasNextPage':False,'endCursor':None}}}}
        result=Shopify('fixture-id','fixture-secret',token_http(lambda *a:response),excluded=lambda o:True).read(instant('2026-09-24T13:05:00'))
        self.assertTrue(result.success);self.assertEqual(result.orders,[])


class ShopifyReliabilityTests(Offline):
    def page(self,**extra: object) -> object:
        return dict({'data':{'orders':{'nodes':[order()],'pageInfo':{'hasNextPage':False,'endCursor':None}}}},**extra)

    def test_throttled_request_waits_then_succeeds(self) -> None:
        replies=[{'errors':[{'message':'Throttled','extensions':{'code':'THROTTLED'}}],
                  'extensions':{'cost':{'requestedQueryCost':300,'throttleStatus':{'currentlyAvailable':100,'restoreRate':50}}}},self.page()]
        shop=Shopify('fixture-id','fixture-secret',token_http(lambda *a:replies.pop(0)));waits: list[float]=[];shop.sleep=waits.append
        result=shop.read(instant('2026-09-24T13:05:00'))
        self.assertTrue(result.success);self.assertEqual(waits,[4.0]);self.assertEqual(len(result.orders),1)

    def test_persistent_throttling_fails_the_read(self) -> None:
        throttled={'errors':[{'extensions':{'code':'THROTTLED'}}]}
        shop=Shopify('fixture-id','fixture-secret',token_http(lambda *a:throttled))
        def sleep(_seconds: object) -> None:
            pass
        shop.sleep=sleep
        result=shop.read(instant('2026-09-24T13:05:00'))
        self.assertFalse(result.success);self.assertFalse(result.pagination_complete)

    def test_search_warning_is_never_a_complete_read(self) -> None:
        page=self.page(extensions={'search':[{'path':['orders'],'warnings':[{'field':'created_at','message':'Invalid value'}]}]})
        result=Shopify('fixture-id','fixture-secret',token_http(lambda *a:page)).read(instant('2026-09-24T13:05:00'))
        self.assertFalse(result.success)

    def test_five_minute_reads_cover_three_hours_hourly_reads_the_day(self) -> None:
        calls: list[str]=[]
        def http(url: str,body: Mapping[str, object],headers: Mapping[str, object]) -> object:
            _ = url, headers
            calls.append(string_value(object_value(body['variables'])['query']));return self.page()
        _ = Shopify('fixture-id','fixture-secret',token_http(http)).read(instant('2026-09-24T13:05:00'),full_day=False)
        _ = Shopify('fixture-id','fixture-secret',token_http(http)).read(instant('2026-09-24T13:05:00'))
        self.assertIn("created_at:>='2026-09-24T17:05:00Z'",calls[0])
        self.assertIn("created_at:>='2026-09-24T04:00:00Z'",calls[1])


class WarehouseHistoryTests(Offline):
    def test_prior_day_history_reads_the_view_with_replay_qualification(self) -> None:
        from monitor.queries import WAREHOUSE, VIEW
        replay=Path('replay/queries.sql').read_text()
        view=VIEW.read_text();cte=WAREHOUSE.read_text()
        # Keep classification and qualification byte-identical to the immutable replay.
        for first,last in (('        toString(legacy_resource_id)', '      WHERE test = false\n'),
                           ('        AND NOT (position', "'Subscription Recurring Order') > 0)\n"),
                           ('        AND (position', "'Product/8845892780084') > 0)\n")):
            start=replay.index(first);end=replay.index(last,start)+len(last)
            self.assertIn(replay[start:end],view)
        start=replay.index('          SELECT toString(properties.order_id)')
        end=replay.index('        )\n',start)+len('        )\n')
        self.assertIn(replay[start:end],cte)
        self.assertNotIn('{',view);self.assertNotIn('FROM events',view)
        self.assertNotIn('toDateTime(',view)
        self.assertTrue(cte.split('  eg_orders AS (')[1].endswith('  ),\n'))
        # Bounds and exclusion filter the view inside a subquery: at the aggregate level `ot` is the min() alias, which HogQL rejects in WHERE.
        self.assertIn('    FROM (\n      SELECT oid, ot, channel\n      FROM eg_orders_warehouse\n      WHERE ot >= ',cte)
        self.assertLess(cte.index('AND oid NOT IN'),cte.index('    )\n    GROUP BY oid'))
        t=instant('2026-09-23T13:05:00')
        for kind in ('hourly','health'):
            q=render(kind,t,None)['query']
            self.assertIn('FROM eg_orders_warehouse',q)
            # The health query retains its numeric-ID regex quantifier {6,}.
            self.assertNotRegex(q,r'\{[a-z_]+\}')
            self.assertNotIn('shopify.orders',q)
            self.assertIn("ot >= toDateTime('2026-09-22 07:00:00')",q)
            self.assertIn("ot < toDateTime('2026-09-23 20:05:00')",q)
            self.assertIn('2026-09-21 22:06:00',q);self.assertIn('GROUP BY oid\n  ),\n',q)
            self.assertEqual(q.count('eg_orders AS ('),1);self.assertNotIn('arrayJoin([tuple(',q)
        ing=render('ingestion',t,None)['query']
        for absent in ('{','shopify.orders','eg_orders_warehouse'):self.assertNotIn(absent,ing)
        self.assertIn("AND timestamp >= toDateTime('2026-09-21 07:00:00')",ing)

    def test_prior_day_snapshot_renders_all_four_kinds_without_live_orders(self) -> None:
        from monitor.fixtures import healthy, ingestion
        now=instant('2026-09-24T13:07:00');t=instant('2026-09-23T13:05:00')
        events=EventFake();orders=OrderFake()
        def read(kind: str,tick: int,value: OrderRead | None) -> object:
            _ = render(kind,tick,value)
            return {'health':healthy(),'ingestion':ingestion(),'hourly':{'cohort':1000,'conv_eg':1},'diagnostics':{}}[kind]
        events.read.side_effect=read
        source=LiveSource(events,orders,clock=lambda:now);source.begin(now)
        value=source.snapshot(t,hourly=True)
        self.assertEqual(events.read.call_args_list,[call(kind,t,None) for kind in ('health','ingestion','hourly','diagnostics')])
        orders.read.assert_not_called()
        self.assertIsNotNone(value.ingestion);self.assertTrue(present(value.source).ingestion_success)

    def test_view_definition_invalidates_history_revision(self) -> None:
        from monitor.queries import VIEW
        before=LiveSource(EventFake(),OrderFake()).revision
        with patch('monitor.sources.VIEW',BytesFile(VIEW.read_bytes()+b'\n-- changed definition\n')):
            self.assertNotEqual(LiveSource(EventFake(),OrderFake()).revision,before)

    def test_page_set_change_recomputes_history_instead_of_using_five_page_cache(self) -> None:
        from monitor.queries import TEMPLATE, PAGE_SET_REVISION
        from monitor.store import SQLiteStore
        from monitor.fixtures import healthy, ingestion
        now=instant('2026-10-16T13:05:00');tick=instant('2026-10-15T13:05:00')
        store=SQLiteStore();self.addCleanup(store.close)
        with patch('monitor.sources.TEMPLATE',BytesFile(TEMPLATE.read_bytes().replace(b'eg41-bof-rd5|',b''))):
            old_revision=LiveSource(EventFake(),OrderFake()).revision
        events=EventFake();orders=OrderFake()
        def read(kind: str, *_args: object) -> object:
            return {
            'health':healthy(pageviews_30m=250), 'ingestion':ingestion(),
            'hourly':{'cohort':1100,'conv_eg':30}, 'diagnostics':{}}[kind]
        events.read.side_effect=read
        source=LiveSource(events,orders,clock=lambda:now,store=store);source.begin(now)
        self.assertNotEqual(source.revision,old_revision)
        self.assertEqual(source.metric_revision,PAGE_SET_REVISION)
        store.cache_put(tick,'hourly',old_revision,{'hourly':{'cohort':9999}})
        self.assertEqual(present(source.historical(tick,True).hourly)['cohort'],1100)
        self.assertEqual(events.read.call_count,4);orders.read.assert_not_called()
        self.assertEqual(object_value(object_value(store.cache_get(tick,'hourly',old_revision))['hourly'])['cohort'],9999)
        events.read.reset_mock()
        self.assertEqual(present(source.historical(tick,True).hourly)['cohort'],1100)
        events.read.assert_not_called()

    def test_missing_view_cannot_be_cached_as_complete_history(self) -> None:
        from monitor.store import SQLiteStore
        now=instant('2026-09-24T13:07:00');t=instant('2026-09-23T13:05:00')
        store=SQLiteStore();self.addCleanup(store.close)
        def http(url: str,body: Mapping[str, object],headers: Mapping[str, object]) -> "JSON":
            _ = url, headers
            if 'FROM eg_orders_warehouse' in string_value(object_value(body['query'])['query']):return {'error':'unknown table'}
            columns: "list[JSON]"=list(sorted(COLUMNS['ingestion']))
            row: "list[JSON]"=[t if c=='tick' else 0 for c in columns]
            return {'columns':columns,'results':[row]}
        events=PostHog('fixture',http)
        with self.assertRaises(ReadFailure):_ = events.read('health',t,None)
        source=LiveSource(events,OrderFake(),clock=lambda:now,store=store);source.begin(now)
        self.assertIsNone(source.historical(t,True).hourly)
        self.assertIsNone(store.cache_get(t,'hourly',source.revision))

    def test_live_source_reads_warehouse_for_prior_days_only(self) -> None:
        from monitor.fixtures import healthy, ingestion
        now=instant('2026-09-24T13:07:00');events=EventFake();orders=OrderFake();seen: list[tuple[int, bool]]=[]
        orders.read.return_value=OrderRead(now)
        def read(kind: str,tick: int,value: OrderRead | None) -> object:
            seen.append((tick,value is None))
            return {'health':healthy(),'ingestion':ingestion(),'hourly':{'cohort':1000,'conv_eg':1},'diagnostics':{}}[kind]
        events.read.side_effect=read
        source=LiveSource(events,orders,clock=lambda:now);source.begin(now)
        _ = source.snapshot(instant('2026-09-23T13:05:00'),True)
        self.assertEqual(orders.read.call_count,0);self.assertTrue(all(w for _,w in seen))
        seen.clear();_ = source.snapshot(instant('2026-09-24T13:05:00'),False)
        orders.read.assert_called_once_with(instant('2026-09-24T13:05:00'),False,failures=[])
        self.assertFalse(any(w for _,w in seen))


class QueryTests(Offline):
    def test_cutoffs_prefixes_and_typed_order_literal(self) -> None:
        t=instant('2026-09-24T01:05:00');mid=instant('2026-09-24T00:00:00')
        rows: "list[OrderRow]"=[(str(10**12+i),mid-60 if i==0 else mid+60,'website') for i in range(2)]
        rows.append((str(10**12+9),t,'website'))
        orders=OrderRead(t,orders=rows)
        q=render('hourly',t,orders)
        self.assertNotIn('values',q);self.assertNotIn('{orders}',q['query'])
        # One homogeneous tuple array with a typing sentinel; the order created at the cutoff is not visible.
        self.assertIn("arrayJoin([tuple('', 0, ''), tuple('1000000000000', %d, 'website'), tuple('1000000000001', %d, 'website')])"%(mid-60,mid+60),q['query'])
        self.assertNotIn(str(10**12+9),q['query'])
        empty=render('hourly',t,OrderRead(t))['query']
        self.assertIn("arrayJoin([tuple('', 0, '')])",empty);self.assertIn("WHERE o.1 != ''",empty)
        for bad in [("1' OR 1=1",mid,'website'),('1',str(mid),'website'),('1',mid,"x')")]:
            with self.assertRaises(ValueError):_ = render('hourly',t,QueryOrderRows([bad]))
        self.assertIn('e.timestamp < fromUnixTimestamp(g.1)',q['query'])
        self.assertIn('e.created_at < fromUnixTimestamp(g.1 - 0)',q['query'])
        self.assertIn('tuple(e.timestamp, e.uuid)',q['query'])
        self.assertIn("multiIf(bought_any, 'counted'",q['query'])
        self.assertIn('-- BEGIN meta_prefixes',q['query']);self.assertNotIn('shopify.orders',q['query'])
        self.assertNotIn('Subscription Recurring Order',q['query'])
        self.assertEqual(q['query'].count('SELECT grid.tick'),1)
        health=render('health',t,orders)['query']
        self.assertIn('uniqExactIf(e.person_id',health)
        self.assertIn('o.ot >= fromUnixTimestamp(g - 10800)',health)
        self.assertIn('toDate(toTimeZone(o.ot',health)
        ing=render('ingestion',t,orders)['query']
        self.assertIn('created_at >= fromUnixTimestamp(g - 0 - 900)',ing)
        self.assertIn("AND timestamp >= toDateTime('2026-09-22 07:00:00')",ing)

    def test_health_lookback_is_elapsed_time_at_dst(self) -> None:
        t=int(datetime(2026,11,1,2,5,tzinfo=PT).timestamp())
        q=render('health',t,OrderRead(t))['query']
        self.assertIn('2026-11-01 07:05:00',q)

    def test_response_empty_truncated_errors_rejected(self) -> None:
        t=instant('2026-09-24T13:05:00')
        responses: "tuple[JSON, ...]"=({},{'columns':['tick'],'results':[]},{'columns':['tick'],'results':[[t]],'has_more':True},
                         {'columns':['tick'],'results':[[t]],'is_cached':True})
        for response in responses:
            with self.assertRaises(ReadFailure):_ = PostHog('fixture',lambda *a:response).read('health',t,OrderRead(t))
        columns: "list[JSON]"=list(sorted(COLUMNS['hourly']))
        row: "list[JSON]"=[t if c=='tick' else 0 for c in columns]
        response: "JSON"={'columns':columns,'results':[row]}
        self.assertEqual(PostHog('fixture',lambda *a:response).read('hourly',t,OrderRead(t))['cohort'],0)

    def test_network_guard_blocks_http_even_with_credentials(self) -> None:
        import urllib.request
        import socket
        with self.assertRaises(AssertionError):urllib.request.urlopen('https://example.invalid')
        with self.assertRaises(AssertionError):_ = socket.socket()
        with self.assertRaises(AssertionError):_ = PostHog('fixture').read('health',instant('2026-09-24T13:05:00'),OrderRead(0))


class SlackTests(Offline):
    def test_blocks_and_fallback_on_posts_and_threads(self) -> None:
        from monitor.formatting import format_blocks
        fixture: "FormattingIntent"={'detector':'measurement','values':{},
            'time':instant('2026-09-22T13:05:00'),'severity':'P1','action':'initial','mode':'strict','context':{}}
        layout = format_blocks(fixture)
        calls: list[tuple[str, Mapping[str, object], dict[str, bool]]] = []
        def http(url: str, body: Mapping[str, object], headers: Mapping[str, str], **options: bool) -> "JSON":
            _ = headers
            calls.append((url, body, options))
            return {'ok': True, 'ts': '123.1'}
        with patch.dict(os.environ, MONITOR_MODE='live', MONITOR_POSTING_ENABLED='true'):
            slack = Slack('fixture', http)
            for parent in (None,'123.0'):
                _ = slack.send('key', 'unchanged fallback', blocks=layout, parent=parent)
                url, body, options = calls[-1]
                self.assertEqual(url.rsplit('/', 1)[1], 'chat.postMessage')
                self.assertEqual(body['text'], 'unchanged fallback')
                self.assertEqual(body['blocks'], layout)
                self.assertEqual(body['metadata'], {'event_type': 'cvr_monitor', 'event_payload': {'dedupe_key': 'key'}})
                self.assertEqual(body['channel'], 'C0EXAMPLE01')
                self.assertEqual(options, {})  # Write bodies stay JSON.
                if parent:
                    self.assertEqual(body['thread_ts'], '123.0')
                else:
                    self.assertNotIn('thread_ts', body)
            _ = slack.send('plain', 'fallback')
            self.assertNotIn('blocks', calls[-1][1])
            _ = slack.send('clear', 'fallback', blocks=[])
            self.assertEqual(calls[-1][1]['blocks'], [])

    def client(self,http: SlackHTTP) -> Slack:
        env=patch.dict(os.environ,{'MONITOR_MODE':'live','MONITOR_POSTING_ENABLED':'true'},clear=True)
        self.enterContext(env)
        return Slack('fixture',http)

    def test_broadcast_is_set_only_for_replies(self) -> None:
        calls: list[Mapping[str, object]]=[]
        def http(url: str,body: Mapping[str, object],headers: Mapping[str, str],**options: bool) -> "JSON":
            _ = url,headers,options
            calls.append(body)
            return {'ok':True,'ts':'1.1'}
        slack=self.client(http)
        for parent in (None,'','1.0'):
            for broadcast in (False,True):
                _ = slack.send('key','message',parent=parent,broadcast=broadcast)
                body=calls[-1]
                with self.subTest(parent=parent,broadcast=broadcast):
                    if parent and broadcast:self.assertIs(body['reply_broadcast'],True)
                    else:self.assertNotIn('reply_broadcast',body)

    def test_lookup_reconciles_a_paginated_broadcast_reply_by_metadata(self) -> None:
        calls: list[tuple[str,Mapping[str,object]]]=[]
        def http(url: str,body: Mapping[str, object],headers: Mapping[str, str],form: bool=False) -> "JSON":
            _ = headers
            self.assertTrue(form)
            calls.append((url,body))
            if not body.get('cursor'):
                return {'ok':True,'messages':[{'ts':'1.0','text':'parent'}],
                        'response_metadata':{'next_cursor':'next'}}
            return {'ok':True,'messages':[{'type':'message','subtype':'thread_broadcast',
                'ts':'1.1','thread_ts':'1.0','metadata':{'event_type':'cvr_monitor',
                    'event_payload':{'dedupe_key':'broadcast-key'}}}]}
        slack=self.client(http)
        self.assertEqual(slack.lookup('broadcast-key',parent='1.0'),'1.1')
        self.assertEqual(len(calls),2)
        for url,body in calls:
            self.assertTrue(url.endswith('/conversations.replies'))
            self.assertEqual(body['ts'],'1.0')
            self.assertIs(body['include_all_metadata'],True)

    def test_all_operations_use_production_channel(self) -> None:
        calls: list[tuple[str, object]]=[]
        def http(url: str,body: Mapping[str, object],headers: Mapping[str, str],**kwargs: bool) -> "JSON":
            _ = headers, kwargs
            calls.append((url.rsplit('/',1)[-1],body['channel']))
            return {'ok':True,'ts':'1.0','messages':[],'message':{'reactions':[]}}
        s=self.client(http)
        _ = s.send('key','text');_ = s.send('reply','text',parent='1.0')
        _ = s.lookup('key');_ = s.lookup('reply',parent='1.0');_ = s.acknowledged('1.0')
        self.assertEqual(calls,[(method,'C0EXAMPLE01') for method in ('chat.postMessage','chat.postMessage',
            'conversations.history','conversations.replies','reactions.get')])

    def test_gate_exact_value_and_rechecked_on_every_call(self) -> None:
        self.assertFalse(enabled({}));self.assertFalse(enabled({'MONITOR_MODE':'live','MONITOR_POSTING_ENABLED':'True'}))
        with patch.dict(os.environ,{},clear=True):
            with self.assertRaises(RuntimeError):_ = Slack('fixture')
        s=self.client(json_http({'ok':True,'ts':'1.0'}))
        os.environ['MONITOR_POSTING_ENABLED']='false'
        with self.assertRaises(DeliveryFailure):_ = s.send('key','text')

    def test_metadata_post_reaction_and_ambiguous_lookup(self) -> None:
        calls: list[tuple[str, Mapping[str, object]]]=[]
        def http(url: str,body: Mapping[str, object],headers: Mapping[str, str],form: bool=False) -> "JSON":
            # Write methods are JSON; read methods must be form-encoded.
            _ = headers
            self.assertEqual(form,not url.endswith('chat.postMessage'))
            calls.append((url,body))
            if url.endswith('reactions.get'):return {'ok':True,'message':{'reactions':[{'name':'eyes','count':1}]}}
            if url.endswith('conversations.history'):
                if not body.get('cursor'):return {'ok':True,'messages':[],'response_metadata':{'next_cursor':'next'}}
                return {'ok':True,'messages':[{'ts':'1.0','metadata':{'event_payload':{'dedupe_key':'key'}}}]}
            return {'ok':True,'ts':'1.0'}
        s=self.client(http)
        self.assertEqual(s.send('key','text'),'1.0')
        self.assertEqual(object_value(object_value(calls[-1][1]['metadata'])['event_payload'])['dedupe_key'],'key')
        _ = s.send('reply','text',parent='1.0');self.assertEqual(calls[-1][1]['thread_ts'],'1.0')
        self.assertEqual(s.lookup('key',oldest=1000.0),'1.0');self.assertTrue(s.acknowledged('1.0'))
        self.assertEqual(calls[-3][1]['oldest'],'700.000000')
        self.assertTrue(all(body['channel']=='C0EXAMPLE01' for _,body in calls))
        calls.clear();_ = s.lookup('reply',parent='1.0')
        # Thread replies are searched only in the thread, never by scanning channel history.
        self.assertTrue(all(url.endswith('conversations.replies') for url,_ in calls))

    def test_malformed_reaction_response_is_a_delivery_failure(self) -> None:
        s=self.client(json_http({'ok':True}))
        with self.assertRaises(DeliveryFailure):_ = s.acknowledged('1.0')

    def test_failed_reconciliation_is_not_absence(self) -> None:
        s=self.client(json_http({'ok':False}))
        with self.assertRaises(DeliveryFailure):_ = s.lookup('key')


class HandlerTests(Offline):
    def test_cron_passes_its_start_time_to_runner_budget(self) -> None:
        # Regression: omitting started= lets the runner start its own budget clock.
        from api.cron.tick import handler
        h=handler.__new__(handler);h.headers=Message();h.headers['Authorization']='Bearer fixture';h.wfile=io.BytesIO()
        with patch.dict(os.environ,{'CRON_SECRET':'fixture'}),patch.object(h,'send_response'),\
             patch.object(h,'send_header'),patch.object(h,'end_headers'),\
             patch('api.cron.tick.run',return_value={'state':'committed','tick':1}) as run,\
             patch('api.cron.tick.time.monotonic',return_value=1234.5):
            h.do_GET()
        run.assert_called_once()
        self.assertEqual(object_value(present(run.call_args).kwargs)['started'],1234.5)

    def test_missing_wrong_correct_auth_and_no_runner_on_rejection(self) -> None:
        from api.cron.tick import authorized, handler
        with patch.dict(os.environ,{},clear=True):self.assertFalse(authorized('Bearer None'))
        with patch.dict(os.environ,{'CRON_SECRET':'fixture'}):
            self.assertFalse(authorized(None));self.assertFalse(authorized('Bearer wrong'));self.assertTrue(authorized('Bearer fixture'))
            for auth,code in ((None,401),('Bearer wrong',401),('Bearer é',401),('Bearer fixture',200)):
                h=handler.__new__(handler);h.headers=Message();h.wfile=io.BytesIO()
                if auth is not None:h.headers['Authorization']=auth
                with patch.object(h,'send_response') as response,patch.object(h,'send_header'),patch.object(h,'end_headers'),patch('api.cron.tick.run',return_value={'state':'committed','tick':1}) as run:
                    h.do_GET();response.assert_called_once_with(code)
                    self.assertEqual(run.call_count,int(code==200))

    def test_disabled_mode_is_explicit_503_not_a_committed_run(self) -> None:
        from api.cron.tick import handler
        for env in ({},{'MONITOR_MODE':'Live'},{'MONITOR_MODE':'dry-run','MONITOR_POSTING_ENABLED':'true'}):
            h=handler.__new__(handler);h.headers=Message();h.headers['Authorization']='Bearer fixture';h.wfile=io.BytesIO()
            with patch.dict(os.environ,dict(env,CRON_SECRET='fixture'),clear=True),patch.object(h,'send_response') as response,\
                 patch.object(h,'send_header'),patch.object(h,'end_headers'):
                h.do_GET()
            response.assert_called_once_with(503);self.assertEqual(h.wfile.getvalue(),b'{"state":"disabled"}')

    def test_vercel_monitor_and_independent_investigator_crons(self) -> None:
        config=object_value(loads(Path('vercel.json').read_text()))
        self.assertEqual(config['crons'],[{'path':'/api/cron/tick','schedule':'*/5 * * * *'},
                                        {'path':'/api/cron/investigate','schedule':'2-59/5 * * * *'}])
        monitor=object_value(object_value(config['functions'])['api/cron/tick.py'])
        investigator=object_value(object_value(config['functions'])['api/cron/investigate.py'])
        self.assertEqual(monitor['maxDuration'],240)
        self.assertEqual(investigator['maxDuration'],300)
        self.assertEqual(investigator['excludeFiles'],monitor['excludeFiles'])


class LiveSourceTests(Offline):
    def test_incomplete_orders_cannot_become_zero_baseline(self) -> None:
        from monitor.store import SQLiteStore
        from monitor.fixtures import healthy, ingestion
        t=instant('2026-09-24T13:05:00');store=SQLiteStore()
        self.addCleanup(store.close)
        events=EventFake();orders=OrderFake()
        orders.read.return_value=OrderRead(t,False,False)
        def read(kind: str,*args: object) -> object:
            _ = args
            return {'health':healthy(),'ingestion':ingestion(),'hourly':{'cohort':1000,'conv_eg':0},'diagnostics':{}}[kind]
        events.read.side_effect=read
        source=LiveSource(events,orders,clock=lambda:t,store=store);source.begin(t)
        self.assertIsNone(source.historical(t,True).hourly)
        self.assertIsNone(store.cache_get(t,'hourly',source.revision))
        orders.read.return_value=OrderRead(t)
        source.begin(t);value=source.historical(t,True)
        self.assertEqual(present(value.hourly)['cohort'],1000)
        source.begin(t);before=orders.read.call_count
        self.assertEqual(present(source.historical(t,True).hourly)['cohort'],1000)
        self.assertEqual(orders.read.call_count,before)

    def test_diagnostics_failure_drops_context_not_source_health(self) -> None:
        from monitor.fixtures import healthy, ingestion
        t=instant('2026-09-24T13:05:00');events=EventFake();orders=OrderFake()
        orders.read.return_value=OrderRead(t)
        def read(kind: str,*args: object) -> object:
            _ = args
            if kind=='diagnostics':raise ReadFailure('diagnostics timeout')
            return {'health':healthy(),'ingestion':ingestion(),'hourly':{'cohort':1000,'conv_eg':1}}[kind]
        events.read.side_effect=read
        source=LiveSource(events,orders,clock=lambda:t);source.begin(t)
        value=source.snapshot(t,True)
        self.assertTrue(present(value.source).ingestion_success);self.assertEqual(value.diagnostics,{})
        self.assertEqual(present(value.hourly)['cohort'],1000)

    def test_window_orders_stay_transient_in_request_not_stored_aggregate(self) -> None:
        from monitor.store import SQLiteStore
        from monitor.fixtures import healthy, ingestion
        t=instant('2026-09-24T13:05:00');store=SQLiteStore();self.addCleanup(store.close)
        events=EventFake();orders=OrderFake();oid=str(10**12+789)
        orders.read.return_value=OrderRead(t,orders=[(oid,t-1,'website')])
        def read(kind: str, *_args: object) -> object:
            return {'health':healthy(),'ingestion':ingestion(),'hourly':{'cohort':1000,'conv_eg':1},'diagnostics':{}}[kind]
        events.read.side_effect=read
        source=LiveSource(events,orders,clock=lambda:t,store=store);source.begin(t);_ = source.historical(t,True)
        self.assertNotIn(oid,json.dumps(store.cache_get(t,'hourly',source.revision)))
