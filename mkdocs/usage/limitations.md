<div class="lupaxa-page-card" markdown>

# Limitations

Pyscope manages admission and local coordination. It does not manage the operating system, the network, or the application's own locks.

- A synchronous timeout does not kill the running function. Caller-wait means the caller stopped waiting. `mode="subprocess"` terminates a child process, and that child does not share this process's objects.
- There is no background worker. Trailing debounce runs when something calls `flush`. A local queue blocks the caller until a slot is free. It does not start a dispatcher.
- Async generators are admitted on the first iteration. Closing one before that does not consume a quota. A generator that is neither exhausted nor closed can keep its reservation.
- Process scope is one process. `export_state` writes format 2. `restore_state` puts counters back on the same clock and drops timers if the monotonic clock has moved backwards.
- Live threads, queue waiters, and reservations are not restored. This is not exactly-once delivery.
- Deduplication is for in-flight calls. It is not a cache.
- Sliding-window counters are approximate. The report says so.
- Self-deadlock is detected for deduplicated re-entry. Pyscope does not detect every application deadlock.
- Simulation, comparison, calibration, and replay are models. They are not a forecast, and calibration does not change the live policy.
- Policies are not authentication, authorisation, or a sandbox.
- Disabled enforcement skips policy work. Do not put a mandatory safety control only in a policy that can be turned off.

</div>
