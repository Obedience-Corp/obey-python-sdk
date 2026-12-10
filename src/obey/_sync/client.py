"""The sync client, ported from pkg/obey (client.go, capabilities.go,
invoke.go, status.go, run.go) in the Go SDK.
"""

from __future__ import annotations

import math
import os
import shutil
import stat
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import replace
from types import TracebackType
from typing import Any

from obey._core.argv import encode_config, go_blank, plan_run, prepare_run, wants_daemon_status
from obey._core.doctor import decode_capabilities
from obey._core.envelope import RUN, Envelope
from obey._core.errors import CoreError
from obey._core.machine import MachineCollector, decode_status, protocol_call_error
from obey._core.result import ResultBuilder
from obey._files import InvalidInput, validate_send_files
from obey._sync.process import (
    DeadlineExceeded,
    OutputLimit,
    Process,
    ProcessOutcome,
    Runner,
    RunnerClosed,
)
from obey._sync.stream import RunStream
from obey._types import (
    Capabilities,
    DaemonStatus,
    Diagnostic,
    Limits,
    ProtocolVersion,
    Result,
    RunOptions,
    SessionOptions,
    TurnRef,
)
from obey.errors import ObeyError, error_for

UNARY_TIMEOUT = 30.0
DOCTOR_ARGS = ("doctor", "--json")
STATUS_ARGS = ("status", "--json", "--protocol-version", "1")
_EMPTY_REF = TurnRef("", "", "")


def _deadline(timeout: float | None, operation: str) -> float | None:
    if timeout is None:
        return None
    if isinstance(timeout, bool) or not isinstance(timeout, int | float):
        raise ObeyError(
            "invalid_options", "timeout must be a number of seconds", operation=operation
        )
    if math.isnan(timeout) or timeout < 0:
        raise ObeyError("invalid_options", "negative timeout", operation=operation)
    if math.isinf(timeout):
        return None
    return time.monotonic() + timeout


def _bounded(deadline: float | None) -> float:
    unary = time.monotonic() + UNARY_TIMEOUT
    return unary if deadline is None else min(deadline, unary)


def _invalid(message: str) -> ObeyError:
    return ObeyError("invalid_options", message, operation="construct")


