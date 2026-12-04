"""SQL arguments captured from unchanged Phase 8 code, before explicit joins.

The PostgreSQL branch executes on SQLite after translating only the clock and
lock suffix; captures contain the original SQL argument, before translation.
"""
from collections.abc import Callable, Mapping, Sequence
import hashlib
import json
import math
import sqlite3
from typing import TYPE_CHECKING, LiteralString, override
import unittest
from unittest.mock import patch

from investigator.store import Investigations
from monitor.offline import no_network
from test_investigator_runtime_parity import FixedStore, IDENT, PAYLOAD

if TYPE_CHECKING:
    from investigator.agent import RunResult
    from investigator.store import InvestigationRow
    from monitor.store import Cursor


# Captured before editing investigator/store.py; SQL is compared as UTF-8 bytes.
EXPECTED_SQL: tuple[str, ...] = (
    'BEGIN IMMEDIATE',
    'CREATE TABLE IF NOT EXISTS investigator_activation (id INTEGER PRIMARY KEY, activated_at DOUBLE PRECISION NOT NULL)',
    "\nCREATE TABLE IF NOT EXISTS investigations (\n    incident_id TEXT PRIMARY KEY, parent_ts TEXT NOT NULL, detector TEXT NOT NULL,\n    payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',\n    analysis_attempts INTEGER NOT NULL DEFAULT 0, delivery_attempts INTEGER NOT NULL DEFAULT 0,\n    claim TEXT, claim_until DOUBLE PRECISION NOT NULL DEFAULT 0,\n    next_attempt DOUBLE PRECISION NOT NULL DEFAULT 0, ambiguous INTEGER NOT NULL DEFAULT 0,\n    answer TEXT, execution_log TEXT, transport_meta TEXT, reply TEXT, reply_ts TEXT,\n    error_code TEXT, created_at DOUBLE PRECISION NOT NULL, updated_at DOUBLE PRECISION NOT NULL\n)",
    '\nCREATE INDEX IF NOT EXISTS investigations_due ON investigations (status, next_attempt, claim_until)',
    'COMMIT',
    'INSERT INTO investigator_activation (id,activated_at) VALUES (1,1790712302.0) ON CONFLICT(id) DO NOTHING',
    'SELECT activated_at FROM investigator_activation WHERE id=1',
    'SELECT 1790712302.0 AS now',
    "SELECT n.* FROM notifications n WHERE n.action='initial' AND n.status='sent' AND n.parent_ts IS NULL AND n.message_ts IS NOT NULL AND NOT EXISTS (SELECT 1 FROM investigations i WHERE i.incident_id=n.incident_id) ORDER BY n.seq",
    "UPDATE investigations SET status='failed',error_code='analysis_exhausted',claim=NULL,claim_until=0,updated_at=1790712302.0 WHERE status IN ('pending','analyzing') AND analysis_attempts>=3 AND claim_until<=1790712302.0",
    "SELECT * FROM investigations WHERE status IN ('pending','analyzing') AND next_attempt<=1790712302.0 AND claim_until<=1790712302.0 ORDER BY next_attempt,created_at,incident_id LIMIT 1",
    "SELECT * FROM investigations WHERE status IN ('ready','delivering') AND next_attempt<=1790712302.0 AND claim_until<=1790712302.0 ORDER BY next_attempt,created_at,incident_id LIMIT 1",
    'SELECT * FROM investigations WHERE incident_id=?',
    'SELECT incident_id FROM investigations WHERE incident_id=? AND claim=? AND claim_until>1790712302.0',
    'INSERT INTO investigations (incident_id,parent_ts,detector,payload,status,error_code,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(incident_id) DO NOTHING',
    'UPDATE investigations SET claim=?,claim_until=1790712302.0+?,status=?, analysis_attempts=analysis_attempts+1,updated_at=1790712302.0 WHERE incident_id=? AND claim_until<=1790712302.0',
    'UPDATE investigations SET status=?,updated_at=1790712302.0 WHERE incident_id=? AND claim=? AND claim_until>1790712302.0',
    'UPDATE investigations SET status=?,error_code=?,execution_log=?,next_attempt=?,claim=?,claim_until=?,updated_at=1790712302.0 WHERE incident_id=? AND claim=? AND claim_until>1790712302.0',
    'UPDATE investigations SET status=?,answer=?,execution_log=?,transport_meta=?,reply=?,error_code=?,next_attempt=?,claim=?,claim_until=?,updated_at=1790712302.0 WHERE incident_id=? AND claim=? AND claim_until>1790712302.0',
    'UPDATE investigations SET claim=?,claim_until=1790712302.0+?,status=?, delivery_attempts=delivery_attempts+1,updated_at=1790712302.0 WHERE incident_id=? AND claim_until<=1790712302.0',
    "UPDATE investigations SET status='failed',error_code='stale',ambiguous=0,claim=NULL,claim_until=0,updated_at=1790712302.0 WHERE incident_id=? AND claim=? AND claim_until>1790712302.0 AND status IN ('ready','delivering') AND (ambiguous=0 OR ?=1) AND CAST(parent_ts AS DOUBLE PRECISION)<1790712302.0-?",
    "UPDATE investigations SET status='delivering',ambiguous=1,updated_at=1790712302.0 WHERE incident_id=? AND claim=? AND claim_until>1790712302.0 AND status IN ('ready','delivering') AND (ambiguous=0 OR ?=1) AND CAST(parent_ts AS DOUBLE PRECISION)>=1790712302.0-?",
    'UPDATE investigations SET status=?,ambiguous=?,error_code=?,next_attempt=?,claim=?,claim_until=?,updated_at=1790712302.0 WHERE incident_id=? AND claim=? AND claim_until>1790712302.0',
    "UPDATE investigations SET status='failed',error_code='unreconciled',claim=NULL,claim_until=0,updated_at=1790712302.0 WHERE incident_id=? AND claim=? AND claim_until>1790712302.0 AND status='delivering' AND ambiguous=1 AND CAST(parent_ts AS DOUBLE PRECISION)<1790712302.0-?",
    'UPDATE investigations SET status=?,reply_ts=?,ambiguous=?,error_code=?,claim=?,claim_until=?,updated_at=1790712302.0 WHERE incident_id=? AND claim=? AND claim_until>1790712302.0',
    'UPDATE investigations SET ,updated_at=1790712302.0 WHERE incident_id=? AND claim=? AND claim_until>1790712302.0',
    'ROLLBACK',
    'UPDATE investigations SET missing_column=?,updated_at=1790712302.0 WHERE incident_id=? AND claim=? AND claim_until>1790712302.0',
    'BEGIN',
    'INSERT INTO investigator_activation (id,activated_at) VALUES (1,EXTRACT(EPOCH FROM clock_timestamp())) ON CONFLICT(id) DO NOTHING',
    'SELECT EXTRACT(EPOCH FROM clock_timestamp()) AS now',
    "UPDATE investigations SET status='failed',error_code='analysis_exhausted',claim=NULL,claim_until=0,updated_at=EXTRACT(EPOCH FROM clock_timestamp()) WHERE status IN ('pending','analyzing') AND analysis_attempts>=3 AND claim_until<=EXTRACT(EPOCH FROM clock_timestamp())",
    "SELECT * FROM investigations WHERE status IN ('pending','analyzing') AND next_attempt<=EXTRACT(EPOCH FROM clock_timestamp()) AND claim_until<=EXTRACT(EPOCH FROM clock_timestamp()) ORDER BY next_attempt,created_at,incident_id LIMIT 1 FOR UPDATE SKIP LOCKED",
    "SELECT * FROM investigations WHERE status IN ('ready','delivering') AND next_attempt<=EXTRACT(EPOCH FROM clock_timestamp()) AND claim_until<=EXTRACT(EPOCH FROM clock_timestamp()) ORDER BY next_attempt,created_at,incident_id LIMIT 1 FOR UPDATE SKIP LOCKED",
    'SELECT incident_id FROM investigations WHERE incident_id=? AND claim=? AND claim_until>EXTRACT(EPOCH FROM clock_timestamp())',
    'UPDATE investigations SET claim=?,claim_until=EXTRACT(EPOCH FROM clock_timestamp())+?,status=?, analysis_attempts=analysis_attempts+1,updated_at=EXTRACT(EPOCH FROM clock_timestamp()) WHERE incident_id=? AND claim_until<=EXTRACT(EPOCH FROM clock_timestamp())',
    'UPDATE investigations SET status=?,updated_at=EXTRACT(EPOCH FROM clock_timestamp()) WHERE incident_id=? AND claim=? AND claim_until>EXTRACT(EPOCH FROM clock_timestamp())',
    'UPDATE investigations SET status=?,error_code=?,execution_log=?,next_attempt=?,claim=?,claim_until=?,updated_at=EXTRACT(EPOCH FROM clock_timestamp()) WHERE incident_id=? AND claim=? AND claim_until>EXTRACT(EPOCH FROM clock_timestamp())',
    'UPDATE investigations SET status=?,answer=?,execution_log=?,transport_meta=?,reply=?,error_code=?,next_attempt=?,claim=?,claim_until=?,updated_at=EXTRACT(EPOCH FROM clock_timestamp()) WHERE incident_id=? AND claim=? AND claim_until>EXTRACT(EPOCH FROM clock_timestamp())',
    'UPDATE investigations SET claim=?,claim_until=EXTRACT(EPOCH FROM clock_timestamp())+?,status=?, delivery_attempts=delivery_attempts+1,updated_at=EXTRACT(EPOCH FROM clock_timestamp()) WHERE incident_id=? AND claim_until<=EXTRACT(EPOCH FROM clock_timestamp())',
    "UPDATE investigations SET status='failed',error_code='stale',ambiguous=0,claim=NULL,claim_until=0,updated_at=EXTRACT(EPOCH FROM clock_timestamp()) WHERE incident_id=? AND claim=? AND claim_until>EXTRACT(EPOCH FROM clock_timestamp()) AND status IN ('ready','delivering') AND (ambiguous=0 OR ?=1) AND CAST(parent_ts AS DOUBLE PRECISION)<EXTRACT(EPOCH FROM clock_timestamp())-?",
    "UPDATE investigations SET status='delivering',ambiguous=1,updated_at=EXTRACT(EPOCH FROM clock_timestamp()) WHERE incident_id=? AND claim=? AND claim_until>EXTRACT(EPOCH FROM clock_timestamp()) AND status IN ('ready','delivering') AND (ambiguous=0 OR ?=1) AND CAST(parent_ts AS DOUBLE PRECISION)>=EXTRACT(EPOCH FROM clock_timestamp())-?",
    'UPDATE investigations SET status=?,ambiguous=?,error_code=?,next_attempt=?,claim=?,claim_until=?,updated_at=EXTRACT(EPOCH FROM clock_timestamp()) WHERE incident_id=? AND claim=? AND claim_until>EXTRACT(EPOCH FROM clock_timestamp())',
    "UPDATE investigations SET status='failed',error_code='unreconciled',claim=NULL,claim_until=0,updated_at=EXTRACT(EPOCH FROM clock_timestamp()) WHERE incident_id=? AND claim=? AND claim_until>EXTRACT(EPOCH FROM clock_timestamp()) AND status='delivering' AND ambiguous=1 AND CAST(parent_ts AS DOUBLE PRECISION)<EXTRACT(EPOCH FROM clock_timestamp())-?",
    'UPDATE investigations SET status=?,reply_ts=?,ambiguous=?,error_code=?,claim=?,claim_until=?,updated_at=EXTRACT(EPOCH FROM clock_timestamp()) WHERE incident_id=? AND claim=? AND claim_until>EXTRACT(EPOCH FROM clock_timestamp())',
    'UPDATE investigations SET ,updated_at=EXTRACT(EPOCH FROM clock_timestamp()) WHERE incident_id=? AND claim=? AND claim_until>EXTRACT(EPOCH FROM clock_timestamp())',
    'UPDATE investigations SET missing_column=?,updated_at=EXTRACT(EPOCH FROM clock_timestamp()) WHERE incident_id=? AND claim=? AND claim_until>EXTRACT(EPOCH FROM clock_timestamp())',
)
EXPECTED_ORDER: dict[bool, tuple[int, ...]] = {
    False: (
        0, 1, 2, 3, 4, 0, 5, 6, 7, 8, 4, 0, 9, 10, 4, 0, 9, 11,
        4, 12, 13, 0, 5, 6, 7, 8, 14, 4, 0, 9, 10, 15, 12, 4, 13, 13,
        0, 16, 4, 12, 7, 0, 17, 4, 0, 9, 10, 15, 12, 4, 0, 18, 4, 0,
        9, 11, 19, 12, 4, 0, 20, 21, 4, 0, 20, 21, 4, 0, 20, 21, 4, 12,
        7, 0, 22, 4, 0, 9, 11, 19, 12, 4, 0, 20, 21, 4, 0, 23, 4, 0,
        24, 4, 0, 20, 4, 0, 23, 4, 0, 9, 10, 4, 0, 25, 26, 0, 27, 26,
    ),
    True: (
        28, 1, 2, 3, 4, 28, 29, 6, 30, 8, 4, 28, 31, 32, 4, 28, 31, 33,
        4, 12, 34, 28, 29, 6, 30, 8, 14, 4, 28, 31, 32, 35, 12, 4, 34, 34,
        28, 36, 4, 12, 30, 28, 37, 4, 28, 31, 32, 35, 12, 4, 28, 38, 4, 28,
        31, 33, 39, 12, 4, 28, 40, 41, 4, 28, 40, 41, 4, 28, 40, 41, 4, 12,
        30, 28, 42, 4, 28, 31, 33, 39, 12, 4, 28, 40, 41, 4, 28, 43, 4, 28,
        44, 4, 28, 40, 4, 28, 43, 4, 28, 31, 32, 4, 28, 45, 26, 28, 46, 26,
    ),
}
EXPECTED_TRACE: dict[bool, str] = {False: 'a454800fe11f0a0ec20bf2b1b49fa5d9a67c6612aa22622f94685c9fdc611f5f',
 True: '4f06a08d9a37d4683190b9bc21297f80954e08cce9420e3a22b003baa70ab8de'}


