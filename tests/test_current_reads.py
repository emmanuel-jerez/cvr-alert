"""Current-read failures through real adapters and runner; HTTP and clocks are fake."""
from email.message import Message
import io
import json
import re
from http.client import HTTPException, IncompleteRead, RemoteDisconnected
from urllib.error import HTTPError, URLError
from unittest.mock import patch
from monitor.http import HTTP, ReadFailure, DeliveryFailure
from monitor.sources import PostHog, LiveSource, COLUMNS
from monitor.shopify import Shopify, OrderRead
from monitor.runner import run, read, measurement_check
from monitor.core.detectors import Measurement
from monitor.store import is_measurement_result
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, override, final
from urllib.request import Request
from monitor.decode import loads
from monitor.narrowing import is_object
from golden_support import is_json_value
from monitor.dryrun import instant, service
from test_monitor_adapters import Offline, order, token_http

if TYPE_CHECKING:
    from monitor.core.detectors import MeasurementResult
    from monitor.narrowing import JSON, JSONInput
    from monitor.http import ReadFailureEntry
    from monitor.runner import RunResult, CheckRecord
    from monitor.sources import Snapshot
    from monitor.core.detectors import SourceHealth


class TransportTests(Offline):
    def test_transport_evidence_distinguishes_timeout_connection_http_and_json(self) -> None:
        t=instant('2026-09-24T13:00:00')
        headers=Message();headers['Retry-After']='7'
        for failure,kind,status in ((TimeoutError('secret'), 'timeout',None),
                (URLError(TimeoutError('secret')), 'timeout',None),(URLError('secret'),'connection',None),
                (HTTPException('secret'),'connection',None),(RemoteDisconnected('secret'),'connection',None),
                (HTTPError('https://secret.invalid',503,'secret',headers,None),'http',503),
                (io.BytesIO(b'{secret'), 'malformed_response',None)):
            with self.subTest(kind=kind):
                with patch('monitor.http.urlopen',side_effect=failure if isinstance(failure,Exception) else None,
                           return_value=failure):
                    with self.assertRaises(DeliveryFailure) as caught:
                        _=PostHog('secret',HTTP()).read('health',t,OrderRead(t))
                self.assertEqual(caught.exception.kind,kind);self.assertEqual(caught.exception.http_status,status)
                self.assertNotIn('secret',str(caught.exception))
                if status:self.assertEqual(caught.exception.retry_after,7)


def page(nodes: Sequence[Mapping[str, object]]=(), cursor: str | None=None) -> dict[str, object]:
    return {'data':{'orders':{'nodes':list(nodes),'pageInfo':{'hasNextPage':cursor is not None,'endCursor':cursor}}}}


def object_value(value: object) -> Mapping[str, object]:
    if not is_object(value):
        raise AssertionError('expected an object')
    return value


def request_body(request: Request) -> Mapping[str, object]:
    data=request.data
    if not isinstance(data, bytes):
        raise AssertionError('expected JSON request bytes')
    return object_value(loads(data))


def string_value(value: object) -> str:
    if not isinstance(value, str):raise AssertionError('expected text')
    return value


def query_text(body: object) -> str:
    sql=object_value(object_value(body)['query'])['query']
    if not isinstance(sql, str):
        raise AssertionError('expected query text')
    return sql


def empty_page(*args: object, **kwargs: object) -> dict[str, object]:
    _=args,kwargs
    return page()


class EventsHTTP:
    def __init__(self) -> None:
        self.failures: dict[tuple[int, str], list[object]]={}
        self.calls: list[tuple[int, str]]=[]

    def __call__(self, url: str, body: "JSONInput", headers: Mapping[str, str]) -> "JSON":
        value=self.response(url, body, headers)
        if isinstance(value, io.BytesIO):
            raise AssertionError('raw bodies belong to the transport fake')
        return value

    def response(self, url: str, body: object, headers: Mapping[str, str]) -> "JSON | io.BytesIO":
        _=url,headers
        sql=query_text(body)
        kind=('diagnostics' if ' AS top\n' in sql else 'ingestion' if ' AS pageview_deliveries' in sql
              else 'health' if ' AS cart_people_60m' in sql else 'hourly')
        match=re.search(r'arrayJoin\(\[(\d+)\]\)|ARRAY JOIN \[tuple\((\d+),',sql)
        if match is None:raise AssertionError('expected an aggregate tick')
        group=match.group(1) or match.group(2)
        if group is None:raise AssertionError('expected an aggregate tick')
        tick=int(group)
        self.calls.append((tick,kind));queue=self.failures.get((tick,kind),[])
        if queue:
            value=queue.pop(0)
            if isinstance(value,Exception):raise value
            if isinstance(value, io.BytesIO) or is_json_value(value):return value
            raise AssertionError('expected a JSON response or raw body')
        columns=sorted(COLUMNS[kind]);values={c:0 for c in columns};values['tick']=tick
        result: object={'columns':columns,'results':[] if kind=='diagnostics' else [[values[c] for c in columns]]}
        if not is_json_value(result):raise AssertionError('expected a JSON aggregate')
        return result


