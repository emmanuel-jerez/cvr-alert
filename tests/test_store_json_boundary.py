"""Permissive JSON reads and the runner's delayed failures, pinned before migration."""
from collections.abc import Callable
import json
from pathlib import Path
import subprocess
import sys
from typing import TYPE_CHECKING, LiteralString
import unittest

from monitor.decode import loads
from monitor.store import (SQLiteStore, notification_payload, is_runner_checkpoint,
                           is_measurement_result, is_cvr_result, is_traffic_result,
                           is_order_outage_result, is_watchdog_result)

if TYPE_CHECKING:
    from monitor.narrowing import JSON


_stdlib_loads: Callable[[str], object] = json.loads


class StoreJSONBoundaryTests(unittest.TestCase):
    def test_all_json_shapes_remain_unchecked_at_each_column(self) -> None:
        raw_values = ('null', 'false', 'true', '0', '2.5', '""', '"x"', '[]', '[1]', '{}',
                      '{"unknown":{"nested":[2,0.5,null]},"state":"surprise"}',
                      'NaN', 'Infinity', '-Infinity', '1e400', '9223372036854775808')
        with self.subTest(boundary='missing'):
            store = SQLiteStore()
            try:
                self.assertEqual(store.load('missing'), (0, None, None))
                no_checks: "list[tuple[int, str, JSON]]" = []
                self.assertEqual(store.checks('missing'), no_checks)
                self.assertIsNone(store.cache_get(1, 'health', 'revision'))
            finally:
                store.close()
        for raw in raw_values:
            with self.subTest(raw=raw):
                store = SQLiteStore()
                try:
                    _ = store.sql('INSERT INTO checkpoints VALUES (?,?,?,?)', ('test', 3, 100, raw))
                    _ = store.sql('INSERT INTO run_log VALUES (?,?,?,?)', ('test', 100, 'measurement', raw))
                    _ = store.sql('INSERT INTO aggregate_cache VALUES (?,?,?,?)', (100, 'health', 'revision', raw))
                    _ = store.sql('INSERT INTO dry_notifications (dedupe_key,incident_id,action,seq,payload,status) VALUES (?,?,?,?,?,?)',
                                  ('key', 'incident', 'initial', 1, raw, 'pending'))
                    actual = (store.load('test')[2], store.checks('test')[0][2],
                              store.cache_get(100, 'health', 'revision'), notification_payload(store.rows()[0]))
                    for value in actual:
                        # JSON text comparison also pins key order, ints, bools and non-finite floats.
                        self.assertEqual(json.dumps(value), json.dumps(_stdlib_loads(raw)))
                finally:
                    store.close()

    def test_invalid_json_keeps_native_exception_class_and_message(self) -> None:
        inserts: tuple[tuple[LiteralString, tuple[object, ...], Callable[[SQLiteStore], object]], ...] = (
            ('INSERT INTO checkpoints VALUES (?,?,?,?)', ('test', 3, 100), lambda s: s.load('test')),
            ('INSERT INTO run_log VALUES (?,?,?,?)', ('test', 100, 'measurement'), lambda s: s.checks('test')),
            ('INSERT INTO aggregate_cache VALUES (?,?,?,?)', (100, 'health', 'revision'),
             lambda s: s.cache_get(100, 'health', 'revision')),
            ('INSERT INTO dry_notifications (dedupe_key,incident_id,action,seq,status,payload) VALUES (?,?,?,?,?,?)',
             ('key', 'incident', 'initial', 1, 'pending'), lambda s: notification_payload(s.rows()[0])))
        for raw in ('{', '', '[1,]', '{"x":}'):
            try:
                _ = _stdlib_loads(raw)
            except json.JSONDecodeError as error:
                expected = str(error)
            else:
                self.fail('fixture must be invalid JSON')
            for sql, args, read in inserts:
                with self.subTest(raw=raw, sql=sql):
                    store = SQLiteStore()
                    try:
                        _ = store.sql(sql, (*args, raw))
                        with self.assertRaises(json.JSONDecodeError) as caught:
                            _ = read(store)
                        self.assertIs(type(caught.exception), json.JSONDecodeError)
                        self.assertEqual(str(caught.exception), expected)
                    finally:
                        store.close()

    def test_result_guards_preserve_original_keys_numbers_and_identity(self) -> None:
        guards: tuple[Callable[["JSON"], bool], ...] = (is_measurement_result, is_cvr_result,
            is_traffic_result, is_order_outage_result, is_watchdog_result)
        for guard in guards:
            value = loads('{"extra":{"nested":[2,0.5,true,null]},"state":"ok","reasons":["x"]}')
            before = json.dumps(value)
            self.assertTrue(guard(value))
            self.assertEqual(json.dumps(value), before)
        value = loads('{"state":"ok","rate":NaN,"cohort":2,"extra":Infinity}')
        before = json.dumps(value)
        if not is_cvr_result(value):
            self.fail('non-finite JSON numbers remain valid typed numeric values')
        self.assertEqual(json.dumps(value), before)
        if 'cohort' not in value:
            self.fail('expected a cohort')
        self.assertIs(type(value['cohort']), int)
        failure = loads('''{"state":"held","read_failures":[{"provider":"posthog",
            "query_kind":"health","error_class":"DeliveryFailure","detail_code":"timeout",
            "transport_kind":"timeout","http_status":null,"elapsed_s":0,"attempt":1,
            "retried":true,"skip_reason":null,"recovered":true,"retry_after_s":0,
            "retry_wait_s":10,"remaining_budget_s":100,"unknown":"kept"}]}''')
        raw_failure = failure
        if not is_measurement_result(failure):
            self.fail('expected a measurement result with nested read evidence')
        if 'read_failures' not in failure:
            self.fail('expected nested read evidence')
        original = failure['read_failures'][0]
        before = json.dumps(failure)
        self.assertTrue(is_measurement_result(raw_failure))
        self.assertIs(failure['read_failures'][0], original)
        self.assertEqual(json.dumps(failure), before)

    def test_result_guards_do_not_reject_or_rewrite_raw_rows(self) -> None:
        for raw in ('null', '[]', '{}', '{"state":"future"}',
                    '{"state":"ok","reasons":false}',
                    '{"state":"ok","read_failures":[{}]}',
                    '{"state":"ok","pageviews_30m":true}'):
            value = loads(raw)
            before = json.dumps(value)
            self.assertFalse(is_measurement_result(value))
            self.assertEqual(json.dumps(value), before)

    def test_checkpoint_guard_only_reads_the_existing_version(self) -> None:
        for raw in ('{"version":1}', '{"version":true}', '{"version":1.0}',
                    '{"version":1,"seq":null,"last_midnight":[],"unknown":2}'):
            value = loads(raw)
            before = json.dumps(value)
            self.assertTrue(is_runner_checkpoint(value))
            self.assertEqual(json.dumps(value), before)
        for raw in ('{}', '{"version":2}', '{"version":null}'):
            self.assertFalse(is_runner_checkpoint(loads(raw)))

    def test_runner_failure_order_and_permissive_checkpoints(self) -> None:
        # A fresh interpreter avoids typing unrelated legacy fixture capabilities.
        script = '''
import json
from monitor.dryrun import service
from monitor.runner import run,initial
cases = [('null',None),('false',None),('0',None),('""',None),('[]',None),('{}',None),
         ('true',None),('1',None),('"x"',None),('[1]',None),('{"version":2}',None),
         ('{"version":1}',None),('{"version":1,"measurement":null}',None),
         ('{"version":1,"measurement":{}}',None),
         ('{"version":1,"measurement":{"version":1,"type":"Measurement"}}',None),
         ('{',None),('"bad"','seq'),('null','seq'),('1','last_midnight'),
         ('[]','last_midnight'),('"bad"','last_midnight')]
results=[]
for raw,key in cases:
    with service() as s:
        if key:
            state=initial('strict');state[key]=json.loads(raw);raw=json.dumps(state)
        s.store.sql('INSERT INTO checkpoints VALUES (?,?,?,?)',(s.namespace,1,0,raw))
        try:
            result=run(3900 if key else 300,s)
            results.append(['ok',result['state']])
        except Exception as error:
            results.append([type(error).__name__,str(error)])
        # The lease is released even after any decoding/use-site failure.
        assert s.store.acquire('after')
print(json.dumps(results))
'''
        completed = subprocess.run([sys.executable, '-B', '-c', script], cwd=Path(__file__).resolve().parents[1],
                                   check=True, capture_output=True, text=True)
        expected: list[list[str]] = [['ok', 'committed'] for _ in range(6)] + [
            ['AttributeError', "'bool' object has no attribute 'get'"],
            ['AttributeError', "'int' object has no attribute 'get'"],
            ['AttributeError', "'str' object has no attribute 'get'"],
            ['AttributeError', "'list' object has no attribute 'get'"],
            ['ValueError', 'unsupported runner state'], ['KeyError', "'measurement'"],
            ['AttributeError', "'NoneType' object has no attribute 'get'"],
            ['ValueError', 'unsupported state schema'], ['KeyError', "'data'"],
            ['JSONDecodeError', 'Expecting property name enclosed in double quotes: line 1 column 2 (char 1)'],
            ['ok', 'committed'], ['ok', 'committed'], ['TypeError', 'fromisoformat: argument must be str'],
            ['ok', 'committed'], ['ValueError', "Invalid isoformat string: 'bad'"]]
        self.assertEqual(completed.stdout.strip(), json.dumps(expected))
