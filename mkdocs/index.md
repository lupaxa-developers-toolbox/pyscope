---
title: Home
---

<div class="lupaxa-hero">
    <img class="lupaxa-hero-logo" src="assets/images/logo.png" alt="Developers Toolbox" translate="no"/>
    <h1 class="lupaxa-hero-title" translate="no">Pyscope</h1>

    <p class="lupaxa-hero-subtitle">
        Declare, enforce, and analyse execution policies for Python.
    </p>
</div>

## What it Covers

Pyscope decides when a callable may run, how often it may run, and what happens when it cannot. The callable keeps its own logic.

- Quotas, rate limits, cooldowns, concurrency, and budgets
- Retries, circuit breakers, fallbacks, deduplication, debounce, and throttle
- Time windows, deadlines, and cooperative cancellation
- Explanations, statistics, traces, and virtual-clock simulation
- A command-line interface and a public Python API

Pyscope runs in-process. It does not need a server, a database, or a background worker.
