"""Offline mechanics, boundary conditions, and deliberately adverse fixtures."""
import json
import hashlib
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from collections.abc import Sequence
from typing import TYPE_CHECKING, Never, TypedDict, Unpack, override
from unittest.mock import patch

if TYPE_CHECKING:
    from replay.records import Simulations, HealthData, ReplayData, SimulationRecord, HealthAlert
    from replay.semantics import Event, Order
    from monitor.core.detectors import CvrResult, TrafficResult, MeasurementResult

from monitor.core.timegrid import PT, UTC, checks, cohort_bounds, midnight, ticks
from replay.semantics import visible, classify
from monitor.core.detectors import (STATES, Calibration, Measurement, Adopted, SourceHealth,
                                    cvr, pooled, traffic, order_outage, watchdog, result)
from monitor.core.incidents import Incidents
from replay.simulations import monitor_failure, source_failure, zero_orders
from replay.extract import query, save_result
from monitor.decode import loads
from golden_support import json_object, json_array, string_value


class EventChanges(TypedDict, total=False):
    timestamp: datetime
    created_at: datetime
    uuid: str
    event: str
    order_id: object
    meta: object
    screen: object
    country: object
    in_app: object


def missing_key(test: unittest.TestCase, key: str) -> Never:
    test.fail(f'expected {key!r} in replay test result')


def number_value(value: object) -> int | float:
    if not isinstance(value, (int, float)):
        raise AssertionError('expected a number in replay fixture')
    return value


def integer_value(value: object) -> int:
    if not isinstance(value, int):
        raise AssertionError('expected an integer in replay fixture')
    return value


def health_row(**changes: int) -> dict[str, int]:
    row=dict(orders_3h=20,matched_orders_3h=18,buyers_3h=18,linked_buyers_3h=17,
             pageviews_30m=200,cart_people_60m=25,eg_orders_60m=10)
    return dict(row,**changes)


def source(tick: int) -> SourceHealth:
    return SourceHealth(tick,ingestion_probe_at=tick)


class ScheduleTests(unittest.TestCase):
    def test_normal_day_has_23_checks_and_no_midnight(self) -> None:
        cs=checks('2026-09-22')
        self.assertEqual(len(cs),23)
        self.assertEqual([t.hour for t in cs],list(range(1,24)))
        self.assertTrue(all(t.minute==5 and t.tzinfo is not None for t in cs))
        self.assertEqual(cohort_bounds(cs[0])[0],midnight('2026-09-22').astimezone(UTC))
        self.assertEqual(cohort_bounds(cs[-1])[1].astimezone(PT).hour,23)

    def test_dst_spring_has_no_invented_hour(self) -> None:
        self.assertEqual(len(list(ticks('2026-03-08'))),23*12)
        self.assertEqual(len(checks('2026-03-08')),22)
        self.assertNotIn(2,[c.hour for c in checks('2026-03-08')])
        for c in checks('2026-03-08'):
            a,b=cohort_bounds(c)
            self.assertLessEqual((b-a).total_seconds(),10800)

    def test_dst_cohort_uses_civil_H_minus_three(self) -> None:
        spring = next(c for c in checks('2026-03-08') if c.hour==4)
        a,b = cohort_bounds(spring)
        self.assertEqual(a.astimezone(PT).hour, 1)
        self.assertEqual((b-a).total_seconds(), 7200)
        fall = next(c for c in checks('2026-11-01') if c.hour==4)
        a,b = cohort_bounds(fall)
        self.assertEqual(a.astimezone(PT).hour, 1)
        self.assertEqual((b-a).total_seconds(), 14400)

    def test_fall_repeated_hour_is_two_instants(self) -> None:
        cs=checks('2026-11-01')
        self.assertEqual(len(cs),24)
        self.assertEqual(len({x.timestamp() for x in cs}),24)
        self.assertEqual([x.fold for x in cs if x.hour==1],[0,1])
        self.assertEqual(len(list(ticks('2026-11-01'))),25*12)


