"""Attach and observe stream state shared by the sync and async event streams,
ported from pkg/obey/observe.go. The streams only move records between the
process and this state.
"""

from __future__ import annotations

from obey._core.decoder import Decoder
from obey._core.envelope import Envelope
from obey._core.errors import CoreError
from obey._core.machine import full_uuid
from obey._core.project import project_record
from obey._outcome import Canceled, DeadlineExceeded, OutputLimit, ProcessOutcome
from obey._types import Diagnostic, Event, ProtocolVersion, SessionRef
from obey.errors import ObeyError, error_for


def misuse(name: str) -> ObeyError:
    return ObeyError("stream_misuse", "iteration requires one consumer", operation=name)


class EventState:
    def __init__(
        self,
        name: str,
        expected_camp: str,
        requested: str,
        filters: frozenset[str],
        from_sequence: int,
    ) -> None:
        self.name = name
        self.decoder = Decoder(name, 1)
        self.expected_camp = expected_camp
        self.requested = requested
        self.filters = filters
        self.from_sequence = from_sequence
        self.camp = ""
        self.observed = ""
        self.exhausted = False
        self.error: ObeyError | None = None

    def add(self, data: bytes) -> Event:
        """Decode, project and scope-check one record. Raises the stream's ObeyError."""
        projected: list[Event] = []

        def validate(record: Envelope) -> int:
            event = project_record(record)
            self._validate_scope(record, event)
            projected.append(event)
            return 0

        try:
            self.decoder.add(data, validate)
        except (CoreError, ObeyError) as exc:
            self.error = self.public_error(exc, bytes(data))
            self.exhausted = True
            raise self.error from exc
        event = projected[0]
        self.camp = event.session.camp_id
        if event.observed_session_id:
            self.observed = event.observed_session_id
        return event

    def _validate_scope(self, r: Envelope, event: Event) -> None:
        camp = self.camp
        if camp == "" and full_uuid(self.expected_camp):
            camp = self.expected_camp
        if r.camp_id == "" or camp not in ("", r.camp_id):
            raise ObeyError("scope_mismatch", "observation camp differs from requested scope")
        if self.requested:
            if r.requested_session_id != self.requested:
                raise ObeyError("scope_mismatch", "attach requested session differs")
            if r.type == "event" and (
                r.observed_session_id == "" or r.session_id != r.observed_session_id
            ):
                raise ObeyError(
                    "scope_mismatch",
                    "attach observed identity metadata is missing or inconsistent",
                )
            if self.from_sequence > 0 and r.observed_session_id not in ("", self.requested):
                raise ObeyError(
                    "scope_mismatch",
                    "durable cursor belongs to original session; reset explicitly after redirect",
                    requested_session_id=self.requested,
                    observed_session_id=r.observed_session_id,
                )
        if self.filters:
            if event.session.session_id and event.session.session_id not in self.filters:
                raise ObeyError("scope_mismatch", "observed session is outside explicit filters")
            if event.history is not None:
                for row in event.history.entries:
                    if row.session.session_id not in self.filters:
                        raise ObeyError(
                            "scope_mismatch", "history session is outside explicit filters"
                        )

    def finish(self, read_error: BaseException | None, outcome: ProcessOutcome | None) -> None:
        """Go ``EventStream.finish``. ``outcome`` is None while the child may still run."""
        cause: BaseException | None = read_error
        joined: tuple[BaseException | None, ...] = ()
        if outcome is not None:
            try:
                self.decoder.finish(outcome.exit_code)
                decoded: CoreError | None = None
            except CoreError as exc:
                decoded = exc
            context_only = outcome.exit_code == 0 and outcome.core().context_only
            if decoded is None and (outcome.ok or context_only):
                self.exhausted = True
                return
            # Go joins these errors; the first carries the code, and any context
            # error among them still makes the stream canceled or timed out.
            joined = (decoded, read_error, outcome.cause, outcome.read_error)
            cause = next((c for c in joined if c is not None), None)
            if cause is None:
                cause = OSError(f"exit status {outcome.exit_code}")
        assert cause is not None
        self.error = self.public_error(cause, None, *(c for c in joined if c is not None))
        if outcome is not None:
            self.enrich(outcome)
        self.exhausted = True

    def public_error(
        self, cause: BaseException, raw: bytes | None, *joined: BaseException
    ) -> ObeyError:
        causes = joined or (cause,)
        code = "protocol_error"
        known = next((c for c in causes if isinstance(c, ObeyError)), None)
        protocol = next((c for c in causes if isinstance(c, CoreError)), None)
        if known is not None:
            code = known.code
        if protocol is not None:
            code = protocol.code
        if any(isinstance(c, OutputLimit) for c in causes):
            code = "output_limit"
        elif any(isinstance(c, DeadlineExceeded) for c in causes):
            code = "timeout"
        elif any(isinstance(c, Canceled) for c in causes):
            code = "canceled"
        session = SessionRef(self.camp or self.expected_camp, self.requested)
        fields: dict[str, object] = {
            "operation": self.name,
            "protocol": ProtocolVersion(self.name, 1),
            "requested_session_id": self.requested,
            "observed_session_id": self.observed,
            "raw_record": raw,
        }
        if known is not None:
            fields["requested_session_id"] = known.requested_session_id or self.requested
            if known.observed_session_id:
                fields["observed_session_id"] = known.observed_session_id
        record = protocol.record if protocol is not None else None
        if record is not None:
            if not self.requested and record.session_id:
                session = SessionRef(session.camp_id, record.session_id)
            fields.update(
                raw_record=record.raw,
                daemon_code=record.daemon_code,
                grpc_code=record.grpc_code,
                details=record.details,
                turn_id=record.turn_id,
                target_turn_id=record.target_turn_id,
                call_id=record.call_id,
                decision_indeterminate=record.decision_indeterminate,
                diagnostics=(
                    Diagnostic(
                        record.code,
                        record.message,
                        record.severity,
                        record.daemon_code,
                        record.details,
                    ),
                ),
            )
            if record.requested_session_id:
                fields["requested_session_id"] = record.requested_session_id
            if record.observed_session_id:
                fields["observed_session_id"] = record.observed_session_id
        message = cause.message if isinstance(cause, ObeyError) else str(cause)
        error = error_for(code, message, session=session, **fields)
        error.__cause__ = cause
        return error

    def enrich(self, outcome: ProcessOutcome) -> None:
        """Go ``enrichOutcome``: add the exit status without changing trusted scope."""
        error = self.error
        if error is None or error.exit_code is not None:
            return
        error.exit_code = outcome.exit_code
        error.stderr_tail = outcome.stderr_tail
        if outcome.output_limit and error.code in ("canceled", "timeout"):
            replacement = error_for(
                "output_limit",
                error.message,
                operation=error.operation,
                protocol=error.protocol,
                session=error.session,
                requested_session_id=error.requested_session_id,
                observed_session_id=error.observed_session_id,
                exit_code=error.exit_code,
                stderr_tail=error.stderr_tail,
                raw_record=error.raw_record,
            )
            replacement.__cause__ = error.__cause__
            self.error = replacement
