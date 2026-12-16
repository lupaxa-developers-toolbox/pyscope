"""Built-in execution policies. Definitions are separate from the store's counters."""

from __future__ import annotations

import random
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from lupaxa.pyscope.clock import parse_duration
from lupaxa.pyscope.errors import CostError, DefinitionError
from lupaxa.pyscope.model import CATEGORIES, Decision
from lupaxa.pyscope.store import MemoryStore

_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _label(policy: Policy) -> str:
    return policy.name or policy.identifier or policy.category


def limited(policy: Policy, reason: str, *, wait: float | None = None, available_at: float | None = None, limit: object = None, current: object = None) -> Decision:
    """Map ``on_limit`` to a decision. A non-replenishing limit does not wait unless ``allow_permanent_wait`` is set."""
    kind = policy.on_limit if policy.on_limit in {"reject", "wait", "queue", "skip", "defer", "replace", "coalesce", "fallback"} else "reject"
    if kind == "wait" and wait is None and not policy.allow_permanent_wait:
        kind = "reject"
        reason = f"{reason} Waiting was not requested for a limit that does not replenish."
    return Decision(kind, _label(policy), reason, category=policy.category, limit=limit, current=current, available_at=available_at, wait=wait, scope="")


@dataclass
class Policy:
    """One reusable policy or a composition of policies. Boolean operators are not used."""

    category: str = "group"
    identifier: str = ""
    name: str = ""
    description: str = ""
    scope: str | Callable[..., Any] = "function"
    priority: int = 0
    enabled: bool = True
    on_limit: str = "reject"
    error_code: str = ""
    tags: tuple[str, ...] = ()
    metadata: tuple[tuple[str, object], ...] = ()
    when: Callable[..., bool] | None = None
    shared: bool = False
    allow_permanent_wait: bool = False
    children: tuple[Policy, ...] = ()
    resource_id: str = field(default_factory=lambda: uuid.uuid4().hex)

    def __post_init__(self) -> None:
        if self.category not in CATEGORIES and self.category != "group":
            raise DefinitionError(f"Unknown policy category {self.category!r}.")
        if self.on_limit not in {"reject", "wait", "queue", "skip", "defer", "replace", "coalesce", "fallback", "allow"}:
            raise DefinitionError(f"Unknown admission strategy {self.on_limit!r}.")

    def flatten(self) -> tuple[Policy, ...]:
        """Return leaf policies in declaration order."""
        if type(self).__name__ == "ProfileRef":
            return (self,)
        if self.category == "group":
            leaves: list[Policy] = []
            for child in self.children:
                leaves.extend(child.flatten())
            return tuple(leaves)
        return (self,)

    def __and__(self, other: Policy) -> Policy:
        """Compose policies. This is lifecycle composition, not a Boolean predicate."""
        return Policy(category="group", children=self.flatten() + other.flatten(), shared=self.shared and other.shared)

    def __call__(self, func: Any) -> Any:
        from lupaxa.pyscope.engine import attach

        return attach(func, self)

    def state_key(self, operation: str, scope_key: str) -> tuple[str, str, str, str]:
        """Independent callables do not share counters unless ``shared`` is set."""
        owner = "" if self.shared else operation
        return (self.resource_id, owner, scope_key, self.category)

    def admit(self, ctx: Any, store: MemoryStore) -> Decision:
        """Decide whether this invocation may proceed. The default is allow."""
        return Decision("allow", _label(self), category=self.category)

    def reserve(self, ctx: Any, store: MemoryStore) -> None:
        """Hold capacity. The default holds nothing."""
        return None

    def begin(self, ctx: Any, store: MemoryStore) -> None:
        """Note that an attempt has started."""
        return None

    def finish(self, ctx: Any, store: MemoryStore, *, ok: bool) -> None:
        """Settle this attempt. Consumed costs are not refunded here unless the policy says so."""
        return None

    def release(self, ctx: Any, store: MemoryStore) -> None:
        """Release capacity that was only reserved."""
        return None


def _bucket(policy: Policy, ctx: Any, store: MemoryStore, template: dict[str, Any]) -> dict[str, Any]:
    return store.bucket(policy.state_key(ctx.operation, ctx.scope_key), create=template)