class CutoffTests(unittest.TestCase):
    def __init__(self, methodName: str = 'runTest') -> None:
        super().__init__(methodName)
        self.cut: datetime

    @override
    def setUp(self) -> None:
        self.cut=datetime(2026,9,22,13,5,tzinfo=PT)

    def event(self,**changes: Unpack[EventChanges]) -> "Event":
        base: "Event" = {'event':'$pageview','timestamp':self.cut-timedelta(hours=1),
                         'created_at':self.cut-timedelta(minutes=59),'uuid':'b','country':'US'}
        return {**base,**changes}

    def test_both_arrival_bounds_are_strict(self) -> None:
        self.assertTrue(visible(self.event(),self.cut))
        self.assertFalse(visible(self.event(timestamp=self.cut),self.cut))
        self.assertFalse(visible(self.event(created_at=self.cut),self.cut))
        self.assertFalse(visible(self.event(created_at=self.cut-timedelta(minutes=5)),self.cut,5))

    def test_country_tie_break_and_late_earlier_event(self) -> None:
        us=self.event(uuid='b'); nonus=self.event(uuid='a',country='DE')
        self.assertEqual(classify([us,nonus],self.cut)['classification'],'nonus')
        late=self.event(uuid='a',country='DE',timestamp=self.cut-timedelta(hours=2),created_at=self.cut)
        self.assertEqual(classify([us,late],self.cut)['classification'],'counted')
        self.assertEqual(classify([us,late],self.cut+timedelta(seconds=1))['classification'],'nonus')

    def test_protection_is_any_visible_purchase_in_every_mode(self) -> None:
        bot=self.event(meta=True,screen=True,country='DE')
        purchase=self.event(event='purchase',uuid='p',order_id='synthetic-nonqualifying')
        r=classify([bot,purchase],self.cut)
        self.assertEqual(r['classification'],'counted')
        self.assertTrue(r['protection_diff'])
        self.assertFalse(r['eg_purchase'])
        self.assertEqual(classify([bot,{**purchase,'created_at':self.cut}],self.cut)['classification'],'meta')

    def test_same_day_order_and_evidence(self) -> None:
        purchase=self.event(event='purchase',order_id='synthetic')
        order: "Order" = {'id':'synthetic','created_at':self.cut-timedelta(days=1),'qualifying':True}
        self.assertFalse(classify([purchase],self.cut,[order])['eg_purchase'])
        order['created_at']=self.cut
        self.assertFalse(classify([purchase],self.cut,[order])['eg_purchase'])
        order['created_at']=self.cut-timedelta(minutes=1)
        self.assertTrue(classify([purchase],self.cut,[order])['eg_purchase'])
        prior=self.event(meta=True,timestamp=self.cut-timedelta(days=1))
        self.assertEqual(classify([self.event(),prior],self.cut)['classification'],'counted')

    def test_exclusion_precedence_in_app_unknown_country(self) -> None:
        self.assertEqual(classify([self.event(meta=True,screen=True)],self.cut)['classification'],'meta')
        self.assertEqual(classify([self.event(screen=True,country='DE')],self.cut)['classification'],'screen')
        self.assertEqual(classify([self.event(country='DE',in_app=True)],self.cut)['classification'],'counted')
        self.assertEqual(classify([self.event(country='')],self.cut)['classification'],'counted')


class CVRTests(unittest.TestCase):
    def history(self,n: int=7,k: int=30) -> list[dict[str, int]]:
        return [dict(cohort=1000,converted=k)]*n

    def test_seven_to_thirteen_is_short_fourteen_full(self) -> None:
        self.assertEqual(pooled(self.history(6))['state'],'insufficient_history')
        seven = pooled(self.history(7))
        if 'short_history' not in seven: missing_key(self, 'short_history')
        self.assertTrue(seven['short_history'])
        thirteen = pooled(self.history(13))
        if 'short_history' not in thirteen: missing_key(self, 'short_history')
        self.assertTrue(thirteen['short_history'])
        fourteen = pooled(self.history(14))
        if 'short_history' not in fourteen: missing_key(self, 'short_history')
        self.assertFalse(fourteen['short_history'])
        self.assertEqual(pooled(self.history(6)+[None])['baseline_days'],6)

    def test_raw_z_precedes_phi(self) -> None:
        out=cvr(dict(cohort=1000,converted=0),self.history(),None)
        self.assertEqual(out['state'],'insufficient_calibration')
        if 'calibration_eligible' not in out: missing_key(self, 'calibration_eligible')
        self.assertTrue(out['calibration_eligible'])
        if 'raw_z' not in out: missing_key(self, 'raw_z')
        self.assertIsNotNone(out['raw_z'])

    def test_alert_volume_missing_held_and_degenerate(self) -> None:
        self.assertEqual(cvr(dict(cohort=1000,converted=0),self.history(),2.5)['state'],'alert')
        self.assertEqual(cvr(dict(cohort=100,converted=0),self.history(),2.5)['state'],'insufficient_volume')
        self.assertEqual(cvr(None,self.history(),2.5)['state'],'missing_data')
        held=cvr(dict(cohort=1000,converted=0),self.history(),2.5,held=True)
        self.assertEqual(held['state'],'held')
        if 'calibration_eligible' not in held: missing_key(self, 'calibration_eligible')
        self.assertFalse(held['calibration_eligible'])
        for k in (0,1000):
            out=cvr(dict(cohort=1000,converted=0),self.history(k=k),2.5)
            self.assertEqual(out['state'],'insufficient_calibration')
            if 'calibration_eligible' not in out: missing_key(self, 'calibration_eligible')
            self.assertFalse(out['calibration_eligible'])

    def test_expected_gate_and_watch(self) -> None:
        low=cvr(dict(cohort=100,converted=10),self.history(),2.5)
        if 'calibration_eligible' not in low: missing_key(self, 'calibration_eligible')
        self.assertFalse(low['calibration_eligible'])
        # 30 expected; +24 gives z 2.81, +80%.
        self.assertEqual(cvr(dict(cohort=1000,converted=54),self.history(),2.5)['state'],'watch')
        self.assertEqual(cvr(dict(cohort=1000,converted=30),self.history(),2.5)['state'],'ok')


