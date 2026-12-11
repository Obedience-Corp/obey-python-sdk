"""Every name in the README's "What you can do" table exists on both clients."""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path

import pytest

import obey

README = Path(__file__).parents[2] / "README.md"
OWNERS = {
    "": (obey.Client, obey.AsyncClient),
    "client": (obey.Client, obey.AsyncClient),
    "session": (obey.Session, obey.AsyncSession),
    "turn": (obey.Turn, obey.AsyncTurn),
}


def table_names() -> list[str]:
    text = README.read_text().split("## What you can do", 1)[1].split("\n## ", 1)[0]
    rows = [line.split("|")[2] for line in text.splitlines() if line.startswith("| ")]
    return [name for row in rows[1:] for name in re.findall(r"`([a-z_.]+)`", row)]


def test_table_is_found() -> None:
    assert len(table_names()) > 20


@pytest.mark.parametrize("name", table_names())
def test_table_name_exists(name: str) -> None:
    if name == "timer_fired":
        assert obey.EventKind.TIMER_FIRED.value == name
        return
    if name == "idempotency_key":
        assert name in {f.name for f in dataclasses.fields(obey.SendOptions)}
        return
    owner, _, method = name.rpartition(".")
    for cls in OWNERS[owner]:
        assert callable(getattr(cls, method)), f"{cls.__name__}.{method}"
