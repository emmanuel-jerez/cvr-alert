"""Safe read diagnostics and deadline-aware retries through the tool boundary."""
from collections.abc import Mapping
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, override
import unittest
from unittest.mock import patch

from investigator import record
from investigator.budget import DeadlineExceeded
from investigator.packet import build
from investigator.render import render, render_blocks
from investigator.store import Investigations, stored_execution_log
from investigator.tools import BudgetExceeded, FixtureToolbox, LiveToolbox, Toolbox, ToolArguments
from monitor.decode import loads
from golden_support import array_value, object_value
from monitor.http import DETAIL_CODES, DeliveryFailure, ReadFailure
from monitor.offline import no_network
from monitor.store import SQLiteStore
from test_investigator_live_parity import ENV, WINDOW

if TYPE_CHECKING:
    from monitor.narrowing import JSON
    from investigator.agent import RunResult
    from investigator.schema import Answer


ARGS: ToolArguments = {'window': WINDOW}
GOOD: 'JSON' = {'columns': ['title', 'occurrences'], 'results': []}


class ReadFailures(unittest.TestCase):
    @override
    def setUp(self) -> None:
        _ = self.enterContext(no_network())
        _ = self.enterContext(patch('time.monotonic', return_value=100))

    def assert_failure(self, box: Toolbox, result: Mapping[str, object], code: str) -> None:
        self.assertEqual(result['status'], 'error')
        self.assertEqual(result['reason'], 'read failed or invalid arguments')
        self.assertEqual(result.get('error_code'), code)
        self.assertEqual(box.execution_log[-1].get('error_code'), code)

    def test_exception_codes_never_include_provider_messages(self) -> None:
        cases: list[tuple[Exception, str]] = [
            (DeliveryFailure(kind='timeout'), 'timeout'),
            (DeliveryFailure(kind='connection'), 'connection'),
            (DeliveryFailure(kind='http'), 'http'),
            (DeliveryFailure(kind='http', http_status=503), 'http_503'),
            (DeliveryFailure(kind='http', http_status=429), 'http_429'),
            (DeliveryFailure(kind='malformed_response'), 'malformed_response'),
            (DeliveryFailure(kind='posthog_timeout'), 'posthog_timeout'),
            (DeliveryFailure(kind='posthog_concurrency'), 'posthog_concurrency'),
            (ReadFailure('incomplete aggregate read'), 'aggregate_incomplete'),
            (ReadFailure('invalid aggregate shape'), 'aggregate_shape'),
            (ReadFailure('invalid count'), 'count_invalid'),
            (ReadFailure('first-view breakdown requires one Pacific day'), 'breakdown_window'),
            (ReadFailure('error aggregates truncated'), 'errors_truncated'),
            (ReadFailure('incomplete line pagination'), 'line_cursor'),
            (ReadFailure('line pagination limit'), 'line_limit'),
            (ReadFailure('invalid order parameter'), 'order_parameter'),
            (ReadFailure('incomplete order pagination'), 'order_cursor'),
            (ReadFailure('order pagination limit'), 'order_limit'),
            (ReadFailure('order matches truncated'), 'order_matches_truncated'),
            (ReadFailure('invalid order match aggregate'), 'order_match_aggregate'),
            (ReadFailure('monitor history window exceeds 24 hours'), 'monitor_history_window'),
            (ReadFailure('unexpected change subject'), 'change_subject'),
            (ReadFailure('incomplete change pagination'), 'change_cursor'),
            (ReadFailure('change pagination limit'), 'change_limit'),
            (ReadFailure('invalid channel configuration'), 'channel_configuration'),
            (ReadFailure('Slack history unavailable or incomplete'), 'slack_history_incomplete'),
            (ReadFailure('Slack history missing cursor'), 'slack_history_cursor_missing'),
            (ReadFailure('Slack history cursor repeated'), 'slack_history_cursor_repeated'),
            (ReadFailure('Slack history pagination limit'), 'slack_history_limit'),
            (ReadFailure('provider-private'), 'read_failure_other'),
            (DeadlineExceeded('provider-private'), 'deadline'),
            (KeyError('provider-private'), 'KeyError'),
            (TypeError('provider-private'), 'TypeError'),
            (ValueError('invalid isoformat: fake@example.test 12345678901234567890'), 'ValueError'),
            (OverflowError('provider-private'), 'OverflowError'),
            (AttributeError('provider-private'), 'AttributeError'),
            (json.JSONDecodeError('provider-private', 'secret', 0), 'JSONDecodeError'),
            (UnicodeDecodeError('utf8', b'\xff', 0, 1, 'provider-private'), 'UnicodeDecodeError'),
            (RuntimeError('provider-private'), 'other'),
            (type('ProviderValueError', (ValueError,), {})('provider-private'), 'other'),
            # These ValueError messages must not impersonate wrapper failures.
            (ValueError('invalid tool arguments'), 'ValueError'),
            (ValueError('aggregate result exceeds investigator size budget'), 'ValueError'),
        ]
        cases.extend((ReadFailure(message), code) for message, code in DETAIL_CODES.items())
        for error, code in cases:
            with self.subTest(code=code, kind=type(error).__name__):
                def http(url: str, body: Mapping[str, object] | None = None,
                         headers: Mapping[str, str] | None = None, form: bool = False) -> 'JSON':
                    _ = url, body, headers, form
                    raise error
                box = LiveToolbox(env=ENV, http=http, deadline=159)
                result = box.call('posthog_errors', ARGS)
                self.assert_failure(box, result, code)
                encoded = json.dumps([result, box.execution_log])
                for private in ('provider-private', 'fake@example.test', '12345678901234567890', 'secret'):
                    self.assertNotIn(private, encoded)
                self.assertNotIn('retried', result)

    def test_live_result_size_budget(self) -> None:
        def http(url: str, body: Mapping[str, object] | None = None,
                 headers: Mapping[str, str] | None = None, form: bool = False) -> 'JSON':
            _ = url, body, headers, form
            return {'columns': ['title', 'occurrences'], 'results': [['x' * 33000, 1]]}
        box = LiveToolbox(env=ENV, http=http)
        self.assert_failure(box, box.call('posthog_errors', ARGS), 'result_too_large')

    def test_retry_eligibility_and_single_budget_entry(self) -> None:
        cases: list[tuple[Exception, float, bool]] = [
            (DeliveryFailure(kind='timeout'), 160, True),
            (DeliveryFailure(kind='connection'), 160, True),
            (DeliveryFailure(kind='posthog_timeout'), 160, True),
            (DeliveryFailure(kind='posthog_concurrency'), 160, False),
            (DeliveryFailure(kind='http', http_status=429), 160, False),
            (DeliveryFailure(kind='posthog_timeout', http_status=429), 160, False),
            (DeliveryFailure(kind='http', http_status=500), 160, True),
            (DeliveryFailure(kind='http', http_status=599), 160, True),
            (DeliveryFailure(kind='timeout'), 159.999, False),
            (DeliveryFailure(kind='timeout'), 99, False),
            (DeliveryFailure(kind='malformed_response'), 200, False),
            (DeliveryFailure(kind='http', http_status=400), 200, False),
            (DeliveryFailure(kind='http'), 200, False),
            (ReadFailure('incomplete aggregate read'), 200, False),
            (ValueError('provider-private'), 200, False),
        ]
        for error, deadline, retry in cases:
            with self.subTest(error=type(error).__name__, deadline=deadline, retry=retry):
                requests: list[object] = []
                def http(url: str, body: Mapping[str, object] | None = None,
                         headers: Mapping[str, str] | None = None, form: bool = False) -> 'JSON':
                    _ = url, body, headers, form
                    requests.append([url, body, headers, form])
                    if len(requests) == 1:
                        raise error
                    return GOOD
                box = LiveToolbox(env=ENV, http=http, budget=1, deadline=deadline)
                result = box.call('posthog_errors', ARGS)
                self.assertEqual(len(requests), 2 if retry else 0 if deadline < 100 else 1)
                self.assertEqual(len(box.execution_log), 1)
                self.assertEqual(result['status'], 'ok' if retry else 'error')
                if retry:
                    self.assertEqual(requests[0], requests[1])
                    self.assertIs(result.get('retried'), True)
                    self.assertIs(box.execution_log[0].get('retried'), True)
                    self.assertNotIn('error_code', result)
                else:
                    self.assertNotIn('retried', result)
                    self.assertNotIn('retried', box.execution_log[0])
                with self.assertRaises(BudgetExceeded):
                    _ = box.call('posthog_errors', ARGS)

    def test_retry_failure_keeps_second_code_and_stops_after_two_attempts(self) -> None:
        calls: list[str] = []
        def http(url: str, body: Mapping[str, object] | None = None,
                 headers: Mapping[str, str] | None = None, form: bool = False) -> 'JSON':
            _ = url, body, headers, form
            calls.append(url)
            raise DeliveryFailure(kind='timeout' if len(calls) == 1 else 'http', http_status=503)
        box = LiveToolbox(env=ENV, http=http, deadline=200)
        result = box.call('posthog_errors', ARGS)
        self.assert_failure(box, result, 'http_503')
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(box.execution_log), 1)
        self.assertIs(result.get('retried'), True)
        self.assertIs(box.execution_log[0].get('retried'), True)

    def test_retry_checks_remaining_time_after_the_first_failure(self) -> None:
        clock = [100.0]
        calls: list[str] = []
        def http(url: str, body: Mapping[str, object] | None = None,
                 headers: Mapping[str, str] | None = None, form: bool = False) -> 'JSON':
            _ = url, body, headers, form
            calls.append(url)
            clock[0] = 120
            raise DeliveryFailure(kind='timeout')
        with patch('time.monotonic', side_effect=lambda: clock[0]):
            box = LiveToolbox(env=ENV, http=http, deadline=179)
            result = box.call('posthog_errors', ARGS)
        self.assert_failure(box, result, 'timeout')
        self.assertEqual(len(calls), 1)
        self.assertNotIn('retried', result)

    def test_fixture_failures_never_retry(self) -> None:
        with TemporaryDirectory() as tmp:
            _ = (Path(tmp) / 'posthog_errors.json').write_text('[]')
            box = FixtureToolbox(tmp)
            with patch.object(Path, 'read_text', side_effect=DeliveryFailure(kind='timeout')) as read:
                result = box.call('posthog_errors', ARGS)
            self.assertEqual(read.call_count, 1)
            self.assert_failure(box, result, 'timeout')
            self.assertNotIn('retried', result)

    def test_diagnostics_survive_storage_and_stay_out_of_slack(self) -> None:
        def http(url: str, body: Mapping[str, object] | None = None,
                 headers: Mapping[str, str] | None = None, form: bool = False) -> 'JSON':
            _ = url, body, headers, form
            raise DeliveryFailure(kind='posthog_timeout')
        box = LiveToolbox(env=ENV, http=http, deadline=200)
        _ = box.call('posthog_errors', ARGS)
        packet = build('sep22-meta-surge')
        answer: 'Answer' = {'summary': 'The cause remains undetermined.', 'likely': [],
                            'undetermined': [{'question': 'What changed?', 'blocked_by': 'Read unavailable'}],
                            'actions': []}
        old_log = [{k: v for k, v in entry.items() if k not in ('error_code', 'retried')}
                   for entry in box.execution_log]
        reply = render(answer, box.execution_log, packet, {})
        self.assertEqual(reply, render(answer, old_log, packet, {}))
        self.assertEqual(render_blocks(answer, box.execution_log, packet, {}),
                         render_blocks(answer, old_log, packet, {}))
        self.assertNotIn('posthog_timeout', reply)
        store = SQLiteStore()
        self.addCleanup(store.close)
        repo = Investigations(store)
        repo.migrate()
        _ = store.sql('INSERT INTO investigations '
                      + '(incident_id,parent_ts,detector,payload,status,created_at,updated_at) '
                      + "VALUES ('x','1.0','cvr','{}','pending',1,1)")
        row = repo.claim('test')
        if row is None:
            self.fail('synthetic investigation was not claimed')
        result: 'RunResult' = {'answer': answer, 'execution_log': box.execution_log,
                               'transport_meta': {}, 'validation_problems': []}
        self.assertTrue(repo.ready(row['incident_id'], 'test', result, reply))
        saved = repo.get('x')
        if saved is None:
            self.fail('synthetic investigation disappeared')
        self.assertEqual(stored_execution_log(saved), box.execution_log)

    def test_returned_error_codes_are_allowlisted_and_old_fixtures_still_work(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'posthog_errors.json'
            for code, expected in ((None, 'read_failure_other'), ('http_503', 'http_503'),
                                   ('fake@example.test 12345678901234567890', 'read_failure_other')):
                with self.subTest(code=code):
                    result: dict[str, object] = {'status': 'error', 'reason': 'read failed or invalid arguments'}
                    if code is not None:
                        result['error_code'] = code
                    _ = path.write_text(json.dumps([{'args': ARGS, 'result': result,
                                                     'source': 'offline', 'recorded': False}]))
                    box = FixtureToolbox(tmp)
                    returned = box.call('posthog_errors', ARGS)
                    self.assert_failure(box, returned, expected)
                    self.assertNotIn('retried', returned)

    def test_record_drops_retry_state_but_keeps_safe_failure_codes(self) -> None:
        for recovered in (True, False):
            with self.subTest(recovered=recovered), TemporaryDirectory() as tmp:
                requests: list[str] = []
                def http(url: str, body: Mapping[str, object] | None = None,
                         headers: Mapping[str, str] | None = None, form: bool = False) -> 'JSON':
                    _ = body, headers, form
                    requests.append(url)
                    if len(requests) == 1 or not recovered:
                        raise DeliveryFailure(kind='timeout')
                    return GOOD
                box = LiveToolbox(env=ENV, http=http, deadline=200)
                with patch.object(record, 'PACKAGE', Path(tmp)), \
                        patch.object(record, 'LiveToolbox', return_value=box), redirect_stdout(io.StringIO()):
                    self.assertEqual(record.record('sep22-meta-surge', ['posthog_errors']), 0 if recovered else 1)
                self.assertEqual(len(requests), 2)
                self.assertIs(box.execution_log[0].get('retried'), True)
                saved = object_value(array_value(loads(
                    (Path(tmp) / 'fixtures/sep22-meta-surge/posthog_errors.json').read_text()))[0])
                result = object_value(saved['result'])
                self.assertEqual(result['status'], 'ok' if recovered else 'error')
                self.assertNotIn('retried', result)
                self.assertNotIn('tool_call_id', result)
                self.assertEqual(result.get('error_code'), None if recovered else 'timeout')
