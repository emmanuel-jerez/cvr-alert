"""Offline contracts, transport loops, provenance and privacy boundaries."""
import contextlib
import copy
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from datetime import datetime
import json
import io
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from typing import TYPE_CHECKING, TextIO, TypeGuard, TypedDict, Unpack, final as final_class, override
from unittest.mock import patch

from monitor.decode import loads
from monitor.narrowing import is_object, is_array
from monitor.offline import no_network
from investigator import harness, packet, schema
from investigator.__main__ import main
from investigator.bridge import client_call
from investigator.agent import run, ResponsesTransport, CodexTransport, TransportError
from investigator.harness import rubric
from investigator.privacy import redact, slack_text
from investigator.render import render
from investigator.tools import FixtureToolbox, LiveToolbox, REGISTRY

if TYPE_CHECKING:
    from monitor.narrowing import JSON
    from monitor.shopify import Shopify
    from investigator.packet import LifecycleConfig, Packet, Window
    from investigator.schema import Answer, ExecutionEntry


def is_lifecycle_config(value: object) -> TypeGuard["LifecycleConfig"]:
    return (is_object(value) and isinstance(value.get('replay_file'), str)
            and ('fallback_replay_file' not in value
                 or isinstance(value['fallback_replay_file'], str)))


class PopenOptions(TypedDict):
    stdin: int
    stdout: TextIO
    stderr: int
    env: dict[str, str]
    cwd: Path
    start_new_session: bool


CASE = 'sep22-meta-surge'
DIRECTORY = packet.PACKAGE / 'fixtures' / CASE
WINDOW: 'Window' = {'start': '2026-09-22T10:00:00-07:00', 'end': '2026-09-22T13:00:00-07:00'}
ARGS: dict[str, object] = {'dimension': 'utm_campaign', 'window': WINDOW}


def answer() -> "Answer":
    return {'summary': 'Campaign mix correlates with low conversion.',
            'likely': [{'claim': 'Scaling - EyeG - Bidcap has the largest share of visitors during the surge.',
                        'evidence': ['t1'], 'confidence': 'medium'}],
            'undetermined': [{'question': 'Did delivery change?', 'blocked_by': 'Meta Ads not connected'}],
            'actions': [{'owner': 'media buyer', 'action': 'Review campaign delivery.', 'why': 'Test the mix hypothesis.'}]}


def response(output: list[dict[str, object]], identity: str = 'r1', **extra: object) -> dict[str, object]:
    return {'id': identity, 'status': 'completed', 'model': 'gpt-6-astra', 'output': output, **extra}


def call(number: int = 1) -> dict[str, object]:
    return {'type': 'function_call', 'name': 'posthog_breakdown', 'call_id': 'c' + str(number),
            'arguments': json.dumps(ARGS)}


def final() -> dict[str, object]:
    return {'type': 'message', 'content': [{'type': 'output_text', 'text': json.dumps(answer())}]}


class FakeHTTP:
    responses: Iterator[dict[str, object]]
    requests: list[tuple[str, Mapping[str, object], dict[str, float]]]

    def __init__(self, responses: Iterable[dict[str, object]]) -> None:
        self.responses, self.requests = iter(responses), []

    def __call__(self, url: str, body: Mapping[str, object], headers: Mapping[str, str],
                 timeout: float) -> object:
        options = {"timeout": timeout}
        _ = headers
        # Do not retain headers, even synthetic credentials.
        self.requests.append((url, copy.deepcopy(body), options))
        return next(self.responses)


