<div class="lupaxa-page-card" markdown>

# Observation

`inspect(func)` reads declared policies and counters. It does not call `func` and it does not consume quota. The snapshot is point-in-time. Another thread can change the live counters afterwards.

`explain()` is the last decision in this context: order, each policy status, and the winning decision.

`configure(statistics=True)` counts admissions, rejections, retries, and fallbacks, and keeps attempt and admission samples. Statistics are off by default.

Each sample summary has a minimum, maximum, mean, nearest-rank `p50`, `p95`, `p99`, and a histogram. The buffer keeps 4096 samples. When it drops older ones, `approximate` is true.

`configure(trace=True)` or `trace_execution(path)` records lifecycle events. Arguments are omitted unless `capture_arguments` is set. Redact names with `redact`.

## Simulation

```python
from lupaxa.pyscope import quota
from lupaxa.pyscope.simulate import Simulator, compare

policy = quota(max_calls=10, period=60)
report = Simulator(policy, seed=1).run(invocations=100, distribution="poisson", rate=2)
```

The simulator uses a private store and a virtual clock. It does not call application code. The same seed and inputs repeat.

`compare` runs one arrival pattern against several policies and does not pick a winner. `calibrate` returns candidates and does not install them.

`replay` reads JSON Lines with `at` and `outcome`. A line without an outcome raises `ReplayError` unless you pass `outcome_model`. Modelled outcomes are not historical observations.

## Command Line

```bash
pyscope scan ./src
pyscope analyse ./src
pyscope validate policies.toml
pyscope simulate policies.json --calls 100
pyscope replay execution-trace.jsonl
pyscope manifest ./src --output policies.json
pyscope docs ./src --format markdown
pyscope run --profile restricted -- python application.py
```

`scan` and `analyse` parse source. They do not import it. `simulate` with a file reads its `policies` object. `--calls` is the modelled workload, not the quota.

`run` starts the command and returns its exit status. The child sees `PYSCOPE_PROFILE` when `--profile` is set. The application still has to use Pyscope.

Exit codes: `0` success, `2` usage, `3` configuration, `4` analysis, `6` file or replay, and the child status from `run`.

</div>
