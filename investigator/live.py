"""Read-only adapters project aggregates before redaction; raw responses are never recorded."""
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from typing import TYPE_CHECKING, Literal, NotRequired, Protocol, TypedDict, TypeGuard
import operator
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from monitor.decode import loads
import math
import re
import time
import unicodedata
from monitor.core.timegrid import PT, UTC, midnight
from monitor.http import ReadFailure
from monitor.queries import render as monitor_query
from monitor.shopify import Shopify, PRODUCTS, LINES, classify, decimal
from monitor.sources import PostHog
from .privacy import redact, slack_text
from .budget import BoundedHTTP, DeadlineExceeded, remaining
from .tool_support import canonical, window_bounds

if TYPE_CHECKING:
    from .tool_support import ToolArguments
    from monitor.narrowing import Env
    from monitor.store import Store
    from collections.abc import Mapping
    from monitor.narrowing import JSON
    from monitor.shopify import Channel, OrderRead

    class LiveReadBox(Protocol):
        @property
        def env(self) -> Env: ...
        @property
        def http(self) -> BoundedHTTP: ...
        @property
        def deadline(self) -> float: ...
        @property
        def packet(self) -> Mapping[str, object] | None: ...
        @property
        def store(self) -> Store | None: ...
        @property
        def namespace(self) -> str | None: ...

    class BreakdownReadBox(LiveReadBox, Protocol):
        live_order_seconds: float
        @property
        def live_order_budget_skips(self) -> set[date]: ...
        @property
        def live_orders(self) -> dict[date, tuple[int, OrderRead | None]]: ...


# Only unchecked provider/packet/database values use these native operations.
# Return values remain unchecked; eager schemas would change native failures.
_item: Callable[..., object] = operator.getitem
_setitem: Callable[..., None] = operator.setitem
_iter: Callable[..., Iterator[object]] = iter
_method: Callable[..., object] = getattr
_call: Callable[..., object] = operator.call
_methodcaller: Callable[..., Callable[[object], object]] = operator.methodcaller
_integer: Callable[..., int] = int
_float: Callable[..., float] = float
_fromisoformat: Callable[..., datetime] = datetime.fromisoformat
_fromtimestamp: Callable[..., datetime] = datetime.fromtimestamp
_join: Callable[..., str] = ' + '.join
_sorted: Callable[..., list[object]] = sorted
_set: Callable[..., set[object]] = set
_contains: Callable[..., bool] = operator.contains
_mod: Callable[..., object] = operator.mod
_slack_text: Callable[..., str] = slack_text
_loads: "Callable[..., JSON]" = loads
_items: Callable[..., Iterable[tuple[object, object]]] = operator.methodcaller('items')
_values: Callable[..., Iterable[object]] = operator.methodcaller('values')


def _get(value: object, *args: object) -> object:
    return _methodcaller('get', *args)(value)


def _is_number(value: object) -> TypeGuard[int | float]:
    return type(value) in (int, float)


def _is_int(value: object) -> TypeGuard[int]:
    return type(value) is int


def _is_float(value: object) -> TypeGuard[float]:
    return type(value) is float


class AggregateResponse(TypedDict):
    results: list[object]


def _complete(result: "JSON", columns: list[str]) -> TypeGuard[AggregateResponse]:
    return not (_get(result, 'error') or _get(result, 'hasMore') or _get(result, 'has_more') or
                _get(result, 'is_cached') or _get(result, 'columns') != columns or
                not isinstance(_get(result, 'results'), list))


def _is_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _rows(rows: list[object], columns: list[str]) -> TypeGuard[list[list[object]]]:
    return not any(not _is_list(row) or len(row) != len(columns) for row in rows)


class BreakdownTotals(TypedDict):
    people: int
    buyers: int


class BreakdownResult(TypedDict):
    rows: list[list[str | int]]
    totals: BreakdownTotals
    scope: str
    observed_at: str
    buyer_availability: str
    buyer_source: str
    live_order_read: Literal['ok', 'failed', 'not_attempted']
    order_read_at: str | None
    order_read_cutoff: str | None


class Bucket(TypedDict):
    hour: str
    value: int


class SeriesResult(TypedDict):
    buckets: list[Bucket]
    unit: str
    scope: str


class Issue(TypedDict):
    title: str
    occurrences: int


class ErrorsResult(TypedDict):
    issues: list[Issue]
    scope: str


class OrderTotals(TypedDict):
    orders: int
    matched: int
    unmatched: int


class OrderGroup(TypedDict):
    label: str
    matched: int
    unmatched: int


class ReconciliationResult(TypedDict):
    dimension: str
    rows_scope: str
    rows: list[OrderGroup]
    totals: dict[str, OrderTotals]
    observed_at: str
    scope: str


class HistoryRow(TypedDict):
    time: str
    detector: object
    values: dict[object, object]


class MetricScope(TypedDict):
    start: str
    end: str
    metric_revision: object


class HistoryResult(TypedDict):
    rows: list[HistoryRow]
    metric_scopes: list[MetricScope]
    sampling: str
    namespace_kind: str
    scope: str
    reason_legend: NotRequired[dict[str, object]]


class Unavailable(TypedDict):
    status: Literal['not_recorded']


class ChangeName(TypedDict):
    name: str
    count: int


class ChangeGroup(TypedDict):
    count: int
    names: list[ChangeName]


class UnavailableChanges(TypedDict):
    status: Literal['not_recorded']
    count: None
    names: list[ChangeName]
    reason: str


class ChangesResult(TypedDict):
    discounts_created: ChangeGroup
    discounts_updated: ChangeGroup
    product_updates: ChangeGroup
    price_updates: UnavailableChanges
    theme_publishes: UnavailableChanges
    app_installs: UnavailableChanges
    scope: str


class ContextMessage(TypedDict):
    channel: str
    hour: str
    author: Literal['teammate']
    text: str


class ContextResult(TypedDict):
    messages: list[ContextMessage]
    channels_checked: list[str]
    scope: str


POSTHOG = 'https://us.posthog.com/api/projects/194853/query/'
PAGE = "match(assumeNotNull(toString(properties.$current_url)), '^https://deals\\\\.beautyco\\\\.example/(eg41-bof-rd5|eg41-redesign|eg41-bof-otp-gifts|eg41-bof-gifts|eg41-bof|eg10-main-shopify)/?([?#].*)?$')"


def fmt(value: datetime) -> str:
    """UTC second-precision literal bounds avoid PostHog sort-key decimal overflow."""
    return value.astimezone(UTC).strftime('%Y-%m-%d %H:%M:%S')


def hogql(box: "LiveReadBox", sql: str, columns: list[str]) -> list[list[object]]:
    result = box.http(POSTHOG, {'query': {'kind': 'HogQLQuery', 'query': sql}, 'refresh': 'force_blocking'},
                      {'Authorization': 'Bearer ' + box.env['POSTHOG_API_KEY']})
    if not _complete(result, columns):
        raise ReadFailure('incomplete aggregate read')
    rows = result['results']
    if not _rows(rows, columns):
        raise ReadFailure('invalid aggregate shape')
    return rows


def count(value: object) -> int:
    if not _is_number(value) or not math.isfinite(value) or value < 0 or int(value) != value:
        raise ReadFailure('invalid count')
    return int(value)


def source_label_sql(expression: str) -> str:
    cleaned = (f"substringUTF8(trim(replaceRegexpAll(replaceRegexpAll(coalesce(toString({expression}), ''), "
               + r"'\\p{Cf}', ''), "
               + r"'[\\s\\p{Z}\\p{Cc}]+', ' ')), 1, 120)")
    return f"if(empty({cleaned}), '(none)', {cleaned})"


