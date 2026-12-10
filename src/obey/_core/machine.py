"""Finite machine documents, ported from machineDocumentInput and
protocolCallError in pkg/obey/invoke.go and Status in pkg/obey/status.go.

``MachineCollector`` validates the records of one finite CLI call and keeps
the ones the caller needs. The transport feeds it and classifies the process
outcome.
"""

from __future__ import annotations

from typing import Any

from obey._core.decoder import Decoder
from obey._core.envelope import CREATE, Envelope
from obey._core.errors import CoreError, failure
from obey._core.result import Outcome
from obey._types import DaemonStatus, Diagnostic, ProtocolVersion, TurnRef, frozen_mapping
from obey.errors import ObeyError, error_for

_RETAINED_PAYLOADS = frozenset(
    {
        "local.v1.PingResponse",
        "local.v1.RespondApprovalResponse",
        "local.v1.StopSessionResponse",
        "local.v1.CancelTurnResponse",
        "local.v1.SendMessageResponse",
    }
)
_HEX = frozenset("0123456789abcdefABCDEF")


def full_uuid(value: str) -> bool:
    if len(value) != 36:
        return False
    for i, c in enumerate(value):
        if i in (8, 13, 18, 23):
            if c != "-":
                return False
        elif c not in _HEX:
            return False
    return True


class MachineCollector:
    def __init__(self, name: str, ref: TurnRef, expected_call: str | None = None) -> None:
        camp = ref.camp_id
        if name == CREATE and not full_uuid(camp):
            camp = ""
        self.name = name
        self.ref = ref
        self.expected_call = expected_call
        self.decoder = Decoder(
            name,
            1,
            camp_id=camp,
            session_id=ref.session_id,
            turn_id=ref.turn_id,
            idempotency_key=ref.idempotency_key,
            client_ref=ref.client_ref,
        )
        self.records: list[Envelope] = []
        self.parse_error: CoreError | None = None
        self.invalid_raw: bytes | None = None
        self._retained: set[str] = set()

    def add(self, raw: bytes) -> None:
        """Validate one record. Raises CoreError; later records must still be drained."""

        def validate(record: Envelope) -> int:
            if self.expected_call is not None and record.call_id != self.expected_call:
                raise failure("scope_mismatch", "approval frame lacks the exact requested call ID")
            return 0

        try:
            record = self.decoder.add(raw, validate)
            key = ""
            if record.type in ("session_created", "terminal"):
                key = record.type
            elif record.type == "event" and record.payload_type in _RETAINED_PAYLOADS:
                key = record.payload_type
            if key:
                if key in self._retained:
                    raise failure("protocol_error", "duplicate finite response")
                self._retained.add(key)
                self.records.append(record)
        except CoreError as exc:
            self.parse_error = exc
            self.invalid_raw = bytes(raw)
            raise

    def scope(self) -> TurnRef:
        """The call's reference with any identity the records established."""
        d = self.decoder
        return TurnRef(
            d.camp_id or self.ref.camp_id,
            d.session_id or self.ref.session_id,
            d.turn_id or self.ref.turn_id,
            self.ref.idempotency_key,
            self.ref.client_ref,
        )

    def finish(self, exit_code: int) -> CoreError | None:
        if self.parse_error is not None:
            return self.parse_error
        try:
            self.decoder.finish(exit_code)
        except CoreError as exc:
            return exc
        return None


def protocol_call_error(
    operation: str, name: str, ref: TurnRef, cause: CoreError, outcome: Outcome
) -> ObeyError:
    fields: dict[str, Any] = {
        "operation": operation,
        "protocol": ProtocolVersion(name, 1),
        "session": ref.session,
        "turn_id": ref.turn_id,
        "idempotency_key": ref.idempotency_key,
        "client_ref": ref.client_ref,
        "exit_code": outcome.exit_code,
        "stderr_tail": outcome.stderr_tail,
    }
    record = cause.record
    if record is not None:
        fields.update(
            daemon_code=record.daemon_code,
            grpc_code=record.grpc_code,
            details=record.details,
            raw_record=record.raw,
            acceptance_indeterminate=record.acceptance_indeterminate,
            requested_session_id=record.requested_session_id,
            observed_session_id=record.observed_session_id,
            target_turn_id=record.target_turn_id,
            call_id=record.call_id,
            decision_indeterminate=record.decision_indeterminate,
            diagnostics=(
                Diagnostic(
                    record.code, record.message, record.severity, record.daemon_code, record.details
                ),
            ),
        )
    code = cause.code
    if code == "canceled" and outcome.timed_out:
        code = "timeout"
    error = error_for(code, str(cause), **fields)
    error.__cause__ = cause
    if record is not None:
        # Go validatedCLIRecord: only such an error can prove a mutation was refused.
        error._validated_cli_record = True  # type: ignore[attr-defined]
    return error


def decode_status(record: Envelope | None) -> DaemonStatus:
    """Project the PingResponse payload. Raises CoreError ``protocol_error``.

    As Go's ``json.Unmarshal`` into the status struct: a missing record fails,
    a null payload is empty, wrong field types fail, and non-boolean capability
    values are skipped.
    """
    if record is None:
        raise failure("protocol_error", "status response missing")
    payload = record.payload
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise failure("protocol_error", "status payload is not an object")
    texts: dict[str, str] = {}
    for key in ("daemon_version", "version", "hostname"):
        value = payload.get(key)
        if value is not None and not isinstance(value, str):
            raise failure("protocol_error", f"status {key} is not a string")
        texts[key] = value or ""
    capabilities = payload.get("capabilities")
    if capabilities is not None and not isinstance(capabilities, dict):
        raise failure("protocol_error", "status capabilities is not an object")
    features: dict[str, bool] = {}
    for key, value in (capabilities or {}).items():
        if value is None or isinstance(value, bool):
            features[key] = value is True
    return DaemonStatus(
        # Obey names the field daemon_version; Go reads version, which Obey does
        # not send. Deliberate difference: prefer daemon_version.
        version=texts["daemon_version"] or texts["version"],
        hostname=texts["hostname"],
        capabilities_present=capabilities is not None,
        features=frozen_mapping(features),
        raw=record.raw,
    )