class CalibrationTests(unittest.TestCase):
    def fill(self,c: Calibration,at: datetime,count: int=20) -> None:
        for i in range(count):
            c.add(at-timedelta(minutes=i+1),{'state':'ok','calibration_eligible':True,'raw_z':(-1 if i%2 else 1)})

    def test_monday_freeze_no_future_data_and_carry_forward(self) -> None:
        c=Calibration(); monday=midnight('2026-09-21')
        self.fill(c,monday)
        c.add(monday+timedelta(hours=1),{'state':'ok','calibration_eligible':True,'raw_z':10000})
        self.assertEqual(c.midnight(monday),2.5)
        self.assertEqual(c.freezes[-1]['eligible_z'],20)
        self.assertEqual(c.midnight(midnight('2026-10-12')),2.5)
        self.assertEqual(c.freezes[-1]['action'],'carry_forward')

    def test_bootstrap_defaults_on_and_can_be_disabled(self) -> None:
        at=midnight('2026-09-17')
        a=Calibration(False); b=Calibration()
        for c in (a,b): self.fill(c,at)
        self.assertIsNone(a.midnight(at))
        self.assertEqual(b.midnight(at),2.5)
        self.assertEqual(b.freezes[-1]['action'],'bootstrap')
        b.records=[(at,100), (at,-100)]*10
        self.assertEqual(b.midnight(at+timedelta(days=1)),2.5)
        self.assertGreater(number_value(b.midnight(midnight('2026-09-21'))),2.5)

    def test_new_calibration_after_reset_bootstraps_again(self) -> None:
        at=midnight('2026-09-24')
        c=Calibration(); self.fill(c,at,19)
        self.assertIsNone(c.midnight(at))
        c.add(at,{'state':'ok','calibration_eligible':True,'raw_z':1})
        self.assertEqual(c.midnight(at+timedelta(days=1)),2.5)
        self.assertEqual(c.freezes[-1]['action'],'bootstrap')

    def test_twenty_gate_and_exclusion_of_held_scores(self) -> None:
        c=Calibration();at=midnight('2026-09-21'); self.fill(c,at,19)
        c.add(at-timedelta(hours=1),{'state':'held','calibration_eligible':False,'raw_z':2})
        self.assertIsNone(c.midnight(at))
        self.assertEqual(c.freezes[-1]['action'],'insufficient_calibration')


