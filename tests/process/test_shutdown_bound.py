"""Shutdown stays bounded by ``shutdown_grace`` when a descendant of the CLI
keeps its stdout and stderr open after the CLI itself is killed.

Go closes the child's pipes right after the kill; both runners must too.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import os
import signal
import time
import warnings
from collections.abc import Iterator

import pytest

from obey import Limits
from obey._async.process import AsyncRunner
from obey._sync.process import Runner

GRACE = 0.5
DEADLINE = 0.2
# The CLI ignores SIGTERM and leaves a descendant holding its stdio for 5 s.
SCRIPT = 'trap "" TERM; sleep 5 & echo "$!"; wait; true'
BOUND = DEADLINE + GRACE + 1.0


@pytest.fixture
def descendants() -> Iterator[list[int]]:
    pids: list[int] = []
    yield pids
    for pid in pids:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)


def reaped(pid: int) -> bool:
    try:
        os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        return True
    return False


def test_sync_shutdown_is_bounded_with_a_descendant_holding_stdio(
    descendants: list[int],
) -> None:
    runner = Runner("/bin/sh", Limits(shutdown_grace=GRACE))
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        started = time.monotonic()
        process = runner.start(
            ["-c", SCRIPT], cwd=None, env=dict(os.environ), stdin=None, deadline=started + DEADLINE
        )
        first = process.next()
        assert first is not None
        descendants.append(int(first))
        outcome = process.wait()
        elapsed = time.monotonic() - started
        runner.close()
        gc.collect()
    print(f"sync shutdown {elapsed:.3f}s (bound {BOUND:.1f}s)")
    assert elapsed < BOUND, elapsed
    assert outcome.timed_out
    assert outcome.exit_code == -1
    assert reaped(process.pid)
    assert [str(w.message) for w in caught] == []


def test_async_shutdown_is_bounded_with_a_descendant_holding_stdio(
    descendants: list[int],
) -> None:
    async def scenario() -> tuple[float, bool, int, int]:
        runner = AsyncRunner("/bin/sh", Limits(shutdown_grace=GRACE))
        started = time.monotonic()
        process = await runner.start(
            ["-c", SCRIPT], cwd=None, env=dict(os.environ), stdin=None, deadline=started + DEADLINE
        )
        first = await process.next()
        assert first is not None
        descendants.append(int(first))
        outcome = await process.wait()
        elapsed = time.monotonic() - started
        await runner.close()
        return elapsed, outcome.timed_out, outcome.exit_code, process._proc.pid

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        elapsed, timed_out, exit_code, pid = asyncio.run(asyncio.wait_for(scenario(), 20))
        gc.collect()
    print(f"async shutdown {elapsed:.3f}s (bound {BOUND:.1f}s)")
    assert elapsed < BOUND, elapsed
    assert timed_out
    assert exit_code == -1
    assert reaped(pid)
    assert [str(w.message) for w in caught] == []
