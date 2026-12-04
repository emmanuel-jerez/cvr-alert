"""Stored JSON and strict thread-read parity captured before step 5.7."""
from collections.abc import Generator, Mapping
from typing import TYPE_CHECKING, LiteralString, override
import os
from contextlib import contextmanager
import unittest
from unittest.mock import patch

from investigator.runtime import InvestigatorSlack, deliver, run
from investigator.store import Investigations
from monitor.http import DeliveryFailure
from monitor.offline import no_network
from monitor.slack import DryRunNotifier
from monitor.store import SQLiteStore

if TYPE_CHECKING:
    from investigator.agent import RunResult
    from monitor.narrowing import JSON

ENV = {'MONITOR_MODE': 'live', 'VERCEL_ENV': 'production',
       'MONITOR_POSTING_ENABLED': 'true', 'INVESTIGATOR_POSTING_ENABLED': 'true'}
IDENT = 'live:strict:strict-001'
PAYLOAD = ('{"incident_id":"live:strict:strict-001","detector":"measurement",'
           '"time":1790712300,"action":"initial","mode":"strict","severity":"P1",'
           '"values":{"state":"alert","reasons":["capture_unavailable_read"]},"context":{}}')


class FixedStore(SQLiteStore):
    @property
    @override
    def clock(self) -> LiteralString:
        return '1790712302.0'


class OfflineNotifier(DryRunNotifier):
    deadline: float = float('inf')


class RuntimeBoundaryParityTests(unittest.TestCase):
    @contextmanager
    def fixture(self) -> Generator[tuple[FixedStore, Investigations], None, None]:
        with no_network(), patch.dict(os.environ, ENV, clear=True):
            store = FixedStore()
            self.addCleanup(store.close)
            repo = Investigations(store)
            repo.migrate()
            repo.activate_and_admit()
            # The durable activation cutoff precedes the synthetic parent message.
            _ = store.sql('UPDATE investigator_activation SET activated_at=1790712300')
            _ = store.sql('INSERT INTO notifications ' +
                               '(dedupe_key,incident_id,action,seq,payload,status,message_ts) ' +
                               "VALUES (?,?, 'initial',1,?,'sent','1790712301.000000')",
                               ('key', IDENT, PAYLOAD))

            yield store, repo

    def ready(self, repo: Investigations) -> None:
        repo.activate_and_admit()
        row = repo.claim('analysis')
        if row is None:
            self.fail('synthetic incident was not admitted')
        result: "RunResult" = {
            'answer': {'summary': 'The cause remains undetermined.', 'likely': [],
                       'undetermined': [{'question': 'What changed?', 'blocked_by': 'Unavailable history'}],
                       'actions': []},
            'execution_log': [], 'transport_meta': {}, 'validation_problems': [],
        }
        self.assertTrue(repo.ready(IDENT, 'analysis', result, 'Stored fallback reply.'))

    def test_malformed_json_columns_keep_fallback_and_error_class(self) -> None:
        with self.fixture() as (store, repo):
            cases: tuple[tuple[LiteralString, str | None, str], ...] = (
                ('answer', None, 'TypeError'), ('answer', '{', 'JSONDecodeError'),
                ('answer', 'null', 'ValueError'), ('answer', '[]', 'ValueError'),
                ('execution_log', None, 'TypeError'), ('execution_log', '{', 'JSONDecodeError'),
                ('execution_log', 'null', 'TypeError'), ('execution_log', '[null]', 'TypeError'),
                ('payload', '{', 'JSONDecodeError'), ('payload', 'null', 'TypeError'),
                ('payload', '{}', 'KeyError'), ('payload', '[]', 'TypeError'),
                ('transport_meta', None, 'TypeError'), ('transport_meta', '{', 'JSONDecodeError'),
                ('transport_meta', 'null', 'AttributeError'), ('transport_meta', '[]', 'AttributeError'),
            )
            self.ready(repo)
            original = repo.get(IDENT)
            if original is None:
                self.fail('ready incident disappeared')
            for field, value, error_class in cases:
                with self.subTest(field=field, value=value):
                    _ = store.sql("UPDATE investigations SET status='ready',claim=NULL,claim_until=0," +
                                       'ambiguous=0,answer=?,execution_log=?,payload=?,transport_meta=?',
                                       (original['answer'], original['execution_log'], original['payload'],
                                        original['transport_meta']))
                    _ = store.sql('UPDATE investigations SET ' + field + '=?', (value,))
                    row = repo.claim('delivery', delivery=True)
                    if row is None:
                        self.fail('ready delivery was not claimed')
                    notifier = OfflineNotifier()
                    with self.assertLogs('investigator.runtime', level='ERROR') as caught:
                        deliver(repo, row, 'delivery', notifier, float('inf'))
                    self.assertEqual(caught.output, [f'ERROR:investigator.runtime:Investigation blocks failed: {error_class}'])
                    self.assertEqual(len(notifier.messages), 1)
                    self.assertEqual(notifier.messages[0]['text'], 'Stored fallback reply.')
                    self.assertIsNone(notifier.messages[0]['blocks'])
                    saved = repo.get(IDENT)
                    if saved is None:
                        self.fail('sent incident disappeared')
                    self.assertEqual(saved['status'], 'sent')
                    self.assertEqual(saved[field], value)

    def test_admission_keeps_partial_intents_and_analysis_failure(self) -> None:
        with self.fixture() as (store, repo):
            partial = '{"incident_id":"live:strict:strict-001","detector":"measurement","extra":1}'
            _ = store.sql('UPDATE notifications SET payload=?', (partial,))
            repo.activate_and_admit()
            row = repo.get(IDENT)
            if row is None:
                self.fail('partial intent was not admitted')
            self.assertEqual(row['status'], 'pending')
            self.assertEqual(row['payload'], '{"detector":"measurement","extra":1,"incident_id":"live:strict:strict-001"}')
            # Packet construction fails before providers or Slack can be instantiated.
            self.assertEqual(run(store=store, notifier=OfflineNotifier()), {'state': 'processed'})
            saved = repo.get(IDENT)
            if saved is None:
                self.fail('failed analysis disappeared')
            self.assertEqual((saved['status'], saved['analysis_attempts'], saved['error_code']),
                             ('pending', 1, 'analysis_failed'))


