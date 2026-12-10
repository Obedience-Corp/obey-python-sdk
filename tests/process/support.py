"""Helpers for the process lane: the fake executable and its call ledger."""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Coroutine, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Any, TypeVar

from obey import (
    AsyncClient,
    AsyncEventStream,
    AsyncRunStream,
    AsyncSession,
    AsyncTurn,
    Client,
    Event,
    Result,
    StreamFidelity,
)

T = TypeVar("T")

FAKE = Path(__file__).with_name("fake_obey.py")
CORPUS = Path(__file__).parents[1] / "conformance" / "corpus" / "fixtures"


class BlockingStream:
    """``AsyncRunStream`` driven to completion call by call on its client's loop."""

    def __init__(self, loop: asyncio.AbstractEventLoop, stream: AsyncRunStream) -> None:
        self._loop = loop
        self.stream = stream

    @property
    def fidelity(self) -> StreamFidelity:
        return self.stream.fidelity

    def __iter__(self) -> Iterator[Event]:
        return self

    def __next__(self) -> Event:
        try:
            return self._loop.run_until_complete(self.stream.__anext__())
        except StopAsyncIteration:
            raise StopIteration from None

    def result(self) -> Result:
        return self._loop.run_until_complete(self.stream.result())

    def close(self) -> None:
        self._loop.run_until_complete(self.stream.aclose())

    def __enter__(self) -> BlockingStream:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


class BlockingHandle:
    """An ``AsyncSession`` or ``AsyncTurn`` with blocking methods on its client's loop."""

    def __init__(self, loop: asyncio.AbstractEventLoop, handle: Any) -> None:
        self._loop = loop
        self.handle = handle

    def __getattr__(self, name: str) -> Any:
        return blocking(self._loop, getattr(self.handle, name))


class BlockingEvents:
    """``AsyncEventStream`` driven call by call on its client's loop."""

    def __init__(self, loop: asyncio.AbstractEventLoop, stream: AsyncEventStream) -> None:
        self._loop = loop
        self.stream = stream

    def __iter__(self) -> Iterator[Event]:
        return self

    def __next__(self) -> Event:
        try:
            return self._loop.run_until_complete(self.stream.__anext__())
        except StopAsyncIteration:
            raise StopIteration from None

    def close(self) -> None:
        self._loop.run_until_complete(self.stream.aclose())

    def __enter__(self) -> BlockingEvents:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def wrap(loop: asyncio.AbstractEventLoop, value: Any) -> Any:
    if isinstance(value, AsyncSession | AsyncTurn):
        return BlockingHandle(loop, value)
    if isinstance(value, AsyncEventStream):
        return BlockingEvents(loop, value)
    return value


def blocking(loop: asyncio.AbstractEventLoop, attribute: Any) -> Any:
    if not inspect.iscoroutinefunction(attribute):
        return wrap(loop, attribute)

    def call(*args: Any, **kwargs: Any) -> Any:
        return wrap(loop, loop.run_until_complete(attribute(*args, **kwargs)))

    return call


class BlockingAsyncClient:
    """Exposes an ``AsyncClient`` with the sync ``Client`` surface, one private loop each.

    This lets one scenario list run against both clients. Scenarios about
    threads use the sync client only; async-only behavior has its own tests.
    """

    def __init__(self, *args: Any, client: AsyncClient | None = None, **kwargs: Any) -> None:
        self.client = client if client is not None else AsyncClient(*args, **kwargs)
        self.loop = asyncio.new_event_loop()

    @classmethod
    def from_path(cls, **kwargs: Any) -> BlockingAsyncClient:
        return cls(client=AsyncClient.from_path(**kwargs))

    def run(self, coro: Coroutine[Any, Any, T]) -> T:
        return self.loop.run_until_complete(coro)

    def __getattr__(self, name: str) -> Any:
        return blocking(self.loop, getattr(self.client, name))

    def stream_prompt(self, prompt: str, **kwargs: Any) -> BlockingStream:
        return BlockingStream(self.loop, self.run(self.client.stream_prompt(prompt, **kwargs)))

    def close(self) -> None:
        self.run(self.client.aclose())

    def dispose(self) -> None:
        """Close the client and its private loop. The fixture calls this at teardown."""
        if not self.loop.is_closed():
            self.close()
            self.loop.close()

    def __enter__(self) -> BlockingAsyncClient:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


