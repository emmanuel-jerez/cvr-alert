"""The annotation-only gate must still reject executable changes."""
import ast
import copy
import collections.abc
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import typing
from unittest.mock import patch

from devtools.typing_noop import Sources, differences, normalized


class TypingNoopTests(unittest.TestCase):
    def test_annotations_and_typing_scaffolding_are_noops(self) -> None:
        before = 'def f(x):\n    y = x\n    return y\n'
        after = '''from typing import TYPE_CHECKING, cast, override, overload, TypedDict, Protocol
from collections.abc import Iterable
if TYPE_CHECKING:
    from monitor.store import Store
class Record(TypedDict):
    x: int
class Port(Protocol):
    def read(self) -> int: ...
type Alias = list[int]
@overload
def f(x: int) -> int: ...
@override
def f(x: int) -> int:
    y: int = cast(int, x)
    return y
'''
        self.assertEqual(normalized(before), normalized(after))

    def test_production_function_annotations_are_noops(self) -> None:
        # Parse/unparse in memory; never import or write production modules.
        root = Path(__file__).resolve().parents[1]
        paths = sorted(path for directory in ('monitor', 'investigator', 'api', 'src', 'replay')
                       for path in (root / directory).rglob('*.py'))
        self.assertTrue(paths)
        before_sources, after_sources = Sources(root), Sources(root)
        for path in paths:
            source = path.read_text(); relative = path.relative_to(root).as_posix()
            original = ast.parse(source)
            expected = normalized(source, relative, before_sources)
            for form in ('list[int]', 'Literal[-1]', '"Store"'):
                with self.subTest(file=relative, form=form):
                    modified = copy.deepcopy(original)
                    for node in ast.walk(modified):
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            arguments = node.args.posonlyargs + node.args.args + node.args.kwonlyargs
                            arguments += [argument for argument in (node.args.vararg, node.args.kwarg) if argument]
                            for argument in arguments:
                                if argument.annotation is None:
                                    argument.annotation = ast.parse(form, mode='eval').body
                            if node.returns is None:node.returns = ast.parse(form, mode='eval').body
                    if form == 'Literal[-1]':
                        modified.body.insert(0, ast.ImportFrom(module='typing', names=[ast.alias(name='Literal')], level=0))
                    actual = normalized(ast.unparse(ast.fix_missing_locations(modified)), relative, after_sources)
                    self.assertEqual(expected, actual)

    def test_logic_change_names_the_function(self) -> None:
        self.assertEqual(differences('def f(x): return x + 1', 'def f(x): return x + 2'), ['f'])

    def test_dataclass_field_addition_is_not_a_noop(self) -> None:
        before = 'from dataclasses import dataclass\n@dataclass\nclass C:\n    x: int\n'
        self.assertNotEqual(normalized(before), normalized(before + '    y: str\n'))
        self.assertEqual(normalized(before), normalized(before.replace('int', 'float')))

    def test_namedtuple_field_addition_is_not_a_noop(self) -> None:
        before = 'from typing import NamedTuple\nclass C(NamedTuple):\n    x: int\n'
        self.assertNotEqual(normalized(before), normalized(before + '    y: str\n'))
        self.assertEqual(normalized(before), normalized(before.replace('int', 'float')))

    def test_valued_field_annotation_changes_are_noops(self) -> None:
        for header in ('from dataclasses import dataclass\n@dataclass\nclass C:',
                       'from typing import NamedTuple\nclass C(NamedTuple):'):
            with self.subTest(header=header):
                before = header + '\n    y: int = 0\n'
                self.assertEqual(normalized(before), normalized(before.replace('int', 'float')))
                added = before + '    z: int = 1\n'
                self.assertEqual(differences(before, added), ['<module>'])
                self.assertEqual(differences(added, before), ['<module>'])

    def test_dataclass_class_attribute_becoming_a_valued_field_is_a_difference(self) -> None:
        before = 'from dataclasses import dataclass\n@dataclass\nclass C:\n    y = 0\n'
        after = before.replace('y = 0', 'y: int = 0')
        self.assertEqual(differences(before, after), ['<module>'])
        self.assertEqual(differences(after, before), ['<module>'])

    def test_namedtuple_class_attribute_becoming_a_valued_field_is_a_difference(self) -> None:
        before = 'from typing import NamedTuple\nclass C(NamedTuple):\n    y = 0\n'
        after = before.replace('y = 0', 'y: int = 0')
        self.assertEqual(differences(before, after), ['<module>'])
        self.assertEqual(differences(after, before), ['<module>'])

    def test_other_import_changes_count(self) -> None:
        self.assertEqual(differences('import os', 'import sys'), ['<module>'])
        self.assertNotEqual(normalized('from monitor.store import Store'), normalized(''))
        self.assertNotEqual(normalized(''), normalized('from __future__ import annotations'))

    def test_bare_plain_annotations_and_discard_assignment(self) -> None:
        before = 'class C:\n    def f(self):\n        z = None\n        print(1)\n'
        after = 'x: int\nclass C:\n    y: int\n    def f(self):\n        z: str\n        z = None\n        _ = print(1)\n'
        self.assertEqual(normalized(before), normalized(after))

    def test_aliases_and_method_locals(self) -> None:
        before = 'from dataclasses import dataclass as dc\n@dc\nclass C:\n    x: int\n    def f(self):\n        local = None\n        return self.x\n'
        after = before.replace('int', 'str').replace('def f(self):\n        local = None\n        return self.x', 'def f(self):\n        local: str\n        local = None\n        return self.x')
        self.assertEqual(normalized(before), normalized(after))
        self.assertNotEqual(normalized(before), normalized(before + '    y: int\n'))

    def test_cli_compares_base_to_uncommitted_and_untracked_files(self) -> None:
        tool = Path(__file__).resolve().parents[1] / 'devtools/typing_noop.py'
        with TemporaryDirectory() as tmp:
            def git(*args: str) -> subprocess.CompletedProcess[bytes]:
                return subprocess.run(['git', '-C', tmp, *args], check=True, capture_output=True)
            _ = git('init', '-q'); _ = git('config', 'user.name', 'Offline Test'); _ = git('config', 'user.email', 'offline@example.invalid')
            path = Path(tmp) / 'app.py'; _ = path.write_text('def f(x): return x\n')
            _ = git('add', 'app.py'); _ = git('commit', '-qm', 'fixture')
            _ = path.write_text('def f(x: int) -> int: return x\n')
            def check() -> subprocess.CompletedProcess[str]:
                return subprocess.run([sys.executable, str(tool), '--base', 'HEAD'], cwd=tmp, capture_output=True, text=True)
            self.assertEqual(check().returncode, 0)
            _ = path.write_text('def f(x): return x + 1\n')
            result = check(); self.assertEqual(result.returncode, 1); self.assertIn('app.py: f', result.stdout)
            _ = path.write_text('def f(x): return x\n'); _ = (Path(tmp) / 'new.py').write_text('print(1)\n')
            self.assertIn('new.py: <module>', check().stdout)
            path.unlink(); self.assertIn('app.py: f', check().stdout)


