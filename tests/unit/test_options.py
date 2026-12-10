"""Option keywords and objects are checked before anything is spawned.

An unknown keyword or an options object of the wrong type raises ``ObeyError``
with code ``invalid_options``, as other invalid options do.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable
from typing import Any

import pytest

from obey import (
    AsyncClient,
    AsyncSession,
    AttachOptions,
    Client,
    ObeyError,
    RunOptions,
    Session,
    SessionOptions,
    SessionRef,
)
from obey._ops import merge_options

REF = SessionRef("c1", "s1")


def sync_calls(c: Client) -> dict[str, Callable[..., Any]]:
    s = Session(c, REF)
    return {
        "session.create": c.create_session,
        "run": lambda **kw: c.run_prompt("hi", **kw),
        "observe": c.observe,
        "session.send": lambda **kw: s.send("hi", **kw),
        "session.attach": s.attach,
    }


@pytest.mark.parametrize(
    "operation", ["session.create", "run", "observe", "session.send", "session.attach"]
)
def test_unknown_keyword_is_invalid_options(operation: str) -> None:
    call = sync_calls(Client(sys.executable))[operation]
    with pytest.raises(ObeyError) as caught:
        call(bogus=1)
    assert caught.value.code == "invalid_options"
    assert caught.value.operation == operation
    assert "bogus" in str(caught.value)


@pytest.mark.parametrize(
    ("operation", "wrong"),
    [
        ("session.create", AttachOptions()),
        ("run", "provider=p"),
        ("observe", SessionOptions()),
        ("session.send", RunOptions()),
        ("session.attach", 5),
    ],
)
def test_wrong_options_type_is_invalid_options(operation: str, wrong: Any) -> None:
    call = sync_calls(Client(sys.executable))[operation]
    with pytest.raises(ObeyError) as caught:
        call(options=wrong)
    assert caught.value.code == "invalid_options"


def test_async_unknown_keyword_is_invalid_options() -> None:
    async def scenario() -> list[str]:
        codes = []
        async with AsyncClient(sys.executable) as c:
            s = AsyncSession(c, REF)
            for call in (
                lambda: c.create_session(bogus=1),
                lambda: c.run_prompt("hi", bogus=1),
                lambda: s.send("hi", bogus=1),
                lambda: s.attach(bogus=1),
                lambda: c.observe(bogus=1),
            ):
                try:
                    await call()
                except ObeyError as exc:
                    codes.append(exc.code)
        return codes

    assert asyncio.run(scenario()) == ["invalid_options"] * 5


def test_known_keywords_still_merge() -> None:
    merged = merge_options(RunOptions(provider="p"), RunOptions, {"model": "m"}, "run")
    assert (merged.provider, merged.model) == ("p", "m")
    assert merge_options(None, AttachOptions, {}, "session.attach") == AttachOptions()
