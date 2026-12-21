"""A fake ``obey`` executable for the process lane. Behavior comes from the environment.

SDK_LEDGER       file that gets one JSON line per invocation (argv, pid, env value, cwd)
SDK_STDIN        file that gets the exact stdin bytes of a run
SDK_CORPUS       conformance fixture directory
SDK_DOCTOR       doctor document to print; SDK_DOCTOR_EXIT its exit status (default 1)
SDK_FEATURES     JSON object of daemon features for ``status`` (default: all live features)
SDK_STATUS_MODE  ``garbage`` prints an invalid record
SDK_FLEET        JSON file mapping ``pools status``, ``machines list``, ``machines status`` and
                 ``usage rollup`` to ``{"document": ..., "exit": n}``; SDK_CATALOG_MODE ``fleet``
                 makes ``doctor --capabilities-only`` advertise those commands
SDK_SCRIPT       JSON file of scripted session command answers (see ``scripted``)
SDK_CATALOG_MODE discovery behavior: ``normal``, ``legacy``, ``health-fallback``, ``block``,
                 ``malformed``, ``oversize``, ``timeout``, ``canceled``, ``version``,
                 ``wrong-provider``, ``missing-requirement``, ``nonzero``
SDK_MODE         run behavior: ``fixture:<name>`` (default ``fixture:v1_success``),
                 ``block``, ``graceful``, ``slow-cleanup``, ``ignore-term``, ``flood``,
                 ``oversize``, ``oversize-cleanup``, ``term-flood``, ``bad-then-good``,
                 ``v2-no-receipt``, ``bad-utf8``, ``fragment``, ``large``, ``stderr``, ``deltas``
"""

from __future__ import annotations

import json
import os
import signal
import sys
import time
from pathlib import Path
from types import FrameType
from typing import Any

DEFAULT_DOCTOR = {
    "schema": "obey.doctor",
    "version": 3,
    "status": "fail",
    "capabilities": {
        "session_run": {"protocol": "obey.session.run", "versions": [1]},
        "daemon_status": {"protocol": "obey.daemon.status", "versions": [1]},
    },
}
LIVE = {"chat_surfaces": True, "durable_turns": True, "turn_identity": True}


def out(line: bytes) -> None:
    os.write(1, line)


def emit(record: dict[str, Any] | str) -> None:
    text = record if isinstance(record, str) else json.dumps(record, separators=(",", ":"))
    out(text.encode() + b"\n")


def fixture(name: str) -> dict[str, Any]:
    path = Path(os.environ["SDK_CORPUS"]) / f"{name}.json"
    loaded: dict[str, Any] = json.loads(path.read_text())
    return loaded


def run_record(kind: str, **fields: Any) -> dict[str, Any]:
    return {"protocol": "obey.session.run", "version": 1, "type": kind, **fields}


def sleep_forever() -> None:
    while True:
        time.sleep(1)


def on_term(_signum: int, _frame: FrameType | None) -> None:
    time.sleep(0.03)
    emit(run_record("error", session_id="s1", code="canceled", message="cancelled"))
    emit(run_record("terminal", session_id="s1", status="canceled"))
    os._exit(7)


CATALOG_CAPABILITIES: dict[str, Any] = {
    "provider_list": {"protocol": "obey.providers.list", "versions": [1]},
    "provider_models": {"protocol": "obey.providers.models", "versions": [1]},
    "provider_check": {"protocol": "obey.providers.check", "versions": [1]},
}
CATALOG_DOCTOR = {
    "schema": "obey.doctor",
    "version": 3,
    "status": "unknown",
    "checks": [],
    "capabilities": CATALOG_CAPABILITIES,
}


FLEET_CAPABILITIES = {
    "session_min_context": {"protocol": "obey.session.min_context", "versions": [1]},
    "pools_status": {"protocol": "obey.pools.status", "versions": [1]},
    "machines_list": {"protocol": "obey.machines.list", "versions": [1]},
    "machines_status": {"protocol": "obey.machines.status", "versions": [1]},
    "usage_rollup": {"protocol": "obey.usage.rollup", "versions": [1]},
    "future_key": {"protocol": "obey.future.thing", "versions": [9]},
}


def fleet(args: list[str]) -> int:
    path = os.environ.get("SDK_FLEET")
    answers = json.loads(Path(path).read_text()) if path else {}
    answer = answers.get(" ".join(args[:2]))
    if answer is None:
        return 64
    emit(answer["document"])
    return int(answer.get("exit", 0))


