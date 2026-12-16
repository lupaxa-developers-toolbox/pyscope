"""Run a callable through the execution lifecycle.

Disabled enforcement calls the operation and skips policy work. Observe mode evaluates
admission and does not reserve capacity. An invocation keeps the policy list it
started with. Shared counters can still change underneath it.
"""

from __future__ import annotations

import asyncio
import copy
import functools
import inspect
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from lupaxa.pyscope.clock import SystemClock, VirtualClock, parse_duration
from lupaxa.pyscope.errors import (
    ADMISSION_ERRORS,
    AdmissionRejected,
    DeadlineExceeded,
    DefinitionError,
    PyScopeError,
    RetryExhausted,
    Skipped,
    Superseded,
    TimeoutExceeded,
)
from lupaxa.pyscope.keys import execution_key
from lupaxa.pyscope.model import DEFAULT_PRECEDENCE, Context, Decision, Explanation, Outcome, move
from lupaxa.pyscope.policies import (
    CancellationToken,
    Deadline,
    Deduplicate,
    ExecutionQueue,
    Fallback,
    Policy,
    ProfileRef,
    Retry,
    Timeout,
    _call_user,
    _QueueGate,
)
from lupaxa.pyscope.store import MemoryStore

_MODE: ContextVar[str] = ContextVar("pyscope_mode", default="enforce")
_CLOCK: ContextVar[Any] = ContextVar("pyscope_clock", default=None)
_STORE: ContextVar[MemoryStore | None] = ContextVar("pyscope_store", default=None)
_PROFILE: ContextVar[str] = ContextVar("pyscope_profile", default="")
_PARENT: ContextVar[str | None] = ContextVar("pyscope_parent", default=None)
_DEADLINE: ContextVar[float | None] = ContextVar("pyscope_deadline", default=None)
_DEDUP: ContextVar[tuple[str, ...]] = ContextVar("pyscope_dedup", default=())
_EXPLAIN: ContextVar[Explanation | None] = ContextVar("pyscope_explain", default=None)
_OUTCOME: ContextVar[bool] = ContextVar("pyscope_outcome", default=False)

_PROFILES: dict[str, Policy] = {}
_REGISTRY: dict[int, tuple[Policy, ...]] = {}
_HOOKS: dict[str, list[Callable[..., None]]] = {}
_SETTINGS: dict[str, Any] = {"statistics": False, "trace": False, "hook_errors": "isolate", "precedence": DEFAULT_PRECEDENCE}
_STATS: dict[str, float] = {}
_SAMPLES: dict[str, list[float]] = {}
_SAMPLE_DROPPED: dict[str, int] = {}
_SAMPLE_LIMIT = 4096
_TRACE: list[dict[str, object]] = []
_DEFAULT_STORE = MemoryStore()
_DEFAULT_CLOCK: SystemClock | VirtualClock = SystemClock()


def configure(**options: Any) -> None:
    """Change process defaults. Active reservations are not rewritten."""
    _SETTINGS.update(options)


def enforcement(mode: str) -> Any:
    """Temporarily select enforce, observe, or disabled."""
    if mode not in {"enforce", "observe", "disabled"}:
        raise DefinitionError(f"Unknown enforcement mode {mode!r}.")

    @contextmanager
    def _context() -> Iterator[None]:
        token = _MODE.set(mode)
        try:
            yield
        finally:
            _MODE.reset(token)

    return _context()


@contextmanager
def virtual_time(*, start: float = 0.0, manual: bool = False) -> Iterator[VirtualClock]:
    """Install a virtual clock for the current context. Live policy state is unchanged."""
    clock = VirtualClock(start=start, manual=manual)
    token = _CLOCK.set(clock)
    try:
        yield clock
    finally:
        _CLOCK.reset(token)


@contextmanager
def isolated_state() -> Iterator[MemoryStore]:
    """Use a fresh store so a test does not see another test's counters."""
    token = _STORE.set(MemoryStore())
    try:
        yield _STORE.get() or MemoryStore()
    finally:
        _STORE.reset(token)


def register_profile(name: str, policy: Policy, *, inherits: str | None = None) -> Policy:
    """Register a named profile. Derived profiles add to the parent list."""
    children = policy.flatten()
    if inherits:
        parent = _PROFILES.get(inherits)
        if parent is None:
            raise DefinitionError(f"Unknown profile {inherits!r}.")
        children = parent.flatten() + children
    stored = Policy(category="group", name=name, children=children)
    _PROFILES[name] = stored
    return stored


@contextmanager
def execution_profile(name: str) -> Iterator[None]:
    """Select a profile for calls made in this block. The previous profile is restored."""
    if name not in _PROFILES:
        raise DefinitionError(f"Unknown profile {name!r}.")
    token = _PROFILE.set(name)
    try:
        yield
    finally:
        _PROFILE.reset(token)


def registered_profile(name: str) -> Policy:
    """Return a registered profile."""
    try:
        return _PROFILES[name]
    except KeyError as exc:
        raise DefinitionError(f"Unknown profile {name!r}.") from exc


