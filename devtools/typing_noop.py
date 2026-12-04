"""Compare changed Python ASTs after erasing runtime-neutral typing syntax.

Run from the checkout: python devtools/typing_noop.py --base origin/main
Optional --exclude prefixes allow a production-only check, e.g. tests/ and devtools/.
No imports from the files being checked are executed.
Function __type_params__ is introspection metadata, like __annotations__ and
the typing.get_overloads() registry, and is erased when no runtime use survives.
"""
import argparse
import ast
import builtins
import collections.abc
import copy
from pathlib import Path
import subprocess
from importlib.util import resolve_name
import re
import typing


# ast.NodeTransformer.visit is typed to return Any; this Callable declares the bound method's results for callers to narrow with isinstance.
def transform(visit: typing.Callable[[ast.AST], ast.AST | list[object] | None],
              node: ast.AST) -> ast.AST | list[object] | None:
    return visit(node)


def pure(node: object) -> bool:
    """Erase type expressions made of names, indexing, unions and literal values.

    Calls and other potentially effectful operations must survive comparison.
    Signed numeric literals do not invoke a user-defined unary operator.
    """
    if node is None or isinstance(node, (ast.Name, ast.Constant)):return True
    if isinstance(node, ast.Attribute):return pure(node.value)
    if isinstance(node, ast.Subscript):return pure(node.value) and pure(node.slice)
    if isinstance(node, (ast.Tuple, ast.List)):return all(pure(e) for e in node.elts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        # Forward references are strings only as whole annotations or type
        # arguments; a string operand cannot form a runtime union.
        return not any(isinstance(value, ast.Constant) and isinstance(value.value, str)
                       for value in (node.left, node.right)) and pure(node.left) and pure(node.right)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        return isinstance(node.operand, ast.Constant) and type(node.operand.value) in (int, float, complex)
    return False


class Bindings(ast.NodeVisitor):
    """Bindings in one lexical scope, never in nested bodies or comp targets.

    Ambiguous/reassigned/conditional imports have no trusted origin. This is
    deliberately conservative: a same-named application value must survive.
    """
    def __init__(self, body: list[ast.stmt], kind: str, args: ast.arguments | None = None, package: str = '') -> None:
        self.kind: str = kind
        self.package: str = package
        self.origins: dict[str, str | None] = {}
        self.bound: set[str] = set()
        self.globals: set[str] = set(); self.nonlocals: set[str] = set()
        self.available: set[str] = set(); self.class_name: str = ''
        self.conditional: int = 0
        if args:
            for node in ast.walk(args):
                if isinstance(node, ast.arg):self.bind(node.arg)
        for node in body:self.visit(node)

    def bind(self, name: str, origin: str | None = None, other: bool = True) -> None:
        if name in self.origins and self.origins[name] != origin:self.origins[name] = None
        else:self.origins[name] = origin
        if other:self.bound.add(name)

    def target(self, node: ast.AST, other: bool = True) -> None:
        if isinstance(node, ast.Name):self.bind(node.id, other=other)
        elif isinstance(node, (ast.Tuple, ast.List)):
            for item in node.elts:self.target(item, other)
        elif isinstance(node, ast.Starred):self.target(node.value, other)

    @typing.override
    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.bind(alias.asname or alias.name.split('.')[0],
                      None if self.conditional else alias.name if alias.asname else alias.name.split('.')[0])

    @typing.override
    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        module = node.module or ''
        if node.level:
            try:module = resolve_name('.' * node.level + module, self.package)
            except (ImportError, ValueError):module = None
        for alias in node.names:
            self.bind(alias.asname or alias.name,
                      None if self.conditional or module is None else module + '.' + alias.name)

    @typing.override
    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:self.target(target)
        self.visit(node.value)

    @typing.override
    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if self.kind != 'function':self.visit(node.annotation)
        if node.value is not None:
            self.target(node.target); self.visit(node.value)
        elif self.kind == 'function':self.target(node.target, other=False)

    @typing.override
    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        self.target(node.target); self.visit(node.value)

    @typing.override
    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        self.target(node.target); self.visit(node.value)

    @typing.override
    def visit_Delete(self, node: ast.Delete) -> None:
        for target in node.targets:self.target(target)

    @typing.override
    def visit_For(self, node: ast.For | ast.AsyncFor) -> None:
        self.target(node.target); self.control(node)

    if typing.TYPE_CHECKING:
        @typing.override
        def visit_AsyncFor(self, node: ast.For | ast.AsyncFor) -> None: ...
    visit_AsyncFor = visit_For

    @typing.override
    def visit_With(self, node: ast.With | ast.AsyncWith) -> None:
        for item in node.items:
            if item.optional_vars:self.target(item.optional_vars)
        self.control(node)

    if typing.TYPE_CHECKING:
        @typing.override
        def visit_AsyncWith(self, node: ast.With | ast.AsyncWith) -> None: ...
    visit_AsyncWith = visit_With

    @typing.override
    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name:self.bind(node.name)
        self.control(node)

    @typing.override
    def visit_Global(self, node: ast.Global) -> None:
        self.globals.update(node.names); self.bound.update(node.names)

    @typing.override
    def visit_Nonlocal(self, node: ast.Nonlocal) -> None:
        self.nonlocals.update(node.names); self.bound.update(node.names)

    @typing.override
    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.bind(node.name)
        # Defaults/decorators/annotations execute in this scope; the body does not.
        annotations = [a.annotation for a in ast.walk(node.args) if isinstance(a, ast.arg) and a.annotation]
        if node.returns:annotations.append(node.returns)
        for value in node.decorator_list + node.args.defaults + [v for v in node.args.kw_defaults if v] + annotations:self.visit(value)

    if typing.TYPE_CHECKING:
        @typing.override
        def visit_AsyncFunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None: ...
    visit_AsyncFunctionDef = visit_FunctionDef

    @typing.override
    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.bind(node.name)
        for value in node.decorator_list + node.bases + [k.value for k in node.keywords]:self.visit(value)

    @typing.override
    def visit_Lambda(self, node: ast.Lambda) -> None:
        for value in node.args.defaults + [v for v in node.args.kw_defaults if v]:self.visit(value)

    @typing.override
    def visit_TypeAlias(self, node: ast.TypeAlias) -> None:self.target(node.name)

    @typing.override
    def visit_comprehension(self, node: ast.comprehension) -> None:
        # A walrus in a comp belongs to its enclosing scope; the for target does not.
        self.visit(node.iter)
        for condition in node.ifs:self.visit(condition)

    def control(self, node: ast.AST) -> None:
        self.conditional += 1
        self.generic_visit(node)
        self.conditional -= 1

    if typing.TYPE_CHECKING:
        @typing.override
        def visit_If(self, node: ast.If) -> None: ...
    visit_If = control
    if typing.TYPE_CHECKING:
        @typing.override
        def visit_While(self, node: ast.While) -> None: ...
    visit_While = control
    if typing.TYPE_CHECKING:
        @typing.override
        def visit_Try(self, node: ast.Try) -> None: ...
    visit_Try = control
    if typing.TYPE_CHECKING:
        @typing.override
        def visit_TryStar(self, node: ast.TryStar) -> None: ...
    visit_TryStar = control
    if typing.TYPE_CHECKING:
        @typing.override
        def visit_Match(self, node: ast.Match) -> None: ...
    visit_Match = control


def stub(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    body = list(node.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):_ = body.pop(0)
    return all(isinstance(s, ast.Pass) or isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and s.value.value is Ellipsis for s in body)


def scope_aliases(node: ast.AST) -> collections.abc.Iterator[ast.TypeAlias]:
    if isinstance(node, ast.TypeAlias):
        yield node; return
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):return
    for child in ast.iter_child_nodes(node):yield from scope_aliases(child)


def names_outside_aliases(node: ast.AST) -> set[str]:
    if isinstance(node, ast.TypeAlias):return set()
    names: set[str] = {node.id} if isinstance(node, ast.Name) else set()
    for child in ast.iter_child_nodes(node):names.update(names_outside_aliases(child))
    return names


def prune_aliases(body: list[ast.stmt], bound: set[str]) -> list[ast.stmt]:
    root = ast.Module(body=body, type_ignores=[])
    aliases = list(scope_aliases(root)); candidates = {id(a) for a in aliases}
    names = names_outside_aliases(root) | bound
    # Nested scopes have already pruned their aliases; their retained values
    # and retained local aliases may depend on names in this scope.
    for node in ast.walk(root):
        if isinstance(node, ast.TypeAlias) and id(node) not in candidates:
            names.update(n.id for n in ast.walk(node) if isinstance(n, ast.Name))
    kept: set[int] = set()
    while True:
        pending = [a for a in aliases if id(a) not in kept and a.name.id in names]
        if not pending:break
        for alias in pending:
            kept.add(id(alias))
            names.update(n.id for n in ast.walk(alias) if isinstance(n, ast.Name))
    class PruneAliases(ast.NodeTransformer):
        @typing.override
        def visit_TypeAlias(self, node: ast.TypeAlias) -> ast.TypeAlias | None:
            return node if id(node) not in candidates or id(node) in kept else None
    _ = PruneAliases().generic_visit(root)
    return root.body


class Sources:
    """Read and cache project interfaces from one source revision; execute nothing."""
    def __init__(self, root: str | Path, ref: str | None = None) -> None:
        self.root: Path = Path(root)
        self.ref: str | None = ref
        self.cache: dict[str, set[str]] = {}

    def read(self, path: str) -> str | None:
        try:
            if self.ref:return subprocess.check_output(['git', '-C', str(self.root), 'show',
                                                        self.ref + ':' + path], stderr=subprocess.DEVNULL).decode()
            return (self.root / path).read_text()
        except (OSError, subprocess.CalledProcessError, UnicodeError):return None

    def interfaces(self, path: str) -> set[str]:
        if path not in self.cache:
            # A cycle is unresolved until parsing finishes, so it stays conservative.
            self.cache[path] = set()
            source = self.read(path)
            if source is not None:
                try:
                    parsed = ast.parse(source)
                    normalizer = Normalize(parsed, path, self)
                    _ = normalizer.visit(parsed)
                    exports = set(normalizer.removable)
                    for name, origin in normalizer.scopes[0].origins.items():
                        if origin and self.removable(origin):exports.add(name)
                    self.cache[path] = exports
                except SyntaxError:pass
        return self.cache[path]

    def removable(self, origin: str) -> bool:
        module, _, symbol = origin.rpartition('.')
        if not module:return False
        path = module.replace('.', '/')
        return any(symbol in self.interfaces(candidate) for candidate in (path + '.py', path + '/__init__.py'))


class Normalize(ast.NodeTransformer):
    if typing.TYPE_CHECKING:
        @typing.overload
        def visit(self, node: ast.expr) -> ast.expr: ...
        @typing.overload
        def visit(self, node: ast.arguments) -> ast.arguments: ...
        @typing.overload
        def visit(self, node: ast.Assign) -> ast.stmt: ...
        @typing.overload
        def visit(self, node: ast.AST) -> ast.AST | list[object] | None: ...
        @typing.override
        def visit(self, node: ast.AST) -> ast.AST | list[object] | None: ...

    def __init__(self, tree: ast.Module, path: str | None = None, sources: Sources | None = None) -> None:
        module = (path or '').removesuffix('.py').replace('/', '.')
        self.package: str = module.removesuffix('.__init__') if module.endswith('.__init__') else module.rpartition('.')[0]
        self.scopes: list[Bindings] = [Bindings(tree.body, 'module', package=self.package)]
        self.sources: Sources | None = sources
        self.removable: set[str] = set()
        self.module_classes: set[int] = {id(n) for n in tree.body if isinstance(n, ast.ClassDef)}
        self.fields: bool = False
        self.plain_class: bool = True
        self.class_alias_bodies: list[tuple[list[ast.stmt], set[str]]] = []
        self.module_alias_bound: set[str] = set()
        self.scopes[0].available = self.runtime_bindings(tree.body, 'module').bound

    def runtime_bindings(self, body: list[ast.stmt], kind: str) -> Bindings:
        normalizer = self
        class RuntimeBindings(Bindings):
            @typing.override
            def visit_If(scope, node: ast.If) -> None:
                if normalizer.is_symbol(node.test, 'typing.TYPE_CHECKING'):
                    for statement in node.orelse:scope.visit(statement)
                else:scope.control(node)

            # These affect lexical scope without supplying a runtime value.
            @typing.override
            def visit_Delete(scope, node: ast.Delete) -> None:pass
            @typing.override
            def visit_Global(scope, node: ast.Global) -> None:scope.globals.update(node.names)
            @typing.override
            def visit_Nonlocal(scope, node: ast.Nonlocal) -> None:scope.nonlocals.update(node.names)
        return RuntimeBindings(body, kind, package=self.package)

    def visible_scopes(self) -> list[Bindings]:
        # Only annotation scopes directly inside a class can see its namespace.
        return [scope for i, scope in enumerate(self.scopes) if scope.kind != 'class' or
                all(inner.kind == 'type_params' for inner in self.scopes[i + 1:])]

    def runtime_name(self, name: str) -> bool:
        visible = self.visible_scopes()
        constructing = {scope.class_name for scope in visible if scope.kind == 'class'}
        for scope in reversed(visible):
            if scope.kind == 'module':
                return name in vars(builtins) or name not in constructing and name in scope.available
            if scope.kind == 'function':
                if name in scope.globals:
                    return name in scope.available or name in self.scopes[0].available or name in vars(builtins)
                if name in scope.nonlocals:
                    if name in scope.available:return True
                    continue
                if name in scope.origins:return name in scope.available
            elif name in scope.available:return True
        return False

    def erasable_annotation(self, node: ast.expr | None, evaluated: bool = True) -> bool:
        if not pure(node):return False
        if evaluated and node is not None:
            for name in (n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)):
                if not self.runtime_name(name):return False
        return True

    def field_marker(self, node: ast.expr) -> bool:
        markers = ('typing.ClassVar', 'dataclasses.InitVar', 'dataclasses.KW_ONLY')
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value.strip()
            if text.startswith(('ClassVar', 'InitVar', 'KW_ONLY') + markers):return True
            head = re.match(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*', text)
            if not head:return False
            node = ast.parse(head.group(), mode='eval').body
        return self.symbol(node) in markers

    @typing.override
    def visit_Module(self, node: ast.Module) -> ast.Module:
        node.body = self.normalize_body(node.body, 'module')
        # Class aliases are attributes; wait until external runtime accesses survive.
        attributes = {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)}
        for body, bound in reversed(self.class_alias_bodies):
            body[:] = prune_aliases(body, bound | attributes)
        node.body = prune_aliases(node.body, self.module_alias_bound)
        return node

    def interface_base(self, node: ast.expr) -> bool:
        if not pure(node):return False
        origin = self.symbol(node)
        if origin in ('typing.TypedDict', 'typing.Protocol'):return True
        if origin == 'typing.Generic' and isinstance(node, ast.Subscript):return True
        base = node.value if isinstance(node, ast.Subscript) else node
        if (isinstance(base, ast.Name) and base.id in self.removable and
                all(s.kind == 'type_params' and base.id not in s.origins for s in self.scopes[1:])):return True
        return bool(origin and self.sources and self.sources.removable(origin))

    def symbol(self, node: ast.AST | None) -> str | None:
        if isinstance(node, ast.Subscript):return self.symbol(node.value)
        if isinstance(node, ast.Attribute):
            root = self.symbol(node.value)
            return root + '.' + node.attr if root else None
        if not isinstance(node, ast.Name):return None
        scopes = self.visible_scopes()
        if scopes[-1].kind == 'function':
            if node.id in scopes[-1].globals:
                return scopes[-1].origins.get(node.id, scopes[0].origins.get(node.id))
            if node.id in scopes[-1].nonlocals:
                if node.id in scopes[-1].origins:return scopes[-1].origins[node.id]
                scopes = [s for s in scopes[:-1] if s.kind in ('function', 'type_params')]
        for scope in reversed(scopes):
            if node.id in scope.origins:return scope.origins[node.id]
        return None

    def is_symbol(self, node: ast.AST | None, origin: str) -> bool:
        # Only dataclass's parameterized decorator form is a known wrapper.
        # Calling TYPE_CHECKING/override, or using cast() as a callee, is runtime code.
        if origin == 'dataclasses.dataclass' and isinstance(node, ast.Call):node = node.func
        return self.symbol(node) == origin

    def normalize_body(self, body: list[ast.stmt], kind: str, args: ast.arguments | None = None) -> list[ast.stmt]:
        normalizer = self
        class NonAliasBindings(Bindings):
            @typing.override
            def visit_TypeAlias(self, node: ast.TypeAlias) -> None:pass
            @typing.override
            def visit_If(self, node: ast.If) -> None:
                if normalizer.is_symbol(node.test, 'typing.TYPE_CHECKING'):
                    for statement in node.orelse:self.visit(statement)
                else:self.control(node)
        bound = NonAliasBindings(body, kind, args, self.package).bound
        result = self.statements(body)
        if kind == 'class':
            if not self.plain_class:
                bound.update(a.name.id for a in scope_aliases(ast.Module(body=result, type_ignores=[])))
            self.class_alias_bodies.append((result, bound))
            return result
        if kind == 'module':self.module_alias_bound = bound
        return prune_aliases(result, bound)

    def statements(self, body: list[ast.stmt]) -> list[ast.stmt]:
        out: list[ast.stmt] = []
        for statement in body:
            scope = self.scopes[-1]
            bindings = self.runtime_bindings([statement], scope.kind).bound
            if len(self.scopes) == 1:
                self.removable.difference_update(Bindings([statement], 'module', package=self.package).bound)
            value = transform(self.visit, statement)
            if isinstance(value, list):
                for item in value:
                    if not isinstance(item, ast.stmt):raise TypeError('expected a normalized statement')
                    out.append(item)
            elif value is not None:
                if not isinstance(value, ast.stmt):raise TypeError('expected a normalized statement')
                out.append(value)
            if scope.kind != 'module':
                scope.available.update(bindings)
                if isinstance(statement, ast.Delete):
                    scope.available.difference_update(n.id for n in ast.walk(statement) if isinstance(n, ast.Name))
        return out

    @typing.override
    def visit_arg(self, node: ast.arg) -> ast.arg:
        if self.erasable_annotation(node.annotation):node.annotation = None
        return node

    def type_scope(self, params: list[ast.type_param]) -> Bindings:
        scope = Bindings([], 'type_params', package=self.package)
        for param in params:
            if isinstance(param, (ast.TypeVar, ast.ParamSpec, ast.TypeVarTuple)):scope.bind(param.name)
        scope.available = set(scope.bound)
        return scope

    def pure_type_params(self, params: list[ast.type_param]) -> bool:
        # Python 3.12 type parameters have bounds but no defaults.
        for param in params:
            if not isinstance(param, (ast.TypeVar, ast.ParamSpec, ast.TypeVarTuple)):return False
            if isinstance(param, ast.TypeVar) and not pure(param.bound):return False
        return True

    def expression(self, node: ast.expr) -> ast.expr:
        value = transform(self.visit, node)
        if not isinstance(value, ast.expr):raise TypeError('expected a normalized expression')
        return value

    @typing.override
    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
        # Keep eager annotation/default side effects, even on overload stubs.
        method_params_safe = self.scopes[-1].kind != 'class' or self.plain_class
        annotations = [a.annotation for a in ast.walk(node.args) if isinstance(a, ast.arg)] + [node.returns]
        overload = bool(node.decorator_list and all(self.is_symbol(d, 'typing.overload') for d in node.decorator_list))
        defaults_safe = all(self.erasable_annotation(v) for v in node.args.defaults + [v for v in node.args.kw_defaults if v])
        node.decorator_list = [self.expression(d) for d in node.decorator_list if not self.is_symbol(d, 'typing.override')]
        node.args.defaults = [self.expression(v) for v in node.args.defaults]
        node.args.kw_defaults = [self.expression(v) if v is not None else None for v in node.args.kw_defaults]
        params = self.type_scope(node.type_params)
        self.scopes.append(params)
        if (overload and stub(node) and (not node.type_params or method_params_safe) and self.pure_type_params(node.type_params)
                and all(self.erasable_annotation(a) for a in annotations)
                and defaults_safe):
            _ = self.scopes.pop(); return None
        scope = Bindings(node.body, 'function', node.args, self.package)
        arguments = node.args.posonlyargs + node.args.args + node.args.kwonlyargs
        arguments += [a for a in (node.args.vararg, node.args.kwarg) if a]
        scope.available = {a.arg for a in arguments}
        for argument in arguments:_ = self.visit_arg(argument)
        if self.erasable_annotation(node.returns):node.returns = None
        previous = self.fields; self.fields = False
        self.scopes.append(scope)
        # Erasing a nested stub must not hide an enclosing type parameter use.
        eager_uses = {n.id for definition in ast.walk(ast.Module(body=node.body, type_ignores=[]))
                      if isinstance(definition, (ast.FunctionDef, ast.AsyncFunctionDef)) and stub(definition)
                      for value in definition.decorator_list + definition.args.defaults + [v for v in definition.args.kw_defaults if v]
                      for n in ast.walk(value) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
        node.body = self.normalize_body(node.body, 'function', node.args)
        _ = self.scopes.pop(); self.fields = previous
        remaining = [a.annotation for a in arguments if a.annotation is not None]
        if node.returns is not None:remaining.append(node.returns)
        uses = (n for root in [*remaining, *node.body] for n in ast.walk(root))
        # Function __type_params__ is metadata; surviving name uses are runtime.
        if method_params_safe and self.pure_type_params(node.type_params) and not params.bound.intersection(eager_uses) and not any(
                isinstance(n, ast.Name) and n.id in params.bound or
                isinstance(n, (ast.Global, ast.Nonlocal)) and bool(params.bound.intersection(n.names)) for n in uses):
            node.type_params = []
        _ = self.scopes.pop()
        return node

    if typing.TYPE_CHECKING:
        @typing.override
        def visit_AsyncFunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> ast.FunctionDef | ast.AsyncFunctionDef | None: ...
    visit_AsyncFunctionDef = visit_FunctionDef

    def safe_interface_body(self, node: ast.ClassDef) -> bool:
        for statement in node.body:
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                annotations = [statement.returns] + [a.annotation for a in ast.walk(statement.args) if isinstance(a, ast.arg)]
                defaults_safe = all(self.erasable_annotation(v) for v in statement.args.defaults + [v for v in statement.args.kw_defaults if v])
                self.scopes.append(self.type_scope(statement.type_params))
                safe = (not statement.decorator_list and stub(statement) and
                        self.pure_type_params(statement.type_params) and
                        all(self.erasable_annotation(a) for a in annotations) and
                        defaults_safe)
                _ = self.scopes.pop()
            elif isinstance(statement, ast.AnnAssign):
                safe = statement.value is None and self.erasable_annotation(statement.annotation)
            else:
                safe = isinstance(statement, ast.Pass) or isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant)
            if not safe:return False
            self.scopes[-1].available.update(self.runtime_bindings([statement], 'class').bound)
        return True

    @typing.override
    def visit_ClassDef(self, node: ast.ClassDef) -> ast.ClassDef | None:
        fields = any(self.is_symbol(d, 'dataclasses.dataclass') for d in node.decorator_list)
        node.decorator_list = [self.expression(d) for d in node.decorator_list]
        self.scopes.append(self.type_scope(node.type_params))
        # Generic supplies type parameters, not an interface marker. At least
        # one base must be a TypedDict/Protocol or an inherited interface.
        interface = (any(self.symbol(b) != 'typing.Generic' for b in node.bases) and
                     all(self.interface_base(b) for b in node.bases))
        scope = Bindings(node.body, 'class', package=self.package)
        scope.class_name = node.name; scope.available = set()
        self.scopes.append(scope)
        safe_body = bool(interface and not node.decorator_list and self.pure_type_params(node.type_params)
                         and self.safe_interface_body(node))
        _ = self.scopes.pop(); scope.available.clear()
        if safe_body and all(self.erasable_annotation(k.value) for k in node.keywords):
            if id(node) in self.module_classes:self.removable.add(node.name)
            _ = self.scopes.pop()
            return None
        fields = fields or any(self.symbol(b) in ('typing.NamedTuple', 'msgspec.Struct') for b in node.bases)
        node.bases = [self.expression(b) for b in node.bases]
        for keyword in node.keywords:keyword.value = self.expression(keyword.value)
        previous = self.fields; self.fields = fields
        previous_plain = self.plain_class
        self.plain_class = not node.keywords and all(
            self.symbol(base) in ('builtins.object', 'enum.Enum', 'enum.IntEnum', 'enum.StrEnum', 'enum.Flag', 'enum.IntFlag') or
            isinstance(base, ast.Name) and base.id == 'object' and all('object' not in s.bound for s in self.scopes)
            for base in node.bases)
        self.scopes.append(scope)
        node.body = self.normalize_body(node.body, 'class')
        _ = self.scopes.pop(); self.fields = previous
        self.plain_class = previous_plain
        _ = self.scopes.pop()
        return node

    @typing.override
    def visit_AnnAssign(self, node: ast.AnnAssign) -> ast.AST | list[object] | None:
        special = self.field_marker(node.annotation)
        keep_annotation = not self.erasable_annotation(node.annotation, self.scopes[-1].kind != 'function') or self.fields and special
        if self.fields or keep_annotation:
            annotation = node.annotation if keep_annotation else ast.Constant(value=None)
            if node.value is not None:node.value = self.visit(node.value)
            node.annotation = annotation
            return node
        if node.value is not None:return self.visit(ast.Assign(targets=[node.target], value=node.value))
        scope = self.scopes[-1]
        if scope.kind == 'function' and (not isinstance(node.target, ast.Name) or node.target.id not in scope.bound):
            node.annotation = ast.Constant(value=None)
            return node
        return None

    @typing.override
    def visit_Call(self, node: ast.Call) -> ast.AST | list[object] | None:
        if self.is_symbol(node.func, 'typing.cast'):
            if len(node.args) == 2 and not node.keywords and self.erasable_annotation(node.args[0]):return self.visit(node.args[1])
            return node
        return self.generic_visit(node)

    @typing.override
    def visit_If(self, node: ast.If) -> ast.AST | list[ast.stmt] | None:
        if self.is_symbol(node.test, 'typing.TYPE_CHECKING'):return self.statements(node.orelse)
        return self.generic_visit(node)

    @typing.override
    def visit_Lambda(self, node: ast.Lambda) -> ast.Lambda:
        scope = Bindings([], 'function', node.args, self.package)
        scope.available = set(scope.bound)
        node.args = self.visit(node.args)
        self.scopes.append(scope)
        node.body = self.visit(node.body)
        _ = self.scopes.pop()
        return node

    @typing.override
    def visit_ListComp(self, node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp) -> ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp:
        scope = Bindings([], 'function')
        for generator in node.generators:scope.target(generator.target)
        scope.available = set(scope.bound)
        # The outermost iterable runs before the comprehension scope exists.
        node.generators[0].iter = self.visit(node.generators[0].iter)
        self.scopes.append(scope)
        for index, generator in enumerate(node.generators):
            if index:generator.iter = self.visit(generator.iter)
            generator.ifs = [self.visit(v) for v in generator.ifs]
        if isinstance(node, ast.DictComp):
            node.key = self.visit(node.key); node.value = self.visit(node.value)
        else:node.elt = self.visit(node.elt)
        _ = self.scopes.pop()
        return node

    @typing.override
    def visit_SetComp(self, node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp) -> ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp:
        return self.visit_ListComp(node)
    @typing.override
    def visit_DictComp(self, node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp) -> ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp:
        return self.visit_ListComp(node)
    @typing.override
    def visit_GeneratorExp(self, node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp) -> ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp:
        return self.visit_ListComp(node)

    @typing.override
    def visit_TypeAlias(self, node: ast.TypeAlias) -> ast.TypeAlias:return node

    @typing.override
    def visit_Assign(self, node: ast.Assign) -> ast.AST:
        if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) and node.targets[0].id == '_':
            return ast.Expr(value=self.visit(node.value))
        return self.generic_visit(node)


