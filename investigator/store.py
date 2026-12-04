"""Investigator-only state; no monitor checkpoint, lease, outbox writes or watchdog."""
import re
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict, cast

from monitor.decode import loads
from monitor.narrowing import is_object

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from typing import LiteralString, SupportsFloat
    from monitor.store import Store
    from monitor.store import Row
    from monitor.narrowing import JSON
    from .agent import RunResult
    from .schema import ExecutionEntry

from .privacy import redact
from .tools import canonical

LEASE_SECONDS = 330  # Longer than the function's 300s hard limit, including an in-flight send.
DELIVERY_MAX_AGE = 6 * 3600
RECONCILIATION_MAX_AGE = 24 * 3600


class InvestigationRow(TypedDict):
    incident_id: str
    parent_ts: str
    detector: str
    payload: str
    status: str
    analysis_attempts: int
    delivery_attempts: int
    claim: str | None
    claim_until: float
    next_attempt: float
    ambiguous: int
    answer: str | None
    execution_log: str | None
    transport_meta: str | None
    reply: str | None
    reply_ts: str | None
    error_code: str | None
    created_at: float
    updated_at: float


def stored_intent(row: InvestigationRow) -> "JSON":
    # Contents remain unchecked; packet.live retains its original reads and failures.
    return loads(row['payload'])


def stored_answer(row: InvestigationRow) -> "JSON":
    # Keep NULL honest: stdlib loads must raise its original TypeError here.
    return loads(row['answer'])  # pyright: ignore[reportArgumentType]  stored answer may be None; the native error is the contract


def stored_execution_log(row: InvestigationRow) -> "JSON":
    # Rendering owns the original log reads; no shape is claimed or checked here.
    return loads(row['execution_log'])  # pyright: ignore[reportArgumentType]  stored execution_log may be None; the native error is the contract


def stored_transport_meta(row: InvestigationRow) -> "JSON":
    # Keep unchecked contents and the original failure at the renderer's .get.
    return loads(row['transport_meta'])  # pyright: ignore[reportArgumentType]  stored transport_meta may be None; the native error is the contract


def stored_reply(row: InvestigationRow) -> str | None:
    return row['reply']


