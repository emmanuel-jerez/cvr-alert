"""Offline tests for the Meta prefix list maintenance; no network."""
from pathlib import Path
import tempfile
from typing import TypedDict
import unittest

from monitor.decode import convert, loads
from src.meta_prefixes import BEGIN, CONFIG, END, collapse, render, marked_sql_files, render_all


class PrefixConfig(TypedDict):
    prefixes: list[str]


class MetaPrefixes(unittest.TestCase):
    def test_collapse_merges_and_orders_v4_before_v6(self) -> None:
        self.assertEqual(collapse(['2a03:2880:f000::/36', '57.141.1.0/24', '2a03:2880::/32', '57.141.0.0/24']),
                         ['57.141.0.0/23', '2a03:2880::/32'])

    def test_render_replaces_only_the_marked_block(self) -> None:
        sql = f'a\n  max(\n  {BEGIN}\n  old\n  {END}\n  ) AS m\nb'
        out = render(['1.2.3.0/24', '2a03:2880::/32'], sql)
        self.assertIn("isIPAddressInRange(toString(properties.$ip), '1.2.3.0/24')\n  OR isIPAddressInRange", out)
        self.assertNotIn('old', out)
        self.assertTrue(out.startswith('a\n') and out.endswith(') AS m\nb'))
        self.assertEqual(render(['1.2.3.0/24', '2a03:2880::/32'], out), out)

    def test_render_requires_markers(self) -> None:
        with self.assertRaises(ValueError):
            _ = render(['1.2.3.0/24'], 'no markers')

    def test_saved_sql_matches_saved_config(self) -> None:
        prefixes = convert(loads(CONFIG.read_text()), PrefixConfig,
                           error=lambda error: AssertionError(str(error)))['prefixes']
        self.assertEqual(prefixes, collapse(prefixes))
        self.assertGreaterEqual(len(marked_sql_files()), 2)
        for path in marked_sql_files():
            self.assertEqual(render(prefixes, path.read_text()), path.read_text())

    def test_all_sql_consumers_are_rendered(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('queries/a.sql', 'replay/b.sql'):
                path = root / name
                path.parent.mkdir(exist_ok=True)
                _ = path.write_text(f'{BEGIN}\nold\n{END}\n')
            other = root / 'untouched.sql'
            _ = other.write_text('SELECT 1')
            paths = render_all(['1.2.3.0/24'], root)
            self.assertEqual(len(paths), 2)
            self.assertTrue(all('1.2.3.0/24' in p.read_text() for p in paths))
            self.assertEqual(other.read_text(), 'SELECT 1')


if __name__ == '__main__':
    _ = unittest.main()
