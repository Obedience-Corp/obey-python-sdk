"""The async client. Operations come from ``obey._ops``, the same generators
the sync client drives; this module runs them on asyncio subprocesses.
"""

from __future__ import annotations

import asyncio
import atexit
import os
import warnings
import weakref
from collections.abc import Mapping
from types import TracebackType
from typing import Any, TypeVar

from obey._async.process import AsyncProcess, AsyncRunner
from obey._async.session import AsyncEventStream, AsyncSession, AsyncTurn
from obey._async.stream import AsyncRunStream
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
_OPEN: weakref.WeakSet[AsyncClient] = weakref.WeakSet()


@atexit.register
def _close_at_exit() -> None:
    # Clean up every client before warning, so an error filter on the warning
    # cannot leave a child running.
    unclosed = [client for client in list(_OPEN) if client._at_exit()]
    for client in unclosed:
        client._warn_at_exit()


class AsyncClient:
    """The async counterpart of ``Client``, with the same methods as coroutines.

    Bound to the event loop that first uses it. Construction makes no daemon or
    provider call. ``aclose()`` ends this client's child processes; it never
    signals the daemon or stops a session. Cancelling a task inside a call
    shuts the child down gracefully, then re-raises ``CancelledError``.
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
        self._runner = AsyncRunner(self._core.binary, self._core.limits, repr(self))
        self._sessions = SessionOps(self._core)
        self._fleet = FleetOps(self._core)
        _OPEN.add(self)
        self._loop: asyncio.AbstractEventLoop | None = None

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
    ) -> AsyncClient:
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

    async def aclose(self) -> None:
        """Idempotent. Ends this client's children and rejects new operations."""
        _OPEN.discard(self)
        self._core.close()
        await self._runner.close()

    def __repr__(self) -> str:
        return f"<obey.AsyncClient binary={self._core.binary!r}>"

    def _at_exit(self) -> bool:
        # No event loop runs at interpreter exit, so the graceful shutdown cannot.
        if not self._runner.active():
            return False
        self._runner.kill_all()
        return True

    def _warn_at_exit(self) -> None:
        warnings.warn(
            f"unclosed {self!r} at exit; killed its children", ResourceWarning, stacklevel=1
        )

    def __del__(self) -> None:
        runner = getattr(self, "_runner", None)
        if runner is not None and runner.active():
            warnings.warn(f"unclosed {self!r} with running children", ResourceWarning, stacklevel=1)

    async def __aenter__(self) -> AsyncClient:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    def _bind(self) -> None:
        loop = asyncio.get_running_loop()
        if self._loop is None:
            self._loop = loop
        elif self._loop is not loop:
            raise RuntimeError("AsyncClient is bound to the event loop that first used it")

    async def _start(
        self, args: tuple[str, ...], stdin: bytes | None, deadline: float | None
    ) -> AsyncProcess:
        self._bind()
        self._core.check_open()
        try:
            return await self._runner.start(
                self._core.argv(args),
                cwd=self._core.cwd,
                env=self._core.child_env(),
                stdin=stdin,
                deadline=deadline,
            )
        except (DeadlineExceeded, RunnerClosed, OSError) as exc:
            raise start_error(exc) from exc

    async def _effect(self, effect: Effect, handles: list[AsyncProcess]) -> Any:
        if isinstance(effect, Call):
            return await self._call(effect)
        if isinstance(effect, Open):
            handle = await self._start(effect.args, None, effect.deadline)
            handles.append(handle)
            return handle
        if isinstance(effect, Poll):
            process: AsyncProcess = effect.handle
            return await process.guard(process.poll(effect.timeout))
        if isinstance(effect, Rearm):
            effect.handle.set_deadline(effect.deadline)
            return None
        return await effect.handle.finish(Canceled("operation ended"))

    async def _call(self, call: Call) -> ProcessOutcome:
        process = await self._start(call.args, call.stdin, call.deadline)

        async def collect() -> ProcessOutcome:
            while (record := await process.drain_next()) is not None:
                cause = call.sink.feed(record)
                if cause is not None:
                    process.cancel(cause)
            return await process.wait()

        outcome: ProcessOutcome = await process.guard(collect())
        return outcome

    async def _drive(self, op: Op[T]) -> T:
        self._bind()
        handles: list[AsyncProcess] = []
        try:
            effect = next(op)
            while True:
                try:
                    value = await self._effect(effect, handles)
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
                await asyncio.shield(handle.finish(Canceled("operation ended")))

    async def capabilities(self, *, timeout: float | None = None) -> Capabilities:
        """The CLI's advertised protocols, cached per client by executable identity."""
        return await self._drive(
            self._core.capabilities(False, deadline_from(timeout, "capabilities"))
        )

    async def refresh_capabilities(self, *, timeout: float | None = None) -> Capabilities:
        return await self._drive(
            self._core.capabilities(True, deadline_from(timeout, "capabilities"))
        )

    async def status(self, *, timeout: float | None = None) -> DaemonStatus:
        """The daemon's status and features. Features are read on every call."""
        return await self._drive(self._core.status(deadline_from(timeout, "status")))

    async def providers(self, *, timeout: float | None = None) -> ProviderCatalog:
        """The daemon's provider profiles and defaults. No provider endpoint is contacted."""
        return await self._drive(self._core.providers(timeout))

    async def models(self, provider: str, *, timeout: float | None = None) -> ModelCatalog:
        """The provider's model catalog under the daemon's cache policy."""
        return await self._drive(self._core.models(provider, False, timeout))

    async def refresh_models(self, provider: str, *, timeout: float | None = None) -> ModelCatalog:
        """Ask the daemon for a fresh model catalog snapshot."""
        return await self._drive(self._core.models(provider, True, timeout))

    async def pools(
        self, name: str | None = None, *, timeout: float | None = None
    ) -> PoolStatusReport:
        """Pool status: slots, health and live speed per member. Empty name means all pools.

        Needs Obey 0.15.0 or later. Read-only.
        """
        return await self._drive(self._fleet.pools(name, timeout))

    async def machines(self, *, timeout: float | None = None) -> MachineList:
        """The paired machines. Needs Obey 0.15.0 or later. Read-only."""
        return await self._drive(self._fleet.machines(timeout))

    async def machine_status(
        self, machine_id: str | None = None, *, timeout: float | None = None
    ) -> MachineStatusReport:
        """What each paired machine last reported. Empty ID means all machines."""
        return await self._drive(self._fleet.machine_status(machine_id, timeout))

    async def usage_rollup(
        self, request: UsageRollupRequest | None = None, *, timeout: float | None = None
    ) -> UsageRollup:
        """Token and cost totals grouped by model, provider, machine, member or agent."""
        return await self._drive(self._fleet.usage_rollup(request or UsageRollupRequest(), timeout))

    async def preflight(
        self, request: PreflightRequest, *, timeout: float | None = None
    ) -> Readiness:
        """Check a provider and model before running. A snapshot, not a reservation."""
        return await self._drive(self._core.preflight(request, timeout))

    async def create_session(
        self,
        *,
        timeout: float | None = None,
        options: SessionOptions | None = None,
        **fields: Any,
    ) -> AsyncSession:
        """Create a daemon-owned session. Never retried; it outlives this client."""
        call = merge_options(options, SessionOptions, fields, "session.create")
        deadline = deadline_from(timeout, "session.create")
        ref = await self._drive(self._sessions.create_session(call, deadline))
        return AsyncSession(self, ref)

    async def open_session(self, ref: SessionRef, *, timeout: float | None = None) -> AsyncSession:
        """Reopen a session by its exact camp and session IDs."""
        deadline = deadline_from(timeout, "session.open")
        return AsyncSession(self, await self._drive(self._sessions.open_session(ref, deadline)))

    async def open_turn(self, ref: TurnRef, *, timeout: float | None = None) -> AsyncTurn:
        """Reopen an accepted turn by reference, checking that it exists."""
        deadline = deadline_from(timeout, "turn.open")
        return AsyncTurn(self, await self._drive(self._sessions.open_turn(ref, deadline)), None)

    async def observe(
        self,
        *,
        timeout: float | None = None,
        options: ObserveOptions | None = None,
        **fields: Any,
    ) -> AsyncEventStream:
        """Stream activity across a camp's sessions. Closing it detaches only."""
        call = merge_options(options, ObserveOptions, fields, "observe")
        deadline = deadline_from(timeout, "observe")
        spec = await self._drive(self._sessions.observe(call, deadline))
        return await AsyncEventStream.start(self, spec, deadline)

    async def stream_prompt(
        self,
        prompt: str,
        *,
        timeout: float | None = None,
        options: RunOptions | None = None,
        **fields: Any,
    ) -> AsyncRunStream:
        """Start a one-shot run and return its event stream.

        ``timeout`` is the caller deadline in seconds; it ends the child, not
        daemon work. Run option fields may be passed as keywords; they override
        ``options``, which are merged over the client's ``session_defaults``.
        """
        launch = await self._drive(self._core.launch_run(prompt, timeout, options, fields))
        process = await self._start(launch.args, launch.stdin, launch.deadline)
        return AsyncRunStream(process, RunState(launch.builder, launch.fidelity))

    async def run_prompt(
        self,
        prompt: str,
        *,
        timeout: float | None = None,
        options: RunOptions | None = None,
        **fields: Any,
    ) -> Result:
        """Run a prompt to completion. Raises ``ObeyError`` with ``partial`` on failure."""
        stream = await self.stream_prompt(prompt, timeout=timeout, options=options, **fields)
        try:
            return await stream.result()
        finally:
            await stream.aclose()
