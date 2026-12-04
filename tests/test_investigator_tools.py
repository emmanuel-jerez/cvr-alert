"""Offline aggregate reconciliation and compact monitor history contracts."""
import copy
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from typing import TYPE_CHECKING, TypedDict, override
from unittest.mock import patch

from investigator import packet, record
from investigator.live import ORDER_QUERY, fmt
from investigator.schema import schema_problems
from investigator.tools import ORDER_DIMENSIONS, REGISTRY, FixtureToolbox, LiveToolbox, canonical, catalogue
from monitor.decode import loads
from monitor.narrowing import is_object, is_array
from monitor.http import ReadFailure
from monitor.core.timegrid import PT
from monitor.core.detectors import Measurement, SourceHealth, cvr, traffic, order_outage
from monitor.offline import no_network
from monitor.shopify import LINES, PLACEMENTS, PRODUCTS, NON_WEBSITE
from monitor.store import SQLiteStore

if TYPE_CHECKING:
    from monitor.narrowing import JSON
    from monitor.shopify import Shopify
    from investigator.schema import ObjectSchema
    from investigator.packet import Packet
    from monitor.core.detectors import CvrResult, TrafficResult, MeasurementResult, OrderOutageResult
    from monitor.core.checkpoint_types import MonitorReadResult


class ToolboxOptions(TypedDict, total=False):
    store: SQLiteStore
    namespace: str


WINDOW = dict(start='2026-09-22T10:00:00-07:00', end='2026-09-22T13:00:00-07:00')
ENV = dict.fromkeys(LiveToolbox.REQUIRED_ENV, 'synthetic')
HISTORY_FIELDS = {
    'cvr': 'state severity direction cohort converted rate expected p0 z raw_z relative baseline_days baseline_state numerator_availability reconstructed',
    'traffic': 'state severity direction visitors expected ratio reconstructed',
    'measurement': 'state severity reasons capture_state capture capture_rule capture_bound capture_floor capture_confidence matched_orders_3h orders_3h buyers_3h linkage pageviews_30m pageviews_expected healthy_ticks holds_cvr',
    'order_outage': 'state severity reason cart_people_60m orders_60m',
}


def identity(n: int) -> str:
    # Synthetic identifiers are generated only in memory, never fixture/log output.
    return str(10 ** 12 + n)


def connection(nodes: Sequence[Mapping[str, object]], cursor: str | None = None) -> dict[str, object]:
    return dict(nodes=nodes, pageInfo=dict(hasNextPage=cursor is not None, endCursor=cursor))


def order(n: int, *, placement: int = 0, app_name: str = 'Funnel',
          gateways: Sequence[str] = (), index: int | None = None, ready: bool = True,
          **changes: object) -> dict[str, object]:
    source, app = sorted(PLACEMENTS)[placement]
    value: dict[str, object] = dict(id='gid://shopify/Order/' + identity(n), legacyResourceId=identity(n),
                 createdAt='2026-09-22T18:00:00Z', sourceName=source,
                 app=dict(id='gid://shopify/App/' + app, name=app_name), test=False, tags=[],
                 paymentGatewayNames=list(gateways), customerJourneySummary=(
                     dict(ready=ready, customerOrderIndex=index) if index is not None else None),
                 lineItems=connection([dict(product=dict(legacyResourceId=sorted(PRODUCTS)[0]))]))
    value.update(changes)
    return value


class OfflineTests(unittest.TestCase):
    def mapping(self, value: object) -> Mapping[str, object]:
        if is_object(value):
            return value
        self.fail('expected an object')

    def array(self, value: object) -> Sequence[object]:
        if is_array(value):
            return value
        self.fail('expected an array')

    def rows(self, value: object) -> list[Mapping[str, object]]:
        return [self.mapping(row) for row in self.array(value)]

    def text(self, value: object) -> str:
        if isinstance(value, str):
            return value
        self.fail('expected a string')

    def number(self, value: object) -> int | float:
        if isinstance(value, (int, float)):
            return value
        self.fail('expected a number')

    @override
    def setUp(self) -> None:
        guard = no_network(); guard.__enter__(); self.addCleanup(guard.__exit__, None, None, None)