class RuntimeNormalizationTests(unittest.TestCase):
    def test_erased_stubs_require_bound_eager_defaults_and_keywords(self) -> None:
        before = 'from typing import overload\ndef f():\n    @overload\n    def g(x=T): ...\n    return 1\n'
        self.assertIn('f', differences(before, before.replace('f()', 'f[T]()')))
        for default in ('x=undefined', '*, x=undefined'):
            with self.subTest(default=default):
                before = 'from typing import overload\ndef g(x): return x\n'
                after = 'from typing import overload\n@overload\ndef g(' + default + '): ...\ndef g(x): return x\n'
                self.assertTrue(differences(before, after))
                source = 'from typing import Protocol\nclass P(Protocol):\n    def read(self, ' + default + '): ...\n'
                self.assertTrue(differences('', source))
        self.assertTrue(differences('', 'from typing import Protocol\nclass P(Protocol, metaclass=undefined): pass\n'))
        before = 'from typing import overload\nT = 1\ndef g(x): return x\n'
        after = before.replace('def g(x):', '@overload\ndef g(x=T): ...\ndef g(x):')
        self.assertEqual(normalized(before), normalized(after))
        before = 'from typing import overload\nT = 1\ndef g(x): return x\n'
        after = before.replace('def g(x):', '@overload\ndef g[T](*, x=T): ...\ndef g(x):')
        self.assertEqual(normalized(before), normalized(after))
        self.assertTrue(differences('', 'from typing import overload\n@overload\ndef g[T](x=T): ...\n'))

    def test_erased_nested_stubs_keep_enclosing_type_parameter_uses(self) -> None:
        for prefix, body in (
            ('from typing import overload\nT = 1\n', '    @overload\n    def g(x=T): ...\n'),
            ('from typing import overload\n', '    class P:\n        @overload\n        def g(self, x=T): ...\n'),
            ('from typing import Protocol\nT = 1\n', '    class P(Protocol):\n        def g(self, x=T): ...\n'),
            ('from typing import override\n', '    @override\n    def g(x): ...\n')):
            with self.subTest(body=body):
                name = 'override' if '@override' in body else 'T'
                before = prefix + 'def f():\n' + body + '    return 1\n'
                self.assertIn('f', differences(before, before.replace('def f()', 'def f[' + name + ']()')))

    def test_pep695_function_annotations_and_parameters_are_noops(self) -> None:
        for before, after in (
            ('def ident(x):\n    return x\n', 'def ident[T](x: T) -> T:\n    return x\n'),
            ('def f(x): return x\n', 'def f[**P, *Ts](x: tuple[P, Ts]) -> tuple[P, Ts]: return x\n'),
            ('def f(x): return x\n', 'def f[T: int, U: (int, str)](x: T) -> U: return x\n'),
            ('def f(x): return x\n', 'def f[T: undefined_name](x: T) -> T: return x\n'),
            ('def f[T: int](x: T) -> T: return x\n', 'def f[U: str](x: U) -> U: return x\n'),
            ('async def f(x): return x\n', 'async def f[T](x: T) -> T: return x\n'),
            ('class A:\n    X = int\n    def m(self, x): return x\n',
             'class A:\n    X = int\n    def m[T](self, x: X) -> T: return x\n')):
            with self.subTest(after=after):
                self.assertEqual(normalized(before), normalized(after))

    def test_pep695_overload_stubs_are_noops(self) -> None:
        before = 'from collections.abc import Mapping\nfrom typing import overload\ndef redact(value):\n    return value\n'
        after = '''from collections.abc import Mapping
from typing import overload
@overload
def redact[V](value: dict[str, V]) -> dict[str, object]: ...
@overload
def redact[V: undefined_name](value: list[V]) -> list[object]: ...
@overload
def redact(value: Mapping[str, object]) -> Mapping[str, object]: ...
def redact(value: object) -> object:
    return value
'''
        self.assertEqual(normalized(before), normalized(after))
        impure = after.replace('[V]', '[V: make()]')
        self.assertTrue(differences(before, impure))

    def test_pep695_surviving_name_uses_keep_function_parameters(self) -> None:
        for body in ('return T', 'return lambda: T', 'return [T for x in ()]', 'return [x for T in ()]',
                     'def inner(): return T\n    return inner', 'T = 1\n    return x',
                     'del T\n    return x', 'global T\n    return x', 'nonlocal T\n    return x',
                     'def inner():\n        nonlocal T\n        return T\n    return inner',
                     'def inner(T): return T\n    return inner',
                     'def inner() -> make(T): pass\n    return inner'):
            with self.subTest(body=body):
                before = 'def f(x):\n    ' + body + '\n'
                self.assertEqual(differences(before, before.replace('f(x)', 'f[T](x)')), ['f'])
        before = 'def f(x: make(T)): return x\n'
        self.assertEqual(differences(before, before.replace('f(x:', 'f[T](x:')), ['f'])

    def test_pep695_decorators_and_defaults_use_the_enclosing_scope(self) -> None:
        for before, after in (
            ('T = 1\ndef f(x=T): return x\n', 'T = 1\ndef f[T](x: T = T) -> T: return x\n'),
            ('T = 1\ndef f(*, x=T): return x\n', 'T = 1\ndef f[T](*, x: T = T) -> T: return x\n'),
            ('T = lambda f: f\n@T\ndef f(x): return x\n',
             'T = lambda f: f\n@T\ndef f[T](x: T) -> T: return x\n'),
            ('from typing import cast\ndef f(x=cast(int, value)): return x\n',
             'from typing import cast\ndef f[cast](x: cast = cast(int, value)): return x\n'),
            ('from typing import override\n@override\ndef f(x): return x\n',
             'from typing import override\n@override\ndef f[override](x: override): return x\n')):
            with self.subTest(after=after):self.assertEqual(normalized(before), normalized(after))
        before = 'def f(x): return x\n'
        self.assertEqual(differences(before, 'def f[T: make()](x): return x\n'), ['f'])

    def test_pep695_runtime_classes_keep_parameters_verbatim(self) -> None:
        self.assertEqual(differences('class C:\n    pass\n', 'class C[T]:\n    pass\n'), ['<module>'])
        before = 'class C[T: int]:\n    pass\n'
        self.assertEqual(differences(before, before.replace('int', 'float')), ['<module>'])
        before = 'from typing import cast\nclass C[T: cast(int, value)]: pass\n'
        self.assertEqual(differences(before, before.replace('cast(int, value)', 'value')), ['<module>'])

    def test_nested_class_annotations_do_not_see_outer_class_names(self) -> None:
        before = 'class A:\n    X = int\n    class B:\n        y = 1\n'
        self.assertTrue(differences(before, before.replace('y = 1', 'y: X = 1')))
        before = 'X = int\nclass A:\n    class B:\n        Z = int\n        y = 1\n'
        for name in ('X', 'Z'):
            with self.subTest(name=name):
                self.assertEqual(normalized(before), normalized(before.replace('y = 1', 'y: ' + name + ' = 1')))
        source = 'class A:\n    X = int\n    class B[T](X): pass\n'
        namespace: dict[str, object] = {}
        exec(source, namespace)
        self.assertIn('A', namespace)
        before = source.replace('class B[T](X): pass', 'class B[T](X):\n        y = 1')
        self.assertEqual(normalized(before), normalized(before.replace('y = 1', 'y: T = 1')))

    def test_generic_methods_preserve_non_plain_class_namespaces(self) -> None:
        for header in ('from typing import NamedTuple\nclass P(NamedTuple):\n    x: int\n',
                       'class P(Base):\n', 'class P[T](Base):\n', 'class P(metaclass=Meta):\n'):
            with self.subTest(header=header):
                before = header + '    def m(self): return 1\n'
                self.assertTrue(differences(before, before.replace('m(self)', 'm[U](self)')))
        before = 'from typing import NamedTuple, overload\nclass P(NamedTuple):\n    x: int\n    def m(self): return 1\n'
        after = before.replace('    def m(self):', '    @overload\n    def m[T](self): ...\n    def m(self):')
        self.assertTrue(differences(before, after))
        for header in ('class P:\n', 'class P(object):\n', 'class P[T]:\n',
                       'from enum import Enum\nclass P(Enum):\n'):
            with self.subTest(header=header):
                before = header + '    def m(self): return 1\n'
                self.assertEqual(normalized(before), normalized(before.replace('m(self)', 'm[U](self)')))

    def test_pep695_class_parameters_are_visible_to_annotations_and_methods(self) -> None:
        for before, after in (
            ('class C[T]:\n    def get(self, x):\n        return x\n',
             'class C[T]:\n    def get(self, x: T) -> T:\n        return x\n'),
            ('class C[T]:\n    x = 1\n', 'class C[T]:\n    x: T = 1\n'),
            ('class C[T]:\n    def get(self, x):\n        def inner(y): return y\n        return inner(x)\n',
             'class C[T]:\n    def get(self, x):\n        def inner(y: T) -> T: return y\n        return inner(x)\n'),
            ('class C[T]:\n    def get(self, x):\n        return T\n',
             'class C[T]:\n    def get(self, x: T) -> T:\n        return T\n')):
            with self.subTest(after=after):self.assertEqual(normalized(before), normalized(after))

    def test_pep695_stub_interfaces_require_pure_bounds_and_safe_bodies(self) -> None:
        for source in (
            'from typing import Protocol\nclass P[T](Protocol):\n    def read(self) -> T: ...\n',
            'from typing import Protocol\nclass P[T: undefined_name](Protocol):\n    def read[U](self, x: T) -> U: ...\n',
            'from typing import TypedDict\nclass P[T](TypedDict):\n    value: T\n'):
            with self.subTest(source=source):self.assertEqual(normalized(source), normalized(''))
        for source in (
            'from typing import Protocol\nclass P[T: make()](Protocol):\n    def read(self) -> T: ...\n',
            'from typing import Protocol\nclass P[T](Protocol):\n    def read[U: make()](self) -> U: ...\n'):
            with self.subTest(source=source):self.assertTrue(differences('', source))

    def test_pep695_type_alias_is_a_noop(self) -> None:
        before = 'def f(x): return x\n'
        after = 'type Pair[T: int] = tuple[T, T]\ndef f(x: Pair[int]): return x\n'
        self.assertEqual(normalized(before), normalized(after))

    def test_type_alias_rebinding_and_runtime_uses_are_reported(self) -> None:
        for before, after in (
            ('X = 1\nprint(X)\n', 'X = 1\ntype X = int\nprint(X)\n'),
            ('print(X)\n', 'type X = int\nprint(X)\n'),
            ('class C:\n    X = 1\n', 'class C:\n    X = 1\n    type X = int\n'),
            ('class C:\n    y = X\n', 'class C:\n    type X = int\n    y = X\n'),
            ('class C:\n    pass\nprint(C.X)\n', 'class C:\n    pass\n    type X = int\nprint(C.X)\n'),
            ('def f(x: make(X)): pass\n', 'type X = int\ndef f(x: make(X)): pass\n'),
            ('def f():\n    print(X)\n', 'def f():\n    type X = int\n    print(X)\n'),
            ('def f():\n    type X[T: int] = make(T)\n    return X\n',
             'def f():\n    type X[T: float] = make(T)\n    return X\n')):
            with self.subTest(after=after):self.assertTrue(differences(before, after))
        for binding in ('import app as X', 'def X(): pass', 'class X: pass', 'X = 1'):
            with self.subTest(binding=binding):
                before = binding + '\n'
                self.assertEqual(differences(before, before + 'type X = int\n'), ['<module>'])
        for args, binding in (('X', 'pass'), ('', 'global X'), ('', 'nonlocal X')):
            with self.subTest(args=args, binding=binding):
                before = 'def f(' + args + '):\n    ' + binding + '\n'
                self.assertEqual(differences(before, before + '    type X = int\n'), ['f'])

    def test_type_alias_removal_waits_for_the_whole_normalized_scope(self) -> None:
        for before, after in (
            ('def f():\n    return X\n', 'def f():\n    return X\n    type X = int\n'),
            ('class C:\n    y = X\n', 'class C:\n    y = X\n    type X = int\n'),
            ('if ready:\n    print(X)\n', 'if ready:\n    type X = int\n    print(X)\n'),
            ('if ready:\n    pass\nprint(X)\n', 'if ready:\n    type X = int\n    pass\nprint(X)\n')):
            with self.subTest(after=after):self.assertTrue(differences(before, after))
        for before, after in (
            ('def f(x): return x\n', 'type X = int\ndef f(x: X): return x\n'),
            ('class C:\n    def f(self, x): return x\n',
             'class C:\n    type X = int\n    def f(self, x: X): return x\n'),
            ('class C:\n    pass\ndef f(x): return x\n',
             'class C:\n    pass\n    type X = int\ndef f(x: C.X): return x\n'),
            ('def f():\n    def inner(x): return x\n    return inner\n',
             'def f():\n    type X = int\n    def inner(x: X): return x\n    return inner\n')):
            with self.subTest(after=after):self.assertEqual(normalized(before), normalized(after))

    def test_runtime_alias_dependencies_are_preserved(self) -> None:
        for before, after in (
            ('type Y = X\nprint(Y.__value__)\n', 'type X = int\ntype Y = X\nprint(Y.__value__)\n'),
            ('def f():\n    type Y = X\n    return Y.__value__\n',
             'type X = int\ndef f():\n    type Y = X\n    return Y.__value__\n')):
            with self.subTest(after=after):self.assertTrue(differences(before, after))
        before = 'class C:\n    pass\ndef f(x): return x\n'
        after = 'type X = int\nclass C:\n    pass\n    type Y = X\ndef f(x: C.Y): return x\n'
        self.assertEqual(normalized(before), normalized(after))

    def test_class_aliases_preserve_custom_metaclass_namespaces(self) -> None:
        before = ('class Meta(type):\n    def __new__(m, n, b, ns):\n'
                  '        return super().__new__(m, n, b, dict(ns, marker=tuple(ns)))\n'
                  'class C(metaclass=Meta):\n    pass\n')
        self.assertTrue(differences(before, before + '    type X = int\n'))

    def test_pep695_shadowing_keeps_runtime_symbols(self) -> None:
        for before, after in (
            ('from typing import cast\ndef f(x): return cast(int, x)\n',
             'from typing import cast\ndef f[cast](x): return cast(int, x)\n'),
            ('from typing import TYPE_CHECKING\ndef f(x):\n    if TYPE_CHECKING: return x\n',
             'from typing import TYPE_CHECKING\ndef f[TYPE_CHECKING](x):\n    if TYPE_CHECKING: return x\n'),
            ('from typing import Protocol\nclass P(Protocol): pass\n',
             'from typing import Protocol\nclass P[Protocol](Protocol): pass\n'),
            ('from typing import Protocol\nclass Base(Protocol): pass\n',
             'from typing import Protocol\nclass Base(Protocol): pass\nclass P[Base](Base): pass\n')):
            with self.subTest(after=after):self.assertTrue(differences(before, after))
        for before, after in (
            ('from typing import cast\nclass C[T](Base, metaclass=Meta): pass\n',
             'from typing import cast\nclass C[T](cast(T, Base), metaclass=cast(T, Meta)): pass\n'),
            ('from typing import cast\n@decorate\nclass C[cast]: pass\n',
             'from typing import cast\n@cast(int, decorate)\nclass C[cast]: pass\n'),
            ('from typing import cast\ndef f[T](x): return x\n',
             'from typing import cast\ndef f[T](x): return cast(T, x)\n'),
            ('class C[T]:\n    from typing import cast\n    def m[U](self, x):\n        def inner[V](y): return cast(int, y)\n        return inner(x)\n',
             'class C[T]:\n    from typing import cast\n    def m[U](self, x):\n        def inner[V](y: V) -> V: return cast(int, y)\n        return inner(x)\n')):
            with self.subTest(after=after):self.assertEqual(normalized(before), normalized(after))
        before = 'class C:\n    X = int\n    def m[T](self):\n        def inner(x): pass\n'
        self.assertEqual(differences(before, before.replace('inner(x)', 'inner(x: X)')), ['C.m', 'C.m.inner'])

    def test_unavailable_typing_and_abc_imports_are_preserved(self) -> None:
        for module, names in ((typing, ('TypeIs', 'ReadOnly', 'NoSuchType')),
                              (collections.abc, ('ReadOnly', 'NoSuchType'))):
            for name in names:
                if hasattr(module, name):continue
                for alias in ('', ' as T'):
                    with self.subTest(module=module.__name__, name=name, alias=alias):
                        source = 'from ' + module.__name__ + ' import ' + name + alias
                        self.assertTrue(differences('', source))
                        self.assertEqual(normalized(source + ', Mapping'), normalized(source))
            self.assertEqual(normalized('from ' + module.__name__ + ' import Mapping'), normalized(''))

    def test_generic_without_an_interface_base_is_a_runtime_class(self) -> None:
        for imports, base in (('from typing import Generic, TypeVar', 'Generic[T]'),
                              ('import typing as t\nfrom typing import TypeVar', 't.Generic[T]')):
            with self.subTest(base=base):
                header = imports + '\nT = TypeVar("T")\n'
                generic = header + 'class C(' + base + '):\n    pass\n'
                self.assertTrue(differences(header, generic))
                self.assertTrue(differences(generic, generic + 'class Child(C):\n    pass\n'))
        header = 'from typing import Generic, Protocol, TypeVar\nT = TypeVar("T")\n'
        self.assertEqual(normalized(header), normalized(header + 'class C(Protocol[T], Generic[T]):\n    pass\n'))

    def test_union_with_a_string_operand_is_not_a_noop(self) -> None:
        for annotation in ('"Store" | None', 'None | "Store"', 'int | "Store"', '("Store" | None) | int'):
            with self.subTest(annotation=annotation):
                before = 'def f(x): pass\n'
                after = 'def f(x: ' + annotation + ') -> ' + annotation + ': pass\n'
                self.assertTrue(differences(before, after))
                self.assertTrue(differences('x = 0', 'x: ' + annotation + ' = 0'))
        self.assertEqual(normalized('def f(x): pass'), normalized('def f(x: list["Store"] | None): pass'))

    def test_eager_annotations_require_a_runtime_name_binding(self) -> None:
        for before, after in (
            ('def f(x): pass\n', 'def f(x: Undefined): pass\n'),
            ('def f(): pass\n', 'def f() -> list[Undefined]: pass\n'),
            ('x = 0\n', 'x: Undefined = 0\n'),
            ('class C:\n    x = 0\n', 'class C:\n    x: Undefined = 0\n'),
            ('class M:\n    def f(cls): pass\n', 'class M:\n    def f(cls) -> M: pass\n'),
            ('class M:\n    def f(cls, x): pass\n', 'class M:\n    def f(cls, x: M): pass\n'),
            ('def outer():\n    def f(): pass\n    T = int\n',
             'def outer():\n    def f() -> T: pass\n    T = int\n'),
            ('class C:\n    def f(): pass\n    T = int\n',
             'class C:\n    def f() -> T: pass\n    T = int\n')):
            with self.subTest(after=after):self.assertTrue(differences(before, after))
        for before, after in (
            ('def f(x): pass\n', 'def f(x: list[int]) -> str: pass\n'),
            ('def f(x): pass\nclass Later: pass\n', 'def f(x: Later): pass\nclass Later: pass\n'),
            ('def outer(T):\n    def f(): pass\n', 'def outer(T):\n    def f() -> T: pass\n'),
            ('def outer():\n    T = int\n    def f(): pass\n', 'def outer():\n    T = int\n    def f() -> T: pass\n'),
            ('def outer():\n    global T\n    T = int\n    def f(): pass\n',
             'def outer():\n    global T\n    T = int\n    def f() -> T: pass\n'),
            ('def outer():\n    T: int\n    def inner():\n        nonlocal T\n        T = int\n        def f(): pass\n',
             'def outer():\n    T: int\n    def inner():\n        nonlocal T\n        T = int\n        def f() -> T: pass\n'),
            ('class C:\n    T = int\n    def f(): pass\n', 'class C:\n    T = int\n    def f() -> T: pass\n'),
            ('class M:\n    def f(cls): pass\n', 'class M:\n    def f(cls) -> "M": pass\n'),
            ('class M:\n    def f(self):\n        def g(): pass\n',
             'class M:\n    def f(self):\n        def g() -> M: pass\n'),
            ('def f():\n    x = 0\n', 'def f():\n    x: Undefined = 0\n')):
            with self.subTest(after=after):self.assertEqual(normalized(before), normalized(after))

    def test_interface_inheritance_is_removable_only_for_removable_bases(self) -> None:
        before = 'from typing import TypedDict, Protocol, Generic, TypeVar\nT = TypeVar("T")\n'
        for bases in ('Base', 'Base, Generic[T]', 'Protocol[T], Generic[T]'):
            with self.subTest(bases=bases):
                after = before + 'class Base(TypedDict):\n    x: int\nclass Child(' + bases + '):\n    y: str\n'
                self.assertEqual(normalized(before), normalized(after))
        mixed = before + 'class Other: pass\nclass Child(TypedDict, Other):\n    x: int\n'
        self.assertTrue(differences(mixed, mixed.partition('class Child')[0]))

    def test_imported_interface_bases_use_the_matching_source_revision(self) -> None:
        stub = 'from typing import Protocol\nclass A(Protocol):\n    def read(self): ...\n'
        with TemporaryDirectory() as tmp:
            root = Path(tmp); (root / 'monitor').mkdir()
            base = root / 'monitor/base.py'; _ = base.write_text(stub)
            _ = (root / 'monitor/export.py').write_text('from .base import A\n')
            def base_git(command: list[str], **kwargs: object) -> bytes:
                _ = kwargs
                if command[-1] == 'baseline:monitor/base.py':return stub.encode()
                if command[-1] == 'baseline:monitor/export.py':return b'from .base import A\n'
                raise subprocess.CalledProcessError(128, command)
            for header, parent in (('from monitor.base import A\n', 'A'),
                                   ('from .base import A\n', 'A'),
                                   ('from monitor.export import A\n', 'A'),
                                   ('import monitor.base as m\n', 'm.A')):
                with self.subTest(header=header), patch('devtools.typing_noop.subprocess.check_output', side_effect=base_git):
                    source = header + 'class B(' + parent + '):\n    x: int\n'
                    _ = base.write_text(stub)
                    self.assertEqual(normalized(source, 'monitor/use.py', Sources(root)), normalized(header))
                    # The same import resolves to a concrete runtime class only in the working tree.
                    _ = base.write_text(stub.replace('...', 'return 1'))
                    self.assertTrue(differences(source, source, 'monitor/use.py',
                                                Sources(root, 'baseline'), Sources(root)))
            unknown = 'from monitor.missing import A\nclass B(A):\n    x: int\n'
            self.assertTrue(differences(unknown, unknown.partition('class B')[0],
                                        'monitor/use.py', Sources(root), Sources(root)))

    def test_signed_numeric_literal_annotations_are_noops(self) -> None:
        before = 'def f(x): return x\n'
        for literal in ('-1', '+1', '-1.5', '+2j'):
            with self.subTest(literal=literal):
                after = 'from typing import Literal\ndef f(x: Literal[' + literal + ']) -> Literal[' + literal + ']: return x\n'
                self.assertEqual(normalized(before), normalized(after))
        self.assertTrue(differences('x: -factory()', ''))

    def test_eager_annotations_cannot_use_names_bound_only_for_type_checking(self) -> None:
        for guard in ('from typing import TYPE_CHECKING\nif TYPE_CHECKING:',
                      'import typing as t\nif t.TYPE_CHECKING:'):
            before = guard + '\n    from monitor.store import Store\n'
            for definition in ('def f(x: Store): pass\n', 'def f() -> list[Store]: pass\n',
                               'x: Store\n', 'class C:\n    "doc"\n    x: Store\n',
                               'class C:\n    def f(self, x: Store): pass\n'):
                with self.subTest(guard=guard, definition=definition):
                    erased = definition.replace(': Store', '').replace(' -> list[Store]', '')
                    if definition == 'x: Store\n':erased = ''
                    if definition == 'class C:\n    "doc"\n    x: Store\n':erased = 'class C:\n    "doc"\n'
                    self.assertTrue(differences(before + erased, before + definition))
            self.assertEqual(normalized(before + 'def f(x): pass\n'),
                             normalized(before + 'def f(x: "Store") -> "Store": pass\n'))
            self.assertEqual(normalized(before + 'def f():\n    x = 0\n'),
                             normalized(before + 'def f():\n    x: Store = 0\n'))
            bound = before + 'Store = int\ndef f(x): pass\n'
            self.assertEqual(normalized(bound), normalized(bound.replace('f(x)', 'f(x: Store)')))

    def test_string_field_markers_are_preserved(self) -> None:
        for header in ('from dataclasses import dataclass\n@dataclass\nclass C:',
                       'from typing import NamedTuple\nclass C(NamedTuple):',
                       'import msgspec as ms\nclass C(ms.Struct):'):
            for annotation in ('ClassVar[int]', ' InitVar[int] ', 'KW_ONLY', 'typing.ClassVar[int]',
                               'dataclasses.InitVar[int]', 'dataclasses.KW_ONLY'):
                with self.subTest(header=header, annotation=annotation):
                    before = header + '\n    y: ' + repr(annotation) + ' = 0\n'
                    self.assertTrue(differences(before, before.replace(repr(annotation), '"int"')))
            plain = header + '\n    y: "Store" = 0\n'
            self.assertEqual(normalized(plain), normalized(plain.replace('"Store"', '"Other"')))
        for imports, annotation in (('from typing import ClassVar as CV', 'CV[int]'),
                                    ('import typing as t', 't.ClassVar[int]'),
                                    ('from dataclasses import InitVar as IV', 'IV[int]'),
                                    ('import dataclasses as d', 'd.KW_ONLY')):
            with self.subTest(annotation=annotation):
                before = imports + '\nfrom dataclasses import dataclass\n@dataclass\nclass C:\n    y: ' + repr(annotation) + ' = 0\n'
                self.assertTrue(differences(before, before.replace(repr(annotation), '"int"')))

    def test_duplicate_function_definitions_are_reported_distinctly(self) -> None:
        before = 'class C:\n    @property\n    def x(self): return 1\n    @x.setter\n    def x(self, value): self._x = value\n'
        self.assertEqual(differences(before, before.replace('return 1', 'return 2')), ['C.x'])
        self.assertEqual(differences(before, before.replace('self._x = value', 'self._x = 2')), ['C.x#2'])
        before = 'def f(): return 1\ndef f(): return 2\n'
        self.assertEqual(differences(before, before.replace('return 1', 'return 3')), ['f'])
        self.assertEqual(differences(before, before.replace('return 2', 'return 3')), ['f#2'])

    def test_type_checking_else_and_elif_keep_runtime_statements(self) -> None:
        prefix = 'from typing import TYPE_CHECKING\n'
        for tail, expected in (
            ('else:\n    value = 1\n', 'value = 1\n'),
            ('elif ready:\n    value = 1\nelse:\n    value = 2\n',
             'if ready:\n    value = 1\nelse:\n    value = 2\n'),
            ('else:\n    if TYPE_CHECKING:\n        value = 0\n    else:\n        value = 1\n', 'value = 1\n')):
            with self.subTest(tail=tail):
                source = prefix + 'if TYPE_CHECKING:\n    from app import Hidden\n' + tail
                self.assertEqual(normalized(source), normalized(expected))
                self.assertTrue(differences(source, source.replace('value = 1', 'value = 3')))

    def test_side_effectful_annotations_and_cast_types_are_preserved(self) -> None:
        for source in ('def f(x: factory(1)): return x', 'def f() -> factory(1): return 0',
                       'x: factory(1)', 'x: factory(1) = 0',
                       'class C:\n    x: factory(1)\n',
                       'from typing import cast\nx = cast(factory(1), value)',
                       'from typing import cast\nx = cast(int, value, unexpected=factory(1))'):
            with self.subTest(source=source):
                self.assertTrue(differences(source, source.replace('factory(1)', 'factory(2)')))
        for annotation in ('[t for t in types]', '{"x": int}', 'int if flag else str', '-t', 'lambda: int'):
            with self.subTest(annotation=annotation):
                self.assertTrue(differences('x: ' + annotation, ''))

    def test_unbound_bare_function_annotation_preserves_local_identity(self) -> None:
        before = 'x = 1\ndef f():\n    return x\n'
        after = 'x = 1\ndef f():\n    x: int\n    return x\n'
        self.assertTrue(differences(before, after))
        for binding in ('x = 0', 'x += 1', 'for x in values: pass', 'with manager() as x: pass',
                        'try:\n        run()\n    except ValueError as x:\n        pass',
                        '(x := 0)', 'import app as x', 'from app import x', 'del x',
                        'def x(): pass', 'class x: pass', 'global x', 'nonlocal x'):
            with self.subTest(binding=binding):
                before = 'def f():\n    ' + binding + '\n    return x\n'
                after = before.replace('    return x', '    x: int\n    return x')
                self.assertEqual(normalized(before), normalized(after))
        for inner in ('def inner():\n        x = 0', '[x for x in values]', 'lambda x: x'):
            with self.subTest(inner=inner):
                before = 'def f():\n    ' + inner + '\n    return x\n'
                self.assertTrue(differences(before, before.replace('    return x', '    x: int\n    return x')))

    def test_field_markers_and_msgspec_structs_define_runtime_fields(self) -> None:
        for header, annotation in (
            ('from dataclasses import dataclass\nfrom typing import ClassVar\n@dataclass\nclass C:', 'ClassVar[int]'),
            ('from dataclasses import dataclass as dc, InitVar as IV\n@dc\nclass C:', 'IV[int]'),
            ('import dataclasses as dc\n@dc.dataclass\nclass C:', 'dc.KW_ONLY'),
            ('import typing as t\nfrom dataclasses import dataclass\n@dataclass\nclass C:', 't.ClassVar[int]'),
            ('from typing import NamedTuple as NT, ClassVar as CV\nclass C(NT):', 'CV[int]')):
            with self.subTest(annotation=annotation):
                before = header + '\n    y: ' + annotation + ' = 0\n'
                self.assertTrue(differences(before, before.replace(annotation, 'int')))
        for header in ('import msgspec\nclass C(msgspec.Struct):',
                       'import msgspec as ms\nclass C(ms.Struct):',
                       'from msgspec import Struct as S\nclass C(S):'):
            with self.subTest(header=header):
                before = header + '\n    y = 0\n'
                self.assertTrue(differences(before, before.replace('y = 0', 'y: int = 0')))
                field = header + '\n    y: int = 0\n'
                self.assertEqual(normalized(field), normalized(field.replace('int', 'str')))

    def test_only_undecorated_interface_classes_with_stub_methods_are_removed(self) -> None:
        for base in ('TypedDict', 'Protocol'):
            header = 'from typing import ' + base + '\n'
            for body in ('    def f(self): return 1\n', '    def f(self):\n        "doc"\n        return 1\n'):
                with self.subTest(base=base, body=body):
                    before = header + 'class C(' + base + '):\n' + body
                    self.assertTrue(differences(before, before.replace('return 1', 'return 2')))
            before = header + '@decorate(1)\nclass C(' + base + '):\n    x: int\n'
            self.assertTrue(differences(before, before.replace('decorate(1)', 'decorate(2)')))
            for stub in ('pass', '...', '"doc"', '"doc"; ...'):
                with self.subTest(base=base, stub=stub):
                    source = header + 'class C(' + base + ', total=False):\n    def f(self): ' + stub + '\n'
                    self.assertEqual(normalized(source), normalized(''))

    def test_runtime_typing_and_collections_imports_are_preserved(self) -> None:
        for statement, reference in (
            ('from typing import Mapping', 'Mapping'),
            ('from collections.abc import Mapping as M', 'M'),
            ('import typing', 'typing.Mapping'), ('import typing as t', 't.Mapping'),
            ('import collections.abc', 'collections.abc.Mapping'),
            ('import collections.abc as abc', 'abc.Mapping')):
            with self.subTest(statement=statement):
                before = statement + '\nx = ' + reference + '\n'
                self.assertTrue(differences(before, before.split('\n', 1)[1]))
                self.assertTrue(differences(before, before.replace(statement, 'from app import Mapping')))
                self.assertEqual(normalized(statement + '\nx: ' + reference), normalized(''))
        before = 'from typing import Mapping, Iterable\nx = Mapping\n'
        self.assertEqual(normalized(before), normalized('from typing import Mapping\nx = Mapping\n'))

    def test_only_imported_typing_and_dataclass_symbols_are_special(self) -> None:
        for decorator in ('override', 'overload'):
            for prefix in ('from app import ' + decorator + '\n',
                           'def ' + decorator + '(f): return f\n',
                           'from typing import ' + decorator + '\n' + decorator + ' = decorate\n'):
                with self.subTest(decorator=decorator, prefix=prefix):
                    before = prefix + '@' + decorator + '\ndef f(): return 1\n'
                    self.assertTrue(differences(before, before.replace('@' + decorator + '\n', '')))
        for source in ('from typing import override\n@override(factory(1))\ndef f(): return 0\n',
                       'from typing import cast\nx = cast()(int, value)\n',
                       'from typing import TYPE_CHECKING\nif TYPE_CHECKING():\n    value = 1\n'):
            with self.subTest(source=source):
                changed = source.replace('factory(1)', 'factory(2)').replace('value = 1', 'value = 2').replace('cast()(', 'cast(')
                self.assertTrue(differences(source, changed))
        for prefix in ('from app import cast\n', 'def cast(t, x): return t(x)\n'):
            before = prefix + 'x = cast(int, value)\n'
            self.assertTrue(differences(before, prefix + 'x = value\n'))
        for annotation in ('def install(value: (cast := replacement)): pass\n',
                           'value: (cast := replacement)\n'):
            with self.subTest(annotation_binding=annotation):
                before = 'from typing import cast\n' + annotation + 'x = cast(int, value)\n'
                self.assertTrue(differences(before, before.replace('cast(int,', 'cast(float,')))
        for before in ('from typing import cast\ndef f():\n    global cast\n    cast = replacement\n    return cast(int, value)\n',
                       'def outer():\n    from typing import cast\n    def f():\n        nonlocal cast\n        cast = replacement\n        return cast(int, value)\n    return f\n'):
            with self.subTest(rebound_scope=before):
                self.assertTrue(differences(before, before.replace('cast(int,', 'cast(float,')))
        before = 'TYPE_CHECKING = True\nif TYPE_CHECKING:\n    value = 1\n'
        self.assertTrue(differences(before, before.replace('value = 1', 'value = 2')))
        for base in ('TypedDict', 'Protocol'):
            before = 'from app import ' + base + '\nclass C(' + base + '):\n    value = 1\n'
            self.assertTrue(differences(before, before.replace('value = 1', 'value = 2')))
        for symbol, header in (('dataclass', 'from app import dataclass\n@dataclass\nclass C:'),
                               ('NamedTuple', 'from app import NamedTuple\nclass C(NamedTuple):')):
            with self.subTest(symbol=symbol):
                before = header + '\n    y = 0\n'
                self.assertEqual(normalized(before), normalized(before.replace('y = 0', 'y: int = 0')))