def source_label(value: str) -> str:
    value = ''.join(char for char in value if unicodedata.category(char) != 'Cf')
    return re.sub(r'[\s\x00-\x1f\x7f-\x9f]+', ' ', value).strip()[:120] or '(none)'


def breakdown(box: "BreakdownReadBox", args: "ToolArguments") -> BreakdownResult:
    start, end = window_bounds(args['window'])
    day = (end.astimezone(PT) - timedelta(seconds=1)).date()
    if start.astimezone(PT).date() != day:
        raise ReadFailure('first-view breakdown requires one Pacific day')
    at = end
    if box.packet and args['window'] == _item(box.packet['windows'], 'default'):
        packet_at = _fromisoformat(box.packet['time']).astimezone(PT)
        if packet_at.date() == day:
            at = packet_at
    cutoff = int(at.timestamp())
    orders = None
    live_order_read: Literal['ok', 'failed', 'not_attempted'] = 'not_attempted'
    order_read_at, order_read_cutoff = None, None
    beyond_read = False
    final_second_omitted = False
    day_end = int(midnight(day + timedelta(days=1)).timestamp())
    packet_at = _fromisoformat(box.packet['time']).astimezone(PT) if box.packet else None
    if packet_at is not None and (packet_at.date() == day or
            (day == packet_at.date() - timedelta(days=1) and 0 <= packet_at.timestamp() - day_end <= 10800)):
        if day not in box.live_orders:
            # Read up to the latest second in this Pacific day so the adapter
            # starts at this day's midnight minus three hours, even at midnight.
            read_cutoff = min(day_end - 1,
                              int(datetime.now(PT).timestamp()))
            # Keep identifiers only in this toolbox's transient cache. Cache a
            # failure too: later windows must not repeat a slow failed read.
            started = time.monotonic()
            seconds = min(90 - box.live_order_seconds, box.deadline - started)
            if seconds < 5:
                box.live_orders[day] = (read_cutoff, None)
                box.live_order_budget_skips.add(day)
            else:
                api = Shopify(box.env['SHOPIFY_CLIENT_ID'], box.env['SHOPIFY_CLIENT_SECRET'], http=box.http)
                # Both eligible days share read time; model and other tool time
                # between reads must not consume Shopify's 90-second allowance.
                api.deadline = min(started + seconds, box.deadline)
                # Wrap the underlying transport: the invocation wrapper would
                # otherwise replace this tighter provider deadline on HTTP.
                api.http = BoundedHTTP(box.http.http, api.deadline)
                try:
                    result = api.read(read_cutoff, full_day=True)
                    _ = remaining(api.deadline)
                    box.live_orders[day] = (read_cutoff, result if result.success and result.pagination_complete else None)
                except DeadlineExceeded:
                    box.live_orders[day] = (read_cutoff, None)
                finally:
                    box.live_order_seconds += time.monotonic() - started
        read_cutoff, read = box.live_orders[day]
        live_order_read = 'ok' if read is not None else 'failed'
        order_read_cutoff = datetime.fromtimestamp(read_cutoff, PT).isoformat()
        if read is not None:
            order_read_at = datetime.fromtimestamp(read.at, PT).isoformat()
            # Only the next midnight may exceed coverage by one second. The
            # adapter cannot read through midnight without changing its day.
            final_second_omitted = cutoff == day_end and read_cutoff == day_end - 1
            beyond_read = cutoff > read_cutoff and not final_second_omitted
            if not beyond_read:
                orders = read
    buyer_source = ('live Shopify orders (same read as the monitor)' if orders is not None
                    else 'six-hour warehouse order view')
    sql = monitor_query('hourly', cutoff, orders)['query']
    # The monitor normally scans the cutoff's day. A window ending at midnight
    # belongs to the preceding day; retain end as the arrival/purchase cutoff.
    sql = sql.replace(f"timestamp >= toDateTime('{fmt(midnight(at.astimezone(PT).date()))}')",
                      f"timestamp >= toDateTime('{fmt(midnight(day))}')")
    # Reuse exact Eye Gel qualification, purchaser protection and exclusions.
    sql = sql[:sql.index('  totals AS (')].rstrip().removesuffix(',')
    sql = re.sub(r'ARRAY JOIN \[tuple\([^\]]+\)\] AS g',
                 f'ARRAY JOIN [tuple({cutoff}, {int(start.timestamp())}, {int(end.timestamp())})] AS g', sql)
    if 'dimension' not in args:
        raise KeyError('dimension')
    dimension = args['dimension']
    direct = {'landing_page': 'page', 'country': 'first_country'}
    if dimension in direct:
        label = direct[dimension]
    elif dimension == 'new_vs_returning':
        label = f"if(person IN (SELECT person_id FROM events WHERE event = '$pageview' AND {PAGE} AND timestamp >= toDateTime('{fmt(start.astimezone(UTC) - timedelta(days=30))}') AND timestamp < toDateTime('{fmt(start)}')), 'returning', 'new')"
    else:
        source, medium = source_label_sql('properties.utm_source'), source_label_sql('properties.utm_medium')
        expression = {
            'utm_content': source_label_sql('properties.utm_content'),
            'utm_campaign': source_label_sql('properties.utm_campaign'),
            'utm_source_medium': f"if({source} = '(none)' AND {medium} = '(none)', '(none)', substringUTF8(concat({source}, ' / ', {medium}), 1, 120))",
            'device_type': "coalesce(toString(properties.$device_type), '(unknown)')",
            'browser': "coalesce(toString(properties.$browser), '(unknown)')",
        }[dimension]
        sql = sql.replace('SELECT person_id, uuid, timestamp, created_at, event,',
                          'SELECT person_id, uuid, timestamp, created_at, event, ' + expression + ' AS extra_label,', 1)
        sql = sql.replace('minIf(toUnixTimestamp(e.timestamp)',
                          "argMinIf(e.extra_label, tuple(e.timestamp, e.uuid), e.is_view AND e.created_at < fromUnixTimestamp(g.1)) AS extra_label,\n      minIf(toUnixTimestamp(e.timestamp)", 1)
        label = 'extra_label'
    sql += f''', groups AS (
      SELECT {label} AS label, count() AS people, countIf(bought_eg) AS buyers
      FROM classified WHERE in_cohort AND class = 'counted' GROUP BY label
    )'''
    if dimension in ('utm_content', 'utm_campaign', 'utm_source_medium'):
        sql += ''', private_sources AS (
          SELECT if(people >= 5, label, '(other source)') AS source, people, buyers FROM groups
        ), source_groups AS (
          SELECT source AS label, sum(people) AS people, sum(buyers) AS buyers
          FROM private_sources GROUP BY source
        )'''
    grouped = 'source_groups' if dimension in ('utm_content', 'utm_campaign', 'utm_source_medium') else 'groups'
    sql += f''' SELECT label, people, buyers, sum(people) OVER () AS total_people,
      sum(buyers) OVER () AS total_buyers FROM {grouped} ORDER BY people DESC, label LIMIT 10'''
    rows = hogql(box, sql, ['label', 'people', 'buyers', 'total_people', 'total_buyers'])
    return {'rows': [[source_label(str(r[0])) if dimension in ('utm_content', 'utm_campaign', 'utm_source_medium')
                      else str(r[0]), count(r[1]), count(r[2])] for r in rows],
            'totals': {'people': count(rows[0][3]) if rows else 0, 'buyers': count(rows[0][4]) if rows else 0},
            'scope': 'Filtered first-view cohort; qualifying Eye Gel buyers from ' + buyer_source + '. '
                     + (f'Live buyers are current as of the order read at {order_read_at}, covering orders created before {order_read_cutoff}. '
                        if orders is not None else '')
                     + ("Orders created in the day's final second are not counted. "
                        if final_second_omitted else '')
                     + ('The requested cutoff is after the cached live order read cutoff; warehouse orders were used. '
                        if beyond_read else '')
                     + ('The live order read was skipped because less than five seconds remained in the Shopify read-time budget or investigation deadline (live_order_read: failed). '
                        if day in box.live_order_budget_skips else '')
                     + 'Warehouse counts can be incomplete for the last six hours.'
                     + (' Returning means the person viewed one of the six monitored pages in the 30 days before the window start.'
                        if dimension == 'new_vs_returning' else ''),
            'observed_at': at.isoformat(),
            'buyer_availability': ('unavailable before Sep 15; zeros are not zero sales' if day.isoformat() < '2026-09-15' else
                                   'partial defect day' if day.isoformat() == '2026-09-15' else
                                   'current as of order_read_at' if orders is not None else 'warehouse history; freshness limited'),
            'buyer_source': buyer_source, 'live_order_read': live_order_read,
            'order_read_at': order_read_at, 'order_read_cutoff': order_read_cutoff}


