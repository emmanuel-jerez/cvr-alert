"""Injectable HTTP transport. Never include request bodies or credentials in errors."""
import json
import logging
import random
import re
import math
import time
from collections.abc import Callable, Mapping
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from typing import TYPE_CHECKING, Final, Literal, Protocol, TypedDict, TypeVar
from .decode import loads

if TYPE_CHECKING:
    from contextlib import AbstractContextManager
    from .narrowing import JSON

    T = TypeVar('T')

    class _Response(Protocol):
        def read(self) -> bytes: ...


type DeliveryKind = Literal['timeout','connection','http','malformed_response','posthog_timeout','posthog_concurrency']
type PostHogKind = Literal['posthog_timeout','posthog_concurrency']


class ReadFailure(RuntimeError):
    pass


class DeliveryFailure(RuntimeError):
    error: "JSON" = None

    def __init__(self, ambiguous: bool=False, retry_after: float=0, kind: str='connection', http_status: int | None=None) -> None:
        super().__init__('delivery failed')
        self.ambiguous: bool=ambiguous;self.retry_after: float=retry_after
        self.kind: DeliveryKind=kind if kind in ('timeout','connection','http','malformed_response','posthog_timeout','posthog_concurrency') else 'connection'
        self.http_status: int | None=http_status if type(http_status) is int and 100<=http_status<=599 else None


READ_ERRORS: Final=(ReadFailure,DeliveryFailure,KeyError,TypeError,ValueError,OverflowError,AttributeError)
DETAIL_CODES: Final[dict[str, str]]={
    'event query incomplete or cached':'event_incomplete_or_cached', 'event query incomplete':'event_incomplete',
    'unexpected aggregate schema':'aggregate_schema', 'event query malformed':'event_malformed',
    'event grid incomplete':'event_grid', 'invalid aggregate value':'aggregate_value', 'negative count':'negative_count',
    'source budget exhausted':'source_budget', 'order read budget exceeded':'order_budget',
    'malformed identifier':'identifier', 'invalid access token response':'token_response',
    'invalid access token expiry':'token_expiry', 'order query incomplete':'order_incomplete',
    'order read throttled':'order_throttled', 'order search filter not understood':'search_warning',
    'line pagination incomplete':'line_cursor', 'order pagination incomplete':'order_cursor',
}


class ReadFailureEntry(TypedDict):
    provider: str
    query_kind: str
    error_class: str
    detail_code: str
    transport_kind: DeliveryKind | None
    http_status: int | None
    elapsed_s: float
    attempt: int
    retried: bool
    skip_reason: str | None
    recovered: bool
    retry_after_s: float | None
    retry_wait_s: float
    remaining_budget_s: float | None


def transient_read(transport: DeliveryKind | None, status: int | None) -> bool:
    """The retry eligibility rule, also used to classify monitor read episodes."""
    return (transport in ('timeout','connection','posthog_timeout','posthog_concurrency')
            or transport=='http' and (status==429 or status is not None and 500<=status<=599))


def current_read(read: "Callable[[], T]", provider: str, kind: str, failures: list[ReadFailureEntry] | None, deadline: float, *,
                 sleep: Callable[[float], None] | None=None,
                 jitter: Callable[[float, float], float] | None=None,
                 clock: Callable[[], float] | None=None) -> "T":
    if failures is None:return read()
    sleep=sleep or time.sleep; jitter=jitter or random.uniform; clock=clock or time.monotonic
    entries: list[ReadFailureEntry]=[]
    try:
        attempt=0
        while True:
            attempt+=1
            started=clock()
            try:
                value=read()
                for entry in entries:entry['recovered']=True
                return value
            except READ_ERRORS as error:
                transport=error.kind if isinstance(error,DeliveryFailure) else None
                status=error.http_status if isinstance(error,DeliveryFailure) else None
                transient=transient_read(transport,status)
                skip='non_transient' if not transient else 'retry_exhausted' if attempt==3 else None
                requested=error.retry_after if isinstance(error,DeliveryFailure) else 0
                wait=max(jitter(10 if attempt==1 else 15,20),requested) if skip is None else 0
                cap=60 if provider=='posthog' else 30
                remaining=deadline-clock()
                if skip is None and (not math.isfinite(wait) or wait>cap):skip='retry_after_exceeds_cap'
                if skip is None and wait+30>remaining:skip='budget'
                entry: ReadFailureEntry={'provider':provider,'query_kind':kind,
                           'error_class':type(error).__name__ if type(error) in READ_ERRORS+(json.JSONDecodeError,UnicodeDecodeError) else 'other',
                           'detail_code':transport if transport else DETAIL_CODES.get(str(error),'other') if type(error) is ReadFailure else 'other',
                           'transport_kind':transport,'http_status':status,'elapsed_s':round(clock()-started,3),
                           'attempt':attempt,'retried':skip is None,'skip_reason':skip,'recovered':False,
                           'retry_after_s':requested if math.isfinite(requested) else None,
                           'retry_wait_s':wait if skip is None else 0,
                           'remaining_budget_s':round(max(0,remaining),3) if math.isfinite(remaining) else None}
                entries.append(entry);failures.append(entry)
                if skip:raise
                sleep(wait)
                # Scheduler delays can consume the allowance after the decision to retry.
                if clock()+30>deadline:
                    entry['retried']=False;entry['skip_reason']='budget'
                    raise
    finally:
        for entry in entries:logging.warning(json.dumps(entry,sort_keys=True))


