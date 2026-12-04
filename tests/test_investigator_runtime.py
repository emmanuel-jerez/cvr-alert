"""Production lifecycle exercised with SQLite, synthetic intents and fake providers only."""
from collections.abc import Mapping, Sequence
from email.message import Message
from datetime import datetime
from decimal import Decimal
import io
import itertools
import json
from math import inf
import sqlite3
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from typing import TYPE_CHECKING, LiteralString, Never, NotRequired, TypedDict, Unpack, final, override, TypeGuard
from unittest.mock import patch
from urllib.request import Request

from monitor.decode import loads
from monitor.narrowing import is_array, is_object
from monitor.http import DeliveryFailure
from monitor.offline import no_network
from monitor.routing import TECH_CONTACT
from monitor.slack import DryRunNotifier
from monitor.store import SQLiteStore, PostgresStore
from investigator.agent import ResponsesTransport, run as analyze
from investigator.budget import DeadlineExceeded
from investigator.packet import live
from investigator.runtime import InvestigatorSlack, enabled, run, deliver
from investigator.store import Investigations
from investigator.tools import Toolbox, LiveToolbox

if TYPE_CHECKING:
    from monitor.narrowing import JSON
    from monitor.ports import DeadlineNotifier
    from monitor.store import Cursor, Row, Store
    from investigator.agent import RunResult, Transport
    from investigator.packet import Intent, IntentContext, Packet
    from investigator.runtime import RunState, ToolboxFactory
    from investigator.schema import Answer
    from investigator.tool_support import ToolArguments

    class SeedChanges(TypedDict, total=False):
        dedupe_key: str
        action: str
        seq: int
        status: str
        parent_ts: str | None
        message_ts: str | None

    class PrivateContext(IntentContext):
        email: NotRequired[str]


ENV = dict(MONITOR_MODE='live', VERCEL_ENV='production', MONITOR_POSTING_ENABLED='true',
           INVESTIGATOR_POSTING_ENABLED='true', CRON_SECRET='synthetic')
TICK = int(datetime.fromisoformat('2026-09-29T13:05:00-07:00').timestamp())


def required[T](value: T | None) -> T:
    """Fail where an existing test already requires a non-null value."""
    if value is None:
        raise AssertionError('expected a non-null test value')
    return value


def object_value(value: object) -> Mapping[str, object]:
    if not is_object(value):
        raise AssertionError('expected a JSON object')
    return value


def array_value(value: object) -> Sequence[object]:
    if not is_array(value):
        raise AssertionError('expected a JSON array')
    return value


def is_stored_fixture_intent(value: "JSON") -> TypeGuard["Intent"]:
    """Validate the complete seed payload without rebuilding its nested JSON."""
    if not is_object(value) or set(value) != {
            'incident_id', 'detector', 'time', 'action', 'mode', 'severity', 'values', 'context'}:
        return False
    if not all(isinstance(value[key], str)
               for key in ('incident_id', 'detector', 'action', 'mode', 'severity')):
        return False
    if not isinstance(value['time'], (int, float)):
        return False
    values, context = value['values'], value['context']
    if not is_object(context) or context:
        return False
    if not is_object(values) or set(values) != {'state', 'reasons'}:
        return False
    reasons = values['reasons']
    return (isinstance(values['state'], str) and is_array(reasons)
            and all(isinstance(reason, str) for reason in reasons))


def is_tuple(value: object) -> TypeGuard[tuple[object, ...]]:
    return isinstance(value, tuple)


def mock_kwargs(call: object) -> Mapping[str, object]:
    if not is_tuple(call) or len(call) != 2:
        raise AssertionError('expected a recorded mock call')
    return object_value(call[1])


def row_values(row: "Row | None") -> tuple[object, ...]:
    row = required(row)
    return tuple(row[key] for key in row.keys())


def first_value(cursor: "Cursor") -> object:
    return row_values(cursor.fetchone())[0]


class ClockStore(SQLiteStore):
    @override
    def __init__(self, path: str = ':memory:', now: float = TICK) -> None:
        self.now: float = now
        super().__init__(path)
        # A literal SQL expression keeps the Store contract; the function returns
        # the same floating-point clock value formerly interpolated into SQL.
        connection = self.connection
        if not isinstance(connection, sqlite3.Connection):
            raise AssertionError('expected a SQLite test connection')
        connection.create_function('test_clock', 0, lambda: float(self.now))

    @property
    @override
    def clock(self) -> LiteralString:
        return 'test_clock()'


def intent(ident: str = 'live:strict:strict-001', detector: str = 'measurement',
           at: float = TICK) -> "Intent":
    return {'incident_id': ident, 'detector': detector, 'time': at, 'action': 'initial', 'mode': 'strict',
            'severity': 'P1', 'values': {'state': 'alert', 'reasons': ['capture_unavailable_read']},
            'context': {}}


def seed(store: ClockStore, ident: str = 'live:strict:strict-001', ts: str | None = None,
         **changes: "Unpack[SeedChanges]") -> None:
    row: dict[LiteralString, object] = {
        'dedupe_key': ident + ':initial:1', 'incident_id': ident, 'action': 'initial', 'seq': 1,
        'payload': json.dumps(intent(ident)), 'status': 'sent', 'parent_ts': None,
        'message_ts': ts or f'{store.now - 1:.6f}',
    }
    # Changes are test-owned column names; preserve the supplied update order.
    for key in ('dedupe_key', 'action', 'seq', 'status', 'parent_ts', 'message_ts'):
        if key in changes:
            row[key] = changes.get(key)
    _ = store.sql('INSERT INTO notifications (' + ','.join(row) + ') VALUES (' +
                  ','.join('?' for _ in row) + ')', tuple(row.values()))


def answer() -> "Answer":
    return {'summary': 'The cause remains undetermined.', 'likely': [],
            'undetermined': [{'question': 'What changed?', 'blocked_by': 'Unavailable change history'}],
            'actions': [{'owner': 'analytics', 'action': 'Check purchase-event construction.',
                         'why': 'Validate the measurement inputs.'}]}


def sqlite_connection(store: SQLiteStore) -> sqlite3.Connection:
    connection = store.connection
    if not isinstance(connection, sqlite3.Connection):
        raise AssertionError('expected a SQLite test connection')
    return connection


class FakeNotifier(DryRunNotifier):
    deadline: float = inf


