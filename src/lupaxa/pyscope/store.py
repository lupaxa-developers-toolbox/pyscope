"""In-memory policy state. Process-local. Not shared with other operating-system processes."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any


class MemoryStore:
    """Thread-safe buckets. Reset does not drop a bucket that still holds a reservation."""

    def __init__(self, *, max_scopes: int = 10_000) -> None:
        self._lock = threading.RLock()
        self._buckets: dict[tuple[Any, ...], dict[str, Any]] = {}
        self._undo: dict[str, list[Callable[[], None]]] = {}
        self.max_scopes = max_scopes

    def lock(self) -> threading.RLock:
        """Return the store lock. Callers must not run user code while holding it."""
        return self._lock

    def bucket(self, key: tuple[Any, ...], *, create: dict[str, Any] | None = None) -> dict[str, Any]:
        """Return the mutable bucket for ``key``, creating it from ``create`` when needed."""
        found = self._buckets.get(key)
        if found is None:
            self._evict_if_needed()
            found = dict(create or {})
            self._buckets[key] = found
        return found

    def remember(self, invocation: str, undo: Callable[[], None]) -> None:
        """Record an undo action for this invocation's reservations."""
        self._undo.setdefault(invocation, []).append(undo)

    def rollback(self, invocation: str) -> None:
        """Release reservations for an invocation that failed admission. Consumed costs stay consumed."""
        for undo in reversed(self._undo.pop(invocation, [])):
            undo()

    def commit(self, invocation: str) -> None:
        """Drop undo records after a successful settlement. Does not refund consumption."""
        self._undo.pop(invocation, None)

    def reset(self, key: tuple[Any, ...] | None = None) -> None:
        """Clear idle buckets. Active reservations are left in place."""
        if key is None:
            busy = {item: bucket for item, bucket in self._buckets.items() if _busy(bucket)}
            self._buckets = busy
            return
        bucket = self._buckets.get(key)
        if bucket is not None and not _busy(bucket):
            self._buckets.pop(key, None)

    def export_state(self, *, monotonic: float | None = None) -> dict[str, object]:
        """Export counters and timers. Live threads, events, and callables are omitted."""
        buckets: list[dict[str, object]] = []
        for key, bucket in self._buckets.items():
            values = _plain_mapping(bucket)
            encoded = list(key) if isinstance(key, tuple) else [repr(key)]
            buckets.append({"key": encoded, "values": values})
        return {"format": 2, "exported_monotonic": monotonic, "buckets": buckets}

    def restore_state(self, payload: dict[str, object], *, now: float) -> dict[str, object]:
        """Restore a format-2 snapshot. Active reservations in this process are left alone.

        Timestamps stay absolute on this clock. A monotonic clock that has moved backwards,
        which is what a new process looks like, drops timer fields and keeps plain counters.
        """
        from lupaxa.pyscope.errors import StateError

        raw_buckets = payload.get("buckets")
        if payload.get("format") != 2 or not isinstance(raw_buckets, list):
            raise StateError("Only state format 2 can be restored. Live threads and coroutines are not in the snapshot.")
        exported = payload.get("exported_monotonic")
        if isinstance(exported, bool) or not isinstance(exported, (int, float)):
            raise StateError("The snapshot has no exported_monotonic, so timers cannot be interpreted.")
        restarted = now + 1e-3 < float(exported)
        restored = 0
        timers_dropped = 0
        reservations_dropped = 0
        skipped_busy = 0
        for item in raw_buckets:
            if not isinstance(item, dict):
                raise StateError("A snapshot bucket is not a mapping.")
            raw_key = item.get("key")
            raw_values = item.get("values")
            if not isinstance(raw_key, list) or not isinstance(raw_values, dict):
                raise StateError("A snapshot bucket is missing its key or values.")
            key = tuple(raw_key)
            values = dict(raw_values)
            if _reservation_fields(values):
                _drop_reservations(values)
                reservations_dropped += 1
            if restarted and _drop_timers(values):
                timers_dropped += 1
            current = self._buckets.get(key)
            if current is not None and _busy(current):
                skipped_busy += 1
                continue
            self._buckets[key] = values
            restored += 1
        return {"restored": restored, "timers_dropped": timers_dropped, "reservations_dropped": reservations_dropped, "clock_restart": restarted, "skipped_busy": skipped_busy}

    def peek(self, key: tuple[Any, ...]) -> dict[str, Any] | None:
        """Return a bucket without creating one."""
        return self._buckets.get(key)

    def scopes(self) -> tuple[tuple[Any, ...], ...]:
        """Return the current bucket keys."""
        return tuple(self._buckets)

    def _evict_if_needed(self) -> None:
        if len(self._buckets) < self.max_scopes:
            return
        idle = [key for key, bucket in self._buckets.items() if not _busy(bucket)]
        if not idle:
            from lupaxa.pyscope.errors import ScopeError

            raise ScopeError("Scope capacity is full of active reservations. Refusing to evict them.")
        self._buckets.pop(idle[0], None)


def _busy(bucket: dict[str, Any]) -> bool:
    return bool(bucket.get("reserved") or bucket.get("in_use") or bucket.get("waiters") or bucket.get("active") or bucket.get("pending") or bucket.get("held"))


_SKIP = object()
_TIMER_KEYS = {"until", "next", "updated", "reset", "events"}
_LIVE_KEYS = {"pending", "holders", "items", "waiters", "cond", "space", "event"}


def _plain(value: object) -> object:
    if isinstance(value, (str, int, float, bool, type(None))):
        return value
    if isinstance(value, list):
        cleaned = []
        for item in value:
            plain = _plain(item)
            if plain is _SKIP:
                continue
            cleaned.append(plain)
        return cleaned
    if isinstance(value, dict):
        return _plain_mapping(value)
    return _SKIP


def _plain_mapping(bucket: dict[str, Any]) -> dict[str, object]:
    values: dict[str, object] = {}
    for name, value in bucket.items():
        if name in _LIVE_KEYS:
            continue
        plain = _plain(value)
        if plain is _SKIP:
            continue
        values[name] = plain
    return values


def _reservation_fields(values: dict[str, object]) -> bool:
    reserved = values.get("reserved")
    active = values.get("active")
    return bool(values.get("held") or values.get("in_use") or (isinstance(reserved, (int, float)) and reserved) or (isinstance(active, int) and active))


def _drop_reservations(values: dict[str, object]) -> None:
    values["reserved"] = 0
    values["active"] = 0
    values["held"] = False
    for name in _LIVE_KEYS:
        values.pop(name, None)


def _drop_timers(values: dict[str, object]) -> bool:
    found = False
    for name in list(values):
        if name in _TIMER_KEYS:
            values.pop(name, None)
            found = True
    return found
