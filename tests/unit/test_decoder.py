"""Decoder state machine.

Ports the internal/protocol codec, transaction, retained and run-state tests.
"""

import json
from typing import Any

import pytest

from conformance_corpus import CORPUS
from obey._core.decoder import Decoder
from obey._core.envelope import decode_envelope
from obey._core.errors import CoreError


def rec(**fields: Any) -> bytes:
    return json.dumps(fields).encode()


def fixture_records(name: str) -> list[dict[str, Any]]:
    data = json.loads((CORPUS / "fixtures" / f"{name}.json").read_bytes())
    records: list[dict[str, Any]] = data["records"]
    return records


def run(decoder: Decoder, records: list[bytes], exit_code: int = 0) -> CoreError | None:
    try:
        for record in records:
            decoder.add(record)
        decoder.finish(exit_code)
    except CoreError as exc:
        return exc
    return None


CREATE = "obey.session.create"
GOOD_CREATE = rec(
    protocol=CREATE,
    version=1,
    type="session_created",
    session_id="known",
    campaign_id="camp",
    payload_type="local.v1.CreateSessionResponse",
    payload={"session": {"id": "known", "campaign_id": "camp"}},
)


@pytest.mark.parametrize(
    "bad",
    [
        rec(
            protocol=CREATE,
            version=1,
            type="error",
            session_id="foreign",
            campaign_id="camp",
            code="indeterminate_creation",
            message="unknown",
            severity="error",
        ),
        rec(
            protocol=CREATE,
            version=1,
            type="error",
            session_id="known",
            campaign_id="foreign",
            code="indeterminate_creation",
            message="unknown",
            severity="error",
        ),
        rec(
            protocol=CREATE,
            version=1,
            type="session_created",
            session_id="foreign",
            campaign_id="camp",
            payload_type="local.v1.CreateSessionResponse",
            payload={"session": {"id": "other", "campaign_id": "camp"}},
        ),
    ],
)
def test_failed_frame_does_not_commit_identity(bad: bytes) -> None:
    d = Decoder(CREATE, 1)
    d.add(GOOD_CREATE)
    with pytest.raises(CoreError):
        d.add(bad)
    assert (d.session_id, d.camp_id, d.created, d.terminal) == ("known", "camp", True, False)
    d.add(
        rec(
            protocol=CREATE,
            version=1,
            type="terminal",
            session_id="known",
            campaign_id="camp",
            status="completed",
            outcome="session_created",
            cleanup="not_owned",
        )
    )
    d.finish(0)


def test_malformed_first_record_establishes_no_identity() -> None:
    d = Decoder(CREATE, 1)
    with pytest.raises(CoreError):
        d.add(
            rec(
                protocol=CREATE,
                version=1,
                type="session_created",
                session_id="untrusted",
                campaign_id="camp",
                payload_type="local.v1.CreateSessionResponse",
                payload={"session": {"id": "other", "campaign_id": "camp"}},
            )
        )
    assert (d.session_id, d.camp_id, d.created) == ("", "", False)


def test_diagnostic_limit_rolls_back_cleanly() -> None:
    raw = rec(
        protocol=CREATE,
        version=1,
        type="error",
        campaign_id="camp",
        code="notice",
        message="warning",
        severity="warning",
    )
    d = Decoder(CREATE, 1, max_diagnostic_bytes=len(raw))
    d.add(raw)
    with pytest.raises(CoreError) as caught:
        d.add(raw)
    assert caught.value.code == "output_limit"
    assert len(d.errors) == 1
    assert d.diagnostic_bytes == len(raw)


def test_validator_failure_rolls_back() -> None:
    def refuse(_: object) -> int:
        raise CoreError("scope_mismatch", "wrong call")

    d = Decoder(CREATE, 1)
    with pytest.raises(CoreError) as caught:
        d.add(GOOD_CREATE, refuse)
    assert caught.value.code == "scope_mismatch"
    assert not d.created


