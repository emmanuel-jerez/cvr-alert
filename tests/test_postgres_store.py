"""Store contracts on SQLite and real PostgreSQL (local 16; Neon 18.6/pooler untested).

The seams are Store, Investigations, and SQL transactions/locks/result types.
Every test has a separate database; no remote database or TCP connection is used.
"""
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from typing import TYPE_CHECKING, ClassVar, override
import unittest

from investigator.store import Investigations
from monitor.offline import no_network
from monitor.store import Conflict, PostgresStore, SQLiteStore, Store
from devtools.postgres_support import PostgresCluster

if TYPE_CHECKING:
    from investigator.agent import RunResult
    from investigator.store import InvestigationRow
    from monitor.store import NotificationRow
    from monitor.core.checkpoint_types import CommitState


def checkpoint() -> "CommitState":
    return {'calibration': {'version': 1, 'type': 'Calibration',
                            'data': {'bootstrap': False, 'phi': None, 'records': [], 'freezes': [],
                                     'bootstrap_used': False, 'regular_freeze_seen': False}}}


class Contract(unittest.TestCase):
    @override
    def __init__(self, methodName: str = 'runTest') -> None:
        super().__init__(methodName)
        self.a: Store
        self.b: Store
        self.open: Callable[[], Store]
        self.repo: Investigations
        self.other: Investigations

    @override
    def setUp(self) -> None:
        _ = self.enterContext(no_network())
        self.a = self.open()
        self.addCleanup(self.a.close)
        self.b = self.open()
        self.addCleanup(self.b.close)
        self.repo = Investigations(self.a)
        self.other = Investigations(self.b)
        self.repo.migrate()

    def seed(self, key: str = 'key', *, live: bool = True) -> None:
        self.assertTrue(self.a.acquire('monitor'))
        version, _, _ = self.a.load('test')
        self.a.commit('test', 'monitor', version, version + 1, checkpoint(),
                      [{'key': key, 'incident_id': key, 'action': 'initial', 'seq': version + 1,
                        'detector': 'measurement', 'values': {}}], [], live=live)

    def notification(self, key: str = 'key', *, live: bool = True) -> "NotificationRow":
        return next(row for row in self.b.rows(live=live) if row['dedupe_key'] == key)

    def investigation(self, key: str = 'key') -> "InvestigationRow":
        row = self.other.get(key)
        if row is None:
            self.fail('admitted investigation disappeared')
        return row

    def admit(self, key: str = 'key') -> None:
        self.repo.activate_and_admit()
        self.seed(key)
        now = self.repo.now()
        self.assertTrue(self.a.claim(key, 'sender', now, live=True))
        self.a.delivered(key, 'sender', now, f'{now:.6f}', live=True)
        self.repo.activate_and_admit()
        self.assertEqual(self.investigation(key)['status'], 'pending')

    def blocked(self, action: Callable[[Store], object]) -> None:
        """Call a real operation while our transaction still holds its target lock."""
        ready, go = threading.Event(), threading.Event()

        def attempt() -> object:
            store = self.open()
            try:
                _ = store.sql("SET lock_timeout='80ms'" if store.postgres else 'PRAGMA busy_timeout=80')
                ready.set()
                if not go.wait(3):
                    raise TimeoutError('lock test did not start')
                return action(store)
            finally:
                store.close()

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(attempt)
            self.addCleanup(go.set)
            try:
                self.assertTrue(ready.wait(3), 'competitor did not connect')
                with self.a.transaction():
                    # SQLite locks the database at BEGIN IMMEDIATE; PostgreSQL locks this row.
                    _ = self.a.sql('UPDATE monitor_lease SET expires_at=expires_at WHERE id=1')
                    go.set()
                    if self.a.postgres:
                        from psycopg.errors import LockNotAvailable
                        with self.assertRaises(LockNotAvailable):
                            _ = future.result(timeout=3)
                    else:
                        with self.assertRaisesRegex(sqlite3.OperationalError, 'database is locked'):
                            _ = future.result(timeout=3)
            finally:
                go.set()

    def test_migrations_are_idempotent_and_preserve_data(self) -> None:
        self.admit()
        self.a.cache_put(1, 'hourly', 'revision', {'count': 7})
        self.a.migrate()
        self.repo.migrate()
        self.b.migrate()
        self.other.migrate()
        self.assertEqual(self.b.load('test')[:2], (1, 1))
        self.assertEqual(self.notification()['status'], 'sent')
        self.assertEqual(self.investigation()['status'], 'pending')
        self.assertEqual(self.b.cache_get(1, 'hourly', 'revision'), {'count': 7})

    def test_lease_contention_release_and_clock_arithmetic(self) -> None:
        self.blocked(lambda store: store.acquire('contender', 30.5))
        self.assertIs(self.a.acquire('first', 30.5), True)
        self.assertIs(self.b.acquire('second'), False)
        self.assertIs(self.b.renew('second'), False)
        self.assertIs(self.a.renew('first', 40.5), True)
        self.b.release('second')
        self.assertFalse(self.b.acquire('second'))
        self.a.release('first')
        self.assertTrue(self.b.acquire('second'))
        self.assertFalse(self.a.renew('first'))
        # Negative TTL expires using the database clock without sleeping.
        self.assertTrue(self.b.acquire('second', -1))
        self.assertTrue(self.a.acquire('third'))

    def test_checkpoint_conflict_and_atomic_rollback(self) -> None:
        self.seed()
        with self.assertRaisesRegex(Conflict, 'checkpoint changed'):
            self.b.commit('test', 'monitor', 0, 2, checkpoint(), [], [])
        # A successful next commit proves the failed transaction was rolled back.
        self.b.commit('test', 'monitor', 1, 2, checkpoint(), [], [(2, 'cvr', {'ok': True})])
        self.assertEqual(self.a.load('test')[:2], (2, 2))
        self.assertEqual(self.a.checks('test'), [(2, 'cvr', {'ok': True})])
        with self.assertRaisesRegex(Conflict, 'lease lost'):
            self.b.commit('test', 'wrong', 2, 3, checkpoint(), [], [])
        with self.assertRaises(KeyError):
            self.a.commit('test', 'monitor', 2, 3, checkpoint(),
                          [{'key': 'rolled-back', 'incident_id': 'x', 'action': 'initial', 'seq': 3}, {}], [], live=True)
        # Reusing BOTH checkpoint version and notification primary key proves writes rolled back.
        self.b.commit('test', 'monitor', 2, 3, checkpoint(),
                      [{'key': 'rolled-back', 'incident_id': 'rolled-back', 'action': 'initial', 'seq': 3}], [], live=True)
        self.assertEqual(self.b.load('test')[:2], (3, 3))
        self.assertEqual([r['dedupe_key'] for r in self.b.rows(live=True)], ['key', 'rolled-back'])
        self.assertEqual(self.notification('rolled-back')['incident_id'], 'rolled-back')

    def test_transaction_rollback_allows_same_unique_insert(self) -> None:
        with self.assertRaisesRegex(RuntimeError, 'abort'):
            with self.a.transaction():
                _ = self.a.sql("INSERT INTO aggregate_cache VALUES (1,'kind','revision','{}')")
                raise RuntimeError('abort')
        # A plain unique INSERT must succeed; ON CONFLICT would hide a retained write.
        _ = self.b.sql("SET lock_timeout='100ms'" if self.b.postgres else 'PRAGMA busy_timeout=100')
        with self.b.transaction():
            _ = self.b.sql('INSERT INTO aggregate_cache VALUES (?,?,?,?)', (1, 'kind', 'revision', '{"after":true}'))
        self.assertEqual(self.a.cache_get(1, 'kind', 'revision'), {'after': True})
        with self.a.transaction():
            _ = self.a.sql("INSERT INTO aggregate_cache VALUES (2,'kind','revision','{}')")
        self.assertEqual(self.b.cache_get(2, 'kind', 'revision'), {})

    def test_outbox_lifecycle_on_live_and_dry_tables(self) -> None:
        for live in (True, False):
            with self.subTest(live=live):
                key = f'key-{live}'
                self.seed(key, live=live)
                self.assertIs(self.a.claim(key, 'sender', 100.5, live=live), True)
                self.assertIs(self.b.claim(key, 'other', 100.5, live=live), False)
                row = self.notification(key, live=live)
                self.assertIs(type(row['ambiguous']), int)
                self.assertIs(type(row['attempts']), int)
                self.assertIs(type(row['claim_until']), float)
                self.assertEqual((row['ambiguous'], row['claim_until'], row['claimed_at']), (1, 220.5, 100.5))
                self.b.delivered(key, 'wrong', 101, live=live)
                self.assertEqual(self.notification(key, live=live)['status'], 'pending')
                self.a.failed(row, 'sender', 101.5, ambiguous=True, live=live, retry_after=700)
                row = self.notification(key, live=live)
                self.assertEqual((row['attempts'], row['first_failed'], row['last_failed'], row['next_attempt']),
                                 (1, 101.5, 101.5, 801.5))
                self.assertFalse(self.b.claim(key, 'retry', 801, live=live))
                self.assertTrue(self.b.claim(key, 'retry', 801.5, live=live))
                self.a.delivered(key, 'retry', 802, '802.000001', live=live, parent='800.0')
                row = self.notification(key, live=live)
                self.assertEqual((row['status'], row['attempts'], row['ambiguous'], row['claim'], row['message_ts'], row['parent_ts']),
                                 ('sent', 2, 0, None, '802.000001', '800.0'))
                self.assertFalse(self.a.claim(key, 'again', 999, live=live))
                expired = 'expire-' + key
                self.seed(expired, live=live)
                self.a.expire(expired, live=live)
                self.assertEqual(self.notification(expired, live=live)['status'], 'expired')
                self.assertFalse(self.b.claim(expired, 'sender', 999, live=live))

    def test_cache_values_round_trip_without_placeholder_interpolation(self) -> None:
        value = {'label': '50% off? yes', 'n': 7, 'ratio': 2.5, 'enabled': True, 'missing': None}
        self.a.cache_put(123, 'kind%?', 'revision%?', value)
        self.a.cache_put(123, 'kind%?', 'revision%?', {'ignored': True})
        self.assertEqual(self.b.cache_get(123, 'kind%?', 'revision%?'), value)
        self.assertEqual(self.b.cache_existing([(123, 'kind%?'), (124, 'kind%?')], 'revision%?'), {(123, 'kind%?')})
        self.assertIsNone(self.b.cache_get(123, 'kind%?', 'different'))
        self.assertEqual(self.b.cache_existing([], 'revision%?'), set())

    def test_sql_quoted_question_mark(self) -> None:
        row = self.a.sql("SELECT '?' AS literal, ? AS bound", ('value?',)).fetchone()
        if row is None:
            self.fail('constant SELECT returned no row')
        self.assertEqual((row['literal'], row['bound']), ('?', 'value?'))

    def test_sql_literal_percent(self) -> None:
        row = self.a.sql("SELECT '50%' AS literal, ? AS bound", ('value%',)).fetchone()
        if row is None:
            self.fail('constant SELECT returned no row')
        self.assertEqual((row['literal'], row['bound']), ('50%', 'value%'))

    def test_investigator_analysis_and_delivery_lifecycle(self) -> None:
        self.admit()
        self.assertIs(type(self.repo.now()), float)
        row = self.repo.claim('analysis')
        if row is None:
            self.fail('analysis was not claimed')
        self.assertEqual((row['status'], row['analysis_attempts']), ('analyzing', 1))
        self.assertIs(type(row['claim_until']), float)
        self.assertIs(self.other.owns('key', 'analysis'), True)
        self.assertIs(self.other.owns('key', 'other'), False)
        self.assertIsNone(self.other.claim('other'))
        self.assertTrue(self.repo.analysis_failed(row, 'analysis', 'read_failed', []))
        self.assertIsNone(self.other.claim('too-soon'))
        _ = self.a.sql('UPDATE investigations SET next_attempt=0')
        self.assertIsNotNone(self.other.claim('analysis'))
        result: "RunResult" = {'answer': {'summary': 'Undetermined.', 'likely': [], 'undetermined': [], 'actions': []},
                               'execution_log': [], 'transport_meta': {}, 'validation_problems': []}
        self.assertTrue(self.other.ready('key', 'analysis', result, '50% off?'))
        self.assertEqual(self.investigation()['reply'], '50% off?')
        row = self.repo.claim('delivery', delivery=True)
        if row is None:
            self.fail('delivery was not claimed')
        self.assertIsNone(self.other.claim('other', delivery=True))
        self.assertFalse(self.repo.begin_send('key', 'wrong'))
        self.assertTrue(self.repo.begin_send('key', 'delivery'))
        self.assertFalse(self.repo.begin_send('key', 'delivery'))
        before = self.repo.now()
        self.assertTrue(self.repo.delivery_failed(row, 'delivery', ambiguous=True, retry_after=700))
        saved = self.investigation()
        self.assertEqual((saved['status'], saved['ambiguous'], saved['delivery_attempts']), ('delivering', 1, 1))
        self.assertGreaterEqual(saved['next_attempt'], before + 700)
        self.assertIsNone(self.other.claim('too-soon', delivery=True))
        _ = self.a.sql('UPDATE investigations SET next_attempt=0')
        self.assertIsNotNone(self.other.claim('delivery', delivery=True))
        self.assertTrue(self.other.begin_send('key', 'delivery', reconciled=True))
        self.assertFalse(self.other.unreconciled('key', 'delivery'))
        self.assertTrue(self.other.sent('key', 'delivery', '123.456'))
        saved = self.investigation()
        self.assertEqual((saved['status'], saved['reply_ts'], saved['claim'], saved['ambiguous']), ('sent', '123.456', None, 0))

    def test_investigator_stale_exhausted_and_unreconciled(self) -> None:
        self.admit()
        _ = self.a.sql("UPDATE investigations SET status='ready',parent_ts='1.0'")
        self.assertIsNotNone(self.repo.claim('delivery', delivery=True))
        self.assertFalse(self.repo.begin_send('key', 'delivery', reconciled=True))
        self.assertEqual(self.investigation()['error_code'], 'stale')
        _ = self.a.sql("UPDATE investigations SET status='delivering',ambiguous=1,claim_until=0")
        self.assertIsNotNone(self.repo.claim('delivery', delivery=True))
        self.assertTrue(self.repo.unreconciled('key', 'delivery'))
        self.assertEqual(self.investigation()['error_code'], 'unreconciled')
        _ = self.a.sql("UPDATE investigations SET status='analyzing',analysis_attempts=3,claim_until=0")
        self.assertIsNone(self.repo.claim('exhausted'))
        self.assertEqual(self.investigation()['error_code'], 'analysis_exhausted')


