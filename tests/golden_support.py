"""Offline persisted-data and request capture helpers. Tests compare; only the regeneration CLI writes.

Seams: SQLite persisted row bytes, fake notifier messages, HTTP wire requests,
current_read diagnostics, and deserialized checkpoint continuation.
"""
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, tzinfo
import hashlib
import json
from pathlib import Path
import inspect
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from typing import TYPE_CHECKING, LiteralString, TypedDict, TypeGuard, override
import unittest

from monitor.decode import loads
from monitor.narrowing import is_object, is_array
from monitor import dryrun
from monitor.fixtures import FixtureSource, healthy, ingestion
from monitor.offline import no_network
from monitor.runner import Services, run
from monitor.slack import DryRunNotifier
from monitor.sources import LiveSource
from monitor.store import SQLiteStore, Store
from monitor.watchdog import SimulatedWatchdog

if TYPE_CHECKING:
    from os import PathLike
    from monitor.store import Cursor
    from monitor.http import ReadFailureEntry
    from monitor.shopify import OrderRead
    from monitor.narrowing import JSON
    from investigator.packet import Packet
    from investigator.tools import ToolArguments
    from monitor.ports import Store as StorePort


class SQLCapture(TypedDict):
    sqlite: list[str]


class TableSnapshot(TypedDict, total=False):
    rows: list[dict[str, object]]
    count: int
    sha256: str
    sample: list[dict[str, object]]


class DryrunCase(TypedDict):
    messages: list[str]
    stores: list[dict[str, TableSnapshot]]
    history_names: list[str]


class DryrunCapture(TypedDict):
    histories: dict[str, dict[str, TableSnapshot]]
    cases: dict[str, DryrunCase]


class ExtraCapture(TypedDict):
    aggregate_cache: TableSnapshot
    notifications: TableSnapshot
    messages: list[str]


class InvestigationCapture(TypedDict):
    outcome: object
    investigations: TableSnapshot
    messages: list[str]


class LegacyCheckpoint(TypedDict):
    namespace: str
    version: int
    tick: int
    state: str


class ContinuedCapture(TypedDict):
    loaded: dict[str, object]
    outcomes: list[object]
    stores: dict[str, TableSnapshot]
    messages: list[str]


def assert_clean_separators(case: unittest.TestCase, value: "JSON") -> None:
    if isinstance(value,str):
        for line in value.splitlines():case.assertNotIn('. · ',line)
        try:embedded=loads(value)
        except ValueError:return
        if isinstance(embedded,(dict,list)):assert_clean_separators(case,embedded)
    elif isinstance(value,dict):
        for item in value.values():assert_clean_separators(case,item)
    elif isinstance(value,list):
        for item in value:assert_clean_separators(case,item)


def object_value(value: object) -> Mapping[str, object]:
    if not is_object(value):
        raise AssertionError('expected an object in golden capture')
    return value


def array_value(value: object) -> Sequence[object]:
    if not is_array(value):
        raise AssertionError('expected an array in golden capture')
    return value


def is_record(value: object) -> TypeGuard[dict[object, object]]:
    return isinstance(value, dict)


def is_json_value(value: object) -> TypeGuard["JSON"]:
    if value is None or isinstance(value, (str, bool, int, float)):return True
    if is_array(value):return all(is_json_value(item) for item in value)
    if is_record(value):return all(isinstance(key, str) and is_json_value(item) for key, item in value.items())
    return False


def json_value(value: object) -> "JSON":
    # Validate fixture JSON without copying the response or changing its numbers.
    if not is_json_value(value):raise AssertionError('expected JSON in golden fixture')
    return value


def json_object(value: "JSON") -> "dict[str, JSON]":
    if not is_object(value):raise AssertionError('expected a JSON object in golden capture')
    return value


def json_array(value: "JSON") -> "list[JSON]":
    if not is_array(value):raise AssertionError('expected a JSON array in golden capture')
    return value


def string_value(value: object) -> str:
    if not isinstance(value, str):
        raise AssertionError('expected a string in golden capture')
    return value


def is_checkpoint(value: object) -> TypeGuard[LegacyCheckpoint]:
    if not is_object(value):return False
    return (isinstance(value.get('namespace'), str) and type(value.get('version')) is int
            and type(value.get('tick')) is int and isinstance(value.get('state'), str))