class PruneImports(ast.NodeTransformer):
    def __init__(self, tree: ast.AST) -> None:
        self.loaded: set[str] = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}

    @typing.override
    def visit_ImportFrom(self, node: ast.ImportFrom) -> ast.ImportFrom | None:
        if node.module in ('typing', 'collections.abc') and not node.level:
            module = typing if node.module == 'typing' else collections.abc
            node.names = [a for a in node.names if a.name == '*' or not hasattr(module, a.name) or
                          (a.asname or a.name) in self.loaded]
        return node if node.names else None

    @typing.override
    def visit_Import(self, node: ast.Import) -> ast.Import | None:
        node.names = [a for a in node.names if a.name not in ('typing', 'collections.abc') or
                      (a.asname or a.name.split('.')[0]) in self.loaded]
        return node if node.names else None

def tree(source: str, path: str | None = None, sources: Sources | None = None) -> ast.Module:
    parsed = ast.parse(source)
    _ = Normalize(parsed, path, sources).visit_Module(parsed)
    _ = PruneImports(parsed).generic_visit(parsed)
    return parsed


def normalized(source: str, path: str | None = None, sources: Sources | None = None) -> str:
    return ast.dump(tree(source, path, sources), include_attributes=False)


def functions(node: ast.AST, prefix: str = '', counts: dict[str, int] | None = None) -> dict[str, str]:
    if counts is None:counts = {}
    out: dict[str, str] = {}
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            key = prefix + child.name
            counts[key] = counts.get(key, 0) + 1
            qualified = key if counts[key] == 1 else key + '#' + str(counts[key])
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out[qualified] = ast.dump(child, include_attributes=False)
            out.update(functions(child, qualified + '.', counts))
        else:
            out.update(functions(child, prefix, counts))
    return out


