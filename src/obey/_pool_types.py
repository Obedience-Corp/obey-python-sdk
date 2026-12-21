"""Result and request types for pools, paired machines and usage rollups.

Every document type keeps ``raw``, the CLI document bytes, so fields this
SDK does not model stay reachable. Absent fields decode to their zero value.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

USAGE_ROLLUP_COLUMNS = ("model", "provider", "machine", "member", "agent")


@dataclass(frozen=True, slots=True, kw_only=True)
class PoolMember:
    id: str = ""
    node: str = ""
    runtime: str = ""
    model: str = ""
    endpoint: str = ""
    transport: str = ""
    context: int = 0
    enabled: bool = False
    slots: int = 0
    slots_source: str = ""
    health: str = ""
    health_reason: str = ""
    in_flight: int = 0
    queued: int = 0
    bound_sessions: int = 0
    available_slots: int = 0
    reserved_slots: int = 0
    loaded_context: int = 0
    family: str = ""
    quantization: str = ""
    parameter_size: str = ""
    live_tokens_per_sec: float = 0.0
    live_ttft_millis: int = 0
    live_samples: int = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class PoolStatus:
    name: str = ""
    floor_tokens_per_sec: float = 0.0
    total_slots: int = 0
    in_flight: int = 0
    queued: int = 0
    members: tuple[PoolMember, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class PoolStatusReport:
    """``obey pools status``. ``raw`` is the whole document."""

    schema: str
    version: int
    pools: tuple[PoolStatus, ...]
    raw: bytes


@dataclass(frozen=True, slots=True, kw_only=True)
class Machine:
    """A paired machine. The certificate fingerprint and credential ID stay in ``raw`` only."""

    machine_id: str = ""
    daemon_id: str = ""
    display_name: str = ""
    transport: str = ""
    address: str = ""
    paired_at: datetime | None = None
    expires_at: datetime | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class MachineList:
    schema: str
    version: int
    machines: tuple[Machine, ...]
    raw: bytes


@dataclass(frozen=True, slots=True, kw_only=True)
class MachineStatus:
    """One machine's last observation. ``report`` is the daemon's report as compact JSON
    bytes, uninterpreted, or None when the document has none."""

    machine_id: str = ""
    reachable: bool = False
    error: str = ""
    observed_at: datetime | None = None
    stale: bool = False
    report: bytes | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class MachineStatusReport:
    schema: str
    version: int
    note: str
    machines: tuple[MachineStatus, ...]
    raw: bytes


@dataclass(frozen=True, slots=True, kw_only=True)
class UsageRollupRequest:
    """``since`` and ``until`` are passed to the CLI as written (``24h``, ``7d`` or RFC 3339).
    ``by`` holds columns from ``USAGE_ROLLUP_COLUMNS``. ``fleet`` adds paired machines' usage."""

    since: str = ""
    until: str = ""
    by: tuple[str, ...] = ()
    camp: str = ""
    fleet: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class UsageRow:
    model: str = ""
    provider: str = ""
    machine: str = ""
    member: str = ""
    agent: str = ""
    attempts: int = 0
    tokens_input: int = 0
    tokens_output: int = 0
    cached_tokens: int = 0
    cost_usd_ticks: int = 0
    cost_partial_attempts: int = 0
    usage_incomplete_attempts: int = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class UsageUnavailable:
    machine: str = ""
    reason: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class UsageRollup:
    schema: str
    version: int
    since: datetime | None
    until: datetime | None
    rows: tuple[UsageRow, ...]
    unavailable: tuple[UsageUnavailable, ...]
    raw: bytes
