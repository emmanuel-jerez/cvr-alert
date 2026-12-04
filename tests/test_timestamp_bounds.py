"""Regression coverage for PostHog's computed timestamp-bound overflow."""
from datetime import datetime
from collections.abc import Mapping
from typing import TYPE_CHECKING, override
import re
import unittest

from monitor.decode import loads
from monitor.offline import no_network
from monitor.queries import render
from investigator.packet import build
from investigator.tools import DIMENSIONS, METRICS, LiveToolbox
from test_investigator_live_parity import ENV, WINDOW, capture, connection, order
from golden_support import array_value, object_value, string_value

if TYPE_CHECKING:
    from investigator.tool_support import ToolArguments
    from monitor.narrowing import JSON


class TimestampBounds(unittest.TestCase):
    @override
    def setUp(self) -> None:
        _ = self.enterContext(no_network())

    def test_ingestion_base_scan_uses_utc_literals(self) -> None:
        # Lookbacks subtract elapsed UTC time, including across the DST folds.
        for cutoff, end, lag_start, created_start in (
            (1790728200, '2026-09-30 00:30:00', '2026-09-27 07:00:00', '2026-09-29 06:00:00'),
            (int(datetime.fromisoformat('2026-11-02T17:30:00-08:00').timestamp()),
             '2026-11-03 01:30:00', '2026-10-31 08:00:00', '2026-11-02 07:00:00'),
            (int(datetime.fromisoformat('2026-03-09T17:30:00-07:00').timestamp()),
             '2026-03-10 00:30:00', '2026-03-07 07:00:00', '2026-03-09 06:00:00'),
        ):
            with self.subTest(cutoff=cutoff):
                sql = render('ingestion', cutoff, None)['query']
                base = sql.split('), observed AS (')[0]
                self.assertIn(f"timestamp >= toDateTime('{lag_start}')", base)
                self.assertIn(f"timestamp < toDateTime('{end}')", base)
                self.assertIn(f"created_at >= toDateTime('{created_start}')", base)
                self.assertIn(f"created_at < toDateTime('{end}')", base)
                self.assertNotIn('- INTERVAL', base)
                self.assertNotIn('fromUnixTimestamp(', base)
                self.assertIn('WHERE timestamp < fromUnixTimestamp(g)', sql)

    def test_investigator_base_scans_use_utc_literals(self) -> None:
        queries: list[str] = []

        def http(url: str, body: Mapping[str, object] | None = None,
                 headers: Mapping[str, str] | None = None, form: bool = False,
                 **kwargs: object) -> "JSON":
            _ = url, headers, form, kwargs
            sql = string_value(object_value(object_value(body)['query'])['query'])
            queries.append(sql)
            columns = (['label', 'people', 'buyers', 'total_people', 'total_buyers'] if 'total_people' in sql
                       else ['title', 'occurrences'] if 'AS occurrences' in sql else ['hour', 'value'])
            return {'columns': list(columns), 'results': []}

        box = LiveToolbox(env={key: 'synthetic' for key in LiveToolbox.REQUIRED_ENV}, http=http)
        # Fractional inputs retain the previous epoch conversion's second precision.
        window = {'start': '2026-09-29T17:00:00.999-07:00', 'end': '2026-09-29T20:30:00.999-07:00'}
        calls = [('posthog_series', {'metric': metric}) for metric in METRICS]
        calls += [('posthog_errors', {})]
        calls += [('posthog_breakdown', {'dimension': dim}) for dim in DIMENSIONS]
        for name, args in calls:
            with self.subTest(name=name, args=args):
                result = box.call(name, {**args, 'window': window})
                self.assertEqual(result['status'], 'ok')
                sql = queries[-1]
                self.assert_event_scans_bounded(sql)
                if args.get('dimension') == 'new_vs_returning':
                    base = sql.split("person IN (SELECT person_id FROM events")[1].split("), 'returning'", 1)[0]
                    self.assertIn("timestamp >= toDateTime('2026-08-31 00:00:00')", base)
                    self.assertIn("Returning means the person viewed one of the six monitored pages in the 30 days before the window start.", str(result['scope']))
                    self.assertIn("AND timestamp < toDateTime('2026-09-30 00:00:00')", sql)
                    self.assertNotRegex(sql, r'timestamp\s*[<>]=?\s*fromUnixTimestamp\(\d')
                elif name != 'posthog_breakdown':
                    base = sql.split('FROM events')[-1]
                    self.assertIn("timestamp >= toDateTime('2026-09-30 00:00:00')", base)
                    self.assertIn("timestamp < toDateTime('2026-09-30 03:30:00')", base)
                else:
                    base = sql.split('FROM events')[-1].split('\n  ),', 1)[0]
                self.assertNotIn('- INTERVAL', base)
                self.assertNotIn('fromUnixTimestamp(', base)
                if name == 'posthog_series':
                    self.assertIn("created_at < toDateTime('2026-09-30 03:30:00')", base)

    def test_live_buyer_breakdown_event_scans_remain_bounded(self) -> None:
        queries: list[str] = []
        def http(url: str, body: Mapping[str, object] | None = None,
                 headers: Mapping[str, str] | None = None, form: bool = False) -> "JSON":
            _ = headers, form
            if url.endswith('/access_token'):
                return {'access_token': 'synthetic', 'expires_in': 3600}
            if 'myshopify.com' in url:
                return {'data': {'orders': connection([])}}
            sql = string_value(object_value(object_value(body)['query'])['query'])
            queries.append(sql)
            return {'columns': ['label', 'people', 'buyers', 'total_people', 'total_buyers'], 'results': []}
        context = build('oct15-cvr-high')
        box = LiveToolbox(env=ENV, http=http, packet=context)
        for dimension in DIMENSIONS:
            with self.subTest(dimension=dimension):
                result = box.call('posthog_breakdown', {'window': context['windows']['default'], 'dimension': dimension})
                self.assertEqual(result['status'], 'ok', result)
                self.assertEqual(result['live_order_read'], 'ok')
                self.assertNotIn('eg_orders_warehouse', queries[-1])
                self.assert_event_scans_bounded(queries[-1])

    def assert_event_scans_bounded(self, sql: str) -> None:
        # Keep query scopes and aliases separate: one bounded table must not
        # conceal an unbounded join or subquery, even when aliases are reused.
        identifier = r'(?:[A-Za-z_]\w*|`[^`]+`|"[^"]+")'
        clauses = r'SELECT|FROM|WHERE|ON|GROUP|ORDER|HAVING|LIMIT|UNION|JOIN|LEFT|RIGHT|INNER|OUTER|FULL|CROSS|AS'
        tokens = re.finditer(
            r"--[^\n]*|/\*[\s\S]*?\*/|'(?:\\.|''|[^'\\])*'|[()]|"
            + rf'(?P<source>\bFROM|\bJOIN|,)\s+(?P<table>{identifier}(?:\s*\.\s*{identifier})*)'
            + rf'(?:\s+(?:AS\s+)?(?P<alias>(?!(?:{clauses})\b){identifier}))?|'
            + rf'(?P<bound>(?<![\w.])(?:(?P<qualifier>{identifier})\s*\.\s*)?'
            + r"timestamp\s*(?:>=|<)\s*toDateTime\('\d{4}-\d\d-\d\d \d\d:\d\d:\d\d'\))|"
            + rf'(?P<clause>\b(?:{clauses})\b)', sql, re.IGNORECASE)
        depth = 0
        # Each scope owns its aliases and literal predicates; scans share these
        # lists until the whole query scope has been collected.
        active: dict[int, tuple[list[str], list[tuple[str, str]]]] = {}
        from_list: set[int] = set()
        scans: list[tuple[str, list[str], list[tuple[str, str]]]] = []
        for match in tokens:
            token = match.group()
            if token == '(':
                depth += 1
            elif token == ')':
                _ = active.pop(depth, None)
                from_list.discard(depth)
                depth -= 1
            elif (source := match.group('source')) is not None:
                if source == ',' and depth not in from_list:
                    continue
                from_list.add(depth)
                parts = [part.group() for part in re.finditer(identifier, match.group('table'))]
                table = parts[-1].strip('`"').lower()
                if table == 'events':
                    alias = (match.group('alias') or table).strip('`"').lower()
                    aliases, bounds = active.setdefault(depth, ([], []))
                    aliases.append(alias)
                    scans.append((alias, aliases, bounds))
            elif (bound := match.group('bound')) is not None and depth in active:
                qualifier = (match.group('qualifier') or '').strip('`"').lower()
                active[depth][1].append((qualifier, bound))
            elif (clause := match.group('clause')) is not None:
                from_list.discard(depth)
                if clause.upper() in ('SELECT', 'UNION'):
                    _ = active.pop(depth, None)
        self.assertTrue(scans, sql)
        for number, (alias, aliases, bounds) in enumerate(scans):
            with self.subTest(scan=number):
                text = ' '.join(bound for qualifier, bound in bounds
                                if qualifier == alias or not qualifier and len(aliases) == 1)
                self.assertRegex(text, r"timestamp >= toDateTime\('\d{4}-\d\d-\d\d \d\d:\d\d:\d\d'\)")
                self.assertRegex(text, r"timestamp < toDateTime\('\d{4}-\d\d-\d\d \d\d:\d\d:\d\d'\)")

    def test_order_purchase_match_scan_uses_utc_literals(self) -> None:
        outcome = capture('order_reconciliation', {'window': WINDOW, 'dimension': 'checkout_surface'},
                          [{'columns': ['oid', 'device'], 'results': []}],
                          pages=[{'orders': connection([order()])}], env=ENV)
        requests = array_value(outcome['requests'])
        # The capture's last request is the purchase-match HogQL HTTP request.
        request = object_value(array_value(loads(string_value(requests[-1])))[1])
        sql = string_value(object_value(request['query'])['query'])
        self.assert_event_scans_bounded(sql)
        self.assertIn("timestamp >= toDateTime('2026-09-22 17:00:00')", sql)
        self.assertIn("timestamp < toDateTime('2026-09-22 20:00:00')", sql)
        self.assertNotIn('- INTERVAL', sql)
        self.assertNotIn('fromUnixTimestamp(', sql)

    def test_entry_page_scan_uses_literal_bounds_for_current_and_comparisons(self) -> None:
        for tool, split in (('posthog_entry_pages', None),
                            ('posthog_entry_sources', 'campaign'), ('posthog_entry_sources', 'ad')):
            with self.subTest(tool=tool, split=split):
                self.check_entry_bounds(tool, split)

    def check_entry_bounds(self, tool: str, split: str | None) -> None:
        args: "ToolArguments" = {'window': WINDOW}
        if split is not None:
            args['split'] = split
        outcome = capture(tool, args, [{
            'columns': ['entry_page', 'all_monitored', 'any_monitored', 'current_people', 'current_reached_monitored', 'current_buyers',
                        'day_ago_people', 'day_ago_reached_monitored', 'day_ago_buyers',
                        'week_ago_people', 'week_ago_reached_monitored', 'week_ago_buyers',
                        *(['source'] if split is not None else [])],
            'results': [],
        }])
        self.assertIn('result_bytes', outcome)
        request = array_value(loads(string_value(array_value(outcome['requests'])[-1])))
        sql = string_value(object_value(object_value(request[1])['query'])['query'])
        self.assert_event_scans_bounded(sql)
        pruning = "AND ((timestamp >= toDateTime('2026-09-22 17:00:00') AND timestamp < toDateTime('2026-09-22 20:00:00'))" + \
                  " OR (timestamp >= toDateTime('2026-09-21 17:00:00') AND timestamp < toDateTime('2026-09-21 20:00:00'))" + \
                  " OR (timestamp >= toDateTime('2026-09-15 17:00:00') AND timestamp < toDateTime('2026-09-15 20:00:00')))"
        self.assertIn(pruning, sql)
        self.assertLess(sql.index(pruning), sql.index("(w.1 = 'current'"))
        for day in ('22', '21', '15'):
            self.assertIn(f"timestamp >= toDateTime('2026-09-{day} 17:00:00')", sql)
            self.assertIn(f"timestamp < toDateTime('2026-09-{day} 20:00:00')", sql)

    def test_investigator_ingestion_scan_is_bounded(self) -> None:
        outcome = capture('posthog_ingestion', {'window': WINDOW}, [{
            'columns': ['tick', 'pageview_deliveries', 'pageview_median_lag_seconds',
                        'purchase_deliveries', 'purchase_median_lag_seconds',
                        'cart_deliveries', 'cart_median_lag_seconds'],
            'results': [[1790107200, 5, 2, 6, 3, 7, 4]],
        }])
        self.assertIn('result_bytes', outcome)
        request = array_value(loads(string_value(array_value(outcome['requests'])[-1])))
        self.assert_event_scans_bounded(string_value(object_value(object_value(request[1])['query'])['query']))

    def test_returning_lookback_uses_elapsed_utc_days_across_dst(self) -> None:
        for start, end, lower, upper in (
            ('2026-11-02T10:00:00.999-08:00', '2026-11-02T13:00:00-08:00',
             '2026-10-03 18:00:00', '2026-11-02 18:00:00'),
            ('2026-03-09T10:00:00.999-07:00', '2026-03-09T13:00:00-07:00',
             '2026-02-07 17:00:00', '2026-03-09 17:00:00'),
        ):
            with self.subTest(start=start):
                outcome = capture('posthog_breakdown', {'window': {'start': start, 'end': end},
                                                       'dimension': 'new_vs_returning'},
                                  [{'columns': ['label', 'people', 'buyers', 'total_people', 'total_buyers'],
                                    'results': []}])
                self.assertIn('result_bytes', outcome)
                request = array_value(loads(string_value(array_value(outcome['requests'])[-1])))
                sql = string_value(object_value(object_value(request[1])['query'])['query'])
                scan = sql.split('person IN (SELECT person_id FROM events')[1].split(
                    "), 'returning'", 1)[0]
                self.assertIn(f"timestamp >= toDateTime('{lower}')", scan)
                self.assertIn(f"timestamp < toDateTime('{upper}')", scan)
                self.assert_event_scans_bounded(sql)

    def test_bounds_guard_checks_each_from_and_join_table_reference(self) -> None:
        lower = "timestamp >= toDateTime('2026-09-22 17:00:00')"
        upper = "timestamp < toDateTime('2026-09-22 20:00:00')"
        first = f'e.{lower} AND e.{upper}'
        second = f'j.{lower} AND j.{upper}'
        for reference in ('events', '`events`', '"events"', 'analytics.events'):
            with self.subTest(reference=reference):
                self.assert_event_scans_bounded(
                    f'SELECT count() FROM people p JOIN {reference} AS j ON p.id = j.person_id WHERE {second}')
                self.assert_event_scans_bounded(
                    f'SELECT count() FROM {reference} AS e JOIN events j ON e.person_id = j.person_id '
                    + f'WHERE {first} AND {second}')
                self.assert_event_scans_bounded(
                    f'SELECT count() FROM {reference} AS e, events j WHERE {first} AND {second}')
        bounded = f'SELECT count() FROM events e WHERE {first}'
        # A separate TestCase lets assertion failures escape its subTest context.
        probe = TimestampBounds()
        for sql in (
            f'SELECT count() FROM events e JOIN events j ON e.person_id = j.person_id WHERE {first}',
            f'SELECT count() FROM events e, events j WHERE {first}',
            f'SELECT count() FROM ({bounded}) e JOIN events j ON true WHERE j.{upper}',
            f'SELECT count() FROM events e WHERE {first} AND person_id IN '
            + f'(SELECT person_id FROM events j WHERE j.{upper})',
        ):
            with self.subTest(sql=sql), self.assertRaises(AssertionError):
                probe.assert_event_scans_bounded(sql)
