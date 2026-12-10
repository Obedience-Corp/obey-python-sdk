"""Helpers for the process lane: the fake executable and its call ledger."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Coroutine, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Any, TypeVar

from obey import AsyncClient, AsyncRunStream, Client, Event, Result, StreamFidelity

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
        method = getattr(self.client, name)

        def call(*args: Any, **kwargs: Any) -> Any:
            return self.run(method(*args, **kwargs))

        return call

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
