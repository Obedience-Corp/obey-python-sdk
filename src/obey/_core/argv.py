"""One-shot run options, argument lists and protocol selection.

Ported from pkg/obey/run.go (prepareRun, runArgs, the gating in StreamPrompt)
and pkg/obey/options.go (mergeSession, validateConfig).
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from obey._types import Capabilities, ProtocolVersion, RunOptions, SessionOptions, StreamFidelity
from obey.errors import ObeyError

_MERGED_STRINGS = (
    "provider",
    "model",
    "camp",
    "working_directory",
    "agent",
    "agent_profile",
    "timer_owner",
    "mode",
    "reasoning_effort",
    "festival_id",
    "task_id",
)
_MAX_DURATION_NS = (1 << 63) - 1


# unicode.IsSpace in Go. Python's str.isspace also counts U+001C to U+001F.
_GO_SPACE = frozenset(
    "\t\n\v\f\r \x85\xa0\u1680\u2028\u2029\u202f\u205f\u3000"
    + "".join(chr(c) for c in range(0x2000, 0x200B))
)


def go_blank(value: str) -> bool:
    """Whether Go's ``strings.TrimSpace(value) == ""``."""
    return all(c in _GO_SPACE for c in value)


def go_trim_space(value: str) -> str:
    """Go ``strings.TrimSpace``."""
    start, end = 0, len(value)
    while start < end and value[start] in _GO_SPACE:
        start += 1
    while end > start and value[end - 1] in _GO_SPACE:
        end -= 1
    return value[start:end]


def merge_session(base: SessionOptions, override: SessionOptions) -> dict[str, Any]:
    """Go ``mergeSession``: a non-empty override field wins, empty selects the default.

    ``timer_prompts_to_client`` is enabled if either side enables it. A
    non-None override ``config`` replaces the default config.
    """
    merged: dict[str, Any] = {
        name: getattr(override, name) or getattr(base, name) for name in _MERGED_STRINGS
    }
    merged["timer_prompts_to_client"] = (
        base.timer_prompts_to_client or override.timer_prompts_to_client
    )
    merged["min_context"] = override.min_context or base.min_context
    merged["config"] = override.config if override.config is not None else base.config
    return merged


def encode_config(config: Mapping[str, Any] | None) -> str:
    """The ``--config`` value. Raises ValueError unless config is a JSON object."""
    if config is None:
        return ""
    if not isinstance(config, Mapping):
        raise ValueError("config must be a JSON object")
    try:
        return json.dumps(dict(config), separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"config is not JSON-encodable: {exc}") from exc


def prepare_run(
    options: RunOptions | None, defaults: SessionOptions, client_camp: str = ""
) -> RunOptions:
    """Merge call options over client defaults and validate before any spawn.

    The client's camp applies when the call names none, ahead of the
    defaults' camp, as in Go. Raises ObeyError ``invalid_options``.
    """
    call = options if options is not None else RunOptions()
    merged = merge_session(defaults, call)
    if call.camp == "" and client_camp != "":
        merged["camp"] = client_camp
    prepared = replace(call, **merged)
    if go_blank(prepared.provider) or go_blank(prepared.model):
        raise ObeyError("invalid_options", "provider and model are required", operation="run")
    if prepared.run_timeout is not None:
        if not math.isfinite(prepared.run_timeout) or prepared.run_timeout < 0:
            raise ObeyError("invalid_options", "negative timeout", operation="run")
        try:
            seconds_to_nanoseconds(prepared.run_timeout)
        except ValueError as exc:
            raise ObeyError("invalid_options", str(exc), operation="run") from exc
    check_min_context(prepared.min_context, "run")
    try:
        encode_config(prepared.config)
    except ValueError as exc:
        raise ObeyError("invalid_options", str(exc), operation="run") from exc
    return prepared


def check_min_context(value: int, operation: str) -> None:
    """Raises ObeyError ``invalid_options`` unless ``value`` is an integer of zero or more."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ObeyError(
            "invalid_options", "min_context must be a non-negative integer", operation=operation
        )


def _fraction(value: int, digits: int) -> str:
    whole, part = divmod(value, 10**digits)
    text = str(part).rjust(digits, "0").rstrip("0")
    return f"{whole}.{text}" if text else str(whole)


def go_duration(nanoseconds: int) -> str:
    """Format like Go's ``time.Duration.String`` (``1h2m3.5s``, ``250ms``, ``0s``)."""
    if nanoseconds == 0:
        return "0s"
    sign = "-" if nanoseconds < 0 else ""
    u = abs(nanoseconds)
    if u < 1_000_000_000:
        if u < 1_000:
            return f"{sign}{u}ns"
        if u < 1_000_000:
            return f"{sign}{_fraction(u, 3)}µs"
        return f"{sign}{_fraction(u, 6)}ms"
    total_seconds, fraction = divmod(u, 1_000_000_000)
    minutes, seconds = divmod(total_seconds, 60)
    text = _fraction(seconds * 1_000_000_000 + fraction, 9) + "s"
    if minutes:
        hours, minutes = divmod(minutes, 60)
        text = f"{minutes}m{text}"
        if hours:
            text = f"{hours}h{text}"
    return sign + text