class DetectorTests(unittest.TestCase):
    def test_traffic_requires_all_seven_and_volume(self) -> None:
        self.assertEqual(traffic(None,[200]*7)['state'],'missing_data')
        self.assertEqual(traffic(20,[200]*6)['state'],'insufficient_history')
        self.assertEqual(traffic(20,[200]*6+[None])['state'],'insufficient_history')
        self.assertEqual(traffic(20,[100]*7)['state'],'insufficient_volume')
        surge = traffic(500,[200]*7)
        if 'direction' not in surge: missing_key(self, 'direction')
        self.assertEqual(surge['direction'],'surge')
        collapse = traffic(80,[200]*7)
        if 'direction' not in collapse: missing_key(self, 'direction')
        self.assertEqual(collapse['direction'],'collapse')
        self.assertEqual(traffic(200,[200]*7)['state'],'ok')

    def test_capture_id_unavailable_is_a_failure_in_all_modes(self) -> None:
        r=Measurement().evaluate(health_row(),source(300),300,False,[200]*7)
        self.assertEqual(r['state'],'alert')
        if 'severity' not in r: missing_key(self, 'severity')
        self.assertEqual(r['severity'],'P1')
        if 'capture_state' not in r: missing_key(self, 'capture_state')
        self.assertEqual(r['capture_state'],'unavailable')
        if 'holds_cvr' not in r: missing_key(self, 'holds_cvr')
        self.assertTrue(r['holds_cvr'])
        if 'capture' not in r: missing_key(self, 'capture')
        self.assertIsNone(r['capture'])

    def test_capture_severity_by_order_volume(self) -> None:
        for orders,matched,severity in ((1,0,'P2'),(13,7,'P2'),(19,11,'P2'),
                                        (20,12,'P1'),(54,26,'P1')):
            with self.subTest(orders=orders):
                r=Measurement().evaluate(health_row(orders_3h=orders,matched_orders_3h=matched),
                                         source(300),300,True,[200]*7)
                if 'reasons' not in r: missing_key(self, 'reasons')
                self.assertEqual(r['reasons'],['capture_below_floor'])
                if 'severity' not in r: missing_key(self, 'severity')
                self.assertEqual(r['severity'],severity)
                if 'holds_cvr' not in r: missing_key(self, 'holds_cvr')
                self.assertTrue(r['holds_cvr'])
        r=Measurement(Adopted(capture_p1_orders=40)).evaluate(
            health_row(matched_orders_3h=12),source(300),300,True,[200]*7)
        if 'severity' not in r: missing_key(self, 'severity')
        self.assertEqual(r['severity'],'P2')
        # Source failure overrides the low-volume capture severity.
        r=Measurement().evaluate(health_row(orders_3h=13,matched_orders_3h=9),
                                 SourceHealth(0,ingestion_probe_at=0),601,True,[200]*7)
        if 'severity' not in r: missing_key(self, 'severity')
        self.assertEqual(r['severity'],'P1')

    def test_pageview_loss_adopted_volume_and_ratio_boundaries(self) -> None:
        for expected,observed,state in ((174,25,'ok'),(199,0,'ok'),(200,30,'alert'),(200,31,'ok')):
            with self.subTest(expected=expected,observed=observed):
                r=Measurement().evaluate(health_row(pageviews_30m=observed),
                                         source(300),300,True,[expected]*7)
                self.assertEqual(r['state'],state)
                if state=='alert':
                    if 'reasons' not in r: missing_key(self, 'reasons')
                    self.assertEqual(r['reasons'],['pageview_loss_availability_check'])
                    if 'severity' not in r: missing_key(self, 'severity')
                    self.assertEqual(r['severity'],'P2')

    def test_linkage_and_pageview_loss(self) -> None:
        for changes,reason in ((dict(linked_buyers_3h=5),'degraded_linkage'),
                               (dict(pageviews_30m=30),'pageview_loss_availability_check')):
            r=Measurement().evaluate(health_row(**changes),source(300),300,True,[200]*7)
            if 'reasons' not in r: missing_key(self, 'reasons')
            self.assertIn(reason,r['reasons'])
            if 'severity' not in r: missing_key(self, 'severity')
            self.assertEqual(r['severity'],'P2')
        r=Measurement().evaluate(health_row(pageviews_30m=0),source(300),300,True,[20]*7)
        self.assertEqual(r['state'],'ok')

    def test_stale_operational_source_independent_of_orders(self) -> None:
        stale=SourceHealth(0,ingestion_probe_at=0)
        r=Measurement().evaluate(health_row(),stale,601,True,[200]*7)
        if 'severity' not in r: missing_key(self, 'severity')
        self.assertEqual(r['severity'],'P1')
        self.assertEqual(order_outage(health_row(eg_orders_60m=0),source(601),601)['state'],'alert')
        self.assertEqual(order_outage(health_row(eg_orders_60m=0),stale,601)['state'],'missing_data')
        self.assertEqual(order_outage(health_row(eg_orders_60m=0,cart_people_60m=19),source(601),601)['state'],'insufficient_volume')

    def test_recovery_hysteresis_missing_resets_streak(self) -> None:
        m=Measurement();_ = m.evaluate(health_row(matched_orders_3h=0),source(0),0,True,[200]*7)
        self.assertEqual(m.evaluate(health_row(),source(300),300,True,[200]*7)['state'],'held')
        self.assertEqual(m.evaluate(None,source(600),600,True,[200]*7)['state'],'missing_data')
        self.assertEqual(m.evaluate(health_row(),source(900),900,True,[200]*7)['state'],'held')
        self.assertEqual(m.evaluate(health_row(),source(1200),1200,True,[200]*7)['state'],'held')
        self.assertEqual(m.evaluate(health_row(),source(1500),1500,True,[200]*7)['state'],'ok')

    def test_explicit_states_and_watchdog_boundary(self) -> None:
        self.assertEqual(STATES,{'ok','watch','alert','held','insufficient_history',
                                 'insufficient_calibration','insufficient_volume','missing_data'})
        with self.assertRaises(ValueError):_ = result('healthy')
        self.assertEqual(watchdog(900,0)['state'],'ok')
        self.assertEqual(watchdog(901,0)['state'],'alert')
        delivery = watchdog(900,900,0,3)
        if 'delivery_path' not in delivery: missing_key(self, 'delivery_path')
        self.assertEqual(delivery['delivery_path'],'independent_watchdog')


class IncidentTests(unittest.TestCase):
    def test_cvr_last_breach_grouping_recovery_and_reopening(self) -> None:
        i=Incidents('strict'); low: "CvrResult" = {'state': 'alert', 'direction': 'low'}
        _ = i.evaluate('cvr',0,low);_ = i.evaluate('cvr',5*3600,low);_ = i.evaluate('cvr',10*3600,low)
        self.assertEqual(len(i.items),1)
        _ = i.evaluate('cvr',17*3600,{'state': 'held'})
        self.assertEqual(i.items[0]['state'],'open')
        _ = i.evaluate('cvr',18*3600,{'state': 'missing_data'})
        self.assertEqual(i.items[0]['state'],'open')
        _ = i.evaluate('cvr',19*3600,{'state': 'ok'})
        self.assertEqual(i.items[0]['state'],'recovered')
        _ = i.evaluate('cvr',20*3600,low)
        self.assertEqual(len(i.items),2)

    def test_traffic_requires_consecutive_daytime_and_links_forward(self) -> None:
        i=Incidents('strict'); collapse: "TrafficResult" = {'state': 'alert', 'direction': 'collapse'}
        at=datetime(2026,9,22,7,5,tzinfo=PT);t=int(at.timestamp())
        _ = i.evaluate('traffic',t,collapse,at)
        self.assertEqual(len(i.items),0)
        _ = i.evaluate('traffic',t+3600,collapse,at+timedelta(hours=1))
        self.assertEqual(len(i.items),1)
        _ = i.evaluate('cvr',t+7200,{'state': 'alert', 'direction': 'low'})
        self.assertEqual(len(i.items),1);self.assertEqual(i.items[0]['detectors'],['traffic','cvr'])
        _ = i.evaluate('traffic',t+10800,{'state': 'alert', 'direction': 'surge'},at+timedelta(hours=3))
        self.assertEqual(len(i.items),1)

    def test_missing_breaks_traffic_streak_surge_never_standalone(self) -> None:
        i=Incidents('any_purchase');at=datetime(2026,9,22,7,5,tzinfo=PT)
        values: list["TrafficResult"] = [{'state': 'alert', 'direction': 'collapse'},{'state': 'missing_data'},{'state': 'alert', 'direction': 'collapse'},{'state': 'alert', 'direction': 'surge'}]
        for h,v in enumerate(values):
            _ = i.evaluate('traffic',h*3600,v,at+timedelta(hours=h))
        self.assertEqual(i.items,[])

    def test_opposite_directions_are_separate_and_measurement_escalates(self) -> None:
        i=Incidents('strict')
        _ = i.evaluate('cvr',0,{'state': 'alert', 'direction': 'low'})
        _ = i.evaluate('cvr',3600,{'state': 'alert', 'direction': 'high'})
        self.assertEqual(len(i.items),2)
        _ = i.evaluate('measurement',0,{'state': 'alert', 'severity': 'P2'})
        _ = i.evaluate('measurement',300,{'state': 'alert', 'severity': 'P1'})
        self.assertEqual(i.events[-1]['action'],'escalation')
        _ = i.evaluate('measurement',600,{'state': 'held'})
        self.assertEqual(i.items[-1]['state'],'open')
        _ = i.evaluate('measurement',900,{'state': 'ok'})
        self.assertEqual(i.items[-1]['state'],'recovered')


