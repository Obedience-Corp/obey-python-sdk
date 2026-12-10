"""One-shot run stream state shared by the sync and async streams, ported
from pkg/obey/stream.go. The streams only move records between the process
and this state.
"""

from __future__ import annotations

from obey._core.envelope import decode_envelope
from obey._core.errors import CoreError
from obey._core.result import ResultBuilder
from obey._outcome import Canceled, DeadlineExceeded, OutputLimit, ProcessOutcome
from obey._types import Event, Result, StreamFidelity
from obey.errors import ObeyError, error_for


def misuse() -> ObeyError:
    return ObeyError("stream_misuse", "iteration and result require one consumer", operation="run")


class RunState:
    def __init__(self, builder: ResultBuilder, fidelity: StreamFidelity) -> None:
        self.builder = builder
        self.fidelity = fidelity
        self.exhausted = False
        self.cached = False
        self.result: Result | None = None
        self.error: ObeyError | None = None
        self.parse_error: CoreError | None = None

    def stopped(self, cause: BaseException) -> ObeyError:
        """The process was canceled while the child may still be running."""
        self.exhausted = True
        self.error = self.public_error(cause)
        return self.error

    def apply(self, record: bytes) -> Event:
        """Add one record. On a protocol failure sets ``parse_error`` and raises ObeyError."""
        try:
            self.builder.add(record)
        except CoreError as exc:
            self.parse_error = exc
            self.exhausted = True
            self.error = self.public_error(exc)
            raise self.error from None
        event = self.builder.event
        assert event is not None
        return event

    def drain(self, record: bytes) -> CoreError | None:
        """Apply one drained record. Returns a new protocol failure to cancel the child with."""
        builder = self.builder
        decoder = builder.decoder
        if self.parse_error is not None:
            # After a protocol failure keep only a matching cleanup confirmation;
            # no later content or terminal can turn the failure into success.
            session = builder.result.session
            try:
                r = decode_envelope(record, decoder.protocol, decoder.version)
            except CoreError:
                return None
            if (
                r.type == "terminal"
                and session.session_id != ""
                and r.session_id == session.session_id
                and session.camp_id in ("", r.camp_id)
                and builder.result.turn_id in ("", r.turn_id)
                and r.cleanup != ""
            ):
                builder.retain_cleanup(r.cleanup)
            return None
        try:
            builder.add(record)
        except CoreError as exc:
            self.parse_error = exc
            return exc
        return None

    def complete(self, outcome: ProcessOutcome) -> None:
        result, error = self.builder.finish(outcome.core(), self.parse_error)
        self.result = result
        self.error = error
        self.cached = True
        self.exhausted = True

    def finished(self) -> Result:
        if self.error is not None:
            raise self.error
        assert self.result is not None
        return self.result

    def public_error(self, cause: BaseException) -> ObeyError:
        code = "protocol_error"
        if isinstance(cause, CoreError):
            code = cause.code
        elif isinstance(cause, OutputLimit):
            code = "output_limit"
        elif isinstance(cause, DeadlineExceeded):
            code = "timeout"
        elif isinstance(cause, Canceled):
            code = "canceled"
        builder = self.builder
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
