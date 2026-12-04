"""The external watchdog owns its delivery path; it never uses the service notifier."""
from collections.abc import Callable
from typing import TYPE_CHECKING, Literal, NotRequired
from .core.detectors import watchdog
from .http import PingHTTP

if TYPE_CHECKING:
    from .core.detectors import WatchdogResult

    class WatchdogAlert(WatchdogResult):
        time: int
        seconds_since_evaluation: NotRequired[int | None]


class Heartbeat:
    def __init__(self, url: str | None=None, fail_url: str | None=None,
                 http: Callable[[str], None] | None=None) -> None:
        self.url: str | None=url;self.fail_url: str | None=fail_url;self.http: Callable[[str], None]=http or PingHTTP()

    def ping(self, now: int) -> None:
        _ = now
        if self.url:self.http(self.url)

    def fail(self, now: int) -> None:
        _ = now
        if self.fail_url:self.http(self.fail_url)


class SimulatedWatchdog:
    def __init__(self) -> None:
        self.last: int | None=None;self.signals: list[tuple[Literal['ping', 'fail'], int]]=[];self.alerts: list["WatchdogAlert"]=[]

    def ping(self, now: int) -> None:
        self.last=now;self.signals.append(('ping',now))

    def fail(self, now: int) -> None:
        self.signals.append(('fail',now))
        self.alerts.append({**watchdog(now,now,now-900,3),'time':now})

    def check(self, now: int) -> "WatchdogResult":
        value=watchdog(now,self.last)
        if value['state']=='alert':self.alerts.append({**value,'time':now,'seconds_since_evaluation':now-self.last if self.last is not None else None})
        return value
