"""Transport boundary parity captured before the step 5.6 migration.

Seams: ResponsesTransport.run, CodexTransport.run, and agent.run. HTTP and
process fakes supply external bytes/objects; real tool accounting is retained.
"""
from collections.abc import Iterable, Iterator, Mapping
from copy import deepcopy
from datetime import datetime, tzinfo
from email.message import Message
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import override
from urllib.error import HTTPError, URLError
import unittest
from unittest.mock import patch

from investigator.agent import CodexTransport, ResponsesTransport, ScriptedTransport, TransportError, post_json, run
from investigator.packet import PACKAGE
from investigator.tools import BudgetExceeded, FixtureToolbox, Toolbox, ToolArguments
from monitor.core.timegrid import PT


PACKET: dict[str, object] = {'detector': 'cvr', 'email': 'private@example.test', 'extra': 7}
ARGS: dict[str, object] = {'window': {'start': '2026-09-22T10:00:00-07:00',
                                    'end': '2026-09-22T13:00:00-07:00'}}


def final(text: object = '{"extra":7}') -> dict[str, object]:
    return {'type': 'message', 'content': [{'type': 'output_text', 'text': text}]}


def response(output: object, **extra: object) -> dict[str, object]:
    return {'status': 'completed', 'model': 'reported-model', 'id': 'r1', 'output': output, **extra}


def call(**extra: object) -> dict[str, object]:
    return {'type': 'function_call', 'name': 'shopify_changes', 'arguments': json.dumps(ARGS),
            'call_id': 'c1', **extra}


class Box(Toolbox):
    @override
    def _call(self, name: str, args: ToolArguments) -> object:
        return {'status': 'not_recorded'}


class ObservedBox(Box):
    trace: list[str]

    def __init__(self, trace: list[str]) -> None:
        super().__init__()
        self.trace = trace

    @override
    def call(self, name: object, args: object) -> dict[str, object]:
        self.trace.append('call')
        return super().call(name, args)


class ObservedTransport:
    trace: list[str]
    packets: list[Mapping[str, object]]

    def __init__(self, trace: list[str]) -> None:
        self.trace = trace
        self.packets = []

    def run(self, packet: Mapping[str, object], toolbox: Toolbox,
            budget: int) -> tuple[object, dict[str, object]]:
        _ = toolbox, budget
        self.trace.append('transport')
        self.packets.append(packet)
        return None, {'transport': 'scripted', 'model': 'scripted', 'effort': 'none'}


class HTTP:
    responses: Iterator[object]
    bodies: list[Mapping[str, object]]

    def __init__(self, responses: list[object]) -> None:
        self.responses = iter(responses)
        self.bodies = []

    def __call__(self, url: str, body: Mapping[str, object], headers: Mapping[str, str],
                 timeout: float = 120) -> object:
        self.bodies.append(body)
        return next(self.responses)