def attach(func: Any, policy: Policy) -> Any:
    """Wrap ``func``. The original object is not mutated."""
    if isinstance(func, classmethod):
        return classmethod(attach(func.__func__, policy))
    if isinstance(func, staticmethod):
        return staticmethod(attach(func.__func__, policy))
    if isinstance(func, property):
        return property(
            attach(func.fget, policy) if func.fget is not None else None,
            attach(func.fset, policy) if func.fset is not None else None,
            attach(func.fdel, policy) if func.fdel is not None else None,
            doc=func.__doc__,
        )
    original = getattr(func, "__pyscope_original__", func)
    policies = tuple(getattr(func, "__pyscope_policies__", ())) + policy.flatten()
    _check_identifiers(policies)
    if inspect.iscoroutinefunction(original):

        @functools.wraps(original)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            return await run_async(original, args, kwargs, policies)

    elif inspect.isasyncgenfunction(original):

        @functools.wraps(original)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            return _ManagedAsyncGenerator(original, args, kwargs, policies)

    elif inspect.isgeneratorfunction(original):

        @functools.wraps(original)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            return _ManagedGenerator(original, args, kwargs, policies)

    else:

        @functools.wraps(original)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            return run(original, args, kwargs, policies)

    wrapper.__pyscope_policies__ = policies  # type: ignore[attr-defined]
    wrapper.__pyscope_original__ = original  # type: ignore[attr-defined]
    _REGISTRY[id(wrapper)] = policies
    return wrapper


def run(func: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any], policies: tuple[Policy, ...]) -> Any:
    """Execute one synchronous invocation."""
    if _MODE.get() == "disabled":
        return func(*args, **kwargs)
    return _drive(func, args, kwargs, _resolve(policies), async_call=False)


async def run_async(func: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any], policies: tuple[Policy, ...]) -> Any:
    """Execute one asynchronous invocation without blocking the event loop on policy waits."""
    if _MODE.get() == "disabled":
        return await func(*args, **kwargs)
    return await _drive_async(func, args, kwargs, _resolve(policies))


def active_dedup_key(ctx: Context) -> str | None:
    """Key currently being deduplicated for this context, when a dedup policy is active."""
    return ctx.metadata.get("dedup_key")


def dedup_active(token: str) -> bool:
    """True when this task already owns ``token``."""
    return token in _DEDUP.get()


def flush(func: Callable[..., Any]) -> Any:
    """Run a trailing debounce or throttle that is waiting. No worker is started."""
    policies = tuple(getattr(func, "__pyscope_policies__", ()))
    original = getattr(func, "__pyscope_original__", func)
    operation = getattr(original, "__qualname__", "operation")
    pending: tuple[Any, ...] | None = None
    store = _store()
    with store.lock():
        for policy in policies:
            if policy.category not in {"debounce", "throttle"}:
                continue
            scope = "shared" if policy.shared else operation
            bucket = store.bucket(policy.state_key(operation, scope))
            bucket["flush"] = True
            stored = bucket.get("pending")
            if isinstance(stored, tuple) and len(stored) == 2:
                pending = stored
    if pending is None:
        return None
    args, kwargs = pending
    return func(*args, **kwargs)


def explain() -> Explanation | None:
    """Return the explanation for the most recent invocation in this context."""
    return _EXPLAIN.get()


def statistics() -> dict[str, object]:
    """Return counters plus sample summaries. Summaries cover retained samples only."""
    from lupaxa.pyscope.stats import summarise

    payload: dict[str, object] = dict(_STATS)
    payload["samples"] = {name: summarise(list(values), dropped=_SAMPLE_DROPPED.get(name, 0)) for name, values in _SAMPLES.items()}
    return payload


def reset_statistics() -> None:
    """Clear collected counters and samples."""
    _STATS.clear()
    _SAMPLES.clear()
    _SAMPLE_DROPPED.clear()


def export_state() -> dict[str, object]:
    """Export this context's store. The monotonic clock reading is stored with the snapshot."""
    return _store().export_state(monotonic=_clock().monotonic())


def restore_state(payload: dict[str, object]) -> dict[str, object]:
    """Restore a snapshot into this context's store. Busy buckets are skipped."""
    return _store().restore_state(payload, now=_clock().monotonic())


def reset_state() -> None:
    """Clear idle buckets in this context. Buckets that still hold a reservation stay."""
    _store().reset()


def traces() -> tuple[dict[str, object], ...]:
    """Return recorded trace events."""
    return tuple(_TRACE)


def reset_traces() -> None:
    """Clear recorded trace events."""
    _TRACE.clear()


def on(event: str, handler: Callable[..., None]) -> None:
    """Register a lifecycle hook. Handlers run outside the store lock."""
    _HOOKS.setdefault(event, []).append(handler)


