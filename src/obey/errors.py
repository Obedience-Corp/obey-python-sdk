"""The SDK error type. Codes are stable strings shared with the Go SDK."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from obey._types import Diagnostic, ProtocolVersion, Result, SessionRef


class ObeyError(Exception):
    """An SDK failure. ``code`` is the stable machine-readable classification.

    Unknown daemon and CLI codes are kept as given. The original cause, when
    there is one, is on ``__cause__``.
    """

    def __init__(
        self,
        code: str,
        message: str = "",
        *,
        operation: str = "",
        protocol: ProtocolVersion | None = None,
        session: SessionRef | None = None,
        turn_id: str | None = None,
        idempotency_key: str | None = None,
        client_ref: str | None = None,
        exit_code: int | None = None,
        daemon_code: int | None = None,
        grpc_code: str | None = None,
        stderr_tail: str = "",
        diagnostics: Iterable[Diagnostic] = (),
        requested_session_id: str | None = None,
        observed_session_id: str | None = None,
        target_turn_id: str | None = None,
        call_id: str | None = None,
        decision_indeterminate: bool = False,
        acceptance_indeterminate: bool = False,
        details: Any = None,
        partial: Result | None = None,
        raw_record: bytes | None = None,
    ) -> None:
        super().__init__(code, message)
        self.code = code
        self.message = message
        self.operation = operation
        self.protocol = protocol
        self.session = session if session and (session.camp_id or session.session_id) else None
        self.turn_id = turn_id or None
        self.idempotency_key = idempotency_key or None
        self.client_ref = client_ref or None
        self.exit_code = exit_code
        self.daemon_code = daemon_code
        self.grpc_code = grpc_code or None
        self.stderr_tail = stderr_tail
        self.diagnostics = tuple(diagnostics)
        self.requested_session_id = requested_session_id or None
        self.observed_session_id = observed_session_id or None
        self.target_turn_id = target_turn_id or None
        self.call_id = call_id or None
        self.decision_indeterminate = decision_indeterminate
        self.acceptance_indeterminate = acceptance_indeterminate
        self.details = details
        self.partial = partial
        self.raw_record = raw_record

    def __str__(self) -> str:
        head = f"{self.operation}: {self.code}" if self.operation else self.code
        return f"{head}: {self.message}" if self.message else head


class ObeyTimeoutError(ObeyError, TimeoutError):
    """Code ``timeout``. Also a ``TimeoutError``."""


class ObeyCanceledError(ObeyError):
    """Code ``canceled``: the CLI or daemon reported cancellation."""


def error_for(code: str, message: str = "", **fields: Any) -> ObeyError:
    """Build the error class that matches ``code``."""
    if code == "timeout":
        return ObeyTimeoutError(code, message, **fields)
    if code == "canceled":
        return ObeyCanceledError(code, message, **fields)
    return ObeyError(code, message, **fields)
