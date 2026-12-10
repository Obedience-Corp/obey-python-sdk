"""Client operations written once for both transports.

Each operation is a generator. It yields a ``Call`` (spawn the CLI with these
arguments, feed every stdout record to ``sink``) and receives the call's
``ProcessOutcome``. A spawn failure is thrown into the generator as an
``ObeyError``. The sync and async clients only drive these generators, so the
order of checks, the arguments and the error classification are shared.

Ported from pkg/obey client.go, capabilities.go, invoke.go, status.go, run.go
and discovery.go in the Go SDK.
"""

from __future__ import annotations

import math
import os
import shutil
import stat
import threading
import time
from collections.abc import Generator, Mapping, Sequence
from dataclasses import dataclass, replace
from dataclasses import fields as dataclass_fields
from typing import TYPE_CHECKING, Any, Protocol, TypeVar

from obey._core import discovery as disc
from obey._core.argv import (
    encode_config,
    go_blank,
    go_duration,
    plan_run,
    prepare_run,
    wants_daemon_status,
)
from obey._core.doctor import decode_capabilities
from obey._core.envelope import RUN, Envelope
from obey._core.errors import CoreError
from obey._core.machine import MachineCollector, decode_status, protocol_call_error
from obey._core.result import ResultBuilder
from obey._errors_util import scoped
from obey._files import InvalidInput, validate_send_files
from obey._outcome import DeadlineExceeded, OutputLimit, ProcessOutcome, RunnerClosed
from obey._types import (
    Capabilities,
    DaemonStatus,
    Diagnostic,
    Limits,
    ModelCatalog,
    PreflightRequest,
    ProtocolVersion,
    ProviderCatalog,
    Readiness,
    RunOptions,
    SessionOptions,
    StreamFidelity,
    TurnRef,
    check_seconds,
)
from obey.errors import ObeyError, error_for

UNARY_TIMEOUT = 30.0
DOCTOR_ARGS = ("doctor", "--json")
STATUS_ARGS = ("status", "--json", "--protocol-version", "1")
EMPTY_REF = TurnRef("", "", "")
if TYPE_CHECKING:
    from _typeshed import DataclassInstance

T = TypeVar("T")
OptionsT = TypeVar("OptionsT", bound="DataclassInstance")


class Sink(Protocol):
    def feed(self, record: bytes) -> BaseException | None:
        """Take one record. A returned exception cancels the child with that cause."""


@dataclass(frozen=True, slots=True)
class Call:
    args: tuple[str, ...]
    stdin: bytes | None
    deadline: float | None
    sink: Sink


@dataclass(frozen=True, slots=True)
class Open:
    """Start a long-lived child (attach) and receive its handle."""

    args: tuple[str, ...]
    deadline: float | None


@dataclass(frozen=True, slots=True)
class Poll:
    """The next record of ``handle`` (drained, as Go's wait pump does), or a Signal.

    ``TICK`` when ``timeout`` passes first; ``STOPPED`` once the child was
    canceled or its deadline passed; ``EOF`` at the end of its output.
    """

    handle: Any
    timeout: float


@dataclass(frozen=True, slots=True)
class Rearm:
    """Replace the deadline of ``handle``."""

    handle: Any
    deadline: float | None


@dataclass(frozen=True, slots=True)
class Finish:
    """Cancel ``handle`` if it still runs, drain it and receive its ``ProcessOutcome``."""

    handle: Any


Effect = Call | Open | Poll | Rearm | Finish
Op = Generator[Effect, Any, T]


@dataclass(frozen=True, slots=True)
class Launch:
    """A run that passed every check and is ready to spawn."""

    args: tuple[str, ...]
    stdin: bytes
    deadline: float | None
    builder: ResultBuilder
    fidelity: StreamFidelity


