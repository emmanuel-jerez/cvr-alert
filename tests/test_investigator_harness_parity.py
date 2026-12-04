"""Offline harness, recording and CLI parity captured before step 5.9 typing."""
from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime, tzinfo
import hashlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, override
import unittest
from unittest.mock import patch

from investigator import harness, packet, record
from monitor.narrowing import is_object
from investigator.__main__ import main
from investigator.agent import TransportError
from monitor.offline import no_network

if TYPE_CHECKING:
    from investigator.agent import RunResult
    from investigator.schema import ExecutionEntry
    from investigator.tools import ToolArguments


class FixedDatetime(datetime):
    @classmethod
    @override
    def now(cls, tz: tzinfo | None = None) -> 'FixedDatetime':
        return cls.fromisoformat('2026-09-24T13:05:00-07:00').astimezone(tz)


HASHES = {
    'report.md': 'dde746f1a42d945b8ef21804638e3fa2480eab1258713e8cb86d532e8e4d2f8f',
    'sep10-11-diversion-answer.json': '13c02336c3004ef18ec977b0dfb399eedbfb07a94cda2325a5a6d6e5decf0cdc',
    'sep10-11-diversion-execution.jsonl': '3c7bc59f486d3fde98a8043d6ecf64dfacd3c73bd16c82c49524d2d9b9071f6e',
    'sep10-11-diversion-reply.txt': 'd243a65a90196aa764d0bdc57dfe1ba7936d162f9d74b234c3edc84aa499d161',
    'sep15-invalid-order-ids-answer.json': '932a27cf3f77609d8dbd099cbcdadea814e2e53c567338f7fa52c4b0894609b2',
    'sep15-invalid-order-ids-execution.jsonl': '8e830cc38589f8dfa14a572e0a5d6fe448a8bf6923c8f49cca7ffef5bcfb18ea',
    'sep15-invalid-order-ids-reply.txt': '16d7c98689757b484095e444147e4c7dfc897b38758c9a3971cca6e4f4772117',
    'sep22-meta-surge-answer.json': 'a29dfa533f87c4357e736390b9cf9b6690d7c3588d41c70c0b8bbdd887677a85',
    'sep22-meta-surge-execution.jsonl': '14ba8df279e5c0ad9f036263edb2c4d5810377a41d0816e77b85056d267135e9',
    'sep22-meta-surge-reply.txt': '15ac6afaa1570015544ae1977cfd685b7cb1c5335e334643ae81da1e425efd0c',
}


class FakeLive:
    calls: "list[tuple[str, ToolArguments]]" = []

    def __init__(self, **kwargs: object) -> None:
        _ = kwargs

    def call(self, name: str, args: "ToolArguments") -> dict[str, object]:
        self.calls.append((name, args))
        return {'status': 'ok', 'total': 2, 'tool_call_id': 't1', 'extra': 'retained'}


