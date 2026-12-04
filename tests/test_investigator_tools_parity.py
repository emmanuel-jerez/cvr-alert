"""Byte and error contracts captured before the tools representation changes."""
from collections.abc import Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, override
import json
import unittest
from unittest.mock import patch

from monitor.decode import loads
from monitor.narrowing import is_object
from investigator.tools import (
    BudgetExceeded, FixtureToolbox, LiveToolbox, Toolbox, canonical, catalogue, window_bounds,
)


if TYPE_CHECKING:
    from investigator.packet import Window
    from investigator.tools import ToolArguments


class DirectFixtureToolbox(FixtureToolbox):
    def read_result(self, name: str, args: "ToolArguments") -> object:
        return self._call(name, args)


WINDOW: "Window" = {'start': '2026-09-22T10:00:00-07:00', 'end': '2026-09-22T13:00:00-07:00'}
ARGS: dict[str, object] = {'window': WINDOW}


class ResultToolbox(Toolbox):
    def __init__(self, result: object, budget: int = 12) -> None:
        super().__init__(budget)
        self.result: object = result

    @override
    def _call(self, name: str, args: Mapping[str, object]) -> object:
        return self.result


class LimitedResultToolbox(ResultToolbox):
    result_limit: int | None = 32000


class ToolParityTests(unittest.TestCase):
    def test_catalogue_order_and_bytes_for_each_detector(self) -> None:
        root = Path(__file__).resolve().parents[1]
        golden = loads((root / 'tests/golden/requests.json').read_text())
        if not is_object(golden) or not is_object(expected := golden['responses-tools']):
            self.fail('invalid existing request golden')
        for detector in ('cvr', 'traffic', 'measurement', 'order_outage'):
            with self.subTest(detector=detector):
                actual = catalogue(detector)
                self.assertEqual(json.dumps(actual), json.dumps(expected[detector]))
                self.assertEqual(list(actual[0]), ['type', 'name', 'description', 'parameters', 'strict'])
                actual[0]['description'] = 'caller changed outer dict'
                self.assertNotEqual(catalogue(detector)[0]['description'], actual[0]['description'])
        self.assertEqual(catalogue('unsupported'), [])
        self.assertEqual(catalogue(), catalogue('cvr'))

    def test_execution_log_order_values_and_budget_error(self) -> None:
        cases: list[tuple[object, str, str]] = [
            ({'count': 2}, 'ok', '57413ce83ee1d989e384dfd3a82c6e2d9052a23c4204706bd2d7df11aa4c2d7c'),
            ({'status': 'not_recorded'}, 'not_recorded', '6ea4fece3217a00e24882c9c3d274fddeb2acf32278456ab087969c23efc6aa0'),
            ([], 'error', '85971feeea4212d7e48ef2b70139a77e92c8f499fbcddbced476cddc72ffd186'),
        ]
        for value, status, digest in cases:
            with self.subTest(status=status):
                box = ResultToolbox(value, budget=1)
                with patch('investigator.tools.time.monotonic', side_effect=[100.0, 100.125]):
                    result = box.call('posthog_errors', ARGS)
                self.assertEqual(result['status'], status)
                self.assertEqual(result['tool_call_id'], 't1')
                expected: dict[str, object] = {
                    'id': 't1', 'name': 'posthog_errors', 'args': {'window': {'end': WINDOW['end'], 'start': WINDOW['start']}}, 'status': status,
                    'duration_ms': 125, 'result_digest': digest,
                }
                if status == 'error':
                    expected['error_code'] = 'invalid_result'
                self.assertEqual(json.dumps(box.execution_log), json.dumps([expected]))
                with self.assertRaises(BudgetExceeded) as raised:
                    _ = box.call('posthog_errors', ARGS)
                self.assertEqual(str(raised.exception), 'tool budget exhausted; finalise')
                self.assertEqual(len(box.execution_log), 1)

    def test_rejected_names_arguments_and_results_keep_sanitized_errors(self) -> None:
        cases: list[tuple[object, object, object, str, dict[str, object], str]] = [
            ('posthog_errors', {'window': {'start': 'fake@example.test', 'end': WINDOW['end']}}, {}, 'posthog_errors', {}, 'invalid_arguments'),
            ('posthog_errors', {'window': {'start': '2026-09-22T10:00:00.12345678901234-07:00', 'end': WINDOW['end']}}, {}, 'posthog_errors', {}, 'unsafe_arguments'),
            ('posthog_errors', ARGS, [], 'posthog_errors', ARGS, 'invalid_result'),
            ('unknown', ARGS, {}, 'unknown_tool', {}, 'invalid_arguments'),
            (None, ARGS, {}, 'unknown_tool', {}, 'invalid_arguments'),
            ('posthog_errors', [], {}, 'posthog_errors', {}, 'invalid_arguments'),
            ('posthog_errors', {}, {}, 'posthog_errors', {}, 'invalid_arguments'),
            ('posthog_errors', {'window': WINDOW, 'unexpected': True}, {}, 'posthog_errors', {}, 'invalid_arguments'),
            ('posthog_errors', ARGS, {'status': 'healthy'}, 'posthog_errors', ARGS, 'invalid_result'),
            ('posthog_errors', ARGS, {'status': []}, 'posthog_errors', ARGS, 'invalid_result'),
            ('posthog_errors', ARGS, {'count': float('nan')}, 'posthog_errors', ARGS, 'invalid_result'),
        ]
        for name, args, value, safe_name, safe_args, code in cases:
            with self.subTest(name=name, args=args, value=value):
                box = ResultToolbox(value)
                with patch('investigator.tools.time.monotonic', return_value=100.0):
                    result = box.call(name, args)
                self.assertEqual(result, {'status': 'error', 'reason': 'read failed or invalid arguments', 'error_code': code, 'tool_call_id': 't1'})
                self.assertEqual(box.execution_log[0]['name'], safe_name)
                self.assertEqual(box.execution_log[0]['args'], safe_args)
                self.assertEqual(box.execution_log[0].get('error_code'), code)

    def test_canonical_bytes_and_natural_errors(self) -> None:
        self.assertEqual(canonical({'z': [True, None, 2.0, 2], 'a': 'é\n'}), '{"a":"\\u00e9\\n","z":[true,null,2.0,2]}')
        for value, error, message in (
            (float('nan'), ValueError, 'Out of range float values are not JSON compliant: nan'),
            (float('inf'), ValueError, 'Out of range float values are not JSON compliant: inf'),
            (frozenset({'a'}), TypeError, 'Object of type frozenset is not JSON serializable'),
        ):
            with self.subTest(value=value), self.assertRaises(error) as raised:
                _ = canonical(value)
            self.assertEqual(str(raised.exception), message)

    def test_window_exception_class_and_message(self) -> None:
        cases: list[tuple["Window | dict[str, str]", type[Exception], str]] = [
            ({'start': WINDOW['start']}, KeyError, "'end'"),
            ({**WINDOW, 'start': 'bad'}, ValueError, "Invalid isoformat string: 'bad'"),
            ({**WINDOW, 'start': '2026-09-22T10:00:00'}, ValueError, 'window must use Pacific ISO offsets'),
            ({**WINDOW, 'start': '2026-09-22T10:00:00+00:00'}, ValueError, 'window must use Pacific ISO offsets'),
            ({'start': WINDOW['end'], 'end': WINDOW['start']}, ValueError, 'window must be ordered and at most seven days'),
            ({**WINDOW, 'end': '2026-09-30T13:00:00-07:00'}, ValueError, 'window must be ordered and at most seven days'),
        ]
        for window, error, message in cases:
            with self.subTest(window=window), self.assertRaises(error) as raised:
                _ = window_bounds(window)
            self.assertEqual(str(raised.exception), message)
        start, end = window_bounds(WINDOW)
        self.assertEqual((start.isoformat(), end.isoformat()), (WINDOW['start'], WINDOW['end']))

    def test_fixture_matching_and_error_entry_bytes(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'posthog_errors.json'
            _ = path.write_text(json.dumps([{'args': ARGS, 'result': {'status': 'error', 'reason': 'unavailable'}, 'source': 'offline', 'recorded': False}]))
            box = FixtureToolbox(directory)
            with patch('investigator.tools.time.monotonic', return_value=100.0):
                result = box.call('posthog_errors', ARGS)
                absent = box.call('posthog_ingestion', ARGS)
                unmatched = box.call('posthog_errors', {'window': {**WINDOW, 'end': '2026-09-22T12:00:00-07:00'}})
            self.assertEqual(list(result), ['status', 'reason', 'source', 'recorded', 'error_code', 'tool_call_id'])
            self.assertEqual(box.execution_log[0]['result_digest'], '146711763d759703f2212348e2bb965131c5b561fc7464c7a690db2f9324ed18')
            self.assertEqual((absent['status'], unmatched['status']), ('not_recorded', 'not_recorded'))
            _ = path.write_text('{')
            self.assertEqual(box.call('posthog_errors', ARGS)['status'], 'error')

    def test_live_credentials_size_budget_and_error_redaction(self) -> None:
        with self.assertRaises(ValueError) as raised:
            _ = LiveToolbox(env={})
        self.assertEqual(str(raised.exception), 'Missing credentials: POSTHOG_API_KEY, SHOPIFY_CLIENT_ID, SHOPIFY_CLIENT_SECRET, SLACK_BOT_TOKEN')
        box = LiveToolbox(env={key: 'synthetic' for key in LiveToolbox.REQUIRED_ENV})
        with patch('investigator.live.read', return_value={'aggregate': 'x' * 32000}):
            result = box.call('posthog_errors', ARGS)
            self.assertEqual(result['status'], 'error')
            self.assertEqual(result.get('error_code'), 'result_too_large')
        with patch('investigator.live.read', side_effect=ValueError('synthetic private provider failure')):
            result = box.call('posthog_errors', ARGS)
        self.assertEqual(result, {'status': 'error', 'reason': 'read failed or invalid arguments', 'error_code': 'ValueError', 'tool_call_id': 't2'})
        self.assertNotIn('private', canonical(box.execution_log))

    def test_result_limit_applies_after_redaction_and_fixtures_remain_unlimited(self) -> None:
        cases: list[tuple[object, str | None]] = [
            ({'scope': 'x' * 31988}, None),  # Exactly 32,000 canonical characters.
            ({'scope': 'x' * 31989}, 'result_too_large'),
            ({'scope': 'fake@example.test ' * 1900}, None),
            ({'scope': 'https://[broken'}, 'invalid_result'),
        ]
        for value, code in cases:
            with self.subTest(code=code):
                box = LimitedResultToolbox(value)
                result = box.call('posthog_errors', ARGS)
                self.assertEqual(result['status'], 'ok' if code is None else 'error')
                self.assertEqual(result.get('error_code'), code)
                self.assertEqual(box.execution_log[0].get('error_code'), code)
                self.assertNotIn('fake@example.test', canonical([result, box.execution_log]))
        with TemporaryDirectory() as directory:
            payload = {'scope': 'x' * 33000}
            path = Path(directory) / 'posthog_errors.json'
            _ = path.write_text(json.dumps([{'args': ARGS, 'result': payload,
                                             'recorded': True, 'source': 'offline'}]))
            box = FixtureToolbox(directory)
            result = box.call('posthog_errors', ARGS)
            self.assertEqual(result['status'], 'ok')
            self.assertEqual(result['scope'], payload['scope'])

    def test_malformed_fixture_native_exception_parity(self) -> None:
        cases: list[tuple[object, type[Exception], str]] = [
            (None, TypeError, "'NoneType' object is not iterable"),
            (7, TypeError, "'int' object is not iterable"),
            ([None], TypeError, "'NoneType' object is not subscriptable"),
            ([{}], KeyError, "'args'"),
            ([{'args': ARGS}], KeyError, "'result'"),
            ([{'args': ARGS, 'result': None}], TypeError, "'NoneType' object is not a mapping"),
            ([{'args': ARGS, 'result': []}], TypeError, "'list' object is not a mapping"),
            ([{'args': ARGS, 'result': {}, 'source': 'offline'}], KeyError, "'recorded'"),
        ]
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'posthog_errors.json'
            box = DirectFixtureToolbox(directory)
            for value, error, message in cases:
                with self.subTest(value=value):
                    _ = path.write_text(json.dumps(value))
                    with self.assertRaises(error) as raised:
                        _ = box.read_result('posthog_errors', {'window': WINDOW})
                    self.assertEqual(str(raised.exception), message)
                    self.assertEqual(box.call('posthog_errors', ARGS)['status'], 'error')