# The SQL allowlist runs before labels leave PostHog. Apply it again to returned
# labels so a malformed provider response cannot put URL tokens into a result.
ENTRY_PATH = r'^/[a-z0-9-]{1,48}$'
ENTRY_DIGITS = r'[0-9]{8}'
ENTRY_HEX = r'[0-9a-f]{16}'
ENTRY_UUID = r'^/[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'
MONITORED_PAGES = ['/eg10-main-shopify', '/eg41-bof', '/eg41-bof-gifts',
                   '/eg41-bof-otp-gifts', '/eg41-redesign', '/eg41-bof-rd5']
ENTRY_WINDOWS = ('current', 'day_ago', 'week_ago')
ENTRY_FIELDS: tuple[Literal['people', 'reached_monitored', 'buyers'], ...] = ('people', 'reached_monitored', 'buyers')


class EntryCounts(TypedDict):
    people: int
    reached_monitored: int
    buyers: int


class EntryWindow(TypedDict):
    start: str
    end: str
    cutoff: str


class EntryRow(TypedDict):
    entry_page: str
    monitored: bool | None
    windows: dict[str, EntryCounts]
    source: NotRequired[str]


class EntryResult(TypedDict):
    rows: list[EntryRow]
    totals: dict[str, EntryCounts]
    windows: dict[str, EntryWindow]
    monitored_pages: list[str]
    split: NotRequired[str]
    scope: str


def entry_page_label(value: str) -> str:
    path = re.split(r'[?#]', value, maxsplit=1)[0].rstrip('/')
    if (re.fullmatch(ENTRY_PATH, path) and re.search('[a-z]', path)
            and not re.search(ENTRY_DIGITS, path) and not re.search(ENTRY_HEX, path)
            and not re.fullmatch(ENTRY_UUID, path)):
        return path
    return '(other path)'


def entry_pages(box: "LiveReadBox", args: "ToolArguments") -> EntryResult:
    return entry_diagnostic(box, args)


def entry_sources(box: "LiveReadBox", args: "ToolArguments") -> EntryResult:
    if 'split' not in args:
        raise KeyError('split')
    return entry_diagnostic(box, args, args['split'])


