"""Typed event projection of decoded records, ported from pkg/obey/payload.go.

Unknown payload types, event types and enum values project to
``EventKind.UNKNOWN`` (or keep the raw text) and are never an error. A known
payload that is malformed is a ``protocol_error``.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any

from obey._core import _json as j
from obey._core.acceptance import decode_acceptance
from obey._core.durations import milliseconds
from obey._core.envelope import RUN, Envelope
from obey._core.errors import CoreError
from obey._core.timestamps import parse_rfc3339
from obey._core.transcript import page_from_value
from obey._core.turn import canonical_turn_status
from obey._types import (
    Acceptance,
    ActivityHistoryEvent,
    ActivityHistoryPage,
    Approval,
    AttachMarker,
    Completion,
    Diagnostic,
    Event,
    EventKind,
    MessageDelta,
    ProtocolVersion,
    QueuedTurn,
    SessionRef,
    Terminal,
    Timer,
    TimerFired,
    ToolCall,
    ToolResult,
    TurnRef,
    TurnStatus,
    Usage,
    cleanup_disposition,
)

_MAX_DURATION_MS = ((1 << 63) - 1) // 1_000_000

_ARMS = (
    "thinking",
    "completion",
    "message_delta",
    "tool_call",
    "tool_result",
    "approval_request",
    "error",
    "operator_prompt",
    "turn_started",
    "turn_finished",
    "queue_changed",
    "compaction",
    "plan_state",
    "exit_plan_mode_notice",
    "admission_waiting",
    "timer_fired",
)

_LIFECYCLE_ARMS = {
    "AGENT_OPERATOR_PROMPT": "operator_prompt",
    "AGENT_TURN_STARTED": "turn_started",
    "AGENT_TURN_FINISHED": "turn_finished",
    "AGENT_QUEUE_CHANGED": "queue_changed",
    "AGENT_COMPACTION": "compaction",
    "AGENT_PLAN_STATE": "plan_state",
    "AGENT_EXIT_PLAN_MODE_NOTICE": "exit_plan_mode_notice",
    "AGENT_ADMISSION_WAITING": "admission_waiting",
}


def _payload_error(message: str) -> CoreError:
    return CoreError("protocol_error", message)


def payload_object(value: Any) -> j.Object:
    """Go ``payloadObject``: a known payload arm must be a JSON object."""
    if not isinstance(value, dict):
        raise _payload_error("known payload object is missing")
    return value


def _positive(value: int) -> int | None:
    return value if value > 0 else None


@dataclass(slots=True)
class _Draft:
    """Mutable event fields while one record is projected."""

    kind: EventKind
    session: SessionRef
    turn_id: str
    durable_sequence: int | None = None
    completion: Completion | None = None
    delta: MessageDelta | None = None
    tool_call: ToolCall | None = None
    tool_result: ToolResult | None = None
    approval: Approval | None = None
    receipt: Acceptance | None = None
    marker: AttachMarker | None = None
    backfill: Any = None
    history: ActivityHistoryPage | None = None
    dropped_count: int | None = None
    diagnostic: Diagnostic | None = None
    terminal: Terminal | None = None
    timer_fired: TimerFired | None = None


def project_activity(draft: _Draft, raw: Any) -> None:
    """Project one AgentActivity object into ``draft``; checks scope against it."""
    a = payload_object(raw)
    session = j.string(a, "session_id")
    turn = j.string(a, "turn_id")
    sequence = j.unsigned(a, "durable_sequence")
    activity_type = j.enum_text(a.get("type"))
    if (
        session == ""
        or (draft.session.session_id not in ("", session))
        or (draft.turn_id not in ("", turn))
    ):
        raise _payload_error("activity scope differs from envelope")
    draft.session = replace(draft.session, session_id=session)
    draft.turn_id = turn
    draft.durable_sequence = _positive(sequence)
    if sum(1 for arm in _ARMS if j.present(a.get(arm))) > 1:
        raise _payload_error("activity contains multiple known oneof payloads")
    if activity_type in _LIFECYCLE_ARMS:
        payload_object(a.get(_LIFECYCLE_ARMS[activity_type]))

    if activity_type == "AGENT_COMPLETION":
        c = payload_object(a.get("completion"))
        content, model = j.string(c, "content"), j.string(c, "model")
        stop_reason = j.string(c, "stop_reason")
        tokens = (
            j.integer(c, "tokens_input"),
            j.integer(c, "tokens_output"),
            j.integer(c, "cached_tokens"),
        )
        latency = j.integer(c, "latency_ms")
        cost = j.opt_integer(c, "total_cost_usd_ticks")
        partial = j.opt_boolean(c, "cost_is_partial")
        if latency < 0 or latency > _MAX_DURATION_MS:
            raise _payload_error("completion latency is outside duration range")
        usage = Usage(
            input_tokens=tokens[0],
            output_tokens=tokens[1],
            cached_tokens=tokens[2],
            latency=timedelta(milliseconds=latency),
            cost_usd_ticks=cost,
            cost_is_partial=partial,
        )
        draft.kind = EventKind.COMPLETION
        draft.completion = Completion(
            content,
            model,
            stop_reason,
            usage,
            pool_member=j.string(c, "pool_member"),
            node=j.string(c, "node"),
        )
    elif activity_type == "AGENT_MESSAGE_DELTA":
        d = payload_object(a.get("message_delta"))
        draft.kind = EventKind.MESSAGE_DELTA
        draft.delta = MessageDelta(j.string(d, "content"), "assistant")
    elif activity_type == "AGENT_TOOL_CALL":
        t = payload_object(a.get("tool_call"))
        draft.kind = EventKind.TOOL_CALL
        draft.tool_call = ToolCall(
            j.string(t, "call_id"), j.string(t, "tool_name"), j.string(t, "arguments")
        )
    elif activity_type == "AGENT_TOOL_RESULT":
        t = payload_object(a.get("tool_result"))
        draft.kind = EventKind.TOOL_RESULT
        draft.tool_result = ToolResult(
            j.string(t, "call_id"),
            j.string(t, "result"),
            j.string(t, "error"),
            j.opt_boolean(t, "success"),
        )
    elif activity_type == "AGENT_APPROVAL_REQUEST":
        draft.kind = EventKind.APPROVAL
        draft.approval = approval_projection(a.get("approval_request"), draft.session)
    elif activity_type == "AGENT_ERROR":
        e = payload_object(a.get("error"))
        code = j.number(e, "code", j.INT32)
        message = j.string(e, "message") or "daemon reported an error"
        draft.kind = EventKind.ERROR
        draft.diagnostic = Diagnostic("daemon_error", message, "error", code, raw)
    elif activity_type == "AGENT_THINKING":
        t = payload_object(a.get("thinking"))
        j.string(t, "content")
        j.boolean(t, "is_final")
        draft.kind = EventKind.ACTIVITY
    elif activity_type == "AGENT_TIMER_FIRED":
        draft.kind = EventKind.TIMER_FIRED
        draft.timer_fired = timer_fired_projection(a.get("timer_fired"))
    elif activity_type in _LIFECYCLE_ARMS:
        draft.kind = EventKind.ACTIVITY
    else:
        draft.kind = EventKind.UNKNOWN


def approval_projection(raw: Any, scope: SessionRef) -> Approval:
    r = payload_object(raw)
    call_id = j.string(r, "call_id")
    tool, arguments = j.string(r, "tool_name"), j.string(r, "arguments")
    if call_id == "":
        raise _payload_error("approval request lacks exact call ID")
    return Approval(scope, call_id, tool, arguments, raw=raw)


def pending_approval_projection(raw: Any, scope: SessionRef) -> Approval:
    p = payload_object(raw)
    session, camp = j.string(p, "session_id"), j.string(p, "campaign_id")
    requested, expires = j.string(p, "requested_at"), j.string(p, "expires_at")
    if session != scope.session_id or camp != scope.camp_id:
        raise _payload_error("pending approval scope differs")
    approval = approval_projection(p.get("request"), scope)
    return replace(
        approval,
        requested_at=parse_rfc3339(requested, "approval request timestamp") if requested else None,
        expires_at=parse_rfc3339(expires, "approval expiry timestamp") if expires else None,
        raw=raw,
    )


def marker_projection(raw: Any, scope: SessionRef) -> AttachMarker:
    m = payload_object(raw)
    queue: list[QueuedTurn] = []
    for item in j.array(m, "queue"):
        q = j.document(item, "queued turn")
        queue.append(
            QueuedTurn(
                turn_id=j.string(q, "turn_id"),
                position=j.number(q, "position", j.UINT32),
                status=canonical_turn_status(j.enum_text(q.get("status"))),
                version=j.integer(q, "turn_version"),
                client_ref=j.string(q, "client_ref"),
                preview=j.string(q, "preview"),
            )
        )
    requests = j.array(m, "pending_approvals")
    records = j.array(m, "pending_approval_records")
    marker = AttachMarker(
        type=j.enum_text(m.get("type")),
        high_water_sequence=j.unsigned(m, "high_water_sequence"),
        current_turn_id=j.string(m, "current_turn_id"),
        current_turn_status=canonical_turn_status(j.enum_text(m.get("current_turn_status"))),
        current_attempt_id=j.string(m, "current_attempt_id"),
        queue=tuple(queue),
        recovery_required=j.boolean(m, "recovery_required"),
        recovery_reason=j.string(m, "recovery_reason"),
        snapshot_version=j.integer(m, "snapshot_version"),
        pending_approvals=(),
    )
    if records:
        approvals = [pending_approval_projection(item, scope) for item in records]
    else:
        approvals = [approval_projection(item, scope) for item in requests]
    return replace(marker, pending_approvals=tuple(approvals))


def timer_projection(raw: Any) -> Timer:
    """Go ``decodeTimer``: one ``localv1.SessionTimer`` in protojson."""
    t = payload_object(raw)
    timer_id, label, due = j.string(t, "timer_id"), j.string(t, "label"), j.string(t, "due_at")
    length, every = j.integer(t, "length_ms"), j.integer(t, "every_ms")
    has_prompt = j.boolean(t, "has_prompt")
    repeats = j.number(t, "repeats_left")
    if timer_id == "":
        raise _payload_error("timer lacks its ID")
    try:
        due_at = parse_rfc3339(due, "timer due time")
    except CoreError as exc:
        raise _payload_error("timer due time is not RFC 3339") from exc
    return Timer(
        timer_id,
        label,
        due_at,
        milliseconds(length, "timer length"),
        has_prompt,
        milliseconds(every, "timer repeat interval"),
        repeats,
        raw,
    )


def timer_fired_projection(raw: Any) -> TimerFired:
    t = payload_object(raw)
    timer_id, label, due = j.string(t, "timer_id"), j.string(t, "label"), j.string(t, "due_at")
    late = j.integer(t, "late_ms")
    repeats = j.number(t, "repeats_left")
    prompt = j.string(t, "prompt")
    if timer_id == "":
        raise _payload_error("timer_fired lacks its timer ID")
    try:
        due_at = parse_rfc3339(due, "timer_fired due time")
    except CoreError as exc:
        raise _payload_error("timer_fired due time is not RFC 3339") from exc
    late_by = milliseconds(late, "timer_fired lateness")
    return TimerFired(timer_id, label, due_at, late_by, repeats, prompt)


def _send_response(draft: _Draft, r: Envelope) -> None:
    w = payload_object(r.payload)
    accepted, event = w.get("accepted"), w.get("event")
    if j.present(accepted) and j.present(event):
        raise _payload_error("send response contains multiple known oneofs")
    if j.present(accepted):
        a = decode_acceptance(r.payload)
        if a.turn_id != r.turn_id or a.turn_id == "":
            raise _payload_error("receipt scope differs from envelope")
        status = canonical_turn_status(a.status)
        position = a.queue_position
        position = position or 0 if status == TurnStatus.QUEUED else None
        draft.kind = EventKind.RECEIPT
        draft.receipt = Acceptance(
            ref=TurnRef(
                draft.session.camp_id,
                draft.session.session_id,
                a.turn_id,
                r.idempotency_key,
                r.client_ref,
            ),
            status=status,
            queue_position=position,
            deduplicated=a.deduplicated,
            raw=a.raw,
        )
    if j.present(event):
        project_activity(draft, event)


def _attach_response(draft: _Draft, r: Envelope) -> None:
    w = payload_object(r.payload)
    backfill, marker, live = w.get("backfill"), w.get("marker"), w.get("live")
    if sum(1 for arm in (backfill, marker, live) if j.present(arm)) > 1:
        raise _payload_error("attach response contains multiple known oneofs")
    if j.present(marker):
        draft.kind = EventKind.MARKER
        draft.marker = marker_projection(marker, draft.session)
    if j.present(backfill):
        page = page_from_value({"entries": [backfill]}, draft.session)
        if len(page.entries) != 1 or page.entries[0].turn_id != r.turn_id:
            raise _payload_error("backfill scope differs from envelope")
        draft.kind = EventKind.BACKFILL
        draft.backfill = page.entries[0]
        draft.durable_sequence = _positive(page.entries[0].sequence)
    if j.present(live):
        project_activity(draft, live)


def _watch_response(draft: _Draft, r: Envelope) -> None:
    w = payload_object(r.payload)
    m = j.opt_obj(w, "event")
    if m is None:
        raise _payload_error("watch response lacks event")
    session = j.string(m, "session_id")
    activity = m.get("activity")
    durable = j.unsigned(m, "durable_sequence")
    dropped = j.integer(m, "dropped_count")
    if draft.session.session_id not in ("", session):
        raise _payload_error("watch session differs from envelope")
    draft.session = replace(draft.session, session_id=session)
    draft.kind = EventKind.ACTIVITY
    if j.present(activity):
        project_activity(draft, activity)
    if durable > 0:
        if draft.durable_sequence is not None and draft.durable_sequence != durable:
            raise _payload_error("watch durable sequence disagrees")
        draft.durable_sequence = durable
    if dropped < 0:
        raise _payload_error("negative drop counter")
    if dropped > 0:
        draft.dropped_count = dropped
        if draft.kind in (EventKind.ACTIVITY, EventKind.UNKNOWN):
            draft.kind = EventKind.DROP


def _history_response(draft: _Draft, r: Envelope) -> None:
    w = payload_object(r.payload)
    page = j.obj(w, "page")
    next_cursor, has_more = j.string(page, "next_cursor"), j.boolean(page, "has_more")
    entries: list[ActivityHistoryEvent] = []
    for raw in j.array(w, "events"):
        row = payload_object(raw)
        event = ActivityHistoryEvent(
            id=j.string(row, "id"),
            session=SessionRef(j.string(row, "campaign_id"), j.string(row, "session_id")),
            group_id=j.string(row, "group_id"),
            sequence=j.unsigned(row, "sequence_number"),
            kind=j.string(row, "kind"),
            message=j.string(row, "message"),
            activity_type=j.enum_text(row.get("activity_type")),
            old_status=j.string(row, "old_status"),
            new_status=j.string(row, "new_status"),
            metadata=j.string(row, "metadata_json"),
            timestamp=j.string(row, "timestamp"),
            raw=raw,
        )
        if draft.session.camp_id not in ("", event.session.camp_id):
            raise _payload_error("history camp differs from envelope")
        entries.append(event)
    draft.kind = EventKind.ACTIVITY
    draft.history = ActivityHistoryPage(tuple(entries), next_cursor, has_more, r.payload)


_PAYLOADS = {
    "local.v1.SendMessageResponse": _send_response,
    "local.v1.AttachSessionResponse": _attach_response,
    "local.v1.WatchAllActivityResponse": _watch_response,
    "local.v1.ListRecentActivityResponse": _history_response,
}


def project_record(r: Envelope) -> Event:
    """Project a decoded record into a public Event. Raises CoreError on malformed known data."""
    draft = _Draft(EventKind.UNKNOWN, SessionRef(r.camp_id, r.session_id), r.turn_id)
    if r.type == "session_created":
        draft.kind = EventKind.SESSION_CREATED
    elif r.type == "assistant_content":
        draft.kind = EventKind.COMPLETION
        if r.content is not None:
            draft.completion = Completion(r.content)
    elif r.type == "usage":
        draft.kind = EventKind.ACTIVITY
    elif r.type == "error":
        draft.kind = EventKind.ERROR
        severity = r.severity
        if severity == "":
            legacy_stop = r.protocol == RUN and r.version == 1 and r.code == "stop_session"
            severity = "warning" if legacy_stop else "error"
        draft.diagnostic = Diagnostic(r.code, r.message, severity, r.daemon_code, r.details)
    elif r.type == "terminal":
        draft.kind = EventKind.TERMINAL
        draft.terminal = Terminal(r.status, r.outcome, cleanup_disposition(r.cleanup))
    elif r.type == "event" and r.payload_type in _PAYLOADS:
        _PAYLOADS[r.payload_type](draft, r)
    return Event(
        kind=draft.kind,
        protocol=ProtocolVersion(r.protocol, r.version),
        payload_type=r.payload_type,
        session=draft.session,
        turn_id=draft.turn_id,
        requested_session_id=r.requested_session_id,
        observed_session_id=r.observed_session_id,
        target_turn_id=r.target_turn_id,
        call_id=r.call_id,
        decision_indeterminate=r.decision_indeterminate,
        output_source=r.output_source,
        output_fidelity=r.output_fidelity,
        high_water_sequence=r.high_water_sequence,
        durable_sequence=draft.durable_sequence,
        raw_record=r.raw,
        raw_payload=r.payload,
        completion=draft.completion,
        delta=draft.delta,
        tool_call=draft.tool_call,
        tool_result=draft.tool_result,
        approval=draft.approval,
        receipt=draft.receipt,
        marker=draft.marker,
        backfill=draft.backfill,
        history=draft.history,
        dropped_count=draft.dropped_count,
        diagnostic=draft.diagnostic,
        terminal=draft.terminal,
        timer_fired=draft.timer_fired,
    )


def legacy_draft(session: SessionRef, turn_id: str = "") -> _Draft:
    """A projection target for legacy records that carry no envelope."""
    return _Draft(EventKind.UNKNOWN, session, turn_id)
