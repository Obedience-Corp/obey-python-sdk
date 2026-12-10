"""Session, turn and control decoding, ported from the Go SDK's send_test.go,
controls_test.go and handles_test.go.

Operations are generators of process effects; a test that only calls ``next``
proves the operation failed before asking for any child process.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from typing import Any

import pytest

from obey import (
    ApprovalDecision,
    Client,
    ObeyError,
    SendOptions,
    SessionOptions,
    SessionRef,
    TurnRef,
    TurnStatus,
)
from obey._core import session as core
from obey._core.envelope import decode_envelope
from obey._core.errors import CoreError
from obey._files import MAX_SEND_BYTES
from obey._session_ops import ATTACH, SessionOps

REF = SessionRef("camp", "session")
TURN = TurnRef("camp", "session", "turn", "key")


@pytest.fixture
def client() -> Iterator[Client]:
    # The interpreter stands in for the binary; no test here starts a process.
    c = Client(sys.executable)
    yield c
    c.close()


def ops(client: Client) -> SessionOps:
    return client._sessions


def first_effect_error(op: Any) -> ObeyError:
    with pytest.raises(ObeyError) as caught:
        next(op)
    return caught.value


def test_send_options_own_key_and_validation_before_spawn(client: Client) -> None:
    options = SendOptions(files=("original",), mode="plan", model="chosen", client_ref="ref")
    prepared, problem = core.prepare_send(options)
    assert problem == ""
    assert len(prepared.idempotency_key) == 32
    assert options.idempotency_key == ""
    invalid = [
        SendOptions(idempotency_key=" edge"),
        SendOptions(idempotency_key="x" * 129),
        SendOptions(client_ref="x" * 65),
        SendOptions(mode="stop"),
        SendOptions(mode="unknown"),
        SendOptions(model=" "),
    ]
    for case in invalid:
        assert core.prepare_send(case)[1], case
    for mode in ("", "autonomous", "supervised", "plan", "discussion", "fest", "vendor:p/v:s"):
        assert core.prepare_send(SendOptions(mode=mode))[1] == ""
    for prompt in ("", "x" * (MAX_SEND_BYTES + 1)):
        error = first_effect_error(ops(client).send(REF, prompt, SendOptions(), None))
        assert error.code == "invalid_input"
        assert error.idempotency_key
        assert not error.acceptance_indeterminate
    largest = ops(client).send(REF, "x" * MAX_SEND_BYTES, SendOptions(), None)
    assert next(largest) is not None
    largest.close()
    assert MAX_SEND_BYTES == 6 << 20


def send_record(camp: str, session: str, outer: str, inner: str) -> bytes:
    record = {
        "protocol": "obey.session.send",
        "version": 1,
        "type": "event",
        "campaign_id": camp,
        "session_id": session,
        "turn_id": outer,
        "payload_type": "local.v1.SendMessageResponse",
        "payload": {"accepted": {"turn_id": inner, "status": "FUTURE_STATUS"}},
    }
    return json.dumps(record).encode()


@pytest.mark.parametrize(
    ("camp", "session", "outer", "known"),
    [
        ("camp", "session", "turn", True),
        ("foreign", "session", "turn", False),
        ("camp", "foreign", "turn", False),
        ("camp", "session", "foreign", False),
    ],
)
def test_partial_identity_is_not_successful_acceptance(
    client: Client, camp: str, session: str, outer: str, known: bool
) -> None:
    ref = TurnRef("camp", "session", "", "original-key", "original-ref")
    cause = ObeyError(
        "protocol_error",
        operation="session.send",
        exit_code=0,
        raw_record=send_record(camp, session, outer, "turn"),
    )
    error = ops(client)._send_failure(ref, cause)
    assert error.code == "indeterminate_acceptance"
    assert error.acceptance_indeterminate
    assert error.idempotency_key == "original-key"
    assert error.client_ref == "original-ref"
    assert error.turn_id == ("turn" if known else None)


def test_later_invalid_frame_keeps_the_known_turn(client: Client) -> None:
    ref = TurnRef("camp", "session", "original-turn", "key")
    cause = ObeyError(
        "protocol_error", raw_record=send_record("camp", "session", "foreign", "foreign")
    )
    error = ops(client)._send_failure(ref, cause)
    assert error.turn_id == "original-turn"
    assert error.acceptance_indeterminate


def test_control_turn_snapshot_exact_and_scoped() -> None:
    raw = {
        "id": "turn",
        "session_id": "session",
        "campaign_id": "camp",
        "status": "TURN_RECOVERY_REQUIRED",
        "version": "9007199254740993",
        "requested_model": "selected",
        "latest_attempt": {"id": "attempt", "turn_id": "turn"},
        "usage": {"tokens_input": "9007199254740993", "cost_usd_ticks": "9007199254740993"},
        "recovery": {"reason": "post_dispatch_ambiguous"},
    }
    state = core.control_turn(raw, TURN)
    assert state.version == 9007199254740993
    assert state.usage.input_tokens == 9007199254740993
    assert state.usage.cost_usd_ticks == 9007199254740993
    assert state.ref == TURN
    assert state.status == TurnStatus.RECOVERY_REQUIRED
    assert state.recovery_required
    assert state.recovery_reason == "post_dispatch_ambiguous"
    assert state.latest_attempt_id == "attempt"
    assert state.requested_model == "selected"
    foreign = [
        {"id": "other", "session_id": "session", "campaign_id": "camp", "status": "TURN_COMPLETED"},
        {"id": "turn", "session_id": "other", "campaign_id": "camp", "status": "TURN_COMPLETED"},
        {
            "id": "turn",
            "session_id": "session",
            "campaign_id": "camp",
            "status": "TURN_COMPLETED",
            "latest_attempt": {"turn_id": "other"},
        },
    ]
    for case in foreign:
        with pytest.raises(CoreError) as caught:
            core.control_turn(case, TURN)
        assert caught.value.code == "scope_mismatch"


def test_cancel_acknowledgement_status_must_be_known() -> None:
    assert core.cancel_response({"status": "TURN_CANCELLED"})[0] == TurnStatus.CANCELLED
    with pytest.raises(CoreError) as caught:
        core.cancel_response({"status": 999})
    assert caught.value.code == "protocol_error"


def test_handles_reject_blank_identity_without_spawn(client: Client) -> None:
    blank_turns = [
        TurnRef("", "", ""),
        TurnRef("camp", "", ""),
        TurnRef("", "session", ""),
        TurnRef("camp", "session", ""),
    ]
    for turn in blank_turns:
        assert first_effect_error(ops(client).open_turn(turn, None)).code == "invalid_input"
    for session in (SessionRef("", ""), SessionRef("camp", ""), SessionRef("", "session")):
        assert first_effect_error(ops(client).open_session(session, None)).code == "invalid_input"


def test_closed_client_precedes_validation_without_spawn(client: Client) -> None:
    client.close()
    sessions = ops(client)
    calls = [
        sessions.open_turn(TurnRef("", "", ""), None),
        sessions.open_turn(TURN, None),
        sessions.open_session(SessionRef("", ""), None),
        sessions.create_session(SessionOptions(), None),
        sessions.create_session(SessionOptions(provider="p", model="m", camp="c"), None),
        sessions.pending_approvals(REF, None),
        sessions.respond_approval(REF, ApprovalDecision(call_id="", approve=True), None),
        sessions.stop(REF, None),
        sessions.cancel(TURN, None),
        sessions.send(REF, "", SendOptions(), None),
    ]
    for op in calls:
        assert first_effect_error(op).code == "closed_client"


def attach(payload: Any, **fields: Any) -> Any:
    record = {
        "protocol": "obey.session.attach",
        "version": 1,
        "type": "event",
        "payload_type": "local.v1.AttachSessionResponse",
        "payload": payload,
        "campaign_id": "camp",
        "session_id": "session",
        "requested_session_id": "session",
        **fields,
    }
    if payload is None:
        del record["payload"], record["payload_type"]
    return decode_envelope(json.dumps(record).encode(), ATTACH, 1)


def test_wait_observation_scope_and_marker() -> None:
    result = core.WaitResult(TURN)
    marker = {"marker": {"type": core.BACKFILL_COMPLETE}}
    assert core.wait_observation(attach(marker), TURN, result)
    assert not core.wait_observation(attach({"marker": {"type": "OTHER"}}), TURN, result)
    redirected = attach(marker, session_id="next", observed_session_id="next")
    assert core.wait_observation(redirected, TURN, result)
    assert result.observed_session_id == "next"
    foreign = [
        attach(marker, campaign_id="other"),
        attach(marker, requested_session_id="other"),
        attach(marker, observed_session_id="other"),
        attach({"live": {"session_id": "session", "turn_id": "other"}}, turn_id="turn"),
    ]
    for record in foreign:
        with pytest.raises(CoreError) as caught:
            core.wait_observation(record, TURN, result)
        assert caught.value.code == "scope_mismatch"
    with pytest.raises(CoreError) as ended:
        core.wait_observation(
            attach(
                None, type="terminal", status="canceled", outcome="detached", cleanup="not_owned"
            ),
            TURN,
            result,
        )
    assert ended.value.code == "incomplete_stream"
