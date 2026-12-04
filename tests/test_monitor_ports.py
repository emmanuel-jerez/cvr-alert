"""Capability-probe parity at runner and outbox seams, captured before Phase 4.1."""
from collections.abc import Mapping, Sequence
from dataclasses import fields
from typing import TYPE_CHECKING, override
import unittest

from monitor.core.detectors import SourceHealth
from monitor.http import ReadFailure
from monitor.narrowing import is_object
from monitor import outbox, runner
from monitor.runner import Services
from monitor.sources import Snapshot
from monitor.store import SQLiteStore

if TYPE_CHECKING:
    from monitor.ports import AggregateSource
    from monitor.runner import RunResult
    from monitor.narrowing import JSON

TICK = 1790276400  # September 24, 2026, 12:00 Pacific; no hourly check.


class Source:
    def __init__(self, fail: bool = False) -> None:
        self.fail: bool = fail
        self.calls: list[tuple[int, bool]] = []

    def snapshot(self, tick: int, hourly: bool = False) -> Snapshot:
        self.calls.append((tick, hourly))
        if self.fail:
            raise ReadFailure('fixture read failed')
        health: dict[str, int | float] = {
            'orders_3h': 20, 'matched_orders_3h': 19, 'buyers_3h': 19,
            'linked_buyers_3h': 19, 'pageviews_30m': 200,
            'cart_people_60m': 30, 'eg_orders_60m': 5,
        }
        ingestion: dict[str, int | float] = {
            name + suffix: 0 for name in ('pageview', 'purchase', 'cart')
            for suffix in ('_deliveries', '_median_lag_seconds')
        }
        return Snapshot(health=health, ingestion=ingestion,
                        source=SourceHealth(TICK, ingestion_probe_at=TICK))


class Attributes:
    def __init__(self, attributes: Mapping[str, Sequence[object]]) -> None:
        self.attributes: dict[str, list[object]] = {k: list(v) for k, v in attributes.items()}
        self.lookups: list[str] = []

    def attribute(self, name: str) -> object:
        self.lookups.append(name)
        values = self.attributes.get(name)
        if not values:
            raise AttributeError('fixture missing ' + name)
        value = values.pop(0) if len(values) > 1 else values[0]
        if isinstance(value, BaseException):
            raise value
        return value


class DynamicSource(Source):
    def __init__(self, attributes: Mapping[str, Sequence[object]], fail: bool = False) -> None:
        Source.__init__(self, fail)
        self.probes: Attributes = Attributes(attributes)

    @property
    def lookups(self) -> list[str]:
        return self.probes.lookups

    def __getattr__(self, name: str) -> object:
        return self.probes.attribute(name)


class PropertySource(DynamicSource):
    # Suppress __getattr__ fallback here so AttributeError properties stay missing.
    @override
    def __getattr__(self, name: str) -> object:
        raise AttributeError('fixture missing ' + name)

    @property
    def historical(self) -> object:
        return self.probes.attribute('historical')

    @property
    def begin(self) -> object:
        return self.probes.attribute('begin')

    @property
    def read_failures(self) -> object:
        return self.probes.attribute('read_failures')

    @property
    def current_tick(self) -> object:
        return self.probes.attribute('current_tick')

    @property
    def metric_revision(self) -> object:
        return self.probes.attribute('metric_revision')


class Notifier:
    def send(self, key: str, text: str, parent: str | None = None,
             blocks: Sequence[Mapping[str, object]] | None = None, *, broadcast: bool = False) -> str:
        _ = key, text, parent, blocks, broadcast
        return '1.000000'

    def lookup(self, key: str, parent: str | None = None,
               oldest: float | None = None) -> str | None:
        _ = key, parent, oldest
        return None

    def acknowledged(self, ts: str) -> bool:
        _ = ts
        return False


class DynamicNotifier(Notifier):
    def __init__(self, attributes: Mapping[str, Sequence[object]]) -> None:
        self.probes: Attributes = Attributes(attributes)

    @property
    def lookups(self) -> list[str]:
        return self.probes.lookups

    def __getattr__(self, name: str) -> object:
        return self.probes.attribute(name)


class PropertyNotifier(DynamicNotifier):
    def __init__(self, attributes: Mapping[str, Sequence[object]]) -> None:
        super().__init__(attributes)
        self.assigned: list[object] = []

    @override
    def __getattr__(self, name: str) -> object:
        raise AttributeError('fixture missing ' + name)

    @property
    def deadline(self) -> object:
        return self.probes.attribute('deadline')

    @deadline.setter
    def deadline(self, value: object) -> None:
        self.assigned.append(value)


