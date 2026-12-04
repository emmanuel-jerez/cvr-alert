"""Pacific civil schedules represented by unique UTC instants (stdlib only)."""
from datetime import date, datetime, time, timedelta, timezone
from collections.abc import Iterator
from zoneinfo import ZoneInfo

PT = ZoneInfo('America/Los_Angeles')
UTC = timezone.utc


def midnight(day: date | str) -> datetime:
    if isinstance(day, str):
        day = date.fromisoformat(day)
    return datetime.combine(day, time(), PT)


def ticks(day: date | str, minutes: int=5) -> Iterator[datetime]:
    start = midnight(day).astimezone(UTC)
    end = midnight(midnight(day).date() + timedelta(days=1)).astimezone(UTC)
    while start < end:
        yield start.astimezone(PT)
        start += timedelta(minutes=minutes)


def checks(day: date | str) -> list[datetime]:
    # Repeated fall-back 01:05 instants are distinct; absent spring 02:05 is absent.
    return [t for t in ticks(day) if t.minute == 5 and 1 <= t.hour <= 23]


def cohort_bounds(check: datetime) -> tuple[datetime, datetime]:
    # Contract H-3:00 is a Pacific civil-clock boundary. DST can make the
    # elapsed span two/four hours; never invent a missing scheduled check.
    end = check.replace(minute=0, second=0, microsecond=0)
    start = max(midnight(check.date()), end - timedelta(hours=3))
    return start.astimezone(UTC), end.astimezone(UTC)
