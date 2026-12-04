"""Slack delivery and reconciliation. Construction requires both explicit live gates."""
import os
import logging
import time
from operator import getitem, gt, methodcaller
from typing import TYPE_CHECKING, overload, override
from .http import HTTP, DeliveryFailure
from .routing import CHANNEL

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence
    from typing import NotRequired, Protocol, TypedDict
    from .narrowing import Env, JSON

    class _HTTP(Protocol):
        def __call__(self, url: str, body: Mapping[str, object],
                     headers: Mapping[str, str], *, form: bool = False) -> JSON: ...

    class DryRunMessage(TypedDict):
        key: str
        text: str
        parent: str | None
        ts: str
        blocks: Sequence[Mapping[str, object]] | None
        broadcast: NotRequired[bool]


# Read unchecked JSON with the original native operations. These bindings erase
# container requirements, not outcomes: malformed values raise Python's own errors
# at the same read. A schema would reject accepted values and fail earlier.
_methodcaller: "Callable[..., Callable[[object], object]]" = methodcaller
_item: "Callable[..., object]" = getitem
_iter: "Callable[..., Iterable[object]]" = iter
_greater: "Callable[..., object]" = gt


@overload
def _get(value: "JSON", key: str, *default: "JSON") -> "JSON": ...


@overload
def _get(value: object, key: str, *default: object) -> object: ...


def _get(value: object, key: str, *default: object) -> object:
    return _methodcaller('get',key,*default)(value)

log=logging.getLogger(__name__)
# Explicit block-layout rejections supplied in the task; no broad "blocks" matching.
# https://docs.slack.dev/reference/methods/chat.postMessage/
# Live reference verification is pending because this change is offline-only.
BLOCK_ERRORS=frozenset({'invalid_blocks','invalid_blocks_format','msg_blocks_too_long'})


def enabled(env: "Env | None" = None) -> bool:
    env=os.environ if env is None else env
    return env.get('MONITOR_MODE')=='live' and env.get('MONITOR_POSTING_ENABLED')=='true'


class Slack:
    def __init__(self, token: str, http: "_HTTP | None" = None) -> None:
        if not enabled():raise RuntimeError('live Slack disabled')
        self.token: str=token;self.http: "_HTTP"=http or HTTP();self.deadline: float=float('inf')
        self.channel: str=CHANNEL

    def call(self, method: str, body: "Mapping[str, object]") -> object:
        if not enabled() or time.monotonic()>=self.deadline:raise DeliveryFailure(False)
        if isinstance(self.http,HTTP):self.http.deadline=self.deadline
        # Slack accepts JSON bodies only on write methods; read methods take form arguments.
        form=method!='chat.postMessage'
        response=self.http('https://slack.com/api/'+method,body,{'Authorization':'Bearer '+self.token},**({'form':True} if form else {}))
        if not _get(response,'ok'):
            error=DeliveryFailure(False)
            error.error=_get(response,'error')
            raise error
        return response

    def send(self, key: str, text: str, parent: str | None = None,
             blocks: "Sequence[Mapping[str, object]] | None" = None, *, broadcast: bool = False) -> object:
        body: "dict[str, object]"={'channel':self.channel,'text':text,'metadata':{'event_type':'cvr_monitor','event_payload':{'dedupe_key':key}}}
        if blocks is not None:body['blocks']=blocks
        if parent:body['thread_ts']=parent
        if broadcast and parent:body['reply_broadcast']=True
        try:
            response=self.call('chat.postMessage',body)
        except DeliveryFailure as failure:
            code=failure.error
            if blocks is None or failure.ambiguous or not isinstance(code,str) or code not in BLOCK_ERRORS:
                raise
            # Only definite layout rejection can authorize a second write. Keep all
            # other arguments identical, and let any second failure propagate.
            try:
                response=self.call('chat.postMessage',{k:v for k,v in body.items() if k!='blocks'})
            finally:
                log.warning('Slack block rejection: %s',code)
        if not _get(response,'ts'):raise DeliveryFailure(True)
        return _item(response,'ts')

    def lookup(self, key: str, parent: str | None = None, oldest: float | None = None) -> object:
        # Reconcile all pages. A failed read is not evidence of absence. Replies are only in
        # conversations.replies; top-level posts are searched from shortly before the first attempt.
        if parent:method,extra='conversations.replies',{'ts':parent}
        else:method,extra='conversations.history',({'oldest':f'{oldest-300:.6f}'} if oldest else {})
        cursor: object=None;seen: set[object]=set()
        while True:
            response=self.call(method,{'channel':self.channel,'limit':100,'include_all_metadata':True,**extra,**({'cursor':cursor} if cursor else {})})
            for message in _iter(_get(response,'messages',[])):
                if _get(_get(_get(message,'metadata',{}),'event_payload',{}),'dedupe_key')==key:return _item(message,'ts')
            cursor=_get(_get(response,'response_metadata',{}),'next_cursor')
            if not cursor:break
            if cursor in seen:raise DeliveryFailure(False)
            seen.add(cursor)
        return None

    def acknowledged(self, ts: str) -> bool:
        response=self.call('reactions.get',{'channel':self.channel,'timestamp':ts,'full':True})
        if not isinstance(_get(response,'message'),dict):raise DeliveryFailure(False)
        return any(_get(r,'name') in ('eyes','white_check_mark') and _greater(_get(r,'count',0),0) for r in _iter(_get(_item(response,'message'),'reactions',[])))


class DryRunNotifier:
    def __init__(self) -> None:
        self.messages: "list[DryRunMessage]"=[];self.acks: set[str]=set();self.fail: bool=False;self.lose_response: bool=False

    def send(self, key: str, text: str, parent: str | None = None,
             blocks: "Sequence[Mapping[str, object]] | None" = None, *, broadcast: bool = False) -> str:
        if self.fail:raise DeliveryFailure(False)
        ts=str(len(self.messages)+1)+'.000000'
        message: "DryRunMessage"={'key':key,'text':text,'parent':parent,'ts':ts,'blocks':blocks}
        if broadcast and parent:message['broadcast']=True
        self.messages.append(message)
        if self.lose_response:
            self.lose_response=False
            raise DeliveryFailure(True)
        return ts

    def lookup(self, key: str, parent: str | None = None, oldest: float | None = None) -> str | None:
        _ = parent, oldest
        return next((m['ts'] for m in self.messages if m['key']==key),None)

    def acknowledged(self, ts: str) -> bool:
        return ts in self.acks


class FailingNotifier(DryRunNotifier):
    @override
    def __init__(self) -> None:
        super().__init__();self.fail: bool=True
