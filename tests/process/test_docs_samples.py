"""Every Python sample in README.md and every script in examples/ runs against the
fake ``obey`` found on PATH, exactly as a reader would run it."""

from __future__ import annotations

import json
import os
import re
import runpy
import signal
import threading
from pathlib import Path
from typing import Any

import pytest
from support import CORPUS, SESSION_FEATURES, Fake, session_doctor

from fleet_docs import POOLS, USAGE

ROOT = Path(__file__).parents[2]
CAMP, SESSION, TURN = "c1", "s1", "t1"


def readme_samples() -> list[str]:
    text = (ROOT / "README.md").read_text()
    return re.findall(r"```python\n(.*?)```", text, re.DOTALL)


def corpus(name: str, **scope: str) -> dict[str, Any]:
    loaded = json.loads((CORPUS / f"{name}.json").read_text())
    records = [{**scope, **r} for r in loaded["records"]]
    return {"records": records, "exit": loaded["exit_code"]}


def doctor() -> str:
    doc = json.loads(session_doctor())
    caps = doc["capabilities"]
    caps["session_run"] = {"protocol": "obey.session.run", "versions": [1, 2]}
    caps["session_timers"] = {"protocol": "obey.session.timers", "versions": [1, 2]}
    return json.dumps(doc)


def turn_show(status: str) -> dict[str, Any]:
    turn: dict[str, Any] = {
        "id": TURN,
        "session_id": SESSION,
        "campaign_id": CAMP,
        "version": 2,
        "status": status,
    }
    if status == "completed":
        turn["latest_attempt"] = {
            "id": "a1",
            "turn_id": TURN,
            "state": "completed",
            "attempt_number": 1,
        }
    return {"document": {"schema_version": "obey.turn.v1", "turn": turn, "next_actions": []}}


def retained() -> dict[str, Any]:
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
    return {"document": {"entries": [entry], "page": {"next_cursor": "", "has_more": False}}}


def attach(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "protocol": "obey.session.attach",
        "version": 1,
        "type": "event",
        "payload_type": "local.v1.AttachSessionResponse",
        "payload": payload,
        "campaign_id": CAMP,
        "session_id": SESSION,
        "requested_session_id": SESSION,
        "observed_session_id": SESSION,
    }


@pytest.fixture
def on_path(sync_fake: Fake, monkeypatch: pytest.MonkeyPatch) -> Fake:
    """The fake as ``obey`` on PATH, with every protocol and feature advertised."""
    monkeypatch.setenv("PATH", f"{sync_fake.root}{os.pathsep}{os.environ['PATH']}")
    for key, value in sync_fake.env(
        SDK_DOCTOR=doctor(),
        SDK_FEATURES=json.dumps(dict.fromkeys(SESSION_FEATURES, True)),
        SDK_SCRIPT=str(sync_fake.script_path),
        SDK_MODE="fixture:v2_completed",
    ).items():
        monkeypatch.setenv(key, value)
    sync_fake.script()
    return sync_fake


def run_example(name: str, *args: str) -> None:
    module = runpy.run_path(str(ROOT / "examples" / name))
    module["main"](*args)


def test_readme_has_the_expected_samples() -> None:
    assert len(readme_samples()) == 4


@pytest.mark.parametrize("index", [0, 2])
def test_readme_sample_runs(on_path: Fake, index: int, capsys: pytest.CaptureFixture[str]) -> None:
    exec(compile(readme_samples()[index], f"README.md sample {index}", "exec"), {})
    lines = capsys.readouterr().out.splitlines()
    assert lines[-1] == "Done"
    assert [c["argv"][0] for c in on_path.calls()].count("run") == 1


