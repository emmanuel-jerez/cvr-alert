"""Bounded, mature history refill after committed evaluation and delivery."""
from datetime import datetime
import json
import time
from typing import TYPE_CHECKING, Literal, NotRequired, Protocol, TypedDict

from .core.timegrid import PT
from .schedule import history_slots, schedule
from .sources import historical_complete


if TYPE_CHECKING:
    from collections.abc import Iterable
    from .sources import Snapshot

    class WarmupCache(Protocol):
        def cache_existing(self, candidates: Iterable[tuple[int, str]],
                           revision: str) -> set[tuple[int, str]]: ...

    class WarmupSource(Protocol):
        @property
        def deadline(self) -> float: ...
        @property
        def store(self) -> WarmupCache | None: ...
        @property
        def revision(self) -> str: ...
        def historical(self, tick: int, hourly: bool=False, *,
                       cache_known_missing: bool=False) -> "Snapshot": ...

    type SkipReason = Literal['not_committed', 'locked', 'duplicate', 'delivery_incomplete',
                              'source_deadline', 'elapsed_cap', 'slot_cap', 'current_read_issues',
                              'hourly_due', 'cache_complete', 'attempts_incomplete', 'error']

    class WarmupSummary(TypedDict):
        candidates: int
        missing: int
        attempted: int
        cached: dict[str, int]
        incomplete: int
        skipped_reason: SkipReason | None
        elapsed_s: int | float
        error_class: NotRequired[str]


# The slower hourly kind needs four single-attempt reads at <=20s each.
# Starting before 65s leaves 80s plus 5s margin in the original 150s budget.
START_BEFORE_S=65
MAX_SLOTS=2
LOOKAHEAD_S=24*3600
MIN_AGE_S=24*3600


def summary(skipped_reason: "SkipReason | None"=None) -> "WarmupSummary":
    return {'candidates':0,'missing':0,'attempted':0,'cached':{'health':0,'hourly':0},'incomplete':0,
            'skipped_reason':skipped_reason,'elapsed_s':0}


def warmup(source: "WarmupSource", tick: int, now: int, started: float, *,
           hourly_due: bool=False, current_read_issues: bool=False) -> "WarmupSummary":
    begun=time.monotonic()
    value=summary()

    def limit() -> "SkipReason | None":
        if time.monotonic()>=source.deadline:return 'source_deadline'
        if time.monotonic()-started>=START_BEFORE_S:return 'elapsed_cap'
        if value['attempted']>=MAX_SLOTS:return 'slot_cap'
        return None

    try:
        if current_read_issues:
            value['skipped_reason']='current_read_issues'
            return value
        if hourly_due:
            value['skipped_reason']='hourly_due'
            return value
        if reason:=limit():
            value['skipped_reason']=reason
            return value
        today=datetime.fromtimestamp(tick,PT).date()
        candidates: list[tuple[int, str]]=[];seen: set[tuple[int, str]]=set()
        for check in schedule(tick,tick+LOOKAHEAD_S):
            # Per check: seven health slots, then the newest seven hourly
            # slots and their older remainder. Cache hits keep that ordering.
            for kind,count in (('health',7),('hourly',14)):
                for slot in history_slots(check,count):
                    if (slot is None or slot>now-MIN_AGE_S
                            or datetime.fromtimestamp(slot,PT).date()>=today):continue
                    # DST normalization can make two wall-time requests point
                    # to one key. Keep its first priority position only.
                    key=(slot,kind)
                    if key not in seen:candidates.append(key);seen.add(key)
        value['candidates']=len(candidates)
        if reason:=limit():
            value['skipped_reason']=reason
            return value
        existing=source.store.cache_existing(candidates,source.revision)  # pyright: ignore[reportOptionalMemberAccess]  known warm-up/live-source store capability contract mismatch; see !138
        missing=[key for key in candidates if key not in existing]
        value['missing']=len(missing)
        for slot,kind in missing:
            # Enumeration and the single inventory query count against the cap.
            if reason:=limit():
                value['skipped_reason']=reason
                return value
            value['attempted']+=1
            hourly=kind=='hourly'
            snap=source.historical(slot,hourly=hourly,cache_known_missing=True)
            # historical() returns a complete value only after its cache write
            # succeeds. Share its predicate; no post-write payload/existence read.
            if historical_complete(snap,hourly):value['cached'][kind]+=1
        # Exhausting the missing list can still leave uncached failed attempts.
        value['skipped_reason']='cache_complete' if sum(value['cached'].values())==len(missing) else 'attempts_incomplete'
    except Exception as error:
        # Report only the class, in the single aggregate summary line.
        value.update(skipped_reason='error',error_class=type(error).__name__)
    finally:
        value['incomplete']=value['attempted']-sum(value['cached'].values())
        value['elapsed_s']=round(max(0,time.monotonic()-begun),3)
    return value


def emit_summary(tick: int, value: "WarmupSummary") -> None:
    # stdout is captured by the host regardless of Python's log-level setting.
    # Logging failure must not change an already committed/delivered run.
    try:print(json.dumps(dict(tick=tick,hourly_warmup=value),sort_keys=True,allow_nan=False),flush=True)
    except Exception:pass
