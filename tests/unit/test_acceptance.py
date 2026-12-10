"""Receipt identity and acceptance decoding. Ports the scope cases of send_test.go."""

import json
from typing import Any

import pytest

from obey import Limits
from obey._core.acceptance import decode_acceptance, receipt_identity
from obey._core.envelope import parse_envelope
from obey._core.errors import CoreError


def receipt(camp: str, session: str, outer: str, inner: str, status: str, **extra: Any) -> bytes:
    return json.dumps(
        {
            "protocol": "obey.session.send",
            "version": 1,
            "type": "event",
            "campaign_id": camp,
            "session_id": session,
            "turn_id": outer,
            "payload_type": "local.v1.SendMessageResponse",
            "payload": {"accepted": {"turn_id": inner, "status": status}},
            **extra,
        }
    ).encode()


@pytest.mark.parametrize(
    ("camp", "session", "outer", "inner", "known"),
    [
        ("camp", "session", "turn", "turn", True),
        ("foreign", "session", "turn", "turn", False),
        ("camp", "foreign", "turn", "turn", False),
        ("camp", "session", "foreign", "turn", False),
        ("camp", "session", "", "turn", True),
        ("camp", "session", "turn", " ", False),
    ],
)
def test_receipt_identity_needs_exact_scope_but_not_a_known_status(
    camp: str, session: str, outer: str, inner: str, known: bool
) -> None:
    record = parse_envelope(receipt(camp, session, outer, inner, "FUTURE_STATUS"))
    got = receipt_identity(record, "camp", "session", "key", "ref")
    assert got == ("turn" if known else "")


def test_receipt_identity_rejects_foreign_key_or_ref_and_other_variants() -> None:
    for extra in ({"idempotency_key": "other"}, {"client_ref": "other"}):
        record = parse_envelope(receipt("camp", "session", "turn", "turn", "TURN_QUEUED", **extra))
        assert receipt_identity(record, "camp", "session", "key", "ref") == ""
    data = json.loads(receipt("camp", "session", "turn", "turn", "TURN_QUEUED"))
    data["payload"]["event"] = None
    record = parse_envelope(json.dumps(data).encode())
    assert receipt_identity(record, "camp", "session", "key", "ref") == ""


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"accepted": None},
        {"accepted": {"turn_id": "t", "status": "FUTURE"}},
        {"accepted": {"turn_id": "", "status": "TURN_QUEUED"}},
        {"accepted": {"turn_id": "t", "status": "TURN_QUEUED"}, "queued": {}},
        {"accepted": {"turn_id": "t", "status": "TURN_QUEUED", "queue_position": -1}},
    ],
)
def test_acceptance_requires_one_typed_receipt(payload: Any) -> None:
    with pytest.raises(CoreError):
        decode_acceptance(payload)


def test_acceptance_keeps_unknown_fields_raw() -> None:
    accepted = decode_acceptance(
        {"accepted": {"turn_id": "turn", "status": "TURN_QUEUED", "future": {"zero": 0}}}
    )
    assert accepted.queue_position is None
    assert accepted.raw["future"] == {"zero": 0}


def test_limits_defaults_and_negative_values() -> None:
    assert Limits().normalized() == Limits(
        max_record_bytes=64 << 20,
        max_result_bytes=64 << 20,
        max_shutdown_bytes=64 << 20,
        stderr_tail_bytes=64 << 10,
        event_queue_size=16,
        shutdown_grace=10.0,
    )
    assert Limits(event_queue_size=2).normalized().event_queue_size == 2
    with pytest.raises(ValueError, match="negative"):
        Limits(shutdown_grace=-1).normalized()