@pytest.mark.parametrize(
    "record",
    [
        rec(protocol="obey.session.run", version=1, type="terminal", status="completed"),
        rec(protocol="obey.session.run", version=1, type="usage"),
    ],
)
def test_run_v1_needs_success_evidence(record: bytes) -> None:
    assert run(Decoder("obey.session.run", 1), [record]) is not None


def test_unknown_record_type_is_preserved_raw() -> None:
    data = rec(protocol="obey.session.run", version=2, type="future", opaque=991)
    r = decode_envelope(data, "obey.session.run", 2)
    assert json.loads(r.raw)["opaque"] == 991


RUN2 = "obey.session.run"


@pytest.mark.parametrize(
    ("record", "code"),
    [
        (rec(protocol=RUN2, version=3, type="event"), "unsupported_protocol"),
        (rec(protocol="obey.session.send", version=2, type="event"), "unsupported_protocol"),
        (rec(protocol=RUN2, version=2, type="terminal", status="paused"), "unsupported_protocol"),
        (rec(protocol=RUN2, version=2, type=""), "protocol_error"),
        (
            rec(protocol=RUN2, version=2, type="event", payload_type="x", payload=[]),
            "protocol_error",
        ),
        (rec(protocol=RUN2, version=2, type="event", payload={}), "protocol_error"),
        (
            rec(protocol=RUN2, version=2, type="error", code="c", message="m", severity="fatal"),
            "protocol_error",
        ),
        (
            rec(
                protocol=RUN2,
                version=2,
                type="terminal",
                status="completed",
                outcome="x",
                cleanup="gone",
            ),
            "protocol_error",
        ),
        (rec(protocol=RUN2, version=2, type="event", session_id=5), "protocol_error"),
        (rec(protocol=RUN2, version="2", type="event"), "protocol_error"),
        (rec(protocol=RUN2, version=2.0, type="event"), "protocol_error"),
        (b"[]", "protocol_error"),
        (b"null", "unsupported_protocol"),
    ],
)
def test_envelope_validation_codes(record: bytes, code: str) -> None:
    with pytest.raises(CoreError) as caught:
        decode_envelope(record, RUN2, 2)
    assert caught.value.code == code


def test_unknown_wrapper_cannot_complete_run() -> None:
    d = Decoder("obey.session.run", 2)
    records = [
        rec(
            protocol="obey.session.run",
            version=2,
            type="session_created",
            session_id="s",
            campaign_id="c",
            payload_type="local.v1.CreateSessionResponse",
            payload={"session": {"id": "s", "campaign_id": "c"}},
        ),
        rec(
            protocol="obey.session.run",
            version=2,
            type="event",
            session_id="s",
            campaign_id="c",
            turn_id="t",
            payload_type="future.Wrapper",
            payload={
                "event": {
                    "type": "AGENT_COMPLETION",
                    "session_id": "s",
                    "turn_id": "t",
                    "completion": {"content": "fake"},
                }
            },
        ),
        rec(
            protocol="obey.session.run",
            version=2,
            type="terminal",
            status="completed",
            outcome="turn_completed",
            cleanup="stopped",
            session_id="s",
            campaign_id="c",
            turn_id="t",
        ),
    ]
    assert run(d, records) is not None


@pytest.mark.parametrize(
    ("name", "payload_type"),
    [
        ("obey.session.attach", "local.v1.AttachSessionResponse"),
        ("obey.observe", "local.v1.WatchAllActivityResponse"),
    ],
)
def test_observation_preserves_multiple_scopes(name: str, payload_type: str) -> None:
    d = Decoder(name, 1)
    for i in range(2):
        r = d.add(
            rec(
                protocol=name,
                version=1,
                type="event",
                session_id=f"s{i}",
                campaign_id="c",
                turn_id=f"t{i}",
                payload_type=payload_type,
                payload={"live": {"session_id": f"s{i}", "turn_id": f"t{i}"}},
            )
        )
        assert (r.session_id, r.turn_id) == (f"s{i}", f"t{i}")
    d.add(
        rec(
            protocol=name,
            version=1,
            type="terminal",
            status="canceled",
            outcome="detached",
            cleanup="not_owned",
        )
    )
    with pytest.raises(CoreError) as caught:
        d.finish(1)
    assert caught.value.code == "canceled"


