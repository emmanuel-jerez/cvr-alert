"""Read failures pause conversion checks without inventing tracking incidents."""
from dataclasses import replace
from typing import TYPE_CHECKING, override

from investigator.store import Investigations
from monitor.core.state import dumps
from monitor.decode import loads
from monitor.dryrun import instant, service
from monitor.fixtures import FixtureSource, healthy
from monitor.runner import run
from monitor.sources import Snapshot
from monitor.http import ReadFailureEntry
from test_monitor_adapters import Offline, object_value, present
from test_source_failure_gate import committed
from test_investigator_runtime import ClockStore
from golden_support import json_object, json_value, array_value

if TYPE_CHECKING:
    from monitor.http import DeliveryKind
    from monitor.runner import CommittedRun
    from monitor.ports import Store


def failure(provider: str='posthog', kind: str='health', status: int | None=None,
            recovered: bool=False) -> ReadFailureEntry:
    return {'provider':provider,'query_kind':kind,'error_class':'DeliveryFailure','detail_code':'http' if status else 'timeout',
            'transport_kind':'http' if status else 'timeout','http_status':status,'elapsed_s':20.0,
            'attempt':3,'retried':False,'skip_reason':'retry_exhausted','recovered':recovered,
            'retry_after_s':0.0,'retry_wait_s':0.0,'remaining_budget_s':90.0}


class ReadSource(FixtureSource):
    failing: bool=True
    entries: list[ReadFailureEntry]=[]
    partial: bool=False
    incomplete: bool=False
    reconstructed: bool=False
    missing_hourly: bool=False

    @override
    def snapshot(self, tick: int, hourly: bool=False) -> Snapshot:
        snap=super().snapshot(tick,hourly)
        if self.now is None or tick!=self.now//300*300:
            snap.health=healthy()
            return snap
        snap.reconstructed=self.reconstructed
        if self.missing_hourly:snap.hourly=None
        if self.failing:
            snap.read_failures=list(self.entries)
            snap.failed_reads=[] if self.incomplete else ['posthog:hourly' if self.partial else 'posthog:health']
            if not self.partial:snap.health=None
            snap.source=replace(present(snap.source),ingestion_success=False)
        present(snap.ingestion).update(pageview_deliveries=10,pageview_median_lag_seconds=1)
        return snap


def value(out: "CommittedRun", detector: str) -> dict[str, object]:
    return dict(next(object_value(v) for at,d,v in out['checks'] if d==detector and at==out['tick']))


def payloads(store: "Store") -> list[dict[str, object]]:
    return [dict(object_value(loads(row['payload']))) for row in store.rows()]


