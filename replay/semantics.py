"""Small reference oracle for cutoff/exclusion tests using synthetic fixtures only.

Real person-level data remains inside HogQL. No person-level export/import exists.
"""
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal, NotRequired, TypedDict

if TYPE_CHECKING:
    from collections.abc import Iterable

    class Event(TypedDict):
        timestamp: datetime
        created_at: datetime
        uuid: str
        event: str
        order_id: NotRequired[object]
        meta: NotRequired[object]
        screen: NotRequired[object]
        country: NotRequired[object]
        in_app: NotRequired[object]

    class Order(TypedDict):
        id: object
        created_at: datetime
        qualifying: object

    class Classification(TypedDict):
        classification: Literal["counted", "meta", "screen", "nonus"]
        any_purchase: bool
        eg_purchase: bool
        protection_diff: bool


def visible(event: "Event", cutoff: datetime, delay_minutes: float=0) -> bool:
    return event['timestamp'] < cutoff and event['created_at']+timedelta(minutes=delay_minutes) < cutoff


def classify(events: "Iterable[Event]", cutoff: datetime, qualifying_orders: "Iterable[Order]"=(),
             delay_minutes: float=0) -> "Classification":
    events = [e for e in events if e['timestamp'].astimezone(cutoff.tzinfo).date()==cutoff.date()
              and visible(e,cutoff,delay_minutes)]
    events.sort(key=lambda e:(e['timestamp'],e['uuid']))
    any_purchase = any(e['event']=='purchase' for e in events)
    ids = {o['id'] for o in qualifying_orders if o['created_at'].astimezone(cutoff.tzinfo).date()==cutoff.date()
           and o['created_at']+timedelta(minutes=delay_minutes)<cutoff and o['qualifying']}
    eg_purchase = any(e['event']=='purchase' and e.get('order_id') in ids for e in events)
    cause = ('meta' if any(e.get('meta',False) for e in events) else
             'screen' if any(e.get('screen',False) for e in events) else
             'nonus' if events and events[0].get('country','') not in ('','US')
             and not any(e.get('in_app',False) for e in events) else 'counted')
    return {'classification':'counted' if any_purchase else cause, 'any_purchase':any_purchase,
            'eg_purchase':eg_purchase, 'protection_diff':any_purchase and not eg_purchase and cause!='counted'}