class BackendSQLStore(FixedStore):
    @property
    @override
    def clock(self) -> LiteralString:
        return 'EXTRACT(EPOCH FROM clock_timestamp())' if self.postgres else super().clock


class InvestigatorSQLParityTests(unittest.TestCase):
    def capture(self, postgres: bool) -> tuple[list[str], str]:
        store = BackendSQLStore()
        self.addCleanup(store.close)
        store.postgres = postgres
        repo = Investigations(store)
        calls: list[tuple[str, tuple[object, ...]]] = []
        results: list[object] = []

        def execute(query: LiteralString, args: Sequence[object] = ()) -> "Cursor":
            calls.append((query, tuple(args)))
            # Keep the store-facing SQL intact, including PostgreSQL lock syntax.
            translated = query.replace('EXTRACT(EPOCH FROM clock_timestamp())', '1790712302.0')
            translated = translated.removesuffix(' FOR UPDATE SKIP LOCKED')
            return store.connection.execute(translated, args)

        def row() -> "InvestigationRow":
            value = repo.get(IDENT)
            if value is None:
                self.fail('synthetic investigation disappeared')
            return value

        def result(action: Callable[[], object]) -> None:
            results.append(action())

        with no_network(), patch.object(store, 'sql', side_effect=execute):
            repo.migrate()
            repo.activate_and_admit()
            result(lambda: repo.claim('empty'))
            result(lambda: repo.claim('empty', delivery=True))
            result(lambda: repo.get('missing'))
            result(lambda: repo.owns('missing', 'holder'))
            # Setup bypasses the recorder: only production SQL arguments are pinned.
            _ = store.connection.execute('UPDATE investigator_activation SET activated_at=1790712300')
            _ = store.connection.execute('INSERT INTO notifications ' +
                '(dedupe_key,incident_id,action,seq,payload,status,message_ts) ' +
                "VALUES (?,?,'initial',1,?,'sent','1790712301.000000')", ('key', IDENT, PAYLOAD))
            repo.activate_and_admit()
            result(lambda: repo.claim('analysis'))
            result(lambda: repo.owns(IDENT, 'analysis'))
            result(lambda: repo.owns(IDENT, 'other'))
            result(lambda: repo.update(IDENT, 'other', {'status': 'ready'}))
            result(lambda: repo.analysis_failed(row(), 'analysis', 'read_failed', []))
            _ = store.connection.execute('UPDATE investigations SET next_attempt=0')
            result(lambda: repo.claim('analysis'))
            answer: "RunResult" = {
                'answer': {'summary': 'Undetermined.', 'likely': [], 'undetermined': [], 'actions': []},
                'execution_log': [], 'transport_meta': {}, 'validation_problems': [],
            }
            result(lambda: repo.ready(IDENT, 'analysis', answer, 'Stored reply.'))
            result(lambda: repo.claim('delivery', delivery=True))
            result(lambda: repo.begin_send(IDENT, 'other'))
            result(lambda: repo.begin_send(IDENT, 'delivery'))
            result(lambda: repo.begin_send(IDENT, 'delivery'))
            result(lambda: repo.delivery_failed(row(), 'delivery', ambiguous=True, retry_after=700))
            _ = store.connection.execute('UPDATE investigations SET next_attempt=0')
            result(lambda: repo.claim('delivery', delivery=True))
            result(lambda: repo.begin_send(IDENT, 'delivery', reconciled=True))
            result(lambda: repo.unreconciled(IDENT, 'delivery'))
            result(lambda: repo.sent(IDENT, 'delivery', '1790712302.123456'))
            # Stale parent, failed analysis exhaustion, failed update and rollback.
            _ = store.connection.execute("UPDATE investigations SET status='ready',claim='delivery'," +
                "claim_until=1790712632,parent_ts='1.0'")
            result(lambda: repo.begin_send(IDENT, 'delivery', reconciled=True))
            _ = store.connection.execute("UPDATE investigations SET status='delivering',claim='delivery'," +
                'claim_until=1790712632,ambiguous=1')
            result(lambda: repo.unreconciled(IDENT, 'delivery'))
            _ = store.connection.execute("UPDATE investigations SET status='analyzing',analysis_attempts=3,claim_until=0")
            result(lambda: repo.claim('exhausted'))
            invalid_updates: tuple[tuple[dict[LiteralString, object], str], ...] = (
                ({}, 'near ",": syntax error'),
                ({'missing_column': 1}, 'no such column: missing_column'),
            )
            for fields, message in invalid_updates:
                with self.assertRaises(sqlite3.OperationalError) as caught:
                    _ = repo.update(IDENT, 'delivery', fields)
                self.assertIs(type(caught.exception), sqlite3.OperationalError)
                self.assertEqual(str(caught.exception), message)
                results.append((type(caught.exception).__name__, str(caught.exception)))
        trace = json.dumps((calls, results), ensure_ascii=False, allow_nan=False).encode()
        return [query for query, _ in calls], hashlib.sha256(trace).hexdigest()

    def test_every_sql_argument_and_call_order_matches_unchanged_code(self) -> None:
        for postgres in (False, True):
            with self.subTest(postgres=postgres):
                queries, trace = self.capture(postgres)
                expected = [EXPECTED_SQL[index].encode() for index in EXPECTED_ORDER[postgres]]
                self.assertEqual([query.encode() for query in queries], expected)
                self.assertEqual(trace, EXPECTED_TRACE[postgres])

    def test_malformed_admission_keeps_failed_rows_and_continues(self) -> None:
        store = FixedStore()
        self.addCleanup(store.close)
        repo = Investigations(store)
        repo.migrate()
        repo.activate_and_admit()
        _ = store.sql('UPDATE investigator_activation SET activated_at=1790712300')
        for index, payload in enumerate(('{', 'null', '[]', '{}',
                                         '{"incident_id":"x","detector":"unknown"}')):
            ident = f'bad-{index}'
            _ = store.sql('INSERT INTO notifications ' +
                '(dedupe_key,incident_id,action,seq,payload,status,message_ts) ' +
                "VALUES (?,?,'initial',?,?,'sent','1790712301.000000')", (ident, ident, index, payload))
        repo.activate_and_admit()
        for index in range(5):
            saved = repo.get(f'bad-{index}')
            if saved is None:
                self.fail('invalid intent was not recorded')
            self.assertEqual((saved['status'], saved['error_code'], saved['payload'], saved['detector']),
                             ('failed', 'invalid_intent', '{}', 'unknown'))

    def backoff_capture(self) -> str:
        store = FixedStore()
        self.addCleanup(store.close)
        repo = Investigations(store)
        repo.migrate()
        _ = store.sql('INSERT INTO investigations ' +
                      '(incident_id,parent_ts,detector,payload,status,created_at,updated_at) ' +
                      "VALUES ('x','1.0','measurement','{}','ready',1,1)")
        fields_sent: list[str] = []

        def update(incident_id: str, holder: str, fields: Mapping[LiteralString, object],
                   release: bool = False) -> bool:
            fields_sent.append(json.dumps((incident_id, holder, fields, release), allow_nan=True))
            return True

        with patch.object(repo, 'update', side_effect=update):
            for attempts in (-100, 0, 1, 2, 5, 6, 1000000, 1.5):
                _ = store.sql('UPDATE investigations SET delivery_attempts=?', (attempts,))
                saved = repo.get('x')
                if saved is None:
                    self.fail('backoff fixture disappeared')
                for retry_after in (0, 299, 300, 700, math.nan, math.inf, -math.inf):
                    for ambiguous in (False, True):
                        self.assertTrue(repo.delivery_failed(saved, 'holder', ambiguous, retry_after))
            _ = store.sql("UPDATE investigations SET delivery_attempts='bad'")
            malformed = repo.get('x')
            if malformed is None:
                self.fail('malformed fixture disappeared')
            with self.assertRaises(TypeError) as caught:
                _ = repo.delivery_failed(malformed, 'holder', False)
            self.assertIs(type(caught.exception), TypeError)
            self.assertEqual(str(caught.exception), "unsupported operand type(s) for -: 'str' and 'int'")
        return hashlib.sha256(json.dumps(fields_sent).encode()).hexdigest()

    def test_backoff_values_numeric_types_and_native_failure_match_base(self) -> None:
        self.assertEqual(self.backoff_capture(), 'ddf1f4d7772bcaec11c9e01d15c4589612dbebd5a0c58cbdf2633479c985215d')


if __name__ == '__main__':
    _ = unittest.main()