def header(name: str) -> dict[str, Any]:
    return {
        "schema": name,
        "version": 1,
        "observed_at": "2026-10-30T00:00:00Z",
        "daemon_version": "0.5.0",
    }


def capabilities_only(mode: str) -> int:
    if mode == "legacy":
        os.write(2, b"unknown flag: --capabilities-only\n")
        return 2
    document = dict(CATALOG_DOCTOR)
    if mode == "fleet":
        document["capabilities"] = {**CATALOG_CAPABILITIES, **FLEET_CAPABILITIES}
    if mode == "health-fallback":
        document["status"] = "pass"
    emit(document)
    return 0


def catalog(args: list[str], mode: str, calls: int) -> int:
    name = "obey.providers.list"
    if args[1:2] == ["models"]:
        name = "obey.providers.models"
    if args[1:2] == ["check"]:
        name = "obey.providers.check"
    if mode == "block":
        time.sleep(30)
        return 0
    if mode == "malformed":
        out(b"{bad\n")
        return 0
    if mode == "oversize":
        out(b"x" * 8192 + b"\n")
        return 0
    if mode in ("timeout", "canceled"):
        emit(
            {
                "schema": "obey.machine.error",
                "version": 1,
                "operation": name,
                "code": mode,
                "message": "Fixture failure",
            }
        )
        return 2
    head = header(name)
    if mode == "version":
        head["version"] = 99
    provider = "other-profile" if mode == "wrong-provider" else "profile-a"
    joined = " ".join(args)
    if name == "obey.providers.list":
        emit(
            {
                **head,
                "default_provider": "profile-a",
                "default_model": "model-a",
                "providers": [
                    {
                        "id": "profile-a",
                        "display_name": "Profile A",
                        "type": "openai",
                        "revision": "r1",
                        "default_model": "model-a",
                        "enabled": True,
                        "health": "unknown",
                        "model_discovery": None,
                        "model_refresh": None,
                        "on_device": True,
                    }
                ],
                "diagnostics": [],
            }
        )
    elif name == "obey.providers.models":
        emit(
            {
                **head,
                "provider_id": provider,
                "provider_revision": "r1",
                "default_model": None,
                "catalog_source": "live",
                "catalog_state": "fresh",
                "fetched_at": None,
                "exhaustive": None,
                "models": [
                    {
                        "id": f"model-{calls}",
                        "display_name": "Fixture model",
                        "tools_off": None,
                        "assistant_deltas": None,
                    }
                ],
                "diagnostics": [],
            }
        )
    else:
        checks = [
            {"stage": "cli", "code": "provider_check", "state": "ready"},
            {"stage": "daemon", "code": "daemon_reachable", "state": "ready"},
            {"stage": "provider", "code": "provider_catalog_reachable", "state": "ready"},
            {"stage": "model", "code": "model_advertised", "state": "ready"},
        ]
        if "--tools off" in joined:
            checks.append(
                {"stage": "requirements", "code": "tools_off_unsupported", "state": "unsupported"}
            )
        else:
            checks.append(
                {"stage": "requirements", "code": "daemon_managed_tools", "state": "ready"}
            )
        if "--require-live-events" in joined:
            checks.append(
                {"stage": "requirements", "code": "live_events_unsupported", "state": "unsupported"}
            )
        if mode == "missing-requirement":
            checks = checks[:4]
        emit(
            {
                **head,
                "provider_id": provider,
                "model_id": "model-a",
                "fidelity": "final_only",
                "checks": checks,
            }
        )
    return 9 if mode == "nonzero" else 0


def doctor() -> int:
    text = os.environ.get("SDK_DOCTOR")
    if text is None:
        text = json.dumps(DEFAULT_DOCTOR)
    out(text.encode() + b"\n")
    return int(os.environ.get("SDK_DOCTOR_EXIT", "1"))


def status() -> int:
    if os.environ.get("SDK_STATUS_MODE") == "garbage":
        out(b"{broken\n")
        return 0
    records = fixture("status_success")["records"]
    features = json.loads(os.environ.get("SDK_FEATURES", json.dumps(LIVE)))
    records[0]["payload"] = {"version": "fake", "hostname": "fake-host", "capabilities": features}
    for record in records:
        emit(record)
    return 0


