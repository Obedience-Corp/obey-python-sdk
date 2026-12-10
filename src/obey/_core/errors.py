"""Internal protocol failure, the counterpart of Go's ``protocol.Error``."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from obey._core.envelope import Envelope


class CoreError(Exception):
    """A decode or consistency failure with a stable SDK error code.

    ``record`` is set only when the failure is a validated CLI error record.
    """

    def __init__(self, code: str, message: str = "", record: Envelope | None = None) -> None:
        self.code = code
        self.message = message
        self.record = record
        super().__init__(code, message)

    def __str__(self) -> str:
        if self.record is not None:
            return f"{self.code}: {self.record.message}"
        if self.message:
            return f"{self.code}: {self.message}"
        return self.code


def failure(code: str, message: str) -> CoreError:
    return CoreError(code, message)
