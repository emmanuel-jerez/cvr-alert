"""Persistence and scheduling failure tests, with the network blocked."""
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from typing import TYPE_CHECKING, NotRequired, Protocol, TypeGuard, TypedDict, override
from unittest.mock import patch
from urllib.request import Request
from monitor.offline import no_network
from monitor.routing import TECH_CONTACT
from monitor.store import SQLiteStore, Conflict
from monitor.runner import configured, initial, run as runner_run, Services, schedule
from monitor.core.detectors import Calibration, Measurement, SourceHealth
from monitor.core.incidents import Incidents
from monitor.core.checkpoint_types import CalibrationState as TestCalibrationState
from monitor.core.timegrid import PT
from monitor.dryrun import service as dryrun_service, instant, execute, NAMES
from monitor.outbox import drain
from monitor.ports import AggregateSource
from monitor.formatting import format_message
from monitor.http import DeliveryFailure, ReadFailureEntry
from monitor.sources import Snapshot
from monitor.fixtures import FixtureSource
from monitor.slack import DryRunNotifier
from monitor.watchdog import Heartbeat, SimulatedWatchdog
from monitor.decode import convert, loads
from monitor.narrowing import is_object


if TYPE_CHECKING:
    from monitor.runner import CheckRecord, RunResult
    from monitor.narrowing import JSON
    from monitor.formatting import FormattingContext, FormattingValues, FormattingHealth
    from monitor.core.incidents import Breach


class CachedSnapshot(TypedDict):
    health: dict[str, int | float] | None
    hourly: dict[str, int | float] | None
    ingestion: dict[str, int | float] | None
    source: SourceHealth | None
    capture_available: bool
    reconstructed: bool
    read_failures: list[ReadFailureEntry]
    failed_reads: list[str]


class TestCheckpoint(TypedDict):
    version: int
    measurement: object
    calibration: TestCalibrationState
    incidents: object
    last_midnight: str | None
    seq: int


class TestIntent(TypedDict):
    key: NotRequired[str]
    incident_id: NotRequired[str]
    action: NotRequired[str]  # Malformed-intent tests deliberately remove this key.
    seq: NotRequired[int]
    state: NotRequired[str]
    time: int | float
    detector: str
    severity: NotRequired[str | None]
    mode: NotRequired[str]
    late: NotRequired[object]
    values: "FormattingValues"
    context: NotRequired["FormattingContext"]
    previous: NotRequired["Breach | FormattingValues | None"]
    incident_start: NotRequired[int | float | None]


def is_calibration_state(value: object) -> TypeGuard[TestCalibrationState]:
    _ = convert(value, TestCalibrationState, error=lambda error: AssertionError(str(error)))
    return True


def calibration_state(value: object) -> TestCalibrationState:
    if is_calibration_state(value):return value
    raise AssertionError('expected calibration state')


def is_checkpoint(value: object) -> TypeGuard[TestCheckpoint]:
    # Validate without replacing or dropping fields from the checkpoint under test.
    _ = convert(value, TestCheckpoint, error=lambda error: AssertionError(str(error)))
    return True


def checkpoint(value: object) -> TestCheckpoint:
    if is_checkpoint(value):
        return value
    raise AssertionError('expected checkpoint')


def object_record(value: "JSON") -> "dict[str, JSON]":
    if is_object(value):
        return value
    raise AssertionError('expected JSON object')


def checks(value: "RunResult") -> "list[CheckRecord]":
    if value['state'] == 'committed':
        return value['checks']
    raise AssertionError(f"expected checks, got {value['state']}")


@dataclass
class RuntimeFixture:
    services: Services
    store: SQLiteStore
    source: FixtureSource
    notifier: DryRunNotifier
    watchdog: SimulatedWatchdog

    @property
    def namespace(self) -> str:
        return self.services.namespace

    @namespace.setter
    def namespace(self, value: str) -> None:
        self.services.namespace = value


@contextmanager
def service(source: FixtureSource | None = None, *, phi: float | None = None) -> Generator[RuntimeFixture]:
    fixture = source if source is not None else FixtureSource()
    with dryrun_service(fixture, phi=phi) as services:
        store, notifier, watchdog = services.store, services.notifier, services.watchdog
        if not isinstance(store, SQLiteStore) or not isinstance(notifier, DryRunNotifier) or not isinstance(watchdog, SimulatedWatchdog):
            raise AssertionError('expected offline runtime fixtures')
        yield RuntimeFixture(services, store, fixture, notifier, watchdog)


def run(tick: int, fixture: RuntimeFixture, *, started: float | None = None) -> "RunResult":
    return runner_run(tick, fixture.services, started=started)


class MessageSend(Protocol):
    def __call__(self, key: str, text: str, parent: str | None = None,
                 blocks: Sequence[Mapping[str, object]] | None = None, *, broadcast: bool = False) -> str: ...


class MessageSender(Protocol):
    def send(self, key: str, text: str, parent: str | None = None,
             blocks: Sequence[Mapping[str, object]] | None = None, *, broadcast: bool = False) -> str: ...


class Offline(unittest.TestCase):
    @override
    def setUp(self) -> None:
        guard=no_network();_ = guard.__enter__();self.addCleanup(guard.__exit__,None,None,None)


def fixture_health() -> "FormattingHealth":
    # Keep the same fixture values and insertion order as healthy().
    from monitor.fixtures import healthy
    value: object = healthy()
    if is_object(value) and is_numeric_health(value):
        return value
    raise AssertionError('expected numeric fixture health')


def is_numeric_health(value: Mapping[str, object]) -> TypeGuard["FormattingHealth"]:
    return all(isinstance(number, (int, float)) for number in value.values())


