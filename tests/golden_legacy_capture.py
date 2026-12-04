"""Executed in a temporary historical checkout by regenerate_golden.py, never live."""
import json
from pathlib import Path
import sys
from typing import TypeGuard, Protocol


class FailureSource(Protocol):
    failed: str | None


def has_failure(source: object) -> TypeGuard[FailureSource]:
    return hasattr(source, 'failed')


sys.path.insert(0, str(Path.cwd()))
from monitor.dryrun import instant, service
from monitor.offline import no_network
from monitor.runner import run


def capture() -> dict[str, object]:
    with no_network(), service(phi=2.5) as svc:
        tick = instant('2026-09-24T12:00:00')
        # A healthy hourly check retains a civil-time calibration record, then
        # two source failures retain active measurement/incident state.
        _ = run(tick + 300, svc)
        source = svc.source
        if not has_failure(source):raise AssertionError('golden source has no failure control')
        source.failed = 'posthog'
        for offset in (600, 900):_ = run(tick + offset, svc)
        record = svc.store.sql('SELECT * FROM checkpoints').fetchone()
        if record is None:raise AssertionError('golden checkpoint was not persisted')
        row = dict(record)
        return row


if __name__ == '__main__':
    print(json.dumps(capture(), indent=2))
