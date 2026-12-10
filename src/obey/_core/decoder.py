"""Record-stream state machine, ported from internal/protocol/stream.go,
retained.go and run_state.go.

``Decoder.add`` is transactional: a record that fails validation leaves the
accepted scope, flags and diagnostics exactly as they were.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass, field, fields
from typing import Any

from obey._core import _json as j
from obey._core.acceptance import TURN_STATUSES
from obey._core.envelope import ATTACH, CREATE, OBSERVE, RUN, SEND, Envelope, decode_envelope
from obey._core.errors import CoreError, failure
from obey._core.transcript import decode_document, decode_row

DEFAULT_DIAGNOSTIC_BYTES = 64 << 20

_RPC_PAYLOADS = frozenset(
    {
        "local.v1.PingResponse",
        "local.v1.RespondApprovalResponse",
        "local.v1.StopSessionResponse",
        "local.v1.CancelTurnResponse",
        "local.v1.ListRecentActivityResponse",
    }
)
_RPC_EVIDENCE = {
    "obey.daemon.status": "local.v1.PingResponse",
    "obey.session.approve": "local.v1.RespondApprovalResponse",
    "obey.session.stop": "local.v1.StopSessionResponse",
    "obey.turn.cancel": "local.v1.CancelTurnResponse",
}

Validator = Callable[[Envelope], int]


@dataclass(slots=True)
class _RetainedProof:
    attempt: str = ""
    completed: bool = False
    high: int = 0
    last: int = 0
    completion: bool = False
    boundary: bool = False

    def valid(self) -> bool:
        return (
            self.completed
            and self.attempt != ""
            and self.high > 0
            and self.completion
            and self.boundary
        )


def _wrapper(payload: Any, what: str) -> j.Object:
    try:
        return j.document(payload, what)
    except CoreError as exc:
        raise failure("protocol_error", f"invalid {what}") from exc


@dataclass(slots=True)
class Decoder:
    protocol: str
    version: int
    session_id: str = ""
    camp_id: str = ""
    turn_id: str = ""
    idempotency_key: str = ""
    client_ref: str = ""
    require_acceptance: bool = False
    max_diagnostic_bytes: int = 0
    created: bool = False
    content: bool = False
    usage: bool = False
    completion: bool = False
    accepted: bool = False
    terminal: bool = False
    last: Envelope | None = None
    errors: list[Envelope] = field(default_factory=list)
    diagnostic_bytes: int = 0
    _run_approval: bool = False
    _run_unsuccessful: bool = False
    _run_activity: bool = False
    _run_state_completed: bool = False
    _activity_error: bool = False
    _retained: _RetainedProof = field(default_factory=_RetainedProof)
    _payloads: set[str] = field(default_factory=set)

    def add(self, data: bytes, validate: Validator | None = None) -> Envelope:
        """Decode and apply one record; commit only if it and ``validate`` succeed.

        ``validate`` may raise CoreError; it returns extra diagnostic bytes to
        charge against the retention budget.
        """
        candidate = copy.copy(self)
        candidate.errors = list(self.errors)
        candidate._payloads = set(self._payloads)
        candidate._retained = copy.copy(self._retained)
        record = candidate._add(data)
        if validate is not None:
            candidate.retain_diagnostic(validate(record))
        for f in fields(self):
            setattr(self, f.name, getattr(candidate, f.name))
        return record

    def _scope(self, name: str, value: str) -> bool:
        if value == "":
            return True
        current: str = getattr(self, name)
        if current not in ("", value):
            return False
        setattr(self, name, value)
        return True

    def _add(self, data: bytes) -> Envelope:
        r = decode_envelope(data, self.protocol, self.version)
        if self.terminal:
            raise failure("protocol_error", "record after terminal")
        observation = self.protocol in (ATTACH, OBSERVE)
        forwarded_attach = (
            self.protocol == SEND
            and r.type == "event"
            and r.payload_type == "local.v1.AttachSessionResponse"
        )
        if forwarded_attach and (
            not self.accepted
            or r.camp_id != self.camp_id
            or r.requested_session_id != self.session_id
            or r.target_turn_id != self.turn_id
            or r.session_id == ""
            or r.observed_session_id != r.session_id
        ):
            raise failure("protocol_error", "forwarded attach target/observed scope mismatch")
        if not observation and not forwarded_attach:
            for name, value in (
                ("session_id", r.session_id),
                ("camp_id", r.camp_id),
                ("turn_id", r.turn_id),
                ("idempotency_key", r.idempotency_key),
                ("client_ref", r.client_ref),
            ):
                if not self._scope(name, value):
                    raise failure("protocol_error", "contradictory scope")
        legacy = self.protocol == RUN and self.version == 1
        if r.type == "session_created":
            self._session_created(r, legacy)
        elif r.type == "assistant_content":
            if not legacy:
                raise failure("protocol_error", "legacy content in new envelope")
            if not self.created or self.content or r.content is None or r.final is not True:
                raise failure("protocol_error", "invalid final content")
            self.content = True
            self.completion = True
        elif r.type == "usage":
            if (
                not legacy
                or not self.content
                or self.usage
                or None in (r.input_tokens, r.output_tokens, r.cached_tokens, r.latency_ms)
            ):
                raise failure("protocol_error", "invalid usage ordering")
            self.usage = True
        elif r.type == "error":
            self.retain_diagnostic(len(r.raw))
            self.errors.append(r)
        elif r.type == "terminal":
            self._terminal(r, legacy)
        elif r.type == "event":
            if legacy:
                raise failure("protocol_error", "new event in legacy stream")
            self._event(r, observation)
        return r

    def _session_created(self, r: Envelope, legacy: bool) -> None:
        if self.created or r.session_id == "" or r.camp_id == "":
            raise failure("protocol_error", "invalid session creation")
        self.created = True
        if legacy:
            return
        try:
            session = j.obj(j.document(r.payload, "payload"), "session")
            sid, camp = j.string(session, "id"), j.string(session, "campaign_id")
        except CoreError as exc:
            raise failure("protocol_error", "creation payload scope mismatch") from exc
        if (
            r.payload_type != "local.v1.CreateSessionResponse"
            or sid != r.session_id
            or camp != r.camp_id
        ):
            raise failure("protocol_error", "creation payload scope mismatch")

    def _terminal(self, r: Envelope, legacy: bool) -> None:
        high = self._retained.high
        if high not in (0, r.high_water_sequence):
            raise failure("protocol_error", "retained terminal high-water mismatch")
        if (
            not legacy
            and self.protocol not in (ATTACH, OBSERVE)
            and (
                (self.session_id not in ("", r.session_id))
                or (self.camp_id not in ("", r.camp_id))
                or (self.accepted and r.turn_id != self.turn_id)
            )
        ):
            raise failure("protocol_error", "terminal scope missing")
        self.terminal = True
        self.last = r

    def _event(self, r: Envelope, observation: bool) -> None:
        if r.payload_type in _RPC_PAYLOADS:
            self._payloads.add(r.payload_type)
        run2 = self.protocol == RUN and self.version == 2
        if run2 and r.payload_type == "local.v1.GetTurnResponse":
            self._run_state(r)
        if (
            self.protocol == SEND
            and self.accepted
            and r.payload_type
            in ("local.v1.GetTurnResponse", "local.v1.ListSessionTranscriptResponse")
        ):
            self._retained_event(r)
        if (
            observation
            or r.payload_type != "local.v1.SendMessageResponse"
            or self.protocol not in (RUN, SEND)
        ):
            return
        try:
            p = j.document(r.payload, "payload")
            accepted = j.opt_obj(p, "accepted")
            event = j.opt_obj(p, "event")
            if accepted is not None:
                accepted_turn = j.string(accepted, "turn_id")
                status_value = accepted.get("status")
                queue_position = j.number(accepted, "queue_position", j.UINT32)
                deduplicated = j.boolean(accepted, "deduplicated")
            if event is not None:
                event_session = j.string(event, "session_id")
                event_turn = j.string(event, "turn_id")
        except CoreError as exc:
            raise failure("protocol_error", "invalid protobuf wrapper") from exc
        if accepted is not None:
            status = status_value if isinstance(status_value, str) else ""
            if status not in TURN_STATUSES:
                raise failure("protocol_error", "unknown acceptance status")
            if run2:
                if (
                    self.accepted
                    or self._run_activity
                    or deduplicated
                    or status not in ("TURN_QUEUED", "TURN_RUNNING")
                ):
                    raise failure("protocol_error", "invalid fresh owned acceptance")
                if queue_position != 0:
                    raise failure("unexpected_queue", "owned receipt has queued predecessor")
            if accepted_turn == "" or not self._scope("turn_id", accepted_turn):
                raise failure("protocol_error", "receipt identity mismatch")
            self.accepted = True
        if event is not None:
            self._activity(event, event_session, event_turn, run2)

    def _activity(self, event: j.Object, session: str, turn: str, run2: bool) -> None:
        event_type = event.get("type")
        if run2:
            if self.require_acceptance and not self.accepted:
                raise failure("protocol_error", "advertised owned receipt missing before activity")
            self._run_activity = True
            if event_type == "AGENT_APPROVAL_REQUEST":
                self._run_approval = True
            elif event_type == "AGENT_TURN_FINISHED":
                finished = event.get("turn_finished")
                if not isinstance(finished, dict):
                    raise failure("protocol_error", "finished activity lacks valid payload")
                if finished.get("status") != "TURN_COMPLETED":
                    self._run_unsuccessful = True
        if event_type == "AGENT_ERROR":
            self._activity_error = True
        if not self._scope("session_id", session) or not self._scope("turn_id", turn):
            raise failure("protocol_error", "event identity mismatch")
        completion = event.get("completion")
        if event_type == "AGENT_COMPLETION" and completion is not None:
            if (
                session != self.session_id
                or turn == ""
                or turn != self.turn_id
                or not isinstance(completion, dict)
            ):
                raise failure("protocol_error", "completion payload scope/type mismatch")
            if self.completion:
                raise failure("protocol_error", "duplicate completion")
            self.completion = True

    def _turn_payload(self, r: Envelope, message: str, with_number: bool) -> tuple[Any, ...]:
        try:
            turn = j.obj(j.document(r.payload, "payload"), "turn")
            attempt = j.opt_obj(turn, "latest_attempt")
            values = (
                j.string(turn, "id"),
                j.string(turn, "session_id"),
                j.string(turn, "campaign_id"),
                turn.get("status"),
            )
            if attempt is None:
                return (*values, None)
            number = j.integer(attempt, "attempt_number") if with_number else 0
            return (
                *values,
                (
                    j.string(attempt, "id"),
                    j.string(attempt, "turn_id"),
                    attempt.get("state"),
                    number,
                ),
            )
        except CoreError as exc:
            raise failure("protocol_error", message) from exc

    def _run_state(self, r: Envelope) -> None:
        """Fresh owned run v2 never replays, so only the original single
        completed attempt can corroborate its live completion."""
        tid, session, camp, status, attempt = self._turn_payload(
            r, "invalid run completed state", with_number=True
        )
        if tid == "" or tid != self.turn_id or session != self.session_id or camp != self.camp_id:
            raise failure("protocol_error", "run state scope mismatch")
        self._run_state_completed = (
            status == "TURN_COMPLETED"
            and attempt is not None
            and attempt[0] != ""
            and attempt[1] == tid
            and attempt[3] == 1
            and attempt[2] == "TURN_ATTEMPT_COMPLETED"
        )

    def _retained_event(self, r: Envelope) -> None:
        """CLI ``send --wait`` keeps typed authoritative state and raw transcript
        pages; it need not fabricate a live completion for a completed turn."""
        if r.payload_type == "local.v1.GetTurnResponse":
            tid, session, camp, status, attempt = self._turn_payload(
                r, "invalid retained turn state", with_number=False
            )
            if tid != self.turn_id or session != self.session_id or camp != self.camp_id:
                raise failure("protocol_error", "retained state identity mismatch")
            self._retained = _RetainedProof()
            if (
                status == "TURN_COMPLETED"
                and attempt is not None
                and attempt[0] != ""
                and attempt[1] == self.turn_id
                and attempt[2] == "TURN_ATTEMPT_COMPLETED"
            ):
                self._retained = _RetainedProof(completed=True, attempt=attempt[0])
            return
        proof = self._retained
        high = r.high_water_sequence
        if not proof.completed or high is None or high == 0:
            return
        if proof.high not in (0, high):
            raise failure("protocol_error", "retained high-water changed")
        proof.high = high
        try:
            page = decode_document(r.payload)
        except CoreError as exc:
            raise failure("protocol_error", "invalid retained transcript page") from exc
        for raw in page.entries:
            try:
                row = decode_row(raw)
            except CoreError as exc:
                raise failure("protocol_error", "invalid retained transcript entry") from exc
            if (
                row.id == ""
                or row.camp_id != self.camp_id
                or row.session_id != self.session_id
                or row.turn_id != self.turn_id
                or row.attempt_id != proof.attempt
            ):
                raise failure("protocol_error", "retained entry scope/attempt mismatch")
            if row.sequence == 0 or row.sequence <= proof.last:
                raise failure("protocol_error", "retained sequence did not advance")
            proof.last = row.sequence
            if row.sequence > high:
                continue
            if row.sequence == high:
                proof.boundary = True
            if row.kind == "completion" and row.activity_type == "AGENT_COMPLETION":
                proof.completion = True

    def finish(self, exit_code: int) -> None:
        """Check the completed stream against the child's exit code.

        Raises CoreError with the stable code for every inconsistency, or the
        CLI's own error record when the invocation failed.
        """
        if not self.terminal or self.last is None:
            if self.protocol in (ATTACH, OBSERVE):
                raise failure("incomplete_stream", "open observation ended unexpectedly")
            if self.protocol == CREATE:
                raise failure("indeterminate_creation", "creation terminal missing")
            if self.protocol == SEND:
                raise failure("indeterminate_acceptance", "send terminal/receipt missing")
            raise failure("protocol_error", "terminal missing")
        last = self.last
        if last.status == "completed":
            self._finish_completed(last, exit_code)
            return
        if exit_code == 0:
            raise failure("protocol_error", "failed terminal with zero exit")
        for e in self.errors:
            if e.severity != "warning":
                raise CoreError(e.code, e.message, record=e)
        if last.status == "canceled":
            raise failure("canceled", "observation detached")
        raise failure("daemon_error", "failed invocation")

    def _finish_completed(self, last: Envelope, exit_code: int) -> None:
        run = self.protocol == RUN
        if not (run and self.version == 1):
            if run:
                if last.cleanup == "not_owned":
                    raise failure("protocol_error", "owned run cleanup missing")
            elif last.cleanup != "not_owned":
                raise failure("protocol_error", "persistent/control cleanup ownership mismatch")
        if exit_code != 0:
            raise failure("protocol_error", "completed terminal with nonzero exit")
        for e in self.errors:
            if e.severity == "warning" or (run and self.version == 1 and e.code == "stop_session"):
                continue
            raise failure("protocol_error", "completed terminal contradicts error")
        if run:
            self._finish_run(last)
        elif self.protocol == CREATE:
            if not self.created or last.outcome != "session_created":
                raise failure("protocol_error", "creation evidence missing")
        elif self.protocol == SEND:
            if not self.accepted:
                raise failure("indeterminate_acceptance", "typed receipt missing")
            if last.outcome == "turn_completed":
                if not self.completion and not self._retained.valid():
                    raise failure(
                        "protocol_error",
                        "matching completion or retained latest-attempt proof missing",
                    )
            elif last.outcome != "accepted":
                raise failure("protocol_error", "invalid send outcome")
        elif self.protocol in _RPC_EVIDENCE:
            if (
                last.outcome != "rpc_completed"
                or _RPC_EVIDENCE[self.protocol] not in self._payloads
            ):
                raise failure("protocol_error", "RPC evidence missing")
        elif self.protocol == OBSERVE:
            if (
                last.outcome != "observed"
                or "local.v1.ListRecentActivityResponse" not in self._payloads
            ):
                raise failure("protocol_error", "finite observation evidence missing")
        else:
            raise failure("protocol_error", "unexpected successful open stream terminal")

    def _finish_run(self, last: Envelope) -> None:
        v2 = self.version == 2
        if v2 and self._run_approval:
            raise failure("approval_required", "owned run cannot answer approval requests")
        if v2 and self._run_unsuccessful:
            raise failure("daemon_error", "owned turn finished without completion")
        if self._activity_error:
            raise failure("daemon_error", "run completion contradicts an error activity")
        missing_v1 = self.version == 1 and not self.usage
        missing_v2 = v2 and (
            self.turn_id == ""
            or last.outcome != "turn_completed"
            or not self._run_state_completed
            or (self.require_acceptance and not self.accepted)
        )
        if not self.created or not self.completion or missing_v1 or missing_v2:
            raise failure("protocol_error", "run completion evidence missing")

    def retain_diagnostic(self, size: int) -> None:
        limit = self.max_diagnostic_bytes or DEFAULT_DIAGNOSTIC_BYTES
        if size < 0 or size > limit - self.diagnostic_bytes:
            raise failure("output_limit", "diagnostic retention limit exceeded")
        self.diagnostic_bytes += size