def test_diagnostic_retention_bound() -> None:
    d = Decoder("obey.session.run", 2, max_diagnostic_bytes=200)
    record = rec(
        protocol="obey.session.run",
        version=2,
        type="error",
        severity="warning",
        code="future",
        message="detail",
    )
    d.add(record)
    with pytest.raises(CoreError) as caught:
        d.add(record)
    assert caught.value.code == "output_limit"


def test_failed_terminal_returns_the_cli_error_record() -> None:
    d = Decoder("obey.session.approve", 1)
    for record in fixture_records("stale_call"):
        d.add(json.dumps(record).encode())
    with pytest.raises(CoreError) as caught:
        d.finish(1)
    assert caught.value.code == "stale_call"
    assert caught.value.record is not None
    assert caught.value.record.severity == "error"


RETAINED_MODES = [
    "valid-empty",
    "wrong-attempt",
    "missing-boundary",
    "terminal-cut",
    "foreign-state",
    "unknown-state",
]


@pytest.mark.parametrize("mode", RETAINED_MODES)
def test_retained_proof_requires_matching_cut_attempt_and_scope(mode: str) -> None:
    records = fixture_records("send_wait_persisted_result")
    state, page, terminal = records[1], records[2], records[3]
    turn = state["payload"]["turn"]
    entry = page["payload"]["entries"][0]
    if mode == "wrong-attempt":
        entry["attempt_id"] = "old"
    elif mode == "missing-boundary":
        entry["sequence_number"] = "9007199254740992"
    elif mode == "terminal-cut":
        terminal["high_water_sequence"] = "9007199254740994"
    elif mode == "foreign-state":
        turn["session_id"] = "foreign"
    elif mode == "unknown-state":
        turn["status"] = 999
    err = run(Decoder("obey.session.send", 1), [json.dumps(r).encode() for r in records])
    assert (err is None) == (mode == "valid-empty"), err


def test_forwarded_attach_keeps_original_target() -> None:
    records = fixture_records("send_wait_persisted_result")
    d = Decoder("obey.session.send", 1)
    d.add(json.dumps(records[0]).encode())
    forwarded: dict[str, Any] = {
        "protocol": "obey.session.send",
        "version": 1,
        "type": "event",
        "payload_type": "local.v1.AttachSessionResponse",
        "campaign_id": "c1",
        "session_id": "successor",
        "requested_session_id": "s1",
        "observed_session_id": "successor",
        "target_turn_id": "t1",
        "turn_id": "sibling",
        "payload": {
            "live": {
                "session_id": "successor",
                "turn_id": "sibling",
                "type": "AGENT_COMPLETION",
                "completion": {"content": "wrong"},
            }
        },
    }
    d.add(json.dumps(forwarded).encode())
    assert (d.session_id, d.turn_id, d.completion) == ("s1", "t1", False)
    forwarded["target_turn_id"] = "foreign"
    with pytest.raises(CoreError):
        d.add(json.dumps(forwarded).encode())
    assert d.turn_id == "t1"


RUN_MODES = [
    "valid",
    "missing-state",
    "wrong-session",
    "second-attempt",
    "missing-attempt-id",
    "running",
    "late-error",
    "failed-finished",
    "approval",
]


def run_event(payload: dict[str, Any]) -> bytes:
    return rec(
        protocol="obey.session.run",
        version=2,
        type="event",
        session_id="s1",
        campaign_id="c1",
        turn_id="t1",
        payload_type="local.v1.SendMessageResponse",
        payload=payload,
    )


