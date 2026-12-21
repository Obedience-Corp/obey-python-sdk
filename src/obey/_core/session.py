"""Session, turn and control decoding with no I/O, ported from pkg/obey
(session.go, send.go, turn.go, wait.go, controls.go) in the Go SDK.
"""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any

from obey._core import _json as j
from obey._core.argv import go_blank
from obey._core.errors import CoreError, failure
from obey._core.project import payload_object
from obey._core.turn import canonical_turn_status
from obey._types import (
    CleanupDisposition,
    Result,
    SendOptions,
    SessionRef,
    StreamFidelity,
    TurnRef,
    TurnState,
    TurnStatus,
    Usage,
)

KNOWN_TURN_STATUSES = frozenset(TurnStatus)
_SEND_MODES = frozenset(("", "autonomous", "supervised", "plan", "discussion", "fest"))
_MAX_DURATION_MS = ((1 << 63) - 1) // 1_000_000


def go_space_trimmed(value: str) -> bool:
    """Whether ``value`` has no leading or trailing Go ``unicode.IsSpace`` rune."""
    return value == "" or not (go_blank(value[0]) or go_blank(value[-1]))


def session_ref_problem(ref: SessionRef) -> str:
    if go_blank(ref.camp_id) or go_blank(ref.session_id):
        return "camp and exact session IDs are required"
    return ""


def turn_ref_problem(ref: TurnRef) -> str:
    problem = session_ref_problem(ref.session)
    if problem:
        return problem
    if go_blank(ref.turn_id):
        return "exact turn ID is required"
    return ""


def prepare_send(options: SendOptions) -> tuple[SendOptions, str]:
    """Go ``prepareSendOptions``: the options with a key, and a validation problem or ""."""
    key = options.idempotency_key or secrets.token_hex(16)
    out = replace(options, idempotency_key=key, files=tuple(options.files))
    if len(key.encode()) > 128 or not go_space_trimmed(key) or "\x00" in key:
        return out, "invalid idempotency key: at most 128 bytes, no edge whitespace/NUL"
    if len(out.client_ref.encode()) > 64 or "\x00" in out.client_ref:
        return out, "client reference must fit 64 bytes without NUL"
    if "\x00" in out.model or (out.model != "" and go_blank(out.model)):
        return out, "invalid model override"
    if out.mode not in _SEND_MODES:
        if not out.mode.startswith("vendor:"):
            return out, "unsupported send mode; use the explicit control API for stop"
        parts = out.mode.removeprefix("vendor:").split("/", 1)
        if len(parts) != 2 or parts[0] == "" or parts[1] == "" or "\x00" in out.mode:
            return out, "invalid vendor mode"
    return out, ""


def send_args(ref: SessionRef, options: SendOptions) -> list[str]:
    args = ["session", "send", ref.session_id, "--campaign", ref.camp_id, "--input", "-"]
    args += ["--json", "--protocol-version", "1", "--idempotency-key", options.idempotency_key]
    for flag, value in (
        ("--client-ref", options.client_ref),
        ("--mode", options.mode),
        ("--model", options.model),
    ):
        if value:
            args += [flag, value]
    for path in options.files:
        args += ["--file", path]
    return args


def _document(data: bytes) -> j.Object:
    """Go ``json.Unmarshal`` into a struct: an object, or null for the zero value."""
    value = j.loads(data)
    if value is None:
        return {}
    return j.document(value, "document")


def session_info(data: bytes) -> SessionRef:
    session = j.obj(_document(data), "session")
    return SessionRef(j.string(session, "campaign_id"), j.string(session, "id"))


def approvals_list(data: bytes) -> list[Any]:
    """The ``approvals`` array of a pending approvals document."""
    return j.array(payload_object(j.loads(data)), "approvals")


def timers_list(data: bytes) -> list[Any]:
    """The ``timers`` array of a ``session timers`` document."""
    return j.array(_document(data), "timers")


def cancelled_timer(data: bytes) -> Any:
    """The ``timer`` object of a ``session cancel-timer`` document."""
    return _document(data).get("timer")


def compact(value: Any) -> bytes:
    """A parsed JSON value as compact bytes, where Go keeps the original bytes."""
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode()


def approval_scope(raw: Any) -> SessionRef:
    o = payload_object(raw)
    return SessionRef(j.string(o, "campaign_id"), j.string(o, "session_id"))


def stop_scope(payload: Any) -> SessionRef:
    session = j.obj(payload_object(payload), "session")
    return SessionRef(j.string(session, "campaign_id"), j.string(session, "id"))


def cancel_response(payload: Any) -> tuple[TurnStatus | str, Any]:
    """The acknowledged status and the optional turn snapshot of a cancel response."""
    o = payload_object(payload)
    status = canonical_turn_status(j.enum_text(o.get("status")))
    if status not in KNOWN_TURN_STATUSES:
        raise failure("protocol_error", "unknown cancellation acknowledgement status")
    return status, o.get("turn")


