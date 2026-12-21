"""Read-only pool, paired machine and usage operations, written once for both clients.

They follow the discovery calls: the capabilities-only handshake first, then
the command, which here takes only ``--json``.
"""

from __future__ import annotations

import time

from obey._core import fleet
from obey._core.discovery import CAPABILITIES_ONLY_ARGS, capability_gate
from obey._ops import ClientCore, Op, bounded, deadline_from
from obey._pool_types import (
    MachineList,
    MachineStatusReport,
    PoolStatusReport,
    UsageRollup,
    UsageRollupRequest,
)
from obey.errors import ObeyError, error_for


class FleetOps:
    def __init__(self, core: ClientCore) -> None:
        self.c = core

    def _read(
        self, key: str, name: str, operation: str, args: list[str], timeout: float | None
    ) -> Op[bytes]:
        self.c.check_open()
        deadline = bounded(deadline_from(timeout, operation))
        cap_data, cap_out = yield from self.c.finite_document(
            CAPABILITIES_ONLY_ARGS, None, operation, deadline
        )
        gate = capability_gate(
            cap_data,
            exit_code=cap_out.exit_code,
            stderr_tail=cap_out.stderr_tail,
            key=key,
            name=name,
            operation=operation,
        )
        if gate is not None:
            raise gate
        if deadline - time.monotonic() <= 0:
            raise error_for("timeout", "deadline exceeded", operation=operation)
        data, out = yield from self.c.finite_document(args, None, operation, deadline)
        error = fleet.check_invocation(data, name, operation, out.exit_code, out.stderr_tail)
        if error is not None:
            raise error
        return data

    def pools(self, name: str | None, timeout: float | None) -> Op[PoolStatusReport]:
        self.c.check_open()
        pool, args = fleet.pools_args(name)
        data = yield from self._read("pools_status", fleet.POOLS_STATUS, "pools", args, timeout)
        report = fleet.decoded("pools", data, fleet.decode_pool_status)
        if pool and any(p.name != pool for p in report.pools):
            raise ObeyError("scope_mismatch", operation="pools", raw_record=bytes(data))
        return report

    def machines(self, timeout: float | None) -> Op[MachineList]:
        self.c.check_open()
        data = yield from self._read(
            "machines_list",
            fleet.MACHINES_LIST,
            "machines",
            ["machines", "list", "--json"],
            timeout,
        )
        return fleet.decoded("machines", data, fleet.decode_machine_list)

    def machine_status(
        self, machine_id: str | None, timeout: float | None
    ) -> Op[MachineStatusReport]:
        self.c.check_open()
        machine, args = fleet.machine_status_args(machine_id)
        data = yield from self._read(
            "machines_status", fleet.MACHINES_STATUS, "machine_status", args, timeout
        )
        report = fleet.decoded("machine_status", data, fleet.decode_machine_status)
        if machine and any(m.machine_id != machine for m in report.machines):
            raise ObeyError("scope_mismatch", operation="machine_status", raw_record=bytes(data))
        return report

    def usage_rollup(self, request: UsageRollupRequest, timeout: float | None) -> Op[UsageRollup]:
        self.c.check_open()
        args = fleet.usage_rollup_args(request)
        data = yield from self._read(
            "usage_rollup", fleet.USAGE_ROLLUP, "usage_rollup", args, timeout
        )
        return fleet.decoded("usage_rollup", data, fleet.decode_usage_rollup)
