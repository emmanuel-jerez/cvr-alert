"""Parity at warm-up's summary and inventory call, including malformed fixtures."""
from collections.abc import Callable, Iterable
import sys
from types import FrameType
from typing import TYPE_CHECKING, TypeGuard
import unittest
from unittest.mock import PropertyMock, patch

from monitor.backfill import CacheWriter, CacheWriteError, WarehouseOrders
from monitor.sources import LiveSource, Snapshot
from monitor.http import HTTP
from monitor.store import SQLiteStore
from monitor.warmup import summary, warmup

if TYPE_CHECKING:
    from monitor.shopify import OrderRead
    from monitor.warmup import SkipReason

TICK = 1790881800
KEYS = ['candidates', 'missing', 'attempted', 'cached', 'incomplete', 'skipped_reason', 'elapsed_s']


class Events:
    def __init__(self) -> None:
        self.http: Callable[..., object] = HTTP()
        self.calls: list[tuple[str, int]] = []

    def read(self, kind: str, cutoff: int, orders: "OrderRead | None") -> dict[str, int]:
        _ = orders
        self.calls.append((kind, cutoff))
        return {'tick': cutoff}


class InventoryCache:
    """A valid inventory capability; tests use mocks to corrupt it deliberately."""
    def __init__(self, log: list[str]) -> None:
        self.log: list[str] = log

    def inventory_lookup(self, member: object) -> object:
        self.log.append('inventory_lookup')
        return member

    def cache_existing(self, candidates: Iterable[tuple[int, str]],
                       revision: str) -> set[tuple[int, str]]:
        _ = revision
        self.log.append('inventory_call')
        return set(candidates)

    def cache_get(self, tick: int, kind: str, revision: str) -> object:
        _ = tick, kind, revision
        return None

    def cache_put(self, tick: int, kind: str, revision: str, payload: object) -> None:
        _ = tick, kind, revision, payload


class InventorySource:
    deadline: float = 150

    def __init__(self, cache: InventoryCache, log: list[str]) -> None:
        self.cache: InventoryCache = cache
        self.log: list[str] = log

    @property
    def store(self) -> InventoryCache:
        self.log.append('store_lookup')
        return self.cache

    @property
    def revision(self) -> str:
        self.log.append('revision_lookup')
        return 'revision'

    def historical(self, tick: int, hourly: bool = False, *,
                   cache_known_missing: bool = False) -> Snapshot:
        _ = tick, hourly, cache_known_missing
        self.log.append('historical')
        return Snapshot()


class Inventory:
    def __init__(self, result: object, log: list[str]) -> None:
        self.result: object = result
        self.log: list[str] = log

    def __call__(self, candidates: Iterable[tuple[int, str]], revision: str) -> object:
        self.log.append('inventory_call')
        return self.result


class CompleteInventory:
    def __init__(self, log: list[str]) -> None:
        self.log: list[str] = log

    def __call__(self, candidates: Iterable[tuple[int, str]], revision: str) -> set[tuple[int, str]]:
        self.log.append('inventory_call')
        return set(candidates)


class BrokenMembership:
    def __contains__(self, key: object) -> bool:
        raise ValueError('private inventory failure')


def is_trace_tuple(value: object) -> TypeGuard[tuple[object, ...]]:
    return isinstance(value, tuple)


class WarmupExceptions:
    """Observe caught native exceptions whose messages the public summary redacts."""
    def __init__(self) -> None:
        self.values: list[tuple[type[BaseException], str]] = []

    def __call__(self, frame: FrameType, event: str, arg: object) -> "WarmupExceptions":
        if frame.f_code is warmup.__code__ and event == 'exception' and is_trace_tuple(arg):
            error = arg[1]
            if isinstance(error, BaseException):
                self.values.append((type(error), str(error)))
        return self