class SQLAndSimulationTests(unittest.TestCase):
    def test_saved_extract_and_manifest_bytes_match_pre_migration_capture(self) -> None:
        rows = 'tick|cohort\n' + '\n'.join(f'{int(t.timestamp())}|0' for t in checks('2026-09-22'))
        with tempfile.TemporaryDirectory() as tmp, patch('replay.extract.ROOT', Path(tmp)):
            root = Path(tmp)
            (root / 'data').mkdir()
            _ = (root / 'queries.sql').write_bytes(Path('replay/queries.sql').read_bytes())
            path = save_result('hourly', '2026-09-22', 0, rows)
            # Both hashes captured by running HEAD's save_result before this change.
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),
                             '860ae4e26575a3698442c11d1904ab58baf3cd7b8010d5b9a1969ff8c7b9066a')
            self.assertEqual(hashlib.sha256((root / 'data' / 'manifest.json').read_bytes()).hexdigest(),
                             'ed26bec1ee991ed1bea6f6d20acc7381299606f85ceb6e803094fb0f42d61d9b')

    def test_sql_cutoffs_and_full_exclusion(self) -> None:
        sql=query('hourly','2026-09-22',15)
        for text in ('created_at < fromUnixTimestamp(g.1 - 900)', 'tuple(e.timestamp, e.uuid)',
                     "multiIf(bought_any, 'counted'", '-- BEGIN meta_prefixes', 'legacy_resource_id',
                     "beauty-co-posthog-2026-09-21-r2", 'conv_eg', 'protection_diff'):
            self.assertIn(text,sql)
        self.assertNotIn('{hourly_grid}',sql)
        self.assertIn('uniqExactIf',query('health','2026-09-22',0))

    def test_import_rejects_missing_and_duplicate_ticks(self) -> None:
        rows=[f'{int(t.timestamp())}|0' for t in checks('2026-09-22')]
        with tempfile.TemporaryDirectory() as tmp, patch('replay.extract.ROOT',Path(tmp)):
            root=Path(tmp); data=root/'data'; data.mkdir()
            _ = (root/'queries.sql').write_bytes(Path('replay/queries.sql').read_bytes())
            for case,items in (('duplicate',rows+rows[:1]),('missing',rows[:-1])):
                with self.subTest(case=case), self.assertRaises(ValueError):
                    _ = save_result('hourly','2026-09-22',0,'tick|cohort\n'+'\n'.join(items))
            self.assertEqual(list(data.iterdir()),[])
            path=save_result('hourly','2026-09-22',0,'tick|cohort\n'+'\n'.join(rows))
            self.assertEqual(path.parent,data); self.assertTrue(path.is_file())

    def test_simulations_mechanics_without_real_data(self) -> None:
        data: "HealthData" = {'health':{}}
        for d in ('2026-09-16','2026-09-19','2026-09-22','2026-09-23'):
            at=datetime.fromisoformat(d+'T12:00:00').replace(tzinfo=PT);t=int(at.timestamp())
            for n in range(14):
                data['health'][t+n*300]=dict(health_row(),last_order=t-1)
        results=zero_orders(data)
        self.assertTrue(all(x['result']=='pass' for x in results))
        def alert_delay(record: "SimulationRecord") -> float:
            if 'first_alert' not in record: missing_key(self, 'first_alert')
            first = record['first_alert']
            if first is None: self.fail('expected a first alert in zero-orders simulation')
            if 'delay_minutes' not in first: missing_key(self, 'delay_minutes')
            return first['delay_minutes']

        self.assertTrue(all(alert_delay(x)<=65 for x in results[:4]))
        self.assertTrue(all(x['result']=='pass' for x in monitor_failure()+source_failure()))


