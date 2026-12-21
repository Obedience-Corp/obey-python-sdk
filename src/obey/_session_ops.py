"""Session, turn and control operations written once for both transports, ported
from pkg/obey (session.go, send.go, turn.go, wait.go, history.go, observe.go,
controls.go) in the Go SDK. Like ``obey._ops``, each operation is a generator
of effects that the sync and async clients drive.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from obey._core import _json as j
from obey._core import session as core
from obey._core.acceptance import decode_acceptance, receipt_identity
from obey._core.argv import (
    check_min_context,
    encode_config,
    go_blank,
    go_trim_space,
    merge_session,
)
from obey._core.decoder import Decoder
from obey._core.envelope import CREATE, SEND, Envelope, decode_envelope
from obey._core.errors import CoreError
from obey._core.project import pending_approval_projection, timer_projection
from obey._core.read_error import decode_read_error
from obey._core.transcript import decode_transcript_page
from obey._core.turn import completed_attempt, decode_turn_state, served_by, wait_step
from obey._errors_util import copy_error, failed, scoped, validated
from obey._files import InvalidInput, validate_send_files
from obey._ops import (
    UNARY_TIMEOUT,
    ClientCore,
    Finish,
    Op,
    Open,
    Poll,
    Rearm,
    merge_options,
)
from obey._outcome import ProcessOutcome, Signal
from obey._types import (
    Acceptance,
    Approval,
    ApprovalDecision,
    AttachOptions,
    CancelResult,
    Diagnostic,
    ObserveOptions,
    ProtocolVersion,
    Result,
    SendOptions,
    SessionOptions,
    SessionRef,
    Timer,
    TranscriptOptions,
    TranscriptPage,
    TurnRef,
    TurnState,
    TurnStatus,
)
from obey.errors import ObeyError, error_for

APPROVE = "obey.session.approve"
CANCEL = "obey.turn.cancel"
STOP = "obey.session.stop"
ATTACH = "obey.session.attach"
OBSERVE = "obey.observe"
TIMERS = "obey.session.timers"
TURN_POLL_INTERVAL = 0.25
_DEFINITE_SEND = frozenset(
    (
        "invalid_input",
        "invalid_options",
        "unsupported_protocol",
        "unsupported_capability",
        "daemon_unavailable",
        "daemon_error",
        "not_found",
        "scope_mismatch",
        "undelivered_note",
    )
)
_KNOWN_SEND = _DEFINITE_SEND | {
    "protocol_error",
    "incomplete_stream",
    "timeout",
    "canceled",
    "command_error",
    "output_limit",
    "indeterminate_acceptance",
}
_DEFINITE_APPROVAL = frozenset(
    (
        "approval_expired",
        "approval_resolved",
        "stale_call",
        "scope_mismatch",
        "not_found",
        "unsupported_capability",
        "invalid_input",
    )
)


@dataclass(frozen=True, slots=True)
class StreamSpec:
    """A checked ``attach`` or ``observe`` call, ready to spawn."""

    args: tuple[str, ...]
    name: str
    camp: str
    requested: str
    filters: frozenset[str]
    from_sequence: int


def _ref(session: SessionRef) -> TurnRef:
    return TurnRef(session.camp_id, session.session_id, "")


def _core_error(error: CoreError, operation: str, ref: TurnRef, raw: bytes | None) -> ObeyError:
    out = error_for(error.code, error.message or str(error), operation=operation, raw_record=raw)
    out.__cause__ = error
    return scoped(out, ref)


class SessionOps:
    def __init__(self, core_ops: ClientCore) -> None:
        self.c = core_ops

    # Shared reads

    def require_features(self, deadline: float | None, *names: str) -> Op[None]:
        status = yield from self.c.status(deadline)
        for name in names:
            if not status.features.get(name, False):
                raise ObeyError(
                    "unsupported_capability",
                    f"daemon does not advertise {name}",
                    operation="preflight",
                )

    def control_preflight(
        self, key: str, name: str, ref: TurnRef, deadline: float | None, *features: str
    ) -> Op[None]:
        try:
            yield from self.c.require_protocol(key, name, 1, deadline)
            yield from self.require_features(deadline, *features)
        except ObeyError as exc:
            raise scoped(exc, ref) from exc.__cause__

    def read_json(
        self, args: Sequence[str], operation: str, ref: TurnRef, deadline: float | None
    ) -> Op[bytes]:
        """Go ``readJSON``: a finite read with typed machine read errors."""
        try:
            yield from self.c.require_protocol(
                "machine_read_errors", "obey.machine.error", 1, deadline
            )
            full = [*args, "--campaign", ref.camp_id, "--json", "--errors-json"]
            data, out = yield from self.c.finite_document(full, None, operation, deadline)
        except ObeyError as exc:
            raise scoped(exc, ref) from exc.__cause__
        try:
            value = j.loads(data)
            schema = "" if value is None else j.string(j.document(value, "document"), "schema")
        except CoreError as exc:
            raise failed(
                "protocol_error",
                operation,
                str(exc),
                ref,
                exit_code=out.exit_code,
                stderr_tail=out.stderr_tail,
            ) from exc
        if schema == "obey.machine.error":
            return self._read_error(data, out, operation, ref)
        if out.exit_code != 0:
            raise scoped(self.c.outcome_error(operation, out), ref)
        return data

    def _read_error(self, data: bytes, out: ProcessOutcome, operation: str, ref: TurnRef) -> bytes:
        try:
            doc = decode_read_error(data, operation)
        except CoreError as exc:
            raise failed("protocol_error", operation, str(exc), ref) from exc
        if out.exit_code == 0:
            raise failed(
                "protocol_error", operation, "read error document with successful process", ref
            )
        code = doc.code
        if (
            doc.camp_id != ref.camp_id
            or doc.session_id not in ("", ref.session_id)
            or doc.turn_id not in ("", ref.turn_id)
        ):
            code = "scope_mismatch"
        if code in ("unsupported_capability", "daemon_unavailable"):
            self.c.invalidate_capabilities()
        raise scoped(
            error_for(
                code,
                doc.message,
                operation=operation,
                protocol=ProtocolVersion(doc.schema, doc.version),
                exit_code=out.exit_code,
                stderr_tail=out.stderr_tail,
                daemon_code=doc.daemon_code,
                grpc_code=doc.grpc_code,
                details=doc.details,
                raw_record=bytes(data),
                diagnostics=(
                    Diagnostic(doc.code, doc.message, "error", doc.daemon_code, doc.details),
                ),
            ),
            ref,
        )

    # Sessions

    def open_session(self, ref: SessionRef, deadline: float | None) -> Op[SessionRef]:
        self.c.check_open()
        tref = _ref(ref)
        problem = core.session_ref_problem(ref)
        if problem:
            raise failed("invalid_input", "session.open", problem, tref)
        data = yield from self.read_json(
            ["session", "info", "id:" + ref.session_id], "session.info", tref, deadline
        )
        try:
            found = core.session_info(data)
        except CoreError as exc:
            raise failed("protocol_error", "session.open", str(exc), tref) from exc
        if found != ref:
            raise failed(
                "scope_mismatch",
                "session.open",
                "returned session scope differs from requested identity",
                tref,
                raw_record=bytes(data),
            )
        return ref

    def create_session(
        self, options: SessionOptions | None, deadline: float | None
    ) -> Op[SessionRef]:
        self.c.check_open()
        merged = merge_session(self.c.defaults, options or SessionOptions())
        opts = replace(self.c.defaults, **merged)
        if (options is None or options.camp == "") and self.c.camp:
            opts = replace(opts, camp=self.c.camp)
        ref = TurnRef(opts.camp, "", "")
        if go_blank(opts.camp) or go_blank(opts.provider) or go_blank(opts.model):
            raise failed(
                "invalid_input", "session.create", "explicit camp/provider/model required", ref
            )
        try:
            config = encode_config(opts.config)
        except ValueError as exc:
            raise failed("invalid_input", "session.create", str(exc), ref) from exc
        check_min_context(opts.min_context, "session.create")
        try:
            yield from self.c.require_protocol("session_create", CREATE, 1, deadline)
            if opts.timer_owner:
                yield from self.c.require_protocol(
                    "session_timers", "obey.session.timers", 1, deadline
                )
            if opts.timer_prompts_to_client:
                yield from self.c.require_protocol(
                    "session_timers", "obey.session.timers", 2, deadline
                )
            if opts.min_context > 0:
                yield from self.c.require_protocol(
                    "session_min_context", "obey.session.min_context", 1, deadline
                )
        except ObeyError as exc:
            raise scoped(exc, ref) from exc.__cause__
        args = ["session", "create", "--campaign", opts.camp, "--provider", opts.provider]
        args += ["--model", opts.model, "--json", "--protocol-version", "1"]
        for flag, value in (
            ("--workdir", opts.working_directory),
            ("--agent", opts.agent),
            ("--agent-profile", opts.agent_profile),
            ("--timer-owner", opts.timer_owner),
            ("--mode", opts.mode),
            ("--reasoning-effort", opts.reasoning_effort),
            ("--festival", opts.festival_id),
            ("--task", opts.task_id),
        ):
            if value:
                args += [flag, value]
        if opts.timer_prompts_to_client:
            args.append("--timer-prompts-to-client")
        if opts.min_context > 0:
            args += ["--min-context", str(opts.min_context)]
        if opts.config is not None:
            args += ["--config", config]
        records = yield from self.c.machine_document(
            args, None, "session.create", CREATE, ref=ref, deadline=deadline
        )
        for record in records:
            if record.type == "session_created":
                return SessionRef(record.camp_id, record.session_id)
        raise failed(
            "indeterminate_creation", "session.create", "creation succeeded without identity", ref
        )

    # Send

    def send(
        self, session: SessionRef, prompt: str, options: SendOptions, deadline: float | None
    ) -> Op[tuple[TurnRef, Acceptance]]:
        self.c.check_open()
        opts, problem = core.prepare_send(options)
        ref = TurnRef(
            session.camp_id, session.session_id, "", opts.idempotency_key, opts.client_ref
        )
        problem = problem or core.session_ref_problem(session)
        data = b""
        if not problem:
            if not isinstance(prompt, str) or go_blank(prompt):
                problem = "prompt is required"
            else:
                try:
                    data = prompt.encode("utf-8")
                    validate_send_files(data, opts.files, self.c.cwd)
                except UnicodeEncodeError:
                    problem = "prompt is not valid text"
                except InvalidInput as exc:
                    problem = str(exc)
        if problem:
            raise failed("invalid_input", "session.send", problem, ref)
        features = ["chat_surfaces", "durable_turns", "send_acceptance"]
        if opts.model:
            features.append("per_turn_model")
        try:
            yield from self.c.require_protocol("session_send", SEND, 1, deadline)
            yield from self.require_features(deadline, *features)
        except ObeyError as exc:
            raise scoped(exc, ref) from exc.__cause__
        records, call_error = yield from self.c.machine_call(
            core.send_args(session, opts), data, "session.send", SEND, ref=ref, deadline=deadline
        )
        receipt: Acceptance | None = None
        for record in records:
            if record.type != "event" or record.payload_type != "local.v1.SendMessageResponse":
                continue
            identity = receipt_identity(
                record, session.camp_id, session.session_id, ref.idempotency_key, ref.client_ref
            )
            if not identity:
                continue
            ref = replace(ref, turn_id=identity)
            try:
                parsed = decode_acceptance(record.payload)
                if record.turn_id != identity:
                    raise CoreError("protocol_error", "receipt envelope turn scope missing")
            except CoreError as exc:
                if call_error is None:
                    call_error = error_for(
                        "protocol_error", str(exc), operation="session.send", raw_record=record.raw
                    )
                continue
            position = parsed.queue_position
            if parsed.status == TurnStatus.QUEUED:
                position = position if position is not None else 0
            else:
                position = None
            receipt = Acceptance(
                ref=ref,
                status=TurnStatus(parsed.status)
                if parsed.status in core.KNOWN_TURN_STATUSES
                else parsed.status,
                queue_position=position,
                deduplicated=parsed.deduplicated,
                raw=parsed.raw,
            )
        if call_error is None and (
            receipt is None or not records or records[-1].outcome != "accepted"
        ):
            call_error = ObeyError(
                "indeterminate_acceptance",
                "acceptance-only result missing",
                operation="session.send",
            )
        if call_error is not None:
            raise self._send_failure(ref, call_error)
        assert receipt is not None
        return ref, receipt

    def _send_failure(self, ref: TurnRef, cause: ObeyError) -> ObeyError:
        """Go ``sendFailure``: decide whether the daemon may have accepted the turn."""
        if not ref.turn_id and cause.turn_id:
            ref = replace(ref, turn_id=cause.turn_id)
        error = scoped(cause, ref)
        if not ref.turn_id and error.raw_record:
            try:
                record = decode_envelope(error.raw_record, SEND, 1)
                identity = receipt_identity(
                    record, ref.camp_id, ref.session_id, ref.idempotency_key, ref.client_ref
                )
                ref = replace(ref, turn_id=identity)
            except CoreError:
                pass
        error.turn_id = ref.turn_id or None
        trusted = validated(error)
        if trusted:
            trusted = self._trusted_send_record(error, ref)
        definite = error.exit_code is None and (
            error.operation == "start" or error.code == "closed_client"
        )
        if trusted and error.code in _DEFINITE_SEND:
            definite = True
        if ref.turn_id or error.acceptance_indeterminate:
            definite = False
        if not definite:
            original = error.code
            code = original
            # Unknown validated CLI codes stay as given; uncertainty is explicit. A wire
            # or transport failure cannot impersonate a same-named pre-submission error.
            if not trusted or original in _KNOWN_SEND:
                code = "indeterminate_acceptance"
            diagnostics = error.diagnostics
            if original != code:
                diagnostics = (
                    *diagnostics,
                    Diagnostic(original, str(cause), "error", None, error.raw_record),
                )
            error = copy_error(
                error, code=code, acceptance_indeterminate=True, diagnostics=diagnostics
            )
        return error

    @staticmethod
    def _trusted_send_record(error: ObeyError, ref: TurnRef) -> bool:
        if error.raw_record is None:
            return False
        try:
            record = decode_envelope(error.raw_record, SEND, 1)
        except CoreError:
            return False
        return (
            record.type == "error"
            and record.code == error.code
            and record.camp_id == ref.camp_id
            and record.session_id == ref.session_id
            and record.idempotency_key in ("", ref.idempotency_key)
            and record.client_ref in ("", ref.client_ref)
        )

    # Turns

    def open_turn(self, ref: TurnRef, deadline: float | None) -> Op[TurnRef]:
        self.c.check_open()
        problem = core.turn_ref_problem(ref)
        if problem:
            raise failed("invalid_input", "turn.open", problem, ref)
        yield from self.state(ref, deadline)
        return ref

    def state(self, ref: TurnRef, deadline: float | None) -> Op[TurnState]:
        data = yield from self.read_json(["turn", "show", ref.turn_id], "turn.show", ref, deadline)
        try:
            return decode_turn_state(data, ref)
        except CoreError as exc:
            raw = bytes(data) if exc.code == "scope_mismatch" else None
            raise _core_error(exc, "turn.show", ref, raw) from exc

    # Wait

    def wait(self, ref: TurnRef, deadline: float | None) -> Op[Result]:
        """Go ``Turn.Wait``. The error's ``partial`` is the result built so far."""
        self.c.check_open()
        result = core.WaitResult(ref)
        try:
            problem = core.turn_ref_problem(ref)
            if problem:
                raise failed("invalid_input", "turn.wait", problem, ref)
            done = yield from self._resolve(ref, result, deadline)
            if not done:
                yield from self._watch(ref, result, deadline)
        except ObeyError as exc:
            exc = scoped(exc, ref)
            exc.partial = result.freeze()
            raise exc from exc.__cause__
        return result.freeze()

    def _resolve(self, ref: TurnRef, result: core.WaitResult, deadline: float | None) -> Op[bool]:
        """Go ``resolveWait``: True once the turn reached a final answer or error."""
        state = yield from self.state(ref, deadline)
        result.usage = state.usage
        result.pool_member, result.node = served_by(state)
        try:
            step = wait_step(state)
        except CoreError as exc:
            raise self._with_state(_core_error(exc, "turn.wait", ref, None), state) from exc
        if step == "watch":
            return False
        try:
            yield from self._retained(ref, state, result, deadline)
        except ObeyError as exc:
            raise self._with_state(exc, state) from exc.__cause__
        return True

    @staticmethod
    def _with_state(error: ObeyError, state: TurnState) -> ObeyError:
        if not error.raw_record:
            error.raw_record = state.raw
        if state.error_code or state.error_message:
            error.diagnostics = (
                *error.diagnostics,
                Diagnostic(state.error_code, state.error_message, "error"),
            )
        return error

    def _attempt(self, state: TurnState, ref: TurnRef) -> str:
        try:
            return completed_attempt(state)
        except CoreError as exc:
            raise _core_error(exc, "turn.wait", ref, None) from exc

    def _retained(
        self, ref: TurnRef, state: TurnState, result: core.WaitResult, deadline: float | None
    ) -> Op[None]:
        """Go ``retainedResult``: the completion text of the latest successful attempt."""
        attempt = self._attempt(state, ref)
        session = ref.session
        cut = yield from self.transcript(session, TranscriptOptions(page_size=1), True, deadline)
        if len(cut.entries) != 1 or cut.entries[0].sequence == 0:
            raise failed(
                "result_unavailable",
                "turn.wait",
                "completed target transcript is not retained",
                ref,
            )
        high = cut.entries[0].sequence
        result.high_water_sequence = high
        result.output_source = core.RETAINED_SOURCE
        result.output_fidelity = core.RETAINED_FIDELITY
        previous = 0
        cursor = ""
        reached = found = False
        while True:
            page = yield from self.transcript(
                session, TranscriptOptions(page_size=500, cursor=cursor), False, deadline
            )
            for entry in page.entries:
                if entry.sequence == 0 or entry.sequence <= previous:
                    raise failed(
                        "protocol_error",
                        "turn.wait",
                        "retained transcript sequence did not advance",
                        ref,
                    )
                previous = entry.sequence
                if entry.sequence > high:
                    break
                if entry.sequence == high:
                    reached = True
                if (
                    entry.turn_id == ref.turn_id
                    and entry.attempt_id == attempt
                    and entry.kind == "completion"
                    and entry.activity_type == "AGENT_COMPLETION"
                ):
                    if len(entry.content.encode()) > self.c.limits.max_result_bytes:
                        raise failed(
                            "output_limit",
                            "turn.wait",
                            "retained final content exceeds configured limit",
                            ref,
                        )
                    result.text = entry.content
                    found = True
            if reached or previous > high or not page.has_more:
                break
            if not page.entries or not page.next_cursor or page.next_cursor == cursor:
                raise failed(
                    "protocol_error", "turn.wait", "retained transcript cursor did not advance", ref
                )
            cursor = page.next_cursor
        if not reached:
            raise failed(
                "result_unavailable", "turn.wait", "captured transcript boundary disappeared", ref
            )
        if not found:
            raise failed(
                "result_unavailable",
                "turn.wait",
                "latest successful attempt completion is not retained",
                ref,
            )
        latest = yield from self.state(ref, deadline)
        if latest.status != TurnStatus.COMPLETED or self._attempt(latest, ref) != attempt:
            raise failed(
                "result_unavailable",
                "turn.wait",
                "target latest attempt changed while reading retained result",
                ref,
            )
        result.usage = latest.usage

    def _watch(self, ref: TurnRef, result: core.WaitResult, deadline: float | None) -> Op[None]:
        """Go ``watchWait``: attach until the turn ends, rereading state on each signal."""
        yield from self.c.require_protocol("session_attach", ATTACH, 1, deadline)
        args = (
            *("session", "attach", "id:" + ref.session_id, "--campaign", ref.camp_id),
            *("--json", "--protocol-version", "1", "--backfill-limit", "500"),
        )
        establish = time.monotonic() + UNARY_TIMEOUT
        handle = yield Open(args, establish if deadline is None else min(deadline, establish))
        try:
            yield from self._watch_loop(handle, ref, result, deadline)
        except ObeyError as exc:
            out = yield Finish(handle)
            if out.output_limit:
                exc.exit_code = out.exit_code
                exc.stderr_tail = out.stderr_tail
            raise
        out = yield Finish(handle)
        if out.output_limit:
            raise self.c.outcome_error("turn.wait", out)

    def _watch_loop(
        self, handle: Any, ref: TurnRef, result: core.WaitResult, deadline: float | None
    ) -> Op[None]:
        decoder = _AttachDecoder()
        next_tick = time.monotonic() + TURN_POLL_INTERVAL
        while True:
            item = yield Poll(handle, max(0.0, next_tick - time.monotonic()))
            if time.monotonic() >= next_tick or item is Signal.TICK:
                next_tick = time.monotonic() + TURN_POLL_INTERVAL
                if (yield from self._resolve(ref, result, deadline)):
                    return
                if item is Signal.TICK:
                    continue
            if item is Signal.STOPPED:
                out = yield Finish(handle)
                # A read failure, unlike the caller's deadline or cancellation, still
                # rereads the turn first, as Go's pump reports it as a record error.
                if (
                    out.output_limit
                    and not (out.timed_out or out.canceled)
                    and (yield from self._resolve(ref, result, deadline))
                ):
                    return
                raise self.c.outcome_error("turn.wait", out)
            if item is Signal.EOF:
                if (yield from self._resolve(ref, result, deadline)):
                    return
                raise failed(
                    "incomplete_stream", "turn.wait", "attach ended before target completed", ref
                )
            try:
                record = decoder.add(item)
            except CoreError as exc:
                raise failed(
                    "protocol_error", "turn.wait", str(exc), ref, raw_record=bytes(item)
                ) from exc
            if record.type in ("terminal", "error") and (
                yield from self._resolve(ref, result, deadline)
            ):
                return
            try:
                marker = core.wait_observation(record, ref, result)
            except CoreError as exc:
                if exc.record is not None:
                    r = exc.record
                    raise failed(
                        r.code,
                        "turn.wait",
                        r.message,
                        ref,
                        raw_record=r.raw,
                        daemon_code=r.daemon_code,
                        grpc_code=r.grpc_code,
                    ) from exc
                raise _core_error(exc, "turn.wait", ref, None) from exc
            if marker:
                yield Rearm(handle, deadline)
                if (yield from self._resolve(ref, result, deadline)):
                    return

    # History

    def transcript(
        self,
        session: SessionRef,
        options: TranscriptOptions,
        newest: bool,
        deadline: float | None,
    ) -> Op[TranscriptPage]:
        ref = _ref(session)
        problem = core.session_ref_problem(session)
        if problem:
            raise failed("invalid_input", "session.transcript", problem, ref)
        if "\x00" in options.cursor:
            raise failed("invalid_input", "session.transcript", "cursor contains NUL", ref)
        args = ["session", "transcript", "id:" + session.session_id]
        if options.page_size:
            args += ["--limit", str(options.page_size)]
        if options.cursor:
            args += ["--cursor", options.cursor]
        if newest:
            args.append("--newest-first")
        data = yield from self.read_json(args, "session.transcript", ref, deadline)
        try:
            return decode_transcript_page(data, session)
        except CoreError as exc:
            raise _core_error(exc, "session.transcript", ref, None) from exc

    # Approvals and controls

    def pending_approvals(self, session: SessionRef, deadline: float | None) -> Op[list[Approval]]:
        ref = _ref(session)
        self.c.check_open()
        problem = core.session_ref_problem(session)
        if problem:
            raise failed("invalid_input", "session.approvals", problem, ref)
        data = yield from self.read_json(
            ["session", "approvals", "--session", session.session_id],
            "session.approvals",
            ref,
            deadline,
        )
        out: list[Approval] = []
        seen: set[str] = set()
        try:
            items = core.approvals_list(data)
            for raw in items:
                if core.approval_scope(raw) != session:
                    raise failed(
                        "scope_mismatch",
                        "session.approvals",
                        "pending approval belongs to another camp/session",
                        ref,
                        raw_record=core.compact(raw),
                    )
                approval = pending_approval_projection(raw, session)
                if approval.call_id not in seen:
                    out.append(approval)
                    seen.add(approval.call_id)
        except CoreError as exc:
            raise failed(
                "protocol_error", "session.approvals", str(exc), ref, raw_record=bytes(data)
            ) from exc
        return out

    def respond_approval(
        self, session: SessionRef, decision: ApprovalDecision, deadline: float | None
    ) -> Op[None]:
        ref = _ref(session)
        self.c.check_open()
        problem = core.session_ref_problem(session)
        if not problem and (
            go_blank(decision.call_id) or "\x00" in decision.call_id or "\x00" in decision.reason
        ):
            problem = "exact call ID and NUL-free reason required"
        if problem:
            raise failed("invalid_input", "session.approve", problem, ref)
        yield from self.control_preflight(
            "session_approve", APPROVE, ref, deadline, "chat_surfaces"
        )
        args = ["session", "approve", decision.call_id, "--session", session.session_id]
        args += ["--campaign", session.camp_id, "--json", "--protocol-version", "1"]
        if not decision.approve:
            args.append("--deny")
        if decision.reason:
            args += ["--reason", decision.reason]
        records, error = yield from self.c.machine_call(
            args,
            None,
            "session.approve",
            APPROVE,
            ref=ref,
            deadline=deadline,
            expected_call=decision.call_id,
        )
        if error is not None:
            raise self._approval_failure(error, decision.call_id)
        for record in records:
            if record.call_id not in ("", decision.call_id):
                raise failed(
                    "scope_mismatch",
                    "session.approve",
                    "approval response belongs to another call",
                    ref,
                    call_id=decision.call_id,
                    decision_indeterminate=True,
                    raw_record=record.raw,
                )
        payload = _control_response(records, "local.v1.RespondApprovalResponse")
        if not isinstance(payload.payload if payload else None, dict):
            raise failed(
                "protocol_error",
                "session.approve",
                "known payload object is missing",
                ref,
                call_id=decision.call_id,
                decision_indeterminate=True,
                raw_record=payload.raw if payload else None,
            )

    @staticmethod
    def _approval_failure(error: ObeyError, call_id: str) -> ObeyError:
        if error.call_id and error.call_id != call_id:
            return copy_error(
                error, code="scope_mismatch", call_id=call_id, decision_indeterminate=True
            )
        # Only a validated CLI refusal can prove a decision was not applied.
        definite = (
            validated(error)
            and not error.decision_indeterminate
            and error.code in _DEFINITE_APPROVAL
        )
        error.call_id = call_id
        if not definite and error.exit_code is not None:
            error.decision_indeterminate = True
        return error

    def cancel(self, ref: TurnRef, deadline: float | None) -> Op[CancelResult]:
        self.c.check_open()
        problem = core.turn_ref_problem(ref)
        if problem:
            raise failed("invalid_input", "turn.cancel", problem, ref)
        yield from self.control_preflight(
            "turn_cancel", CANCEL, ref, deadline, "chat_surfaces", "cancel_turn"
        )
        args = ["turn", "cancel", ref.turn_id, "--session", ref.session_id]
        args += ["--campaign", ref.camp_id, "--json", "--protocol-version", "1"]
        records = yield from self.c.machine_document(
            args, None, "turn.cancel", CANCEL, ref=ref, deadline=deadline
        )
        response = _control_response(records, "local.v1.CancelTurnResponse")
        raw = response.raw if response else None
        try:
            status, snapshot = core.cancel_response(response.payload if response else None)
        except CoreError as exc:
            raise failed("protocol_error", "turn.cancel", str(exc), ref, raw_record=raw) from exc
        if snapshot is None:
            return CancelResult(status)
        try:
            state = core.control_turn(snapshot, ref)
        except CoreError as exc:
            raise _core_error(exc, "turn.cancel", ref, raw) from exc
        return CancelResult(status, state)

    # Timers

    def timers(self, session: SessionRef, deadline: float | None) -> Op[list[Timer]]:
        """Go ``Session.Timers``: pending timers, soonest first."""
        args = ["session", "timers", "id:" + session.session_id]
        data = yield from self._timer_read(session, "session.timers", args, deadline)
        ref = _ref(session)
        try:
            return [timer_projection(raw) for raw in core.timers_list(data)]
        except CoreError as exc:
            raise _core_error(
                CoreError("protocol_error", str(exc)), "session.timers", ref, None
            ) from exc

    def cancel_timer(self, session: SessionRef, timer_id: str, deadline: float | None) -> Op[Timer]:
        """Go ``Session.CancelTimer``: cancel one pending timer and return it."""
        ref = _ref(session)
        timer_id = go_trim_space(timer_id) if isinstance(timer_id, str) else ""
        if timer_id == "" or "\x00" in timer_id or "\n" in timer_id:
            raise failed("invalid_input", "session.cancel_timer", "timer ID is required", ref)
        args = ["session", "cancel-timer", "id:" + session.session_id, timer_id]
        data = yield from self._timer_read(session, "session.cancel_timer", args, deadline)
        try:
            return timer_projection(core.cancelled_timer(data))
        except CoreError as exc:
            raise _core_error(
                CoreError("protocol_error", str(exc)), "session.cancel_timer", ref, None
            ) from exc

    def _timer_read(
        self, session: SessionRef, operation: str, args: list[str], deadline: float | None
    ) -> Op[bytes]:
        self.c.check_open()
        ref = _ref(session)
        problem = core.session_ref_problem(session)
        if problem:
            raise failed("invalid_input", operation, problem, ref)
        try:
            yield from self.c.require_protocol("session_timers", TIMERS, 1, deadline)
        except ObeyError as exc:
            raise scoped(exc, ref) from exc.__cause__
        return (yield from self.read_json(args, operation, ref, deadline))

    def stop(self, session: SessionRef, deadline: float | None) -> Op[None]:
        ref = _ref(session)
        self.c.check_open()
        problem = core.session_ref_problem(session)
        if problem:
            raise failed("invalid_input", "session.stop", problem, ref)
        yield from self.control_preflight("session_stop", STOP, ref, deadline, "chat_surfaces")
        args = ["session", "stop", session.session_id, "--campaign", session.camp_id]
        args += ["--json", "--protocol-version", "1"]
        records = yield from self.c.machine_document(
            args, None, "session.stop", STOP, ref=ref, deadline=deadline
        )
        response = _control_response(records, "local.v1.StopSessionResponse")
        raw = response.raw if response else None
        try:
            stopped = core.stop_scope(response.payload if response else None)
        except CoreError as exc:
            raise failed("protocol_error", "session.stop", str(exc), ref, raw_record=raw) from exc
        if stopped != session:
            raise failed(
                "scope_mismatch",
                "session.stop",
                "stop response differs from exact target",
                ref,
                raw_record=raw,
            )

    # Event streams

    def attach(
        self, session: SessionRef, options: AttachOptions, deadline: float | None
    ) -> Op[StreamSpec]:
        self.c.check_open()
        ref = _ref(session)
        problem = core.session_ref_problem(session)
        if problem:
            raise failed("invalid_input", "session.attach", problem, ref)
        try:
            yield from self.c.require_protocol("session_attach", ATTACH, 1, deadline)
            yield from self.require_features(deadline, "chat_surfaces")
        except ObeyError as exc:
            raise scoped(exc, ref) from exc.__cause__
        args = ["session", "attach", "id:" + session.session_id, "--campaign", session.camp_id]
        args += ["--json", "--protocol-version", "1"]
        if options.from_sequence:
            args += ["--from-seq", str(options.from_sequence)]
        if options.backfill_limit:
            args += ["--backfill-limit", str(options.backfill_limit)]
        if options.no_backfill:
            args.append("--no-backfill")
        return StreamSpec(
            tuple(args),
            ATTACH,
            session.camp_id,
            session.session_id,
            frozenset(),
            options.from_sequence,
        )

    def observe(self, options: ObserveOptions, deadline: float | None) -> Op[StreamSpec]:
        self.c.check_open()
        camp = options.camp or self.c.camp or self.c.defaults.camp
        if go_blank(camp) or "\x00" in camp or "\x00" in options.cursor:
            raise ObeyError(
                "invalid_input", "explicit camp and valid cursor required", operation="observe"
            )
        for session_id in options.session_ids:
            if go_blank(session_id) or "\x00" in session_id:
                raise ObeyError(
                    "invalid_input",
                    "session filters must be exact nonempty IDs",
                    operation="observe",
                )
        tail = options.tail
        if tail == 0 and not options.follow:
            tail = 20
        if options.follow and tail == 0 and options.cursor:
            raise ObeyError(
                "invalid_options", "history cursor requires a positive tail", operation="observe"
            )
        yield from self.c.require_protocol("observe", OBSERVE, 1, deadline)
        if options.follow:
            yield from self.require_features(deadline, "chat_surfaces")
        args = ["observe", "--campaign", camp, "--json", "--protocol-version", "1"]
        args += ["--tail", str(tail)]
        if options.follow:
            args.append("--follow")
        if options.cursor:
            args += ["--cursor", options.cursor]
        for session_id in options.session_ids:
            args += ["--session", session_id]
        return StreamSpec(tuple(args), OBSERVE, camp, "", frozenset(options.session_ids), 0)


def _control_response(records: Sequence[Envelope], kind: str) -> Envelope | None:
    for record in records:
        if record.type == "event" and record.payload_type == kind:
            return record
    return None


class _AttachDecoder:
    """The attach decoder ``Turn.wait`` uses; it checks envelope consistency only."""

    def __init__(self) -> None:
        self._decoder = Decoder(ATTACH, 1)

    def add(self, data: bytes) -> Envelope:
        return self._decoder.add(data)


def send_options(options: SendOptions | None, fields: Mapping[str, Any]) -> SendOptions:
    return merge_options(options, SendOptions, fields, "session.send")
