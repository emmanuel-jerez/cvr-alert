"""Read-only catalogue, exact fixture matching and audited execution."""
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol, TypedDict, TypeGuard, override
import hashlib
import json
import operator
from math import inf
from pathlib import Path
import time
from monitor.decode import loads
from monitor.http import DETAIL_CODES, DeliveryFailure, ReadFailure, transient_read
from .budget import DeadlineExceeded
from .privacy import redact
from .schema import obj, schema_problems
from .tool_support import ToolArguments as ToolArguments, canonical as canonical, window_bounds as window_bounds

if TYPE_CHECKING:
    from monitor.narrowing import Env, JSON
    from monitor.store import Store
    from monitor.shopify import OrderRead
    from datetime import date
    from .schema import ExecutionEntry, ObjectSchema, Schema
    from .budget import BoundedHTTP

    class _HTTPCallable(Protocol):
        def __call__(self, url: str, body: Mapping[str, object] | None = None,
                     headers: Mapping[str, str] | None = None, form: bool = False) -> JSON: ...


class CatalogueEntry(TypedDict):
    type: Literal['function']
    name: str
    description: str
    parameters: "ObjectSchema"
    strict: Literal[True]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: "ObjectSchema"
    applies_to: frozenset[str]


# Keep Python's native indexing/iteration errors for malformed fixture JSON.
_fixture_item: Callable[..., object] = operator.getitem
_fixture_iter: Callable[..., Iterator[object]] = iter


def _expand_result(result: Mapping[object, object]) -> dict[object, object]:
    return {**result}


# Native unpacking produces a dict without validating its keys or values.
_fixture_expand: Callable[..., dict[object, object]] = _expand_result


