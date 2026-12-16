<div class="lupaxa-page-card" markdown>

# Admission

Admission runs before the body. `on_limit` selects `reject`, `wait`, `queue`, `skip`, `defer`, `replace`, `coalesce`, or `fallback`. The default is `reject`.

A limit that does not replenish will not wait forever. A lifetime quota with `on_limit="wait"` is rejected instead.

When several policies refuse, the configured precedence picks one decision and rolls the others back. A successful preview is not a reservation.

`explain()` after the call shows which policies passed, failed, or were rolled back. Estimated availability is not a promise that the next call will be admitted.

## Quotas

```python
from lupaxa.pyscope import quota

allowance = quota(max_calls=1000, period="1h")

@allowance
def operation_a():
    ...

@allowance
def operation_b():
    ...
```

`period` accepts seconds or a suffix: `s`, `m`, `h`, `d`, `w`. `kind="rolling"` keeps a log of the period. `kind="calendar"` uses calendar months or years in `timezone` (default `UTC`).

`accounting` chooses when a count is consumed: `admission`, `start`, `attempt`, `success`, or `failure`. A reservation is held until then so concurrent calls cannot overshoot.

## Rate Limits

`rate_limit(calls=10, period=60)` is a fixed window. Other `algorithm` values:

| Algorithm         | Behaviour                                                                 |
| ----------------- | ------------------------------------------------------------------------- |
| `fixed-window`    | Counts inside an aligned window.                                          |
| `sliding-log`     | Counts timestamps inside the rolling period.                              |
| `sliding-counter` | Approximate. The previous window is weighted by the overlap.              |
| `token-bucket`    | `capacity`, `refill_rate`, and optional `cost`.                           |
| `leaky-bucket`    | Drains at `refill_rate`. Queue shapes; reject polices.                    |
| `minimum-interval`| At least `period / calls` between admissions.                             |

`cost` may be a number or a callable that accepts the bound arguments. A cost above the bucket capacity is an error, not a wait.

## Cooldown, Concurrency, and Queues

`cooldown(seconds=30)` starts after completion unless `trigger` says otherwise. Set `allow_concurrent=False` (the default) to hold a second call until the first finishes.

`concurrency(limit=3)` and `ExecutionPool(capacity=5)` count overlapping calls. They do not start threads. `pool.consume(units=3)` spends more than one slot. A request larger than the pool is rejected.

`reentrant` is `independent`, `reuse`, or `reject`. Lowering the limit does not stop calls that already hold a slot.

`ExecutionQueue(limit=1)` lets that many calls run and parks the rest on the caller. Strategies are `fifo`, `lifo`, `priority`, `deadline`, `round-robin`, and `weighted`. `max_length` is the waiting list.

Overflow can reject, drop the oldest, drop the lowest priority, wait, fall back, or replace the same scope. `max_wait` expires a waiter. A call that waits on a slot its own thread already holds is rejected.

Priority is queue order only. It does not skip quotas or rate limits. No dispatcher thread is started.

</div>
