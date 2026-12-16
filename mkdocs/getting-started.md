<div class="lupaxa-page-card" markdown>

# Getting Started

Pyscope wraps a callable with execution policies. The wrapper returns the callable's result. A rejected call raises a policy error and does not run the body, unless a fallback handles that rejection.

## Requirements

- Python 3.11 or newer
- No required third-party packages

## Install

```bash
pip install lupaxa-pyscope
```

Import the package as `lupaxa.pyscope`. The console script is `pyscope`.

## First Policy

```python
from lupaxa.pyscope import execution

@execution(cooldown=5, concurrent=1, retries=3)
def process_records():
    ...
```

`cooldown` is the minimum gap after a completed call. `concurrent` is how many calls may overlap. `retries` counts extra attempts after the first. Control-flow exceptions such as `KeyboardInterrupt` are not retried.

## Disabled and Observe

`enforcement("disabled")` calls the function and skips policy work. `enforcement("observe")` evaluates admission and does not reserve or reject.

## Documentation

The same pages live in `mkdocs/`. The published site is <https://pyscope.thelupaxaproject.org/>.

</div>
