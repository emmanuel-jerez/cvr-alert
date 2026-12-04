"""One full-window distinct query, with disjoint order-day parameters; no count summation."""
from datetime import datetime, timedelta
from pathlib import Path
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Literal, Protocol, TypedDict
from .core.timegrid import PT, UTC, midnight, cohort_bounds
from src.meta_prefixes import render as render_prefixes, load_prefixes

if TYPE_CHECKING:
    class OrderRows(Protocol):
        @property
        def orders(self) -> Iterable[Iterable[object]]: ...

    class HogQLQuery(TypedDict):
        kind: Literal['HogQLQuery']
        query: str

TEMPLATE=Path(__file__).with_name('queries')/'aggregates.sql'
WAREHOUSE=TEMPLATE.with_name('warehouse_orders.sql')
VIEW=TEMPLATE.with_name('eg_orders_view.sql')
LIVE_ORDERS='''  eg_orders AS (
    SELECT o.1 AS oid'''
CHANNELS={'website','non_website','unclassified'}
# Scope revision is independent of SQL/prefix cache invalidation. Bump on page-set changes.
PAGE_SET_REVISION='six-pages-2026-10-16'


def render(kind: str, cutoff: int, orders: "OrderRows | None") -> "HogQLQuery":
    at=datetime.fromtimestamp(cutoff,PT)
    text=render_prefixes(load_prefixes(),TEMPLATE.read_text())
    section='hourly' if kind=='diagnostics' else kind
    sql=text.split('-- QUERY '+section+'\n')[1].split('-- END QUERY')[0]
    if kind=='diagnostics':
        sql=sql[:sql.index('  totals AS (')]+text.split('-- QUERY diagnostics_tail\n')[1].split('-- END QUERY')[0]
    fmt: Callable[[datetime], str]=lambda t:t.astimezone(UTC).strftime('%Y-%m-%d %H:%M:%S')
    start=midnight(at.date()); lower,upper=cohort_bounds(at)
    values: dict[str, str | int]=dict(start=fmt(start),end=fmt(at),order_start=fmt(midnight(at.date()-timedelta(days=1))),
                # Subtract in UTC to preserve HogQL's elapsed-time bounds across DST.
                lag_start=fmt(start.astimezone(UTC)-timedelta(days=2)),
                created_start=fmt(start.astimezone(UTC)-timedelta(hours=1)),
                lookback=fmt(datetime.fromtimestamp(cutoff-10800,UTC)),start_epoch=cutoff,end_epoch=cutoff+1,delay_seconds=0,
                hourly_grid=f'[tuple({cutoff}, {int(lower.timestamp())}, {int(upper.timestamp())})]',
                hourly_ticks=f'[{cutoff}]',tick_grid=f'[{cutoff}]')
    for key,value in values.items():sql=sql.replace('{'+key+'}',str(value))
    if orders is None:
        if LIVE_ORDERS not in sql:return {'kind':'HogQLQuery','query':sql.strip()}
        # Prior-day history: qualifying warehouse orders from the 6-hour materialized view.
        start=sql.index(LIVE_ORDERS);end=sql.index('  ),\n',start)+len('  ),\n')
        cte=''.join(l+'\n' for l in WAREHOUSE.read_text().splitlines() if not l.startswith('--'))
        values2=dict(order_start=values['order_start'],end=values['end'])
        for key,value in values2.items():cte=cte.replace('{'+key+'}',str(value))
        return {'kind':'HogQLQuery','query':(sql[:start]+cte+sql[end:]).strip()}
    return {'kind':'HogQLQuery','query':sql.replace('{orders}',literal(orders.orders,cutoff)).strip()}


def literal(orders: Iterable[Iterable[object]], cutoff: int) -> str:
    # Inlined, not HogQL placeholders: JSON tuples arrive as mixed-type arrays.
    # Every field is validated here (decimal ID, integer epoch, fixed channel), so nothing is injectable.
    rows=["tuple('', 0, '')"]
    for oid,created,channel in orders:
        if not (isinstance(oid,str) and oid.isdecimal() and isinstance(created,int) and channel in CHANNELS):
            raise ValueError('invalid order parameter')
        if created>=cutoff:continue
        rows.append(f"tuple('{oid}', {created}, '{channel}')")
    return '['+', '.join(rows)+']'
