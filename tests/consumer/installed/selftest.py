"""Self-tests for check.py's fixtures, run in the container before Obey is installed.

Ports the Go installed consumer's main_test.go (the loopback provider, without a
listener) and lifecycle_process_test.go (owned daemon shutdown and reaping).
"""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import check

CHILD = """
import signal, sys
if sys.argv[1] == "exit":
    sys.exit(0)
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
print("ready", flush=True)
signal.pause()
"""


class Connection:
    """The socket surface a request handler uses, backed by memory."""

    def __init__(self, request: bytes) -> None:
        self.request = request
        self.sent = bytearray()

    def makefile(self, mode: str, *_: Any) -> io.BytesIO:
        return io.BytesIO(self.request)

    def sendall(self, data: bytes) -> None:
        self.sent += data


def post(body: str, auth: str) -> tuple[int, dict[str, str], str]:
    head = f"POST /v1/chat/completions HTTP/1.0\r\nContent-Length: {len(body)}\r\n"
    if auth:
        head += f"Authorization: {auth}\r\n"
    connection = Connection((head + "\r\n" + body).encode())
    check.Fixture(connection, ("127.0.0.1", 0), None)  # type: ignore[arg-type]
    raw = bytes(connection.sent).decode()
    header, _, payload = raw.partition("\r\n\r\n")
    lines = header.split("\r\n")
    headers = dict(line.split(": ", 1) for line in lines[1:])
    return int(lines[0].split()[1]), headers, payload


def fixture_validates_and_streams() -> None:
    valid = json.dumps({"model": check.MODEL, "stream": True, "messages": [{"role": "user"}]})
    foreign = json.dumps({"model": "foreign", "stream": True, "messages": [{}]})
    for body, auth, status in (
        (valid, "", 401),
        (foreign, "Bearer " + check.FIXTURE_KEY, 400),
    ):
        got, _, _ = post(body, auth)
        assert got == status, (got, status)
        assert check.Fixture.count() == 0
    status, headers, payload = post(valid, "Bearer " + check.FIXTURE_KEY)
    assert status == 200
    assert headers["Content-Type"] == "text/event-stream"
    assert check.Fixture.count() == 1
    text, done = "", False
    for line in payload.split("\n"):
        if not line.startswith("data: "):
            continue
        data = line.removeprefix("data: ")
        if data == "[DONE]":
            done = True
            continue
        for choice in json.loads(data)["choices"]:
            text += choice["delta"].get("content", "")
    assert text == check.ANSWER
    assert done
    check.Fixture.requests = 0


def probe() -> check.Probe:
    args = argparse.Namespace(
        binary="obey", camp="selftest", workdir="/tmp", evidence_dir="/tmp/selftest"
    )
    return check.Probe(args, check.Report())


def launch(mode: str) -> subprocess.Popen[bytes]:
    child = subprocess.Popen([sys.executable, "-I", "-c", CHILD, mode], stdout=subprocess.PIPE)
    if mode == "signal":
        assert child.stdout is not None
        assert child.stdout.readline() == b"ready\n"
    return child


def lifecycle_rejects_exited_child() -> None:
    p = probe()
    p.daemon = launch("exit")
    p.daemon.wait(5)
    try:
        p.stop_daemon()
    except check.CheckFailed:
        return
    raise AssertionError("an unexpected exit was accepted as intentional shutdown")


def lifecycle_graceful_signal_and_reap() -> None:
    p = probe()
    child = launch("signal")
    p.daemon = child
    p.stop_daemon()
    assert child.poll() is not None, "shutdown returned without reaping"
    p.stop_daemon()


def main() -> int:
    if os.environ.get("OBEY_SDK_TEST_CONTAINER") != "1" or not Path("/.dockerenv").is_file():
        print("FAIL: the self-tests run only in the disposable container", file=sys.stderr)
        return 2
    for test in (
        fixture_validates_and_streams,
        lifecycle_rejects_exited_child,
        lifecycle_graceful_signal_and_reap,
    ):
        test()
        print(f"ok {test.__name__}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