@final
class CurrentTests(Offline):
    @override
    def __init__(self, methodName: str='runTest') -> None:
        super().__init__(methodName)
        self.tick: int
        self.elapsed: float
        self.sleeps: list[float]
        self.events: EventsHTTP
        self.shop: Shopify
        self.source: LiveSource
        self.posthog: PostHog

    @override
    def setUp(self) -> None:
        super().setUp();self.tick=instant('2026-09-24T13:00:00');self.elapsed=100;self.sleeps=[]
        mono=patch('time.monotonic',side_effect=lambda:self.elapsed);_=mono.start();self.addCleanup(mono.stop)
        sleep=patch('time.sleep',side_effect=self.sleep);_=sleep.start();self.addCleanup(sleep.stop)
        def jitter_value(low: float, high: float) -> float:
            _=high
            return low
        jitter=patch('monitor.http.random.uniform',side_effect=jitter_value);_=jitter.start();self.addCleanup(jitter.stop)
        self.events=EventsHTTP();self.shop=Shopify('fixture-id','fixture-secret',token_http(empty_page),clock=self.wall)
        self.posthog=PostHog('fixture-token',self.events)
        self.source=LiveSource(self.posthog,self.shop,clock=self.wall)

    def wall(self) -> int:return self.tick+int(self.elapsed-100)

    def sleep(self,seconds: float) -> None:self.sleeps.append(seconds);self.elapsed+=seconds

    def source_health(self, snap: "Snapshot") -> "SourceHealth":
        if snap.source is None:self.fail('expected source health')
        return snap.source

    def read_failures(self, value: "MeasurementResult") -> "list[ReadFailureEntry]":
        if 'read_failures' not in value:self.fail('expected read_failures')
        return value['read_failures']

    def measurement(self, value: object) -> "MeasurementResult":
        if not is_json_value(value) or not is_measurement_result(value):
            self.fail('expected a measurement result')
        return value

    def checks(self, value: "RunResult") -> "list[CheckRecord]":
        if value['state'] != 'committed':
            self.fail('expected a committed run')
        return value['checks']

    def evaluate(self) -> "MeasurementResult":
        with service(self.source) as s:
            value=run(self.tick+24,s)
            self.assertEqual(value['state'],'committed')
            measurement=next(v for _,name,v in s.store.checks(s.namespace) if name=='measurement')
            if not is_measurement_result(measurement):self.fail("expected a persisted measurement result")
            return measurement

    def test_non_transient_failure_has_sanitized_evidence_without_retry(self) -> None:
        self.events.failures[self.tick,'health']=[ReadFailure('unexpected aggregate schema')]
        with self.assertLogs(level='WARNING') as logs:value=self.evaluate()
        if 'severity' not in value:self.fail('expected severity')
        self.assertEqual(value['state'],'held');self.assertEqual(value['severity'],None)
        if 'reasons' not in value:self.fail('expected reasons')
        self.assertEqual(value['reasons'],[]);self.assertEqual(self.sleeps,[])
        failures=self.read_failures(value)
        self.assertEqual(failures,[dict(provider='posthog',query_kind='health',error_class='ReadFailure',
            detail_code='aggregate_schema',http_status=None,transport_kind=None,elapsed_s=0,attempt=1,
            retried=False,skip_reason='non_transient',recovered=False,
            retry_after_s=0,retry_wait_s=0,remaining_budget_s=150)])
        self.assertEqual(len(logs.records),1)
        self.assertEqual(loads(logs.records[0].getMessage()),failures[0])

    def test_transient_posthog_retry_recovers_measurement_and_records_failure(self) -> None:
        self.events.failures[self.tick,'health']=[DeliveryFailure(kind='timeout')]
        with self.assertLogs(level='WARNING') as logs:value=self.evaluate()
        self.assertEqual(value['state'],'ok');self.assertEqual(self.sleeps,[10])
        self.assertEqual(self.events.calls.count((self.tick,'health')),2)
        failures=self.read_failures(value)
        failure=failures[0]
        self.assertEqual((failure['transport_kind'],failure['attempt'],failure['retried'],failure['recovered']),('timeout',1,True,True))
        self.assertIsNone(failure['skip_reason']);self.assertEqual(len(logs.records),1)
        self.assertEqual(loads(logs.records[0].getMessage()),failure)

    def test_long_posthog_retry_after_recovers_with_timing_evidence(self) -> None:
        self.events.failures[self.tick,'health']=[DeliveryFailure(kind='http',http_status=503,retry_after=60)]
        with self.assertLogs(level='WARNING') as logs:value=self.evaluate()
        if 'failed_reads' not in value:self.fail('expected failed_reads')
        self.assertEqual(value['state'],'ok');self.assertEqual(value['failed_reads'],[])
        self.assertEqual(self.sleeps,[60])
        failures=self.read_failures(value)
        failure=failures[0]
        self.assertTrue(failure['retried']);self.assertTrue(failure['recovered'])
        self.assertEqual((failure['retry_after_s'],failure['retry_wait_s'],failure['remaining_budget_s']),(60,60,150))
        self.assertEqual(loads(logs.records[0].getMessage()),failure)

    def test_reported_health_and_ingestion_failures_cost_only_the_failed_ticks(self) -> None:
        self.tick=instant('2026-09-30T11:00:00')
        with service(self.source,phi=2.5) as s:
            start=self.tick;states: list[object]=[]
            for offset in range(0,1801,300):
                self.tick=start+offset;self.elapsed=100
                if offset in (0,900):
                    kind='health' if offset==0 else 'ingestion'
                    self.events.failures[self.tick,kind]=[DeliveryFailure(kind='posthog_concurrency',http_status=503,retry_after=61)]
                    with self.assertLogs(level='WARNING'):out=run(self.tick+24,s)
                else:out=run(self.tick+24,s)
                value=self.measurement(next(v for _,name,v in self.checks(out) if name=='measurement'))
                states.append(value['state'])
                if offset==300:self.assertNotEqual(next(v for _,name,v in self.checks(out) if name=='cvr')['state'],'held')
            self.assertEqual(states,['held','ok','ok','held','ok','ok','ok'])
            self.assertEqual(s.store.rows(),[])

    def test_insufficient_remaining_budget_skips_retry(self) -> None:
        self.source.begin(self.tick+24);self.source.deadline=self.elapsed+31
        self.events.failures[self.tick,'health']=[DeliveryFailure(kind='connection')]
        with self.assertLogs(level='WARNING'):snap=read(self.source,self.tick)
        self.assertEqual(self.sleeps,[]);self.assertEqual(self.events.calls.count((self.tick,'health')),1)
        self.assertEqual(snap.read_failures[0]['skip_reason'],'budget')
        self.assertFalse(snap.read_failures[0]['recovered'])

    def test_retry_after_is_respected_or_skipped_above_cap(self) -> None:
        for wait,expected in ((7,[10]),(20,[20]),(30,[30]),(31,[31]),(60,[60]),(61,[])):
            with self.subTest(wait=wait):
                self.sleeps.clear();self.events.calls.clear();self.source.begin(self.wall())
                self.events.failures[self.tick,'health']=[DeliveryFailure(kind='http',http_status=429,retry_after=wait)]
                with self.assertLogs(level='WARNING'):snap=read(self.source,self.tick)
                self.assertEqual(self.sleeps,expected)
                failure=snap.read_failures[0]
                self.assertEqual(failure['recovered'],wait<=60)
                self.assertEqual(failure['skip_reason'],None if wait<=60 else 'retry_after_exceeds_cap')
                self.assertEqual(failure['retry_after_s'],wait)
                self.assertEqual(failure['retry_wait_s'],expected[0] if expected else 0)

    def test_shopify_timeout_restarts_order_read_and_stamps_completion(self) -> None:
        calls: list[Mapping[str, object]]=[];pages=[page([order(9)],'first'),DeliveryFailure(kind='timeout'),
                       page([order(1)],'first'),page([order(1),order(2)])]
        def http(url: str, body: object, headers: Mapping[str, str]) -> object:
            _=url,headers
            calls.append(dict(object_value(object_value(body)['variables'])));self.elapsed+=3
            value=pages.pop(0)
            if isinstance(value,Exception):raise value
            return value
        self.shop.http=token_http(http);self.source.begin(self.tick+24)
        with self.assertLogs(level='WARNING'):result=self.shop.read(self.tick,False,failures=self.source.read_failures)
        self.assertTrue(result.success);self.assertTrue(result.pagination_complete)
        self.assertEqual({oid for oid,_,_ in result.orders},{order(1)['legacyResourceId'],order(2)['legacyResourceId']})
        self.assertEqual(len(result.orders),2);self.assertEqual(result.at,self.tick+22)
        self.assertEqual([c['after'] for c in calls],[None,'first',None,'first'])
        self.assertEqual(len({c['query'] for c in calls}),1)
        self.assertIn("created_at:>='2026-09-24T17:00:00Z'",string_value(calls[0]['query']))
        self.assertEqual(self.sleeps,[10]);failure=self.source.read_failures[0]
        self.assertEqual((failure['provider'],failure['query_kind'],failure['elapsed_s'],failure['recovered']),('shopify','orders',6,True))

    def test_shopify_recovery_reaches_measurement_log(self) -> None:
        pages=[DeliveryFailure(kind='timeout'),page()]
        def http(*args: object) -> object:
            _=args
            value=pages.pop(0)
            if isinstance(value,Exception):raise value
            return value
        self.shop.http=token_http(http)
        with self.assertLogs(level='WARNING'):value=self.evaluate()
        failures=self.read_failures(value)
        self.assertEqual(value['state'],'ok');self.assertEqual(len(failures),1)
        self.assertEqual(failures[0]['provider'],'shopify');self.assertTrue(failures[0]['recovered'])

    def test_restarted_pagination_stops_at_deadline_and_discards_partial_orders(self) -> None:
        calls: list[object]=[]
        def http(url: str, body: object, headers: Mapping[str, str]) -> object:
            _=url,headers
            calls.append(object_value(object_value(body)['variables'])['after'])
            if len(calls)==1:return page([order(9)],'first')
            if len(calls)==2:raise DeliveryFailure(kind='timeout')
            self.elapsed=self.shop.deadline
            return page([order(1)],'restart')
        self.shop.http=token_http(http);self.source.begin(self.tick+24)
        with self.assertLogs(level='WARNING') as logs:result=self.shop.read(self.tick,False,failures=self.source.read_failures)
        self.assertFalse(result.success);self.assertFalse(result.pagination_complete);self.assertEqual(result.orders,[])
        self.assertEqual(calls,[None,'first',None]);self.assertEqual(self.elapsed,self.shop.deadline)
        self.assertEqual(len(logs.records),2);self.assertFalse(any(f['recovered'] for f in self.source.read_failures))
        self.assertEqual(self.source.read_failures[1]['detail_code'],'order_budget')

    def test_complete_shopify_response_at_or_after_deadline_is_accepted(self) -> None:
        for overrun in (0,1):
            with self.subTest(overrun=overrun):
                calls: list[object]=[]
                def http(*args: object) -> object:
                    _=args
                    calls.append(1);self.elapsed=self.shop.deadline+overrun;return page([order(1)])
                self.shop.http=token_http(http);self.source.begin(self.tick+24)
                with self.assertNoLogs(level='WARNING'):result=self.shop.read(self.tick,False,failures=self.source.read_failures)
                self.assertTrue(result.success);self.assertTrue(result.pagination_complete);self.assertEqual(len(result.orders),1)
                self.assertEqual(result.at,self.wall());self.assertEqual(self.source.read_failures,[])
                with self.assertLogs(level='WARNING'):blocked=self.shop.read(self.tick,False,failures=self.source.read_failures)
                self.assertFalse(blocked.success);self.assertEqual(calls,[1]);self.assertEqual(self.sleeps,[])

    def test_exhausted_whole_snapshot_preserves_sanitized_diagnostics(self) -> None:
        self.source.begin(self.tick+24);self.elapsed=self.source.deadline
        with self.assertLogs(level='WARNING') as logs:snap=read(self.source,self.tick)
        value=measurement_check(Measurement(),snap,self.tick,self.wall(),[])
        if 'reasons' not in value:self.fail('expected reasons')
        self.assertEqual(value['state'],'held');self.assertEqual(value['reasons'],[])
        failures=self.read_failures(value)
        self.assertEqual(len(failures),1);self.assertEqual(len(logs.records),1)
        self.assertEqual(failures[0]['detail_code'],'source_budget')
        self.assertEqual((failures[0]['provider'],failures[0]['query_kind']),('source','snapshot'))
        self.assertEqual(loads(logs.records[0].getMessage()),failures[0])
        self.assertEqual(self.events.calls,[]);self.assertEqual(self.sleeps,[])

    def test_three_transient_attempts_hold_without_severity_with_all_diagnostics(self) -> None:
        self.events.failures[self.tick,'health']=[DeliveryFailure(kind='timeout'),DeliveryFailure(kind='http',http_status=503),DeliveryFailure(kind='http',http_status=504)]
        with self.assertLogs(level='WARNING') as logs:value=self.evaluate()
        if 'severity' not in value:self.fail('expected severity')
        if 'reasons' not in value:self.fail('expected reasons')
        self.assertEqual((value['state'],value['severity'],value['reasons']),('held',None,[]))
        self.assertEqual(self.sleeps,[10,15]);self.assertEqual(len(logs.records),3)
        failures=self.read_failures(value)
        self.assertEqual([(f['attempt'],f['retried'],f['recovered'],f['skip_reason']) for f in failures],
                         [(1,True,False,None),(2,True,False,None),(3,False,False,'retry_exhausted')])
        self.assertEqual(failures[1]['http_status'],503)

    def test_same_day_catchup_and_prior_day_history_never_retry(self) -> None:
        self.source.begin(self.tick+24)
        for tick,historical in ((self.tick-3300,False),(self.tick-86400,True)):
            with self.subTest(historical=historical):
                self.events.failures[tick,'health']=[DeliveryFailure(kind='timeout')]
                with self.assertNoLogs(level='WARNING'):
                    snap=self.source.historical(tick,True) if historical else self.source.snapshot(tick,True)
                self.assertIsNone(snap.health);self.assertEqual(snap.read_failures,[])
                self.assertEqual(self.events.calls.count((tick,'health')),1)
        self.assertEqual(self.sleeps,[]);self.assertEqual(self.source.read_failures,[])

    def test_same_day_shopify_catchup_does_not_retry(self) -> None:
        calls: list[object]=[]
        def http(*args: object) -> object:
            _=args
            calls.append(1);raise DeliveryFailure(kind='timeout')
        self.shop.http=token_http(http);self.source.begin(self.tick+24)
        with self.assertNoLogs(level='WARNING'):snap=self.source.snapshot(self.tick-3300,True)
        self.assertFalse(self.source_health(snap).order_poll_success);self.assertEqual(calls,[1]);self.assertEqual(self.sleeps,[])

    def test_active_measurement_needs_three_healthy_ticks_even_with_recovered_retry(self) -> None:
        with service(self.source) as s:
            # Two actual failed evaluations confirm the measurement hold; three attempts
            # within one evaluation still count only once. This brief episode is silent.
            for i in range(2):
                if i:self.tick+=300;self.elapsed=100
                self.events.failures[self.tick,'health']=[DeliveryFailure(kind='timeout') for _ in range(3)]
                with self.assertLogs(level='WARNING'):_=run(self.tick+24,s)
            self.assertEqual(s.store.rows(),[])
            states: list[object]=[]
            for i in range(3):
                self.tick+=300;self.elapsed=100
                self.events.failures[self.tick,'health']=[DeliveryFailure(kind='timeout')]
                with self.assertLogs(level='WARNING'):_=run(self.tick+24,s)
                value=self.measurement(next(v for tick,name,v in s.store.checks(s.namespace) if tick==self.tick and name=='measurement'))
                failures=self.read_failures(value)
                if 'healthy_ticks' not in value:self.fail('expected healthy_ticks')
                self.assertTrue(failures[0]['recovered']);self.assertEqual(value['healthy_ticks'],i+1)
                if 'holds_cvr' not in value:self.fail('expected holds_cvr')
                states.append((value['state'],value['holds_cvr']))
            self.assertEqual(states,[('held',True),('held',True),('ok',False)])
            self.assertEqual(s.store.rows(),[])

    def test_diagnostics_only_failure_does_not_hold_hourly_cvr_or_start_counter(self) -> None:
        self.tick+=300
        self.events.failures[self.tick,'diagnostics']=[DeliveryFailure(kind='timeout') for _ in range(3)]
        with service(self.source) as s:
            with self.assertLogs(level='WARNING'):out=run(self.tick+24,s)
            value=self.measurement(next(v for _,name,v in self.checks(out) if name=='measurement'))
            if 'holds_cvr' not in value:self.fail('expected holds_cvr')
            self.assertEqual(value['state'],'ok');self.assertFalse(value['holds_cvr'])
            if 'failed_reads' not in value:self.fail('expected failed_reads')
            self.assertEqual(value['failed_reads'],[])
            self.assertNotIn('notification_pending',value)
            self.assertNotEqual(next(v for _,name,v in self.checks(out) if name=='cvr')['state'],'held')
            detector=Measurement.from_state(object_value(s.store.load(s.namespace)[2])['measurement'])
            self.assertEqual(detector.source_failure_checks,0);self.assertIsNone(detector.source_failure_tick)
            self.assertEqual(s.store.rows(),[])
            failures=self.read_failures(value)
            self.assertEqual([f['query_kind'] for f in failures],['diagnostics']*3)

    def test_failure_fields_and_logs_are_allowlisted(self) -> None:
        sensitive='https://secret.invalid/?token=fixture-token body-content '+order(9)['id']
        for error in (ReadFailure(sensitive),ValueError(sensitive),ReadFailure('order search filter not understood')):
            self.events.failures[self.tick,'health']=[error]
            with self.assertLogs(level='WARNING') as logs:value=self.evaluate()
            failures=self.read_failures(value)
            failure=failures[0]
            self.assertEqual(set(failure),{'provider','query_kind','error_class','detail_code','transport_kind','http_status',
                                         'elapsed_s','attempt','retried','skip_reason','recovered',
                                         'retry_after_s','retry_wait_s','remaining_budget_s'})
            self.assertIn(failure['detail_code'],('other','search_warning'));self.assertEqual(failure['skip_reason'],'non_transient')
            self.assertEqual(len(logs.records),1);self.assertIsNone(logs.records[0].exc_info)
            self.assertEqual(loads(logs.records[0].getMessage()),failure)
            for secret in ('https://','fixture-token',order(9)['legacyResourceId'],'body-content'):
                self.assertNotIn(secret,json.dumps(failures)+' '.join(logs.output))
        self.assertEqual(self.sleeps,[])

    def test_http_4xx_malformed_and_incomplete_aggregates_never_retry(self) -> None:
        columns=sorted(COLUMNS['health'])
        for failure in (DeliveryFailure(kind='http',http_status=401),DeliveryFailure(kind='malformed_response'),
                {'is_cached':True},{'columns':columns,'results':[]},{'columns':['tick'],'results':[[self.tick]]},
                {'columns':columns,'results':[[0]*len(columns)]}):
            self.events.failures[self.tick,'health']=[failure];self.events.calls.clear()
            with self.assertLogs(level='WARNING'):value=self.evaluate()
            failures=self.read_failures(value)
            self.assertEqual(value['state'],'held');self.assertEqual(failures[0]['skip_reason'],'non_transient')
            self.assertEqual(self.events.calls.count((self.tick,'health')),1)
        self.assertEqual(self.sleeps,[])

    def test_graphql_cost_throttling_does_not_consume_transport_retry(self) -> None:
        throttle={'errors':[{'extensions':{'code':'THROTTLED'}}]}
        pages=[throttle,page([order(9)],'first'),DeliveryFailure(kind='connection'),throttle,page([order(1)])]
        def http(*args: object) -> object:
            _=args
            value=pages.pop(0)
            if isinstance(value,Exception):raise value
            return value
        self.shop.http=token_http(http);self.source.begin(self.tick+24)
        with self.assertLogs(level='WARNING') as logs:result=self.shop.read(self.tick,False,failures=self.source.read_failures)
        self.assertTrue(result.success);self.assertEqual(len(result.orders),1);self.assertEqual(self.sleeps,[1,10,1])
        self.assertEqual(len(logs.records),1);self.assertEqual(len(self.source.read_failures),1)
        self.assertTrue(self.source.read_failures[0]['recovered'])

    def test_retry_after_wait_counts_toward_minimum_allowance(self) -> None:
        self.source.begin(self.tick+24);self.source.deadline=self.elapsed+36
        self.events.failures[self.tick,'health']=[DeliveryFailure(kind='http',http_status=503,retry_after=7)]
        with self.assertLogs(level='WARNING'):snap=read(self.source,self.tick)
        self.assertEqual(snap.read_failures[0]['skip_reason'],'budget');self.assertEqual(self.sleeps,[])

    def test_normal_measurement_log_includes_empty_failures(self) -> None:
        with self.assertNoLogs(level='WARNING'):value=self.evaluate()
        failures=self.read_failures(value)
        self.assertEqual(value['state'],'ok');self.assertEqual(failures,[])

    def test_runner_catchup_does_not_retry_or_pollute_current_failure_log(self) -> None:
        with service(self.source) as s:
            _=run(self.tick+24,s);old=self.tick+300;self.tick+=900
            self.events.failures[old,'health']=[DeliveryFailure(kind='timeout')]
            with self.assertNoLogs(level='WARNING'):_=run(self.tick+24,s)
            self.assertEqual(self.events.calls.count((old,'health')),1);self.assertEqual(self.sleeps,[])
            measurement=[self.measurement(v) for _,name,v in s.store.checks(s.namespace) if name=='measurement']
            self.assertTrue(all(self.read_failures(v)==[] for v in measurement))

    def test_restarted_http_requests_are_clamped_to_remaining_deadline(self) -> None:
        calls: list[object]=[];timeouts: list[float]=[]
        def http(request: Request, timeout: float) -> io.BytesIO:
            self.assertLessEqual(timeout,self.shop.deadline-self.elapsed)
            if request.full_url.endswith('/access_token'):
                value={'access_token':'fixture-token','expires_in':86399}
            else:
                calls.append(object_value(request_body(request)['variables'])['after']);timeouts.append(timeout)
                if len(calls)==1:
                    self.elapsed+=10
                    raise TimeoutError('sensitive-body')
                self.elapsed+=timeout
                value=page([order(1)],'next')
            return io.BytesIO(json.dumps(value).encode())
        self.shop.http=HTTP();self.source.begin(self.tick+24);self.shop.deadline=self.elapsed+50
        with patch('monitor.http.urlopen',side_effect=http),self.assertLogs(level='WARNING'):
            result=self.shop.read(self.tick,False,failures=self.source.read_failures)
        self.assertFalse(result.success);self.assertEqual(result.orders,[])
        self.assertEqual(timeouts,[20,20,10]);self.assertEqual(calls,[None,None,'next'])
        self.assertEqual(self.elapsed,self.shop.deadline);self.assertEqual(self.sleeps,[10])

    def test_shopify_search_schema_and_cursor_errors_never_restart(self) -> None:
        warning=page();warning['extensions']={'search':[{'warnings':[{'message':'sensitive-body'}]}]}
        broken=order();broken['lineItems']['pageInfo']={'hasNextPage':True,'endCursor':None}
        for response,code in ((warning,'search_warning'),({},'order_incomplete'),(page([broken]),'line_cursor')):
            def response_http(*args: object, **kwargs: object) -> object:
                _=args,kwargs
                return response
            self.shop.http=token_http(response_http);self.source.begin(self.tick+24)
            with self.assertLogs(level='WARNING') as logs:result=self.shop.read(self.tick,False,failures=self.source.read_failures)
            self.assertFalse(result.success);self.assertEqual(result.orders,[]);self.assertEqual(self.sleeps,[])
            self.assertEqual(len(logs.records),1);failure=self.source.read_failures[0]
            self.assertEqual((failure['detail_code'],failure['skip_reason']),(code,'non_transient'))

    def test_whole_snapshot_failure_preserves_earlier_recovered_entries(self) -> None:
        self.source.begin(self.tick+24);calls: list[object]=[]
        def clock() -> int:
            calls.append(1)
            if len(calls)>1:raise ReadFailure('sensitive-body')
            return self.wall()
        self.source.clock=clock;self.events.failures[self.tick,'health']=[DeliveryFailure(kind='timeout')]
        with self.assertLogs(level='WARNING') as logs:snap=read(self.source,self.tick)
        value=measurement_check(Measurement(),snap,self.tick,self.wall(),[])
        if 'reasons' not in value:self.fail('expected reasons')
        self.assertEqual(value['state'],'held');self.assertEqual(value['reasons'],[])
        failures=self.read_failures(value)
        self.assertEqual(len(logs.records),1);self.assertEqual(len(failures),1)
        self.assertTrue(failures[0]['recovered'])

    def test_invalid_current_context_json_only_drops_context(self) -> None:
        self.tick+=300
        self.events.failures[self.tick,'diagnostics']=[{'columns':['tick','dimension','top'],
                                                       'results':[[self.tick,'page','sensitive-body']]}]
        with self.assertLogs(level='WARNING'):value=self.evaluate()
        failures=self.read_failures(value)
        self.assertEqual(value['state'],'ok');self.assertEqual(failures[0]['error_class'],'JSONDecodeError')
        self.assertEqual(self.sleeps,[])

    def test_completed_history_ingestion_at_deadline_stays_usable(self) -> None:
        def http(url: str, body: "JSONInput", headers: Mapping[str, str]) -> "JSON":
            response=self.events(url,body,headers)
            if ' AS pageview_deliveries' in query_text(body):self.elapsed=self.source.deadline
            return response
        self.source.events=PostHog('fixture-token',http);self.source.begin(self.tick+24)
        snap=self.source.historical(self.tick-86400)
        self.assertIsNotNone(snap.health);self.assertIsNotNone(snap.ingestion)
        self.assertTrue(self.source_health(snap).ingestion_success);self.assertEqual(snap.read_failures,[])
        self.assertEqual(self.sleeps,[])

    def test_completed_shopify_catchup_page_at_deadline_stays_usable(self) -> None:
        def http(*args: object) -> object:
            _=args
            self.elapsed=self.shop.deadline;return page([order(1)])
        self.shop.http=token_http(http);self.source.begin(self.tick+24)
        with self.assertNoLogs(level='WARNING'):result=self.shop.read(self.tick-300,False)
        self.assertTrue(result.success);self.assertTrue(result.pagination_complete)
        self.assertEqual(len(result.orders),1);self.assertEqual(self.sleeps,[])

    def test_history_cache_keeps_original_payload_shape(self) -> None:
        from monitor.store import SQLiteStore
        from monitor.sources import Snapshot
        store=SQLiteStore();self.addCleanup(store.close);self.source.store=store;self.source.begin(self.tick+24)
        tick=self.tick-86400;snap=self.source.historical(tick)
        payload=store.cache_get(tick,'health',self.source.revision)
        self.assertEqual(set(object_value(payload)),{'health','hourly','ingestion','diagnostics','source','capture_available','reconstructed'})
        calls=len(self.events.calls);self.source.begin(self.tick+24)
        cached=self.source.historical(tick)
        self.assertEqual(cached,snap);self.assertEqual(cached.read_failures,[]);self.assertEqual(len(self.events.calls),calls)
        self.assertIsInstance(cached,Snapshot)


    def test_truncated_posthog_connections_retry_and_record_outcome(self) -> None:
        class BrokenBody(io.BytesIO):
            @override
            def read(self, size: int | None=-1, /) -> bytes:
                _=size
                raise IncompleteRead(b'sensitive-body',10)
        for count,body_failure in ((1,False),(2,False),(3,False),(1,True),(3,True)):
            with self.subTest(failures=count,body=body_failure):
                self.sleeps.clear();self.events.calls.clear()
                self.events.failures[self.tick,'health']=[BrokenBody() if body_failure else IncompleteRead(b'sensitive-body',10) for _ in range(count)]
                def http(request: Request, timeout: float) -> io.BytesIO:
                    _=timeout
                    value=self.events.response(request.full_url,request_body(request),request.headers)
                    return value if isinstance(value,io.BytesIO) else io.BytesIO(json.dumps(value).encode())
                self.posthog.http=HTTP()
                with patch('monitor.http.urlopen',side_effect=http),self.assertLogs(level='WARNING') as logs:value=self.evaluate()
                self.assertEqual(value['state'],'ok' if count<3 else 'held')
                if count==3:
                    if 'severity' not in value:self.fail('expected severity')
                    if 'reasons' not in value:self.fail('expected reasons')
                    self.assertEqual(value['severity'],None);self.assertEqual(value['reasons'],[])
                self.assertEqual(self.events.calls.count((self.tick,'health')),min(count+1,3));self.assertEqual(self.sleeps,[10] if count==1 else [10,15])
                failures=self.read_failures(value)
                self.assertEqual(len(failures),count);self.assertEqual(len(logs.records),count)
                self.assertEqual([f['attempt'] for f in failures],list(range(1,count+1)))
                for failure in failures:
                    self.assertEqual((failure['provider'],failure['query_kind'],failure['error_class']),('posthog','health','DeliveryFailure'))
                    self.assertEqual(failure['transport_kind'],'connection');self.assertEqual(failure['recovered'],count<3)
                self.assertNotIn('sensitive-body',json.dumps(failures)+' '.join(logs.output))

    def test_complete_current_ingestion_at_or_after_deadline_is_accepted(self) -> None:
        for overrun in (0,1):
            with self.subTest(overrun=overrun):
                self.elapsed=100;self.events.calls.clear()
                def http(url: str, body: "JSONInput", headers: Mapping[str, str]) -> "JSON":
                    response=self.events(url,body,headers)
                    if ' AS pageview_deliveries' in query_text(body):self.elapsed=self.source.deadline+overrun
                    return response
                self.source.events=PostHog('fixture-token',http);self.source.begin(self.tick+24)
                with self.assertNoLogs(level='WARNING'):snap=read(self.source,self.tick)
                value=measurement_check(Measurement(),snap,self.tick,self.wall(),[])
                failures=self.read_failures(value)
                self.assertEqual(value['state'],'ok');self.assertEqual(failures,[])
                self.assertEqual(self.events.calls,[(self.tick,'health'),(self.tick,'ingestion')])
                with self.assertRaises(ReadFailure):_=self.source.snapshot(self.tick-300)
                self.assertEqual(len(self.events.calls),2);self.assertEqual(self.sleeps,[])


    def test_transport_failure_at_deadline_does_not_start_retry_or_next_query(self) -> None:
        calls: list[object]=[]
        def http(request: Request, timeout: float) -> io.BytesIO:
            _=request,timeout
            calls.append(1);self.elapsed=self.source.deadline
            raise IncompleteRead(b'sensitive-body',10)
        self.posthog.http=HTTP();self.source.begin(self.tick+24)
        with patch('monitor.http.urlopen',side_effect=http),self.assertLogs(level='WARNING'):snap=read(self.source,self.tick)
        self.assertEqual(calls,[1]);self.assertEqual(self.sleeps,[])
        failure=snap.read_failures[0]
        self.assertEqual((failure['transport_kind'],failure['skip_reason'],failure['retried']),('connection','budget',False))
        self.assertFalse(failure['recovered']);self.assertFalse(self.source_health(snap).ingestion_success)

    def test_posthog_backend_limits_retry_in_success_and_error_http_bodies(self) -> None:
        payloads=[({'error':'Code: 159. TIMEOUT_EXCEEDED secret'},'posthog_timeout'),
                  ({'detail':'TOO_MANY_SIMULTANEOUS_QUERIES secret'},'posthog_concurrency'),
                  ({'error':{'exception_code':202,'message':'secret'}},'posthog_concurrency'),
                  ({'detail':'Too many concurrent queries. secret'},'posthog_concurrency'),
                  ({'detail':'Query timed out. secret'},'posthog_timeout')]
        for payload,kind in payloads:
            for status in (200,400,500):
                with self.subTest(payload=payload,status=status):
                    self.elapsed=100;self.sleeps.clear();self.events.calls.clear()
                    response=payload if status==200 else HTTPError('https://secret.invalid',status,'secret',Message(),io.BytesIO(json.dumps(payload).encode()))
                    self.events.failures[self.tick,'health']=[response]
                    def http(request: Request, timeout: float) -> io.BytesIO:
                        _=timeout
                        value=self.events.response(request.full_url,request_body(request),request.headers)
                        return io.BytesIO(json.dumps(value).encode())
                    self.posthog.http=HTTP()
                    with patch('monitor.http.urlopen',side_effect=http),self.assertLogs(level='WARNING') as logs:
                        value=self.evaluate()
                    self.assertEqual(value['state'],'ok');self.assertEqual(self.sleeps,[10])
                    failures=self.read_failures(value)
                    failure=failures[0]
                    self.assertEqual(failure['transport_kind'],kind);self.assertTrue(failure['recovered'])
                    self.assertEqual(failure['http_status'],None if status==200 else status)
                    self.assertNotIn('secret',json.dumps(failures)+' '.join(logs.output))

    def test_handler_start_bounds_source_budget_and_http_deadline(self) -> None:
        with service(self.source) as s:
            # Fifty seconds spent in cold start / database initialization.
            _=run(self.tick+24,s,started=self.elapsed-50)
            self.assertEqual(self.source.deadline,200)
            self.assertEqual(self.shop.deadline,200)

    def test_posthog_auth_failure_never_retries_even_with_limit_text(self) -> None:
        self.posthog.http=HTTP()
        for status in (401,403):
            error=HTTPError('https://secret.invalid',status,'secret',Message(),io.BytesIO(b'{"detail":"TIMEOUT_EXCEEDED"}'))
            with patch('monitor.http.urlopen',side_effect=error),self.assertLogs(level='WARNING'):
                value=self.evaluate()
            self.assertEqual(value['state'],'held');self.assertEqual(self.sleeps,[])
            failures=self.read_failures(value)
            self.assertTrue(all(f['skip_reason']=='non_transient' for f in failures))

    def test_usable_posthog_results_ignore_timeout_metadata(self) -> None:
        columns=sorted(COLUMNS['health'])
        for field in ('message','detail','type'):
            with self.subTest(field=field):
                response={'columns':columns,'results':[[self.tick if c=='tick' else 0 for c in columns]],
                          field:'Previous query timed out; this query succeeded.'}
                self.events.failures[self.tick,'health']=[response]
                with self.assertNoLogs(level='WARNING'):value=self.evaluate()
                failures=self.read_failures(value)
                self.assertEqual(value['state'],'ok');self.assertEqual(failures,[])
                self.assertEqual(self.sleeps,[])

    def test_posthog_error_code_159_is_transient_even_with_result_lists(self) -> None:
        for with_results in (False,True):
            with self.subTest(with_results=with_results):
                self.elapsed=100;self.sleeps.clear();self.events.calls.clear()
                response: dict[str, object]={'error':True,'code':159}
                if with_results:
                    columns=sorted(COLUMNS['health'])
                    response.update(columns=columns,results=[[self.tick if c=='tick' else 0 for c in columns]])
                self.events.failures[self.tick,'health']=[response]
                with self.assertLogs(level='WARNING'):value=self.evaluate()
                self.assertEqual(value['state'],'ok');self.assertEqual(self.sleeps,[10])
                self.assertEqual(self.events.calls.count((self.tick,'health')),2)
                failures=self.read_failures(value)
                failure=failures[0]
                self.assertEqual(failure['transport_kind'],'posthog_timeout')
                self.assertTrue(failure['retried']);self.assertTrue(failure['recovered'])

    def test_hourly_failure_confirms_hold_and_reports_two_skipped_hourly_checks(self) -> None:
        for next_kind,gap in (('health',300),('hourly',3600)):
            with self.subTest(next_kind=next_kind),service(self.source) as s:
                self.tick=instant('2026-09-24T13:05:00');self.elapsed=100
                self.events.failures[self.tick,'hourly']=[DeliveryFailure(kind='http',http_status=504) for _ in range(3)]
                with self.assertLogs(level='WARNING'):out=run(self.tick+24,s)
                snap=self.source.cache[self.tick,True]
                self.assertIsNotNone(snap.health);self.assertIsNotNone(snap.ingestion)
                value=self.measurement(next(v for _,name,v in self.checks(out) if name=='measurement'))
                if 'notification_pending' not in value:self.fail('expected notification_pending')
                self.assertEqual(value['state'],'held');self.assertTrue(value['notification_pending'])
                if 'failed_reads' not in value:self.fail('expected failed_reads')
                self.assertEqual(value['failed_reads'],['posthog:hourly'])
                if 'capture_state' not in value:self.fail('expected capture_state')
                self.assertEqual(value['capture_state'],'available')
                self.assertEqual(s.store.rows(),[])
                self.tick+=gap;self.elapsed=100
                self.events.failures[self.tick,next_kind]=[DeliveryFailure(kind='http',http_status=504) for _ in range(3)]
                with self.assertLogs(level='WARNING'):out=run(self.tick+24,s)
                value=self.measurement(next(v for at,name,v in self.checks(out) if at==self.tick and name=='measurement'))
                if 'source_failure_checks' not in value:self.fail('expected source_failure_checks')
                self.assertEqual(value['state'],'held');self.assertEqual(value['source_failure_checks'],2)
                if 'failed_reads' not in value:self.fail('expected failed_reads')
                self.assertEqual(value['failed_reads'],['posthog:'+next_kind])
                if next_kind=='hourly':
                    rows=s.store.rows();self.assertEqual(len(rows),1)
                    intent=loads(rows[0]['payload'])
                    if not is_object(intent):self.fail('expected notification object')
                    self.assertEqual(intent.get('detector'),'monitor_read')
                    self.assertEqual(intent.get('action'),'initial')
                    values=intent.get('values')
                    if not is_object(values):self.fail('expected notification values')
                    expected: list[str]=['cvr_checks_paused']
                    self.assertEqual(values.get('reasons'),expected)
                else:self.assertEqual(s.store.rows(),[])

    def test_recovered_hourly_read_does_not_enter_failure_gate(self) -> None:
        self.tick=instant('2026-09-24T13:05:00')
        self.events.failures[self.tick,'hourly']=[DeliveryFailure(kind='timeout')]
        with self.assertLogs(level='WARNING'):value=self.evaluate()
        if 'failed_reads' not in value:self.fail('expected failed_reads')
        self.assertEqual(value['state'],'ok');self.assertEqual(value['failed_reads'],[])
        failures=self.read_failures(value)
        self.assertTrue(failures[0]['recovered'])

    def test_live_source_failed_or_incomplete_shopify_reads_are_gated(self) -> None:
        for success in (False,True):
            with self.subTest(success=success),service(self.source) as s:
                self.tick=instant('2026-09-24T13:00:00');self.elapsed=100
                def incomplete_read(*args: object, **kwargs: object) -> OrderRead:
                    _=args,kwargs
                    return OrderRead(self.wall(),success,False)
                with patch.object(self.shop,'read',side_effect=incomplete_read):
                    for _ in range(2):
                        out=run(self.tick+24,s)
                        value=self.measurement(next(v for _,name,v in self.checks(out) if name=='measurement'))
                        self.assertEqual(value['state'],'held')
                        if 'failed_reads' not in value:self.fail('expected failed_reads')
                        self.assertEqual(value['failed_reads'],['shopify:orders'])
                        self.tick+=300;self.elapsed=100
                self.assertEqual([r['action'] for r in s.store.rows()],['initial'])

    def partial_read_check(self, failed_kind: str, values: Mapping[str, int]) -> "tuple[MeasurementResult, list[str]]":
        successful_kind='ingestion' if failed_kind=='health' else 'health'
        columns=sorted(COLUMNS[successful_kind])
        row={c:0 for c in columns};row.update(tick=self.tick,**values)
        self.events.failures[self.tick,failed_kind]=[DeliveryFailure(kind='timeout') for _ in range(3)]
        self.events.failures[self.tick,successful_kind]=[{'columns':columns,'results':[[row[c] for c in columns]]}]
        with service(self.source) as s:
            with self.assertLogs(level='WARNING'):out=run(self.tick+24,s)
            value=self.measurement(next(v for _,name,v in self.checks(out) if name=='measurement'))
            detector=Measurement.from_state(object_value(s.store.load(s.namespace)[2])['measurement'])
            self.assertTrue(detector.active);self.assertEqual(detector.healthy_ticks,0)
            self.assertEqual(detector.last_tick,self.tick);self.assertEqual(detector.source_failure_checks,1)
            if 'notification_pending' not in value:self.fail('expected notification_pending')
            if 'failed_reads' not in value:self.fail('expected failed_reads')
            self.assertTrue(value['notification_pending']);self.assertEqual(value['failed_reads'],['posthog:'+failed_kind])
            actions=[r['action'] for r in s.store.rows()]
            # Partial inputs must not count as healthy recovery checks.
            for index,expected in enumerate(('held','held','ok') if actions else ('ok','ok','ok'),1):
                self.tick+=300;self.elapsed=100
                out=run(self.tick+24,s)
                recovered=self.measurement(next(v for _,name,v in self.checks(out) if name=='measurement'))
                if 'healthy_ticks' not in recovered:self.fail('expected healthy_ticks')
                self.assertEqual(recovered['state'],expected);self.assertEqual(recovered['healthy_ticks'],index)
            self.assertEqual([r['action'] for r in s.store.rows()],actions+(['recovery'] if actions else []))
            return value,actions

    def test_health_failure_does_not_suppress_usable_ingestion_lag(self) -> None:
        value,actions=self.partial_read_check('health',{'pageview_deliveries':5,'pageview_median_lag_seconds':601})
        if 'severity' not in value:self.fail('expected severity')
        self.assertEqual((value['state'],value['severity']),('alert','P1'))
        if 'reasons' not in value:self.fail('expected reasons')
        self.assertEqual(value['reasons'],['pageview_ingestion_source_lag'])
        if 'latency_evidence' not in value:self.fail('expected latency_evidence')
        self.assertEqual(value['latency_evidence']['pageview']['median_lag_seconds'],601)
        self.assertEqual(actions,['initial'])

    def test_ingestion_failure_does_not_suppress_usable_capture(self) -> None:
        value,actions=self.partial_read_check('ingestion',{'orders_3h':20,'matched_orders_3h':0})
        if 'severity' not in value:self.fail('expected severity')
        self.assertEqual((value['state'],value['severity']),('alert','P1'))
        if 'reasons' not in value:self.fail('expected reasons')
        self.assertEqual(value['reasons'],['capture_below_floor'])
        if 'capture_state' not in value:self.fail('expected capture_state')
        if 'capture' not in value:self.fail('expected capture')
        self.assertEqual(value['capture_state'],'available');self.assertEqual(value['capture'],0)
        self.assertEqual(actions,['initial'])

    def test_health_failure_with_no_ingestion_lag_only_holds(self) -> None:
        value,actions=self.partial_read_check('health',{'pageview_deliveries':5,'pageview_median_lag_seconds':600})
        if 'reasons' not in value:self.fail('expected reasons')
        self.assertEqual(value['state'],'held');self.assertEqual(value['reasons'],[])
        self.assertEqual(actions,[])
