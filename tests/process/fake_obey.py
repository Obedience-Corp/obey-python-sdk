"""A fake ``obey`` executable for the process lane. Behavior comes from the environment.

SDK_LEDGER       file that gets one JSON line per invocation (argv, pid, env value, cwd)
SDK_STDIN        file that gets the exact stdin bytes of a run
SDK_CORPUS       conformance fixture directory
SDK_DOCTOR       doctor document to print; SDK_DOCTOR_EXIT its exit status (default 1)
SDK_FEATURES     JSON object of daemon features for ``status`` (default: all live features)
SDK_STATUS_MODE  ``garbage`` prints an invalid record
SDK_MODE         run behavior: ``fixture:<name>`` (default ``fixture:v1_success``),
                 ``block``, ``ignore-term``, ``flood``, ``oversize``, ``oversize-cleanup``,
                 ``term-flood``, ``bad-then-good``, ``v2-no-receipt``, ``bad-utf8``, ``fragment``,
                 ``stderr``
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
    if mode.startswith("fixture:"):
        loaded = fixture(mode.removeprefix("fixture:"))
        for record in loaded["records"]:
            emit(record)
        return int(loaded["exit_code"])
    if mode == "block":
        signal.signal(signal.SIGTERM, on_term)
        emit(run_record("session_created", session_id="s1", campaign_id="c1"))
        sleep_forever()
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


def main() -> int:
    if os.environ.get("OBEY_SDK_TEST_CONTAINER") != "1":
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
    if args[:1] == ["doctor"]:
        return doctor()
    if args[:1] == ["status"]:
        return status()
    if args[:1] == ["run"]:
        return run(os.environ.get("SDK_MODE", "fixture:v1_success"))
    return 64


if __name__ == "__main__":
    sys.exit(main())
