"""Live buyer freshness, fallback, deadline and privacy through fake HTTP."""
from collections.abc import Mapping
from datetime import datetime, tzinfo
from pathlib import Path
from typing import TYPE_CHECKING, override
from unittest.mock import patch

from investigator import packet
from investigator.tools import LiveToolbox
from monitor.shopify import _TOKENS
from test_investigator_live_parity import connection, order
from test_investigator_entry_pages import WINDOW
from test_investigator_tools import OfflineTests

if TYPE_CHECKING:
    from monitor.narrowing import JSON


class RecordedDay(datetime):
    @classmethod
    @override
    def now(cls, tz: tzinfo | None = None) -> datetime:
        return datetime.fromisoformat('2026-10-16T12:00:00-07:00').astimezone(tz)


class LiveBuyerTests(OfflineTests):
    @override
    def setUp(self) -> None:
        super().setUp()
        _ = self.enterContext(patch('investigator.live.datetime', RecordedDay))
        _ = self.enterContext(patch('monitor.shopify.datetime', RecordedDay))

    def test_live_orders_inlined_cached_by_day_and_kept_private(self) -> None:
        queries: list[str] = []
        order_searches: list[object] = []
        def http(url: str, body: Mapping[str, object] | None = None,
                 headers: Mapping[str, str] | None = None, form: bool = False) -> "JSON":
            _ = headers, form
            if url.endswith('/access_token'):
                return {'access_token': 'synthetic', 'expires_in': 3600}
            if 'myshopify.com' in url:
                order_searches.append(self.mapping(body)['variables'])
                return {'data': {'orders': connection([order(createdAt='2026-10-15T23:00:00Z'),
                    order(legacyResourceId='100000000002', createdAt='2026-10-16T00:00:00Z')])}}
            queries.append(self.text(self.mapping(self.mapping(body)['query'])['query']))
            return {'columns': ['label', 'people', 'buyers', 'total_people', 'total_buyers'],
                    'results': [['campaign', 5, 1, 5, 1]]}
        with patch.dict(_TOKENS, {}, clear=True):
            box = LiveToolbox(env=dict.fromkeys(LiveToolbox.REQUIRED_ENV, 'synthetic'),
                              http=http, packet=packet.build('oct15-cvr-high'))
            results = [box.call('posthog_breakdown', {'window': WINDOW, 'dimension': dimension})
                       for dimension in ('utm_campaign', 'landing_page')]
            changed = {**WINDOW, 'end': '2026-10-15T16:59:00-07:00'}
            results.append(box.call('posthog_breakdown', {'window': changed, 'dimension': 'country'}))
        self.assertEqual(len(order_searches), 1)
        self.assertIn("created_at:>='2026-10-15T04:00:00Z' created_at:<'2026-10-16T06:59:59Z'", str(order_searches[0]))
        for sql, result in zip(queries, results):
            self.assertEqual(result['status'], 'ok', result)
            self.assertEqual(result['buyer_source'], 'live Shopify orders (same read as the monitor)')
            self.assertEqual(result['live_order_read'], 'ok')
            self.assertEqual(result['buyer_availability'], 'current as of order_read_at')
            self.assertIsNotNone(result['order_read_at'])
            self.assertEqual(result['order_read_cutoff'], '2026-10-15T23:59:59-07:00')
            self.assertIn("tuple('100000000001', 1792105200, 'website')", sql)
            self.assertNotIn('eg_orders_warehouse', sql)
        self.assertIn("tuple('100000000002',", queries[0])
        self.assertNotIn("tuple('100000000002',", queries[2])
        self.assertNotIn('100000000001', str(results) + str(box.execution_log))
        self.assertEqual(results[0]['observed_at'], '2026-10-15T17:05:00-07:00')

    def test_failed_incomplete_and_deadline_reads_fall_back_once_without_provider_text(self) -> None:
        from monitor.shopify import OrderRead, Shopify
        from monitor.http import DeliveryFailure
        for failure in ('failed', 'pagination', 'deadline', 'incomplete_result'):
            with self.subTest(failure=failure), patch.dict(_TOKENS, {}, clear=True):
                clock = [100.0]
                shopify_reads: list[str] = []
                queries: list[str] = []
                def http(url: str, body: Mapping[str, object] | None = None,
                         headers: Mapping[str, str] | None = None, form: bool = False) -> "JSON":
                    _ = headers, form
                    if url.endswith('/access_token'):
                        return {'access_token': 'synthetic', 'expires_in': 3600}
                    if 'myshopify.com' in url:
                        shopify_reads.append(url)
                        if failure == 'failed':
                            raise DeliveryFailure()
                        if failure == 'deadline':
                            clock[0] = 190.0
                            return {'data': {'orders': connection([])}}
                        # A missing next cursor makes the monitor adapter return
                        # success=False without leaking its provider response.
                        return {'data': {'orders': {'nodes': [], 'pageInfo': {'hasNextPage': True, 'endCursor': None}}},
                                'provider_text': 'synthetic-private'}
                    queries.append(self.text(self.mapping(self.mapping(body)['query'])['query']))
                    return {'columns': ['label', 'people', 'buyers', 'total_people', 'total_buyers'], 'results': []}
                box = LiveToolbox(env=dict.fromkeys(LiveToolbox.REQUIRED_ENV, 'synthetic'), http=http,
                                  packet=packet.build('oct15-cvr-high'), deadline=200)
                with patch('time.monotonic', side_effect=lambda: clock[0]):
                    if failure == 'incomplete_result':
                        # The adapter currently reports pagination errors as a
                        # failed read; independently enforce the completeness flag.
                        context = patch.object(Shopify, 'read', return_value=OrderRead(0, True, False))
                    else:
                        from contextlib import nullcontext
                        context = nullcontext()
                    with context:
                        results = [box.call('posthog_breakdown', {'window': WINDOW if dim == 'utm_campaign' else {**WINDOW, 'end': '2026-10-15T16:59:00-07:00'}, 'dimension': dim})
                                   for dim in ('utm_campaign', 'country')]
                self.assertEqual(len(shopify_reads), 0 if failure == 'incomplete_result' else 1)
                self.assertEqual(len(queries), 2)
                for result, sql in zip(results, queries):
                    self.assertEqual(result['status'], 'ok', result)
                    self.assertEqual(result['live_order_read'], 'failed')
                    self.assertEqual(result['buyer_source'], 'six-hour warehouse order view')
                    self.assertEqual(result['buyer_availability'], 'warehouse history; freshness limited')
                    self.assertIn('last six hours', self.text(result['scope']))
                    self.assertIn('eg_orders_warehouse', sql)
                self.assertNotIn('synthetic-private', str(results) + str(box.execution_log))

    def test_other_day_uses_warehouse_without_shopify_and_preserves_availability(self) -> None:
        queries: list[str] = []
        def http(url: str, body: Mapping[str, object] | None = None,
                 headers: Mapping[str, str] | None = None, form: bool = False) -> "JSON":
            _ = headers, form
            self.assertIn('posthog.com', url)
            queries.append(self.text(self.mapping(self.mapping(body)['query'])['query']))
            return {'columns': ['label', 'people', 'buyers', 'total_people', 'total_buyers'], 'results': []}
        box = LiveToolbox(env=dict.fromkeys(LiveToolbox.REQUIRED_ENV, 'synthetic'), http=http,
                          packet=packet.build('oct15-cvr-high'))
        for day, availability in (('14', 'unavailable before Sep 15; zeros are not zero sales'),
                                  ('15', 'partial defect day'), ('16', 'warehouse history; freshness limited')):
            window = {'start': f'2026-09-{day}T14:00:00-07:00', 'end': f'2026-09-{day}T17:00:00-07:00'}
            result = box.call('posthog_breakdown', {'window': window, 'dimension': 'utm_campaign'})
            self.assertEqual(result['status'], 'ok', result)
            self.assertEqual(result['live_order_read'], 'not_attempted')
            self.assertEqual(result['buyer_source'], 'six-hour warehouse order view')
            self.assertEqual(result['buyer_availability'], availability)
            self.assertIn('eg_orders_warehouse', queries[-1])

    def test_shopify_http_deadline_never_exceeds_ninety_seconds_or_investigation(self) -> None:
        from monitor.http import HTTP
        for deadline, expected in ((500, 190), (105, 105)):
            with self.subTest(deadline=deadline), patch.dict(_TOKENS, {}, clear=True):
                seen: list[float] = []
                def request(client: HTTP, *args: object, **kwargs: object) -> "JSON":
                    _ = args, kwargs
                    seen.append(client.deadline)
                    return None  # Failed token response; then empty PostHog result.
                box = LiveToolbox(env=dict.fromkeys(LiveToolbox.REQUIRED_ENV, 'synthetic'),
                                  http=HTTP(), packet=packet.build('oct15-cvr-high'), deadline=deadline)
                with patch('time.monotonic', return_value=100), patch.object(HTTP, '__call__', request):
                    _ = box.call('posthog_breakdown', {'window': WINDOW, 'dimension': 'utm_campaign'})
                self.assertEqual(seen, [expected, deadline])

    def test_recorded_breakdowns_contain_aggregates_and_no_order_identifiers(self) -> None:
        from contextlib import redirect_stdout
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import io
        from investigator import record
        def http(url: str, body: Mapping[str, object] | None = None,
                 headers: Mapping[str, str] | None = None, form: bool = False) -> "JSON":
            _ = body, headers, form
            if url.endswith('/access_token'):
                return {'access_token': 'synthetic', 'expires_in': 3600}
            if 'myshopify.com' in url:
                return {'data': {'orders': connection([order(createdAt='2026-10-15T23:00:00Z')])}}
            return {'columns': ['label', 'people', 'buyers', 'total_people', 'total_buyers'], 'results': []}
        box = LiveToolbox(env=dict.fromkeys(LiveToolbox.REQUIRED_ENV, 'synthetic'), http=http,
                          packet=packet.build('oct15-cvr-high'))
        with TemporaryDirectory() as tmp, patch.dict(_TOKENS, {}, clear=True), \
                patch.object(record, 'PACKAGE', Path(tmp)), patch.object(record, 'LiveToolbox', return_value=box), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(record.record('oct15-cvr-high', ['posthog_breakdown']), 0)
            saved = (Path(tmp) / 'fixtures/oct15-cvr-high/posthog_breakdown.json').read_text()
            self.assertIn('live Shopify orders (same read as the monitor)', saved)
            self.assertNotIn('100000000001', saved + str(box.execution_log) + output.getvalue())

    def test_live_linkage_caveats_survive_before_and_on_sep15(self) -> None:
        for day, caveat in (('14', 'unavailable before Sep 15; zeros are not zero sales'),
                            ('15', 'partial defect day')):
            with self.subTest(day=day), patch.dict(_TOKENS, {}, clear=True):
                window = {'start': f'2026-09-{day}T14:00:00-07:00', 'end': f'2026-09-{day}T17:00:00-07:00'}
                context = {'time': f'2026-09-{day}T17:05:00-07:00', 'windows': {'default': window}}
                def http(url: str, body: Mapping[str, object] | None = None,
                         headers: Mapping[str, str] | None = None, form: bool = False) -> "JSON":
                    _ = body, headers, form
                    if url.endswith('/access_token'):
                        return {'access_token': 'synthetic', 'expires_in': 3600}
                    if 'myshopify.com' in url:
                        return {'data': {'orders': connection([])}}
                    return {'columns': ['label', 'people', 'buyers', 'total_people', 'total_buyers'], 'results': []}
                result = LiveToolbox(env=dict.fromkeys(LiveToolbox.REQUIRED_ENV, 'synthetic'), http=http,
                                     packet=context).call('posthog_breakdown', {'window': window, 'dimension': 'utm_campaign'})
                self.assertEqual(result['status'], 'ok', result)
                self.assertEqual(result['live_order_read'], 'ok')
                self.assertEqual(result['buyer_source'], 'live Shopify orders (same read as the monitor)')
                self.assertEqual(result['buyer_availability'], caveat)

    def test_python_cleans_source_labels_even_if_query_returns_unclean_text(self) -> None:
        for dimension in ('utm_campaign', 'utm_source_medium', 'utm_content'):
            with self.subTest(dimension=dimension):
                def http(url: str, body: Mapping[str, object] | None = None,
                         headers: Mapping[str, str] | None = None, form: bool = False) -> "JSON":
                    _ = url, body, headers, form
                    return {'columns': ['label', 'people', 'buyers', 'total_people', 'total_buyers'],
                            'results': [['  Fl\u200bip\t\n\x00 Game\u202e  ', 5, 1, 15, 2],
                                        ['\t\x00\u200b', 5, 0, 15, 2], ['é' * 121, 5, 1, 15, 2]]}
                result = LiveToolbox(env=dict.fromkeys(LiveToolbox.REQUIRED_ENV, 'synthetic'), http=http).call(
                    'posthog_breakdown', {'window': WINDOW, 'dimension': dimension})
                self.assertEqual(result['status'], 'ok', result)
                self.assertEqual(result['rows'], [['Flip Game', 5, 1], ['(none)', 5, 0], ['é' * 120, 5, 1]])
                self.assertEqual(result['totals'], {'people': 15, 'buyers': 2})

    def test_later_cutoff_falls_back_without_refreshing_cached_day(self) -> None:
        now = [datetime.fromisoformat('2026-10-15T17:06:00-07:00')]
        class AtAlert(datetime):
            @classmethod
            @override
            def now(cls, tz: tzinfo | None = None) -> datetime:
                return now[0].astimezone(tz)
        reads: list[object] = []
        queries: list[str] = []
        def http(url: str, body: Mapping[str, object] | None = None,
                 headers: Mapping[str, str] | None = None, form: bool = False) -> "JSON":
            _ = headers, form
            if url.endswith('/access_token'):
                return {'access_token': 'synthetic', 'expires_in': 3600}
            if 'myshopify.com' in url:
                reads.append(self.mapping(body)['variables'])
                return {'data': {'orders': connection([])}}
            queries.append(self.text(self.mapping(self.mapping(body)['query'])['query']))
            return {'columns': ['label', 'people', 'buyers', 'total_people', 'total_buyers'], 'results': []}
        with patch('investigator.live.datetime', AtAlert), patch('monitor.shopify.datetime', AtAlert), \
                patch.dict(_TOKENS, {}, clear=True):
            box = LiveToolbox(env=dict.fromkeys(LiveToolbox.REQUIRED_ENV, 'synthetic'), http=http,
                              packet=packet.build('oct15-cvr-high'))
            first = box.call('posthog_breakdown', {'window': WINDOW, 'dimension': 'utm_campaign'})
            now[0] = datetime.fromisoformat('2026-10-15T18:10:00-07:00')
            later = box.call('posthog_breakdown', {'window': {**WINDOW, 'end': '2026-10-15T18:00:00-07:00'},
                                                  'dimension': 'landing_page'})
            one_second_later = box.call('posthog_breakdown', {'window': {**WINDOW, 'end': '2026-10-15T17:06:01-07:00'},
                                                             'dimension': 'country'})
            midnight_uncovered = box.call('posthog_breakdown', {'window': {**WINDOW, 'end': '2026-10-16T00:00:00-07:00'},
                                                               'dimension': 'country'})
        self.assertEqual(len(reads), 1)
        for uncovered in (one_second_later, midnight_uncovered):
            self.assertEqual(uncovered['buyer_source'], 'six-hour warehouse order view')
            self.assertIn('after the cached live order read cutoff', self.text(uncovered['scope']))
        self.assertEqual(first['buyer_source'], 'live Shopify orders (same read as the monitor)')
        self.assertEqual(first['buyer_availability'], 'current as of order_read_at')
        self.assertEqual(first['order_read_at'], '2026-10-15T17:06:00-07:00')
        self.assertEqual(first['order_read_cutoff'], '2026-10-15T17:06:00-07:00')
        self.assertIn('order read at 2026-10-15T17:06:00-07:00', self.text(first['scope']))
        self.assertEqual(later['status'], 'ok', later)
        self.assertEqual(later['buyer_source'], 'six-hour warehouse order view')
        self.assertEqual(later['live_order_read'], 'ok')
        self.assertEqual(later['buyer_availability'], 'warehouse history; freshness limited')
        self.assertEqual(later['order_read_at'], first['order_read_at'])
        self.assertEqual(later['order_read_cutoff'], first['order_read_cutoff'])
        self.assertIn('after the cached live order read cutoff', self.text(later['scope']))
        self.assertIn('last six hours', self.text(later['scope']))
        self.assertIn('eg_orders_warehouse', queries[1])

    def test_midnight_ending_window_counts_early_order_live_and_labels_final_second(self) -> None:
        queries: list[str] = []
        searches: list[object] = []
        window = {'start': '2026-10-15T00:00:00-07:00', 'end': '2026-10-16T00:00:00-07:00'}
        context = {'time': '2026-10-15T17:05:00-07:00', 'windows': {'default': WINDOW}}
        def http(url: str, body: Mapping[str, object] | None = None,
                 headers: Mapping[str, str] | None = None, form: bool = False) -> "JSON":
            _ = headers, form
            if url.endswith('/access_token'):
                return {'access_token': 'synthetic', 'expires_in': 3600}
            if 'myshopify.com' in url:
                searches.append(self.mapping(body)['variables'])
                return {'data': {'orders': connection([order(createdAt='2026-10-15T08:00:00Z'),
                    order(legacyResourceId='100000000099', createdAt='2026-10-16T06:59:59Z')])}}
            queries.append(self.text(self.mapping(self.mapping(body)['query'])['query']))
            return {'columns': ['label', 'people', 'buyers', 'total_people', 'total_buyers'],
                    'results': [['campaign', 5, 1, 5, 1]]}
        with patch.dict(_TOKENS, {}, clear=True):
            box = LiveToolbox(env=dict.fromkeys(LiveToolbox.REQUIRED_ENV, 'synthetic'), http=http, packet=context)
            midnight = box.call('posthog_breakdown', {'window': window, 'dimension': 'utm_campaign'})
            covered = box.call('posthog_breakdown', {'window': {**window, 'end': '2026-10-15T23:59:59-07:00'},
                                                    'dimension': 'utm_campaign'})
        self.assertIn("created_at:>='2026-10-15T04:00:00Z' created_at:<'2026-10-16T06:59:59Z'", str(searches[0]))
        self.assertEqual(len(searches), 1)
        self.assertEqual(midnight['status'], 'ok', midnight)
        self.assertEqual(midnight['buyer_source'], 'live Shopify orders (same read as the monitor)')
        self.assertEqual(midnight['live_order_read'], 'ok')
        self.assertIn("Orders created in the day's final second are not counted.", self.text(midnight['scope']))
        self.assertIn("tuple('100000000001', 1792051200, 'website')", queries[0])
        self.assertNotIn('100000000099', queries[0])
        self.assertNotIn('eg_orders_warehouse', queries[0])
        self.assertNotIn("day's final second", self.text(covered['scope']))
        self.assertEqual(midnight['totals'], {'people': 5, 'buyers': 1})
        self.assertEqual(covered['buyer_source'], 'live Shopify orders (same read as the monitor)')
        self.assertIn("tuple('100000000001', 1792051200, 'website')", queries[1])
        self.assertEqual(covered['totals'], {'people': 5, 'buyers': 1})
        self.assertIn("timestamp >= toDateTime('2026-10-15 07:00:00') AND timestamp < toDateTime('2026-10-16 07:00:00')", queries[0])

    def test_exact_live_breakdown_sql_with_synthetic_order_list(self) -> None:
        queries: list[str] = []
        def http(url: str, body: Mapping[str, object] | None = None,
                 headers: Mapping[str, str] | None = None, form: bool = False) -> "JSON":
            _ = headers, form
            if url.endswith('/access_token'):
                return {'access_token': 'synthetic', 'expires_in': 3600}
            if 'myshopify.com' in url:
                return {'data': {'orders': connection([
                    order(createdAt='2026-10-15T08:00:00Z'),
                    order(legacyResourceId='100000000002', createdAt='2026-10-16T00:00:00Z'),
                    order(legacyResourceId='100000000003', createdAt='2026-10-16T00:05:00Z')])}}
            queries.append(self.text(self.mapping(self.mapping(body)['query'])['query']))
            return {'columns': ['label', 'people', 'buyers', 'total_people', 'total_buyers'], 'results': []}
        with patch.dict(_TOKENS, {}, clear=True):
            box = LiveToolbox(env=dict.fromkeys(LiveToolbox.REQUIRED_ENV, 'synthetic'), http=http,
                              packet=packet.build('oct15-cvr-high'))
            result = box.call('posthog_breakdown', {'window': WINDOW, 'dimension': 'utm_content'})
        self.assertEqual(result['buyer_source'], 'live Shopify orders (same read as the monitor)')
        self.assertNotIn('eg_orders_warehouse', queries[0])
        self.assertIn("tuple('100000000001', 1792051200, 'website')", queries[0])
        self.assertIn("tuple('100000000002', 1792108800, 'website')", queries[0])
        self.assertNotIn("tuple('100000000003',", queries[0])
        self.assertEqual(queries[0] + '\n', (Path(__file__).parent / 'fixtures/investigator-breakdown-live.hogql').read_text())

    def test_previous_day_live_eligibility_uses_packet_time_and_three_hour_boundary(self) -> None:
        window = {'start': '2026-10-15T21:00:00-07:00', 'end': '2026-10-16T00:00:00-07:00'}
        for packet_time, eligible in (('2026-10-16T00:05:00-07:00', True),
                                      ('2026-10-16T03:00:00-07:00', True),
                                      ('2026-10-16T03:00:01-07:00', False),
                                      ('2026-10-17T00:05:00-07:00', False)):
            with self.subTest(packet_time=packet_time), patch.dict(_TOKENS, {}, clear=True):
                searches: list[object] = []
                queries: list[str] = []
                def http(url: str, body: Mapping[str, object] | None = None,
                         headers: Mapping[str, str] | None = None, form: bool = False) -> "JSON":
                    _ = headers, form
                    if url.endswith('/access_token'):
                        return {'access_token': 'synthetic', 'expires_in': 3600}
                    if 'myshopify.com' in url:
                        searches.append(self.mapping(body)['variables'])
                        return {'data': {'orders': connection([order(createdAt='2026-10-16T05:00:00Z')])}}
                    queries.append(self.text(self.mapping(self.mapping(body)['query'])['query']))
                    return {'columns': ['label', 'people', 'buyers', 'total_people', 'total_buyers'],
                            'results': [['campaign', 5, 1, 5, 1]]}
                box = LiveToolbox(env=dict.fromkeys(LiveToolbox.REQUIRED_ENV, 'synthetic'), http=http,
                                  packet={'time': packet_time, 'windows': {'default': window}})
                result = box.call('posthog_breakdown', {'window': window, 'dimension': 'utm_campaign'})
                self.assertEqual(result['status'], 'ok', result)
                self.assertEqual(len(searches), 1 if eligible else 0)
                self.assertEqual(result['live_order_read'], 'ok' if eligible else 'not_attempted')
                self.assertEqual(result['buyer_source'], 'live Shopify orders (same read as the monitor)' if eligible
                                 else 'six-hour warehouse order view')
                self.assertEqual(result['observed_at'], window['end'])
                if eligible:
                    self.assertIn("tuple('100000000001', 1792126800, 'website')", queries[0])
                    self.assertNotIn('eg_orders_warehouse', queries[0])
                    self.assertIn("day's final second", self.text(result['scope']))
                    self.assertEqual(result['totals'], {'people': 5, 'buyers': 1})
                else:
                    self.assertIn('eg_orders_warehouse', queries[0])

    def test_two_day_reads_charge_read_time_and_cache_budget_failure(self) -> None:
        from monitor.http import HTTP
        previous = {'start': '2026-10-15T21:00:00-07:00', 'end': '2026-10-16T00:00:00-07:00'}
        current = {'start': '2026-10-16T00:00:00-07:00', 'end': '2026-10-16T00:01:00-07:00'}
        for scenario, first_seconds, second_seconds, deadline, expected, first_ok, second_ok in (
                ('model pause', 5, 5, 500, [190, 340], True, True),
                ('remainder', 80, 5, 500, [190, 340], True, True),
                ('five-second floor', 85, 4, 500, [190, 340], True, True),
                ('below floor', 86, 0, 500, [190], True, False),
                ('exhausted', 90, 0, 500, [190], False, False),
                ('investigation cap', 5, 4, 260, [190, 260], True, True),
                ('investigation below floor', 5, 0, 258, [190], True, False),
                ('remaining budget timeout', 80, 10, 500, [190, 340], True, False),
                ('failed read charged', 80, 5, 500, [190, 340], False, True)):
            with self.subTest(scenario=scenario), patch.dict(_TOKENS, {}, clear=True):
                clock = [100.0]
                deadlines: list[float] = []
                def http(client: HTTP, url: str, body: Mapping[str, object] | None = None,
                         headers: Mapping[str, str] | None = None, form: bool = False) -> "JSON":
                    _ = body, headers, form
                    if url.endswith('/access_token'):
                        clock[0] += 1  # Authentication also consumes read time.
                        return {'access_token': 'synthetic', 'expires_in': 3600}
                    if 'myshopify.com' in url:
                        deadlines.append(client.deadline)
                        clock[0] += first_seconds - 1 if len(deadlines) == 1 else second_seconds
                        if scenario == 'failed read charged' and len(deadlines) == 1:
                            return None
                        return {'data': {'orders': connection([])}}
                    return {'columns': ['label', 'people', 'buyers', 'total_people', 'total_buyers'], 'results': []}
                box = LiveToolbox(env=dict.fromkeys(LiveToolbox.REQUIRED_ENV, 'synthetic'), http=HTTP(), deadline=deadline,
                                  packet={'time': '2026-10-16T00:05:00-07:00', 'windows': {'default': previous}})
                with patch('time.monotonic', side_effect=lambda: clock[0]), patch.object(HTTP, '__call__', http):
                    first = box.call('posthog_breakdown', {'window': previous, 'dimension': 'utm_campaign'})
                    clock[0] += 150  # Model round trip: no Shopify time is spent.
                    second = box.call('posthog_breakdown', {'window': current, 'dimension': 'utm_campaign'})
                    repeated = box.call('posthog_breakdown', {'window': current, 'dimension': 'country'})
                    repeated_first = box.call('posthog_breakdown', {'window': previous, 'dimension': 'country'})
                self.assertEqual(deadlines, expected)
                for result, ok in ((first, first_ok), (repeated_first, first_ok), (second, second_ok), (repeated, second_ok)):
                    self.assertEqual(result['status'], 'ok', result)
                    self.assertEqual(result['live_order_read'], 'ok' if ok else 'failed')
                    self.assertEqual(result['buyer_source'], 'live Shopify orders (same read as the monitor)' if ok
                                     else 'six-hour warehouse order view')
                for result in (second, repeated):
                    if len(expected) == 1:
                        self.assertIn('live order read was skipped because less than five seconds remained', self.text(result['scope']))
                        self.assertIn('(live_order_read: failed)', self.text(result['scope']))
                        self.assertIsNone(result['order_read_at'])
                        self.assertEqual(result['buyer_availability'], 'warehouse history; freshness limited')
                    else:
                        self.assertNotIn('read was skipped', self.text(result['scope']))