class EngineOrderingTests(unittest.TestCase):
    def test_measurement_precedes_cvr_at_same_instant(self) -> None:
        from replay.engine import run
        at=datetime(2026,9,23,13,5,tzinfo=PT); tick=int(at.timestamp())
        rows={}
        for n in range(8):
            t=int((at-timedelta(days=n)).timestamp())
            rows[t]=dict(cohort=1000,cohort_all=1000,conv_eg=0 if n==0 else 30,
                         conv_any=0 if n==0 else 30,conv_eg_all=0,conv_any_all=0,
                         excl_meta=0,excl_screen=0,excl_nonus=0,protection_diff=0,traffic=1000)
        data: "ReplayData" = {'hourly': rows, 'health': {tick:health_row(matched_orders_3h=0)},
                              'diagnostics': {}, 'ingestion': {tick: {name+suffix:0
                                  for name in ('pageview','purchase','cart')
                                  for suffix in ('_deliveries','_median_lag_seconds')}}}
        with patch('replay.engine.days',return_value=[at.date()]),patch('replay.engine.ticks',return_value=[at]):
            out=run(data,phi_override=2.5)
        check=next(c for c in out['checks'] if c['detector']=='cvr')
        self.assertEqual(check['state'],'held')
        if 'raw_z' not in check: missing_key(self, 'raw_z')
        self.assertLess(number_value(check['raw_z']),-3)
        self.assertEqual([i['detector'] for i in out['incidents']],['measurement'])

    def test_ingestion_median_requires_five_and_ignores_one_outlier(self) -> None:
        import statistics
        def evaluate(samples: Sequence[int]) -> "MeasurementResult":
            lag: dict[str, int | float] = {name+suffix:0 for name in ('pageview','purchase','cart')
                 for suffix in ('_deliveries','_median_lag_seconds')}
            lag['purchase_deliveries']=len(samples)
            lag['purchase_median_lag_seconds']=statistics.median(samples) if samples else 0
            return Measurement().evaluate(health_row(),source(300),300,True,[200]*7,lag)
        for samples in ([],[10000],[10000]*4):
            out=evaluate(samples)
            self.assertEqual(out['state'],'ok')
            if 'latency_evidence' not in out: missing_key(self, 'latency_evidence')
            self.assertEqual(out['latency_evidence']['purchase']['state'],'unavailable')
            self.assertIsNone(out['latency_evidence']['purchase']['median_lag_seconds'])
        # A single queued/offline event among many prompt deliveries must not page.
        out=evaluate([3]*8+[10000])
        self.assertEqual(out['state'],'ok')
        if 'latency_evidence' not in out: missing_key(self, 'latency_evidence')
        self.assertEqual(out['latency_evidence']['purchase']['median_lag_seconds'],3)
        # A majority-late window has independent sufficient delivery evidence.
        out=evaluate([3]*4+[10000]*5)
        self.assertEqual(out['state'],'alert')
        if 'reasons' not in out: missing_key(self, 'reasons')
        self.assertIn('purchase_ingestion_source_lag',out['reasons'])
        if 'severity' not in out: missing_key(self, 'severity')
        self.assertEqual(out['severity'],'P1')
        self.assertEqual(evaluate([600]*5)['state'],'ok')
        self.assertEqual(evaluate([600]*3+[601]*3)['state'],'alert')

    def test_sql_exports_only_scalar_exact_medians(self) -> None:
        sql=query('ingestion','2026-09-16',5)
        self.assertNotIn('argMaxIf',sql)
        self.assertIn('arraySort(groupArrayIf',sql)
        self.assertIn('purchase_lags[intDiv(length(purchase_lags) + 1, 2)]',sql)
        self.assertIn('purchase_lags[intDiv(length(purchase_lags) + 2, 2)]',sql)
        final=sql[sql.index('SELECT grid.tick'):]
        self.assertNotIn('purchase_lags',final)
        self.assertIn('purchase_median_lag_seconds',final)
        self.assertNotIn('timestamp >=', sql)