def inspect_operation(func: Callable[..., Any]) -> Any:
    """Snapshot declared policies and counters. This does not consume allowance or call ``func``."""
    policies = tuple(getattr(func, "__pyscope_policies__", ()))
    store = _store()
    remaining = None
    nxt = None
    with store.lock():
        for policy in policies:
            if policy.category == "quota":
                bucket = store.bucket(policy.state_key(getattr(func, "__qualname__", "operation"), getattr(func, "__qualname__", "")), create={})
                used = float(bucket.get("used", 0)) + float(bucket.get("reserved", 0))
                limit = getattr(policy, "max_calls", 0)
                remaining = max(0, int(limit - used))
                reset = bucket.get("reset")
                nxt = float(reset) if isinstance(reset, (int, float)) else None
    return Inspection(tuple(policy.category for policy in policies), remaining, nxt, "point-in-time")


class Inspection:
    """A read-only snapshot. Concurrent callers can change the live counters afterwards."""

    def __init__(self, policies: tuple[str, ...], remaining_quota: int | None, next_available: float | None, semantics: str) -> None:
        self.policies = policies
        self.remaining_quota = remaining_quota
        self.next_available = next_available
        self.semantics = semantics
        self.active = bool(policies)

    def __iter__(self) -> Iterator[str]:
        return iter(self.policies)


@contextmanager
def acquire_pool(pool: Policy) -> Iterator[None]:
    """Reserve pool capacity around a block. The block is not moved onto a worker."""
    store = _store()
    clock = _clock()
    ctx = Context(invocation_id=uuid.uuid4().hex, operation="pool", arguments={}, clock=clock, scope_key="process")
    with store.lock():
        decision = pool.admit(ctx, store)
        if decision.kind != "allow":
            _raise_for(decision)
        pool.reserve(ctx, store)
    try:
        yield
    finally:
        with store.lock():
            pool.release(ctx, store)


def _drive(func: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any], policies: tuple[Policy, ...], *, async_call: bool) -> Any:
    clock = _clock()
    store = _store()
    invocation = uuid.uuid4().hex
    arguments = _bind(func, args, kwargs)
    token = _inject_cancellation(func, arguments, kwargs)
    ctx = Context(
        invocation_id=invocation,
        parent_id=_PARENT.get(),
        operation=getattr(func, "__qualname__", getattr(func, "__name__", "operation")),
        arguments=arguments,
        clock=clock,
        profile=_PROFILE.get(),
        callable=func,
        args=args,
        kwargs=kwargs,
        deadline=_deadline(policies, clock),
        metadata={"cancellation": token} if token is not None else {},
    )
    ctx.state = move("created", "evaluating")
    _emit("invocation", ctx)
    retry_policy = next((policy for policy in policies if isinstance(policy, Retry)), None)
    errors: list[BaseException] = []
    parent = _PARENT.set(invocation)
    deadline_token = _DEADLINE.set(ctx.deadline)
    try:
        while True:
            decision, explanation = _admit(ctx, policies, store)
            _EXPLAIN.set(explanation)
            if decision.kind == "coalesce":
                return _await_share(ctx, policies, store)
            if decision.kind != "allow":
                fallback = _fallback(policies, ctx, decision, None)
                if fallback is not _MISSING:
                    _count("fallback")
                    return fallback
                _count("rejected")
                _raise_for(decision)
            if ctx.state == "evaluating":
                ctx.state = move("evaluating", "admitted")
                ctx.state = move("admitted", "running")
            elif ctx.state == "retrying":
                ctx.state = move("retrying", "running")
            ctx.started = clock.monotonic()
            _emit("start", ctx)
            dedup_token = None
            dedup_key = ctx.metadata.get("dedup_key")
            if isinstance(dedup_key, str):
                dedup_token = _DEDUP.set(_DEDUP.get() + (dedup_key,))
            try:
                started_attempt = ctx.clock.monotonic()
                result = _invoke(func, ctx, policies)
                _sample("attempt", ctx.clock.monotonic() - started_attempt)
            except BaseException as exc:
                ctx.exception = exc
                ctx.primary_ok = False
                _settle(ctx, policies, store, ok=False)
                if retry_policy is not None and retry_policy.should_retry(exc, ctx):
                    delay = retry_policy.next_delay(ctx.attempt + 1)
                    if ctx.deadline is not None and clock.monotonic() + delay > ctx.deadline:
                        raise DeadlineExceeded("Retry delay exceeds the deadline.") from exc
                    errors.append(exc)
                    ctx.state = "retrying"
                    _count("retry")
                    _emit("retry", ctx, delay=delay)
                    _pause(clock, delay)
                    ctx.attempt += 1
                    ctx.state = "evaluating"
                    ctx.exception = None
                    continue
                fallback = _fallback(policies, ctx, None, exc)
                if fallback is not _MISSING:
                    ctx.fallback = True
                    _count("fallback")
                    return fallback
                if retry_policy is not None and ctx.attempt >= retry_policy.total and retry_policy.on_exhaust == "raise":
                    raise RetryExhausted("Retries exhausted.", attempts=tuple(errors + [exc])) from exc
                _count("failed")
                raise
            finally:
                if dedup_token is not None:
                    _DEDUP.reset(dedup_token)
            ctx.result = result
            ctx.primary_ok = True
            ctx.exception = None
            _settle(ctx, policies, store, ok=True)
            ctx.state = "completed"
            _count("completed")
            _emit("complete", ctx)
            if _OUTCOME.get():
                return Outcome(invocation, "completed", "success", result=result, attempts=ctx.attempt, fallback=ctx.fallback)
            return result
    finally:
        _PARENT.reset(parent)
        _DEADLINE.reset(deadline_token)


