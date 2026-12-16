<p align="center">
  <a href="https://github.com/lupaxa-developers-toolbox">
    <img src="https://raw.githubusercontent.com/the-lupaxa-project/brand-assets/master/logos/organisations/developers-toolbox/readme-logo.png" alt="Developers Toolbox" />
  </a>
</p>

<h1 align="center">Pyscope</h1>

Pyscope is an execution policy library for Python. Decorate a callable with quotas, rate limits, retries, circuit breakers, and the other controls in this package.

The same engine serves the `pyscope` command and the `lupaxa.pyscope` library. It runs locally and does not call a network service.

> **Note:** Policies decide whether a call may run. They do not interrupt arbitrary synchronous code, and they are not a security boundary. Disabled enforcement skips policy work.

## Install

Requires Python 3.11 or newer.

```bash
pip install lupaxa-pyscope
```

## Quick Start

```python
from lupaxa.pyscope import execution

@execution(cooldown=5, concurrent=1, retries=3)
def process_records():
    ...
```

`retries=3` allows three extra attempts after the first. `KeyboardInterrupt` is not retried.

## What it Controls

- Quotas, rate limits, cooldowns, and concurrency pools
- Retries, circuit breakers, fallbacks, and in-flight deduplication
- Debounce, throttle, execution windows, deadlines, and cooperative cancellation
- Shared budgets and scopes
- Explanations, optional statistics and traces, and virtual-clock simulation

## Command Line

```bash
pyscope scan ./src
pyscope analyse ./src
pyscope docs ./src --format markdown
pyscope run --profile restricted -- python application.py
```

Exit codes: `0` success, `2` usage, `3` configuration, `4` analysis, `6` file or replay. `run` returns the program's own status.

## Documentation

The documentation site is <https://pyscope.thelupaxaproject.org/>. The same pages live in `mkdocs/`.

- [Home](mkdocs/index.md)
- [Getting Started](mkdocs/getting-started.md)
- [Usage](mkdocs/usage/index.md)
- [Reference](mkdocs/reference.md)
- [Examples](mkdocs/examples.md)

<a href="https://github.com/the-lupaxa-project">
  <img src="https://raw.githubusercontent.com/the-lupaxa-project/brand-assets/master/logos/components/footer-for-child-orgs.svg" alt="The Lupaxa Project Footer" width="100%" />
</a>