def entry(seq: int = 1, action: str = 'initial', late: bool = False, detector: str = 'measurement') -> TestIntent:
    return {'key':f'test:{action}:{seq}','incident_id':'test','action':action,'seq':seq,'time':instant('2026-09-24T12:00:00'),
            'detector':detector,'severity':'P1','mode':'strict','late':late,'state':'alert',
            'values':{'state':'alert','reasons':['pageview_loss_availability_check']},
            'context':{'health':fixture_health(),'measurement':{'state':'alert','reasons':['pageview_loss_availability_check']}}}


def save(s: RuntimeFixture, intents: Iterable[Mapping[str, object]], live: bool = False) -> None:
    holder='seed';assert s.store.acquire(holder)
    version,_tick,state=s.store.load(s.namespace)
    s.store.commit(s.namespace,holder,version,1,checkpoint(state or initial('strict')),intents,[],live)
    s.store.release(holder)


class StorageTests(Offline):
    def test_lease_two_connections_cas_atomic_rollback_and_expiry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path=str(Path(tmp)/'db');a=SQLiteStore(path);b=SQLiteStore(path)
            try:
                self.assertTrue(a.acquire('a'));self.assertFalse(b.acquire('b'))
                self.assertTrue(a.renew('a'));self.assertFalse(b.renew('b'))
                a.commit('x','a',0,1,checkpoint(initial('strict')),[entry()],[])
                with self.assertRaises(Conflict):a.commit('x','a',0,2,checkpoint(initial('strict')),[entry(2)],[])
                self.assertEqual(len(a.rows()),1);self.assertEqual(a.load('x')[1],1)
                _ = a.sql('UPDATE monitor_lease SET expires_at=0')
                self.assertTrue(b.acquire('b'))
                with self.assertRaises(Conflict):a.commit('x','a',1,3,checkpoint(initial('strict')),[entry(3)],[])
                b.commit('x','b',1,3,checkpoint(initial('strict')),[],[])
                self.assertEqual(a.load('x')[0],2)
                a.release('a');self.assertFalse(a.acquire('c'))
            finally:a.close();b.close()

    def test_outbox_constraint_failure_rolls_back_checkpoint(self) -> None:
        with service() as s:
            self.assertTrue(s.store.acquire('seed'))
            bad: dict[str, object]=dict(entry());_ = bad.pop('action')
            with self.assertRaises(KeyError):s.store.commit(s.namespace,'seed',0,1,checkpoint(initial('strict')),[bad],[])
            self.assertEqual(s.store.load(s.namespace),(0,None,None))

    def test_namespaces_never_promote_dry_rows(self) -> None:
        with service() as s:
            save(s,[entry()]);self.assertEqual(len(s.store.rows()),1);self.assertEqual(s.store.rows(True),[])
            drain(s.store,s.notifier,s.watchdog,10000,live=True)
            self.assertEqual(s.notifier.messages,[])

    def test_network_ports_are_outside_transactions(self) -> None:
        source=FixtureSource()
        with service(source) as s:
            store=s.services.store;notifier=s.services.notifier
            if not isinstance(store,SQLiteStore) or not isinstance(notifier,DryRunNotifier):
                raise TypeError('expected SQLiteStore and DryRunNotifier')
            connection=store.connection
            if not isinstance(connection,sqlite3.Connection):self.fail('expected SQLite connection')
            def wrap_snapshot(port: AggregateSource) -> Callable[[int, bool], Snapshot]:
                original=port.snapshot
                def snapshot(tick: int, hourly: bool = False) -> Snapshot:
                    self.assertFalse(connection.in_transaction);return original(tick,hourly)
                return snapshot
            def wrap_delivery(port: MessageSender) -> MessageSend:
                send=port.send
                def deliver(key: str, text: str, parent: str | None = None,
                            blocks: Sequence[Mapping[str, object]] | None = None, *, broadcast: bool = False) -> str:
                    self.assertFalse(connection.in_transaction);return send(key,text,parent=parent,blocks=blocks,broadcast=broadcast)
                return deliver
            _ = self.enterContext(patch.object(source,'snapshot',wrap_snapshot(source)))
            _ = self.enterContext(patch.object(notifier,'send',wrap_delivery(notifier)))
            source.change={'eg_orders_60m':0}
            _ = run(instant('2026-09-24T12:00:00'),s)
            self.assertEqual(len(s.notifier.messages),1)

    def test_aggregate_cache_is_versioned(self) -> None:
        with service() as s:
            s.store.cache_put(1,'health','v1',{'cohort':2})
            self.assertEqual(s.store.cache_get(1,'health','v1'),{'cohort':2})
            self.assertIsNone(s.store.cache_get(1,'health','v2'))


