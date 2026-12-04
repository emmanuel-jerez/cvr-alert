"""Explicit, offline-only regeneration; the normal unittest run never writes fixtures.

From the root: /tmp/cvr-runtime/bin/python -B tests/regenerate_golden.py
Historical checkpoints come from detached /tmp git worktrees, always removed via git.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol, TypedDict

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from monitor.decode import loads
from golden_support import (ROOT, GOLDEN, capture_dryruns, capture_extra_store,
                           capture_investigations, capture_scripted, continue_checkpoint,
                           capture_with_sql, strict_json, golden_json,
                           object_value, checkpoint_value)


if TYPE_CHECKING:
    from golden_support import LegacyCheckpoint


class LegacyFixture(TypedDict):
    ref: str
    commit: str
    checkpoint: "LegacyCheckpoint"


class Options(argparse.Namespace):
    only: str | None = None


def git(*args: str) -> str:
    return subprocess.check_output(['git', '-C', str(ROOT), *args], text=True).strip()


def write(name: str, value: object) -> None:
    _ = (GOLDEN / name).write_text(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + '\n')


class NamedCapture[T](Protocol):
    @property
    def __name__(self) -> str: ...
    def __call__(self) -> T: ...


def twice[T](capture: NamedCapture[T]) -> T:
    first, second = capture(), capture()
    if strict_json(first) != strict_json(second):raise RuntimeError('capture is not deterministic: ' + capture.__name__)
    return first


def legacy(ref: str) -> LegacyFixture:
    commit = git('rev-parse', ref)
    with TemporaryDirectory(prefix='cvr-golden-legacy-', dir='/tmp') as tmp:
        checkout = Path(tmp) / 'checkout'
        _ = git('worktree', 'add', '--detach', str(checkout), commit)
        try:
            command = [sys.executable, '-B', str(ROOT / 'tests/golden_legacy_capture.py')]
            def capture() -> "LegacyCheckpoint":
                return checkpoint_value(loads(subprocess.check_output(command, cwd=checkout, text=True)))
            row = twice(capture)
        finally:_ = git('worktree', 'remove', '--force', str(checkout))
    return {'ref': ref, 'commit': commit, 'checkpoint': row}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    _ = parser.add_argument('--only', choices=('persistence', 'requests', 'diagnostics', 'legacy', 'watchdog'))
    args = parser.parse_args(namespace=Options())
    GOLDEN.mkdir(exist_ok=True)
    sql = dict(object_value(golden_json('executed-sql.json'))) if args.only is not None and (GOLDEN/'executed-sql.json').exists() else {}
    def persisted_capture[T](name: str, capture: Callable[[], T]) -> T:
        value, statements = twice(lambda:capture_with_sql(capture))
        sql[name] = statements
        return value
    if args.only in (None, 'persistence'):
        write('dryruns.json', persisted_capture('dryruns', capture_dryruns))
        write('extra-store.json', persisted_capture('extra-store', capture_extra_store))
        write('investigations.json', persisted_capture('investigations', capture_investigations))
        texts = twice(capture_scripted)
        (GOLDEN / 'scripted').mkdir(exist_ok=True)
        for name, text in texts.items():_ = (GOLDEN / 'scripted' / name).write_text(text)
    if args.only in (None, 'legacy'):
        for ref in ('4c613e5', 'cd488be'):
            fixture = legacy(ref + '^')
            write('legacy-' + ref + '-parent.json', fixture)
            def capture() -> object:return continue_checkpoint(fixture['checkpoint'])
            write('continued-' + ref + '-parent.json', persisted_capture('continued-' + ref + '-parent', capture))
    if args.only in (None, 'requests'):
        from test_golden_requests import capture_requests
        write('requests.json', twice(capture_requests))
    if args.only in (None, 'diagnostics'):
        from test_golden_diagnostics import capture_diagnostics
        write('diagnostics.json', twice(capture_diagnostics))
    if args.only in (None, 'watchdog'):
        from test_golden_watchdog import capture_watchdog
        write('watchdog.json', twice(capture_watchdog))
    if args.only in (None, 'persistence', 'legacy'):write('executed-sql.json', sql)
    print('Regenerated deterministic offline goldens in tests/golden')


if __name__ == '__main__':main()
