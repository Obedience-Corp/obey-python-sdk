"""Session timers against a scripted fake ``obey``, after Go's
``TestProcessSessionTimersListCancelAndOwner``. Each test runs with ``Client``
and with ``AsyncClient``."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest
from support import Fake, session_doctor

from obey import EventKind, ObeyError, RunOptions, SessionRef, TurnRef

CAMP, SESSION, TURN = "c1", "s1", "t1"
REF = SessionRef(CAMP, SESSION)
STRETCH: dict[str, Any] = {
    "timer_id": "1",
    "label": "stretch",
    "due_at": "2026-12-08T17:00:00Z",
    "length_ms": "600000",
}
STANDUP = {
    "timer_id": "2",
    "label": "standup",
    "due_at": "2026-12-08T18:00:00.5Z",
    "has_prompt": True,
    "every_ms": 3600000,
    "repeats_left": 3,
}


NOT_FOUND: dict[str, Any] = {
    "schema": "obey.machine.error",
    "version": 1,
    "operation": "session.cancel_timer",
    "code": "not_found",
    "message": "timer 9 not found",
    "campaign_id": CAMP,
    "session_id": SESSION,
}
CANCEL_TIMER = "session cancel-timer"


def timers_doctor(*versions: int, run: tuple[int, ...] = (1, 2)) -> str:
    doc = json.loads(session_doctor())
    doc["capabilities"]["session_run"] = {"protocol": "obey.session.run", "versions": list(run)}
    if versions:
        doc["capabilities"]["session_timers"] = {
            "protocol": "obey.session.timers",
            "versions": list(versions),
        }
    return json.dumps(doc)


def info() -> dict[str, Any]:
    return {"document": {"session": {"id": SESSION, "campaign_id": CAMP}}}


def argv_of(fake: Fake, command: str) -> list[list[str]]:
    words = command.split()
    return [c["argv"] for c in fake.calls() if c["argv"][: len(words)] == words]


def code_of(call: Any) -> str:
    with pytest.raises(ObeyError) as caught:
        call()
    return caught.value.code


def test_list_and_cancel_timers(fake: Fake) -> None:
    cancels: list[dict[str, Any]] = [
        {"document": {"timer": STRETCH}},
        {"records": [NOT_FOUND], "exit": 1},
    ]
    fake.script(
        session_info=[info()],
        session_timers=[{"document": {"timers": [STRETCH, STANDUP]}}],
        **{CANCEL_TIMER: cancels},
    )
    session = fake.session_client(doctor=timers_doctor(1, 2)).open_session(REF)
    first, second = session.timers()
    assert (first.timer_id, first.label, first.length, first.has_prompt) == (
        "1",
        "stretch",
        timedelta(minutes=10),
        False,
    )
    assert (second.has_prompt, second.every, second.repeats_left) == (True, timedelta(hours=1), 3)
    assert second.due_at.microsecond == 500_000
    assert first.raw == STRETCH
    assert session.cancel_timer(" 1 ").label == "stretch"
    assert code_of(lambda: session.cancel_timer("9")) == "not_found"
    assert code_of(lambda: session.cancel_timer(" ")) == "invalid_input"
    assert code_of(lambda: session.cancel_timer("1\n2")) == "invalid_input"
    tail = ["--campaign", CAMP, "--json", "--errors-json"]
    assert argv_of(fake, "session timers") == [["session", "timers", "id:" + SESSION, *tail]]
    cancel_argv = argv_of(fake, "session cancel-timer")
    assert cancel_argv == [
        ["session", "cancel-timer", "id:" + SESSION, "1", *tail],
        ["session", "cancel-timer", "id:" + SESSION, "9", *tail],
    ]


@pytest.mark.parametrize(
    "document",
    [
        {"timers": [{"label": "no id", "due_at": "2026-12-08T17:00:00Z"}]},
        {"timers": [{"timer_id": "1", "due_at": "tomorrow"}]},
        {"timers": [{"timer_id": "1", "due_at": "2026-12-08T17:00:00Z", "length_ms": 1.5}]},
        {"timers": "none"},
        [],
    ],
)
def test_malformed_timer_documents_are_protocol_errors(fake: Fake, document: Any) -> None:
    fake.script(session_info=[info()], session_timers=[{"document": document}])
    session = fake.session_client(doctor=timers_doctor(1)).open_session(REF)
    assert code_of(session.timers) == "protocol_error"


def test_cancelled_timer_must_be_an_object(fake: Fake) -> None:
    fake.script(session_info=[info()], **{CANCEL_TIMER: [{"document": {}}]})
    session = fake.session_client(doctor=timers_doctor(1)).open_session(REF)
    assert code_of(lambda: session.cancel_timer("1")) == "protocol_error"


def test_create_passes_timer_options_gated_by_version(fake: Fake) -> None:
    fake.script(session_create=[{"fixture": "create_success"}])
    client = fake.session_client(doctor=timers_doctor(1, 2), camp=CAMP)
    client.create_session(provider="p", model="m", timer_owner="nora:main")
    client.create_session(
        provider="p", model="m", timer_owner="nora:main", timer_prompts_to_client=True
    )
    owner, prompts = (" ".join(a) for a in argv_of(fake, "session create"))
    assert "--timer-owner nora:main" in owner
    assert "--timer-prompts-to-client" not in owner
    assert "--timer-prompts-to-client" in prompts

    v1 = fake.session_client(doctor=timers_doctor(1), camp=CAMP)
    v1.create_session(provider="p", model="m", timer_owner="nora:main")
    refused = lambda: v1.create_session(  # noqa: E731
        provider="p", model="m", timer_owner="nora:main", timer_prompts_to_client=True
    )
    assert code_of(refused) == "unsupported_protocol"
    assert len(argv_of(fake, "session create")) == 3


def test_obey_without_session_timers_refuses_before_any_timer_command(fake: Fake) -> None:
    fake.script(session_info=[info()], session_timers=[{"document": {"timers": []}}])
    client = fake.session_client(doctor=timers_doctor(), camp=CAMP)
    session = client.open_session(REF)
    assert code_of(session.timers) == "unsupported_protocol"
    assert code_of(lambda: session.cancel_timer("1")) == "unsupported_protocol"
    assert (
        code_of(lambda: client.create_session(provider="p", model="m", timer_owner="nora:main"))
        == "unsupported_protocol"
    )
    one_shot = RunOptions(provider="p", model="m", timer_owner="nora:main")
    assert code_of(lambda: client.run_prompt("hi", options=one_shot)) == "unsupported_protocol"
    prompts = RunOptions(provider="p", model="m", timer_prompts_to_client=True)
    assert code_of(lambda: client.run_prompt("hi", options=prompts)) == "unsupported_protocol"
    sent = {tuple(c["argv"][:2]) for c in fake.calls()}
    for command in (("session", "timers"), ("session", "cancel-timer"), ("session", "create")):
        assert command not in sent
    assert not any(c["argv"][:1] == ["run"] for c in fake.calls())


def test_one_shot_run_passes_timer_options(fake: Fake) -> None:
    client = fake.session_client(doctor=timers_doctor(1, 2, run=(1,)), camp=CAMP)
    options = RunOptions(
        provider="p", model="m", timer_owner="nora:main", timer_prompts_to_client=True
    )
    client.run_prompt("hi", options=options)
    run = " ".join(next(c["argv"] for c in fake.calls() if c["argv"][:1] == ["run"]))
    assert "--timer-owner nora:main" in run
    assert "--timer-prompts-to-client" in run


def attach_record(payload: Any, turn: str = "") -> dict[str, Any]:
    record: dict[str, Any] = {
        "protocol": "obey.session.attach",
        "version": 1,
        "type": "event",
        "requested_session_id": SESSION,
        "observed_session_id": SESSION,
        "campaign_id": CAMP,
        "session_id": SESSION,
        "payload_type": "local.v1.AttachSessionResponse",
        "payload": payload,
    }
    if turn:
        record["turn_id"] = turn
    return record


MARKER = attach_record({"marker": {"type": "ATTACH_MARKER_TYPE_BACKFILL_COMPLETE"}})
# The record Obey 0.13.0 sent for a 2s timer set with a prompt in a session
# created with timer_prompts_to_client, rescoped to the test identities.
FIRED = attach_record(
    {
        "live": {
            "type": "AGENT_TIMER_FIRED",
            "session_id": SESSION,
            "timestamp": "2026-12-10T02:43:24.405776267Z",
            "durable_sequence": "12",
            "timer_fired": {
                "timer_id": "1",
                "label": "soon",
                "due_at": "2026-12-10T02:43:24.403789849Z",
                "late_ms": "1",
                "prompt": "draw a cat",
            },
        }
    }
)


def test_attach_projects_a_fired_timer_without_a_turn(fake: Fake) -> None:
    fake.script(session_info=[info()], session_attach=[{"records": [MARKER, FIRED], "block": True}])
    session = fake.session_client(doctor=timers_doctor(1, 2)).open_session(REF)
    with session.attach() as stream:
        assert next(stream).kind == EventKind.MARKER
        event = next(stream)
    assert event.kind == EventKind.TIMER_FIRED
    assert event.turn_id == ""
    assert event.durable_sequence == 12
    fired = event.timer_fired
    assert fired is not None
    assert (fired.timer_id, fired.label, fired.prompt) == ("1", "soon", "draw a cat")
    assert (fired.late, fired.repeats_left) == (timedelta(milliseconds=1), 0)
    assert fired.due_at.microsecond == 403789
    assert event.completion is None


def test_a_fired_timer_during_wait_is_not_the_turn_result(fake: Fake) -> None:
    turn = {
        "id": TURN,
        "session_id": SESSION,
        "campaign_id": CAMP,
        "version": 2,
        "status": "running",
    }
    done = {
        **turn,
        "status": "completed",
        "latest_attempt": {"id": "a1", "turn_id": TURN, "state": "completed", "attempt_number": 1},
    }

    def show(t: dict[str, Any]) -> dict[str, Any]:
        return {"document": {"schema_version": "obey.turn.v1", "turn": t, "next_actions": []}}

    entry = {
        "id": "e2",
        "session_id": SESSION,
        "campaign_id": CAMP,
        "sequence_number": 2,
        "kind": "completion",
        "activity_type": "AGENT_COMPLETION",
        "content": "Done",
        "turn_id": TURN,
        "attempt_id": "a1",
    }
    retained = {"document": {"entries": [entry], "page": {"next_cursor": "", "has_more": False}}}
    fake.script(
        turn_show=[show(turn), show(turn), show(turn), show(done)],
        session_attach=[{"records": [MARKER, FIRED], "block": True}],
        session_transcript=[retained],
    )
    result = fake.session_client().open_turn(TurnRef(CAMP, SESSION, TURN)).wait(timeout=10)
    assert result.text == "Done"
    assert result.turn_id == TURN
    assert len(argv_of(fake, "session attach")) == 1
