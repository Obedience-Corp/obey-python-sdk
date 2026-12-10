"""Run argument lists, option merging and protocol selection. Ports run.go and options_test.go."""

from typing import Any

import pytest

from obey import Capabilities, ObeyError, ProtocolSupport, RunOptions, SessionOptions
from obey._core.argv import go_duration, plan_run, prepare_run, run_args, wants_daemon_status
from obey._types import StreamFidelity, frozen_mapping


def caps(**protocols: tuple[str, tuple[int, ...]]) -> Capabilities:
    return Capabilities(
        schema="obey.doctor",
        report_version=1,
        protocols=frozen_mapping({k: ProtocolSupport(*v) for k, v in protocols.items()}),
        health_status="pass",
        raw=b"",
    )


RUN_V1 = caps(session_run=("obey.session.run", (1,)))
RUN_V2 = caps(session_run=("obey.session.run", (1, 2)))
LIVE = {"chat_surfaces": True, "durable_turns": True, "turn_identity": True}


def test_run_args_match_go_order_exactly() -> None:
    options = RunOptions(
        provider="p",
        model="m",
        camp="c",
        working_directory="/w",
        agent="a",
        agent_profile="ap",
        timer_owner="nora:main",
        mode="plan",
        reasoning_effort="high",
        festival_id="f",
        task_id="t",
        config={"x": 1, "y": [True]},
        timer_prompts_to_client=True,
        files=("one", "two"),
        run_timeout=90.5,
    )
    assert run_args(options) == [
        "run",
        "--input",
        "-",
        "--json",
        "--provider",
        "p",
        "--model",
        "m",
        "--campaign",
        "c",
        "--workdir",
        "/w",
        "--agent",
        "a",
        "--agent-profile",
        "ap",
        "--timer-owner",
        "nora:main",
        "--mode",
        "plan",
        "--reasoning-effort",
        "high",
        "--festival",
        "f",
        "--task",
        "t",
        "--config",
        '{"x":1,"y":[true]}',
        "--timer-prompts-to-client",
        "--file",
        "one",
        "--file",
        "two",
        "--timeout",
        "1m30.5s",
    ]


def test_run_args_omit_empty_fields_and_never_carry_the_prompt() -> None:
    assert run_args(RunOptions(provider="p", model="m")) == [
        "run",
        "--input",
        "-",
        "--json",
        "--provider",
        "p",
        "--model",
        "m",
    ]


@pytest.mark.parametrize(
    ("nanoseconds", "text"),
    [
        (0, "0s"),
        (1, "1ns"),
        (1500, "1.5µs"),
        (250_000_000, "250ms"),
        (1_000_000_000, "1s"),
        (90_500_000_000, "1m30.5s"),
        (3_600_000_000_000, "1h0m0s"),
        (-1_500_000, "-1.5ms"),
        (1_800_000_000_000, "30m0s"),
        (3_723_000_000_001, "1h2m3.000000001s"),
    ],
)
def test_go_duration_strings(nanoseconds: int, text: str) -> None:
    assert go_duration(nanoseconds) == text


def test_zero_run_timeout_is_passed_to_disable_the_cli_default() -> None:
    assert run_args(RunOptions(provider="p", model="m", run_timeout=0))[-2:] == ["--timeout", "0s"]


def test_prepare_run_merges_defaults_and_client_camp() -> None:
    defaults = SessionOptions(provider="p", model="m", camp="default-camp", config={"x": 1})
    got = prepare_run(RunOptions(camp="explicit", files=("original",)), defaults, "client-camp")
    assert (got.camp, got.provider, got.files, got.run_timeout) == (
        "explicit",
        "p",
        ("original",),
        None,
    )
    assert got.config == {"x": 1}
    assert prepare_run(RunOptions(), defaults, "client-camp").camp == "client-camp"
    assert prepare_run(RunOptions(), defaults).camp == "default-camp"
    merged = prepare_run(RunOptions(timer_prompts_to_client=True, model="n"), defaults)
    assert merged.timer_prompts_to_client
    assert merged.model == "n"


@pytest.mark.parametrize(
    "options",
    [
        RunOptions(run_timeout=-1),
        RunOptions(run_timeout=float("nan")),
        RunOptions(config=[]),  # type: ignore[arg-type]
        RunOptions(config={"x": float("nan")}),
        RunOptions(config={"x": object()}),
        RunOptions(provider=" ", model="m"),
    ],
)
def test_prepare_run_rejects_before_spawn(options: RunOptions) -> None:
    with pytest.raises(ObeyError) as caught:
        prepare_run(options, SessionOptions(provider="p", model="m"))
    assert caught.value.code == "invalid_options"


def plan(options: RunOptions, capabilities: Capabilities, features: Any) -> Any:
    try:
        return plan_run(options, capabilities, features)
    except ObeyError as exc:
        return exc.code


def test_v2_needs_camp_advertised_protocol_and_daemon_features() -> None:
    with_camp = RunOptions(provider="p", model="m", camp="c")
    assert wants_daemon_status(with_camp, RUN_V2)
    assert not wants_daemon_status(RunOptions(provider="p", model="m"), RUN_V2)
    assert not wants_daemon_status(with_camp, RUN_V1)
    v2 = plan_run(with_camp, RUN_V2, {**LIVE, "send_acceptance": True})
    assert v2.args[-2:] == ("--protocol-version", "2")
    assert (v2.protocol.version, v2.fidelity, v2.require_receipt) == (2, StreamFidelity.LIVE, True)
    v1 = plan_run(with_camp, RUN_V2, {**LIVE, "turn_identity": False})
    assert "--protocol-version" not in v1.args
    assert (v1.protocol.version, v1.fidelity) == (1, StreamFidelity.FINAL_ONLY)
    assert plan_run(with_camp, RUN_V2, None).protocol.version == 1


def test_refusals_happen_before_any_mutation() -> None:
    live = RunOptions(provider="p", model="m", camp="c", require_live_events=True)
    assert plan(live, RUN_V1, None) == "unsupported_capability"
    assert plan(live, RUN_V2, {**LIVE, "chat_surfaces": False}) == "unsupported_capability"
    assert plan(RunOptions(provider="p", model="m"), caps(), None) == "unsupported_protocol"
    owner = RunOptions(provider="p", model="m", timer_owner="o")
    assert plan(owner, RUN_V1, None) == "unsupported_protocol"
    timers_v1 = caps(
        session_run=("obey.session.run", (1,)), session_timers=("obey.session.timers", (1,))
    )
    assert plan(owner, timers_v1, None).protocol.version == 1
    prompts = RunOptions(provider="p", model="m", timer_prompts_to_client=True)
    assert plan(prompts, timers_v1, None) == "unsupported_protocol"


def test_run_timeout_beyond_go_duration_range_is_invalid_options() -> None:
    with pytest.raises(ObeyError) as caught:
        prepare_run(RunOptions(run_timeout=1e10), SessionOptions(provider="p", model="m"))
    assert caught.value.code == "invalid_options"
