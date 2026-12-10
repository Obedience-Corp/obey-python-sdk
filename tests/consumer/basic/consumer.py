"""A standalone consumer that imports only the public ``obey`` package.

The consumer lane installs the built wheel into a fresh venv, type checks this
file in strict mode and runs it against the fake ``obey`` executable. The same
steps run through ``Client`` and ``AsyncClient`` and must agree.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from obey import (
    AsyncClient,
    Client,
    EventKind,
    ObeyError,
    PreflightRequest,
    Readiness,
    Result,
    SessionOptions,
)

DEFAULTS = SessionOptions(provider="p", model="m")


def summary(
    supported: bool, result: Result, kinds: list[EventKind], code: str, readiness: Readiness
) -> dict[str, object]:
    return {
        "run_v1_supported": supported,
        "text": result.text,
        "session_id": result.session.session_id,
        "first_event": kinds[0].value,
        "events": len(kinds),
        "blank_prompt": code,
        "ready": readiness.ready,
    }


def with_client(binary: str) -> dict[str, object]:
    with Client(binary, session_defaults=DEFAULTS) as client:
        capabilities = client.capabilities()
        result = client.run_prompt("hello")
        with client.stream_prompt("hello") as stream:
            kinds = [event.kind for event in stream]
        try:
            client.run_prompt(" ")
            code = "none"
        except ObeyError as error:
            code = error.code
        readiness = client.preflight(PreflightRequest(provider="profile-a", model="model-a"))
    supported = capabilities.supports("session_run", "obey.session.run", 1)
    return summary(supported, result, kinds, code, readiness)


async def with_async_client(binary: str) -> dict[str, object]:
    async with AsyncClient(binary, session_defaults=DEFAULTS) as client:
        capabilities = await client.capabilities()
        result = await client.run_prompt("hello")
        async with await client.stream_prompt("hello") as stream:
            kinds = [event.kind async for event in stream]
        try:
            await client.run_prompt(" ")
            code = "none"
        except ObeyError as error:
            code = error.code
        readiness = await client.preflight(PreflightRequest(provider="profile-a", model="model-a"))
    supported = capabilities.supports("session_run", "obey.session.run", 1)
    return summary(supported, result, kinds, code, readiness)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", required=True)
    binary = parser.parse_args().binary
    sync = with_client(binary)
    async_ = asyncio.run(with_async_client(binary))
    print(json.dumps({"sync": sync, "async": async_}, sort_keys=True))
    expected = {
        "run_v1_supported": True,
        "text": "Done",
        "session_id": "s1",
        "first_event": "session_created",
        "events": sync["events"],
        "blank_prompt": "invalid_input",
        "ready": True,
    }
    if sync != expected or async_ != sync:
        print("consumer results differ from the expected outcome", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