class FakeBox(Toolbox):
    @override
    def __init__(self, packet: "Packet | None" = None, budget: int = 10, deadline: float = inf,
                 *, store: "Store | None" = None, namespace: str | None = None) -> None:
        super().__init__(budget)
        self.packet: "Packet | None" = packet
        self.deadline: float = deadline
        self.store: "Store | None" = store
        self.namespace: str | None = namespace

    @override
    def _call(self, name: str, args: "ToolArguments") -> object:
        _ = args
        return {'status': 'error' if name == 'slack_context' else 'not_recorded'}


def fake_box(box: Toolbox) -> FakeBox:
    if not isinstance(box, FakeBox):
        raise AssertionError('expected the runtime fake toolbox')
    return box


class FakeModel:
    def __init__(self, owner: "RuntimeTests", value: object = None) -> None:
        self.owner: RuntimeTests = owner
        self.value: object = value
        self.packet: Mapping[str, object]
        self.box: Toolbox
        self.budget: int

    def run(self, packet: "Packet | Mapping[str, object]", toolbox: Toolbox,
            budget: int) -> tuple[object, dict[str, object]]:
        self.owner.models += 1
        self.packet, self.box, self.budget = packet, toolbox, budget
        return self.value or answer(), {'model': 'fake', 'effort': 'medium'}


class MigrationTests(unittest.TestCase):
    def test_monitor_migrations_exclude_investigator_and_own_migration_is_idempotent(self) -> None:
        for postgres in (False, True):
            with self.subTest(postgres=postgres), no_network():
                backing = SQLiteStore()
                self.addCleanup(backing.close)
                # Exercise PostgresStore's actual migration method over an offline
                # SQLite connection fake; no psycopg connection or service call.
                store = PostgresStore.__new__(PostgresStore) if postgres else backing
                if postgres:
                    store.connection = backing.connection
                store.migrate()
                def objects() -> set[object]:
                    return {r['name'] for r in backing.sql('SELECT name FROM sqlite_master')}
                self.assertIn('notifications', objects())
                self.assertFalse({'investigator_activation', 'investigations', 'investigations_due'} & objects())
                repo = Investigations(store)
                repo.migrate()
                self.assertTrue({'investigator_activation', 'investigations', 'investigations_due'} <= objects())
                _ = backing.sql('INSERT INTO investigator_activation VALUES (1,123)')
                repo.migrate()
                self.assertEqual(first_value(backing.sql('SELECT activated_at FROM investigator_activation')), 123)
                self.assertFalse(sqlite_connection(backing).in_transaction)