class SlackBoundaryParityTests(unittest.TestCase):
    def test_strict_replies_keep_native_failures_and_complete_page_identity(self) -> None:
        cases: tuple[tuple['JSON', type[Exception] | None, str], ...] = (
            ({'ok': True, 'messages': [], 'response_metadata': {'next_cursor': ''}, 'extra': 1}, None, ''),
            ({'ok': True, 'messages': [{'ts': '123.1', 'extra': 1}]}, None, ''),
            ({'ok': True, 'messages': [None]}, DeliveryFailure, 'delivery failed'),
            ({'ok': True, 'messages': [{'ts': True}]}, DeliveryFailure, 'delivery failed'),
            ({'ok': True, 'messages': [{'ts': 'bad'}]}, DeliveryFailure, 'delivery failed'),
            ({'ok': True, 'messages': [], 'response_metadata': None}, DeliveryFailure, 'delivery failed'),
            ({'ok': True, 'messages': [], 'response_metadata': {'next_cursor': 1}}, DeliveryFailure, 'delivery failed'),
            ({'ok': True, 'messages': [], 'has_more': True}, DeliveryFailure, 'delivery failed'),
            (None, AttributeError, "'NoneType' object has no attribute 'get'"),
            ([], AttributeError, "'list' object has no attribute 'get'"),
        )
        for response, error_type, message in cases:
            def http(url: str, body: Mapping[str, object], headers: Mapping[str, str],
                     *, form: bool = False) -> 'JSON':
                _ = url, body, headers, form
                return response
            with self.subTest(response=response), no_network(), patch.dict(os.environ, ENV, clear=True):
                slack = InvestigatorSlack('synthetic', http)
                if error_type is None:
                    self.assertIs(slack.call('conversations.replies', {}), response)
                else:
                    with self.assertRaises(error_type) as caught:
                        _ = slack.call('conversations.replies', {})
                    self.assertIs(type(caught.exception), error_type)
                    self.assertEqual(str(caught.exception), message)
