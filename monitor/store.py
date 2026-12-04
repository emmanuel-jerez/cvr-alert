"""Short transactions; the lease uses the database clock, never the event clock."""
from collections.abc import Generator, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
import sqlite3
from operator import methodcaller
from typing import TYPE_CHECKING, LiteralString, NotRequired, Protocol, TypeGuard, TypedDict, cast
import msgspec
from .core.state import dumps
from .core.checkpoint_types import (
    CommitState as CommitState, RunnerCheckpoint as RunnerCheckpoint,
    LoadedRunnerCheckpoint as LoadedRunnerCheckpoint,
    CalibrationData as CalibrationData, CalibrationState as CalibrationState,
)
from .core.detectors import CvrResult, MeasurementResult, OrderOutageResult, TrafficResult, WatchdogResult
from .http import ReadFailureEntry
from .decode import loads

if TYPE_CHECKING:
    from os import PathLike
    import psycopg
    from psycopg.rows import DictRow
    from .narrowing import JSON

SCHEMA=Path(__file__).with_name('schema.sql').read_text()
MAX_CACHE_TICKS=512  # At most 513 bind parameters, including the revision.


class Conflict(RuntimeError):
    pass


class Row(Protocol):
    def keys(self) -> Iterable[str]: ...
    def __getitem__(self, key: str, /) -> object: ...


if TYPE_CHECKING:
    class Cursor(Protocol):
        @property
        def rowcount(self) -> int: ...
        def fetchone(self) -> Row | None: ...
        def fetchall(self) -> Sequence[Row]: ...
        def __iter__(self) -> Iterator[Row]: ...


class CheckpointRow(TypedDict):
    version: int
    tick: int | None
    state: str


class NotificationRow(TypedDict):
    dedupe_key: str
    incident_id: str
    action: str
    seq: int
    payload: str
    status: str
    attempts: int
    first_failed: float | None
    last_failed: float | None
    next_attempt: float
    parent_ts: str | None
    message_ts: str | None
    claim: str | None
    claim_until: float
    claimed_at: float | None
    ambiguous: int


class AttemptsRow(TypedDict):
    attempts: int


class RunLogRow(TypedDict):
    namespace: str
    tick: int
    detector: str
    result: str


class CachePayloadRow(TypedDict):
    payload: str


class CacheKeyRow(TypedDict):
    tick: int
    kind: str


class _RunnerVersion(Protocol):
    def __call__(self, value: object, /) -> object: ...


# Preserve the native .get lookup, including AttributeError on non-object JSON.
_runner_version: _RunnerVersion = methodcaller('get', 'version')


def is_runner_checkpoint(value: "JSON") -> TypeGuard[LoadedRunnerCheckpoint]:
    """Mirror the runner's existing version read, without validating later fields."""
    return not (_runner_version(value) != 1)


class _StoredMeasurementResult(MeasurementResult):
    # Bind the detector's forward annotation for msgspec without changing its shape.
    read_failures: NotRequired[list[ReadFailureEntry]]


def _matches[T](value: "JSON", target: type[T]) -> bool:
    try:
        _ = msgspec.convert(value, type=target, strict=True)
    except msgspec.ValidationError:
        return False
    return True


def is_measurement_result(value: "JSON") -> TypeGuard[MeasurementResult]:
    """Opt-in validation only: callers retain the original record and extra keys."""
    return _matches(value, _StoredMeasurementResult)


def is_cvr_result(value: "JSON") -> TypeGuard[CvrResult]:
    return _matches(value, CvrResult)


def is_traffic_result(value: "JSON") -> TypeGuard[TrafficResult]:
    return _matches(value, TrafficResult)


def is_order_outage_result(value: "JSON") -> TypeGuard[OrderOutageResult]:
    return _matches(value, OrderOutageResult)


def is_watchdog_result(value: "JSON") -> TypeGuard[WatchdogResult]:
    return _matches(value, WatchdogResult)


def notification_payload(row: NotificationRow) -> "JSON":
    """The outbox has no load-time schema contract; preserve unchecked JSON."""
    return loads(row['payload'])


