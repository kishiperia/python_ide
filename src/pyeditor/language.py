"""Small standard-library Python language helpers."""

from __future__ import annotations

import ast
import builtins
import importlib
import inspect
import keyword
import pkgutil
import re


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
