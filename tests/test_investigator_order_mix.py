"""Order-mix contracts at the fake HTTP, tool and recording boundaries."""
from collections.abc import Mapping, Sequence
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, override
from unittest.mock import patch

from investigator import live, packet, record
from investigator.prompt import SYSTEM
from investigator.tools import FixtureToolbox, LiveToolbox, catalogue
from monitor.decode import loads
from monitor.http import HTTP, ReadFailure
from monitor.shopify import API_VERSION, LINES, NON_WEBSITE, PRODUCTS
from test_investigator_tools import ENV, OfflineTests, connection, identity, order

if TYPE_CHECKING:
    from investigator.packet import Window
    from monitor.narrowing import JSON


WINDOW: "Window" = {'start': '2026-10-15T14:00:00-07:00', 'end': '2026-10-15T17:00:00-07:00'}
PRODUCT_IDS = sorted(PRODUCTS)
QUERY = '''query InvestigatorOrderMix($query: String!, $after: String) {
  orders(first: 25, after: $after, query: $query, sortKey: CREATED_AT) {
    nodes { id legacyResourceId createdAt sourceName app { id } test tags
      subtotalPriceSet { shopMoney { amount currencyCode } }
      totalDiscountsSet { shopMoney { amount currencyCode } }
      discountCodes
      lineItems(first: 10) { nodes { product { legacyResourceId } } pageInfo { hasNextPage endCursor } } }
    pageInfo { hasNextPage endCursor }
  }
}'''
CURRENCY_QUERY = 'query InvestigatorShopCurrency { shop { currencyCode } }'


def mix_order(n: int, *, day: int = 15, subtotal: str = '48.00', discount: str = '12.00',
              codes: Sequence[str] = (), currency: str = 'USD', **changes: object) -> dict[str, object]:
    value = order(n, createdAt=f'2026-10-{day:02d}T22:00:00Z',
                 subtotalPriceSet={'shopMoney': {'amount': subtotal, 'currencyCode': currency}},
                 totalDiscountsSet={'shopMoney': {'amount': discount, 'currencyCode': currency}},
                 discountCodes=list(codes))
    value.update(changes)
    return value


def page(nodes: Sequence[Mapping[str, object]] = (), cursor: str | None = None) -> dict[str, object]:
    return {'data': {'orders': connection(nodes, cursor)}}


class FakeHTTP:
    def __init__(self, replies: Sequence[object]) -> None:
        self.replies: list[object] = list(replies)
        self.requests: list[tuple[str, Mapping[str, object] | None, Mapping[str, str] | None, bool]] = []

    def __call__(self, url: str, body: Mapping[str, object] | None = None,
                 headers: Mapping[str, str] | None = None, form: bool = False) -> "JSON":
        self.requests.append((url, body, headers, form))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return loads(json.dumps(reply))


