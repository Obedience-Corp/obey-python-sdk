"""Machine read-error documents, ported from internal/protocol/read.go."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from obey._core import _json as j
from obey._core.errors import failure


@dataclass(frozen=True, slots=True)
class ReadError:
    schema: str
    version: int
    operation: str
    code: str
    message: str
    camp_id: str
    session_id: str
    turn_id: str
    daemon_code: int | None
    grpc_code: str
    details: Any
    raw: bytes


def decode_read_error(data: bytes, operation: str) -> ReadError:
    """Decode an ``obey.machine.error`` v1 document for ``operation``."""
    o = j.document(j.loads(data), "read error")
    r = ReadError(
        schema=j.string(o, "schema"),
        version=j.number(o, "version"),
        operation=j.string(o, "operation"),
        code=j.string(o, "code"),
        message=j.string(o, "message"),
        camp_id=j.string(o, "campaign_id"),
        session_id=j.string(o, "session_id"),
        turn_id=j.string(o, "turn_id"),
        daemon_code=j.opt_number(o, "daemon_code", j.INT32),
        grpc_code=j.string(o, "grpc_code"),
        details=o.get("details"),
        raw=bytes(data),
    )
    if (
        r.schema != "obey.machine.error"
        or r.version != 1
        or r.operation != operation
        or r.code == ""
        or r.message == ""
    ):
        raise failure("protocol_error", "invalid machine read error")
    return r
