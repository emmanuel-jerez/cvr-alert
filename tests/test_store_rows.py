"""Ordered schema keys and SQLite/psycopg-style row parity at Store's boundary."""
from collections.abc import Callable, Iterable, Sequence
import json
from typing import TYPE_CHECKING, LiteralString, Protocol
import unittest
from unittest.mock import patch

from monitor.store import SQLiteStore

if TYPE_CHECKING:
    from monitor.narrowing import JSON
    from monitor.ports import Store as StorePort
    from monitor.store import NotificationRow, PostgresStore

    def store_conformance(store: SQLiteStore | PostgresStore) -> StorePort:
        return store


class Row(Protocol):
    def keys(self) -> Iterable[str]: ...
    def __getitem__(self, key: str, /) -> object: ...


class Cursor(Protocol):
    @property
    def rowcount(self) -> int: ...
    def fetchone(self) -> Row | None: ...
    def fetchall(self) -> Sequence[Row]: ...


class RowStore(Protocol):
    def sql(self, sql: LiteralString, args: Sequence[object] = ()) -> Cursor: ...
    def rows(self, live: bool = False) -> list["NotificationRow"]: ...
    def load(self, namespace: str) -> tuple[int, int | None, "JSON"]: ...
    def checks(self, namespace: str) -> list[tuple[int, str, "JSON"]]: ...
    def cache_get(self, tick: int, kind: str, revision: str) -> "JSON": ...
    def cache_existing(self, candidates: Iterable[tuple[int, str]], revision: str) -> set[tuple[int, str]]: ...
    def delivered(self, key: str, holder: str, now: float, ts: str | None = None,
                  status: str = 'sent', live: bool = False, parent: str | None = None) -> None: ...
    def close(self) -> None: ...


def sqlite_store() -> RowStore:
    return SQLiteStore()


class DictCursor:
    def __init__(self, rows: Sequence[dict[str, object]], rowcount: int) -> None:
        self.rows: Sequence[dict[str, object]] = rows
        self.rowcount: int = rowcount

    def fetchone(self) -> dict[str, object] | None:
        return self.rows[0] if self.rows else None

    def fetchall(self) -> Sequence[dict[str, object]]:
        return self.rows


class StoreRowsTests(unittest.TestCase):
    def test_full_row_keys_match_schema_order(self) -> None:
        store = sqlite_store()
        try:
            tables: tuple[LiteralString, ...] = ('notifications', 'dry_notifications', 'run_log')
            for table in tables:
                with self.subTest(table=table):
                    columns = [row['name'] for row in store.sql(f'PRAGMA table_info({table})').fetchall()]
                    if table == 'run_log':
                        _ = store.sql('INSERT INTO run_log VALUES (?,?,?,?)', ('namespace', 100, 'cvr', '{}'))
                        rows = [dict(row) for row in store.sql('SELECT * FROM run_log').fetchall()]
                    else:
                        _ = store.sql(f'INSERT INTO {table} (dedupe_key,incident_id,action,seq,payload,status) VALUES (?,?,?,?,?,?)',
                                      ('key', 'incident', 'initial', 1, '{}', 'pending'))
                        rows = store.rows(live=table == 'notifications')
                    self.assertEqual(len(rows), 1)
                    self.assertEqual(list(rows[0]), columns)
        finally:
            store.close()

    def test_sqlite_and_dict_rows_preserve_results_and_delivery(self) -> None:
        store = sqlite_store()
        try:
            for live in (False, True):
                table: LiteralString = 'notifications' if live else 'dry_notifications'
                for seq in (2, 1):
                    _ = store.sql(f'INSERT INTO {table} (dedupe_key,incident_id,action,seq,payload,status,attempts,claim) VALUES (?,?,?,?,?,?,?,?)',
                                  (f'key-{seq}', 'incident', 'initial', seq, '{"count":2,"ratio":0.5}', 'pending', 2, 'holder'))
            _ = store.sql('INSERT INTO checkpoints VALUES (?,?,?,?)', ('namespace', 3, 100, '{"count":2,"ratio":0.5,"value":null}'))
            for tick, detector in ((200, 'traffic'), (100, 'cvr')):
                _ = store.sql('INSERT INTO run_log VALUES (?,?,?,?)', ('namespace', tick, detector, '{"count":2,"ratio":0.5}'))
            for tick, kind in ((100, 'hourly'), (100, 'health'), (200, 'hourly')):
                _ = store.sql('INSERT INTO aggregate_cache VALUES (?,?,?,?)', (tick, kind, 'revision', '{"count":2,"ratio":0.5}'))
            sql = store.sql

            def dict_sql(query: LiteralString, args: Sequence[object] = ()) -> DictCursor:
                cursor = sql(query, args)
                return DictCursor([dict(row) for row in cursor.fetchall()], cursor.rowcount)

            reads: tuple[tuple[str, Callable[[], object]], ...] = (
                ('rows dry', lambda: store.rows()), ('rows live', lambda: store.rows(live=True)),
                ('load', lambda: store.load('namespace')), ('load missing', lambda: store.load('missing')),
                ('checks', lambda: store.checks('namespace')), ('checks missing', lambda: store.checks('missing')),
                ('cache_get', lambda: store.cache_get(100, 'hourly', 'revision')),
                ('cache_get missing', lambda: store.cache_get(100, 'hourly', 'other')),
                ('cache_existing', lambda: sorted(store.cache_existing(((100, 'hourly'), (200, 'health')), 'revision'))),
                ('cache_existing empty', lambda: sorted(store.cache_existing((), 'revision'))))
            for name, read in reads:
                with self.subTest(method=name):
                    sqlite_result = read()
                    with patch.object(store, 'sql', side_effect=dict_sql):
                        dict_result = read()
                    self.assertEqual(json.dumps(sqlite_result), json.dumps(dict_result))

            def delivery(live: bool, status: str, holder: str) -> object:
                table: LiteralString = 'notifications' if live else 'dry_notifications'
                _ = sql(f"UPDATE {table} SET status='pending',attempts=2,claim='holder',claim_until=120,ambiguous=1,message_ts=NULL,parent_ts=NULL")
                _ = sql('DELETE FROM delivery_attempts')
                store.delivered('key-1', holder, 100.5, ts='message', status=status, live=live, parent='parent')
                attempts = [dict(row) for row in sql('SELECT * FROM delivery_attempts').fetchall()]
                return store.rows(live=live), attempts

            for live in (False, True):
                for status, holder in (('sent', 'holder'), ('expired', 'holder'), ('sent', 'other')):
                    with self.subTest(method='delivered', live=live, status=status, holder=holder):
                        sqlite_result = delivery(live, status, holder)
                        with patch.object(store, 'sql', side_effect=dict_sql):
                            dict_result = delivery(live, status, holder)
                        self.assertEqual(json.dumps(sqlite_result), json.dumps(dict_result))
        finally:
            store.close()
