"""One-shot run result assembly, ported from pkg/obey/result.go.

The transport feeds raw records to ``ResultBuilder.add`` and, once the child
has exited, calls ``finish`` with an ``Outcome`` describing how it ended.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from obey._core.decoder import Decoder
from obey._core.durations import milliseconds
from obey._core.envelope import Envelope
from obey._core.errors import CoreError
from obey._core.project import project_record
from obey._types import (
    DEFAULT_BYTES,
    CleanupDisposition,
    Diagnostic,
    Event,
    ProtocolVersion,
    Result,
    SessionRef,
    cleanup_disposition,
)
from obey.errors import ObeyError, error_for


@dataclass(frozen=True, slots=True)
class Outcome:
    """How the child process ended, as seen by the transport.

    ``timed_out`` and ``canceled`` record a caller deadline or cancellation.
    ``output_limit`` records a transport size limit. ``failure`` is any other
    transport failure (a read error, for example); it is never superseded by a
    successful terminal record.
    """

    exit_code: int
    stderr_tail: str = ""
    timed_out: bool = False
    canceled: bool = False
    output_limit: bool = False
    failure: BaseException | None = None

    @property
    def clean(self) -> bool:
        return not (self.timed_out or self.canceled or self.output_limit or self.failure)

    @property
    def context_only(self) -> bool:
        """Only cancellation or a deadline, which a definitive completion may supersede."""
        return (self.timed_out or self.canceled) and not self.output_limit and self.failure is None


class ResultBuilder:
    def __init__(self, protocol: str, version: int, max_bytes: int = 0) -> None:
        self.decoder = Decoder(protocol, version)
        self.max_bytes = max_bytes or DEFAULT_BYTES
        self.event: Event | None = None
        self._failed_raw: bytes | None = None
        self._result = Result(
            protocol=ProtocolVersion(protocol, version), cleanup=CleanupDisposition.UNKNOWN
        )

    @property
    def result(self) -> Result:
        return self._result

    @property
    def failed_raw(self) -> bytes | None:
        """The raw bytes of the record that failed ``add``, if one did."""
        return self._failed_raw

    def retain_cleanup(self, cleanup: str) -> None:
        """Keep a matching cleanup confirmation seen after a protocol failure."""
        self._result = replace(self._result, cleanup=cleanup_disposition(cleanup))

    def add(self, data: bytes) -> Envelope:
        """Apply one record. Raises CoreError; the builder stays usable for ``finish``."""
        projected: list[Event] = []

        def validate(record: Envelope) -> int:
            if record.type == "usage" and record.latency_ms is not None:
                milliseconds(record.latency_ms, "usage latency")
            event = project_record(record)
            projected.append(event)
            if record.type == "event" and event.diagnostic is not None:
                return len(record.raw)
            return 0

        try:
            r = self.decoder.add(data, validate)
        except CoreError:
            self._failed_raw = bytes(data)
            raise
        event = projected[0]
        self.event = event
        d = self.decoder
        result = replace(
            self._result, session=SessionRef(d.camp_id, d.session_id), turn_id=d.turn_id
        )
        self._result = result
        if r.type == "assistant_content" and r.content is not None:
            self._check_size(r.content)
            result = replace(result, text=r.content)
        elif r.type == "usage":
            usage = result.usage
            result = replace(
                result,
                usage=replace(
                    usage,
                    input_tokens=usage.input_tokens if r.input_tokens is None else r.input_tokens,
                    output_tokens=usage.output_tokens
                    if r.output_tokens is None
                    else r.output_tokens,
                    cached_tokens=usage.cached_tokens
                    if r.cached_tokens is None
                    else r.cached_tokens,
                    latency=usage.latency
                    if r.latency_ms is None
                    else milliseconds(r.latency_ms, "usage latency"),
                ),
                pool_member=r.pool_member,
                node=r.node,
            )
        elif r.type == "event":
            if event.completion is not None:
                self._check_size(event.completion.text)
                result = replace(
                    result,
                    text=event.completion.text,
                    usage=event.completion.usage,
                    pool_member=event.completion.pool_member,
                    node=event.completion.node,
                )
            if event.diagnostic is not None:
                result = replace(result, diagnostics=(*result.diagnostics, event.diagnostic))
        elif r.type == "error":
            severity = r.severity or ("warning" if r.code == "stop_session" else "error")
            diagnostic = Diagnostic(r.code, r.message, severity, r.daemon_code, r.details)
            result = replace(result, diagnostics=(*result.diagnostics, diagnostic))
        elif r.type == "terminal":
            result = replace(result, cleanup=self._cleanup(r, result))
        self._result = result
        return r

    def _check_size(self, text: str) -> None:
        # Decoding already replaced lone surrogates; surrogatepass only guards direct callers.
        if len(text.encode("utf-8", "surrogatepass")) > self.max_bytes:
            raise CoreError("output_limit", "result text exceeds the result byte limit")

    def _cleanup(self, r: Envelope, result: Result) -> CleanupDisposition | str:
        if r.cleanup != "":
            return cleanup_disposition(r.cleanup)
        if self.decoder.created and r.session_id == self.decoder.session_id:
            if any(d.code == "stop_session" for d in result.diagnostics):
                return CleanupDisposition.STOP_FAILED
            return CleanupDisposition.STOPPED
        return result.cleanup

    def finish(
        self, outcome: Outcome, parse_error: CoreError | None = None
    ) -> tuple[Result, ObeyError | None]:
        """Validate the finished stream. Returns the result and the error, if any.

        The result is returned in both cases; on error it carries whatever
        session identity and output were established (the partial result).
        """
        err: CoreError | None = parse_error
        if err is None:
            try:
                self.decoder.finish(outcome.exit_code)
            except CoreError as exc:
                err = exc
        result = self._result
        if err is None and (outcome.clean or (outcome.exit_code == 0 and outcome.context_only)):
            return result, None
        code = err.code if err is not None else "protocol_error"
        if code == "canceled" and outcome.timed_out:
            code = "timeout"
        if parse_error is None and not self.decoder.terminal:
            if outcome.timed_out:
                code = "timeout"
            elif outcome.canceled:
                code = "canceled"
        if outcome.output_limit:
            code = "output_limit"
        d = self.decoder
        record = err.record if err is not None else None
        fields: dict[str, object] = {
            "operation": d.protocol,
            "protocol": result.protocol,
            "session": result.session,
            "turn_id": result.turn_id,
            "idempotency_key": d.idempotency_key,
            "client_ref": d.client_ref,
            "exit_code": outcome.exit_code,
            "stderr_tail": outcome.stderr_tail,
            "diagnostics": result.diagnostics,
            "partial": result,
        }
        if record is not None:
            fields.update(
                raw_record=record.raw,
                requested_session_id=record.requested_session_id,
                observed_session_id=record.observed_session_id,
                target_turn_id=record.target_turn_id,
                call_id=record.call_id,
                decision_indeterminate=record.decision_indeterminate,
                daemon_code=record.daemon_code,
                grpc_code=record.grpc_code,
                details=record.details,
                acceptance_indeterminate=record.acceptance_indeterminate,
            )
            if record.idempotency_key:
                fields["idempotency_key"] = record.idempotency_key
            if record.client_ref:
                fields["client_ref"] = record.client_ref
        if self._failed_raw is not None:
            fields["raw_record"] = self._failed_raw
        if code == "indeterminate_acceptance":
            fields["acceptance_indeterminate"] = True
        message = str(err) if err is not None else _outcome_message(outcome)
        error = error_for(code, message, **fields)
        error.__cause__ = err if err is not None else outcome.failure
        return result, error


def _outcome_message(outcome: Outcome) -> str:
    if outcome.output_limit:
        return "process output limit exceeded"
    if outcome.failure is not None:
        return str(outcome.failure)
    if outcome.timed_out:
        return "caller deadline exceeded"
    if outcome.canceled:
        return "caller canceled"
    return "invocation failed"