def test_readme_streaming_sample_prints_deltas(
    on_path: Fake, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SDK_MODE", "deltas")
    exec(compile(readme_samples()[1], "README.md streaming sample", "exec"), {})
    assert capsys.readouterr().out.splitlines() == ["Done", "2 output tokens"]


def test_readme_error_sample_reports_the_code(
    on_path: Fake, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SDK_MODE", "fixture:v2_daemon_failure")
    exec(compile(readme_samples()[2], "README.md errors sample", "exec"), {})
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("daemon_error ")
    assert out[1] == "session: s1"


def test_durable_job_example_resumes_with_the_same_key(
    on_path: Fake, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    send = corpus("send_queued")
    send["echo_send"] = True
    on_path.script(
        session_create=[{"fixture": "create_success"}],
        session_info=[{"document": {"session": {"id": SESSION, "campaign_id": CAMP}}}],
        session_send=[send],
        turn_show=[turn_show("completed")],
        session_transcript=[retained()],
    )
    job = tmp_path / "job.json"
    run_example("durable_job.py", str(job))
    run_example("durable_job.py", str(job))
    assert capsys.readouterr().out.splitlines() == ["Done", "Done"]
    saved = json.loads(job.read_text())
    assert saved["session"] == [CAMP, SESSION]
    keys = [
        c["argv"][c["argv"].index("--idempotency-key") + 1]
        for c in on_path.calls()
        if c["argv"][:2] == ["session", "send"]
    ]
    assert keys == [saved["key"], saved["key"]]
    assert [c["argv"][:2] for c in on_path.calls()].count(["session", "create"]) == 1


def test_approvals_example_approves_allowed_tools_and_denies_others(
    on_path: Fake, capsys: pytest.CaptureFixture[str]
) -> None:
    def approval(call_id: str, tool: str) -> dict[str, Any]:
        request = {"call_id": call_id, "tool_name": tool, "arguments": "{}"}
        return {"session_id": SESSION, "campaign_id": CAMP, "request": request}

    on_path.script(
        session_info=[{"document": {"session": {"id": SESSION, "campaign_id": CAMP}}}],
        session_approvals=[
            {"document": {"approvals": [approval("c1", "fetch_url"), approval("c2", "shell")]}}
        ],
        session_approve=[
            corpus("approve_success", campaign_id=CAMP, session_id=SESSION, call_id=call)
            for call in ("c1", "c2")
        ],
    )
    run_example("approvals.py", CAMP, SESSION)
    assert capsys.readouterr().out.splitlines() == ["fetch_url approved", "shell denied"]
    decisions = [c["argv"] for c in on_path.calls() if c["argv"][:2] == ["session", "approve"]]
    assert len(decisions) == 2


def test_observe_example_follows_until_interrupted(
    on_path: Fake, capsys: pytest.CaptureFixture[str]
) -> None:
    history = corpus("observe_finite", campaign_id=CAMP)["records"][0]
    on_path.script(observe=[{"records": [history], "block": True}])
    interrupt = threading.Timer(3.0, signal.pthread_kill, (threading.get_ident(), signal.SIGINT))
    interrupt.start()
    with pytest.raises(KeyboardInterrupt):
        run_example("observe.py")
    interrupt.join()
    assert capsys.readouterr().out.splitlines()[0] == "s1 AGENT_COMPLETION Done"


def test_timers_example_receives_the_due_prompt(
    on_path: Fake, capsys: pytest.CaptureFixture[str]
) -> None:
    send = corpus("send_queued")
    send["echo_send"] = True
    marker = attach({"marker": {"type": "ATTACH_MARKER_TYPE_BACKFILL_COMPLETE"}})
    fired = attach(
        {
            "live": {
                "type": "AGENT_TIMER_FIRED",
                "session_id": SESSION,
                "durable_sequence": "12",
                "timer_fired": {
                    "timer_id": "1",
                    "label": "deploy check",
                    "due_at": "2026-12-10T02:43:24Z",
                    "prompt": "ask me how the deploy went",
                },
            }
        }
    )
    timer = {
        "timer_id": "1",
        "label": "deploy check",
        "due_at": "2026-12-10T02:43:24Z",
        "length_ms": "600000",
        "has_prompt": True,
    }
    stop = corpus("stop_success", campaign_id=CAMP, session_id=SESSION)
    stop["records"][0]["payload"] = {"session": {"id": SESSION, "campaign_id": CAMP}}
    on_path.script(
        session_create=[{"fixture": "create_success"}],
        session_attach=[{"records": [marker, fired], "block": True}],
        session_send=[send],
        turn_show=[turn_show("completed")],
        session_transcript=[retained()],
        session_timers=[{"document": {"timers": [timer]}}],
        session_stop=[stop],
    )
    run_example("timers.py")
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("pending: 1 deploy check 2026-12-10")
    assert out[-1] == "due: deploy check ask me how the deploy went"
    create = next(c["argv"] for c in on_path.calls() if c["argv"][:2] == ["session", "create"])
    assert "--timer-prompts-to-client" in create


def pool_env(on_path: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    doc = json.loads(doctor())
    doc["capabilities"]["session_min_context"] = {
        "protocol": "obey.session.min_context",
        "versions": [1],
    }
    answers = {
        "pools status": {"document": {**POOLS, "pools": POOLS["pools"][:1]}},
        "usage rollup": {"document": USAGE},
    }
    path = on_path.root / "fleet.json"
    path.write_text(json.dumps(answers))
    monkeypatch.setenv("SDK_DOCTOR", json.dumps(doc))
    monkeypatch.setenv("SDK_CATALOG_MODE", "fleet")
    monkeypatch.setenv("SDK_FLEET", str(path))


def check_pool_output(
    on_path: Fake, capsys: pytest.CaptureFixture[str], *, unavailable: bool
) -> None:
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "Done"
    assert out[1] == "team-pool: 1 of 4 slots free"
    assert out[2] == "laptop 3 1500"
    assert out[3:] == (["no usage from studio not reachable"] if unavailable else [])
    run = next(c["argv"] for c in on_path.calls() if c["argv"][0] == "run")
    assert run[run.index("--min-context") + 1] == "32768"
    assert run[run.index("--provider") + 1] == run[run.index("--model") + 1] == "team-pool"


def test_readme_pools_sample_runs(
    on_path: Fake, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pool_env(on_path, monkeypatch)
    exec(compile(readme_samples()[3], "README.md pools sample", "exec"), {})
    check_pool_output(on_path, capsys, unavailable=False)


def test_pools_example_runs(
    on_path: Fake, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pool_env(on_path, monkeypatch)
    run_example("pools.py")
    check_pool_output(on_path, capsys, unavailable=True)
