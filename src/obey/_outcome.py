"""Process outcomes and termination causes shared by the sync and async transports."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from obey._core.result import Outcome

SHUTDOWN_RECORD_OVERHEAD = 64


class Signal(Enum):
    """Non-record results of ``Process.poll``."""

    EOF = "eof"
    TICK = "tick"
    STOPPED = "stopped"


class Canceled(Exception):
    """The caller, the stream or the client canceled the process."""


class DeadlineExceeded(Exception):
    """The caller deadline passed."""


class OutputLimit(Exception):
    """A record or the shutdown spool exceeded its byte limit."""


class RunnerClosed(Exception):
    """The runner was closed before the process started."""


class PipesAbandoned(OSError):
    """Pipes were abandoned after a forced kill because something still held them."""


class Stopped(Exception):
    """Raised by ``Process.next`` when the process was canceled before the queue ended."""

    def __init__(self, cause: BaseException) -> None:
        super().__init__(str(cause))
        self.cause = cause


@dataclass(frozen=True, slots=True)
class ProcessOutcome:
    """How the child ended. ``exit_code`` is -1 for a child ended by a signal, as in Go."""

    exit_code: int
    stderr_tail: str
    cause: BaseException | None = None
    read_error: BaseException | None = None

    def _errors(self) -> tuple[BaseException, ...]:
        return tuple(e for e in (self.cause, self.read_error) if e is not None)

    @property
    def timed_out(self) -> bool:
        return any(isinstance(e, DeadlineExceeded) for e in self._errors())

    @property
    def canceled(self) -> bool:
        return any(isinstance(e, Canceled) for e in self._errors())

    @property
    def output_limit(self) -> bool:
        return any(isinstance(e, OutputLimit) for e in self._errors())

    @property
    def failure(self) -> BaseException | None:
        for e in self._errors():
            if not isinstance(e, Canceled | DeadlineExceeded | OutputLimit):
                return e
        return None

    @property
    def ok(self) -> bool:
        """Go ``Outcome.Err == nil``: no cause, no read error and exit status 0."""
        return not self._errors() and self.exit_code == 0

    @property
    def exit_only(self) -> bool:
        """The only failure is the exit status (Go ``exitOnly``)."""
        return not self._errors() and self.exit_code != 0

    def core(self) -> Outcome:
        return Outcome(
            exit_code=self.exit_code,
            stderr_tail=self.stderr_tail,
            timed_out=self.timed_out,
            canceled=self.canceled,
            output_limit=self.output_limit,
            failure=self.failure,
        )
