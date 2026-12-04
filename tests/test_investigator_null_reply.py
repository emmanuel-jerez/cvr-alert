"""A missing stored fallback never becomes a Slack write or new uncertainty."""
import os
from typing import TYPE_CHECKING, override
import unittest
from unittest.mock import patch

from investigator.runtime import deliver
from investigator.store import Investigations
from monitor.offline import no_network
from test_investigator_delivery_parity import DeliveryNotifier
from test_investigator_runtime import ClockStore, ENV, answer, required, seed

if TYPE_CHECKING:
    from investigator.agent import RunResult


class NullReplyTests(unittest.TestCase):
    @override
    def __init__(self, methodName: str = 'runTest') -> None:
        super().__init__(methodName)
        self.store: ClockStore
        self.repo: Investigations
        self.notifier: DeliveryNotifier

    @override
    def setUp(self) -> None:
        guard = no_network()
        guard.__enter__()
        self.addCleanup(guard.__exit__, None, None, None)
        env = patch.dict(os.environ, ENV, clear=True)
        env.__enter__()
        self.addCleanup(env.__exit__, None, None, None)
        self.store = ClockStore()
        self.addCleanup(self.store.close)
        self.repo = Investigations(self.store)
        self.repo.migrate()
        self.repo.activate_and_admit()
        self.store.now += 2
        seed(self.store)
        self.repo.activate_and_admit()
        row = required(self.repo.claim('analysis'))
        result: 'RunResult' = {
            'answer': answer(), 'execution_log': [], 'transport_meta': {},
            'validation_problems': [],
        }
        self.assertTrue(self.repo.ready(row['incident_id'], 'analysis', result, 'Original reply.'))
        # NULL answer forces the real decoder failure and stored-text fallback.
        _ = self.store.sql('UPDATE investigations SET answer=NULL,reply=NULL')
        self.notifier = DeliveryNotifier()
        self.notifier.calls = []

    def test_null_fallback_skips_send_and_preserves_retry_and_reconciliation(self) -> None:
        ident = 'live:strict:strict-001'
        for ambiguous in (False, True):
            with self.subTest(ambiguous=ambiguous):
                _ = self.store.sql('UPDATE investigations SET status=?,ambiguous=?,claim=NULL,' +
                                  'claim_until=0,next_attempt=0,delivery_attempts=0',
                                  ('delivering' if ambiguous else 'ready', int(ambiguous)))
                row = required(self.repo.claim('delivery', delivery=True))
                self.notifier.calls = []
                with self.assertLogs('investigator.runtime', level='ERROR') as logs:
                    deliver(self.repo, row, 'delivery', self.notifier, float('inf'))
                self.assertEqual(logs.output, [
                    'ERROR:investigator.runtime:Investigation blocks failed: TypeError'])
                if ambiguous:
                    self.assertEqual(len(self.notifier.calls), 1)
                    self.assertEqual(self.notifier.calls[0][0], 'lookup')
                else:
                    self.assertEqual(self.notifier.calls, [])
                saved = required(self.repo.get(ident))
                self.assertEqual((saved['status'], saved['error_code'], saved['ambiguous']),
                                 ('delivering', 'delivery_uncertain', 1) if ambiguous else
                                 ('ready', 'delivery_failed', 0))
                self.assertIsNone(saved['claim'])
                self.assertEqual(saved['claim_until'], 0)
                self.assertEqual(saved['next_attempt'], self.store.now + 300)
                self.assertEqual(saved['delivery_attempts'], 1)
                for field in ('payload', 'answer', 'execution_log', 'transport_meta', 'reply', 'reply_ts'):
                    self.assertEqual(saved[field], row[field])
                self.assertIsNone(self.repo.claim('early', delivery=True))
                self.store.now += 300
                retry = required(self.repo.claim('retry', delivery=True))
                self.assertEqual(retry['delivery_attempts'], 2)
                with self.assertLogs('investigator.runtime', level='ERROR'):
                    deliver(self.repo, retry, 'retry', self.notifier, float('inf'))
                saved = required(self.repo.get(ident))
                self.assertEqual(saved['next_attempt'], self.store.now + 600)
                self.assertFalse(any(call[0] == 'send' for call in self.notifier.calls))

    def test_null_fallback_does_not_block_reconciling_an_accepted_reply(self) -> None:
        _ = self.store.sql("UPDATE investigations SET status='delivering',ambiguous=1")
        row = required(self.repo.claim('delivery', delivery=True))
        self.notifier.lookup_result = '123.2'
        deliver(self.repo, row, 'delivery', self.notifier, float('inf'))
        saved = required(self.repo.get(row['incident_id']))
        self.assertEqual((saved['status'], saved['reply_ts'], saved['ambiguous']), ('sent', '123.2', 0))
        self.assertIsNone(saved['reply'])
        self.assertEqual(len(self.notifier.calls), 1)
        self.assertEqual(self.notifier.calls[0][0], 'lookup')

    def test_stale_null_fallback_keeps_existing_terminal_state(self) -> None:
        ident = 'live:strict:strict-001'
        for ambiguous in (False, True):
            with self.subTest(ambiguous=ambiguous):
                _ = self.store.sql('UPDATE investigations SET status=?,ambiguous=?,claim=NULL,' +
                                  'claim_until=0,next_attempt=0',
                                  ('delivering' if ambiguous else 'ready', int(ambiguous)))
                self.store.now = float(required(self.repo.get(ident))['parent_ts']) + 21600.000001
                row = required(self.repo.claim('delivery', delivery=True))
                self.notifier.calls = []
                with self.assertLogs('investigator.runtime', level='ERROR'):
                    deliver(self.repo, row, 'delivery', self.notifier, float('inf'))
                saved = required(self.repo.get(ident))
                self.assertEqual((saved['status'], saved['error_code'], saved['ambiguous']),
                                 ('failed', 'stale', 0))
                self.assertIsNone(saved['claim'])
                self.assertFalse(any(call[0] == 'send' for call in self.notifier.calls))
