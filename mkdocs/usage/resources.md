<div class="lupaxa-page-card" markdown>

# Resources

## Budgets

```python
from lupaxa.pyscope import Budget

budget = Budget(capacity=1000)

@budget.consume(cost=10)
def operation_a():
    ...
```

The unit is whatever the application says it is. A budget named in memory units does not ask the operating system for memory.

`consume` reserves the estimate. Settlement can charge a different actual cost from `metadata["budget_actual"]`. `overrun="violation"` raises `BudgetOverrun` and does not pretend the spent cost was returned.

If a later budget in the same call cannot reserve, earlier reservations from that call are rolled back. Costs already settled on a previous call stay settled.

## Scopes

`scope` is `process`, `function`, `instance`, `class`, `thread`, `invocation`, `argument`, or a callable. The default `function` scope gives each callable its own counters unless the policy object is shared.

Shared objects (`Quota`, `Budget`, `ExecutionPool`, `CircuitBreaker`) use one bucket across the callables that wear that object.

Process scope is this process only. Another process needs an application-provided store. The in-memory store can evict idle scopes. It will not evict a scope that still holds a reservation.

## Keys

`execution_key` builds a stable string from bound arguments. Unhashable values raise `ExecutionKeyError`. `coerce="repr"` is refused when a stable identity is required.

Names in `hash_names` are stored as a SHA-256 of `repr`. Names in `redact` are omitted.

## Profiles

```python
from lupaxa.pyscope import execution, quota, register_profile

register_profile("restricted", quota(max_calls=10, kind="lifetime"))

@execution(profile="restricted")
def process():
    ...
```

`execution_profile("restricted")` selects that profile for the block and restores the previous one afterwards. Unknown names are errors.

## Cancellation

If the callable has a parameter named `cancellation` and the caller did not pass one, Pyscope supplies a `CancellationToken`. Call `raise_if_cancelled()` inside the body. This does not kill a thread.

</div>
