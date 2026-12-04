"""Independent Production cron: one bounded analysis and bounded reply delivery."""
import hashlib
import logging
import os
import re
import time
import uuid
from operator import methodcaller
from typing import TYPE_CHECKING, Protocol, TypedDict, TypeGuard, override

from monitor.narrowing import is_object

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from typing import Literal
    from monitor.narrowing import Env
    from monitor.ports import DeadlineNotifier
    from monitor.store import Store
    from .agent import Transport
    from .packet import Packet
    from .store import InvestigationRow
    from .tools import Toolbox

    class ToolboxFactory(Protocol):
        def __call__(self, *, packet: Packet, budget: int, deadline: float,
                     store: Store, namespace: str) -> Toolbox: ...

    class TimestampMessage(TypedDict):
        ts: str

    class RunState(TypedDict):
        state: Literal['disabled', 'processed', 'idle']

from monitor.http import HTTP, DeliveryFailure
from monitor.slack import Slack, BLOCK_ERRORS
from monitor.store import PostgresStore
from .agent import ResponsesTransport, run as investigate
from .budget import DeadlineExceeded, remaining
from .packet import live as packet_from_intent
from .render import render, render_blocks
from .store import Investigations, stored_intent, stored_answer, stored_execution_log, stored_transport_meta, stored_reply
from .tools import LiveToolbox, canonical

RUN_SECONDS = 270
DELIVERY_RESERVE = 30
PERSIST_RESERVE = 5
READ_BUDGET = 10
log = logging.getLogger(__name__)


def enabled(env: "Env | None" = None) -> bool:
    env = os.environ if env is None else env
    return all(env.get(k) == v for k, v in (
        ('MONITOR_MODE', 'live'), ('VERCEL_ENV', 'production'),
        ('MONITOR_POSTING_ENABLED', 'true'), ('INVESTIGATOR_POSTING_ENABLED', 'true')))


# Superclass read responses are unchecked; preserve native .get failures on scalars.
_methodcaller: "Callable[..., Callable[[object], object]]" = methodcaller


def _get(value: object, key: str, *default: object) -> object:
    return _methodcaller('get', key, *default)(value)


def _is_dict(value: object) -> TypeGuard[dict[object, object]]:
    # Same isinstance check; neither keys nor values are declared validated.
    return isinstance(value, dict)


def _is_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _has_timestamp(value: object) -> TypeGuard["TimestampMessage"]:
    # Only the original dict and string-ts checks; other message fields stay unchecked.
    return _is_dict(value) and isinstance(value.get('ts'), str)


class InvestigatorSlack(Slack):
    """The monitor adapter plus the investigator gate and strict thread reads."""
    DEFINITE_REJECTIONS: frozenset[str] = frozenset({
        'channel_not_found', 'not_in_channel', 'invalid_auth', 'not_authed',
        'token_revoked', 'account_inactive', 'missing_scope', 'no_permission',
        'is_archived', 'msg_too_long', 'no_text', 'invalid_arguments',
        'invalid_arg_name', 'invalid_metadata', 'ratelimited', 'rate_limited',
    }) | BLOCK_ERRORS

    @override
    def call(self, method: str, body: "Mapping[str, object]") -> object:
        if not enabled() or time.monotonic() >= self.deadline:
            raise DeliveryFailure(False)
        if method == 'chat.postMessage':
            # Unlike the monitor's classification, internal/fatal/unknown write
            # errors remain ambiguous here because they can follow acceptance.
            if isinstance(self.http, HTTP):
                self.http.deadline = self.deadline
            response = self.http('https://slack.com/api/' + method, body,
                                 {'Authorization': 'Bearer ' + self.token})
            if not is_object(response) or response.get('ok') is not True:
                error = response.get('error') if is_object(response) else None
                definite = isinstance(error, str) and error in self.DEFINITE_REJECTIONS
                failure = DeliveryFailure(not definite)
                failure.error = error
                raise failure
        else:
            response = super().call(method, body)
        if method == 'conversations.replies':
            # The shared lookup treats missing messages/cursor as absence. For this
            # worker, only a complete, well-formed read can authorize a resend.
            messages = _get(response, 'messages')
            metadata = _get(response, 'response_metadata', {})
            if (not _is_list(messages) or not _is_dict(metadata) or
                    not isinstance(metadata.get('next_cursor', ''), str) or
                    _get(response, 'is_limited') or
                    _get(response, 'has_more') and not metadata.get('next_cursor')):
                raise DeliveryFailure(False)
            for message in messages:
                if (not _has_timestamp(message) or
                        not re.fullmatch(r'[0-9]+\.[0-9]+', message['ts'])):
                    raise DeliveryFailure(False)
        return response


