"""Turn state, wait decisions and transcript pages. Ports handles_test.go and history_test.go."""

import json
from typing import Any

import pytest

from obey import SessionRef, TurnRef, TurnState, TurnStatus
from obey._core.errors import CoreError
from obey._core.transcript import decode_transcript_page
from obey._core.turn import (
    canonical_turn_status,
    completed_attempt,
    decode_turn_state,
    wait_step,
)

REF = TurnRef("camp", "session", "turn", "caller-key", "caller-ref")


def turn_doc(**turn: Any) -> bytes:
    base = {"id": "turn", "session_id": "session", "campaign_id": "camp", "status": "completed"}
    return json.dumps({"schema_version": "obey.turn.v1", "turn": {**base, **turn}}).encode()


@pytest.mark.parametrize(
    "status", ["completed", "recovery_required", "historical_unknown", "future_status", "42"]
)
def test_turn_state_exact_scope_numbers_unknown_and_metadata(status: str) -> None:
    data = turn_doc(
        status=status,
        version=9007199254740993,
        latest_attempt={"id": "attempt", "turn_id": "turn"},
        recovery={"reason": "post_dispatch_ambiguous"},
        usage={"tokens_input": 9007199254740993, "tokens_output": 0, "usage_is_incomplete": False},
        future={"unchanged": True},
    )
    state = decode_turn_state(data, REF)
    assert state.status == canonical_turn_status(status)
    assert state.ref == REF
    assert state.version == 9007199254740993
    assert state.usage.input_tokens == 9007199254740993
    assert state.latest_attempt_id == "attempt"
    assert state.usage.complete is True
    assert state.usage.cost_usd_ticks is None
    assert json.loads(state.raw)["turn"]["future"] == {"unchanged": True}
    with pytest.raises(CoreError) as caught:
        decode_turn_state(data, TurnRef("camp", "foreign", "turn"))
    assert caught.value.code == "scope_mismatch"


def test_unknown_status_stays_a_plain_string() -> None:
    assert canonical_turn_status("future_status") == "future_status"
    assert not isinstance(canonical_turn_status("future_status"), TurnStatus)
    assert canonical_turn_status("canceled") is TurnStatus.CANCELLED


@pytest.mark.parametrize(
    "bad",
    [
        turn_doc(version="1"),
        turn_doc(status=5),
        turn_doc(duration_ms=-1),
        turn_doc(id=""),
        turn_doc(latest_attempt={"id": "a", "turn_id": "other"}),
    ],
)
def test_turn_state_rejects_malformed(bad: bytes) -> None:
    with pytest.raises(CoreError):
        decode_turn_state(bad, REF)


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("queued", "watch"),
        ("running", "watch"),
        ("completed", "retained"),
        ("failed", "daemon_error"),
        ("cancelled", "canceled"),
        ("recovery_required", "recovery_required"),
        ("historical_unknown", "result_unavailable"),
        ("future_status", "protocol_error"),
    ],
)
def test_wait_step(status: str, expected: str) -> None:
    state = decode_turn_state(turn_doc(status=status), REF)
    got: str
    try:
        got = wait_step(state)
    except CoreError as exc:
        got = exc.code
    assert got == expected


@pytest.mark.parametrize(
    ("attempt", "valid"),
    [
        ({"id": "a", "turn_id": "turn", "attempt_number": 2, "state": "completed"}, True),
        ({"id": "a", "turn_id": "turn", "attempt_number": 0, "state": "completed"}, False),
        ({"id": "a", "turn_id": "other", "attempt_number": 2, "state": "completed"}, False),
        ({"id": "a", "turn_id": "turn", "attempt_number": 2, "state": "failed"}, False),
        (None, False),
    ],
)
def test_completed_attempt_allows_retries(attempt: Any, valid: bool) -> None:
    state = TurnState(ref=REF, status=TurnStatus.COMPLETED, raw=turn_doc(latest_attempt=attempt))
    if valid:
        assert completed_attempt(state) == "a"
        return
    with pytest.raises(CoreError) as caught:
        completed_attempt(state)
    assert caught.value.code == ("result_unavailable" if attempt is None else "protocol_error")


def test_transcript_exact_scope_raw_and_integers() -> None:
    data = json.dumps(
        {
            "entries": [
                {
                    "id": "e",
                    "session_id": "s",
                    "campaign_id": "c",
                    "sequence_number": "18446744073709551615",
                    "activity_type": "AGENT_COMPLETION",
                    "kind": "completion",
                    "content": "",
                    "turn_id": "t",
                    "attempt_id": "a",
                    "success": False,
                    "metadata_json": '{"future":9007199254740993}',
                    "unknown": True,
                }
            ],
            "page": {"has_more": True, "next_cursor": "opaque+cursor"},
        }
    ).encode()
    page = decode_transcript_page(data, SessionRef("c", "s"))
    entry = page.entries[0]
    assert entry.sequence == 2**64 - 1
    assert entry.success is False
    assert entry.activity_type == "AGENT_COMPLETION"
    assert entry.metadata == {"future": 9007199254740993}
    assert entry.raw["unknown"] is True
    assert (page.has_more, page.next_cursor, page.raw) == (True, "opaque+cursor", data)
    for scope in (SessionRef("wrong", "s"), SessionRef("c", "wrong")):
        with pytest.raises(CoreError) as caught:
            decode_transcript_page(data, scope)
        assert caught.value.code == "scope_mismatch"
