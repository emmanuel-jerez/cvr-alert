"""Deterministic source retry budget and backend error regressions."""
import json
from unittest import TestCase
from typing import TYPE_CHECKING, Never
from monitor.decode import loads
from monitor.http import current_read, DeliveryFailure

if TYPE_CHECKING:
    from monitor.http import ReadFailureEntry


class BackoffTests(TestCase):
    def test_nonfinite_retry_after_and_unbounded_budget_are_json_safe(self) -> None:
        failures: "list[ReadFailureEntry]"=[]
        def read() -> Never:raise DeliveryFailure(kind='http',http_status=503,retry_after=float('inf'))
        with self.assertLogs(level='WARNING') as logs,self.assertRaises(DeliveryFailure):
            _ = current_read(read,'posthog','health',failures,float('inf'),clock=lambda:0)
        self.assertEqual(failures[0]['skip_reason'],'retry_after_exceeds_cap')
        self.assertIsNone(failures[0]['retry_after_s']);self.assertIsNone(failures[0]['remaining_budget_s'])
        self.assertEqual(failures[0]['retry_wait_s'],0)
        _ = json.dumps(failures,allow_nan=False)
        self.assertEqual(loads(logs.records[0].getMessage()),failures[0])

    def test_long_retry_after_requires_wait_and_retry_allowance(self) -> None:
        for remaining,expected in ((89,'budget'),(90,None)):
            with self.subTest(remaining=remaining):
                failures: "list[ReadFailureEntry]"=[];elapsed: list[float]=[0];sleeps: list[float]=[]
                def read() -> str:
                    if not failures:raise DeliveryFailure(kind='http',http_status=503,retry_after=60)
                    return 'ok'
                def sleep(seconds: float) -> None:sleeps.append(seconds);elapsed[0]+=seconds
                with self.assertLogs(level='WARNING'):
                    if expected:
                        with self.assertRaises(DeliveryFailure):
                            _ = current_read(read,'posthog','hourly',failures,remaining,
                                         sleep=sleep,jitter=lambda low,high:low,clock=lambda:elapsed[0])
                    else:
                        self.assertEqual(current_read(read,'posthog','hourly',failures,remaining,
                                                      sleep=sleep,jitter=lambda low,high:low,clock=lambda:elapsed[0]),'ok')
                self.assertEqual(sleeps,[] if expected else [60])
                self.assertEqual(failures[0]['skip_reason'],expected)
                self.assertEqual(failures[0]['remaining_budget_s'],remaining)
                self.assertEqual(failures[0]['retry_wait_s'],0 if expected else 60)

    def test_shopify_retry_after_cap_stays_thirty_seconds(self) -> None:
        failures: "list[ReadFailureEntry]"=[]
        def read() -> Never:raise DeliveryFailure(kind='http',http_status=503,retry_after=31)
        with self.assertLogs(level='WARNING'),self.assertRaises(DeliveryFailure):
            _ = current_read(read,'shopify','orders',failures,150,clock=lambda:0)
        self.assertEqual(failures[0]['skip_reason'],'retry_after_exceeds_cap')
        self.assertEqual(failures[0]['retry_after_s'],31);self.assertEqual(failures[0]['retry_wait_s'],0)

    def test_two_504s_recover_on_third_attempt(self) -> None:
        elapsed: list[float]=[0];sleeps: list[float]=[];failures: "list[ReadFailureEntry]"=[];calls: list[float]=[]
        def read() -> str:
            calls.append(elapsed[0]);elapsed[0]+=12
            if len(calls)<3:raise DeliveryFailure(kind='http',http_status=504)
            return 'ok'
        def sleep(seconds: float) -> None:sleeps.append(seconds);elapsed[0]+=seconds
        with self.assertLogs(level='WARNING'):
            value=current_read(read,'posthog','health',failures,150,
                               sleep=sleep,jitter=lambda low,high:low,clock=lambda:elapsed[0])
        self.assertEqual(value,'ok');self.assertEqual(sleeps,[10,15])
        self.assertEqual([f['attempt'] for f in failures],[1,2])
        self.assertTrue(all(f['retried'] and f['recovered'] for f in failures))
        self.assertEqual([f['elapsed_s'] for f in failures],[12,12])

    def test_backoff_budget_is_rechecked_after_sleep(self) -> None:
        elapsed: list[float]=[0];failures: "list[ReadFailureEntry]"=[];calls: list[float]=[]
        def read() -> Never:calls.append(1);raise DeliveryFailure(kind='timeout')
        def sleep(seconds: float) -> None:
            _ = seconds
            elapsed[0]+=100
        with self.assertLogs(level='WARNING'),self.assertRaises(DeliveryFailure):
            _ = current_read(read,'posthog','health',failures,100,
                         sleep=sleep,jitter=lambda low,high:high,clock=lambda:elapsed[0])
        self.assertEqual(calls,[1]);self.assertEqual(failures[0]['skip_reason'],'budget')
        self.assertFalse(failures[0]['retried']);self.assertFalse(failures[0]['recovered'])

    def test_third_attempt_skips_when_its_wait_and_allowance_do_not_fit(self) -> None:
        elapsed: list[float]=[0];failures: "list[ReadFailureEntry]"=[];sleeps: list[float]=[]
        def read() -> Never:elapsed[0]+=20;raise DeliveryFailure(kind='http',http_status=504)
        def sleep(seconds: float) -> None:sleeps.append(seconds);elapsed[0]+=seconds
        with self.assertLogs(level='WARNING'),self.assertRaises(DeliveryFailure):
            _ = current_read(read,'posthog','health',failures,90,
                         sleep=sleep,jitter=lambda low,high:high,clock=lambda:elapsed[0])
        self.assertEqual(sleeps,[20]);self.assertEqual([f['attempt'] for f in failures],[1,2])
        self.assertEqual(failures[-1]['skip_reason'],'budget')
