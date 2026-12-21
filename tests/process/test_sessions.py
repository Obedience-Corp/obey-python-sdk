"""Sessions, turns, approvals and event streams against a scripted fake ``obey``.

Each test runs once with ``Client`` and once with ``AsyncClient``. Corpus
fixtures are replayed per operation; the persistent scenarios follow the Go
SDK's verification rows.
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

import pytest
from support import CORPUS, SESSION_PROTOCOLS, Fake

from obey import (
    ApprovalDecision,
    CleanupDisposition,
    EventKind,
    ObeyError,
    ObeyTimeoutError,
    SessionRef,
    TurnRef,
    TurnStatus,
)

CAMP, SESSION, TURN = "c1", "s1", "t1"
REF = SessionRef(CAMP, SESSION)
KEYS: dict[str, Any] = {"idempotency_key": "key1", "client_ref": "job1"}


def turn_doc(status: str, attempt: str = "", **served: str) -> dict[str, Any]:
    turn: dict[str, Any] = {
        "id": TURN,
        "session_id": SESSION,
        "campaign_id": CAMP,
        "version": 2,
        "status": status,
        "usage": {"tokens_input": 3},
    }
    if attempt:
        turn["latest_attempt"] = {
            "id": attempt,
            "turn_id": TURN,
            "state": "completed",
            "attempt_number": 1,
            **served,
        }
    return {"document": {"schema_version": "obey.turn.v1", "turn": turn, "next_actions": []}}


def entry(sequence: int, content: str, kind: str = "completion", attempt: str = "a1") -> Any:
    return {
        "id": f"e{sequence}",
        "session_id": SESSION,
        "campaign_id": CAMP,
        "sequence_number": sequence,
        "kind": kind,
        "activity_type": "AGENT_COMPLETION" if kind == "completion" else "OPERATOR_PROMPT",
        "content": content,
        "turn_id": TURN,
        "attempt_id": attempt,
    }


def page(*entries: Any, has_more: bool = False, cursor: str = "") -> dict[str, Any]:
    return {
        "document": {
            "entries": list(entries),
            "page": {"next_cursor": cursor, "has_more": has_more},
        }
    }


def attach_record(payload: Any, session: str = SESSION, requested: str = SESSION) -> Any:
    return {
        "protocol": "obey.session.attach",
        "version": 1,
        "type": "event",
        "payload_type": "local.v1.AttachSessionResponse",
        "payload": payload,
        "campaign_id": CAMP,
        "session_id": session,
        "requested_session_id": requested,
        "observed_session_id": session,
    }


def attach_terminal(session: str = SESSION, requested: str = SESSION) -> Any:
    return {
        "protocol": "obey.session.attach",
        "version": 1,
        "type": "terminal",
        "status": "canceled",
        "outcome": "detached",
        "cleanup": "not_owned",
        "campaign_id": CAMP,
        "session_id": session,
        "requested_session_id": requested,
    }


MARKER = attach_record({"marker": {"type": "ATTACH_MARKER_TYPE_BACKFILL_COMPLETE"}})
RETAINED = [page(entry(2, "Done")), page(entry(1, "hi", kind="prompt"), entry(2, "Done"))]


def commands(fake: Fake) -> list[str]:
    out = []
    for call in fake.calls():
        argv = call["argv"]
        out.append(" ".join(argv[:2]) if argv[0] in ("session", "turn") else argv[0])
    return out


def argv_of(fake: Fake, command: str) -> list[list[str]]:
    words = command.split()
    return [c["argv"] for c in fake.calls() if c["argv"][: len(words)] == words]


def corpus(name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((CORPUS / f"{name}.json").read_text())
    return loaded


def scoped_fixture(name: str, **scope: str) -> dict[str, Any]:
    """Replay a corpus fixture with the scope a real CLI adds for this call.

    The corpus records are decode cases and mostly omit scope; the SDK, like Go,
    refuses to trust an unscoped terminal or error for a scoped control.
    """
    loaded = corpus(name)
    defaults = {"campaign_id": CAMP, "session_id": SESSION, **scope}
    records = [{**defaults, **r} for r in loaded["records"]]
    return {"records": records, "exit": loaded["exit_code"]}


# Corpus replay per operation


@pytest.mark.parametrize(
    ("name", "status", "position", "deduplicated"),
    [
        ("send_immediate", TurnStatus.RUNNING, None, False),
        ("send_queued", TurnStatus.QUEUED, 0, False),
        ("send_deduped", TurnStatus.COMPLETED, None, True),
    ],
)
def test_send_fixtures_accept(
    fake: Fake, name: str, status: TurnStatus, position: int | None, deduplicated: bool
) -> None:
    client = fake.session_client()
    fake.script(session_send=[{"fixture": name}], session_info=[session_info()])
    session = client.open_session(REF)
    turn = session.send("hello", **KEYS)
    acceptance = turn.acceptance
    assert turn.ref == TurnRef(CAMP, SESSION, TURN, "key1", "job1")
    assert acceptance.status == status
    assert acceptance.queue_position == position
    assert acceptance.deduplicated is deduplicated
    assert fake.stdin_path.read_bytes() == b"hello"
    send = argv_of(fake, "session send")[0]
    assert send[:9] == [
        "session",
        "send",
        SESSION,
        "--campaign",
        CAMP,
        "--input",
        "-",
        "--json",
        "--protocol-version",
    ]
    assert send[send.index("--idempotency-key") + 1] == "key1"
    assert "hello" not in send


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("send_indeterminate", "indeterminate_acceptance"),
        ("send_rejected", "daemon_error"),
        ("send_undelivered", "undelivered_note"),
        ("send_empty_dedup_stream", "indeterminate_acceptance"),
    ],
)
def test_send_fixtures_fail(fake: Fake, name: str, code: str) -> None:
    step = scoped_fixture(name, idempotency_key="key1") if corpus(name)["records"] else {}
    fake.script(session_send=[step], session_info=[session_info()])
    session = fake.session_client().open_session(REF)
    with pytest.raises(ObeyError) as caught:
        session.send("hello", **KEYS)
    assert caught.value.code == code
    assert caught.value.idempotency_key == "key1"
    assert caught.value.acceptance_indeterminate is (code == "indeterminate_acceptance")


def test_unscoped_send_refusal_stays_indeterminate(fake: Fake) -> None:
    """An error record without camp and session cannot prove the turn was refused."""
    fake.script(session_send=[{"fixture": "send_rejected"}], session_info=[session_info()])
    session = fake.session_client().open_session(REF)
    with pytest.raises(ObeyError) as caught:
        session.send("hello", **KEYS)
    assert caught.value.code == "indeterminate_acceptance"
    assert caught.value.acceptance_indeterminate


def test_scoped_refusal_is_definite(fake: Fake) -> None:
    rejected = corpus("send_rejected")["records"]
    scope = {"campaign_id": CAMP, "session_id": SESSION, "idempotency_key": "key1"}
    fake.script(
        session_info=[session_info()],
        session_send=[{"records": [{**r, **scope} for r in rejected], "exit": 1}],
    )
    session = fake.session_client().open_session(REF)
    with pytest.raises(ObeyError) as caught:
        session.send("hello", **KEYS)
    assert caught.value.code == "daemon_error"
    assert not caught.value.acceptance_indeterminate
    assert caught.value.daemon_code == 5011


def session_info(camp: str = CAMP, session: str = SESSION) -> dict[str, Any]:
    return {"document": {"session": {"id": session, "campaign_id": camp}}}


@pytest.mark.parametrize(
    ("name", "status"),
    [
        ("turn_queued", TurnStatus.QUEUED),
        ("turn_completed", TurnStatus.COMPLETED),
        ("turn_historical_unknown", TurnStatus.HISTORICAL_UNKNOWN),
        ("turn_recovery_required", TurnStatus.RECOVERY_REQUIRED),
    ],
)
def test_turn_show_fixtures(fake: Fake, name: str, status: TurnStatus) -> None:
    fake.script(turn_show=[{"fixture": name}])
    turn = fake.session_client().open_turn(TurnRef(CAMP, SESSION, TURN))
    state = turn.state()
    assert state.status == status
    assert state.recovery_required is (status == TurnStatus.RECOVERY_REQUIRED)
    show = argv_of(fake, "turn show")[0]
    assert show == ["turn", "show", TURN, "--campaign", CAMP, "--json", "--errors-json"]


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("read_not_found", "not_found"),
        ("read_daemon_unavailable", "daemon_unavailable"),
        ("read_scope_mismatch", "scope_mismatch"),
    ],
)
def test_read_error_fixtures(fake: Fake, name: str, code: str) -> None:
    fake.script(turn_show=[{"fixture": name}])
    with pytest.raises(ObeyError) as caught:
        fake.session_client().open_turn(TurnRef(CAMP, SESSION, TURN))
    assert caught.value.code == code
    assert caught.value.raw_record is not None
    assert caught.value.exit_code == 1


def test_create_fixtures(fake: Fake) -> None:
    fake.script(session_create=[{"fixture": "create_success"}, {"fixture": "create_indeterminate"}])
    client = fake.session_client(camp=CAMP)
    session = client.create_session(provider="p", model="m", mode="supervised")
    assert session.ref == REF
    create = argv_of(fake, "session create")[0]
    assert create == [
        "session",
        "create",
        "--campaign",
        CAMP,
        "--provider",
        "p",
        "--model",
        "m",
        "--json",
        "--protocol-version",
        "1",
        "--mode",
        "supervised",
    ]
    with pytest.raises(ObeyError) as caught:
        client.create_session(provider="p", model="m")
    assert caught.value.session == REF


@pytest.mark.parametrize("name", ["cancel_success", "cancel_completed_idempotent"])
def test_cancel_fixtures(fake: Fake, name: str) -> None:
    fake.script(turn_show=[turn_doc("running")], turn_cancel=[scoped_fixture(name)])
    turn = fake.session_client().open_turn(TurnRef(CAMP, SESSION, TURN))
    result = turn.cancel()
    expected = corpus(name)["records"][0]["payload"]["status"]
    assert result.status == expected
    cancel = argv_of(fake, "turn cancel")[0]
    assert cancel[:7] == ["turn", "cancel", TURN, "--session", SESSION, "--campaign", CAMP]


def test_stop_fixture(fake: Fake) -> None:
    step = scoped_fixture("stop_success")
    step["records"][0]["payload"] = {"session": {"id": SESSION, "campaign_id": CAMP}}
    fake.script(session_info=[session_info()], session_stop=[step])
    fake.session_client().open_session(REF).stop()
    assert commands(fake).count("session stop") == 1


# Approvals


@pytest.mark.parametrize(
    "name", ["approval_expired", "approval_resolved", "stale_call", "scope_mismatch"]
)
def test_approval_refusals_are_definite(fake: Fake, name: str) -> None:
    fake.script(
        session_info=[session_info()], session_approve=[scoped_fixture(name, call_id="call1")]
    )
    session = fake.session_client().open_session(REF)
    with pytest.raises(ObeyError) as caught:
        session.respond_approval(ApprovalDecision(call_id="call1", approve=False, reason="no"))
    assert caught.value.code == corpus(name)["expected"]
    assert caught.value.call_id == "call1"
    assert caught.value.decision_indeterminate is False
    approve = argv_of(fake, "session approve")[0]
    assert approve[:3] == ["session", "approve", "call1"]
    assert "--deny" in approve
    assert approve[approve.index("--reason") + 1] == "no"


def test_approval_success_and_wire_failure(fake: Fake) -> None:
    fake.script(
        session_info=[session_info()],
        session_approve=[
            scoped_fixture("approve_success", call_id="call1"),
            {"records": [], "exit": 1},
        ],
    )
    session = fake.session_client().open_session(REF)
    session.respond_approval(ApprovalDecision(call_id="call1", approve=True))
    with pytest.raises(ObeyError) as caught:
        session.respond_approval(ApprovalDecision(call_id="call1", approve=True))
    assert caught.value.decision_indeterminate is True
    assert commands(fake).count("session approve") == 2


def test_pending_approvals_are_scoped(fake: Fake) -> None:
    request = {"call_id": "call1", "tool_name": "shell", "arguments": "{}"}
    approval = {"session_id": SESSION, "campaign_id": CAMP, "request": request}
    foreign = {**approval, "session_id": "other"}
    fake.script(
        session_info=[session_info()],
        session_approvals=[
            {"document": {"approvals": [approval, approval]}},
            {"document": {"approvals": [foreign]}},
        ],
    )
    session = fake.session_client().open_session(REF)
    approvals = session.pending_approvals()
    assert [(a.call_id, a.tool_name) for a in approvals] == [("call1", "shell")]
    with pytest.raises(ObeyError) as caught:
        session.pending_approvals()
    assert caught.value.code == "scope_mismatch"
    assert json.loads(caught.value.raw_record or b"") == foreign


# Persistent scenarios


def test_lost_acceptance_then_resend_with_the_same_key(fake: Fake) -> None:
    fake.script(
        session_info=[session_info()],
        session_send=[scoped_fixture("send_indeterminate"), {"fixture": "send_deduped"}],
    )
    session = fake.session_client().open_session(REF)
    with pytest.raises(ObeyError) as lost:
        session.send("hello", **KEYS)
    assert lost.value.code == "indeterminate_acceptance"
    assert lost.value.acceptance_indeterminate
    turn = session.send("hello", **KEYS)
    assert turn.acceptance.deduplicated
    keys = [a[a.index("--idempotency-key") + 1] for a in argv_of(fake, "session send")]
    assert keys == ["key1", "key1"]


def test_generated_key_is_on_the_error_and_the_child(fake: Fake) -> None:
    fake.script(session_info=[session_info()], session_send=[{"records": [], "exit": 1}])
    session = fake.session_client().open_session(REF)
    with pytest.raises(ObeyError) as caught:
        session.send("hello")
    key = caught.value.idempotency_key
    assert key is not None
    assert len(key) == 32
    sent = argv_of(fake, "session send")[0]
    assert sent[sent.index("--idempotency-key") + 1] == key


def test_queued_acceptance_then_wait_reads_the_retained_result(fake: Fake) -> None:
    fake.script(
        session_info=[session_info()],
        session_send=[{"fixture": "send_queued"}],
        turn_show=[turn_doc("queued"), turn_doc("completed", "a1")],
        session_attach=[{"records": [MARKER], "block": True}],
        session_transcript=RETAINED,
    )
    session = fake.session_client().open_session(REF)
    turn = session.send("hello", **KEYS)
    assert turn.acceptance.status == TurnStatus.QUEUED
    result = turn.wait()
    assert result.text == "Done"
    assert result.output_source == "retained_transcript"
    assert result.high_water_sequence == 2
    assert result.cleanup is CleanupDisposition.NOT_OWNED
    assert result.usage.input_tokens == 3
    attach = argv_of(fake, "session attach")[0]
    assert attach == [
        "session",
        "attach",
        "id:" + SESSION,
        "--campaign",
        CAMP,
        "--json",
        "--protocol-version",
        "1",
        "--backfill-limit",
        "500",
    ]
    assert "session stop" not in commands(fake)


def test_duplicate_completed_turn_reads_the_result_without_attaching(fake: Fake) -> None:
    fake.script(
        session_info=[session_info()],
        session_send=[{"fixture": "send_deduped"}],
        turn_show=[turn_doc("completed", "a1")],
        session_transcript=RETAINED,
    )
    turn = fake.session_client().open_session(REF).send("hello", **KEYS)
    assert turn.acceptance.deduplicated
    assert turn.wait().text == "Done"
    assert "session attach" not in commands(fake)
    newest = argv_of(fake, "session transcript")[0]
    assert "--newest-first" in newest


@pytest.mark.parametrize("served", [{"pool_member": "laptop", "node": "studio"}, {}])
def test_wait_names_the_pool_member_and_machine(fake: Fake, served: dict[str, str]) -> None:
    fake.script(
        turn_show=[turn_doc("running"), turn_doc("completed", "a1", **served)],
        session_attach=[{"records": [MARKER], "block": True}],
        session_transcript=RETAINED,
    )
    result = fake.session_client().open_turn(TurnRef(CAMP, SESSION, TURN)).wait()
    assert result.pool_member == served.get("pool_member", "")
    assert result.node == served.get("node", "")


def test_failed_wait_names_the_machine_in_its_partial(fake: Fake) -> None:
    fake.script(turn_show=[turn_doc("failed", "a1", pool_member="laptop", node="studio")])
    with pytest.raises(ObeyError) as caught:
        fake.session_client().open_turn(TurnRef(CAMP, SESSION, TURN)).wait()
    assert caught.value.partial is not None
    assert (caught.value.partial.pool_member, caught.value.partial.node) == ("laptop", "studio")


def test_turn_finishing_between_state_read_and_marker(fake: Fake) -> None:
    backfill = attach_record(
        {"backfill": {"session_id": SESSION, "campaign_id": CAMP, "turn_id": TURN}}
    )
    backfill["turn_id"] = TURN
    fake.script(
        turn_show=[turn_doc("running"), turn_doc("running"), turn_doc("completed", "a1")],
        session_attach=[{"records": [backfill, MARKER], "block": True, "delay": 0.3}],
        session_transcript=RETAINED,
    )
    turn = fake.session_client().open_turn(TurnRef(CAMP, SESSION, TURN))
    assert turn.wait().text == "Done"
    assert commands(fake).count("turn show") >= 3


@pytest.mark.parametrize(
    ("status", "code"),
    [
        ("failed", "daemon_error"),
        ("cancelled", "canceled"),
        ("recovery_required", "recovery_required"),
        ("historical_unknown", "result_unavailable"),
    ],
)
def test_wait_reports_terminal_states(fake: Fake, status: str, code: str) -> None:
    fake.script(turn_show=[turn_doc(status)])
    turn = fake.session_client().open_turn(TurnRef(CAMP, SESSION, TURN))
    with pytest.raises(ObeyError) as caught:
        turn.wait()
    assert caught.value.code == code
    assert caught.value.partial is not None
    assert caught.value.partial.turn_id == TURN


def test_wait_reports_a_wrong_attempt_as_result_unavailable(fake: Fake) -> None:
    fake.script(
        turn_show=[turn_doc("completed", "a2")],
        session_transcript=RETAINED,
    )
    turn = fake.session_client().open_turn(TurnRef(CAMP, SESSION, TURN))
    with pytest.raises(ObeyError) as caught:
        turn.wait()
    assert caught.value.code == "result_unavailable"


def test_a_canceled_wait_leaves_the_session_alone(fake: Fake) -> None:
    fake.script(
        turn_show=[turn_doc("running")],
        session_attach=[{"records": [MARKER], "block": True}],
    )
    turn = fake.session_client().open_turn(TurnRef(CAMP, SESSION, TURN))
    started = time.monotonic()
    with pytest.raises(ObeyTimeoutError) as caught:
        turn.wait(timeout=0.8)
    assert time.monotonic() - started < 5
    assert caught.value.partial is not None
    assert "session stop" not in commands(fake)
    assert "turn cancel" not in commands(fake)
    attach = next(c for c in fake.calls() if c["argv"][:2] == ["session", "attach"])
    with pytest.raises(ProcessLookupError):
        os.kill(attach["pid"], 0)


def test_attach_events_and_successor(fake: Fake) -> None:
    successor = "s2"
    fake.script(
        session_info=[session_info(), session_info(session="old")],
        session_attach=[
            {
                "records": [
                    attach_record({"marker": {"type": "ATTACH_MARKER_TYPE_BACKFILL_COMPLETE"}}),
                    attach_record(
                        {
                            "live": {
                                "session_id": SESSION,
                                "type": "AGENT_MESSAGE_DELTA",
                                "durable_sequence": "0",
                                "message_delta": {"content": "Hi"},
                            }
                        }
                    ),
                    attach_terminal(),
                ],
                "exit": 1,
            },
            {
                "records": [
                    attach_record(
                        {"marker": {"type": "ATTACH_MARKER_TYPE_BACKFILL_COMPLETE"}},
                        successor,
                        "old",
                    ),
                    attach_terminal(successor, "old"),
                ],
                "exit": 1,
            },
            {
                "records": [
                    attach_record(
                        {"marker": {"type": "ATTACH_MARKER_TYPE_BACKFILL_COMPLETE"}},
                        successor,
                        "old",
                    ),
                    attach_terminal(successor, "old"),
                ],
                "exit": 1,
            },
        ],
    )
    client = fake.session_client()
    with client.open_session(REF).attach(backfill_limit=10) as stream:
        kinds = [next(stream).kind for _ in range(3)]
        with pytest.raises(ObeyError) as detached:
            next(stream)
    assert kinds == [EventKind.MARKER, EventKind.MESSAGE_DELTA, EventKind.TERMINAL]
    assert detached.value.code == "canceled"
    assert detached.value.session == REF
    old = client.open_session(SessionRef(CAMP, "old"))
    with old.attach() as redirected:
        events = [next(redirected)]
    assert events[0].observed_session_id == successor
    assert events[0].requested_session_id == "old"
    with pytest.raises(ObeyError) as caught:
        old.attach(from_sequence=5)
    assert caught.value.code == "scope_mismatch"
    assert caught.value.requested_session_id == "old"
    assert caught.value.observed_session_id == successor
    first = argv_of(fake, "session attach")[0]
    assert first[first.index("--backfill-limit") + 1] == "10"


def test_observe_filters_sessions(fake: Fake) -> None:
    history = {
        "protocol": "obey.observe",
        "version": 1,
        "type": "event",
        "payload_type": "local.v1.ListRecentActivityResponse",
        "payload": {
            "events": [
                {
                    "id": "h1",
                    "session_id": SESSION,
                    "campaign_id": CAMP,
                    "kind": "activity",
                    "message": "Done",
                    "sequence_number": "1",
                }
            ],
            "page": {},
        },
        "campaign_id": CAMP,
    }
    terminal = {
        "protocol": "obey.observe",
        "version": 1,
        "type": "terminal",
        "status": "completed",
        "outcome": "observed",
        "cleanup": "not_owned",
        "campaign_id": CAMP,
    }
    fake.script(observe=[{"records": [history, terminal]}, {"records": [history, terminal]}])
    client = fake.session_client(camp=CAMP)
    with client.observe(session_ids=(SESSION,)) as stream:
        events = list(stream)
    assert events[0].history is not None
    with pytest.raises(ObeyError) as caught, client.observe(session_ids=("other",)) as stream:
        list(stream)
    assert caught.value.code == "scope_mismatch"
    observe = argv_of(fake, "observe")[0]
    assert observe == [
        "observe",
        "--campaign",
        CAMP,
        "--json",
        "--protocol-version",
        "1",
        "--tail",
        "20",
        "--session",
        SESSION,
    ]


def test_foreign_record_mid_stream_ends_the_stream(fake: Fake) -> None:
    foreign = attach_record({"marker": {"type": "ATTACH_MARKER_TYPE_BACKFILL_COMPLETE"}})
    foreign["requested_session_id"] = "other"
    fake.script(
        session_info=[session_info()],
        session_attach=[{"records": [MARKER, foreign], "block": True}],
    )
    with fake.session_client().open_session(REF).attach() as stream:
        assert next(stream).kind is EventKind.MARKER
        with pytest.raises(ObeyError) as caught:
            next(stream)
        assert caught.value.code == "scope_mismatch"
        assert caught.value.raw_record is not None
        with pytest.raises(ObeyError):
            next(stream)


def test_transcript_pages_and_arguments(fake: Fake) -> None:
    fake.script(
        session_info=[session_info()],
        session_transcript=[page(entry(1, "hi", kind="prompt"), has_more=True, cursor="next")],
    )
    session = fake.session_client().open_session(REF)
    result = session.transcript(page_size=1, cursor="start")
    assert [e.content for e in result.entries] == ["hi"]
    assert result.next_cursor == "next"
    assert result.has_more
    args = argv_of(fake, "session transcript")[0]
    assert args[args.index("--limit") + 1] == "1"
    assert args[args.index("--cursor") + 1] == "start"


def test_send_validates_files_before_spawning(fake: Fake) -> None:
    fake.script(session_info=[session_info()], session_send=[{"fixture": "send_immediate"}])
    session = fake.session_client().open_session(REF)
    missing = str(fake.root / "missing.txt")
    with pytest.raises(ObeyError) as caught:
        session.send("hello", files=(missing,), **KEYS)
    assert caught.value.code == "invalid_input"
    assert caught.value.idempotency_key == "key1"
    assert "session send" not in commands(fake)
    attached = fake.root / "page.pdf"
    attached.write_bytes(b"%PDF-1.4\n%%EOF\n")
    session.send("hello", files=(str(attached),), **KEYS)
    sent = argv_of(fake, "session send")[0]
    assert sent[sent.index("--file") + 1] == str(attached)


def attach_fixture(name: str, **changes: Any) -> dict[str, Any]:
    """An attach corpus fixture with the scope a real CLI adds to each record."""
    loaded = corpus(name)
    records = []
    for record in loaded["records"]:
        scoped = {"campaign_id": CAMP, "session_id": SESSION, **record}
        scoped["requested_session_id"] = SESSION
        if scoped["type"] == "event":
            scoped["observed_session_id"] = scoped["session_id"]
            inner = scoped["payload"].get("backfill") or scoped["payload"].get("live") or {}
            if inner.get("turn_id"):
                scoped["turn_id"] = inner["turn_id"]
        records.append({**scoped, **changes})
    return {"records": records, "exit": loaded["exit_code"]}


def observe_fixture(name: str) -> dict[str, Any]:
    loaded = corpus(name)
    records = [{"campaign_id": CAMP, **r} for r in loaded["records"]]
    return {"records": records, "exit": loaded["exit_code"]}


def drain(stream: Any) -> tuple[list[Any], ObeyError | None]:
    events = []
    try:
        for event in stream:
            events.append(event)
    except ObeyError as exc:
        return events, exc
    return events, None


@pytest.mark.parametrize(
    ("name", "kinds", "code"),
    [
        (
            "attach_backfill_marker_live_detach",
            [EventKind.BACKFILL, EventKind.MARKER, EventKind.MESSAGE_DELTA, EventKind.TERMINAL],
            "canceled",
        ),
        ("attach_unexpected_eof", [EventKind.BACKFILL, EventKind.MARKER], "incomplete_stream"),
    ],
)
def test_attach_fixtures(fake: Fake, name: str, kinds: list[EventKind], code: str) -> None:
    fake.script(session_info=[session_info()], session_attach=[attach_fixture(name)])
    with fake.session_client().open_session(REF).attach() as stream:
        events, error = drain(stream)
    assert [e.kind for e in events][: len(kinds)] == kinds
    assert error is not None
    assert error.code == code
    assert error.session == REF
    marker = events[1].marker
    assert marker is not None
    assert [a.call_id for a in marker.pending_approvals] == ["call1"]


@pytest.mark.parametrize(("name", "code"), [("observe_finite", None), ("observe_drop", "canceled")])
def test_observe_fixtures(fake: Fake, name: str, code: str | None) -> None:
    fake.script(observe=[observe_fixture(name)])
    with fake.session_client(camp=CAMP).observe(follow=code is not None) as stream:
        events, error = drain(stream)
    assert events
    assert (error.code if error else None) == code
    if name == "observe_drop":
        assert events[0].kind is EventKind.DROP


def test_old_binary_cannot_read_persistent_turns(fake: Fake) -> None:
    """The corpus labels this unsupported_capability; Go's requireProtocol reports
    unsupported_protocol for a missing protocol, and this package follows Go."""
    doctor = json.dumps(corpus("old_binary_persistent_read")["records"][0])
    fake.script(turn_show=[turn_doc("completed")])
    client = fake.session_client(doctor=doctor)
    with pytest.raises(ObeyError) as caught:
        client.open_turn(TurnRef(CAMP, SESSION, TURN))
    assert caught.value.code == "unsupported_protocol"
    assert caught.value.turn_id == TURN
    assert "turn show" not in commands(fake)


def test_legacy_read_failure_is_not_a_typed_read_error(fake: Fake) -> None:
    """Empty stdout is not a JSON document, so Go's readJSON reports protocol_error."""
    fake.script(turn_show=[{"fixture": "legacy_read_failure"}])
    with pytest.raises(ObeyError) as caught:
        fake.session_client().open_turn(TurnRef(CAMP, SESSION, TURN))
    assert caught.value.code == "protocol_error"
    assert caught.value.exit_code == 1
    assert caught.value.raw_record is None


