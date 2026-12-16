"""Deterministic keys for scopes, deduplication, and shared state.

Unhashable values raise ``ExecutionKeyError`` unless ``coerce`` is ``repr``.
``repr`` is not stable across processes and is rejected when ``stable`` is required.
Sensitive names can be hashed or dropped.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from typing import Any

from lupaxa.pyscope.errors import ExecutionKeyError


def execution_key(
    arguments: Mapping[str, Any],
    *,
    select: tuple[str, ...] = (),
    key: Callable[..., Any] | None = None,
    coerce: str = "error",
    stable: bool = True,
    redact: tuple[str, ...] = (),
    hash_names: tuple[str, ...] = (),
) -> str:
    """Build one key from bound arguments.

    ``coerce`` is ``error`` or ``repr``. ``stable`` refuses ``repr`` because it is not an identity.
    """
    if key is not None:
        try:
            produced = key(**dict(arguments)) if _accepts_keywords(key) else key(arguments)
        except TypeError:
            values = [arguments[name] for name in arguments if name not in {"self", "cls"}]
            produced = key(*values) if values else key(arguments)
        return _freeze(produced, coerce=coerce, stable=stable)
    names = select or tuple(name for name in arguments if name not in {"self", "cls"})
    parts: list[str] = []
    for name in names:
        if name in redact:
            continue
        value = arguments.get(name)
        if name in hash_names:
            parts.append(name + "=" + hashlib.sha256(repr(value).encode()).hexdigest())
            continue
        parts.append(name + "=" + _freeze(value, coerce=coerce, stable=stable))
    return "|".join(parts)


def _accepts_keywords(func: Callable[..., Any]) -> bool:
    try:
        import inspect

        parameters = list(inspect.signature(func).parameters.values())
    except (TypeError, ValueError):
        return False
    return any(parameter.kind == parameter.VAR_KEYWORD or parameter.name not in {"arguments", "args"} for parameter in parameters)


def _freeze(value: Any, *, coerce: str, stable: bool) -> str:
    if stable and coerce == "repr":
        raise ExecutionKeyError("repr keys are not stable. Hash the value or choose a stable field.")
    try:
        return _canonical(value)
    except ExecutionKeyError:
        if coerce == "repr" and not stable:
            return "repr:" + repr(value)
        raise


def _canonical(value: Any) -> str:
    if value is None or isinstance(value, (str, int, float, bool)):
        return repr(value)
    if isinstance(value, (bytes, bytearray)):
        return "bytes:" + value.hex()
    if isinstance(value, tuple):
        return "(" + ",".join(_canonical(item) for item in value) + ")"
    if isinstance(value, list):
        return "[" + ",".join(_canonical(item) for item in value) + "]"
    if isinstance(value, frozenset):
        return "frozenset:" + ",".join(sorted(_canonical(item) for item in value))
    if isinstance(value, dict):
        items = ",".join(f"{_canonical(key)}:{_canonical(item)}" for key, item in sorted(value.items(), key=lambda pair: repr(pair[0])))
        return "{" + items + "}"
    identity = getattr(value, "__pyscope_key__", None)
    if identity is not None:
        return "id:" + _canonical(identity)
    raise ExecutionKeyError(f"Cannot build a stable key for {type(value).__name__}. Pass coerce='repr' only when stability is not required, or provide a key function.")
