"""The sync one-shot run stream, ported from pkg/obey/stream.go."""

from __future__ import annotations

import threading
from types import TracebackType

from obey._outcome import Stopped
from obey._run_state import RunState, misuse
from obey._sync.process import Process
from obey._types import Event, Result, StreamFidelity


class RunStream:
    """A single-consumer iterator of run events.

    Iteration ends when the run ends. A failed run raises its ``ObeyError``
    from iteration and again from ``result()``. A caller deadline or
    ``close()`` from another thread raises ``timeout`` or ``canceled`` from a
    blocked iteration.
    """

    def __init__(self, process: Process, state: RunState) -> None:
        self._process = process
        self._state = state
        self._active = threading.Lock()

    @property
    def fidelity(self) -> StreamFidelity:
        return self._state.fidelity

    def __iter__(self) -> RunStream:
        return self

    def __next__(self) -> Event:
        if not self._active.acquire(blocking=False):
            raise misuse()
        try:
            return self._next()
        finally:
            self._active.release()

    def _next(self) -> Event:
        state = self._state
        if state.exhausted:
            raise StopIteration
        stopped: BaseException | None = None
        record: bytes | None = None
        try:
            record = self._process.next()
        except Stopped as stop:
            stopped = stop.cause
        if stopped is not None and not self._process.finished:
            raise state.stopped(stopped)
        if record is None:
            self._complete()
            if state.error is not None:
                raise state.error
            raise StopIteration
        try:
            return state.apply(record)
        except BaseException:
            if state.parse_error is not None:
                self._process.cancel(state.parse_error)
            raise

    def result(self) -> Result:
        """Drain unread records, wait for the child and return the validated result.

        Raises the run's ``ObeyError``; its ``partial`` holds what was established.
        """
        if not self._active.acquire(blocking=False):
            raise misuse()
        try:
            if not self._state.cached:
                self._complete()
            return self._state.finished()
        finally:
            self._active.release()

    def _complete(self) -> None:
        while (record := self._process.drain_next()) is not None:
            failure = self._state.drain(record)
            if failure is not None:
                self._process.cancel(failure)
        self._state.complete(self._process.wait())

    def close(self) -> None:
        """End the child: SIGTERM, drain through the grace period, then SIGKILL."""
        self._process.close()

    def __enter__(self) -> RunStream:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()
