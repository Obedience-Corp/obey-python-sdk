"""RFC 3339 timestamps, as Go's time.RFC3339Nano layout accepts them."""

from __future__ import annotations

import re
from datetime import datetime

from obey._core.errors import failure

_RFC3339 = re.compile(
    r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(\.(\d+))?(Z|[+-]\d{2}:\d{2})"
)


def parse_rfc3339(value: str, what: str) -> datetime:
    """Parse an RFC 3339 timestamp. Sub-microsecond digits are truncated."""
    match = _RFC3339.fullmatch(value)
    if match is None:
        raise failure("protocol_error", f"{what} is not RFC 3339")
    digits = match.group(8)
    zone = "+00:00" if match.group(9) == "Z" else match.group(9)
    text = value[: match.start(9)]
    if digits:
        text = value[: match.start(7)] + "." + digits[:6].ljust(6, "0")
    try:
        return datetime.fromisoformat(text + zone)
    except ValueError as exc:
        raise failure("protocol_error", f"{what} is not RFC 3339") from exc