def retry_after(value: str) -> float:
    try:return max(0,float(value))
    except (ValueError,TypeError):
        try:return max(0,parsedate_to_datetime(value).timestamp()-time.time())
        except (ValueError,TypeError,OverflowError):return 0


def posthog_error(value: "JSON") -> PostHogKind | None:
    """Recognize only backend limit codes; never retain response text in diagnostics."""
    if isinstance(value, dict):
        for key in ('exception_code', 'code'):
            if str(value.get(key)) in ('159', '202'):
                return 'posthog_timeout' if str(value[key])=='159' else 'posthog_concurrency'
        return next((kind for key in ('error','errors','detail','message','type','exception','exception_name')
                     if (kind := posthog_error(value.get(key)))), None)
    if isinstance(value, list):
        return next((kind for item in value if (kind := posthog_error(item))), None)
    if isinstance(value, str):
        normalized=value.lower().replace('_',' ')
        if any(text in normalized for text in ('too many simultaneous queries','too many concurrent queries')) or re.search(r'\bCode: ?202\b',value):
            return 'posthog_concurrency'
        if any(text in normalized for text in ('timeout exceeded','query timed out')) or re.search(r'\bCode: ?159\b',value):
            return 'posthog_timeout'
    return None


class HTTP:
    deadline: float=float('inf')

    def __call__(self, url: str, body: Mapping[str, object] | None=None,
                 headers: Mapping[str, str] | None=None, form: bool=False) -> "JSON":
        if form:
            data=urlencode({k:str(v).lower() if isinstance(v,bool) else v for k,v in body.items()}).encode()  # pyright: ignore[reportOptionalMemberAccess]  form body may be None; the native error is the contract
            kind='application/x-www-form-urlencoded'
        else:
            data=json.dumps(body).encode() if body is not None else None;kind='application/json'
        request=Request(url,data=data,headers={'Content-Type':kind,**(headers or {})})
        remaining=self.deadline-time.monotonic()
        if remaining<=0:raise DeliveryFailure(False,kind='timeout')
        # urlopen returns a context-managed response whose read() returns bytes.
        open_response: "Callable[..., AbstractContextManager[_Response]]" = urlopen
        try:
            with open_response(request,timeout=min(20,remaining)) as response:
                raw=response.read()
                return loads(raw) if raw else {}
        except HTTPError as error:
            backend=None
            if error.code not in (401,403) and url.startswith('https://us.posthog.com/api/projects/194853/query/'):
                try:
                    raw=error.read(8192).decode('utf-8',errors='replace')
                    try:payload: "JSON"=loads(raw)
                    except ValueError:payload=raw
                    backend=posthog_error(payload)
                except (OSError,HTTPException):pass
            raise DeliveryFailure(error.code>=500,retry_after(error.headers.get('Retry-After','0')),
                                  kind=backend or 'http',http_status=error.code) from None
        except (TimeoutError, URLError, OSError, HTTPException) as error:
            kind='timeout' if isinstance(error,TimeoutError) or isinstance(getattr(error,'reason',None),TimeoutError) else 'connection'
            raise DeliveryFailure(True,kind=kind) from None
        except ValueError:
            raise DeliveryFailure(True,kind='malformed_response') from None


class PingHTTP:
    def __call__(self, url: str) -> None:
        # The same byte-reading contract applies to ping responses.
        open_response: "Callable[..., AbstractContextManager[_Response]]" = urlopen
        try:
            with open_response(Request(url,headers={'User-Agent':'cvr-alert-monitor/1 (watchdog)'}),timeout=5) as response:
                _ = response.read()
        except Exception as error:
            logging.getLogger(__name__).error('Watchdog signal failed: %s',type(error).__name__)
            raise DeliveryFailure(False) from None
