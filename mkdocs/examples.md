<div class="lupaxa-page-card" markdown>

# Examples

## Shared Hourly Quota

```python
from lupaxa.pyscope import quota

hourly = quota(max_calls=1000, period="1h")

@hourly
def operation_a():
    return "a"

@hourly
def operation_b():
    return "b"
```

## Virtual Clock

```python
from lupaxa.pyscope import cooldown, isolated_state, virtual_time

with isolated_state(), virtual_time() as clock:

    @cooldown(seconds=30)
    def refresh():
        return "ok"

    refresh()
    clock.advance(seconds=30)
    refresh()
```

## Token Bucket

```python
from lupaxa.pyscope import rate_limit

@rate_limit(capacity=100, refill_rate=10, algorithm="token-bucket", cost=lambda records: len(records))
def process(records):
    return len(records)
```

## Fallback After a Lifetime Quota

```python
from lupaxa.pyscope import fallback, quota

@fallback(lambda: "cached", triggers=("quota", "rejection"))
@quota(max_calls=1, kind="lifetime")
def load():
    return "primary"
```

The second call returns `"cached"`. The first call's success is unchanged.

</div>