def control_turn(raw: Any, ref: TurnRef) -> TurnState:
    """Go ``decodeControlTurn``: the protojson turn snapshot of a cancel response.

    Raises CoreError ``scope_mismatch`` for another turn and ``protocol_error``
    for a malformed snapshot.
    """
    o = payload_object(raw)
    attempt = j.opt_obj(o, "latest_attempt")
    recovery = j.opt_obj(o, "recovery")
    usage = j.obj(o, "usage")
    turn_id = j.string(o, "id")
    session_id = j.string(o, "session_id")
    camp_id = j.string(o, "campaign_id")
    version = j.integer(o, "version")
    duration = j.integer(o, "duration_ms")
    position = j.opt_number(o, "queue_position", j.UINT32)
    attempt_id = j.string(attempt, "id") if attempt is not None else ""
    attempt_turn = j.string(attempt, "turn_id") if attempt is not None else ""
    if (
        turn_id != ref.turn_id
        or session_id != ref.session_id
        or camp_id != ref.camp_id
        or (attempt_turn not in ("", ref.turn_id))
    ):
        raise failure("scope_mismatch", "cancellation snapshot belongs to another turn")
    if "status" not in o or duration < 0 or duration > _MAX_DURATION_MS:
        raise failure("protocol_error", "invalid turn snapshot status/duration")
    status = canonical_turn_status(j.enum_text(o.get("status")))
    incomplete = j.opt_boolean(usage, "usage_is_incomplete")
    return TurnState(
        ref=ref,
        status=status,
        version=version,
        queue_position=position,
        requested_provider=j.string(o, "requested_provider"),
        requested_model=j.string(o, "requested_model"),
        requested_mode=j.string(o, "requested_mode"),
        latest_attempt_id=attempt_id,
        recovery_required=status == TurnStatus.RECOVERY_REQUIRED,
        recovery_reason=j.string(recovery, "reason") if recovery is not None else "",
        usage=Usage(
            input_tokens=j.integer(usage, "tokens_input"),
            output_tokens=j.integer(usage, "tokens_output"),
            cached_tokens=j.integer(usage, "cached_tokens"),
            latency=timedelta(milliseconds=duration),
            complete=None if incomplete is None else not incomplete,
            cost_usd_ticks=j.opt_integer(usage, "cost_usd_ticks"),
            cost_is_partial=j.opt_boolean(usage, "cost_is_partial"),
        ),
        error_code=j.string(o, "error_code"),
        error_message=j.string(o, "error_message"),
        raw=compact(raw),
    )


@dataclass(slots=True)
class WaitResult:
    """The result ``Turn.wait`` builds; Go returns it alongside any error."""

    ref: TurnRef
    usage: Usage = field(default_factory=Usage)
    text: str = ""
    output_source: str = ""
    output_fidelity: str = ""
    high_water_sequence: int | None = None
    observed_session_id: str = ""
    pool_member: str = ""
    node: str = ""

    def freeze(self) -> Result:
        return Result(
            text=self.text,
            session=self.ref.session,
            turn_id=self.ref.turn_id,
            usage=self.usage,
            cleanup=CleanupDisposition.NOT_OWNED,
            output_source=self.output_source,
            output_fidelity=self.output_fidelity,
            high_water_sequence=self.high_water_sequence,
            requested_session_id=self.ref.session_id,
            observed_session_id=self.observed_session_id or self.ref.session_id,
            pool_member=self.pool_member,
            node=self.node,
        )


RETAINED_SOURCE = "retained_transcript"
RETAINED_FIDELITY = str(StreamFidelity.FINAL_ONLY)
BACKFILL_COMPLETE = "ATTACH_MARKER_TYPE_BACKFILL_COMPLETE"


def wait_observation(record: Any, ref: TurnRef, result: WaitResult) -> bool:
    """Go ``waitObservation``: check one attach record; True at the backfill marker.

    Raises CoreError for a scope or protocol failure. An attach ``error``
    record raises CoreError with that record, and a ``terminal`` record raises
    ``incomplete_stream``.
    """
    r = record
    if r.camp_id != ref.camp_id or r.requested_session_id != ref.session_id or r.session_id == "":
        raise failure("scope_mismatch", "attach differs from requested original camp/session")
    observed = r.observed_session_id or r.session_id
    if r.session_id != observed:
        raise failure("scope_mismatch", "attach outer session differs from resolved observation")
    result.observed_session_id = observed
    if r.type == "error":
        raise CoreError(r.code, r.message, r)
    if r.type == "terminal":
        raise failure("incomplete_stream", "attach ended before target completed")
    if r.type != "event" or r.payload_type != "local.v1.AttachSessionResponse":
        return False
    try:
        wrapper = {} if r.payload is None else j.document(r.payload, "attach wrapper")
        backfill = j.opt_obj(wrapper, "backfill")
        live = j.opt_obj(wrapper, "live")
        backfill_scope = (
            tuple(j.string(backfill, k) for k in ("session_id", "campaign_id", "turn_id"))
            if backfill is not None
            else None
        )
        live_scope = (
            (j.string(live, "session_id"), j.string(live, "turn_id")) if live is not None else None
        )
    except CoreError as exc:
        raise failure("protocol_error", "invalid attach wrapper") from exc
    if backfill_scope is not None and backfill_scope != (observed, ref.camp_id, r.turn_id):
        raise failure("scope_mismatch", "attach backfill identity differs")
    if live_scope is not None and live_scope != (observed, r.turn_id):
        raise failure("scope_mismatch", "attach activity identity differs")
    marker = wrapper.get("marker")
    if marker is None:
        return False
    if not isinstance(marker, dict):
        raise failure("protocol_error", "invalid attach marker")
    kind = marker.get("type")
    return isinstance(kind, str) and kind == BACKFILL_COMPLETE