@final
class RuntimeTests(unittest.TestCase):
    def decoded_intent(self, raw: str) -> "Intent":
        value = loads(raw)
        if not is_stored_fixture_intent(value):
            self.fail('expected stored fixture intent')
        return value

    def incident_id(self, value: "Intent") -> str:
        if 'incident_id' not in value:
            self.fail('expected fixture incident ID')
        return value['incident_id']

    @override
    def __init__(self, methodName: str = 'runTest') -> None:
        super().__init__(methodName)
        self.store: ClockStore
        self.repo: Investigations
        self.notifier: FakeNotifier
        self.models: int

    @override
    def setUp(self) -> None:
        guard = no_network(); guard.__enter__(); self.addCleanup(guard.__exit__, None, None, None)
        env = patch.dict(os.environ, ENV, clear=True); env.__enter__(); self.addCleanup(env.__exit__, None, None, None)
        self.store = ClockStore(); self.addCleanup(self.store.close)
        self.repo = Investigations(self.store)
        self.repo.migrate()
        self.repo.activate_and_admit()
        self.store.now += 2
        self.notifier = FakeNotifier()
        self.models = 0

    def model(self, value: object = None) -> FakeModel:
        return FakeModel(self, value)

    def tick(self, *, started: float | None = None, transport: "Transport | None" = None,
             toolbox_factory: "ToolboxFactory" = FakeBox,
             notifier: "DeadlineNotifier | None" = None) -> "RunState":
        return run(started=started, store=self.store, transport=transport or self.model(),
                   toolbox_factory=toolbox_factory, notifier=notifier or self.notifier)

    def admitted(self, ident: str = 'live:strict:strict-001') -> str:
        seed(self.store, ident)
        self.repo.activate_and_admit()
        return ident

    def ready(self) -> str:
        ident = self.admitted()
        _ = self.repo.claim('analysis')
        packet = live(intent())
        result = analyze(packet, FakeBox(), self.model(), budget=10)
        from investigator.render import render
        _ = self.repo.ready(ident, 'analysis', result, render(result['answer'], [], packet, result['transport_meta']))
        return ident

    def test_pre_change_reply_is_replaced_for_delivery_without_rewriting_record(self) -> None:
        from investigator.render import render, render_blocks
        ident = self.ready()
        old_reply = 'Old ingestion report. Checked: slack_context. Owner: analytics.'
        _ = self.store.sql('UPDATE investigations SET reply=? WHERE incident_id=?', (old_reply, ident))
        row = required(self.repo.get(ident))
        inputs = (loads(required(row['answer'])),
                  [object_value(entry) for entry in array_value(loads(required(row['execution_log'])))],
                  live(self.decoded_intent(row['payload'])), object_value(loads(required(row['transport_meta']))))
        with patch('investigator.runtime.investigate', side_effect=AssertionError('model must not run')):
            _ = self.tick()
        message = self.notifier.messages[0]
        self.assertEqual(message['text'], render(*inputs))
        self.assertEqual(message['blocks'], render_blocks(*inputs))
        self.assertEqual(message['parent'], row['parent_ts'])
        self.assertNotEqual(message['text'], old_reply)
        self.assertEqual(message['text'].count(f'<@{TECH_CONTACT}>'), 1)
        saved = required(self.repo.get(ident))
        for field in ('answer', 'execution_log', 'reply'):
            self.assertEqual(saved[field], row[field])

    def test_delivery_text_render_failure_uses_stored_reply_without_blocks(self) -> None:
        ident = self.ready()
        stored = required(self.repo.get(ident))['reply']
        with patch('investigator.runtime.render', side_effect=ValueError('private body')), \
                patch('investigator.runtime.render_blocks') as render_blocks, \
                self.assertLogs('investigator.runtime', level='ERROR') as logs:
            _ = self.tick()
        render_blocks.assert_not_called()
        self.assertEqual(self.notifier.messages[0]['text'], stored)
        self.assertIsNone(self.notifier.messages[0]['blocks'])
        self.assertEqual(logs.output, ['ERROR:investigator.runtime:Investigation blocks failed: ValueError'])
        self.assertTrue(all(record.exc_info is None for record in logs.records))

    def test_delivery_block_failure_keeps_validated_reply_and_logs_only_class(self) -> None:
        ident = self.ready()
        # A distinct stored reply proves a block-only failure sends it, not fresh text.
        reply = 'Stored reply kept for block failure.'
        _ = self.store.sql('UPDATE investigations SET reply=? WHERE incident_id=?', (reply, ident))
        with patch('investigator.runtime.render_blocks', side_effect=RuntimeError('private body')), \
                self.assertLogs('investigator.runtime', level='ERROR') as logs:
            _ = self.tick()
        self.assertEqual(required(self.repo.get(ident))['status'], 'sent')
        self.assertEqual(self.notifier.messages[0]['text'], reply)
        self.assertIsNone(self.notifier.messages[0]['blocks'])
        self.assertEqual(self.models, 1)
        self.assertEqual(logs.output, ['ERROR:investigator.runtime:Investigation blocks failed: RuntimeError'])
        self.assertTrue(all(record.exc_info is None for record in logs.records))

    def test_delivery_packet_rebuild_failure_keeps_text(self) -> None:
        ident = self.ready()
        with patch('investigator.runtime.packet_from_intent', side_effect=KeyError('private')), \
                self.assertLogs('investigator.runtime', level='ERROR'):
            _ = self.tick()
        self.assertEqual(required(self.repo.get(ident))['status'], 'sent')
        self.assertIsNone(self.notifier.messages[0]['blocks'])
        self.assertEqual(self.models, 1)

    def test_all_gate_combinations_disable_before_database_or_provider(self) -> None:
        keys = list(ENV)[:4]
        for choices in itertools.product(('unset', 'disabled', 'enabled'), repeat=4):
            env = {key: ENV[key] if choice == 'enabled' else 'disabled'
                   for key, choice in zip(keys, choices) if choice != 'unset'}
            if all(choice == 'enabled' for choice in choices):
                self.assertTrue(enabled(env)); continue
            with self.subTest(choices=choices), patch.dict(os.environ, env, clear=True), \
                    patch('investigator.runtime.PostgresStore') as db, \
                    patch.object(Investigations, 'migrate') as migrate, \
                    patch('investigator.runtime.ResponsesTransport') as model:
                self.assertEqual(run(), {'state': 'disabled'})
                db.assert_not_called(); model.assert_not_called(); migrate.assert_not_called()
        for key in keys:
            env = dict(ENV); env[key] = ENV[key].upper()
            self.assertFalse(enabled(env))

    def test_preview_cannot_claim_or_activate_shared_production_database(self) -> None:
        ident = self.admitted()
        with patch.dict(os.environ, {'VERCEL_ENV': 'preview'}), patch.object(self.repo, 'claim') as claim:
            self.assertEqual(self.tick()['state'], 'disabled')
            claim.assert_not_called()
        self.assertEqual(required(self.repo.get(ident))['analysis_attempts'], 0)
        self.assertEqual(self.models, 0)
        empty = ClockStore(); self.addCleanup(empty.close)
        with patch.dict(os.environ, {'VERCEL_ENV': 'preview'}):
            _ = run(store=empty)
        self.assertIsNone(empty.sql("SELECT name FROM sqlite_master WHERE name='investigator_activation'").fetchone())

    def test_activation_persists_and_admission_requires_both_bounds(self) -> None:
        self.store.now += 8000
        candidates = [('before-activation', TICK - 1), ('stale', TICK + 1),
                      ('fresh', self.store.now - 10), ('future', self.store.now + 1)]
        for ident, at in candidates:
            seed(self.store, ident, ts=f'{at:.6f}')
        self.repo.activate_and_admit()
        self.assertEqual([r['incident_id'] for r in self.store.sql('SELECT * FROM investigations')], ['fresh'])
        self.assertEqual(first_value(self.store.sql('SELECT activated_at FROM investigator_activation')), TICK)
        self.store.now += 7201
        _ = self.tick()
        self.assertEqual(required(self.repo.get('fresh'))['status'], 'sent')
        self.assertEqual(len(self.notifier.messages), 1)

    def test_first_enabled_run_does_not_backfill_even_recent_posts(self) -> None:
        fresh = ClockStore(); self.addCleanup(fresh.close)
        seed(fresh, ts=f'{TICK - 1}.000000')
        _ = run(store=fresh, transport=self.model(), toolbox_factory=FakeBox, notifier=self.notifier)
        self.assertEqual(self.models, 0)
        self.assertEqual(first_value(fresh.sql('SELECT count(*) FROM investigations')), 0)

    def test_selection_excludes_dry_unsent_updates_threaded_and_missing_ts(self) -> None:
        variants: list[SeedChanges] = [{'status': 'pending'}, {'action': 'recovery'},
                                      {'parent_ts': '123.0'}, {'message_ts': None},
                                      {'message_ts': 'malformed'}]
        for index, fields in enumerate(variants):
            seed(self.store, str(index), **fields)
        _ = self.store.sql("INSERT INTO dry_notifications (dedupe_key,incident_id,action,seq,payload,status,message_ts) " +
                       "VALUES ('dry','dry','initial',1,'{}','sent',?)", (f'{self.store.now - 1}.0',))
        _ = self.tick()
        self.assertEqual(self.models, 0)
        self.assertEqual(first_value(self.store.sql('SELECT count(*) FROM investigations')), 0)

    def test_one_analysis_per_run_dedupes_initials_and_never_touches_monitor_state(self) -> None:
        first = self.admitted()
        seed(self.store, first, dedupe_key='duplicate-initial', seq=2)
        seed(self.store, 'second', seq=3)
        before = list(map(row_values, self.store.sql('SELECT * FROM notifications')))
        lease = row_values(self.store.sql('SELECT * FROM monitor_lease').fetchone())
        model = self.model(); _ = self.tick(transport=model)
        self.assertEqual(self.models, 1)
        self.assertEqual(model.budget, 10)
        self.assertIs(fake_box(model.box).store, self.store)
        self.assertEqual(fake_box(model.box).namespace, 'live:strict')
        self.assertEqual(object_value(array_value(model.packet['preflight_evidence'])[0])['status'], 'error')
        self.assertNotIn('Failed: slack_context', self.notifier.messages[0]['text'])
        stored_log = array_value(loads(required(required(self.repo.get(first))['execution_log'])))
        self.assertTrue(any(object_value(e)['name']=='slack_context' and object_value(e)['status']=='error' for e in stored_log))
        self.assertEqual(loads(required(required(self.repo.get(first))['answer'])), answer())
        self.assertEqual(required(self.repo.get(first))['status'], 'sent')
        self.assertEqual(len(self.notifier.messages), 1)
        self.assertEqual(self.notifier.messages[0]['parent'], f'{self.store.now - 1:.6f}')
        _ = self.tick(); _ = self.tick()
        self.assertEqual(self.models, 2); self.assertEqual(len(self.notifier.messages), 2)
        self.assertEqual(before, list(map(row_values, self.store.sql('SELECT * FROM notifications'))))
        self.assertEqual(lease, row_values(self.store.sql('SELECT * FROM monitor_lease').fetchone()))
        for table in ('checkpoints', 'run_log', 'delivery_attempts'):
            self.assertEqual(first_value(self.store.sql('SELECT count(*) FROM ' + table)), 0)

    def test_crashes_on_claim_count_and_third_expired_attempt_fails(self) -> None:
        ident = self.admitted()
        for attempt in (1, 2, 3):
            row = required(self.repo.claim(str(attempt)))
            self.assertEqual(row['analysis_attempts'], attempt)
            self.store.now += 331
        self.assertIsNone(self.repo.claim('fourth'))
        self.assertEqual(required(self.repo.get(ident))['status'], 'failed')
        _ = self.tick(); self.assertEqual(self.models, 0); self.assertEqual(self.notifier.messages, [])

    def test_expired_owner_cannot_save_fail_or_post_after_reclaim(self) -> None:
        ident = self.admitted()
        row = required(self.repo.claim('old'))
        self.assertIsNone(self.repo.claim('other'))
        self.store.now += 331
        self.assertEqual(required(self.repo.claim('new'))['analysis_attempts'], 2)
        self.assertFalse(self.repo.update(ident, 'old', {'status': 'ready'}))
        self.assertFalse(self.repo.analysis_failed(row, 'old', 'deadline', []))
        deliver(self.repo, row, 'old', self.notifier, time.monotonic() + 30)
        self.assertEqual(self.notifier.messages, [])
        self.assertEqual(required(self.repo.get(ident))['claim'], 'new')

    def test_sqlite_two_connections_compete_for_same_claim(self) -> None:
        with TemporaryDirectory() as tmp:
            a = ClockStore(str(Path(tmp) / 'state')); b = ClockStore(str(Path(tmp) / 'state'))
            try:
                ar, br = Investigations(a), Investigations(b)
                ar.migrate()
                ar.activate_and_admit(); a.now += 2; b.now = a.now
                seed(a); ar.activate_and_admit()
                self.assertIsNotNone(ar.claim('a')); self.assertIsNone(br.claim('b'))
                a.now += 331; b.now = a.now
                self.assertIsNotNone(br.claim('b')); self.assertFalse(ar.owns(self.incident_id(intent()), 'a'))
            finally:
                a.close(); b.close()

    def test_original_validation_failure_never_persists_or_posts_redacted_answer(self) -> None:
        ident = self.admitted(); unsafe = answer(); unsafe['summary'] = 'a@example.test'
        _ = self.tick(transport=self.model(unsafe))
        row = required(self.repo.get(ident))
        self.assertEqual(row['status'], 'failed'); self.assertEqual(row['error_code'], 'validation_rejected')
        self.assertIsNone(row['answer']); self.assertIsNone(row['reply'])
        self.assertNotIn('a@example.test', json.dumps(row)); self.assertEqual(self.notifier.messages, [])

    def test_analysis_failure_retries_at_most_three_times(self) -> None:
        ident = self.admitted()
        class Broken:
            def run(self, packet: "Packet | Mapping[str, object]", toolbox: Toolbox,
                    budget: int) -> Never:
                _ = packet, toolbox, budget
                raise RuntimeError('private provider body')
        for attempt in (1, 2, 3):
            _ = self.tick(transport=Broken()); self.store.now += 300
            self.assertEqual(required(self.repo.get(ident))['analysis_attempts'], attempt)
        self.assertEqual(required(self.repo.get(ident))['status'], 'failed')
        self.assertNotIn('private provider body', json.dumps(required(self.repo.get(ident))))
        _ = self.tick(); self.assertEqual(self.models, 0)

    def test_ambiguous_send_reconciles_after_freshness_without_model_or_duplicate(self) -> None:
        ident = self.admitted(); self.notifier.lose_response = True
        _ = self.tick(); self.assertEqual(required(self.repo.get(ident))['status'], 'delivering')
        self.store.now += 21601
        with patch.object(self.notifier, 'lookup', wraps=self.notifier.lookup) as lookup:
            _ = self.tick(); lookup.assert_called_once()
        self.assertEqual(required(self.repo.get(ident))['status'], 'sent')
        self.assertEqual(self.models, 1); self.assertEqual(len(self.notifier.messages), 1)

    def test_failed_lookup_does_not_authorize_resend(self) -> None:
        ident = self.admitted(); self.notifier.lose_response = True; _ = self.tick(); self.store.now += 21601
        with patch.object(self.notifier, 'lookup', side_effect=DeliveryFailure(False)):
            _ = self.tick()
        self.assertEqual(required(self.repo.get(ident))['ambiguous'], 1)
        self.assertEqual(required(self.repo.get(ident))['status'], 'delivering')
        self.assertEqual(len(self.notifier.messages), 1); self.assertEqual(self.models, 1)

    def test_internal_error_after_acceptance_reconciles_without_second_post(self) -> None:
        ident = self.admitted(); messages: list[JSON] = []; methods: list[str] = []
        def http(url: str, body: Mapping[str, object], headers: Mapping[str, str],
                 *, form: bool = False) -> "JSON":
            _ = headers, form
            method = url.rsplit('/', 1)[-1]; methods.append(method)
            if method == 'chat.postMessage':
                messages.append({'ts': '123.1', 'metadata': loads(json.dumps(body['metadata']))})
                return {'ok': False, 'error': 'internal_error'}
            self.assertEqual(method, 'conversations.replies')
            return {'ok': True, 'messages': messages}
        notifier = InvestigatorSlack('synthetic', http)
        _ = self.tick(notifier=notifier)
        self.assertEqual(required(self.repo.get(ident))['ambiguous'], 1)
        self.store.now += 300
        _ = self.tick(notifier=notifier)
        self.assertEqual(methods, ['chat.postMessage', 'conversations.replies'])
        self.assertEqual(required(self.repo.get(ident))['status'], 'sent')
        self.assertEqual(len(messages), 1)

    def test_ambiguous_lookup_after_24_hours_caps_failure_and_miss_but_accepts_hit(self) -> None:
        ident = self.ready(); _ = self.repo.claim('dead', delivery=True)
        _ = self.repo.begin_send(ident, 'dead')
        self.store.now = float(required(self.repo.get(ident))['parent_ts']) + 86400.000001
        original = required(self.repo.get(ident))
        for outcome in ('failure', 'miss', 'hit'):
            with self.subTest(outcome=outcome):
                _ = self.store.sql("UPDATE investigations SET status='delivering',ambiguous=1,claim=NULL,claim_until=0,next_attempt=0 WHERE incident_id=?", (ident,))
                lookup_patch = (patch.object(self.notifier, 'lookup', side_effect=DeliveryFailure(False))
                                if outcome == 'failure' else
                                patch.object(self.notifier, 'lookup', return_value='123.1' if outcome == 'hit' else None))
                with lookup_patch as lookup:
                    _ = self.tick(); lookup.assert_called_once()
                row = required(self.repo.get(ident))
                self.assertEqual(row['status'], 'sent' if outcome == 'hit' else 'failed')
                self.assertEqual(row['error_code'], None if outcome == 'hit' else 'unreconciled')
                self.assertEqual(row['analysis_attempts'], original['analysis_attempts'])
                self.assertEqual(self.notifier.messages, [])
                self.assertIsNone(self.repo.claim('again', delivery=True))

    def test_24_hour_cap_is_strict_and_requires_current_owner(self) -> None:
        ident = self.ready(); _ = self.repo.claim('old', delivery=True)
        _ = self.repo.begin_send(ident, 'old')
        self.store.now = float(required(self.repo.get(ident))['parent_ts']) + 86400
        row = required(self.repo.claim('new', delivery=True))
        with patch.object(self.notifier, 'lookup', side_effect=DeliveryFailure(False)):
            deliver(self.repo, row, 'new', self.notifier, time.monotonic() + 30)
        self.assertEqual(required(self.repo.get(ident))['status'], 'delivering')
        self.store.now += 1000
        _ = self.repo.claim('latest', delivery=True)
        self.assertFalse(self.repo.unreconciled(ident, 'old'))
        self.assertFalse(self.repo.unreconciled(ident, 'new'))
        self.assertEqual(required(self.repo.get(ident))['claim'], 'latest')

    def test_stale_unsent_reply_fails_without_lookup_or_send(self) -> None:
        ident = self.ready(); self.store.now += 21600
        with patch.object(self.notifier, 'lookup') as lookup:
            _ = self.tick(); lookup.assert_not_called()
        row = required(self.repo.get(ident))
        self.assertEqual((row['status'], row['error_code'], row['ambiguous']), ('failed', 'stale', 0))
        self.assertIsNone(row['claim']); self.assertEqual(self.notifier.messages, [])
        _ = self.tick(); self.assertEqual(self.models, 1)

    def test_exactly_six_hours_allows_first_send(self) -> None:
        ident = self.ready()
        self.store.now = float(required(self.repo.get(ident))['parent_ts']) + 21600
        _ = self.tick()
        self.assertEqual(required(self.repo.get(ident))['status'], 'sent')
        self.assertEqual(len(self.notifier.messages), 1)

    def test_microsecond_past_six_hours_is_stale(self) -> None:
        ident = self.ready()
        self.store.now = float(required(self.repo.get(ident))['parent_ts']) + 21600.000001
        _ = self.tick()
        self.assertEqual(required(self.repo.get(ident))['error_code'], 'stale')
        self.assertEqual(self.notifier.messages, [])

    def test_definitive_send_failure_cannot_retry_after_six_hours(self) -> None:
        ident = self.admitted()
        with patch.object(self.notifier, 'send', side_effect=DeliveryFailure(False)):
            _ = self.tick()
        self.assertEqual(required(self.repo.get(ident))['ambiguous'], 0)
        self.store.now += 21600
        _ = self.tick()
        self.assertEqual(required(self.repo.get(ident))['error_code'], 'stale')
        self.assertEqual(self.notifier.messages, []); self.assertEqual(self.models, 1)

    def test_stale_ambiguous_miss_fails_only_after_reconciliation(self) -> None:
        ident = self.ready(); _ = self.repo.claim('dead', delivery=True)
        self.assertTrue(self.repo.begin_send(ident, 'dead'))
        self.store.now += 21600
        self.assertIsNotNone(self.repo.claim('next', delivery=True))
        # Store refuses to expire or resend uncertainty without a confirmed miss.
        self.assertFalse(self.repo.begin_send(ident, 'next'))
        row = required(self.repo.get(ident))
        self.assertEqual((row['status'], row['ambiguous']), ('delivering', 1))
        with patch.object(self.notifier, 'lookup', wraps=self.notifier.lookup) as lookup:
            deliver(self.repo, row, 'next', self.notifier, time.monotonic() + 30)
            lookup.assert_called_once()
        row = required(self.repo.get(ident))
        self.assertEqual((row['status'], row['error_code'], row['ambiguous']), ('failed', 'stale', 0))
        self.assertEqual(self.notifier.messages, [])

    def test_age_is_rechecked_after_lookup_and_expired_owner_cannot_expire(self) -> None:
        ident = self.ready(); _ = self.repo.claim('dead', delivery=True)
        _ = self.repo.begin_send(ident, 'dead')
        self.store.now = float(required(self.repo.get(ident))['parent_ts']) + 21599
        row = required(self.repo.claim('new', delivery=True))
        def lookup(*args: object) -> None:
            _ = args
            self.store.now += 2
            self.assertFalse(self.repo.begin_send(ident, 'dead', reconciled=True))
            self.assertEqual(required(self.repo.get(ident))['claim'], 'new')
            return None
        with patch.object(self.notifier, 'lookup', side_effect=lookup):
            deliver(self.repo, row, 'new', self.notifier, time.monotonic() + 30)
        self.assertEqual(required(self.repo.get(ident))['error_code'], 'stale')
        self.assertEqual(self.notifier.messages, [])

    def test_crash_after_send_before_database_ack_reconciles(self) -> None:
        ident = self.admitted()
        with patch.object(Investigations, 'sent', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt): _ = self.tick()
        self.assertEqual(required(self.repo.get(ident))['ambiguous'], 1)
        self.store.now += 331; _ = self.tick()
        self.assertEqual(required(self.repo.get(ident))['status'], 'sent')
        self.assertEqual(self.models, 1); self.assertEqual(len(self.notifier.messages), 1)

    def test_crash_before_send_then_complete_lookup_absence_allows_send(self) -> None:
        ident = self.ready(); _ = self.repo.claim('dead', delivery=True)
        self.assertTrue(self.repo.begin_send(ident, 'dead'))
        self.store.now += 331
        with patch.object(self.notifier, 'lookup', wraps=self.notifier.lookup) as lookup:
            _ = self.tick(); lookup.assert_called_once()
        self.assertEqual(required(self.repo.get(ident))['status'], 'sent'); self.assertEqual(len(self.notifier.messages), 1)
        self.assertEqual(self.models, 1)

    def test_definitive_send_failure_reuses_reply_and_respects_retry_after(self) -> None:
        ident = self.admitted()
        with patch.object(self.notifier, 'send', side_effect=DeliveryFailure(False, 1200)):
            _ = self.tick()
        row = required(self.repo.get(ident)); reply = row['reply']
        self.assertEqual(row['status'], 'ready'); self.assertEqual(row['next_attempt'], self.store.now + 1200)
        self.store.now += 1199; _ = self.tick(); self.assertEqual(self.notifier.messages, [])
        self.store.now += 1; _ = self.tick()
        self.assertEqual(self.notifier.messages[0]['text'], reply); self.assertEqual(self.models, 1)

    def test_postgres_decimal_clock_accepts_fractional_retry_after(self) -> None:
        from types import SimpleNamespace
        ident = self.ready(); row = required(self.repo.claim('deliver', delivery=True))
        original = self.store.sql
        def sql(statement: LiteralString, args: Sequence[object] = ()) -> "Cursor | SimpleNamespace":
            if statement.endswith(' AS now'):
                return SimpleNamespace(fetchone=lambda: {'now': Decimal(str(self.store.now))})
            return original(statement, args)
        with patch.object(self.store, 'sql', side_effect=sql):
            self.assertTrue(self.repo.delivery_failed(row, 'deliver', True, retry_after=1200.5))
        self.assertEqual(required(self.repo.get(ident))['next_attempt'], self.store.now + 1200.5)

    def test_decimal_clock_admits_equal_timestamp_and_binds_portable_retry_time(self) -> None:
        from types import SimpleNamespace
        now = Decimal(self.store.now) + Decimal('0.000003')
        ident = self.incident_id(intent())
        seed(self.store, ts=str(now))
        original = self.store.sql
        def sql(statement: LiteralString, args: Sequence[object] = ()) -> "Cursor | SimpleNamespace":
            if statement.endswith(' AS now'):
                return SimpleNamespace(fetchone=lambda: {'now': now})
            return original(statement, args)
        with patch.object(self.store, 'sql', side_effect=sql):
            self.repo.activate_and_admit()
            self.assertIsNotNone(self.repo.get(ident))
            row = required(self.repo.claim('analysis'))
            self.assertTrue(self.repo.analysis_failed(row, 'analysis', 'deadline', []))
        self.assertEqual(required(self.repo.get(ident))['next_attempt'], float(now) + 300)

    def test_network_dependencies_run_outside_transactions_and_escape_broadcast_mentions(self) -> None:
        _ = self.admitted(); outer = self
        class Box(FakeBox):
            @override
            def _call(self, name: str, args: "ToolArguments") -> object:
                outer.assertFalse(sqlite_connection(outer.store).in_transaction)
                return super()._call(name, args)
        send = self.notifier.send
        def post(key: str, text: str, parent: str | None = None,
                 blocks: Sequence[Mapping[str, object]] | None = None) -> str:
            self.assertFalse(sqlite_connection(self.store).in_transaction)
            return send(key, text, parent=parent, blocks=blocks)
        value = answer(); value['summary'] = 'Text includes <!channel>, <!here> and <!subteam^example>.'
        with patch.object(self.notifier, 'send', side_effect=post):
            _ = self.tick(transport=self.model(value), toolbox_factory=Box)
        text = self.notifier.messages[0]['text']
        self.assertNotIn('<!', text); self.assertEqual(text.count(f'<@{TECH_CONTACT}>'),1)
        self.assertNotIn('<@',text.replace(f'<@{TECH_CONTACT}>',''))
        self.assertIn('&lt;!channel&gt;', text)

    def test_deadline_counts_handler_time_and_retries_without_post(self) -> None:
        ident = self.admitted(); elapsed = [100.0]; outer = self
        class Slow:
            def run(self, packet: "Packet | Mapping[str, object]", toolbox: Toolbox,
                    budget: int) -> tuple[object, dict[str, object]]:
                _ = packet, budget
                outer.assertEqual(fake_box(toolbox).deadline, 290)  # handler started at 50, analysis ends at +240
                elapsed[0] = 290
                return answer(), {'model': 'fake', 'effort': 'medium'}
        with patch('time.monotonic', side_effect=lambda: elapsed[0]):
            _ = self.tick(started=50, transport=Slow())
        self.assertEqual(required(self.repo.get(ident))['error_code'], 'deadline')
        self.assertEqual(required(self.repo.get(ident))['status'], 'pending'); self.assertEqual(self.notifier.messages, [])
        self.store.now += 300; _ = self.tick(); self.assertEqual(required(self.repo.get(ident))['status'], 'sent')

    def test_gate_disabled_between_analysis_and_delivery_never_posts(self) -> None:
        ident = self.admitted()
        ready = Investigations.ready
        def disable(repository: Investigations, incident_id: str, holder: str,
                    result: "RunResult", reply: str) -> bool:
            saved = ready(repository, incident_id, holder, result, reply)
            os.environ['INVESTIGATOR_POSTING_ENABLED'] = 'false'
            return saved
        with patch('investigator.store.Investigations.ready', new=disable):
            _ = self.tick()
            self.assertEqual(self.notifier.messages, []); self.assertEqual(required(self.repo.get(ident))['status'], 'ready')
        self.assertEqual(self.models, 1)
        os.environ['INVESTIGATOR_POSTING_ENABLED'] = 'true'; _ = self.tick()
        self.assertEqual(len(self.notifier.messages), 1); self.assertEqual(required(self.repo.get(ident))['status'], 'sent')
        self.assertEqual(self.models, 1)


