"""Offline snapshots captured before the Phase 5.8 backend migration."""
from collections.abc import Mapping, Sequence
from datetime import datetime, tzinfo
from hashlib import sha256
from math import inf
import json
from pathlib import Path
from typing import TYPE_CHECKING, override
import unittest
from unittest.mock import patch

from investigator import live
from investigator.tools import LiveToolbox, ToolArguments
from monitor.decode import loads
from monitor.offline import no_network
from monitor.shopify import PLACEMENTS, PRODUCTS
from monitor.store import SQLiteStore

if TYPE_CHECKING:
    from investigator.packet import Window
    from monitor.narrowing import JSON

WINDOW: "Window" = {'start': '2026-09-22T10:00:00-07:00', 'end': '2026-09-22T13:00:00-07:00'}
ENV = dict.fromkeys(LiveToolbox.REQUIRED_ENV, 'synthetic')
FIXTURE = Path(__file__).parent / 'fixtures/investigator-live-parity.json'


class FixedDatetime(datetime):
    @classmethod
    @override
    def now(cls, tz: tzinfo | None = None) -> datetime:
        return datetime.fromtimestamp(1790107200, tz)


def connection(nodes: "Sequence[JSON]", cursor: "JSON" = None) -> "dict[str, JSON]":
    return {'nodes': list(nodes), 'pageInfo': {'hasNextPage': bool(cursor), 'endCursor': cursor}}


def order(**updates: "JSON") -> "dict[str, JSON]":
    source, app = sorted(PLACEMENTS)[0]
    value: "dict[str, JSON]" = {
        'id': 'gid://shopify/Order/100000000001', 'legacyResourceId': '100000000001',
        'createdAt': '2026-09-22T18:00:00Z', 'sourceName': source,
        'app': {'id': app, 'name': 'Funnel'}, 'test': False, 'tags': [],
        'paymentGatewayNames': ['visa', 'visa'],
        'customerJourneySummary': {'ready': True, 'customerOrderIndex': 1},
        'lineItems': connection([{'product': {'legacyResourceId': sorted(PRODUCTS)[0]}}]),
    }
    value.update(updates)
    return value


def capture(name: str, args: ToolArguments, responses: "Sequence[JSON]", *,
            pages: "Sequence[JSON] | None" = None, packet: Mapping[str, object] | None = None,
            history: "list[tuple[str, str]] | None" = None,
            env: Mapping[str, str] = ENV, deadline: float = inf) -> dict[str, object]:
    requests: list[str] = []
    replies = iter(responses)
    def http(url: str, body: Mapping[str, object] | None = None,
             headers: Mapping[str, str] | None = None, form: bool = False) -> "JSON":
        requests.append(json.dumps([url, body, headers, form], separators=(',', ':')))
        return next(replies)
    shopify_pages = iter(pages or [])
    def request(api: object, query: str, variables: Mapping[str, object]) -> object:
        _ = api
        requests.append(json.dumps([query, variables], separators=(',', ':')))
        return next(shopify_pages, dict[str, object]()) if name == 'posthog_breakdown' else next(shopify_pages)
    store = SQLiteStore() if history is not None else None
    if store is not None:
        for detector, value in history or []:
            _ = store.sql('INSERT INTO run_log(namespace,tick,detector,result) VALUES(?,?,?,?)',
                          ('live:strict', 1790096400, detector, value))
    box = LiveToolbox(env=env, http=http, packet=packet, store=store,
                      namespace='live:strict' if store else None, deadline=deadline)
    try:
        with no_network(), patch('investigator.live.datetime', FixedDatetime), \
                patch('monitor.shopify.datetime', FixedDatetime), \
                patch('time.monotonic', return_value=1), \
                patch('investigator.live.Shopify.authenticate'), \
                patch('investigator.live.Shopify.request', request):
            try:
                result = live.read(box, name, args)
                encoded = json.dumps(result, separators=(',', ':'), allow_nan=True)
                outcome: dict[str, object] = {'result_bytes': encoded}
            except Exception as error:
                outcome = {'error_class': type(error).__name__, 'message': str(error)}
    finally:
        if store is not None:
            store.close()
    return {**outcome, 'requests': requests}


