from __future__ import annotations

import json
from typing import Any

import pytest

from obey._core.argv import go_blank
from obey._core.envelope import Envelope
from obey._core.errors import CoreError
from obey._core.machine import MachineCollector, decode_status, full_uuid
from obey._types import TurnRef

PING = {
    "protocol": "obey.daemon.status",
    "version": 1,
    "type": "event",
    "payload_type": "local.v1.PingResponse",
    "payload": {"version": "1.2.3", "hostname": "h", "capabilities": {"chat_surfaces": True}},
}
TERMINAL = {
    "protocol": "obey.daemon.status",
    "version": 1,
    "type": "terminal",
    "status": "completed",
    "outcome": "rpc_completed",
    "cleanup": "not_owned",
}


def raw(record: dict[str, Any]) -> bytes:
    return json.dumps(record).encode()


def test_status_collector_keeps_ping_and_terminal() -> None:
    collector = MachineCollector("obey.daemon.status", TurnRef("", "", ""))
    collector.add(raw(PING))
    collector.add(raw(TERMINAL))
    assert collector.finish(0) is None
    assert [r.type for r in collector.records] == ["event", "terminal"]
    status = decode_status(collector.records[0])
    assert (status.version, status.hostname) == ("1.2.3", "h")
    assert dict(status.features) == {"chat_surfaces": True}
    assert status.raw == raw(PING)


def test_duplicate_finite_response_is_a_protocol_error() -> None:
    collector = MachineCollector("obey.daemon.status", TurnRef("", "", ""))
    collector.add(raw(PING))
    with pytest.raises(CoreError) as caught:
        collector.add(raw(PING))
    assert caught.value.code == "protocol_error"
    assert collector.invalid_raw == raw(PING)
    assert collector.finish(0) is caught.value


def test_missing_terminal_fails_finish() -> None:
    collector = MachineCollector("obey.daemon.status", TurnRef("", "", ""))
    collector.add(raw(PING))
    error = collector.finish(0)
    assert error is not None
    assert error.code == "protocol_error"


@pytest.mark.parametrize(
    ("payload", "features", "present"),
    [
        (None, {}, False),
        ({}, {}, False),
        (
            {"capabilities": {"a": True, "b": False, "c": "yes", "d": None}},
            {"a": True, "b": False, "d": False},
            True,
        ),
    ],
)
def test_status_projection_follows_go_unmarshal(
    payload: Any, features: dict[str, bool], present: bool
) -> None:
    status = decode_status(Envelope(payload=payload))
    assert dict(status.features) == features
    assert status.capabilities_present is present


@pytest.mark.parametrize(
    "payload",
    [[], "x", {"version": 1}, {"hostname": True}, {"capabilities": []}],
)
def test_status_projection_rejects_wrong_types(payload: Any) -> None:
    with pytest.raises(CoreError) as caught:
        decode_status(Envelope(payload=payload))
    assert caught.value.code == "protocol_error"


def test_status_projection_needs_the_ping_record() -> None:
    with pytest.raises(CoreError):
        decode_status(None)


def test_go_blank_matches_unicode_is_space() -> None:
    assert go_blank("")
    assert go_blank(" \t\n\v\f\r\x85\xa0\u2000\u200a\u3000")
    assert not go_blank("\x1c")
    assert not go_blank("\u200b")
    assert not go_blank(" x ")


def test_full_uuid() -> None:
    assert full_uuid("0123abcd-0000-4000-8000-ABCDEF012345")
    assert not full_uuid("c1")
    assert not full_uuid("0123abcd-0000-4000-8000-ABCDEF01234g")
