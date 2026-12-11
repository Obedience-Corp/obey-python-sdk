"""Both clients against a fake ``obey`` executable.

Tests taking ``fake`` run once with ``Client`` and once with ``AsyncClient``
and must give the same results and error codes. Tests taking ``sync_fake``
cover sync-only mechanics such as threads and the thread runner.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from support import CORPUS, Fake, doctor

from obey import (
    CleanupDisposition,
    EventKind,
    Limits,
    ObeyCanceledError,
    ObeyError,
    ObeyTimeoutError,
    RunOptions,
    SessionOptions,
    StreamFidelity,
)
from obey._core.errors import CoreError
from obey._core.result import Outcome, ResultBuilder
from obey._outcome import Canceled
from obey._sync.process import Process, Runner

FAST = Limits(shutdown_grace=2.0)
LIVE = {"chat_surfaces": True, "durable_turns": True, "turn_identity": True}
ROUTE: dict[str, Any] = {"provider": "p", "model": "m"}


def test_run_v1_success(fake: Fake) -> None:
    client = fake.client()
    with client.stream_prompt("hello", **ROUTE) as stream:
        assert stream.fidelity is StreamFidelity.FINAL_ONLY
        kinds = [event.kind for event in stream]
        result = stream.result()
    assert kinds[0] is EventKind.SESSION_CREATED
    assert result.text == "Done"
    assert result.session.session_id == "s1"
    assert result.usage.cached_tokens == 9007199254740993
    assert result.cleanup is CleanupDisposition.STOPPED
    assert fake.commands() == ["doctor", "run"]
    run = fake.calls()[1]["argv"]
    assert run == ["run", "--input", "-", "--json", "--provider", "p", "--model", "m"]


def test_prompt_bytes_identical_and_absent_from_argv(fake: Fake) -> None:
    prompt = (
        "$(touch /tmp/pwned); `id` | cat & echo 'x' \"y\"\n\tline two \x01\x7f \U0001f600 \u00e9"
    )
    result = fake.client().run_prompt(prompt, **ROUTE)
    assert result.text == "Done"
    assert fake.stdin_path.read_bytes() == prompt.encode("utf-8")
    for call in fake.calls():
        assert all(prompt not in arg and "pwned" not in arg for arg in call["argv"])
    assert not Path("/tmp/pwned").exists()


def test_child_shares_the_process_group(fake: Fake) -> None:
    fake.client().run_prompt("hi", **ROUTE)
    for call in fake.calls():
        assert call["pgid"] == os.getpgid(0)
        assert call["sid"] == os.getsid(0)


def test_socket_cwd_and_env_reach_the_child_only(fake: Fake) -> None:
    before = dict(os.environ)
    cwd = fake.root / "work"
    cwd.mkdir()
    client = fake.client(env={"SDK_VALUE": "override"}, socket="/tmp/obey.sock", cwd=cwd)
    client.run_prompt("hi", **ROUTE)
    calls = fake.calls()
    assert calls[1]["argv"][:3] == ["--socket", "/tmp/obey.sock", "run"]
    assert calls[1]["value"] == "override"
    # The child reports its resolved directory; macOS resolves /tmp to /private/tmp.
    assert calls[1]["cwd"] == os.path.realpath(cwd)
    assert dict(os.environ) == before


@pytest.mark.parametrize(
    "env",
    [{"A=B": "x"}, {"": "x"}, {"A\x00": "x"}, {"A": "x\x00y"}],
)
def test_invalid_env_is_invalid_options_before_spawn(fake: Fake, env: dict[str, str]) -> None:
    before = dict(os.environ)
    with pytest.raises(ObeyError) as caught:
        fake.client_class()(str(fake.binary), env=env)
    assert caught.value.code == "invalid_options"
    assert fake.calls() == []
    assert dict(os.environ) == before


def test_constructor_rejects_missing_and_non_executable_binaries(fake: Fake) -> None:
    with pytest.raises(ObeyError) as missing:
        fake.client_class()(str(fake.root / "absent"))
    assert missing.value.code == "binary_not_found"
    plain = fake.root / "plain"
    plain.write_text("")
    with pytest.raises(ObeyError) as not_exec:
        fake.client_class()(str(plain))
    assert not_exec.value.code == "binary_not_found"
    with pytest.raises(ObeyError) as negative:
        fake.client_class()(str(fake.binary), limits=Limits(event_queue_size=-1))
    assert negative.value.code == "invalid_options"


def test_from_path_finds_obey_on_path(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", f"{fake.root}{os.pathsep}{os.environ['PATH']}")
    with fake.from_path() as client:
        assert client.run_prompt("hi", **ROUTE).text == "Done"


def test_zero_timeout_refuses_without_spawning(fake: Fake) -> None:
    with pytest.raises(ObeyTimeoutError) as caught:
        fake.client().run_prompt("hi", timeout=0, **ROUTE)
    assert caught.value.code == "timeout"
    assert fake.calls() == []


def test_exec_failure_after_construction_is_command_error(fake: Fake) -> None:
    client = fake.client()
    fake.binary.chmod(0o644)
    with pytest.raises(ObeyError) as caught:
        client.run_prompt("hi", **ROUTE)
    assert caught.value.code == "command_error"
    assert caught.value.operation == "start"
    assert fake.calls() == []


def test_ignored_sigchld_does_not_hang(fake: Fake) -> None:
    previous = signal.signal(signal.SIGCHLD, signal.SIG_IGN)
    try:
        result = fake.client().run_prompt("hi", **ROUTE)
    finally:
        signal.signal(signal.SIGCHLD, previous)
    assert result.text == "Done"


def test_closed_client_refuses_without_spawning(fake: Fake) -> None:
    client = fake.client()
    client.close()
    client.close()
    with pytest.raises(ObeyError) as caught:
        client.run_prompt("hi", **ROUTE)
    assert caught.value.code == "closed_client"
    assert fake.calls() == []


def test_invalid_input_and_options_before_spawn(fake: Fake) -> None:
    client = fake.client()
    with pytest.raises(ObeyError) as blank:
        client.run_prompt(" \t\n\u3000", **ROUTE)
    assert blank.value.code == "invalid_input"
    with pytest.raises(ObeyError) as route:
        client.run_prompt("hi", provider="p")
    assert route.value.code == "invalid_options"
    with pytest.raises(ObeyError) as timeout:
        client.run_prompt("hi", timeout=-1, **ROUTE)
    assert timeout.value.code == "invalid_options"
    assert fake.calls() == []


def test_capabilities_cached_by_executable_identity(fake: Fake) -> None:
    client = fake.client()
    first = client.capabilities()
    assert client.capabilities() is first
    assert fake.commands() == ["doctor"]
    client.refresh_capabilities()
    assert fake.commands() == ["doctor", "doctor"]
    text = fake.binary.read_text()
    fake.binary.write_text(text + "\n")
    client.capabilities()
    assert fake.commands() == ["doctor", "doctor", "doctor"]


@pytest.mark.parametrize(
    ("document", "code"),
    [("{broken", "unsupported_protocol"), ('{"schema":"other"}', "unsupported_protocol")],
)
def test_capabilities_decode_failure(fake: Fake, document: str, code: str) -> None:
    client = fake.client(env={"SDK_DOCTOR": document})
    with pytest.raises(ObeyError) as caught:
        client.run_prompt("hi", **ROUTE)
    assert caught.value.code == code
    assert fake.commands() == ["doctor"]


def test_capabilities_document_over_limit(fake: Fake) -> None:
    big = json.dumps({"pad": "x" * 2048})
    client = fake.client(env={"SDK_DOCTOR": big}, limits=Limits(max_record_bytes=1024))
    with pytest.raises(ObeyError) as caught:
        client.capabilities()
    assert caught.value.code == "output_limit"


def test_status_reports_features(fake: Fake) -> None:
    features = {"chat_surfaces": True, "durable_turns": False, "note": "x"}
    status = fake.client(env={"SDK_FEATURES": json.dumps(features)}).status()
    assert status.version == "fake"
    assert status.hostname == "fake-host"
    assert dict(status.features) == {"chat_surfaces": True, "durable_turns": False}
    assert status.capabilities_present
    assert fake.calls()[1]["argv"] == ["status", "--json", "--protocol-version", "1"]


def live_client(fake: Fake, features: dict[str, bool] | None = None, **env: str) -> Any:
    values = {"SDK_DOCTOR": doctor(1, 2), **env}
    if features is not None:
        values["SDK_FEATURES"] = json.dumps(features)
    return fake.client(env=values, camp="c1")


def test_live_run_negotiates_v2(fake: Fake) -> None:
    client = live_client(fake, SDK_MODE="fixture:v2_completed")
    with client.stream_prompt("hi", **ROUTE) as stream:
        assert stream.fidelity is StreamFidelity.LIVE
        result = stream.result()
    assert result.text == "Done"
    assert result.turn_id == "t1"
    assert fake.commands() == ["doctor", "status", "run"]
    run = fake.calls()[2]["argv"]
    assert run[-2:] == ["--protocol-version", "2"]
    assert run[run.index("--campaign") + 1] == "c1"


def test_missing_daemon_feature_selects_v1(fake: Fake) -> None:
    client = live_client(fake, {"chat_surfaces": True, "durable_turns": True})
    stream = client.stream_prompt("hi", **ROUTE)
    with stream:
        assert stream.fidelity is StreamFidelity.FINAL_ONLY
        stream.result()
    assert "--protocol-version" not in fake.calls()[2]["argv"]


def test_send_acceptance_makes_the_receipt_mandatory(fake: Fake) -> None:
    result = live_client(fake, SDK_MODE="v2-no-receipt").run_prompt("hi", **ROUTE)
    assert result.text == "Done"
    strict = live_client(fake, {**LIVE, "send_acceptance": True}, SDK_MODE="v2-no-receipt")
    with pytest.raises(ObeyError) as caught:
        strict.run_prompt("hi", **ROUTE)
    assert caught.value.code == "protocol_error"


def test_require_live_events_refuses_before_run(fake: Fake) -> None:
    client = live_client(fake, {"chat_surfaces": True})
    with pytest.raises(ObeyError) as caught:
        client.run_prompt("hi", require_live_events=True, **ROUTE)
    assert caught.value.code == "unsupported_capability"
    assert "run" not in fake.commands()


def test_status_protocol_missing_is_tolerated(fake: Fake) -> None:
    client = fake.client(env={"SDK_DOCTOR": doctor(1, 2, status=False)}, camp="c1")
    with client.stream_prompt("hi", **ROUTE) as stream:
        assert stream.fidelity is StreamFidelity.FINAL_ONLY
        stream.result()
    assert fake.commands() == ["doctor", "doctor", "run"]


def test_status_failure_refuses_and_invalidates_capabilities(fake: Fake) -> None:
    client = live_client(fake, SDK_STATUS_MODE="garbage")
    with pytest.raises(ObeyError) as caught:
        client.run_prompt("hi", **ROUTE)
    assert caught.value.code == "protocol_error"
    assert caught.value.raw_record == b"{broken"
    assert fake.commands() == ["doctor", "status"]
    client.capabilities()
    assert fake.commands() == ["doctor", "status", "doctor"]


def test_daemon_features_are_not_cached(fake: Fake) -> None:
    client = live_client(fake, SDK_MODE="fixture:v2_completed")
    client.run_prompt("hi", **ROUTE)
    client.run_prompt("hi", **ROUTE)
    assert fake.commands() == ["doctor", "status", "run", "status", "run"]


def test_live_run_checks_attachments_before_spawn(fake: Fake) -> None:
    text = fake.root / "notes.txt"
    text.write_text("not an image")
    client = live_client(fake)
    with pytest.raises(ObeyError) as caught:
        client.run_prompt("hi", files=(str(text),), **ROUTE)
    assert caught.value.code == "invalid_input"
    assert "run" not in fake.commands()


def test_fragmented_writes_without_trailing_newline(fake: Fake) -> None:
    result = fake.client(env={"SDK_MODE": "fragment"}).run_prompt("hi", **ROUTE)
    assert result.text == "Done"
    assert result.usage.cached_tokens == 9007199254740993


def test_invalid_utf8_is_replaced_as_in_go(fake: Fake) -> None:
    client = fake.client(env={"SDK_MODE": "bad-utf8"})
    with client.stream_prompt("hi", **ROUTE) as stream:
        events = list(stream)
        result = stream.result()
    assert result.text == "Do\ufffdne"
    assert any(b'"Do\xffne"' in event.raw_record for event in events)


def test_stderr_tail_is_bounded(fake: Fake) -> None:
    client = fake.client(env={"SDK_MODE": "stderr"}, limits=Limits(stderr_tail_bytes=100))
    with pytest.raises(ObeyError) as caught:
        client.run_prompt("hi", **ROUTE)
    assert caught.value.exit_code == 3
    assert len(caught.value.stderr_tail) == 100
    assert caught.value.stderr_tail.endswith("TAIL-END")


def test_record_over_limit_is_output_limit(fake: Fake) -> None:
    client = fake.client(env={"SDK_MODE": "oversize"}, limits=Limits(max_record_bytes=1024))
    with pytest.raises(ObeyError) as caught:
        client.run_prompt("hi", **ROUTE)
    assert caught.value.code == "output_limit"
    assert caught.value.session is not None
    assert caught.value.session.session_id == "s1"


def test_record_over_limit_keeps_draining_cleanup_output(fake: Fake) -> None:
    grace = 5.0
    limits = Limits(max_record_bytes=1024, shutdown_grace=grace)
    client = fake.client(env={"SDK_MODE": "oversize-cleanup"}, limits=limits)
    started = time.monotonic()
    with pytest.raises(ObeyError) as caught:
        client.run_prompt("hi", **ROUTE)
    assert caught.value.code == "output_limit"
    assert caught.value.exit_code == 7
    assert time.monotonic() - started < grace


def test_reader_backpressure_drops_nothing(sync_fake: Fake) -> None:
    runner, process = start(sync_fake, "flood", Limits(event_queue_size=2))
    time.sleep(0.3)
    count = 0
    while process.drain_next() is not None:
        count += 1
    assert count == 5001
    assert process.wait().exit_code == 0
    runner.close()


def start(fake: Fake, mode: str, limits: Limits) -> tuple[Runner, Process]:
    runner = Runner(str(fake.binary), limits)
    env = {**os.environ, **fake.env(SDK_MODE=mode)}
    return runner, runner.start(["run"], cwd=None, env=env, stdin=b"", deadline=None)


def test_shutdown_spool_keeps_cleanup_records_in_order(sync_fake: Fake) -> None:
    runner, process = start(sync_fake, "term-flood", Limits(event_queue_size=1))
    assert process.next() is not None
    process.cancel(Canceled("test"))
    records = []
    while (record := process.drain_next()) is not None:
        records.append(json.loads(record)["message"])
    assert records == [f"{i:04d}" for i in range(200)]
    outcome = process.wait()
    assert (outcome.exit_code, outcome.canceled, outcome.output_limit) == (7, True, False)
    runner.close()


def test_shutdown_spool_is_bounded(sync_fake: Fake) -> None:
    runner, process = start(
        sync_fake, "term-flood", Limits(event_queue_size=1, max_shutdown_bytes=1024)
    )
    assert process.next() is not None
    process.cancel(Canceled("test"))
    outcome = process.wait()
    assert outcome.output_limit
    assert outcome.canceled
    runner.close()


def test_records_after_a_protocol_failure_are_not_applied(fake: Fake) -> None:
    client = fake.client(env={"SDK_MODE": "bad-then-good"})
    with pytest.raises(ObeyError) as caught:
        client.run_prompt("hi", **ROUTE)
    assert caught.value.code == "protocol_error"
    assert caught.value.raw_record == b"{broken"
    partial = caught.value.partial
    assert partial is not None
    assert partial.text == ""
    assert partial.cleanup is CleanupDisposition.STOPPED


def test_timeout_mid_run(fake: Fake) -> None:
    client = fake.client(env={"SDK_MODE": "block"}, limits=FAST)
    client.capabilities()
    started = time.monotonic()
    with pytest.raises(ObeyTimeoutError) as caught:
        client.run_prompt("hi", timeout=1.5, **ROUTE)
    elapsed = time.monotonic() - started
    error = caught.value
    assert isinstance(error, TimeoutError)
    assert error.code == "timeout"
    assert error.session is not None
    assert error.session.session_id == "s1"
    assert error.partial is not None
    assert error.exit_code == 7
    assert 1.5 <= elapsed < 1.5 + FAST.shutdown_grace


def test_timeout_while_iterating(fake: Fake) -> None:
    client = fake.client(env={"SDK_MODE": "block"}, limits=FAST)
    client.capabilities()
    with client.stream_prompt("hi", timeout=1.5, **ROUTE) as stream:
        first = next(stream)
        assert first.kind is EventKind.SESSION_CREATED
        with pytest.raises(ObeyTimeoutError):
            next(stream)
        with pytest.raises(ObeyTimeoutError) as final:
            stream.result()
    assert final.value.exit_code == 7


def test_child_ignoring_sigterm_is_killed_after_grace(fake: Fake) -> None:
    grace = 0.5
    client = fake.client(env={"SDK_MODE": "ignore-term"}, limits=Limits(shutdown_grace=grace))
    client.capabilities()
    started = time.monotonic()
    with pytest.raises(ObeyTimeoutError) as caught:
        client.run_prompt("hi", timeout=1.5, **ROUTE)
    elapsed = time.monotonic() - started
    assert elapsed >= 1.5 + grace
    assert caught.value.exit_code == -1
    assert caught.value.partial is not None
    assert caught.value.partial.cleanup is CleanupDisposition.UNKNOWN


def test_close_from_another_thread_unblocks_consumer(sync_fake: Fake) -> None:
    client = sync_fake.client(env={"SDK_MODE": "block"}, limits=FAST)
    stream = client.stream_prompt("hi", **ROUTE)
    assert next(stream).kind is EventKind.SESSION_CREATED
    closer = threading.Timer(0.2, client.close)
    closer.start()
    started = time.monotonic()
    with pytest.raises(ObeyCanceledError):
        next(stream)
    closer.join()
    assert time.monotonic() - started < FAST.shutdown_grace
    with pytest.raises(ObeyCanceledError):
        stream.result()
    with pytest.raises(ObeyError) as closed:
        client.run_prompt("hi", **ROUTE)
    assert closed.value.code == "closed_client"


def test_consumer_stops_then_exits_with(fake: Fake) -> None:
    client = fake.client(env={"SDK_MODE": "flood"}, limits=Limits(event_queue_size=2))
    started = time.monotonic()
    with client.stream_prompt("hi", **ROUTE) as stream:
        for _event in stream:
            time.sleep(0.2)
            break
    assert time.monotonic() - started < 5


def test_second_consumer_is_stream_misuse(sync_fake: Fake) -> None:
    client = sync_fake.client(env={"SDK_MODE": "block"}, limits=FAST)
    with client.stream_prompt("hi", **ROUTE) as stream:
        next(stream)
        errors: list[BaseException] = []

        def consume() -> None:
            try:
                next(stream)
            except BaseException as exc:
                errors.append(exc)

        worker = threading.Thread(target=consume)
        worker.start()
        time.sleep(0.2)
        with pytest.raises(ObeyError) as misuse:
            next(stream)
        assert misuse.value.code == "stream_misuse"
        stream.close()
        worker.join()
    assert len(errors) == 1


def test_two_threads_share_one_client(sync_fake: Fake) -> None:
    client = sync_fake.client()
    results: list[str] = []

    def run() -> None:
        results.append(client.run_prompt("hi", **ROUTE).text)

    workers = [threading.Thread(target=run) for _ in range(4)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    assert results == ["Done"] * 4


def test_options_and_defaults_merge(fake: Fake) -> None:
    client = fake.client(session_defaults=SessionOptions(provider="dp", model="dm", agent="a"))
    options = RunOptions(model="om", run_timeout=90)
    client.run_prompt("hi", options=options, mode="plan")
    argv = fake.calls()[1]["argv"]
    assert argv[argv.index("--provider") + 1] == "dp"
    assert argv[argv.index("--model") + 1] == "om"
    assert argv[argv.index("--agent") + 1] == "a"
    assert argv[argv.index("--mode") + 1] == "plan"
    assert argv[argv.index("--timeout") + 1] == "1m30s"


def _version(fixture: dict[str, Any]) -> int:
    for record in fixture["records"]:
        if isinstance(record, dict) and record.get("version") == 2:
            return 2
    return 1


def _in_memory(fixture: dict[str, Any]) -> tuple[str, str | None]:
    builder = ResultBuilder("obey.session.run", _version(fixture))
    parse_error = None
    for record in fixture["records"]:
        raw = record if isinstance(record, str) else json.dumps(record, separators=(",", ":"))
        try:
            builder.add(raw.encode())
        except CoreError as exc:
            parse_error = exc
            break
    result, error = builder.finish(Outcome(fixture["exit_code"]), parse_error)
    return result.text, error.code if error else None


RUN_FIXTURES = sorted(
    path.stem
    for path in CORPUS.glob("*.json")
    if json.loads(path.read_text()).get("operation") == "obey.session.run"
)


@pytest.mark.parametrize("name", RUN_FIXTURES)
def test_process_path_matches_in_memory_decoding(fake: Fake, name: str) -> None:
    fixture = json.loads((CORPUS / f"{name}.json").read_text())
    expected_text, expected_code = _in_memory(fixture)
    mode = f"fixture:{name}"
    if _version(fixture) == 2:
        client = live_client(fake, SDK_MODE=mode)
    else:
        client = fake.client(env={"SDK_MODE": mode})
    try:
        result = client.run_prompt("hi", **ROUTE)
        text, code = result.text, None
    except ObeyError as exc:
        text, code = (exc.partial.text if exc.partial else ""), exc.code
    assert (text, code) == (expected_text, expected_code)


def test_record_larger_than_the_stream_reader_limit(fake: Fake) -> None:
    result = fake.client(env={"SDK_MODE": "large"}).run_prompt("hi", **ROUTE)
    assert result.text == "D" * (200 << 10)


def test_keyboard_interrupt_inside_with_client_shuts_down_gracefully(fake: Fake) -> None:
    client = fake.client(env={"SDK_MODE": "graceful"}, limits=FAST)
    stream = client.stream_prompt("hi", **ROUTE)

    def interrupted() -> None:
        with client:
            assert next(stream).kind is EventKind.SESSION_CREATED
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        interrupted()
    with pytest.raises(ObeyCanceledError) as caught:
        stream.result()
    assert caught.value.partial is not None
    assert caught.value.partial.cleanup is CleanupDisposition.STOPPED


def test_wait_returns_only_after_the_reader_thread_ends(
    sync_fake: Fake, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = Process._publish

    def slow_publish(self: Process, exit_code: int, read_error: BaseException | None) -> None:
        original(self, exit_code, read_error)
        time.sleep(0.3)

    monkeypatch.setattr(Process, "_publish", slow_publish)
    runner, process = start(sync_fake, "fixture:v1_success", Limits())
    while process.drain_next() is not None:
        pass
    process.wait()
    assert not process._pump.is_alive()
    runner.close()


INTERPRETER_EXIT = """
import asyncio, sys
from obey import AsyncClient, Client