class ResponsesParityTests(unittest.TestCase):
    def test_read_failures_keep_class_message_and_order(self) -> None:
        # Several inputs contain two faults, pinning which fault wins.
        cases: list[tuple[object, type[Exception], str]] = [
            (None, AttributeError, "'NoneType' object has no attribute 'get'"),
            ([], AttributeError, "'list' object has no attribute 'get'"),
            ({}, TransportError, 'Responses did not complete: failed'),
            (response(None, status='incomplete'), TransportError, 'Responses did not complete: incomplete'),
            (response(None, status=7), TransportError, 'Responses did not complete: failed'),
            (response(None), TypeError, "'NoneType' object is not iterable"),
            (response(7), TypeError, "'int' object is not iterable"),
            (response([None]), AttributeError, "'NoneType' object has no attribute 'get'"),
            (response(['item']), AttributeError, "'str' object has no attribute 'get'"),
            (response([{'content': None}]), TypeError, "'NoneType' object is not iterable"),
            (response([{'content': [7]}]), AttributeError, "'int' object has no attribute 'get'"),
            (response([{'content': [{'type': 'refusal'}]}], model=None), TransportError, 'Responses refusal'),
            (response([], model=''), TransportError, 'Responses omitted model'),
            (response([], model=7), TransportError, 'Responses omitted model'),
            (response([final('not JSON')]), TransportError, 'Responses final message is not JSON'),
            (response([]), TransportError, 'Responses final message is not JSON'),
            (response([final(None)]), TypeError, 'sequence item 0: expected str instance, NoneType found'),
            (response([{'type': 'message', 'content': [{'type': 'output_text'}]}]), KeyError, "'text'"),
            (response([{'type': 'function_call'}]), KeyError, "'arguments'"),
            (response([{'type': 'function_call', 'arguments': '{}'}]), KeyError, "'name'"),
            (response([{'type': 'function_call', 'arguments': '{}', 'name': 'shopify_changes'}]), KeyError, "'call_id'"),
            (response([call()], id=None), TransportError, 'Responses omitted response id'),
        ]
        for value, kind, message in cases:
            with self.subTest(value=value):
                http = HTTP([value])
                with self.assertRaises(kind) as caught:
                    _ = ResponsesTransport('synthetic', http=http).run(PACKET, Box(), 2)
                self.assertIs(type(caught.exception), kind)
                self.assertEqual(str(caught.exception), message)
                self.assertEqual(len(http.bodies), 1)

    def test_final_json_is_unvalidated_and_extra_fields_are_preserved(self) -> None:
        for text, expected in [('null', None), ('[true,7]', [True, 7]),
                               ('{"extra":7,"summary":false}', {'extra': 7, 'summary': False}),
                               ('1e400', float('inf'))]:
            with self.subTest(text=text):
                http = HTTP([response([final(text)], ignored={'arbitrary': True})])
                value, meta = ResponsesTransport('synthetic', http=http).run(PACKET, Box(), 2)
                self.assertEqual(value, expected)
                self.assertEqual(meta, {'transport': 'responses', 'model': 'reported-model',
                                       'effort': 'medium', 'response_models': ['reported-model']})
        http = HTTP([response([final('NaN')])])
        value, _ = ResponsesTransport('synthetic', http=http).run(PACKET, Box(), 2)
        self.assertEqual(str(value), 'nan')

    def test_missing_output_and_model_defaults(self) -> None:
        for value, message in [({'status': 'completed'}, 'Responses omitted model'),
                               ({'status': 'completed', 'model': 'm'}, 'Responses final message is not JSON')]:
            with self.subTest(value=value), self.assertRaises(TransportError) as caught:
                _ = ResponsesTransport('synthetic', http=HTTP([value])).run(PACKET, Box(), 2)
            self.assertEqual(str(caught.exception), message)

    def test_tool_argument_decoding_and_budget_are_audited(self) -> None:
        for arguments, expected_status in [(json.dumps(ARGS), 'not_recorded'), ('bad', 'error'),
                                            (None, 'error'), (7, 'error'), ('[]', 'error'), ('true', 'error')]:
            with self.subTest(arguments=arguments):
                box = Box(budget=1)
                http = HTTP([response([call(arguments=arguments), call(call_id='c2')], id=7),
                             response([final()], model='second-model')])
                value, meta = ResponsesTransport('synthetic', http=http).run(PACKET, box, 1)
                self.assertEqual(value, {'extra': 7})
                self.assertEqual([entry['status'] for entry in box.execution_log], [expected_status])
                self.assertEqual(box.execution_log[0]['args'], ARGS if expected_status == 'not_recorded' else {})
                self.assertEqual(meta['response_models'], ['reported-model', 'second-model'])
                self.assertEqual(http.bodies[1]['previous_response_id'], 7)
                self.assertEqual(http.bodies[1]['tools'], [])
                self.assertEqual(http.bodies[1]['tool_choice'], 'none')
                self.assertIn('"status": "budget_exhausted"', json.dumps(http.bodies[1]['input']).replace('\\"', '"'))

    def test_failure_after_a_call_retains_audit_and_finalisation_guard(self) -> None:
        box = Box(budget=1)
        http = HTTP([response([call()]), response([call()])])
        with self.assertRaises(TransportError) as caught:
            _ = ResponsesTransport('synthetic', http=http).run(PACKET, box, 1)
        self.assertEqual(str(caught.exception), 'Responses called tools after finalisation was required')
        self.assertEqual(len(box.execution_log), 1)
        box = Box()
        broken = call()
        del broken['call_id']
        with self.assertRaises(KeyError):
            _ = ResponsesTransport('synthetic', http=HTTP([response([broken])])).run(PACKET, box, 2)
        self.assertEqual(len(box.execution_log), 1)

    def test_round_trip_limit_with_negative_direct_budget(self) -> None:
        with self.assertRaises(TransportError) as caught:
            _ = ResponsesTransport('synthetic', http=HTTP([])).run(PACKET, Box(), -2)
        self.assertEqual(str(caught.exception), 'Responses round-trip limit exceeded')


