"""Pure JSON and Pacific-window helpers shared by tools and live reads."""
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, NotRequired, TypedDict
import json
from monitor.core.timegrid import PT


if TYPE_CHECKING:
    from .packet import Window


class ToolArguments(TypedDict):
    window: "Window"
    dimension: NotRequired[str]
    metric: NotRequired[str]
    split: NotRequired[str]


def canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def window_bounds(window: "Window | Mapping[str, str]") -> tuple[datetime, datetime]:
    start, end = (datetime.fromisoformat(window[k]) for k in ('start', 'end'))
    if any(t.tzinfo is None or t.utcoffset() != t.astimezone(PT).utcoffset() for t in (start, end)):
        raise ValueError('window must use Pacific ISO offsets')
    if not start < end or end - start > timedelta(days=7):
        raise ValueError('window must be ordered and at most seven days')
    return start, end