@pytest.mark.parametrize("mode", RUN_MODES)
def test_run_v2_requires_original_single_completed_attempt(mode: str) -> None:
    out: list[bytes] = []
    for r in fixture_records("v2_completed"):
        if r.get("payload_type") == "local.v1.GetTurnResponse":
            if mode == "missing-state":
                continue
            turn = r["payload"]["turn"]
            attempt = turn["latest_attempt"]
            if mode == "wrong-session":
                turn["session_id"] = "foreign"
            elif mode == "second-attempt":
                attempt["attempt_number"] = "2"
            elif mode == "missing-attempt-id":
                attempt["id"] = ""
            elif mode == "running":
                turn["status"] = "TURN_RUNNING"
        if r["type"] == "terminal":
            if mode == "failed-finished":
                out.append(
                    run_event(
                        {
                            "event": {
                                "type": "AGENT_TURN_FINISHED",
                                "session_id": "s1",
                                "turn_id": "t1",
                                "turn_finished": {"status": "TURN_FAILED"},
                            }
                        }
                    )
                )
            elif mode == "approval":
                out.append(
                    run_event(
                        {
                            "event": {
                                "type": "AGENT_APPROVAL_REQUEST",
                                "session_id": "s1",
                                "turn_id": "t1",
                                "approval_request": {"call_id": "call"},
                            }
                        }
                    )
                )
            elif mode == "late-error":
                out.append(
                    run_event(
                        {
                            "event": {
                                "type": "AGENT_ERROR",
                                "session_id": "s1",
                                "turn_id": "t1",
                                "error": {"code": 42, "message": "late"},
                            }
                        }
                    )
                )
        out.append(json.dumps(r).encode())
    err = run(Decoder("obey.session.run", 2), out)
    assert (err is None) == (mode == "valid"), err
    if mode == "approval":
        assert err is not None
        assert err.code == "approval_required"


def test_owned_receipt_with_queued_predecessor_is_unexpected_queue() -> None:
    d = Decoder("obey.session.run", 2)
    d.add(json.dumps(fixture_records("v2_completed")[0]).encode())
    with pytest.raises(CoreError) as caught:
        d.add(
            run_event({"accepted": {"turn_id": "t1", "status": "TURN_QUEUED", "queue_position": 1}})
        )
    assert caught.value.code == "unexpected_queue"


def test_required_receipt_must_precede_activity() -> None:
    d = Decoder("obey.session.run", 2, require_acceptance=True)
    d.add(json.dumps(fixture_records("v2_completed")[0]).encode())
    with pytest.raises(CoreError):
        d.add(
            run_event(
                {
                    "event": {
                        "type": "AGENT_MESSAGE_DELTA",
                        "session_id": "s1",
                        "turn_id": "t1",
                        "message_delta": {"content": "x"},
                    }
                }
            )
        )


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("nonzero_completed", "completed terminal with nonzero exit"),
        ("trailing_record", "record after terminal"),
        ("duplicate_terminal", "record after terminal"),
        ("contradictory_identity", "event identity mismatch"),
        ("missing_terminal", "terminal missing"),
        ("unknown_terminal_status", "unknown terminal status"),
        ("unknown_protocol_version", "unexpected protocol or version"),
    ],
)
def test_corpus_failures_fail_for_the_named_reason(name: str, message: str) -> None:
    data = json.loads((CORPUS / "fixtures" / f"{name}.json").read_bytes())
    version = 1 if data["schema"] == "run-v1" else 2
    err = run(
        Decoder("obey.session.run", version),
        [json.dumps(r).encode() for r in data["records"]],
        data["exit_code"],
    )
    assert err is not None
    assert (err.code, err.message) == (data["expected"], message)


def test_duplicate_live_completion_is_rejected() -> None:
    records = fixture_records("v2_completed")
    completion = next(
        r
        for r in records
        if r.get("payload", {}).get("event", {}).get("type") == "AGENT_COMPLETION"
    )
    d = Decoder("obey.session.run", 2)
    for r in records[: records.index(completion) + 1]:
        d.add(json.dumps(r).encode())
    with pytest.raises(CoreError) as caught:
        d.add(json.dumps(completion).encode())
    assert caught.value.message == "duplicate completion"