class SavedAggregateTests(unittest.TestCase):
    def test_replay_record_values_and_key_order_match_pre_migration_capture(self) -> None:
        from replay.engine import load_data, run
        from replay.reporting import acceptance, compact, compact_acceptance, sensitivity_summary, review_incidents

        # Captured before changing constructors; unsorted JSON pins insertion order.
        expected = {
            0: ('2e4465ca8823a1e9f679f0903759f095d089ae060239fafd59be88dfbdb7252f',
                ('cca0ff3b3ebbc62801a5b899c2a2f15f0bf3665d56fbba9491838c8ed9dd97cd', 'e02908aa1e512e89f2432921c76d582fc08310cdec791d740917dc2f2cb0c3bf'),
                ('9b56631c60b700324ce939b55a8eb9ae526e8ae83e0c43960fa19d4b04f396c2', '4e4196e78f1ac1cb5987ce10f4c966d758e825b7aa714669be27c1d4a4ff37b0')),
            5: ('aed6bcc8a351450d9d4f776d6e2aa6168e73f944ca1266163808cb9aba8dcc5f',
                ('4cffa1db08ce164fb69ac0d2cd1cd0238c5cb6e166fd77ea91f858f2c096a6c6', '8a9b4dc9447f9f7021c5ccb0bfc4af9ef76adebfa4881a71af6853871e9da9e7'),
                ('4020fe9b15fd3522a0376c8f1c3971da2210e606d15b01e1c9fc3f03c97b65fc', '569577e5e9a43c5f7e6d59aacb83e9c48070e168d0d6c392a7d5b90b9833cfca')),
            15: ('bcbde272ff3f7e7f661b5dd3f71646de1de486b273f99f5e525a84e9a698201b',
                 ('8b2af2fa561718c8b322d5996f4242875010c48df0c446850fa03b735288c014', '81de2856f5115afb23fcae08fc68dc33dae77aff60df2c5374f9f414e676535c'),
                 ('92f6707de0be2b122d7523b31b8233bf22593ea958edda82e4ac7ae3c5320eb5', '40efa1f711eece12af7abe51f928109479e8bee42f7b38faab11b38377ed1b2b')),
        }

        def digest(value: object) -> str:
            return hashlib.sha256(json.dumps(value, separators=(',', ':'), allow_nan=False).encode()).hexdigest()

        for delay, (simulation_hash, strict_hashes, comparison_hashes) in expected.items():
            data = load_data(delay)
            simulations: "Simulations" = {'zero_orders': zero_orders(data), 'watchdog': monitor_failure(),
                           'source_staleness': source_failure()}
            self.assertEqual(digest(simulations), simulation_hash)
            for mode, (run_hash, report_hash) in zip(('strict', 'any_purchase'), (strict_hashes, comparison_hashes)):
                with self.subTest(delay=delay, mode=mode):
                    result = run(data, mode)
                    table = acceptance(result, simulations)
                    self.assertEqual(digest(result), run_hash)
                    self.assertEqual(digest([table, compact_acceptance(table), compact(result),
                                             sensitivity_summary(result, result), review_incidents(result)]), report_hash)

    def test_primary_replay_outputs_stay_byte_identical(self) -> None:
        from replay.engine import load_data,run
        from replay.reporting import write_checks
        data=load_data()
        with tempfile.TemporaryDirectory() as tmp:
            for mode in ('strict','any_purchase'):
                replay=run(data,mode)
                self.assertTrue(replay['incidents'])
                self.assertTrue(all(i['channel']=='C0EXAMPLE01' for i in replay['incidents']))
                write_checks(replay,Path(tmp))
                name=mode+'-checks.tsv'
                self.assertEqual((Path(tmp)/name).read_bytes(),(Path('replay/output')/name).read_bytes())

    def test_manifest_and_all_daily_grids_are_complete_and_untampered(self) -> None:
        import hashlib
        from replay.engine import DATA, days
        manifest=json_object(loads((DATA/'manifest.json').read_text()))
        self.assertEqual(len(manifest),240)
        for day in days():
            entries=[(name,json_object(m)) for name,m in manifest.items() if json_object(m)['day']==str(day)]
            self.assertEqual(len(entries),10)
            for name,m in entries:
                self.assertTrue(m['complete'])
                self.assertEqual(hashlib.sha256((DATA/name).read_bytes()).hexdigest(),m['data_sha256'])
                self.assertEqual(hashlib.sha256(query(string_value(m['kind']),str(day),integer_value(m['delay_minutes'])).encode()).hexdigest(),m['query_sha256'])

    def test_aggregate_invariants_and_both_daily_reconciliations(self) -> None:
        import csv
        from replay.engine import DATA, load_data
        for delay in (0,5,15):
            data=load_data(delay)
            self.assertEqual(len(data['hourly']),552)
            self.assertEqual(len(data['health']),6912)
            self.assertEqual(len(data['ingestion']),6912)
            for row in data['hourly'].values():
                self.assertLessEqual(row['conv_eg'],row['conv_any'])
                self.assertLessEqual(row['conv_any'],row['cohort'])
                self.assertEqual(row['cohort_all'],row['cohort']+row['excl_meta']+row['excl_screen']+row['excl_nonus'])
            for row in data['health'].values():
                self.assertLessEqual(row['matched_orders_3h'],row['orders_3h'])
                self.assertLessEqual(row['linked_buyers_3h'],row['buyers_3h'])
        for day in ('2026-09-22','2026-09-23'):
            values: list[int] = []
            for name,field in (('alert-cvr-daily','purchasers'),('orders-buyers-health-daily','alert_purchasers_matched')):
                with (DATA/f'validation-{name}-{day}.tsv').open() as f:
                    values.append(int(next(csv.DictReader(f,delimiter='\t'))[field]))
            self.assertEqual(*values)


