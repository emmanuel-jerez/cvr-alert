"""Protect malformed-input exceptions, diagnostics and warning bytes.

Every named case drives a real adapter/current_read path with fake transport input.
No exception or log field is normalized. Fixed clocks and jitter make timing exact.
"""
import copy
import io
import json
import logging
import unittest
from unittest.mock import patch
from collections.abc import Callable, Iterable
from contextlib import ExitStack
from typing import TYPE_CHECKING, ClassVar, Never, TypedDict, override

from monitor.http import (ReadFailure, DeliveryFailure, current_read, HTTP)
from monitor.offline import no_network
from monitor.shopify import Shopify, PRODUCTS
from monitor.sources import PostHog, COLUMNS
from golden_support import TICK, golden_json, assert_golden, json_object, json_array, json_value


if TYPE_CHECKING:
    from monitor.narrowing import JSON
    from monitor.http import DeliveryKind, ReadFailureEntry


class Observation(TypedDict):
    outcome: dict[str, object]
    failures: list["ReadFailureEntry"]
    logs: list[str]


class ShopifyOptions(TypedDict, total=False):
    budget: float
    request_budget: bool


class AggregateEnvelope(TypedDict):
    columns: list[str]
    results: list[list["JSON"]]


def observe(read: Callable[[], object], provider: str, kind: str, *, deadline: float = 1000, advance: bool = False, jitter: float = 10, scheduler_delay: float = 0) -> Observation:
    failures: list["ReadFailureEntry"] = []; logs: list[str] = []; now = [100.0]
    class Handler(logging.Handler):
        @override
        def emit(self, record: logging.LogRecord) -> None:logs.append(record.getMessage())
    handler = Handler(); root = logging.getLogger()
    handlers = patch.object(root, 'handlers', [handler]); _ = handlers.start()
    def sleep(seconds: float) -> None:
        if advance:now[0] += seconds + scheduler_delay
    try:
        try:
            value = current_read(read, provider, kind, failures, deadline,
                                 clock=lambda:now[0], sleep=sleep, jitter=lambda low, high:jitter)
            outcome: dict[str, object] = dict(returned=value)
        except Exception as error:
            outcome = dict(exception=type(error).__name__, message=str(error))
        return {'outcome': outcome, 'failures': failures, 'logs': logs}
    finally:handlers.stop()


def posthog_cases() -> dict[str, tuple[object, str]]:
    columns = sorted(COLUMNS['health'])
    valid: AggregateEnvelope = {'columns': columns, 'results': [[TICK if c == 'tick' else 1 for c in columns]]}
    cases: dict[str, tuple[object, str]] = {}
    def add(name: str, value: object, kind: str = 'health') -> None:cases[name] = (value, kind)
    envelopes: tuple[tuple[str, object], ...] = (('envelope-none', None), ('envelope-list', []), ('envelope-string', 'bad'))
    for name, response in envelopes:add(name, response)
    for flag in ('error', 'hasMore', 'has_more', 'is_cached'):add(flag, dict(valid, **{flag: True}))
    for code in ('159', '202'):add('backend-' + code, {'error': {'exception_code': code}})
    add('missing-results', {'columns': columns})
    add('missing-columns', {'results': []})
    add('results-object', dict(valid, results={}))
    add('columns-object', dict(valid, columns={}))
    add('wrong-columns', {'columns': ['tick'], 'results': [[TICK]]})
    add('duplicate-columns', {'columns': columns + [columns[0]], 'results': []})
    add('unhashable-column', {'columns': [list[object]()], 'results': []})
    add('row-width', dict(valid, results=[[TICK]]))
    add('row-none', dict(valid, results=[None]))
    add('empty-grid', dict(valid, results=[]))
    add('multiple-grid', dict(valid, results=valid['results'] * 2))
    for name, tick in (('wrong-tick', TICK-300), ('tick-string', 'bad'), ('tick-none', None),
                       ('tick-nan', float('nan')), ('tick-inf', float('inf'))):
        response = copy.deepcopy(valid); response['results'][0][columns.index('tick')] = tick; add(name, response)
    for name, value in (('value-string', '1'), ('value-none', None), ('value-nan', float('nan')),
                        ('value-inf', float('inf')), ('value-negative', -1), ('value-huge', 10**400),
                        ('bool-accepted', True)):
        response = copy.deepcopy(valid); response['results'][0][columns.index('buyers_3h')] = value; add(name, response)
    tops: tuple[tuple[str, object], ...] = (('diagnostic-json', '{'), ('diagnostic-none', None),
                      ('diagnostic-nonstring', {}), ('diagnostic-scalar-accepted', 'true'))
    for name, top in tops:
        add(name, {'columns': ['tick', 'dimension', 'top'], 'results': [[TICK, 'page', top]]}, 'diagnostics')
    add('negative-lag-accepted', {'columns': sorted(COLUMNS['ingestion']), 'results': [
        [TICK if c == 'tick' else -1 if c.endswith('_lag_seconds') else 1 for c in sorted(COLUMNS['ingestion'])]]}, 'ingestion')
    add('diagnostic-unhashable-dimension', {'columns': ['tick', 'dimension', 'top'],
                                         'results': [[TICK, list[object](), '[]']]}, 'diagnostics')
    return cases


