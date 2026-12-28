"""Small standard-library Python language helpers."""

from __future__ import annotations

import ast
import builtins
import importlib
import inspect
import keyword
import pkgutil
import re
import symtable
from dataclasses import dataclass


@dataclass(frozen=True)
class Diagnostic:
    """A source diagnostic range in one-based coordinates."""

    line: int
    column: int
    end_line: int
    end_column: int
    message: str
    kind: str = "構文"


def diagnose_source(source: str, filename: str = "<buffer>") -> list[Diagnostic]:
    """Find syntax, undefined-name, and certain definite expression errors."""
    try:
        compile(source, filename, "exec")
    except SyntaxError as exc:
        line = max(1, exc.lineno or 1)
        column = max(1, exc.offset or 1)
        end_line = max(line, exc.end_lineno or line)
        end_column = max(column + 1, exc.end_offset or column + 1)
        return [Diagnostic(line, column, end_line, end_column, exc.msg)]

    tree = ast.parse(source, filename)
    root = symtable.symtable(source, filename, "exec")
    module_names = {
        symbol.get_name()
        for symbol in root.get_symbols()
        if symbol.is_assigned() or symbol.is_imported()
    }
    for table in _walk_symbol_tables(root):
        module_names.update(
            symbol.get_name()
            for symbol in table.get_symbols()
            if symbol.is_global() and symbol.is_assigned()
        )

    issues = _undefined_name_issues(tree, root, module_names, source)
    issues.extend(_constant_expression_issues(tree, source))
    return issues


def _walk_symbol_tables(table):
    yield table
    for child in table.get_children():
        yield from _walk_symbol_tables(child)


def _undefined_name_issues(
    tree: ast.Module, root, module_names: set[str], source: str
) -> list[Diagnostic]:
    builtins_names = set(dir(builtins)) | {
        "__builtins__",
        "__annotations__",
        "__cached__",
        "__doc__",
        "__file__",
        "__loader__",
        "__name__",
        "__package__",
        "__path__",
        "__spec__",
    }
    wildcard_import = any(
        isinstance(node, ast.ImportFrom)
        and any(alias.name == "*" for alias in node.names)
        for node in tree.body
    )
    issues: list[Diagnostic] = []

    class NameChecker(ast.NodeVisitor):
        def __init__(self):
            self.table = root

        def visit_Name(self, node: ast.Name) -> None:
            if not isinstance(node.ctx, ast.Load):
                return
            try:
                symbol = self.table.lookup(node.id)
            except KeyError:
                return
            if (
                symbol.is_global()
                and not symbol.is_assigned()
                and not symbol.is_imported()
                and node.id not in builtins_names
                and node.id not in module_names
                and not wildcard_import
            ):
                line = source_lines[node.lineno - 1]
                start = _byte_column_to_character(line, node.col_offset)
                end = _byte_column_to_character(
                    line, node.end_col_offset or node.col_offset + 1
                )
                issues.append(
                    Diagnostic(
                        node.lineno,
                        start + 1,
                        node.end_lineno or node.lineno,
                        end + 1,
                        f"未定義の名前: {node.id}",
                        "名前",
                    )
                )

        def _visit_in_scope(self, node: ast.AST, scope_name: str, body) -> None:
            child = next(
                (
                    item
                    for item in self.table.get_children()
                    if item.get_name() == scope_name
                    and item.get_lineno() == getattr(node, "lineno", -1)
                ),
                None,
            )
            if child is None:
                for item in body:
                    self.visit(item)
                return
            parent = self.table
            self.table = child
            try:
                for item in body:
                    self.visit(item)
            finally:
                self.table = parent

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            for item in (
                *node.decorator_list,
                *node.args.defaults,
                *node.args.kw_defaults,
                *(
                    argument.annotation
                    for argument in (
                        *node.args.posonlyargs,
                        *node.args.args,
                        *node.args.kwonlyargs,
                    )
                ),
                *((node.args.vararg.annotation,) if node.args.vararg else ()),
                *((node.args.kwarg.annotation,) if node.args.kwarg else ()),
                *((node.returns,) if node.returns else ()),
            ):
                if item is not None:
                    self.visit(item)
            self._visit_in_scope(node, node.name, node.body)

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            for item in (
                *node.decorator_list,
                *node.bases,
                *(kw.value for kw in node.keywords),
            ):
                self.visit(item)
            self._visit_in_scope(node, node.name, node.body)

    source_lines = source.splitlines()
    checker = NameChecker()
    checker.visit(tree)
    return issues


def _byte_column_to_character(line: str, byte_column: int) -> int:
    return len(line.encode("utf-8")[:byte_column].decode("utf-8", errors="ignore"))


