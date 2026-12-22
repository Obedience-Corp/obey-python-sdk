"""Result assembly and error classification. Ports pkg/obey/result_test.go."""

import json
from typing import Any

import pytest

from conformance_corpus import CORPUS
from obey import CleanupDisposition, ObeyTimeoutError
from obey._core.errors import CoreError
from obey._core.result import Outcome, ResultBuilder


def rec(**fields: Any) -> bytes:
    return json.dumps(fields).encode()


def v1_success() -> list[bytes]:
    f = json.loads((CORPUS / "fixtures" / "v1_success.json").read_bytes())
    return [json.dumps(r).encode() for r in f["records"]]


def built(
    records: list[bytes], protocol: str = "obey.session.run", version: int = 1
) -> ResultBuilder:
    b = ResultBuilder(protocol, version)
    for r in records:
        b.add(r)
    return b


def test_content_bound_keeps_partial_identity() -> None:
    b = ResultBuilder("obey.session.run", 1, max_bytes=3)
    b.add(
        rec(
            protocol="obey.session.run",
            version=1,
            type="session_created",
            session_id="s",
            campaign_id="c",
        )
    )
    with pytest.raises(CoreError) as caught:
        b.add(
            rec(
                protocol="obey.session.run",
                version=1,
                type="assistant_content",
                session_id="s",
                content="four",
                final=True,
            )
        )
    result, err = b.finish(Outcome(exit_code=9, stderr_tail="tail", canceled=True), caught.value)
    assert err is not None
    assert err.code == "output_limit"
    assert result.session.session_id == "s"
    assert (err.exit_code, err.stderr_tail) == (9, "tail")
    assert err.partial == result


def test_unknown_error_details_and_retry_identity_survive() -> None:
    b = built(
        [
            rec(
                protocol="obey.session.send",
                version=1,
                type="error",
                severity="error",
                code="future_code",
                message="precise daemon reason",
                daemon_code=991,
                grpc_code="PermissionDenied",
                details={"opaque": 9007199254740993},
                idempotency_key="key",
                client_ref="ref",
                acceptance_indeterminate=True,
            ),
            rec(
                protocol="obey.session.send",
                version=1,
                type="terminal",
                status="failed",
                outcome="indeterminate",
                cleanup="not_owned",
            ),
        ],
        "obey.session.send",
    )
    _, err = b.finish(Outcome(exit_code=17, canceled=True))
    assert err is not None
    assert err.code == "future_code"
    assert err.daemon_code == 991
    assert err.grpc_code == "PermissionDenied"
    assert err.idempotency_key == "key"
    assert err.client_ref == "ref"
    assert err.acceptance_indeterminate
    assert err.details == {"opaque": 9007199254740993}
    assert isinstance(err.__cause__, CoreError)
    assert err.raw_record is not None
    assert json.loads(err.raw_record)["code"] == "future_code"


def test_indeterminate_receipt_preserves_retry_identity() -> None:
    b = built(
        [
            rec(
                protocol="obey.session.send",
                version=1,
                type="event",
                session_id="s",
                campaign_id="c",
                turn_id="t",
                idempotency_key="original-key",
                client_ref="job",
                payload_type="local.v1.SendMessageResponse",
                payload={"accepted": {"turn_id": "t", "status": "TURN_RUNNING"}},
            )
        ],
        "obey.session.send",
    )
    result, err = b.finish(Outcome(exit_code=5))
    assert err is not None
    assert err.code == "indeterminate_acceptance"
    assert (err.idempotency_key, err.client_ref) == ("original-key", "job")
    assert err.acceptance_indeterminate
    assert result.turn_id == "t"


@pytest.mark.parametrize(
    ("outcome", "code"),
    [
        (Outcome(exit_code=0, canceled=True, output_limit=True), "output_limit"),
        (
            Outcome(exit_code=0, canceled=True, failure=OSError("distinct read failure")),
            "protocol_error",
        ),
    ],
)
def test_completion_does_not_mask_transport_failure(outcome: Outcome, code: str) -> None:
    _, err = built(v1_success()).finish(outcome)
    assert err is not None
    assert err.code == code


def test_completion_supersedes_cancellation_alone() -> None:
    result, err = built(v1_success()).finish(Outcome(exit_code=0, canceled=True))
    assert err is None
    assert result.text != ""


def test_caller_deadline_normalizes_cli_canceled() -> None:
    b = built(
        [
            rec(
                protocol="obey.session.run",
                version=1,
                type="session_created",
                session_id="s",
                campaign_id="c",
            ),
            rec(
                protocol="obey.session.run",
                version=1,
                type="error",
                session_id="s",
                code="canceled",
                message="CLI received SIGTERM",
            ),
            rec(
                protocol="obey.session.run",
                version=1,
                type="terminal",
                session_id="s",
                status="canceled",
            ),
        ]
    )
    result, err = b.finish(Outcome(exit_code=1, timed_out=True))
    assert isinstance(err, ObeyTimeoutError)
    assert result.cleanup == CleanupDisposition.STOPPED
    assert result.diagnostics[0].code == "canceled"


def test_missing_terminal_after_deadline_is_timeout() -> None:
    b = built(v1_success()[:2])
    _, err = b.finish(Outcome(exit_code=-15, timed_out=True))
    assert isinstance(err, ObeyTimeoutError)