class Process:
    def wait(self, timeout: float = 900) -> int:
        _ = timeout
        return 0


class CodexParityTests(unittest.TestCase):
    def test_answer_bytes_and_model_headers(self) -> None:
        cases: list[tuple[str | bytes | None, str, object, str, str]] = [
            ('{"extra":7,"summary":false}', 'model: actual-model\n', {'extra': 7, 'summary': False}, 'actual-model', 'CLI header'),
            ('null', '', None, 'requested-model', 'requested (CLI did not report model)'),
            ('[true,7]', ' model: ignored\n', [True, 7], 'requested-model', 'requested (CLI did not report model)'),
            ('1e400', 'model: first\nmodel: second\n', float('inf'), 'first', 'CLI header'),
            ('bad', '', 'error', '', ''), (None, '', 'error', '', ''), (b'\xff', '', 'error', '', ''),
        ]
        for raw, header, expected, model, source in cases:
            with self.subTest(raw=raw):
                def popen(command: list[str], *, cwd: Path, stdout: io.TextIOBase, **kwargs: object) -> Process:
                    _ = command, kwargs
                    if isinstance(raw, bytes):
                        _ = (cwd / 'answer.json').write_bytes(raw)
                    elif isinstance(raw, str):
                        _ = (cwd / 'answer.json').write_text(raw)
                    _ = stdout.write(header)
                    stdout.flush()
                    return Process()
                with TemporaryDirectory() as home:
                    login = Path(home) / '.codex'
                    login.mkdir()
                    _ = (login / 'auth.json').write_text('{}')
                    with patch('pathlib.Path.home', return_value=Path(home)), patch('subprocess.Popen', side_effect=popen):
                        transport = CodexTransport(model='requested-model')
                        box = FixtureToolbox(PACKAGE / 'fixtures/sep22-meta-surge')
                        if expected == 'error':
                            with self.assertRaises(TransportError) as caught:
                                _ = transport.run(PACKET, box, 2)
                            self.assertEqual(str(caught.exception), 'Codex CLI did not write valid answer.json')
                        else:
                            value, meta = transport.run(PACKET, box, 2)
                            self.assertEqual(value, expected)
                            self.assertEqual(meta, {'transport': 'codex', 'model': model,
                                                   'model_source': source, 'effort': 'medium'})

    def test_nonfixture_toolbox_rejected_before_launch(self) -> None:
        with self.assertRaises(TransportError) as caught:
            _ = CodexTransport().run(PACKET, Box(), 2)
        self.assertEqual(str(caught.exception), 'Codex transport permits only fixture tools')


class Clock(datetime):
    @classmethod
    @override
    def now(cls, tz: tzinfo | None = None) -> 'Clock':
        _ = tz
        return cls(2026, 10, 5, 12, 0, 0, tzinfo=PT)