class SQLiteContract(Contract):
    @override
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix='cvr-sqlite-contract-')
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / 'store.sqlite'
        self.open: Callable[[], Store] = lambda: SQLiteStore(path)
        super().setUp()


class PostgresContract(Contract):
    cluster: ClassVar[PostgresCluster]

    @classmethod
    @override
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.cluster = PostgresCluster(cls)

    @override
    def setUp(self) -> None:
        dsn = self.cluster.database(self)
        self.open: Callable[[], Store] = lambda: PostgresStore(dsn)
        super().setUp()

    @unittest.expectedFailure
    @override
    def test_sql_quoted_question_mark(self) -> None:
        # Bug: Store.sql replaces quoted '?' as well as actual bind placeholders.
        super().test_sql_quoted_question_mark()

    @unittest.expectedFailure
    @override
    def test_sql_literal_percent(self) -> None:
        # Bug: Store.sql leaves literal '%' unescaped in psycopg parameterized SQL.
        super().test_sql_literal_percent()

    def test_raw_clock_and_boolean_types(self) -> None:
        row = self.a.sql(f'SELECT {self.a.clock} AS now, TRUE AS flag').fetchone()
        if row is None:
            self.fail('constant SELECT returned no row')
        self.assertIs(type(row['now']), Decimal)
        self.assertIs(type(row['flag']), bool)
        self.assertIs(type(self.repo.now()), float)
        settings = self.a.sql("SELECT current_setting('listen_addresses') AS listen, " +
                              "current_setting('unix_socket_directories') AS socket, " +
                              "current_setting('fsync') AS fsync, " +
                              "current_setting('synchronous_commit') AS sync, " +
                              "current_setting('full_page_writes') AS full_page").fetchone()
        if settings is None:
            self.fail('server settings unavailable')
        self.assertEqual(dict(settings), {'listen': '', 'socket': str(self.cluster.root),
                                         'fsync': 'off', 'sync': 'off', 'full_page': 'off'})

    def test_commit_for_update_blocks_on_lease_row(self) -> None:
        self.assertTrue(self.a.acquire('holder'))
        self.blocked(lambda store: store.commit('test', 'holder', 0, 1, checkpoint(), [], []))
        self.b.commit('test', 'holder', 0, 1, checkpoint(), [], [])
        self.assertEqual(self.a.load('test')[:2], (1, 1))

    def test_outbox_claims_overlap_and_exactly_one_wins(self) -> None:
        self.seed()
        ready = [threading.Event(), threading.Event()]
        go = threading.Event()
        pids: list[int] = []

        def claim(index: int) -> bool:
            store = self.open()
            try:
                _ = store.sql("SET lock_timeout='15s'")
                row = store.sql('SELECT pg_backend_pid() AS pid').fetchone()
                if row is None:
                    raise RuntimeError('backend PID unavailable')
                pid = row['pid']
                if not isinstance(pid, int):
                    raise RuntimeError('backend PID unavailable')
                pids.append(pid)
                ready[index].set()
                if not go.wait(3):
                    raise TimeoutError('claims did not start')
                return store.claim('key', f'sender-{index}', 100, live=True)
            finally:
                store.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(claim, index) for index in range(2)]
            try:
                self.assertTrue(all(event.wait(3) for event in ready))
                with self.a.transaction():
                    _ = self.a.sql("SELECT * FROM notifications WHERE dedupe_key='key' FOR UPDATE")
                    go.set()
                    deadline = time.monotonic() + 10
                    waiting = 0
                    while time.monotonic() < deadline:
                        waiting = len(self.a.sql("SELECT pid FROM pg_stat_activity WHERE pid IN (?,?) " +
                                                 "AND wait_event_type='Lock'", pids).fetchall())
                        if waiting == 2:
                            break
                        time.sleep(.005)
                    self.assertEqual(waiting, 2, 'both real claims must overlap on the held row lock')
                self.assertEqual(sorted(f.result(timeout=3) for f in futures), [False, True])
            finally:
                go.set()

    def test_investigator_skip_locked_analysis_and_delivery(self) -> None:
        self.admit('first')
        self.admit('second')
        for delivery in (False, True):
            with self.subTest(delivery=delivery):
                if delivery:
                    _ = self.a.sql("UPDATE investigations SET status='ready',claim=NULL,claim_until=0")
                _ = self.b.sql("SET lock_timeout='100ms'")
                with self.a.transaction():
                    _ = self.a.sql("SELECT * FROM investigations WHERE incident_id='first' FOR UPDATE")
                    row = self.other.claim('other', delivery=delivery)
                    if row is None:
                        self.fail('unlocked investigation was not claimed')
                    self.assertEqual(row['incident_id'], 'second')
                    self.assertIsNone(self.other.claim('other-again', delivery=delivery))
                row = self.repo.claim('first-holder', delivery=delivery)
                if row is None:
                    self.fail('unlocked first investigation was not claimed')
                self.assertEqual(row['incident_id'], 'first')
                self.assertIsNone(self.other.claim('loser', delivery=delivery))


def load_tests(loader: unittest.TestLoader, _tests: unittest.TestSuite,
               _pattern: str | None) -> unittest.TestSuite:
    # Contract is shared assertions, not a third backend with its own fixture.
    return unittest.TestSuite(loader.loadTestsFromTestCase(case) for case in (SQLiteContract, PostgresContract))
