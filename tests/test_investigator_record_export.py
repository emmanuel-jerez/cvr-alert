"""Recording exported history stays offline and preserves the live projection."""
from contextlib import redirect_stdout
from datetime import datetime
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from investigator import packet, record
from investigator.__main__ import main
from investigator.tools import LiveToolbox
from monitor.offline import no_network
from monitor.decode import loads
from monitor.narrowing import is_array, is_object
from test_investigator_cases import synthetic_case, write_cases

CASE = 'oct15-cvr-high'


class RunLogExportTests(unittest.TestCase):
    def test_record_export_filters_namespace_and_inclusive_ticks_without_credentials(self) -> None:
        start = int(datetime.fromisoformat('2026-10-15T14:00:00-07:00').timestamp())
        end = start + 3 * 3600
        rows = [
            {'tick': end, 'detector': 'traffic', 'result': '{"state":"ok","visitors":42,"private":"drop"}'},
            {'tick': start - 1, 'detector': 'traffic', 'result': '{"state":"ok","visitors":999}'},
            {'tick': start, 'detector': 'traffic', 'result': '{"state":"ok","visitors":12}'},
            {'tick': start, 'detector': 'traffic', 'result': '{"state":"ok","visitors":999}', 'namespace': 'shadow:strict'},
            {'tick': end + 1, 'detector': 'traffic', 'result': '{"state":"ok","visitors":999}'},
            {'tick': start, 'detector': 'monitor_read', 'result': '{"state":"ok"}'},
        ]
        with TemporaryDirectory() as tmp, no_network(), patch.dict('os.environ', {}, clear=True), \
                patch.object(record, 'PACKAGE', Path(tmp)), redirect_stdout(io.StringIO()):
            export = Path(tmp) / 'export.json'
            _ = export.write_text(json.dumps(rows))
            self.assertEqual(main(['record', '--case', CASE, '--tools', 'monitor_rows',
                                   '--run-log-file', str(export)]), 0)
            raw = loads((Path(tmp) / 'fixtures' / CASE / 'monitor_rows.json').read_text())
            if not is_array(raw) or len(raw) != 1 or not is_object(raw[0]):
                self.fail('expected one recorded entry')
            entry = raw[0]
            self.assertEqual(entry['args'], {'window': packet.build(CASE)['windows']['default']})
            self.assertIs(entry['recorded'], True)
            self.assertEqual(entry['source'], 'production run_log export (read-only)')
            result = entry['result']
            if not is_object(result):
                self.fail('expected tool result')
            self.assertEqual(result['status'], 'ok')
            self.assertNotIn('tool_call_id', result)
            self.assertEqual(result['namespace_kind'], 'live')
            self.assertEqual(result['sampling'], 'every check')
            self.assertEqual(result['rows'], [
                {'time': '2026-10-15T14:00:00-07:00', 'detector': 'traffic', 'values': {'state': 'ok', 'visitors': 12}},
                {'time': '2026-10-15T17:00:00-07:00', 'detector': 'traffic', 'values': {'state': 'ok', 'visitors': 42}},
            ])

    def test_other_tools_still_require_every_credential_before_writing(self) -> None:
        selections = [['posthog_errors'], ['monitor_rows', 'posthog_errors'], None]
        for selected in selections:
            with self.subTest(tools=selected), TemporaryDirectory() as tmp, no_network(), \
                    patch.dict('os.environ', {}, clear=True), patch.object(record, 'PACKAGE', Path(tmp)):
                export = Path(tmp) / 'export.json'
                _ = export.write_text('[]')
                with self.assertRaisesRegex(ValueError,
                        'Missing credentials: POSTHOG_API_KEY, SHOPIFY_CLIENT_ID, SHOPIFY_CLIENT_SECRET, SLACK_BOT_TOKEN'):
                    _ = record.record(CASE, tools=selected, run_log_file=export)
                self.assertFalse((Path(tmp) / 'fixtures').exists())


    def test_run_log_file_rejects_replay_cases_before_export_read_or_fixture_write(self) -> None:
        with TemporaryDirectory() as tmp, no_network(), patch.dict('os.environ', {}, clear=True), \
                patch.object(record, 'PACKAGE', Path(tmp)), patch.object(packet, 'PACKAGE', Path(tmp)):
            # Neither the absent replay nor the absent export may be read.
            write_cases(Path(tmp), {'synthetic-replay': {'replay_file': 'absent-replay.tsv'}})
            with self.assertRaisesRegex(ValueError, 'run-log-file.*intent_file'):
                _ = record.record('synthetic-replay', ['monitor_rows'], run_log_file=Path(tmp) / 'absent.json')
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ['cases.json'])

    def test_recording_namespace_is_production_strict_even_for_a_comparison_packet(self) -> None:
        with synthetic_case() as root, patch.object(record, 'PACKAGE', root), \
                patch.dict('os.environ', {}, clear=True), redirect_stdout(io.StringIO()):
            intent = loads((root / 'intent.json').read_text())
            if not is_object(intent):
                self.fail('expected intent object')
            intent['mode'] = 'any_purchase'
            _ = (root / 'intent.json').write_text(json.dumps(intent))
            export = root / 'export.json'
            _ = export.write_text(json.dumps([
                {'tick': 1792108800, 'detector': 'traffic', 'result': '{"state":"ok","visitors":12}'},
                {'tick': 1792108800, 'detector': 'traffic', 'result': '{"state":"ok","visitors":999}',
                 'namespace': 'live:any_purchase'},
            ]))
            self.assertEqual(record.record('synthetic', ['monitor_rows'], run_log_file=export), 0)
            recorded = loads((root / 'fixtures/synthetic/monitor_rows.json').read_text())
            if not is_array(recorded) or not is_object(recorded[0]):
                self.fail('expected recorded entry')
            result = recorded[0]['result']
            if not is_object(result):
                self.fail('expected recorded result')
            self.assertEqual(result['rows'], [{
                'time': '2026-10-15T17:00:00-07:00', 'detector': 'traffic', 'values': {'state': 'ok', 'visitors': 12}}])

    def test_invalid_exports_leave_new_and_existing_fixture_directories_untouched(self) -> None:
        row: dict[str, object] = {'tick': 1792108800, 'detector': 'traffic', 'result': '{"state":"ok"}'}
        invalid = ['{', '{}', '[{}]', json.dumps([row, row]),
                   json.dumps([{**row, 'result': '{'}]), json.dumps([{**row, 'result': 'null'}]),
                   json.dumps([{**row, 'detector': 'unknown'}])]
        for raw in invalid:
            for existing in (False, True):
                with self.subTest(raw=raw, existing=existing), TemporaryDirectory() as tmp, no_network(), \
                        patch.dict('os.environ', {}, clear=True), patch.object(record, 'PACKAGE', Path(tmp)):
                    root = Path(tmp)
                    directory = root / 'fixtures' / CASE
                    if existing:
                        directory.mkdir(parents=True)
                        _ = (directory / 'monitor_rows.json').write_text(json.dumps([{'args': {'window': {
                            'start': '2026-10-15T14:00:00-07:00', 'end': '2026-10-15T17:00:00-07:00'}},
                            'result': {'status': 'ok', 'rows': []}, 'recorded': True, 'source': 'existing fixture'}]))
                        _ = (directory / 'other.json').write_text('other fixture bytes')
                    before = {p.relative_to(root): p.read_bytes() for p in directory.glob('*')}
                    export = root / 'export.json'
                    _ = export.write_text(raw)
                    with self.assertRaises(ValueError):
                        _ = record.record(CASE, ['monitor_rows'], run_log_file=export)
                    after = {p.relative_to(root): p.read_bytes() for p in directory.glob('*')}
                    self.assertEqual(after, before)
                    self.assertEqual(directory.exists(), existing)


    def test_invalid_projection_is_rejected_before_other_selected_tools_write(self) -> None:
        for names in (['posthog_errors', 'monitor_rows'], ['posthog_errors']):
            with self.subTest(tools=names), TemporaryDirectory() as tmp, no_network(), \
                    patch.object(record, 'PACKAGE', Path(tmp)), \
                    patch.dict('os.environ', dict.fromkeys(LiveToolbox.REQUIRED_ENV, 'synthetic'), clear=True):
                export = Path(tmp) / 'export.json'
                _ = export.write_text(json.dumps([{'tick': 1792108800, 'detector': 'measurement',
                    'result': '{"state":"ok","latency_evidence":null}'}]))
                with self.assertRaisesRegex(ValueError, 'Invalid run-log export: monitor_rows projection failed'):
                    _ = record.record(CASE, names, run_log_file=export)
                self.assertFalse((Path(tmp) / 'fixtures').exists())
