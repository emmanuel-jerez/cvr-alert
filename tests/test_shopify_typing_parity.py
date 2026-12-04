"""Native malformed-input outcomes captured before the Phase 4 migration."""
from collections.abc import Mapping
import copy
import json
import unittest
from typing import override
from unittest.mock import patch

from monitor.offline import no_network
from monitor.narrowing import is_array
from monitor.shopify import Shopify, classify, throttled


TICK = 1790280300


class ExpiryInt(int):
    pass


class ExpiryFloat(float):
    pass


class ExpiryLookup(dict[str, object]):
    @override
    def get(self, key: str, default: object = None, /) -> object:
        if key == 'expires_in':
            raise ValueError('synthetic expiry lookup')
        return super().get(key, default)


def order() -> dict[str, object]:
    return {'id': 'gid://shopify/Order/0', 'legacyResourceId': '0',
            'createdAt': '2026-09-24T19:00:00Z', 'sourceName': 'channel:9601076',
            'app': {'id': '12875497473'}, 'test': False, 'tags': [],
            'lineItems': {'nodes': [{'product': {'legacyResourceId': '8845892059188'}}],
                          'pageInfo': {'hasNextPage': False, 'endCursor': None}}}


def cases() -> list[tuple[str, str, object]]:
    result: list[tuple[str, str, object]] = []
    field_cases: tuple[tuple[str, list[object]], ...] = (
        ('sourceName', [[], {}, None, 0]),
        ('app', [[], {}, 1, {'id': None}, {'id': True}]),
        ('tags', ['', {}, 'Subscription Recurring Order', [None], [1]]),
        ('test', [None, [], {}, 'false']),
        ('lineItems', [None, {}, {'nodes': None}, {'nodes': {}},
                       {'nodes': [{'product': []}]}, {'nodes': [{'product': {}}]},
                       {'nodes': [{'product': {'legacyResourceId': True}}]}]),
    )
    for key, values in field_cases:
        for i, value in enumerate(values):
            item = order(); item[key] = value
            result.append((f'classify-{key}-{i}', 'classify', item))
    for key in ('errors', 'extensions'):
        error_values: tuple[object, ...] = (True, 1, 'bad', [], {}, None)
        for i, value in enumerate(error_values):
            response: dict[str, object] = {
                'errors': [{'extensions': {'code': 'THROTTLED'}}],
                'extensions': {'cost': {'requestedQueryCost': 100,
                                       'throttleStatus': {'currentlyAvailable': 20, 'restoreRate': 10}}}}
            response[key] = value
            result.append((f'throttle-{key}-{i}', 'throttled', response))
    rate_values: tuple[object, ...] = (True, 'bad', [], {}, None, -10, float('inf'), float('nan'))
    for i, value in enumerate(rate_values):
        result.append((f'throttle-rate-{i}', 'throttled', {
            'errors': [{'extensions': {'code': 'THROTTLED'}}],
            'extensions': {'cost': {'requestedQueryCost': 100,
                                   'throttleStatus': {'currentlyAvailable': 20, 'restoreRate': value}}}}))
    search_values: tuple[object, ...] = (None, [], {}, [None], ['warning'], 'bad')
    for i, value in enumerate(search_values):
        result.append((f'request-search-{i}', 'request', {
            'data': {'orders': {}}, 'extensions': {'search': value}}))
    read_values: tuple[tuple[str, object], ...] = (('createdAt', 0), ('createdAt', 'bad'), ('sourceName', []),
                       ('sourceName', {}), ('tags', {}), ('tags', ''),
                       ('tags', 'Subscription Recurring Order'))
    for key, value in read_values:
        item = order(); item[key] = value
        result.append((f'read-{key}-{len(result)}', 'read_once', {
            'data': {'orders': {'nodes': [item],
                                'pageInfo': {'hasNextPage': False, 'endCursor': None}}}}))
    line_values: tuple[tuple[object, dict[str, object]], ...] = (
        (None, {}), (None, {'nodes': None}), ({}, {'nodes': []}),
        ([], {'nodes': None}), ([], {'nodes': []}),
        ([], {'nodes': [None], 'pageInfo': {'hasNextPage': False}}),
    )
    for i, (nodes, more) in enumerate(line_values):
        item = order()
        item['lineItems'] = {'nodes': nodes, 'pageInfo': {'hasNextPage': True, 'endCursor': 'next'}}
        result.append((f'line-failure-order-{i}', 'line_read', [
            {'data': {'orders': {'nodes': [item], 'pageInfo': {'hasNextPage': False}}}},
            {'data': {'order': {'lineItems': more}}}]))
    result.extend([
        ('token-int-subclass', 'authenticate', {'access_token': 'synthetic', 'expires_in': ExpiryInt(86400)}),
        ('token-float-subclass', 'authenticate', {'access_token': 'synthetic', 'expires_in': ExpiryFloat(86400)}),
        ('token-expiry-lookup-first', 'authenticate', ExpiryLookup(access_token='')),
    ])
    return result


