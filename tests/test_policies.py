"""Execution policy behaviour."""

from __future__ import annotations

import pytest

from lupaxa.pyscope import (
    AdmissionRejected,
    Budget,
    BudgetExhausted,
    CancellationToken,
    Cancelled,
    CircuitOpen,
    ConcurrencyExhausted,
    ConditionError,
    CooldownActive,
    DedupCycleError,
    QuotaExhausted,
    RateLimited,
    RetryExhausted,
    Skipped,
    Superseded,
    TimeoutExceeded,
    circuit_breaker,
    concurrency,
    cooldown,
    deduplicate,
    enforcement,
    execute_if,
    execution,
    execution_window,
    explain,
    fallback,
    flush,
    isolated_state,
    quota,
    rate_limit,
    register_profile,
    retry,
    throttle,
    timeout,
    virtual_time,
)
from lupaxa.pyscope.policies import Retry


def test_quota_rejects_then_resets_on_the_virtual_clock() -> None:
    with isolated_state(), virtual_time() as clock:

        @quota(max_calls=1, period=60)
        def generate() -> str:
            return "report"

        assert generate() == "report"
        with pytest.raises(QuotaExhausted):
            generate()
        clock.advance(seconds=60)
        assert generate() == "report"


def test_shared_quota_is_one_allowance() -> None:
    with isolated_state():
        allowance = quota(max_calls=1, period=None, kind="lifetime")

        @allowance
        def operation_a() -> str:
            return "a"

        @allowance
        def operation_b() -> str:
            return "b"

        assert operation_a() == "a"
        with pytest.raises(QuotaExhausted):
            operation_b()


def test_rate_limit_token_cost() -> None:
    def record_count(records: list[int]) -> int:
        return len(records)

    with isolated_state(), virtual_time():

        @rate_limit(capacity=3, refill_rate=0, algorithm="token-bucket", initial=3, cost=record_count)
        def process(records: list[int]) -> int:
            return len(records)

        assert process([1, 2]) == 2
        with pytest.raises(RateLimited):
            process([1, 2])


def test_cooldown_blocks_until_virtual_time_moves() -> None:
    with isolated_state(), virtual_time() as clock:

        @cooldown(seconds=30)
        def refresh() -> str:
            return "ok"

        assert refresh() == "ok"
        with pytest.raises(CooldownActive):
            refresh()
        clock.advance(seconds=30)
        assert refresh() == "ok"


def test_concurrency_request_larger_than_the_pool_is_rejected() -> None:
    with isolated_state():

        @concurrency(limit=2, units=3)
        def expensive() -> None:
            return None

        with pytest.raises(ConcurrencyExhausted):
            expensive()


def test_retry_stops_on_keyboard_interrupt_and_exhausts() -> None:
    ctx = type("Ctx", (), {"attempt": 1})()
    policy = Retry(attempts=3)
    assert policy.should_retry(KeyboardInterrupt(), ctx) is False
    calls = {"count": 0}

    with isolated_state(), virtual_time():

        @retry(attempts=2, delay=0)
        def flaky() -> None:
            calls["count"] += 1
            raise RuntimeError("nope")

        with pytest.raises(RetryExhausted):
            flaky()
    assert calls["count"] == 2


def test_circuit_opens_after_consecutive_failures() -> None:
    with isolated_state(), virtual_time():

        @circuit_breaker(failure_threshold=2, recovery_timeout=60)
        def perform() -> None:
            raise RuntimeError("down")

        with pytest.raises(RuntimeError):
            perform()
        with pytest.raises(RuntimeError):
            perform()
        with pytest.raises(CircuitOpen):
            perform()


def test_condition_false_is_not_a_predicate_error() -> None:
    with isolated_state():

        @execute_if(lambda paused: not paused)
        def update(paused: bool) -> str:
            return "ran"

        with pytest.raises(Skipped):
            update(True)
        assert update(False) == "ran"

        def broken(value: int) -> bool:
            raise RuntimeError("boom")

        @execute_if(broken)
        def other(value: int) -> int:
            return value

        with pytest.raises(ConditionError):
            other(1)


