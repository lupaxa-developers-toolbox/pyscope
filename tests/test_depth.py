"""Thicker policy behaviour: queues, calendars, restore, statistics, async generators, subprocess."""

from __future__ import annotations

import asyncio
import contextvars
import json
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from lupaxa.pyscope import (
    AdmissionRejected,
    CooldownActive,
    ExecutionQueue,
    Priority,
    QuotaExhausted,
    TimeoutExceeded,
    configure,
    cooldown,
    execution_window,
    export_state,
    isolated_state,
    quota,
    reset_state,
    reset_statistics,
    restore_state,
    statistics,
    timeout,
    virtual_time,
)
from lupaxa.pyscope.cli import main
from lupaxa.pyscope.errors import QueueExpired, QueueOverflow
from lupaxa.pyscope.policies import _choose_pending
from lupaxa.pyscope.stats import summarise
from lupaxa.pyscope.subprocess_target import pause


def _thread(target: Callable[..., object], *args: object) -> threading.Thread:
    """Start a thread that keeps the caller's policy store."""
    context = contextvars.copy_context()
    thread = threading.Thread(target=context.run, args=(target, *args))
    thread.start()
    return thread


def test_percentiles_cover_the_retained_samples() -> None:
    summary = summarise([1, 2, 3, 4], dropped=2)
    assert summary["count"] == 4
    assert summary["minimum"] == 1
    assert summary["maximum"] == 4
    assert summary["p50"] == 3
    assert summary["approximate"] is True
    histogram = summary["histogram"]
    assert isinstance(histogram, list)
    assert sum(int(bucket["count"]) for bucket in histogram) == 4


def test_statistics_record_attempt_samples() -> None:
    configure(statistics=True)
    reset_statistics()
    try:
        with isolated_state():

            @quota(max_calls=2, period=60)
            def once() -> int:
                return 1

            assert once() == 1
        snap = statistics()
        assert snap["completed"] == 1
        samples = snap["samples"]
        assert isinstance(samples, dict)
        attempt = samples["attempt"]
        assert isinstance(attempt, dict)
        assert attempt["count"] == 1
        assert "p95" in attempt
        assert "histogram" in attempt
    finally:
        reset_statistics()
        configure(statistics=False)


def test_async_generator_is_one_admission() -> None:
    with isolated_state():

        @quota(max_calls=1, kind="lifetime")
        async def numbers():
            yield 1
            yield 2

        async def collect() -> list[int]:
            return [item async for item in numbers()]

        assert asyncio.run(collect()) == [1, 2]

        async def again() -> list[int]:
            return [item async for item in numbers()]

        with pytest.raises(QuotaExhausted):
            asyncio.run(again())


def test_queue_allows_one_runner() -> None:
    with isolated_state():
        gate = ExecutionQueue(limit=1)
        active = 0
        peak = 0
        lock = threading.Lock()

        @gate
        def work() -> None:
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.05)
            with lock:
                active -= 1

        threads = [_thread(work) for _ in range(4)]
        for thread in threads:
            thread.join(timeout=2)
            assert not thread.is_alive()
        assert peak == 1


def test_priority_queue_runs_the_higher_rank_first() -> None:
    with isolated_state():
        gate = ExecutionQueue(limit=1, strategy="priority")
        policy = gate & Priority(value=lambda rank: rank)
        started = threading.Event()
        release = threading.Event()
        order: list[int] = []

        @policy
        def work(rank: int, hold: bool) -> None:
            order.append(rank)
            if hold:
                started.set()
                assert release.wait(timeout=2)

        holder = _thread(work, 0, True)
        assert started.wait(timeout=2)
        low = _thread(work, 1, False)
        high = _thread(work, 9, False)
        deadline = time.monotonic() + 2
        while gate.pending_count() < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert gate.pending_count() == 2
        release.set()
        holder.join(timeout=2)
        low.join(timeout=2)
        high.join(timeout=2)
        assert order == [0, 9, 1]


def test_queue_overflow_rejects_the_new_caller() -> None:
    with isolated_state():
        gate = ExecutionQueue(limit=1, max_length=1)
        started = threading.Event()
        release = threading.Event()

        @gate
        def work(hold: bool) -> str:
            if hold:
                started.set()
                assert release.wait(timeout=2)
            return "ok"

        holder = _thread(work, True)
        assert started.wait(timeout=2)
        waiter = _thread(work, False)
        deadline = time.monotonic() + 2
        while gate.pending_count() < 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        with pytest.raises(QueueOverflow):
            work(False)
        release.set()
        holder.join(timeout=2)
        waiter.join(timeout=2)


