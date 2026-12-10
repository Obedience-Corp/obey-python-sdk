"""Helpers that copy and rescope ``ObeyError`` values, as Go copies ``*Error``."""

from __future__ import annotations

from typing import Any

from obey._types import TurnRef
from obey.errors import ObeyError, error_for

_FIELDS = (
    "operation",
    "protocol",
    "session",
    "turn_id",
    "idempotency_key",
    "client_ref",
    "exit_code",
    "daemon_code",
    "grpc_code",
    "stderr_tail",
    "diagnostics",
    "requested_session_id",
    "observed_session_id",
    "target_turn_id",
    "call_id",
    "decision_indeterminate",
    "acceptance_indeterminate",
    "details",
    "partial",
    "raw_record",
)
VALIDATED = "_validated_cli_record"


def validated(error: ObeyError) -> bool:
    """Go ``validatedCLIRecord``: the error came from a validated CLI error record."""
    return bool(getattr(error, VALIDATED, False))


def copy_error(error: ObeyError, **changes: Any) -> ObeyError:
    """A copy with ``changes`` applied; a new ``code`` selects the matching class."""
    fields = {name: getattr(error, name) for name in _FIELDS}
    code = changes.pop("code", error.code)
    message = changes.pop("message", error.message)
    fields.update(changes)
    copy = error_for(code, message, **fields)
    copy.__cause__ = error.__cause__
    if validated(error):
        setattr(copy, VALIDATED, True)
    return copy


def scoped(error: ObeyError, ref: TurnRef) -> ObeyError:
    """Go ``scopeError``: the error carries exactly ``ref``'s identity."""
    error.session = ref.session if ref.camp_id or ref.session_id else None
    error.turn_id = ref.turn_id or None
    error.idempotency_key = ref.idempotency_key or None
    error.client_ref = ref.client_ref or None
    return error


def failed(code: str, operation: str, message: str, ref: TurnRef, **fields: Any) -> ObeyError:
    return scoped(error_for(code, message, operation=operation, **fields), ref)