class StoreContractParityTests(unittest.TestCase):
    def test_caught_inventory_exceptions_keep_exact_class_and_message(self) -> None:
        cases: tuple[tuple[object, type[BaseException], str], ...] = (
            (None, TypeError, "'NoneType' object is not callable"),
            (7, TypeError, "'int' object is not callable"),
            ('bad', TypeError, "'str' object is not callable"),
            (Inventory(None, []), TypeError, "argument of type 'NoneType' is not iterable"),
            (Inventory(7, []), TypeError, "argument of type 'int' is not iterable"),
            (Inventory('bad', []), TypeError, "'in <string>' requires string as left operand, not tuple"),
            (Inventory(BrokenMembership(), []), ValueError, 'private inventory failure'),
        )
        for member, error_type, message in cases:
            with self.subTest(member=type(member).__name__, message=message):
                log: list[str] = []
                source = InventorySource(InventoryCache(log), log)
                observed = WarmupExceptions()
                previous = sys.gettrace()
                with patch.object(InventoryCache, 'cache_existing', new_callable=PropertyMock,
                                  side_effect=lambda: source.cache.inventory_lookup(member)), patch('time.monotonic', return_value=40):
                    sys.settrace(observed)
                    try:
                        value = warmup(source, TICK, TICK + 24, 0)
                    finally:
                        sys.settrace(previous)
                self.assertEqual(observed.values, [(error_type, message)])
                self.assertEqual(value.get('error_class'), error_type.__name__)

    def test_summary_dict_type_key_order_and_default_numeric_types(self) -> None:
        reasons: "tuple[SkipReason | None, ...]" = (
            None, 'not_committed', 'locked', 'duplicate', 'delivery_incomplete',
            'source_deadline', 'elapsed_cap', 'slot_cap', 'current_read_issues',
            'hourly_due', 'cache_complete', 'attempts_incomplete', 'error',
        )
        for reason in reasons:
            with self.subTest(reason=reason):
                value = summary(reason)
                self.assertIs(type(value), dict)
                self.assertEqual(list(value), KEYS)
                self.assertEqual(value, {'candidates': 0, 'missing': 0, 'attempted': 0,
                                        'cached': {'health': 0, 'hourly': 0}, 'incomplete': 0,
                                        'skipped_reason': reason, 'elapsed_s': 0})
                self.assertIs(type(value['elapsed_s']), int)

    def test_real_store_refills_and_source_store_can_be_replaced_for_backfill(self) -> None:
        store = SQLiteStore()
        self.addCleanup(store.close)
        events = Events()
        source = LiveSource(events, WarehouseOrders(), clock=lambda: TICK + 24, store=store)
        with patch('time.monotonic', return_value=40):
            source.begin(TICK + 24, deadline=150)
            first = warmup(source, TICK, TICK + 24, 0)  # pyright: ignore[reportArgumentType]  known warm-up/live-source store capability contract mismatch; see !138
            self.assertEqual(first, {'candidates': 437, 'missing': 437, 'attempted': 2,
                                    'cached': {'health': 2, 'hourly': 0}, 'incomplete': 0,
                                    'skipped_reason': 'slot_cap', 'elapsed_s': 0})
            self.assertEqual(list(first), KEYS)
            self.assertEqual(events.calls, [('health', 1790712300), ('ingestion', 1790712300),
                                           ('health', 1790625900), ('ingestion', 1790625900)])
            second = warmup(source, TICK, TICK + 24, 0)  # pyright: ignore[reportArgumentType]  known warm-up/live-source store capability contract mismatch; see !138
            self.assertEqual(second['missing'], 435)
            self.assertEqual(second['cached'], {'health': 2, 'hourly': 0})
            source.store = CacheWriter(store)
            self.assertEqual(source.historical(1790712300).health, {'tick': 1790712300})
            for cache in (source.store, None):
                source.store = cache
                value = warmup(source, TICK, TICK + 24, 0)  # pyright: ignore[reportArgumentType]  known warm-up/live-source store capability contract mismatch; see !138
                self.assertEqual(value, {'candidates': 437, 'missing': 0, 'attempted': 0,
                                        'cached': {'health': 0, 'hourly': 0}, 'incomplete': 0,
                                        'skipped_reason': 'error', 'elapsed_s': 0,
                                        'error_class': 'AttributeError'})
                self.assertEqual(list(value), KEYS + ['error_class'])
            self.assertEqual(warmup(source, TICK, TICK + 24, 0, hourly_due=True),  # pyright: ignore[reportArgumentType]  known warm-up/live-source store capability contract mismatch; see !138
                             summary('hourly_due'))
            self.assertEqual(warmup(source, TICK, TICK + 24, 0, current_read_issues=True),  # pyright: ignore[reportArgumentType]  known warm-up/live-source store capability contract mismatch; see !138
                             summary('current_read_issues'))

    def test_inventory_lookup_call_order_and_unchecked_membership(self) -> None:
        cases: tuple[tuple[object, str | None], ...] = (
            (None, 'TypeError'), (1, 'TypeError'), (BrokenMembership(), 'ValueError'),
            ({}, None), ([], None),
        )
        for result, error_class in cases:
            with self.subTest(result=type(result).__name__):
                log: list[str] = []
                source = InventorySource(InventoryCache(log), log)
                with patch.object(InventoryCache, 'cache_existing', new_callable=PropertyMock,
                                  side_effect=lambda: source.cache.inventory_lookup(Inventory(result, log))), patch('time.monotonic', return_value=40):
                    value = warmup(source, TICK, TICK + 24, 0)
                self.assertEqual(log[:4], ['store_lookup', 'inventory_lookup',
                                          'revision_lookup', 'inventory_call'])
                if error_class is not None:
                    self.assertEqual(value.get('error_class'), error_class)
                    self.assertEqual(value['skipped_reason'], 'error')
                    self.assertEqual(value['missing'], 0)
                    self.assertEqual(log[4:], [])
                else:
                    self.assertNotIn('error_class', value)
                    self.assertEqual(value['missing'], 437)
                    self.assertEqual(value['attempted'], 2)
                    self.assertEqual(value['incomplete'], 2)
                    self.assertEqual(log[4:], ['historical', 'historical'])
                self.assertEqual(value['elapsed_s'], 0)

    def test_noncallable_inventory_and_complete_inventory_keep_native_outcomes(self) -> None:
        for member, expected in ((None, 'error'), (7, 'error'), ('bad', 'error')):
            with self.subTest(member=member):
                log: list[str] = []
                source = InventorySource(InventoryCache(log), log)
                with patch.object(InventoryCache, 'cache_existing', new_callable=PropertyMock,
                                  side_effect=lambda: source.cache.inventory_lookup(member)), patch('time.monotonic', return_value=40):
                    value = warmup(source, TICK, TICK + 24, 0)
                self.assertEqual(value['skipped_reason'], expected)
                self.assertEqual(value.get('error_class'), 'TypeError')
                self.assertEqual(log, ['store_lookup', 'inventory_lookup', 'revision_lookup'])
        log = []
        source = InventorySource(InventoryCache(log), log)
        with patch.object(InventoryCache, 'cache_existing', new_callable=PropertyMock,
                          side_effect=lambda: source.cache.inventory_lookup(CompleteInventory(log))), patch('time.monotonic', return_value=40):
            value = warmup(source, TICK, TICK + 24, 0)
        self.assertEqual(value, {'candidates': 437, 'missing': 0, 'attempted': 0,
                                'cached': {'health': 0, 'hourly': 0}, 'incomplete': 0,
                                'skipped_reason': 'cache_complete', 'elapsed_s': 0})
        self.assertEqual(log, ['store_lookup', 'inventory_lookup', 'revision_lookup', 'inventory_call'])

    def test_backfill_writer_preserves_read_exceptions_and_wraps_only_writes(self) -> None:
        log: list[str] = []
        cache = InventoryCache(log)
        writer = CacheWriter(cache)
        error = PermissionError('private store failure')
        with patch.object(cache, 'cache_get', side_effect=error):
            with self.assertRaises(PermissionError) as caught:
                _ = writer.cache_get(1, 'health', 'revision')
            self.assertIs(caught.exception, error)
            self.assertEqual(str(caught.exception), 'private store failure')
        with patch.object(cache, 'cache_put', side_effect=error):
            with self.assertRaises(CacheWriteError) as caught_write:
                writer.cache_put(1, 'health', 'revision', {})
            self.assertEqual(str(caught_write.exception), 'aggregate_cache write failed; backfill aborted')
            self.assertEqual(caught_write.exception.error_class, 'PermissionError')