class OutboxTests(Offline):
    def fixture_key(self, value: TestIntent) -> str:
        if 'key' not in value:
            self.fail('expected fixture notification key')
        return value['key']

    def test_blocks_are_sent_for_initial_and_threaded_update(self) -> None:
        from monitor.formatting import format_blocks
        with service() as s:
            values = [entry(), entry(2, 'thread_update')]
            save(s, values)
            drain(s.store, s.notifier, s.watchdog, 1000)
            for value, message in zip(values, s.notifier.messages):
                self.assertEqual(message['text'], format_message(value))
                self.assertEqual(message['blocks'], format_blocks(value))
            self.assertEqual(len(s.notifier.messages), 2)

    def test_loud_replies_even_when_delayed_broadcast_but_late_initials_do_not(self) -> None:
        with service() as s:
            initial=entry();initial['values']={'reasons':['source_unavailable']}
            escalation=entry(2,'escalation');escalation['values']={'reasons':['capture_below_floor'],'capture':0,'orders_3h':20,'matched_orders_3h':0}
            attach=entry(3,'attach',detector='cvr');attach['severity']='P2'
            attach['values']={'direction':'low','cohort':4000,'converted':84,'p0':.036}
            escalation['late']=True
            attach['late']=True
            high=entry(4,'attach',detector='cvr');high['severity']='P2'
            high['values']={'direction':'high','cohort':2244,'converted':124,'p0':.0352}
            late=entry(6,late=True)
            late['values']={'reasons':['source_unavailable']}
            entries=[initial,escalation,attach,high,entry(5,'thread_update'),late]
            save(s,entries)
            drain(s.store,s.notifier,s.watchdog,1000)
            self.assertEqual(len(s.notifier.messages),6)
            self.assertEqual([m.get('broadcast',False) for m in s.notifier.messages],
                             [False,True,True,False,False,False])
            self.assertEqual([m['text'].count('<!here>') for m in s.notifier.messages],
                             [1,1,1,0,0,0])
            self.assertIsNone(s.notifier.messages[0]['parent'])
            for message in s.notifier.messages[1:]:
                self.assertEqual(message['parent'],s.notifier.messages[0]['ts'])
            for index in (1,2):
                self.assertTrue(s.notifier.messages[index]['text'].startswith('🚨 ACTION NEEDED:'))
                self.assertIn(' · delayed, checked ',s.notifier.messages[index]['text'])

    def test_lost_broadcast_response_reconciles_without_reposting(self) -> None:
        from monitor.slack import Slack
        with service() as s,patch('monitor.slack.enabled',return_value=True):
            initial=entry();initial['values']={'reasons':['capture_below_floor']};initial['severity']='P2'
            escalation=entry(2,'escalation');escalation['values']={'reasons':['capture_below_floor'],'capture':0,'orders_3h':20,'matched_orders_3h':0}
            calls: list[tuple[str,Mapping[str,object]]]=[]
            def http(url: str,body: Mapping[str,object],headers: Mapping[str,str],form: bool=False) -> "JSON":
                _ = headers
                calls.append((url,body))
                if url.endswith('chat.postMessage'):
                    self.assertFalse(form)
                    if body.get('thread_ts'):
                        self.assertIs(body['reply_broadcast'],True)
                        raise DeliveryFailure(True)
                    self.assertNotIn('reply_broadcast',body)
                    return {'ok':True,'ts':'1.0'}
                self.assertTrue(url.endswith('conversations.replies'))
                self.assertTrue(form)
                self.assertEqual(body['ts'],'1.0')
                return {'ok':True,'messages':[{'ts':'1.1','thread_ts':'1.0','subtype':'thread_broadcast',
                    'metadata':{'event_payload':{'dedupe_key':self.fixture_key(escalation)}}}]}
            notifier=Slack('fixture',http)
            save(s,[initial,escalation])
            drain(s.store,notifier,s.watchdog,1000)
            self.assertEqual([r['status'] for r in s.store.rows()],['sent','pending'])
            self.assertEqual(s.store.rows()[1]['ambiguous'],1)
            drain(s.store,notifier,s.watchdog,1300)
            self.assertEqual([r['status'] for r in s.store.rows()],['sent','sent'])
            self.assertEqual(s.store.rows()[1]['message_ts'],'1.1')
            self.assertEqual([url.rsplit('/',1)[-1] for url,_ in calls],
                             ['chat.postMessage','chat.postMessage','conversations.replies'])

    def test_block_failure_delivers_text_and_logs_only_class(self) -> None:
        with service() as s:
            save(s, [entry()])
            with patch('monitor.outbox.format_blocks', side_effect=RuntimeError('private body')), \
                    self.assertLogs('monitor.outbox', level='ERROR') as logs:
                drain(s.store, s.notifier, s.watchdog, 1000)
            self.assertEqual(s.store.rows()[0]['status'], 'sent')
            self.assertEqual(s.notifier.messages[0]['text'], format_message(entry()))
            self.assertIsNone(s.notifier.messages[0]['blocks'])
            self.assertEqual(logs.output, ['ERROR:monitor.outbox:Notification blocks failed: RuntimeError'])
            self.assertTrue(all(record.exc_info is None for record in logs.records))

    def test_parent_before_reply_and_parent_persisted(self) -> None:
        with service() as s:
            save(s,[entry(),entry(2,'thread_update')]);s.notifier.fail=True
            drain(s.store,s.notifier,s.watchdog,1000)
            self.assertEqual([r['attempts'] for r in s.store.rows()],[1,0])
            s.notifier.fail=False;drain(s.store,s.notifier,s.watchdog,1300)
            self.assertEqual(len(s.notifier.messages),2)
            self.assertEqual(s.notifier.messages[1]['parent'],s.notifier.messages[0]['ts'])
            self.assertEqual(s.store.rows()[1]['parent_ts'],s.notifier.messages[0]['ts'])

    def test_crash_after_remote_accept_before_ack_reconciles(self) -> None:
        with service() as s:
            save(s,[entry()]);self.assertTrue(s.store.claim(self.fixture_key(entry()),'dead',1000))
            _ = s.notifier.send(self.fixture_key(entry()),'accepted')
            drain(s.store,s.notifier,s.watchdog,1100);self.assertEqual(len(s.notifier.messages),1)
            drain(s.store,s.notifier,s.watchdog,1121)
            self.assertEqual(len(s.notifier.messages),1);self.assertEqual(s.store.rows()[0]['status'],'sent')

    def test_failed_lookup_never_resends_ambiguous_message(self) -> None:
        with service() as s:
            save(s,[entry()]);s.notifier.lose_response=True
            drain(s.store,s.notifier,s.watchdog,1000)
            with patch.object(s.notifier,'lookup',side_effect=DeliveryFailure(False)):
                drain(s.store,s.notifier,s.watchdog,1300)
            self.assertEqual(len(s.notifier.messages),1);self.assertEqual(s.store.rows()[0]['ambiguous'],1)
            drain(s.store,s.notifier,s.watchdog,1600)
            self.assertEqual(s.store.rows()[0]['status'],'sent');self.assertEqual(len(s.notifier.messages),1)

    def test_late_events_only_thread_or_remain_recorded(self) -> None:
        with service() as s:
            save(s,[entry(late=True)])
            drain(s.store,s.notifier,s.watchdog,1000)
            self.assertEqual(s.notifier.messages,[])
            save(s,[entry(2)])
            drain(s.store,s.notifier,s.watchdog,1001);drain(s.store,s.notifier,s.watchdog,1002)
            self.assertEqual(len(s.notifier.messages),2)
            self.assertIsNone(s.notifier.messages[0]['parent'])
            self.assertEqual(s.notifier.messages[1]['parent'],s.notifier.messages[0]['ts'])
            self.assertIn('Delayed alert about the 2026-09-24 12pm PT check',s.notifier.messages[1]['text'])

    def test_initial_aged_during_delivery_uses_delayed_copy_under_a_fresh_parent(self) -> None:
        with service() as s:
            t=instant('2026-09-24T12:00:00')
            old=entry(detector='order_outage')
            old['values']={'cart_people_60m':45,'orders_60m':0}
            save(s,[old])
            original_payload=s.store.rows()[0]['payload']
            self.assertIs(old.get('late'),False)
            s.notifier.fail=True
            drain(s.store,s.notifier,s.watchdog,t)
            self.assertEqual(s.store.rows()[0]['attempts'],1)
            drain(s.store,s.notifier,s.watchdog,t+7201)
            self.assertEqual(s.notifier.messages,[])
            self.assertEqual(s.store.rows()[0]['attempts'],1)
            fresh=entry(2,detector='order_outage')
            fresh['time']=t+7500
            fresh['values']={'cart_people_60m':45,'orders_60m':0}
            save(s,[fresh])
            payloads=[row['payload'] for row in s.store.rows()]
            s.notifier.fail=False
            drain(s.store,s.notifier,s.watchdog,t+7500)
            drain(s.store,s.notifier,s.watchdog,t+7501)
            self.assertEqual(len(s.notifier.messages),2)
            parent,thread=s.notifier.messages
            self.assertIsNone(parent['parent'])
            self.assertEqual(thread['parent'],parent['ts'])
            self.assertEqual(sum(message['text'].count('<!here>') for message in s.notifier.messages),1)
            self.assertNotIn('<!here>',thread['text'])
            self.assertNotIn('<!here>',json.dumps(thread['blocks']))
            self.assertFalse(thread.get('broadcast',False))
            self.assertIn('_Delayed alert about the 2026-09-24 12pm PT check_',thread['text'])
            self.assertIn('_Delayed alert about the 2026-09-24 12pm PT check_',json.dumps(thread['blocks']))
            self.assertEqual([row['payload'] for row in s.store.rows()],payloads)
            self.assertEqual(s.store.rows()[0]['payload'],original_payload)
            self.assertIs(old.get('late'),False)
            self.assertEqual([row['status'] for row in s.store.rows()],['sent','sent'])

    def test_failure_span_uses_actual_failed_attempts(self) -> None:
        with service() as s:
            save(s,[entry()]);s.notifier.fail=True
            for t in (1000,1300,1600):drain(s.store,s.notifier,s.watchdog,t)
            _ = s.store.sql('UPDATE dry_notifications SET next_attempt=9999')
            drain(s.store,s.notifier,s.watchdog,2000);self.assertFalse(s.watchdog.alerts)
            _ = s.store.sql('UPDATE dry_notifications SET next_attempt=0')
            drain(s.store,s.notifier,s.watchdog,2000);self.assertTrue(s.watchdog.alerts)

    def test_abandoned_notifications_stop_fail_signals_after_retry_grace(self) -> None:
        for action in ('initial','thread_update'):
            with self.subTest(action=action), service() as s:
                value=entry(action=action);value['time']=1000
                save(s,[value]);s.notifier.fail=False
                _ = s.store.sql('UPDATE dry_notifications SET attempts=3,first_failed=1000,last_failed=1900,next_attempt=9100')
                # Both the late initial and the parentless update wait without attempts.
                drain(s.store,s.notifier,s.watchdog,10000)
                self.assertEqual(s.watchdog.signals,[('fail',10000)])
                s.watchdog.signals.clear()
                drain(s.store,s.notifier,s.watchdog,10000,clock=lambda:10001)
                self.assertEqual(s.watchdog.signals,[])
                self.assertEqual(s.notifier.messages,[])
                self.assertEqual(s.store.rows()[0]['attempts'],3)

    def test_active_delivery_retries_signal_failure_including_long_retry_after(self) -> None:
        for retry_after, times, next_attempt in ((0,(1000,1300,1600,1900),2200),
                                                 (7200,(1000,8200,15400),22600)):
            with self.subTest(retry_after=retry_after), service() as s:
                value=entry();value['time']=1000
                save(s,[value])
                # A delivered parent keeps the initial eligible for retries even after LATE.
                parent=entry(2);parent['time']=1000
                save(s,[parent])
                _ = s.store.sql("UPDATE dry_notifications SET status='sent',message_ts='1.0' WHERE seq=2")
                with patch.object(s.notifier,'send',side_effect=DeliveryFailure(False,retry_after)):
                    for at in times:drain(s.store,s.notifier,s.watchdog,at)
                self.assertEqual(s.store.rows()[0]['next_attempt'],next_attempt)
                self.assertEqual(s.watchdog.signals[-1],('fail',times[-1]))
                if retry_after:
                    s.watchdog.signals.clear()
                    drain(s.store,s.notifier,s.watchdog,16000)
                    self.assertEqual(s.watchdog.signals,[('fail',16000)])
                    self.assertEqual(s.notifier.messages,[])


    def test_malformed_row_counts_as_failure_and_does_not_stall_queue(self) -> None:
        with service() as s:
            bad: dict[str, object]=dict(entry());bad['incident_id']='bad';bad['key']='bad:initial:1';bad['detector']='unknown-detector';_ = bad.pop('values')
            good=entry(2);good['incident_id']='good';good['key']='good:initial:2'
            save(s,[bad,good])
            with self.assertLogs('monitor.outbox',level='ERROR'):drain(s.store,s.notifier,s.watchdog,1000)
            rows={r['incident_id']:r for r in s.store.rows()}
            self.assertEqual((rows['bad']['status'],rows['bad']['attempts']),('pending',1))
            self.assertEqual(rows['good']['status'],'sent');self.assertEqual(len(s.notifier.messages),1)

    def test_initial_delayed_at_delivery_is_not_posted_top_level_then_expires(self) -> None:
        with service() as s:
            t=entry()['time'];save(s,[entry()])
            if not isinstance(t,int):self.fail('expected integer fixture time')
            drain(s.store,s.notifier,s.watchdog,t+7201)
            self.assertEqual(s.notifier.messages,[]);self.assertEqual(s.store.rows()[0]['status'],'pending')
            drain(s.store,s.notifier,s.watchdog,t+86401)
            self.assertEqual(s.store.rows()[0]['status'],'expired');self.assertEqual(s.notifier.messages,[])

    def test_retry_due_within_slack_and_fresh_clock_per_row(self) -> None:
        with service() as s:
            save(s,[entry()]);s.notifier.fail=True
            drain(s.store,s.notifier,s.watchdog,1000,clock=iter([1000,1040]).__next__)
            row=s.store.rows()[0];self.assertEqual((row['last_failed'],row['next_attempt']),(1040,1340))
            s.notifier.fail=False;drain(s.store,s.notifier,s.watchdog,1315)
            self.assertEqual(s.store.rows()[0]['status'],'sent')

    def test_unsendable_watchdog_fail_signal_is_logged_not_raised(self) -> None:
        with service() as s:
            save(s,[entry()]);s.notifier.fail=True
            for t in (1000,1300,1600):drain(s.store,s.notifier,s.watchdog,t)
            _ = s.store.sql('UPDATE dry_notifications SET next_attempt=0')
            watchdog=Heartbeat(fail_url='private-watchdog-token')
            with self.assertLogs('monitor',level='ERROR') as logs:
                drain(s.store,s.notifier,watchdog,2000)
            self.assertEqual(logs.output,['ERROR:monitor.http:Watchdog signal failed: ValueError',
                                         'ERROR:monitor.outbox:Watchdog failure signal could not be sent: DeliveryFailure'])
            self.assertTrue(all(record.exc_info is None for record in logs.records))

    def test_watchdog_retry_check_clock_failure_cannot_escape_finally(self) -> None:
        with service() as s:
            save(s,[entry(late=True)])
            _ = s.store.sql('UPDATE dry_notifications SET attempts=3,first_failed=1000,last_failed=1900')
            with self.assertLogs('monitor.outbox',level='ERROR') as logs:
                drain(s.store,s.notifier,s.watchdog,2000,clock=iter([2000]).__next__)
            self.assertEqual(logs.output,['ERROR:monitor.outbox:Watchdog failure signal could not be sent: StopIteration'])
            self.assertEqual(s.watchdog.signals,[])