async def _drive_async(func: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any], policies: tuple[Policy, ...]) -> Any:
    clock = _clock()
    store = _store()
    invocation = uuid.uuid4().hex
    arguments = _bind(func, args, kwargs)
    ctx = Context(
        invocation_id=invocation,
        parent_id=_PARENT.get(),
        operation=getattr(func, "__qualname__", "operation"),
        arguments=arguments,
        clock=clock,
        profile=_PROFILE.get(),
        callable=func,
        args=args,
        kwargs=kwargs,
        deadline=_deadline(policies, clock),
    )
    retry_policy = next((policy for policy in policies if isinstance(policy, Retry)), None)
    while True:
        decision, explanation = await _admit_async(ctx, policies, store)
        _EXPLAIN.set(explanation)
        if decision.kind != "allow":
            _raise_for(decision)
        timeout_policy = next((policy for policy in policies if isinstance(policy, Timeout)), None)
        try:
            if timeout_policy is not None and timeout_policy.mode == "async-cancel":
                result = await asyncio.wait_for(func(*args, **kwargs), parse_duration(timeout_policy.seconds) or 0)
            else:
                result = await func(*args, **kwargs)
        except TimeoutError as exc:
            _settle(ctx, policies, store, ok=False)
            raise TimeoutExceeded("Asynchronous timeout elapsed.", report={"cancellation requested": True, "underlying execution terminated": False}) from exc
        except BaseException as exc:
            ctx.exception = exc
            ctx.primary_ok = False
            _settle(ctx, policies, store, ok=False)
            if retry_policy is not None and retry_policy.should_retry(exc, ctx):
                delay = retry_policy.next_delay(ctx.attempt + 1)
                await _pause_async(clock, delay)
                ctx.attempt += 1
                continue
            raise
        ctx.result = result
        ctx.primary_ok = True
        _settle(ctx, policies, store, ok=True)
        return result


def _admit(ctx: Context, policies: tuple[Policy, ...], store: MemoryStore) -> tuple[Decision, Explanation]:
    while True:
        started = time.perf_counter()
        with store.lock():
            chosen, evaluations, ordered = _decide(ctx, policies, store)
        _sample("admission", time.perf_counter() - started)
        if not _park(ctx, chosen):
            return chosen, _explanation(ctx, ordered, evaluations, chosen)


async def _admit_async(ctx: Context, policies: tuple[Policy, ...], store: MemoryStore) -> tuple[Decision, Explanation]:
    """Re-evaluate after a wait without blocking the event loop on the wait itself."""
    while True:
        started = time.perf_counter()
        with store.lock():
            chosen, evaluations, ordered = _decide(ctx, policies, store)
        _sample("admission", time.perf_counter() - started)
        if not await _park_async(ctx, chosen):
            return chosen, _explanation(ctx, ordered, evaluations, chosen)


def _decide(ctx: Context, policies: tuple[Policy, ...], store: MemoryStore) -> tuple[Decision, list[dict[str, object]], tuple[Policy, ...]]:
    mode = _MODE.get()
    if mode == "observe":
        ctx.metadata["observe"] = True
    ordered = tuple(sorted(policies, key=lambda policy: (-policy.priority, policy.identifier, policy.category, policy.resource_id)))
    evaluations: list[dict[str, object]] = []
    chosen = Decision("allow", "admission")
    ctx.state = "evaluating"
    for policy in ordered:
        ctx.scope_key = _scope_key(policy, ctx)
        if not policy.enabled:
            evaluations.append({"policy": policy.category, "status": "disabled"})
            continue
        if policy.when is not None and not bool(_call_user(policy.when, ctx)):
            evaluations.append({"policy": policy.category, "status": "skipped"})
            continue
        if isinstance(policy, Deduplicate):
            _arm_dedup(policy, ctx, store)
        if isinstance(policy, ExecutionQueue) and chosen.kind not in {"allow", "queue", "wait"}:
            evaluations.append({"policy": policy.category, "status": "skipped"})
            continue
        decision = policy.admit(ctx, store)
        if mode == "observe":
            evaluations.append({"policy": policy.category, "status": "passed" if decision.kind == "allow" else "failed", "decision": decision.kind, "applied": False})
            continue
        if decision.kind == "allow":
            policy.reserve(ctx, store)
            evaluations.append({"policy": policy.category, "status": "reserved", "decision": "allow"})
            continue
        evaluations.append({"policy": policy.category, "status": "failed", "decision": decision.kind, "reason": decision.reason})
        chosen = _prefer(chosen, decision)
    if mode == "observe":
        store.rollback(ctx.invocation_id)
        chosen = Decision("allow", "observe", "Observe mode does not enforce.")
    elif chosen.kind != "allow":
        store.rollback(ctx.invocation_id)
        if chosen.kind not in {"queue", "wait"}:
            _drop_waiter(ctx, policies, store)
        for item in evaluations:
            if item.get("status") == "reserved":
                item["status"] = "rolled back"
    return chosen, evaluations, ordered


