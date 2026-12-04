"""Sources adapter outcomes pinned before the Phase 4 boundary migration."""
from collections.abc import Callable, Mapping
import copy
from dataclasses import asdict
import json
import hashlib
from typing import TYPE_CHECKING
import unittest
from unittest.mock import patch

from monitor.core.detectors import SourceHealth
from monitor.http import HTTP, ReadFailure
from monitor.narrowing import JSON
from monitor.offline import no_network
from monitor.sources import COLUMNS, LiveSource, PostHog, Snapshot, historical_complete
from monitor.shopify import OrderRead

if TYPE_CHECKING:
    from monitor.http import HTTP, ReadFailureEntry
    from monitor.ports import (AggregateSource, HistoricalSource, BeginningSource,
                               ReadFailuresSource, CurrentTickSource, MetricRevisionSource)

TICK = 1790280300


class AggregateFloat(float):
    pass


class Transport:
    def __init__(self, response: JSON = None) -> None:
        self.response: JSON = response
        self.calls: list[tuple[str, Mapping[str, object] | None, Mapping[str, str] | None]] = []

    def __call__(self, url: str, body: Mapping[str, object] | None = None,
                 headers: Mapping[str, str] | None = None, form: bool = False) -> JSON:
        self.calls.append((url, body, headers))
        return copy.deepcopy(self.response)


class Orders:
    deadline: float = float('inf')

    def __init__(self, success: bool = True, complete: bool = True) -> None:
        self.success: bool = success
        self.complete: bool = complete
        self.calls: list[tuple[int, bool, bool]] = []

    def read(self, cutoff: int, full_day: bool = True,
             failures: "list[ReadFailureEntry] | None" = None) -> OrderRead:
        self.calls.append((cutoff, full_day, failures is not None))
        return OrderRead(TICK, self.success, self.complete)


class Cache:
    def __init__(self, saved: object = None) -> None:
        self.saved: object = saved
        self.gets: list[tuple[int, str, str]] = []
        self.puts: list[tuple[int, str, str, object]] = []

    def cache_get(self, tick: int, kind: str, revision: str) -> object:
        self.gets.append((tick, kind, revision))
        return self.saved

    def cache_put(self, tick: int, kind: str, revision: str, payload: object) -> None:
        self.puts.append((tick, kind, revision, payload))


class Events:
    def __init__(self, failures: tuple[str, ...] = ()) -> None:
        self.http: Callable[..., object] = Transport()
        self.failures: tuple[str, ...] = failures
        self.calls: list[tuple[str, int, bool]] = []

    def read(self, kind: str, cutoff: int, orders: OrderRead | None) -> dict[str, int]:
        self.calls.append((kind, cutoff, orders is None))
        if kind in self.failures:
            raise ReadFailure('event query incomplete')
        return {'tick': cutoff}


def source_capabilities(source: LiveSource) -> "tuple[AggregateSource, HistoricalSource, BeginningSource, ReadFailuresSource, CurrentTickSource, MetricRevisionSource]":
    return source, source, source, source, source, source


def payload() -> dict[str, object]:
    return {'health': {'orders_3h': 1}, 'hourly': {'cohort': 2},
            'ingestion': {'tick': TICK}, 'diagnostics': {'page': True},
            'source': {'order_poll_at': TICK, 'order_poll_success': True,
                       'pagination_complete': True, 'ingestion_probe_at': TICK,
                       'ingestion_success': True, 'provenance': 'fixture'},
            'capture_available': True, 'reconstructed': True}