def observations() -> dict[str, object]:
    cases: dict[str, object] = {}
    base: ToolArguments = {'window': WINDOW}
    breakdown: ToolArguments = {'window': WINDOW, 'dimension': 'utm_campaign'}
    columns: "list[JSON]" = ['label', 'people', 'buyers', 'total_people', 'total_buyers']
    good: "dict[str, JSON]" = {'columns': columns, 'results': [['campaign', 3, 1, 3, 1]]}
    for dim in ('utm_campaign', 'landing_page', 'country', 'new_vs_returning',
                'utm_source_medium', 'device_type', 'browser'):
        cases['breakdown-' + dim] = capture('posthog_breakdown', {'window': WINDOW, 'dimension': dim}, [good])
    malformed: "list[JSON]" = [None, [], {}, {'error': True}, {'hasMore': True},
            {'has_more': True}, {'is_cached': True}, {'columns': columns, 'results': {}},
            {'columns': columns, 'results': [None]}, {'columns': columns, 'results': [[1]]}]
    for number, response in enumerate(malformed):
        cases['aggregate-malformed-' + str(number)] = capture('posthog_breakdown', breakdown, [response])
    for number, value in enumerate([True, False, None, '1', -1, 1.5, float('nan'), inf, 0, 2.0]):
        cases['count-' + str(number)] = capture('posthog_breakdown', breakdown,
            [{'columns': columns, 'results': [['a', value, 0, 2, 0]]}])
    for metric in ('pageviews', 'cart_adders', 'purchases', 'purchase_events_with_valid_order_id'):
        cases['series-' + metric] = capture('posthog_series', {'window': WINDOW, 'metric': metric},
            [{'columns': ['hour', 'value'], 'results': [[1790096400, 2.0]]}])
    for hour in ('not-a-number', None, True, 1790096400.5):
        cases['series-hour-' + str(hour)] = capture('posthog_series', {'window': WINDOW, 'metric': 'pageviews'},
            [{'columns': ['hour', 'value'], 'results': [[hour, 2]]}])
    error_rows: list[tuple[str, list[JSON]]] = [('ok', [['TypeError', 2]]), ('empty', []), ('truncated', [['x', 1]] * 100)]
    for key, rows in error_rows:
        cases['errors-' + key] = capture('posthog_errors', base, [{'columns': ['title', 'occurrences'], 'results': rows}])
    cases['not-recorded'] = capture('gitlab_merges', base, [])
    cases['unknown'] = capture('unknown', base, [])
    cases['budget'] = capture('posthog_errors', base, [], deadline=0)
    cases['monitor-unavailable'] = capture('monitor_rows', base, [])
    for key, raw in [('normal', '{"state":"ok","visitors":3,"extra":true}'),
                     ('missing', '{"state":"missing_data","reason":"read unavailable"}'),
                     ('scalar', '1'), ('null', 'null'), ('invalid', '{'),
                     ('latency', '{"state":"ok","latency_evidence":{"purchase":{"state":"available","median_lag_seconds":2.5,"deliveries":9}}}'),
                     ('bad-latency', '{"state":"ok","latency_evidence":null}')]:
        cases['monitor-' + key] = capture('monitor_rows', base, [], history=[('measurement' if 'latency' in key else 'traffic', raw)])
    compact = json.dumps({'state': 'ok', 'reasons': ['reason ' + str(i) + ' ' + 'x' * 200 for i in range(150)],
                          'capture': 0.123456789, 'latency_evidence': {'purchase': {'median_lag_seconds': 2.5}}})
    cases['monitor-compact'] = capture('monitor_rows', base, [], history=[('measurement', compact)])
    cases['monitor-unknown-detector'] = capture('monitor_rows', base, [], history=[('unknown', '{"state":"ok"}')])
    slack_responses: list[tuple[str, JSON]] = [('ok', {'ok': True, 'messages': [{'ts': '1790100000', 'text': 'Campaign update'}]}),
                          ('empty', {'ok': True, 'messages': []}), ('false', {'ok': False}),
                          ('limited', {'ok': True, 'is_limited': True}), ('missing', {'ok': True}),
                          ('null', {'ok': True, 'messages': None}),
                          ('message-scalar', {'ok': True, 'messages': [1]}),
                          ('text-null', {'ok': True, 'messages': [{'ts': '1790100000', 'text': None}]}),
                          ('cursor-missing', {'ok': True, 'messages': [], 'has_more': True}),
                          ('metadata-null', {'ok': True, 'messages': [], 'response_metadata': None})]
    for key, response in slack_responses:
        cases['slack-' + key] = capture('slack_context', base, [response])
    cursor: "JSON" = {'ok': True, 'messages': [], 'response_metadata': {'next_cursor': 'same'}}
    cases['slack-repeat'] = capture('slack_context', base, [cursor, cursor])
    cases['slack-config'] = capture('slack_context', base, [], env={**ENV, 'INVESTIGATOR_MARKETING_CHANNELS': 'invalid:bad'})
    changes: "JSON" = {'events': connection([
        {'subjectType': 'DISCOUNT_NODE', 'createdAt': '2026-09-22T18:00:00Z', 'action': 'create', 'message': 'Campaign sale'},
        {'subjectType': 'PRODUCT', 'createdAt': '2026-09-22T18:00:00Z', 'action': 'update',
         'subject': {'legacyResourceId': sorted(PRODUCTS)[0], 'title': 'Eye Gel'}},
    ])}
    cases['changes-ok'] = capture('shopify_changes', base, [], pages=[changes])
    change_pages: list[JSON] = [None, {}, {'events': None}, {'events': {'nodes': None}},
                                   {'events': connection([{'subjectType': 'UNKNOWN'}])}]
    for number, page in enumerate(change_pages):
        cases['changes-malformed-' + str(number)] = capture('shopify_changes', base, [], pages=[page])
    for dim in ('checkout_surface', 'payment_method', 'device', 'new_vs_returning'):
        cases['orders-' + dim] = capture('order_reconciliation', {'window': WINDOW, 'dimension': dim},
            [{'columns': ['oid', 'device'], 'results': [['100000000001', 'Mobile']]}],
            pages=[{'orders': connection([order()])}])
    order_args: ToolArguments = {'window': WINDOW, 'dimension': 'device'}
    order_updates: list[dict[str, JSON]] = [{'legacyResourceId': 1}, {'legacyResourceId': 'bad'},
            {'createdAt': None}, {'paymentGatewayNames': None}, {'paymentGatewayNames': [1]},
            {'customerJourneySummary': []}, {'customerJourneySummary': {'ready': True, 'customerOrderIndex': True}},
            {'test': True}, {'app': None}, {'lineItems': None}]
    for number, updates in enumerate(order_updates):
        cases['order-malformed-' + str(number)] = capture('order_reconciliation', order_args,
            [{'columns': ['oid', 'device'], 'results': []}], pages=[{'orders': connection([order(**updates)])}])
    match_cases: list[tuple[str, list[JSON]]] = [('duplicate', [['100000000001', 'Mobile']] * 2),
                         ('unknown', [['100000000002', 'Mobile']]), ('bad-device', [['100000000001', None]])]
    for key, matches in match_cases:
        cases['order-match-' + key] = capture('order_reconciliation', order_args,
            [{'columns': ['oid', 'device'], 'results': matches}], pages=[{'orders': connection([order()])}])
    cases['orders-empty'] = capture('order_reconciliation', order_args, [], pages=[{'orders': connection([])}])
    repeat_pages: list[JSON] = [{'orders': connection([], 'same')}] * 2
    cases['order-repeat'] = capture('order_reconciliation', order_args, [],
                                    pages=repeat_pages)
    ingestion_columns = ['tick', 'pageview_deliveries', 'pageview_median_lag_seconds',
                         'purchase_deliveries', 'purchase_median_lag_seconds',
                         'cart_deliveries', 'cart_median_lag_seconds']
    for key, values in [('normal', [1790107200, 5, 2, 6, 3, 7, 4]),
                        ('bool-negative', [1790107200, True, -2, 0, 0, 0, 0])]:
        cases['ingestion-' + key] = capture('posthog_ingestion', base,
            [{'columns': list(ingestion_columns), 'results': [list(values)]}])
    cases['breakdown-packet'] = capture('posthog_breakdown', breakdown, [good],
        packet={'windows': {'default': WINDOW}, 'time': '2026-09-22T13:30:00-07:00'})
    midnight_window: "Window" = {'start': '2026-09-21T21:00:00-07:00', 'end': '2026-09-22T00:00:00-07:00'}
    cases['breakdown-previous-day-midnight'] = capture('posthog_breakdown',
        {'window': midnight_window, 'dimension': 'utm_campaign'},
        [{'columns': columns, 'results': [['campaign', 5, 1, 5, 1]]}],
        packet={'windows': {'default': midnight_window}, 'time': '2026-09-22T00:05:00-07:00'},
        pages=[{'orders': connection([order(createdAt='2026-09-22T05:00:00Z')])}])
    cases['breakdown-packet-bad-time'] = capture('posthog_breakdown', breakdown, [good],
        packet={'windows': {'default': WINDOW}, 'time': None})
    cases['breakdown-missing-dimension'] = capture('posthog_breakdown', base, [good])
    cases['series-missing-metric'] = capture('posthog_series', base, [])
    cases['orders-missing-dimension'] = capture('order_reconciliation', base, [],
        pages=[{'orders': connection([])}])
    cases['changes-repeat'] = capture('shopify_changes', base, [],
        pages=[{'events': connection([], 'same')}, {'events': connection([], 'same')}])
    page_limit: list[JSON] = [{'orders': connection([], 'p' + str(i))} for i in range(200)]
    cases['order-page-limit'] = capture('order_reconciliation', order_args, [], pages=page_limit)
    change_limit: list[JSON] = [{'events': connection([], 'p' + str(i))} for i in range(50)]
    cases['change-page-limit'] = capture('shopify_changes', base, [], pages=change_limit)
    slack_limit: list[JSON] = [{'ok': True, 'messages': [], 'response_metadata': {'next_cursor': 'p' + str(i)}} for i in range(50)]
    cases['slack-page-limit'] = capture('slack_context', base, slack_limit)
    first: JSON = {'orders': connection([order(lineItems=connection([], 'line0'))])}
    line_limit: Sequence[JSON] = [first] + [{'order': {'lineItems': connection([], 'line' + str(i + 1))}} for i in range(50)]
    cases['line-page-limit'] = capture('order_reconciliation', order_args, [], pages=line_limit)
    cases['slack-additional-channel'] = capture('slack_context', base,
        [{'ok': True, 'messages': []}, {'ok': True, 'messages': []}],
        env={**ENV, 'INVESTIGATOR_MARKETING_CHANNELS': 'CSYNTHETIC:campaigns'})
    return cases