def checkpoint_value(value: object) -> LegacyCheckpoint:
    if not is_checkpoint(value):raise AssertionError('expected a checkpoint row in golden capture')
    return value


ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / 'tests/golden'
FIXED_AT = datetime.fromisoformat('2026-09-24T13:05:00-07:00')
TICK = int(FIXED_AT.timestamp())
FIXED_CLOCK_SQL: LiteralString = '1790280300.0'
if FIXED_CLOCK_SQL != repr(float(TICK)):
    raise RuntimeError(f'golden clock literal {FIXED_CLOCK_SQL!r} must equal repr(float(TICK)): {repr(float(TICK))!r}')

# No captured fields are normalized or deleted. Dry-run rows/messages were identical
# in two captures. checked_at varies with wall time, so freeze its generating clock;
# it is preserved in transport_meta and rendered reply, rather than stripped.
# Tool duration_ms was observed at 6 vs 7 ms for the scripted monitor_rows read
# in fresh processes. Freeze the tool timer too, so persisted/logged duration is 0.
NORMALIZED_FIELDS: tuple[str, ...] = ()
FIXED_CLOCK_FIELDS = ('transport_meta.checked_at', 'execution_log[*].duration_ms')


class FixedDatetime(datetime):
    @classmethod
    @override
    def now(cls, tz: tzinfo | None = None) -> datetime:
        return FIXED_AT.astimezone(tz) if tz else FIXED_AT.replace(tzinfo=None)


class InvestigationNotifier(DryRunNotifier):
    deadline: float = float('inf')


class ClockStore(SQLiteStore):
    @property
    @override
    def clock(self) -> LiteralString:
        # The import-time check keeps this literal SQL expression tied to TICK.
        return FIXED_CLOCK_SQL


def strict_json(value: object) -> str:
    """Compare JSON's observable types and insertion order, never dict equality."""
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def assert_golden(test: unittest.TestCase, actual: object, expected: object, message: str | None = None) -> None:
    test.assertEqual(strict_json(actual), strict_json(expected), message)


def canonical_rows(rows: Sequence[Mapping[str, object]]) -> str:
    # Only the run_log hash envelope is sorted. JSON columns remain opaque strings.
    return json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


@contextmanager
def record_sql() -> Generator[set[str]]:
    """Record SQL issued by production callers, excluding fixture setup/readback.

    PostgreSQL-specific expressions remain covered by the source-text snapshot.
    No parameters or caller paths are persisted, and no Postgres connection opens.
    """
    statements: set[str] = set(); callers: dict[str, bool] = {}
    original = Store.sql
    def execute(store: Store, text: LiteralString, args: Sequence[object] = ()) -> "Cursor":
        if store.postgres:raise AssertionError('golden SQL capture must stay SQLite-only')
        frame = inspect.currentframe()
        if frame is None or frame.f_back is None:raise AssertionError('caller frame unavailable')
        filename = frame.f_back.f_code.co_filename
        del frame
        if filename not in callers:
            caller = Path(filename).resolve()
            callers[filename] = any(caller.is_relative_to(ROOT / directory) for directory in ('monitor', 'investigator'))
        if callers[filename]:
            statements.add(text)
        return original(store, text, args)
    with patch.object(Store, 'sql', execute):yield statements


def capture_with_sql[T](capture: Callable[[], T]) -> tuple[T, SQLCapture]:
    with record_sql() as statements:value = capture()
    return value, {'sqlite': sorted(statements)}


def messages_json(messages: Iterable[Mapping[str, object]]) -> list[str]:
    # Slack blocks are rendered data too: preserve their key order as opaque text.
    return [json.dumps(message, ensure_ascii=False, separators=(',', ':')) for message in messages]