def test_window_uses_the_virtual_wall_clock() -> None:
    with isolated_state(), virtual_time():

        @execution_window(start="09:00", end="17:00", days=("thu",))
        def maintain() -> str:
            return "done"

        with pytest.raises(AdmissionRejected):
            maintain()


def test_timeout_reports_a_finished_call_that_was_not_interrupted() -> None:
    with isolated_state(), virtual_time() as clock:

        @timeout(seconds=1, mode="post-execution")
        def calculate() -> str:
            clock.advance(seconds=2)
            return "late"

        with pytest.raises(TimeoutExceeded) as caught:
            calculate()
    assert caught.value.report["underlying execution terminated"] is False
    assert caught.value.report["underlying execution still active"] is False


def test_cancellation_token_is_cooperative() -> None:
    token = CancellationToken()
    token.cancel("stop")
    with pytest.raises(Cancelled):
        token.raise_if_cancelled()


def test_fallback_runs_when_admission_fails() -> None:
    with isolated_state():

        @fallback(handler=lambda: "local", triggers=("rejection", "quota"))
        @quota(max_calls=1, kind="lifetime")
        def load() -> str:
            return "primary"

        assert load() == "primary"
        assert load() == "local"


def test_budget_is_shared_and_rolls_back() -> None:
    with isolated_state():
        budget = Budget(capacity=10)

        @budget.consume(cost=6)
        def operation_a() -> str:
            return "a"

        @budget.consume(cost=6)
        def operation_b() -> str:
            return "b"

        assert operation_a() == "a"
        with pytest.raises(BudgetExhausted):
            operation_b()


def test_disabled_enforcement_does_not_consume_quota() -> None:
    with isolated_state():

        @quota(max_calls=1, kind="lifetime")
        def once() -> int:
            return 1

        with enforcement("disabled"):
            assert once() == 1
            assert once() == 1
        assert once() == 1
        with pytest.raises(QuotaExhausted):
            once()


def test_debounce_trailing_does_not_start_a_worker() -> None:
    with isolated_state(), virtual_time():

        @execution(cooldown=0)
        def _unused() -> None:
            return None

        from lupaxa.pyscope import debounce

        @debounce(seconds=2, mode="trailing")
        def preview() -> str:
            return "built"

        with pytest.raises(Superseded):
            preview()
        assert flush(preview) == "built"


def test_throttle_skips_the_calls_inside_the_interval() -> None:
    with isolated_state(), virtual_time() as clock:
        calls = {"count": 0}

        @throttle(seconds=5)
        def display() -> int:
            calls["count"] += 1
            return calls["count"]

        assert display() == 1
        with pytest.raises(Skipped):
            display()
        clock.advance(seconds=5)
        assert display() == 2


def test_dedup_rejects_reentry() -> None:
    with isolated_state():

        @deduplicate(key=lambda filename: filename)
        def load_file(filename: str) -> str:
            if filename == "loop":
                return load_file(filename)
            return filename

        with pytest.raises(DedupCycleError):
            load_file("loop")


def test_profile_is_resolved_and_kept_for_the_call() -> None:
    with isolated_state():
        register_profile("restricted", quota(max_calls=1, kind="lifetime"))

        @execution(profile="restricted")
        def process() -> str:
            return "ok"

        assert process() == "ok"
        with pytest.raises(QuotaExhausted):
            process()


def test_explanation_names_the_policy() -> None:
    with isolated_state():

        @quota(max_calls=1, kind="lifetime")
        def once() -> int:
            return 1

        once()
        with pytest.raises(QuotaExhausted):
            once()
        report = explain()
    assert report is not None
    assert "quota" in report.text


def test_execution_shorthand() -> None:
    with isolated_state(), virtual_time():

        @execution(cooldown=5, concurrent=1, retries=2)
        def process_records() -> str:
            return "done"

        assert process_records() == "done"
