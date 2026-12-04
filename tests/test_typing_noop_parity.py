"""Checker diagnostics pinned before the comprehension and CLI follow-up."""
import unittest

from devtools.typing_noop import differences


class TypingNoopParityTests(unittest.TestCase):
    def test_comprehension_scope_diagnostics(self) -> None:
        for expression in ('[item for item in rows if item]', '{item for item in rows if item}',
                           '{item: item for item in rows if item}', '(item for item in rows if item)'):
            with self.subTest(expression=expression):
                before = 'def f(rows):\n    return ' + expression + '\n'
                annotated = before.replace('f(rows)', 'f(rows: list[int]) -> object')
                self.assertEqual(differences(before, annotated), [])
                self.assertEqual(differences(before, before.replace('if item', 'if not item')), ['f'])
        before = 'from typing import cast\ndef f(rows):\n    return {cast: cast(int, 1) for cast in rows}\n'
        after = before.replace('cast(int, 1)', '1')
        self.assertEqual(differences(before, after), ['f'])
        before = 'from typing import cast\ndef f(rows):\n    return [cast(int, item) for item in rows]\n'
        self.assertEqual(differences(before, before.replace('cast(int, item)', 'item')), [])

    def test_aliased_async_and_control_visitors(self) -> None:
        before = 'async def f(xs):\n    async for x in xs:\n        async with x:\n            if x:\n                return x\n'
        self.assertEqual(differences(before, before.replace('f(xs)', 'f(xs: object) -> object')), [])
        self.assertEqual(differences(before, before.replace('return x', 'return None')), ['f'])
        self.assertEqual(differences('def f(): return 1', 'def f(): return 2'), ['f'])