def _drop_waiter(ctx: Context, policies: tuple[Policy, ...], store: MemoryStore) -> None:
    """Remove a caller who was queued and then lost to another admission decision."""
    for policy in policies:
        if not isinstance(policy, ExecutionQueue):
            continue
        bucket = store.bucket(policy.state_key(ctx.operation, _scope_key(policy, ctx)))
        pending = bucket.get("pending")
        if isinstance(pending, list):
            bucket["pending"] = [item for item in pending if item.get("id") != ctx.invocation_id]


def _explanation(ctx: Context, ordered: tuple[Policy, ...], evaluations: list[dict[str, object]], chosen: Decision) -> Explanation:
    categories = tuple(policy.category for policy in ordered)
    return Explanation(ctx.operation, ctx.invocation_id, ctx.profile, ctx.scope_key, categories, tuple(evaluations), chosen, _render(evaluations, chosen))


def _park(ctx: Context, chosen: Decision) -> bool:
    """Wait outside the store lock. True means admission should be evaluated again."""
    if _MODE.get() != "enforce" or chosen.kind not in {"wait", "queue"}:
        return False
    waits = int(ctx.metadata.get("waits", 0))
    ceiling = 100_000 if chosen.gate is not None else 100
    if waits >= ceiling:
        return False
    if isinstance(chosen.gate, _QueueGate):
        ctx.metadata["waits"] = waits + 1
        chosen.gate.wait(None if chosen.wait is None else chosen.wait)
        return True
    if chosen.kind == "wait" and chosen.wait:
        ctx.metadata["waits"] = waits + 1
        _pause(ctx.clock, chosen.wait)
        return True
    return False


async def _park_async(ctx: Context, chosen: Decision) -> bool:
    """Async form of ``_park``. A queue gate waits on a worker thread so the loop can run."""
    if _MODE.get() != "enforce" or chosen.kind not in {"wait", "queue"}:
        return False
    waits = int(ctx.metadata.get("waits", 0))
    ceiling = 100_000 if chosen.gate is not None else 100
    if waits >= ceiling:
        return False
    if isinstance(chosen.gate, _QueueGate):
        ctx.metadata["waits"] = waits + 1
        timeout = None if chosen.wait is None else chosen.wait
        await asyncio.to_thread(chosen.gate.wait, timeout)
        return True
    if chosen.kind == "wait" and chosen.wait:
        ctx.metadata["waits"] = waits + 1
        await _pause_async(ctx.clock, chosen.wait)
        return True
    return False


def _settle(ctx: Context, policies: tuple[Policy, ...], store: MemoryStore, *, ok: bool) -> None:
    with store.lock():
        for policy in policies:
            ctx.scope_key = _scope_key(policy, ctx)
            policy.finish(ctx, store, ok=ok)
            if policy.category == "concurrency":
                policy.release(ctx, store)
        store.commit(ctx.invocation_id)
    _emit("settle", ctx, ok=ok)


def _invoke(func: Callable[..., Any], ctx: Context, policies: tuple[Policy, ...]) -> Any:
    timeout_policy = next((policy for policy in policies if isinstance(policy, Timeout)), None)
    limit = None if timeout_policy is None else parse_duration(timeout_policy.seconds)
    if timeout_policy is None or timeout_policy.mode == "post-execution":
        started = ctx.clock.monotonic()
        result = func(*ctx.args, **ctx.kwargs)
        if limit is not None and ctx.clock.monotonic() - started > limit:
            raise TimeoutExceeded(
                "The call finished after the timeout. It was not interrupted.",
                report={"deadline exceeded": True, "underlying execution terminated": False, "underlying execution still active": False, "caller stopped waiting": False},
            )
        return result
    if timeout_policy.mode == "caller-wait":
        holder: dict[str, Any] = {}

        def _target() -> None:
            try:
                holder["result"] = func(*ctx.args, **ctx.kwargs)
            except BaseException as exc:
                holder["error"] = exc
            finally:
                holder["done"] = True

        thread = threading.Thread(target=_target, daemon=False)
        thread.start()
        thread.join(limit or 0)
        if thread.is_alive():
            raise TimeoutExceeded(
                "The caller stopped waiting. The operation was not terminated.",
                report={"caller stopped waiting": True, "underlying execution still active": True, "underlying execution terminated": False},
            )
        if "error" in holder:
            raise holder["error"]
        return holder.get("result")
    if timeout_policy.mode == "subprocess":
        return _invoke_subprocess(func, ctx, limit or 0)
    raise DefinitionError(f"Unsupported timeout mode {timeout_policy.mode!r} for a synchronous call.")


