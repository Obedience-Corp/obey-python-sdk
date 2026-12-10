"""Child process ownership for the sync client.

Ported from internal/execclient (runner.go, limits.go, process_unix.go,
process_windows.go) in the Go SDK. One ``Process`` owns one CLI child:

- stdin gets the prompt bytes from a writer thread, then is closed;
- a stdout thread splits bounded NDJSON records into a bounded queue, and is
  the only thread that waits on the child;
- a stderr thread keeps a bounded tail;
- a watcher thread enforces the caller deadline and runs shutdown: SIGTERM,
  the shutdown grace while stdout keeps draining into the bounded spool, then
  SIGKILL. Windows has no graceful step: it waits the grace, then kills.
"""

from __future__ import annotations

import contextlib
import os
import selectors
import signal
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from obey._core._json import go_text
from obey._core.errors import CoreError
from obey._core.records import RecordSplitter
from obey._core.result import Outcome
from obey._types import Limits

SHUTDOWN_RECORD_OVERHEAD = 64
_CHUNK = 32 << 10
_POSIX = os.name == "posix"


class Canceled(Exception):
    """The caller, the stream or the client canceled the process."""


class DeadlineExceeded(Exception):
    """The caller deadline passed."""


class OutputLimit(Exception):
    """A record or the shutdown spool exceeded its byte limit."""


class RunnerClosed(Exception):
    """The runner was closed before the process started."""


class PipesAbandoned(OSError):
    """Pipes were abandoned after a forced kill because something still held them."""


class Stopped(Exception):
    """Raised by ``Process.next`` when the process was canceled before the queue ended."""

    def __init__(self, cause: BaseException) -> None:
        super().__init__(str(cause))
        self.cause = cause


@dataclass(frozen=True, slots=True)
class ProcessOutcome:
    """How the child ended. ``exit_code`` is -1 for a child ended by a signal, as in Go."""

    exit_code: int
    stderr_tail: str
    cause: BaseException | None = None
    read_error: BaseException | None = None

    def _errors(self) -> tuple[BaseException, ...]:
        return tuple(e for e in (self.cause, self.read_error) if e is not None)

    @property
    def timed_out(self) -> bool:
        return any(isinstance(e, DeadlineExceeded) for e in self._errors())

    @property
    def canceled(self) -> bool:
        return any(isinstance(e, Canceled) for e in self._errors())

    @property
    def output_limit(self) -> bool:
        return any(isinstance(e, OutputLimit) for e in self._errors())

    @property
    def failure(self) -> BaseException | None:
        for e in self._errors():
            if not isinstance(e, Canceled | DeadlineExceeded | OutputLimit):
                return e
        return None

    @property
    def ok(self) -> bool:
        """Go ``Outcome.Err == nil``: no cause, no read error and exit status 0."""
        return not self._errors() and self.exit_code == 0

    @property
    def exit_only(self) -> bool:
        """The only failure is the exit status (Go ``exitOnly``)."""
        return not self._errors() and self.exit_code != 0

    def core(self) -> Outcome:
        return Outcome(
            exit_code=self.exit_code,
            stderr_tail=self.stderr_tail,
            timed_out=self.timed_out,
            canceled=self.canceled,
            output_limit=self.output_limit,
            failure=self.failure,
        )


class Runner:
    """Starts and tracks the children of one client."""

    def __init__(self, binary: str, limits: Limits) -> None:
        if not os.path.isabs(binary):
            raise ValueError("CLI binary must be absolute")
        self.binary = binary
        self.limits = limits.normalized()
        self._lock = threading.Lock()
        self._closed = False
        self._children: set[Process] = set()

    def start(
        self,
        args: Sequence[str],
        *,
        cwd: str | None,
        env: Mapping[str, str],
        stdin: bytes | None,
        deadline: float | None,
    ) -> Process:
        if deadline is not None and time.monotonic() >= deadline:
            raise DeadlineExceeded("caller deadline exceeded")
        with self._lock:
            if self._closed:
                raise RunnerClosed("process runner closed")
            popen = subprocess.Popen(
                [self.binary, *args],
                stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=cwd or None,
                env=dict(env),
                close_fds=True,
                bufsize=0,
            )
            process = Process(self, popen, self.limits, deadline, stdin)
            self._children.add(process)
            process._begin()
            return process

    def _remove(self, process: Process) -> None:
        with self._lock:
            self._children.discard(process)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            children = list(self._children)
        for child in children:
            child.cancel(Canceled("client closed"))
        for child in children:
            child.wait()