class StateAndCalibrationTests(Offline):
    def test_runtime_incidents_use_production_channel_after_restart(self) -> None:
        self.assertEqual(Incidents.from_state(initial('strict')['incidents']).channel,'C0EXAMPLE01')
        for legacy in (False,True):
            with self.subTest(legacy=legacy),service() as s:
                t=instant('2026-09-24T12:00:00');state=checkpoint(initial('strict'))
                state['incidents']=loads(json.dumps(state['incidents']))
                data=object_record(object_record(state['incidents'])['data'])
                if legacy:_ = data.pop('channel')
                else:data['channel']='C0EXAMPLE04'
                _ = s.store.acquire('seed');s.store.commit(s.namespace,'seed',0,t-300,state,[],[]);s.store.release('seed')
                s.source.change={'eg_orders_60m':0}
                self.assertEqual(run(t,s)['state'],'committed')
                incidents=Incidents.from_state(checkpoint(s.store.load(s.namespace)[2])['incidents'])
                self.assertEqual(incidents.channel,'C0EXAMPLE01')
                self.assertTrue(incidents.items)
                self.assertTrue(all(i['channel']=='C0EXAMPLE01' for i in incidents.items))
                self.assertTrue(s.notifier.messages)
                for message in s.notifier.messages:
                    self.assertNotIn('[Observation]',message['text'])
                    self.assertEqual(message['text'].count(f'<@{TECH_CONTACT}>'),1)

    def test_fresh_live_namespace_collects_own_scores_before_midnight_bootstrap(self) -> None:
        with service() as s:
            s.namespace='shadow:strict'
            state=checkpoint(initial('strict'));cal=Calibration();cal.phi=2.5
            at=datetime(2026,9,28,10,5,tzinfo=PT)
            cal.records=[(at-timedelta(hours=n),0) for n in range(20)]
            state['calibration']=calibration_state(cal.to_state())
            _ = s.store.acquire('seed')
            s.store.commit(s.namespace,'seed',0,int(at.timestamp()),state,[],[])
            s.store.release('seed')
            s.namespace='live:strict'
            # Use the real persistent cache path for all baseline snapshots.
            from dataclasses import asdict
            baseline=s.source.snapshot(int(at.timestamp()),True)
            for day in (28,29,30):
                for hour in range(1,24):
                    tick=datetime(2026,9,day,hour,5,tzinfo=PT)
                    for back in range(1,15):
                        past_tick=int((tick-timedelta(days=back)).timestamp())
                        s.store.cache_put(past_tick,'hourly','fixture',asdict(baseline))
            def historical(tick: int, hourly: bool = False) -> Snapshot:
                if not hourly:return baseline
                payload=s.store.cache_get(tick,'hourly','fixture')
                cached=convert(payload,CachedSnapshot,error=lambda error: AssertionError(str(error)))
                diagnostics=object_record(object_record(payload)['diagnostics'])
                return Snapshot(**cached,diagnostics={key:value for key,value in diagnostics.items()})
            _ = self.enterContext(patch.object(s.source,'historical',historical,create=True))
            for day,hours in ((28,range(11,24)),(29,range(1,24))):
                for hour in hours:
                    result=run(instant(f'2026-09-{day}T{hour:02}:05:00'),s)
                    cv: Mapping[str, object]=next(v for _,d,v in checks(result) if d=='cvr')
                    self.assertEqual(cv['state'],'insufficient_calibration')
                cal=Calibration.from_state(checkpoint(s.store.load(s.namespace)[2])['calibration'])
                self.assertIsNone(cal.phi)
                self.assertEqual(len(cal.records),13 if day==28 else 36)
                _ = run(instant(f'2026-09-{day+1}T00:00:00'),s)
            cal=Calibration.from_state(checkpoint(s.store.load(s.namespace)[2])['calibration'])
            self.assertEqual((cal.phi,cal.freezes[-1]['eligible_z']),(2.5,36))
            original=s.source.snapshot
            def breach(tick: int, hourly: bool = False) -> Snapshot:
                snap=original(tick,hourly)
                if hourly:
                    if snap.hourly is None:self.fail('expected hourly snapshot')
                    snap.hourly['conv_eg']=0
                return snap
            _ = self.enterContext(patch.object(s.source,'snapshot',breach))
            result=run(instant('2026-09-30T01:05:00'),s)
            self.assertEqual(next(v for _,d,v in checks(result) if d=='cvr')['state'],'alert')
            self.assertTrue(any('Conversion rate LOW' in m['text'] for m in s.notifier.messages))

    def test_fold_and_zone_roundtrip(self) -> None:
        at=datetime(2026,11,1,1,5,tzinfo=PT,fold=1)
        c=Calibration();c.records=[(at,3.2)]
        saved=object_record(loads(json.dumps(c.to_state())))
        restored=Calibration.from_state(saved)
        self.assertEqual(restored.records[0][0].fold,1)
        zone=restored.records[0][0].tzinfo
        from zoneinfo import ZoneInfo
        if not isinstance(zone,ZoneInfo):self.fail('expected restored ZoneInfo')
        self.assertEqual(zone.key,'America/Los_Angeles')
        self.assertEqual(restored.records[0][0].timestamp(),at.timestamp())
        i=Incidents('strict');i.last_traffic=(int(at.timestamp()),{'state':'ok'},at)
        traffic=Incidents.from_state(loads(json.dumps(i.to_state()))).last_traffic
        if traffic is None or traffic[2] is None:self.fail('expected restored traffic timestamp')
        self.assertEqual(traffic[2].fold,1)
        saved['version']=2
        with self.assertRaises(ValueError):_ = Calibration.from_state(saved)

    def test_runner_bootstrap_weekly_freeze_and_restart(self) -> None:
        t=instant('2026-09-24T23:55:00')
        with service() as s:
            state=checkpoint(initial('strict'));c=Calibration()
            at=datetime.fromtimestamp(t,PT)
            for n in range(20):c.add(at-timedelta(hours=n+1),{'state':'ok','calibration_eligible':True,'raw_z':n%3})
            state['calibration']=calibration_state(c.to_state());state['last_midnight']='2026-09-24'
            _ = s.store.acquire('seed');s.store.commit(s.namespace,'seed',0,t,state,[],[]);s.store.release('seed')
            _ = run(t+300,s)
            state=checkpoint(s.store.load(s.namespace)[2]);c=Calibration.from_state(state['calibration'])
            self.assertEqual(c.phi,2.5);self.assertEqual(c.freezes[-1]['action'],'bootstrap')
            _ = run(instant('2026-09-28T00:00:00'),s)
            c=Calibration.from_state(checkpoint(s.store.load(s.namespace)[2])['calibration'])
            self.assertEqual(c.freezes[-1]['action'],'weekly_freeze')
            self.assertEqual(c.freezes[-1]['time'],'2026-09-28T00:00:00-07:00')
            row=s.store.sql('SELECT COUNT(*) AS n FROM calibration_freezes').fetchone()
            if row is None:self.fail('expected calibration count row')
            self.assertEqual(row['n'],2)
            self.assertIsNone(Calibration().phi)

    def test_page_set_change_retains_legacy_calibration_and_tags_new_results(self) -> None:
        from monitor.queries import PAGE_SET_REVISION
        self.assertEqual(PAGE_SET_REVISION,'six-pages-2026-10-16')
        t=instant('2026-10-16T12:05:00')
        with service() as s:
            state=checkpoint(initial('strict'));cal=Calibration();cal.phi=8.0
            at=datetime.fromtimestamp(t-3600,PT)
            for n in range(20):
                cal.add(at-timedelta(hours=n),{'state':'ok','calibration_eligible':True,'raw_z':8})
            cal.freezes=[{'time':'2026-10-12T00:00:00-07:00','phi':8.0,
                          'eligible_z':20,'action':'weekly_freeze'}]
            cal.regular_freeze_seen=True;cal.bootstrap_used=True
            state['calibration']=calibration_state(cal.to_state());state['last_midnight']='2026-10-16'
            incidents=Incidents('strict')
            _ = incidents.evaluate('watchdog',t-3600,{'state':'alert','severity':'P1'})
            incidents.events=[]
            state['incidents']=incidents.to_state();state['seq']=7
            _ = s.store.acquire('seed');s.store.commit(s.namespace,'seed',0,t-300,state,[],[]);s.store.release('seed')
            _ = self.enterContext(patch.object(s.source,'metric_revision',PAGE_SET_REVISION,create=True))
            result=run(t,s)
            saved=checkpoint(s.store.load(s.namespace)[2])
            new_cal=Calibration.from_state(saved['calibration'])
            self.assertEqual(new_cal.phi,cal.phi)
            self.assertEqual(new_cal.records[:-1],cal.records)
            self.assertEqual(new_cal.records[-1][0].timestamp(),t)
            self.assertEqual(new_cal.freezes,cal.freezes)
            self.assertTrue(new_cal.regular_freeze_seen)
            self.assertTrue(new_cal.bootstrap_used)
            self.assertEqual(saved['last_midnight'],'2026-10-16')
            self.assertNotIn('metric_revision',saved)
            self.assertEqual(saved['seq'],7)
            self.assertEqual(Incidents.from_state(saved['incidents']).items[0]['id'],incidents.items[0]['id'])
            self.assertEqual(s.notifier.messages,[])
            self.assertNotEqual(next(v for _,d,v in checks(result) if d=='cvr')['state'],
                                'insufficient_calibration')
            results: list[dict[str, JSON]]=[]
            for row in s.store.sql('SELECT result FROM run_log'):
                raw=row['result']
                if not isinstance(raw,str):self.fail('expected serialized run result')
                results.append(object_record(loads(raw)))
            self.assertTrue(results)
            self.assertTrue(all(r['metric_revision']==PAGE_SET_REVISION for r in results))
            _ = run(t+3600,s)
            continued=Calibration.from_state(checkpoint(s.store.load(s.namespace)[2])['calibration'])
            self.assertEqual(continued.phi,8.0)
            self.assertEqual(continued.records[:-2],cal.records)
            self.assertEqual(continued.freezes,cal.freezes)

    def test_page_set_change_retains_legacy_traffic_collapse_pairing(self) -> None:
        from monitor.queries import PAGE_SET_REVISION
        self.assertEqual(PAGE_SET_REVISION,'six-pages-2026-10-16')
        t=instant('2026-10-16T12:05:00')
        with service() as s:
            state=checkpoint(initial('strict'));incidents=Incidents('strict')
            incidents.last_traffic=(t-3600,{'state':'alert','direction':'collapse'},datetime.fromtimestamp(t-3600,PT))
            state['incidents']=incidents.to_state();state['last_midnight']='2026-10-16'
            _ = s.store.acquire('seed');s.store.commit(s.namespace,'seed',0,t-300,state,[],[]);s.store.release('seed')
            original=s.source.snapshot
            def snapshot(tick: int, hourly: bool = False) -> Snapshot:
                snap=original(tick,hourly)
                if tick>=t:
                    if snap.hourly is None:self.fail('expected hourly snapshot')
                    snap.hourly['traffic']=20
                return snap
            _ = self.enterContext(patch.object(s.source,'snapshot',snapshot));_ = self.enterContext(patch.object(s.source,'metric_revision',PAGE_SET_REVISION,create=True))
            _ = run(t,s)
            self.assertEqual(len(s.notifier.messages),1)
            self.assertIn('Traffic',s.notifier.messages[0]['text'])
            self.assertNotIn('metric_revision',checkpoint(s.store.load(s.namespace)[2]))

    def test_schedules_skip_midnight_and_spring_gap_keep_both_folds(self) -> None:
        spring=schedule(instant('2026-03-08T00:00:00'),instant('2026-03-09T00:00:00'))
        self.assertEqual(len(spring),22)
        self.assertNotIn(0,[datetime.fromtimestamp(t,PT).hour for t in spring])
        fall=schedule(instant('2026-11-01T00:00:00'),instant('2026-11-02T00:00:00'))
        ones=[datetime.fromtimestamp(t,PT) for t in fall if datetime.fromtimestamp(t,PT).hour==1]
        self.assertEqual([t.fold for t in ones],[0,1])

    def test_missing_check_resets_recovery(self) -> None:
        t=instant('2026-09-24T12:00:00')
        with service() as s:
            s.source.change={'orders_3h':20,'matched_orders_3h':0};_ = run(t,s);s.source.change={}
            _ = run(t+300,s);_ = run(t+900,s)
            m=Measurement.from_state(checkpoint(s.store.load(s.namespace)[2])['measurement'])
            self.assertTrue(m.active);self.assertEqual(m.healthy_ticks,1)
            _ = run(t+1200,s);_ = run(t+1500,s)
            self.assertFalse(Measurement.from_state(checkpoint(s.store.load(s.namespace)[2])['measurement']).active)

    def test_invalid_ids_use_capture_rule_not_new_unavailable_threshold(self) -> None:
        with service() as s:
            s.source.change={'orders_3h':20,'matched_orders_3h':9,'valid_purchase_events_3h':0}
            result=run(instant('2026-09-24T13:05:00'),s)
            m: Mapping[str, object]=dict(next(v for _,d,v in checks(result) if d=='measurement'))
            self.assertEqual(m['capture_state'],'available');self.assertEqual(m['capture'],.45)
            self.assertEqual(m['reasons'],['capture_below_floor'])

    def test_source_none_holds_without_severity_and_never_outage_zero(self) -> None:
        with service() as s:
            def empty_snapshot(*_args: object) -> Snapshot:
                return Snapshot()
            _ = self.enterContext(patch.object(s.source,'snapshot',empty_snapshot))
            result=run(instant('2026-09-24T13:05:00'),s)
            self.assertEqual(dict(next(v for _,d,v in checks(result) if d=='measurement'))['severity'],None)
            self.assertEqual(next(v for _,d,v in checks(result) if d=='order_outage')['state'],'missing_data')




