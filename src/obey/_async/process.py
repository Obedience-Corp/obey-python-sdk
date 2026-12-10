"""Child process ownership for the async client, the asyncio counterpart of
``obey._sync.process`` (ported from internal/execclient in the Go SDK).

Tasks replace threads: a stdin writer, a stdout pump that is the only waiter,
a stderr reader and a watcher for the deadline and shutdown. Reads use
``StreamReader.read(n)``, so the reader's line limit never applies; records
are split by the shared bounded ``RecordSplitter``.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import time
import warnings
from collections import deque
from collections.abc import Coroutine, Mapping, Sequence
from typing import Any

from obey._core._json import go_text
from obey._core.errors import CoreError
from obey._core.records import RecordSplitter
from obey._outcome import (
    SHUTDOWN_RECORD_OVERHEAD,
    Canceled,
    DeadlineExceeded,
    OutputLimit,
    PipesAbandoned,
    ProcessOutcome,
    RunnerClosed,
    Signal,
    Stopped,
)
from obey._types import Limits

_CHUNK = 32 << 10
_POSIX = os.name == "posix"


class AsyncRunner:
    def __init__(self, binary: str, limits: Limits, owner: str = "AsyncRunner") -> None:
        if not os.path.isabs(binary):
            raise ValueError("CLI binary must be absolute")
        self.binary = binary
        self.limits = limits.normalized()
        self.owner = owner
        self._closed = False
        self._children: set[AsyncProcess] = set()

    async def start(
        self,
        args: Sequence[str],
        *,
        cwd: str | None,
        env: Mapping[str, str],
        stdin: bytes | None,
        deadline: float | None,
    ) -> AsyncProcess:
        if deadline is not None and time.monotonic() >= deadline:
            raise DeadlineExceeded("caller deadline exceeded")
        if self._closed:
            raise RunnerClosed("process runner closed")
        proc = await asyncio.create_subprocess_exec(
            self.binary,
            *args,
            stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd or None,
            env=dict(env),
        )
        process = AsyncProcess(self, proc, self.limits, deadline, stdin)
        self._children.add(process)
        if self._closed:
            process.cancel(Canceled("client closed"))
        return process

    def active(self) -> bool:
        return bool(self._children)

    def kill_all(self) -> None:
        """Synchronous last resort when no event loop can run the graceful shutdown."""
        for child in list(self._children):
            child._signal(kill=True)

    def _remove(self, process: AsyncProcess) -> None:
        self._children.discard(process)

    async def close(self) -> None:
        self._closed = True
        children = list(self._children)
        for child in children:
            child.cancel(Canceled("client closed"))
        for child in children:
            await child.shutdown()


class AsyncProcess:
    def __init__(
        self,
        runner: AsyncRunner,
        proc: asyncio.subprocess.Process,
        limits: Limits,
        deadline: float | None,
        stdin: bytes | None,
    ) -> None:
        self._runner = runner
        self._proc = proc
        self._limits = limits
        self._deadline = deadline
        self._loop = asyncio.get_running_loop()
        self._waiters: list[asyncio.Future[None]] = []
        self._queue: deque[bytes] = deque()
        self._queue_closed = False
        self._spool: deque[bytes] = deque()
        self._spool_bytes = 0
        self._spooling = False
        self._cause: BaseException | None = None
        self._reaped = False
        self._done = False
        self._outcome: ProcessOutcome | None = None
        self._tail = bytearray()
        self._abandon: asyncio.Future[None] = self._loop.create_future()
        self._stdin_task = self._task(self._write_stdin(stdin)) if stdin is not None else None
        self._stderr_task = self._task(self._read_stderr())
        self._watch_task = self._task(self._watch())
        self._pump = self._task(self._run())

    def _task(self, coro: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        return self._loop.create_task(coro)

    def _wake(self) -> None:
        waiters, self._waiters = self._waiters, []
        for waiter in waiters:
            if not waiter.done():
                waiter.set_result(None)

    def _changed(self) -> asyncio.Future[None]:
        # Registered before the caller awaits: a coroutine would join the waiters
        # only when it first runs, and a wake in between would be lost.
        waiter: asyncio.Future[None] = self._loop.create_future()
        self._waiters.append(waiter)
        return waiter

    def cancel(self, cause: BaseException) -> None:
        """Start bounded shutdown. The first cause wins."""
        if self._cause is None:
            self._cause = cause
        self._wake()

    @property
    def finished(self) -> bool:
        return self._done

    async def next(self) -> bytes | None:
        while True:
            if self._queue:
                record = self._queue.popleft()
                self._wake()
                return record
            if self._queue_closed:
                return await self._after_queue()
            if self._cause is not None:
                raise Stopped(self._cause)
            await self._changed()

    async def drain_next(self) -> bytes | None:
        while True:
            if self._queue:
                record = self._queue.popleft()
                self._wake()
                return record
            if self._queue_closed:
                return await self._after_queue()
            await self._changed()

    async def poll(self, timeout: float) -> bytes | Signal:
        """The asyncio counterpart of the sync ``Process.poll``."""
        end = time.monotonic() + timeout
        while True:
            if self._queue:
                record = self._queue.popleft()
                self._wake()
                return record
            if self._cause is not None:
                return Signal.STOPPED
            if self._queue_closed:
                break
            remaining = end - time.monotonic()
            if remaining <= 0:
                return Signal.TICK
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._changed(), remaining)
        last = await self._after_queue()
        return Signal.EOF if last is None else last

    def set_deadline(self, deadline: float | None) -> None:
        self._deadline = deadline
        self._wake()

    async def finish(self, cause: BaseException) -> ProcessOutcome:
        """Cancel with ``cause`` unless already ended, drain everything and wait."""
        if not self._done:
            self.cancel(cause)
        while await self.drain_next() is not None:
            pass
        return await self.wait()

    async def _after_queue(self) -> bytes | None:
        if self._spool:
            return self._spool.popleft()
        while not self._done:
            await self._changed()
        return None

    async def wait(self) -> ProcessOutcome:
        while not self._done:
            await self._changed()
        await self._pump
        assert self._outcome is not None
        return self._outcome

    def kill_now(self) -> None:
        """Escalate to SIGKILL without waiting out the grace period."""
        self.cancel(Canceled("canceled again during shutdown"))
        self._signal(kill=True)

    async def shutdown(self) -> None:
        """Wait for the child after cancellation; a second cancellation kills it at once.

        The child is always reaped before this returns or re-raises.
        """
        canceled_again = False
        while True:
            try:
                await asyncio.shield(self.wait())
                break
            except asyncio.CancelledError:
                canceled_again = True
                self.kill_now()
        if canceled_again:
            raise asyncio.CancelledError

    async def close(self) -> None:
        self.cancel(Canceled("stream closed"))
        await self.shutdown()

    async def guard(self, operation: Coroutine[Any, Any, Any]) -> Any:
        """Await ``operation``; on task cancellation shut the child down, then re-raise."""
        try:
            return await operation
        except asyncio.CancelledError:
            self.cancel(Canceled("task canceled"))
            with contextlib.suppress(asyncio.CancelledError):
                await self.shutdown()
            raise

    async def _emit(self, record: bytes) -> None:
        while (
            not self._spooling
            and self._cause is None
            and len(self._queue) >= self._limits.event_queue_size
        ):
            await self._changed()
        if not self._spooling and self._cause is None:
            self._queue.append(record)
            self._wake()
            return
        # After cancellation the reader keeps draining stdout so an unread
        # consumer cannot block the CLI's cleanup. Queue-before-spool order holds.
        self._spooling = True
        remaining = self._limits.max_shutdown_bytes - self._spool_bytes
        if (
            remaining < SHUTDOWN_RECORD_OVERHEAD
            or len(record) > remaining - SHUTDOWN_RECORD_OVERHEAD
        ):
            raise OutputLimit("process output limit exceeded")
        self._spool_bytes += len(record) + SHUTDOWN_RECORD_OVERHEAD
        self._spool.append(record)

    async def _race(self, task: asyncio.Future[Any]) -> None:
        """Wait for ``task`` or for the pipes to be abandoned after a forced kill."""
        pending: set[asyncio.Future[Any]] = {task, self._abandon}
        await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)

    async def _read(self, stream: asyncio.StreamReader) -> bytes:
        read = self._loop.create_task(stream.read(_CHUNK))
        await self._race(read)
        if read.done():
            return read.result()
        read.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await read
        raise PipesAbandoned("pipe abandoned after forced kill")

    async def _write_stdin(self, data: bytes) -> None:
        pipe = self._proc.stdin
        assert pipe is not None
        try:
            pipe.write(data)
            drain = self._loop.create_task(pipe.drain())
            await self._race(drain)
            if not drain.done():
                drain.cancel()
            with contextlib.suppress(asyncio.CancelledError, OSError):
                await drain
        except OSError:
            pass
        finally:
            pipe.close()
            with contextlib.suppress(OSError):
                await pipe.wait_closed()

    async def _read_stderr(self) -> None:
        stream = self._proc.stderr
        assert stream is not None
        limit = self._limits.stderr_tail_bytes
        with contextlib.suppress(OSError):
            while chunk := await self._read(stream):
                self._tail += chunk
                if len(self._tail) > limit:
                    del self._tail[: len(self._tail) - limit]

    def _signal(self, kill: bool) -> None:
        if self._proc.returncode is not None or self._reaped:
            return
        try:
            if not _POSIX:
                self._proc.kill()
            else:
                # os.kill, not Process.send_signal: the latter polls the child, which can
                # reap it outside asyncio's watcher.
                os.kill(self._proc.pid, signal.SIGKILL if kill else signal.SIGTERM)
        except OSError:
            pass

    async def _watch(self) -> None:
        while self._cause is None and not self._reaped:
            if self._deadline is None:
                await self._changed()
                continue
            remaining = self._deadline - time.monotonic()
            if remaining <= 0:
                self.cancel(DeadlineExceeded("caller deadline exceeded"))
                break
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._changed(), remaining)
        if self._reaped:
            return
        # Windows has no child-only graceful terminate contract: wait, then kill.
        if _POSIX:
            self._signal(kill=False)
        grace_end = time.monotonic() + self._limits.shutdown_grace
        while not self._reaped:
            remaining = grace_end - time.monotonic()
            if remaining <= 0:
                break
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._changed(), remaining)
        if self._reaped:
            return
        self._signal(kill=True)
        self._abandon_pipes()

    def _abandon_pipes(self) -> None:
        if not self._abandon.done():
            self._abandon.set_result(None)
        # Process.wait() resolves only once every pipe has disconnected, so a
        # descendant still holding stdout or stderr would outlast the grace. Go
        # closes the pipes right after the kill; so does the sync runner.
        transport = getattr(self._proc, "_transport", None)
        if transport is None:
            return
        for fd in (1, 2):
            pipe = transport.get_pipe_transport(fd)
            if pipe is not None:
                pipe.close()

    async def _read_stdout(self) -> BaseException | None:
        stream = self._proc.stdout
        assert stream is not None
        splitter = RecordSplitter(self._limits.max_record_bytes)
        read_error: BaseException | None = None
        try:
            while True:
                chunk = await self._read(stream)
                records = splitter.finish() if not chunk else splitter.feed(chunk)
                for record in records:
                    await self._emit(record)
                if splitter.failed:
                    raise OutputLimit("process output limit exceeded")
                if not chunk:
                    break
        except CoreError:
            read_error = OutputLimit("process output limit exceeded")
        except (OutputLimit, OSError) as exc:
            read_error = exc
        if read_error is not None:
            self.cancel(read_error)
            with contextlib.suppress(OSError):
                while await self._read(stream):
                    pass
        return read_error

    async def _run(self) -> None:
        read_error: BaseException | None = None
        exit_code = -1
        try:
            read_error = await self._read_stdout()
            await self._stderr_task
            # The only waiter on the child.
            code = await self._proc.wait()
            if code == 255 and _POSIX and signal.getsignal(signal.SIGCHLD) is signal.SIG_IGN:
                # The kernel reaped the child, so asyncio reports a placeholder 255;
                # report 0 as subprocess.Popen and the sync client do.
                code = 0
            exit_code = -1 if code < 0 else code
        except BaseException as exc:
            read_error = read_error or exc
            raise
        finally:
            await self._publish(exit_code, read_error)

    async def _publish(self, exit_code: int, read_error: BaseException | None) -> None:
        # Only when the loop cancelled the pump task, for example at asyncio.run()
        # exit with a stream still open: never leave the child running.
        orphaned = self._proc.returncode is None
        if orphaned:
            self._signal(kill=True)
        self._reaped = True
        self._wake()
        if not self._abandon.done():
            self._abandon.set_result(None)
        for task in (self._watch_task, self._stdin_task, self._stderr_task):
            if task is not None:
                with contextlib.suppress(asyncio.CancelledError, OSError):
                    await task
        self._outcome = ProcessOutcome(
            exit_code=exit_code,
            stderr_tail=go_text(bytes(self._tail)),
            cause=self._cause,
            read_error=read_error,
        )
        self._queue_closed = True
        self._runner._remove(self)
        self._done = True
        self._wake()
        if orphaned:
            # Last, so an error filter on the warning cannot skip the cleanup above.
            warnings.warn(
                f"unclosed {self._runner.owner}: its event loop ended a running child; killed it",
                ResourceWarning,
                stacklevel=1,
            )
