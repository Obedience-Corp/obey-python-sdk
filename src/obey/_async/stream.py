"""The async one-shot run stream, the asyncio counterpart of ``obey._sync.stream``."""

from __future__ import annotations

from types import TracebackType

from obey._async.process import AsyncProcess
from obey._outcome import Stopped
from obey._run_state import RunState, misuse
from obey._types import Event, Result, StreamFidelity


class AsyncRunStream:
    """A single-consumer async iterator of run events.

    Iteration ends when the run ends; a failed run raises its ``ObeyError``
    from iteration and again from ``result()``. Cancelling the task that is
    iterating sends SIGTERM, lets the CLI clean up within the grace period
    and re-raises ``CancelledError``; a second cancellation kills the child.
    """

    def __init__(self, process: AsyncProcess, state: RunState) -> None:
        self._process = process
        self._state = state
        self._active = False

    @property
    def fidelity(self) -> StreamFidelity:
        return self._state.fidelity

    def __aiter__(self) -> AsyncRunStream:
        return self

    async def __anext__(self) -> Event:
        if self._active:
            raise misuse()
        self._active = True
        try:
            event: Event = await self._process.guard(self._next())
            return event
        finally:
            self._active = False

    async def _next(self) -> Event:
        state = self._state
        if state.exhausted:
            raise StopAsyncIteration
        stopped: BaseException | None = None
        record: bytes | None = None
        try:
            record = await self._process.next()
        except Stopped as stop:
            stopped = stop.cause
        if stopped is not None and not self._process.finished:
            raise state.stopped(stopped)
        if record is None:
            await self._complete()
            if state.error is not None:
                raise state.error
            raise StopAsyncIteration
        try:
            return state.apply(record)
        except BaseException:
            if state.parse_error is not None:
                self._process.cancel(state.parse_error)
            raise

    async def result(self) -> Result:
        """Drain unread records, wait for the child and return the validated result."""
        if self._active:
            raise misuse()
        self._active = True
        try:
            if not self._state.cached:
                await self._process.guard(self._complete())
            return self._state.finished()
        finally:
            self._active = False

    async def _complete(self) -> None:
        while (record := await self._process.drain_next()) is not None:
            failure = self._state.drain(record)
            if failure is not None:
                self._process.cancel(failure)
        self._state.complete(await self._process.wait())

    async def aclose(self) -> None:
        """End the child: SIGTERM, drain through the grace period, then SIGKILL."""
        await self._process.close()

    async def __aenter__(self) -> AsyncRunStream:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()