@final_class
class InvestigatorTests(unittest.TestCase):
    def __init__(self, methodName: str = 'runTest') -> None:
        super().__init__(methodName)
        self.packet: "Packet"
        self.box: FixtureToolbox

    def mapping(self, value: object) -> Mapping[str, object]:
        if is_object(value):
            return value
        self.fail('expected an object')

    def array(self, value: object) -> Sequence[object]:
        if is_array(value):
            return value
        self.fail('expected an array')

    def string(self, value: object) -> str:
        if isinstance(value, str):
            return value
        self.fail('expected a string')

    def json_object(self, value: "JSON") -> "dict[str, JSON]":
        if is_object(value):
            return value
        self.fail('expected a JSON object')

    def json_array(self, value: "JSON") -> "list[JSON]":
        if is_array(value):
            return value
        self.fail('expected a JSON array')

    def window(self, value: "Window | None") -> "Window":
        if value is None:
            self.fail('expected a window')
        return value

    def lifecycle_config(self, value: object) -> "LifecycleConfig":
        if is_lifecycle_config(value):
            return value
        self.fail('expected a lifecycle config')

    def cases(self) -> Mapping[str, object]:
        # The untyped cases loader returns unchecked fixture data at this boundary.
        read_cases: Callable[[], object] = packet.cases
        return self.mapping(read_cases())

    @override
    def setUp(self) -> None:
        network = no_network()
        network.__enter__()
        self.addCleanup(network.__exit__, None, None, None)
        self.packet = packet.build(CASE)
        self.box = FixtureToolbox(DIRECTORY)

    def temp(self) -> Path:
        directory = TemporaryDirectory(dir=packet.PACKAGE / 'output', prefix='.test-')
        self.addCleanup(directory.cleanup)
        return Path(directory.name)

    def test_schema_evidence_and_forbidden_language(self) -> None:
        _ = self.box.call('posthog_breakdown', ARGS)
        self.assertEqual(schema.validate(answer(), self.box.execution_log), [])
        for forbidden in ('Confirmed', 'cOnFiRmEd', 'lost sales', 'wasted spend', 'revenue lost'):
            value = answer()
            value['summary'] = forbidden
            self.assertIn('forbidden claim language', schema.validate(value, self.box.execution_log))
        value = answer()
        value['likely'][0]['evidence'] = ['invented']
        self.assertIn('unknown evidence id', schema.validate(value, self.box.execution_log))
        _ = self.box.call('slack_context', {'window': WINDOW})
        value['likely'][0]['evidence'] = ['t2']
        self.assertIn('evidence call did not succeed: t2', schema.validate(value, self.box.execution_log))
        _ = self.box.call('unknown', {})
        value['likely'][0]['evidence'] = ['t3']
        self.assertIn('evidence call did not succeed: t3', schema.validate(value, self.box.execution_log))

    def test_schema_types_bounds_and_empty_claims(self) -> None:
        _ = self.box.call('posthog_breakdown', ARGS)
        mutations: list[Callable[[dict[str, "JSON"]], None]] = [
            lambda a: a.update(summary='a' * 301), lambda a: a.update(extra=True),
            lambda a: a.update(likely=[], undetermined=[]),
            lambda a: a.update(actions=[self.json_array(a['actions'])[0]] * 6),
            lambda a: a.update(likely=[self.json_array(a['likely'])[0]] * 6),
            lambda a: a.update(likely=None),
            lambda a: self.json_object(self.json_array(a['likely'])[0]).update(evidence=[]),
            lambda a: self.json_object(self.json_array(a['likely'])[0]).update(evidence=[{}]),
            lambda a: self.json_object(self.json_array(a['actions'])[0]).update(owner='CEO'),
            lambda a: a.update(summary=''),
        ]
        for change in mutations:
            with self.subTest(change=change):
                value = self.json_object(loads(json.dumps(answer())))
                change(value)
                self.assertTrue(schema.validate(value, self.box.execution_log))
        self.assertTrue(schema.validate([], []))

    def test_fixture_exact_arguments_and_sequential_log(self) -> None:
        first = self.box.call('posthog_breakdown', {'window': dict(reversed(list(WINDOW.items()))), 'dimension': 'utm_campaign'})
        self.assertEqual(first['status'], 'ok')
        self.assertEqual(self.array(first['rows'])[0], ['Scaling - EyeG - Bidcap', 2828, 33])
        self.assertTrue(first['recorded'])
        self.assertEqual(first['source'], 'live read-only API')
        self.assertEqual(self.box.call('slack_context', {'window': WINDOW})['status'], 'error')
        self.assertEqual(self.box.call('posthog_breakdown', {'dimension': 'new_vs_returning', 'window': WINDOW})['status'], 'ok')
        self.assertEqual([e['id'] for e in self.box.execution_log], ['t1', 't2', 't3'])
        self.assertEqual(set(self.box.execution_log[0]), {'id', 'name', 'args', 'status', 'duration_ms', 'result_digest'})
        self.assertEqual(len(self.box.execution_log[0]['result_digest']), 64)

    def test_argument_validation_never_reaches_provider(self) -> None:
        for args in ({**ARGS, 'sql': 'SELECT *'}, {'dimension': 'email', 'window': WINDOW},
                     {'dimension': 'browser', 'window': {'start': '2026-09-22T10:00:00', 'end': WINDOW['end']}},
                     {'dimension': 'browser', 'window': {'start': WINDOW['end'], 'end': WINDOW['start']}}):
            with patch.object(self.box, '_call', side_effect=AssertionError('provider called')) as provider:
                self.assertEqual(self.box.call('posthog_breakdown', args)['status'], 'error')
                provider.assert_not_called()

    def test_reply_without_likely_claims_or_failed_reads(self) -> None:
        _ = self.box.call('posthog_breakdown', ARGS)
        value = answer()
        value.update(likely=[], actions=[])
        reply = render(value, self.box.execution_log, self.packet, {'model': 'gpt-6-astra', 'effort': 'medium'})
        self.assertEqual(reply.splitlines()[0], '🔎 What we found')
        self.assertIn('Still checking\n• Did delivery change?', reply)
        self.assertNotIn('posthog_breakdown', reply)
        for absent in ('gpt-6-astra', 'medium', 'Likely:', 'Actions:', 'Failed:', 'Confirmed', '—'):
            self.assertNotIn(absent, reply)

    def test_responses_function_round_trip_and_strict_request(self) -> None:
        http = FakeHTTP([response([call()]), response([final()], 'r2')])
        result = run(self.packet, self.box, ResponsesTransport('synthetic', http=http))
        self.assertEqual(result['validation_problems'], [])
        self.assertEqual(result['transport_meta']['model'], 'gpt-6-astra')
        url, body, options = http.requests[0]
        self.assertEqual(url, 'https://api.openai.com/v1/responses')
        self.assertEqual(options['timeout'], 120)
        self.assertEqual(body['model'], 'gpt-6-astra')
        self.assertEqual(body['reasoning'], {'effort': 'medium'})
        self.assertTrue(all(self.mapping(t)['strict']
                            and not self.mapping(self.mapping(t)['parameters'])['additionalProperties']
                            for t in self.array(body['tools'])))
        self.assertEqual(self.mapping(self.mapping(body['text'])['format'])['type'], 'json_schema')
        self.assertTrue(self.mapping(self.mapping(body['text'])['format'])['strict'])
        self.assertEqual(self.mapping(self.mapping(body['text'])['format'])['schema'], schema.SCHEMA)
        followup = http.requests[1][1]
        self.assertEqual(followup['previous_response_id'], 'r1')
        tool_result = self.mapping(self.array(followup['input'])[0])
        self.assertEqual(tool_result['type'], 'function_call_output')
        self.assertEqual(tool_result['call_id'], 'c1')
        self.assertEqual(self.mapping(loads(self.string(tool_result['output'])))['tool_call_id'], 't1')

    def test_responses_budget_caps_parallel_calls_and_forces_final(self) -> None:
        http = FakeHTTP([response([call(i) for i in range(13)]), response([final()], 'r2')])
        result = run(self.packet, self.box, ResponsesTransport('synthetic', http=http))
        self.assertEqual(len(result['execution_log']), 12)
        body = http.requests[1][1]
        self.assertEqual(body['tools'], [])
        self.assertEqual(body['tool_choice'], 'none')
        self.assertIn('Finalise', self.string(self.mapping(self.array(body['input'])[-1])['content']))
        outputs = [self.mapping(loads(self.string(item['output'])))
                   for raw in self.array(body['input'])
                   if (item := self.mapping(raw)).get('type') == 'function_call_output']
        self.assertEqual(outputs[-1]['status'], 'budget_exhausted')

    def test_responses_budget_after_twelve_sequential_rounds(self) -> None:
        http = FakeHTTP([response([call(i)], 'r' + str(i)) for i in range(12)] + [response([final()], 'r12')])
        _ = run(self.packet, self.box, ResponsesTransport('synthetic', http=http))
        self.assertEqual(len(self.box.execution_log), 12)
        self.assertEqual(http.requests[-1][1]['tools'], [])

    def test_responses_refusal_and_incomplete_are_errors(self) -> None:
        for res in (response([], status='incomplete'), response([{'type': 'message', 'content': [{'type': 'refusal'}]}])):
            with self.assertRaises(TransportError):
                _ = run(self.packet, self.box, ResponsesTransport('synthetic', http=FakeHTTP([res])))

    def test_packet_uses_monitor_formatter_and_clean_pt_text(self) -> None:
        from monitor.formatting import format_message
        for raw_case in self.cases():
            case = self.string(raw_case)
            with patch('investigator.packet.format_message', wraps=format_message) as formatter:
                value = packet.build(case)
                self.assertEqual(formatter.call_count, 1)
                self.assertNotIn('None', value['alert_text'])
                self.assertNotIn('unavailable%', value['alert_text'])
                self.assertNotIn('<@', value['alert_text'])
                self.assertTrue(value['alert_text'])
                self.assertEqual(redact(value), value)
        self.assertIn('ACTION NEEDED: Conversion rate LOW', self.packet['alert_text'])
        self.assertNotIn('Likely:', self.packet['alert_text'])

    def test_render_normalizes_none_and_rejects_invalid_answer(self) -> None:
        _ = self.box.call('posthog_breakdown', ARGS)
        value = answer()
        value['undetermined'][0]['blocked_by'] = 'None'
        reply = render(value, self.box.execution_log, self.packet, {'model': None, 'effort': None})
        self.assertNotIn('None', reply)
        value['likely'][0]['claim'] = 'Confirmed'
        with self.assertRaises(ValueError):
            _ = render(value, self.box.execution_log, self.packet, {})

    def test_redaction_and_slack_truncation(self) -> None:
        sample = '<@U000000000> a@example.test 192.0.2.1 https://example.test/path?secret=gone#fragment '
        sample += 'x' * 400
        cleaned = slack_text(sample)
        for bad in ('<@', 'U000000000', 'a@example.test', '192.0.2.1', 'secret=gone', '#fragment'):
            self.assertNotIn(bad, cleaned)
        self.assertLessEqual(len(cleaned), 300)
        self.assertEqual(redact({'person_id': 'abc', 'order_id': 'abc', 'count': 2}), {'count': 2})
        self.assertNotIn('2001:db8::1', slack_text('Address 2001:db8::1'))
        value = answer()
        value['summary'] = 'a@example.test'
        self.assertIn('personal data or unsafe text', schema.validate(value, []))

    def test_all_fixtures_are_redacted_and_provenance_marked(self) -> None:
        for path in (packet.PACKAGE / 'fixtures').glob('*/*.json'):
            entries = loads(path.read_text())
            self.assertEqual(redact(entries), entries, str(path))
            if path.stem == 'intent':
                continue  # Delivered alert JSON is packet input, not a tool recording.
            for raw_entry in self.array(entries):
                entry = self.mapping(raw_entry)
                self.assertIsInstance(entry['recorded'], bool)
                if entry['recorded']:
                    self.assertIn(entry['source'], ('live read-only API', 'production run_log export (read-only)'))
                else:
                    self.assertTrue(self.string(entry['source']).startswith('replay/evidence '))
                self.assertEqual(schema.schema_problems(entry['args'], REGISTRY[path.stem].parameters), [])
        traffic = loads((packet.PACKAGE / 'fixtures/sep10-11-diversion/posthog_breakdown.json').read_text())
        self.assertNotIn('eg10-general', json.dumps(traffic))

    def test_codex_command_and_json_handoff_without_launching(self) -> None:
        captured: dict[str, object] = {}
        source_home = self.temp()
        (source_home / '.codex').mkdir()
        _ = (source_home / '.codex/auth.json').write_text('{"synthetic": true}')
        _ = (source_home / '.codex/config.toml').write_text('[mcp_servers.unwanted]\ncommand="unwanted"')

        class Process:
            def wait(self, timeout: float) -> int:
                captured['timeout'] = timeout
                return 0

        def popen(command: list[str], **kwargs: Unpack[PopenOptions]) -> Process:
            self.assertIn('at most 7 times:', command[-1])
            captured.update(command=command, kwargs=kwargs)
            session = Path(command[command.index('-C') + 1])
            self.assertEqual(kwargs['env']['HOME'], str(session))
            evaluator_home = Path(kwargs['env']['CODEX_HOME'])
            self.assertEqual(evaluator_home, session / '.codex')
            self.assertEqual({p.name for p in evaluator_home.iterdir()}, {'auth.json', 'config.toml'})
            self.assertEqual((evaluator_home / 'auth.json').stat().st_mode & 0o777, 0o600)
            self.assertEqual((evaluator_home / 'auth.json').read_text(), '{"synthetic": true}')
            config = (evaluator_home / 'config.toml').read_text()
            self.assertNotIn('unwanted', config)
            for setting in ('mcp_servers = {}', 'plugins = {}', 'apps = false',
                            'plugins = false', 'web_search = "disabled"'):
                self.assertIn(setting, config)
            _ = client_call(session, 'posthog_breakdown', ARGS)
            _ = (session / 'execution.jsonl').write_text('forged, invalid JSON')
            _ = (session / 'answer.json').write_text(json.dumps(answer()))
            _ = kwargs['stdout'].write('model: gpt-6-astra\n')
            kwargs['stdout'].flush()
            return Process()
        with patch.dict(os.environ, {'HOME': str(source_home), 'CODEX_HOME': '/unused-personal-config',
                                    'POSTHOG_API_KEY': 'synthetic-private'}), patch.object(subprocess, 'Popen', side_effect=popen):
            result = run(self.packet, self.box, CodexTransport(), budget=7)
        self.assertEqual(result['validation_problems'], [])
        self.assertEqual(result['transport_meta']['model_source'], 'CLI header')
        self.assertEqual(result['transport_meta']['model'], 'gpt-6-astra')
        self.assertEqual(result['transport_meta']['effort'], 'medium')
        command = self.array(captured['command'])
        kwargs = self.mapping(captured['kwargs'])
        env = self.mapping(kwargs['env'])
        self.assertEqual(command[command.index('-m') + 1], 'gpt-6-astra')
        self.assertEqual(captured['timeout'], 900)
        self.assertIn('model_reasoning_effort="medium"', command)
        self.assertNotIn('--dangerously-bypass-approvals-and-sandbox', command)
        self.assertIn('--ignore-rules', command)
        self.assertIn('--no-daemon', command)
        self.assertEqual(command[command.index('--sandbox') + 1], 'workspace-write')
        for setting in ('approval_policy="never"', 'sandbox_workspace_write.network_access=false',
                        'sandbox_workspace_write.writable_roots=[]',
                        'sandbox_workspace_write.exclude_slash_tmp=true',
                        'sandbox_workspace_write.exclude_tmpdir_env_var=true'):
            self.assertIn(setting, command)
        self.assertEqual(str(kwargs['cwd']), command[command.index('-C') + 1])
        self.assertEqual(env['PYTHONPATH'], str(packet.ROOT))
        self.assertNotIn('POSTHOG_API_KEY', env)
        self.assertEqual(kwargs['stdin'], subprocess.DEVNULL)

    def test_record_keeps_existing_entries_on_failed_live_reads(self) -> None:
        from investigator.tools import METRICS
        directory = self.temp()
        fixtures = directory / 'fixtures' / CASE
        fixtures.mkdir(parents=True)
        path = fixtures / 'posthog_series.json'
        old: list[dict[str, object]] = [dict(args={'metric': metric, 'window': WINDOW},
                    result={'status': 'ok', 'count': 7}, recorded=False, source='saved aggregate')
               for metric in METRICS[:3]]
        # A different window must survive regardless of the default-window result.
        old.append(dict(args={'metric': METRICS[0], 'window': self.window(self.packet['windows'].get('series'))},
                        result={'status': 'ok', 'count': 9}, recorded=False, source='other window'))
        _ = path.write_text(json.dumps(old))
        untouched = fixtures / 'slack_context.json'
        _ = untouched.write_text('[]\n')
        statuses = dict(zip(METRICS, ('error', 'not_recorded', 'ok', 'error')))
        calls: list[tuple[str, Mapping[str, object]]] = []
        test = self

        class FakeLiveToolbox:
            def __init__(self, **kwargs: object) -> None:
                pass

            def call(self, name: object, args: object) -> dict[str, object]:
                arguments = test.mapping(args)
                calls.append((test.string(name), arguments))
                return {'status': statuses[test.string(arguments['metric'])], 'count': 12, 'tool_call_id': 't1'}

        output = io.StringIO()
        with patch('investigator.record.PACKAGE', directory), \
             patch('investigator.record.LiveToolbox', FakeLiveToolbox), patch('sys.stdout', output):
            result = main(['record', '--case', CASE, '--tools', 'posthog_series'])
        self.assertEqual(result, 1)
        self.assertEqual(loads(output.getvalue()),
                         {'ok': 1, 'error': 2, 'not_recorded': 1, 'kept_existing': 2})
        entries = [self.mapping(entry) for entry in self.array(loads(path.read_text()))]
        for entry in (old[0], old[1], old[3]):
            self.assertIn(entry, entries)
        successful = next(e for e in entries if e['args'] == old[2]['args'])
        self.assertEqual(successful['result'], {'status': 'ok', 'count': 12})
        self.assertTrue(successful['recorded'])
        missing = next(e for e in entries if self.mapping(e['args'])['metric'] == METRICS[3])
        self.assertEqual(self.mapping(missing['result'])['status'], 'error')
        self.assertEqual(len(entries), 5)
        self.assertEqual(len(calls), 4)
        self.assertTrue(all(name == 'posthog_series' for name, _ in calls))
        self.assertEqual(untouched.read_text(), '[]\n')

    def test_record_filter_rejects_unknown_tools_before_live_reads(self) -> None:
        from investigator.record import record
        with patch('investigator.record.LiveToolbox') as live:
            for names in ([], ['unknown'], ['slack_context', '']):
                with self.assertRaisesRegex(ValueError, 'Invalid tools filter'):
                    _ = record(CASE, tools=names)
            live.assert_not_called()

    def test_record_cli_accepts_multiple_tools_and_defaults_to_all(self) -> None:
        with patch('investigator.record.record', return_value=0) as record:
            self.assertEqual(main(['record', '--case', CASE, '--tools', 'posthog_errors, posthog_ingestion']), 0)
            record.assert_called_once_with(CASE, tools=['posthog_errors', 'posthog_ingestion'])
            record.reset_mock()
            self.assertEqual(main(['record', '--case', CASE]), 0)
            record.assert_called_once_with(CASE, tools=None)

    def test_live_missing_credentials_and_redacted_results(self) -> None:
        with self.assertRaisesRegex(ValueError, 'POSTHOG_API_KEY.*SHOPIFY_CLIENT_ID.*SHOPIFY_CLIENT_SECRET.*SLACK_BOT_TOKEN'):
            _ = LiveToolbox(env={})
        env = {key: 'synthetic' for key in LiveToolbox.REQUIRED_ENV}
        box = LiveToolbox(env=env)
        with patch('investigator.live.read', return_value={'rows': [['a@example.test', 2, 0]], 'person_id': 'abc'}):
            result = box.call('posthog_breakdown', ARGS)
        self.assertNotIn('a@example.test', json.dumps(result))
        self.assertNotIn('person_id', result)
        with patch('investigator.live.read', side_effect=ValueError('synthetic-private')):
            result = box.call('posthog_breakdown', ARGS)
        self.assertEqual(result['status'], 'error')
        self.assertNotIn('synthetic-private', json.dumps(result) + json.dumps(box.execution_log))

    def test_live_slack_is_read_only_and_redacted(self) -> None:
        env = {key: 'synthetic' for key in LiveToolbox.REQUIRED_ENV}
        received: list[tuple[str, Mapping[str, object] | None, dict[str, bool]]] = []
        def http(url: str, body: Mapping[str, object] | None = None,
                 headers: Mapping[str, str] | None = None, form: bool = False) -> "JSON":
            _ = headers
            kw = {"form": form}
            received.append((url, body, kw))
            return {'ok': True, 'messages': [{'ts': str(datetime.fromisoformat(WINDOW['start']).timestamp() + 60),
                    'user': 'U000000000', 'text': '<@U000000000> mail a@example.test https://example.test/x?a=b'}]}
        result = LiveToolbox(env=env, http=http).call('slack_context', {'window': WINDOW})
        self.assertEqual(result['status'], 'ok')
        self.assertTrue(all(r[0].endswith('/conversations.history') and r[2]['form'] for r in received))
        self.assertEqual(self.mapping(self.array(result['messages'])[0])['author'], 'teammate')
        self.assertEqual(set(self.mapping(self.array(result['messages'])[0])), {'channel', 'hour', 'author', 'text'})
        self.assertNotIn('a@example.test', json.dumps(result))
        self.assertNotIn('?a=b', json.dumps(result))

    def test_live_posthog_queries_are_aggregate_and_fail_closed(self) -> None:
        env = {key: 'synthetic' for key in LiveToolbox.REQUIRED_ENV}
        queries: list[str] = []
        def http(url: str, body: Mapping[str, object] | None = None,
                 headers: Mapping[str, str] | None = None, form: bool = False) -> "JSON":
            _ = headers, form
            if 'myshopify.com' in url:
                return None  # Exercise warehouse fallback with a failed live read.
            self.assertEqual(url, 'https://us.posthog.com/api/projects/194853/query/')
            sql = self.string(self.mapping(self.mapping(body)['query'])['query'])
            queries.append(sql)
            if 'total_people' in sql:
                return {'columns': ['label', 'people', 'buyers', 'total_people', 'total_buyers'],
                        'results': [['example campaign', 20, 2, 30, 3]]}
            if 'AS occurrences' in sql:
                return {'columns': ['title', 'occurrences'], 'results': [['TypeError', 2]]}
            return {'columns': ['hour', 'value'], 'results': [[1790100000, 2]]}
        box = LiveToolbox(env=env, http=http, packet=self.packet)
        for dimension in ('utm_campaign', 'landing_page', 'browser', 'device_type', 'country', 'utm_source_medium', 'new_vs_returning'):
            result = box.call('posthog_breakdown', {'dimension': dimension, 'window': WINDOW})
            self.assertEqual(result['status'], 'ok', dimension)
            self.assertEqual(result['totals'], {'people': 30, 'buyers': 3})
            self.assertNotIn('person_id', json.dumps(result))
            self.assertIn('bought_eg', queries[-1])
            self.assertIn("class = 'counted'", queries[-1])
            self.assertIn('LIMIT 10', queries[-1])
        for metric in ('pageviews', 'cart_adders', 'purchases', 'purchase_events_with_valid_order_id'):
            self.assertEqual(box.call('posthog_series', {'metric': metric, 'window': WINDOW})['status'], 'ok')
        self.assertEqual(box.call('posthog_errors', {'window': WINDOW})['issues'], [{'title': 'TypeError', 'occurrences': 2}])
        def incomplete_response(*_args: object, **_kwargs: object) -> "JSON":
            return {'columns': ['label'], 'results': [], 'has_more': True}
        _ = self.enterContext(patch.object(box, 'http', incomplete_response))
        self.assertEqual(box.call('posthog_breakdown', ARGS)['status'], 'error')

    def test_shopify_change_projection_pagination_and_missing_history(self) -> None:
        env = {key: 'synthetic' for key in LiveToolbox.REQUIRED_ENV}
        box = LiveToolbox(env=env)
        page_values: list["JSON"] = [
            {'events': {'nodes': [{'createdAt': '2026-09-22T17:30:00Z', 'subjectType': 'PRICE_RULE',
                                   'action': 'update', 'message': 'Updated summer offer'}],
                        'pageInfo': {'hasNextPage': True, 'endCursor': 'next'}}},
            {'events': {'nodes': [{'createdAt': '2026-09-22T18:00:00Z', 'subjectType': 'PRODUCT',
                                   'action': 'update', 'message': 'ignored',
                                   'subject': {'legacyResourceId': '8845892059188', 'title': 'Eye Gel pack'}}],
                        'pageInfo': {'hasNextPage': False, 'endCursor': None}}}]
        pages = iter(page_values)
        calls: list[tuple[str, Mapping[str, object]]] = []
        def request(api: "Shopify", query: str, variables: Mapping[str, object]) -> "JSON":
            _ = api
            calls.append((query, variables))
            return next(pages)
        with patch('investigator.live.Shopify.authenticate'), patch('investigator.live.Shopify.request', request):
            result = box.call('shopify_changes', {'window': WINDOW})
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(self.mapping(result['discounts_updated'])['count'], 1)
        self.assertEqual(self.mapping(result['product_updates'])['count'], 1)
        for category in ('price_updates', 'theme_publishes', 'app_installs'):
            self.assertEqual(self.mapping(result[category])['status'], 'not_recorded')
            self.assertIsNone(self.mapping(result[category])['count'])
        self.assertEqual(calls[1][1]['after'], 'next')
        self.assertNotIn('ORDER', self.string(calls[0][1]['query']))
        self.assertNotIn('CUSTOMER', self.string(calls[0][1]['query']))
        self.assertNotIn('legacyResourceId', json.dumps(result))

    def test_missing_lifecycle_without_fallback(self) -> None:
        path: str = 'replay/output/does-not-exist-lifecycle.tsv'
        with self.assertRaises(FileNotFoundError) as ctx:
            _ = packet.lifecycle({'replay_file': path})
        self.assertIs(type(ctx.exception), FileNotFoundError)
        self.assertEqual(str(ctx.exception),
                         'replay file replay/output/does-not-exist-lifecycle.tsv does not exist and the case has no fallback_replay_file')

    def test_missing_lifecycle_uses_configured_fallback(self) -> None:
        fallback: str = 'replay/output/strict-bootstrap_off-lifecycle.tsv'
        result: tuple[list[dict[str, str]], str] = packet.lifecycle({
            'replay_file': 'replay/output/does-not-exist-lifecycle.tsv',
            'fallback_replay_file': fallback,
        })
        self.assertEqual(result[1], fallback)
        self.assertTrue(result[0])

    def test_fallback_lifecycle_matches_primary_replay(self) -> None:
        from replay.engine import load_data, run as replay_run
        from replay.reporting import key_values
        primary = replay_run(load_data(), 'strict')
        for name in ('sep10-11-diversion', 'sep15-invalid-order-ids'):
            config = self.mapping(self.cases()[name])
            events, _ = packet.lifecycle(self.lifecycle_config(config))
            row = next(r for r in events if all(r[k] == config[k] for k in ('time', 'detector', 'action')))
            original = next(r for r in primary['intended_notifications']
                            if r['time'] == int(datetime.fromisoformat(self.string(config['time'])).timestamp()) and
                            r['detector'] == config['detector'] and r['action'] == config['action'])
            self.assertEqual(row['incident_id'], original['incident_id'])
            self.assertEqual(loads(row['values_json']), key_values(original['values']))

    def test_render_preserves_complete_long_claim(self) -> None:
        _ = self.box.call('posthog_breakdown', ARGS)
        value = answer()
        value['likely'][0]['claim'] = ('Aggregate evidence is limited. ' * 12) + 'Correlation is not causation.'
        result = render(value, self.box.execution_log, self.packet, {})
        self.assertIn(value['likely'][0]['claim'], result)

    def test_evaluate_continues_after_invalid_answer(self) -> None:
        directory = self.temp()
        case_names = list(self.cases())
        self.assertEqual(case_names[0], CASE)
        scripted_steps = harness.scripted_steps

        def invalid_steps(value: "Packet") -> list[dict[str, object]]:
            if self.string(value.get('case')) == case_names[0]:
                invalid: dict[str, object] = {
                    'summary': 'The Meta traffic surge coincided with a lower conversion rate.',
                    'likely': [{'claim': 5, 'evidence': ['t1'], 'confidence': 'medium'}],
                    'undetermined': [{
                        'question': 'Did anything change in the ads, landing page or sales tracking at that time?',
                        'blocked_by': 'Change history and platform access are not recorded.',
                    }],
                    'actions': [{
                        'owner': 'media buyer',
                        'action': 'Review campaign delivery and placements around 12pm PT.',
                        'why': 'Understand the cause before changing ads.',
                    }],
                }
                steps: list[dict[str, object]] = [*scripted_steps(value)[:-1], {'answer': invalid}]
                return steps
            return [*scripted_steps(value)]

        with patch.object(harness, 'OUTPUT', directory), \
             patch.object(harness, 'scripted_steps', side_effect=invalid_steps), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(harness.evaluate('scripted'), 1)
        report = (directory / 'report.md').read_text()
        sections = {section.split(':', 1)[0]: '## ' + section for section in report.split('## ')[1:]}
        self.assertEqual(list(sections), case_names)
        invalid = sections[CASE]
        self.assertTrue(invalid.startswith('## sep22-meta-surge: FAIL\n'))
        self.assertEqual(invalid.count('- SKIP: rubric not run because the answer failed validation'), 1)
        self.assertIn('$.likely[0].claim: expected string', invalid)
        self.assertNotIn('- PASS: ', invalid)
        self.assertNotIn('- FAIL: ', invalid)
        self.assertIn('(no validated reply)', invalid)
        self.assertIn('Tool calls:\n\n- t1 posthog_breakdown', invalid)
        for case in case_names[1:]:
            self.assertTrue(sections[case].startswith('## ' + case + ': PASS\n'))
            if 'intent_file' in self.mapping(self.cases()[case]):
                self.assertIn('validation only', sections[case])
            else:
                self.assertIn('- PASS: ', sections[case])
                self.assertNotIn('- SKIP: ', sections[case])

    def test_rubric_matches_tool_arguments_and_alternatives(self) -> None:
        config = self.mapping(self.cases()['sep15-invalid-order-ids'])['rubric']
        # Supply the execution metadata required by the API; the rubric reads only name/args/status.
        log: list['ExecutionEntry'] = [{'id': 't1', 'name': 'posthog_series',
                                        'args': {'metric': 'purchases'}, 'status': 'ok',
                                        'duration_ms': 0, 'result_digest': ''}]
        value = answer()
        value['summary'] = 'purchase event tracking defect'
        self.assertFalse(rubric(value, log, config)[-1][1])
        log[0]['args']['metric'] = 'purchase_events_with_valid_order_id'
        self.assertTrue(all(ok for _, ok in rubric(value, log, config)))


if __name__ == '__main__':
    _ = unittest.main()