@dataclass
class Fake:
    root: Path
    kind: str = "sync"
    clients: list[Any] = field(default_factory=list)

    @property
    def binary(self) -> Path:
        return self.root / "obey"

    @property
    def ledger_path(self) -> Path:
        return self.root / "ledger.jsonl"

    @property
    def stdin_path(self) -> Path:
        return self.root / "stdin.bin"

    def env(self, **values: str) -> dict[str, str]:
        return {
            "SDK_LEDGER": str(self.ledger_path),
            "SDK_STDIN": str(self.stdin_path),
            "SDK_CORPUS": str(CORPUS),
            **values,
        }

    def client(self, env: dict[str, str] | None = None, **options: Any) -> Any:
        """A ``Client``, or for the async parameter a ``BlockingAsyncClient``."""
        factory = Client if self.kind == "sync" else BlockingAsyncClient
        client = factory(str(self.binary), env=self.env(**(env or {})), **options)
        self.clients.append(client)
        return client

    def from_path(self) -> Any:
        """``Client.from_path`` or ``AsyncClient.from_path`` with the fake's environment."""
        factory = Client if self.kind == "sync" else BlockingAsyncClient
        client = factory.from_path(env=self.env())
        self.clients.append(client)
        return client

    def client_class(self) -> Any:
        return Client if self.kind == "sync" else BlockingAsyncClient

    @property
    def script_path(self) -> Path:
        return self.root / "script.json"

    def script(self, **steps: list[dict[str, Any]]) -> None:
        """Script session commands: keyword ``turn_show`` is the command ``turn show``."""
        self.script_path.write_text(json.dumps({k.replace("_", " "): v for k, v in steps.items()}))

    def session_client(
        self, without: tuple[str, ...] = (), doctor: str | None = None, **options: Any
    ) -> Any:
        """A client whose fake advertises every session protocol and daemon feature
        except the capability keys and feature names in ``without``."""
        features = {name: True for name in SESSION_FEATURES if name not in without}
        env = {
            "SDK_DOCTOR": doctor or session_doctor(without),
            "SDK_FEATURES": json.dumps(features),
            "SDK_SCRIPT": str(self.script_path),
        }
        return self.client(env=env, **options)

    def calls(self) -> list[dict[str, Any]]:
        if not self.ledger_path.exists():
            return []
        return [json.loads(line) for line in self.ledger_path.read_text().splitlines()]

    def commands(self) -> list[str]:
        out = []
        for call in self.calls():
            argv = call["argv"]
            out.append(argv[2] if argv[:1] == ["--socket"] else argv[0])
        return out


def doctor(*run_versions: int, status: bool = True) -> str:
    capabilities: dict[str, Any] = {
        "session_run": {"protocol": "obey.session.run", "versions": list(run_versions)}
    }
    if status:
        capabilities["daemon_status"] = {"protocol": "obey.daemon.status", "versions": [1]}
    return json.dumps(
        {"schema": "obey.doctor", "version": 3, "status": "fail", "capabilities": capabilities}
    )


SESSION_FEATURES = (
    "chat_surfaces",
    "durable_turns",
    "turn_identity",
    "send_acceptance",
    "per_turn_model",
    "cancel_turn",
)
SESSION_PROTOCOLS = {
    "daemon_status": "obey.daemon.status",
    "machine_read_errors": "obey.machine.error",
    "session_create": "obey.session.create",
    "session_send": "obey.session.send",
    "session_attach": "obey.session.attach",
    "session_approve": "obey.session.approve",
    "session_stop": "obey.session.stop",
    "turn_cancel": "obey.turn.cancel",
    "observe": "obey.observe",
}


def session_doctor(without: tuple[str, ...] = ()) -> str:
    capabilities = {
        key: {"protocol": name, "versions": [1]}
        for key, name in SESSION_PROTOCOLS.items()
        if key not in without
    }
    return json.dumps(
        {"schema": "obey.doctor", "version": 3, "status": "fail", "capabilities": capabilities}
    )