def capture() -> dict[str, str]:
    results: dict[str, str] = {}
    tokens: dict[tuple[str, bytes], tuple[str, float]] = {}
    with no_network(), patch('monitor.shopify.time.monotonic', return_value=100), \
            patch('monitor.shopify._TOKENS', tokens):
        for name, seam, value in cases():
            calls: list[str] = []; waits: list[float] = []; exclusions: list[object] = []
            replies: list[object] = [{'access_token': 'synthetic', 'expires_in': 86400}]
            if seam == 'authenticate':
                replies = [copy.deepcopy(value)]
            elif seam == 'line_read' and is_array(value):
                # The case table supplies a response sequence at this transport seam.
                replies.extend(copy.deepcopy(value))
            else:
                replies.append(copy.deepcopy(value))
            def http(url: str, body: Mapping[str, object], headers: Mapping[str, object],
                     form: bool = False) -> object:
                calls.append(json.dumps({'url': url, 'body': body, 'headers': headers, 'form': form}))
                return replies.pop(0)
            def excluded(item: object) -> bool:
                exclusions.append(item)
                return False
            shop = Shopify(name, 'synthetic-secret', http, excluded=excluded, clock=lambda: TICK)
            shop.sleep = waits.append
            try:
                outcome: object
                if seam == 'authenticate':
                    shop.authenticate()
                    outcome = shop.token
                elif seam == 'classify':
                    outcome = classify(value)
                elif seam == 'throttled':
                    outcome = throttled(value)
                elif seam == 'request':
                    shop.token = 'synthetic'; _ = replies.pop(0)
                    outcome = shop.request('synthetic query', {})
                else:
                    read = shop.read_once(TICK, False)
                    outcome = {'at': read.at, 'success': read.success,
                               'pagination_complete': read.pagination_complete,
                               'count': len(read.orders), 'unclassified': read.unclassified}
                record: dict[str, object] = {'returned': outcome}
            except Exception as error:
                record = {'exception': type(error).__name__, 'message': str(error)}
            record.update(calls=calls, waits=waits, exclusions=len(exclusions))
            results[name] = json.dumps(record, sort_keys=True)
    return results


