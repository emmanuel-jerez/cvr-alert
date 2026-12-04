"""Offline parity for the backfill adapter's native operations and defaults."""
import argparse
from datetime import date
import io
from typing import TYPE_CHECKING
import unittest

from monitor import backfill
from monitor.http import HTTP
from monitor.sources import Snapshot

if TYPE_CHECKING:
    from collections.abc import Mapping
    from typing import Never, LiteralString
    from monitor.backfill import CachePort
    from monitor.store import Cursor


class Arguments(argparse.Namespace):
    expect_revision: str=''
    dry_run: bool=False
    limit: int | None=None
    horizon_days: int=0
    start_date: date=date(2026,9,16)
    pause: float=0
    retries: int=0
    max_queries_per_hour: int=300
    backoff: float=120
    max_consecutive_failures: int=3


class Cache:
    def cache_get(self, tick: int, kind: str, revision: str) -> object:
        return (tick,kind,revision)

    def cache_put(self, tick: int, kind: str, revision: str, payload: object) -> None:
        _ = tick,kind,revision,payload
        raise PermissionError('private')


class ProviderError(Exception):
    def __init__(self, status: object, retry: object) -> None:
        super().__init__('private')
        self.http_status: object=status
        self.retry_after: object=retry


class Events:
    def __init__(self, error: Exception) -> None:
        self.http: HTTP=HTTP()
        self.error: Exception=error

    def read(self, kind: str, cutoff: int, orders: object, /) -> "Never":
        _ = kind,cutoff,orders
        raise self.error


class BackfillParityTests(unittest.TestCase):
    def test_cli_defaults(self) -> None:
        parser=argparse.ArgumentParser()
        commands=parser.add_subparsers(dest='command',required=True)
        backfill.add_parser(commands)
        args=parser.parse_args(['backfill-history','--expect-revision','a'*12],namespace=Arguments())
        self.assertEqual((args.expect_revision,args.dry_run,args.limit,args.horizon_days,args.start_date,
                          args.pause,args.retries,args.max_queries_per_hour,args.backoff,args.max_consecutive_failures),
                         ('a'*12,False,None,7,date(2026,9,16),5,1,300,120,3))

    def test_cache_forwarding_and_exact_sanitized_error(self) -> None:
        writer=backfill.CacheWriter(Cache())
        self.assertEqual(writer.cache_get(17,'hourly','revision'),(17,'hourly','revision'))
        with self.assertRaises(backfill.CacheWriteError) as caught:
            writer.cache_put(17,'hourly','revision',{'x':1})
        self.assertIs(type(caught.exception),backfill.CacheWriteError)
        self.assertEqual(str(caught.exception),'aggregate_cache write failed; backfill aborted')
        self.assertEqual(caught.exception.error_class,'PermissionError')
        self.assertIsNone(caught.exception.__cause__)

    def test_observed_errors_keep_identity_and_unchecked_metadata(self) -> None:
        for status,retry in ((429,150),(503,'150'),(500,900),(None,0)):
            with self.subTest(status=status,retry=retry):
                error=ProviderError(status,retry)
                events=Events(error);observed=backfill.ObservedPostHog(events)
                self.assertIs(observed.http,events.http)
                with self.assertRaises(ProviderError) as caught:
                    _ = observed.read('health',17,None)
                self.assertIs(caught.exception,error)
                expected=[] if status not in (429,503) else [dict(http_status=status,retry_after_s=retry)]
                self.assertEqual(observed.failures,expected)
                if observed.failures:self.assertEqual(list(observed.failures[0]),['http_status','retry_after_s'])

    def test_observed_forwarding_preserves_positional_and_keyword_calls(self) -> None:
        class Provider:
            http: object=None
            def read(self, kind: str, cutoff: int, orders: object) -> tuple[str, int, object]:
                return (kind,cutoff,orders)
        observed=backfill.ObservedPostHog(Provider())
        self.assertEqual(observed.read('health',17,None),('health',17,None))
        self.assertEqual(observed.read('health',cutoff=17,orders=None),('health',17,None))
        self.assertEqual(observed.read(kind='health',cutoff=17,orders=None),('health',17,None))

    def test_backoff_keeps_boolean_nonfinite_and_scalar_behavior(self) -> None:
        entries: "list[Mapping[str, object]]"=[{'http_status':429,'retry_after_s':True},
                                            {'http_status':503,'retry_after_s':float('inf')},
                                            {'http_status':429,'retry_after_s':'180'}]
        self.assertEqual(backfill.backoff_seconds(entries,0),1)
        self.assertEqual(backfill.backoff_seconds(entries,120),120)
        self.assertEqual(backfill.backoff_seconds([],120),0)

    def test_plan_default_and_recording_order(self) -> None:
        now=1790870520
        work=backfill.plan(Cache(),'revision',now)
        self.assertEqual(work.slots,[])
        self.assertEqual(work.targets,work.cached)
        self.assertTrue(work.checks)
        self.assertEqual(backfill.requested_slots(work.checks[0],2,'health'),
                         [(work.checks[0]-86400,'health'),(work.checks[0]-172800,'health')])

    def test_incomplete_snapshot_and_sliced_sleep(self) -> None:
        self.assertFalse(backfill.complete(Snapshot(),'health'))
        waits: list[float]=[]
        backfill.sleep_for(125,waits.append)
        self.assertEqual(waits,[60,60,5])

    def test_zero_limit_output_bytes(self) -> None:
        # Dry-run returns before a source read or lease capability is used.
        class Source:
            revision: str='a'*64
            store: "CachePort | None"=None
            def begin(self, now: int, deadline: float | None=None) -> None:
                raise RuntimeError((now,deadline))
            def historical(self, tick: int, hourly: bool=False) -> Snapshot:
                raise RuntimeError((tick,hourly))
        args=Arguments(expect_revision='a'*12,dry_run=True,limit=0,horizon_days=0,
                       start_date=date(2026,9,16),pause=5,retries=1,max_queries_per_hour=300,
                       backoff=120,max_consecutive_failures=3)
        out=io.StringIO()
        # Cache has all targets; lease reads are intentionally unavailable in a dry-run.
        class Store(Cache):
            @property
            def clock(self) -> "LiteralString":
                raise RuntimeError('lease clock must not be read')
            def sql(self, sql: "LiteralString") -> "Cursor":
                raise RuntimeError(sql)
        self.assertEqual(backfill.run(args,Store(),Source(),clock=lambda:1790870520,output=out),0)
        self.assertEqual(out.getvalue(),
                         'plan checks=0 targets=0 missing=0 selected=0\n'
                         + 'plan kind=health targets=0 already_cached=0 missing=0 selected=0\n'
                         + 'plan kind=hourly targets=0 already_cached=0 missing=0 selected=0\n'
                         + 'summary dry_run=true processed=0 queries_reserved=0 cached=0 already_cached=0 incomplete=0 error=0\n')