def _constant_expression_issues(tree: ast.Module, source: str) -> list[Diagnostic]:
    issues: list[Diagnostic] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.BinOp):
            continue
        try:
            left = ast.literal_eval(node.left)
            right = ast.literal_eval(node.right)
        except (ValueError, TypeError, SyntaxError):
            continue
        issue_kind, message = _constant_operation_issue(node.op, left, right)
        if issue_kind:
            source_line = source.splitlines()[node.lineno - 1]
            start = _byte_column_to_character(source_line, node.col_offset)
            end = _byte_column_to_character(
                source_line, node.end_col_offset or node.col_offset + 1
            )
            issues.append(
                Diagnostic(
                    node.lineno,
                    start + 1,
                    node.end_lineno or node.lineno,
                    end + 1,
                    message,
                    issue_kind,
                )
            )
    return issues


def _constant_operation_issue(operator_node: ast.operator, left, right):
    numeric = (int, float, complex)
    sequences = (str, bytes, list, tuple)
    operation = type(operator_node)
    if operation is ast.Add:
        valid = (isinstance(left, numeric) and isinstance(right, numeric)) or (
            type(left) is type(right) and isinstance(left, sequences)
        )
    elif operation is ast.Mult:
        valid = (
            (isinstance(left, numeric) and isinstance(right, numeric))
            or (isinstance(left, sequences) and isinstance(right, int))
            or (isinstance(right, sequences) and isinstance(left, int))
        )
    elif operation in (ast.Sub, ast.Div):
        valid = isinstance(left, numeric) and isinstance(right, numeric)
    elif operation in (ast.FloorDiv, ast.Mod):
        valid = isinstance(left, (int, float)) and isinstance(right, (int, float))
    elif operation is ast.Pow:
        valid = isinstance(left, numeric) and isinstance(right, numeric)
    else:
        return None, ""

    if not valid:
        return "型", f"型の不一致: {type(left).__name__} と {type(right).__name__}"
    if operation in (ast.Div, ast.FloorDiv, ast.Mod) and right == 0:
        return "実行時", "0で除算しています"
    if (
        operation is ast.Pow
        and left == 0
        and isinstance(right, (int, float))
        and right < 0
    ):
        return "実行時", "0の負のべき乗です"
    return None, ""


def check_source(source: str, filename: str = "<buffer>") -> list[str]:
    try:
        compile(source, filename, "exec")
        return []
    except SyntaxError as exc:
        return [f"Line {exc.lineno or '?'}: {exc.msg}"]


def symbols(source: str) -> list[str]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found.add(node.name)
        elif isinstance(node, (ast.Name, ast.arg)):
            found.add(node.id if isinstance(node, ast.Name) else node.arg)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                found.add(alias.asname or alias.name.split(".")[0])
    return sorted(found)


def completions(source: str, prefix: str = "") -> list[str]:
    import_context = re.search(
        r"(?m)^\s*from\s+([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\s+import\s+([A-Za-z_]\w*)?$",
        source,
    )
    if import_context:
        module_name = import_context.group(1)
        names: set[str] = set()
        try:
            module = importlib.import_module(module_name)
            names.update(name for name in dir(module) if not name.startswith("_"))
            module_path = getattr(module, "__path__", None)
            if module_path:
                names.update(
                    item.name.rsplit(".", 1)[-1]
                    for item in pkgutil.iter_modules(module_path, module_name + ".")
                )
        except (ImportError, AttributeError, ValueError, OSError):
            pass
    else:
        names = set(keyword.kwlist) | set(dir(builtins)) | set(symbols(source))
        try:
            names.update(module.name for module in pkgutil.iter_modules())
        except OSError:
            pass
        if not prefix:
            return []
    # Names already present in the buffer are discovered as symbols too; omit
    # the typed prefix itself so it doesn't prevent a unique completion.
    return sorted(
        name for name in names if name.startswith(prefix) and len(name) > len(prefix)
    )


def signature_hint(source_before_cursor: str) -> str | None:
    """Return a lightweight signature hint for the innermost open call."""
    match = re.search(
        r"([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\s*\(([^()]*)$", source_before_cursor
    )
    if not match:
        return None
    if re.search(r"(?:async\s+)?def\s+$", source_before_cursor[: match.start()]):
        return None
    full_name, arguments = match.groups()
    name = full_name.rsplit(".", 1)[-1]
    signature = None
    target = getattr(builtins, name, None)
    if callable(target):
        try:
            signature = str(inspect.signature(target))
        except (TypeError, ValueError):
            pass
    if signature is None:
        function = re.search(
            rf"(?:async\s+)?def\s+{re.escape(name)}\s*\(([^)]*)\)", source_before_cursor
        )
        if function:
            signature = f"({function.group(1)})"
    if signature is None:
        return None
    argument_index = arguments.count(",") + 1
    return f"{full_name}{signature}  • 引数 {argument_index}"
