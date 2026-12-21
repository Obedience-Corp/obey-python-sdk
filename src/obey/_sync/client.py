"""The sync client. Operations come from ``obey._ops``; this module runs them
on threads and blocking pipes.
"""

from __future__ import annotations

import atexit
import os
import warnings
import weakref
from collections.abc import Mapping
from types import TracebackType
from typing import Any, TypeVar

from obey._fleet_ops import FleetOps
from obey._ops import (
    Call,
    ClientCore,
    Effect,
    Op,
    Open,
    Poll,
    Rearm,
    deadline_from,
    merge_options,
    start_error,
)
from obey._outcome import Canceled, DeadlineExceeded, ProcessOutcome, RunnerClosed
from obey._pool_types import (
    MachineList,
    MachineStatusReport,
    PoolStatusReport,
    UsageRollup,
    UsageRollupRequest,
)
from obey._run_state import RunState
from obey._session_ops import SessionOps
from obey._sync.process import Process, Runner
from obey._sync.session import EventStream, Session, Turn
from obey._sync.stream import RunStream
from obey._types import (
    Capabilities,
    DaemonStatus,
    Limits,
    ModelCatalog,
    ObserveOptions,
    PreflightRequest,
    ProviderCatalog,
    Readiness,
    Result,
    RunOptions,
    SessionOptions,
    SessionRef,
    TurnRef,
)
from obey.errors import ObeyError

T = TypeVar("T")
_OPEN: weakref.WeakSet[Client] = weakref.WeakSet()


