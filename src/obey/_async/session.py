"""Async session, turn and event stream handles, the asyncio counterparts of
``obey._sync.session``.
"""

from __future__ import annotations

import time
from dataclasses import replace
from types import TracebackType
from typing import TYPE_CHECKING, Any

from obey._async.process import AsyncProcess
from obey._errors_util import scoped
from obey._event_state import EventState, misuse
from obey._ops import UNARY_TIMEOUT, deadline_from
from obey._outcome import Canceled, Stopped
from obey._session_ops import StreamSpec, send_options
from obey._types import (
    Acceptance,
    Approval,
    ApprovalDecision,
    AttachOptions,
    CancelResult,
    Event,
    Result,
    SendOptions,
    SessionRef,
    Timer,
    TranscriptOptions,
    TranscriptPage,
    TurnRef,
    TurnState,
)
from obey.errors import ObeyError

if TYPE_CHECKING:
    from obey._async.client import AsyncClient


class AsyncSession:
    """The async counterpart of ``Session``."""

    def __init__(self, client: AsyncClient, ref: SessionRef) -> None:
        self._client = client
        self._ref = ref

    @property
    def ref(self) -> SessionRef:
        return self._ref

    def __repr__(self) -> str:
        return f"AsyncSession({self._ref!r})"

    async def send(
        self,
        prompt: str,
        *,
        timeout: float | None = None,
        options: SendOptions | None = None,
        **fields: Any,
    ) -> AsyncTurn:
        """Submit a durable turn and return once the daemon accepts it.

        Without ``idempotency_key`` the SDK generates one before spawning and
        reports it on the turn and on any error. Raises ``ObeyError``; with
        ``acceptance_indeterminate`` the daemon may have accepted the turn.
        """
        call = send_options(options, fields)
        deadline = deadline_from(timeout, "session.send")
        ref, acceptance = await self._client._drive(
            self._client._sessions.send(self._ref, prompt, call, deadline)
        )
        return AsyncTurn(self._client, ref, acceptance)

    async def transcript(
        self,
        *,
        cursor: str = "",
        page_size: int = 0,
        timeout: float | None = None,
    ) -> TranscriptPage:
        """One page of the session's durable transcript, oldest first."""
        self._client._core.check_open()
        options = TranscriptOptions(cursor=cursor, page_size=page_size)
        deadline = deadline_from(timeout, "session.transcript")
        return await self._client._drive(
            self._client._sessions.transcript(self._ref, options, False, deadline)
        )

    async def attach(
        self,
        *,
        timeout: float | None = None,
        options: AttachOptions | None = None,
        **fields: Any,
    ) -> AsyncEventStream:
        """Follow the session's activity. Closing the stream detaches only."""
        call = replace(options if options is not None else AttachOptions(), **fields)
        deadline = deadline_from(timeout, "session.attach")
        spec = await self._client._drive(self._client._sessions.attach(self._ref, call, deadline))
        return await AsyncEventStream.start(self._client, spec, deadline)

    async def pending_approvals(self, *, timeout: float | None = None) -> list[Approval]:
        deadline = deadline_from(timeout, "session.approvals")
        return await self._client._drive(
            self._client._sessions.pending_approvals(self._ref, deadline)
        )

    async def respond_approval(
        self, decision: ApprovalDecision, *, timeout: float | None = None
    ) -> None:
        """Send one explicit decision. Never retried; check ``decision_indeterminate``."""
        deadline = deadline_from(timeout, "session.approve")
        await self._client._drive(
            self._client._sessions.respond_approval(self._ref, decision, deadline)
        )

    async def timers(self, *, timeout: float | None = None) -> list[Timer]:
        """Pending timers the session's model set, soonest first."""
        deadline = deadline_from(timeout, "session.timers")
        return await self._client._drive(self._client._sessions.timers(self._ref, deadline))

    async def cancel_timer(self, timer_id: str, *, timeout: float | None = None) -> Timer:
        """Cancel the pending timer ``timer_id`` and return it; unknown is ``not_found``."""
        deadline = deadline_from(timeout, "session.cancel_timer")
        return await self._client._drive(
            self._client._sessions.cancel_timer(self._ref, timer_id, deadline)
        )

    async def stop(self, *, timeout: float | None = None) -> None:
        """End the daemon session. This is the only call that does."""
        deadline = deadline_from(timeout, "session.stop")
        await self._client._drive(self._client._sessions.stop(self._ref, deadline))


