"""Prefix-config parity at the query, CLI and refresh boundaries; no network."""
from collections.abc import Generator
from contextlib import contextmanager
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from monitor import queries
from src import meta_prefixes


RIPE_RESPONSE = b'{"status":"ok","data":{"prefixes":[{"prefix":"9.9.9.0/24"}],"latest_time":"t"}}'
SCALARS: tuple[tuple[bytes, str], ...] = (
    (b'1', 'int'), (b'1.5', 'float'), (b'true', 'bool'), (b'null', 'NoneType'),
)
MIXED = b'{"prefixes":[1,null,[1,"a"],{"a":1},true,1.5,"x",NaN]}'


class PrefixConfigParity(unittest.TestCase):
    @contextmanager
    def config(self, raw: bytes | None) -> Generator[Path]:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'prefixes.json'
            if raw is not None:
                _ = path.write_bytes(raw)
            with patch.object(meta_prefixes, 'CONFIG', path):
                yield path

    @contextmanager
    def fetch(self) -> Generator[list[str]]:
        calls: list[str] = []

        def opened(url: str, *, timeout: int) -> io.BytesIO:
            self.assertEqual(timeout, 60)
            calls.append(url)
            return io.BytesIO(RIPE_RESPONSE)

        with patch.object(meta_prefixes, 'urlopen', side_effect=opened):
            yield calls

    @contextmanager
    def sql_writes(self) -> Generator[list[tuple[Path, str]]]:
        writes: list[tuple[Path, str]] = []

        def write(path: Path, text: str) -> int:
            writes.append((path, text))
            return len(text)

        with patch.object(Path, 'write_text', autospec=True, side_effect=write):
            yield writes

    def test_malformed_config_errors_match_at_all_three_sites(self) -> None:
        cases: list[tuple[bytes, type[Exception], str]] = [
            (b'not json', json.JSONDecodeError, 'Expecting value: line 1 column 1 (char 0)'),
            (b'', json.JSONDecodeError, 'Expecting value: line 1 column 1 (char 0)'),
            (b'\xff\xfe', UnicodeDecodeError, "'utf-8' codec can't decode byte 0xff in position 0: invalid start byte"),
            (b'[]', TypeError, 'list indices must be integers or slices, not str'),
            (b'"x"', TypeError, "string indices must be integers, not 'str'"),
            (b'{}', KeyError, "'prefixes'"),
        ]
        cases.extend((raw, TypeError, f"'{name}' object is not subscriptable") for raw, name in SCALARS)
        for raw, error, message in cases:
            for site in ('query', 'main', 'refresh'):
                with self.subTest(raw=raw, site=site), self.config(raw) as path, self.fetch() as calls, self.sql_writes() as writes:
                    with self.assertRaises(error) as caught:
                        if site == 'query':
                            _ = queries.render('hourly', 1790000000, None)
                        elif site == 'main':
                            meta_prefixes.main(['x', 'render'])
                        else:
                            meta_prefixes.refresh()
                    self.assertIs(type(caught.exception), error)
                    self.assertEqual(str(caught.exception), message)
                    self.assertEqual(calls, [])
                    self.assertEqual(writes, [])
                    self.assertEqual(path.read_bytes(), raw)

    def test_scalar_prefixes_raise_iterable_errors_in_query_and_main(self) -> None:
        for value, name in SCALARS:
            raw = b'{"prefixes":' + value + b'}'
            for site in ('query', 'main'):
                with self.subTest(value=value, site=site), self.config(raw) as path, self.sql_writes() as writes:
                    with self.assertRaises(TypeError) as caught:
                        if site == 'query':
                            _ = queries.render('hourly', 1790000000, None)
                        else:
                            meta_prefixes.main(['x', 'render'])
                    self.assertIs(type(caught.exception), TypeError)
                    self.assertEqual(str(caught.exception), f"'{name}' object is not iterable")
                    self.assertEqual(writes, [])
                    self.assertEqual(path.read_bytes(), raw)

    def test_refresh_fetches_before_non_list_concat_errors_without_writing(self) -> None:
        cases = (*SCALARS, (b'"ab"', 'str'), (b'{"1.2.3.0/24":1,"b":2}', 'dict'))
        for value, name in cases:
            raw = b'{"prefixes":' + value + b'}'
            with self.subTest(value=value), self.config(raw) as path, self.fetch() as calls:
                with self.assertRaises(TypeError) as caught:
                    meta_prefixes.refresh()
                self.assertIs(type(caught.exception), TypeError)
                self.assertEqual(str(caught.exception), f'can only concatenate list (not "{name}") to list')
                self.assertEqual(len(calls), 1)
                self.assertEqual(path.read_bytes(), raw)

    def test_refresh_mixed_list_keeps_invalid_network_error_and_config_bytes(self) -> None:
        with self.config(MIXED) as path, self.fetch() as calls:
            with self.assertRaises(ValueError) as caught:
                meta_prefixes.refresh()
            self.assertIs(type(caught.exception), ValueError)
            self.assertEqual(str(caught.exception), 'None does not appear to be an IPv4 or IPv6 network')
            self.assertEqual(len(calls), 1)
            self.assertEqual(path.read_bytes(), MIXED)

    def test_iterable_configs_match_string_lists_and_cli_renders_four_files(self) -> None:
        cases: tuple[tuple[bytes, bytes], ...] = (
            (b'{"prefixes":"ab"}', b'{"prefixes":["a","b"]}'),
            (b'{"prefixes":{"1.2.3.0/24":1,"b":2}}', b'{"prefixes":["1.2.3.0/24","b"]}'),
            (MIXED, json.dumps({'prefixes': ['1', 'None', "[1, 'a']", "{'a': 1}", 'True', '1.5', 'x', 'nan']}).encode()),
        )
        for raw, equivalent in cases:
            with self.subTest(raw=raw):
                with self.config(equivalent):
                    expected = queries.render('hourly', 1790000000, None)
                with self.config(raw) as path, self.sql_writes() as writes:
                    self.assertEqual(queries.render('hourly', 1790000000, None), expected)
                    meta_prefixes.main(['x', 'render'])
                    self.assertEqual([path for path, _ in writes], meta_prefixes.marked_sql_files())
                    self.assertEqual(len(writes), 4)
                    self.assertEqual(path.read_bytes(), raw)

    def test_render_checks_markers_before_iterating_scalar_prefixes(self) -> None:
        for value in (1, 1.5, True, None):
            with self.subTest(value=value), self.assertRaises(ValueError) as caught:
                _ = meta_prefixes.render(value, 'SELECT 1')
            self.assertIs(type(caught.exception), ValueError)
            self.assertEqual(str(caught.exception), 'prefix markers not found in SQL')

    def test_render_all_without_marked_files_does_not_iterate_scalars(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _ = (root / 'unmarked.sql').write_text('SELECT 1')
            for value in (1, 1.5, True, None):
                with self.subTest(value=value):
                    self.assertEqual(meta_prefixes.render_all(value, root), [])
                    self.assertEqual((root / 'unmarked.sql').read_text(), 'SELECT 1')

    def test_render_all_with_marked_files_fails_before_writing(self) -> None:
        sql = f'{meta_prefixes.BEGIN}\nold\n{meta_prefixes.END}\n'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = [root / 'a.sql', root / 'b.sql']
            for path in paths:
                _ = path.write_text(sql)
            with self.assertRaises(TypeError) as caught:
                _ = meta_prefixes.render_all(1, root)
            self.assertIs(type(caught.exception), TypeError)
            self.assertEqual(str(caught.exception), "'int' object is not iterable")
            self.assertEqual([path.read_text() for path in paths], [sql, sql])

    def test_refresh_merges_integer_and_network_prefixes(self) -> None:
        with self.config(b'{"prefixes":[1,"9.9.8.0/24"]}'), self.fetch() as calls:
            meta_prefixes.refresh()
            self.assertEqual(meta_prefixes.load_prefixes(), ['0.0.0.1/32', '9.9.8.0/23'])
            self.assertEqual(len(calls), 1)

    def test_refresh_missing_config_uses_empty_prefixes(self) -> None:
        with self.config(None) as path, self.fetch() as calls:
            self.assertFalse(path.exists())
            meta_prefixes.refresh()
            self.assertTrue(path.exists())
            self.assertEqual(meta_prefixes.load_prefixes(), ['9.9.9.0/24'])
            self.assertEqual(len(calls), 1)

    def test_refresh_fetch_failure_precedes_non_list_concat_error(self) -> None:
        raw = b'{"prefixes":1}'
        with self.config(raw) as path, patch.object(meta_prefixes, 'urlopen', side_effect=OSError('offline fetch failure')):
            with self.assertRaises(OSError) as caught:
                meta_prefixes.refresh()
            self.assertIs(type(caught.exception), OSError)
            self.assertEqual(str(caught.exception), 'offline fetch failure')
            self.assertEqual(path.read_bytes(), raw)

    def test_query_loads_config_before_reading_template(self) -> None:
        with self.config(b'{}') as path, patch.object(queries, 'TEMPLATE', path.with_name('missing.sql')):
            with self.assertRaises(KeyError) as caught:
                _ = queries.render('hourly', 1790000000, None)
            self.assertIs(type(caught.exception), KeyError)
            self.assertEqual(str(caught.exception), "'prefixes'")
