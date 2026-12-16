"""Load policy configuration. Unknown keys warn, or fail when strict is error.

Precedence, highest first: explicit API arguments, environment ``PYSCOPE_CONFIG``,
the nearest ``pyproject.toml`` ``[tool.pyscope]`` table.
"""

from __future__ import annotations

import json
import os
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from lupaxa.pyscope.errors import ConfigurationError

_KNOWN = {
    "profile",
    "mode",
    "statistics",
    "trace",
    "hook_errors",
    "max_scopes",
    "redact",
    "strict",
}


def load_file(path: Path) -> dict[str, Any]:
    """Load JSON, TOML, or a small YAML subset. The file is not executed."""
    text = path.read_text(encoding="utf-8")
    suffix = path.suffix.lower()
    if suffix == ".json":
        data = json.loads(text)
    elif suffix == ".toml":
        data = tomllib.loads(text)
    elif suffix in {".yaml", ".yml"}:
        data = parse_simple_yaml(text)
    else:
        raise ConfigurationError(f"Unsupported configuration type {suffix or 'unknown'}.")
    if not isinstance(data, dict):
        raise ConfigurationError("Configuration root must be a mapping.")
    return data


def policy_from_config(data: dict[str, Any]) -> Any:
    """Build a policy from a ``policies`` mapping or list. Callables in the file are not accepted."""
    from lupaxa.pyscope.policies import (
        circuit_breaker,
        concurrency,
        cooldown,
        deadline,
        debounce,
        execution_window,
        fallback,
        priority,
        quota,
        rate_limit,
        retry,
        throttle,
        timeout,
    )

    factories: dict[str, Callable[..., Any]] = {
        "quota": quota,
        "rate_limit": rate_limit,
        "cooldown": cooldown,
        "concurrency": concurrency,
        "retry": retry,
        "circuit_breaker": circuit_breaker,
        "debounce": debounce,
        "throttle": throttle,
        "execution_window": execution_window,
        "timeout": timeout,
        "deadline": deadline,
        "priority": priority,
        "fallback": fallback,
    }
    raw = data.get("policies")
    if raw is None:
        raise ConfigurationError("The file needs a policies object.")
    if isinstance(raw, dict):
        entries = [{name: options} for name, options in raw.items()]
    elif isinstance(raw, list):
        entries = raw
    else:
        raise ConfigurationError("policies must be a mapping or a list.")
    built = []
    for entry in entries:
        if not isinstance(entry, dict) or len(entry) != 1:
            raise ConfigurationError("Each policy entry must be one name and its options.")
        name, options = next(iter(entry.items()))
        factory = factories.get(str(name))
        if factory is None:
            raise ConfigurationError(f"Unknown policy {name!r}.")
        if options is None:
            options = {}
        if not isinstance(options, dict):
            raise ConfigurationError(f"Options for {name} must be a mapping.")
        try:
            built.append(factory(**options))
        except TypeError as exc:
            raise ConfigurationError(f"Cannot build {name}: {exc}") from exc
    if not built:
        raise ConfigurationError("policies did not contain a policy.")
    policy = built[0]
    for item in built[1:]:
        policy = policy & item
    return policy


def load_environment() -> dict[str, Any]:
    """Load ``PYSCOPE_CONFIG`` when it names a file."""
    configured = os.environ.get("PYSCOPE_CONFIG")
    if not configured:
        return {}
    return load_file(Path(configured))


def validate_config(data: dict[str, Any], *, strict: str = "warn") -> list[str]:
    """Return warnings for unknown keys. ``strict='error'`` raises instead."""
    warnings: list[str] = []
    for key in data:
        if key in _KNOWN or key in {"scenario", "policies", "profiles"}:
            continue
        message = f"Unknown configuration key {key!r}."
        if strict == "error" or data.get("strict") == "error":
            raise ConfigurationError(message)
        warnings.append(message)
    return warnings


def parse_simple_yaml(text: str) -> dict[str, Any]:
    """Parse indented mappings and lists of scalars. Anchors and tags are rejected."""
    if "<<" in text or text.lstrip().startswith("&") or "!python" in text:
        raise ConfigurationError("YAML anchors, merges, and Python tags are not accepted.")
    root: dict[str, Any] = {}
    stack: list[tuple[int, Any]] = [(-1, root)]
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        line = raw.strip()
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if line.startswith("- "):
            if not isinstance(parent, list):
                raise ConfigurationError("A YAML list item is outside a list.")
            parent.append(_scalar(line[2:].strip()))
            continue
        if ":" not in line:
            raise ConfigurationError(f"Cannot read YAML line {line!r}.")
        key, _, remainder = line.partition(":")
        key = key.strip()
        remainder = remainder.strip()
        if isinstance(parent, list):
            raise ConfigurationError("Expected a list item.")
        if remainder == "":
            container: Any = [] if False else {}
            parent[key] = container
            stack.append((indent, container))
            continue
        if remainder.startswith("[") and remainder.endswith("]"):
            inner = remainder[1:-1].strip()
            parent[key] = [] if not inner else [_scalar(part.strip()) for part in inner.split(",")]
            continue
        parent[key] = _scalar(remainder)
    return root


def _scalar(value: str) -> Any:
    if value in {"true", "false"}:
        return value == "true"
    if value in {"null", "~"}:
        return None
    if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
        return value[1:-1]
    try:
        if "." in value:
            return float(value)
        return int(value)
    except ValueError:
        return value
