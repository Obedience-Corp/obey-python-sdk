"""Sync session, turn and event stream handles, ported from pkg/obey
(session.go, turn.go, observe.go) in the Go SDK.
"""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from types import TracebackType
from typing import TYPE_CHECKING, Any

from obey._errors_util import scoped
from obey._event_state import EventState, misuse
from obey._ops import UNARY_TIMEOUT, deadline_from
from obey._outcome import Canceled, Stopped
from obey._session_ops import StreamSpec, send_options
from obey._sync.process import Process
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
    from obey._sync.client import Client


class Session:
    """A daemon session. It outlives this handle, the client and the process."""

    def __init__(self, client: Client, ref: SessionRef) -> None:
        self._client = client
        self._ref = ref

    @property
    def ref(self) -> SessionRef:
        return self._ref

    def __repr__(self) -> str:
        return f"Session({self._ref!r})"

    def send(
        self,
        prompt: str,
        *,
        timeout: float | None = None,
        options: SendOptions | None = None,
        **fields: Any,
    ) -> Turn:
        """Submit a durable turn and return once the daemon accepts it.

        Without ``idempotency_key`` the SDK generates one before spawning and
        reports it on the turn and on any error. Raises ``ObeyError``; with
        ``acceptance_indeterminate`` the daemon may have accepted the turn.
        """
        call = send_options(options, fields)
        deadline = deadline_from(timeout, "session.send")
        ref, acceptance = self._client._drive(
            self._client._sessions.send(self._ref, prompt, call, deadline)
        )
        return Turn(self._client, ref, acceptance)

    def transcript(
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
        return self._client._drive(
            self._client._sessions.transcript(self._ref, options, False, deadline)
        )

    def attach(
        self,
        *,
        timeout: float | None = None,
        options: AttachOptions | None = None,
        **fields: Any,
    ) -> EventStream:
        """Follow the session's activity. Closing the stream detaches only."""
        call = replace(options if options is not None else AttachOptions(), **fields)
        deadline = deadline_from(timeout, "session.attach")
        spec = self._client._drive(self._client._sessions.attach(self._ref, call, deadline))
        return EventStream.start(self._client, spec, deadline)

    def pending_approvals(self, *, timeout: float | None = None) -> list[Approval]:
        deadline = deadline_from(timeout, "session.approvals")
        return self._client._drive(self._client._sessions.pending_approvals(self._ref, deadline))

    def respond_approval(self, decision: ApprovalDecision, *, timeout: float | None = None) -> None:
        """Send one explicit decision. Never retried; check ``decision_indeterminate``."""
        deadline = deadline_from(timeout, "session.approve")
        self._client._drive(self._client._sessions.respond_approval(self._ref, decision, deadline))

    def timers(self, *, timeout: float | None = None) -> list[Timer]:
        """Pending timers the session's model set, soonest first.

        Sessions created with the same ``timer_owner`` share them. Needs an Obey
        that advertises the ``session_timers`` protocol.
        """
        deadline = deadline_from(timeout, "session.timers")
        return self._client._drive(self._client._sessions.timers(self._ref, deadline))

    def cancel_timer(self, timer_id: str, *, timeout: float | None = None) -> Timer:
        """Cancel the pending timer ``timer_id`` and return it; unknown is ``not_found``."""
        deadline = deadline_from(timeout, "session.cancel_timer")
        return self._client._drive(
            self._client._sessions.cancel_timer(self._ref, timer_id, deadline)
        )

    def stop(self, *, timeout: float | None = None) -> None:
        """End the daemon session. This is the only call that does."""
        deadline = deadline_from(timeout, "session.stop")
        self._client._drive(self._client._sessions.stop(self._ref, deadline))


class Turn:
    """An accepted durable turn."""

    def __init__(self, client: Client, ref: TurnRef, acceptance: Acceptance | None) -> None:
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
        return f"Turn({self._ref!r})"

    def state(self, *, timeout: float | None = None) -> TurnState:
        self._client._core.check_open()
        deadline = deadline_from(timeout, "turn.show")
        return self._client._drive(self._client._sessions.state(self._ref, deadline))

    def wait(self, *, timeout: float | None = None) -> Result:
        """The turn's result once it ends. ``timeout`` bounds the wait, not the turn.

        Failed, canceled, recovery-required and unknown turns raise
        ``ObeyError`` with the matching code and the result so far on ``partial``.
        """
        deadline = deadline_from(timeout, "turn.wait")
        return self._client._drive(self._client._sessions.wait(self._ref, deadline))

    def cancel(self, *, timeout: float | None = None) -> CancelResult:
        """Ask the daemon to cancel this turn. The provider may exit later."""
        deadline = deadline_from(timeout, "turn.cancel")
        return self._client._drive(self._client._sessions.cancel(self._ref, deadline))


class EventStream:
    """A single-consumer iterator of attach or observe events.

    Iteration ends when the CLI ends the stream; a failure raises ``ObeyError``.
    ``close()`` detaches; it never stops the session.
    """

    def __init__(self, process: Process, state: EventState) -> None:
        self._process = process
        self._state = state
        self._active = threading.Lock()
        self._first: Event | None = None

    @classmethod
    def start(cls, client: Client, spec: StreamSpec, deadline: float | None) -> EventStream:
        # Go bounds establishment by the unary timeout until the first valid record,
        # without shortening the stream's lifetime after that.
        establish = time.monotonic() + UNARY_TIMEOUT
        first_deadline = establish if deadline is None else min(deadline, establish)
        try:
            process = client._start(spec.args, None, first_deadline)
        except ObeyError as exc:
            raise scoped(exc, TurnRef(spec.camp, spec.requested, "")) from exc.__cause__
        state = EventState(spec.name, spec.camp, spec.requested, spec.filters, spec.from_sequence)
        stream = cls(process, state)
        try:
            stream._first = stream._read()
        except ObeyError:
            stream.close()
            raise state.error or ObeyError("protocol_error", operation=spec.name) from None
        except BaseException:
            stream.close()
            raise
        # A stream that ends cleanly before any record stays empty, where Go
        # returns no stream and no error.
        process.set_deadline(deadline)
        return stream

    def __iter__(self) -> EventStream:
        return self

    def __next__(self) -> Event:
        if not self._active.acquire(blocking=False):
            raise misuse(self._state.name)
        try:
            if self._first is not None:
                event, self._first = self._first, None
                return event
            following = self._read()
            if following is None:
                raise StopIteration
            return following
        finally:
            self._active.release()

    def _read(self) -> Event | None:
        state = self._state
        if state.exhausted:
            if state.error is not None:
                raise state.error
            return None
        try:
            data = self._process.next()
        except Stopped as stop:
            outcome = self._process.wait() if self._process.finished else None
            state.finish(stop.cause, outcome)
            assert state.error is not None
            raise state.error from None
        if data is None:
            state.finish(None, self._process.wait())
            if state.error is not None:
                raise state.error
            return None
        try:
            return state.add(data)
        except ObeyError as exc:
            self._process.cancel(exc)
            raise

    def close(self) -> None:
        """Detach: end the CLI child. The session keeps running."""
        outcome = self._process.finish(Canceled("stream closed"))
        self._state.enrich(outcome)

    def __enter__(self) -> EventStream:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()
