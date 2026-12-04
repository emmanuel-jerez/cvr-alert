"""Load-time validation of offline investigator rubric arguments."""
from collections.abc import Callable, Generator
from contextlib import contextmanager, nullcontext, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from investigator import harness, packet
from investigator.__main__ import main
from investigator.agent import ScriptedTransport, TransportError
from monitor.offline import no_network
from monitor.decode import loads


def write_cases(directory: Path, data: object) -> None:
    _ = (directory / 'cases.json').write_text(json.dumps(data, ensure_ascii=False))


class InvestigatorCasesTests(unittest.TestCase):
    def test_repository_cases_load_unchanged(self) -> None:
        self.assertEqual(packet.cases(), json.loads((packet.PACKAGE / 'cases.json').read_text()))

    def test_intent_case_matches_delivered_packet(self) -> None:
        name = 'oct15-cvr-high'
        intent = loads((packet.PACKAGE / 'fixtures' / name / 'intent.json').read_text())
        # Match the production packet before adding offline case metadata.
        live_from_json: Callable[..., packet.Packet] = packet.live
        live = live_from_json(intent)
        expected = {**live, 'case': name, 'limitations': [*live['limitations'],
            'Breakdown fixtures recorded with the live order read reflect orders created before the alert cutoff; warehouse breakdown fixtures may include later-refreshed history. Other tools were recorded the next day.']}
        actual = packet.build(name)
        self.assertEqual(actual, expected)
        self.assertEqual(actual['windows']['default'], {
            'start': '2026-10-15T14:00:00-07:00', 'end': '2026-10-15T17:00:00-07:00'})
        self.assertEqual(actual['incident_id'], 'live:strict:strict-008')
        self.assertEqual(actual['values']['direction'], 'high')

    def test_intent_file_requires_an_existing_regular_file_inside_repository(self) -> None:
        with synthetic_case() as root:
            invalid: list[object] = ['', '.', 'fixtures', str(root / 'intent.json'),
                                     '../outside.json', 'missing.json', None, 7]
            for path in invalid:
                with self.subTest(path=path):
                    write_cases(root, {'synthetic': {'intent_file': path}})
                    with self.assertRaisesRegex(ValueError, 'intent_file.*existing regular file.*repository'):
                        _ = packet.build('synthetic')

    def test_intent_case_rejects_malformed_limitations(self) -> None:
        with synthetic_case() as root:
            invalid: list[object] = [None, 'limitation', {}, 7, True, ['valid', 7]]
            for limitations in invalid:
                with self.subTest(limitations=limitations):
                    write_cases(root, {'synthetic': {'intent_file': 'intent.json', 'limitations': limitations}})
                    with self.assertRaisesRegex(ValueError, 'malformed investigator packet: limitations'):
                        _ = packet.build('synthetic')

    def test_plain_requirement_rejects_non_object_args(self) -> None:
        invalid_args: list[object] = [['x'], 'x', 7, None, True]
        for args in invalid_args:
            with self.subTest(args=args), tempfile.TemporaryDirectory() as tmp:
                requirement = {'name': 'posthog_series', 'args': args}
                write_cases(Path(tmp), {
                    'sep15-invalid-order-ids': {'rubric': {'must_call': [requirement]}},
                })
                with patch('investigator.packet.PACKAGE', Path(tmp)):
                    with self.assertRaises(ValueError) as raised:
                        _ = packet.cases()
                self.assertEqual(str(raised.exception),
                                 "cases.json case 'sep15-invalid-order-ids': must_call requirement "
                                 + json.dumps(requirement, ensure_ascii=False)
                                 + f' has args of type {type(args).__name__}; args must be a JSON object')

    def test_alternative_rejects_non_object_args_after_valid_string(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_cases(Path(tmp), {
                'hidden-alternative': {'rubric': {'must_call': [
                    ['posthog_series', {'name': 'posthog_breakdown', 'args': ['x']}],
                ]}},
            })
            with patch('investigator.packet.PACKAGE', Path(tmp)):
                with self.assertRaisesRegex(ValueError, "hidden-alternative.*args must be a JSON object"):
                    _ = packet.cases()

    def test_valid_args_and_unrelated_malformed_fields_load_unchanged(self) -> None:
        data: dict[str, object] = {
            'valid': {'rubric': {'must_call': [
                {'name': 'posthog_breakdown', 'args': {'dimension': 'landing_page'}},
                {'name': 'posthog_series', 'args': {}},
                {'name': 'monitor_rows'},
                'posthog_series',
            ]}},
            'non_object_case': None,
            'missing_rubric': {},
            'non_object_rubric': {'rubric': []},
            'missing_must_call': {'rubric': {}},
            'non_list_must_call': {'rubric': {'must_call': {'args': None}}},
            'non_object_requirements': {'rubric': {'must_call': [None, 7, True, [None, 7, True]]}},
        }
        with tempfile.TemporaryDirectory() as tmp:
            write_cases(Path(tmp), data)
            with patch('investigator.packet.PACKAGE', Path(tmp)):
                self.assertEqual(packet.cases(), data)

    def test_evaluate_rejects_malformed_cases_before_execution(self) -> None:
        execute: Mock = Mock()
        with tempfile.TemporaryDirectory() as tmp:
            write_cases(Path(tmp), {
                'first-valid': {'rubric': {'must_call': ['posthog_series']}},
                'later-invalid': {'rubric': {'must_call': [{'name': 'posthog_series', 'args': None}]}},
            })
            with patch('investigator.packet.PACKAGE', Path(tmp)), \
                    patch('investigator.harness.execute', execute):
                with self.assertRaisesRegex(ValueError, "later-invalid.*args must be a JSON object"):
                    _ = harness.evaluate('scripted')
        execute.assert_not_called()


@contextmanager
def synthetic_case(*, detector: str = 'cvr', expect: str | None = 'fail',
                   required_text: str = 'missing rubric phrase') -> Generator[Path, None, None]:
    """A temporary stored-intent case, independent of repository expectations."""
    with tempfile.TemporaryDirectory() as tmp, no_network():
        root = Path(tmp)
        config: dict[str, object] = {'intent_file': 'intent.json', 'rubric': {
            'must_mention': [required_text], 'must_not_mention': [], 'must_call': ['monitor_rows']}}
        if expect is not None:
            config['expect'] = expect
        write_cases(root, {'synthetic': config})
        _ = (root / 'intent.json').write_text(json.dumps({
            'detector': detector, 'action': 'initial', 'severity': 'P2', 'time': 1792109100,
            'incident_id': 'live:strict:synthetic', 'mode': 'strict',
            'values': {'state': 'alert', 'direction': 'high', 'cohort': 500, 'converted': 50,
                       'p0': 0.05, 'visitors': 500, 'expected': 250, 'ratio': 2.0}}))
        with patch.object(packet, 'PACKAGE', root), patch.object(packet, 'ROOT', root), \
                patch.object(harness, 'PACKAGE', root), patch.object(harness, 'OUTPUT', root / 'output'):
            directory = root / 'fixtures/synthetic'
            directory.mkdir(parents=True)
            _ = (directory / 'monitor_rows.json').write_text(json.dumps([{
                'args': {'window': packet.build('synthetic')['windows']['default']},
                'result': {'status': 'ok', 'rows': []}, 'recorded': True, 'source': 'synthetic test'}]))
            yield root


def synthetic_steps() -> list[dict[str, object]]:
    return [{'name': 'monitor_rows', 'args': {'window': packet.build('synthetic')['windows']['default']}},
            {'answer': {
                'summary': 'Synthetic evidence is available.',
                'likely': [{'claim': 'Synthetic evidence is available; its cause remains undetermined.',
                            'evidence': ['t1'], 'confidence': 'medium'}],
                'undetermined': [{'question': 'What explains this incident?', 'blocked_by': 'Limited evidence.'}],
                'actions': [{'owner': 'funnel owner', 'action': 'Review the alert.', 'why': 'Understand the evidence.'}]}}]


class EvaluationExpectationTests(unittest.TestCase):
    def test_invalid_expectations_rejected_at_load(self) -> None:
        invalid: tuple[object, ...] = ('pass', 'xfail', '', None, True, 1, [], {})
        for value in invalid:
            with self.subTest(expect=value), tempfile.TemporaryDirectory() as tmp:
                write_cases(Path(tmp), {'bad-expect': {'expect': value}})
                with patch.object(packet, 'PACKAGE', Path(tmp)):
                    with self.assertRaisesRegex(ValueError, "bad-expect.*expect.*'fail'"):
                        _ = packet.cases()

    def test_xfail_and_case_cli_run_only_selected_case(self) -> None:
        # This fake model exercises rubric grading without a real-model request.
        with synthetic_case() as root, \
                patch.object(harness, 'transport_for', return_value=ScriptedTransport(synthetic_steps())), \
                redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(main(['evaluate', '--case', 'synthetic', '--transport', 'codex']), 0)
            self.assertIn('XFAIL synthetic', stdout.getvalue())
            self.assertEqual(stdout.getvalue().count('Running '), 1)
            report = (root / 'output/report.md').read_text()
            self.assertIn('## synthetic: XFAIL', report)
            self.assertIn('Validation problems: none', report)

    def test_xpass_fails_evaluation(self) -> None:
        with synthetic_case(required_text='Synthetic evidence') as root, \
                patch.object(harness, 'transport_for', return_value=ScriptedTransport(synthetic_steps())), \
                redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(harness.evaluate('codex', case='synthetic'), 1)
            self.assertIn('XPASS synthetic', stdout.getvalue())
            self.assertIn('## synthetic: XPASS', (root / 'output/report.md').read_text())

    def test_known_gap_never_hides_validation_or_transport_failures(self) -> None:
        for failure in ('validation', 'transport'):
            with self.subTest(failure=failure), synthetic_case() as root:
                steps = synthetic_steps()
                if failure == 'validation':
                    steps[-1] = {'answer': {'summary': 7}}
                transport = ScriptedTransport(steps)
                with patch.object(harness, 'transport_for', return_value=transport), \
                        patch.object(transport, 'run', side_effect=TransportError('synthetic transport failed')) if failure == 'transport' else nullcontext(), \
                        redirect_stdout(io.StringIO()) as stdout:
                    self.assertEqual(harness.evaluate('codex', case='synthetic'), 1)
                self.assertIn('FAIL synthetic', stdout.getvalue())
                self.assertNotIn('XFAIL', stdout.getvalue())
                self.assertIn('## synthetic: FAIL', (root / 'output/report.md').read_text())

    def test_scripted_intent_cases_validate_without_grading_rubric_or_expect(self) -> None:
        for detector in ('cvr', 'traffic', 'measurement', 'order_outage'):
            for expect in ('fail', None):
                with self.subTest(detector=detector, expect=expect), \
                        synthetic_case(detector=detector, expect=expect) as root, \
                        redirect_stdout(io.StringIO()) as stdout:
                    self.assertEqual(harness.evaluate('scripted', case='synthetic'), 0)
                    self.assertIn('PASS synthetic', stdout.getvalue())
                    self.assertNotIn('XPASS', stdout.getvalue())
                    self.assertNotIn('XFAIL', stdout.getvalue())
                    report = (root / 'output/report.md').read_text()
                    self.assertIn('validation only', report)
                    self.assertIn('Validation problems: none', report)
                    self.assertNotIn('must mention', report)
                    reply = (root / 'output/synthetic-reply.txt').read_text()
                    self.assertIn('history', reply)
                    self.assertNotIn('conversion rate', reply)
                    self.assertNotIn('Sales tracking could not connect', reply)

    def test_scripted_intent_case_still_requires_successful_evidence(self) -> None:
        with synthetic_case() as root, redirect_stdout(io.StringIO()) as stdout:
            (root / 'fixtures/synthetic/monitor_rows.json').unlink()
            self.assertEqual(harness.evaluate('scripted', case='synthetic'), 1)
            self.assertIn('FAIL synthetic', stdout.getvalue())
            self.assertNotIn('XFAIL', stdout.getvalue())

    def test_unknown_selected_case_fails_before_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, no_network(), patch.object(harness, 'OUTPUT', Path(tmp)):
            with self.assertRaisesRegex(ValueError, 'Unknown investigator case: unknown'):
                _ = harness.evaluate('scripted', case='unknown')
            self.assertEqual(list(Path(tmp).iterdir()), [])
        with redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(main(['evaluate', '--case', 'unknown', '--transport', 'scripted']), 1)
        self.assertIn('Unknown investigator case: unknown', stdout.getvalue())