def run(mode: str) -> int:
    data = sys.stdin.buffer.read()
    stdin_path = os.environ.get("SDK_STDIN")
    if stdin_path:
        Path(stdin_path).write_bytes(data)
    if mode == "deltas":
        # v2_completed with the answer also streamed as two message deltas.
        base = fixture("v2_completed")["records"]
        completion = base[2]
        deltas = []
        for text in ("Do", "ne"):
            event = {k: v for k, v in completion["payload"]["event"].items() if k != "completion"}
            event |= {"type": "AGENT_MESSAGE_DELTA", "message_delta": {"content": text}}
            deltas.append({**completion, "payload": {"event": event}})
        for record in [*base[:2], *deltas, *base[2:]]:
            emit(record)
        return 0
    if mode.startswith("fixture:"):
        loaded = fixture(mode.removeprefix("fixture:"))
        for record in loaded["records"]:
            emit(record)
        return int(loaded["exit_code"])
    if mode == "block":
        signal.signal(signal.SIGTERM, on_term)
        emit(run_record("session_created", session_id="s1", campaign_id="c1"))
        sleep_forever()
    if mode in ("graceful", "slow-cleanup"):
        delay = 0.05 if mode == "graceful" else 20.0

        def confirm(_signum: int, _frame: FrameType | None) -> None:
            time.sleep(delay)
            emit(run_record("error", session_id="s1", code="canceled", message="cancelled"))
            emit(
                run_record(
                    "terminal",
                    session_id="s1",
                    campaign_id="c1",
                    status="canceled",
                    cleanup="stopped",
                )
            )
            os._exit(7)

        signal.signal(signal.SIGTERM, confirm)
        emit(run_record("session_created", session_id="s1", campaign_id="c1"))
        sleep_forever()
    if mode == "huge-latency":
        signal.signal(signal.SIGTERM, on_term)
        for record in fixture("v1_success")["records"]:
            if record["type"] == "usage":
                emit({**record, "latency_ms": (1 << 63) - 1})
                sleep_forever()
            emit(record)
    if mode == "large":
        text = "D" * (200 << 10)
        for record in fixture("v1_success")["records"]:
            encoded = json.dumps(record, separators=(",", ":")).encode()
            out(encoded.replace(b'"Done"', json.dumps(text).encode()) + b"\n")
        return 0
    if mode == "ignore-term":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        emit(run_record("session_created", session_id="s1", campaign_id="c1"))
        sleep_forever()
    if mode == "flood":
        emit(run_record("session_created", session_id="s1", campaign_id="c1"))
        line = json.dumps(run_record("assistant_content", session_id="s1", content="x" * 200))
        for _ in range(5000):
            out(line.encode() + b"\n")
        return 0
    if mode == "oversize":
        emit(run_record("session_created", session_id="s1", campaign_id="c1"))
        out(b"x" * 4096 + b"\n")
        for _ in range(512):
            out(b"y" * 4095 + b"\n")
        return 0
    if mode == "oversize-cleanup":

        def cleanup(_signum: int, _frame: FrameType | None) -> None:
            for _ in range(256):
                out(b"z" * 4095 + b"\n")
            os._exit(7)

        signal.signal(signal.SIGTERM, cleanup)
        emit(run_record("session_created", session_id="s1", campaign_id="c1"))
        out(b"x" * 4096 + b"\n")
        sleep_forever()
    if mode == "term-flood":

        def flood(_signum: int, _frame: FrameType | None) -> None:
            for i in range(200):
                emit(run_record("error", session_id="s1", code="warn", message=f"{i:04d}"))
            os._exit(7)

        signal.signal(signal.SIGTERM, flood)
        emit(run_record("session_created", session_id="s1", campaign_id="c1"))
        sleep_forever()
    if mode == "bad-then-good":
        records: list[dict[str, Any] | str] = list(fixture("v1_success")["records"])
        records[-1] = {**records[-1], "cleanup": "stopped", "campaign_id": "c1"}  # type: ignore[dict-item]
        records.insert(1, "{broken")
        out(
            b"".join((r if isinstance(r, str) else json.dumps(r)).encode() + b"\n" for r in records)
        )
        return 0
    if mode == "v2-no-receipt":
        for record in fixture("v2_completed")["records"]:
            if "accepted" not in record.get("payload", {}):
                emit(record)
        return 0
    if mode == "bad-utf8":
        for record in fixture("v1_success")["records"]:
            encoded = json.dumps(record, separators=(",", ":")).encode()
            out(encoded.replace(b'"Done"', b'"Do\xffne"') + b"\n")
        return 0
    if mode == "fragment":
        blob = b"".join(
            json.dumps(r, separators=(",", ":")).encode() + b"\n"
            for r in fixture("v1_success")["records"]
        ).removesuffix(b"\n")
        for start in range(0, len(blob), 7):
            out(blob[start : start + 7])
            time.sleep(0.001)
        return 0
    if mode == "stderr":
        os.write(2, b"e" * (100 << 10) + b"TAIL-END")
        return 3
    raise SystemExit(f"unknown SDK_MODE {mode}")


