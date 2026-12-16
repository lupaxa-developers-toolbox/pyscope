"""Invocation states, decisions, and execution context.

Terminal states do not return to an active state.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

ACTIVE = frozenset({"created", "evaluating", "admitted", "reserved", "waiting", "queued", "running", "retrying", "deferred", "executing_fallback"})
TERMINAL = frozenset({"completed", "failed", "rejected", "skipped", "cancelled", "expired", "timed_out", "superseded", "coalesced"})
STATES = ACTIVE | TERMINAL

TRANSITIONS: dict[str, frozenset[str]] = {
    "created": frozenset({"evaluating", "cancelled"}),
    "evaluating": frozenset({"admitted", "rejected", "skipped", "waiting", "queued", "deferred", "expired", "cancelled", "executing_fallback"}),
    "admitted": frozenset({"reserved", "running", "rejected", "cancelled"}),
    "reserved": frozenset({"running", "waiting", "queued", "rejected", "cancelled"}),
    "waiting": frozenset({"evaluating", "expired", "cancelled", "rejected"}),
    "queued": frozenset({"evaluating", "expired", "cancelled", "superseded"}),
    "running": frozenset({"completed", "failed", "retrying", "timed_out", "cancelled", "executing_fallback"}),
    "retrying": frozenset({"evaluating", "running", "failed", "cancelled", "expired", "timed_out"}),
    "deferred": frozenset({"evaluating", "cancelled", "superseded", "expired"}),
    "executing_fallback": frozenset({"completed", "failed", "cancelled", "timed_out"}),
    **{state: frozenset() for state in TERMINAL},
}

DECISIONS = frozenset({"allow", "reject", "wait", "queue", "skip", "defer", "replace", "coalesce", "fallback"})
CATEGORIES = frozenset(
    {
        "quota",
        "rate-limit",
        "cooldown",
        "concurrency",
        "retry",
        "circuit",
        "dedup",
        "debounce",
        "throttle",
        "condition",
        "window",
        "timeout",
        "deadline",
        "fallback",
        "budget",
        "priority",
        "queue",
        "cancellation",
    }
)

# When several policies refuse admission, earlier entries win.
DEFAULT_PRECEDENCE = ("reject", "fallback", "queue", "wait", "defer", "coalesce", "replace", "skip")


def move(current: str, target: str) -> str:
    """Return ``target`` when the transition is allowed."""
    if target not in STATES:
        raise ValueError(f"Unknown invocation state {target!r}.")
    if current in TERMINAL:
        raise ValueError(f"Terminal state {current!r} cannot become {target!r}.")
    if target not in TRANSITIONS.get(current, frozenset()):
        raise ValueError(f"Cannot move from {current!r} to {target!r}.")
    return target


@dataclass(frozen=True)
class Decision:
    """One policy's admission answer. ``available_at`` is an estimate, not a guarantee."""

    kind: str
    policy: str
    reason: str = ""
    category: str = ""
    limit: object = None
    current: object = None
    available_at: float | None = None
    wait: float | None = None
    scope: str = ""
    gate: object | None = None

    def __post_init__(self) -> None:
        if self.kind not in DECISIONS:
            raise ValueError(f"Unknown admission decision {self.kind!r}.")


@dataclass
class Context:
    """Information for the current lifecycle stage. Unused fields stay at their defaults."""

    invocation_id: str
    operation: str
    arguments: dict[str, Any]
    clock: Any
    parent_id: str | None = None
    profile: str = ""
    scope: str = ""
    scope_key: str = ""
    attempt: int = 1
    state: str = "created"
    deadline: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    result: Any = None
    exception: BaseException | None = None
    cancelled: bool = False
    fallback: bool = False
    primary_ok: bool | None = None
    started: float | None = None
    admitted: float | None = None
    reservations: list[str] = field(default_factory=list)
    callable: Callable[..., Any] | None = None
    args: tuple[Any, ...] = ()
    kwargs: dict[str, Any] = field(default_factory=dict)


@dataclass
class Outcome:
    """Structured result. Decorators still return the plain application result unless asked."""

    invocation_id: str
    state: str
    classification: str
    result: Any = None
    exception: BaseException | None = None
    attempts: int = 1
    decisions: tuple[Decision, ...] = ()
    fallback: bool = False
    cancelled: bool = False
    timing: Mapping[str, float] = field(default_factory=dict)
    consumption: Mapping[str, object] = field(default_factory=dict)
    metadata: Mapping[str, object] = field(default_factory=dict)


@dataclass
class Explanation:
    """Why an invocation was admitted, rejected, or retried."""

    operation: str
    invocation_id: str
    profile: str
    scope: str
    order: tuple[str, ...]
    evaluations: tuple[dict[str, object], ...]
    decision: Decision | None = None
    text: str = ""