def deliver(repository: Investigations, row: "InvestigationRow", holder: str,
            notifier: "DeadlineNotifier", deadline: float) -> None:
    ident = row['incident_id']
    key = 'investigator:' + hashlib.sha256(ident.encode()).hexdigest()
    uncertain = bool(row['ambiguous'])
    try:
        _ = remaining(deadline)
        if not enabled() or not repository.owns(ident, holder):
            return
        notifier.deadline = deadline
        ts = None
        if uncertain:
            try:
                ts = notifier.lookup(key, row['parent_ts'])
            except Exception:
                if repository.unreconciled(ident, holder):
                    return
                raise
            if ts is None and repository.unreconciled(ident, holder):
                return
        if ts is None:
            try:
                inputs = (stored_answer(row), stored_execution_log(row),
                          packet_from_intent(stored_intent(row)), stored_transport_meta(row))  # pyright: ignore[reportArgumentType]  unchecked stored incident payload JSON value; packet.live keeps its native failure
                reply = render(*inputs)  # pyright: ignore[reportArgumentType]  unchecked stored execution_log and transport_meta JSON value; render keeps its native failure
                blocks = render_blocks(*inputs)  # pyright: ignore[reportArgumentType]  unchecked stored execution_log and transport_meta JSON value; render_blocks keeps its native failure
            except Exception as error:
                log.error('Investigation blocks failed: %s', type(error).__name__)
                reply, blocks = stored_reply(row), None
            _ = remaining(deadline)
            if not enabled() or not repository.begin_send(ident, holder, reconciled=uncertain):
                return
            if reply is None:
                raise DeliveryFailure(False)
            uncertain = True
            ts = notifier.send(key, reply, parent=row['parent_ts'], blocks=blocks)
        if not isinstance(ts, str) or not ts:
            raise DeliveryFailure(True)
        _ = repository.sent(ident, holder, ts)
    except DeliveryFailure as error:
        # A failed lookup never proves absence. A definitive rejection of a first
        # send may retry directly; all other uncertain outcomes keep reconciling.
        ambiguous = bool(row['ambiguous']) or error.ambiguous
        _ = repository.delivery_failed(row, holder, ambiguous, error.retry_after)
    except Exception:
        _ = repository.delivery_failed(row, holder, uncertain)


def run(started: float | None = None, store: "Store | None" = None,
        transport: "Transport | None" = None, toolbox_factory: "ToolboxFactory | None" = None,
        notifier: "DeadlineNotifier | None" = None) -> "RunState":
    if not enabled():
        return {'state': 'disabled'}
    start = time.monotonic() if started is None else started
    deadline = start + RUN_SECONDS
    analysis_deadline = deadline - DELIVERY_RESERVE
    owned = store is None
    holder = uuid.uuid4().hex
    try:
        _ = remaining(analysis_deadline)
        store = store if store is not None else PostgresStore(os.environ['DATABASE_URL'])
        repository = Investigations(store)
        repository.migrate()
        repository.activate_and_admit()
        _ = remaining(analysis_deadline)
        row = repository.claim(holder)
        if row:
            box = None
            try:
                _ = remaining(analysis_deadline)
                packet = packet_from_intent(stored_intent(row))  # pyright: ignore[reportArgumentType]  unchecked stored incident payload JSON value; packet.live keeps its native failure
                if len(canonical(packet)) > 32000:
                    raise ValueError('packet exceeds size budget')
                box = (toolbox_factory or LiveToolbox)(packet=packet, budget=READ_BUDGET,
                                                       deadline=analysis_deadline, store=store,
                                                       namespace='live:strict')  # Posting gate implies runner namespace.
                model = transport or ResponsesTransport(os.environ.get('OPENAI_API_KEY'), deadline=analysis_deadline)
                result = investigate(packet, box, model, budget=READ_BUDGET,
                                     preflight=[('slack_context', {'window': packet['windows']['default']})])
                _ = remaining(analysis_deadline)
                if result['validation_problems']:
                    _ = repository.analysis_failed(row, holder, 'validation_rejected', box.execution_log, terminal=True)
                else:
                    reply = render(result['answer'], result['execution_log'], packet, result['transport_meta'])
                    if len(reply) > 16000:
                        raise ValueError('reply exceeds size budget')
                    _ = remaining(analysis_deadline)
                    if enabled():
                        _ = repository.ready(row['incident_id'], holder, result, reply)
            except Exception as error:
                _ = repository.analysis_failed(row, holder,
                                           'deadline' if isinstance(error, DeadlineExceeded) else 'analysis_failed',
                                           box.execution_log if box else [])
        # Delivery has its own bounded batch and never invokes the model again.
        if enabled() and time.monotonic() < deadline - PERSIST_RESERVE:
            notifier = notifier or InvestigatorSlack(os.environ['SLACK_BOT_TOKEN'])
            for _ in range(3):
                if not enabled() or time.monotonic() >= deadline - PERSIST_RESERVE:
                    break
                delivery = repository.claim(holder, delivery=True)
                if delivery is None:
                    break
                deliver(repository, delivery, holder, notifier, deadline - PERSIST_RESERVE)
        return {'state': 'processed' if row else 'idle'}
    finally:
        if owned and store is not None:
            store.close()
