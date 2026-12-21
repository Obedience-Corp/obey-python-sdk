"""Public value types. All are frozen; collections are tuples or read-only mappings."""

from __future__ import annotations

import math
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from types import MappingProxyType
from typing import Any

_EMPTY: Mapping[str, Any] = MappingProxyType({})


def frozen_mapping(value: Mapping[str, Any] | None) -> Mapping[str, Any]:
    if not value:
        return _EMPTY
    return MappingProxyType(dict(value))


class TurnStatus(StrEnum):
    QUEUED = "TURN_QUEUED"
    RUNNING = "TURN_RUNNING"
    COMPLETED = "TURN_COMPLETED"
    FAILED = "TURN_FAILED"
    CANCELLED = "TURN_CANCELLED"
    RECOVERY_REQUIRED = "TURN_RECOVERY_REQUIRED"
    HISTORICAL_UNKNOWN = "TURN_HISTORICAL_UNKNOWN"


class CleanupDisposition(StrEnum):
    NOT_OWNED = "not_owned"
    STOPPED = "stopped"
    STOP_FAILED = "stop_failed"
    UNKNOWN = "unknown"


class StreamFidelity(StrEnum):
    FINAL_ONLY = "final_only"
    LIVE = "live"


class EventKind(StrEnum):
    UNKNOWN = "unknown"
    SESSION_CREATED = "session_created"
    ERROR = "error"
    TERMINAL = "terminal"
    COMPLETION = "completion"
    MESSAGE_DELTA = "message_delta"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    APPROVAL = "approval"
    RECEIPT = "receipt"
    MARKER = "marker"
    BACKFILL = "backfill"
    ACTIVITY = "activity"
    DROP = "drop"
    TIMER_FIRED = "timer_fired"


def cleanup_disposition(value: str) -> CleanupDisposition | str:
    try:
        return CleanupDisposition(value)
    except ValueError:
        return value


@dataclass(frozen=True, slots=True)
class ProtocolVersion:
    name: str
    version: int


@dataclass(frozen=True, slots=True)
class SessionRef:
    camp_id: str
    session_id: str


@dataclass(frozen=True, slots=True)
class TurnRef:
    camp_id: str
    session_id: str
    turn_id: str
    idempotency_key: str = ""
    client_ref: str = ""

    @property
    def session(self) -> SessionRef:
        return SessionRef(self.camp_id, self.session_id)


