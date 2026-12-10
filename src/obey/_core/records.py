"""Bounded NDJSON record splitting, matching execclient readRecords in the Go SDK.

A record is the bytes up to a newline, without the newline. The byte count
checked against the limit includes the newline, as in Go. A final record
without a trailing newline is returned by ``finish``. An empty line is a
record (and the decoder rejects it). Records are never truncated: exceeding
the limit is ``output_limit``.
"""

from __future__ import annotations

from obey._core.errors import CoreError


class RecordSplitter:
    def __init__(self, max_record_bytes: int) -> None:
        if max_record_bytes <= 0:
            raise ValueError("max_record_bytes must be positive")
        self._max = max_record_bytes
        self._pending = bytearray()
        self._failed = False

    @property
    def failed(self) -> bool:
        """Whether the limit was exceeded; records returned with the failure are complete."""
        return self._failed

    def _limit(self, records: list[bytes]) -> list[bytes]:
        self._failed = True
        self._pending.clear()
        if records:
            return records
        raise CoreError("output_limit", "record exceeds the record byte limit")

    def feed(self, data: bytes) -> list[bytes]:
        """Add stdout bytes; return the records they complete, in order.

        When the limit is exceeded after some records in ``data`` completed,
        those records are returned and the next call raises ``output_limit``.
        """
        if self._failed:
            raise CoreError("output_limit", "record exceeds the record byte limit")
        records: list[bytes] = []
        start = 0
        while True:
            end = data.find(b"\n", start)
            if end < 0:
                break
            if len(self._pending) + (end + 1 - start) > self._max:
                return self._limit(records)
            self._pending += data[start:end]
            records.append(bytes(self._pending))
            self._pending.clear()
            start = end + 1
        if len(self._pending) + (len(data) - start) > self._max:
            return self._limit(records)
        self._pending += data[start:]
        return records

    def finish(self) -> list[bytes]:
        """End of stdout: return the final record if it had no trailing newline."""
        if self._failed:
            raise CoreError("output_limit", "record exceeds the record byte limit")
        if not self._pending:
            return []
        record = bytes(self._pending)
        self._pending.clear()
        return [record]