def test_reentering_a_full_queue_does_not_deadlock() -> None:
    with isolated_state():
        gate = ExecutionQueue(limit=1)

        @gate
        def recurse(level: int) -> int:
            if level == 0:
                return 0
            return recurse(level - 1)

        with pytest.raises(AdmissionRejected):
            recurse(1)


def test_queue_wait_can_expire() -> None:
    with isolated_state():
        gate = ExecutionQueue(limit=1, max_wait=0.2)
        started = threading.Event()
        release = threading.Event()
        errors: list[BaseException] = []

        @gate
        def work(hold: bool) -> None:
            if hold:
                started.set()
                assert release.wait(timeout=2)

        holder = _thread(work, True)
        assert started.wait(timeout=2)

        def waiting() -> None:
            try:
                work(False)
            except BaseException as exc:
                errors.append(exc)

        waiter = _thread(waiting)
        waiter.join(timeout=2)
        release.set()
        holder.join(timeout=2)
        assert errors and isinstance(errors[0], QueueExpired)


def test_choose_pending_is_stable() -> None:
    rows = [
        {"seq": 1, "priority": 1, "deadline": 50.0, "scope": "a", "weight": 1},
        {"seq": 2, "priority": 5, "deadline": 10.0, "scope": "b", "weight": 1},
    ]
    assert _choose_pending("fifo", rows) == rows[0]
    assert _choose_pending("priority", rows) == rows[1]
    assert _choose_pending("deadline", rows) == rows[1]
    assert _choose_pending("lifo", rows) == rows[1]


def test_calendar_window_uses_dates_and_month_days() -> None:
    with isolated_state(), virtual_time() as clock:

        @execution_window(dates=("1970-01-02",), start="00:00", end="23:59")
        def on_the_second() -> str:
            return "open"

        with pytest.raises(AdmissionRejected):
            on_the_second()
        clock.advance(seconds=86400)
        assert on_the_second() == "open"

        @execution_window(month_days=(2,), start="00:00", end="23:59")
        def month_day() -> str:
            return "day"

        assert month_day() == "day"

        @execution_window(exclude_dates=("1970-01-02",), start="00:00", end="23:59")
        def excluded() -> str:
            return "no"

        with pytest.raises(AdmissionRejected):
            excluded()

        @execution_window(windows=(("01:00", "02:00"), ("10:00", "11:00")), days=("thu", "fri"))
        def office() -> str:
            return "office"

        with pytest.raises(AdmissionRejected):
            office()
        clock.advance(seconds=3600)
        assert office() == "office"


def test_restore_keeps_a_cooldown_on_the_same_clock() -> None:
    with isolated_state(), virtual_time() as clock:

        @cooldown(seconds=30)
        def refresh() -> str:
            return "ok"

        assert refresh() == "ok"
        snapshot = export_state()
        reset_state()
        clock.advance(seconds=10)
        report = restore_state(snapshot)
        assert report["restored"] == 1
        with pytest.raises(CooldownActive):
            refresh()
        clock.advance(seconds=20)
        assert refresh() == "ok"


def test_restore_drops_timers_when_the_clock_restarts() -> None:
    with isolated_state(), virtual_time() as clock:

        @cooldown(seconds=30)
        def refresh() -> str:
            return "ok"

        refresh()
        clock.advance(seconds=5)
        snapshot = export_state()
    with isolated_state(), virtual_time():
        report = restore_state(snapshot)
        assert report["clock_restart"] is True
        dropped = report["timers_dropped"]
        assert isinstance(dropped, int) and dropped >= 1


def test_subprocess_timeout_terminates_the_child() -> None:
    with isolated_state():
        limited = timeout(seconds=0.3, mode="subprocess")(pause)
        with pytest.raises(TimeoutExceeded) as caught:
            limited(2)
    assert caught.value.report["subprocess"] is True
    assert caught.value.report["underlying execution terminated"] is True
    assert timeout(seconds=2, mode="subprocess")(pause)(0) == "done"


def test_simulate_loads_the_policy_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "policies.json"
    path.write_text(json.dumps({"policies": {"quota": {"max_calls": 1, "period": 10}}}), encoding="utf-8")
    assert main(["simulate", str(path), "--calls", "5", "--seed", "1"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["admitted"] == 1
    assert report["rejected"] == 4