def test_nested_and_outer_diagnostics_share_retention_budget() -> None:
    b = ResultBuilder("obey.session.run", 2)
    created = rec(
        protocol="obey.session.run",
        version=2,
        type="session_created",
        campaign_id="c",
        session_id="s",
        payload_type="local.v1.CreateSessionResponse",
        payload={"session": {"id": "s", "campaign_id": "c"}},
    )
    nested = rec(
        protocol="obey.session.run",
        version=2,
        type="event",
        campaign_id="c",
        session_id="s",
        turn_id="t",
        payload_type="local.v1.SendMessageResponse",
        payload={
            "event": {
                "session_id": "s",
                "turn_id": "t",
                "type": "AGENT_ERROR",
                "error": {"code": 42, "message": "small nested"},
            }
        },
    )
    outer = rec(
        protocol="obey.session.run",
        version=2,
        type="error",
        campaign_id="c",
        session_id="s",
        turn_id="t",
        code="notice",
        severity="warning",
        message="small outer",
    )
    b.decoder.max_diagnostic_bytes = len(nested) * 2 + len(outer) - 1
    for r in (created, nested, outer):
        b.add(r)
    with pytest.raises(CoreError) as caught:
        b.add(nested)
    result, err = b.finish(Outcome(exit_code=1), caught.value)
    assert err is not None
    assert err.code == "output_limit"
    assert len(result.diagnostics) == 2
    assert err.raw_record == nested


def test_error_without_established_session_has_no_session() -> None:
    _, err = ResultBuilder("obey.session.run", 1).finish(Outcome(exit_code=1))
    assert err is not None
    assert err.session is None


def test_lone_surrogate_content_counts_like_go_replacement() -> None:
    b = ResultBuilder("obey.session.run", 1, max_bytes=2)
    b.add(
        rec(
            protocol="obey.session.run",
            version=1,
            type="session_created",
            session_id="s",
            campaign_id="c",
        )
    )
    with pytest.raises(CoreError) as caught:
        b.add(
            b'{"protocol":"obey.session.run","version":1,"type":"assistant_content",'
            b'"session_id":"s","content":"\\ud800","final":true}'
        )
    assert caught.value.code == "output_limit"


@pytest.mark.parametrize("latency", [2**63 - 1, -(2**63), 9_223_372_036_855])
def test_latency_outside_duration_range_is_a_protocol_error(latency: int) -> None:
    b = ResultBuilder("obey.session.run", 1)
    b.add(
        rec(
            protocol="obey.session.run",
            version=1,
            type="session_created",
            session_id="s",
            campaign_id="c",
        )
    )
    b.add(
        rec(
            protocol="obey.session.run",
            version=1,
            type="assistant_content",
            session_id="s",
            content="Done",
            final=True,
        )
    )
    usage = rec(
        protocol="obey.session.run",
        version=1,
        type="usage",
        session_id="s",
        input_tokens=1,
        output_tokens=1,
        cached_tokens=0,
        latency_ms=latency,
    )
    with pytest.raises(CoreError) as caught:
        b.add(usage)
    assert caught.value.code == "protocol_error"
    result, err = b.finish(Outcome(exit_code=0), caught.value)
    assert err is not None
    assert err.code == "protocol_error"
    assert err.partial == result
    assert (result.session.session_id, result.text) == ("s", "Done")


def test_latency_at_the_go_bound_decodes() -> None:
    bound = ((1 << 63) - 1) // 1_000_000
    records = v1_success()
    usage = next(i for i, r in enumerate(records) if json.loads(r)["type"] == "usage")
    record = json.loads(records[usage])
    record["latency_ms"] = bound
    records[usage] = json.dumps(record).encode()
    result, err = built(records).finish(Outcome(exit_code=0))
    assert err is None
    assert result.usage.latency.total_seconds() * 1000 == pytest.approx(bound)


def v2_with_completion(**extra: str) -> list[bytes]:
    f = json.loads((CORPUS / "fixtures" / "v2_completed.json").read_bytes())
    out = []
    for r in f["records"]:
        event = r.get("payload", {}).get("event")
        if event is not None and event.get("type") == "AGENT_COMPLETION":
            event["completion"].update(extra)
        out.append(json.dumps(r).encode())
    return out


def test_result_names_pool_member_and_node() -> None:
    b = built(v2_with_completion(pool_member="laptop", node="studio"), version=2)
    assert (b.result.pool_member, b.result.node) == ("laptop", "studio")
    assert b.event is not None
    plain = built(v2_with_completion(), version=2)
    assert (plain.result.pool_member, plain.result.node) == ("", "")


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"pool_member": "laptop", "node": "studio"}, ("laptop", "studio")),
        ({"node": "local"}, ("", "local")),
        ({}, ("", "")),
    ],
)
def test_run_v1_usage_names_pool_member_and_node(
    fields: dict[str, str], expected: tuple[str, str]
) -> None:
    records = [json.loads(r) for r in v1_success()]
    for r in records:
        if r["type"] == "usage":
            r.update(fields)
    result, err = built([json.dumps(r).encode() for r in records]).finish(Outcome(exit_code=0))
    assert err is None
    assert (result.pool_member, result.node) == expected
