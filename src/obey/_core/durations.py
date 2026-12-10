"""Millisecond wire durations as ``timedelta``, within Go's ``time.Duration`` range."""

from __future__ import annotations

from datetime import timedelta

from obey._core.errors import failure

# The largest millisecond count a Go time.Duration holds.
MAX_DURATION_MS = ((1 << 63) - 1) // 1_000_000


def milliseconds(value: int, what: str) -> timedelta:
    """Raises CoreError ``protocol_error`` outside +/- ``MAX_DURATION_MS``."""
    if not -MAX_DURATION_MS <= value <= MAX_DURATION_MS:
        raise failure("protocol_error", f"{what} is outside duration range")
    return timedelta(milliseconds=value)