class SourcesTypingParityTests(unittest.TestCase):
    def test_cached_constructor_native_failures(self) -> None:
        # Literal exception class/messages captured from the original constructors.
        cases: tuple[tuple[object, type[Exception], str], ...] = (
            (1, TypeError, "'int' object is not subscriptable"),
            ('bad', TypeError, "string indices must be integers, not 'str'"),
            ([1], TypeError, 'list indices must be integers or slices, not str'),
            ({'health': {}}, KeyError, "'source'"),
            ({'source': None}, TypeError, 'monitor.core.detectors.SourceHealth() argument after ** must be a mapping, not NoneType'),
            ({'source': 1}, TypeError, 'monitor.core.detectors.SourceHealth() argument after ** must be a mapping, not int'),
            ({'source': {}}, TypeError, "SourceHealth.__init__() missing 1 required positional argument: 'order_poll_at'"),
            ({'source': {1: 2}}, TypeError, 'keywords must be strings'),
            ({**payload(), 'extra': 1}, TypeError, "Snapshot.__init__() got an unexpected keyword argument 'extra'"),
        )
        with no_network():
            for saved, error, message in cases:
                with self.subTest(saved=saved):
                    source = LiveSource(Events(), Orders(), clock=lambda: TICK, store=Cache(copy.deepcopy(saved)))
                    with self.assertRaises(error) as caught:
                        _ = source.historical(TICK, True)
                    self.assertIs(type(caught.exception), error)
                    self.assertEqual(str(caught.exception), message)

    def test_cache_preserves_partial_unchecked_fields_and_mutation(self) -> None:
        saved = payload(); cache = Cache(saved)
        with no_network():
            source = LiveSource(Events(), Orders(), clock=lambda: TICK, store=cache)
            value = source.historical(TICK, True)
        self.assertEqual(value.health, {'orders_3h': 1})
        self.assertEqual(value.hourly, {'cohort': 2})
        self.assertEqual(value.diagnostics, {'page': True})
        self.assertIs(value.source, saved['source'])
        self.assertIsInstance(saved['source'], SourceHealth)
        self.assertTrue(historical_complete(value, True))
        self.assertEqual(len(cache.gets), 1)
        self.assertEqual(cache.puts, [])

    def test_snapshot_failures_current_vs_historical(self) -> None:
        with no_network(), patch('monitor.sources.time.monotonic', return_value=100):
            for failed in ((), ('diagnostics',), ('health',), ('ingestion',), ('hourly',)):
                for current in (True, False):
                    with self.subTest(failed=failed, current=current):
                        events = Events(failed); orders = Orders()
                        source = LiveSource(events, orders, clock=lambda: TICK)
                        source.begin(TICK, 200)
                        tick = TICK if current else TICK - 300
                        value = source.snapshot(tick, True)
                        self.assertIs(source.snapshot(tick, True), value)
                        self.assertEqual([c[0] for c in events.calls], ['health', 'ingestion', 'hourly', 'diagnostics'])
                        if current:
                            self.assertIs(value.read_failures, source.read_failures)
                        else:
                            self.assertEqual(value.read_failures, [])
                        self.assertEqual(value.failed_reads, ['posthog:' + k for k in failed if k != 'diagnostics'] if current else [])
                        self.assertEqual(len(value.read_failures), len(failed) if current else 0)
                        self.assertEqual(orders.calls, [(tick, True, current)])
                        self.assertIsNotNone(value.source)
                        if value.source is None:
                            self.fail('snapshot must include source health')
                        self.assertEqual(value.source.ingestion_success, not bool(set(failed) - {'diagnostics'}))

    def test_order_failure_warehouse_and_cache_write(self) -> None:
        with no_network(), patch('monitor.sources.time.monotonic', return_value=100):
            for success, complete in ((False, True), (True, False), (True, True)):
                events = Events(); orders = Orders(success, complete); cache = Cache()
                source = LiveSource(events, orders, clock=lambda: TICK, store=cache)
                source.begin(TICK, 200)
                value = source.historical(TICK, True)
                if success and complete:
                    expected = asdict(value); expected.pop('read_failures'); expected.pop('failed_reads')
                    self.assertEqual(cache.puts, [(TICK, 'hourly', source.revision, expected)])
                else:
                    self.assertEqual(value, Snapshot())
                    self.assertEqual(source.snapshot(TICK, True).failed_reads, ['shopify:orders'])
                    self.assertEqual(cache.puts, [])
                events = Events(); orders = Orders(False, False); cache = Cache()
                source = LiveSource(events, orders, clock=lambda: TICK, store=cache)
                _ = source.historical(TICK - 86400, True, cache_known_missing=True)
                self.assertEqual(cache.gets, [])
                self.assertEqual(orders.calls, [])
                self.assertTrue(all(c[2] for c in events.calls))
                self.assertEqual(len(cache.puts), 1)

    def test_posthog_wire_and_all_aggregate_kinds(self) -> None:
        with no_network():
            for kind in ('health', 'hourly', 'ingestion', 'diagnostics'):
                names = sorted(COLUMNS[kind])
                row: list[JSON] = [TICK if name == 'tick' else 'page' if name == 'dimension'
                                   else 'true' if name == 'top' else True for name in names]
                transport = Transport({'columns': list(names), 'results': [row]})
                result = PostHog('synthetic', transport).read(kind, TICK, None)
                self.assertEqual(result, {'page': True} if kind == 'diagnostics' else dict(zip(names, row)))
                url, body, headers = transport.calls[0]
                self.assertEqual(url, 'https://us.posthog.com/api/projects/194853/query/')
                self.assertEqual(headers, {'Authorization': 'Bearer synthetic'})
                if body is None:
                    self.fail('request body is required')
                self.assertEqual(list(body), ['query', 'refresh'])
                self.assertEqual(body['refresh'], 'force_blocking')

    def test_requests_match_pre_migration_wire_hashes(self) -> None:
        expected = {
            ('health', False): 'e6b26fab035ffd185bd337f055955ba6ea85578dfbec1d3b08f4739f9af6bf41',
            ('health', True): 'fefd67f7484728d311ec3577c321c73fcd3d79acd0842897e9feba6eb343e18c',
            ('hourly', False): '36b39c8730db3ae3894b2b7e9182d4bc97efc1d0c81f7a1b23428e18bd7d40e0',
            ('hourly', True): 'd42bb12db5d2ca85c8a6429488f9f8033a9b0aa974d7be5c1742c549afad00c5',
            ('ingestion', False): '6528bb41d51ca50fe57c8a2b8967bef16c2b930be062c4d612ef18abd4cf648e',
            ('ingestion', True): '6528bb41d51ca50fe57c8a2b8967bef16c2b930be062c4d612ef18abd4cf648e',
            ('diagnostics', False): '6a910aa55b1a43616d0615765b4cb2cbf5641cb10f98ffb2ce906af320d9ec5c',
            ('diagnostics', True): '1d5358c092aa332a23e5ae3388d5e5a978ec5b60c060565c86e65db36d328b97',
        }
        with no_network():
            for (kind, warehouse), digest in expected.items():
                names = sorted(COLUMNS[kind])
                row: list[JSON] = [TICK if name == 'tick' else 1 for name in names]
                transport = Transport({'columns': ['tick', 'dimension', 'top'], 'results': []}
                                      if kind == 'diagnostics' else {'columns': list(names), 'results': [row]})
                _ = PostHog('synthetic', transport).read(kind, TICK, None if warehouse else OrderRead(TICK))
                self.assertEqual(hashlib.sha256(json.dumps(transport.calls[0][1]).encode()).hexdigest(), digest)

    def test_capabilities_and_begin_reset(self) -> None:
        with no_network(), patch('monitor.sources.time.monotonic', return_value=100):
            events = Events(); orders = Orders()
            source = LiveSource(events, orders, clock=lambda: TICK)
            self.assertTrue(all(capability is source for capability in source_capabilities(source)))
            first = source.snapshot(TICK)
            previous_failures = source.read_failures
            source.begin(TICK + 301, 200)
            self.assertEqual(source.current_tick, TICK + 300)
            self.assertEqual(source.deadline, 200)
            self.assertEqual(orders.deadline, 200)
            self.assertEqual(source.cache, {})
            self.assertIsNot(source.read_failures, previous_failures)
            self.assertIsNot(source.snapshot(TICK), first)

    def test_numeric_subclass_remains_accepted_without_coercion(self) -> None:
        names = sorted(COLUMNS['health'])
        row: list[JSON] = [TICK if name == 'tick' else AggregateFloat(1) for name in names]
        transport = Transport({'columns': list(names), 'results': [row]})
        with no_network():
            result = PostHog('synthetic', transport).read('health', TICK, None)
        self.assertEqual(result, dict(zip(names, row)))
        self.assertIs(type(dict(result)['buyers_3h']), AggregateFloat)

    def test_begin_http_deadline_and_budget_failure(self) -> None:
        events = Events(); events.http = HTTP(); orders = Orders()
        source = LiveSource(events, orders, clock=lambda: TICK)
        with no_network(), patch('monitor.sources.time.monotonic', return_value=100):
            source.begin(TICK)
            self.assertEqual(source.deadline, 250)
            self.assertEqual(events.http.deadline, 250)
            source.begin(TICK, 100)
            with self.assertRaises(ReadFailure) as caught:
                _ = source.snapshot(TICK)
        self.assertEqual(str(caught.exception), 'source budget exhausted')
        self.assertEqual([entry['detail_code'] for entry in source.read_failures], ['source_budget'])
        self.assertEqual(events.calls, [])
        self.assertEqual(orders.calls, [])

    def test_cached_source_fields_are_not_eagerly_validated(self) -> None:
        saved = payload()
        saved['source'] = {'order_poll_at': 'unchecked'}
        saved['capture_available'] = False
        with no_network():
            source = LiveSource(Events(), Orders(), clock=lambda: TICK, store=Cache(saved))
            value = source.historical(TICK, True)
        self.assertEqual(asdict(value)['source']['order_poll_at'], 'unchecked')
        self.assertFalse(historical_complete(value, True))