def entry_diagnostic(box: "LiveReadBox", args: "ToolArguments", split: str | None = None) -> EntryResult:
    start, end = window_bounds(args['window'])
    if end.astimezone(UTC) - start.astimezone(UTC) > timedelta(hours=24):
        raise ReadFailure('entry-page window exceeds 24 hours')
    at = end.astimezone(UTC)
    if box.packet and args['window'] == _item(box.packet['windows'], 'default'):
        at = max(at, _fromisoformat(box.packet['time']).astimezone(UTC))
    offset = at - end.astimezone(UTC)
    windows: dict[str, EntryWindow] = {}
    ranges: list[str] = []
    scan_ranges: list[str] = []
    tuples: list[str] = []
    for name, days in zip(ENTRY_WINDOWS, (0, 1, 7)):
        # Subtract calendar days in Pacific time, then add the elapsed cutoff
        # offset in UTC: comparisons retain wall-clock hours through DST.
        lo = start.astimezone(PT) - timedelta(days=days)
        hi = end.astimezone(PT) - timedelta(days=days)
        cutoff = (hi.astimezone(UTC) + offset).astimezone(PT)
        windows[name] = {'start': lo.isoformat(), 'end': hi.isoformat(), 'cutoff': cutoff.isoformat()}
        tuples.append(f"tuple('{name}', toDateTime('{fmt(hi)}'))")
        timestamp_range = f"timestamp >= toDateTime('{fmt(lo)}') AND timestamp < toDateTime('{fmt(cutoff)}')"
        scan_ranges.append(f'({timestamp_range})')
        ranges.append(f"(w.1 = '{name}' AND {timestamp_range} "
                      + f"AND created_at < toDateTime('{fmt(cutoff)}'))")
    fields = [f'{name}_{field}' for name in ENTRY_WINDOWS for field in ENTRY_FIELDS]
    aggregates: list[str] = []
    for name in ENTRY_WINDOWS:
        aggregates.extend([f"countIf(window = '{name}') AS {name}_people",
                           f"countIf(window = '{name}' AND last_monitored >= entry_at) AS {name}_reached_monitored",
                           f"countIf(window = '{name}' AND last_purchase > entry_at) AS {name}_buyers"])
    source_select = ''
    source_group = ''
    source_field = ''
    remainder = '(other pairs)' if split is not None else '(other entry pages)'
    top = 15 if split is not None else 10
    if split is not None:
        property_name = {'campaign': 'utm_campaign', 'ad': 'utm_content'}[split]
        source_select = (f"argMinIf({source_label_sql('properties.' + property_name)}, tuple(timestamp, uuid), "
                         + "event = '$pageview' AND timestamp < w.2) AS entry_source,\n        ")
        source_group = ', entry_source'
        source_field = ', source'
    # One events scan; host scope applies to entry views, not purchases.
    # Timestamp-only ranges allow pruning independently of ARRAY JOIN. Scope
    # entry views to the deals host; purchases arrive from checkout/server hosts.
    sql = f'''WITH per_person AS (
      SELECT w.1 AS window,
        {source_select}minIf(timestamp, event = '$pageview' AND timestamp < w.2) AS entry_at,
        argMinIf(replaceRegexpAll(replaceRegexpAll(replaceRegexpAll(
          assumeNotNull(toString(properties.$current_url)), '[?#].*$', ''),
          '^https?://[^/]*', ''), '/+$', ''), tuple(timestamp, uuid),
          event = '$pageview' AND timestamp < w.2) AS entry_path,
        argMinIf(if({PAGE}, 1, 0), tuple(timestamp, uuid),
          event = '$pageview' AND timestamp < w.2) AS entry_is_monitored,
        maxIf(timestamp, event = '$pageview' AND {PAGE}) AS last_monitored,
        maxIf(timestamp, event = 'purchase') AS last_purchase
      FROM events
      ARRAY JOIN [{', '.join(tuples)}] AS w
      WHERE (event = 'purchase' OR properties.$host = 'deals.beautyco.example')
        AND event IN ('$pageview', 'purchase')
        AND timestamp >= toDateTime('{fmt(start.astimezone(PT) - timedelta(days=7))}')
        AND timestamp < toDateTime('{fmt(at)}')
        AND ({' OR '.join(scan_ranges)})
        AND ({' OR '.join(ranges)})
      GROUP BY window, person_id
      HAVING countIf(event = '$pageview' AND timestamp < w.2) > 0
    ), paths AS (
      SELECT if(match(entry_path, '{ENTRY_PATH}') AND match(entry_path, '[a-z]')
        AND NOT match(entry_path, '{ENTRY_DIGITS}') AND NOT match(entry_path, '{ENTRY_HEX}')
        AND NOT match(entry_path, '{ENTRY_UUID}'),
        entry_path, '(other path)') AS entry_page{source_group},
        min(entry_is_monitored) AS all_monitored, max(entry_is_monitored) AS any_monitored,
        {', '.join(aggregates)}
      FROM per_person GROUP BY entry_page{source_group}
    )'''
    path_threshold = ' OR '.join(f'{name}_people >= 5' for name in ENTRY_WINDOWS)
    if split is not None:
        path_threshold = ' OR '.join(f'sum({name}_people) OVER (PARTITION BY entry_page) >= 5' for name in ENTRY_WINDOWS)
        source_threshold = ' OR '.join(f'sum({name}_people) OVER (PARTITION BY entry_source) >= 5' for name in ENTRY_WINDOWS)
        source_private = f", if({source_threshold}, entry_source, '(other source)') AS source"
    else:
        source_private = ''
    fold_source = f", if(position <= {top} AND current_people > 0, source, '{remainder}') AS source" if split is not None else ''
    sql += f''', private_labels AS (
      SELECT if({path_threshold},
        entry_page, '(other path)') AS label{source_private}, all_monitored, any_monitored, {', '.join(fields)}
      FROM paths
    ), pages AS (
      SELECT label AS entry_page{source_field}, min(all_monitored) AS all_monitored, max(any_monitored) AS any_monitored,
        {', '.join(f'sum({field}) AS {field}' for field in fields)}
      FROM private_labels GROUP BY label{source_field}
    ), ranked AS (
      SELECT *, row_number() OVER (ORDER BY current_people DESC, entry_page{source_field}) AS position FROM pages
    ), folded AS (
      SELECT if(position <= {top} AND current_people > 0, entry_page, '{remainder}') AS label{fold_source},
        all_monitored, any_monitored, {', '.join(fields)} FROM ranked
    ) SELECT label AS entry_page, min(all_monitored) AS all_monitored, max(any_monitored) AS any_monitored, {', '.join(f'sum({field}) AS {field}' for field in fields)}{source_field}
      FROM folded GROUP BY label{source_field} ORDER BY current_people DESC, entry_page{source_field} LIMIT {top + 1}'''
    raw = hogql(box, sql, ['entry_page', 'all_monitored', 'any_monitored', *fields, *(['source'] if split is not None else [])])
    rows: list[EntryRow] = []
    totals: dict[str, EntryCounts] = {name: {'people': 0, 'reached_monitored': 0, 'buyers': 0}
                                     for name in ENTRY_WINDOWS}
    for row in raw:
        values: dict[str, EntryCounts] = {}
        for index, name in enumerate(ENTRY_WINDOWS):
            counts: EntryCounts = {'people': count(row[3 + index * 3]),
                                   'reached_monitored': count(row[4 + index * 3]),
                                   'buyers': count(row[5 + index * 3])}
            values[name] = counts
            for field in ENTRY_FIELDS:
                totals[name][field] += counts[field]
        label = remainder if row[0] == remainder else entry_page_label(str(row[0]))
        source = source_label(str(row[-1])) if split is not None else ''
        if split is None and label != remainder and all(value['people'] < 5 for value in values.values()):
            label = '(other path)'
        all_monitored, any_monitored = count(row[1]), count(row[2])
        if all_monitored > any_monitored or any_monitored > 1:
            raise ReadFailure('invalid aggregate shape')
        monitored = bool(all_monitored) if all_monitored == any_monitored else None
        if label == remainder:
            monitored = None
        existing = next((item for item in rows if item['entry_page'] == label and item.get('source', '') == source), None)
        if existing is not None:
            if existing['monitored'] != monitored:
                existing['monitored'] = None
            for name in ENTRY_WINDOWS:
                for field in ENTRY_FIELDS:
                    existing['windows'][name][field] += values[name][field]
        else:
            entry: EntryRow = {'entry_page': label, 'monitored': monitored, 'windows': values}
            if split is not None:
                entry['source'] = source
            rows.append(entry)
    rows.sort(key=lambda row: (-row['windows']['current']['people'], row['entry_page'], row.get('source', '')))
    result: EntryResult = {'rows': rows, 'totals': totals, 'windows': windows, 'monitored_pages': MONITORED_PAGES.copy(),
            'scope': 'Entry page means the first deals.beautyco.example page viewed in the window. '
                     + 'Reached monitored counts people who viewed one of the six monitored pages at or after entry, before the cutoff. '
                     + 'Buyers are people with browser purchase events after entry for any product, not the monitor’s Eye Gel buyer definition. '
                     + 'Traffic is unfiltered: the monitor’s bot, Meta-network and non-US exclusions are not applied. '
                     + 'This is a diagnostic of where visitors land, not the monitor’s metric and not an attribution model. '
                     + 'Comparison windows shift by one and seven Pacific calendar days with the same delay from window end to cutoff. '
                     + 'When the current or a comparison window covers a clock-change hour, their lengths can differ: one can be empty or twice as long as the other. '
                     + 'Labels seen by fewer than five people in each of the three windows are combined as (other path). '
                     + 'The monitored flag uses the monitor’s full entry URL rule; it is unknown when entry URLs mix matching and nonmatching views. '
                     + ('The remainder includes comparison-only (page, source) pairs; its monitored flag is unknown because it can mix pages.'
                        if split is not None else
                        'The remainder includes comparison-only entry pages; its monitored flag is unknown because it can mix pages.')}
    if split is not None:
        result['split'] = split
        result['scope'] += (' Source is the ' + {'campaign': 'utm_campaign', 'ad': 'utm_content'}[split]
                            + ' UTM value on the entry page view, with Unicode format characters stripped, whitespace and control characters collapsed, '
                            + 'trimmed to 120 characters; missing or empty values use (none). '
                            + 'Source labels with fewer than five people in every window are combined as (other source), '
                            + 'counted across entry pages separately within each window. '
                            + 'Rows are the top fifteen current entry page/source pairs plus an (other pairs) remainder, '
                            + 'all sorted by current people; totals cover all pairs.')
    return result


