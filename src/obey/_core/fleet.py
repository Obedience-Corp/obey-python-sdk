"""Pool status, paired machine and usage rollup documents and argument lists.

Documents decode like the discovery documents: absent or null is the zero
value, a wrong JSON type is ``protocol_error``, unknown fields are ignored.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from typing import Any, TypeVar

from obey._core import _json as j
from obey._core.discovery import validate_invocation
from obey._core.errors import CoreError, failure
from obey._core.timestamps import parse_rfc3339
from obey._pool_types import (
    USAGE_ROLLUP_COLUMNS,
    Machine,
    MachineList,
    MachineStatus,
    MachineStatusReport,
    PoolMember,
    PoolStatus,
    PoolStatusReport,
    UsageRollup,
    UsageRollupRequest,
    UsageRow,
    UsageUnavailable,
)
from obey.errors import ObeyError

POOLS_STATUS = "obey.pools.status"
MACHINES_LIST = "obey.machines.list"
MACHINES_STATUS = "obey.machines.status"
USAGE_ROLLUP = "obey.usage.rollup"
MACHINE_ERROR = "obey.machine.error"
T = TypeVar("T")


def _float(o: j.Object, key: str) -> float:
    value = o.get(key)
    if value is None:
        return 0.0
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise failure("protocol_error", f"field {key!r} is not a number")
    return float(value)


def _time(o: j.Object, key: str) -> datetime | None:
    value = o.get(key)
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise failure("protocol_error", f"field {key!r} is not a time")
    return parse_rfc3339(value, key)


def _items(o: j.Object, key: str, what: str) -> list[j.Object]:
    return [j.document(item, what) for item in j.array(o, key)]


def _header(data: bytes, name: str) -> j.Object:
    o = j.document(j.loads(data), f"{name} document")
    if j.string(o, "schema") != name or j.number(o, "version") != 1:
        raise failure("protocol_error", f"document is not {name} version 1")
    return o


def _member(m: j.Object) -> PoolMember:
    return PoolMember(
        id=j.string(m, "id"),
        node=j.string(m, "node"),
        runtime=j.string(m, "runtime"),
        model=j.string(m, "model"),
        endpoint=j.string(m, "endpoint"),
        transport=j.string(m, "transport"),
        context=j.number(m, "context"),
        enabled=j.boolean(m, "enabled"),
        slots=j.number(m, "slots"),
        slots_source=j.string(m, "slots_source"),
        health=j.string(m, "health"),
        health_reason=j.string(m, "health_reason"),
        in_flight=j.number(m, "in_flight"),
        queued=j.number(m, "queued"),
        bound_sessions=j.number(m, "bound_sessions"),
        available_slots=j.number(m, "available_slots"),
        reserved_slots=j.number(m, "reserved_slots"),
        loaded_context=j.number(m, "loaded_context"),
        family=j.string(m, "family"),
        quantization=j.string(m, "quantization"),
        parameter_size=j.string(m, "parameter_size"),
        live_tokens_per_sec=_float(m, "live_tps"),
        live_ttft_millis=j.number(m, "live_ttft_ms"),
        live_samples=j.number(m, "live_samples"),
    )


def _pool(p: j.Object) -> PoolStatus:
    warnings = []
    for item in j.array(p, "warnings"):
        if not isinstance(item, str):
            raise failure("protocol_error", "pool warning is not a string")
        warnings.append(item)
    return PoolStatus(
        name=j.string(p, "pool"),
        floor_tokens_per_sec=_float(p, "floor_tokens_per_sec"),
        total_slots=j.number(p, "total_slots"),
        in_flight=j.number(p, "in_flight"),
        queued=j.number(p, "queued"),
        members=tuple(_member(m) for m in _items(p, "members", "pool member")),
        warnings=tuple(warnings),
    )


def decode_pool_status(data: bytes) -> PoolStatusReport:
    o = _header(data, POOLS_STATUS)
    return PoolStatusReport(
        schema=POOLS_STATUS,
        version=1,
        pools=tuple(_pool(p) for p in _items(o, "pools", "pool")),
        raw=bytes(data),
    )


def decode_machine_list(data: bytes) -> MachineList:
    o = _header(data, MACHINES_LIST)
    machines = tuple(
        Machine(
            machine_id=j.string(m, "machine_id"),
            daemon_id=j.string(m, "daemon_id"),
            display_name=j.string(m, "display_name"),
            transport=j.string(m, "transport"),
            address=j.string(m, "address"),
            paired_at=_time(m, "paired_at"),
            expires_at=_time(m, "expires_at"),
        )
        for m in _items(o, "machines", "machine")
    )
    return MachineList(schema=MACHINES_LIST, version=1, machines=machines, raw=bytes(data))


def _report(m: j.Object) -> bytes | None:
    value = m.get("report")
    if value is None:
        return None
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode()


def decode_machine_status(data: bytes) -> MachineStatusReport:
    o = _header(data, MACHINES_STATUS)
    machines = tuple(
        MachineStatus(
            machine_id=j.string(m, "machine_id"),
            reachable=j.boolean(m, "reachable"),
            error=j.string(m, "error"),
            observed_at=_time(m, "observed_at"),
            stale=j.boolean(m, "stale"),
            report=_report(m),
        )
        for m in _items(o, "machines", "machine status")
    )
    return MachineStatusReport(
        schema=MACHINES_STATUS,
        version=1,
        note=j.string(o, "note"),
        machines=machines,
        raw=bytes(data),
    )


def decode_usage_rollup(data: bytes) -> UsageRollup:
    o = _header(data, USAGE_ROLLUP)
    rows = tuple(
        UsageRow(
            model=j.string(r, "model"),
            provider=j.string(r, "provider"),
            machine=j.string(r, "machine"),
            member=j.string(r, "member"),
            agent=j.string(r, "agent"),
            attempts=j.number(r, "attempts"),
            tokens_input=j.number(r, "tokens_input"),
            tokens_output=j.number(r, "tokens_output"),
            cached_tokens=j.number(r, "cached_tokens"),
            cost_usd_ticks=j.number(r, "cost_usd_ticks"),
            cost_partial_attempts=j.number(r, "cost_partial_attempts"),
            usage_incomplete_attempts=j.number(r, "usage_incomplete_attempts"),
        )
        for r in _items(o, "rows", "usage row")
    )
    unavailable = tuple(
        UsageUnavailable(machine=j.string(u, "machine"), reason=j.string(u, "reason"))
        for u in _items(o, "unavailable", "unavailable machine")
    )
    return UsageRollup(
        schema=USAGE_ROLLUP,
        version=1,
        since=_time(o, "since"),
        until=_time(o, "until"),
        rows=rows,
        unavailable=unavailable,
        raw=bytes(data),
    )


def decoded(operation: str, data: bytes, decode: Callable[[bytes], T]) -> T:
    try:
        return decode(data)
    except CoreError as exc:
        error = ObeyError("protocol_error", str(exc), operation=operation, raw_record=bytes(data))
        error.__cause__ = exc
        raise error from exc


def _optional_name(value: Any, label: str, operation: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ObeyError("invalid_options", f"{label} must be a string", operation=operation)
    if value == "":
        return ""
    if value.strip() == "":
        raise ObeyError("invalid_options", f"{label} is blank", operation=operation)
    return value.strip()


def pools_args(name: str | None) -> tuple[str, list[str]]:
    """The requested pool name ('' for all) and the argument list. Raises ObeyError."""
    pool = _optional_name(name, "pool name", "pools")
    return pool, ["pools", "status", *([pool] if pool else []), "--json"]


def machine_status_args(machine_id: str | None) -> tuple[str, list[str]]:
    machine = _optional_name(machine_id, "machine ID", "machine_status")
    return machine, ["machines", "status", *([machine] if machine else []), "--json"]


def usage_rollup_args(request: UsageRollupRequest) -> list[str]:
    """Validate a rollup request and build its argument list. Raises ObeyError."""
    operation = "usage_rollup"
    if not isinstance(request, UsageRollupRequest):
        raise ObeyError(
            "invalid_options", "request must be UsageRollupRequest", operation=operation
        )
    by = request.by
    if isinstance(by, str) or not isinstance(by, tuple | list):
        raise ObeyError("invalid_options", "by must be a sequence of columns", operation=operation)
    for column in by:
        if column not in USAGE_ROLLUP_COLUMNS:
            raise ObeyError(
                "invalid_options",
                f"unknown usage column {column!r}; use {', '.join(USAGE_ROLLUP_COLUMNS)}",
                operation=operation,
            )
    for label, value in (
        ("since", request.since),
        ("until", request.until),
        ("camp", request.camp),
    ):
        if not isinstance(value, str):
            raise ObeyError("invalid_options", f"{label} must be a string", operation=operation)
    args = ["usage", "rollup", "--json"]
    for flag, value in (("--since", request.since), ("--until", request.until)):
        if value:
            args += [flag, value]
    if by:
        args += ["--by", ",".join(by)]
    if request.camp:
        args += ["--campaign", request.camp]
    if request.fleet:
        args.append("--fleet")
    return args


def check_invocation(
    data: bytes, name: str, operation: str, exit_code: int, stderr_tail: str
) -> ObeyError | None:
    """Machine errors and exit status. Schema and version are checked when decoding."""
    try:
        schema = j.string(j.document(j.loads(data), f"{name} document"), "schema")
    except CoreError as exc:
        return ObeyError("protocol_error", str(exc), operation=operation, raw_record=bytes(data))
    if schema == MACHINE_ERROR:
        return validate_invocation(data, name, operation, exit_code, stderr_tail)
    if exit_code != 0:
        return ObeyError(
            "command_error",
            f"exit status {exit_code}",
            operation=operation,
            exit_code=exit_code,
            stderr_tail=stderr_tail,
        )
    return None
