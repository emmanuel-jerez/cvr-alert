"""Notification gating through committed runner state, with no network."""
from monitor.dryrun import instant, service
from monitor.runner import run
from typing import TYPE_CHECKING
from unittest.mock import patch
from monitor.fixtures import FixtureSource
from monitor.sources import Snapshot
from test_monitor_adapters import Offline, object_value, present
from golden_support import array_value, json_object, json_value

if TYPE_CHECKING:
    from monitor.runner import CommittedRun, RunResult


def committed(value: "RunResult") -> "CommittedRun":
    if value['state'] != 'committed':
        raise AssertionError('expected a committed source-gate run')
    return value


class SourceFailureGateTests(Offline):
    def unavailable_reads(self, source: FixtureSource) -> None:
        original=source.snapshot
        def snapshot(tick: int, hourly: bool=False) -> Snapshot:
            return Snapshot(hourly=original(tick,hourly).hourly) if source.failed else original(tick,hourly)
        _ = self.enterContext(patch.object(source,'snapshot',side_effect=snapshot))

    def test_isolated_top_of_hour_failure_clears_before_hourly_cvr(self) -> None:
        t=instant('2026-09-30T11:00:00')
        source=FixtureSource()
        with service(source,phi=2.5) as s:
            self.unavailable_reads(source);source.failed='posthog'
            _ = run(t,s)
            source.failed=None
            out=run(t+300,s)
            measurement=next(object_value(v) for _,d,v in committed(out)['checks'] if d=='measurement')
            self.assertEqual((measurement['state'],measurement['holds_cvr']),('ok',False))
            self.assertEqual(next(object_value(v) for _,d,v in committed(out)['checks'] if d=='cvr')['state'],'ok')
            self.assertEqual(s.store.rows(),[])

    def test_independent_incident_cannot_be_shortened_by_later_read_failure(self) -> None:
        t=instant('2026-09-30T11:00:00')
        for reason in ('capture','linkage','lag','pageviews','stale'):
            source=FixtureSource()
            with self.subTest(reason=reason),service(source) as s:
                from dataclasses import replace
                original=source.snapshot
                def snapshot(tick: int, hourly: bool=False) -> Snapshot:
                    snap=original(tick,hourly)
                    if source.failed:return Snapshot(hourly=snap.hourly)
                    if source.now==t and tick==t:
                        if reason=='capture':present(snap.health).update(orders_3h=20,matched_orders_3h=0)
                        elif reason=='linkage':present(snap.health)['linked_buyers_3h']=0
                        elif reason=='lag':present(snap.ingestion).update(pageview_deliveries=5,pageview_median_lag_seconds=601)
                        elif reason=='pageviews':present(snap.health)['pageviews_30m']=0
                        else:snap.source=replace(present(snap.source),order_poll_at=t-601)
                    return snap
                _ = self.enterContext(patch.object(source,'snapshot',side_effect=snapshot))
                _ = run(t,s);_ = run(t+300,s)
                source.failed='posthog';_ = run(t+600,s);source.failed=None
                states: list[object]=[]
                for offset in (900,1200,1500):
                    out=run(t+offset,s)
                    states.append(next(object_value(v) for _,d,v in committed(out)['checks'] if d=='measurement')['state'])
                self.assertEqual(states,['held','held','ok'])
                self.assertEqual([r['action'] for r in s.store.rows()],['initial','recovery'])

    def test_older_checkpoint_keeps_three_tick_recovery(self) -> None:
        from monitor.runner import initial
        t=instant('2026-09-30T11:00:00')
        source=FixtureSource()
        with service(source) as s:
            # Old checkpoints retain the gate count but have no proof that the
            # episode never had an independent breach or emitted an alert.
            state=initial(s.mode)
            json_object(json_object(json_value(state['measurement']))['data']).update(active=True,severity='P1',healthy_ticks=0,
                                                  last_tick=t,source_failure_checks=1,source_failure_tick=t)
            _ = s.store.acquire('seed');s.store.commit(s.namespace,'seed',0,t,state,[],[]);s.store.release('seed')  # pyright: ignore[reportArgumentType]  known runner checkpoint versus CommitState contract mismatch; see !138
            states: list[object]=[]
            for offset in (300,600,900):
                out=run(t+offset,s)
                states.append(next(object_value(v) for _,d,v in committed(out)['checks'] if d=='measurement')['state'])
            self.assertEqual(states,['held','held','ok']);self.assertEqual(s.store.rows(),[])

    def test_isolated_failure_stays_held_across_gap_until_clean_evaluation(self) -> None:
        t=instant('2026-09-30T11:00:00')
        source=FixtureSource()
        with service(source) as s:
            self.unavailable_reads(source);source.failed='posthog';_ = run(t,s);source.failed=None
            out=run(t+900,s)
            states=[(at,object_value(v)['state']) for at,d,v in committed(out)['checks'] if d=='measurement']
            self.assertEqual(states,[(t+300,'missing_data'),(t+600,'missing_data'),(t+900,'ok')])
            self.assertEqual(s.store.rows(),[])

    def test_single_failure_holds_cvr_without_initial_or_recovery(self) -> None:
        t=instant('2026-09-25T13:05:00')
        source=FixtureSource()
        with service(source,phi=2.5) as s:
            self.unavailable_reads(source)
            source.failed='posthog'
            out=run(t,s)
            m=next(object_value(v) for _,d,v in committed(out)['checks'] if d=='measurement')
            self.assertEqual(m['state'],'held')
            self.assertEqual(m['source_failure_checks'],1)
            self.assertTrue(m['notification_pending']);self.assertTrue(m['holds_cvr'])
            self.assertEqual(next(object_value(v) for _,d,v in committed(out)['checks'] if d=='cvr')['state'],'held')
            self.assertEqual(s.store.rows(),[])
            source.failed=None
            for i in (1,2,3):_ = run(t+300*i,s)
            self.assertEqual(s.store.rows(),[])

    def test_second_failure_alerts_even_across_missed_tick(self) -> None:
        for gap in (300,900):
            source=FixtureSource()
            with self.subTest(gap=gap), service(source) as s:
                self.unavailable_reads(source)
                t=instant('2026-09-25T13:00:00');source.failed='posthog'
                _ = run(t,s)
                self.assertEqual(run(t+30,s)['state'],'duplicate')
                out=run(t+gap+24,s)
                m=next(object_value(v) for at,d,v in committed(out)['checks'] if at==t+gap and d=='measurement')
                self.assertEqual(m['state'],'held');self.assertEqual(m['source_failure_checks'],2)
                self.assertEqual(next(object_value(v) for at,d,v in committed(out)['checks'] if at==t+gap and d=='monitor_read')['state'],'alert')
                self.assertEqual([r['action'] for r in s.store.rows()],['initial'])
                source.failed=None
                for i in (1,2,3):_ = run(t+gap+300*i,s)
                self.assertEqual([r['action'] for r in s.store.rows()],['initial','recovery'])

    def test_successful_source_check_breaks_failure_streak_during_recovery(self) -> None:
        t=instant('2026-09-25T13:00:00')
        source=FixtureSource()
        with service(source) as s:
            self.unavailable_reads(source)
            for offset,failed in ((0,'posthog'),(300,None),(600,'posthog')):
                source.failed=failed;out=run(t+offset,s)
            m=next(object_value(v) for _,d,v in committed(out)['checks'] if d=='measurement')
            self.assertEqual(m['state'],'held');self.assertEqual(m['source_failure_checks'],1)
            self.assertEqual(s.store.rows(),[])

    def test_other_measurement_failure_still_posts_immediately(self) -> None:
        source=FixtureSource()
        with service(source) as s:
            source.change={'orders_3h':20,'matched_orders_3h':0}
            _ = run(instant('2026-09-25T13:00:00'),s)
            self.assertEqual([r['action'] for r in s.store.rows()],['initial'])

    def test_reconstructed_checks_do_not_confirm_current_source_failure(self) -> None:
        t=instant('2026-09-25T12:00:00')
        source=FixtureSource()
        with service(source) as s:
            self.unavailable_reads(source)
            _ = run(t,s);source.failed='posthog'
            out=run(t+7200,s)
            m=next(object_value(v) for at,d,v in committed(out)['checks'] if at==t+7200 and d=='measurement')
            self.assertEqual(m['source_failure_checks'],1);self.assertEqual(m['state'],'held')
            self.assertEqual(s.store.rows(),[])
            out=run(t+7500,s)
            self.assertEqual(next(object_value(v) for _,d,v in committed(out)['checks'] if d=='measurement')['state'],'held')
            self.assertEqual(next(object_value(v) for _,d,v in committed(out)['checks'] if d=='monitor_read')['state'],'alert')

    def test_other_cause_can_alert_while_source_failure_is_pending(self) -> None:
        t=instant('2026-09-25T13:00:00')
        source=FixtureSource()
        with service(source) as s:
            self.unavailable_reads(source);source.failed='posthog';_ = run(t,s)
            source.failed=None;source.change={'orders_3h':20,'matched_orders_3h':0}
            out=run(t+300,s)
            self.assertEqual(next(object_value(v) for _,d,v in committed(out)['checks'] if d=='measurement')['reasons'],['capture_below_floor'])
            self.assertEqual([r['action'] for r in s.store.rows()],['initial'])

    def test_stale_reads_and_ingestion_lag_still_alert_immediately(self) -> None:
        from dataclasses import replace
        for cause in ('order_stale','event_stale','ingestion_lag'):
            source=FixtureSource()
            with self.subTest(cause=cause),service(source) as s:
                original=source.snapshot
                def snapshot(tick: int, hourly: bool=False) -> Snapshot:
                    snap=original(tick,hourly)
                    if cause=='order_stale':snap.source=replace(present(snap.source),order_poll_at=present(source.now)-601)
                    elif cause=='event_stale':snap.source=replace(present(snap.source),ingestion_probe_at=present(source.now)-601)
                    else:present(snap.ingestion).update(pageview_deliveries=5,pageview_median_lag_seconds=601)
                    return snap
                _ = self.enterContext(patch.object(source,'snapshot',side_effect=snapshot))
                out=run(instant('2026-09-25T13:00:00'),s)
                value=next(object_value(v) for _,name,v in committed(out)['checks'] if name=='measurement')
                self.assertEqual(value['state'],'alert');self.assertEqual(value['severity'],'P1')
                self.assertNotIn('source_unavailable',array_value(value['reasons']))
                self.assertEqual([r['action'] for r in s.store.rows()],['initial'])

    def test_independent_breach_is_not_delayed_by_failed_hourly_read(self) -> None:
        from dataclasses import replace
        for cause,reason,severity in (('stale','order_source_unavailable','P1'),
                                     ('lag','pageview_ingestion_source_lag','P1'),
                                     ('capture','capture_below_floor','P2')):
            source=FixtureSource()
            with self.subTest(cause=cause),service(source) as s:
                original=source.snapshot
                def snapshot(tick: int, hourly: bool=False) -> Snapshot:
                    snap=original(tick,hourly)
                    snap.failed_reads=['posthog:hourly']
                    snap.source=replace(present(snap.source),ingestion_success=False)
                    if cause=='stale':snap.source=replace(present(snap.source),order_poll_at=present(source.now)-601)
                    elif cause=='lag':present(snap.ingestion).update(pageview_deliveries=5,pageview_median_lag_seconds=601)
                    else:present(snap.health).update(orders_3h=10,matched_orders_3h=0)
                    return snap
                _ = self.enterContext(patch.object(source,'snapshot',side_effect=snapshot))
                out=run(instant('2026-09-25T13:05:00'),s)
                value=next(object_value(v) for _,name,v in committed(out)['checks'] if name=='measurement')
                self.assertEqual(value['state'],'alert');self.assertEqual(value['severity'],severity)
                self.assertEqual(value['reasons'],[reason]);self.assertTrue(value['notification_pending'])
                self.assertEqual(value['failed_reads'],['posthog:hourly'])
                self.assertEqual([r['action'] for r in s.store.rows()],['initial'])

    def test_lag_only_check_uses_the_detector_parameters(self) -> None:
        from dataclasses import replace
        from monitor.core.detectors import Adopted,Measurement
        from monitor.fixtures import ingestion
        from monitor.runner import measurement_check
        t=instant('2026-09-25T13:00:00')
        parameters=replace(Adopted(),source_stale_minutes=20,latency_min_deliveries=6)
        for deliveries,seconds,state in ((5,1201,'held'),(6,1200,'held'),(6,1201,'alert')):
            with self.subTest(deliveries=deliveries,seconds=seconds):
                lag: dict[str, int | float]={**ingestion()};lag.update(pageview_deliveries=deliveries,pageview_median_lag_seconds=seconds)
                value=object_value(measurement_check(Measurement(parameters),Snapshot(ingestion=lag),t,t,[]))
                self.assertEqual(value['state'],state)
                self.assertEqual('pageview_ingestion_source_lag' in array_value(value['reasons']),state=='alert')
