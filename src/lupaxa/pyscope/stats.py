"""Sample summaries. Percentiles describe the retained samples, not a hidden population."""

from __future__ import annotations


def summarise(values: list[float], *, dropped: int = 0) -> dict[str, object]:
    """Return min, max, mean, nearest-rank percentiles, and a linear histogram.

    When ``dropped`` is non-zero the buffer discarded older samples. The summary says
    ``approximate`` so it is not read as a complete history.
    """
    ordered = sorted(values)
    count = len(ordered)
    approximate = dropped > 0
    if count == 0:
        return {"count": 0, "dropped": dropped, "approximate": approximate, "histogram": []}
    low = ordered[0]
    high = ordered[-1]
    return {
        "count": count,
        "minimum": low,
        "maximum": high,
        "mean": sum(ordered) / count,
        "p50": _percentile(ordered, 50),
        "p95": _percentile(ordered, 95),
        "p99": _percentile(ordered, 99),
        "histogram": _histogram(ordered, low, high),
        "dropped": dropped,
        "approximate": approximate,
    }


def _percentile(ordered: list[float], rank: float) -> float:
    if len(ordered) == 1:
        return ordered[0]
    index = round((rank / 100) * (len(ordered) - 1))
    index = int(min(len(ordered) - 1, max(0, index)))
    return ordered[index]


def _histogram(ordered: list[float], low: float, high: float, *, buckets: int = 8) -> list[dict[str, float | int]]:
    if high == low:
        return [{"start": low, "end": high, "count": len(ordered)}]
    width = (high - low) / buckets
    counts = [0] * buckets
    for value in ordered:
        slot = int((value - low) / width)
        if slot >= buckets:
            slot = buckets - 1
        counts[slot] += 1
    return [{"start": low + slot * width, "end": low + (slot + 1) * width, "count": amount} for slot, amount in enumerate(counts)]