def series(box: "LiveReadBox", args: "ToolArguments") -> SeriesResult:
    start, end = window_bounds(args['window'])
    lo, hi = int(start.timestamp()), int(end.timestamp())
    if 'metric' not in args:
        raise KeyError('metric')
    metric = args['metric']
    cte, join = '', ''
    if metric == 'pageviews':
        where, aggregate, unit = "event = '$pageview' AND " + PAGE, 'count()', 'pageview events (unfiltered)'
    elif metric == 'cart_adders':
        products = ','.join("'" + p + "'" for p in sorted(PRODUCTS))
        where, aggregate, unit = f"event = 'add_to_cart' AND toString(properties.product_id) IN ({products})", 'uniqExact(person_id)', 'distinct Eye Gel cart adders per bucket'
    elif metric == 'purchase_events_with_valid_order_id':
        where, aggregate, unit = "event = 'purchase'", "countIf(match(assumeNotNull(toString(properties.order_id)), '^[0-9]{6,}$'))", 'browser purchase events with syntactically valid order IDs (all products)'
    else:
        # Bound the materialized history CTE to the whole requested window.
        template = monitor_query('health', hi, None)['query']
        cte = template[:template.index('  viewers AS (')].rstrip().removesuffix(',')
        # The standard history CTE begins yesterday; widen only for multi-day requests.
        old = (end.astimezone(PT).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)).astimezone(UTC).strftime('%Y-%m-%d %H:%M:%S')
        cte = cte.replace(old, start.astimezone(UTC).strftime('%Y-%m-%d %H:%M:%S'))
        join = 'LEFT JOIN eg_orders AS o ON toString(e.properties.order_id) = o.oid'
        where = "event = 'purchase' AND o.channel = 'website' AND toDate(toTimeZone(timestamp, 'America/Los_Angeles')) = toDate(toTimeZone(o.ot, 'America/Los_Angeles'))"
        aggregate, unit = 'uniqExact(o.oid)', 'matched qualifying Eye Gel orders (warehouse history)'
    sql = f'''{cte}
      SELECT toUnixTimestamp(toStartOfHour(timestamp)) AS hour, {aggregate} AS value
      FROM events AS e {join} WHERE timestamp >= toDateTime('{fmt(start)}')
      AND timestamp < toDateTime('{fmt(end)}') AND created_at < toDateTime('{fmt(end)}')
      AND {where} GROUP BY hour ORDER BY hour LIMIT 170'''
    rows = hogql(box, sql, ['hour', 'value'])
    values = {_integer(r[0]): count(r[1]) for r in rows}
    bucket = lo // 3600 * 3600
    buckets: list[Bucket] = []
    while bucket < hi:
        buckets.append({'hour': datetime.fromtimestamp(bucket, PT).isoformat(), 'value': values.get(bucket, 0)})
        bucket += 3600
    return {'buckets': buckets, 'unit': unit,
            'scope': 'Hourly buckets clipped to the requested interval; missing groups are zero only after a complete aggregate read.'}


def errors(box: "LiveReadBox", args: "ToolArguments") -> ErrorsResult:
    start, end = window_bounds(args['window'])
    rows = hogql(box, f'''SELECT coalesce(toString(properties.$exception_type), 'unclassified exception') AS title,
      count() AS occurrences FROM events WHERE event = '$exception'
      AND timestamp >= toDateTime('{fmt(start)}')
      AND timestamp < toDateTime('{fmt(end)}')
      AND startsWith(toString(properties.$current_url), 'https://deals.beautyco.example/')
      GROUP BY title ORDER BY occurrences DESC LIMIT 100''', ['title', 'occurrences'])
    if len(rows) >= 100:
        raise ReadFailure('error aggregates truncated')
    return {'issues': [{'title': str(r[0]), 'occurrences': count(r[1])} for r in rows],
            'scope': 'Exception-type counts, not distinct error-tracking issue IDs; unclassified types require instrumentation review.'}


CHANGE_QUERY = '''query InvestigatorChanges($query: String!, $after: String) {
  events(first: 100, after: $after, query: $query, sortKey: CREATED_AT) {
    nodes { createdAt message ... on BasicEvent { action subjectType
      subject { ... on Product { legacyResourceId title }
                ... on ProductVariant { product { legacyResourceId title } } } } }
    pageInfo { hasNextPage endCursor }
  }
}'''
DISCOUNTS = {'DISCOUNT_AUTOMATIC_BXGY', 'DISCOUNT_AUTOMATIC_NODE', 'DISCOUNT_CODE_NODE', 'DISCOUNT_NODE', 'PRICE_RULE'}

ORDER_QUERY = '''query InvestigatorOrders($query: String!, $after: String) {
  orders(first: 25, after: $after, query: $query, sortKey: CREATED_AT) {
    nodes { id legacyResourceId createdAt sourceName app { id name } test tags
      paymentGatewayNames customerJourneySummary { ready customerOrderIndex }
      lineItems(first: 10) { nodes { product { legacyResourceId } } pageInfo { hasNextPage endCursor } } }
    pageInfo { hasNextPage endCursor }
  }
}'''


ORDER_MIX_QUERY = '''query InvestigatorOrderMix($query: String!, $after: String) {
  orders(first: 25, after: $after, query: $query, sortKey: CREATED_AT) {
    nodes { id legacyResourceId createdAt sourceName app { id } test tags
      subtotalPriceSet { shopMoney { amount currencyCode } }
      totalDiscountsSet { shopMoney { amount currencyCode } }
      discountCodes
      lineItems(first: 10) { nodes { product { legacyResourceId } } pageInfo { hasNextPage endCursor } } }
    pageInfo { hasNextPage endCursor }
  }
}'''
SHOP_CURRENCY_QUERY = 'query InvestigatorShopCurrency { shop { currencyCode } }'
# Verified from evidence/eg41-redesign-page-2026-10-01.json public_offer.products.
# Fixed labels avoid fetching visitor-facing product titles.
PACK_LABELS = {'8845892059188': '1-pack', '8845892681780': '2-pack', '8845892780084': '3-pack'}


class MixOrder(TypedDict):
    channel: "Channel"
    subtotal: Decimal
    discounts: Decimal
    products: set[str]
    codes: set[str]


class MixCode(TypedDict):
    code: str
    orders: int


class MixPopulation(TypedDict):
    orders: int
    average_order_before_discounts: float | None
    average_order_after_discounts: float | None
    discount_share: float | None
    pack_mix: dict[str, int]
    discount_codes: list[MixCode]


class MixWindow(TypedDict):
    start: str
    end: str
    qualifying_website: MixPopulation
    all_eye_gel: MixPopulation


class MixResult(TypedDict):
    windows: dict[str, MixWindow]
    currency_code: str
    observed_at: str
    scope: str


def mix_money(value: object, currency: str) -> Decimal:
    money = _item(value, 'shopMoney')
    amount = _item(money, 'amount')
    if not isinstance(amount, str) or not re.fullmatch(r'[0-9]{1,18}(?:\.[0-9]{1,6})?', amount):
        raise ReadFailure('invalid order mix money')
    if _item(money, 'currencyCode') != currency:
        raise ReadFailure('invalid order mix currency')
    return Decimal(amount)


def mix_cents(value: Decimal) -> float:
    return float(value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))


def mix_codes(value: object) -> set[str]:
    if not _is_list(value):
        raise ReadFailure('invalid order mix codes')
    codes: set[str] = set()
    for code in value:
        if not isinstance(code, str) or not code.strip():
            raise ReadFailure('invalid order mix codes')
        codes.add(code)
    return codes


def mix_population(orders: list[MixOrder]) -> MixPopulation:
    count = len(orders)
    subtotal = sum((o['subtotal'] for o in orders), Decimal(0))
    discounts = sum((o['discounts'] for o in orders), Decimal(0))
    before = subtotal + discounts
    # Count raw codes before cleaning/redaction; collisions must never promote
    # several personal codes past the threshold. Each order counts once per code.
    frequencies = Counter(code for o in orders for code in o['codes'])
    groups: Counter[str] = Counter()
    for order in orders:
        labels = {slack_text(''.join(c for c in code if unicodedata.category(c) != 'Cf'))
                  if frequencies[code] >= 5 else '(other codes)' for code in order['codes']}
        for label in labels or {'(no code)'}:
            groups[label] += 1
    rows: list[MixCode] = [{'code': label, 'orders': n} for label, n in sorted(groups.items())]
    return {'orders': count,
            'average_order_before_discounts': mix_cents(before / count) if count else None,
            'average_order_after_discounts': mix_cents(subtotal / count) if count else None,
            'discount_share': round(float(discounts / before), 6) if before else None,
            'pack_mix': {label: sum(pid in o['products'] for o in orders) for pid, label in PACK_LABELS.items()},
            'discount_codes': rows}