class RunParityTests(unittest.TestCase):
    def test_invalid_answer_is_redacted_and_metadata_still_stored(self) -> None:
        value: dict[str, object] = {'summary': 'private@example.test', 'extra': 7, 'email': 'drop@example.test'}
        with patch('investigator.agent.datetime', Clock):
            result = run(PACKET, Box(), ScriptedTransport([{'answer': value}]))
        self.assertEqual(result['answer'], {'summary': '[redacted]', 'extra': 7})
        self.assertEqual(result['validation_problems'], ['$: missing or unexpected fields', 'personal data or unsafe text'])
        self.assertEqual(result['transport_meta'], {'transport': 'scripted', 'model': 'scripted',
                                                  'effort': 'none', 'checked_at': '2026-10-05T12:00:00-07:00'})
        self.assertEqual(PACKET['email'], 'private@example.test')

    def test_responses_metadata_is_redacted_without_dropping_invalid_answer_fields(self) -> None:
        http = HTTP([response([final('{"summary":false,"extra":7}')], model='private@example.test')])
        with patch('investigator.agent.datetime', Clock):
            result = run(PACKET, Box(), ResponsesTransport('synthetic', http=http))
        self.assertEqual(result['answer'], {'summary': False, 'extra': 7})
        self.assertEqual(result['validation_problems'], ['$: missing or unexpected fields', '$.summary: expected string'])
        self.assertEqual(result['transport_meta'], {'transport': 'responses', 'model': '[redacted]',
                                                  'effort': 'medium', 'response_models': ['[redacted]'],
                                                  'checked_at': '2026-10-05T12:00:00-07:00'})

    def test_preflight_consumes_budget_before_transport_and_preserves_returned_values(self) -> None:
        box = Box()
        http = HTTP([response([final('null')])])
        result = run(PACKET, box, ResponsesTransport('synthetic', http=http), budget=1,
                     preflight=[('shopify_changes', ARGS)])
        self.assertIs(result['execution_log'], box.execution_log)
        self.assertEqual(len(box.execution_log), 1)
        self.assertEqual(http.bodies[0]['tools'], [])
        self.assertIn('preflight_evidence', json.dumps(http.bodies[0]['input']))
        self.assertNotIn('private@example.test', json.dumps(http.bodies[0]['input']))
        self.assertIsNone(result['answer'])
        self.assertEqual(result['validation_problems'], ['$: expected object'])

    def test_preflight_preserves_packet_key_order_contents_and_input(self) -> None:
        cases: list[tuple[dict[str, object], list[str]]] = [
            ({'detector': 'cvr', 'email': 'private@example.test', 'extra': 7},
             ['detector', 'extra', 'preflight_evidence']),
            ({'preflight_evidence': ['stale'], 'detector': 'cvr', 'extra': 7},
             ['preflight_evidence', 'detector', 'extra']),
            ({'detector': 'cvr', 'preflight_evidence': ['stale'], 'extra': 7},
             ['detector', 'preflight_evidence', 'extra']),
            ({'detector': 'cvr', 'extra': 7, 'preflight_evidence': ['stale']},
             ['detector', 'extra', 'preflight_evidence']),
        ]
        for packet, expected_keys in cases:
            with self.subTest(keys=list(packet)):
                original = deepcopy(packet)
                trace: list[str] = []
                transport = ObservedTransport(trace)
                _ = run(packet, ObservedBox(trace), transport, budget=2,
                        preflight=[('shopify_changes', ARGS), ('shopify_changes', ARGS)])
                self.assertEqual(trace, ['call', 'call', 'transport'])
                self.assertEqual(len(transport.packets), 1)
                passed = transport.packets[0]
                self.assertEqual(list(passed), expected_keys)
                self.assertEqual(passed, {'detector': 'cvr', 'extra': 7, 'preflight_evidence': [
                    {'status': 'not_recorded', 'tool_call_id': 't1'},
                    {'status': 'not_recorded', 'tool_call_id': 't2'}]})
                self.assertIsNot(passed, packet)
                self.assertEqual(packet, original)

    def test_preflight_failures_preserve_audit_and_skip_transport(self) -> None:
        def broken_reads() -> Iterator[tuple[str, object]]:
            yield 'shopify_changes', ARGS
            raise ValueError('preflight iterator failed')

        cases: list[tuple[int, Iterable[tuple[str, object]], type[Exception], str, list[str]]] = [
            (1, [('shopify_changes', ARGS), ('shopify_changes', ARGS)], BudgetExceeded,
             'tool budget exhausted; finalise', ['call', 'call']),
            (2, broken_reads(), ValueError, 'preflight iterator failed', ['call']),
        ]
        for budget, preflight, kind, message, expected_trace in cases:
            with self.subTest(message=message):
                packet: dict[str, object] = {'detector': 'cvr', 'preflight_evidence': ['stale']}
                trace: list[str] = []
                box = ObservedBox(trace)
                transport = ObservedTransport(trace)
                with self.assertRaises(kind) as caught:
                    _ = run(packet, box, transport, budget=budget, preflight=preflight)
                self.assertIs(type(caught.exception), kind)
                self.assertEqual(str(caught.exception), message)
                self.assertEqual(trace, expected_trace)
                self.assertEqual(transport.packets, [])
                self.assertEqual(len(box.execution_log), 1)
                self.assertEqual(box.execution_log[0]['status'], 'not_recorded')
                self.assertEqual(packet, {'detector': 'cvr', 'preflight_evidence': ['stale']})

    def test_budget_and_freshness_errors_precede_transport(self) -> None:
        for budget in [0, 13]:
            with self.subTest(budget=budget), self.assertRaises(ValueError) as caught:
                _ = run(PACKET, Box(), ScriptedTransport([]), budget=budget)
            self.assertEqual(str(caught.exception), 'budget must be between 1 and 12')
        box = Box()
        _ = box.call('shopify_changes', ARGS)
        with self.assertRaises(ValueError) as caught:
            _ = run(PACKET, box, ScriptedTransport([]))
        self.assertEqual(str(caught.exception), 'each investigation requires a fresh toolbox')
        with self.assertRaises(TransportError) as transport_error:
            _ = run(PACKET, Box(), ScriptedTransport([]))
        self.assertEqual(str(transport_error.exception), 'Script has no final answer')