SCRIPTED = (
    ("session", "create"),
    ("session", "info"),
    ("session", "send"),
    ("session", "transcript"),
    ("session", "attach"),
    ("session", "approvals"),
    ("session", "approve"),
    ("session", "stop"),
    ("session", "timers"),
    ("session", "cancel-timer"),
    ("turn", "show"),
    ("turn", "cancel"),
    ("observe",),
)


def scripted(args: list[str], ledger: str | None) -> int | None:
    """Answer a session command from the ``SDK_SCRIPT`` file, or None if unscripted.

    The script maps a command key ("turn show") to a list of steps; the Nth
    call of that command takes step N, and the last step repeats. A step may
    hold ``fixture`` (a corpus fixture), ``records`` (objects or raw lines),
    ``document`` (one JSON document), ``exit``, ``delay``, ``block`` and
    ``echo_send`` (copy the caller's idempotency key and client ref into records).
    """
    script_path = os.environ.get("SDK_SCRIPT")
    command = next((k for k in SCRIPTED if tuple(args[: len(k)]) == k), None)
    if not script_path or command is None:
        return None
    key = " ".join(command)
    steps = json.loads(Path(script_path).read_text()).get(key)
    if not steps:
        return None
    if key in ("session send",):
        data = sys.stdin.buffer.read()
        stdin_path = os.environ.get("SDK_STDIN")
        if stdin_path:
            Path(stdin_path).write_bytes(data)
    calls = 0
    if ledger:
        for line in Path(ledger).read_text().splitlines():
            argv = json.loads(line)["argv"]
            argv = argv[2:] if argv[:1] == ["--socket"] else argv
            if tuple(argv[: len(command)]) == command:
                calls += 1
    step = steps[min(calls - 1, len(steps) - 1)]
    if step.get("block"):
        signal.signal(signal.SIGTERM, lambda _s, _f: os._exit(0))
    time.sleep(step.get("delay", 0))
    exit_code = step.get("exit", 0)
    if "fixture" in step:
        loaded = fixture(step["fixture"])
        records = loaded["records"]
        exit_code = step.get("exit", loaded["exit_code"])
    else:
        records = step.get("records", [])
    if "document" in step:
        records = [step["document"]]
    if step.get("echo_send"):
        # Answer with the caller's key and client ref, as the daemon does.
        key = args[args.index("--idempotency-key") + 1]
        ref = args[args.index("--client-ref") + 1] if "--client-ref" in args else ""
        records = [
            {**r, "idempotency_key": key, "client_ref": ref} if "idempotency_key" in r else r
            for r in records
        ]
    for record in records:
        emit(record)
    if step.get("block"):
        sleep_forever()
    return int(exit_code)


def main() -> int:
    if os.environ.get("OBEY_SDK_TEST_CONTAINER") != "1" and not os.environ.get(
        "OBEY_SDK_TEST_NATIVE_ROOT"
    ):
        return 99
    args = sys.argv[1:]
    ledger = os.environ.get("SDK_LEDGER")
    if ledger:
        entry = {
            "argv": args,
            "pid": os.getpid(),
            "value": os.environ.get("SDK_VALUE"),
            "cwd": os.getcwd(),
            "pgid": os.getpgid(0),
            "sid": os.getsid(0),
        }
        with open(ledger, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
    if len(args) > 1 and args[0] == "--socket":
        args = args[2:]
    catalog_mode = os.environ.get("SDK_CATALOG_MODE", "normal")
    if args[:1] == ["doctor"] and "--capabilities-only" in args:
        return capabilities_only(catalog_mode)
    if args[:1] == ["doctor"]:
        return doctor()
    if args[:1] in (["pools"], ["machines"], ["usage"]):
        return fleet(args)
    if args[:1] == ["providers"]:
        history = Path(ledger).read_text() if ledger else ""
        calls = history.count('"providers"')
        return catalog(args, catalog_mode, calls)
    answered = scripted(args, ledger)
    if answered is not None:
        return answered
    if args[:1] == ["status"]:
        return status()
    if args[:1] == ["run"]:
        return run(os.environ.get("SDK_MODE", "fixture:v1_success"))
    return 64


if __name__ == "__main__":
    sys.exit(main())
