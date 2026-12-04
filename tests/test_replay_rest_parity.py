"""Replay read/output contracts captured before the remaining typing follow-up."""
import hashlib
import json
import io
import runpy
import sys
import tempfile
import unittest
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from monitor.core.timegrid import PT, checks
from replay.engine import load_data
from replay.extract import query, save_result
from replay.reporting import alert_runs, compact_acceptance, incident_brief
from replay.semantics import classify, visible


class ReplayRestParityTests(unittest.TestCase):
    def invoke(self, operation: Callable[..., object], *args: object) -> object:
        return operation(*args)

    def failure(self, operation: Callable[..., object], args: tuple[object, ...],
                error: type[Exception], message: str) -> None:
        with self.assertRaises(error) as caught:
            _ = operation(*args)
        self.assertIs(type(caught.exception), error)
        self.assertEqual(str(caught.exception), message)

    def test_semantics_order_missing_reads_and_permissive_flags(self) -> None:
        cut = datetime(2026, 9, 22, 13, 5, tzinfo=PT)
        event: dict[str, object] = {'timestamp': cut, 'created_at': None}
        invoke_visible: Callable[..., object] = visible
        invoke_classify: Callable[..., object] = classify
        self.assertFalse(self.invoke(invoke_visible, event, cut))  # created_at is never reached.
        event['timestamp'] = cut - timedelta(minutes=1)
        self.failure(invoke_visible, (event, cut), TypeError,
                     "unsupported operand type(s) for +: 'NoneType' and 'datetime.timedelta'")
        self.failure(invoke_visible, ({}, cut), KeyError, "'timestamp'")
        self.failure(invoke_classify, ([{'timestamp': cut - timedelta(minutes=1)}], cut), KeyError, "'created_at'")
        event.update(created_at=cut - timedelta(minutes=1), uuid='a', event='$pageview', meta='truthy')
        value = self.invoke(invoke_classify, [event], cut, (), -1)
        self.assertEqual(value, {'classification': 'meta', 'any_purchase': False,
                                 'eg_purchase': False, 'protection_diff': False})
        self.assertEqual(self.invoke(invoke_classify, [], cut), {'classification': 'counted', 'any_purchase': False,
                                                  'eg_purchase': False, 'protection_diff': False})

    def test_rendered_sql_bytes_across_dst_and_delays(self) -> None:
        expected = (
            ('hourly', '2026-09-22', 15, '5f0b3deb510e2818d7f718b110d8217e8d5d2a4dd9b846c839d1cd16bc9f40fa'),
            ('health', '2026-03-08', 0, 'e492200337ea3a33f79cc4e0b1eaa5de6ac169924b25e745e435354638e6378e'),
            ('ingestion', '2026-11-01', 15, '542dc833599c78a6b45c1d24af25ac9e1517f2621afaca2e498c3f1fef32a6de'),
            ('diagnostics', '2026-09-22', 0, '84502ee860d0d2b496e060ad08c0d2cab5b4f1cb62a0b75452ab2f7112798570'),
        )
        for kind, day, delay, digest in expected:
            with self.subTest(kind=kind, day=day, delay=delay):
                self.assertEqual(hashlib.sha256(query(kind, day, delay).encode()).hexdigest(), digest)

    def test_extract_failures_and_manifest_failure_write_timing(self) -> None:
        self.failure(save_result, ('hourly', '2026-09-22', 0, ''), ValueError, 'missing tabular header')
        self.failure(save_result, ('hourly', '2026-09-22', 0, 'tick|cohort\n1'), ValueError,
                     'truncated or malformed row')
        self.failure(save_result, ('hourly', '2026-09-22', 0, 'tick|cohort\nx|0'), ValueError,
                     "invalid literal for int() with base 10: 'x'")
        rows = 'tick|cohort\n' + '\n'.join(f'{int(t.timestamp())}|0' for t in checks('2026-09-22'))
        for manifest, error, message in (
            ('null', TypeError, "'NoneType' object does not support item assignment"),
            ('[]', TypeError, 'list indices must be integers or slices, not str'),
            ('{', json.JSONDecodeError, 'Expecting property name enclosed in double quotes: line 1 column 2 (char 1)'),
        ):
            with self.subTest(manifest=manifest), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / 'data').mkdir()
                _ = (root / 'queries.sql').write_bytes(Path('replay/queries.sql').read_bytes())
                _ = (root / 'data' / 'manifest.json').write_text(manifest)
                with patch('replay.extract.ROOT', root):
                    self.failure(save_result, ('hourly', '2026-09-22', 0, rows), error, message)
                self.assertEqual(hashlib.sha256((root / 'data' / 'hourly-2026-09-22-delay0.tsv').read_bytes()).hexdigest(),
                                 '860ae4e26575a3698442c11d1904ab58baf3cd7b8010d5b9a1969ff8c7b9066a')
                self.assertEqual((root / 'data' / 'manifest.json').read_text(), manifest)

    def test_extract_import_native_errors(self) -> None:
        def run_import() -> None:
            _ = runpy.run_path('replay/extract.py', run_name='__main__')

        for payload, error, message in (
            ('null', TypeError, "'NoneType' object is not subscriptable"),
            ('{}', KeyError, "'kind'"),
            ('[]', TypeError, 'list indices must be integers or slices, not str'),
            ('{"kind":"hourly","day":"2026-09-22","delay":0,"result":""}', ValueError,
             'missing tabular header'),
        ):
            with self.subTest(payload=payload), patch.object(sys, 'argv', ['replay/extract.py', 'import']), \
                    patch.object(sys, 'stdin', io.StringIO(payload)):
                self.failure(run_import, (), error, message)

    def test_loader_manifest_short_circuits_and_integrity_failures(self) -> None:
        for manifest in ('null', '[]', '[1]'):
            with self.subTest(manifest=manifest), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                _ = (root / 'manifest.json').write_text(manifest)
                with patch('replay.engine.DATA', root):
                    self.assertEqual(load_data(), {'hourly': {}, 'health': {}, 'ingestion': {}, 'diagnostics': {}})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            name = 'hourly-2026-08-31-delay0.tsv'
            _ = (root / name).write_text('tick\tcohort\n1\t0\n1\t0\n')
            digest = hashlib.sha256((root / name).read_bytes()).hexdigest()
            for entry, error, message in (
                ({}, KeyError, "'complete'"),
                ({'complete': True}, KeyError, "'data_sha256'"),
                ({'complete': True, 'data_sha256': 'bad'}, ValueError, f'aggregate integrity failure: {name}'),
                ({'complete': True, 'data_sha256': digest}, ValueError, f'duplicate instant: {name}/1'),
            ):
                with self.subTest(entry=entry):
                    _ = (root / 'manifest.json').write_text(json.dumps({name: entry}))
                    with patch('replay.engine.DATA', root):
                        self.failure(load_data, (), error, message)

    def test_report_projection_extensions_and_failure_order(self) -> None:
        invoke_brief: Callable[..., object] = incident_brief
        invoke_compact: Callable[..., object] = compact_acceptance
        self.failure(invoke_brief, ({},), KeyError, "'breaches'")
        self.failure(invoke_brief, ({'start': None},), TypeError,
                     "'NoneType' object cannot be interpreted as an integer")
        self.failure(invoke_brief, ({'start': 0, 'breaches': [], 'lifecycle': [], 'last_cvr_breach': None},),
                     TypeError, "'NoneType' object cannot be interpreted as an integer")
        self.assertEqual(self.invoke(invoke_brief, {'start': 0, 'extra': 7, 'breaches': [], 'lifecycle': []}),
                         {'start': '1969-12-31T16:00:00-08:00', 'extra': 7, 'breach_count': 0,
                          'lifecycle_action_counts': {}})
        self.assertEqual(self.invoke(invoke_compact, [{'case': 'x', 'first': None}]), [{'case': 'x'}])
        self.assertEqual(self.invoke(invoke_compact, [{'case': 'x', 'extra': 7, 'first': {'time': 't', 'state': 'ok', 'extra': 1},
                                         'synthetic': True}]),
                         [{'case': 'x', 'extra': 7, 'synthetic': True, 'first': {'state': 'ok', 'time': 't'},
                           'simulation_reference': 'x'}])

    def test_report_latency_nullable_and_malformed(self) -> None:
        invoke: Callable[..., object] = alert_runs
        row: dict[str, object] = {'tick': 0, 'detector': 'measurement', 'state': 'alert', 'latency_evidence': None}
        self.failure(invoke, ([row],), AttributeError, "'NoneType' object has no attribute 'items'")
        row['latency_evidence'] = {'purchase': {'median_lag_seconds': None}}
        self.assertEqual(self.invoke(invoke, [row]), [{'detector': 'measurement', 'incident_id': None, 'direction': None,
            'severity': None, 'state': 'alert', 'first_tick': '1969-12-31T16:00:00-08:00',
            'last_tick': '1969-12-31T16:00:00-08:00', 'count': 1, 'cadence_seconds': 300, 'reasons': [],
            'first_values': {'state': 'alert', 'latency_evidence': {'purchase': {'median_lag_seconds': None}}},
            'last_values': {'state': 'alert', 'latency_evidence': {'purchase': {'median_lag_seconds': None}}},
            'peak_values': {}}])
