"""Shared Pacific check scheduling and baseline history slots."""
from collections.abc import Iterator
from datetime import datetime, timedelta

from .core.timegrid import PT, checks


def schedule(after: int | float, through: int | float) -> list[int]:
    start=datetime.fromtimestamp(after,PT).date(); end=datetime.fromtimestamp(through,PT).date()
    out: list[int]=[]
    while start<=end:
        out.extend(int(at.timestamp()) for at in checks(start) if after<at.timestamp()<=through)
        start+=timedelta(days=1)
    return out


def history_slots(tick: int | float, count: int) -> Iterator[int | None]:
    """Same Pacific wall times, newest first; None preserves skipped fold positions."""
    at=datetime.fromtimestamp(tick,PT)
    for i in range(1,count+1):
        prior=at-timedelta(days=i)
        # Fold matching remains a provisional policy, never merge repeated hours.
        yield int(prior.timestamp()) if prior.fold==at.fold else None