class Store:
    if TYPE_CHECKING:
        # Mainly satisfies reportUninitializedInstanceVariable for the base class; subclasses initialize it.
        # A bare Store() still raises AttributeError on .connection at runtime, as before.
        @property
        def connection(self) -> "sqlite3.Connection | psycopg.Connection[DictRow]": ...
        @connection.setter
        def connection(self, _value: "sqlite3.Connection | psycopg.Connection[DictRow]") -> None: ...
    else:
        connection: "sqlite3.Connection | psycopg.Connection[DictRow]"
    postgres: bool = False

    def sql(self, sql: LiteralString, args: Sequence[object] = ()) -> "Cursor":
        return self.connection.execute(sql.replace('?', '%s') if self.postgres else sql, args)

    @property
    def clock(self) -> LiteralString:
        return 'EXTRACT(EPOCH FROM clock_timestamp())' if self.postgres else "CAST(strftime('%s','now') AS REAL)"

    @contextmanager
    def transaction(self) -> Generator[None, None, None]:
        _ = self.sql('BEGIN' if self.postgres else 'BEGIN IMMEDIATE')
        try:
            yield
            _ = self.sql('COMMIT')
        except BaseException:
            _ = self.sql('ROLLBACK')
            raise

    def migrate(self) -> None:
        with self.transaction():
            for statement in SCHEMA.split(';'):
                if statement.strip():_ = self.sql(statement)  # pyright: ignore[reportArgumentType]  schema.sql is a trusted file shipped with the code

    def acquire(self, holder: str, ttl: float = 240) -> bool:
        with self.transaction():
            return self.sql((f'UPDATE monitor_lease SET holder=?, expires_at={self.clock}+? '
                            f'WHERE id=1 AND (expires_at<{self.clock} OR holder=?)'), (holder,ttl,holder)).rowcount==1

    def renew(self, holder: str, ttl: float = 240) -> bool:
        with self.transaction():
            return self.sql((f'UPDATE monitor_lease SET expires_at={self.clock}+? '
                            f'WHERE id=1 AND holder=? AND expires_at>={self.clock}'), (ttl,holder)).rowcount==1

    def release(self, holder: str) -> None:
        with self.transaction():
            _ = self.sql("UPDATE monitor_lease SET holder='', expires_at=0 WHERE id=1 AND holder=?", (holder,))

    def load(self, namespace: str) -> tuple[int, int | None, "JSON"]:
        row=self.sql('SELECT version,tick,state FROM checkpoints WHERE namespace=?',(namespace,)).fetchone()
        if row:
            value=cast(CheckpointRow,cast(object,dict(row)))  # Through object to avoid reportInvalidCast; the selected checkpoint columns follow schema.sql; both backends become plain dicts.
            return value['version'],value['tick'],loads(value['state'])
        return (0,None,None)

    def commit(self, namespace: str, holder: str, version: int, tick: int, state: CommitState,
               intents: Iterable[Mapping[str, object]], records: Iterable[tuple[int, str, object]], live: bool = False) -> None:
        table='notifications' if live else 'dry_notifications'
        with self.transaction():
            lease=self.sql(f'SELECT holder FROM monitor_lease WHERE id=1 AND holder=? AND expires_at>={self.clock}'+(' FOR UPDATE' if self.postgres else ''),(holder,)).fetchone()
            if not lease:raise Conflict('lease lost')
            _ = self.sql('INSERT INTO checkpoints VALUES (?,0,NULL,?) ON CONFLICT(namespace) DO NOTHING',(namespace,'{}'))
            changed=self.sql('UPDATE checkpoints SET version=version+1,tick=?,state=? WHERE namespace=? AND version=?',
                             (tick,dumps(state),namespace,version)).rowcount
            if changed!=1:raise Conflict('checkpoint changed')
            for entry in intents:
                _ = self.sql(f'INSERT INTO {table} (dedupe_key,incident_id,action,seq,payload,status) VALUES (?,?,?,?,?,?) ON CONFLICT(dedupe_key) DO NOTHING',
                         (entry['key'],entry['incident_id'],entry['action'],entry['seq'],dumps(entry),'pending'))
            for at,detector,value in records:
                _ = self.sql('INSERT INTO run_log VALUES (?,?,?,?) ON CONFLICT(namespace,tick,detector) DO NOTHING',
                         (namespace,at,detector,dumps(value)))
            for freeze in state['calibration']['data']['freezes']:
                _ = self.sql('INSERT INTO calibration_freezes VALUES (?,?,?) ON CONFLICT(namespace,at) DO NOTHING',
                         (namespace,freeze['time'],dumps(freeze)))

    def rows(self, live: bool = False) -> list[NotificationRow]:
        return [cast(NotificationRow,cast(object,dict(r))) for r in self.sql('SELECT * FROM '+('notifications' if live else 'dry_notifications')+' ORDER BY seq').fetchall()]  # Through object to avoid reportInvalidCast; SELECT * follows schema.sql for both notification tables.

    def claim(self, key: str, holder: str, now: float, live: bool = False, slack: float = 0) -> bool:
        # claimed_at keeps the first send attempt: it bounds the Slack history search for ambiguous sends.
        table='notifications' if live else 'dry_notifications'
        with self.transaction():
            return self.sql(f"UPDATE {table} SET claim=?,claim_until=?,claimed_at=COALESCE(claimed_at,?),ambiguous=1 WHERE dedupe_key=? AND status='pending' AND next_attempt<=? AND claim_until<=?",
                            (holder,now+120,now,key,now+slack,now)).rowcount==1

    def expire(self, key: str, live: bool = False) -> None:
        table='notifications' if live else 'dry_notifications'
        with self.transaction():
            _ = self.sql(f"UPDATE {table} SET status='expired' WHERE dedupe_key=? AND status='pending' AND claim IS NULL",(key,))

    def delivered(self, key: str, holder: str, now: float, ts: str | None = None, status: str = 'sent',
                  live: bool = False, parent: str | None = None) -> None:
        table='notifications' if live else 'dry_notifications'
        with self.transaction():
            row=self.sql(f'SELECT attempts FROM {table} WHERE dedupe_key=? AND claim=?',(key,holder)).fetchone()
            if row is None:return
            value=cast(AttemptsRow,cast(object,dict(row)))  # Through object to avoid reportInvalidCast; the attempts projection follows schema.sql.
            attempt=value['attempts']+int(status=='sent')
            _ = self.sql(f'UPDATE {table} SET status=?,message_ts=?,parent_ts=?,attempts=?,claim=NULL,claim_until=0,ambiguous=0 WHERE dedupe_key=? AND claim=?',
                     (status,ts,parent,attempt,key,holder))
            if status=='sent':_ = self.sql('INSERT INTO delivery_attempts VALUES (?,?,?,?)',(key,attempt,now,'sent'))

    def failed(self, row: NotificationRow, holder: str, now: float, ambiguous: bool | int = False,
               live: bool = False, retry_after: float = 0) -> None:
        table='notifications' if live else 'dry_notifications'
        attempt=row['attempts']+1
        with self.transaction():
            changed=self.sql(f'UPDATE {table} SET attempts=?,first_failed=COALESCE(first_failed,?),last_failed=?,next_attempt=?,ambiguous=?,claim=NULL,claim_until=0 WHERE dedupe_key=? AND claim=?',
                             (attempt,now,now,now+max(300,retry_after),int(ambiguous),row['dedupe_key'],holder)).rowcount
            if changed:
                _ = self.sql('INSERT INTO delivery_attempts VALUES (?,?,?,?)',(row['dedupe_key'],attempt,now,'ambiguous' if ambiguous else 'failed'))

    def checks(self, namespace: str) -> list[tuple[int, str, "JSON"]]:
        return [(r['tick'],r['detector'],loads(r['result']))
                for r in (cast(RunLogRow,cast(object,dict(row)))  # Through object to avoid reportInvalidCast; SELECT * follows run_log's schema.sql columns.
                          for row in self.sql('SELECT * FROM run_log WHERE namespace=? ORDER BY tick,detector',(namespace,)).fetchall())]

    def cache_get(self, tick: int, kind: str, revision: str) -> "JSON":
        row=self.sql('SELECT payload FROM aggregate_cache WHERE tick=? AND kind=? AND revision=?',(tick,kind,revision)).fetchone()
        if row:
            value=cast(CachePayloadRow,cast(object,dict(row)))  # Through object to avoid reportInvalidCast; the payload projection follows schema.sql.
            return loads(value['payload'])
        return None

    def cache_existing(self, candidates: Iterable[tuple[int, str]], revision: str) -> set[tuple[int, str]]:
        """Return requested (tick, kind) keys in one bounded, payload-free query."""
        candidates=set(candidates);ticks=sorted({tick for tick,_ in candidates})
        if len(ticks)>MAX_CACHE_TICKS:raise ValueError('cache candidate tick limit exceeded')
        if not ticks:return set()
        marks=','.join('?' for _ in ticks)
        rows=self.sql(f'SELECT tick,kind FROM aggregate_cache WHERE revision=? AND tick IN ({marks})',
                      (revision,*ticks)).fetchall()
        return {(r['tick'],r['kind'])
                for r in (cast(CacheKeyRow,cast(object,dict(row))) for row in rows)  # Through object to avoid reportInvalidCast; the tick,kind projection follows schema.sql.
                if (r['tick'],r['kind']) in candidates}

    def cache_put(self, tick: int, kind: str, revision: str, payload: object) -> None:
        with self.transaction():
            _ = self.sql('INSERT INTO aggregate_cache VALUES (?,?,?,?) ON CONFLICT(tick,kind,revision) DO NOTHING',
                     (tick,kind,revision,dumps(payload)))

    def close(self) -> None:
        self.connection.close()


class SQLiteStore(Store):
    def __init__(self, path: "str | PathLike[str]" = ':memory:') -> None:
        self.connection: "sqlite3.Connection | psycopg.Connection[DictRow]" = sqlite3.connect(path,isolation_level=None,timeout=5)
        self.connection.row_factory=sqlite3.Row
        self.migrate()


class PostgresStore(Store):
    postgres: bool = True

    def __init__(self, dsn: str) -> None:
        import psycopg
        from psycopg.rows import dict_row
        if TYPE_CHECKING:
            # psycopg.connect binds the default TupleRow; specialize its identical classmethod for checking.
            connect=psycopg.Connection[DictRow].connect
        else:
            connect=psycopg.connect
        # No server-side prepared statements: Neon's pooled (PgBouncer transaction-mode) connections don't keep them.
        self.connection: "sqlite3.Connection | psycopg.Connection[DictRow]" = connect(dsn,autocommit=True,row_factory=dict_row,connect_timeout=10,prepare_threshold=None)
        self.migrate()
