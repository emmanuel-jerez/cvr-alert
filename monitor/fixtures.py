"""Aggregate fixtures only; no customer, person, or order identifiers."""
from datetime import datetime
from typing import TYPE_CHECKING
from .core.timegrid import PT
from .core.detectors import SourceHealth
from .sources import Snapshot


if TYPE_CHECKING:
    from typing import TypedDict
    from .narrowing import JSON
    from .responses import Scalar

    class FixtureData(TypedDict):
        health: dict[int, dict[str, int]]
        hourly: dict[int, dict[str, int]]
        ingestion: dict[int, dict[str, int | float]]
        diagnostics: dict[int, dict[Scalar, JSON]]


def healthy(**changes: int | float) -> dict[str, int | float]:
    return dict(dict(orders_3h=20,matched_orders_3h=19,buyers_3h=19,linked_buyers_3h=19,
                     pageviews_30m=200,cart_people_60m=30,eg_orders_60m=5,purchase_events_3h=19,
                     valid_purchase_events_3h=19),**changes)


def ingestion() -> dict[str, int | float]:
    return {name+suffix:0 for name in ('pageview','purchase','cart') for suffix in ('_deliveries','_median_lag_seconds')}


class FixtureSource:
    def __init__(self, data: "FixtureData | None" = None) -> None:
        self.data: "FixtureData | None"=data;self.now: int | None=None;self.calls: list[tuple[int, bool]]=[];self.change: dict[str, int | float]={};self.failed: str | None=None;self.stale: bool=False

    def begin(self, now: int) -> None:
        self.now=now;self.calls=[]

    def snapshot(self, tick: int, hourly: bool=False) -> Snapshot:
        self.calls.append((tick,hourly))
        poll=self.now if self.now is not None else tick
        source=SourceHealth(poll-601 if self.stale else poll,self.failed!='shopify',self.failed!='pagination',
                            poll,self.failed!='posthog','offline fake actual poll')
        failures_by_source: dict[str | None, list[str]]={'posthog':['posthog:health'],
                'shopify':['shopify:orders'],'pagination':['shopify:orders']}
        failed_reads=(failures_by_source.get(self.failed,[])
                      if self.now is not None and tick==self.now//300*300 else [])
        if self.data is not None:
            day=datetime.fromtimestamp(tick,PT).date().isoformat()
            return Snapshot(self.data['health'].get(tick),self.data['hourly'].get(tick),
                            self.data['ingestion'].get(tick),self.data['diagnostics'].get(tick,{}),source,
                            day>='2026-09-15',failed_reads=failed_reads)
        return Snapshot(healthy(**self.change),dict(cohort=1000,converted=30,conv_eg=30,conv_any=30,traffic=200),
                        ingestion(),{},source,self.failed not in ('shopify','posthog','pagination'),failed_reads=failed_reads)