class MonitorReadTests(Offline):
    def test_failed_hourly_reads_count_as_two_skipped_live_conversion_checks(self) -> None:
        t=instant('2026-10-03T12:05:00')
        for entry in (failure(kind='hourly'),failure('shopify','orders')):
            source=ReadSource();source.entries=[entry];source.missing_hourly=True
            source.partial=entry['provider']=='posthog'
            with self.subTest(provider=entry['provider']),service(source,phi=2.5) as s:
                out=committed(run(t,s))
                self.assertEqual(value(out,'cvr')['state'],'missing_data')
                self.assertEqual(value(out,'monitor_read')['held_hourly'],1)
                self.assertEqual(out['notifications'],0)
                source.failing=False
                for i in range(1,12):_ = run(t+i*300,s)
                source.failing=True
                out=committed(run(t+3600,s))
                self.assertEqual(value(out,'cvr')['state'],'missing_data')
                self.assertEqual(value(out,'monitor_read')['held_hourly'],2)
                intents=payloads(s.store)
                self.assertEqual(len(intents),1)
                self.assertEqual(intents[0]['action'],'initial')
                expected: list[str]=['cvr_checks_paused']
                self.assertEqual(object_value(intents[0]['values'])['reasons'],expected)

    def test_missing_hourly_checks_exclude_complete_reconstructed_and_measurement_holds(self) -> None:
        t=instant('2026-10-03T12:05:00')
        for case in ('complete','reconstructed','measurement'):
            source=ReadSource();source.entries=[failure(kind='hourly')]
            source.missing_hourly=True;source.partial=True
            source.failing=case!='complete';source.reconstructed=case=='reconstructed'
            if case=='measurement':source.change={'orders_3h':20,'matched_orders_3h':0}
            with self.subTest(case=case),service(source,phi=2.5) as s:
                for at in (t,t+3600):
                    out=committed(run(at,s))
                    self.assertEqual(value(out,'cvr')['state'],'missing_data')
                    self.assertEqual(value(out,'monitor_read')['held_hourly'],0)
                self.assertFalse(any(p['detector']=='monitor_read' for p in payloads(s.store)))

    def test_five_transient_failures_pause_without_notifications(self) -> None:
        t=instant('2026-10-03T22:05:00');source=ReadSource();source.entries=[failure()]
        with service(source,phi=2.5) as s:
            for i in range(5):
                source.entries=[failure(status=503 if i%2 else None)]
                out=committed(run(t+i*300,s))
                self.assertEqual(value(out,'measurement')['state'],'held')
                self.assertIsNone(value(out,'measurement')['severity'])
                self.assertTrue(value(out,'measurement')['holds_cvr'])
                self.assertEqual(value(out,'monitor_read')['state'],'held')
                if i==0:self.assertEqual(value(out,'cvr')['state'],'held')
                self.assertEqual(out['notifications'],0)
            source.failing=False
            for i,expected in ((5,'held'),(6,'held'),(7,'ok')):
                self.assertEqual(value(committed(run(t+i*300,s)),'monitor_read')['state'],expected)
            self.assertEqual(s.store.rows(),[])
            self.assertEqual([object_value(v)['state'] for _,d,v in s.store.checks(s.namespace) if d=='monitor_read'],
                             ['held']*7+['ok'])

    def test_timeout_budget_consequences_and_diagnostics_wait_for_six_checks(self) -> None:
        t=instant('2026-10-03T12:10:00')
        for provider,kind,detail in (('posthog','ingestion','source_budget'),
                                     ('source','snapshot','source_budget'),
                                     ('source','snapshot','other')):
            for diagnostic_status in (503,400):
                source=ReadSource();source.entries=[failure()]
                budget=failure(provider,kind)
                budget['error_class']='ReadFailure';budget['detail_code']=detail
                budget['transport_kind']=None;budget['http_status']=None
                with self.subTest(provider=provider,detail=detail,diagnostic_status=diagnostic_status),service(source) as s:
                    for i in range(6):
                        if i>=2:source.entries=[failure(),budget,failure(kind='diagnostics',status=diagnostic_status)]
                        out=committed(run(t+i*300,s))
                        self.assertEqual(value(out,'monitor_read')['checks'],i+1)
                        self.assertFalse(value(out,'monitor_read')['nontransient'])
                        self.assertEqual(out['notifications'],1 if i==5 else 0)
                    self.assertEqual(len(payloads(s.store)),1)
                    expected: list[str]=['posthog_read_transient']
                    self.assertEqual(object_value(payloads(s.store)[0]['values'])['reasons'],expected)


    def test_six_failures_one_severityless_initial_and_recovery_not_investigated(self) -> None:
        t=instant('2026-10-03T22:10:00');source=ReadSource();source.entries=[failure(status=503)]
        with service(source,phi=2.5) as s:
            for i in range(8):_ = run(t+i*300,s)
            intents=payloads(s.store)
            self.assertEqual([(p['detector'],p['action'],p['severity']) for p in intents], [('monitor_read','initial',None)])
            self.assertEqual(object_value(intents[0]['values'])['reasons'],['posthog_read_transient'])
            notifier=s.notifier
            from monitor.slack import DryRunNotifier
            if not isinstance(notifier,DryRunNotifier):raise AssertionError('expected offline notifier')
            msg=notifier.messages[0]
            self.assertIn("Monitor can't read its data",msg['text']);self.assertNotIn('P1',msg['text']);self.assertNotIn('P2',msg['text'])
            self.assertEqual(msg['text'].count('<@U0EXAMPLE01>'),1)
            self.assertNotIn('<@U0EXAMPLE01|Emi>',msg['text'])
            self.assertIn('30 min',msg['text'])
            self.assertIn('Monitor problem, not a tracking, sales or funnel problem.',msg['text'])
            block_text=dumps(msg['blocks'])
            self.assertNotIn('🔴',block_text);self.assertNotIn('P1',block_text);self.assertNotIn('P2',block_text)
            self.assertEqual(block_text.count('<@U0EXAMPLE01>'),1)
            self.assertNotIn('<@U0EXAMPLE01|Emi>',block_text)
            # Exercise actual investigator admission on a delivered monitor intent.
            store=ClockStore(now=t+3000)
            try:
                investigations=Investigations(store);investigations.migrate();investigations.activate_and_admit()
                _ = store.sql('INSERT INTO notifications (dedupe_key,incident_id,action,seq,payload,status,message_ts) VALUES (?,?,?,?,?,?,?)',
                              ('read:initial:1','read','initial',1,dumps({**intents[0],'incident_id':'read'}),'sent',f'{t+3000}.000000'))
                investigations.activate_and_admit();investigations.activate_and_admit()
                self.assertIsNone(investigations.claim('test'))
                self.assertEqual(store.sql('SELECT * FROM investigations').fetchall(),[])
            finally:store.close()
            # Renewed failures during the recovery wait retain the same incident.
            source.failing=False;_ = run(t+8*300,s)
            source.failing=True;_ = run(t+9*300,s)
            self.assertEqual(len(payloads(s.store)),1)
            source.failing=False
            for i in (10,11,12):_ = run(t+i*300,s)
            self.assertEqual([p['action'] for p in payloads(s.store)],['initial','recovery'])
            recovery=notifier.messages[-1]
            self.assertIsNotNone(recovery['parent']);self.assertNotIn('<@',recovery['text'])
            self.assertNotIn('<@',dumps(recovery['blocks']))
            self.assertIn('monitor can read its data again; conversion alerts resumed',recovery['text'])
            self.assertIn('✅ *Monitor read issue resolved*',recovery['text'])
            self.assertNotIn('P1',recovery['text']);self.assertIsNone(payloads(s.store)[-1]['severity'])

    def test_oct3_three_failed_three_complete_three_failed_is_silent(self) -> None:
        t=instant('2026-10-03T22:30:00');source=ReadSource();source.entries=[failure()]
        with service(source) as s:
            for i in range(9):
                source.failing=i<3 or i>=6
                self.assertEqual(committed(run(t+i*300,s))['notifications'],0)
            self.assertEqual(s.store.rows(),[])

    def test_missed_tick_breaks_active_incident_recovery_streak(self) -> None:
        t=instant('2026-10-03T12:10:00');source=ReadSource();source.entries=[failure()]
        with service(source) as s:
            for i in range(6):_ = run(t+i*300,s)
            self.assertEqual(len(payloads(s.store)),1)
            source.failing=False
            _ = run(t+6*300,s)
            # Skip tick 7. Only the complete evaluations after this gap can
            # prove three consecutive healthy checks and close the incident.
            for i in (8,9):
                out=committed(run(t+i*300,s))
                self.assertEqual(value(out,'monitor_read')['state'],'held')
                self.assertEqual(len(payloads(s.store)),1)
                self.assertEqual(value(out,'monitor_read')['healthy_checks'],i-7)
            out=committed(run(t+10*300,s))
            self.assertEqual(value(out,'monitor_read')['state'],'ok')
            self.assertEqual(len(payloads(s.store)),2)
            self.assertEqual(payloads(s.store)[-1]['action'],'recovery')


    def test_nontransient_and_incomplete_alert_on_second_evaluation(self) -> None:
        t=instant('2026-10-03T22:10:00')
        for entries,expected in (([failure(status=400)],'PostHog health query: HTTP 400'),
                                 ([failure('shopify','orders')],'Shopify orders'),
                                 ([], 'a required data read failed')):
            source=ReadSource();source.entries=entries;source.incomplete=not entries
            with self.subTest(expected=expected),service(source) as s:
                self.assertEqual(committed(run(t,s))['notifications'],0)
                out=committed(run(t+300,s))
                self.assertEqual(value(out,'measurement')['state'],'held')
                self.assertEqual(value(out,'monitor_read')['reasons'],['read_nontransient'])
                self.assertEqual(out['notifications'],1)
                from monitor.slack import DryRunNotifier
                if not isinstance(s.notifier,DryRunNotifier):raise AssertionError('expected offline notifier')
                self.assertIn(expected,s.notifier.messages[0]['text'])

    def test_final_entries_only_and_episode_remembers_nontransient(self) -> None:
        t=instant('2026-10-03T22:10:00');source=ReadSource()
        with service(source) as s:
            source.entries=[failure(status=400,recovered=True),failure()]
            for i in range(3):self.assertEqual(committed(run(t+i*300,s))['notifications'],0)
            source.entries=[failure(status=400)]
            self.assertEqual(committed(run(t+900,s))['notifications'],1)
        with service(source) as s:
            _ = run(t,s);source.entries=[failure()]
            self.assertEqual(value(committed(run(t+300,s)),'monitor_read')['reasons'],['read_nontransient'])
            self.assertEqual(len(s.store.rows()),1)

    def test_two_live_hourly_holds_alert_once_despite_flapping(self) -> None:
        t=instant('2026-10-03T22:00:00');source=ReadSource();source.entries=[failure()]
        with service(source,phi=2.5) as s:
            for i in range(26):
                source.failing=i%6!=5
                _ = run(t+i*300,s)
            intents=payloads(s.store)
            self.assertEqual([(p['detector'],p['action']) for p in intents],[('monitor_read','initial')])
            self.assertEqual(object_value(intents[0]['values'])['reasons'],['cvr_checks_paused'])
            from monitor.slack import DryRunNotifier
            if not isinstance(s.notifier,DryRunNotifier):raise AssertionError('expected offline notifier')
            headline='last two hourly conversion checks skipped'
            self.assertIn(headline,s.notifier.messages[0]['text'])
            self.assertIn(headline,dumps(s.notifier.messages[0]['blocks']))
            self.assertNotIn('paused for 2 hours',s.notifier.messages[0]['text'])

    def test_recovered_hourly_pause_needs_two_new_held_hourly_checks(self) -> None:
        t=instant('2026-10-03T22:00:00');source=ReadSource();source.entries=[failure()]
        with service(source,phi=2.5) as s:
            for i in range(26):
                source.failing=i%6!=5
                _ = run(t+i*300,s)
            first=payloads(s.store)
            self.assertEqual([p['action'] for p in first],['initial'])
            self.assertEqual(object_value(first[0]['values'])['reasons'],['cvr_checks_paused'])
            source.failing=False
            for i in range(26,30):_ = run(t+i*300,s)
            recovered=payloads(s.store)
            self.assertEqual([p['action'] for p in recovered],['initial','recovery'])
            source.failing=True
            out=committed(run(t+30*300,s))
            self.assertEqual(payloads(s.store),recovered)
            self.assertEqual(value(out,'monitor_read')['state'],'held')
            # Keep failures below six in a row; :05 checks at 01:05 and
            # 02:05 must supply two fresh hourly holds after recovery.
            for i in range(31,50):
                source.failing=i%6!=5
                out=committed(run(t+i*300,s))
                if i<49:self.assertEqual(payloads(s.store),recovered)
                if i==37:self.assertEqual(value(out,'monitor_read')['held_hourly'],1)
            reopened=payloads(s.store)
            self.assertEqual([p['action'] for p in reopened],['initial','recovery','initial'])
            self.assertEqual(object_value(reopened[-1]['values'])['reasons'],['cvr_checks_paused'])
            self.assertNotEqual(reopened[-1]['incident_id'],first[0]['incident_id'])

    def test_healthy_stretch_without_active_incident_preserves_hourly_hold(self) -> None:
        t=instant('2026-10-03T12:05:00');source=ReadSource();source.entries=[failure()]
        with service(source,phi=2.5) as s:
            _ = run(t,s)
            source.failing=False
            for i in range(1,12):_ = run(t+i*300,s)
            self.assertEqual(payloads(s.store),[])
            source.failing=True
            out=committed(run(t+3600,s))
            self.assertEqual(value(out,'monitor_read')['held_hourly'],2)
            self.assertEqual([p['action'] for p in payloads(s.store)],['initial'])
            self.assertEqual(object_value(payloads(s.store)[0]['values'])['reasons'],['cvr_checks_paused'])

    def test_independent_breach_keeps_severity_and_separate_incident(self) -> None:
        t=instant('2026-10-03T22:05:00')
        cases: tuple[tuple[dict[str, int | float], str, str], ...] = (({'orders_3h':20,'matched_orders_3h':0},'P1','Low order match rate'),
                                      ({'pageviews_30m':0},'P2','Page views low'))
        for change,severity,title in cases:
            source=ReadSource();source.entries=[failure(status=400)];source.partial=True;source.change=change
            with self.subTest(severity=severity),service(source) as s:
                for i in range(2):
                    out=committed(run(t+i*300,s))
                    self.assertEqual(value(out,'measurement')['severity'],severity)
                    self.assertNotIn('source_unavailable',array_value(value(out,'measurement')['reasons']))
                self.assertEqual([(p['detector'],p['severity']) for p in payloads(s.store)],
                                 [('measurement',severity),('monitor_read',None)])
                from monitor.slack import DryRunNotifier
                if not isinstance(s.notifier,DryRunNotifier):raise AssertionError('expected offline notifier')
                self.assertIn(title,s.notifier.messages[0]['text'])

    def test_missed_duplicate_and_reconstructed_ticks_do_not_count(self) -> None:
        t=instant('2026-10-03T12:05:00');source=ReadSource();source.entries=[failure()]
        with service(source,phi=2.5) as s:
            _ = run(t,s)
            self.assertEqual(run(t+10,s)['state'],'duplicate')
            out=committed(run(t+7200,s))
            self.assertEqual(value(out,'monitor_read')['checks'],2)
            self.assertEqual(value(out,'monitor_read')['held_hourly'],2)
            self.assertEqual(sum(d=='monitor_read' and at<t+7200 for at,d,_ in out['checks']),23)
            self.assertEqual(len(s.store.rows()),1)
        source.reconstructed=True
        with service(source,phi=2.5) as s:
            _ = run(t,s);out=committed(run(t+3600,s))
            self.assertEqual(value(out,'monitor_read')['held_hourly'],0)
            self.assertEqual(s.store.rows(),[])

    def test_old_checkpoint_without_read_state_starts_empty(self) -> None:
        t=instant('2026-10-03T22:10:00');source=ReadSource();source.entries=[failure()]
        from monitor.runner import initial
        old=json_object(json_value(initial('strict')));_ = old.pop('monitor_read',None)
        from unittest.mock import patch
        with service(source) as s:
            with patch.object(s.store,'load',return_value=(0,None,old)):
                out=committed(run(t,s))
            self.assertEqual(value(out,'monitor_read')['checks'],1)
            self.assertEqual(out['notifications'],0)

    def test_logged_reasons_are_empty_until_alert_and_after_recovery(self) -> None:
        t=instant('2026-10-03T12:10:00');source=ReadSource();source.entries=[failure()]
        empty: list[str]=[];active: list[str]=['posthog_read_transient']
        with service(source) as s:
            source.failing=False
            self.assertEqual(value(committed(run(t,s)),'monitor_read')['reasons'],empty)
            source.failing=True
            for i in range(1,7):
                out=committed(run(t+i*300,s))
                self.assertEqual(value(out,'monitor_read')['reasons'],active if i==6 else empty)
            source.failing=False
            for i in (7,8):
                self.assertEqual(value(committed(run(t+i*300,s)),'monitor_read')['reasons'],active)
            self.assertEqual(value(committed(run(t+9*300,s)),'monitor_read')['reasons'],empty)
            source.failing=True
            self.assertEqual(value(committed(run(t+10*300,s)),'monitor_read')['reasons'],empty)
            self.assertEqual(len(payloads(s.store)),2)


    def test_classification_uses_retry_kinds_and_requires_final_posthog_failures(self) -> None:
        t=instant('2026-10-03T12:10:00')
        cases: list[tuple[list[ReadFailureEntry], str]]=[]
        kinds: "tuple[DeliveryKind, ...]"=('timeout','connection','posthog_timeout','posthog_concurrency')
        for kind in kinds:
            entry=failure()
            entry['transport_kind']=kind
            cases.append(([entry],'held'))
        for status,expected in ((429,'held'),(500,'held'),(599,'held'),(401,'alert'),(403,'alert'),(404,'alert')):
            cases.append(([failure(status=status)],expected))
        cases.extend((([failure(recovered=True)],'alert'),
                      ([failure(),failure('shopify','orders')],'alert'),
                      ([failure(),failure(kind='diagnostics',status=400)],'held'),
                      ([failure(kind='diagnostics',status=503)],'alert')))
        unknown=failure();unknown['error_class']='other';cases.append(([unknown],'alert'))
        malformed=failure();malformed['transport_kind']='malformed_response';cases.append(([malformed],'alert'))
        for entries,expected in cases:
            with self.subTest(entries=entries),service() as s:
                source=ReadSource();source.entries=entries;s.source=source
                _ = run(t,s);out=committed(run(t+300,s))
                self.assertEqual(value(out,'monitor_read')['state'],expected)
                self.assertEqual(out['notifications'],1 if expected=='alert' else 0)

    def test_real_breach_resets_hourly_pause_count_between_hourly_checks(self) -> None:
        t=instant('2026-10-03T12:05:00');source=ReadSource();source.entries=[failure()]
        with service(source,phi=2.5) as s:
            self.assertEqual(value(committed(run(t,s)),'monitor_read')['held_hourly'],1)
            source.partial=True;source.change={'orders_3h':20,'matched_orders_3h':0}
            out=committed(run(t+300,s))
            self.assertEqual(value(out,'measurement')['state'],'alert')
            self.assertEqual(value(out,'monitor_read')['held_hourly'],0)

    def test_unheld_live_hourly_check_resets_pause_count(self) -> None:
        t=instant('2026-10-03T12:05:00');source=ReadSource();source.entries=[failure()]
        with service(source,phi=2.5) as s:
            _ = run(t,s)
            source.failing=False
            for i in range(1,12):_ = run(t+i*300,s)
            out=committed(run(t+3600,s))
            self.assertEqual(value(out,'cvr')['state'],'ok')
            self.assertEqual(value(out,'monitor_read')['held_hourly'],0)
            source.failing=True
            out=committed(run(t+7200,s))
            self.assertEqual(value(out,'monitor_read')['held_hourly'],1)
            self.assertEqual(s.store.rows(),[])

    def test_ingestion_failure_or_unavailable_latency_does_not_claim_tracking_normal(self) -> None:
        t=instant('2026-10-03T12:10:00')
        from unittest.mock import patch
        for unavailable in ('ingestion_failed','no_latency','lag'):
            source=ReadSource();source.entries=[failure(status=400)]
            original=source.snapshot
            def snapshot(tick: int, hourly: bool=False) -> Snapshot:
                snap=original(tick,hourly)
                if source.now==tick:
                    if unavailable=='ingestion_failed':
                        snap.ingestion=None;snap.failed_reads.append('posthog:ingestion')
                    elif unavailable=='no_latency':present(snap.ingestion)['pageview_deliveries']=0
                    else:present(snap.ingestion)['pageview_median_lag_seconds']=601
                return snap
            with self.subTest(unavailable=unavailable),service(source) as s,patch.object(source,'snapshot',side_effect=snapshot):
                _ = run(t,s);_ = run(t+300,s)
                from monitor.slack import DryRunNotifier
                if not isinstance(s.notifier,DryRunNotifier):raise AssertionError('expected offline notifier')
                message=next(m for m in s.notifier.messages if "Monitor can't read its data" in m['text'])
                self.assertIn('Conversion alerts paused.',message['text'])
                self.assertNotIn('visitor events arriving normally',message['text'])