class EndToEndTests(Offline):
    def test_all_scenarios_through_runner(self) -> None:
        for name in NAMES:
            with self.subTest(name=name):_ = execute(name)


class AdditionalFailureTests(Offline):
    def test_configured_watchdog_only_signals_when_posting_enabled(self) -> None:
        urls: list[str] = []

        def request(value: Request, timeout: int) -> io.BytesIO:
            _ = timeout
            urls.append(value.full_url)
            return io.BytesIO(b'')

        for posting, expected in (('false', []), ('true', ['https://example.invalid/ping', 'https://example.invalid/fail'])):
            with self.subTest(posting=posting), service() as s, \
                    patch.dict(os.environ, dict(MONITOR_MODE='live', MONITOR_POSTING_ENABLED=posting,
                        DATABASE_URL='fixture', POSTHOG_API_KEY='fixture', SHOPIFY_CLIENT_ID='fixture',
                        SHOPIFY_CLIENT_SECRET='fixture', SLACK_BOT_TOKEN='fixture',
                        WATCHDOG_URL='https://example.invalid/ping', WATCHDOG_FAIL_URL='https://example.invalid/fail'), clear=True), \
                    patch('monitor.store.PostgresStore', return_value=s.store), \
                    patch('monitor.http.urlopen', side_effect=request):
                urls.clear()
                services = configured()
                services.watchdog.ping(1000)
                services.watchdog.fail(1000)
                self.assertEqual(urls, expected)

    def test_precommit_budget_exceeded_preserves_state_and_allows_retry(self) -> None:
        # Regression: an over-budget run could commit after the function deadline.
        with service() as s:
            s.source.change={'eg_orders_60m':0}
            t=instant('2026-09-24T12:00:00');before=list(s.watchdog.signals)
            with self.assertRaises(Conflict) as error:
                _ = run(t,s,started=time.monotonic()-211)
            self.assertEqual(str(error.exception),'run budget exceeded before commit')
            self.assertEqual(s.store.load(s.namespace),(0,None,None))
            self.assertEqual(s.store.rows(),[])
            self.assertEqual(s.notifier.messages,[])
            self.assertEqual(s.watchdog.signals,before)
            result=run(t,s)
            self.assertEqual(result['state'],'committed');self.assertEqual(len(s.notifier.messages),1)

    def test_heartbeat_failure_does_not_skip_outbox_after_commit(self) -> None:
        with service() as s:
            s.source.change={'eg_orders_60m':0}
            s.services.watchdog=Heartbeat('private-watchdog-token')
            with self.assertLogs('monitor.http',level='ERROR') as logs:
                result=run(instant('2026-09-24T12:00:00'),s)
            self.assertEqual(result['state'],'committed');self.assertEqual(len(s.notifier.messages),1)
            self.assertEqual(s.store.rows()[0]['status'],'sent')
            self.assertEqual(logs.output,['ERROR:monitor.http:Watchdog signal failed: ValueError'])
            self.assertTrue(all(record.exc_info is None for record in logs.records))

    def test_no_heartbeat_on_duplicate_or_failed_commit(self) -> None:
        with service() as s:
            t=instant('2026-09-24T12:00:00');_ = run(t,s)
            before=list(s.watchdog.signals);_ = run(t,s)
            self.assertEqual(s.watchdog.signals,before)
            with patch.object(s.store,'commit',side_effect=Conflict('lost lease')):
                with self.assertRaises(Conflict):_ = run(t+300,s)
            self.assertEqual(s.watchdog.signals,before)

    def test_retry_after_is_respected(self) -> None:
        with service() as s:
            save(s,[entry()])
            with patch.object(s.notifier,'send',side_effect=DeliveryFailure(False,1200)):
                drain(s.store,s.notifier,s.watchdog,1000)
            self.assertEqual(s.store.rows()[0]['next_attempt'],2200)
            drain(s.store,s.notifier,s.watchdog,2000)
            self.assertEqual(s.notifier.messages,[])

    def test_initial_healthy_measurement_then_late_cvr_has_scheduled_cutoff(self) -> None:
        t=instant('2026-09-24T12:05:00')
        with service(phi=2.5) as s:
            _ = run(t,s);out=run(t+7200,s)
            self.assertEqual(checks(out)[0][2]['state'],'missing_data')
            current=[(d,v) for at,d,v in checks(out) if at==t+7200]
            self.assertEqual(current[0][0],'measurement')
            self.assertTrue(any(at==t+3600 and d=='cvr' and dict(v)['reconstructed'] for at,d,v in checks(out)))
