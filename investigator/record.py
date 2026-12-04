"""Explicit fixture recording; credentials never enter files or console output."""
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import ExitStack
from math import inf
from pathlib import Path
import sqlite3
from typing import TYPE_CHECKING, Final, Literal, NotRequired, TypedDict, override
import json
import operator
from monitor.decode import loads, convert
from monitor.store import Store
from monitor.narrowing import is_object
from monitor.http import HTTP
from .budget import BoundedHTTP
from .live import monitor_rows, MONITOR_FIELDS
from .packet import build, cases, PACKAGE
from .privacy import redact
from .tools import Toolbox, LiveToolbox, REGISTRY, DIMENSIONS, ORDER_DIMENSIONS, METRICS, canonical

if TYPE_CHECKING:
    import psycopg
    from psycopg.rows import DictRow
    from .tools import ToolArguments


RUN_LOG_NAMESPACE: Final = 'live:strict'


class RecordedEntry(TypedDict):
    args: Mapping[str, object]
    result: dict[str, object]
    recorded: Literal[True]
    source: Literal['live read-only API', 'production run_log export (read-only)']


class ExportRow(TypedDict):
    tick: int
    detector: str
    result: str
    namespace: NotRequired[str]


class RunLogStore(Store):
    """In-memory SQL adapter for an export scoped to live:strict.

    Optional explicit namespaces allow combined exports; unlabelled rows are
    from the production live:strict export, never the querying namespace.
    Only run_log exists, so this adapter cannot reach monitor state or services.
    """

    def __init__(self, path: str | Path) -> None:
        rows = convert(loads(Path(path).read_text()), list[ExportRow],
                       error=lambda failure: ValueError('Invalid run-log export: ' + str(failure)))
        for row in rows:
            if row['detector'] != 'monitor_read' and row['detector'] not in MONITOR_FIELDS:
                raise ValueError('Invalid run-log export: unsupported detector')
            if not is_object(loads(row['result'])):
                raise ValueError('Invalid run-log export: result must be a JSON object')
        self.connection: "sqlite3.Connection | psycopg.Connection[DictRow]" = sqlite3.connect(':memory:')
        self.connection.row_factory = sqlite3.Row
        try:
            _ = self.sql('CREATE TABLE run_log (namespace TEXT NOT NULL, tick INTEGER NOT NULL, detector TEXT NOT NULL, ' +
                         'result TEXT NOT NULL, PRIMARY KEY (namespace, tick, detector))')
            for row in rows:
                _ = self.sql('INSERT INTO run_log VALUES (?, ?, ?, ?)',
                             (row.get('namespace', RUN_LOG_NAMESPACE), row['tick'], row['detector'], row['result']))
        except sqlite3.IntegrityError:
            self.close()
            raise ValueError('Invalid run-log export: duplicate namespace, tick and detector') from None
        except BaseException:
            self.close()
            raise


class RunLogToolbox(Toolbox):
    """Use the live history projection without credentials or network reads."""

    def __init__(self, store: RunLogStore, packet: Mapping[str, object], namespace: str) -> None:
        super().__init__(budget=100)
        self.store: RunLogStore = store
        self.namespace: str = namespace
        self.packet: Mapping[str, object] = packet
        self.env: dict[str, str] = {}
        self.deadline: float = inf
        self.http: BoundedHTTP = BoundedHTTP(HTTP(), self.deadline)

    @override
    def _call(self, name: str, args: "ToolArguments") -> object:
        if name != 'monitor_rows':
            raise ValueError('run-log exports support only monitor_rows')
        result = redact(monitor_rows(self, args))
        if len(canonical(result)) > 32000:
            raise ValueError('aggregate result exceeds investigator size budget')
        return result


# Existing fixture entries are unchecked JSON; preserve native iteration and
# indexing failures rather than validating or dropping their unknown fields.
_fixture_iter: Callable[..., Iterator[object]] = iter
_fixture_item: Callable[..., object] = operator.getitem


def record(case: str, tools: Iterable[str] | None = None, *, run_log_file: str | Path | None = None) -> int:
    names = list(REGISTRY) if tools is None else list(dict.fromkeys(tools))
    if not names or any(name not in REGISTRY for name in names):
        raise ValueError('Invalid tools filter; use comma-separated catalogue tool names')
    if run_log_file is not None:
        config = _fixture_item(cases(), case)
        if not is_object(config) or 'intent_file' not in config:
            raise ValueError('--run-log-file is only supported for intent_file cases')
    packet = build(case)
    # Every other selection retains the full credential check before any writes.
    toolbox = None if run_log_file is not None and names == ['monitor_rows'] else LiveToolbox(packet=packet)
    with ExitStack() as resources:
        exported = None
        monitor_result: dict[str, object] | None = None
        if run_log_file is not None:
            store = RunLogStore(run_log_file)
            _ = resources.callback(store.close)
            exported = RunLogToolbox(store, packet, RUN_LOG_NAMESPACE)
            # Validate the export even when monitor_rows is not selected, before
            # any other tool can read a service or write a fixture.
            monitor_result = exported.call('monitor_rows', {'window': packet['windows']['default']})
            if monitor_result['status'] != 'ok':
                raise ValueError('Invalid run-log export: monitor_rows projection failed')
        directory = PACKAGE / 'fixtures' / case
        counts: dict[object, int] = {'ok': 0, 'error': 0, 'not_recorded': 0, 'kept_existing': 0}
        for name in names:
            path = directory / (name + '.json')
            entries: object = loads(path.read_text()) if path.exists() else []
            variants: list[dict[str, str]] = ([{'dimension': v} for v in DIMENSIONS] if name == 'posthog_breakdown' else
                        [{'split': 'campaign'}, {'split': 'ad'}] if name == 'posthog_entry_sources' else
                        [{'dimension': v} for v in ORDER_DIMENSIONS] if name == 'order_reconciliation' else
                        [{'metric': v} for v in METRICS] if name == 'posthog_series' else
                        [{}])  # Window-only tools, including shopify_order_mix.
            for variant in variants:
                args: Mapping[str, object] = {**variant, 'window': packet['windows']['default']}
                if name == 'monitor_rows' and monitor_result is not None:
                    result = monitor_result
                elif toolbox is not None:
                    result = toolbox.call(name, args)
                else:
                    raise ValueError('No recorder for selected tool')
                counts[result['status']] += 1
                if result['status'] != 'ok' and any(_fixture_item(e, 'args') == args for e in _fixture_iter(entries)):
                    counts['kept_existing'] += 1
                    continue
                _ = result.pop('tool_call_id')
                _ = result.pop('retried', None)
                entries = [e for e in _fixture_iter(entries) if _fixture_item(e, 'args') != args]
                recorded: RecordedEntry = {'args': args, 'result': redact(result),
                                           'recorded': True, 'source': ('production run_log export (read-only)'
                                           if name == 'monitor_rows' and exported is not None else 'live read-only API')}
                entries.append(recorded)
            directory.mkdir(exist_ok=True, parents=True)
            _ = path.write_text(json.dumps(redact(entries), indent=2) + '\n')
        print(json.dumps(counts, sort_keys=True))
        return int(bool(counts['error']))