@dataclass(frozen=True, slots=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    latency: timedelta = timedelta(0)
    complete: bool | None = None
    cost_usd_ticks: int | None = None
    cost_is_partial: bool | None = None


@dataclass(frozen=True, slots=True)
class Diagnostic:
    code: str
    message: str
    severity: str
    daemon_code: int | None = None
    details: Any = None


@dataclass(frozen=True, slots=True)
class Result:
    text: str = ""
    session: SessionRef = SessionRef("", "")
    turn_id: str = ""
    usage: Usage = Usage()
    protocol: ProtocolVersion = ProtocolVersion("", 0)
    cleanup: CleanupDisposition | str = CleanupDisposition.UNKNOWN
    diagnostics: tuple[Diagnostic, ...] = ()
    output_source: str = ""
    output_fidelity: str = ""
    high_water_sequence: int | None = None
    requested_session_id: str = ""
    observed_session_id: str = ""
    pool_member: str = ""
    node: str = ""


@dataclass(frozen=True, slots=True)
class Acceptance:
    ref: TurnRef
    status: TurnStatus | str
    queue_position: int | None
    deduplicated: bool
    raw: Any = None


@dataclass(frozen=True, slots=True)
class TurnState:
    ref: TurnRef
    status: TurnStatus | str
    version: int = 0
    queue_position: int | None = None
    requested_provider: str = ""
    requested_model: str = ""
    requested_mode: str = ""
    latest_attempt_id: str = ""
    recovery_required: bool = False
    recovery_reason: str = ""
    usage: Usage = Usage()
    error_code: str = ""
    error_message: str = ""
    raw: bytes = b""


@dataclass(frozen=True, slots=True)
class Completion:
    text: str
    model: str = ""
    stop_reason: str = ""
    usage: Usage = Usage()
    pool_member: str = ""
    node: str = ""


@dataclass(frozen=True, slots=True)
class MessageDelta:
    text: str
    content_kind: str


@dataclass(frozen=True, slots=True)
class ToolCall:
    call_id: str
    name: str
    arguments: str


@dataclass(frozen=True, slots=True)
class ToolResult:
    call_id: str
    content: str
    error: str
    success: bool | None


@dataclass(frozen=True, slots=True)
class Terminal:
    status: str
    outcome: str
    cleanup: CleanupDisposition | str


@dataclass(frozen=True, slots=True)
class Approval:
    session: SessionRef
    call_id: str
    tool_name: str
    arguments: str
    requested_at: datetime | None = None
    expires_at: datetime | None = None
    raw: Any = None


@dataclass(frozen=True, slots=True)
class QueuedTurn:
    turn_id: str
    position: int
    status: TurnStatus | str
    version: int
    client_ref: str
    preview: str


@dataclass(frozen=True, slots=True)
class AttachMarker:
    type: str
    high_water_sequence: int
    current_turn_id: str
    current_turn_status: TurnStatus | str
    current_attempt_id: str
    queue: tuple[QueuedTurn, ...]
    recovery_required: bool
    recovery_reason: str
    snapshot_version: int
    pending_approvals: tuple[Approval, ...]


@dataclass(frozen=True, slots=True)
class TranscriptEntry:
    id: str
    session: SessionRef
    sequence: int
    activity_type: str = ""
    timestamp: datetime | None = None
    actor: str = ""
    kind: str = ""
    content: str = ""
    tool_name: str = ""
    tool_call_id: str = ""
    error: str = ""
    turn_id: str = ""
    attempt_id: str = ""
    success: bool | None = None
    metadata: Any = None
    raw: Any = None


@dataclass(frozen=True, slots=True)
class TranscriptPage:
    entries: tuple[TranscriptEntry, ...]
    next_cursor: str
    has_more: bool
    raw: bytes = b""


@dataclass(frozen=True, slots=True)
class ActivityHistoryEvent:
    id: str
    session: SessionRef
    group_id: str
    sequence: int
    kind: str
    message: str
    activity_type: str
    old_status: str
    new_status: str
    metadata: str
    timestamp: str
    raw: Any = None


@dataclass(frozen=True, slots=True)
class ActivityHistoryPage:
    entries: tuple[ActivityHistoryEvent, ...]
    next_cursor: str
    has_more: bool
    raw: Any = None


@dataclass(frozen=True, slots=True)
class TimerFired:
    timer_id: str
    label: str
    due_at: datetime
    late: timedelta
    repeats_left: int
    prompt: str


@dataclass(frozen=True, slots=True)
class Timer:
    """A pending timer the session's model set (``Session.timers``).

    ``length`` is the countdown it was set with, zero for a clock time.
    ``every`` is the repeat interval and ``repeats_left`` counts the next
    firing too; both are zero when it does not repeat. ``raw`` is the parsed
    timer object.
    """

    timer_id: str
    label: str
    due_at: datetime
    length: timedelta
    has_prompt: bool
    every: timedelta
    repeats_left: int
    raw: Any = None


@dataclass(frozen=True, slots=True)
class Event:
    kind: EventKind
    protocol: ProtocolVersion
    payload_type: str = ""
    session: SessionRef = SessionRef("", "")
    turn_id: str = ""
    requested_session_id: str = ""
    observed_session_id: str = ""
    target_turn_id: str = ""
    call_id: str = ""
    decision_indeterminate: bool = False
    output_source: str = ""
    output_fidelity: str = ""
    high_water_sequence: int | None = None
    durable_sequence: int | None = None
    raw_record: bytes = b""
    raw_payload: Any = None
    completion: Completion | None = None
    delta: MessageDelta | None = None
    tool_call: ToolCall | None = None
    tool_result: ToolResult | None = None
    approval: Approval | None = None
    receipt: Acceptance | None = None
    marker: AttachMarker | None = None
    backfill: TranscriptEntry | None = None
    history: ActivityHistoryPage | None = None
    dropped_count: int | None = None
    diagnostic: Diagnostic | None = None
    terminal: Terminal | None = None
    timer_fired: TimerFired | None = None


@dataclass(frozen=True, slots=True)
class ProtocolSupport:
    protocol: str
    versions: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class Capabilities:
    schema: str
    report_version: int
    protocols: Mapping[str, ProtocolSupport]
    health_status: str
    raw: bytes
    diagnostics: tuple[Diagnostic, ...] = ()

    def supports(self, key: str, protocol: str, version: int) -> bool:
        support = self.protocols.get(key)
        return support is not None and support.protocol == protocol and version in support.versions


@dataclass(frozen=True, slots=True)
class DaemonStatus:
    """The daemon's Ping response. ``features`` holds the boolean daemon capabilities.

    ``raw`` is the CLI record that carried the response.
    """

    version: str
    hostname: str
    capabilities_present: bool
    features: Mapping[str, bool]
    raw: bytes


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionOptions:
    provider: str = ""
    model: str = ""
    camp: str = ""
    working_directory: str = ""
    agent: str = ""
    agent_profile: str = ""
    mode: str = ""
    reasoning_effort: str = ""
    festival_id: str = ""
    task_id: str = ""
    config: Mapping[str, Any] | None = None
    timer_owner: str = ""
    timer_prompts_to_client: bool = False
    min_context: int = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class RunOptions(SessionOptions):
    files: tuple[str, ...] = ()
    run_timeout: float | None = None
    require_live_events: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class SendOptions:
    """Options for ``Session.send``. Empty values select the daemon's defaults."""

    mode: str = ""
    model: str = ""
    client_ref: str = ""
    idempotency_key: str = ""
    files: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class AttachOptions:
    from_sequence: int = 0
    backfill_limit: int = 0
    no_backfill: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class ObserveOptions:
    camp: str = ""
    session_ids: tuple[str, ...] = ()
    follow: bool = False
    tail: int = 0
    cursor: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class TranscriptOptions:
    cursor: str = ""
    page_size: int = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class ApprovalDecision:
    call_id: str
    approve: bool
    reason: str = ""


@dataclass(frozen=True, slots=True)
class CancelResult:
    """The acknowledged disposition; the provider may exit after it."""

    status: TurnStatus | str
    state: TurnState | None = None


DEFAULT_BYTES = 64 << 20
# The longest wait a thread or asyncio timer accepts, and within Go's time.Duration.
MAX_WAIT_SECONDS = min(threading.TIMEOUT_MAX, ((1 << 63) - 1) / 1e9)


def check_seconds(value: object, name: str) -> None:
    """Raises ValueError unless ``value`` is a finite number from 0 to MAX_WAIT_SECONDS."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{name} must be a number of seconds")
    if math.isnan(value) or value < 0:
        raise ValueError(f"negative {name}")
    if value > MAX_WAIT_SECONDS:
        raise ValueError(f"{name} exceeds {MAX_WAIT_SECONDS:.0f} seconds")


@dataclass(frozen=True, slots=True, kw_only=True)
class Limits:
    """Process limits. Zero selects the default; negative is invalid.

    Defaults: 64 MiB record, result and shutdown budgets, 64 KiB stderr tail,
    queue of 16 records and 10 seconds of shutdown grace.
    """

    max_record_bytes: int = 0
    max_result_bytes: int = 0
    max_shutdown_bytes: int = 0
    stderr_tail_bytes: int = 0
    event_queue_size: int = 0
    shutdown_grace: float = 0.0

    def normalized(self) -> Limits:
        """Raises ValueError for a negative or non-integer size, or an invalid grace."""
        sizes = (
            self.max_record_bytes,
            self.max_result_bytes,
            self.max_shutdown_bytes,
            self.stderr_tail_bytes,
            self.event_queue_size,
        )
        if any(isinstance(v, bool) or not isinstance(v, int) for v in sizes):
            raise ValueError("process size limits must be integers")
        if any(value < 0 for value in sizes):
            raise ValueError("negative process limit")
        check_seconds(self.shutdown_grace, "shutdown_grace")
        return Limits(
            max_record_bytes=self.max_record_bytes or DEFAULT_BYTES,
            max_result_bytes=self.max_result_bytes or DEFAULT_BYTES,
            max_shutdown_bytes=self.max_shutdown_bytes or DEFAULT_BYTES,
            stderr_tail_bytes=self.stderr_tail_bytes or 64 << 10,
            event_queue_size=self.event_queue_size or 16,
            shutdown_grace=self.shutdown_grace or 10.0,
        )


class CheckState(StrEnum):
    """Readiness and health states. Unknown future states are kept as plain strings."""

    READY = "ready"
    UNAVAILABLE = "unavailable"
    UNSUPPORTED = "unsupported"
    UNKNOWN = "unknown"


class ToolPolicy(StrEnum):
    DAEMON_MANAGED = "daemon"
    OFF = "off"


@dataclass(frozen=True, slots=True)
class DiscoveryDiagnostic:
    code: str
    scope: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ProviderInfo:
    id: str
    display_name: str
    type: str
    revision: str
    default_model: str
    enabled: bool
    health: CheckState | str
    model_discovery: bool | None
    model_refresh: bool | None
    # Whether what the provider is sent stays on this machine. None means the
    # Obey CLI predates the field; treat it as not on device.
    on_device: bool | None


@dataclass(frozen=True, slots=True, kw_only=True)
class ProviderCatalog:
    """Daemon-owned routing metadata. ``raw`` is the CLI document."""

    schema: str
    version: int
    observed_at: datetime | None
    daemon_version: str
    default_provider: str | None
    default_model: str | None
    providers: tuple[ProviderInfo, ...]
    diagnostics: tuple[DiscoveryDiagnostic, ...]
    raw: bytes


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelInfo:
    id: str
    display_name: str
    tools_off: bool | None
    assistant_deltas: bool | None


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelCatalog:
    schema: str
    version: int
    observed_at: datetime | None
    daemon_version: str
    provider_id: str
    provider_revision: str
    default_model: str | None
    source: str
    state: str
    fetched_at: datetime | None
    exhaustive: bool | None
    models: tuple[ModelInfo, ...]
    diagnostics: tuple[DiscoveryDiagnostic, ...]
    raw: bytes


@dataclass(frozen=True, slots=True, kw_only=True)
class PreflightRequest:
    """``camp`` and ``working_directory`` are refused: the CLI cannot check them yet."""

    provider: str
    model: str = ""
    camp: str = ""
    working_directory: str = ""
    tool_policy: ToolPolicy | str = ""
    require_live_events: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class ReadinessCheck:
    stage: str
    code: str
    state: CheckState | str
    remediation: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class Readiness:
    """A preflight snapshot. It is not a reservation or proof that inference will work."""

    schema: str
    version: int
    observed_at: datetime | None
    daemon_version: str
    provider_id: str
    model_id: str
    fidelity: StreamFidelity | str
    checks: tuple[ReadinessCheck, ...]
    raw: bytes

    @property
    def has_failures(self) -> bool:
        """Any explicit unavailable or unsupported check. Unknown is not a failure."""
        return any(c.state in (CheckState.UNAVAILABLE, CheckState.UNSUPPORTED) for c in self.checks)

    @property
    def ready(self) -> bool:
        """Every reported check is ready, and there is at least one."""
        return bool(self.checks) and all(c.state == CheckState.READY for c in self.checks)