def differences(before: str, after: str, path: str | None = None,
                before_sources: Sources | None = None, after_sources: Sources | None = None) -> list[str]:
    left, right = tree(before, path, before_sources), tree(after, path, after_sources)
    if ast.dump(left) == ast.dump(right):return []
    lf, rf = functions(left), functions(right)
    changed = [f for f in sorted(lf.keys() | rf.keys()) if lf.get(f) != rf.get(f)]
    # Show module/class structure differences even when functions also differ.
    class Skeleton(ast.NodeTransformer):
        @typing.override
        def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:return None
        if typing.TYPE_CHECKING:
            @typing.override
            def visit_AsyncFunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None: ...
        visit_AsyncFunctionDef = visit_FunctionDef
    skeleton_left, skeleton_right = copy.deepcopy(left), copy.deepcopy(right)
    _ = Skeleton().generic_visit(skeleton_left); _ = Skeleton().generic_visit(skeleton_right)
    if ast.dump(skeleton_left) != ast.dump(skeleton_right):
        changed.append('<module>')
    return changed or ['<module>']


def git(*args: str) -> bytes:
    return subprocess.check_output(['git', *args])


class Arguments(argparse.Namespace):
    def __init__(self) -> None:
        super().__init__()
        self.base: str = ''
        self.exclude: list[str] = []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    _ = parser.add_argument('--base', required=True, help='Commit/ref to compare directly to the working tree')
    _ = parser.add_argument('--exclude', action='append', default=[], help='Repository path prefix to skip (repeatable)')
    args = parser.parse_args(argv, namespace=Arguments())
    root = Path(git('rev-parse', '--show-toplevel').decode().strip())
    base = git('rev-parse', '--verify', args.base + '^{commit}').decode().strip()
    before_sources, after_sources = Sources(root, base), Sources(root)
    old = set(git('ls-tree', '-r', '--name-only', '-z', base).decode().split('\0'))
    current = set(git('ls-files', '--cached', '--others', '--exclude-standard', '-z').decode().split('\0'))
    failures = 0; checked = 0
    for path in sorted(old | current):
        if not path.endswith('.py') or any(path.startswith(p) for p in args.exclude):continue
        before = git('show', base + ':' + path).decode() if path in old else ''
        after = (root / path).read_text() if (root / path).is_file() else ''
        if before == after:continue
        checked += 1
        try:changed = differences(before, after, path, before_sources, after_sources)
        except SyntaxError as error:changed = ['<parse error: ' + str(error) + '>']
        if changed:
            failures += 1
            print(path + ': ' + ', '.join(changed))
    print(f'{checked} changed Python files checked; {failures} differ after typing normalization')
    return int(bool(failures))


if __name__ == '__main__':
    raise SystemExit(main())