def table(store: "StorePort", name: LiteralString, order: LiteralString) -> TableSnapshot:
    rows = [dict(r) for r in store.sql('SELECT * FROM ' + name + ' ORDER BY ' + order).fetchall()]
    dump = canonical_rows(rows).encode()
    if len(dump) > 32000 and name == 'run_log':
        return {'count': len(rows), 'sha256': hashlib.sha256(dump).hexdigest(),
                'sample': [rows[i] for i in sorted({0, len(rows)//2, len(rows)-1})]}
    return {'rows': rows}


def persisted(store: "StorePort") -> dict[str, TableSnapshot]:
    tables: tuple[tuple[LiteralString, LiteralString], ...] = (
        ('checkpoints', 'namespace'), ('calibration_freezes', 'namespace,at'),
        ('dry_notifications', 'seq,dedupe_key'), ('run_log', 'namespace,tick,detector'))
    return {name: table(store, name, order) for name, order in tables}


def capture_dryruns() -> DryrunCapture:
    stores: list[dict[str, TableSnapshot]] = []; cases: dict[str, DryrunCase] = {}
    history: list[dict[str, TableSnapshot]] = []; opened: list[SQLiteStore] = []; closed: set[SQLiteStore] = set()
    close = SQLiteStore.close
    initialize = SQLiteStore.__init__
    def capture_init(store: SQLiteStore, path: "str | PathLike[str]" = ":memory:") -> None:
        initialize(store, path)
        opened.append(store)
    def capture_close(store: SQLiteStore) -> None:
        if store not in closed:
            stores.append(persisted(store))
            closed.add(store)
        close(store)
    with patch.object(dryrun, 'HISTORY', None):
        with no_network(), patch.object(SQLiteStore, 'close', capture_close), \
                patch.object(SQLiteStore, '__init__', capture_init):
            for index, case in enumerate(dryrun.NAMES):
                stores.clear()
                messages = dryrun.execute(case)
                # crash-restart reopens svc.store while service() retains the old
                # store in its finally block. Capture and close that reopened store.
                for store in opened:
                    if store not in closed:capture_close(store)
                if index == 0:history = list(stores)
                current_history = dryrun.HISTORY
                if current_history is None:raise AssertionError('dry-run history was not captured')
                cases[case] = {'messages': messages_json(messages), 'stores': list(stores) if index >= 4 else [],
                               'history_names': list(current_history) if index < 4 else []}
            # The first four cases reference all three persisted history streams.
            current_history = dryrun.HISTORY
            if current_history is None:raise AssertionError('dry-run history was not captured')
            histories = dict(zip(current_history, history))
        return {'histories': histories, 'cases': cases}


def capture_extra_store() -> ExtraCapture:
    class Events:
        @staticmethod
        def http(*args: object, **kwargs: object) -> object:
            _ = args, kwargs
            raise AssertionError('history must use fixture aggregates')
        def read(self, kind: str, cutoff: int, orders: "OrderRead | None") -> object:
            _ = cutoff, orders
            return dict(health=healthy(), ingestion=ingestion(),
                        hourly=dict(cohort=1000, conv_eg=30, conv_any=31, traffic=200),
                        diagnostics={'page': [{'label': '/eg41', 'people': 1000}]})[kind]
    class Orders:
        deadline: float = float('inf')
        def read(self, cutoff: int, full_day: bool = True, failures: "list[ReadFailureEntry] | None" = None) -> "OrderRead":
            _ = cutoff, full_day, failures
            raise AssertionError('history must use warehouse aggregates')
    with no_network():
        store = ClockStore()
        try:
            source = LiveSource(Events(), Orders(), clock=lambda:TICK, store=store)
            for hourly in (False, True):
                _ = source.historical(TICK - 86400, hourly)
                # Also pin cache round trip, not only INSERT encoding.
                _ = source.historical(TICK - 86400, hourly)
            from monitor.runner import initial
            from monitor.outbox import drain
            state = initial('strict')
            entry = dict(key='offline:strict-001:initial:1', incident_id='offline:strict-001',
                         action='initial', seq=1, detector='order_outage', mode='strict',
                         time=TICK, severity='P1', values={'state': 'alert', 'cart_people_60m': 30,
                                                         'eg_orders_60m': 0}, context={})
            assert store.acquire('fixture')
            store.commit('offline:strict', 'fixture', 0, TICK, state, [entry],  # pyright: ignore[reportArgumentType]  known runner checkpoint versus CommitState contract mismatch; see !138
                         [(TICK, 'order_outage', entry['values'])], live=True)
            store.release('fixture')
            notifier = DryRunNotifier()
            _ = drain(store, notifier, SimulatedWatchdog(), TICK, live=True)
            return {'aggregate_cache': table(store, 'aggregate_cache', 'tick,kind,revision'),
                    'notifications': table(store, 'notifications', 'seq,dedupe_key'),
                    'messages': messages_json(notifier.messages)}
        finally:store.close()


def capture_scripted() -> dict[str, str]:
    from investigator import harness
    with no_network(), TemporaryDirectory() as tmp, patch.object(harness, 'OUTPUT', Path(tmp)), \
            patch('investigator.agent.datetime', FixedDatetime), \
            patch('investigator.tools.time', SimpleNamespace(monotonic=lambda:100.0)):
        result = harness.execute('sep22-meta-surge', 'scripted')
        assert result['validation_problems'] == [], result['validation_problems']
        return {path.name: path.read_text() for path in sorted(Path(tmp).iterdir())}


def capture_investigations() -> InvestigationCapture:
    from investigator.agent import ScriptedTransport
    from investigator.runtime import run as investigate
    from investigator.store import Investigations
    from investigator.tools import Toolbox
    class Box(Toolbox):
        @override
        def __init__(self, *, packet: "Packet", budget: int, deadline: float,
                     store: "StorePort", namespace: str) -> None:
            _ = packet, deadline, store, namespace
            super().__init__(budget)
        @override
        def _call(self, name: str, args: "ToolArguments") -> object:
            _ = name, args
            return {'status': 'not_recorded'}
    answer = dict(summary='The cause remains undetermined.', likely=[],
                  undetermined=[dict(question='What changed?', blocked_by='Unavailable change history')],
                  actions=[dict(owner='analytics', action='Check purchase-event construction.',
                                why='Validate the measurement inputs.')])
    with no_network(), patch('investigator.runtime.enabled', return_value=True), \
            patch('investigator.agent.datetime', FixedDatetime), \
            patch('investigator.tools.time', SimpleNamespace(monotonic=lambda:100.0)):
        store = ClockStore()
        try:
            repo = Investigations(store); repo.migrate()
            _ = repo.activate_and_admit()
            payload = dict(incident_id='offline:strict-001', detector='measurement', time=TICK,
                           action='initial', mode='strict', severity='P1',
                           values={'state': 'alert', 'reasons': ['capture_unavailable_read']}, context={})
            _ = store.sql('INSERT INTO notifications (dedupe_key,incident_id,action,seq,payload,status,message_ts) '
                      + 'VALUES (?,?,?,?,?,?,?)', ('offline:initial:1', payload['incident_id'], 'initial', 1,
                                               json.dumps(payload), 'sent', f'{TICK:.6f}'))
            notifier = InvestigationNotifier()
            outcome = investigate(store=store, transport=ScriptedTransport([{'answer': answer}]),
                                  toolbox_factory=Box, notifier=notifier)
            return {'outcome': outcome, 'investigations': table(store, 'investigations', 'incident_id'),
                    'messages': messages_json(notifier.messages)}
        finally:store.close()


def continue_checkpoint(row: LegacyCheckpoint) -> ContinuedCapture:
    with no_network():
        store = ClockStore(); source = FixtureSource(); notifier = DryRunNotifier()
        svc = Services(store, source, notifier, SimulatedWatchdog(), namespace=row['namespace'], phi_override=2.5)
        try:
            _ = store.sql('INSERT INTO checkpoints VALUES (?,?,?,?)', tuple(row[k] for k in ('namespace','version','tick','state')))
            outcomes: list[object] = []
            for offset in range(300, 2701, 300):
                source.failed = 'posthog' if offset in (1200, 1500) else None
                outcomes.append(run(row['tick'] + offset, svc))
            from monitor.core.detectors import Measurement, Calibration
            from monitor.core.incidents import Incidents
            state = object_value(loads(row['state']))
            loaded: dict[str, object] = {key: cls.from_state(state[key]).to_state() for key, cls in (
                ('measurement', Measurement), ('calibration', Calibration), ('incidents', Incidents))}
            return {'loaded': loaded, 'outcomes': outcomes, 'stores': persisted(store), 'messages': messages_json(notifier.messages)}
        finally:store.close()


def golden_json(name: str) -> "JSON":
    return loads((GOLDEN / name).read_text())