def _await_share(ctx: Context, policies: tuple[Policy, ...], store: MemoryStore) -> Any:
    policy = next(item for item in policies if isinstance(item, Deduplicate))
    bucket = store.bucket(policy.state_key(ctx.operation, _scope_key(policy, ctx)))
    event = bucket.get("event")
    if isinstance(event, threading.Event):
        event.wait()
    if bucket.get("error") is not None:
        raise bucket["error"]
    result = bucket.get("result")
    if policy.copy == "shallow":
        return copy.copy(result)
    if policy.copy == "deep":
        return copy.deepcopy(result)
    return result


def _arm_dedup(policy: Deduplicate, ctx: Context, store: MemoryStore) -> None:
    from lupaxa.pyscope.keys import execution_key as build_key

    produced = build_key(ctx.arguments, key=policy.key) if policy.key else build_key(ctx.arguments)
    ctx.metadata["dedup_key"] = produced
    if produced in _DEDUP.get():
        from lupaxa.pyscope.errors import DedupCycleError

        raise DedupCycleError("This operation is already the owner of this deduplicated call.")


def _fallback(policies: tuple[Policy, ...], ctx: Context, decision: Decision | None, exc: BaseException | None) -> Any:
    for policy in policies:
        if not isinstance(policy, Fallback):
            continue
        reason = decision.category if decision is not None and decision.kind != "allow" else ""
        if exc is not None:
            reason = reason or "exception"
        triggers = set(policy.triggers)
        rejection = decision is not None and decision.kind != "allow" and "rejection" in triggers
        exception_trigger = exc is not None and "exception" in triggers
        if reason not in triggers and not rejection and not exception_trigger:
            continue
        depth = int(ctx.metadata.get("fallback_depth", 0))
        if depth >= policy.maximum_depth:
            raise DefinitionError("Fallback chain exceeded its maximum depth.")
        ctx.metadata["fallback_depth"] = depth + 1
        ctx.fallback = True
        ctx.primary_ok = False
        if policy.handler is None:
            return policy.value
        return policy.handler(*ctx.args, **ctx.kwargs)
    return _MISSING


def _raise_for(decision: Decision) -> None:
    if decision.kind == "skip":
        raise Skipped(decision.reason or "Skipped.", decision=decision)
    if decision.kind == "defer":
        raise Superseded(
            decision.reason or "Deferred.",
        )
    error_type = ADMISSION_ERRORS.get(decision.category, AdmissionRejected)
    raise error_type(decision.reason or decision.kind, decision=decision)


def _prefer(current: Decision, incoming: Decision) -> Decision:
    if current.kind == "allow":
        return incoming
    order = _SETTINGS.get("precedence", DEFAULT_PRECEDENCE)
    current_rank = order.index(current.kind) if current.kind in order else len(order)
    incoming_rank = order.index(incoming.kind) if incoming.kind in order else len(order)
    return incoming if incoming_rank < current_rank else current


def _scope_key(policy: Policy, ctx: Context) -> str:
    spec = policy.scope
    if callable(spec):
        return str(_call_user(spec, ctx))
    if spec == "function":
        return "shared" if policy.shared else ctx.operation
    if spec == "process":
        return "process"
    if spec == "invocation":
        return ctx.invocation_id
    if spec == "thread":
        return str(threading.get_ident())
    if spec == "argument":
        return execution_key(ctx.arguments)
    if spec == "instance" and ctx.args:
        return str(id(ctx.args[0]))
    if spec == "class" and ctx.args:
        return type(ctx.args[0]).__qualname__
    return ctx.operation


def _deadline(policies: tuple[Policy, ...], clock: Any) -> float | None:
    parent = _DEADLINE.get()
    own: float | None = None
    for policy in policies:
        if isinstance(policy, Deadline) and policy.seconds is not None:
            duration = parse_duration(policy.seconds)
            if duration is not None:
                own = clock.monotonic() + duration
        if isinstance(policy, Deadline) and policy.at is not None:
            own = policy.at if own is None else min(own, policy.at)
    if parent is None:
        return own
    if own is None:
        return parent
    return min(parent, own)


def _bind(func: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any]:
    try:
        signature = inspect.signature(func)
        bound = signature.bind_partial(*args, **kwargs)
        bound.apply_defaults()
        return dict(bound.arguments)
    except (TypeError, ValueError):
        return {"args": args, **kwargs}


def _inject_cancellation(func: Callable[..., Any], arguments: dict[str, Any], kwargs: dict[str, Any]) -> CancellationToken | None:
    try:
        parameters = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return None
    if "cancellation" not in parameters or "cancellation" in kwargs:
        return None
    token = CancellationToken()
    kwargs["cancellation"] = token
    arguments["cancellation"] = token
    return token


def _resolve(policies: tuple[Policy, ...]) -> tuple[Policy, ...]:
    resolved: list[Policy] = []
    for policy in policies:
        for leaf in policy.flatten():
            if isinstance(leaf, ProfileRef):
                resolved.extend(registered_profile(leaf.profile_name).flatten())
            else:
                resolved.append(leaf)
    profile_name = _PROFILE.get()
    if profile_name:
        resolved.extend(registered_profile(profile_name).flatten())
    _check_identifiers(tuple(resolved))
    return tuple(resolved)