def synthetic_order() -> "dict[str, JSON]":
    return dict(id='gid://shopify/Order/0', legacyResourceId='0', createdAt='2026-09-24T19:00:00Z',
                sourceName='channel:9601076', app={'id': '12875497473'}, test=False, tags=[],
                lineItems={'nodes': [{'product': {'legacyResourceId': sorted(PRODUCTS)[0]}}],
                           'pageInfo': {'hasNextPage': False, 'endCursor': None}})


def page(nodes: "Iterable[JSON]" = (), cursor: str | None = None) -> "dict[str, JSON]":
    return {'data': {'orders': {'nodes': list(nodes), 'pageInfo': {'hasNextPage': bool(cursor), 'endCursor': cursor}}}}


def shopify_cases() -> dict[str, tuple[list[object], ShopifyOptions]]:
    token = {'access_token': 'synthetic-token', 'expires_in': 86400}
    cases: dict[str, tuple[list[object], ShopifyOptions]] = {}
    def add(name: str, responses: Iterable[object], *, budget: float | None = None, request_budget: bool | None = None) -> None:
        options: ShopifyOptions = {}
        if budget is not None:options['budget'] = budget
        if request_budget is not None:options['request_budget'] = request_budget
        cases[name] = (list(responses), options)
    token_cases: tuple[tuple[str, object], ...] = (('none', None), ('list', []), ('missing', {}), ('empty', {'access_token': '', 'expires_in': 86400}),
                        ('whitespace', {'access_token': ' ', 'expires_in': 86400}), ('numeric', {'access_token': 1, 'expires_in': 86400}))
    for name, value in token_cases:
        add('token-' + name, [value])
    for name, expires in (('none', None), ('zero', 0), ('negative', -1), ('string', '86400'),
                         ('bool', True), ('inf', float('inf')), ('nan', float('nan')), ('huge', 10**400)):
        add('expiry-' + name, [dict(token, expires_in=expires)])
    add('authentication-budget', [], budget=0)
    add('request-budget', [token], request_budget=True)
    query_cases: tuple[tuple[str, object], ...] = (('none', None), ('list', []), ('missing', {}), ('errors', {'errors': [dict[str, object]()]}),
                        ('empty-data', {'data': {}}), ('data-list', {'data': [1]}),
                        ('extensions-none', dict(page(), extensions=None)),
                        ('search-warning', dict(page(), extensions={'search': [{'warnings': ['bad filter']}]})),
                        ('search-item-none', dict(page(), extensions={'search': [None]})),
                        ('errors-wrong-type', {'errors': True}))
    for name, value in query_cases:
        add('query-' + name, [token, value])
    throttled: dict[str, object] = {'errors': [{'extensions': {'code': 'THROTTLED'}}],
                 'extensions': {'cost': {'requestedQueryCost': 50,
                                        'throttleStatus': {'currentlyAvailable': 0, 'restoreRate': 50}}}}
    add('throttled-exhausted', [token] + [throttled]*4)
    add('throttled-budget', [token, throttled], budget=100.5)
    add('throttled-cost-type', [token, dict(throttled, extensions={'cost': {'requestedQueryCost': 'bad'}})])
    order_cases: tuple[tuple[str, object], ...] = (('orders-missing', {'x': 1}), ('orders-none', {'orders': None}),
                       ('nodes-missing', {'orders': {'pageInfo': {}}}),
                       ('nodes-none', {'orders': {'nodes': None, 'pageInfo': {}}}),
                       ('pageinfo-missing', {'orders': {'nodes': []}}),
                       ('nextpage-missing', {'orders': {'nodes': list[object](), 'pageInfo': {}}}))
    for name, data in order_cases:
        add(name, [token, {'data': data}])
    bad_cursor = page(); json_object(json_object(bad_cursor['data'])['orders'])['pageInfo'] = {'hasNextPage': True, 'endCursor': None}
    add('order-cursor-missing', [token, bad_cursor])
    add('order-cursor-repeat', [token, page(cursor='same'), page(cursor='same')])
    changes_cases: "tuple[tuple[str, dict[str, JSON]], ...]" = (('identifier', {'legacyResourceId': 'bad'}), ('created-string', {'createdAt': 'bad'}),
                          ('created-none', {'createdAt': None}), ('tags-none', {'tags': None}),
                          ('tag-number', {'tags': [1]}), ('app-identifier', {'app': {'id': 'bad'}}),
                          ('lineitems-none', {'lineItems': None}), ('nodes-number', {'lineItems': {'nodes': [1], 'pageInfo': {'hasNextPage': False}}}))
    for name, changes in changes_cases:
        order = synthetic_order(); order.update(changes); add(name, [token, page([order])])
    for field in ('legacyResourceId', 'createdAt', 'lineItems', 'test', 'tags'):
        order = synthetic_order(); del order[field]; add('missing-' + field, [token, page([order])])
    order = synthetic_order(); json_object(json_object(json_array(json_object(order['lineItems'])['nodes'])[0])['product'])['legacyResourceId'] = 'bad'
    add('product-identifier', [token, page([order])])
    order = synthetic_order(); del json_object(json_object(json_array(json_object(order['lineItems'])['nodes'])[0])['product'])['legacyResourceId']
    add('product-identifier-missing', [token, page([order])])
    order = synthetic_order(); json_object(order['lineItems'])['pageInfo'] = {'hasNextPage': True, 'endCursor': None}
    add('line-cursor-missing', [token, page([order])])
    order = synthetic_order(); json_object(order['lineItems'])['pageInfo'] = {'hasNextPage': True, 'endCursor': 'same'}
    more: dict[str, object] = {'data': {'order': {'lineItems': {'nodes': list[object](), 'pageInfo': {'hasNextPage': True, 'endCursor': 'same'}}}}}
    add('line-cursor-repeat', [token, page([order]), more])
    add('line-order-missing', [token, page([order]), {'data': {'x': 1}}])
    add('line-order-none', [token, page([order]), {'data': {'order': None}}])
    add('lineitems-missing', [token, page([order]), {'data': {'order': {}}}])
    add('line-nodes-none', [token, page([order]), {'data': {'order': {'lineItems': {'nodes': None, 'pageInfo': {}}}}}])
    return cases