class ProviderBoundaryTests(unittest.TestCase):
    @override
    def setUp(self) -> None:
        guard = no_network(); guard.__enter__(); self.addCleanup(guard.__exit__, None, None, None)

    def test_slack_write_error_classification(self) -> None:
        for error in ('internal_error', 'fatal_error', 'unknown_error', 'service_unavailable', '500', None,
                      'channel_not_found', 'not_in_channel', 'invalid_auth', 'msg_too_long', 'ratelimited'):
            with self.subTest(error=error), patch.dict(os.environ, ENV, clear=True):
                def http(url: str, body: Mapping[str, object], headers: Mapping[str, str],
                         *, form: bool = False) -> "JSON":
                    _ = url, body, headers, form
                    return {'ok': False, 'error': error}
                slack = InvestigatorSlack('synthetic', http)
                with self.assertRaises(DeliveryFailure) as caught:
                    _ = slack.send('key', 'reply', parent='123.0')
                self.assertEqual(caught.exception.ambiguous, error not in InvestigatorSlack.DEFINITE_REJECTIONS)

    def test_responses_timeout_caps_every_roundtrip_and_output_tokens(self) -> None:
        clock = [0]; requests: list[tuple[float, object]] = []
        def http(url: str, body: Mapping[str, object], headers: Mapping[str, str], timeout: float) -> object:
            _ = url, headers
            requests.append((timeout, body['max_output_tokens']))
            if len(requests) == 1:
                clock[0] = 130
                return dict(id='r1', model='fake', status='completed', output=[dict(type='function_call',
                            name='slack_context', call_id='c1', arguments=json.dumps({'window': live(intent())['windows']['default']}))])
            return dict(id='r2', model='fake', status='completed', output=[dict(type='message',
                        content=[dict(type='output_text', text=json.dumps(answer()))])])
        with patch('time.monotonic', side_effect=lambda: clock[0]):
            _ = analyze(live(intent()), FakeBox(), ResponsesTransport('synthetic', http=http, deadline=240), budget=10)
        self.assertEqual(requests, [(120, 16384), (110, 16384)])

    def test_responses_deadline_overrun_stops_before_another_tool_or_request(self) -> None:
        clock = [0]; calls: list[int] = []
        def http(url: str, body: Mapping[str, object], headers: Mapping[str, str], timeout: float) -> object:
            _ = url, body, headers, timeout
            calls.append(1); clock[0] = 11
            return dict(status='completed', output=[])
        with patch('time.monotonic', side_effect=lambda: clock[0]), self.assertRaises(DeadlineExceeded):
            _ = analyze(live(intent()), FakeBox(), ResponsesTransport('synthetic', http=http, deadline=10))
        self.assertEqual(calls, [1])

    def test_live_deadline_reaches_posthog_shopify_and_slack(self) -> None:
        env = {key: 'synthetic' for key in LiveToolbox.REQUIRED_ENV}
        packet = live(intent()); window = packet['windows']['default']
        for tool in ('posthog_errors', 'posthog_ingestion', 'shopify_changes', 'slack_context'):
            requests: list[tuple[str, float]] = []
            def opened(request: Request, timeout: float) -> Never:
                requests.append((request.full_url, timeout))
                raise TimeoutError('private body')
            with self.subTest(tool=tool), patch('time.monotonic', return_value=100), \
                    patch('monitor.http.urlopen', side_effect=opened):
                box = LiveToolbox(env=env, packet=packet, deadline=105)
                self.assertEqual(box.call(tool, {'window': window})['status'], 'error')
            self.assertEqual(len(requests), 1); self.assertEqual(requests[0][1], 5)

    def test_pagination_cannot_reset_deadline(self) -> None:
        env = {key: 'synthetic' for key in LiveToolbox.REQUIRED_ENV}; clock = [100]; calls: list[int] = []
        def http(url: str, body: Mapping[str, object] | None = None,
                 headers: Mapping[str, str] | None = None, form: bool = False) -> "JSON":
            _ = url, body, headers, form
            calls.append(1); clock[0] = 106
            return {'ok': True, 'messages': [], 'response_metadata': {'next_cursor': 'next'}}
        with patch('time.monotonic', side_effect=lambda: clock[0]):
            box = LiveToolbox(env=env, http=http, deadline=105)
            self.assertEqual(box.call('slack_context', {'window': live(intent())['windows']['default']})['status'], 'error')
        self.assertEqual(calls, [1])

    def test_strict_slack_lookup_rejects_incomplete_or_malformed_pages(self) -> None:
        cases: list[JSON] = [{'ok': True}, {'ok': True, 'messages': [], 'has_more': True},
                 {'ok': True, 'messages': [], 'is_limited': True},
                 {'ok': True, 'messages': [None]}, {'ok': True, 'messages': [{}]},
                 {'ok': True, 'messages': [], 'response_metadata': {'next_cursor': 1}},
                 {'ok': True, 'messages': [{'ts': 123}]}]
        with patch.dict(os.environ, ENV, clear=True):
            for response in cases:
                with self.subTest(response=response), self.assertRaises(DeliveryFailure):
                    def http(url: str, body: Mapping[str, object], headers: Mapping[str, str],
                             *, form: bool = False) -> "JSON":
                        _ = url, body, headers, form
                        return response
                    _ = InvestigatorSlack('synthetic', http).lookup('key', '123.0')

    def test_slack_adapter_thread_metadata_gate_and_deadline(self) -> None:
        calls: list[tuple[str, Mapping[str, object]]] = []
        def http(url: str, body: Mapping[str, object], headers: Mapping[str, str],
                 *, form: bool = False) -> "JSON":
            _ = headers, form
            calls.append((url, body)); return {'ok': True, 'ts': '123.1'}
        with patch.dict(os.environ, ENV, clear=True):
            slack = InvestigatorSlack('synthetic', http)
            layout = [{'type': 'section', 'text': {'type': 'mrkdwn', 'text': '*Summary:* reply'}}]
            _ = slack.send('key', 'reply', parent='123.0', blocks=layout)
            self.assertEqual(calls[0][1]['blocks'], layout)
            self.assertEqual(calls[0][1]['text'], 'reply')
            self.assertEqual(calls[0][1]['channel'], 'C0EXAMPLE01')
            self.assertEqual(calls[0][1]['thread_ts'], '123.0')
            self.assertEqual(object_value(object_value(calls[0][1]['metadata'])['event_payload'])['dedupe_key'], 'key')
            os.environ['INVESTIGATOR_POSTING_ENABLED'] = 'false'
            with self.assertRaises(DeliveryFailure): _ = slack.send('key', 'reply', parent='123.0')
            self.assertEqual(len(calls), 1)
        with patch.dict(os.environ, ENV, clear=True), patch('time.monotonic', return_value=100), \
                patch('monitor.http.urlopen', side_effect=TimeoutError) as opened:
            slack = InvestigatorSlack('synthetic'); slack.deadline = 103
            with self.assertRaises(DeliveryFailure): _ = slack.send('key', 'reply', parent='123.0')
            self.assertEqual(mock_kwargs(opened.call_args)['timeout'], 3)


