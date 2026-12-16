<div class="lupaxa-page-card" markdown>

# Failure

Retries are off until a retry policy is attached. Pyscope does not assume the body is safe to repeat.

## Retry

```python
from lupaxa.pyscope import retry

@retry(attempts=5, delay=1, backoff="exponential", exceptions=(TimeoutError, ConnectionError))
def perform():
    ...
```

`attempts` is the total, including the first call. `retries` counts only the extra attempts. `retries=3` means four calls at most. Do not set both to conflicting numbers.

Backoff values: `immediate`, `fixed`, `linear`, `exponential`, `fibonacci`, `random`, `full-jitter`, `equal-jitter`, and `decorrelated`. A retry does not start when the delay would pass the invocation deadline.

`KeyboardInterrupt`, `SystemExit`, `GeneratorExit`, and `CancelledError` are not retried. On exhaustion the default is `RetryExhausted`, with the earlier exceptions attached.

## Circuit Breaker

```python
from lupaxa.pyscope import circuit_breaker

@circuit_breaker(failure_threshold=5, recovery_timeout=60)
def perform():
    ...
```

States are `closed`, `open`, and `half-open`. The open state rejects until `recovery_timeout`. Half-open allows `half_open_max` trials.

Transitions happen under the store lock. The same breaker object can be shared. A fallback success does not clear the primary failure.

## Fallback

```python
from lupaxa.pyscope import fallback, quota

@fallback(handler=load_local, triggers=("rejection", "quota"))
@quota(max_calls=1, kind="lifetime")
def load():
    ...
```

The handler receives the original arguments. Fallback depth is capped. The result is marked as a fallback in the outcome metadata when structured outcomes are requested.

## Deduplication

`deduplicate(key=...)` coordinates in-flight calls with the same key. It is not a cache. Completed results are kept only when `retain=True`.

A call that waits on its own key raises `DedupCycleError`. Cancelling a waiter does not cancel the owner.

`copy` is `reference` (the default, so a mutable result is shared), `shallow`, or `deep`.

</div>
