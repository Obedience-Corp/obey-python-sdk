"""Typed send acceptance receipts, ported from internal/protocol/acceptance.go."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from obey._core import _json as j
from obey._core.envelope import SEND, Envelope
from obey._core.errors import CoreError, failure

TURN_STATUSES = frozenset(
    {
        "TURN_QUEUED",
        "TURN_RUNNING",
        "TURN_COMPLETED",
        "TURN_FAILED",
        "TURN_CANCELLED",
        "TURN_RECOVERY_REQUIRED",
        "TURN_HISTORICAL_UNKNOWN",
    }
)


@dataclass(frozen=True, slots=True)
class AcceptedTurn:
    turn_id: str
    status: str
    queue_position: int | None
    deduplicated: bool
    raw: Any


def _valid_turn_id(turn_id: str) -> bool:
    return turn_id.strip() != "" and "\x00" not in turn_id


def decode_acceptance(payload: Any) -> AcceptedTurn:
    """Decode the ``accepted`` arm of a SendMessageResponse payload object."""
    wrapper = j.document(payload, "send response")
    accepted = wrapper.get("accepted")
    if accepted is None:
        raise failure("protocol_error", "typed acceptance receipt missing")
    if any(key in wrapper for key in ("event", "queued", "undelivered_note")):
        raise failure("protocol_error", "multiple SendMessageResponse variants")
    a = j.document(accepted, "accepted turn")
    turn = AcceptedTurn(
        turn_id=j.string(a, "turn_id"),
        status=j.string(a, "status"),
        queue_position=j.opt_number(a, "queue_position", j.UINT32),
        deduplicated=j.boolean(a, "deduplicated"),
        raw=accepted,
    )
    if not _valid_turn_id(turn.turn_id):
        raise failure("protocol_error", "receipt turn ID missing")
    if turn.status not in TURN_STATUSES:
        raise failure("protocol_error", "unsupported acceptance status")
    return turn


def receipt_identity(record: Envelope, camp: str, session: str, key: str, client_ref: str) -> str:
    """The turn ID a structurally scoped receipt names, or "".

    Deliberately weaker than successful acceptance: it identifies a durable
    turn even when the receipt status or metadata is unknown.
    """
    if (
        record.protocol != SEND
        or record.version != 1
        or record.type != "event"
        or record.payload_type != "local.v1.SendMessageResponse"
        or record.camp_id != camp
        or record.session_id != session
    ):
        return ""
    if (record.idempotency_key not in ("", key)) or (record.client_ref not in ("", client_ref)):
        return ""
    try:
        wrapper = j.document(record.payload, "send response")
        accepted = j.opt_obj(wrapper, "accepted")
        turn_id = j.string(accepted, "turn_id") if accepted is not None else ""
    except CoreError:
        return ""
    if accepted is None or not _valid_turn_id(turn_id):
        return ""
    if any(key in wrapper for key in ("event", "queued", "undelivered_note")):
        return ""
    if record.turn_id not in ("", turn_id):
        return ""
    return turn_id