class OrderReconciliationTests(OfflineTests):
    def __init__(self, methodName: str = 'runTest') -> None:
        super().__init__(methodName)
        self.requests: list[tuple[str, Mapping[str, object]]]
        self.queries: list[str]
        self.box: LiveToolbox

    def read(self, dimension: str, pages: Sequence[object], matches: Sequence["list[JSON]"] = (),
             envelope: "Mapping[str, JSON] | None" = None) -> dict[str, object]:
        self.requests = []
        self.queries = []
        page_iterator = iter(copy.deepcopy(pages))
        def request(api: "Shopify", query: str, variables: Mapping[str, object]) -> object:
            _ = api
            self.requests.append((query, variables))
            return next(page_iterator)
        def http(url: str, body: Mapping[str, object] | None = None,
                 headers: Mapping[str, str] | None = None, form: bool = False) -> "JSON":
            _ = url, headers, form
            self.queries.append(self.text(self.mapping(self.mapping(body)['query'])['query']))
            return {'columns': ['oid', 'device'], 'results': list(matches), **(envelope or {})}
        self.box = LiveToolbox(env=ENV, http=http)
        with patch('investigator.live.Shopify.authenticate'), patch('investigator.live.Shopify.request', request):
            return self.box.call('order_reconciliation', dict(dimension=dimension, window=WINDOW))

    def sample(self) -> "tuple[list[dict[str, object]], list[dict[str, object]], list[list[JSON]]]":
        orders = [order(1, gateways=('visa', 'shop_pay', 'visa'), index=1),
                  order(2, gateways=('visa',), index=3), order(3, placement=1, app_name='Other funnel'),
                  order(4, index=1, ready=False),
                  order(5, app_name='Marketplace', app=dict(id=sorted(NON_WEBSITE)[0], name='Marketplace')),
                  order(6, sourceName='custom', app=None), order(7, test=True),
                  order(8, lineItems=connection([dict(product=None)])),
                  order(9, tags=['Subscription Recurring Order']),
                  order(10, createdAt='2026-09-22T16:59:59Z'), order(11, createdAt='2026-09-22T20:00:00Z')]
        # The second website surface qualifies only after completing its line items.
        extra = orders[2]['lineItems']
        orders[2]['lineItems'] = connection([dict(product=None)], 'lines-next')
        pages: list[dict[str, object]] = [dict(orders=connection(orders[:6], 'orders-next')), dict(order=dict(lineItems=extra)),
                 dict(orders=connection(orders[6:]))]
        return orders, pages, [[identity(1), 'Mobile'], [identity(3), 'Desktop'], [identity(6), 'Tablet']]

    def test_catalogue_strict_enum_and_missing_fixture(self) -> None:
        params: "ObjectSchema" = REGISTRY['order_reconciliation'].parameters
        for detector in ('cvr', 'traffic', 'measurement', 'order_outage'):
            tool = next(t for t in catalogue(detector) if t['name'] == 'order_reconciliation')
            self.assertTrue(tool['strict'])
            params = tool['parameters']
            self.assertFalse(params['additionalProperties'])
            self.assertEqual(params['required'], ['dimension', 'window'])
            self.assertEqual(self.mapping(params['properties']['dimension'])['enum'],
                             ['checkout_surface', 'payment_method', 'device', 'new_vs_returning'])
            self.assertFalse(self.mapping(params['properties']['window'])['additionalProperties'])
        box = FixtureToolbox(packet.PACKAGE / 'fixtures/sep22-meta-surge')
        for dimension in ORDER_DIMENSIONS:
            args = dict(dimension=dimension, window=WINDOW)
            self.assertEqual(schema_problems(args, params), [])
            self.assertEqual(box.call('order_reconciliation', args)['status'], 'not_recorded')
        self.assertEqual(box.call('order_reconciliation', dict(dimension='browser', window=WINDOW))['status'], 'error')

    def test_two_pages_all_dimensions_qualification_and_private_projection(self) -> None:
        expected = {
            'checkout_surface': [('website: Funnel', 1, 2), ('non_website: Marketplace', 0, 1),
                                 ('unclassified: custom', 1, 0), ('website: Other funnel', 1, 0)],
            'payment_method': [('(none)', 1, 1), ('shop_pay + visa', 1, 0), ('visa', 0, 1)],
            'device': [('(no browser event)', 0, 2), ('Desktop', 1, 0), ('Mobile', 1, 0)],
            'new_vs_returning': [('unknown', 1, 1), ('new', 1, 0), ('returning', 0, 1)],
        }
        for dimension in ORDER_DIMENSIONS:
            with self.subTest(dimension=dimension):
                orders, pages, matches = self.sample()
                result = self.read(dimension, pages, matches)
                self.assertEqual(result['status'], 'ok')
                self.assertEqual([(r['label'], r['matched'], r['unmatched']) for r in self.rows(result['rows'])], expected[dimension])
                self.assertEqual(result['totals'], dict(qualifying_website=dict(orders=4, matched=2, unmatched=2),
                                                       all_eye_gel=dict(orders=6, matched=3, unmatched=3)))
                self.assertEqual(result['rows_scope'], 'all Eye Gel orders' if dimension == 'checkout_surface' else
                                 'qualifying website orders')
                self.assertEqual(len(self.queries), 1)
                sql = self.queries[0]
                self.assertIn("event = 'purchase'", sql)
                self.assertIn("timestamp >= toDateTime('" + fmt(datetime.fromisoformat(WINDOW['start'])) + "')", sql)
                self.assertIn("timestamp < toDateTime('" + fmt(datetime.fromisoformat(WINDOW['end'])) + "')", sql)
                self.assertIn('argMax(coalesce(toString(properties.$device_type)', sql)
                self.assertIn('GROUP BY oid LIMIT 5000', sql)
                ids = sql.split(' IN (')[1].split(')')[0].split(', ')
                self.assertTrue(all(s[1:-1].isdecimal() for s in ids))
                self.assertEqual(set(s[1:-1] for s in ids), {identity(n) for n in range(1, 7)})
                self.assertTrue(all(identity(n) not in sql for n in range(7, 12)))
                self.assertEqual(self.requests[0][1], dict(after=None,
                                 query="created_at:>='2026-09-22T17:00:00Z' created_at:<'2026-09-22T20:00:00Z'"))
                self.assertEqual(self.requests[1][0], LINES)
                self.assertEqual(self.requests[2][1]['after'], 'orders-next')
                self.assertNotRegex(ORDER_QUERY, r'\b(customer|email)\b')
                encoded = canonical(result) + canonical(self.box.execution_log)
                self.assertNotIn('legacyResourceId', encoded)
                self.assertTrue(all(self.text(o['legacyResourceId']) not in encoded for o in orders))
                self.assertTrue(all(self.text(self.mapping(o.get('app') or {}).get('id', '(absent)')) not in encoded for o in orders))
                self.assertTrue(all(app not in encoded for _, app in PLACEMENTS))
                self.assertIn('events arriving after the alert may now match', self.text(result['scope']))
                at = datetime.fromisoformat(self.text(result['observed_at']))
                self.assertEqual(at.utcoffset(), at.astimezone(PT).utcoffset())

    def test_zero_qualifying_orders_avoids_posthog(self) -> None:
        for nodes in ([], [order(1, test=True), order(2, tags=['Subscription Recurring Order'])]):
            result = self.read('device', [dict(orders=connection(nodes))])
            self.assertEqual(result['status'], 'ok')
            self.assertEqual(result['rows'], [])
            self.assertEqual(result['totals'], {k: dict(orders=0, matched=0, unmatched=0)
                                               for k in ('qualifying_website', 'all_eye_gel')})
            self.assertEqual(self.queries, [])

    def test_posthog_failure_or_truncation_never_returns_partial_counts(self) -> None:
        pages = [dict(orders=connection([order(1)]))]
        cases: "tuple[tuple[list[list[JSON]], dict[str, JSON]], ...]" = (
            ([], {'has_more': True}), ([], {'error': 'failed'}),
            ([[identity(1), 'Mobile']] * 5000, {}), ([[identity(2), 'Mobile']], {}))
        for matches, envelope in cases:
            result = self.read('device', pages, matches, envelope)
            self.assertEqual(result['status'], 'error')
            self.assertNotIn('totals', result)
            self.assertTrue(all(identity(n) not in canonical(self.box.execution_log) for n in (1, 2)))

    def test_shopify_failure_invalid_id_and_incomplete_pagination(self) -> None:
        for pages in ([dict(orders=connection([order(1)], 'repeat'))] * 2,
                      [dict(orders=dict(nodes=[], pageInfo=dict(hasNextPage=True, endCursor=None)))],
                      [dict(orders=connection([order(1, legacyResourceId='invalid')]))],
                      [dict(orders=connection([order(1, lineItems=connection([], 'repeat'))])),
                       dict(order=dict(lineItems=connection([], 'repeat')))]):
            result = self.read('device', pages)
            self.assertEqual(result['status'], 'error')
            self.assertNotIn('totals', result)
            self.assertEqual(self.queries, [])
        with patch('investigator.live.Shopify.authenticate', side_effect=ReadFailure('private response')):
            result = LiveToolbox(env=ENV).call('order_reconciliation', dict(dimension='device', window=WINDOW))
        self.assertEqual(result['status'], 'error')
        self.assertNotIn('private response', canonical(result))

    def test_more_than_twenty_labels_fold_and_keep_totals(self) -> None:
        orders = [order(n, app_name='Surface ' + str(n)) for n in range(1, 24)]
        result = self.read('checkout_surface', [dict(orders=connection(orders))])
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(len(self.array(result['rows'])), 20)
        self.assertEqual(self.rows(result['rows'])[0], dict(label='(other)', matched=0, unmatched=4))
        self.assertEqual(sum(self.number(r['unmatched']) for r in self.rows(result['rows'])), 23)
        self.assertEqual(self.mapping(result['totals'])['qualifying_website'], dict(orders=23, matched=0, unmatched=23))

    def test_device_remainder_keeps_unmatched_orders_explicit(self) -> None:
        orders = [order(n) for n in range(1, 24)]
        matches: "list[list[JSON]]" = [[identity(n), 'Device ' + str(n)] for n in range(1, 23)]
        result = self.read('device', [dict(orders=connection(orders))], matches)
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(len(self.array(result['rows'])), 20)
        self.assertIn(dict(label='(no browser event)', matched=0, unmatched=1), self.array(result['rows']))
        self.assertIn(dict(label='(other)', matched=4, unmatched=0), self.array(result['rows']))
        self.assertEqual(sum(self.number(r['matched']) for r in self.rows(result['rows'])), 22)