def shopify_order_mix(box: "LiveReadBox", args: "ToolArguments") -> MixResult:
    start, end = window_bounds(args['window'])
    if end.astimezone(UTC) - start.astimezone(UTC) > timedelta(hours=24):
        raise ReadFailure('order-mix window exceeds 24 hours')
    deadline = min(time.monotonic() + 90, box.deadline)
    # One cap covers authentication and every page across all three windows.
    # Wrap the underlying transport with the smaller deadline: nesting the
    # invocation wrapper would let it reset HTTP.deadline to the longer budget.
    api = Shopify(box.env['SHOPIFY_CLIENT_ID'], box.env['SHOPIFY_CLIENT_SECRET'],
                  http=BoundedHTTP(box.http.http, deadline))
    api.deadline = deadline
    api.authenticate()
    currency = _item(_item(api.request(SHOP_CURRENCY_QUERY, {}), 'shop'), 'currencyCode')
    if not isinstance(currency, str) or not re.fullmatch('[A-Z]{3}', currency):
        raise ReadFailure('invalid order mix currency')
    windows: dict[str, MixWindow] = {}
    for name, days in zip(ENTRY_WINDOWS, (0, 1, 7)):
        # Pacific calendar arithmetic retains clock hours through DST. Compare
        # instants in UTC so a repeated hour cannot enter outside the bounds.
        lo = (start.astimezone(PT) - timedelta(days=days)).astimezone(UTC) if days else start.astimezone(UTC)
        hi = (end.astimezone(PT) - timedelta(days=days)).astimezone(UTC) if days else end.astimezone(UTC)
        orders: dict[str, MixOrder] = {}
        for oid, channel, order in qualifying_orders(api, lo, hi, ORDER_MIX_QUERY):
            codes = mix_codes(_item(order, 'discountCodes'))
            products = {decimal(_item(_item(item, 'product'), 'legacyResourceId'))
                        for item in _iter(_item(_item(order, 'lineItems'), 'nodes')) if _get(item, 'product')}
            orders[oid] = {'channel': channel, 'subtotal': mix_money(_item(order, 'subtotalPriceSet'), currency),
                           'discounts': mix_money(_item(order, 'totalDiscountsSet'), currency),
                           'products': products, 'codes': codes}
        windows[name] = {'start': lo.astimezone(PT).isoformat(), 'end': hi.astimezone(PT).isoformat(),
                         'qualifying_website': mix_population([o for o in orders.values() if o['channel'] == 'website']),
                         'all_eye_gel': mix_population(list(orders.values()))}
    _ = remaining(deadline)
    return {'windows': windows, 'currency_code': currency, 'observed_at': datetime.now(PT).isoformat(),
            'scope': 'Eye Gel orders created inside each window, with at least one of the three monitor products, '
            + 'excluding test and recurring subscription orders, exactly as order_reconciliation. '
            + 'Qualifying website orders use the monitor source/app placements; all Eye Gel orders also include '
            + 'non-website and unclassified orders. Cancelled, unpaid and refunded orders are not excluded. '
            + 'Values cover the whole order, including gifts, other products and stacked codes: after discounts = subtotalPriceSet.shopMoney; '
            + 'before discounts = subtotalPriceSet.shopMoney + totalDiscountsSet.shopMoney; '
            + 'discount share = totalDiscountsSet / before-discount subtotal (a fraction). '
            + 'These are before returns. subtotalPriceSet excludes separately charged shipping/tax and includes tax when Shopify includes it in the subtotal. '
            + 'totalDiscountsSet includes order- and line-level discounts. Discounts can include shipping discounts and free-gift lines, '
            + 'so the before-discount average is not a product price. '
            + 'Money uses shopMoney in the shop currency, rounded to cents with halves up; empty averages and zero-denominator shares are null. '
            + 'Comparison windows shift one and seven calendar days in Pacific time, keeping wall-clock hours; '
            + 'a DST change hour can make windows differ in elapsed length. '
            + 'A shifted time within the repeated fall-back hour uses its first occurrence. '
            + 'Pack mix counts orders containing each product, once per product; multi-pack orders can appear in several rows. '
            + 'Codes below 5 orders within each window and population are folded into (other codes); '
            + 'orders without codes are (no code), including automatic discounts. '
            + 'For multiple codes, each code counts the order once; (other codes) counts an order once even with several rare codes. '
            + 'Discount-code rows are counts only; whole-order figures compare the alert window with the day and week before. '
            + 'You may compare the discount share between windows, but do not describe these whole-order figures as the discount customers received, '
            + "a product price or a code's discount. "
            + 'This compares orders, not prices shown on pages before checkout; unchanged orders cannot rule out a page-only offer change.'}


def qualifying_orders(api: Shopify, start: datetime, end: datetime,
                      graphql: str) -> Iterator[tuple[str, "Channel", object]]:
    """Complete each order's lines before applying the monitor's qualification.

    Raw orders and identifiers are transient; consumers must aggregate before
    returning. Keep reconciliation's native failures and pagination limits.
    """
    iso: Callable[[datetime], str] = lambda at: at.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')
    query = f"created_at:>='{iso(start)}' created_at:<'{iso(end)}'"
    seen: set[object] = set()
    after: object = None
    for _ in range(200):
        _ = remaining(api.deadline)
        page = _item(api.request(graphql, {'query': query, 'after': after}), 'orders')
        for order in _iter(_item(page, 'nodes')):
            at = _fromisoformat(_methodcaller('replace', 'Z', '+00:00')(_item(order, 'createdAt')))
            if not start <= at < end:
                continue
            lines, line_seen = _item(order, 'lineItems'), set[object]()
            for _ in range(50):
                if not _item(_item(lines, 'pageInfo'), 'hasNextPage'):
                    break
                cursor = _item(_item(lines, 'pageInfo'), 'endCursor')
                if not cursor or cursor in line_seen:
                    raise ReadFailure('incomplete line pagination')
                line_seen.add(cursor)
                more = _item(_item(api.request(LINES, {'id': _item(order, 'id'), 'after': cursor}), 'order'), 'lineItems')
                _ = _call(_method(_item(lines, 'nodes'), 'extend'), _item(more, 'nodes'))
                _setitem(lines, 'pageInfo', _item(more, 'pageInfo'))
            else:
                raise ReadFailure('line pagination limit')
            channel = classify(order)
            if channel is None:
                continue
            oid = _item(order, 'legacyResourceId')
            if not isinstance(oid, str) or not oid.isdecimal():
                raise ReadFailure('invalid order parameter')
            yield oid, channel, order
        if not _item(_item(page, 'pageInfo'), 'hasNextPage'):
            break
        after = _item(_item(page, 'pageInfo'), 'endCursor')
        if not after or after in seen:
            raise ReadFailure('incomplete order pagination')
        seen.add(after)
    else:
        raise ReadFailure('order pagination limit')