def _is_dict(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _valid_arguments(value: object, schema: "Schema") -> TypeGuard[ToolArguments]:
    # The registry schema validates the complete dict, including window strings.
    return not schema_problems(value, schema)


DETECTORS = frozenset({'cvr', 'traffic', 'measurement', 'order_outage'})
DIMENSIONS = ['utm_campaign', 'utm_content', 'utm_source_medium', 'device_type', 'browser', 'country',
              'landing_page', 'new_vs_returning']
ORDER_DIMENSIONS = ['checkout_surface', 'payment_method', 'device', 'new_vs_returning']
METRICS = ['pageviews', 'cart_adders', 'purchases', 'purchase_events_with_valid_order_id']
WINDOW = obj({'start': {'type': 'string'}, 'end': {'type': 'string'}})


def tool(name: str, description: str, fields: "dict[str, Schema] | None" = None,
         applies_to: Iterable[str] = DETECTORS) -> ToolSpec:
    return ToolSpec(name=name, description=description, parameters=obj({**(fields or {}), 'window': WINDOW}),
                    applies_to=frozenset(applies_to))


REGISTRY: dict[str, ToolSpec] = {t.name: t for t in [
    tool('posthog_breakdown', 'READ ONLY. Top ten aggregate labels, people and Eye Gel buyers plus totals. ' +
         'Use packet.windows.default unless extending the investigation. Fixture scope and missing buyers are explicit.',
         {'dimension': {'type': 'string', 'enum': DIMENSIONS}}),
    tool('posthog_entry_pages', 'READ ONLY. Where visitors first land on deals.beautyco.example, including unmonitored pages; ' +
         'top ten current entry pages, remainder and totals for current, one-day and seven-day Pacific comparison windows. ' +
         'Window is at most 24 elapsed hours. ' +
         'Unfiltered people, reach to monitored pages and browser buyers for any product; diagnostic only, not monitor CVR.'),
    tool('posthog_entry_sources', 'READ ONLY. Campaign or ad UTM on each first deals.beautyco.example entry page view, including unmonitored pages; ' +
         'top fifteen current page/source pairs, remainder and totals for current, one-day and seven-day Pacific windows. ' +
         'At most 24 elapsed hours; unfiltered people, reach to monitored pages and any-product browser buyers. ' +
         'Diagnostic only, not monitor CVR or attribution.', {'split': {'type': 'string', 'enum': ['campaign', 'ad']}}),
    tool('posthog_series', 'READ ONLY. Hourly aggregate buckets. Some replay fixtures supply visitors (not pageview events) ' +
         'or trailing three-hour totals sampled hourly; inspect units, coverage and scope before interpreting.',
         {'metric': {'type': 'string', 'enum': METRICS}}),
    tool('posthog_errors', 'READ ONLY. Error issue titles and occurrence counts on deals.beautyco.example.'),
    tool('posthog_ingestion', 'READ ONLY. Per-source deliveries and median lag; trailing 15 minutes at window.end. ' +
         'Fewer than five deliveries means latency unavailable.'),
    tool('shopify_changes', 'READ ONLY. Discount changes, three Eye Gel pack price changes, theme publishes and app installs. ' +
         'Missing history is unavailable, never zero.'),
    tool('shopify_order_mix', 'READ ONLY. Compare Eye Gel order counts, before/after-discount order value, discount share, ' +
         'pack mix and discount-code order counts only for current, one-day and seven-day Pacific clock windows. ' +
         'Qualifying website orders and all Eye Gel orders separately; shop currency, aggregates only. ' +
         'At most 24 elapsed hours; codes used on fewer than 5 orders per window/population are folded. ' +
         'These are whole-order values including gifts and stacked codes, for window comparisons. ' +
         'Discounts can include shipping discounts and free-gift lines; compare discount share between windows. ' +
         'Checks offers in orders, not prices shown on pages.'),
    tool('order_reconciliation', 'READ ONLY. Eye Gel orders created in the window, matched (a browser purchase event ' +
         "carries the order's ID inside the window) versus unmatched, counted by checkout surface, payment method, " +
         'device or new vs returning. Aggregates only, no identifiers. Device comes from the browser event, so ' +
         'unmatched orders have no device. Totals cover qualifying website orders (the order match rate population) ' +
         'and all Eye Gel orders.', {'dimension': {'type': 'string', 'enum': ORDER_DIMENSIONS}}),
    tool('slack_context', 'READ ONLY. Redacted marketing/#cro-test context; teammate authors, Pacific hours, 300 characters each.'),
    tool('vercel_deployments', 'READ ONLY. Deployment context; live adapter not connected in this build.'),
    tool('gitlab_merges', 'READ ONLY. Merge context; live adapter not connected in this build.'),
    tool('monitor_rows', 'READ ONLY. Monitor rule history and same-hour baselines from live check history. Window only, ' +
         'at most 24 hours; every check up to three hours, hourly H:05 checks beyond three hours. Measurement rows ' +
         'are overlapping trailing three-hour totals and must never be summed. Large histories use reason_legend ' +
         'to expand reason codes and round numeric values to six decimal places (median lag to whole seconds); ' +
         'counts and recorded states stay intact.'),
]}


def catalogue(detector: object = None) -> list[CatalogueEntry]:
    return [{'type': 'function', 'name': t.name, 'description': t.description,
             'parameters': t.parameters, 'strict': True} for t in REGISTRY.values()
            if detector is None or detector in t.applies_to]


class BudgetExceeded(RuntimeError):
    pass


# Match only fixed message literals; provider text is never returned or recorded.
READ_FAILURE_CODES = {
    'incomplete aggregate read': 'aggregate_incomplete',
    'invalid aggregate shape': 'aggregate_shape',
    'invalid count': 'count_invalid',
    'first-view breakdown requires one Pacific day': 'breakdown_window',
    'error aggregates truncated': 'errors_truncated',
    'incomplete line pagination': 'line_cursor',
    'line pagination limit': 'line_limit',
    'invalid order parameter': 'order_parameter',
    'incomplete order pagination': 'order_cursor',
    'order pagination limit': 'order_limit',
    'order matches truncated': 'order_matches_truncated',
    'invalid order match aggregate': 'order_match_aggregate',
    'monitor history window exceeds 24 hours': 'monitor_history_window',
    'entry-page window exceeds 24 hours': 'entry_pages_window',
    'order-mix window exceeds 24 hours': 'order_mix_window',
    'invalid order mix money': 'order_mix_money',
    'invalid order mix currency': 'order_mix_currency',
    'invalid order mix codes': 'order_mix_codes',
    'unexpected change subject': 'change_subject',
    'incomplete change pagination': 'change_cursor',
    'change pagination limit': 'change_limit',
    'invalid channel configuration': 'channel_configuration',
    'Slack history unavailable or incomplete': 'slack_history_incomplete',
    'Slack history missing cursor': 'slack_history_cursor_missing',
    'Slack history cursor repeated': 'slack_history_cursor_repeated',
    'Slack history pagination limit': 'slack_history_limit',
}
NATIVE_ERRORS = (KeyError, TypeError, ValueError, OverflowError, AttributeError,
                 json.JSONDecodeError, UnicodeDecodeError)
ERROR_CODES = frozenset([
    'timeout', 'connection', 'http', 'malformed_response', 'posthog_timeout', 'posthog_concurrency',
    'read_failure_other', 'deadline', 'invalid_arguments', 'unsafe_arguments', 'result_too_large',
    'invalid_result', 'other', *DETAIL_CODES.values(), *READ_FAILURE_CODES.values(),
    *(error.__name__ for error in NATIVE_ERRORS), *(f'http_{status}' for status in range(100, 600)),
])


def error_code(error: Exception) -> str:
    if isinstance(error, DeliveryFailure):
        return f'http_{error.http_status}' if error.kind == 'http' and error.http_status is not None else error.kind
    if isinstance(error, ReadFailure):
        message = str(error)
        return DETAIL_CODES.get(message, READ_FAILURE_CODES.get(message, 'read_failure_other'))
    if isinstance(error, DeadlineExceeded):
        return 'deadline'
    return type(error).__name__ if type(error) in NATIVE_ERRORS else 'other'


class Toolbox(ABC):
    execution_log: "list[ExecutionEntry]"
    budget: int
    result_limit: int | None = None

    def __init__(self, budget: int = 12) -> None:
        self.execution_log = []
        self.budget = budget

    def call(self, name: object, args: object) -> dict[str, object]:
        if len(self.execution_log) >= self.budget:
            raise BudgetExceeded('tool budget exhausted; finalise')
        started = time.monotonic()
        safe_args: dict[str, object] = {}
        retried = False
        failure_code: str | None = 'invalid_arguments'
        result: dict[str, object]
        safe_name = name if isinstance(name, str) and name in REGISTRY else 'unknown_tool'
        try:
            if safe_name == 'unknown_tool' or not _valid_arguments(args, REGISTRY[safe_name].parameters):
                raise ValueError('invalid tool arguments')
            _ = window_bounds(args['window'])
            failure_code = 'unsafe_arguments'
            if redact(args) != args:
                raise ValueError('unsafe tool arguments')
            decoded: object = loads(canonical(args))
            if _is_dict(decoded):
                safe_args = decoded
            failure_code = None
            try:
                raw = self._call(safe_name, args)
            except DeliveryFailure as error:
                if not self._can_retry(error):
                    raise
                retried = True
                raw = self._call(safe_name, args)
            failure_code = 'invalid_result'
            value = redact(raw)
            if self.result_limit is not None and len(canonical(value)) > self.result_limit:
                failure_code = 'result_too_large'
                raise ValueError('aggregate result exceeds investigator size budget')
            if not _is_dict(value):
                raise ValueError('invalid tool result')
            result = value
            status = result.get('status', 'ok')
            if status not in ('ok', 'error', 'not_recorded'):
                raise ValueError('invalid tool status')
            if status == 'error':
                # Old fixtures lack a code; recorded codes must pass the allowlist.
                code = result.get('error_code')
                result['error_code'] = code if isinstance(code, str) and code in ERROR_CODES else 'read_failure_other'
            _ = canonical(result)  # Reject non-finite/non-JSON results before declaring success.
        except Exception as error:
            # Provider messages may contain credentials, query text or personal data.
            result = {'status': 'error', 'reason': 'read failed or invalid arguments',
                      'error_code': failure_code or error_code(error)}
            status = 'error'
        if retried:
            result['retried'] = True
        entry: "ExecutionEntry" = {
            'id': f't{len(self.execution_log) + 1}', 'name': safe_name, 'args': safe_args,
            'status': status, 'duration_ms': round((time.monotonic() - started) * 1000),
            'result_digest': hashlib.sha256(canonical(result).encode()).hexdigest(),
        }
        if status == 'error':
            code = result['error_code']
            if isinstance(code, str):
                entry['error_code'] = code
        if retried:
            entry['retried'] = True
        self.execution_log.append(entry)
        return {**result, 'status': status, 'tool_call_id': entry['id']}

    def _can_retry(self, error: DeliveryFailure) -> bool:
        _ = error
        return False

    @abstractmethod
    def _call(self, name: str, args: ToolArguments) -> object:
        raise NotImplementedError


class FixtureToolbox(Toolbox):
    case_dir: Path

    def __init__(self, case_dir: str | Path, budget: int = 12) -> None:
        super().__init__(budget)
        self.case_dir = Path(case_dir).resolve()

    @override
    def _call(self, name: str, args: ToolArguments) -> object:
        path = self.case_dir / (name + '.json')
        if not path.is_file():
            return {'status': 'not_recorded'}
        for entry in _fixture_iter(loads(path.read_text())):
            if canonical(_fixture_item(entry, 'args')) == canonical(args):
                result = _fixture_item(entry, 'result')
                return {**_fixture_expand(result), 'source': _fixture_item(entry, 'source'),
                        'recorded': _fixture_item(entry, 'recorded')}
        return {'status': 'not_recorded'}


class LiveToolbox(Toolbox):
    """Lazy live reads for recording and the gated Production investigator."""
    env: "Env"
    deadline: float
    http: "BoundedHTTP"
    packet: Mapping[str, object] | None
    store: "Store | None"
    namespace: str | None
    live_orders: "dict[date, tuple[int, OrderRead | None]]"
    live_order_seconds: float
    live_order_budget_skips: "set[date]"
    result_limit: int | None = 32000

    REQUIRED_ENV: tuple[str, ...] = ('POSTHOG_API_KEY', 'SHOPIFY_CLIENT_ID', 'SHOPIFY_CLIENT_SECRET', 'SLACK_BOT_TOKEN')

    def __init__(self, env: "Env | None" = None, http: "_HTTPCallable | None" = None,
                 packet: Mapping[str, object] | None = None, budget: int = 100,
                 deadline: float = inf, *, store: "Store | None" = None,
                 namespace: str | None = None) -> None:
        import os
        from monitor.http import HTTP
        from .budget import BoundedHTTP
        super().__init__(budget)
        self.env = os.environ if env is None else env
        missing = [key for key in self.REQUIRED_ENV if not self.env.get(key)]
        if missing:
            raise ValueError('Missing credentials: ' + ', '.join(missing))
        self.deadline = deadline
        self.http = BoundedHTTP(http or HTTP(), deadline)
        self.packet = packet
        self.live_orders = {}
        self.live_order_seconds = 0
        self.live_order_budget_skips = set()
        self.store, self.namespace = store, namespace

    @override
    def _can_retry(self, error: DeliveryFailure) -> bool:
        # Rate limits and concurrency limits need back-off, not an immediate retry.
        return (transient_read(error.kind, error.http_status)
                and error.kind != 'posthog_concurrency'
                and error.http_status != 429
                and self.deadline - time.monotonic() >= 60)

    @override
    def _call(self, name: str, args: ToolArguments) -> object:
        from .live import read
        # Toolbox.call redacts before validating, returning, hashing or recording.
        return read(self, name, args)
