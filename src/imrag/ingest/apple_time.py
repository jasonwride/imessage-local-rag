"""Apple "Core Data" timestamps <-> Unix time.

chat.db stores dates relative to 2001-01-01 00:00:00 UTC. Since macOS 10.13
the unit is nanoseconds; older rows (and some columns) use seconds. The two
are told apart by magnitude: 1e11 seconds would be the year 5170.
"""

from __future__ import annotations

APPLE_EPOCH_UNIX = 978_307_200  # 2001-01-01T00:00:00Z as Unix seconds
_NANOSECOND_THRESHOLD = 100_000_000_000


def apple_to_unix(value: int | float | None) -> int | None:
    """Convert an Apple timestamp (seconds or nanoseconds) to Unix seconds. 0/None -> None."""
    if not value:
        return None
    seconds = value / 1_000_000_000 if abs(value) >= _NANOSECOND_THRESHOLD else value
    return int(seconds) + APPLE_EPOCH_UNIX


def unix_to_apple_ns(unix_seconds: int | float) -> int:
    """Unix seconds -> Apple nanoseconds (used by the synthetic fixture)."""
    return int((unix_seconds - APPLE_EPOCH_UNIX) * 1_000_000_000)
