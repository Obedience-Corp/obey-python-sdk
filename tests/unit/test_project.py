"""Event projection. Ports pkg/obey/payload_test.go."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from obey import EventKind, TurnStatus
from obey._core.envelope import Envelope
from obey._core.errors import CoreError
from obey._core.project import project_record, timer_fired_projection, timer_projection
from obey._types import Event

SEND = "local.v1.SendMessageResponse"
ATTACH = "local.v1.AttachSessionResponse"


def project(payload_type: str, payload: Any, turn_id: str = "t") -> Event:
    r = Envelope(
        protocol="obey.session.attach",
        version=1,
        type="event",
        payload_type=payload_type,
        session_id="s",
        camp_id="c",
        turn_id=turn_id,
        payload=payload,
    )
    return project_record(r)


def activity(event_type: Any, **arms: Any) -> dict[str, Any]:
    return {"event": {"session_id": "s", "turn_id": "t", "type": event_type, **arms}}


def test_completion_keeps_exact_numbers() -> None:
    e = project(
        SEND,
        activity(
            "AGENT_COMPLETION",
            durable_sequence="9007199254740993",
            completion={
                "content": "",
                "tokens_input": 3,
                "tokens_output": 2,
                "cached_tokens": "9007199254740993",
                "latency_ms": "12",
                "total_cost_usd_ticks": "10000000000",
                "cost_is_partial": False,
            },
        ),
    )
    assert e.kind == EventKind.COMPLETION
    assert e.completion is not None
    assert e.completion.text == ""
    assert e.completion.usage.cached_tokens == 9007199254740993
    assert e.completion.usage.cost_usd_ticks == 10000000000
    assert e.completion.usage.latency == timedelta(milliseconds=12)
    assert e.durable_sequence == 9007199254740993


@pytest.mark.parametrize(
    ("event_type", "arm", "kind"),
    [
        ("AGENT_MESSAGE_DELTA", {"message_delta": {"content": "chunk"}}, EventKind.MESSAGE_DELTA),
        (
            "AGENT_TOOL_CALL",
            {"tool_call": {"call_id": "call", "tool_name": "tool", "arguments": "{}"}},
            EventKind.TOOL_CALL,
        ),
        (
            "AGENT_TOOL_RESULT",
            {"tool_result": {"call_id": "call", "result": "value", "success": False}},
            EventKind.TOOL_RESULT,
        ),
        (
            "AGENT_APPROVAL_REQUEST",
            {"approval_request": {"call_id": "call", "tool_name": "tool", "arguments": "{}"}},
            EventKind.APPROVAL,
        ),
    ],
)
def test_known_activity_kinds(event_type: str, arm: dict[str, Any], kind: EventKind) -> None:
    assert project(SEND, activity(event_type, **arm)).kind == kind


def test_unknown_enum_is_never_promoted() -> None:
    e = project(SEND, activity(999, completion={"content": "not evidence"}))
    assert e.kind == EventKind.UNKNOWN
    assert e.completion is None
    assert e.raw_payload is not None


def test_marker_backfill_history_and_drop_stay_distinct() -> None:
    marker = project(
        ATTACH,
        {
            "marker": {
                "type": "ATTACH_MARKER_TYPE_BACKFILL_COMPLETE",
                "high_water_sequence": "0",
                "snapshot_version": "9007199254740993",
                "queue": [
                    {
                        "turn_id": "queued",
                        "position": 0,
                        "status": "TURN_QUEUED",
                        "turn_version": "9007199254740993",
                    }
                ],
                "pending_approval_records": [
                    {
                        "session_id": "s",
                        "campaign_id": "c",
                        "request": {"call_id": "call", "tool_name": "tool"},
                        "requested_at": "2026-10-27T20:00:00Z",
                        "expires_at": "2026-10-27T20:01:00Z",
                    }
                ],
            }
        },
    )
    assert marker.kind == EventKind.MARKER
    assert marker.marker is not None
    assert marker.marker.high_water_sequence == 0
    assert marker.marker.snapshot_version == 9007199254740993
    assert marker.marker.queue[0].status == TurnStatus.QUEUED
    assert marker.marker.pending_approvals[0].expires_at == datetime(
        2026, 10, 27, 20, 1, tzinfo=UTC
    )
    backfill = project(
        ATTACH,
        {
            "backfill": {
                "id": "entry",
                "session_id": "s",
                "campaign_id": "c",
                "sequence_number": "12",
                "turn_id": "t",
                "attempt_id": "a",
                "kind": "completion",
                "activity_type": "AGENT_COMPLETION",
                "content": "old",
            }
        },
    )
    assert backfill.kind == EventKind.BACKFILL
    assert backfill.completion is None
    assert backfill.backfill is not None
    assert backfill.backfill.sequence == 12
    drop = project(
        "local.v1.WatchAllActivityResponse",
        {
            "event": {
                "session_id": "s",
                "sequence_number": "999",
                "durable_sequence": "0",
                "dropped_count": "9007199254740993",
                "meta_event": "META_EVENT_KEEPALIVE",
            }
        },
    )
    assert drop.kind == EventKind.DROP
    assert drop.durable_sequence is None
    assert drop.dropped_count == 9007199254740993
    history = project(
        "local.v1.ListRecentActivityResponse",
        {
            "events": [
                {
                    "id": "history",
                    "session_id": "other",
                    "campaign_id": "c",
                    "sequence_number": "9007199254740993",
                    "activity_type": 999,
                    "kind": "future",
                    "message": "raw",
                }
            ],
            "page": {"has_more": True, "next_cursor": "opaque"},
        },
    )
    assert history.history is not None
    assert history.history.has_more
    assert history.history.next_cursor == "opaque"
    assert history.history.entries[0].sequence == 9007199254740993
    assert history.history.entries[0].activity_type == "999"


@pytest.mark.parametrize(
    "payload",
    [
        activity("AGENT_COMPLETION"),
        activity("AGENT_ERROR"),
        {
            "event": {
                "session_id": "foreign",
                "turn_id": "t",
                "type": "AGENT_COMPLETION",
                "completion": {},
            }
        },
        activity("AGENT_COMPLETION", completion={}, message_delta={}),
        activity("AGENT_COMPLETION", completion={}, turn_finished={"status": "TURN_COMPLETED"}),
        activity("AGENT_COMPLETION", completion={"latency_ms": -1}),
        activity("AGENT_COMPLETION", completion={"tokens_input": 1.5}),
        {"accepted": {"turn_id": "t", "status": "TURN_RUNNING"}, "event": {}},
        {"accepted": {"turn_id": "other", "status": "TURN_RUNNING"}},
    ],
)
def test_known_malformed_payloads_fail(payload: Any) -> None:
    with pytest.raises(CoreError) as caught:
        project(SEND, payload)
    assert caught.value.code == "protocol_error"


@pytest.mark.parametrize(
    "event_type",
    [
        "AGENT_TURN_STARTED",
        "AGENT_TURN_FINISHED",
        "AGENT_QUEUE_CHANGED",
        "AGENT_PLAN_STATE",
        "AGENT_EXIT_PLAN_MODE_NOTICE",
        "AGENT_ADMISSION_WAITING",
        "AGENT_COMPACTION",
        "AGENT_OPERATOR_PROMPT",
    ],
)
def test_lifecycle_types_need_their_arm(event_type: str) -> None:
    with pytest.raises(CoreError):
        project(SEND, activity(event_type))


def test_unknown_attach_arm_survives() -> None:
    e = project(ATTACH, {"future": {"completion": {"content": "not inference"}}})
    assert e.kind == EventKind.UNKNOWN
    assert e.completion is None


def test_error_activity_gets_a_message_and_daemon_code() -> None:
    e = project(SEND, activity("AGENT_ERROR", error={"code": 42}))
    assert e.diagnostic is not None
    assert e.diagnostic.message != ""
    assert e.diagnostic.daemon_code == 42


def test_receipt_queue_position_only_for_queued() -> None:
    done = project(
        SEND, {"accepted": {"turn_id": "t", "status": "TURN_COMPLETED", "queue_position": 3}}
    )
    assert done.receipt is not None
    assert done.receipt.queue_position is None
    queued = project(SEND, {"accepted": {"turn_id": "t", "status": "TURN_QUEUED"}})
    assert queued.receipt is not None
    assert queued.receipt.queue_position == 0
    failed = project(SEND, activity("AGENT_TURN_FINISHED", turn_finished={"status": "TURN_FAILED"}))
    assert failed.kind == EventKind.ACTIVITY


def test_timer_fired_is_its_own_kind() -> None:
    e = project(
        ATTACH,
        {
            "live": {
                "session_id": "s",
                "type": "AGENT_TIMER_FIRED",
                "durable_sequence": "4",
                "timer_fired": {
                    "timer_id": "3",
                    "label": "stretch",
                    "due_at": "2026-12-08T17:00:00.5Z",
                    "late_ms": "90000",
                    "repeats_left": 2,
                },
            }
        },
        turn_id="",
    )
    assert e.kind == EventKind.TIMER_FIRED
    assert e.completion is None
    f = e.timer_fired
    assert f is not None
    assert (f.timer_id, f.label, f.repeats_left, f.prompt) == ("3", "stretch", 2, "")
    assert f.due_at == datetime(2026, 12, 8, 17, 0, 0, 500000, tzinfo=UTC)
    assert f.late == timedelta(seconds=90)
    prompted = timer_fired_projection(
        {"timer_id": "4", "label": "bread", "due_at": "2026-12-09T11:42:29Z", "prompt": "bread"}
    )
    assert prompted.prompt == "bread"
    for bad in (
        {"label": "no id", "due_at": "2026-12-08T17:00:00Z"},
        {"timer_id": "3", "due_at": "later"},
    ):
        with pytest.raises(CoreError):
            timer_fired_projection(bad)


def test_events_are_frozen() -> None:
    e = project(SEND, activity("AGENT_MESSAGE_DELTA", message_delta={"content": "x"}))
    with pytest.raises(AttributeError):
        e.kind = EventKind.UNKNOWN  # type: ignore[misc]


@pytest.mark.parametrize("field", ["late_ms"])
@pytest.mark.parametrize("value", [str(2**63 - 1), str(-(2**63)), "9223372036855"])
def test_timer_fired_duration_outside_range_is_a_protocol_error(field: str, value: str) -> None:
    raw = {"timer_id": "1", "due_at": "2026-12-08T17:00:00Z", field: value}
    with pytest.raises(CoreError) as caught:
        timer_fired_projection(raw)
    assert caught.value.code == "protocol_error"


@pytest.mark.parametrize("field", ["length_ms", "every_ms"])
@pytest.mark.parametrize("value", [str(2**63 - 1), str(-(2**63)), "9223372036855"])
def test_timer_duration_outside_range_is_a_protocol_error(field: str, value: str) -> None:
    raw = {"timer_id": "1", "due_at": "2026-12-08T17:00:00Z", field: value}
    with pytest.raises(CoreError) as caught:
        timer_projection(raw)
    assert caught.value.code == "protocol_error"


def test_timer_durations_at_the_go_bound_decode() -> None:
    bound = ((1 << 63) - 1) // 1_000_000
    raw = {"timer_id": "1", "due_at": "2026-12-08T17:00:00Z", "length_ms": str(bound)}
    assert timer_projection(raw).length == timedelta(milliseconds=bound)


def test_completion_names_pool_member_and_node() -> None:
    served = project(
        SEND,
        activity(
            "AGENT_COMPLETION",
            completion={
                "content": "ok",
                "latency_ms": "5",
                "pool_member": "laptop",
                "node": "studio",
            },
        ),
    )
    assert served.completion is not None
    assert (served.completion.pool_member, served.completion.node) == ("laptop", "studio")
    bare = project(SEND, activity("AGENT_COMPLETION", completion={"content": "ok"}))
    assert bare.completion is not None
    assert (bare.completion.pool_member, bare.completion.node) == ("", "")
