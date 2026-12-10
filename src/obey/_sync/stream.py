"""The sync one-shot run stream, ported from pkg/obey/stream.go."""

from __future__ import annotations

import threading
from types import TracebackType

from obey._core.envelope import decode_envelope
from obey._core.errors import CoreError
from obey._core.result import ResultBuilder
from obey._sync.process import Canceled, DeadlineExceeded, OutputLimit, Process, Stopped
from obey._types import Event, Result, StreamFidelity
from obey.errors import ObeyError, error_for


class RunStream:
    """A single-consumer iterator of run events.

    Iteration ends when the run ends. A failed run raises its ``ObeyError``
    from iteration and again from ``result()``. Cancellation, a caller
    deadline or ``close()`` from another thread raise ``canceled`` or
    ``timeout`` from a blocked iteration.
    """

    def __init__(self, process: Process, builder: ResultBuilder, fidelity: StreamFidelity):
        self._process = process
        self._builder = builder
        self._fidelity = fidelity
        self._active = threading.Lock()
        self._exhausted = False
        self._cached = False
        self._result: Result | None = None
        self._error: ObeyError | None = None
        self._parse_error: CoreError | None = None

    @property
    def fidelity(self) -> StreamFidelity:
        return self._fidelity

    def _misuse(self) -> ObeyError:
        return ObeyError(
            "stream_misuse", "iteration and result require one consumer", operation="run"
        )

    def __iter__(self) -> RunStream:
        return self

    def __next__(self) -> Event:
        if not self._active.acquire(blocking=False):
            raise self._misuse()
        try:
            return self._next()
        finally:
            self._active.release()

    def _next(self) -> Event:
        if self._exhausted:
            raise StopIteration
        stopped: BaseException | None = None
        record: bytes | None = None
        try:
            record = self._process.next()
        except Stopped as stop:
            stopped = stop.cause
        if stopped is not None and not self._process.finished:
            self._exhausted = True
            self._error = self._public_error(stopped)
            raise self._error
        if record is None:
            self._exhausted = True
            self._drain()
            self._complete()
            if self._error is not None:
                raise self._error
            raise StopIteration
        try:
            self._builder.add(record)
        except CoreError as exc:
            self._parse_error = exc
        if self._parse_error is not None:
            self._exhausted = True
            self._process.cancel(self._parse_error)
            self._error = self._public_error(self._parse_error)
            raise self._error
        event = self._builder.event
        assert event is not None
        return event

    def result(self) -> Result:
        """Drain unread records, wait for the child and return the validated result.

        Raises the run's ``ObeyError``; its ``partial`` holds what was established.
        """
        if not self._active.acquire(blocking=False):
            raise self._misuse()
        try:
            if not self._cached:
                self._drain()
                self._complete()
            if self._error is not None:
                raise self._error
            assert self._result is not None
            return self._result
        finally:
            self._active.release()

    def _complete(self) -> None:
        outcome = self._process.wait()
        result, error = self._builder.finish(outcome.core(), self._parse_error)
        self._result = result
        self._error = error
        self._cached = True
        self._exhausted = True

    def _drain(self) -> None:
        builder = self._builder
        decoder = builder.decoder
        while (record := self._process.drain_next()) is not None:
            if self._parse_error is not None:
                # After a protocol failure keep only a matching cleanup confirmation;
                # no later content or terminal can turn the failure into success.
                session = builder.result.session
                try:
                    r = decode_envelope(record, decoder.protocol, decoder.version)
                except CoreError:
                    continue
                if (
                    r.type == "terminal"
                    and session.session_id != ""
                    and r.session_id == session.session_id
                    and (session.camp_id in ("", r.camp_id))
                    and (builder.result.turn_id in ("", r.turn_id))
                    and r.cleanup != ""
                ):
                    builder.retain_cleanup(r.cleanup)
                continue
            try:
                builder.add(record)
            except CoreError as exc:
                self._parse_error = exc
                self._process.cancel(exc)

    def _public_error(self, cause: BaseException) -> ObeyError:
        code = "protocol_error"
        if isinstance(cause, CoreError):
            code = cause.code
        elif isinstance(cause, OutputLimit):
            code = "output_limit"
        elif isinstance(cause, DeadlineExceeded):
            code = "timeout"
        elif isinstance(cause, Canceled):
            code = "canceled"
        builder = self._builder
        result = builder.result
        event = builder.event
        error = error_for(
            code,
            str(cause),
            operation=builder.decoder.protocol,
            protocol=result.protocol,
            session=result.session,
            turn_id=result.turn_id,
            idempotency_key=builder.decoder.idempotency_key,
            client_ref=builder.decoder.client_ref,
            raw_record=builder.failed_raw,
            requested_session_id=event.requested_session_id if event else None,
            observed_session_id=event.observed_session_id if event else None,
            target_turn_id=event.target_turn_id if event else None,
            call_id=event.call_id if event else None,
            decision_indeterminate=event.decision_indeterminate if event else False,
        )
        error.__cause__ = cause
        return error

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