def _check_identifiers(policies: tuple[Policy, ...]) -> None:
    seen: set[str] = set()
    for policy in policies:
        if not policy.identifier:
            continue
        if policy.identifier in seen:
            raise DefinitionError(f"Duplicate policy identifier {policy.identifier!r}.")
        seen.add(policy.identifier)


def _pause(clock: Any, seconds: float) -> None:
    if seconds <= 0:
        return
    clock.sleep(seconds)


async def _pause_async(clock: Any, seconds: float) -> None:
    if isinstance(clock, VirtualClock):
        clock.sleep(seconds)
        return
    await asyncio.sleep(max(0.0, seconds))


def _clock() -> Any:
    return _CLOCK.get() or _DEFAULT_CLOCK


def _store() -> MemoryStore:
    return _STORE.get() or _DEFAULT_STORE


def _count(name: str) -> None:
    if not _SETTINGS.get("statistics"):
        return
    _STATS[name] = _STATS.get(name, 0) + 1


def _sample(name: str, value: float) -> None:
    if not _SETTINGS.get("statistics"):
        return
    bucket = _SAMPLES.setdefault(name, [])
    if len(bucket) >= _SAMPLE_LIMIT:
        bucket.pop(0)
        _SAMPLE_DROPPED[name] = _SAMPLE_DROPPED.get(name, 0) + 1
    bucket.append(float(value))


def _invoke_subprocess(func: Callable[..., Any], ctx: Context, limit: float) -> Any:
    """Run an importable function in a child process and terminate that child on timeout.

    The child does not share the parent's objects or policy store. Arguments and the return
    value must be JSON. This does not interrupt a function running in this process.
    """
    qualname = getattr(func, "__qualname__", "")
    module_name = getattr(func, "__module__", "")
    if not module_name or module_name == "__main__" or "<locals>" in qualname or "<lambda>" in qualname:
        raise DefinitionError("subprocess timeout needs a module-level function that another interpreter can import.")
    try:
        payload = json.dumps({"module": module_name, "qualname": qualname, "args": ctx.args, "kwargs": ctx.kwargs})
    except TypeError as exc:
        raise DefinitionError("subprocess timeout can only pass JSON arguments. The child does not see the parent's objects.") from exc
    source = Path(__file__).resolve().parents[2]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(source) + os.pathsep + env.get("PYTHONPATH", "")
    process = subprocess.Popen([sys.executable, "-c", _SUBPROCESS_RUNNER], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    try:
        stdout, stderr = process.communicate(payload, timeout=limit)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        raise TimeoutExceeded(
            "The subprocess was terminated. No function was interrupted in this process.",
            report={"deadline exceeded": True, "underlying execution terminated": True, "underlying execution still active": False, "caller stopped waiting": True, "subprocess": True},
        ) from None
    if process.returncode != 0:
        raise PyScopeError(f"Subprocess exited {process.returncode}. The child exception is not the parent's object. {stderr.strip()}")
    try:
        return json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise DefinitionError("The subprocess return value was not JSON.") from exc


_SUBPROCESS_RUNNER = "\n".join(
    [
        "import importlib, json, sys",
        "spec = json.loads(sys.stdin.read())",
        "target = importlib.import_module(spec['module'])",
        "for part in spec['qualname'].split('.'):",
        "    target = getattr(target, part)",
        "json.dump(target(*spec['args'], **spec['kwargs']), sys.stdout)",
    ]
)


def _emit(kind: str, ctx: Context, **fields: object) -> None:
    if not _SETTINGS.get("trace"):
        return
    record: dict[str, object] = {"event": kind, "invocation": ctx.invocation_id, "operation": ctx.operation, "attempt": ctx.attempt, "monotonic": ctx.clock.monotonic()}
    record.update(fields)
    if _SETTINGS.get("capture_arguments"):
        record["arguments"] = {key: value for key, value in ctx.arguments.items() if key not in set(_SETTINGS.get("redact", ()))}
    _TRACE.append(record)
    handlers = _HOOKS.get(kind, [])
    for handler in handlers:
        try:
            handler(record)
        except Exception as exc:
            if _SETTINGS.get("hook_errors") == "raise":
                from lupaxa.pyscope.errors import HookError

                raise HookError("Lifecycle hook failed.") from exc


def _render(evaluations: list[dict[str, object]], decision: Decision) -> str:
    parts = [f"{item.get('policy')}: {item.get('status')}" for item in evaluations]
    return f"{decision.kind} ({decision.policy}) " + "; ".join(parts)


class _ManagedGenerator:
    """Admit on first iteration and release when the generator ends or is closed."""

    def __init__(self, func: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any], policies: tuple[Policy, ...]) -> None:
        self._func = func
        self._args = args
        self._kwargs = kwargs
        self._policies = policies
        self._gen: Any = None
        self._ctx: Context | None = None
        self._store: MemoryStore | None = None

    def __iter__(self) -> _ManagedGenerator:
        return self

    def __next__(self) -> Any:
        self._boot()
        assert self._gen is not None
        try:
            return next(self._gen)
        except StopIteration:
            self._end(ok=True)
            raise
        except BaseException:
            self._end(ok=False)
            raise

    def send(self, value: Any) -> Any:
        self._boot()
        assert self._gen is not None
        try:
            return self._gen.send(value)
        except StopIteration:
            self._end(ok=True)
            raise

    def throw(self, *args: Any) -> Any:
        self._boot()
        assert self._gen is not None
        try:
            return self._gen.throw(*args)
        except StopIteration:
            self._end(ok=True)
            raise

    def close(self) -> None:
        if self._gen is not None:
            self._gen.close()
        self._end(ok=True)

    def _boot(self) -> None:
        if self._gen is not None:
            return
        policies = _resolve(self._policies)
        self._store = _store()
        clock = _clock()
        arguments = _bind(self._func, self._args, self._kwargs)
        ctx = Context(
            invocation_id=uuid.uuid4().hex,
            operation=getattr(self._func, "__qualname__", "generator"),
            arguments=arguments,
            clock=clock,
            callable=self._func,
            args=self._args,
            kwargs=self._kwargs,
        )
        decision, explanation = _admit(ctx, policies, self._store)
        _EXPLAIN.set(explanation)
        if decision.kind != "allow":
            _raise_for(decision)
        self._ctx = ctx
        self._policies_resolved = policies
        self._gen = self._func(*self._args, **self._kwargs)

    def _end(self, *, ok: bool) -> None:
        if self._ctx is None or self._store is None:
            return
        ctx = self._ctx
        self._ctx = None
        ctx.primary_ok = ok
        _settle(ctx, getattr(self, "_policies_resolved", ()), self._store, ok=ok)