def test_completed_turn_without_attempt_is_result_unavailable(fake: Fake) -> None:
    fake.script(
        turn_show=[{"fixture": "completed_result_unavailable"}], session_transcript=[page()]
    )
    turn = fake.session_client().open_turn(TurnRef(CAMP, SESSION, TURN))
    with pytest.raises(ObeyError) as caught:
        turn.wait()
    assert caught.value.code == "result_unavailable"


# Capability gates: Go's exact protocol and feature lists, checked before any child.

ALL_SEND = ("chat_surfaces", "durable_turns", "send_acceptance")


def gate_code(missing: str) -> str:
    """Go: a missing CLI protocol is unsupported_protocol, a missing daemon feature
    unsupported_capability."""
    return "unsupported_protocol" if missing in SESSION_PROTOCOLS else "unsupported_capability"


@pytest.mark.parametrize(
    ("missing", "model"),
    [
        ("session_send", ""),
        *((feature, "") for feature in ALL_SEND),
        ("per_turn_model", "chosen"),
    ],
)
def test_send_gates_before_spawning(fake: Fake, missing: str, model: str) -> None:
    fake.script(session_info=[session_info()], session_send=[{"fixture": "send_immediate"}])
    session = fake.session_client(without=(missing,)).open_session(REF)
    with pytest.raises(ObeyError) as caught:
        session.send("hello", model=model, **KEYS)
    assert caught.value.code == gate_code(missing)
    assert caught.value.idempotency_key == "key1"
    assert not caught.value.acceptance_indeterminate
    assert "session send" not in commands(fake)