class MonitorRowsTests(OfflineTests):
    def __init__(self, methodName: str = 'runTest') -> None:
        super().__init__(methodName)
        self.store: SQLiteStore
        self.box: LiveToolbox
        self.start: int

    @override
    def setUp(self) -> None:
        super().setUp()
        self.store = SQLiteStore(); self.addCleanup(self.store.close)
        self.box = LiveToolbox(env=ENV, store=self.store, namespace='live:strict')
        self.start = int(datetime.fromisoformat(WINDOW['start']).timestamp())

    def add(self, tick: int | float, detector: str, values: Mapping[str, object],
            namespace: str = 'live:strict') -> None:
        _ = self.store.sql('INSERT INTO run_log VALUES (?,?,?,?)', (namespace, tick, detector, canonical(values)))

    def test_namespace_inclusive_bounds_and_all_detector_projections(self) -> None:
        self.assertEqual(list(REGISTRY['monitor_rows'].parameters['properties']), ['window'])
        for offset in (-1, 0, 10800, 10801):
            self.add(self.start + offset, 'traffic', dict(state='ok', visitors=5, diagnostics={'huge': 'drop'}))
        self.add(self.start, 'traffic', dict(state='ok', visitors=99), 'shadow:strict')
        for i, (detector, fields) in enumerate(HISTORY_FIELDS.items(), 1):
            value: dict[str, object] = {k: 'ok' if k == 'state' else 1 for k in fields.split()}
            value.update(unfiltered={'huge': 'drop'}, ingestion={'huge': 'drop'}, read_failures=['drop'], tick=0)
            if detector == 'measurement':
                value['latency_evidence'] = dict(purchase=dict(state='available', median_lag_seconds=2., deliveries=15))
            self.add(self.start + i * 300, detector, value)
        self.add(self.start + 1800, 'measurement', dict(state='missing_data', reason='missed_cron', holds_cvr=True))
        result = self.box.call('monitor_rows', dict(window=WINDOW))
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['sampling'], 'every check')
        self.assertEqual(result['namespace_kind'], 'live')
        self.assertEqual(len(self.array(result['rows'])), 7)
        self.assertEqual(self.rows(result['rows'])[0]['time'], WINDOW['start'])
        self.assertEqual(self.rows(result['rows'])[-1]['time'], WINDOW['end'])
        for row in self.rows(result['rows'])[1:5]:
            keys = set(HISTORY_FIELDS[self.text(row['detector'])].split())
            if row['detector'] == 'measurement':
                keys.add('latency_evidence')
                self.assertEqual(self.mapping(row['values'])['latency_evidence'],
                                 dict(purchase=dict(state='available', median_lag_seconds=2.)))
            self.assertEqual(set(self.mapping(row['values'])), keys)
        self.assertEqual(self.rows(result['rows'])[5]['values'], dict(state='missing_data', reason='missed_cron'))
        self.assertEqual(self.rows(result['rows'])[0]['values'], dict(state='ok', visitors=5))
        self.assertIn('must never be summed', self.text(result['scope']))
        self.assertNotIn('live:strict', canonical(result))
        shadow = LiveToolbox(env=ENV, store=self.store, namespace='shadow:strict').call('monitor_rows', dict(window=WINDOW))
        self.assertEqual(shadow['namespace_kind'], 'shadow')
        self.assertEqual(self.mapping(self.rows(shadow['rows'])[0]['values'])['visitors'], 99)

    def test_six_hour_sampling_and_twenty_four_hour_limit(self) -> None:
        for offset in range(0, 6 * 3600 + 1, 300):
            for detector in HISTORY_FIELDS:
                self.add(self.start + offset, detector, dict(state='ok'))
        window = dict(start=WINDOW['start'], end='2026-09-22T16:00:00-07:00')
        result = self.box.call('monitor_rows', dict(window=window))
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['sampling'], 'hourly H:05 checks')
        self.assertEqual(len(self.array(result['rows'])), 24)
        self.assertTrue(all(datetime.fromisoformat(self.text(r['time'])).timestamp() % 3600 == 300 for r in self.rows(result['rows'])))
        for hours, status in ((24, 'ok'), (25, 'error')):
            window['end'] = (datetime.fromisoformat(window['start']) + timedelta(hours=hours)).isoformat()
            result = self.box.call('monitor_rows', dict(window=window))
            self.assertEqual(result['status'], status)

    def test_monitor_history_labels_four_five_and_six_page_revisions(self) -> None:
        from monitor.queries import PAGE_SET_REVISION
        start = datetime.fromisoformat(WINDOW['start'])
        self.add(start.timestamp(), 'traffic', {'state':'ok','visitors':100})
        self.add(start.timestamp()+300, 'traffic', {
            'state':'ok','visitors':125,'metric_revision':'five-pages-2026-10-01'})
        self.add(start.timestamp()+600, 'traffic', {
            'state':'ok','visitors':150,'metric_revision':PAGE_SET_REVISION})
        result=self.box.call('monitor_rows',dict(window=WINDOW))
        self.assertEqual([r['metric_revision'] for r in self.rows(result['metric_scopes'])],
                         ['legacy-four-pages','five-pages-2026-10-01','six-pages-2026-10-16'])
        for description in ('historical four-page scope', 'five-pages-2026-10-01 used five pages',
                            'six-pages-2026-10-16 uses six pages'):
            self.assertIn(description,self.text(result['scope']))
        self.assertIn('Do not compare counts',self.text(result['scope']))

    def test_missing_store_or_namespace_and_deadline(self) -> None:
        options: tuple[ToolboxOptions, ...] = ({}, {'store': self.store}, {'namespace': 'live:strict'})
        for kwargs in options:
            result = LiveToolbox(env=ENV, **kwargs).call('monitor_rows', dict(window=WINDOW))
            self.assertEqual(result['status'], 'not_recorded')
        box = LiveToolbox(env=ENV, store=self.store, namespace='live:strict', deadline=0)
        with patch.object(self.store, 'sql', wraps=self.store.sql) as sql:
            self.assertEqual(box.call('monitor_rows', dict(window=WINDOW))['status'], 'error')
            sql.assert_not_called()

    def test_realistic_three_hour_history_fits_result_budget(self) -> None:
        fixture = loads((packet.PACKAGE / 'fixtures/sep15-invalid-order-ids/monitor_rows.json').read_text())
        rows = self.rows(self.mapping(self.mapping(self.array(fixture)[0])['result'])['rows'])
        values = {d: next(copy.deepcopy(dict(self.mapping(r['values']))) for r in rows if r['detector'] == d)
                  for d in ('measurement', 'cvr', 'traffic')}
        values['order_outage'] = dict(state='ok', severity=None, cart_people_60m=45, orders_60m=27,
                                      definition='cart-activity proxy; not confirmed checkout failure')
        values['measurement'].update(capture_rule='wilson_upper', capture_confidence=.90, capture_floor=.75,
                                     capture_bound=.5912345678901234, capture=.469, orders_3h=81,
                                     matched_orders_3h=38, buyers_3h=38, linkage=.92, capture_state='available',
                                     reasons=['capture_below_floor'])
        values['cvr'].update(rate=.0280435415964293, expected=68.2345678901, p0=.050357614679,
                             z=-3.2415926589793, raw_z=-5.182434323279, relative=-.443123456789,
                             baseline_days=14, baseline_state='ok', numerator_availability='available',
                             reconstructed=False)
        values['traffic']['reconstructed'] = False
        values['monitor_read'] = dict(state='ok', severity=None, reasons=[], checks=0, nontransient=False, held_hourly=0, healthy_checks=3)
        for offset in range(300, 10801, 300):
            for detector in ('measurement', 'order_outage', 'monitor_read'):
                self.add(self.start + offset, detector, values[detector])
        for offset in (300, 3900, 7500):
            for detector in ('cvr', 'traffic'):
                self.add(self.start + offset, detector, values[detector])
        result = self.box.call('monitor_rows', dict(window=WINDOW))
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(len(self.array(result['rows'])), 78)
        self.assertLess(len(canonical(result)), 32000)

    def test_inclusive_history_preserves_funnel_checks_and_excludes_monitor_read_notices(self) -> None:
        window = dict(start='2026-09-22T10:05:00-07:00', end='2026-09-22T13:05:00-07:00')
        start = int(datetime.fromisoformat(window['start']).timestamp())
        measurement = Measurement()
        expected: list[tuple[int, str, Mapping[str, object]]] = []
        for offset in range(0, 10801, 300):
            tick = start + offset
            health = dict(orders_3h=81, matched_orders_3h=38, buyers_3h=38, linked_buyers_3h=15,
                          pageviews_30m=50, cart_people_60m=45, eg_orders_60m=27)
            source = SourceHealth(tick, ingestion_probe_at=tick)
            ingestion = {key: value for name in ('pageview', 'purchase', 'cart')
                         for key, value in ((name + '_deliveries', 30), (name + '_median_lag_seconds', 1700.123456))}
            values: "dict[str, MeasurementResult | OrderOutageResult | CvrResult | TrafficResult | MonitorReadResult]" = {'measurement': measurement.evaluate(health, source, tick, True, [392] * 7, ingestion),
                      'order_outage': order_outage(health, source, tick),
                      'monitor_read': {'state':'alert','severity':None,'reasons':['read_nontransient'],
                                       'checks':2,'nontransient':True,'held_hourly':0,'healthy_checks':0}}
            if tick % 3600 == 300:
                cvr_values = cvr(dict(cohort=1355, converted=38),
                                    [dict(cohort=1355, converted=68)] * 14, 2.5, held=True)
                cvr_values['reconstructed'] = False
                values['cvr'] = cvr_values
                traffic_values = traffic(425, [549] * 7)
                traffic_values['reconstructed'] = False
                values['traffic'] = traffic_values
            for detector, value in sorted(values.items()):
                self.add(tick, detector, value)
                if detector!='monitor_read':expected.append((tick, detector, value))
        result = self.box.call('monitor_rows', dict(window=window))
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['sampling'], 'every check')
        self.assertEqual(len(self.array(result['rows'])), 82)
        self.assertLess(len(canonical(result)), 32000)
        self.assertIn('six decimal places', self.text(result['scope']))
        for row, (tick, detector, original) in zip(self.rows(result['rows']), expected):
            self.assertEqual(datetime.fromisoformat(self.text(row['time'])).timestamp(), tick)
            self.assertEqual(row['detector'], detector)
            row_values = self.mapping(row['values'])
            self.assertEqual(row_values['state'], original['state'])
            if detector == 'measurement':
                self.assertEqual([self.mapping(result['reason_legend'])[self.text(code)] for code in self.array(row_values['reasons'])], original['reasons'])
                self.assertEqual(len(self.array(row_values['reasons'])), 6)
                self.assertEqual(row_values['orders_3h'], original['orders_3h'])
                self.assertEqual(row_values['matched_orders_3h'], original['matched_orders_3h'])
                self.assertAlmostEqual(self.number(row_values['capture_bound']), self.number(original['capture_bound']), places=6)
                self.assertEqual(set(row_values), set(HISTORY_FIELDS['measurement'].split()) | {'latency_evidence'})
                self.assertTrue(all(entry['median_lag_seconds'] == 1700
                                    for entry in self.rows(list(self.mapping(row_values['latency_evidence']).values()))))


class PresentationAndRecordingTests(OfflineTests):
    def test_record_generates_four_variants_without_live_reads(self) -> None:
        calls: list[tuple[object, Mapping[str, object]]] = []
        narrow_mapping = self.mapping
        class FakeLive:
            def __init__(self, *, packet: "Packet") -> None:
                _ = packet

            def call(self, name: object, args: object) -> dict[str, object]:
                args = narrow_mapping(args)
                calls.append((name, args))
                return dict(status='not_recorded', tool_call_id='t1')
        with TemporaryDirectory() as tmp, patch('investigator.record.PACKAGE', Path(tmp)), \
                patch('investigator.record.LiveToolbox', FakeLive), patch('sys.stdout', io.StringIO()):
            self.assertEqual(record.record('sep22-meta-surge', ['order_reconciliation']), 0)
            entries = loads((Path(tmp) / 'fixtures/sep22-meta-surge/order_reconciliation.json').read_text())
        self.assertEqual([a['dimension'] for _, a in calls], ORDER_DIMENSIONS)
        self.assertTrue(all(name == 'order_reconciliation' and a['window'] == WINDOW for name, a in calls))
        self.assertEqual(len(self.array(entries)), 4)


if __name__ == '__main__':
    _ = unittest.main()
