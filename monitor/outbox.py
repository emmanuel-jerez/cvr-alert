"""Durable intents, parent ordering, and ambiguous-send reconciliation."""
import json
import logging
import uuid
import time
import operator
from typing import TYPE_CHECKING
from .http import DeliveryFailure
from .ports import has_deadline
from .narrowing import is_object
from .formatting import format_message, format_blocks, is_loud

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from .ports import Store, Notifier, Watchdog
    from .store import NotificationRow


# Read unchecked payload JSON with native operations. These keep
# their original exceptions and short-circuit timing; no schema is applied here.
_item: "Callable[..., object]" = operator.getitem
_sub: "Callable[..., object]" = operator.sub
_greater: "Callable[..., object]" = operator.gt
_methodcaller: "Callable[..., Callable[[object], object]]" = operator.methodcaller

LATE=7200
EXPIRE=86400
SLACK=30
log=logging.getLogger(__name__)


def _payload(raw: str) -> object:
    # Resolve the stdlib decoder on every read, including lazy prior-update reads.
    loads: "Callable[..., object]"=json.loads
    return loads(raw)


def drain(store: "Store", notifier: "Notifier", watchdog: "Watchdog", now: int,
          live: bool = False, deadline: float | None = None,
          clock: "Callable[[], int] | None" = None) -> None:
    # clock reads fresh time per row in live runs; dry-runs pass a fixed simulated now.
    clock=clock or (lambda:now)
    deadline=deadline or time.monotonic()+45
    if has_deadline(notifier):notifier.deadline=deadline
    holder=uuid.uuid4().hex
    rows=store.rows(live)
    parents: dict[str, object]={r['incident_id']:r['message_ts'] for r in rows
             if r['action']=='initial' and r['status']=='sent' and r['parent_ts'] is None}
    acked: dict[object, bool]={}
    expired={r['incident_id'] for r in rows if r['action']=='initial' and r['status']=='expired'}-set(parents)
    try:
        for row in rows:
            if time.monotonic()>=deadline:break
            at=clock()
            # Retries are due within a small slack so a slow run doesn't skip a whole cron cycle.
            if row['status']!='pending' or row['next_attempt']>at+SLACK:continue
            entry=_payload(row['payload']);parent=parents.get(row['incident_id'])
            if row['action']!='initial' and not parent:
                # Updates for an incident whose only initial post expired would otherwise wait forever.
                if row['incident_id'] in expired:store.expire(row['dedupe_key'],live);row['status']='expired'
                continue
            if not parent and (_methodcaller('get','late')(entry) or _greater(_sub(at,_item(entry,'time')),LATE)):
                # No obsolete top-level page, including one delayed at delivery. It waits to be
                # threaded under a later fresh initial, and expires after a day so the queue stays bounded.
                if _greater(_sub(at,_item(entry,'time')),EXPIRE):
                    store.expire(row['dedupe_key'],live);row['status']='expired';expired.add(row['incident_id'])
                continue
            if not store.claim(row['dedupe_key'],holder,at,live,SLACK):continue
            try:
                if row['action']=='thread_update' and prior_update(rows,row,entry):
                    if parent not in acked:acked[parent]=notifier.acknowledged(parent)  # pyright: ignore[reportArgumentType]  unchecked stored notification parent message timestamp value; notifier.acknowledged keeps its native failure
                    if acked[parent]:
                        store.delivered(row['dedupe_key'],holder,clock(),status='suppressed',live=live,parent=parent)  # pyright: ignore[reportArgumentType]  unchecked stored notification parent message timestamp value; store.delivered keeps its native failure
                        continue
                ts=notifier.lookup(row['dedupe_key'],parent,row['claimed_at']) if row['ambiguous'] else None  # pyright: ignore[reportArgumentType]  unchecked stored notification parent message timestamp value; notifier.lookup keeps its native failure
                if ts is None:
                    # Threaded initials are delayed at delivery even if evaluation was on time.
                    # Keep malformed payloads on their native failure path; never rewrite stored JSON.
                    if row['action']=='initial' and parent and is_object(entry):
                        entry={**entry,'late':True}
                    text=format_message(entry)  # pyright: ignore[reportArgumentType]  unchecked stored outbox payload JSON value; format_message keeps its native failure
                    try:
                        blocks=format_blocks(entry)  # pyright: ignore[reportArgumentType]  unchecked stored outbox payload JSON value; format_blocks keeps its native failure
                    except Exception as error:
                        log.error('Notification blocks failed: %s',type(error).__name__)
                        blocks=None
                    ts=notifier.send(row['dedupe_key'],text,parent,blocks=blocks,**({'broadcast':is_loud(entry)} if parent else {}))  # pyright: ignore[reportArgumentType]  unchecked stored notification payload and parent timestamp values; is_loud and notifier.send keep their native failures
                store.delivered(row['dedupe_key'],holder,clock(),ts,live=live,parent=parent)  # pyright: ignore[reportArgumentType]  unchecked Slack message timestamp and stored parent timestamp value; store.delivered keeps its native failure
                row['status']='sent';row['message_ts']=ts;row['parent_ts']=parent  # pyright: ignore[reportGeneralTypeIssues]  unchecked Slack message timestamp and stored parent timestamp value; store.delivered keeps its native failure
                if row['action']=='initial' and parent is None:parents[row['incident_id']]=ts
            except DeliveryFailure as error:
                store.failed(row,holder,clock(),row['ambiguous'] or error.ambiguous,live,error.retry_after)
            except Exception as error:
                # A malformed payload or response must count as a failed attempt, never stall the queue silently.
                log.error('Notification delivery failed: %s',type(error).__name__)
                store.failed(row,holder,clock(),bool(row['ambiguous']),live)
    finally:
        pending=[r for r in store.rows(live) if r['status']=='pending' and r['attempts']>=3
                 and r['first_failed'] is not None and r['last_failed']-r['first_failed']>=900]  # pyright: ignore[reportOptionalOperand]  last_failed notification timestamp may be None; the native error is the contract
        if pending:
            try:
                at=clock()
                if any(at-r['next_attempt']<=900 for r in pending):watchdog.fail(at)
            except Exception as error:log.error('Watchdog failure signal could not be sent: %s',type(error).__name__)


def prior_update(rows: "Sequence[NotificationRow]", row: "NotificationRow", entry: object) -> bool:
    return any(r['status']=='sent' and r['action']=='thread_update' and r['incident_id']==row['incident_id']
               and _item(_payload(r['payload']),'detector')==_item(entry,'detector') for r in rows)