def seconds_to_nanoseconds(seconds: float) -> int:
    nanoseconds = round(seconds * 1_000_000_000)
    if nanoseconds > _MAX_DURATION_NS:
        raise ValueError("duration out of range")
    return nanoseconds


def run_args(options: RunOptions) -> list[str]:
    """The ``obey run`` argument list for prepared options. Exactly Go's ``runArgs``.

    Run v1 is invoked without ``--protocol-version``; ``RunPlan.args`` appends
    ``--protocol-version 2`` for v2.
    """
    args = ["run", "--input", "-", "--json", "--provider", options.provider]
    args += ["--model", options.model]
    for flag, value in (
        ("--campaign", options.camp),
        ("--workdir", options.working_directory),
        ("--agent", options.agent),
        ("--agent-profile", options.agent_profile),
        ("--timer-owner", options.timer_owner),
        ("--mode", options.mode),
        ("--reasoning-effort", options.reasoning_effort),
        ("--festival", options.festival_id),
        ("--task", options.task_id),
        ("--config", encode_config(options.config)),
    ):
        if value != "":
            args += [flag, value]
    if options.timer_prompts_to_client:
        args.append("--timer-prompts-to-client")
    if options.min_context > 0:
        args += ["--min-context", str(options.min_context)]
    for file in options.files:
        args += ["--file", file]
    if options.run_timeout is not None:
        args += ["--timeout", go_duration(seconds_to_nanoseconds(options.run_timeout))]
    return args


@dataclass(frozen=True, slots=True)
class RunPlan:
    protocol: ProtocolVersion
    fidelity: StreamFidelity
    require_receipt: bool
    args: tuple[str, ...]


LIVE_FEATURES = ("chat_surfaces", "durable_turns", "turn_identity")


def wants_daemon_status(options: RunOptions, capabilities: Capabilities) -> bool:
    """Whether run selection needs ``status`` daemon features before deciding."""
    return options.camp != "" and capabilities.supports("session_run", "obey.session.run", 2)


def plan_run(
    options: RunOptions,
    capabilities: Capabilities,
    daemon_features: Mapping[str, bool] | None,
) -> RunPlan:
    """Choose run v1 or v2 and build the argument list, refusing before any mutation.

    ``daemon_features`` is the daemon's feature map when ``wants_daemon_status``
    was true and the status call succeeded, or None when it was not asked or
    the CLI did not support the status protocol. Any other status failure is
    the caller's to raise. Raises ObeyError ``unsupported_capability`` or
    ``unsupported_protocol``.
    """
    version = 1
    require_receipt = False
    live = daemon_features is not None and all(
        daemon_features.get(name) is True for name in LIVE_FEATURES
    )
    if wants_daemon_status(options, capabilities) and live and daemon_features is not None:
        version = 2
        require_receipt = daemon_features.get("send_acceptance") is True
    if options.require_live_events and version != 2:
        raise ObeyError(
            "unsupported_capability",
            "live run requires explicit camp and compatible CLI/daemon capabilities",
            operation="run",
        )
    if not capabilities.supports("session_run", "obey.session.run", version):
        raise ObeyError("unsupported_protocol", operation="run")
    if options.timer_owner and not capabilities.supports(
        "session_timers", "obey.session.timers", 1
    ):
        raise ObeyError(
            "unsupported_protocol",
            operation="run",
            protocol=ProtocolVersion("obey.session.timers", 1),
        )
    if options.timer_prompts_to_client and not capabilities.supports(
        "session_timers", "obey.session.timers", 2
    ):
        raise ObeyError(
            "unsupported_protocol",
            operation="run",
            protocol=ProtocolVersion("obey.session.timers", 2),
        )
    if options.min_context > 0 and not capabilities.supports(
        "session_min_context", "obey.session.min_context", 1
    ):
        raise ObeyError(
            "unsupported_protocol",
            operation="run",
            protocol=ProtocolVersion("obey.session.min_context", 1),
        )
    args = run_args(options)
    fidelity = StreamFidelity.FINAL_ONLY
    if version == 2:
        args += ["--protocol-version", "2"]
        fidelity = StreamFidelity.LIVE
    return RunPlan(
        ProtocolVersion("obey.session.run", version), fidelity, require_receipt, tuple(args)
    )