def no_sleep(*args: object) -> None:
    _ = args


def capture_diagnostics() -> dict[str, Observation]:
    captures: dict[str, Observation] = {}
    tokens: dict[tuple[str, bytes], tuple[str, float]] = {}
    with no_network(), patch('monitor.shopify.time.monotonic', return_value=100), patch('monitor.shopify._TOKENS', tokens), ExitStack() as patches:
        for name, (response, kind) in posthog_cases().items():
            def posthog_http(*args: object) -> "JSON":
                _ = args
                return json_value(copy.deepcopy(response))
            client = PostHog('synthetic', posthog_http)
            captures['posthog:' + name] = observe(lambda:client.read(kind, TICK, None), 'posthog', kind)
        for name, (responses, options) in shopify_cases().items():
            tokens.clear(); values = copy.deepcopy(responses)
            def http(*args: object, **kwargs: object) -> object:
                _ = args, kwargs
                if not values:raise AssertionError('unexpected fake request')
                return values.pop(0)
            shop = Shopify('synthetic', 'synthetic', http, clock=lambda:TICK)
            _ = patches.enter_context(patch.object(shop, 'sleep', no_sleep))
            shop.deadline = options.get('budget', 1000)
            if options.get('request_budget'):
                authenticate = shop.authenticate
                def expire() -> None:authenticate(); shop.deadline = 0
                _ = patches.enter_context(patch.object(shop, 'authenticate', expire))
            def shopify_read() -> dict[str, object]:
                value = shop.read_once(TICK, False)
                # Don't export synthetic individual order rows even in success cases.
                return dict(at=value.at, success=value.success, pagination_complete=value.pagination_complete,
                            orders_count=len(value.orders), unclassified=value.unclassified)
            captures['shopify:' + name] = observe(shopify_read, 'shopify', 'orders', deadline=shop.deadline)
        tokens.clear()
        # Exact exception classes (including subclasses) and transport categories.
        class SubReadFailure(ReadFailure):pass
        class SubValueError(ValueError):pass
        errors: dict[str, Exception] = {'read': ReadFailure('source budget exhausted'), 'sub-read': SubReadFailure('source budget exhausted'),
                  'key': KeyError('missing'), 'type': TypeError('synthetic type'), 'value': ValueError('synthetic value'),
                  'overflow': OverflowError('synthetic overflow'), 'attribute': AttributeError('synthetic attribute'),
                  'sub-value': SubValueError('synthetic value'),
                  'json': json.JSONDecodeError('synthetic JSON', '', 0),
                  'unicode': UnicodeDecodeError('utf-8', b'\xff', 0, 1, 'invalid start byte')}
        kinds: "tuple[DeliveryKind, ...]" = ('timeout', 'connection', 'posthog_timeout', 'posthog_concurrency', 'malformed_response')
        for kind in kinds:
            errors[kind] = DeliveryFailure(kind=kind)
        for status in (400, 429, 500, 503):errors['http-' + str(status)] = DeliveryFailure(kind='http', http_status=status)
        for name, error in errors.items():
            def error_read() -> Never:raise error
            captures['current:' + name] = observe(error_read, 'posthog', 'health')
        # All skip decisions, recovery marking and scheduler delay branches.
        for name, provider, retry, deadline, jitter in (
            ('posthog-cap', 'posthog', 61, 1000, 10), ('shopify-cap', 'shopify', 31, 1000, 10),
            ('budget', 'posthog', 0, 130, 10), ('infinite-retry', 'posthog', float('inf'), 1000, 10),
            ('nan-jitter', 'posthog', 0, 1000, float('nan')), ('unbounded-deadline', 'posthog', 0, float('inf'), 10)):
            error = DeliveryFailure(kind='timeout', retry_after=retry)
            def retry_read() -> Never:raise error
            captures['current:' + name] = observe(retry_read, provider, 'health', deadline=deadline, jitter=jitter)
        sequence: list[DeliveryFailure | dict[str, bool]] = [DeliveryFailure(kind='timeout'), {'ok': True}]
        def recover() -> dict[str, bool]:
            value = sequence.pop(0)
            if isinstance(value, Exception):raise value
            return value
        captures['current:recovered'] = observe(recover, 'posthog', 'health', advance=True)
        def delayed() -> Never:raise DeliveryFailure(kind='timeout')
        captures['current:scheduler-budget'] = observe(delayed, 'posthog', 'health',
                                                       deadline=145, advance=True, scheduler_delay=30)
        # HTTP translates both malformed JSON and UTF-8 to malformed_response.
        for name, raw in (('http-json', b'{'), ('http-unicode', b'\xff')):
            def http_read() -> "JSON":
                with patch('monitor.http.urlopen', return_value=io.BytesIO(raw)):
                    return HTTP()('https://synthetic.invalid', {}, {})
            captures['current:' + name] = observe(http_read, 'posthog', 'health')
    return captures


