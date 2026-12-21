"""Turn documents and turn state.

Ported from internal/protocol/turn.go and the pure parts of pkg/obey/turn.go
and pkg/obey/wait.go (status canonicalization, state projection, the wait
decision and the completed-attempt check).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal

from obey._core import _json as j
from obey._core.errors import CoreError, failure
from obey._types import TurnRef, TurnState, TurnStatus, Usage

_MAX_DURATION_MS = ((1 << 63) - 1) // 1_000_000

_CANONICAL = {
    "queued": TurnStatus.QUEUED,
    "running": TurnStatus.RUNNING,
    "completed": TurnStatus.COMPLETED,
    "failed": TurnStatus.FAILED,
    "cancelled": TurnStatus.CANCELLED,
    "canceled": TurnStatus.CANCELLED,
    "recovery_required": TurnStatus.RECOVERY_REQUIRED,
    "historical_unknown": TurnStatus.HISTORICAL_UNKNOWN,
}


def canonical_turn_status(raw: str) -> TurnStatus | str:
    """Map wire spellings to TurnStatus; unknown values stay as given."""
    if raw in _CANONICAL:
        return _CANONICAL[raw]
    try:
        return TurnStatus(raw)
    except ValueError:
        return raw


@dataclass(frozen=True, slots=True)
class TurnAttempt:
    id: str
    turn_id: str
    number: int
    state: str
    pool_member: str = ""
    node: str = ""


@dataclass(frozen=True, slots=True)
class TurnView:
    id: str
    session_id: str
    camp_id: str
    ordinal: int
    version: int
    status: str
    queue_position: int | None
    requested_provider: str
    requested_model: str
    requested_mode: str
    latest_attempt: TurnAttempt | None
    recovery_reason: str | None
    error_code: str
    error_message: str
    duration_ms: int
    usage: Any


@dataclass(frozen=True, slots=True)
class TurnDocument:
    schema: str
    turn: TurnView
    raw: bytes


def decode_turn(data: bytes) -> TurnDocument:
    """Decode an ``obey.turn.v1`` document. Unknown fields stay in ``raw``."""
    o = j.document(j.loads(data), "turn document")
    t = j.obj(o, "turn")
    attempt = j.opt_obj(t, "latest_attempt")
    recovery = j.opt_obj(t, "recovery")
    doc = TurnDocument(
        schema=j.string(o, "schema_version"),
        turn=TurnView(
            id=j.string(t, "id"),
            session_id=j.string(t, "session_id"),
            camp_id=j.string(t, "campaign_id"),
            ordinal=j.number(t, "ordinal"),
            version=j.number(t, "version"),
            status=j.string(t, "status"),
            queue_position=j.opt_number(t, "queue_position", j.UINT32),
            requested_provider=j.string(t, "requested_provider"),
            requested_model=j.string(t, "requested_model"),
            requested_mode=j.string(t, "requested_mode"),
            latest_attempt=None
            if attempt is None
            else TurnAttempt(
                id=j.string(attempt, "id"),
                turn_id=j.string(attempt, "turn_id"),
                number=j.number(attempt, "attempt_number"),
                state=j.string(attempt, "state"),
                pool_member=j.string(attempt, "pool_member"),
                node=j.string(attempt, "node"),
            ),
            recovery_reason=None if recovery is None else j.string(recovery, "reason"),
            error_code=j.string(t, "error_code"),
            error_message=j.string(t, "error_message"),
            duration_ms=j.number(t, "duration_ms"),
            usage=t.get("usage"),
        ),
        raw=bytes(data),
    )
    v = doc.turn
    if doc.schema != "obey.turn.v1" or "" in (v.id, v.session_id, v.camp_id, v.status):
        raise failure("protocol_error", "invalid turn document")
    return doc


def _numeric_usage(value: Any, latency_ms: int) -> Usage:
    if value is None:
        return Usage(latency=timedelta(milliseconds=latency_ms))
    u = j.document(value, "turn usage")
    incomplete = j.opt_boolean(u, "usage_is_incomplete")
    return Usage(
        input_tokens=j.number(u, "tokens_input"),
        output_tokens=j.number(u, "tokens_output"),
        cached_tokens=j.number(u, "cached_tokens"),
        latency=timedelta(milliseconds=latency_ms),
        complete=None if incomplete is None else not incomplete,
        cost_usd_ticks=j.opt_number(u, "cost_usd_ticks"),
        cost_is_partial=j.opt_boolean(u, "cost_is_partial"),
    )


def decode_turn_state(data: bytes, ref: TurnRef) -> TurnState:
    """Project ``turn show`` output for exactly ``ref``.

    Raises CoreError ``protocol_error`` for a malformed document and
    ``scope_mismatch`` when the document names another camp, session or turn.
    """
    doc = decode_turn(data)
    t = doc.turn
    if (t.id, t.session_id, t.camp_id) != (ref.turn_id, ref.session_id, ref.camp_id):
        raise CoreError(
            "scope_mismatch", "returned turn scope differs from requested camp/session/turn"
        )
    latest = ""
    if t.latest_attempt is not None:
        if t.latest_attempt.turn_id not in ("", ref.turn_id):
            raise CoreError("scope_mismatch", "latest attempt belongs to another turn")
        latest = t.latest_attempt.id
    if t.duration_ms < 0 or t.duration_ms > _MAX_DURATION_MS:
        raise failure("protocol_error", "invalid turn duration")
    status = canonical_turn_status(t.status)
    return TurnState(
        ref=ref,
        status=status,
        version=t.version,
        queue_position=t.queue_position,
        requested_provider=t.requested_provider,
        requested_model=t.requested_model,
        requested_mode=t.requested_mode,
        latest_attempt_id=latest,
        recovery_required=status == TurnStatus.RECOVERY_REQUIRED,
        recovery_reason=t.recovery_reason or "",
        usage=_numeric_usage(t.usage, t.duration_ms),
        error_code=t.error_code,
        error_message=t.error_message,
        raw=doc.raw,
    )


WaitStep = Literal["watch", "retained"]

_WAIT_FAILURES = {
    TurnStatus.FAILED: ("daemon_error", "accepted target turn failed"),
    TurnStatus.CANCELLED: ("canceled", "accepted target turn was canceled"),
    TurnStatus.RECOVERY_REQUIRED: (
        "recovery_required",
        "accepted target turn requires explicit recovery",
    ),
    TurnStatus.HISTORICAL_UNKNOWN: ("result_unavailable", "historical turn result is unknown"),
}


def wait_step(state: TurnState) -> WaitStep:
    """What ``Turn.wait`` does next for an authoritative state read.

    ``watch``: attach and observe. ``retained``: read the stored result.
    Terminal failures and unknown statuses raise CoreError.
    """
    if state.status in (TurnStatus.QUEUED, TurnStatus.RUNNING):
        return "watch"
    if state.status == TurnStatus.COMPLETED:
        return "retained"
    if state.status in _WAIT_FAILURES:
        code, message = _WAIT_FAILURES[TurnStatus(state.status)]
        raise CoreError(code, message)
    raise CoreError("protocol_error", "unknown target turn status")


def served_by(state: TurnState) -> tuple[str, str]:
    """The pool member and machine of the turn's latest attempt, empty when unknown."""
    attempt = decode_turn(state.raw).turn.latest_attempt
    return ("", "") if attempt is None else (attempt.pool_member, attempt.node)


def completed_attempt(state: TurnState) -> str:
    """The latest attempt ID of a completed turn, which its retained result must match."""
    try:
        doc = decode_turn(state.raw)
    except CoreError as exc:
        raise CoreError("protocol_error", "invalid completed state") from exc
    a = doc.turn.latest_attempt
    if a is None or a.id == "":
        raise CoreError("result_unavailable", "completed target lacks latest attempt identity")
    if (
        a.turn_id != state.ref.turn_id
        or a.state not in ("completed", "TURN_ATTEMPT_COMPLETED")
        or a.number < 1
    ):
        raise CoreError("protocol_error", "completed target latest attempt is inconsistent")
    return a.id