class PostJSONParityTests(unittest.TestCase):
    def test_response_bytes_keep_stdlib_decoding_and_transport_errors(self) -> None:
        for raw, expected in [(b'{"extra":7}', {'extra': 7}), (b'[true,7]', [True, 7]),
                              (b'1e400', float('inf'))]:
            with self.subTest(raw=raw), patch('investigator.agent.urlopen', return_value=io.BytesIO(raw)):
                self.assertEqual(post_json('https://example.test', {}, {}), expected)
        for raw in [b'bad', b'\xff']:
            with self.subTest(raw=raw), patch('investigator.agent.urlopen', return_value=io.BytesIO(raw)):
                with self.assertRaises(TransportError) as caught:
                    _ = post_json('https://example.test', {}, {})
                self.assertEqual(str(caught.exception), 'Responses returned invalid JSON')
        for error, expected_message in [(HTTPError('https://example.test', 429, 'unsafe', Message(), None), 'Responses HTTP 429'),
                                         (URLError('unsafe'), 'Responses connection or timeout error'),
                                         (TimeoutError('unsafe'), 'Responses connection or timeout error')]:
            with self.subTest(error=error), patch('investigator.agent.urlopen', side_effect=error):
                with self.assertRaises(TransportError) as caught:
                    _ = post_json('https://example.test', {}, {})
                self.assertEqual(str(caught.exception), expected_message)


class ScriptedParityTests(unittest.TestCase):
    def test_callable_answer_and_missing_fields_keep_native_behavior(self) -> None:
        def answer(log: list[Mapping[str, object]]) -> object:
            return {'ids': [entry['id'] for entry in log]}
        value, meta = ScriptedTransport([{'name': 'shopify_changes', 'args': ARGS},
                                         {'answer': answer}]).run(PACKET, Box(), 2)
        self.assertEqual(value, {'ids': ['t1']})
        self.assertEqual(meta, {'transport': 'scripted', 'model': 'scripted', 'effort': 'none'})
        for step, message in [({'name': 'shopify_changes', 'answer': 'unused'}, "'args'"), ({}, "'answer'")]:
            with self.subTest(step=step), self.assertRaises(KeyError) as caught:
                _ = ScriptedTransport([step]).run(PACKET, Box(), 2)
            self.assertEqual(str(caught.exception), message)


class LookupCompatibilityTests(unittest.TestCase):
    def test_responses_uses_catalogue_replaced_after_import(self) -> None:
        http = HTTP([response([final()])])
        with patch('investigator.agent.catalogue', return_value=[]):
            value, _ = ResponsesTransport('synthetic', http=http).run(PACKET, Box(), 2)
        self.assertEqual(value, {'extra': 7})
        self.assertEqual(http.bodies[0]['tools'], [])

    def test_responses_uses_argument_loader_replaced_after_import(self) -> None:
        box = Box()
        http = HTTP([response([call(arguments='{}')]), response([final()])])
        with patch('investigator.agent.loads', side_effect=[ARGS, {'extra': 7}]):
            value, _ = ResponsesTransport('synthetic', http=http).run(PACKET, box, 2)
        self.assertEqual(value, {'extra': 7})
        self.assertEqual(box.execution_log[0]['status'], 'not_recorded')
        self.assertEqual(box.execution_log[0]['args'], ARGS)
