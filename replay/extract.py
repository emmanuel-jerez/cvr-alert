"""Render aggregate HogQL for the PostHog tool; no credentials or network client.

python3 replay/extract.py hourly 2026-09-22 0
The tool executes this SQL. Its pipe-delimited aggregate results are imported by
save_result; a day is complete only when every expected instant occurs once.
"""
import csv
import fcntl
import hashlib
import io
import json
import operator
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable
    from replay.records import ExtractEntry

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from monitor.core.timegrid import UTC, checks, cohort_bounds, midnight, ticks

ROOT = Path(__file__).resolve().parent

# These operations guarantee only an unchecked value or successful assignment.
_item: "Callable[..., object]" = operator.getitem
_setitem: "Callable[..., None]" = operator.setitem


def query(kind: str, day: str | date | datetime, delay: int=0) -> str:
    text = (ROOT / 'queries.sql').read_text()
    base_kind = 'hourly' if kind == 'diagnostics' else kind
    sql = text.split('-- QUERY ' + base_kind + '\n')[1].split('-- END QUERY')[0]
    if kind == 'diagnostics':
        sql = sql[:sql.index('  totals AS (')] + text.split('-- QUERY diagnostics_tail\n')[1].split('-- END QUERY')[0]
    start = midnight(day)
    end = midnight(start.date() + timedelta(days=1))
    def fmt(d: datetime) -> str:
        return d.astimezone(UTC).strftime('%Y-%m-%d %H:%M:%S')
    hourly_grid = [(int(c.timestamp()), int(cohort_bounds(c)[0].timestamp()), int(cohort_bounds(c)[1].timestamp())) for c in checks(day)]
    values: dict[str, str | int] = dict(start=fmt(start), end=fmt(end), order_start=fmt(midnight(start.date()-timedelta(days=1))),
                  lookback=fmt(start.astimezone(UTC)-timedelta(hours=3)),
                  start_epoch=int(start.timestamp()), end_epoch=int(end.timestamp()),
                  delay_seconds=int(delay)*60,
                  hourly_ticks=str([int(t.timestamp()) for t in checks(day)]),
                  hourly_grid='['+', '.join('tuple(%s, %s, %s)' % x for x in hourly_grid)+']',
                  tick_grid=str([int(t.timestamp()) for t in ticks(day)]))
    for key, value in values.items():
        sql = sql.replace('{'+key+'}', str(value))
    return sql.strip()


def save_result(kind: str, day: str, delay: int, result: str) -> Path:
    """Only aggregate tabular tool results; reject truncated/incomplete extracts."""
    rows = list(csv.reader(io.StringIO(result), delimiter='|', quoting=csv.QUOTE_NONE))
    if not rows or len(rows[0]) < 2:
        raise ValueError('missing tabular header')
    header, data = rows[0], rows[1:]
    if any(len(r) != len(header) for r in data):
        raise ValueError('truncated or malformed row')
    expected = [int(t.timestamp()) for t in (ticks(day) if kind in ('health','ingestion') else checks(day))]
    seen = [int(r[0]) for r in data]
    if kind == 'diagnostics':
        required = {(t, d) for t in expected for d in ('page', 'utm_campaign')}
        complete = len(data) == len(required) and {(int(r[0]), r[1]) for r in data} == required
    else:
        complete = sorted(seen) == expected
    if not complete:
        raise ValueError(f'incomplete {kind} {day}: {len(data)} rows; expected {len(expected)} instants')
    path = ROOT/'data'/f'{kind}-{day}-delay{delay}.tsv'
    with path.open('w', newline='') as f:
        writer = csv.writer(f, delimiter='\t', lineterminator='\n')
        writer.writerows(rows)
    manifest_path = ROOT/'data'/'manifest.json'
    with (ROOT/'data'/'manifest.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        loads: "Callable[..., object]" = json.loads
        manifest: object = loads(manifest_path.read_text()) if manifest_path.exists() else {}
        entry: "ExtractEntry" = {'day':day, 'kind':kind, 'delay_minutes':delay, 'rows':len(data), 'expected_instants':len(expected),
                                   'complete':True, 'project':194853, 'query_sha256':hashlib.sha256(query(kind,day,delay).encode()).hexdigest(),
                                   'data_sha256':hashlib.sha256(path.read_bytes()).hexdigest(), 'extraction_date':'2026-09-24',
                                   'availability':'reconstructed; ingestion and Admin API creation-time assumptions'}
        _setitem(manifest,path.name,entry)
        _ = manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True)+'\n')
    return path


def main() -> None:
    if sys.argv[1] == 'import':
        load: "Callable[..., object]" = json.load
        obj = load(sys.stdin)
        print(save_result(_item(obj,'kind'), _item(obj,'day'), _item(obj,'delay'), _item(obj,'result')))  # pyright: ignore[reportArgumentType]  unchecked stdin JSON kind, day, delay and result value; save_result keeps its native failure
    else:
        print(query(sys.argv[1], sys.argv[2], int(sys.argv[3]) if len(sys.argv)>3 else 0))


if __name__ == '__main__':
    main()
