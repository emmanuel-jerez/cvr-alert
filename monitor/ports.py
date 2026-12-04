"""Small injectable ports; adapters own network/storage details."""
from collections.abc import Iterable
from typing import TYPE_CHECKING, Literal, Protocol, TypeGuard, overload

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from .shopify import OrderRead
    from .sources import Snapshot
    from contextlib import AbstractContextManager
    from typing import LiteralString
    from .narrowing import JSON
    from .store import CommitState, Cursor, NotificationRow


class EventSource(Protocol):
    def read(self, kind: str, cutoff: int, orders: "OrderRead") -> object: ...


class OrderSource(Protocol):
    def read(self, cutoff: int) -> "OrderRead": ...


class AggregateSource(Protocol):
    def snapshot(self, tick: int, hourly: bool=False) -> "Snapshot": ...


class HistoricalSource(Protocol):
    def historical(self, tick: int, hourly: bool = False) -> "Snapshot": ...


class BeginningSource(AggregateSource, Protocol):
    def begin(self, now: int) -> None: ...


class ReadFailuresSource(Protocol):
    @property
    def read_failures(self) -> Iterable[object]: ...


class CurrentTickSource(Protocol):
    @property
    def current_tick(self) -> object: ...


class MetricRevisionSource(Protocol):
    @property
    def metric_revision(self) -> object: ...


class Notifier(Protocol):
    # Slack returns unchecked timestamps; callers own any stricter validation.
    def send(self, key: str, text: str, parent: str | None = None,
             blocks: "Sequence[Mapping[str, object]] | None" = None, *, broadcast: bool = False) -> object: ...
    def lookup(self, key: str, parent: str | None = None,
               oldest: float | None = None) -> object: ...
    def acknowledged(self, ts: str) -> bool: ...


class DeadlineNotifier(Notifier, Protocol):
    deadline: float


class Watchdog(Protocol):
    def ping(self, now: int) -> None: ...
    def fail(self, now: int) -> None: ...


def has_historical(source: object) -> TypeGuard[HistoricalSource]:
    # Presence only: keep dynamic lookup, descriptor exceptions and noncallable values.
    return hasattr(source, 'historical')


def has_begin(source: object) -> TypeGuard[BeginningSource]:
    return hasattr(source, 'begin')


def has_deadline(notifier: object) -> TypeGuard[DeadlineNotifier]:
    return hasattr(notifier, 'deadline')


class _SourceAttribute(Protocol):
    # Type the legacy lookup by capability, without adding validation or a second read.
    # Invalid capability values still reach the same caller/builtin and raise naturally.
    @overload
    def __call__(self, source: AggregateSource | ReadFailuresSource,
                 name: Literal['read_failures'], default: Iterable[object], /) -> object: ...
    @overload
    def __call__(self, source: AggregateSource | CurrentTickSource,
                 name: Literal['current_tick'], default: None, /) -> object: ...
    @overload
    def __call__(self, source: AggregateSource | MetricRevisionSource,
                 name: Literal['metric_revision'], default: None, /) -> object: ...


_source_attribute: _SourceAttribute = getattr


def source_read_failures(source: AggregateSource | ReadFailuresSource) -> object:
    return _source_attribute(source, 'read_failures', [])


def source_current_tick(source: AggregateSource | CurrentTickSource) -> object:
    return _source_attribute(source, 'current_tick', None)


def source_metric_revision(source: AggregateSource | MetricRevisionSource) -> object:
    return _source_attribute(source, 'metric_revision', None)


if TYPE_CHECKING:
    class Store(Protocol):
        postgres: bool

        @property
        def clock(self) -> "LiteralString": ...
        def sql(self, sql: "LiteralString", args: "Sequence[object]" = ()) -> "Cursor": ...
        def transaction(self) -> "AbstractContextManager[None]": ...
        def acquire(self, holder: str, ttl: float = 240) -> bool: ...
        def renew(self, holder: str, ttl: float = 240) -> bool: ...
        def release(self, holder: str) -> None: ...
        def load(self, namespace: str) -> tuple[int, int | None, "JSON"]: ...
        def commit(self, namespace: str, holder: str, version: int, tick: int, state: "CommitState",
                   intents: "Iterable[Mapping[str, object]]", records: "Iterable[tuple[int, str, object]]", live: bool = False) -> None: ...
        def rows(self, live: bool = False) -> list["NotificationRow"]: ...
        def claim(self, key: str, holder: str, now: float, live: bool = False, slack: float = 0) -> bool: ...
        def expire(self, key: str, live: bool = False) -> None: ...
        def delivered(self, key: str, holder: str, now: float, ts: str | None = None, status: str = 'sent',
                      live: bool = False, parent: str | None = None) -> None: ...
        def failed(self, row: "NotificationRow", holder: str, now: float, ambiguous: bool | int = False,
                   live: bool = False, retry_after: float = 0) -> None: ...
        def checks(self, namespace: str) -> list[tuple[int, str, "JSON"]]: ...
        def cache_get(self, tick: int, kind: str, revision: str) -> "JSON": ...
        def cache_existing(self, candidates: "Iterable[tuple[int, str]]", revision: str) -> set[tuple[int, str]]: ...
        def cache_put(self, tick: int, kind: str, revision: str, payload: object) -> None: ...
        def close(self) -> None: ...