route = {"provider": "p", "model": "m"}
if sys.argv[1] == "sync":
    client = Client(sys.argv[2], env={"SDK_MODE": "block"})
    stream = client.stream_prompt("hi", **route)
    next(stream)
else:
    async def main():
        client = AsyncClient(sys.argv[2], env={"SDK_MODE": "block"})
        stream = await client.stream_prompt("hi", **route)
        await stream.__anext__()
        globals()["kept"] = client
    asyncio.run(main())
print("exiting", flush=True)
"""


@pytest.mark.parametrize("warnings_filter", ["always", "error"])
@pytest.mark.parametrize("kind", ["sync", "async"])
def test_interpreter_exit_without_close(sync_fake: Fake, kind: str, warnings_filter: str) -> None:
    env = {**os.environ, **sync_fake.env()}
    started = time.monotonic()
    done = subprocess.run(
        [
            sys.executable,
            "-W",
            f"{warnings_filter}::ResourceWarning",
            "-c",
            INTERPRETER_EXIT,
            kind,
            str(sync_fake.binary),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert time.monotonic() - started < 10
    assert done.returncode == 0, done.stderr
    assert "exiting" in done.stdout
    client_class = "Client" if kind == "sync" else "AsyncClient"
    assert f"ResourceWarning: unclosed <obey.{client_class} binary=" in done.stderr
    run = next(call for call in sync_fake.calls() if call["argv"][0] == "run")
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(run["pid"], 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        pytest.fail("child outlived the interpreter")


def test_out_of_range_latency_fails_the_run_and_ends_the_child(fake: Fake) -> None:
    client = fake.client(env={"SDK_MODE": "huge-latency"}, limits=FAST)
    client.capabilities()
    started = time.monotonic()
    with pytest.raises(ObeyError) as caught:
        client.run_prompt("hi", timeout=10, **ROUTE)
    assert time.monotonic() - started < FAST.shutdown_grace + 1
    error = caught.value
    assert error.code == "protocol_error"
    assert error.partial is not None
    assert error.partial.session.session_id != ""
    assert error.raw_record is not None
    assert b"latency_ms" in error.raw_record