class DiagnosticsParityTests(unittest.TestCase):
    actual: ClassVar[dict[str, Observation]]
    expected: ClassVar["JSON"]

    @classmethod
    @override
    def setUpClass(cls) -> None:
        cls.actual = capture_diagnostics()
        cls.expected = golden_json('diagnostics.json')

    def test_every_malformed_path_matches_exception_diagnostic_and_log(self) -> None:
        assert_golden(self, self.actual, self.expected, 'exception/diagnostic/log contract changed')

    def test_existing_permissive_inputs_remain_pinned(self) -> None:
        for name in ('bool-accepted', 'diagnostic-scalar-accepted', 'negative-lag-accepted'):
            with self.subTest(path=name):
                self.assertIn('returned', self.actual['posthog:' + name]['outcome'])
                self.assertEqual(self.actual['posthog:' + name]['failures'], [])

    def test_without_failure_collection_preserves_the_original_exception(self) -> None:
        error = ReadFailure('event query malformed')
        def read() -> Never:raise error
        with no_network(), self.assertRaises(ReadFailure) as caught:
            _ = current_read(read, 'posthog', 'health', None, 1000)
        self.assertIs(caught.exception, error)

    def test_unhandled_exceptions_propagate_without_diagnostics(self) -> None:
        failures: list["ReadFailureEntry"] = []
        def read() -> Never:raise AssertionError('synthetic unhandled')
        with no_network(), self.assertRaisesRegex(AssertionError, 'synthetic unhandled'):
            _ = current_read(read, 'posthog', 'health', failures, 1000)
        self.assertEqual(failures, [])
