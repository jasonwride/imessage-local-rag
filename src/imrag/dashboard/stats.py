"""Small statistics helpers shared by the dashboard builders."""

from __future__ import annotations

from datetime import date


def percentile(sorted_values: list[int], fraction: float) -> int | None:
    """Nearest-rank percentile of an already sorted list."""
    if not sorted_values:
        return None
    index = min(len(sorted_values) - 1, max(0, round(fraction * (len(sorted_values) - 1))))
    return sorted_values[index]


def longest_streak(days: set[date]) -> int:
    """Longest run of consecutive calendar days in `days`."""
    best = 0
    for day in days:
        if date.fromordinal(day.toordinal() - 1) in days:
            continue  # not the start of a run
        length = 1
        while date.fromordinal(day.toordinal() + length) in days:
            length += 1
        best = max(best, length)
    return best
