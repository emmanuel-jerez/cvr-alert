"""One invocation deadline, including provider pagination and model round trips."""
import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Protocol, overload

from monitor.http import HTTP

if TYPE_CHECKING:
    from monitor.narrowing import JSON

    class _HTTPCallable(Protocol):
        def __call__(self, url: str, body: Mapping[str, object] | None = None,
                     headers: Mapping[str, str] | None = None, form: bool = False) -> JSON: ...


class DeadlineExceeded(RuntimeError):
    pass


def remaining(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise DeadlineExceeded('investigator deadline exceeded')
    return seconds


class BoundedHTTP:
    """Keep nested adapters from replacing the invocation's deadline."""
    http: Callable[..., "JSON"]
    deadline: float

    def __init__(self, http: "_HTTPCallable", deadline: float) -> None:
        self.http, self.deadline = http, deadline

    @overload
    def __call__(self, url: str, body: None = None,
                 headers: Mapping[str, str] | None = None, form: bool = False) -> "JSON": ...

    @overload
    def __call__(self, url: str, body: Mapping[str, object],
                 headers: Mapping[str, str] | None = None, form: bool = False) -> "JSON": ...

    def __call__(self, *args: object, **kwargs: object) -> "JSON":
        _ = remaining(self.deadline)
        if isinstance(self.http, HTTP):
            self.http.deadline = self.deadline
        result = self.http(*args, **kwargs)
        _ = remaining(self.deadline)
        return result
