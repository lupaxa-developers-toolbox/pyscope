<div class="lupaxa-page-card" markdown>

# Usage

A policy is a definition. Counters, reservations, and circuit state live in a process-local store. Reusing one `Quota`, `Budget`, `ExecutionPool`, or `CircuitBreaker` object shares that store. Calling `quota()` twice builds two quotas.

An invocation keeps the policy list it started with. Shared counters can still move while it runs.

## Lifecycle

1. The call is identified.
2. Arguments are bound.
3. Policies and scopes are resolved.
4. Admission runs under one lock, and reservations roll back if a later policy refuses.
5. The body runs.
6. Retries, fallbacks, and settlement run.
7. Capacity is released.

Terminal states (`completed`, `failed`, `rejected`, `skipped`, `cancelled`, `expired`, `timed_out`, `superseded`, `coalesced`) do not become active again.

## Pages

- [Admission](admission.md) covers quotas, rate limits, cooldowns, concurrency, and queues.
- [Failure](failure.md) covers retries, circuit breakers, and fallbacks.
- [Time](time.md) covers windows, timeouts, debounce, and throttle.
- [Resources](resources.md) covers budgets, scopes, and keys.
- [Observation](observation.md) covers explanations, traces, and simulation.
- [Extensions](extensions.md) covers custom policies.
- [Limitations](limitations.md) states what Pyscope does not do.

</div>