class ReadOnlyDeadlineNotifier(Notifier):
    @property
    def deadline(self) -> object:
        return None


class Watchdog:
    def ping(self, now: int) -> None:
        _ = now

    def fail(self, now: int) -> None:
        _ = now


class FalsyBegin:
    def __init__(self) -> None:
        self.times: list[int] = []

    def __bool__(self) -> bool:
        return False

    def __call__(self, now: int) -> None:
        self.times.append(now)


def result_record(value: object) -> Mapping[str, object]:
    if not is_object(value):
        raise ValueError('expected runner result')
    return value


class MonitorPortsParityTests(unittest.TestCase):
    def test_partial_ports_and_services_constructor_contract(self) -> None:
        store = SQLiteStore()
        source, notifier, watchdog = Source(), Notifier(), Watchdog()
        try:
            positional = Services(store, source, notifier, watchdog,
                                  'partial', 'strict', 7, None, False, None)
            keyword = Services(store=store, source=source, notifier=notifier, watchdog=watchdog)
            self.assertEqual([field.name for field in fields(keyword)], [
                'store', 'source', 'notifier', 'watchdog', 'namespace',
                'mode', 'min_days', 'phi_override', 'live', 'before_commit'])
            self.assertEqual((keyword.namespace, keyword.mode, keyword.min_days,
                              keyword.phi_override, keyword.live, keyword.before_commit),
                             ('dry-run:strict', 'strict', 7, None, False, None))
            self.assertIs(positional.source, source)
            self.assertIsNotNone(runner.history_read(source, TICK, False).health)
            failed = runner.read(Source(fail=True), TICK, False)
            self.assertEqual(failed.read_failures, [])
            self.assertEqual(runner.run(TICK, positional)['state'], 'committed')
            outbox.drain(store, notifier, watchdog, TICK, deadline=123.0)
            self.assertNotIn('deadline', vars(notifier))
        finally:
            store.close()

    def execute(self, source: "AggregateSource") -> "tuple[RunResult, list[tuple[int, str, JSON]]]":
        store = SQLiteStore()
        try:
            services = Services(store, source, Notifier(), Watchdog())
            value = runner.run(TICK, services)
            return value, store.checks(services.namespace)
        finally:
            store.close()

    def test_history_presence_and_double_lookup_match_legacy_probes(self) -> None:
        for cls in (DynamicSource, PropertySource):
            with self.subTest(cls=cls):
                missing = cls({})
                snap = runner.history_read(missing, TICK, False)
                self.assertIsNotNone(snap.health)
                self.assertEqual(missing.calls, [(TICK, False)])
                expected = Snapshot(capture_available=False)
                def historical(tick: int, hourly: bool = False) -> Snapshot:
                    self.assertEqual((tick, hourly), (TICK, True))
                    return expected
                present = cls({'historical': [None, historical]})
                self.assertIs(runner.history_read(present, TICK, True), expected)
                self.assertEqual(present.lookups, ['historical', 'historical'])
                self.assertEqual(present.calls, [])
                for value in (None, False, 0):
                    with self.subTest(value=value):
                        with self.assertRaises(TypeError) as error:
                            _ = runner.history_read(cls({'historical': [value]}), TICK, False)
                        self.assertEqual(str(error.exception), f"'{type(value).__name__}' object is not callable")
                for failure in (ReadFailure('history failed'), ValueError('history property')):
                    source = cls({'historical': [failure]})
                    if isinstance(failure, ReadFailure):
                        snap = runner.history_read(source, TICK, False)
                        self.assertIsNone(snap.health)
                    else:
                        with self.assertRaises(ValueError) as error:
                            _ = runner.history_read(source, TICK, False)
                        self.assertIs(error.exception, failure)

    def test_failed_read_defaults_lazy_failure_lookup_and_single_reads(self) -> None:
        for cls in (DynamicSource, PropertySource):
            cases: list[tuple[dict[str, list[object]], list[object], list[str]]] = [
                ({}, [], ['current_tick']),
                ({'current_tick': [None]}, [], ['current_tick']),
                ({'current_tick': [False]}, [], ['current_tick']),
                ({'current_tick': [TICK]}, [], ['current_tick', 'read_failures']),
                ({'current_tick': [AttributeError('current tick missing')]}, [], ['current_tick']),
                ({'current_tick': [TICK], 'read_failures': [AttributeError('failures missing')]},
                 [], ['current_tick', 'read_failures']),
                ({'current_tick': [TICK], 'read_failures': [[]]}, [], ['current_tick', 'read_failures']),
                ({'current_tick': [TICK, None], 'read_failures': [('first', 'second')]},
                 ['first', 'second'], ['current_tick', 'read_failures']),
            ]
            for attributes, failures, lookups in cases:
                with self.subTest(cls=cls, attributes=attributes):
                    source = cls(attributes, fail=True)
                    snap = runner.read(source, TICK, False)
                    self.assertEqual(snap.read_failures, failures)
                    self.assertEqual(snap.failed_reads, ['source:snapshot'])
                    self.assertEqual(source.lookups, lookups)
            for name in ('current_tick', 'read_failures'):
                failure = ValueError('property ' + name)
                with self.subTest(cls=cls, name=name):
                    source = cls({'current_tick': [TICK], name: [failure]}, fail=True)
                    with self.assertRaises(ValueError) as error:
                        _ = runner.read(source, TICK, False)
                    self.assertIs(error.exception, failure)
            for value in (None, False, 0):
                with self.subTest(cls=cls, value=value):
                    source = cls({'current_tick': [TICK], 'read_failures': [value]}, fail=True)
                    with self.assertRaises(TypeError) as error:
                        _ = runner.read(source, TICK, False)
                    self.assertEqual(str(error.exception), f"'{type(value).__name__}' object is not iterable")

    def test_begin_presence_and_metric_revision_falsy_values(self) -> None:
        for cls in (DynamicSource, PropertySource):
            for revision in (None, False, 0, '', 'fixture-revision', 42):
                with self.subTest(cls=cls, revision=revision):
                    begin = FalsyBegin()
                    source = cls({'begin': [None, begin], 'metric_revision': [revision, ValueError('second read')]})
                    value, checks = self.execute(source)
                    self.assertEqual(value['state'], 'committed')
                    self.assertEqual(begin.times, [TICK])
                    self.assertEqual(source.lookups[:3], ['begin', 'begin', 'metric_revision'])
                    for _, _, row in checks:
                        record = result_record(row)
                        if revision:
                            self.assertEqual(record['metric_revision'], revision)
                        else:
                            self.assertNotIn('metric_revision', record)
            missing = cls({})
            value, _ = self.execute(missing)
            self.assertEqual(value['state'], 'committed')
            self.assertEqual(missing.lookups[:2], ['begin', 'metric_revision'])
            for name in ('begin', 'metric_revision'):
                missing_property = cls({name: [AttributeError('absent property')]})
                value, checks = self.execute(missing_property)
                self.assertEqual(value['state'], 'committed')
                self.assertTrue(all('metric_revision' not in result_record(row) for _, _, row in checks))
            for name in ('begin', 'metric_revision'):
                failure = ValueError('property ' + name)
                with self.subTest(cls=cls, name=name):
                    with self.assertRaises(ValueError) as error:
                        _ = self.execute(cls({name: [failure]}))
                    self.assertIs(error.exception, failure)
            for value in (None, False, 0):
                with self.subTest(cls=cls, value=value):
                    with self.assertRaises(TypeError) as error:
                        _ = self.execute(cls({'begin': [value]}))
                    self.assertEqual(str(error.exception), f"'{type(value).__name__}' object is not callable")

    def test_deadline_presence_assignment_and_property_exceptions(self) -> None:
        store = SQLiteStore()
        try:
            with self.assertRaises(AttributeError) as error:
                outbox.drain(store, ReadOnlyDeadlineNotifier(), Watchdog(), TICK, deadline=123.0)
            self.assertEqual(str(error.exception),
                             "property 'deadline' of 'ReadOnlyDeadlineNotifier' object has no setter")
        finally:
            store.close()
        for cls in (DynamicNotifier, PropertyNotifier):
            for values in ([], [None], [False], [0]):
                with self.subTest(cls=cls, values=values):
                    notifier = cls({'deadline': values})
                    store = SQLiteStore()
                    try:
                        outbox.drain(store, notifier, Watchdog(), TICK, deadline=123.0)
                        self.assertEqual(notifier.lookups, ['deadline'])
                        if isinstance(notifier, PropertyNotifier):
                            self.assertEqual(notifier.assigned, [123.0] if values else [])
                        else:
                            self.assertEqual(vars(notifier).get('deadline'), 123.0 if values else None)
                    finally:
                        store.close()
            failure = ValueError('deadline property')
            store = SQLiteStore()
            try:
                with self.assertRaises(ValueError) as error:
                    outbox.drain(store, cls({'deadline': [failure]}), Watchdog(), TICK, deadline=123.0)
                self.assertIs(error.exception, failure)
            finally:
                store.close()