def test_per_turn_model_is_only_needed_with_a_model(fake: Fake) -> None:
    fake.script(session_info=[session_info()], session_send=[{"fixture": "send_immediate"}])
    session = fake.session_client(without=("per_turn_model",)).open_session(REF)
    assert session.send("hello", **KEYS).ref.turn_id == TURN


@pytest.mark.parametrize(
    ("missing", "operation", "command"),
    [
        ("turn_cancel", "cancel", "turn cancel"),
        ("cancel_turn", "cancel", "turn cancel"),
        ("chat_surfaces", "cancel", "turn cancel"),
        ("session_approve", "approve", "session approve"),
        ("chat_surfaces", "approve", "session approve"),
        ("session_stop", "stop", "session stop"),
        ("session_attach", "attach", "session attach"),
        ("chat_surfaces", "attach", "session attach"),
        ("machine_read_errors", "approvals", "session approvals"),
    ],
)
def test_controls_gate_before_spawning(
    fake: Fake, missing: str, operation: str, command: str
) -> None:
    fake.script(session_info=[session_info()])
    client = fake.session_client(without=(missing,))
    calls = {
        "cancel": lambda: client.open_turn(TurnRef(CAMP, SESSION, TURN)).cancel(),
        "approve": lambda: client.open_session(REF).respond_approval(
            ApprovalDecision(call_id="call1", approve=True)
        ),
        "stop": lambda: client.open_session(REF).stop(),
        "attach": lambda: client.open_session(REF).attach(),
        "approvals": lambda: client.open_session(REF).pending_approvals(),
    }
    if missing == "machine_read_errors":
        calls["approvals"] = lambda: client.open_turn(TurnRef(CAMP, SESSION, TURN))
        command = "turn show"
    fake.script(session_info=[session_info()], turn_show=[turn_doc("running")])
    with pytest.raises(ObeyError) as caught:
        calls[operation]()
    assert caught.value.code == gate_code(missing)
    assert caught.value.session == REF
    assert command not in commands(fake)