class _ManagedAsyncGenerator:
    """Admit an async generator on first iteration and release it when iteration ends or it is closed."""

    def __init__(self, func: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any], policies: tuple[Policy, ...]) -> None:
        self._func = func
        self._args = args
        self._kwargs = kwargs
        self._policies = policies
        self._gen: Any = None
        self._ctx: Context | None = None
        self._store: MemoryStore | None = None
        self._policies_resolved: tuple[Policy, ...] = ()

    def __aiter__(self) -> _ManagedAsyncGenerator:
        return self

    async def __anext__(self) -> Any:
        await self._boot()
        assert self._gen is not None
        try:
            return await anext(self._gen)
        except StopAsyncIteration:
            self._end(ok=True)
            raise
        except BaseException:
            self._end(ok=False)
            raise

    async def asend(self, value: Any) -> Any:
        """Send a value into the async generator. The first send still admits."""
        await self._boot()
        assert self._gen is not None
        try:
            return await self._gen.asend(value)
        except StopAsyncIteration:
            self._end(ok=True)
            raise
        except BaseException:
            self._end(ok=False)
            raise

    async def athrow(self, *args: Any) -> Any:
        """Throw into the async generator and release the reservation if it ends."""
        await self._boot()
        assert self._gen is not None
        try:
            return await self._gen.athrow(*args)
        except StopAsyncIteration:
            self._end(ok=True)
            raise
        except BaseException:
            self._end(ok=False)
            raise

    async def aclose(self) -> None:
        """Close the async generator. Closing before the first iteration does not consume a quota."""
        if self._gen is not None:
            await self._gen.aclose()
        self._end(ok=True)

    async def _boot(self) -> None:
        if self._gen is not None:
            return
        policies = _resolve(self._policies)
        self._store = _store()
        arguments = _bind(self._func, self._args, self._kwargs)
        ctx = Context(
            invocation_id=uuid.uuid4().hex,
            operation=getattr(self._func, "__qualname__", "async-generator"),
            arguments=arguments,
            clock=_clock(),
            callable=self._func,
            args=self._args,
            kwargs=self._kwargs,
        )
        decision, explanation = await _admit_async(ctx, policies, self._store)
        _EXPLAIN.set(explanation)
        if decision.kind != "allow":
            _raise_for(decision)
        self._ctx = ctx
        self._policies_resolved = policies
        self._gen = self._func(*self._args, **self._kwargs)

    def _end(self, *, ok: bool) -> None:
        if self._ctx is None or self._store is None:
            return
        ctx = self._ctx
        self._ctx = None
        ctx.primary_ok = ok
        _settle(ctx, self._policies_resolved, self._store, ok=ok)


_MISSING = object()


def trace_execution(path: str | None = None) -> Any:
    """Collect trace events for the block. Pass a path to also write JSON Lines."""

    @contextmanager
    def _context() -> Iterator[list[dict[str, object]]]:
        previous = _SETTINGS.get("trace")
        _SETTINGS["trace"] = True
        start = len(_TRACE)
        try:
            yield _TRACE
        finally:
            _SETTINGS["trace"] = previous
            if path:
                import json

                with open(path, "a", encoding="utf-8") as handle:
                    for event in _TRACE[start:]:
                        handle.write(json.dumps(event, default=str) + "\n")

    return _context()