class PacketAndHandlerTests(unittest.TestCase):
    def test_traffic_windows_match_formatter_wall_hours_at_dst_transitions(self) -> None:
        for at, start, end, previous in (
            ('2026-11-01T02:05:00-08:00', '2026-11-01T01:00:00-07:00',
             '2026-11-01T02:00:00-08:00', '2026-11-01T00:00:00-07:00'),
            ('2026-03-08T03:05:00-07:00', '2026-03-08T02:00:00-08:00',
             '2026-03-08T03:00:00-07:00', '2026-03-08T01:00:00-08:00'),
            ('2026-03-08T04:05:00-07:00', '2026-03-08T03:00:00-07:00',
             '2026-03-08T04:00:00-07:00', '2026-03-08T02:00:00-08:00'),
        ):
            with self.subTest(at=at):
                entry = intent(detector='traffic', at=datetime.fromisoformat(at).timestamp())
                packet = live(entry)
                self.assertEqual(packet['windows']['default'], dict(start=start, end=end))
                self.assertEqual(required(packet['windows'].get('previous')), dict(start=previous, end=start))
                from monitor.formatting import span
                self.assertIn(span(datetime.fromisoformat(start), datetime.fromisoformat(end)), packet['alert_text'])

    def test_windows_midnight_clipping_and_elapsed_windows_across_dst(self) -> None:
        def packet(detector: str, at: str) -> "Packet":
            return live(intent(detector=detector, at=int(datetime.fromisoformat(at).timestamp())))
        self.assertEqual(packet('cvr', '2026-09-29T01:05:00-07:00')['windows']['default'],
                         dict(start='2026-09-29T00:00:00-07:00', end='2026-09-29T01:00:00-07:00'))
        for at, hours in (('2026-03-08T04:05:00-07:00', 2), ('2026-11-01T04:05:00-08:00', 4)):
            w = packet('cvr', at)['windows']['default']
            self.assertEqual((datetime.fromisoformat(w['end']) - datetime.fromisoformat(w['start'])).total_seconds(), hours * 3600)
        p = packet('traffic', '2026-11-01T01:05:00-08:00')
        self.assertEqual(p['windows']['default'], dict(start='2026-11-01T00:00:00-07:00', end='2026-11-01T01:00:00-08:00'))
        for detector, seconds in (('order_outage', 3600), ('measurement', 10800)):
            p = packet(detector, '2026-11-01T02:05:00-08:00'); w = p['windows']['default']
            self.assertEqual((datetime.fromisoformat(w['end']) - datetime.fromisoformat(w['start'])).total_seconds(), seconds)
        p = packet('measurement', '2026-09-29T00:00:00-07:00')
        self.assertEqual(p['windows']['default']['start'], '2026-09-28T21:00:00-07:00')
        self.assertEqual(required(p['windows'].get('pageviews'))['start'], '2026-09-28T23:30:00-07:00')
        self.assertEqual(required(p['windows'].get('ingestion'))['start'], '2026-09-28T23:45:00-07:00')

    def test_packet_preserves_previous_traffic_and_redacts(self) -> None:
        entry = intent(detector='traffic')
        context: "PrivateContext" = {'traffic_previous': {'visitors': 10, 'time': TICK - 3600},
                                    'email': 'a@example.test'}
        entry['context'] = context
        p = live(entry)
        self.assertEqual(object_value(p['context']['traffic_previous'])['visitors'], 10)
        self.assertEqual(p['time'], '2026-09-29T13:05:00-07:00')
        self.assertNotIn('a@example.test', json.dumps(p))
        self.assertIn('six-hour warehouse', ' '.join(p['limitations']))

    def test_traffic_previous_window_uses_delivered_context_hour_across_fall_back(self) -> None:
        entry = intent(detector='traffic', at=datetime.fromisoformat('2026-11-01T02:05:00-08:00').timestamp())
        entry['context'] = {'traffic_previous': {'time': entry['time'] - 3600}}
        self.assertEqual(required(live(entry)['windows'].get('previous')),
                         dict(start='2026-11-01T00:00:00-07:00', end='2026-11-01T01:00:00-08:00'))

    def test_handler_auth_disabled_and_safe_error(self) -> None:
        from api.cron.investigate import handler, authorized
        from api.cron.tick import authorized as tick_authorized
        with no_network(), patch.dict(os.environ, ENV, clear=True):
            for auth in (None, 'Bearer wrong', 'Bearer é', 'Bearer synthetic'):
                self.assertEqual(authorized(auth), tick_authorized(auth))
            for auth, code in ((None, 401), ('Bearer wrong', 401), ('Bearer synthetic', 200)):
                h = handler.__new__(handler); h.headers = Message(); h.wfile = io.BytesIO()
                if auth is not None:h.headers['Authorization'] = auth
                with patch.object(h, 'send_response') as status, patch.object(h, 'send_header'), \
                        patch.object(h, 'end_headers'), patch('api.cron.investigate.run', return_value={'state': 'idle'}) as worker:
                    h.do_GET(); status.assert_called_once_with(code)
                    self.assertEqual(worker.call_count, int(code == 200))
            h = handler.__new__(handler); h.headers = Message(); h.headers['Authorization'] = 'Bearer synthetic'; h.wfile = io.BytesIO()
            with patch.object(h, 'send_response') as status, patch.object(h, 'send_header'), patch.object(h, 'end_headers'):
                with patch.dict(os.environ, {'VERCEL_ENV': 'preview'}):
                    h.do_GET(); status.assert_called_with(503)
                with patch('api.cron.investigate.run', side_effect=RuntimeError('private body')), \
                        self.assertLogs('api.cron.investigate', level='ERROR') as logs:
                    h.do_GET()
                self.assertNotIn('private body', ' '.join(logs.output)); status.assert_called_with(500)


if __name__ == '__main__':
    _ = unittest.main()
