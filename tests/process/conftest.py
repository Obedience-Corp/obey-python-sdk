"""Process lane fixtures. These tests create files and processes, so they run
only inside the disposable container started by ``just test process``, or
natively when ``OBEY_SDK_TEST_NATIVE_ROOT`` names a scratch directory that
holds ``TMPDIR`` (see docs/native-macos-evidence.md).
"""

from __future__ import annotations

import os
import signal
import stat
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from types import FrameType

import pytest

if os.environ.get("OBEY_SDK_TEST_CONTAINER") != "1" and not (
    os.environ.get("OBEY_SDK_TEST_NATIVE_ROOT")
    and Path(os.path.realpath(os.environ.get("TMPDIR", "/"))).is_relative_to(
        os.path.realpath(os.environ["OBEY_SDK_TEST_NATIVE_ROOT"])
    )
):
    raise pytest.UsageError("process tests run only in the container: just test process")

from support import FAKE, Fake


def _children() -> list[str]:
    if not Path("/proc/self").exists():
        return _ps_children()
    me = str(os.getpid())
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text()
        except OSError:
            continue
        fields = stat[stat.rindex(")") + 2 :].split()
        if fields[1] == me:
            found.append(f"{entry.name} {stat[: stat.rindex(')') + 1]}")
    return found


def _ps_children() -> list[str]:
    """Children of this process from ``ps``, for systems without /proc."""
    out = subprocess.run(
        ["ps", "-A", "-o", "pid=,ppid=,stat=,comm="], capture_output=True, text=True, check=True
    ).stdout
    me = str(os.getpid())
    rows = [line.split(None, 3) for line in out.splitlines()]
    return [" ".join(r) for r in rows if len(r) == 4 and r[1] == me and r[3] != "ps"]


def _fds() -> set[str]:
    if not Path("/proc/self/fd").exists():
        return _pipe_fds()
    found = set()
    for entry in Path("/proc/self/fd").iterdir():
        try:
            target = os.readlink(entry)
        except OSError:
            continue
        if target.startswith(("pipe:", "anon_inode:")):
            found.add(f"{entry.name} {target}")
    return found


def _pipe_fds() -> set[str]:
    """Open pipes and sockets of this process, for systems without /proc."""
    found = set()
    for name in os.listdir("/dev/fd"):
        try:
            mode = os.fstat(int(name)).st_mode
        except OSError:
            continue
        if stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode):
            found.add(f"{name} {stat.filemode(mode)}")
    return found


def _expired(_signum: int, _frame: FrameType | None) -> None:
    raise TimeoutError("test exceeded 30 seconds")


@pytest.fixture(autouse=True)
def hard_limit() -> Iterator[None]:
    previous = signal.signal(signal.SIGALRM, _expired)
    signal.alarm(30)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, previous)


@pytest.fixture(autouse=True)
def leak_check(hard_limit: None) -> Iterator[None]:
    threads = set(threading.enumerate())
    fds = _fds()
    yield
    # No grace here: every SDK path joins its threads and reaps its child before returning.
    assert _children() == [], "child process left behind"
    extra = set(threading.enumerate()) - threads
    for thread in extra:
        # Python 3.11's asyncio child watcher thread delivers the exit status and
        # then ends on its own; the child is already reaped (checked above).
        if thread.name.startswith("asyncio-waitpid-"):
            thread.join(5)
    assert {t for t in extra if t.is_alive()} == set(), "thread left behind"
    assert _fds() - fds == set(), "pipe left open"


def _make_fake(root: Path, kind: str) -> Iterator[Fake]:
    binary = root / "obey"
    binary.write_text(
        f"#!{sys.executable}\nimport runpy\nrunpy.run_path({str(FAKE)!r}, run_name='__main__')\n"
    )
    binary.chmod(0o755)
    fake = Fake(root, kind)
    yield fake
    for client in fake.clients:
        getattr(client, "dispose", client.close)()


@pytest.fixture(params=["sync", "async"])
def fake(request: pytest.FixtureRequest, leak_check: None, tmp_path: Path) -> Iterator[Fake]:
    """The fake executable, once with ``Client`` and once with ``AsyncClient``."""
    yield from _make_fake(tmp_path, request.param)


@pytest.fixture
def sync_fake(leak_check: None, tmp_path: Path) -> Iterator[Fake]:
    """The fake executable for scenarios that only exist for ``Client``, such as threads."""
    yield from _make_fake(tmp_path, "sync")