class OrderMixTests(OfflineTests):
    now: float = 100

    @override
    def setUp(self) -> None:
        super().setUp()
        _ = self.enterContext(patch('monitor.shopify._TOKENS', dict[tuple[str, bytes], tuple[str, float]]()))
        self.now = 100
        _ = self.enterContext(patch('time.monotonic', side_effect=lambda: self.now))

    def read(self, pages: Sequence[object], window: "Window" = WINDOW, *,
             deadline: float = 500) -> tuple[dict[str, object], LiveToolbox, FakeHTTP]:
        http = FakeHTTP([{'access_token': 'synthetic-token', 'expires_in': 86400},
                         {'data': {'shop': {'currencyCode': 'USD'}}}, *pages])
        box = LiveToolbox(env=ENV, http=http, deadline=deadline)
        with patch('monitor.shopify._TOKENS', dict[tuple[str, bytes], tuple[str, float]]()):
            result = box.call('shopify_order_mix', {'window': window})
        return result, box, http

    def population(self, result: Mapping[str, object], window: str = 'current',
                   population: str = 'qualifying_website') -> Mapping[str, object]:
        return self.mapping(self.mapping(self.mapping(result['windows'])[window])[population])

    def test_window_only_catalogue_all_detectors_and_empty_currency(self) -> None:
        for detector in ('cvr', 'traffic', 'measurement', 'order_outage'):
            spec = next(t for t in catalogue(detector) if t['name'] == 'shopify_order_mix')
            self.assertEqual(spec['parameters']['required'], ['window'])
            self.assertFalse(spec['parameters']['additionalProperties'])
            self.assertEqual(list(spec['parameters']['properties']), ['window'])
        result, _, _ = self.read([page(), page(), page()])
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['currency_code'], 'USD')
        for name in ('current', 'day_ago', 'week_ago'):
            for population in ('qualifying_website', 'all_eye_gel'):
                self.assertEqual(self.population(result, name, population), {
                    'orders': 0, 'average_order_before_discounts': None,
                    'average_order_after_discounts': None, 'discount_share': None,
                    'pack_mix': {'1-pack': 0, '2-pack': 0, '3-pack': 0}, 'discount_codes': []})
        box = LiveToolbox(env=ENV)
        self.assertEqual(box.call('shopify_order_mix', {'window': WINDOW, 'dimension': 'device'})['error_code'],
                         'invalid_arguments')

    def test_query_pagination_three_windows_qualification_pack_mix_and_deduplication(self) -> None:
        partial = mix_order(1, lineItems=connection([{'product': None}], 'lines-next'))
        # Three complete product pages, repeated products and deleted products.
        lines = {'data': {'order': {'lineItems': connection([
            {'product': {'legacyResourceId': p}} for p in [*PRODUCT_IDS, PRODUCT_IDS[0]]])}}}
        nodes = [mix_order(2, placement=1), mix_order(3, sourceName='subscription_contract_checkout_one'),
                 mix_order(4, app={'id': sorted(NON_WEBSITE)[0]}), mix_order(5, app=None, sourceName='custom'),
                 mix_order(6, test=True), mix_order(7, tags=['Subscription Recurring Order']),
                 mix_order(8, lineItems=connection([{'product': None}])),
                 mix_order(9, lineItems=connection([{'product': {'legacyResourceId': '999'}}])),
                 mix_order(10, createdAt='2026-10-15T20:59:59Z'),
                 mix_order(11, createdAt='2026-10-16T00:00:00Z')]
        result, _, http = self.read([page([partial], 'orders-next'), lines, page(nodes),
                                     page([mix_order(12, day=14)], 'day-next'), page([mix_order(12, day=14)]),
                                     page([mix_order(13, day=8)], 'week-next'), page()])
        self.assertEqual(result['status'], 'ok', result)
        website = self.population(result)
        self.assertEqual(website['orders'], 2)
        self.assertEqual(website['pack_mix'], {'1-pack': 2, '2-pack': 1, '3-pack': 1})
        self.assertEqual(self.population(result, population='all_eye_gel')['orders'], 5)
        self.assertEqual(self.population(result, 'day_ago')['orders'], 1)
        self.assertEqual(self.population(result, 'week_ago')['orders'], 1)
        self.assertEqual(http.replies, [])
        auth_url, auth, _, form = http.requests[0]
        self.assertTrue(auth_url.endswith('/admin/oauth/access_token'))
        self.assertTrue(form)
        self.assertEqual(self.mapping(auth)['grant_type'], 'client_credentials')
        bodies = [self.mapping(body) for _, body, _, _ in http.requests[1:]]
        self.assertEqual(bodies[0], {'query': CURRENCY_QUERY, 'variables': {}})
        expected: list[dict[str, object]] = []
        for day, cursor in ((15, None), (15, 'orders-next'), (14, None), (14, 'day-next'),
                            (8, None), (8, 'week-next')):
            end_day = day + 1
            expected.append({'query': QUERY, 'variables': {'after': cursor,
                'query': f"created_at:>='2026-10-{day:02d}T21:00:00Z' created_at:<'2026-10-{end_day:02d}T00:00:00Z'"}})
        self.assertEqual([b for b in bodies if b['query'] != LINES][1:], expected)
        self.assertEqual(bodies[2], {'query': LINES, 'variables': {'id': partial['id'], 'after': 'lines-next'}})
        for url, _, headers, _ in http.requests[1:]:
            self.assertTrue(url.endswith('/admin/api/' + API_VERSION + '/graphql.json'))
            self.assertEqual(headers, {'X-Shopify-Access-Token': 'synthetic-token'})
        self.assertNotRegex(QUERY, r'\b(customer|email|name|title|customerJourneySummary)\b')

    def test_money_rounding_share_and_codes_are_per_order(self) -> None:
        nodes = [mix_order(n, subtotal='0.10' if n == 1 else '0.11', discount='0.02',
                           codes=['SAVE', 'SAVE']) for n in range(1, 6)]
        result, _, _ = self.read([page(nodes), page(), page()])
        pop = self.population(result)
        self.assertEqual(pop['average_order_after_discounts'], 0.11)
        self.assertEqual(pop['average_order_before_discounts'], 0.13)
        self.assertEqual(pop['discount_share'], 0.15625)
        self.assertEqual(pop['discount_codes'], [{'code': 'SAVE', 'orders': 5}])
        result, _, _ = self.read([page([mix_order(1, subtotal='1.00', discount='0'),
                                       mix_order(2, subtotal='1.01', discount='0.01')]), page(), page()])
        self.assertEqual(self.population(result)['average_order_after_discounts'], 1.01)
        self.assertEqual(self.population(result)['discount_codes'], [
            {'code': '(no code)', 'orders': 2}])
        result, _, _ = self.read([page([mix_order(1, subtotal='0', discount='0')]), page(), page()])
        self.assertEqual(self.population(result)['average_order_before_discounts'], 0.0)
        self.assertEqual(self.population(result)['average_order_after_discounts'], 0.0)
        self.assertIsNone(self.population(result)['discount_share'])

    def test_code_threshold_per_window_per_population_and_folded_orders_count_once(self) -> None:
        current = [mix_order(n, codes=['FOUR', 'private-single-use'] if n == 1 else ['FOUR']) for n in range(1, 5)]
        current += [mix_order(5, codes=['FOUR'], sourceName='subscription_contract_checkout_one')]
        current += [mix_order(n, codes=['FIVE', 'SECOND']) for n in range(6, 11)]
        current += [mix_order(11, codes=[])]
        day = [mix_order(n, day=14, codes=['FOUR']) for n in range(20, 25)]
        week = [mix_order(n, day=8, codes=['FOUR']) for n in range(30, 34)]
        result, _, _ = self.read([page(current), page(day), page(week)])
        rows = {r['code']: r for r in self.rows(self.population(result)['discount_codes'])}
        self.assertEqual(set(rows), {'(other codes)', '(no code)', 'FIVE', 'SECOND'})
        self.assertEqual(rows['(other codes)']['orders'], 4)
        self.assertEqual(rows['(other codes)'], {'code': '(other codes)', 'orders': 4})
        self.assertEqual(rows['FIVE']['orders'], 5)
        self.assertIn('FOUR', {r['code'] for r in self.rows(self.population(result, population='all_eye_gel')['discount_codes'])})
        self.assertEqual(self.population(result, 'day_ago')['discount_codes'], [
            {'code': 'FOUR', 'orders': 5}])
        self.assertEqual(self.population(result, 'week_ago')['discount_codes'], [
            {'code': '(other codes)', 'orders': 4}])
        self.assertNotIn('private-single-use', json.dumps(result))

    def test_stacked_codes_and_discounted_gifts_have_counts_without_code_money(self) -> None:
        pages: list[object] = []
        for day, subtotal, discount in ((15, '60.00', '100.00'), (14, '40.00', '20.00'), (8, '30.00', '10.00')):
            pages.append(page([mix_order(n, day=day, subtotal=subtotal, discount=discount,
                codes=['FIRST-ORDER-20', 'FREE-SHIPPING-FIRST-TIME'],
                lineItems=connection([{'product': {'legacyResourceId': PRODUCT_IDS[1]}},
                                      {'product': {'legacyResourceId': '777'}}])) for n in range(1, 6)]))
        result, _, _ = self.read(pages)
        self.assertEqual(result['status'], 'ok', result)
        for window, before, after, share in (('current', 160.0, 60.0, 0.625),
                                             ('day_ago', 60.0, 40.0, 0.333333),
                                             ('week_ago', 40.0, 30.0, 0.25)):
            for population in ('qualifying_website', 'all_eye_gel'):
                pop = self.population(result, window, population)
                self.assertEqual(pop['orders'], 5)
                self.assertEqual(pop['average_order_before_discounts'], before)
                self.assertEqual(pop['average_order_after_discounts'], after)
                self.assertEqual(pop['discount_share'], share)
                self.assertEqual(pop['discount_codes'], [
                    {'code': 'FIRST-ORDER-20', 'orders': 5},
                    {'code': 'FREE-SHIPPING-FIRST-TIME', 'orders': 5}])
        self.assertNotIn('average_discount_per_order', json.dumps(result))
        scope = self.text(result['scope'])
        for phrase in ('gifts', 'stacked codes', 'counts only', 'day and week before',
                       'shipping discounts and free-gift lines', 'before-discount average is not a product price',
                       'compare the discount share between windows', 'discount customers received',
                       'product price', "a code's discount"):
            self.assertIn(phrase, scope)
        self.assertNotIn('discount rate in the reply', scope)

    def test_code_cleaning_never_promotes_colliding_rare_codes_and_redacts_personal_codes(self) -> None:
        nodes = [mix_order(n, codes=['SAME' + '\u200b' * n]) for n in range(1, 6)]
        nodes += [mix_order(n, codes=['common@example.test']) for n in range(6, 11)]
        nodes += [mix_order(n, codes=['  SUMMER\u200b\n SALE  ']) for n in range(11, 16)]
        result, box, _ = self.read([page(nodes), page(), page()])
        rows = {r['code']: r for r in self.rows(self.population(result)['discount_codes'])}
        self.assertEqual(set(rows), {'(other codes)', '[redacted]', 'SUMMER SALE'})
        self.assertEqual(rows['(other codes)']['orders'], 5)
        self.assertNotIn('SAME', json.dumps(result))
        self.assertNotIn('common@example.test', json.dumps([result, box.execution_log]))

    def test_pack_identifiers_use_monitor_normalization_and_fixed_verified_labels(self) -> None:
        nodes = [mix_order(1, lineItems=connection([
            {'product': {'legacyResourceId': '000' + PRODUCT_IDS[0]}},
            {'product': {'legacyResourceId': 'gid://shopify/Product/' + PRODUCT_IDS[1]}},
            {'product': {'legacyResourceId': PRODUCT_IDS[2]}}]))]
        result, _, _ = self.read([page(nodes), page(), page()])
        self.assertEqual(self.population(result)['pack_mix'], {'1-pack': 1, '2-pack': 1, '3-pack': 1})
        evidence = loads(Path('evidence/eg41-redesign-page-2026-10-01.json').read_text())
        products = self.rows(self.mapping(self.mapping(evidence)['public_offer'])['products'])
        self.assertEqual(live.PACK_LABELS, {self.text(p['product_id']): str(p['packs']) + '-pack' for p in products})

    def test_dst_calendar_shifts_and_elapsed_cap(self) -> None:
        comparisons: list[tuple["Window", list[tuple[str, str]]]] = [
            ({'start': '2026-11-02T00:00:00-08:00', 'end': '2026-11-02T03:00:00-08:00'},
             [('2026-11-02T08:00:00Z', '2026-11-02T11:00:00Z'),
              ('2026-11-01T07:00:00Z', '2026-11-01T11:00:00Z'),
              ('2026-10-26T07:00:00Z', '2026-10-26T10:00:00Z')]),
            ({'start': '2026-03-09T00:00:00-07:00', 'end': '2026-03-09T03:00:00-07:00'},
             [('2026-03-09T07:00:00Z', '2026-03-09T10:00:00Z'),
              ('2026-03-08T08:00:00Z', '2026-03-08T10:00:00Z'),
              ('2026-03-02T08:00:00Z', '2026-03-02T11:00:00Z')]),
        ]
        for comparison, expected in comparisons:
            result, _, http = self.read([page(), page(), page()], comparison)
            self.assertEqual(result['status'], 'ok')
            for (_, body, _, _), (lo, hi) in zip(http.requests[2:], expected):
                self.assertEqual(self.mapping(self.mapping(body)['variables'])['query'],
                                 f"created_at:>='{lo}' created_at:<'{hi}'")
        for end, status in (('2026-11-02T00:00:00-08:00', 'error'), ('2026-11-01T23:00:00-08:00', 'ok')):
            window: "Window" = {'start': '2026-11-01T00:00:00-07:00', 'end': end}
            result, box, http = self.read([page(), page(), page()], window)
            self.assertEqual(result['status'], status)
            if status == 'error':
                self.assertEqual(result['error_code'], 'order_mix_window')
                self.assertEqual(box.execution_log[-1].get('error_code'), 'order_mix_window')
                self.assertEqual(http.requests, [])
                with self.assertRaisesRegex(ReadFailure, '^order-mix window exceeds 24 hours$'):
                    _ = live.shopify_order_mix(box, {'window': window})

    def test_no_partial_result_for_failed_or_incomplete_pagination(self) -> None:
        cases: list[tuple[list[object], str]] = [
            ([page([mix_order(1)]), page(), {'errors': [{'message': identity(1)}]}], 'order_incomplete'),
            ([page([mix_order(1)]), page([], 'repeat'), page([], 'repeat')], 'order_cursor'),
            ([page([mix_order(1)]), {'data': {'orders': {'nodes': [], 'pageInfo': {
                'hasNextPage': True, 'endCursor': None}}}}], 'order_cursor'),
            ([page([mix_order(1, lineItems=connection([], 'repeat'))]),
              {'data': {'order': {'lineItems': connection([], 'repeat')}}}], 'line_cursor'),
            ([page([mix_order(1, legacyResourceId='invalid')])], 'order_parameter'),
            ([page([mix_order(1)]), page(), ReadFailure('provider-private')], 'read_failure_other'),
        ]
        for pages, code in cases:
            with self.subTest(code=code):
                result, box, _ = self.read(pages)
                self.assertEqual(result['status'], 'error')
                self.assertEqual(result['error_code'], code)
                self.assertNotIn('windows', result)
                self.assertNotIn(identity(1), json.dumps([result, box.execution_log]))
                self.assertNotIn('provider-private', json.dumps([result, box.execution_log]))

    def test_comparison_repeated_hour_uses_first_occurrence_for_day_and_week_shifts(self) -> None:
        # Pacific calendar subtraction matches entry diagnostics: a shifted
        # ambiguous time uses fold=0. The other occurrence must stay outside.
        for day, target in ((2, 'day_ago'), (8, 'week_ago')):
            window: "Window" = {'start': f'2026-11-{day:02d}T01:15:00-08:00',
                                'end': f'2026-11-{day:02d}T01:45:00-08:00'}
            repeated = [mix_order(1, createdAt='2026-11-01T01:30:00-07:00'),
                        mix_order(2, createdAt='2026-11-01T01:30:00-08:00'),
                        mix_order(3, createdAt='2026-11-01T01:14:59-07:00'),
                        mix_order(4, createdAt='2026-11-01T01:45:00-07:00')]
            pages = [page(), page(repeated) if target == 'day_ago' else page(),
                     page(repeated) if target == 'week_ago' else page()]
            result, _, http = self.read(pages, window)
            self.assertEqual(result['status'], 'ok', result)
            for population in ('qualifying_website', 'all_eye_gel'):
                self.assertEqual(self.population(result, target, population)['orders'], 1)
            shifted = self.mapping(self.mapping(result['windows'])[target])
            self.assertEqual(shifted['start'], '2026-11-01T01:15:00-07:00')
            self.assertEqual(shifted['end'], '2026-11-01T01:45:00-07:00')
            request = http.requests[3 if target == 'day_ago' else 4]
            self.assertEqual(self.mapping(self.mapping(request[1])['variables']), {
                'query': "created_at:>='2026-11-01T08:15:00Z' created_at:<'2026-11-01T08:45:00Z'",
                'after': None})

    def test_malformed_money_and_mixed_currency_fail_whole_read(self) -> None:
        invalid = [(mix_order(1, subtotal='NaN'), 'order_mix_money'),
                   (mix_order(1, discount='Infinity'), 'order_mix_money'),
                   (mix_order(1, discount='-1'), 'order_mix_money'),
                   (mix_order(1, subtotal='bad'), 'order_mix_money'),
                   (mix_order(1, subtotalPriceSet=None), 'TypeError'),
                   (mix_order(1, currency='EUR'), 'order_mix_currency'),
                   (mix_order(1, discountCodes='SAVE'), 'order_mix_codes')]
        for invalid_order, code in invalid:
            with self.subTest(code=code):
                result, box, _ = self.read([page([invalid_order]), page(), page()])
                self.assertEqual(result['status'], 'error')
                self.assertEqual(result['error_code'], code)
                self.assertEqual(box.execution_log[-1].get('error_code'), code)
                self.assertNotIn('windows', result)

    def test_invalid_or_missing_shop_currency_fails_before_reading_orders(self) -> None:
        replies: list[tuple[object, str]] = [
            ({'data': {'shop': {'currencyCode': value}}}, 'order_mix_currency')
            for value in (None, '', 'usd', 'US', 'USDX', 123, True)]
        # Absent fields keep their native KeyError, as on the existing read path.
        replies.append(({'data': {'shop': {}}}, 'KeyError'))
        for reply, code in replies:
            with self.subTest(reply=reply):
                http = FakeHTTP([{'access_token': 'synthetic-token', 'expires_in': 86400}, reply])
                box = LiveToolbox(env=ENV, http=http)
                with patch('monitor.shopify._TOKENS', dict[tuple[str, bytes], tuple[str, float]]()):
                    result = box.call('shopify_order_mix', {'window': WINDOW})
                self.assertEqual(result['status'], 'error')
                self.assertEqual(result['error_code'], code)
                self.assertEqual(box.execution_log[-1].get('error_code'), code)
                self.assertNotIn('windows', result)
                self.assertEqual(len(http.requests), 2)

    def test_pagination_hard_limits_fail_without_partial_figures(self) -> None:
        pages = [page([mix_order(1)], 'cursor-0')]
        pages.extend(page([], 'cursor-' + str(n)) for n in range(1, 200))
        result, _, _ = self.read(pages)
        self.assertEqual(result['error_code'], 'order_limit')
        self.assertNotIn('windows', result)
        pages = [page([mix_order(1, lineItems=connection([], 'cursor-0'))])]
        pages.extend({'data': {'order': {'lineItems': connection([], 'cursor-' + str(n))}}} for n in range(1, 51))
        result, _, _ = self.read(pages)
        self.assertEqual(result['error_code'], 'line_limit')
        self.assertNotIn('windows', result)

    def test_underlying_http_receives_the_smaller_deadline(self) -> None:
        for deadline, expected in ((500, 190), (110, 110)):
            transport = HTTP()
            replies = [{'access_token': 'synthetic-token', 'expires_in': 86400},
                       {'data': {'shop': {'currencyCode': 'USD'}}}, page(), page(), page()]
            def fake_open(*args: object, **kwargs: object) -> io.BytesIO:
                _ = args, kwargs
                self.assertEqual(transport.deadline, expected)
                return io.BytesIO(json.dumps(replies.pop(0)).encode())
            box = LiveToolbox(env=ENV, http=transport, deadline=deadline)
            with patch('monitor.http.urlopen', fake_open), patch('monitor.shopify._TOKENS', dict[tuple[str, bytes], tuple[str, float]]()):
                result = box.call('shopify_order_mix', {'window': WINDOW})
            self.assertEqual(result['status'], 'ok', result)
            self.assertEqual(replies, [])

    def test_shared_ninety_second_cap_and_investigation_deadline(self) -> None:
        for deadline, expired in ((500, 191), (110, 111)):
            http = FakeHTTP([{'access_token': 'synthetic-token', 'expires_in': 86400},
                             {'data': {'shop': {'currencyCode': 'USD'}}}, page([mix_order(1)]), page(), page()])
            def slow(url: str, body: Mapping[str, object] | None = None,
                     headers: Mapping[str, str] | None = None, form: bool = False) -> "JSON":
                result = http(url, body, headers, form)
                if len(http.requests) == 4:
                    self.now = expired
                return result
            self.now = 100
            box = LiveToolbox(env=ENV, http=slow, deadline=deadline)
            with patch('monitor.shopify._TOKENS', dict[tuple[str, bytes], tuple[str, float]]()):
                result = box.call('shopify_order_mix', {'window': WINDOW})
            self.assertEqual(result['status'], 'error')
            self.assertEqual(result['error_code'], 'deadline')
            self.assertNotIn('windows', result)
            self.assertEqual(len(http.requests), 4)

    def test_recording_default_variant_and_no_private_fields_in_output_or_fixture(self) -> None:
        case = packet.build('oct15-cvr-high')
        self.assertEqual(case['windows']['default'], WINDOW)
        private = {'email': 'synthetic-person@example.test', 'name': 'Synthetic Buyer', 'id': identity(987)}
        result, box, _ = self.read([page([mix_order(1, customer=private)]), page(), page()])
        class FakeLive:
            def __init__(self, **kwargs: object) -> None:
                _ = kwargs

            def call(self, name: str, args: Mapping[str, object]) -> dict[str, object]:
                if name != 'shopify_order_mix' or args != {'window': WINDOW}:
                    raise ValueError('unexpected recorder variant')
                return dict(result)
        with TemporaryDirectory() as tmp, patch.object(record, 'PACKAGE', Path(tmp)), \
                patch.object(record, 'LiveToolbox', FakeLive), redirect_stdout(io.StringIO()):
            self.assertEqual(record.record('oct15-cvr-high', ['shopify_order_mix']), 0)
            path = Path(tmp) / 'fixtures/oct15-cvr-high/shopify_order_mix.json'
            saved = path.read_text()
            fixture = FixtureToolbox(path.parent).call('shopify_order_mix', {'window': WINDOW})
            self.assertEqual(fixture['status'], 'ok')
        encoded = json.dumps([result, box.execution_log]) + saved
        for value in (identity(1), identity(987), 'gid://shopify/Order', 'legacyResourceId',
                      '"customer":', '"email":', 'Synthetic Buyer', 'synthetic-person', 'tool_call_id\": \"t1\"'):
            self.assertNotIn(value, saved if value.startswith('tool_call_id') else encoded)
        scope = self.text(result['scope'])
        for phrase in ('subtotalPriceSet', 'totalDiscountsSet', 'shopMoney', 'wall-clock', 'DST',
                       '5 orders', 'prices shown on pages', 'recurring subscription', 'test',
                       'multiple codes', 'whole order', 'before returns'):
            self.assertIn(phrase, scope)

    def test_prompt_has_order_offer_checks_with_page_caveat_in_both_cvr_checklists(self) -> None:
        for begin, end in (('CVR high:', 'CVR low with surge:'), ('CVR low with surge:', 'Traffic collapse:')):
            text = SYSTEM.split(begin, 1)[1].split(end, 1)[0]
            for phrase in ('shopify_order_mix', 'offer, price or discount', 'unchanged codes, discounts, pack mix and order value',
                           'unlikely', 'before checkout'):
                self.assertIn(phrase, text)

    def test_prompt_and_catalogue_keep_whole_order_values_for_window_comparisons(self) -> None:
        for phrase in ('whole-order values including gifts and stacked codes',
                       'alert window with the day and week before',
                       'compare the discount share between windows',
                       'discount customers received', "a product price or a code's discount"):
            self.assertIn(phrase, SYSTEM)
        self.assertNotIn('discount rate in the reply', SYSTEM)
        spec = next(t for t in catalogue('cvr') if t['name'] == 'shopify_order_mix')
        self.assertIn('discount-code order counts only', spec['description'])
        self.assertIn('whole-order values including gifts and stacked codes', spec['description'])