class AsyncTurn:
    """The async counterpart of ``Turn``."""

    def __init__(self, client: AsyncClient, ref: TurnRef, acceptance: Acceptance | None) -> None:
        self._client = client
        self._ref = ref
        self._acceptance = acceptance

    @property
    def ref(self) -> TurnRef:
        return self._ref

    @property
    def acceptance(self) -> Acceptance | None:
        """The daemon's receipt; None for a turn opened by reference."""
        return self._acceptance

    def __repr__(self) -> str:
        return f"AsyncTurn({self._ref!r})"

    async def state(self, *, timeout: float | None = None) -> TurnState:
        self._client._core.check_open()
        deadline = deadline_from(timeout, "turn.show")
        return await self._client._drive(self._client._sessions.state(self._ref, deadline))

    async def wait(self, *, timeout: float | None = None) -> Result:
        """The turn's result once it ends. ``timeout`` bounds the wait, not the turn.

        Failed, canceled, recovery-required and unknown turns raise
        ``ObeyError`` with the matching code and the result so far on ``partial``.
        """
        deadline = deadline_from(timeout, "turn.wait")
        return await self._client._drive(self._client._sessions.wait(self._ref, deadline))

    async def cancel(self, *, timeout: float | None = None) -> CancelResult:
        """Ask the daemon to cancel this turn. The provider may exit later."""
        deadline = deadline_from(timeout, "turn.cancel")
        return await self._client._drive(self._client._sessions.cancel(self._ref, deadline))


class AsyncEventStream:
    """The async counterpart of ``EventStream``. Cancelling the iterating task
    detaches gracefully and re-raises ``CancelledError``.
    """

    def __init__(self, process: AsyncProcess, state: EventState) -> None:
        self._process = process
        self._state = state
        self._active = False
        self._first: Event | None = None

    @classmethod
    async def start(
        cls, client: AsyncClient, spec: StreamSpec, deadline: float | None
    ) -> AsyncEventStream:
        # Go bounds establishment by the unary timeout until the first valid record,
        # without shortening the stream's lifetime after that.
        establish = time.monotonic() + UNARY_TIMEOUT
        first_deadline = establish if deadline is None else min(deadline, establish)
        try:
            process = await client._start(spec.args, None, first_deadline)
        except ObeyError as exc:
            raise scoped(exc, TurnRef(spec.camp, spec.requested, "")) from exc.__cause__
        state = EventState(spec.name, spec.camp, spec.requested, spec.filters, spec.from_sequence)
        stream = cls(process, state)
        try:
            stream._first = await process.guard(stream._read())
        except ObeyError:
            await stream.aclose()
            raise state.error or ObeyError("protocol_error", operation=spec.name) from None
        except BaseException:
            await stream.aclose()
            raise
        # A stream that ends cleanly before any record stays empty, where Go
        # returns no stream and no error.
        process.set_deadline(deadline)
        return stream

    def __aiter__(self) -> AsyncEventStream:
        return self

    async def __anext__(self) -> Event:
        if self._active:
            raise misuse(self._state.name)
        self._active = True
        try:
            if self._first is not None:
                event, self._first = self._first, None
                return event
            following: Event | None = await self._process.guard(self._read())
            if following is None:
                raise StopAsyncIteration
            return following
        finally:
            self._active = False

    async def _read(self) -> Event | None:
        state = self._state
        if state.exhausted:
            if state.error is not None:
                raise state.error
            return None
        try:
            data = await self._process.next()
        except Stopped as stop:
            outcome = await self._process.wait() if self._process.finished else None
            state.finish(stop.cause, outcome)
            assert state.error is not None
            raise state.error from None
        if data is None:
            state.finish(None, await self._process.wait())
            if state.error is not None:
                raise state.error
            return None
        try:
            return state.add(data)
        except ObeyError as exc:
            self._process.cancel(exc)
            raise

    async def aclose(self) -> None:
        """Detach: end the CLI child. The session keeps running."""
        outcome = await self._process.finish(Canceled("stream closed"))
        self._state.enrich(outcome)

    async def __aenter__(self) -> AsyncEventStream:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()