@dataclass
class Quota(Policy):
    """Limit how many invocations or attempts are allowed."""

    category: str = "quota"
    shared: bool = True
    max_calls: int = 1
    period: float | int | str | None = None
    kind: str = "fixed"
    accounting: str = "admission"
    timezone: str = "UTC"

    def admit(self, ctx: Any, store: MemoryStore) -> Decision:
        bucket = _bucket(self, ctx, store, {"used": 0, "reserved": 0, "window": None, "events": []})
        self._roll(bucket, ctx)
        limit = self.max_calls
        current = int(bucket["used"]) + int(bucket["reserved"])
        if current >= limit:
            available = bucket.get("reset")
            wait = None if available is None else max(0.0, float(available) - ctx.clock.monotonic())
            permanent = self.kind == "lifetime" or (self.period is None and self.kind == "fixed")
            if permanent and self.on_limit == "wait" and not self.allow_permanent_wait:
                return Decision("reject", _label(self), "Quota is exhausted and does not replenish.", category=self.category, limit=limit, current=current)
            return limited(self, "Quota exhausted.", wait=wait, available_at=None if available is None else float(available), limit=limit, current=current)
        return Decision("allow", _label(self), category=self.category)

    def reserve(self, ctx: Any, store: MemoryStore) -> None:
        bucket = _bucket(self, ctx, store, {"used": 0, "reserved": 0, "window": None, "events": []})
        bucket["reserved"] = int(bucket["reserved"]) + 1
        invocation = ctx.invocation_id

        def undo() -> None:
            bucket["reserved"] = max(0, int(bucket["reserved"]) - 1)

        store.remember(invocation, undo)

    def finish(self, ctx: Any, store: MemoryStore, *, ok: bool) -> None:
        bucket = _bucket(self, ctx, store, {"used": 0, "reserved": 0, "window": None, "events": []})
        consume = self.accounting in {"admission", "start", "attempt"} or (self.accounting == "success" and ok) or (self.accounting == "failure" and not ok)
        if consume:
            bucket["used"] = int(bucket["used"]) + 1
            events = bucket["events"]
            if isinstance(events, list):
                events.append(ctx.clock.monotonic())
        bucket["reserved"] = max(0, int(bucket["reserved"]) - 1)

    def _roll(self, bucket: dict[str, Any], ctx: Any) -> None:
        now = ctx.clock.monotonic()
        if self.kind == "lifetime" or (self.period is None and self.kind == "fixed"):
            bucket["reset"] = None
            return
        if self.kind == "calendar" or self.period in {"month", "year"}:
            start, end = _calendar_bounds(ctx.clock.wall(), "year" if self.period == "year" else "month", self.timezone)
            if bucket.get("window") != start:
                bucket["window"] = start
                bucket["used"] = 0
            bucket["reset"] = end
            return
        period = parse_duration(self.period)
        if period is None or period <= 0:
            raise DefinitionError("Quota period must be a positive duration.")
        if self.kind == "rolling":
            events = [stamp for stamp in bucket["events"] if isinstance(stamp, (int, float)) and stamp > now - period]
            bucket["events"] = events
            bucket["used"] = len(events)
            bucket["reset"] = (events[0] + period) if events else now
            return
        window = int(now // period)
        if bucket.get("window") != window:
            bucket["window"] = window
            bucket["used"] = 0
        bucket["reset"] = (window + 1) * period


@dataclass
class RateLimit(Policy):
    """Control execution frequency. Approximate sliding windows say so on the policy."""

    category: str = "rate-limit"
    calls: int = 1
    period: float | int | str = 1
    algorithm: str = "fixed-window"
    capacity: float | None = None
    refill_rate: float | None = None
    initial: float | None = None
    cost: Callable[..., float] | int | float | None = None
    approximate: bool = False

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.algorithm == "sliding-counter":
            self.approximate = True

    def admit(self, ctx: Any, store: MemoryStore) -> Decision:
        cost = _cost(self.cost, ctx, default=1.0)
        if cost < 0:
            raise CostError("Rate-limit cost cannot be negative.")
        period = parse_duration(self.period) or 1.0
        now = ctx.clock.monotonic()
        if self.algorithm == "token-bucket":
            return self._token(ctx, store, cost, now)
        if self.algorithm == "leaky-bucket":
            return self._leaky(ctx, store, cost, now, period)
        if self.algorithm == "sliding-log":
            return self._log(ctx, store, cost, now, period)
        if self.algorithm == "sliding-counter":
            return self._counter(ctx, store, cost, now, period)
        if self.algorithm == "minimum-interval":
            gap = period / max(self.calls, 1)
            bucket = _bucket(self, ctx, store, {"next": 0.0})
            if now + 1e-9 < float(bucket["next"]):
                wait = float(bucket["next"]) - now
                return limited(self, "Minimum interval has not elapsed.", wait=wait, available_at=float(bucket["next"]), limit=gap, current=now)
            return Decision("allow", _label(self), category=self.category)
        window = int(now // period)
        bucket = _bucket(self, ctx, store, {"window": window, "used": 0.0, "reserved": 0.0})
        if bucket.get("window") != window:
            bucket["window"] = window
            bucket["used"] = 0.0
        current = float(bucket["used"]) + float(bucket["reserved"])
        if current + cost > self.calls:
            reset = (window + 1) * period
            return limited(self, "Rate limit exhausted.", wait=reset - now, available_at=reset, limit=self.calls, current=current)
        return Decision("allow", _label(self), category=self.category)

    def reserve(self, ctx: Any, store: MemoryStore) -> None:
        cost = _cost(self.cost, ctx, default=1.0)
        now = ctx.clock.monotonic()
        period = parse_duration(self.period) or 1.0
        if self.algorithm == "token-bucket":
            bucket = _bucket(self, ctx, store, {})
            _refill(bucket, now, self)
            bucket["reserved"] = float(bucket.get("reserved", 0.0)) + cost
        elif self.algorithm == "minimum-interval":
            bucket = _bucket(self, ctx, store, {"next": 0.0})
            previous = float(bucket["next"])
            bucket["next"] = now + (period / max(self.calls, 1))
            store.remember(ctx.invocation_id, lambda: bucket.__setitem__("next", previous))
            return
        elif self.algorithm in {"sliding-log", "sliding-counter"}:
            bucket = _bucket(self, ctx, store, {"events": [], "reserved": 0.0})
            bucket["reserved"] = float(bucket.get("reserved", 0.0)) + cost
        else:
            bucket = _bucket(self, ctx, store, {"window": 0, "used": 0.0, "reserved": 0.0})
            bucket["reserved"] = float(bucket["reserved"]) + cost
        invocation = ctx.invocation_id
        store.remember(invocation, lambda: bucket.__setitem__("reserved", max(0.0, float(bucket.get("reserved", 0.0)) - cost)))

    def finish(self, ctx: Any, store: MemoryStore, *, ok: bool) -> None:
        cost = _cost(self.cost, ctx, default=1.0)
        now = ctx.clock.monotonic()
        if self.algorithm == "token-bucket":
            bucket = _bucket(self, ctx, store, {})
            bucket["tokens"] = float(bucket.get("tokens", 0.0)) - cost
            bucket["reserved"] = max(0.0, float(bucket.get("reserved", 0.0)) - cost)
            return
        if self.algorithm == "minimum-interval":
            return
        bucket = _bucket(self, ctx, store, {"used": 0.0, "reserved": 0.0, "events": []})
        bucket["used"] = float(bucket.get("used", 0.0)) + cost
        bucket["reserved"] = max(0.0, float(bucket.get("reserved", 0.0)) - cost)
        events = bucket.setdefault("events", [])
        if isinstance(events, list):
            events.append(now)

    def _token(self, ctx: Any, store: MemoryStore, cost: float, now: float) -> Decision:
        capacity = float(self.capacity if self.capacity is not None else self.calls)
        bucket = _bucket(self, ctx, store, {"tokens": float(self.initial if self.initial is not None else capacity), "updated": now, "reserved": 0.0})
        _refill(bucket, now, self)
        available = float(bucket["tokens"]) - float(bucket.get("reserved", 0.0))
        if cost > capacity:
            return limited(self, "Cost exceeds token bucket capacity.", limit=capacity, current=available)
        if available + 1e-9 < cost:
            rate = float(self.refill_rate or 0)
            wait = None if rate <= 0 else (cost - available) / rate
            return limited(self, "Token bucket is empty.", wait=wait, limit=capacity, current=available)
        return Decision("allow", _label(self), category=self.category)

    def _log(self, ctx: Any, store: MemoryStore, cost: float, now: float, period: float) -> Decision:
        bucket = _bucket(self, ctx, store, {"events": [], "reserved": 0.0})
        events = [stamp for stamp in bucket["events"] if isinstance(stamp, (int, float)) and stamp > now - period]
        bucket["events"] = events
        current = len(events) + float(bucket.get("reserved", 0.0))
        if current + cost > self.calls:
            available_at = (events[0] + period) if events else now
            return limited(self, "Sliding window is full.", wait=available_at - now, available_at=available_at, limit=self.calls, current=current)
        return Decision("allow", _label(self), category=self.category)

    def _counter(self, ctx: Any, store: MemoryStore, cost: float, now: float, period: float) -> Decision:
        """Approximate sliding window: previous window weighted by the remaining overlap."""
        window = int(now // period)
        bucket = _bucket(self, ctx, store, {"window": window, "used": 0.0, "previous": 0.0, "reserved": 0.0})
        if bucket.get("window") != window:
            bucket["previous"] = bucket.get("used", 0.0)
            bucket["used"] = 0.0
            bucket["window"] = window
        elapsed = now - (window * period)
        weight = max(0.0, 1.0 - (elapsed / period))
        current = float(bucket["used"]) + (float(bucket["previous"]) * weight) + float(bucket.get("reserved", 0.0))
        if current + cost > self.calls:
            return limited(self, "Approximate sliding window is full.", wait=period - elapsed, limit=self.calls, current=current)
        return Decision("allow", _label(self), category=self.category)

    def _leaky(self, ctx: Any, store: MemoryStore, cost: float, now: float, period: float) -> Decision:
        rate = float(self.refill_rate or (self.calls / period))
        capacity = float(self.capacity if self.capacity is not None else self.calls)
        bucket = _bucket(self, ctx, store, {"level": 0.0, "updated": now, "reserved": 0.0})
        elapsed = max(0.0, now - float(bucket["updated"]))
        bucket["level"] = max(0.0, float(bucket["level"]) - elapsed * rate)
        bucket["updated"] = now
        current = float(bucket["level"]) + float(bucket.get("reserved", 0.0))
        if current + cost > capacity:
            wait = None if rate <= 0 else (current + cost - capacity) / rate
            reason = "Leaky bucket queue is full." if self.on_limit == "queue" else "Leaky bucket rejected the admission."
            return limited(self, reason, wait=wait, limit=capacity, current=current)
        return Decision("allow", _label(self), category=self.category)


def _refill(bucket: dict[str, Any], now: float, policy: RateLimit) -> None:
    capacity = float(policy.capacity if policy.capacity is not None else policy.calls)
    rate = float(policy.refill_rate or 0)
    elapsed = max(0.0, now - float(bucket.get("updated", now)))
    bucket["tokens"] = min(capacity, float(bucket.get("tokens", capacity)) + elapsed * rate)
    bucket["updated"] = now


@dataclass
class Cooldown(Policy):
    """Minimum interval after a chosen event. Concurrent calls can be held until that event."""

    category: str = "cooldown"
    seconds: float | int | str | Callable[..., float] = 0
    trigger: str = "completion"
    allow_concurrent: bool = False

    def admit(self, ctx: Any, store: MemoryStore) -> Decision:
        bucket = _bucket(self, ctx, store, {"until": 0.0, "held": False})
        now = ctx.clock.monotonic()
        if now + 1e-9 < float(bucket["until"]):
            wait = float(bucket["until"]) - now
            return limited(self, "Cooldown is active.", wait=wait, available_at=float(bucket["until"]))
        if self.trigger != "admission" and not self.allow_concurrent and bucket.get("held"):
            return limited(self, "Cooldown is waiting for the in-flight call to finish.", wait=None)
        return Decision("allow", _label(self), category=self.category)

    def reserve(self, ctx: Any, store: MemoryStore) -> None:
        bucket = _bucket(self, ctx, store, {"until": 0.0, "held": False})
        if self.trigger == "admission":
            previous = float(bucket["until"])
            bucket["until"] = ctx.clock.monotonic() + _duration(self.seconds, ctx)
            store.remember(ctx.invocation_id, lambda: bucket.__setitem__("until", previous))
        elif not self.allow_concurrent:
            bucket["held"] = True
            store.remember(ctx.invocation_id, lambda: bucket.__setitem__("held", False))

    def finish(self, ctx: Any, store: MemoryStore, *, ok: bool) -> None:
        bucket = _bucket(self, ctx, store, {"until": 0.0, "held": False})
        bucket["held"] = False
        triggers = {"completion", "attempt"}
        if ok:
            triggers.add("success")
        else:
            triggers.add("failure")
        if self.trigger in triggers or self.trigger == "completion":
            if self.trigger == "success" and not ok:
                return
            if self.trigger == "failure" and ok:
                return
            if self.trigger != "admission":
                bucket["until"] = ctx.clock.monotonic() + _duration(self.seconds, ctx)


@dataclass
class Concurrency(Policy):
    """Limit simultaneous executions. This pool does not create worker threads."""

    category: str = "concurrency"
    limit: int | Callable[..., int] = 1
    units: int | Callable[..., int] = 1
    reentrant: str = "independent"
    retain: str = "attempt"

    def admit(self, ctx: Any, store: MemoryStore) -> Decision:
        limit = int(_value(self.limit, ctx))
        units = int(_value(self.units, ctx))
        if units > limit:
            return limited(self, "Request exceeds the pool capacity.", limit=limit, current=units)
        bucket = _bucket(self, ctx, store, {"in_use": 0, "holders": []})
        holders = bucket["holders"]
        reused = self.reentrant == "reuse" and isinstance(holders, list) and ctx.invocation_id in _lineage(ctx)
        if reused and any(holder.get("owner") == ctx.parent_id for holder in holders if isinstance(holder, dict)):
            return Decision("allow", _label(self), reason="re-entrant reuse", category=self.category)
        if self.reentrant == "reject" and ctx.parent_id and isinstance(holders, list) and any(holder.get("owner") == ctx.parent_id for holder in holders if isinstance(holder, dict)):
            return limited(self, "Re-entrant acquisition was rejected.", limit=limit, current=bucket["in_use"])
        if int(bucket["in_use"]) + units > limit:
            return limited(self, "Concurrency limit reached.", wait=None, limit=limit, current=bucket["in_use"])
        return Decision("allow", _label(self), category=self.category)

    def reserve(self, ctx: Any, store: MemoryStore) -> None:
        units = int(_value(self.units, ctx))
        bucket = _bucket(self, ctx, store, {"in_use": 0, "holders": []})
        holders = bucket["holders"]
        if self.reentrant == "reuse" and isinstance(holders, list) and any(holder.get("owner") == ctx.parent_id for holder in holders if isinstance(holder, dict)):
            ctx.metadata["concurrency_reused"] = self.resource_id
            return
        bucket["in_use"] = int(bucket["in_use"]) + units
        if isinstance(holders, list):
            holders.append({"owner": ctx.invocation_id, "units": units})
        store.remember(ctx.invocation_id, lambda: _release_units(bucket, ctx.invocation_id, units))

    def release(self, ctx: Any, store: MemoryStore) -> None:
        if ctx.metadata.get("concurrency_reused") == self.resource_id:
            return
        if self.retain == "invocation" and ctx.metadata.get("keep_concurrency"):
            return
        bucket = _bucket(self, ctx, store, {"in_use": 0, "holders": []})
        _release_units(bucket, ctx.invocation_id, int(_value(self.units, ctx)))


def _release_units(bucket: dict[str, Any], invocation: str, units: int) -> None:
    holders = bucket.get("holders")
    if isinstance(holders, list):
        remaining = [holder for holder in holders if not (isinstance(holder, dict) and holder.get("owner") == invocation)]
        released = len(holders) - len(remaining)
        bucket["holders"] = remaining
        if released:
            bucket["in_use"] = max(0, int(bucket["in_use"]) - units)


@dataclass
class ExecutionPool(Concurrency):
    """A named pool shared by the callables that use the same object."""

    category: str = "concurrency"
    shared: bool = True
    capacity: int = 1

    def __post_init__(self) -> None:
        self.limit = self.capacity
        super().__post_init__()

    def consume(self, units: int = 1) -> ExecutionPool:
        """Return a view that consumes ``units`` against this same pool."""
        viewed = ExecutionPool(capacity=self.capacity, units=units, name=self.name, shared=True, resource_id=self.resource_id, on_limit=self.on_limit, reentrant=self.reentrant, retain=self.retain)
        return viewed

    def acquire(self) -> Any:
        """Context manager that reserves one unit around a block. No worker is started."""
        from lupaxa.pyscope.engine import acquire_pool

        return acquire_pool(self)


@dataclass
class Retry(Policy):
    """Repeat a failed attempt. Nothing is retried unless this policy is present."""

    category: str = "retry"
    attempts: int | None = None
    retries: int | None = None
    delay: float | int | str = 0
    backoff: str = "fixed"
    factor: float = 2.0
    max_delay: float | None = None
    jitter: float = 0.0
    exceptions: tuple[type[BaseException], ...] = (Exception,)
    exclude: tuple[type[BaseException], ...] = ()
    predicate: Callable[..., bool] | None = None
    on_exhaust: str = "raise"
    subclass: bool = True

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.attempts is None and self.retries is None:
            raise DefinitionError("Retry needs attempts (total) or retries (after the first attempt).")
        if self.attempts is not None and self.retries is not None and self.attempts != self.retries + 1:
            raise DefinitionError("attempts is the total. retries counts only the repeats. They disagree.")

    @property
    def total(self) -> int:
        """Total attempts, including the first one."""
        if self.attempts is not None:
            return self.attempts
        return int(self.retries or 0) + 1

    def should_retry(self, exc: BaseException | None, ctx: Any) -> bool:
        """Return whether another attempt is allowed. Control-flow exceptions are never retried."""
        if ctx.attempt >= self.total:
            return False
        if exc is None:
            return bool(self.predicate and self.predicate(ctx))
        if isinstance(exc, (KeyboardInterrupt, SystemExit, GeneratorExit)):
            return False
        try:
            cancelled = exc.__class__.__name__ == "CancelledError"
        except Exception:
            cancelled = False
        if cancelled or exc.__class__.__name__ in {"CancelledError", "Cancelled"}:
            return False
        if self.exclude and isinstance(exc, self.exclude):
            return False
        if self.exceptions and not isinstance(exc, self.exceptions):
            return False
        if self.predicate is not None:
            return bool(self.predicate(ctx))
        return True

    def next_delay(self, attempt: int, *, randomiser: random.Random | None = None) -> float:
        """Delay before attempt ``attempt`` (the attempt about to start, 2-based)."""
        base = parse_duration(self.delay) or 0.0
        step = attempt - 1
        if self.backoff == "immediate":
            chosen = 0.0
        elif self.backoff == "linear":
            chosen = base * step
        elif self.backoff == "exponential":
            chosen = base * (self.factor ** max(0, step - 1))
        elif self.backoff == "fibonacci":
            chosen = base * _fibonacci(step)
        elif self.backoff == "random":
            rng = randomiser or random.Random()
            chosen = rng.uniform(0, base or 1)
        elif self.backoff == "full-jitter":
            rng = randomiser or random.Random()
            cap = base * (self.factor ** max(0, step - 1))
            chosen = rng.uniform(0, cap)
        elif self.backoff == "equal-jitter":
            rng = randomiser or random.Random()
            cap = base * (self.factor ** max(0, step - 1))
            chosen = cap / 2 + rng.uniform(0, cap / 2)
        elif self.backoff == "decorrelated":
            rng = randomiser or random.Random()
            chosen = rng.uniform(base, max(base, base * 3))
        else:
            chosen = base
        if self.jitter and self.backoff not in {"full-jitter", "equal-jitter", "random", "decorrelated"}:
            rng = randomiser or random.Random()
            chosen += rng.uniform(0, self.jitter)
        if self.max_delay is not None:
            chosen = min(chosen, self.max_delay)
        return max(0.0, chosen)


def _fibonacci(step: int) -> int:
    if step <= 1:
        return 1
    previous, current = 1, 1
    for _ in range(step - 1):
        previous, current = current, previous + current
    return current


@dataclass
class CircuitBreaker(Policy):
    """Stop calling an operation that keeps failing. Transitions happen under the store lock."""

    category: str = "circuit"
    shared: bool = True
    failure_threshold: int = 5
    recovery_timeout: float | int | str = 60
    window: float | int | str | None = None
    minimum: int = 1
    half_open_max: int = 1
    successes_needed: int = 1
    account: str = "attempt"

    def admit(self, ctx: Any, store: MemoryStore) -> Decision:
        bucket = _bucket(self, ctx, store, {"state": "closed", "failures": 0, "opened": 0.0, "trials": 0, "successes": 0, "events": []})
        now = ctx.clock.monotonic()
        state = bucket["state"]
        if state == "open":
            if now - float(bucket["opened"]) >= (parse_duration(self.recovery_timeout) or 0):
                bucket["state"] = "half-open"
                bucket["trials"] = 0
                bucket["successes"] = 0
                state = "half-open"
            else:
                wait = (parse_duration(self.recovery_timeout) or 0) - (now - float(bucket["opened"]))
                return limited(self, "Circuit is open.", wait=wait, available_at=float(bucket["opened"]) + (parse_duration(self.recovery_timeout) or 0), current=state)
        if state == "half-open" and int(bucket["trials"]) >= self.half_open_max:
            return limited(self, "Half-open trial capacity is in use.", current="half-open")
        return Decision("allow", _label(self), category=self.category)

    def reserve(self, ctx: Any, store: MemoryStore) -> None:
        bucket = _bucket(self, ctx, store, {"state": "closed", "failures": 0, "opened": 0.0, "trials": 0, "successes": 0, "events": []})
        if bucket["state"] == "half-open":
            bucket["trials"] = int(bucket["trials"]) + 1
            store.remember(ctx.invocation_id, lambda: bucket.__setitem__("trials", max(0, int(bucket["trials"]) - 1)))

    def finish(self, ctx: Any, store: MemoryStore, *, ok: bool) -> None:
        if ctx.fallback and not ok:
            return
        primary_ok = ctx.primary_ok if ctx.primary_ok is not None else ok
        bucket = _bucket(self, ctx, store, {"state": "closed", "failures": 0, "opened": 0.0, "trials": 0, "successes": 0, "events": []})
        if primary_ok:
            if bucket["state"] == "half-open":
                bucket["successes"] = int(bucket["successes"]) + 1
                if int(bucket["successes"]) >= self.successes_needed:
                    bucket["state"] = "closed"
                    bucket["failures"] = 0
            else:
                bucket["failures"] = 0
            return
        bucket["failures"] = int(bucket["failures"]) + 1
        events = bucket.setdefault("events", [])
        if isinstance(events, list):
            events.append(ctx.clock.monotonic())
        if bucket["state"] == "half-open" or int(bucket["failures"]) >= self.failure_threshold:
            bucket["state"] = "open"
            bucket["opened"] = ctx.clock.monotonic()

    def force(self, store: MemoryStore, state: str, *, operation: str = "", scope_key: str = "") -> None:
        """Open, close, or half-open this circuit without running the operation."""
        if state not in {"open", "closed", "half-open"}:
            raise DefinitionError(f"Unknown circuit state {state!r}.")
        bucket = store.bucket(self.state_key(operation, scope_key), create={"state": "closed", "failures": 0, "opened": 0.0, "trials": 0, "successes": 0, "events": []})
        bucket["state"] = state
        if state == "closed":
            bucket["failures"] = 0


@dataclass
class Deduplicate(Policy):
    """Coordinate equivalent in-flight calls. Completed results are not cached unless ``retain`` is set."""

    category: str = "dedup"
    key: Callable[..., Any] | None = None
    strategy: str = "share"
    copy: str = "reference"
    retain: bool = False

    def admit(self, ctx: Any, store: MemoryStore) -> Decision:
        from lupaxa.pyscope import engine as engine_module

        token = engine_module.active_dedup_key(ctx)
        if token is None:
            return Decision("allow", _label(self), category=self.category)
        if engine_module.dedup_active(token):
            from lupaxa.pyscope.errors import DedupCycleError

            raise DedupCycleError("This operation is already the owner of this deduplicated call.")
        bucket = _bucket(self, ctx, store, {"owner": "", "done": False, "result": None, "error": None, "waiters": 0, "event": None})
        if not bucket.get("owner") or (bucket.get("done") and not self.retain):
            return Decision("allow", _label(self), category=self.category)
        if self.strategy == "reject":
            return limited(self, "Duplicate invocation rejected.")
        if self.strategy == "replace":
            return Decision("replace", _label(self), "Replace the pending duplicate.", category=self.category)
        return Decision("coalesce", _label(self), "Wait for the in-flight call.", category=self.category)

    def reserve(self, ctx: Any, store: MemoryStore) -> None:
        from lupaxa.pyscope.engine import active_dedup_key

        token = active_dedup_key(ctx) or ctx.invocation_id
        bucket = _bucket(self, ctx, store, {"owner": "", "done": False, "result": None, "error": None, "waiters": 0, "event": None})
        if not bucket.get("owner"):
            bucket["owner"] = ctx.invocation_id
            bucket["done"] = False
            bucket["event"] = threading.Event()
            bucket["token"] = token

    def finish(self, ctx: Any, store: MemoryStore, *, ok: bool) -> None:
        bucket = _bucket(self, ctx, store, {"owner": "", "done": False, "result": None, "error": None, "waiters": 0, "event": None})
        if bucket.get("owner") != ctx.invocation_id:
            return
        bucket["result"] = ctx.result
        bucket["error"] = ctx.exception
        bucket["done"] = True
        event = bucket.get("event")
        if isinstance(event, threading.Event):
            event.set()
        if not self.retain:
            bucket["owner"] = ""


@dataclass
class Debounce(Policy):
    """Collapse a burst. Trailing execution stays pending until ``flush``; no background worker is started."""

    category: str = "debounce"
    seconds: float | int | str = 0
    mode: str = "trailing"
    max_postponement: float | None = None

    def admit(self, ctx: Any, store: MemoryStore) -> Decision:
        now = ctx.clock.monotonic()
        bucket = _bucket(self, ctx, store, {"started": now, "last": now, "ran": False, "pending": None})
        if bucket.get("started") is None:
            bucket["started"] = now
        interval = parse_duration(self.seconds) or 0.0
        quiet = now - float(bucket.get("last") or now)
        postponed = now - float(bucket.get("started") or now)
        bucket["last"] = now
        bucket["pending"] = (ctx.args, ctx.kwargs)
        forced = self.max_postponement is not None and postponed >= self.max_postponement
        if self.mode in {"leading", "both"} and not bucket.get("ran"):
            bucket["ran"] = True
            return Decision("allow", _label(self), category=self.category)
        if self.mode == "leading":
            if quiet >= interval or forced:
                bucket["started"] = now
                return Decision("allow", _label(self), category=self.category)
            return Decision("skip", _label(self), "Superseded by the leading call.", category=self.category)
        if forced or bucket.pop("flush", False):
            bucket["started"] = now
            bucket["ran"] = False
            return Decision("allow", _label(self), category=self.category)
        return Decision("defer", _label(self), "Trailing debounce is waiting for flush or a scheduler.", category=self.category)


@dataclass
class Throttle(Policy):
    """At most one leading execution per interval. This is not a rate limit and not a cooldown."""

    category: str = "throttle"
    seconds: float | int | str = 0
    trailing: bool = False

    def admit(self, ctx: Any, store: MemoryStore) -> Decision:
        now = ctx.clock.monotonic()
        interval = parse_duration(self.seconds) or 0.0
        bucket = _bucket(self, ctx, store, {"until": 0.0, "pending": None})
        bucket["pending"] = (ctx.args, ctx.kwargs)
        if now + 1e-9 < float(bucket["until"]):
            return Decision("skip", _label(self), "Throttled until the interval ends.", category=self.category)
        bucket["until"] = now + interval
        return Decision("allow", _label(self), category=self.category)


@dataclass
class Condition(Policy):
    """Run only when a predicate is true. False is not an application error. A raised predicate is."""

    category: str = "condition"
    predicate: Callable[..., bool] | None = None
    on_limit: str = "skip"

    def admit(self, ctx: Any, store: MemoryStore) -> Decision:
        if self.predicate is None:
            return Decision("allow", _label(self), category=self.category)
        try:
            allowed = bool(_call_user(self.predicate, ctx))
        except Exception as exc:
            from lupaxa.pyscope.errors import ConditionError

            raise ConditionError("Condition evaluation failed.") from exc
        if allowed:
            return Decision("allow", _label(self), category=self.category)
        return limited(self, "Condition was not satisfied.")


@dataclass
class ExecutionWindow(Policy):
    """Admit only inside a window. An opening window does not start the operation by itself.

    ``dates`` are ``YYYY-MM-DD``. ``start_date`` and ``end_date`` are inclusive civil dates.
    ``month_days`` are calendar days of the month. ``windows`` replaces the single ``start``/``end``
    pair when it is non-empty. ``exclude_dates`` and ``exclude_windows`` remove time that would
    otherwise be open. The instant comes from the clock, so a nonexistent local time is not invented.
    Ambiguous local times keep the fold of that timestamp.
    """

    category: str = "window"
    start: str = "00:00"
    end: str = "23:59"
    days: tuple[str, ...] = _DAYS
    timezone: str = "UTC"
    inclusive_end: bool = False
    dates: tuple[str, ...] = ()
    start_date: str = ""
    end_date: str = ""
    month_days: tuple[int, ...] = ()
    windows: tuple[tuple[str, str], ...] = ()
    exclude_dates: tuple[str, ...] = ()
    exclude_windows: tuple[tuple[str, str], ...] = ()

    def admit(self, ctx: Any, store: MemoryStore) -> Decision:
        moment = datetime.fromtimestamp(ctx.clock.wall(), ZoneInfo(self.timezone))
        day = moment.date().isoformat()
        if self.exclude_dates and day in set(self.exclude_dates):
            return limited(self, "This date is excluded.")
        if self.dates and day not in set(self.dates):
            return limited(self, "This date is not in the permitted dates.")
        if self.start_date and day < self.start_date:
            return limited(self, "This date is before the permitted range.")
        if self.end_date and day > self.end_date:
            return limited(self, "This date is after the permitted range.")
        if self.month_days and moment.day not in set(self.month_days):
            return limited(self, "This day of the month is not permitted.")
        if moment.strftime("%a").lower()[:3] not in set(self.days):
            return limited(self, "Outside the permitted days.")
        current = moment.hour * 60 + moment.minute
        if any(_clock_open(current, begin, finish, inclusive_end=self.inclusive_end) for begin, finish in self.exclude_windows):
            return limited(self, "Inside an excluded period.")
        spans = self.windows or ((self.start, self.end),)
        if any(_clock_open(current, begin, finish, inclusive_end=self.inclusive_end) for begin, finish in spans):
            return Decision("allow", _label(self), category=self.category)
        return limited(self, "Outside the execution window.")


@dataclass
class Timeout(Policy):
    """Limit how long the caller waits. A synchronous function in this process is not killed.

    ``mode="subprocess"`` runs an importable function in a child process and can terminate that child.
    The child does not share this process's objects.
    """

    category: str = "timeout"
    seconds: float | int | str = 1
    mode: str = "post-execution"

    def admit(self, ctx: Any, store: MemoryStore) -> Decision:
        return Decision("allow", _label(self), category=self.category)


@dataclass
class Deadline(Policy):
    """Bound the whole invocation. A child cannot extend a parent deadline."""

    category: str = "deadline"
    seconds: float | int | str | None = None
    at: float | None = None

    def admit(self, ctx: Any, store: MemoryStore) -> Decision:
        if ctx.deadline is not None and ctx.clock.monotonic() > ctx.deadline:
            return limited(self, "Deadline already passed.")
        return Decision("allow", _label(self), category=self.category)


@dataclass
class Fallback(Policy):
    """Alternative behaviour. Fallback success does not mark the primary call successful."""

    category: str = "fallback"
    handler: Callable[..., Any] | None = None
    value: Any = None
    triggers: tuple[str, ...] = ("rejection",)
    maximum_depth: int = 8

    def admit(self, ctx: Any, store: MemoryStore) -> Decision:
        return Decision("allow", _label(self), category=self.category)


@dataclass
class Budget(Policy):
    """An application-defined allowance. A memory unit here is not an operating-system limit."""

    category: str = "budget"
    shared: bool = True
    capacity: float = 1
    cost: Callable[..., float] | int | float = 1
    overrun: str = "violation"

    def admit(self, ctx: Any, store: MemoryStore) -> Decision:
        amount = _cost(self.cost, ctx, default=1.0)
        bucket = _bucket(self, ctx, store, {"used": 0.0, "reserved": 0.0})
        available = self.capacity - float(bucket["used"]) - float(bucket["reserved"])
        if amount > available:
            return limited(self, "Budget exhausted.", limit=self.capacity, current=available)
        return Decision("allow", _label(self), category=self.category)

    def reserve(self, ctx: Any, store: MemoryStore) -> None:
        amount = _cost(self.cost, ctx, default=1.0)
        bucket = _bucket(self, ctx, store, {"used": 0.0, "reserved": 0.0})
        bucket["reserved"] = float(bucket["reserved"]) + amount
        store.remember(ctx.invocation_id, lambda: bucket.__setitem__("reserved", max(0.0, float(bucket["reserved"]) - amount)))
        ctx.metadata.setdefault("budget_reserved", {})[self.resource_id] = amount

    def finish(self, ctx: Any, store: MemoryStore, *, ok: bool) -> None:
        reserved = float(ctx.metadata.get("budget_reserved", {}).get(self.resource_id, _cost(self.cost, ctx, default=1.0)))
        actual = float(ctx.metadata.get("budget_actual", {}).get(self.resource_id, reserved))
        bucket = _bucket(self, ctx, store, {"used": 0.0, "reserved": 0.0})
        bucket["reserved"] = max(0.0, float(bucket["reserved"]) - reserved)
        extra = actual - reserved
        if extra > 0 and self.overrun == "violation":
            from lupaxa.pyscope.errors import BudgetOverrun

            raise BudgetOverrun("Actual cost exceeded the reservation.")
        if extra > 0 and self.overrun == "consume":
            available = self.capacity - float(bucket["used"])
            if extra > available and self.overrun == "consume":
                from lupaxa.pyscope.errors import BudgetOverrun

                raise BudgetOverrun("Actual cost exceeded the remaining budget.")
        bucket["used"] = float(bucket["used"]) + actual

    def consume(self, cost: Callable[..., float] | int | float = 1) -> Budget:
        """Return a view that spends ``cost`` against this same budget."""
        return Budget(capacity=self.capacity, cost=cost, name=self.name, shared=True, resource_id=self.resource_id, on_limit=self.on_limit, overrun=self.overrun)


@dataclass
class Priority(Policy):
    """Order pending work. Priority does not bypass quotas, rate limits, or other admission rules."""

    category: str = "priority"
    value: int | Callable[..., int] = 0

    def admit(self, ctx: Any, store: MemoryStore) -> Decision:
        ctx.metadata["priority"] = int(_value(self.value, ctx))
        return Decision("allow", _label(self), category=self.category)


@dataclass
class ExecutionQueue(Policy):
    """Local queue of callers waiting for a slot. No background dispatcher is started.

    Evaluation priority defaults to -1 so a ``Priority`` policy can record the rank first.
    ``limit`` is how many calls may run at once. ``max_length`` is how many may wait.
    Strategies are ``fifo``, ``lifo``, ``priority``, ``deadline``, ``round-robin``, and ``weighted``.
    Overflow is ``reject``, ``reject-oldest``, ``reject-lowest``, ``wait``, ``fallback``, or ``replace``.
    """

    category: str = "queue"
    shared: bool = True
    priority: int = -1
    strategy: str = "fifo"
    limit: int = 1
    max_length: int | None = None
    max_wait: float | None = None
    overflow: str = "reject"
    weight: int | Callable[..., int] = 1

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.limit < 1:
            raise DefinitionError("Queue limit must be at least 1.")
        if self.strategy not in {"fifo", "lifo", "priority", "deadline", "round-robin", "weighted"}:
            raise DefinitionError(f"Unknown queue strategy {self.strategy!r}.")
        if self.overflow not in {"reject", "reject-oldest", "reject-lowest", "wait", "fallback", "replace"}:
            raise DefinitionError(f"Unknown queue overflow {self.overflow!r}.")

    def admit(self, ctx: Any, store: MemoryStore) -> Decision:
        bucket = _bucket(self, ctx, store, {"active": 0, "pending": [], "seq": 0, "epoch": 0, "cursor": 0, "served": {}})
        _ensure_queue(bucket)
        if ctx.metadata.get("observe"):
            if int(bucket["active"]) < self.limit and not bucket["pending"]:
                return Decision("allow", _label(self), category=self.category)
            return Decision("queue", _label(self), "Waiting for queue capacity.", category=self.category)
        now = ctx.clock.monotonic()
        _expire_queue(bucket, now, self.max_wait)
        if ctx.invocation_id in bucket["rejected"]:
            bucket["rejected"].remove(ctx.invocation_id)
            return limited(self, "Removed from the queue to make room.")
        if ctx.invocation_id in bucket["expired"]:
            bucket["expired"].remove(ctx.invocation_id)
            return Decision("reject", _label(self), "Queue wait expired.", category="queue-expired")
        pending = bucket["pending"]
        existing = next((item for item in pending if item["id"] == ctx.invocation_id), None)
        chosen = _choose_pending(self.strategy, pending, cursor=int(bucket["cursor"]), served=bucket["served"])
        active = int(bucket["active"])
        holders = bucket["holders"]
        if threading.get_ident() in holders and active >= self.limit and existing is None:
            return Decision("reject", _label(self), "Waiting on this queue from the thread that holds it would deadlock.")
        if active < self.limit and (existing is chosen or (existing is None and not pending)):
            if existing is not None:
                pending.remove(existing)
                _note_service(self.strategy, bucket, existing)
            return Decision("allow", _label(self), category=self.category)
        if existing is None:
            if self.max_length is not None and len(pending) >= self.max_length:
                return _overflow(self, bucket, ctx, now)
            _append_waiter(self, bucket, ctx, now)
            existing = pending[-1]
        remaining = None if self.max_wait is None else max(0.0, self.max_wait - (now - float(existing["arrived"])))
        return Decision("queue", _label(self), "Waiting for queue capacity.", category=self.category, wait=remaining, gate=_QueueGate(bucket))

    def reserve(self, ctx: Any, store: MemoryStore) -> None:
        bucket = _bucket(self, ctx, store, {"active": 0, "pending": [], "holders": []})
        bucket["active"] = int(bucket.get("active", 0)) + 1
        holders = bucket.setdefault("holders", [])
        ident = threading.get_ident()
        if isinstance(holders, list):
            holders.append(ident)

        def undo() -> None:
            bucket["active"] = max(0, int(bucket.get("active", 0)) - 1)
            if isinstance(holders, list) and ident in holders:
                holders.remove(ident)
            _wake_queue(bucket)

        store.remember(ctx.invocation_id, undo)

    def pending_count(self) -> int:
        """How many callers are waiting. This does not admit anyone."""
        from lupaxa.pyscope.engine import _store

        store = _store()
        with store.lock():
            scope = "shared" if self.shared else ""
            bucket = store.peek(self.state_key("", scope))
            if not isinstance(bucket, dict):
                return 0
            pending = bucket.get("pending")
            return len(pending) if isinstance(pending, list) else 0

    def finish(self, ctx: Any, store: MemoryStore, *, ok: bool) -> None:
        bucket = _bucket(self, ctx, store, {"active": 0, "pending": [], "holders": []})
        bucket["active"] = max(0, int(bucket.get("active", 0)) - 1)
        holders = bucket.get("holders")
        ident = threading.get_ident()
        if isinstance(holders, list) and ident in holders:
            holders.remove(ident)
        _wake_queue(bucket)


@dataclass
class CancellationPolicy(Policy):
    """Record that cancellation is cooperative unless a supported async task is cancelled."""

    category: str = "cancellation"

    def admit(self, ctx: Any, store: MemoryStore) -> Decision:
        token = ctx.metadata.get("cancellation")
        if token is not None and getattr(token, "cancelled", False):
            return Decision("reject", _label(self), "Cancelled before execution.", category=self.category)
        return Decision("allow", _label(self), category=self.category)


class CancellationToken:
    """Cooperative cancellation. ``raise_if_cancelled`` is how synchronous code notices."""

    def __init__(self) -> None:
        self.cancelled = False
        self.reason = ""
        self.requested_at: float | None = None
        self._callbacks: list[Callable[[], None]] = []
        self._lock = threading.Lock()

    def cancel(self, reason: str = "") -> None:
        """Request cancellation. Repeated calls are safe."""
        with self._lock:
            self.cancelled = True
            self.reason = reason or self.reason
            callbacks = list(self._callbacks)
        for callback in callbacks:
            callback()

    def raise_if_cancelled(self) -> None:
        """Raise ``Cancelled`` when cancellation was requested."""
        if self.cancelled:
            from lupaxa.pyscope.errors import Cancelled

            raise Cancelled(self.reason or "Cancelled.")

    def on_cancel(self, callback: Callable[[], None]) -> None:
        """Register a callback. It runs outside the token lock."""
        with self._lock:
            self._callbacks.append(callback)
            already = self.cancelled
        if already:
            callback()


def rate_limit(calls: int = 1, period: float | int | str = 1, **options: Any) -> RateLimit:
    """Build a rate limit. ``calls`` and ``period`` select a fixed window unless ``algorithm`` is set."""
    return RateLimit(calls=calls, period=period, **options)


def quota(max_calls: int = 1, **options: Any) -> Quota:
    """Build a quota. The same object shared across callables shares its counters."""
    return Quota(max_calls=max_calls, **options)


def cooldown(seconds: float | int | str = 0, **options: Any) -> Cooldown:
    """Build a cooldown."""
    return Cooldown(seconds=seconds, **options)


def concurrency(limit: int = 1, **options: Any) -> Concurrency:
    """Build a concurrency limit."""
    return Concurrency(limit=limit, **options)


def retry(*args: Any, **options: Any) -> Retry:
    """Build a retry policy. Pass ``attempts`` or ``retries``, not an ambiguous extra positional."""
    if args:
        options.setdefault("attempts", args[0])
    return Retry(**options)


def circuit_breaker(**options: Any) -> CircuitBreaker:
    """Build a circuit breaker. Reusing the object shares the circuit."""
    return CircuitBreaker(**options)


def deduplicate(key: Callable[..., Any] | None = None, **options: Any) -> Deduplicate:
    """Build a deduplication policy for in-flight calls."""
    return Deduplicate(key=key, **options)


def debounce(seconds: float | int | str = 0, **options: Any) -> Debounce:
    """Build a debounce policy."""
    return Debounce(seconds=seconds, **options)


def throttle(seconds: float | int | str = 0, **options: Any) -> Throttle:
    """Build a throttle. Leading calls are spaced. This is not a rate limit."""
    return Throttle(seconds=seconds, **options)


def execute_if(predicate: Callable[..., bool], **options: Any) -> Condition:
    """Run only when ``predicate`` is true."""
    return Condition(predicate=predicate, **options)


def execution_window(**options: Any) -> ExecutionWindow:
    """Build an execution window. It does not schedule work when the window opens."""
    for name in ("days", "dates", "month_days", "exclude_dates"):
        value = options.get(name)
        if isinstance(value, list):
            options[name] = tuple(value)
    for name in ("windows", "exclude_windows"):
        value = options.get(name)
        if isinstance(value, list):
            options[name] = tuple(tuple(item) for item in value)
    return ExecutionWindow(**options)


def timeout(seconds: float | int | str = 1, **options: Any) -> Timeout:
    """Build a timeout. Synchronous code is not killed."""
    return Timeout(seconds=seconds, **options)


def deadline(seconds: float | int | str | None = None, **options: Any) -> Deadline:
    """Build an invocation deadline."""
    return Deadline(seconds=seconds, **options)


def fallback(handler: Callable[..., Any] | None = None, **options: Any) -> Fallback:
    """Build a fallback."""
    return Fallback(handler=handler, **options)


def priority(value: int | Callable[..., int] = 0, **options: Any) -> Priority:
    """Build a priority. It only affects queue order."""
    return Priority(value=value, **options)


def execution(**options: Any) -> Policy:
    """Combine shorthand limits into one policy."""
    children: list[Policy] = []
    if "profile" in options:
        children.append(ProfileRef(options.pop("profile")))
    mapping = {
        "cooldown": lambda value: Cooldown(seconds=value),
        "concurrent": lambda value: Concurrency(limit=value),
        "retries": lambda value: Retry(retries=value),
        "timeout": lambda value: Timeout(seconds=value),
        "quota": lambda value: value if isinstance(value, Quota) else Quota(max_calls=value),
        "rate_limit": lambda value: value if isinstance(value, RateLimit) else RateLimit(calls=value),
    }
    for name, builder in mapping.items():
        if name in options:
            children.append(builder(options.pop(name)))
    if options:
        raise DefinitionError(f"Unknown execution options: {', '.join(sorted(options))}.")
    return Policy(category="group", children=tuple(children))


@dataclass
class ProfileRef(Policy):
    """A named profile resolved when the invocation starts."""

    category: str = "group"
    profile_name: str = ""

    def __init__(self, profile_name: str) -> None:
        super().__init__(category="group", name=profile_name)
        self.profile_name = profile_name


def _duration(value: float | int | str | Callable[..., float], ctx: Any) -> float:
    if callable(value):
        return float(_call_user(value, ctx))
    return parse_duration(value) or 0.0


def _value(value: Any, ctx: Any) -> Any:
    if callable(value):
        return _call_user(value, ctx)
    return value


def _cost(cost: Callable[..., float] | int | float | None, ctx: Any, *, default: float) -> float:
    if cost is None:
        return default
    if isinstance(cost, bool):
        raise CostError("Cost must be a number or a callable.")
    if isinstance(cost, (int, float)):
        return float(cost)
    if not callable(cost):
        raise CostError("Cost must be a number or a callable.")
    try:
        result = _call_user(cost, ctx)
    except Exception as exc:
        raise CostError("Cost function failed.") from exc
    try:
        return float(result)
    except (TypeError, ValueError) as exc:
        raise CostError("Cost function did not return a number.") from exc


def _call_user(func: Callable[..., Any], ctx: Any) -> Any:
    import inspect

    try:
        signature = inspect.signature(func)
    except (TypeError, ValueError):
        values = [item for name, item in ctx.arguments.items() if name not in {"self", "cls"}]
        if len(values) == 1:
            return func(values[0])
        return func(ctx)
    positional: list[Any] = []
    keywords: dict[str, Any] = {}
    for parameter in signature.parameters.values():
        if parameter.kind in {parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD}:
            continue
        if parameter.name in ctx.arguments:
            if parameter.kind == parameter.POSITIONAL_ONLY:
                positional.append(ctx.arguments[parameter.name])
            else:
                keywords[parameter.name] = ctx.arguments[parameter.name]
        elif parameter.name == "context":
            keywords["context"] = ctx
        elif parameter.default is inspect.Parameter.empty:
            raise CostError(f"Cannot bind {parameter.name!r} for this callable.")
    if any(parameter.kind == parameter.VAR_KEYWORD for parameter in signature.parameters.values()):
        return func(*positional, **ctx.arguments)
    return func(*positional, **keywords)


def _calendar_bounds(wall: float, kind: str, timezone: str) -> tuple[float, float]:
    zone = ZoneInfo(timezone)
    moment = datetime.fromtimestamp(wall, zone)
    if kind == "year":
        start = moment.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
        end = start.replace(year=start.year + 1)
    else:
        start = moment.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        end = start.replace(year=start.year + 1, month=1) if start.month == 12 else start.replace(month=start.month + 1)
    return start.timestamp(), end.timestamp()


def _minutes(text: str) -> int:
    hour, minute = text.split(":")
    return int(hour) * 60 + int(minute)


def _clock_open(current: int, start: str, end: str, *, inclusive_end: bool) -> bool:
    begin = _minutes(start)
    finish = _minutes(end)
    if begin <= finish:
        return begin <= current and (current <= finish if inclusive_end else current < finish)
    return current >= begin or (current <= finish if inclusive_end else current < finish)


class _QueueGate:
    """Wait until the queue epoch changes. The wait happens outside the store lock."""

    def __init__(self, bucket: dict[str, Any]) -> None:
        self._bucket = bucket
        self._seen = int(bucket.get("epoch", 0))

    def wait(self, timeout: float | None = None) -> bool:
        """Block until ``wake`` or ``timeout`` seconds. ``None`` waits until a wake."""
        condition = self._bucket["condition"]
        with condition:
            if int(self._bucket.get("epoch", 0)) != self._seen:
                return True
            return bool(condition.wait(timeout))


def _ensure_queue(bucket: dict[str, Any]) -> None:
    bucket.setdefault("pending", [])
    bucket.setdefault("holders", [])
    bucket.setdefault("expired", [])
    bucket.setdefault("rejected", [])
    bucket.setdefault("served", {})
    bucket.setdefault("seq", 0)
    bucket.setdefault("epoch", 0)
    bucket.setdefault("cursor", 0)
    bucket.setdefault("active", 0)
    if not isinstance(bucket.get("condition"), threading.Condition):
        bucket["condition"] = threading.Condition()


def _expire_queue(bucket: dict[str, Any], now: float, max_wait: float | None) -> None:
    if max_wait is None:
        return
    pending = bucket["pending"]
    kept = []
    for item in pending:
        if now - float(item["arrived"]) > max_wait:
            bucket["expired"].append(item["id"])
        else:
            kept.append(item)
    if len(kept) != len(pending):
        bucket["pending"] = kept
        _wake_queue(bucket)


def _wake_queue(bucket: dict[str, Any]) -> None:
    condition = bucket.get("condition")
    if not isinstance(condition, threading.Condition):
        bucket["epoch"] = int(bucket.get("epoch", 0)) + 1
        return
    with condition:
        bucket["epoch"] = int(bucket.get("epoch", 0)) + 1
        condition.notify_all()


def _append_waiter(policy: ExecutionQueue, bucket: dict[str, Any], ctx: Any, now: float) -> None:
    weight = int(_value(policy.weight, ctx))
    bucket["seq"] = int(bucket["seq"]) + 1
    bucket["pending"].append(
        {
            "id": ctx.invocation_id,
            "seq": bucket["seq"],
            "priority": int(ctx.metadata.get("priority", 0)),
            "deadline": ctx.deadline,
            "arrived": now,
            "scope": ctx.scope_key or ctx.operation,
            "weight": max(weight, 1),
        }
    )


def _overflow(policy: ExecutionQueue, bucket: dict[str, Any], ctx: Any, now: float) -> Decision:
    pending = bucket["pending"]
    if policy.overflow == "fallback":
        return Decision("fallback", _label(policy), "Queue is full.", category=policy.category)
    if policy.overflow == "wait":
        return Decision("wait", _label(policy), "Queue is full.", category=policy.category, wait=policy.max_wait, gate=_QueueGate(bucket))
    if policy.overflow == "reject-oldest" and pending:
        _drop_pending(bucket, pending[0])
        _append_waiter(policy, bucket, ctx, now)
        return Decision("queue", _label(policy), "Waiting for queue capacity.", category=policy.category, wait=policy.max_wait, gate=_QueueGate(bucket))
    if policy.overflow == "reject-lowest" and pending:
        lowest = min(pending, key=lambda item: (int(item["priority"]), int(item["seq"])))
        _drop_pending(bucket, lowest)
        _append_waiter(policy, bucket, ctx, now)
        return Decision("queue", _label(policy), "Waiting for queue capacity.", category=policy.category, wait=policy.max_wait, gate=_QueueGate(bucket))
    if policy.overflow == "replace" and pending:
        scope = ctx.scope_key or ctx.operation
        match = next((item for item in pending if item["scope"] == scope), None)
        if match is not None:
            _drop_pending(bucket, match)
            _append_waiter(policy, bucket, ctx, now)
            return Decision("queue", _label(policy), "Waiting for queue capacity.", category=policy.category, wait=policy.max_wait, gate=_QueueGate(bucket))
    return limited(policy, "Queue is full.", limit=policy.max_length, current=len(pending))


def _drop_pending(bucket: dict[str, Any], item: dict[str, Any]) -> None:
    bucket["pending"] = [other for other in bucket["pending"] if other["id"] != item["id"]]
    bucket["rejected"].append(item["id"])
    _wake_queue(bucket)


def _note_service(strategy: str, bucket: dict[str, Any], item: dict[str, Any]) -> None:
    if strategy == "round-robin":
        bucket["cursor"] = int(bucket.get("cursor", 0)) + 1
    if strategy == "weighted":
        served = bucket.setdefault("served", {})
        scope = str(item.get("scope", ""))
        served[scope] = int(served.get(scope, 0)) + 1


def _choose_pending(strategy: str, pending: list[dict[str, Any]], *, cursor: int = 0, served: dict[str, int] | None = None) -> dict[str, Any] | None:
    """Pick the next waiter. Equal keys fall back to arrival sequence so the order is stable."""
    if not pending:
        return None
    if strategy == "lifo":
        return pending[-1]
    if strategy == "priority":
        return max(pending, key=lambda item: (int(item["priority"]), -int(item["seq"])))
    if strategy == "deadline":
        return min(pending, key=_deadline_key)
    if strategy == "round-robin":
        scopes: list[str] = []
        for item in pending:
            scope = str(item["scope"])
            if scope not in scopes:
                scopes.append(scope)
        chosen = scopes[cursor % len(scopes)]
        return next(item for item in pending if item["scope"] == chosen)
    if strategy == "weighted":
        counts = served or {}
        return min(pending, key=lambda item: (int(counts.get(str(item["scope"]), 0)) / max(int(item["weight"]), 1), int(item["seq"])))
    return min(pending, key=lambda item: int(item["seq"]))


def _deadline_key(item: dict[str, Any]) -> tuple[bool, float, int]:
    deadline = item["deadline"]
    missing = deadline is None
    moment = 0.0 if missing else float(deadline)
    return (missing, moment, int(item["seq"]))


def _lineage(ctx: Any) -> set[str]:
    found = {ctx.invocation_id}
    if ctx.parent_id:
        found.add(ctx.parent_id)
    return found