def order_reconciliation(box: "LiveReadBox", args: "ToolArguments") -> ReconciliationResult:
    start, end = window_bounds(args['window'])
    api = Shopify(box.env['SHOPIFY_CLIENT_ID'], box.env['SHOPIFY_CLIENT_SECRET'], http=box.http)
    api.deadline = min(time.monotonic() + 90, box.deadline)
    api.authenticate()
    orders: dict[str, tuple[str, "Channel", str, str, str]] = {}
    for oid, channel, order in qualifying_orders(api, start, end, ORDER_QUERY):
        surface = channel + ': ' + _slack_text(_get(_get(order, 'app') or {}, 'name') or
                                                _get(order, 'sourceName') or '(unknown)')
        payment = slack_text(_join(_sorted(_set(_item(order, 'paymentGatewayNames')))) or '(none)')
        summary: object | dict[str, object] = _get(order, 'customerJourneySummary') or {}
        index = _get(summary, 'customerOrderIndex') if _get(summary, 'ready') is True else None
        kind = ('new' if _is_int(index) and index == 1 else
                'returning' if _is_int(index) and index >= 2 else 'unknown')
        orders[oid] = (oid, channel, surface, payment, kind)
    matched: dict[str, str] = {}
    if orders:
        ids = ', '.join("'" + oid + "'" for oid in sorted(orders))
        rows = hogql(box, f'''SELECT toString(properties.order_id) AS oid,
          argMax(coalesce(toString(properties.$device_type), '(unknown)'), timestamp) AS device
          FROM events WHERE timestamp >= toDateTime('{fmt(start)}')
          AND timestamp < toDateTime('{fmt(end)}') AND event = 'purchase'
          AND toString(properties.order_id) IN ({ids}) GROUP BY oid LIMIT 5000''', ['oid', 'device'])
        if len(rows) >= 5000:
            raise ReadFailure('order matches truncated')
        for oid, device in rows:
            if not isinstance(oid, str) or oid not in orders or oid in matched or not isinstance(device, str):
                raise ReadFailure('invalid order match aggregate')
            matched[oid] = slack_text(device)
    totals: dict[str, OrderTotals] = {key: {'orders': 0, 'matched': 0, 'unmatched': 0} for key in ('qualifying_website', 'all_eye_gel')}
    groups: dict[str, OrderGroup] = {}
    if 'dimension' not in args:
        raise KeyError('dimension')
    dimension = args['dimension']
    for oid, channel, surface, payment, kind in orders.values():
        state = 'matched' if oid in matched else 'unmatched'
        for key in ('all_eye_gel', 'qualifying_website') if channel == 'website' else ('all_eye_gel',):
            totals[key]['orders'] += 1; totals[key][state] += 1
        if dimension != 'checkout_surface' and channel != 'website':
            continue
        label = {'checkout_surface': surface, 'payment_method': payment, 'new_vs_returning': kind,
                 'device': matched.get(oid, '(no browser event)')}[dimension]
        group = groups.setdefault(label, {'label': label, 'matched': 0, 'unmatched': 0})
        group[state] += 1
    rows = sorted(groups.values(), key=lambda r: (-(r['matched'] + r['unmatched']), r['label']))
    if len(rows) > 20:
        # Keep the device's unmatched row explicit, plus one slot for the remainder.
        fixed = [groups['(no browser event)']] if dimension == 'device' and '(no browser event)' in groups else []
        ranked = [r for r in rows if r not in fixed]
        limit = 19 - len(fixed)
        other: OrderGroup = {'label': '(other)', 'matched': sum(r['matched'] for r in ranked[limit:]),
                             'unmatched': sum(r['unmatched'] for r in ranked[limit:])}
        rows = sorted(ranked[:limit] + fixed + [other], key=lambda r: (-(r['matched'] + r['unmatched']), r['label']))
    _ = remaining(box.deadline)
    return {'dimension': dimension, 'rows_scope': 'all Eye Gel orders' if dimension == 'checkout_surface' else
                'qualifying website orders', 'rows': rows, 'totals': totals, 'observed_at': datetime.now(PT).isoformat(),
                'scope': 'Live Shopify Eye Gel orders created in the window, excluding test and recurring subscription orders, '
                + 'matched to browser purchase events carrying the same order ID inside the window as of observed_at; '
                + 'events arriving after the alert may now match. Only website orders count toward the monitor order match rate; '
                + 'non-website orders normally have no browser event, device is known only from the browser event, '
                + 'and checkout/payment labels are Shopify app and payment gateway names (sourceName when app name is absent).'}


# Detector keys come from unchecked database rows; native lookup keeps their errors.
MONITOR_FIELDS: dict[object, str] = {
    'cvr': 'state severity direction cohort converted rate expected p0 z raw_z relative baseline_days baseline_state numerator_availability reconstructed',
    'traffic': 'state severity direction visitors expected ratio reconstructed',
    'measurement': 'state severity reasons capture_state capture capture_rule capture_bound capture_floor capture_confidence matched_orders_3h orders_3h buyers_3h linkage pageviews_30m pageviews_expected healthy_ticks holds_cvr',
    'order_outage': 'state severity reason cart_people_60m orders_60m',
}


def monitor_rows(box: "LiveReadBox", args: "ToolArguments") -> HistoryResult | Unavailable:
    if box.store is None or box.namespace is None:
        return {'status': 'not_recorded'}
    _ = remaining(box.deadline)
    start, end = window_bounds(args['window'])
    duration = end.timestamp() - start.timestamp()
    if duration > 24 * 3600:
        raise ReadFailure('monitor history window exceeds 24 hours')
    hourly = duration > 3 * 3600
    rows: list[HistoryRow] = []
    metric_scopes: list[MetricScope] = []
    records = box.store.sql('SELECT tick, detector, result FROM run_log WHERE namespace=? AND tick>=? AND tick<=? ORDER BY tick, detector', (box.namespace, start.timestamp(), end.timestamp()))
    for row in records:
        _ = remaining(box.deadline)
        tick, detector = row['tick'], row['detector']
        # Operational notices are ineligible for investigation; keep its existing
        # funnel history and response budget while the full records stay in run_log.
        if detector=='monitor_read':
            continue
        if hourly and _mod(tick, 3600) != 300:
            continue
        value = _loads(row['result'])
        missing = _get(value, 'state') == 'missing_data'
        fields = 'state reason' if missing else MONITOR_FIELDS[detector]
        projected: dict[object, object] = {k: _item(value, k) for k in fields.split() if _contains(value, k)}
        if detector == 'measurement' and not missing and _contains(value, 'latency_evidence'):
            projected['latency_evidence'] = {source: {k: _item(entry, k) for k in ('state', 'median_lag_seconds') if _contains(entry, k)}
                                            for source, entry in _items(_item(value, 'latency_evidence'))}
        at = _fromtimestamp(tick, PT).isoformat()
        revision = _get(value, 'metric_revision', 'legacy-four-pages')
        if not metric_scopes or metric_scopes[-1]['metric_revision'] != revision:
            metric_scopes.append({'start': at, 'end': at, 'metric_revision': revision})
        else:
            metric_scopes[-1]['end'] = at
        rows.append({'time': at, 'detector': detector, 'values': projected})
    _ = remaining(box.deadline)
    result: HistoryResult = {'rows': rows, 'metric_scopes': metric_scopes, 'sampling': 'hourly H:05 checks' if hourly else 'every check',
                'namespace_kind': 'live' if box.namespace.startswith('live:') else 'shadow',
                'scope': 'Monitor check history: five-minute measurement/order-outage checks and hourly H:05 CVR/traffic checks; '
                + 'measurement rows are overlapping trailing three-hour totals and must never be summed; '
                + 'CVR expected/p0 come from pooled matching windows over the prior 14 days and traffic expected is '
                + 'the median of the previous seven same-hour visitor counts. metric_scopes identifies the page-set revision for each time range; '
                + 'rows without a saved revision used the historical four-page scope; five-pages-2026-10-01 used five pages; '
                + 'six-pages-2026-10-16 uses six pages. Do not compare counts across '
                + 'page-set revisions; calibration is intentionally retained across the October 1 and October 16 expansions.'}
    if len(canonical(result)) > 30000:
        reasons: dict[object, str] = {}
        for row in rows:
            values = row['values']
            for key, value in values.items():
                if _is_float(value):
                    values[key] = round(value, 6)
            for entry in _values(values.get('latency_evidence', {})):
                lag = _get(entry, 'median_lag_seconds')
                if _is_float(lag):
                    _setitem(entry, 'median_lag_seconds', round(lag))
            if 'reasons' in values:
                values['reasons'] = [reasons.setdefault(reason, 'r' + str(len(reasons) + 1))
                                     for reason in _iter(values['reasons'])]
        result['reason_legend'] = {code: reason for reason, code in reasons.items()}
        result['scope'] += (' Compact history: reason_legend expands reason codes; numeric values are rounded '
                            + 'to six decimal places and median lag to whole seconds; counts and recorded rule states are retained.')
    return result