@atexit.register
def _close_at_exit() -> None:
    # Clean up every client before warning, so an error filter on the warning
    # cannot leave a child running.
    unclosed = [client for client in list(_OPEN) if client._at_exit()]
    for client in unclosed:
        client._warn_at_exit()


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
        self._core = ClientCore(
            binary_path,
            camp=camp,
            socket=socket,
            cwd=cwd,
            env=env,
            session_defaults=session_defaults,
            limits=limits,
        )
        self._runner = Runner(self._core.binary, self._core.limits)
        self._sessions = SessionOps(self._core)
        self._fleet = FleetOps(self._core)
        _OPEN.add(self)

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

    def close(self) -> None:
        """Idempotent. Ends this client's children and rejects new operations."""
        _OPEN.discard(self)
        self._core.close()
        self._runner.close()

    def __repr__(self) -> str:
        return f"<obey.Client binary={self._core.binary!r}>"

    def _at_exit(self) -> bool:
        if not self._runner.active():
            return False
        self.close()
        return True

    def _warn_at_exit(self) -> None:
        warnings.warn(f"unclosed {self!r} at exit; closed it", ResourceWarning, stacklevel=1)

    def __del__(self) -> None:
        runner = getattr(self, "_runner", None)
        if runner is not None and runner.active():
            warnings.warn(f"unclosed {self!r} with running children", ResourceWarning, stacklevel=1)

    def __enter__(self) -> Client:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def _start(self, args: tuple[str, ...], stdin: bytes | None, deadline: float | None) -> Process:
        self._core.check_open()
        try:
            return self._runner.start(
                self._core.argv(args),
                cwd=self._core.cwd,
                env=self._core.child_env(),
                stdin=stdin,
                deadline=deadline,
            )
        except (DeadlineExceeded, RunnerClosed, OSError) as exc:
            raise start_error(exc) from exc

    def _effect(self, effect: Effect, handles: list[Process]) -> Any:
        if isinstance(effect, Call):
            return self._call(effect)
        if isinstance(effect, Open):
            handle = self._start(effect.args, None, effect.deadline)
            handles.append(handle)
            return handle
        if isinstance(effect, Poll):
            return effect.handle.poll(effect.timeout)
        if isinstance(effect, Rearm):
            effect.handle.set_deadline(effect.deadline)
            return None
        return effect.handle.finish(Canceled("operation ended"))

    def _call(self, call: Call) -> ProcessOutcome:
        process = self._start(call.args, call.stdin, call.deadline)
        try:
            while (record := process.drain_next()) is not None:
                cause = call.sink.feed(record)
                if cause is not None:
                    process.cancel(cause)
            return process.wait()
        except BaseException:
            # KeyboardInterrupt or an unexpected error: end the child within the
            # grace, as the async client's guard does, instead of at its deadline.
            process.finish(Canceled("operation interrupted"))
            raise

    def _drive(self, op: Op[T]) -> T:
        handles: list[Process] = []
        try:
            effect = next(op)
            while True:
                try:
                    value = self._effect(effect, handles)
                except ObeyError as exc:
                    effect = op.throw(exc)
                else:
                    effect = op.send(value)
        except StopIteration as stop:
            result: T = stop.value
            return result
        finally:
            op.close()
            for handle in handles:
                handle.finish(Canceled("operation ended"))

    def capabilities(self, *, timeout: float | None = None) -> Capabilities:
        """The CLI's advertised protocols, cached per client by executable identity."""
        return self._drive(self._core.capabilities(False, deadline_from(timeout, "capabilities")))

    def refresh_capabilities(self, *, timeout: float | None = None) -> Capabilities:
        return self._drive(self._core.capabilities(True, deadline_from(timeout, "capabilities")))

    def status(self, *, timeout: float | None = None) -> DaemonStatus:
        """The daemon's status and features. Features are read on every call."""
        return self._drive(self._core.status(deadline_from(timeout, "status")))

    def providers(self, *, timeout: float | None = None) -> ProviderCatalog:
        """The daemon's provider profiles and defaults. No provider endpoint is contacted."""
        return self._drive(self._core.providers(timeout))

    def models(self, provider: str, *, timeout: float | None = None) -> ModelCatalog:
        """The provider's model catalog under the daemon's cache policy."""
        return self._drive(self._core.models(provider, False, timeout))

    def refresh_models(self, provider: str, *, timeout: float | None = None) -> ModelCatalog:
        """Ask the daemon for a fresh model catalog snapshot."""
        return self._drive(self._core.models(provider, True, timeout))

    def pools(self, name: str | None = None, *, timeout: float | None = None) -> PoolStatusReport:
        """Pool status: slots, health and live speed per member. Empty name means all pools.

        Needs Obey 0.15.0 or later. Read-only.
        """
        return self._drive(self._fleet.pools(name, timeout))

    def machines(self, *, timeout: float | None = None) -> MachineList:
        """The paired machines. Needs Obey 0.15.0 or later. Read-only."""
        return self._drive(self._fleet.machines(timeout))

    def machine_status(
        self, machine_id: str | None = None, *, timeout: float | None = None
    ) -> MachineStatusReport:
        """What each paired machine last reported. Empty ID means all machines."""
        return self._drive(self._fleet.machine_status(machine_id, timeout))

    def usage_rollup(
        self, request: UsageRollupRequest | None = None, *, timeout: float | None = None
    ) -> UsageRollup:
        """Token and cost totals grouped by model, provider, machine, member or agent."""
        return self._drive(self._fleet.usage_rollup(request or UsageRollupRequest(), timeout))

    def preflight(self, request: PreflightRequest, *, timeout: float | None = None) -> Readiness:
        """Check a provider and model before running. A snapshot, not a reservation."""
        return self._drive(self._core.preflight(request, timeout))

    def create_session(
        self,
        *,
        timeout: float | None = None,
        options: SessionOptions | None = None,
        **fields: Any,
    ) -> Session:
        """Create a daemon-owned session. Never retried; it outlives this client.

        If creation fails after the daemon reported an identity, the error's
        ``session`` names it.
        """
        call = merge_options(options, SessionOptions, fields, "session.create")
        deadline = deadline_from(timeout, "session.create")
        return Session(self, self._drive(self._sessions.create_session(call, deadline)))

    def open_session(self, ref: SessionRef, *, timeout: float | None = None) -> Session:
        """Reopen a session by its exact camp and session IDs."""
        deadline = deadline_from(timeout, "session.open")
        return Session(self, self._drive(self._sessions.open_session(ref, deadline)))

    def open_turn(self, ref: TurnRef, *, timeout: float | None = None) -> Turn:
        """Reopen an accepted turn by reference, checking that it exists."""
        deadline = deadline_from(timeout, "turn.open")
        return Turn(self, self._drive(self._sessions.open_turn(ref, deadline)), None)

    def observe(
        self,
        *,
        timeout: float | None = None,
        options: ObserveOptions | None = None,
        **fields: Any,
    ) -> EventStream:
        """Stream activity across a camp's sessions. Closing it detaches only."""
        call = merge_options(options, ObserveOptions, fields, "observe")
        deadline = deadline_from(timeout, "observe")
        spec = self._drive(self._sessions.observe(call, deadline))
        return EventStream.start(self, spec, deadline)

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
        launch = self._drive(self._core.launch_run(prompt, timeout, options, fields))
        process = self._start(launch.args, launch.stdin, launch.deadline)
        return RunStream(process, RunState(launch.builder, launch.fidelity))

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