def test_observe_follow_needs_chat_surfaces(fake: Fake) -> None:
    fake.script(observe=[observe_fixture("observe_finite")])
    client = fake.session_client(camp=CAMP, without=("chat_surfaces",))
    with client.observe() as stream:
        assert drain(stream)[1] is None
    with pytest.raises(ObeyError) as caught:
        client.observe(follow=True)
    assert caught.value.code == "unsupported_capability"
    assert commands(fake).count("observe") == 1


# The wait algorithm without the 250 ms reread tick, so each reread is one Go names.


def test_marker_reread_finds_a_turn_finished_before_the_marker(
    fake: Fake, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("obey._session_ops.TURN_POLL_INTERVAL", 60.0)
    fake.script(
        turn_show=[turn_doc("running"), turn_doc("running"), turn_doc("completed", "a1")],
        session_attach=[{"records": [MARKER], "block": True}],
        session_transcript=RETAINED,
    )
    turn = fake.session_client().open_turn(TurnRef(CAMP, SESSION, TURN))
    assert turn.wait(timeout=10).text == "Done"
    assert before_transcript(fake).count("turn show") == 3


@pytest.mark.parametrize("resolves", [False, True])
def test_attach_eof_rereads_before_reporting(
    fake: Fake, monkeypatch: pytest.MonkeyPatch, resolves: bool
) -> None:
    monkeypatch.setattr("obey._session_ops.TURN_POLL_INTERVAL", 60.0)
    last = turn_doc("completed", "a1") if resolves else turn_doc("running")
    fake.script(
        turn_show=[turn_doc("running"), turn_doc("running"), turn_doc("running"), last],
        session_attach=[{"records": [MARKER]}],
        session_transcript=RETAINED,
    )
    turn = fake.session_client().open_turn(TurnRef(CAMP, SESSION, TURN))
    if resolves:
        assert turn.wait(timeout=10).text == "Done"
    else:
        with pytest.raises(ObeyError) as caught:
            turn.wait(timeout=10)
        assert caught.value.code == "incomplete_stream"
    assert before_transcript(fake).count("turn show") == 4


def before_transcript(fake: Fake) -> list[str]:
    """Commands before the retained read; Go rereads state once more after it."""
    seen = commands(fake)
    return seen[: seen.index("session transcript")] if "session transcript" in seen else seen


def test_foreign_last_record_of_an_exiting_child(fake: Fake) -> None:
    foreign = attach_record({"marker": {"type": "ATTACH_MARKER_TYPE_BACKFILL_COMPLETE"}})
    foreign["requested_session_id"] = "other"
    fake.script(
        session_info=[session_info()],
        session_attach=[{"records": [MARKER, foreign], "exit": 1}],
    )
    with fake.session_client().open_session(REF).attach() as stream:
        events, error = drain(stream)
    assert len(events) == 1
    assert error is not None
    assert error.code == "scope_mismatch"


def test_failed_wait_ends_its_attach_child(fake: Fake) -> None:
    foreign = attach_record({"marker": {"type": "ATTACH_MARKER_TYPE_BACKFILL_COMPLETE"}})
    foreign["campaign_id"] = "other"
    fake.script(
        turn_show=[turn_doc("running")],
        session_attach=[{"records": [MARKER, foreign], "block": True}],
    )
    turn = fake.session_client().open_turn(TurnRef(CAMP, SESSION, TURN))
    with pytest.raises(ObeyError) as caught:
        turn.wait()
    assert caught.value.code == "scope_mismatch"
    attach = next(c for c in fake.calls() if c["argv"][:2] == ["session", "attach"])
    with pytest.raises(ProcessLookupError):
        os.kill(attach["pid"], 0)
    assert "session stop" not in commands(fake)


# Establishment: the first record is bounded by the unary timeout, never the stream.


@pytest.fixture
def short_establishment(monkeypatch: pytest.MonkeyPatch) -> float:
    for module in ("obey._session_ops", "obey._sync.session", "obey._async.session"):
        monkeypatch.setattr(f"{module}.UNARY_TIMEOUT", 0.5)
    return 0.5


@pytest.mark.usefixtures("short_establishment")
def test_attach_outlives_its_establishment_window(fake: Fake) -> None:
    fake.script(
        session_info=[session_info()], session_attach=[{"records": [MARKER], "block": True}]
    )
    with fake.session_client().open_session(REF).attach() as stream:
        assert next(stream).kind is EventKind.MARKER
        time.sleep(1.0)
        pid = next(c["pid"] for c in fake.calls() if c["argv"][:2] == ["session", "attach"])
        os.kill(pid, 0)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


@pytest.mark.usefixtures("short_establishment")
def test_attach_establishment_is_bounded(fake: Fake) -> None:
    fake.script(session_info=[session_info()], session_attach=[{"records": [], "block": True}])
    session = fake.session_client().open_session(REF)
    started = time.monotonic()
    with pytest.raises(ObeyError) as caught:
        session.attach()
    assert caught.value.code == "timeout"
    assert time.monotonic() - started < 5


@pytest.mark.usefixtures("short_establishment")
def test_wait_outlives_its_establishment_window(fake: Fake) -> None:
    fake.script(
        turn_show=[turn_doc("running")] * 7 + [turn_doc("completed", "a1")],
        session_attach=[{"records": [MARKER], "block": True}],
        session_transcript=RETAINED,
    )
    turn = fake.session_client().open_turn(TurnRef(CAMP, SESSION, TURN))
    started = time.monotonic()
    assert turn.wait().text == "Done"
    assert time.monotonic() - started > 1.0