class LiveParityTests(unittest.TestCase):
    def test_pre_migration_bytes_requests_and_exceptions(self) -> None:
        actual = observations()
        expected = loads(FIXTURE.read_text())
        self.assertIsInstance(expected, dict)
        self.assertEqual(actual, expected)
        self.assertGreater(len(actual), 75)

    def test_compact_latency_preserves_pre_review_outcomes(self) -> None:
        # Result/exception digests retain the Rule 5 behavior with six-page revision descriptions.
        cases: list[tuple[str, JSON]] = [
            ('float-even', 2.5), ('float-odd', 3.5), ('negative', -2.5),
            ('int', 2), ('bool', True), ('str', '2.5'), ('null', None),
            ('list', []), ('dict', {}), ('missing', None),
            ('nan', float('nan')), ('inf', inf),
        ]
        expected = {
            'float-even': '4dea010fcc47cd93acdb6849ce3333dcf9babf6f119877bf6e4de6e7419e23b7',
            'float-odd': '03c184a0729540c8fd3e8535f8266b12dabbfe62fe350af05e26b3b3ce922439',
            'negative': '66c6a93b731c0be44f88a24820a7cbf30a3329f67d7d5f1d99a90e2003e2f3f8',
            'int': '4dea010fcc47cd93acdb6849ce3333dcf9babf6f119877bf6e4de6e7419e23b7',
            'bool': 'def639dc2639824572098c0633e568be9ad8f97b558bf0fffee3fdb6aadc1c44',
            'str': '380152a8ec9da568b4b159a540d3645a421dd3f097df883b48e4db5cea6ba88a',
            'null': '5b1fd5b8beabb54807a10ec9b16b06b497a13039e1f83b81cce0f70d98a2c6e7',
            'list': '466d004f27116f71049d8bad48a2a723353048c93e60026fd928791c808b5006',
            'dict': 'e083604c8cda95102fb2b52f0d754cb9a3e34a9350f95028acd5e42f81f3bd13',
            'missing': '6647e2372bfdf090f3de794c17f4e5bd155ed33ad32a96f10cd50bc94d6aca66',
            'nan': 'cfe54ad0a3af10890f38f4736df0266dce33d210963162a3fb2a16045bd3f7fc',
            'inf': 'e61c2a02189427bf9670a6eec17aa9f6437579388d591f268982c1cf20de8ab1',
        }
        for name, value in cases:
            with self.subTest(name=name):
                entry: dict[str, JSON] = {} if name == 'missing' else {'median_lag_seconds': value}
                raw = json.dumps({
                    'state': 'ok',
                    'reasons': ['reason ' + str(i) + ' ' + 'x' * 200 for i in range(150)],
                    'latency_evidence': {'purchase': entry},
                })
                outcome = capture('monitor_rows', {'window': WINDOW}, [], history=[('measurement', raw)])
                encoded = json.dumps(outcome, separators=(',', ':')).encode()
                self.assertEqual(sha256(encoded).hexdigest(), expected[name])

    def test_snapshot_integrity(self) -> None:
        # Fixture bytes (including result key order) cannot silently be recaptured.
        self.assertEqual(sha256(FIXTURE.read_bytes()).hexdigest(), 'e51d6f3144d2cba2d85035d8e24c7cf90d959ac8005f0c5276f9e22821573180')