class InvestigatorHarnessParityTests(unittest.TestCase):
    def test_existing_scripted_evaluation_bytes(self) -> None:
        data = packet.cases()
        if not is_object(data):
            self.fail('expected case configs')
        replay_cases = {name: config for name, config in data.items()
                        if is_object(config) and 'intent_file' not in config}
        with TemporaryDirectory() as tmp, no_network(), \
                patch.object(harness, 'OUTPUT', Path(tmp)), \
                patch.object(harness, 'cases', return_value=replay_cases), \
                patch('investigator.agent.datetime', FixedDatetime), \
                patch('investigator.tools.time.monotonic', return_value=100.0), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(harness.evaluate('scripted'), 0)
            hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in Path(tmp).iterdir()}
        self.assertEqual(hashes, HASHES)

    def test_rubric_native_errors_and_permissive_answers(self) -> None:
        rules: dict[str, object] = {'must_mention': [], 'must_not_mention': [], 'must_call': []}
        log: "list[ExecutionEntry]" = [{'id': 't1', 'status': 'ok', 'name': 'posthog_series',
                                             'args': {'metric': 'pageviews'}, 'duration_ms': 0, 'result_digest': ''}]
        # This public helper remains deliberately permissive; evaluation skips invalid answers upstream.
        answers: list[object] = [None, [], {'summary': 7}, {'likely': [None, 3, {'claim': 'traffic'}]}]
        for answer in answers:
            self.assertEqual(harness.rubric(answer, log, rules), [])
        samples: list[tuple[object, object, type[Exception], str]] = [
            ({'likely': [{'claim': 3}]}, rules, TypeError, 'sequence item 0: expected str instance, int found'),
            ({'likely': None}, rules, TypeError, "'NoneType' object is not iterable"),
            ({}, {}, KeyError, "'must_mention'"),
            ({}, {**rules, 'must_mention': None}, TypeError, "'NoneType' object is not iterable"),
            ({}, {**rules, 'must_mention': [3]}, TypeError, 'sequence item 0: expected str instance, int found'),
            ({}, {**rules, 'must_not_mention': [3]}, TypeError, 'can only concatenate str (not "int") to str'),
            ({}, {**rules, 'must_call': [{'name': 'posthog_series', 'args': None}]}, AttributeError, "'NoneType' object has no attribute 'items'"),
            ({}, {**rules, 'must_call': [{}]}, KeyError, "'name'"),
        ]
        for answer, config, kind, message in samples:
            with self.subTest(answer=answer, config=config):
                with self.assertRaises(kind) as raised:
                    _ = harness.rubric(answer, log, config)
                self.assertIs(type(raised.exception), kind)
                self.assertEqual(str(raised.exception), message)
        self.assertEqual(harness.rubric({'summary': 'Traffic'}, log, {
            **rules, 'must_mention': [['none', 'traffic']],
            'must_call': [[{'name': 'missing'}, {'name': 'posthog_series', 'args': {'metric': 'pageviews'}}]],
        }), [('must mention none or traffic', True),
             ('must call [{"name": "missing"}, {"name": "posthog_series", "args": {"metric": "pageviews"}}]', True)])

    def test_transport_failure_invalidates_old_reply(self) -> None:
        with TemporaryDirectory() as tmp, no_network(), patch.object(harness, 'OUTPUT', Path(tmp)), \
                patch.object(harness, 'run', side_effect=TransportError('safe failure')):
            _ = (Path(tmp) / 'sep22-meta-surge-reply.txt').write_text('old success')
            result = harness.execute('sep22-meta-surge', 'scripted')
            self.assertEqual(result['validation_problems'], ['safe failure'])
            self.assertEqual(result['reply'], '')
            self.assertEqual((Path(tmp) / 'sep22-meta-surge-reply.txt').read_bytes(), b'')
            self.assertEqual((Path(tmp) / 'sep22-meta-surge-answer.json').read_text(),
                             '{\n  "answer": null,\n  "transport_meta": {\n    "transport": "scripted"\n  },\n  "validation_problems": [\n    "safe failure"\n  ]\n}\n')

    def test_record_fixture_preserves_unknown_entries_and_key_order(self) -> None:
        FakeLive.calls = []
        with TemporaryDirectory() as tmp, no_network(), patch.object(record, 'PACKAGE', Path(tmp)), \
                patch.object(record, 'LiveToolbox', FakeLive), redirect_stdout(io.StringIO()) as stdout:
            directory = Path(tmp) / 'fixtures/sep22-meta-surge'
            directory.mkdir(parents=True)
            path = directory / 'posthog_errors.json'
            old = {'args': {'window': {'start': 'other', 'end': 'window'}}, 'extra': True}
            _ = path.write_text(json.dumps([old]))
            self.assertEqual(record.record('sep22-meta-surge', ['posthog_errors', 'posthog_errors']), 0)
            self.assertEqual(len(FakeLive.calls), 1)
            expected = [old, {'args': FakeLive.calls[0][1],
                             'result': {'status': 'ok', 'total': 2, 'extra': 'retained'},
                             'recorded': True, 'source': 'live read-only API'}]
            self.assertEqual(path.read_text(), json.dumps(expected, indent=2) + '\n')
            self.assertEqual(stdout.getvalue(), '{"error": 0, "kept_existing": 0, "not_recorded": 0, "ok": 1}\n')

    def test_record_malformed_fixture_native_errors(self) -> None:
        samples: list[tuple[object, type[Exception], str]] = [
                (None, TypeError, "'NoneType' object is not iterable"),
                ([{}], KeyError, "'args'"),
                ([3], TypeError, "'int' object is not subscriptable")]
        for entries, kind, message in samples:
            with self.subTest(entries=entries), TemporaryDirectory() as tmp, no_network(), \
                    patch.object(record, 'PACKAGE', Path(tmp)), patch.object(record, 'LiveToolbox', FakeLive):
                directory = Path(tmp) / 'fixtures/sep22-meta-surge'
                directory.mkdir(parents=True)
                _ = (directory / 'posthog_errors.json').write_text(json.dumps(entries))
                with self.assertRaises(kind) as raised:
                    _ = record.record('sep22-meta-surge', ['posthog_errors'])
                self.assertIs(type(raised.exception), kind)
                self.assertEqual(str(raised.exception), message)

    def test_cli_dispatch_defaults_and_failure_output(self) -> None:
        result: "RunResult" = {'answer': None, 'execution_log': [], 'transport_meta': {},
                                    'validation_problems': []}
        with no_network(), patch.object(harness, 'execute', return_value={**result, 'reply': 'reply'}) as execute, \
                patch.object(harness, 'evaluate', return_value=1) as evaluate, \
                patch.object(record, 'record', return_value=0) as recording, redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(main(['run', '--case', 'sep22-meta-surge', '--transport', 'scripted']), 0)
            execute.assert_called_once_with('sep22-meta-surge', 'scripted')
            self.assertEqual(stdout.getvalue(), 'reply')
            self.assertEqual(main(['evaluate']), 1)
            evaluate.assert_called_once_with('codex')
            self.assertEqual(main(['record', '--case', 'sep22-meta-surge']), 0)
            recording.assert_called_once_with('sep22-meta-surge', tools=None)
        with no_network(), patch.object(harness, 'execute', return_value={**result, 'reply': '', 'validation_problems': ['bad']}), \
                redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(main(['run', '--case', 'sep22-meta-surge', '--transport', 'scripted']), 1)
            self.assertEqual(stdout.getvalue(), 'FAIL: bad\n')
        with no_network(), patch.object(record, 'record', side_effect=ValueError('safe credentials diagnostic')), \
                redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(main(['record', '--case', 'sep22-meta-surge', '--tools', ' a, b ']), 1)
            self.assertEqual(stdout.getvalue(), 'safe credentials diagnostic\n')

    def test_cli_packet_tool_and_argparse_rejections(self) -> None:
        with no_network(), patch('investigator.__main__.build', return_value={'extra': 'é'}), \
                patch('investigator.__main__.client_call', return_value={'status': 'ok'}) as call, \
                redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(main(['packet', '--case', 'sep22-meta-surge']), 0)
            self.assertEqual(stdout.getvalue(), '{\n  "extra": "é"\n}\n')
            self.assertEqual(main(['tool', '--session', 'session', '--name', 'name', '--args', 'null']), 0)
            call.assert_called_once_with('session', 'name', None)
        for argv in ([], ['run', '--case', 'sep22-meta-surge'], ['packet', '--case', 'unknown'],
                     ['evaluate', '--transport', 'unknown'], ['tool', '--session', 'session']):
            with self.subTest(argv=argv), no_network(), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    _ = main(argv)
                self.assertEqual(raised.exception.code, 2)
        with no_network():
            with self.assertRaises(json.JSONDecodeError) as raised:
                _ = main(['tool', '--session', 'session', '--name', 'name', '--args', 'bad'])
            self.assertEqual(str(raised.exception), 'Expecting value: line 1 column 1 (char 0)')