class Client:
    """Runs Obey CLI commands for one executable. Safe to share across threads.

    Construction resolves and checks the executable and copies configuration.
    It makes no daemon or provider call. ``close()`` ends this client's child
    processes; it never signals the daemon or stops a session.
    """

    def __init__(
        self,
        binary_path: str | os.PathLike[str],
        *,
        camp: str | None = None,
        socket: str | None = None,
        cwd: str | os.PathLike[str] | None = None,
        env: Mapping[str, str] | None = None,
        session_defaults: SessionOptions | None = None,
        limits: Limits | None = None,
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
        try:
            runner = Runner(path, limits if limits is not None else Limits())
        except (TypeError, ValueError) as exc:
            raise _invalid(str(exc)) from exc
        self._binary = path
        self._camp = camp or ""
        self._socket = socket or ""
        self._cwd = os.fspath(cwd) if cwd is not None else None
        self._env = dict(sorted(overrides.items()))
        self._defaults = defaults
        self._runner = runner
        self._limits = runner.limits
        self._lock = threading.Lock()
        self._closed = False
        self._identity_version = 0
        self._file_info: tuple[int, int, int, int] | None = None
        self._cache_identity = ""
        self._cache: Capabilities | None = None

    @classmethod
    def from_path(
        cls,
        *,
        camp: str | None = None,
        socket: str | None = None,
        cwd: str | os.PathLike[str] | None = None,
        env: Mapping[str, str] | None = None,
        session_defaults: SessionOptions | None = None,
        limits: Limits | None = None,
    ) -> Client:
        """A client for the ``obey`` executable found on ``PATH``."""
        return cls(
            "obey",
            camp=camp,
            socket=socket,
            cwd=cwd,
            env=env,
            session_defaults=session_defaults,
            limits=limits,
        )

    @property
    def binary(self) -> str:
        return self._binary

    def close(self) -> None:
        """Idempotent. Ends this client's children and rejects new operations."""
        with self._lock:
            self._closed = True
        self._runner.close()

    def __enter__(self) -> Client:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def _check_open(self) -> None:
        with self._lock:
            if self._closed:
                raise ObeyError("closed_client", operation="client")

    def _identity(self) -> str:
        info = os.stat(self._binary)
        key = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)
        with self._lock:
            if self._file_info != key:
                self._identity_version += 1
                self._file_info = key
            return f"{self._binary}:{self._identity_version}"

    def _start(self, args: Sequence[str], stdin: bytes | None, deadline: float | None) -> Process:
        self._check_open()
        argv = list(args)
        if self._socket:
            argv = ["--socket", self._socket, *argv]
        env = dict(os.environ)
        env.update(self._env)
        try:
            return self._runner.start(argv, cwd=self._cwd, env=env, stdin=stdin, deadline=deadline)
        except DeadlineExceeded as exc:
            raise error_for("timeout", str(exc), operation="start") from exc
        except RunnerClosed as exc:
            raise ObeyError("closed_client", str(exc), operation="start") from exc
        except FileNotFoundError as exc:
            raise ObeyError("binary_not_found", str(exc), operation="start") from exc
        except OSError as exc:
            raise ObeyError("command_error", f"start CLI: {exc}", operation="start") from exc

    def _invalidate_capabilities(self) -> None:
        with self._lock:
            self._cache_identity = ""
            self._cache = None

    def capabilities(self, *, timeout: float | None = None) -> Capabilities:
        """The CLI's advertised protocols, cached per client by executable identity."""
        return self._capabilities(False, _deadline(timeout, "capabilities"))

    def refresh_capabilities(self, *, timeout: float | None = None) -> Capabilities:
        return self._capabilities(True, _deadline(timeout, "capabilities"))

    def _capabilities(self, refresh: bool, deadline: float | None) -> Capabilities:
        self._check_open()
        try:
            identity = self._identity()
        except OSError as exc:
            raise ObeyError("binary_not_found", str(exc), operation="capabilities") from exc
        if not refresh:
            with self._lock:
                if self._cache is not None and self._cache_identity == identity:
                    return self._cache
        process = self._start(DOCTOR_ARGS, None, _bounded(deadline))
        document = bytearray()
        limit = self._limits.max_record_bytes
        while (record := process.drain_next()) is not None:
            if len(document) + len(record) + 1 > limit:
                process.cancel(OutputLimit("process output limit exceeded"))
                process.close()
                raise ObeyError(
                    "output_limit", "capability document too large", operation="capabilities"
                )
            document += record
            document += b"\n"
        out = process.wait()
        if (
            out.timed_out
            or out.canceled
            or out.output_limit
            or out.exit_code < 0
            or not (out.ok or out.exit_only)
        ):
            raise self._outcome_error("capabilities", out, invalidate=False)
        try:
            capabilities = decode_capabilities(bytes(document))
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

    def _outcome_error(
        self, operation: str, out: ProcessOutcome, *, invalidate: bool = True
    ) -> ObeyError:
        """Go ``invocationError``: classify a failed invocation from its outcome."""
        code = "command_error"
        if out.output_limit:
            code = "output_limit"
        elif out.timed_out:
            code = "timeout"
        elif out.canceled:
            code = "canceled"
        if code == "command_error" and invalidate:
            self._invalidate_capabilities()
        cause = out.read_error or out.cause
        message = str(cause) if cause is not None else f"exit status {out.exit_code}"
        error = error_for(
            code,
            message,
            operation=operation,
            exit_code=out.exit_code,
            stderr_tail=out.stderr_tail,
        )
        error.__cause__ = cause
        return error

    def _require_protocol(self, key: str, name: str, version: int, deadline: float | None) -> None:
        if self._capabilities(False, deadline).supports(key, name, version):
            return
        # This retries discovery once, never the requested operation.
        if not self._capabilities(True, deadline).supports(key, name, version):
            raise ObeyError(
                "unsupported_protocol", operation=key, protocol=ProtocolVersion(name, version)
            )

    def _machine_document(
        self,
        args: Sequence[str],
        stdin: bytes | None,
        operation: str,
        name: str,
        *,
        ref: TurnRef,
        deadline: float | None,
    ) -> list[Envelope]:
        process = self._start(args, stdin, _bounded(deadline))
        collector = MachineCollector(name, ref)
        while (raw := process.drain_next()) is not None:
            if collector.parse_error is not None:
                continue
            try:
                collector.add(raw)
            except CoreError as exc:
                process.cancel(exc)
        out = process.wait()
        scope = collector.scope()
        finish_error = collector.finish(out.exit_code)
        if finish_error is None and (out.ok or (out.exit_code == 0 and out.core().context_only)):
            return collector.records
        if out.output_limit or finish_error is None:
            error = self._outcome_error(operation, out)
            raise _scoped(error, scope)
        error = protocol_call_error(operation, name, scope, finish_error, out.core())
        if collector.invalid_raw is not None:
            error.raw_record = collector.invalid_raw
            error.diagnostics = (
                *error.diagnostics,
                _diagnostic(error.code, str(finish_error), collector.invalid_raw),
            )
        raise error

    def status(self, *, timeout: float | None = None) -> DaemonStatus:
        """The daemon's status and features. Features are read on every call."""
        return self._status(_deadline(timeout, "status"))

    def _status(self, deadline: float | None) -> DaemonStatus:
        self._require_protocol("daemon_status", "obey.daemon.status", 1, deadline)
        try:
            records = self._machine_document(
                STATUS_ARGS, None, "status", "obey.daemon.status", ref=_EMPTY_REF, deadline=deadline
            )
        except ObeyError:
            self._invalidate_capabilities()
            raise
        ping = None
        for record in records:
            if record.type == "event" and record.payload_type == "local.v1.PingResponse":
                ping = record
        try:
            return decode_status(ping)
        except CoreError as exc:
            raise ObeyError("protocol_error", str(exc), operation="status") from exc

    def stream_prompt(
        self,
        prompt: str,
        *,
        timeout: float | None = None,
        options: RunOptions | None = None,
        **fields: Any,
    ) -> RunStream:
        """Start a one-shot run and return its event stream.

        ``timeout`` is the caller deadline in seconds; it ends the child, not
        daemon work. Run option fields may be passed as keywords; they override
        ``options``, which are merged over the client's ``session_defaults``.
        """
        self._check_open()
        deadline = _deadline(timeout, "run")
        call = options if options is not None else RunOptions()
        if fields:
            call = replace(call, **fields)
        prepared = prepare_run(call, self._defaults, self._camp)
        if not isinstance(prompt, str) or go_blank(prompt):
            raise ObeyError("invalid_input", "prompt is required", operation="run")
        try:
            data = prompt.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ObeyError("invalid_input", "prompt is not valid text", operation="run") from exc
        capabilities = self._capabilities(False, deadline)
        features: Mapping[str, bool] | None = None
        if wants_daemon_status(prepared, capabilities):
            try:
                features = self._status(deadline).features
            except ObeyError as exc:
                if exc.code != "unsupported_protocol":
                    raise
        plan = plan_run(prepared, capabilities, features)
        if plan.protocol.version == 2:
            try:
                validate_send_files(data, prepared.files, self._cwd)
            except InvalidInput as exc:
                raise ObeyError("invalid_input", str(exc), operation="run") from exc
        process = self._start(plan.args, data, deadline)
        builder = ResultBuilder(RUN, plan.protocol.version, self._limits.max_result_bytes)
        builder.decoder.require_acceptance = plan.require_receipt
        return RunStream(process, builder, plan.fidelity)

    def run_prompt(
        self,
        prompt: str,
        *,
        timeout: float | None = None,
        options: RunOptions | None = None,
        **fields: Any,
    ) -> Result:
        """Run a prompt to completion. Raises ``ObeyError`` with ``partial`` on failure."""
        stream = self.stream_prompt(prompt, timeout=timeout, options=options, **fields)
        try:
            return stream.result()
        finally:
            stream.close()


def _scoped(error: ObeyError, ref: TurnRef) -> ObeyError:
    error.session = ref.session if ref.camp_id or ref.session_id else None
    error.turn_id = ref.turn_id or None
    error.idempotency_key = ref.idempotency_key or None
    error.client_ref = ref.client_ref or None
    return error


def _diagnostic(code: str, message: str, raw: bytes) -> Diagnostic:
    return Diagnostic(code, message, "error", None, raw)