def shopify_changes(box: "LiveReadBox", args: "ToolArguments") -> ChangesResult:
    start, end = window_bounds(args['window'])
    api = Shopify(box.env['SHOPIFY_CLIENT_ID'], box.env['SHOPIFY_CLIENT_SECRET'], http=box.http)
    api.deadline = min(time.monotonic() + 90, box.deadline)
    api.authenticate()
    types = DISCOUNTS | {'PRODUCT', 'PRODUCT_VARIANT'}
    query = ('comments:false AND (' + ' OR '.join('subject_type:' + t for t in sorted(types)) +
             ") AND created_at:>='" + start.astimezone(UTC).isoformat() + "' AND created_at:<'" + end.astimezone(UTC).isoformat() + "'")
    counts: Counter[tuple[str, str]] = Counter()
    seen: set[object] = set()
    after: object = None
    for _ in range(50):
        page = _item(api.request(CHANGE_QUERY, {'query': query, 'after': after}), 'events')
        for event in _iter(_item(page, 'nodes')):
            if _item(event, 'subjectType') not in types:
                raise ReadFailure('unexpected change subject')
            at = _fromisoformat(_methodcaller('replace', 'Z', '+00:00')(_item(event, 'createdAt')))
            if not start <= at < end or _item(event, 'action') not in ('create', 'update'):
                continue
            if _item(event, 'subjectType') in DISCOUNTS:
                counts[('discounts_' + ('created' if _item(event, 'action') == 'create' else 'updated'),
                        _slack_text(_item(event, 'message')))] += 1
            else:
                product: object | dict[str, object] = _get(event, 'subject') or {}
                product = _get(product, 'product', product)
                if str(_get(product, 'legacyResourceId')) in PRODUCTS:
                    counts[('product_updates', _slack_text(_item(product, 'title')))] += 1
        if not _item(_item(page, 'pageInfo'), 'hasNextPage'):
            break
        after = _item(_item(page, 'pageInfo'), 'endCursor')
        if not after or after in seen:
            raise ReadFailure('incomplete change pagination')
        seen.add(after)
    else:
        raise ReadFailure('change pagination limit')
    groups: dict[str, ChangeGroup] = {}
    for kind in ('discounts_created', 'discounts_updated', 'product_updates'):
        names: list[ChangeName] = [{'name': label, 'count': n} for (k, label), n in counts.items() if k == kind]
        groups[kind] = {'count': sum(r['count'] for r in names), 'names': names}
    unavailable: UnavailableChanges = {'status': 'not_recorded', 'count': None, 'names': [],
                   'reason': 'No historical audit source connected; current state cannot establish historical changes.'}
    return {'discounts_created': groups['discounts_created'], 'discounts_updated': groups['discounts_updated'],
            'product_updates': groups['product_updates'], 'price_updates': unavailable, 'theme_publishes': unavailable, 'app_installs': unavailable,
            'scope': 'Partial coverage: aggregate discount timeline messages and Eye Gel product updates. Product updates do not establish a price change; theme/app history is unavailable.'}


def slack_context(box: "LiveReadBox", args: "ToolArguments") -> ContextResult:
    start, end = window_bounds(args['window'])
    # Read-only bot history works without user-token search:read. Additional
    # marketing channels are explicitly configured as channel-id:name pairs.
    channels = {'C0EXAMPLE02': 'cro-test'}
    for item in box.env.get('INVESTIGATOR_MARKETING_CHANNELS', '').split(','):
        if item:
            channel, name = item.split(':', 1)
            if not re.fullmatch(r'C[A-Z0-9]+', channel) or not re.fullmatch(r'[a-z0-9_-]+', name):
                raise ReadFailure('invalid channel configuration')
            channels[channel] = name
    messages: list[ContextMessage] = []
    for channel, name in channels.items():
        cursor: object = ''
        seen: set[object] = set()
        for _ in range(50):
            response = box.http('https://slack.com/api/conversations.history',
                {'channel': channel, 'oldest': str(start.timestamp()), 'latest': str(end.timestamp()),
                 'limit': 100, 'cursor': cursor}, {'Authorization': 'Bearer ' + box.env['SLACK_BOT_TOKEN']}, form=True)
            if not _get(response, 'ok') or _get(response, 'is_limited'):
                raise ReadFailure('Slack history unavailable or incomplete')
            for message in _iter(_item(response, 'messages')):
                at = datetime.fromtimestamp(_float(_item(message, 'ts')), PT)
                if start <= at < end:
                    messages.append({'channel': name, 'hour': at.replace(minute=0, second=0, microsecond=0).isoformat(),
                                     'author': 'teammate', 'text': _slack_text(_get(message, 'text', ''))})
            cursor = _get(_get(response, 'response_metadata', {}), 'next_cursor', '')
            if not cursor:
                if _get(response, 'has_more'):
                    raise ReadFailure('Slack history missing cursor')
                break
            if cursor in seen:
                raise ReadFailure('Slack history cursor repeated')
            seen.add(cursor)
        else:
            raise ReadFailure('Slack history pagination limit')
    return {'messages': messages, 'channels_checked': list(channels.values()),
            'scope': 'Bot-accessible configured channels only; no workspace-wide search. Marketing channels not configured are not checked.'}


def read(box: "BreakdownReadBox", name: str, args: "ToolArguments") -> object:
    if name in ('vercel_deployments', 'gitlab_merges'):
        return {'status': 'not_recorded'}
    if name == 'posthog_ingestion':
        _, end = window_bounds(args['window'])
        row = PostHog(box.env['POSTHOG_API_KEY'], box.http).read('ingestion', int(end.timestamp()), None)
        _ = row.pop('tick')
        return redact({**row, 'observed_at': end.isoformat(), 'scope': 'Trailing 15-minute deliveries at window.end, not the entire requested window.'})
    backends: dict[str, Callable[["BreakdownReadBox", "ToolArguments"], object]] = {
                   'posthog_breakdown': breakdown, 'posthog_entry_pages': entry_pages, 'posthog_entry_sources': entry_sources, 'posthog_series': series,
                   'posthog_errors': errors, 'shopify_changes': shopify_changes,
                   'order_reconciliation': order_reconciliation, 'shopify_order_mix': shopify_order_mix, 'monitor_rows': monitor_rows,
                   'slack_context': slack_context}
    return redact(backends[name](box, args))