EXPECTED: dict[str, str] = {
    'classify-sourceName-0': '{"calls": [], "exception": "TypeError", "exclusions": 0, "message": "unhashable type: \'list\'", "waits": []}',
    'classify-sourceName-1': '{"calls": [], "exception": "TypeError", "exclusions": 0, "message": "unhashable type: \'dict\'", "waits": []}',
    'classify-sourceName-2': '{"calls": [], "exclusions": 0, "returned": "unclassified", "waits": []}',
    'classify-sourceName-3': '{"calls": [], "exclusions": 0, "returned": "unclassified", "waits": []}',
    'classify-app-0': '{"calls": [], "exclusions": 0, "returned": "unclassified", "waits": []}',
    'classify-app-1': '{"calls": [], "exclusions": 0, "returned": "unclassified", "waits": []}',
    'classify-app-2': '{"calls": [], "exception": "TypeError", "exclusions": 0, "message": "\'int\' object is not subscriptable", "waits": []}',
    'classify-app-3': '{"calls": [], "exception": "ReadFailure", "exclusions": 0, "message": "malformed identifier", "waits": []}',
    'classify-app-4': '{"calls": [], "exception": "ReadFailure", "exclusions": 0, "message": "malformed identifier", "waits": []}',
    'classify-tags-0': '{"calls": [], "exclusions": 0, "returned": "website", "waits": []}',
    'classify-tags-1': '{"calls": [], "exclusions": 0, "returned": "website", "waits": []}',
    'classify-tags-2': '{"calls": [], "exclusions": 0, "returned": "website", "waits": []}',
    'classify-tags-3': '{"calls": [], "exception": "TypeError", "exclusions": 0, "message": "argument of type \'NoneType\' is not iterable", "waits": []}',
    'classify-tags-4': '{"calls": [], "exception": "TypeError", "exclusions": 0, "message": "argument of type \'int\' is not iterable", "waits": []}',
    'classify-test-0': '{"calls": [], "exclusions": 0, "returned": "website", "waits": []}',
    'classify-test-1': '{"calls": [], "exclusions": 0, "returned": "website", "waits": []}',
    'classify-test-2': '{"calls": [], "exclusions": 0, "returned": "website", "waits": []}',
    'classify-test-3': '{"calls": [], "exclusions": 0, "returned": null, "waits": []}',
    'classify-lineItems-0': '{"calls": [], "exception": "TypeError", "exclusions": 0, "message": "\'NoneType\' object is not subscriptable", "waits": []}',
    'classify-lineItems-1': '{"calls": [], "exception": "KeyError", "exclusions": 0, "message": "\'nodes\'", "waits": []}',
    'classify-lineItems-2': '{"calls": [], "exception": "TypeError", "exclusions": 0, "message": "\'NoneType\' object is not iterable", "waits": []}',
    'classify-lineItems-3': '{"calls": [], "exclusions": 0, "returned": null, "waits": []}',
    'classify-lineItems-4': '{"calls": [], "exclusions": 0, "returned": null, "waits": []}',
    'classify-lineItems-5': '{"calls": [], "exclusions": 0, "returned": null, "waits": []}',
    'classify-lineItems-6': '{"calls": [], "exception": "ReadFailure", "exclusions": 0, "message": "malformed identifier", "waits": []}',
    'throttle-errors-0': '{"calls": [], "exception": "TypeError", "exclusions": 0, "message": "\'bool\' object is not iterable", "waits": []}',
    'throttle-errors-1': '{"calls": [], "exception": "TypeError", "exclusions": 0, "message": "\'int\' object is not iterable", "waits": []}',
    'throttle-errors-2': '{"calls": [], "exclusions": 0, "returned": null, "waits": []}',
    'throttle-errors-3': '{"calls": [], "exclusions": 0, "returned": null, "waits": []}',
    'throttle-errors-4': '{"calls": [], "exclusions": 0, "returned": null, "waits": []}',
    'throttle-errors-5': '{"calls": [], "exclusions": 0, "returned": null, "waits": []}',
    'throttle-extensions-0': '{"calls": [], "exception": "AttributeError", "exclusions": 0, "message": "\'bool\' object has no attribute \'get\'", "waits": []}',
    'throttle-extensions-1': '{"calls": [], "exception": "AttributeError", "exclusions": 0, "message": "\'int\' object has no attribute \'get\'", "waits": []}',
    'throttle-extensions-2': '{"calls": [], "exception": "AttributeError", "exclusions": 0, "message": "\'str\' object has no attribute \'get\'", "waits": []}',
    'throttle-extensions-3': '{"calls": [], "exclusions": 0, "returned": 1.0, "waits": []}',
    'throttle-extensions-4': '{"calls": [], "exclusions": 0, "returned": 1.0, "waits": []}',
    'throttle-extensions-5': '{"calls": [], "exclusions": 0, "returned": 1.0, "waits": []}',
    'throttle-rate-0': '{"calls": [], "exclusions": 0, "returned": 80.0, "waits": []}',
    'throttle-rate-1': '{"calls": [], "exception": "TypeError", "exclusions": 0, "message": "unsupported operand type(s) for /: \'int\' and \'str\'", "waits": []}',
    'throttle-rate-2': '{"calls": [], "exclusions": 0, "returned": 1.6, "waits": []}',
    'throttle-rate-3': '{"calls": [], "exclusions": 0, "returned": 1.6, "waits": []}',
    'throttle-rate-4': '{"calls": [], "exclusions": 0, "returned": 1.6, "waits": []}',
    'throttle-rate-5': '{"calls": [], "exclusions": 0, "returned": 1.0, "waits": []}',
    'throttle-rate-6': '{"calls": [], "exclusions": 0, "returned": 1.0, "waits": []}',
    'throttle-rate-7': '{"calls": [], "exclusions": 0, "returned": 1.0, "waits": []}',
    'request-search-0': '{"calls": ["{\\"url\\": \\"https://beautyco.myshopify.com/admin/api/2026-07/graphql.json\\", \\"body\\": {\\"query\\": \\"synthetic query\\", \\"variables\\": {}}, \\"headers\\": {\\"X-Shopify-Access-Token\\": \\"synthetic\\"}, \\"form\\": false}"], "exclusions": 0, "returned": {"orders": {}}, "waits": []}',
    'request-search-1': '{"calls": ["{\\"url\\": \\"https://beautyco.myshopify.com/admin/api/2026-07/graphql.json\\", \\"body\\": {\\"query\\": \\"synthetic query\\", \\"variables\\": {}}, \\"headers\\": {\\"X-Shopify-Access-Token\\": \\"synthetic\\"}, \\"form\\": false}"], "exclusions": 0, "returned": {"orders": {}}, "waits": []}',
    'request-search-2': '{"calls": ["{\\"url\\": \\"https://beautyco.myshopify.com/admin/api/2026-07/graphql.json\\", \\"body\\": {\\"query\\": \\"synthetic query\\", \\"variables\\": {}}, \\"headers\\": {\\"X-Shopify-Access-Token\\": \\"synthetic\\"}, \\"form\\": false}"], "exclusions": 0, "returned": {"orders": {}}, "waits": []}',
    'request-search-3': '{"calls": ["{\\"url\\": \\"https://beautyco.myshopify.com/admin/api/2026-07/graphql.json\\", \\"body\\": {\\"query\\": \\"synthetic query\\", \\"variables\\": {}}, \\"headers\\": {\\"X-Shopify-Access-Token\\": \\"synthetic\\"}, \\"form\\": false}"], "exception": "AttributeError", "exclusions": 0, "message": "\'NoneType\' object has no attribute \'get\'", "waits": []}',
    'request-search-4': '{"calls": ["{\\"url\\": \\"https://beautyco.myshopify.com/admin/api/2026-07/graphql.json\\", \\"body\\": {\\"query\\": \\"synthetic query\\", \\"variables\\": {}}, \\"headers\\": {\\"X-Shopify-Access-Token\\": \\"synthetic\\"}, \\"form\\": false}"], "exception": "AttributeError", "exclusions": 0, "message": "\'str\' object has no attribute \'get\'", "waits": []}',
    'request-search-5': '{"calls": ["{\\"url\\": \\"https://beautyco.myshopify.com/admin/api/2026-07/graphql.json\\", \\"body\\": {\\"query\\": \\"synthetic query\\", \\"variables\\": {}}, \\"headers\\": {\\"X-Shopify-Access-Token\\": \\"synthetic\\"}, \\"form\\": false}"], "exception": "AttributeError", "exclusions": 0, "message": "\'str\' object has no attribute \'get\'", "waits": []}',
    'read-createdAt-51': '{"calls": ["{\\"url\\": \\"https://beautyco.myshopify.com/admin/oauth/access_token\\", \\"body\\": {\\"client_id\\": \\"read-createdAt-51\\", \\"client_secret\\": \\"synthetic-secret\\", \\"grant_type\\": \\"client_credentials\\"}, \\"headers\\": {}, \\"form\\": true}", "{\\"url\\": \\"https://beautyco.myshopify.com/admin/api/2026-07/graphql.json\\", \\"body\\": {\\"query\\": \\"query Orders($query: String!, $after: String) {\\\\norders(first: 25, after: $after, query: $query, sortKey: CREATED_AT) {\\\\nnodes { id legacyResourceId createdAt sourceName app { id } test tags\\\\nlineItems(first: 10) { nodes { product { legacyResourceId } } pageInfo { hasNextPage endCursor } } } pageInfo { hasNextPage endCursor } } }\\", \\"variables\\": {\\"query\\": \\"created_at:>=\'2026-09-24T17:05:00Z\' created_at:<\'2026-09-24T20:05:00Z\'\\", \\"after\\": null}}, \\"headers\\": {\\"X-Shopify-Access-Token\\": \\"synthetic\\"}, \\"form\\": false}"], "exception": "AttributeError", "exclusions": 0, "message": "\'int\' object has no attribute \'replace\'", "waits": []}',
    'read-createdAt-52': '{"calls": ["{\\"url\\": \\"https://beautyco.myshopify.com/admin/oauth/access_token\\", \\"body\\": {\\"client_id\\": \\"read-createdAt-52\\", \\"client_secret\\": \\"synthetic-secret\\", \\"grant_type\\": \\"client_credentials\\"}, \\"headers\\": {}, \\"form\\": true}", "{\\"url\\": \\"https://beautyco.myshopify.com/admin/api/2026-07/graphql.json\\", \\"body\\": {\\"query\\": \\"query Orders($query: String!, $after: String) {\\\\norders(first: 25, after: $after, query: $query, sortKey: CREATED_AT) {\\\\nnodes { id legacyResourceId createdAt sourceName app { id } test tags\\\\nlineItems(first: 10) { nodes { product { legacyResourceId } } pageInfo { hasNextPage endCursor } } } pageInfo { hasNextPage endCursor } } }\\", \\"variables\\": {\\"query\\": \\"created_at:>=\'2026-09-24T17:05:00Z\' created_at:<\'2026-09-24T20:05:00Z\'\\", \\"after\\": null}}, \\"headers\\": {\\"X-Shopify-Access-Token\\": \\"synthetic\\"}, \\"form\\": false}"], "exception": "ValueError", "exclusions": 0, "message": "Invalid isoformat string: \'bad\'", "waits": []}',
    'read-sourceName-53': '{"calls": ["{\\"url\\": \\"https://beautyco.myshopify.com/admin/oauth/access_token\\", \\"body\\": {\\"client_id\\": \\"read-sourceName-53\\", \\"client_secret\\": \\"synthetic-secret\\", \\"grant_type\\": \\"client_credentials\\"}, \\"headers\\": {}, \\"form\\": true}", "{\\"url\\": \\"https://beautyco.myshopify.com/admin/api/2026-07/graphql.json\\", \\"body\\": {\\"query\\": \\"query Orders($query: String!, $after: String) {\\\\norders(first: 25, after: $after, query: $query, sortKey: CREATED_AT) {\\\\nnodes { id legacyResourceId createdAt sourceName app { id } test tags\\\\nlineItems(first: 10) { nodes { product { legacyResourceId } } pageInfo { hasNextPage endCursor } } } pageInfo { hasNextPage endCursor } } }\\", \\"variables\\": {\\"query\\": \\"created_at:>=\'2026-09-24T17:05:00Z\' created_at:<\'2026-09-24T20:05:00Z\'\\", \\"after\\": null}}, \\"headers\\": {\\"X-Shopify-Access-Token\\": \\"synthetic\\"}, \\"form\\": false}"], "exception": "TypeError", "exclusions": 1, "message": "unhashable type: \'list\'", "waits": []}',
    'read-sourceName-54': '{"calls": ["{\\"url\\": \\"https://beautyco.myshopify.com/admin/oauth/access_token\\", \\"body\\": {\\"client_id\\": \\"read-sourceName-54\\", \\"client_secret\\": \\"synthetic-secret\\", \\"grant_type\\": \\"client_credentials\\"}, \\"headers\\": {}, \\"form\\": true}", "{\\"url\\": \\"https://beautyco.myshopify.com/admin/api/2026-07/graphql.json\\", \\"body\\": {\\"query\\": \\"query Orders($query: String!, $after: String) {\\\\norders(first: 25, after: $after, query: $query, sortKey: CREATED_AT) {\\\\nnodes { id legacyResourceId createdAt sourceName app { id } test tags\\\\nlineItems(first: 10) { nodes { product { legacyResourceId } } pageInfo { hasNextPage endCursor } } } pageInfo { hasNextPage endCursor } } }\\", \\"variables\\": {\\"query\\": \\"created_at:>=\'2026-09-24T17:05:00Z\' created_at:<\'2026-09-24T20:05:00Z\'\\", \\"after\\": null}}, \\"headers\\": {\\"X-Shopify-Access-Token\\": \\"synthetic\\"}, \\"form\\": false}"], "exception": "TypeError", "exclusions": 1, "message": "unhashable type: \'dict\'", "waits": []}',
    'read-tags-55': '{"calls": ["{\\"url\\": \\"https://beautyco.myshopify.com/admin/oauth/access_token\\", \\"body\\": {\\"client_id\\": \\"read-tags-55\\", \\"client_secret\\": \\"synthetic-secret\\", \\"grant_type\\": \\"client_credentials\\"}, \\"headers\\": {}, \\"form\\": true}", "{\\"url\\": \\"https://beautyco.myshopify.com/admin/api/2026-07/graphql.json\\", \\"body\\": {\\"query\\": \\"query Orders($query: String!, $after: String) {\\\\norders(first: 25, after: $after, query: $query, sortKey: CREATED_AT) {\\\\nnodes { id legacyResourceId createdAt sourceName app { id } test tags\\\\nlineItems(first: 10) { nodes { product { legacyResourceId } } pageInfo { hasNextPage endCursor } } } pageInfo { hasNextPage endCursor } } }\\", \\"variables\\": {\\"query\\": \\"created_at:>=\'2026-09-24T17:05:00Z\' created_at:<\'2026-09-24T20:05:00Z\'\\", \\"after\\": null}}, \\"headers\\": {\\"X-Shopify-Access-Token\\": \\"synthetic\\"}, \\"form\\": false}"], "exclusions": 1, "returned": {"at": 1790280300, "count": 1, "pagination_complete": true, "success": true, "unclassified": 0}, "waits": []}',
    'read-tags-56': '{"calls": ["{\\"url\\": \\"https://beautyco.myshopify.com/admin/oauth/access_token\\", \\"body\\": {\\"client_id\\": \\"read-tags-56\\", \\"client_secret\\": \\"synthetic-secret\\", \\"grant_type\\": \\"client_credentials\\"}, \\"headers\\": {}, \\"form\\": true}", "{\\"url\\": \\"https://beautyco.myshopify.com/admin/api/2026-07/graphql.json\\", \\"body\\": {\\"query\\": \\"query Orders($query: String!, $after: String) {\\\\norders(first: 25, after: $after, query: $query, sortKey: CREATED_AT) {\\\\nnodes { id legacyResourceId createdAt sourceName app { id } test tags\\\\nlineItems(first: 10) { nodes { product { legacyResourceId } } pageInfo { hasNextPage endCursor } } } pageInfo { hasNextPage endCursor } } }\\", \\"variables\\": {\\"query\\": \\"created_at:>=\'2026-09-24T17:05:00Z\' created_at:<\'2026-09-24T20:05:00Z\'\\", \\"after\\": null}}, \\"headers\\": {\\"X-Shopify-Access-Token\\": \\"synthetic\\"}, \\"form\\": false}"], "exclusions": 1, "returned": {"at": 1790280300, "count": 1, "pagination_complete": true, "success": true, "unclassified": 0}, "waits": []}',
    'read-tags-57': '{"calls": ["{\\"url\\": \\"https://beautyco.myshopify.com/admin/oauth/access_token\\", \\"body\\": {\\"client_id\\": \\"read-tags-57\\", \\"client_secret\\": \\"synthetic-secret\\", \\"grant_type\\": \\"client_credentials\\"}, \\"headers\\": {}, \\"form\\": true}", "{\\"url\\": \\"https://beautyco.myshopify.com/admin/api/2026-07/graphql.json\\", \\"body\\": {\\"query\\": \\"query Orders($query: String!, $after: String) {\\\\norders(first: 25, after: $after, query: $query, sortKey: CREATED_AT) {\\\\nnodes { id legacyResourceId createdAt sourceName app { id } test tags\\\\nlineItems(first: 10) { nodes { product { legacyResourceId } } pageInfo { hasNextPage endCursor } } } pageInfo { hasNextPage endCursor } } }\\", \\"variables\\": {\\"query\\": \\"created_at:>=\'2026-09-24T17:05:00Z\' created_at:<\'2026-09-24T20:05:00Z\'\\", \\"after\\": null}}, \\"headers\\": {\\"X-Shopify-Access-Token\\": \\"synthetic\\"}, \\"form\\": false}"], "exclusions": 1, "returned": {"at": 1790280300, "count": 1, "pagination_complete": true, "success": true, "unclassified": 0}, "waits": []}',
    'line-failure-order-0': '{"calls": ["{\\"url\\": \\"https://beautyco.myshopify.com/admin/oauth/access_token\\", \\"body\\": {\\"client_id\\": \\"line-failure-order-0\\", \\"client_secret\\": \\"synthetic-secret\\", \\"grant_type\\": \\"client_credentials\\"}, \\"headers\\": {}, \\"form\\": true}", "{\\"url\\": \\"https://beautyco.myshopify.com/admin/api/2026-07/graphql.json\\", \\"body\\": {\\"query\\": \\"query Orders($query: String!, $after: String) {\\\\norders(first: 25, after: $after, query: $query, sortKey: CREATED_AT) {\\\\nnodes { id legacyResourceId createdAt sourceName app { id } test tags\\\\nlineItems(first: 10) { nodes { product { legacyResourceId } } pageInfo { hasNextPage endCursor } } } pageInfo { hasNextPage endCursor } } }\\", \\"variables\\": {\\"query\\": \\"created_at:>=\'2026-09-24T17:05:00Z\' created_at:<\'2026-09-24T20:05:00Z\'\\", \\"after\\": null}}, \\"headers\\": {\\"X-Shopify-Access-Token\\": \\"synthetic\\"}, \\"form\\": false}", "{\\"url\\": \\"https://beautyco.myshopify.com/admin/api/2026-07/graphql.json\\", \\"body\\": {\\"query\\": \\"query Lines($id: ID!, $after: String!) { order(id: $id) {\\\\nlineItems(first: 100, after: $after) { nodes { product { legacyResourceId } }\\\\npageInfo { hasNextPage endCursor } } } }\\", \\"variables\\": {\\"id\\": \\"gid://shopify/Order/0\\", \\"after\\": \\"next\\"}}, \\"headers\\": {\\"X-Shopify-Access-Token\\": \\"synthetic\\"}, \\"form\\": false}"], "exception": "AttributeError", "exclusions": 0, "message": "\'NoneType\' object has no attribute \'extend\'", "waits": []}',
    'line-failure-order-1': '{"calls": ["{\\"url\\": \\"https://beautyco.myshopify.com/admin/oauth/access_token\\", \\"body\\": {\\"client_id\\": \\"line-failure-order-1\\", \\"client_secret\\": \\"synthetic-secret\\", \\"grant_type\\": \\"client_credentials\\"}, \\"headers\\": {}, \\"form\\": true}", "{\\"url\\": \\"https://beautyco.myshopify.com/admin/api/2026-07/graphql.json\\", \\"body\\": {\\"query\\": \\"query Orders($query: String!, $after: String) {\\\\norders(first: 25, after: $after, query: $query, sortKey: CREATED_AT) {\\\\nnodes { id legacyResourceId createdAt sourceName app { id } test tags\\\\nlineItems(first: 10) { nodes { product { legacyResourceId } } pageInfo { hasNextPage endCursor } } } pageInfo { hasNextPage endCursor } } }\\", \\"variables\\": {\\"query\\": \\"created_at:>=\'2026-09-24T17:05:00Z\' created_at:<\'2026-09-24T20:05:00Z\'\\", \\"after\\": null}}, \\"headers\\": {\\"X-Shopify-Access-Token\\": \\"synthetic\\"}, \\"form\\": false}", "{\\"url\\": \\"https://beautyco.myshopify.com/admin/api/2026-07/graphql.json\\", \\"body\\": {\\"query\\": \\"query Lines($id: ID!, $after: String!) { order(id: $id) {\\\\nlineItems(first: 100, after: $after) { nodes { product { legacyResourceId } }\\\\npageInfo { hasNextPage endCursor } } } }\\", \\"variables\\": {\\"id\\": \\"gid://shopify/Order/0\\", \\"after\\": \\"next\\"}}, \\"headers\\": {\\"X-Shopify-Access-Token\\": \\"synthetic\\"}, \\"form\\": false}"], "exception": "AttributeError", "exclusions": 0, "message": "\'NoneType\' object has no attribute \'extend\'", "waits": []}',
    'line-failure-order-2': '{"calls": ["{\\"url\\": \\"https://beautyco.myshopify.com/admin/oauth/access_token\\", \\"body\\": {\\"client_id\\": \\"line-failure-order-2\\", \\"client_secret\\": \\"synthetic-secret\\", \\"grant_type\\": \\"client_credentials\\"}, \\"headers\\": {}, \\"form\\": true}", "{\\"url\\": \\"https://beautyco.myshopify.com/admin/api/2026-07/graphql.json\\", \\"body\\": {\\"query\\": \\"query Orders($query: String!, $after: String) {\\\\norders(first: 25, after: $after, query: $query, sortKey: CREATED_AT) {\\\\nnodes { id legacyResourceId createdAt sourceName app { id } test tags\\\\nlineItems(first: 10) { nodes { product { legacyResourceId } } pageInfo { hasNextPage endCursor } } } pageInfo { hasNextPage endCursor } } }\\", \\"variables\\": {\\"query\\": \\"created_at:>=\'2026-09-24T17:05:00Z\' created_at:<\'2026-09-24T20:05:00Z\'\\", \\"after\\": null}}, \\"headers\\": {\\"X-Shopify-Access-Token\\": \\"synthetic\\"}, \\"form\\": false}", "{\\"url\\": \\"https://beautyco.myshopify.com/admin/api/2026-07/graphql.json\\", \\"body\\": {\\"query\\": \\"query Lines($id: ID!, $after: String!) { order(id: $id) {\\\\nlineItems(first: 100, after: $after) { nodes { product { legacyResourceId } }\\\\npageInfo { hasNextPage endCursor } } } }\\", \\"variables\\": {\\"id\\": \\"gid://shopify/Order/0\\", \\"after\\": \\"next\\"}}, \\"headers\\": {\\"X-Shopify-Access-Token\\": \\"synthetic\\"}, \\"form\\": false}"], "exception": "AttributeError", "exclusions": 0, "message": "\'dict\' object has no attribute \'extend\'", "waits": []}',
    'line-failure-order-3': '{"calls": ["{\\"url\\": \\"https://beautyco.myshopify.com/admin/oauth/access_token\\", \\"body\\": {\\"client_id\\": \\"line-failure-order-3\\", \\"client_secret\\": \\"synthetic-secret\\", \\"grant_type\\": \\"client_credentials\\"}, \\"headers\\": {}, \\"form\\": true}", "{\\"url\\": \\"https://beautyco.myshopify.com/admin/api/2026-07/graphql.json\\", \\"body\\": {\\"query\\": \\"query Orders($query: String!, $after: String) {\\\\norders(first: 25, after: $after, query: $query, sortKey: CREATED_AT) {\\\\nnodes { id legacyResourceId createdAt sourceName app { id } test tags\\\\nlineItems(first: 10) { nodes { product { legacyResourceId } } pageInfo { hasNextPage endCursor } } } pageInfo { hasNextPage endCursor } } }\\", \\"variables\\": {\\"query\\": \\"created_at:>=\'2026-09-24T17:05:00Z\' created_at:<\'2026-09-24T20:05:00Z\'\\", \\"after\\": null}}, \\"headers\\": {\\"X-Shopify-Access-Token\\": \\"synthetic\\"}, \\"form\\": false}", "{\\"url\\": \\"https://beautyco.myshopify.com/admin/api/2026-07/graphql.json\\", \\"body\\": {\\"query\\": \\"query Lines($id: ID!, $after: String!) { order(id: $id) {\\\\nlineItems(first: 100, after: $after) { nodes { product { legacyResourceId } }\\\\npageInfo { hasNextPage endCursor } } } }\\", \\"variables\\": {\\"id\\": \\"gid://shopify/Order/0\\", \\"after\\": \\"next\\"}}, \\"headers\\": {\\"X-Shopify-Access-Token\\": \\"synthetic\\"}, \\"form\\": false}"], "exception": "TypeError", "exclusions": 0, "message": "\'NoneType\' object is not iterable", "waits": []}',
    'line-failure-order-4': '{"calls": ["{\\"url\\": \\"https://beautyco.myshopify.com/admin/oauth/access_token\\", \\"body\\": {\\"client_id\\": \\"line-failure-order-4\\", \\"client_secret\\": \\"synthetic-secret\\", \\"grant_type\\": \\"client_credentials\\"}, \\"headers\\": {}, \\"form\\": true}", "{\\"url\\": \\"https://beautyco.myshopify.com/admin/api/2026-07/graphql.json\\", \\"body\\": {\\"query\\": \\"query Orders($query: String!, $after: String) {\\\\norders(first: 25, after: $after, query: $query, sortKey: CREATED_AT) {\\\\nnodes { id legacyResourceId createdAt sourceName app { id } test tags\\\\nlineItems(first: 10) { nodes { product { legacyResourceId } } pageInfo { hasNextPage endCursor } } } pageInfo { hasNextPage endCursor } } }\\", \\"variables\\": {\\"query\\": \\"created_at:>=\'2026-09-24T17:05:00Z\' created_at:<\'2026-09-24T20:05:00Z\'\\", \\"after\\": null}}, \\"headers\\": {\\"X-Shopify-Access-Token\\": \\"synthetic\\"}, \\"form\\": false}", "{\\"url\\": \\"https://beautyco.myshopify.com/admin/api/2026-07/graphql.json\\", \\"body\\": {\\"query\\": \\"query Lines($id: ID!, $after: String!) { order(id: $id) {\\\\nlineItems(first: 100, after: $after) { nodes { product { legacyResourceId } }\\\\npageInfo { hasNextPage endCursor } } } }\\", \\"variables\\": {\\"id\\": \\"gid://shopify/Order/0\\", \\"after\\": \\"next\\"}}, \\"headers\\": {\\"X-Shopify-Access-Token\\": \\"synthetic\\"}, \\"form\\": false}"], "exception": "KeyError", "exclusions": 0, "message": "\'pageInfo\'", "waits": []}',
    'line-failure-order-5': '{"calls": ["{\\"url\\": \\"https://beautyco.myshopify.com/admin/oauth/access_token\\", \\"body\\": {\\"client_id\\": \\"line-failure-order-5\\", \\"client_secret\\": \\"synthetic-secret\\", \\"grant_type\\": \\"client_credentials\\"}, \\"headers\\": {}, \\"form\\": true}", "{\\"url\\": \\"https://beautyco.myshopify.com/admin/api/2026-07/graphql.json\\", \\"body\\": {\\"query\\": \\"query Orders($query: String!, $after: String) {\\\\norders(first: 25, after: $after, query: $query, sortKey: CREATED_AT) {\\\\nnodes { id legacyResourceId createdAt sourceName app { id } test tags\\\\nlineItems(first: 10) { nodes { product { legacyResourceId } } pageInfo { hasNextPage endCursor } } } pageInfo { hasNextPage endCursor } } }\\", \\"variables\\": {\\"query\\": \\"created_at:>=\'2026-09-24T17:05:00Z\' created_at:<\'2026-09-24T20:05:00Z\'\\", \\"after\\": null}}, \\"headers\\": {\\"X-Shopify-Access-Token\\": \\"synthetic\\"}, \\"form\\": false}", "{\\"url\\": \\"https://beautyco.myshopify.com/admin/api/2026-07/graphql.json\\", \\"body\\": {\\"query\\": \\"query Lines($id: ID!, $after: String!) { order(id: $id) {\\\\nlineItems(first: 100, after: $after) { nodes { product { legacyResourceId } }\\\\npageInfo { hasNextPage endCursor } } } }\\", \\"variables\\": {\\"id\\": \\"gid://shopify/Order/0\\", \\"after\\": \\"next\\"}}, \\"headers\\": {\\"X-Shopify-Access-Token\\": \\"synthetic\\"}, \\"form\\": false}"], "exception": "AttributeError", "exclusions": 1, "message": "\'NoneType\' object has no attribute \'get\'", "waits": []}',
    'token-int-subclass': '{"calls": ["{\\"url\\": \\"https://beautyco.myshopify.com/admin/oauth/access_token\\", \\"body\\": {\\"client_id\\": \\"token-int-subclass\\", \\"client_secret\\": \\"synthetic-secret\\", \\"grant_type\\": \\"client_credentials\\"}, \\"headers\\": {}, \\"form\\": true}"], "exception": "ReadFailure", "exclusions": 0, "message": "invalid access token expiry", "waits": []}',
    'token-float-subclass': '{"calls": ["{\\"url\\": \\"https://beautyco.myshopify.com/admin/oauth/access_token\\", \\"body\\": {\\"client_id\\": \\"token-float-subclass\\", \\"client_secret\\": \\"synthetic-secret\\", \\"grant_type\\": \\"client_credentials\\"}, \\"headers\\": {}, \\"form\\": true}"], "exception": "ReadFailure", "exclusions": 0, "message": "invalid access token expiry", "waits": []}',
    'token-expiry-lookup-first': '{"calls": ["{\\"url\\": \\"https://beautyco.myshopify.com/admin/oauth/access_token\\", \\"body\\": {\\"client_id\\": \\"token-expiry-lookup-first\\", \\"client_secret\\": \\"synthetic-secret\\", \\"grant_type\\": \\"client_credentials\\"}, \\"headers\\": {}, \\"form\\": true}"], "exception": "ValueError", "exclusions": 0, "message": "synthetic expiry lookup", "waits": []}',
}


class ShopifyTypingParityTests(unittest.TestCase):
    def test_native_outcomes_and_failure_timing(self) -> None:
        self.assertEqual(capture(), EXPECTED)
