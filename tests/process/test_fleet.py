"""Pool, machine and usage reads and the minimum context option against a fake ``obey``.

Each test runs once with ``Client`` and once with ``AsyncClient``.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from support import Fake, session_doctor

from fleet_docs import MACHINES, POOLS, STATUS, USAGE
from obey import ObeyError, UsageRollupRequest

ANSWERS = {
    "pools status": {"document": POOLS},
    "machines list": {"document": MACHINES},
    "machines status": {"document": STATUS},
    "usage rollup": {"document": USAGE},
}
CALLS: dict[str, tuple[Any, ...]] = {
    "pools": (),
    "machines": (),
    "machine_status": (),
    "usage_rollup": (UsageRollupRequest(by=("machine",)),),
}
ARGV = {
    "pools": ["pools", "status", "--json"],
    "machines": ["machines", "list", "--json"],
    "machine_status": ["machines", "status", "--json"],
    "usage_rollup": ["usage", "rollup", "--json", "--by", "machine"],
}


def fleet_client(fake: Fake, mode: str = "fleet", answers: dict[str, Any] | None = None) -> Any:
    path = fake.root / "fleet.json"
    path.write_text(json.dumps(answers or ANSWERS))
    return fake.client(env={"SDK_CATALOG_MODE": mode, "SDK_FLEET": str(path)})


@pytest.mark.parametrize("method", CALLS)
def test_reads_decode_and_use_exact_argv(fake: Fake, method: str) -> None:
    result = getattr(fleet_client(fake), method)(*CALLS[method])
    assert result.raw
    assert fake.commands() == ["doctor", ARGV[method][0]]
    calls = fake.calls()
    assert calls[0]["argv"] == ["doctor", "--json", "--capabilities-only"]
    assert calls[1]["argv"] == ARGV[method]


@pytest.mark.parametrize("method", CALLS)
def test_missing_capability_runs_no_command(fake: Fake, method: str) -> None:
    with pytest.raises(ObeyError) as caught:
        getattr(fleet_client(fake, mode="normal"), method)(*CALLS[method])
    assert caught.value.code == "unsupported_protocol"
    assert fake.commands() == ["doctor"]


@pytest.mark.parametrize("method", CALLS)
@pytest.mark.parametrize("change", [{"schema": "obey.other"}, {"version": 2}])
def test_wrong_schema_or_version_is_protocol_error(
    fake: Fake, method: str, change: dict[str, Any]
) -> None:
    key = {
        "pools": "pools status",
        "machines": "machines list",
        "machine_status": "machines status",
        "usage_rollup": "usage rollup",
    }[method]
    answers = {k: {"document": {**v["document"], **change}} for k, v in ANSWERS.items()}
    with pytest.raises(ObeyError) as caught:
        getattr(fleet_client(fake, answers=answers), method)(*CALLS[method])
    assert caught.value.code == "protocol_error"
    assert caught.value.raw_record is not None
    assert key.split()[0] in fake.commands()


def test_named_arguments_and_scope_mismatch(fake: Fake) -> None:
    one_pool = {**POOLS, "pools": POOLS["pools"][:1]}
    client = fleet_client(fake, answers={**ANSWERS, "pools status": {"document": one_pool}})
    assert client.pools("team-pool").pools[0].name == "team-pool"
    with pytest.raises(ObeyError) as caught:
        client.pools("other-pool")
    assert caught.value.code == "scope_mismatch"
    with pytest.raises(ObeyError) as caught:
        client.machine_status("laptop")
    assert caught.value.code == "scope_mismatch"
    argv = [c["argv"] for c in fake.calls() if c["argv"][0] in ("pools", "machines")]
    assert argv == [
        ["pools", "status", "team-pool", "--json"],
        ["pools", "status", "other-pool", "--json"],
        ["machines", "status", "laptop", "--json"],
    ]


def test_usage_rollup_full_argv(fake: Fake) -> None:
    request = UsageRollupRequest(
        since="7d", until="1d", by=("machine", "model"), camp="my-camp", fleet=True
    )
    fleet_client(fake).usage_rollup(request)
    assert fake.calls()[1]["argv"] == [
        "usage",
        "rollup",
        "--json",
        "--since",
        "7d",
        "--until",
        "1d",
        "--by",
        "machine,model",
        "--campaign",
        "my-camp",
        "--fleet",
    ]


def test_invalid_usage_column_runs_nothing(fake: Fake) -> None:
    with pytest.raises(ObeyError) as caught:
        fleet_client(fake).usage_rollup(UsageRollupRequest(by=("tenant",)))
    assert caught.value.code == "invalid_options"
    assert fake.commands() == []


def test_nonzero_exit_and_machine_error(fake: Fake) -> None:
    failing = {"pools status": {"document": POOLS, "exit": 3}}
    with pytest.raises(ObeyError) as caught:
        fleet_client(fake, answers=failing).pools()
    assert caught.value.code == "command_error"
    assert caught.value.exit_code == 3
    error = {
        "schema": "obey.machine.error",
        "version": 1,
        "operation": "obey.pools.status",
        "code": "not_found",
        "message": "no such pool",
    }
    with pytest.raises(ObeyError) as caught:
        fleet_client(fake, answers={"pools status": {"document": error, "exit": 2}}).pools()
    assert caught.value.code == "not_found"


def min_context_doctor(*, with_key: bool) -> str:
    doc = json.loads(session_doctor())
    doc["capabilities"]["session_run"] = {"protocol": "obey.session.run", "versions": [1]}
    if with_key:
        doc["capabilities"]["session_min_context"] = {
            "protocol": "obey.session.min_context",
            "versions": [1],
        }
    return json.dumps(doc)


def test_run_min_context_flag_and_capability(fake: Fake) -> None:
    route = {"provider": "team-pool", "model": "team-pool"}
    client = fake.client(env={"SDK_DOCTOR": min_context_doctor(with_key=True)})
    client.run_prompt("hi", min_context=16384, **route)
    client.run_prompt("hi", **route)
    runs = [c["argv"] for c in fake.calls() if c["argv"][0] == "run"]
    assert runs[0][-2:] == ["--min-context", "16384"]
    assert "--min-context" not in runs[1]


def test_run_min_context_refused_without_capability(fake: Fake) -> None:
    client = fake.client(env={"SDK_DOCTOR": min_context_doctor(with_key=False)})
    with pytest.raises(ObeyError) as caught:
        client.run_prompt("hi", provider="p", model="m", min_context=16384)
    assert caught.value.code == "unsupported_protocol"
    assert "run" not in fake.commands()
    with pytest.raises(ObeyError) as caught:
        client.run_prompt("hi", provider="p", model="m", min_context=-1)
    assert caught.value.code == "invalid_options"


def test_create_session_min_context(fake: Fake) -> None:
    doc = json.loads(session_doctor())
    doc["capabilities"]["session_min_context"] = {
        "protocol": "obey.session.min_context",
        "versions": [1],
    }
    fake.script(session_create=[{"fixture": "create_success"}])
    client = fake.session_client(doctor=json.dumps(doc), camp="c1")
    client.create_session(provider="team-pool", model="team-pool", min_context=8192)
    client.create_session(provider="team-pool", model="team-pool")
    creates = [c["argv"] for c in fake.calls() if c["argv"][:2] == ["session", "create"]]
    assert creates[0][-2:] == ["--min-context", "8192"]
    assert "--min-context" not in creates[1]


def test_create_session_min_context_refusals(fake: Fake) -> None:
    fake.script(session_create=[{"fixture": "create_success"}])
    client = fake.session_client(camp="c1")
    with pytest.raises(ObeyError) as caught:
        client.create_session(provider="p", model="m", min_context=8192)
    assert caught.value.code == "unsupported_protocol"
    with pytest.raises(ObeyError) as caught:
        client.create_session(provider="p", model="m", min_context=-5)
    assert caught.value.code == "invalid_options"
    assert "session" not in fake.commands()