class DocumentSink:
    """Go ``finiteDocument``: concatenate records, bounded by the record limit."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.data = bytearray()
        self.failed = False

    def feed(self, record: bytes) -> BaseException | None:
        if self.failed:
            return None
        if len(self.data) + len(record) + 1 > self.limit:
            self.failed = True
            return OutputLimit("process output limit exceeded")
        self.data += record
        self.data += b"\n"
        return None


class CollectorSink:
    def __init__(self, collector: MachineCollector) -> None:
        self.collector = collector

    def feed(self, record: bytes) -> BaseException | None:
        if self.collector.parse_error is not None:
            return None
        try:
            self.collector.add(record)
        except CoreError as exc:
            return exc
        return None


def deadline_from(timeout: float | None, operation: str) -> float | None:
    if timeout is None:
        return None
    if isinstance(timeout, bool) or not isinstance(timeout, int | float):
        raise ObeyError(
            "invalid_options", "timeout must be a number of seconds", operation=operation
        )
    if math.isinf(timeout) and timeout > 0:
        return None
    try:
        check_seconds(timeout, "timeout")
    except ValueError as exc:
        raise ObeyError("invalid_options", str(exc), operation=operation) from exc
    return time.monotonic() + timeout


def merge_options(
    options: OptionsT | None, kind: type[OptionsT], fields: Mapping[str, Any], operation: str
) -> OptionsT:
    """``options`` (or the defaults) with keyword ``fields`` applied.

    Raises ObeyError ``invalid_options`` for an options object of another type
    or a keyword that is not one of its fields.
    """
    base = kind() if options is None else options
    if not isinstance(base, kind):
        raise ObeyError("invalid_options", f"options must be {kind.__name__}", operation=operation)
    unknown = sorted(set(fields) - {f.name for f in dataclass_fields(kind)})
    if unknown:
        raise ObeyError(
            "invalid_options", f"unknown option {', '.join(unknown)}", operation=operation
        )
    return replace(base, **fields) if fields else base


def bounded(deadline: float | None) -> float:
    unary = time.monotonic() + UNARY_TIMEOUT
    return unary if deadline is None else min(deadline, unary)


def start_error(exc: BaseException) -> ObeyError:
    """Go ``Client.start`` error classification."""
    if isinstance(exc, DeadlineExceeded):
        error = error_for("timeout", str(exc), operation="start")
    elif isinstance(exc, RunnerClosed):
        error = ObeyError("closed_client", str(exc), operation="start")
    elif isinstance(exc, FileNotFoundError):
        error = ObeyError("binary_not_found", str(exc), operation="start")
    else:
        error = ObeyError("command_error", f"start CLI: {exc}", operation="start")
    error.__cause__ = exc
    return error


def _invalid(message: str) -> ObeyError:
    return ObeyError("invalid_options", message, operation="construct")


class ClientCore:
    """Configuration, the capability cache and the shared operations of one client."""

    def __init__(
        self,
        binary_path: str | os.PathLike[str],
        *,
        camp: str | None,
        socket: str | None,
        cwd: str | os.PathLike[str] | None,
        env: Mapping[str, str] | None,
        session_defaults: SessionOptions | None,
        limits: Limits | None,
    ) -> None:
        found = shutil.which(os.fspath(binary_path))
        if found is None:
            raise ObeyError(
                "binary_not_found", f"{os.fspath(binary_path)!r} not found", operation="construct"
            )
        path = os.path.abspath(found)
        try:
            info = os.stat(path)
        except OSError as exc:
            raise ObeyError("binary_not_found", str(exc), operation="construct") from exc
        if stat.S_ISDIR(info.st_mode) or (os.name != "nt" and info.st_mode & 0o111 == 0):
            raise ObeyError("binary_not_found", "binary is not executable", operation="construct")
        defaults = session_defaults if session_defaults is not None else SessionOptions()
        if not isinstance(defaults, SessionOptions):
            raise _invalid("session_defaults must be SessionOptions")
        try:
            encode_config(defaults.config)
        except ValueError as exc:
            raise _invalid(str(exc)) from exc
        overrides: dict[str, str] = {}
        for key, value in (env or {}).items():
            if (
                not isinstance(key, str)
                or not isinstance(value, str)
                or key == ""
                or "=" in key
                or "\x00" in key
                or "\x00" in value
            ):
                raise _invalid("invalid environment override")
            overrides[key] = value
        limits = limits if limits is not None else Limits()
        if not isinstance(limits, Limits):
            raise _invalid("limits must be Limits")
        try:
            self.limits = limits.normalized()
        except (TypeError, ValueError) as exc:
            raise _invalid(str(exc)) from exc
        self.binary = path
        self.camp = camp or ""
        self.socket = socket or ""
        self.cwd = os.fspath(cwd) if cwd is not None else None
        self.env = dict(sorted(overrides.items()))
        self.defaults = defaults
        self._lock = threading.Lock()
        self._closed = False
        self._identity_version = 0
        self._file_info: tuple[int, int, int, int] | None = None
        self._cache_identity = ""
        self._cache: Capabilities | None = None

    def close(self) -> None:
        with self._lock:
            self._closed = True

    def check_open(self) -> None:
        with self._lock:
            if self._closed:
                raise ObeyError("closed_client", operation="client")

    def argv(self, args: Sequence[str]) -> list[str]:
        if self.socket:
            return ["--socket", self.socket, *args]
        return list(args)

    def child_env(self) -> dict[str, str]:
        env = dict(os.environ)
        env.update(self.env)
        return env

    def _identity(self) -> str:
        info = os.stat(self.binary)
        key = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)
        with self._lock:
            if self._file_info != key:
                self._identity_version += 1
                self._file_info = key
            return f"{self.binary}:{self._identity_version}"

    def invalidate_capabilities(self) -> None:
        with self._lock:
            self._cache_identity = ""
            self._cache = None

    def outcome_error(
        self,
        operation: str,
        out: ProcessOutcome,
        *,
        extra: BaseException | None = None,
        invalidate: bool = True,
    ) -> ObeyError:
        """Go ``invocationError``."""
        code = "command_error"
        if out.output_limit or isinstance(extra, OutputLimit):
            code = "output_limit"
        elif out.timed_out:
            code = "timeout"
        elif out.canceled:
            code = "canceled"
        if code == "command_error" and invalidate:
            self.invalidate_capabilities()
        cause = extra or out.read_error or out.cause
        message = str(cause) if cause is not None else f"exit status {out.exit_code}"
        error = error_for(
            code, message, operation=operation, exit_code=out.exit_code, stderr_tail=out.stderr_tail
        )
        error.__cause__ = cause
        return error

    # Capabilities

    def capabilities(self, refresh: bool, deadline: float | None) -> Op[Capabilities]:
        self.check_open()
        try:
            identity = self._identity()
        except OSError as exc:
            raise ObeyError("binary_not_found", str(exc), operation="capabilities") from exc
        if not refresh:
            with self._lock:
                if self._cache is not None and self._cache_identity == identity:
                    return self._cache
        sink = DocumentSink(self.limits.max_record_bytes)
        out = yield Call(DOCTOR_ARGS, None, bounded(deadline), sink)
        if sink.failed:
            raise ObeyError(
                "output_limit", "capability document too large", operation="capabilities"
            )
        if (
            out.timed_out
            or out.canceled
            or out.output_limit
            or out.exit_code < 0
            or not (out.ok or out.exit_only)
        ):
            raise self.outcome_error("capabilities", out, invalidate=False)
        try:
            capabilities = decode_capabilities(bytes(sink.data))
        except CoreError as exc:
            raise ObeyError(
                "unsupported_protocol",
                str(exc),
                operation="capabilities",
                exit_code=out.exit_code,
                stderr_tail=out.stderr_tail,
            ) from exc
        with self._lock:
            self._cache_identity = identity
            self._cache = capabilities
        return capabilities

    def require_protocol(
        self, key: str, name: str, version: int, deadline: float | None
    ) -> Op[None]:
        caps = yield from self.capabilities(False, deadline)
        if caps.supports(key, name, version):
            return
        # This retries discovery once, never the requested operation.
        caps = yield from self.capabilities(True, deadline)
        if not caps.supports(key, name, version):
            raise ObeyError(
                "unsupported_protocol", operation=key, protocol=ProtocolVersion(name, version)
            )

    # Finite documents

    def finite_document(
        self, args: Sequence[str], stdin: bytes | None, operation: str, deadline: float | None
    ) -> Op[tuple[bytes, ProcessOutcome]]:
        """Go ``finiteDocument``: the whole bounded output; an exit status alone is not an error."""
        sink = DocumentSink(self.limits.max_record_bytes)
        out = yield Call(tuple(args), stdin, bounded(deadline), sink)
        if sink.failed or out.output_limit or out.timed_out or out.canceled or out.failure:
            extra = OutputLimit("process output limit exceeded") if sink.failed else None
            raise self.outcome_error(operation, out, extra=extra)
        return bytes(sink.data), out

    def machine_call(
        self,
        args: Sequence[str],
        stdin: bytes | None,
        operation: str,
        name: str,
        *,
        ref: TurnRef,
        deadline: float | None,
        expected_call: str | None = None,
    ) -> Op[tuple[list[Envelope], ObeyError | None]]:
        """Go ``machineDocumentInput``: the retained records, and the call's error if any."""
        collector = MachineCollector(name, ref, expected_call)
        out = yield Call(tuple(args), stdin, bounded(deadline), CollectorSink(collector))
        scope = collector.scope()
        finish_error = collector.finish(out.exit_code)
        if finish_error is None and (out.ok or (out.exit_code == 0 and out.core().context_only)):
            return collector.records, None
        if out.output_limit or finish_error is None:
            return collector.records, scoped(self.outcome_error(operation, out), scope)
        error = protocol_call_error(operation, name, scope, finish_error, out.core())
        if collector.invalid_raw is not None:
            error.raw_record = collector.invalid_raw
            error.diagnostics = (
                *error.diagnostics,
                Diagnostic(error.code, str(finish_error), "error", None, collector.invalid_raw),
            )
        return collector.records, error

    def machine_document(
        self,
        args: Sequence[str],
        stdin: bytes | None,
        operation: str,
        name: str,
        *,
        ref: TurnRef,
        deadline: float | None,
        expected_call: str | None = None,
    ) -> Op[list[Envelope]]:
        records, error = yield from self.machine_call(
            args,
            stdin,
            operation,
            name,
            ref=ref,
            deadline=deadline,
            expected_call=expected_call,
        )
        if error is not None:
            raise error
        return records

    # Status

    def status(self, deadline: float | None) -> Op[DaemonStatus]:
        yield from self.require_protocol("daemon_status", "obey.daemon.status", 1, deadline)
        try:
            records = yield from self.machine_document(
                STATUS_ARGS, None, "status", "obey.daemon.status", ref=EMPTY_REF, deadline=deadline
            )
        except ObeyError:
            self.invalidate_capabilities()
            raise
        ping = None
        for record in records:
            if record.type == "event" and record.payload_type == "local.v1.PingResponse":
                ping = record
        try:
            return decode_status(ping)
        except CoreError as exc:
            raise ObeyError("protocol_error", str(exc), operation="status") from exc

    # One-shot runs

    def launch_run(
        self,
        prompt: str,
        timeout: float | None,
        options: RunOptions | None,
        fields: Mapping[str, Any],
    ) -> Op[Launch]:
        """Go ``StreamPrompt`` up to the spawn, with every check in Go's order."""
        self.check_open()
        deadline = deadline_from(timeout, "run")
        call = merge_options(options, RunOptions, fields, "run")
        prepared = prepare_run(call, self.defaults, self.camp)
        if not isinstance(prompt, str) or go_blank(prompt):
            raise ObeyError("invalid_input", "prompt is required", operation="run")
        try:
            data = prompt.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ObeyError("invalid_input", "prompt is not valid text", operation="run") from exc
        capabilities = yield from self.capabilities(False, deadline)
        features: Mapping[str, bool] | None = None
        if wants_daemon_status(prepared, capabilities):
            try:
                status = yield from self.status(deadline)
                features = status.features
            except ObeyError as exc:
                if exc.code != "unsupported_protocol":
                    raise
        plan = plan_run(prepared, capabilities, features)
        if plan.protocol.version == 2:
            try:
                validate_send_files(data, prepared.files, self.cwd)
            except InvalidInput as exc:
                raise ObeyError("invalid_input", str(exc), operation="run") from exc
        builder = ResultBuilder(RUN, plan.protocol.version, self.limits.max_result_bytes)
        builder.decoder.require_acceptance = plan.require_receipt
        return Launch(plan.args, data, deadline, builder, plan.fidelity)

    # Discovery

    def discovery(
        self, key: str, name: str, operation: str, args: Sequence[str], timeout: float | None
    ) -> Op[bytes]:
        self.check_open()
        deadline = bounded(deadline_from(timeout, operation))
        # Never substitute broad doctor health checks: older CLIs reject this flag
        # before running a command, while supported CLIs do no config or daemon I/O.
        cap_data, cap_out = yield from self.finite_document(
            disc.CAPABILITIES_ONLY_ARGS, None, operation, deadline
        )
        gate = disc.capability_gate(
            cap_data,
            exit_code=cap_out.exit_code,
            stderr_tail=cap_out.stderr_tail,
            key=key,
            name=name,
            operation=operation,
        )
        if gate is not None:
            raise gate
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise error_for("timeout", "deadline exceeded", operation=operation)
        full = [*args, "--json", "--protocol-version", "1"]
        full += ["--timeout", go_duration(int(remaining * 1_000_000_000))]
        data, out = yield from self.finite_document(full, None, operation, deadline)
        error = disc.validate_invocation(data, name, operation, out.exit_code, out.stderr_tail)
        if error is not None:
            raise error
        return data

    def providers(self, timeout: float | None) -> Op[ProviderCatalog]:
        data = yield from self.discovery(
            "provider_list", disc.PROVIDER_LIST, "providers", ["providers"], timeout
        )
        return disc.provider_catalog(data)

    def models(self, provider: str, refresh: bool, timeout: float | None) -> Op[ModelCatalog]:
        self.check_open()
        provider, operation, args = disc.models_args(provider, refresh)
        data = yield from self.discovery(
            "provider_models", disc.PROVIDER_MODELS, operation, args, timeout
        )
        return disc.model_catalog(data, provider, operation)

    def preflight(self, request: PreflightRequest, timeout: float | None) -> Op[Readiness]:
        self.check_open()
        prepared, args = disc.prepare_preflight(request)
        data = yield from self.discovery(
            "provider_check", disc.PROVIDER_CHECK, "preflight", args, timeout
        )
        return disc.readiness(data, prepared)
