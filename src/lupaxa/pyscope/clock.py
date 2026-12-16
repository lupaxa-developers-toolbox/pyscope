"""Clocks for policies. Durations use monotonic time. Calendars use the wall clock."""

from __future__ import annotations

import threading
import time
from typing import Protocol


class Clock(Protocol):
    """Time source used by every time-dependent policy."""

    def monotonic(self) -> float:
        """Return a monotonic timestamp in seconds."""
        raise NotImplementedError

    def wall(self) -> float:
        """Return a POSIX wall timestamp in seconds."""
        raise NotImplementedError

    def sleep(self, seconds: float) -> None:
        """Wait for ``seconds`` on this clock."""
        raise NotImplementedError


class SystemClock:
    """The process clock. ``sleep`` waits in real time."""

    def monotonic(self) -> float:
        """Return ``time.monotonic``."""
        return time.monotonic()

    def wall(self) -> float:
        """Return ``time.time``."""
        return time.time()

    def sleep(self, seconds: float) -> None:
        """Block the caller for a real-time duration."""
        if seconds > 0:
            time.sleep(seconds)


class VirtualClock:
    """A controllable clock for tests and simulation.

    ``sleep`` advances this clock immediately unless ``manual`` is true.
    Manual mode parks on a condition so another thread can call ``advance``.
    The owning thread must not park and advance itself.
    """

    def __init__(self, *, start: float = 0.0, manual: bool = False) -> None:
        self._mono = float(start)
        self._wall = float(start)
        self.manual = manual
        self._cv = threading.Condition()

    def monotonic(self) -> float:
        """Return the virtual monotonic time."""
        with self._cv:
            return self._mono

    def wall(self) -> float:
        """Return the virtual wall time. It moves with ``advance``."""
        with self._cv:
            return self._wall

    def advance(self, *, seconds: float = 0.0) -> None:
        """Move both clocks forward and wake parked waiters."""
        if seconds < 0:
            raise ValueError("Virtual time only moves forward.")
        with self._cv:
            self._mono += seconds
            self._wall += seconds
            self._cv.notify_all()

    def advance_to(self, timestamp: float) -> None:
        """Move the monotonic clock to ``timestamp`` if that is later."""
        with self._cv:
            if timestamp <= self._mono:
                return
            self._wall += timestamp - self._mono
            self._mono = timestamp
            self._cv.notify_all()

    def sleep(self, seconds: float) -> None:
        """Elapse ``seconds`` immediately, or park until ``advance`` when ``manual`` is set."""
        if seconds <= 0:
            return
        if not self.manual:
            self.advance(seconds=seconds)
            return
        with self._cv:
            target = self._mono + seconds
            while self._mono + 1e-9 < target:
                self._cv.wait()


def parse_duration(value: float | int | str | None) -> float | None:
    """Parse seconds or a unit suffix. ``None`` means no period."""
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    text = str(value).strip().lower()
    if not text:
        return None
    units = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0, "w": 604800.0}
    suffix = text[-1]
    if suffix in units and text[:-1]:
        return float(text[:-1]) * units[suffix]
    if text in {"month", "year"}:
        return None
    return float(text)
