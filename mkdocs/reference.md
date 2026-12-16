<div class="lupaxa-page-card" markdown>

# Reference

Public names are exported from `lupaxa.pyscope`. Modules under `lupaxa.pyscope` that are not listed here can change.

## Decorators and Resources

| Name                | Role                                                                 |
| ------------------- | -------------------------------------------------------------------- |
| `execution`         | Shorthand for common limits and a named profile.                     |
| `quota`             | Count limit. The same object is shared.                              |
| `rate_limit`        | Frequency limit. See Admission for algorithms.                       |
| `cooldown`          | Minimum gap after a trigger.                                         |
| `concurrency`       | Overlap limit. Does not start workers.                               |
| `ExecutionPool`     | Shared concurrency resource. `consume` and `acquire`.                |
| `retry`             | Extra attempts. Off unless attached.                                 |
| `circuit_breaker`   | Closed, open, and half-open.                                         |
| `deduplicate`       | In-flight duplicates. Not a cache.                                   |
| `debounce`          | Collapse a burst. Trailing mode needs `flush`.                       |
| `throttle`          | One leading call per interval.                                       |
| `execute_if`        | Predicate. False skips. A raised predicate is `ConditionError`.      |
| `execution_window`  | Wall-clock window. Does not schedule.                                |
| `timeout`           | Caller limit. Does not kill synchronous code.                        |
| `deadline`          | Invocation limit. Children cannot extend a parent.                   |
| `fallback`          | Alternate callable or value.                                         |
| `priority`          | Queue order only.                                                    |
| `Budget`            | Application units. Not an operating-system limit.                    |
| `CancellationToken` | Cooperative cancel. `raise_if_cancelled`.                            |

## Runtime

| Name                  | Role                                                      |
| --------------------- | --------------------------------------------------------- |
| `enforcement`         | `enforce`, `observe`, or `disabled`.                      |
| `virtual_time`        | Install a `VirtualClock`.                                 |
| `isolated_state`      | Fresh store for tests.                                    |
| `register_profile`    | Name a policy list.                                       |
| `execution_profile`   | Select a profile for a block.                             |
| `inspect`             | Snapshot policies and counters. Does not call the body.   |
| `explain`             | Last admission explanation.                               |
| `flush`               | Run a pending trailing debounce.                          |
| `configure`           | Statistics, tracing, hook errors, precedence.             |
| `trace_execution`     | Record events, optionally as JSON Lines.                  |

## Clocks

`SystemClock` uses `time.monotonic` and `time.time`. `VirtualClock.advance` moves both. `VirtualClock.sleep` advances immediately unless `manual=True`.

## Errors

Each error has a `code` string. Admission errors subclass `AdmissionRejected`: `quota`, `rate-limit`, `cooldown`, `concurrency`, `queue-overflow`, `circuit-open`, and `budget`.

`Skipped` and `Superseded` are not application failures. `ConditionError` means the predicate raised.

`RetryExhausted`, `TimeoutExceeded`, `DeadlineExceeded`, `BudgetOverrun`, `DedupCycleError`, `DefinitionError`, and `ConfigurationError` are separate.

</div>
