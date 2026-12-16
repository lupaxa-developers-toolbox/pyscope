<div class="lupaxa-page-card" markdown>

# Time

Durations use the monotonic clock. Windows and calendar quotas use the wall clock. A virtual clock moves both together when you call `advance`.

## Windows

```python
from lupaxa.pyscope import execution_window

@execution_window(start="09:00", end="17:00", days=("mon", "tue", "wed", "thu", "fri"), timezone="UTC")
def maintain():
    ...
```

The default zone is `UTC`. An opening window does not start the function. Overnight windows are those whose end is earlier than the start. The end is exclusive unless `inclusive_end=True`.

`dates` lists civil days (`YYYY-MM-DD`). `start_date` and `end_date` bound an inclusive range. `month_days` picks days of the month. `windows` is a list of start/end pairs.

`exclude_dates` and `exclude_windows` remove time that would otherwise be open. The clock supplies the instant, so a missing local time is not invented.

## Timeouts and Deadlines

`timeout(seconds=10)` defaults to `mode="post-execution"`. The body runs to completion. If it took too long, `TimeoutExceeded` is raised afterwards. The report says the body was not interrupted.

`mode="caller-wait"` stops the caller from waiting and leaves the body running. The concurrency slot stays held until that body finishes.

`mode="async-cancel"` uses `asyncio.wait_for` for coroutine functions. A task that swallows cancellation is still running.

`mode="subprocess"` imports the function in a child interpreter and kills that child when the limit elapses. Arguments and the return value have to be JSON. A lambda or a nested function cannot be used.

The report says the child was terminated. The function in this process was not running.

`deadline(seconds=30)` bounds the whole invocation, including retry delays. A nested call cannot extend a parent deadline. The child uses the earlier of the two.

## Debounce and Throttle

These are not rate limits and not cooldowns.

- A cooldown is a gap after an event.
- A rate limit counts calls inside a period.
- A throttle allows one leading call per interval and skips the rest.
- A debounce collapses a burst. Trailing mode does not run until `flush(func)`. No background thread is created. Calls made before the flush raise `Superseded`.

`virtual_time()` installs a `VirtualClock`. `sleep` on that clock advances it immediately unless `manual=True`, in which case another thread must call `advance`.

</div>
