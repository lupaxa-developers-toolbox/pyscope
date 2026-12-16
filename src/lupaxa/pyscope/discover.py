"""Find policy decorators without importing the module."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

DECORATORS = frozenset(
    {
        "execution",
        "quota",
        "rate_limit",
        "cooldown",
        "concurrency",
        "retry",
        "circuit_breaker",
        "deduplicate",
        "debounce",
        "throttle",
        "execute_if",
        "execution_window",
        "timeout",
        "deadline",
        "fallback",
        "priority",
    }
)


@dataclass(frozen=True)
class Declaration:
    """One decorator found in source. Unknown arguments stay unresolved."""

    path: str
    line: int
    qualname: str
    decorator: str
    parameters: tuple[tuple[str, str], ...]
    unresolved: tuple[str, ...]


def scan_source(source: str, path: str = "<string>") -> tuple[Declaration, ...]:
    """Parse ``source`` and list policy decorators. The module is not executed."""
    tree = ast.parse(source)
    found: list[Declaration] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            name, keywords = _decorator(decorator)
            if name not in DECORATORS:
                continue
            parameters: list[tuple[str, str]] = []
            unresolved: list[str] = []
            if isinstance(decorator, ast.Call):
                for index, arg in enumerate(decorator.args):
                    rendered = _constant(arg)
                    if rendered is None:
                        unresolved.append(f"positional-{index}")
                    else:
                        parameters.append((str(index), rendered))
                for keyword in decorator.keywords:
                    if keyword.arg is None:
                        unresolved.append("**")
                        continue
                    rendered = _constant(keyword.value)
                    if rendered is None:
                        unresolved.append(keyword.arg)
                    else:
                        parameters.append((keyword.arg, rendered))
            found.append(Declaration(path, node.lineno, node.name, name, tuple(parameters), tuple(unresolved)))
    return tuple(found)


def scan_tree(root: Path) -> tuple[Declaration, ...]:
    """Scan Python files under ``root`` without importing them."""
    declarations: list[Declaration] = []
    for path in sorted(root.rglob("*.py")):
        if any(part in {".venv", "site", ".makefiles"} for part in path.parts):
            continue
        declarations.extend(scan_source(path.read_text(encoding="utf-8"), str(path)))
    return tuple(declarations)


def _decorator(node: ast.expr) -> tuple[str, bool]:
    if isinstance(node, ast.Name):
        return node.id, False
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Name):
            return func.id, True
        if isinstance(func, ast.Attribute):
            return func.attr, True
    if isinstance(node, ast.Attribute):
        return node.attr, False
    return "", False


def _constant(node: ast.expr) -> str | None:
    if isinstance(node, ast.Constant):
        return repr(node.value)
    return None