class CompactEvidenceTests(unittest.TestCase):
    def test_alert_runs_preserve_counts_gaps_keys_and_extrema(self) -> None:
        from replay.reporting import alert_runs
        rows: "list[HealthAlert]" = [{'tick': t, 'time': datetime.fromtimestamp(t,PT).isoformat(),
                                     'detector': 'measurement', 'incident_id': 'test',
                                     'severity': 'P1', 'state': 'alert', 'capture': c,
                                     'reasons': ['capture_below_floor']}
                                    for t,c in ((0,.6),(300,.4),(900,.5))]
        rows.append({**rows[-1], 'tick': 1200, 'severity': 'P2'})
        runs=alert_runs(rows)
        self.assertEqual([r['count'] for r in runs],[2,1,1])
        self.assertEqual(sum(r['count'] for r in runs),len(rows))
        self.assertEqual(runs[0]['peak_values']['capture'],{'min':.4,'max':.6})
        self.assertEqual(runs[0]['cadence_seconds'],300)
        self.assertEqual(runs[-1]['severity'],'P2')

    def test_primary_compaction_retains_all_actions_and_alerts(self) -> None:
        from replay.engine import run,load_data
        from replay.reporting import compact
        data=load_data()
        for mode in ('strict','any_purchase'):
            original=run(data,mode);out=compact(original)
            self.assertTrue(original['bootstrap'])
            self.assertEqual(original['parameters'],Adopted().report())
            self.assertNotIn('alerts',out);self.assertNotIn('checks',out)
            self.assertEqual(sum(r['count'] for r in out['alert_runs']),len(original['alerts']))
            self.assertEqual(sum(len(i['lifecycle']) for i in out['incidents']),len(original['intended_notifications']))
            self.assertEqual(len(out['incidents']),len(original['incidents']))

    def test_engine_bootstrap_off_comparison(self) -> None:
        from replay.engine import run,load_data
        data=load_data()
        primary=run(data,'any_purchase');off=run(data,'any_purchase',bootstrap=False)
        self.assertEqual(primary['phi_by_day']['2026-09-17'],2.5)
        self.assertIsNone(off['phi_by_day']['2026-09-17'])
        self.assertFalse(off['bootstrap'])
        self.assertNotIn('bootstrap',[f['action'] for f in off['freezes']])
        self.assertEqual(off['phi_by_day']['2026-09-21'],2.5)

    def test_evidence_adopted_status_and_only_dst_fold_undecided(self) -> None:
        evidence_without_dst_fold=json_object(loads(Path('evidence/corrected-replay-2026-09-24.json').read_text()))
        parameters=json_object(evidence_without_dst_fold['parameters'])
        self.assertEqual(json_object(parameters.pop('dst_baseline_fold'))['status'],'PROPOSED, not decided')
        self.assertNotIn('PROPOSED',json.dumps(evidence_without_dst_fold))
        for name,entry in parameters.items():
            if name in ('history_bridge','six_day_counterfactual'):
                self.assertIn('comparison; used for Sep 22 historical acceptance',string_value(json_object(entry)['status']))
            else:
                self.assertEqual(string_value(json_object(entry)['status']),'ADOPTED')
        self.assertEqual(len(json_array(evidence_without_dst_fold['open_decisions'])),1)
        self.assertIn('DST',string_value(json_array(evidence_without_dst_fold['open_decisions'])[0]))

    def test_saved_acceptance_and_adopted_incidents(self) -> None:
        evidence=json_object(loads(Path('evidence/corrected-replay-2026-09-24.json').read_text()))
        acceptance=next(e for value in json_array(evidence['acceptance'])
                        if (e := json_object(value))['mode']=='any_purchase'
                        and e['case']=='Sep 22 Meta surge' and e['detector']=='cvr')
        self.assertEqual(acceptance['result'],'pass')
        self.assertTrue(acceptance['traffic_attached'])
        self.assertEqual(json_object(acceptance['first'])['time'],'2026-09-22T13:05:00-07:00')
        for value in json_object(json_object(evidence['sensitivity'])['six_day_counterfactual']).values():
            r = json_object(value)
            first=next(a for value in json_array(r['cvr_alert_runs'])
                       if string_value((a := json_object(value))['first_tick']).startswith('2026-09-22'))
            self.assertEqual(first['first_tick'],'2026-09-22T13:05:00-07:00')
            self.assertEqual((json_object(first['first_values'])['converted'],json_object(first['first_values'])['cohort']),(51,3482))
            self.assertAlmostEqual(number_value(json_object(first['first_values'])['z']),-3.68,places=2)
            incident=next(i for value in json_array(r['incidents'])
                          if (i := json_object(value))['id']==first['incident_id'])
            self.assertEqual(incident['start'],first['first_tick'])
            self.assertIn('traffic',json_array(incident['detectors']))
        for value in json_object(evidence['modes']).values():
            r = json_object(value)
            incidents = [json_object(value) for value in json_array(r['incidents'])]
            measurement=[i for i in incidents if i['detector']=='measurement']
            self.assertEqual(len(measurement),1)
            self.assertEqual(measurement[0]['recovered'],'2026-09-15T12:55:00-07:00')
            self.assertFalse(any(string_value(i['start']).startswith('2026-09-16T00:35') for i in incidents))
            self.assertFalse(any(string_value(i['start']).startswith('2026-09-19T23:35') for i in incidents))

    def test_evidence_is_compact_and_references_existing_detail(self) -> None:
        path=Path('evidence/corrected-replay-2026-09-24.json')
        self.assertLess(path.stat().st_size,750_000)
        evidence=json_object(loads(path.read_text()))
        for mode,value in json_object(evidence['modes']).items():
            run = json_object(value)
            self.assertNotIn('checks',run);self.assertNotIn('alerts',run)
            self.assertEqual(sum(number_value(json_object(r)['count']) for r in json_array(run['alert_runs'])),
                             sum(number_value(n) for n in json_object(run['alert_counts']).values()))
            self.assertTrue(Path(string_value(json_object(evidence['detail_files'])[mode])).is_file())



if __name__=='__main__': _ = unittest.main()
