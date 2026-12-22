"""Record envelope decoding, ported from obey-go-sdk internal/protocol/record.go."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from obey._core import _json as j
from obey._core.errors import CoreError, failure

RUN = "obey.session.run"
ATTACH = "obey.session.attach"
OBSERVE = "obey.observe"
CREATE = "obey.session.create"
SEND = "obey.session.send"

_TERMINAL_STATUSES = frozenset({"completed", "failed", "canceled"})
_CLEANUPS = frozenset({"stopped", "stop_failed", "unknown", "not_owned"})


@dataclass(frozen=True, slots=True)
class Envelope:
    protocol: str = ""
    version: int = 0
    type: str = ""
    payload_type: str = ""
    payload: Any = None
    session_id: str = ""
    camp_id: str = ""
    turn_id: str = ""
    idempotency_key: str = ""
    client_ref: str = ""
    content: str | None = None
    final: bool | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None
    latency_ms: int | None = None
    pool_member: str = ""
    node: str = ""
    code: str = ""
    message: str = ""
    severity: str = ""
    daemon_code: int | None = None
    grpc_code: str = ""
    details: Any = None
    acceptance_indeterminate: bool = False
    status: str = ""
    outcome: str = ""
    cleanup: str = ""
    observed_session_id: str = ""
    target_turn_id: str = ""
    call_id: str = ""
    decision_indeterminate: bool = False
    output_source: str = ""
    output_fidelity: str = ""
    high_water_sequence: int | None = None
    requested_session_id: str = ""
    raw: bytes = b""


def parse_envelope(data: bytes) -> Envelope:
    """Decode the envelope fields with Go's per-field types. No protocol checks."""
    o = j.document(j.loads(data), "record")
    return Envelope(
        protocol=j.string(o, "protocol"),
        version=j.number(o, "version"),
        type=j.string(o, "type"),
        payload_type=j.string(o, "payload_type"),
        payload=o.get("payload"),
        session_id=j.string(o, "session_id"),
        camp_id=j.string(o, "campaign_id"),
        turn_id=j.string(o, "turn_id"),
        idempotency_key=j.string(o, "idempotency_key"),
        client_ref=j.string(o, "client_ref"),
        content=j.opt_string(o, "content"),
        final=j.opt_boolean(o, "final"),
        input_tokens=j.opt_number(o, "input_tokens"),
        output_tokens=j.opt_number(o, "output_tokens"),
        cached_tokens=j.opt_number(o, "cached_tokens"),
        latency_ms=j.opt_number(o, "latency_ms"),
        pool_member=j.string(o, "pool_member"),
        node=j.string(o, "node"),
        code=j.string(o, "code"),
        message=j.string(o, "message"),
        severity=j.string(o, "severity"),
        daemon_code=j.opt_number(o, "daemon_code", j.INT32),
        grpc_code=j.string(o, "grpc_code"),
        details=o.get("details"),
        acceptance_indeterminate=j.boolean(o, "acceptance_indeterminate"),
        status=j.string(o, "status"),
        outcome=j.string(o, "outcome"),
        cleanup=j.string(o, "cleanup"),
        observed_session_id=j.string(o, "observed_session_id"),
        target_turn_id=j.string(o, "target_turn_id"),
        call_id=j.string(o, "call_id"),
        decision_indeterminate=j.boolean(o, "decision_indeterminate"),
        output_source=j.string(o, "output_source"),
        output_fidelity=j.string(o, "output_fidelity"),
        high_water_sequence=j.quoted_unsigned(o, "high_water_sequence"),
        requested_session_id=j.string(o, "requested_session_id"),
        raw=bytes(data),
    )


def decode_envelope(data: bytes, protocol: str, version: int) -> Envelope:
    """Decode one record of ``protocol`` at ``version`` with strict validation.

    Raises CoreError: ``protocol_error`` for malformed records and
    ``unsupported_protocol`` for a protocol, version or terminal status this
    SDK does not know.
    """
    r = parse_envelope(data)
    if r.protocol != protocol or r.version != version:
        raise failure("unsupported_protocol", "unexpected protocol or version")
    if r.type == "":
        raise failure("protocol_error", "missing record type")
    if version != 1 and not (protocol == RUN and version == 2):
        raise failure("unsupported_protocol", "unsupported version")
    if r.type == "terminal" and r.status not in _TERMINAL_STATUSES:
        raise failure("unsupported_protocol", "unknown terminal status")
    if not (protocol == RUN and version == 1):
        if r.type in ("event", "session_created"):
            if r.payload_type == "" or not isinstance(r.payload, dict):
                raise failure("protocol_error", "missing typed payload object")
        elif r.type == "error":
            if r.code == "" or r.message == "" or r.severity not in ("error", "warning"):
                raise failure("protocol_error", "invalid error record")
        elif r.type == "terminal" and (r.outcome == "" or r.cleanup not in _CLEANUPS):
            raise failure("protocol_error", "invalid terminal outcome/cleanup")
    return r


__all__ = ["ATTACH", "CREATE", "OBSERVE", "RUN", "SEND", "CoreError", "Envelope", "decode_envelope"]