class Investigations:
    def __init__(self, store: "Store") -> None:
        self.store: "Store" = store

    def migrate(self) -> None:
        # Only the gated investigator runtime applies this DDL. Monitor migration
        # must not depend on investigator tables, indexes or schema validity.
        schema = Path(__file__).with_name('schema.sql').read_text()
        with self.store.transaction():
            for statement in schema.split(';'):
                if statement.strip():
                    _ = self.store.sql(statement)  # pyright: ignore[reportArgumentType]  schema.sql is a trusted file shipped with the code

    def now(self) -> float:
        # psycopg EXTRACT is Decimal; stored epoch columns and Slack timestamps
        # use double precision. Normalize before comparisons, arithmetic or binds.
        # The constant SELECT guarantees a row and a numeric SupportsFloat value (including psycopg Decimal).
        return float(cast('SupportsFloat', cast('Row', self.store.sql(f'SELECT {self.store.clock} AS now').fetchone())['now']))

    def activate_and_admit(self) -> None:
        s = self.store
        with s.transaction():
            _ = s.sql(f'INSERT INTO investigator_activation (id,activated_at) VALUES (1,{s.clock}) ' +
                  'ON CONFLICT(id) DO NOTHING')
            # The just-inserted activation row exists; activated_at is DOUBLE PRECISION NOT NULL.
            cutoff = cast(float, cast('Row', s.sql('SELECT activated_at FROM investigator_activation WHERE id=1').fetchone())['activated_at'])
            now = self.now()
            rows = s.sql("SELECT n.* FROM notifications n WHERE n.action='initial' AND n.status='sent' " +
                         'AND n.parent_ts IS NULL AND n.message_ts IS NOT NULL ' +
                         'AND NOT EXISTS (SELECT 1 FROM investigations i WHERE i.incident_id=n.incident_id) ' +
                         'ORDER BY n.seq').fetchall()
            for row in rows:
                ts = cast(str, row['message_ts'])  # The SELECT excludes NULL message_ts; both DB backends return text.
                if not re.fullmatch(r'[0-9]{1,12}\.[0-9]{1,6}', ts):
                    continue
                if not max(cutoff, now - 7200) <= float(ts) <= now:
                    continue
                # Do not let a malformed intent block unrelated incidents. A failed row
                # prevents repeatedly admitting it; no raw payload is retained.
                try:
                    payload = redact(loads(cast(str, row['payload'])))  # notifications.payload is TEXT NOT NULL; retain stdlib JSON behavior.
                    if not is_object(payload):
                        raise ValueError('invalid intent')
                    if payload['incident_id'] != row['incident_id']:
                        raise ValueError('incident mismatch')
                    detector = payload['detector']
                    if detector=='monitor_read':
                        # Operational read notices do not ask the investigator to analyze the funnel.
                        continue
                    if detector not in ('cvr', 'traffic', 'measurement', 'order_outage'):
                        raise ValueError('unsupported detector')
                    encoded = canonical(payload)
                    if len(encoded) > 32000:
                        raise ValueError('intent too large')
                    status, error = 'pending', None
                except (ValueError, TypeError, KeyError):
                    encoded, detector, status, error = '{}', 'unknown', 'failed', 'invalid_intent'
                _ = s.sql('INSERT INTO investigations ' +
                      '(incident_id,parent_ts,detector,payload,status,error_code,created_at,updated_at) ' +
                      'VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(incident_id) DO NOTHING',
                      (row['incident_id'], ts, detector, encoded, status, error, now, now))

    def claim(self, holder: str, delivery: bool = False) -> InvestigationRow | None:
        s = self.store
        states = "('ready','delivering')" if delivery else "('pending','analyzing')"
        with s.transaction():
            # A killed third analysis cannot get a fourth paid attempt.
            _ = s.sql(f"UPDATE investigations SET status='failed',error_code='analysis_exhausted'," +
                  f"claim=NULL,claim_until=0,updated_at={s.clock} WHERE status IN ('pending','analyzing') " +
                  f'AND analysis_attempts>=3 AND claim_until<={s.clock}')
            row = s.sql(f'SELECT * FROM investigations WHERE status IN {states} ' +
                        f'AND next_attempt<={s.clock} AND claim_until<={s.clock} ' +
                        'ORDER BY next_attempt,created_at,incident_id LIMIT 1' +
                        (' FOR UPDATE SKIP LOCKED' if s.postgres else '')).fetchone()
            if row is None:
                return None
            counter = 'delivery_attempts' if delivery else 'analysis_attempts'
            status = cast(str, row['status']) if delivery else 'analyzing'  # status is TEXT NOT NULL, read without conversion.
            changed = s.sql(f'UPDATE investigations SET claim=?,claim_until={s.clock}+?,status=?, ' +
                            f'{counter}={counter}+1,updated_at={s.clock} ' +
                            f'WHERE incident_id=? AND claim_until<={s.clock}',
                            (holder, LEASE_SECONDS, status, row['incident_id'])).rowcount
            return self.get(cast(str, row['incident_id'])) if changed else None  # The only insert path copies notifications.incident_id (TEXT NOT NULL in monitor/schema.sql).

    def get(self, incident_id: str) -> InvestigationRow | None:
        row = self.store.sql('SELECT * FROM investigations WHERE incident_id=?', (incident_id,)).fetchone()
        # Schema column types plus the only insert path copying notifications.incident_id (TEXT NOT NULL in monitor/schema.sql); object bridges TypedDict overlap.
        return cast(InvestigationRow, cast(object, dict(row))) if row else None

    def owns(self, incident_id: str, holder: str) -> bool:
        s = self.store
        return s.sql(f'SELECT incident_id FROM investigations WHERE incident_id=? AND claim=? ' +
                     f'AND claim_until>{s.clock}', (incident_id, holder)).fetchone() is not None

    def update(self, incident_id: str, holder: str, fields: "Mapping[LiteralString, object]",
               release: bool = False) -> bool:
        s = self.store
        # Field names are internal constants, never model/provider input.
        fields = dict(fields)
        if release:
            fields.update({'claim': None, 'claim_until': 0})
        with s.transaction():
            return s.sql('UPDATE investigations SET ' + ','.join(k + '=?' for k in fields) +
                         f',updated_at={s.clock} WHERE incident_id=? AND claim=? AND claim_until>{s.clock}',
                         (*fields.values(), incident_id, holder)).rowcount == 1

    def ready(self, incident_id: str, holder: str, result: "RunResult", reply: str) -> bool:
        return self.update(incident_id, holder, {'status': 'ready', 'answer': canonical(result['answer']),
                           'execution_log': canonical(redact(result['execution_log'])),
                           'transport_meta': canonical(redact(result['transport_meta'])), 'reply': reply,
                           'error_code': None, 'next_attempt': 0}, release=True)

    def analysis_failed(self, row: InvestigationRow, holder: str, code: str,
                        log: "Iterable[ExecutionEntry]", terminal: bool = False) -> bool:
        # Error codes are chosen by the coordinator; never persist exception/model text.
        now = self.now()
        return self.update(row['incident_id'], holder,
                           {'status': 'failed' if terminal or row['analysis_attempts'] >= 3 else 'pending',
                            'error_code': code, 'execution_log': canonical(redact(log)), 'next_attempt': now + 300},
                           release=True)

    def begin_send(self, incident_id: str, holder: str, reconciled: bool = False) -> bool:
        # Commit uncertainty BEFORE crossing the network; process death must reconcile.
        # An ambiguous row can expire or resend only after a successful lookup miss.
        s = self.store
        eligible = (f'incident_id=? AND claim=? AND claim_until>{s.clock} ' +
                    "AND status IN ('ready','delivering') AND (ambiguous=0 OR ?=1)")
        args = (incident_id, holder, int(reconciled))
        with s.transaction():
            expired = s.sql("UPDATE investigations SET status='failed',error_code='stale'," +
                            f'ambiguous=0,claim=NULL,claim_until=0,updated_at={s.clock} WHERE ' + eligible +
                            f' AND CAST(parent_ts AS DOUBLE PRECISION)<{s.clock}-?',
                            (*args, DELIVERY_MAX_AGE)).rowcount
            if expired:
                return False
            return s.sql(f"UPDATE investigations SET status='delivering',ambiguous=1,updated_at={s.clock} " +
                         'WHERE ' + eligible + f' AND CAST(parent_ts AS DOUBLE PRECISION)>={s.clock}-?',
                         (*args, DELIVERY_MAX_AGE)).rowcount == 1

    def sent(self, incident_id: str, holder: str, ts: str) -> bool:
        return self.update(incident_id, holder, {'status': 'sent', 'reply_ts': ts, 'ambiguous': 0,
                                                  'error_code': None}, release=True)

    def unreconciled(self, incident_id: str, holder: str) -> bool:
        # Called only after a lookup failed or missed, never before a possible hit.
        s = self.store
        with s.transaction():
            return s.sql("UPDATE investigations SET status='failed',error_code='unreconciled'," +
                         f'claim=NULL,claim_until=0,updated_at={s.clock} ' +
                         f'WHERE incident_id=? AND claim=? AND claim_until>{s.clock} ' +
                         "AND status='delivering' AND ambiguous=1 " +
                         f'AND CAST(parent_ts AS DOUBLE PRECISION)<{s.clock}-?',
                         (incident_id, holder, RECONCILIATION_MAX_AGE)).rowcount == 1

    def delivery_failed(self, row: InvestigationRow, holder: str, ambiguous: bool, retry_after: float = 0) -> bool:
        now = self.now()
        wait = max(300 * 2 ** min(row['delivery_attempts'] - 1, 4), retry_after)  # pyright: ignore[reportAny]  integer exponentiation in delivery retry backoff is typed Any because negative exponents can return floats
        return self.update(row['incident_id'], holder,
                           {'status': 'delivering' if ambiguous else 'ready', 'ambiguous': int(ambiguous),
                            'error_code': 'delivery_uncertain' if ambiguous else 'delivery_failed',
                            'next_attempt': now + wait}, release=True)