class Process:
    def __init__(
        self,
        runner: Runner,
        popen: subprocess.Popen[bytes],
        limits: Limits,
        deadline: float | None,
        stdin: bytes | None,
    ) -> None:
        self._runner = runner
        self._popen = popen
        self._limits = limits
        self._deadline = deadline
        self._stdin = stdin
        self._cond = threading.Condition()
        self._queue: deque[bytes] = deque()
        self._queue_closed = False
        self._spool: deque[bytes] = deque()
        self._spool_bytes = 0
        self._spooling = False
        self._cause: BaseException | None = None
        self._reaped = False
        self._done = False
        self._outcome: ProcessOutcome | None = None
        self._signal_lock = threading.Lock()
        self._exited = False
        self._tail = bytearray()
        self._wake_r, self._wake_w = os.pipe() if _POSIX else (-1, -1)
        self._threads: list[threading.Thread] = []
        self._stdin_thread: threading.Thread | None = None
        self._stderr_thread = self._thread(self._read_stderr, "stderr")
        self._watcher = self._thread(self._watch, "watch")
        self._pump = self._thread(self._run, "stdout")

    def _thread(self, target: Callable[[], None], name: str) -> threading.Thread:
        thread = threading.Thread(
            target=target,
            name=f"obey-{name}-{self._popen.pid}",
            daemon=True,
        )
        self._threads.append(thread)
        return thread

    def _begin(self) -> None:
        if self._stdin is not None:
            self._stdin_thread = self._thread(self._write_stdin, "stdin")
            self._stdin_thread.start()
        self._stderr_thread.start()
        self._watcher.start()
        self._pump.start()

    @property
    def pid(self) -> int:
        return self._popen.pid

    def cancel(self, cause: BaseException) -> None:
        """Start bounded shutdown. The first cause wins."""
        with self._cond:
            if self._cause is None:
                self._cause = cause
            self._cond.notify_all()

    @property
    def finished(self) -> bool:
        with self._cond:
            return self._done

    def next(self) -> bytes | None:
        """The next record; None once the queue and spool are exhausted.

        Raises ``Stopped`` when the process was canceled and no queued record is
        available, while the child may still be cleaning up.
        """
        with self._cond:
            while True:
                if self._queue:
                    record = self._queue.popleft()
                    self._cond.notify_all()
                    return record
                if self._queue_closed:
                    break
                if self._cause is not None:
                    raise Stopped(self._cause)
                self._cond.wait()
        return self._after_queue()

    def drain_next(self) -> bytes | None:
        """Like ``next`` but keeps reading through the shutdown grace after cancellation."""
        with self._cond:
            while True:
                if self._queue:
                    record = self._queue.popleft()
                    self._cond.notify_all()
                    return record
                if self._queue_closed:
                    break
                self._cond.wait()
        return self._after_queue()

    def _after_queue(self) -> bytes | None:
        with self._cond:
            if self._spool:
                return self._spool.popleft()
            while not self._done:
                self._cond.wait()
            return None

    def wait(self) -> ProcessOutcome:
        with self._cond:
            while not self._done:
                self._cond.wait()
            outcome = self._outcome
        self._pump.join()
        assert outcome is not None
        return outcome

    def close(self) -> None:
        self.cancel(Canceled("stream closed"))
        self.wait()

    def _emit(self, record: bytes) -> None:
        with self._cond:
            while (
                not self._spooling
                and self._cause is None
                and len(self._queue) >= self._limits.event_queue_size
            ):
                self._cond.wait()
            if not self._spooling and self._cause is None:
                self._queue.append(record)
                self._cond.notify_all()
                return
            # After cancellation this reader keeps draining stdout so an unread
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

    def _ready(self, fd: int, write: bool = False) -> bool:
        """Wait until ``fd`` is ready. False once pipes were abandoned after a kill."""
        if not _POSIX:
            return True
        with selectors.DefaultSelector() as selector:
            selector.register(fd, selectors.EVENT_WRITE if write else selectors.EVENT_READ)
            selector.register(self._wake_r, selectors.EVENT_READ)
            while True:
                ready = {key.fd for key, _ in selector.select()}
                if fd in ready:
                    return True
                if self._wake_r in ready:
                    return False

    def _read(self, fd: int) -> bytes:
        if not self._ready(fd):
            raise PipesAbandoned("pipe abandoned after forced kill")
        return os.read(fd, _CHUNK)

    def _write_stdin(self) -> None:
        pipe = self._popen.stdin
        assert pipe is not None
        assert self._stdin is not None
        data = memoryview(self._stdin)
        fd = pipe.fileno()
        try:
            if _POSIX:
                os.set_blocking(fd, False)
            while data:
                if not self._ready(fd, write=True):
                    break
                try:
                    written = os.write(fd, data)
                except BlockingIOError:
                    continue
                data = data[written:]
        except OSError:
            pass
        finally:
            with contextlib.suppress(OSError):
                pipe.close()

    def _read_stderr(self) -> None:
        pipe = self._popen.stderr
        assert pipe is not None
        limit = self._limits.stderr_tail_bytes
        try:
            while chunk := self._read(pipe.fileno()):
                self._tail += chunk
                if len(self._tail) > limit:
                    del self._tail[: len(self._tail) - limit]
        except OSError:
            pass

    def _signal(self, kill: bool) -> None:
        with self._signal_lock:
            if self._exited:
                return
            try:
                if not _POSIX:
                    self._popen.kill()
                else:
                    os.kill(self._popen.pid, signal.SIGKILL if kill else signal.SIGTERM)
            except OSError:
                pass

    def _watch(self) -> None:
        with self._cond:
            while self._cause is None and not self._reaped:
                if self._deadline is None:
                    self._cond.wait()
                    continue
                remaining = self._deadline - time.monotonic()
                if remaining <= 0:
                    self._cause = DeadlineExceeded("caller deadline exceeded")
                    self._cond.notify_all()
                    break
                self._cond.wait(remaining)
            if self._reaped:
                return
        # Windows has no child-only graceful terminate contract: wait, then kill.
        if _POSIX:
            self._signal(kill=False)
        grace_end = time.monotonic() + self._limits.shutdown_grace
        with self._cond:
            while not self._reaped:
                remaining = grace_end - time.monotonic()
                if remaining <= 0:
                    break
                self._cond.wait(remaining)
            if self._reaped:
                return
        self._signal(kill=True)
        if _POSIX:
            os.write(self._wake_w, b"x")

    def _reap(self) -> int:
        if _POSIX and hasattr(os, "waitid"):
            # Observe exit without reaping, so the watcher never signals a reused PID.
            # ChildProcessError: the host ignores SIGCHLD or reaped the child itself.
            with contextlib.suppress(ChildProcessError):
                os.waitid(os.P_PID, self._popen.pid, os.WEXITED | os.WNOWAIT)
            with self._signal_lock:
                self._exited = True
            code = self._popen.wait()
        else:
            code = self._popen.wait()
            with self._signal_lock:
                self._exited = True
        return -1 if code < 0 else code

    def _run(self) -> None:
        read_error: BaseException | None = None
        exit_code = -1
        try:
            read_error = self._read_stdout()
            # The sole waiter runs after the stdout reader. Cancellation releases a
            # blocked consumer; the watcher bounds a child that ignores SIGTERM.
            self._stderr_thread.join()
            exit_code = self._reap()
        except BaseException as exc:
            read_error = read_error or exc
            raise
        finally:
            self._publish(exit_code, read_error)

    def _read_stdout(self) -> BaseException | None:
        stdout = self._popen.stdout
        assert stdout is not None
        fd = stdout.fileno()
        splitter = RecordSplitter(self._limits.max_record_bytes)
        read_error: BaseException | None = None
        try:
            while True:
                chunk = self._read(fd)
                records = splitter.finish() if not chunk else splitter.feed(chunk)
                for record in records:
                    self._emit(record)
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
                while self._read(fd):
                    pass
        return read_error

    def _publish(self, exit_code: int, read_error: BaseException | None) -> None:
        with self._cond:
            self._reaped = True
            self._cond.notify_all()
        self._watcher.join()
        if self._stdin_thread is not None:
            self._stdin_thread.join()
        self._stderr_thread.join()
        for pipe in (self._popen.stdout, self._popen.stderr):
            if pipe is not None:
                pipe.close()
        if _POSIX:
            os.close(self._wake_r)
            os.close(self._wake_w)
        with self._cond:
            self._outcome = ProcessOutcome(
                exit_code=exit_code,
                stderr_tail=go_text(bytes(self._tail)),
                cause=self._cause,
                read_error=read_error,
            )
            self._queue_closed = True
            self._cond.notify_all()
        self._runner._remove(self)
        with self._cond:
            self._done = True
            self._cond.notify_all()
