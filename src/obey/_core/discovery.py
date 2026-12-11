"""Provider and model discovery, ported from pkg/obey discovery.go,
discovery_decode.go and discovery_values.go in the Go SDK.

Documents decode the way Go's ``json.Unmarshal`` fills the Go structs: absent
or null gives the zero value, a wrong JSON type is an error, unknown fields
are ignored. Validation then applies the Go SDK's rules.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, TypeVar

from obey._core import _json as j
from obey._core.doctor import decode_capabilities
from obey._core.errors import CoreError, failure
from obey._core.timestamps import parse_rfc3339
from obey._types import (
    CheckState,
    DiscoveryDiagnostic,
    ModelCatalog,
    ModelInfo,
    PreflightRequest,
    ProtocolVersion,
    ProviderCatalog,
    ProviderInfo,
    Readiness,
    ReadinessCheck,
    StreamFidelity,
    ToolPolicy,
)
from obey.errors import ObeyError, error_for

PROVIDER_LIST = "obey.providers.list"
PROVIDER_MODELS = "obey.providers.models"
PROVIDER_CHECK = "obey.providers.check"
CAPABILITIES_ONLY_ARGS = ("doctor", "--json", "--capabilities-only")
_ZERO_TIME = datetime(1, 1, 1, tzinfo=UTC)
E = TypeVar("E", bound=StrEnum)


def _enum(cls: type[E], value: str) -> E | str:
    try:
        return cls(value)
    except ValueError:
        return value


def _time(o: j.Object, key: str) -> datetime | None:
    value = o.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise failure("protocol_error", f"field {key!r} is not a time")
    return parse_rfc3339(value, key)


def _slice(o: j.Object, key: str) -> list[Any] | None:
    """A Go slice field: null or absent is nil (None here), not an empty slice."""
    value = o.get(key)
    if value is None:
        return None
    if not isinstance(value, list):
        raise failure("protocol_error", f"field {key!r} is not an array")
    return value


def _element(value: Any, what: str) -> j.Object:
    return j.document(value, what)


def _metadata(o: j.Object) -> dict[str, Any]:
    return {
        "schema": j.string(o, "schema"),
        "version": j.number(o, "version"),
        "observed_at": _time(o, "observed_at"),
        "daemon_version": j.string(o, "daemon_version"),
    }


def _diagnostics(o: j.Object) -> tuple[list[Any] | None, tuple[DiscoveryDiagnostic, ...]]:
    items = _slice(o, "diagnostics")
    out = []
    for item in items or []:
        d = _element(item, "diagnostic")
        out.append(DiscoveryDiagnostic(j.string(d, "code"), j.string(d, "scope")))
    return items, tuple(out)


def _validate_metadata(meta: dict[str, Any]) -> None:
    observed = meta["observed_at"]
    if observed is None or observed == _ZERO_TIME or meta["daemon_version"] == "":
        raise failure("protocol_error", "missing discovery observation or daemon version")


def _document(data: bytes) -> j.Object:
    return j.document(j.loads(data), "discovery document")


def decode_provider_catalog(data: bytes) -> ProviderCatalog:
    """Raises CoreError ``protocol_error`` for a malformed or invalid catalog."""
    o = _document(data)
    meta = _metadata(o)
    items = _slice(o, "providers")
    providers = []
    for item in items or []:
        p = _element(item, "provider")
        providers.append(
            ProviderInfo(
                id=j.string(p, "id"),
                display_name=j.string(p, "display_name"),
                type=j.string(p, "type"),
                revision=j.string(p, "revision"),
                default_model=j.string(p, "default_model"),
                enabled=j.boolean(p, "enabled"),
                health=_enum(CheckState, j.string(p, "health")),
                model_discovery=j.opt_boolean(p, "model_discovery"),
                model_refresh=j.opt_boolean(p, "model_refresh"),
                on_device=j.opt_boolean(p, "on_device"),
            )
        )
    raw_diagnostics, diagnostics = _diagnostics(o)
    catalog = ProviderCatalog(
        **meta,
        default_provider=j.opt_string(o, "default_provider"),
        default_model=j.opt_string(o, "default_model"),
        providers=tuple(providers),
        diagnostics=diagnostics,
        raw=bytes(data),
    )
    _validate_metadata(meta)
    if items is None or raw_diagnostics is None:
        raise failure("protocol_error", "missing provider or diagnostic array")
    seen: set[str] = set()
    for item, info in zip(items, catalog.providers, strict=True):
        if not info.id or not info.type or not info.revision or not info.health or info.id in seen:
            raise failure("protocol_error", "invalid or duplicate provider identity/metadata")
        if not isinstance(item, dict) or item.get("enabled") is None:
            raise failure("protocol_error", "missing enabled state")
        seen.add(info.id)
    return catalog


def decode_model_catalog(data: bytes) -> tuple[ModelCatalog, bool]:
    """The model catalog and whether both its arrays were present."""
    o = _document(data)
    meta = _metadata(o)
    items = _slice(o, "models")
    models = []
    for item in items or []:
        m = _element(item, "model")
        models.append(
            ModelInfo(
                id=j.string(m, "id"),
                display_name=j.string(m, "display_name"),
                tools_off=j.opt_boolean(m, "tools_off"),
                assistant_deltas=j.opt_boolean(m, "assistant_deltas"),
            )
        )
    raw_diagnostics, diagnostics = _diagnostics(o)
    catalog = ModelCatalog(
        **meta,
        provider_id=j.string(o, "provider_id"),
        provider_revision=j.string(o, "provider_revision"),
        default_model=j.opt_string(o, "default_model"),
        source=j.string(o, "catalog_source"),
        state=j.string(o, "catalog_state"),
        fetched_at=_time(o, "fetched_at"),
        exhaustive=j.opt_boolean(o, "exhaustive"),
        models=tuple(models),
        diagnostics=diagnostics,
        raw=bytes(data),
    )
    return catalog, items is not None and raw_diagnostics is not None


def validate_model_catalog(catalog: ModelCatalog, arrays_present: bool) -> None:
    _validate_metadata(
        {"observed_at": catalog.observed_at, "daemon_version": catalog.daemon_version}
    )
    if (
        not catalog.provider_revision
        or not catalog.source
        or not catalog.state
        or not arrays_present
    ):
        raise failure("protocol_error", "missing model catalog metadata/arrays")
    seen: set[str] = set()
    for model in catalog.models:
        if not model.id or model.id in seen:
            raise failure("protocol_error", "invalid or duplicate model ID")
        seen.add(model.id)


def decode_readiness(data: bytes) -> tuple[Readiness, bool]:
    """The readiness document and whether its ``checks`` array was present."""
    o = _document(data)
    meta = _metadata(o)
    items = _slice(o, "checks")
    checks = []
    for item in items or []:
        c = _element(item, "check")
        checks.append(
            ReadinessCheck(
                stage=j.string(c, "stage"),
                code=j.string(c, "code"),
                state=_enum(CheckState, j.string(c, "state")),
                remediation=j.string(c, "remediation"),
            )
        )
    readiness = Readiness(
        **meta,
        provider_id=j.string(o, "provider_id"),
        model_id=j.string(o, "model_id"),
        fidelity=_enum(StreamFidelity, j.string(o, "fidelity")),
        checks=tuple(checks),
        raw=bytes(data),
    )
    return readiness, items is not None


def validate_readiness(
    readiness: Readiness, checks_present: bool, request: PreflightRequest
) -> None:
    _validate_metadata(
        {"observed_at": readiness.observed_at, "daemon_version": readiness.daemon_version}
    )
    if not readiness.fidelity or not checks_present:
        raise failure("protocol_error", "missing readiness fidelity/checks")
    stages: set[str] = set()
    tools = live = False
    for check in readiness.checks:
        if not check.stage or not check.code or not check.state:
            raise failure("protocol_error", "incomplete readiness check")
        stages.add(check.stage)
        if check.stage != "requirements":
            continue
        if check.code == "tools_off_unsupported" and check.state != CheckState.UNSUPPORTED:
            raise failure("protocol_error", "contradictory tools-off requirement result")
        if check.code == "live_events_unsupported" and check.state != CheckState.UNSUPPORTED:
            raise failure("protocol_error", "contradictory live-event requirement result")
        if request.tool_policy == ToolPolicy.OFF and check.code == "tools_off_unsupported":
            tools = True
        if (
            request.tool_policy == ToolPolicy.DAEMON_MANAGED
            and check.code == "daemon_managed_tools"
        ):
            tools = True
        if check.code == "live_events_supported" and (
            check.state != CheckState.READY or readiness.fidelity != StreamFidelity.LIVE
        ):
            raise failure("protocol_error", "live events lack verified fidelity")
        if check.code in ("live_events_unsupported", "live_events_supported"):
            live = True
    for stage in ("cli", "daemon", "provider", "model", "requirements"):
        if stage not in stages:
            raise failure("protocol_error", "missing required readiness stage")
    if not tools or (request.require_live_events and not live):
        raise failure("protocol_error", "requested execution requirement was not checked")


def prepare_preflight(request: PreflightRequest) -> tuple[PreflightRequest, list[str]]:
    """Validate a preflight request and build its argument list. Raises ObeyError."""
    if not isinstance(request, PreflightRequest):
        raise ObeyError(
            "invalid_options", "request must be PreflightRequest", operation="preflight"
        )
    provider = request.provider.strip()
    if provider == "":
        raise ObeyError("invalid_options", "provider is required", operation="preflight")
    if request.camp or request.working_directory:
        raise ObeyError(
            "unsupported_capability",
            "camp and working-directory preflight are not supported by this CLI contract",
            operation="preflight",
        )
    policy = request.tool_policy or ToolPolicy.DAEMON_MANAGED
    if policy not in (ToolPolicy.DAEMON_MANAGED, ToolPolicy.OFF):
        raise ObeyError("invalid_options", "unknown tool policy", operation="preflight")
    prepared = PreflightRequest(
        provider=provider,
        model=request.model,
        tool_policy=ToolPolicy(policy),
        require_live_events=request.require_live_events,
    )
    args = ["providers", "check", provider, "--tools", str(prepared.tool_policy)]
    if prepared.model:
        args += ["--model", prepared.model]
    if prepared.require_live_events:
        args.append("--require-live-events")
    return prepared, args


def models_args(provider: str, refresh: bool) -> tuple[str, str, list[str]]:
    """The provider, operation name and argument list for ``models``. Raises ObeyError."""
    operation = "refresh_models" if refresh else "models"
    provider = provider.strip() if isinstance(provider, str) else ""
    if provider == "":
        raise ObeyError("invalid_options", "provider is required", operation="models")
    args = ["providers", "models", provider]
    if refresh:
        args.append("--refresh")
    return provider, operation, args


def capability_gate(
    data: bytes, *, exit_code: int, stderr_tail: str, key: str, name: str, operation: str
) -> ObeyError | None:
    """The capabilities-only handshake check that precedes every discovery call."""
    try:
        caps = decode_capabilities(data)
        ok = exit_code == 0 and caps.health_status == "unknown" and caps.supports(key, name, 1)
        cause: Exception | None = None
    except CoreError as exc:
        ok, cause = False, exc
    if ok:
        return None
    error = ObeyError(
        "unsupported_protocol",
        str(cause) if cause else "CLI does not advertise this discovery protocol",
        operation=operation,
        protocol=ProtocolVersion(name, 1),
        exit_code=exit_code,
        stderr_tail=stderr_tail,
    )
    error.__cause__ = cause
    return error


def decode_error(operation: str, data: bytes, cause: BaseException) -> ObeyError:
    error = ObeyError("protocol_error", str(cause), operation=operation, raw_record=bytes(data))
    error.__cause__ = cause
    return error


def validate_invocation(
    data: bytes, name: str, operation: str, exit_code: int, stderr_tail: str
) -> ObeyError | None:
    """Go ``validateDiscoveryInvocation``: machine errors, schema and exit status."""
    try:
        header = j.document(j.loads(data), "discovery document")
        schema = j.string(header, "schema")
        version = j.number(header, "version")
        header_operation = j.string(header, "operation")
        code = j.string(header, "code")
        message = j.string(header, "message")
    except CoreError as exc:
        return decode_error(operation, data, exc)
    if schema == "obey.machine.error":
        if version != 1 or header_operation != name or code == "" or exit_code == 0:
            return decode_error(
                operation, data, ValueError("invalid discovery error document or exit status")
            )
        return error_for(
            code,
            message,
            operation=operation,
            protocol=ProtocolVersion(name, 1),
            exit_code=exit_code,
            stderr_tail=stderr_tail,
            raw_record=bytes(data),
        )
    if schema != name or version != 1:
        return ObeyError(
            "unsupported_protocol",
            operation=operation,
            protocol=ProtocolVersion(schema, version),
            raw_record=bytes(data),
        )
    if exit_code != 0:
        return ObeyError(
            "command_error",
            f"exit status {exit_code}",
            operation=operation,
            exit_code=exit_code,
            stderr_tail=stderr_tail,
        )
    return None


def provider_catalog(data: bytes) -> ProviderCatalog:
    try:
        return decode_provider_catalog(data)
    except CoreError as exc:
        raise decode_error("providers", data, exc) from exc


def model_catalog(data: bytes, provider: str, operation: str) -> ModelCatalog:
    try:
        catalog, arrays = decode_model_catalog(data)
    except CoreError as exc:
        raise decode_error(operation, data, exc) from exc
    if catalog.provider_id != provider:
        raise ObeyError("scope_mismatch", operation=operation, raw_record=bytes(data))
    try:
        validate_model_catalog(catalog, arrays)
    except CoreError as exc:
        raise decode_error(operation, data, exc) from exc
    return catalog


def readiness(data: bytes, request: PreflightRequest) -> Readiness:
    try:
        value, checks_present = decode_readiness(data)
    except CoreError as exc:
        raise decode_error("preflight", data, exc) from exc
    if value.provider_id != request.provider or (request.model and value.model_id != request.model):
        raise ObeyError("scope_mismatch", operation="preflight", raw_record=bytes(data))
    try:
        validate_readiness(value, checks_present, request)
    except CoreError as exc:
        raise decode_error("preflight", data, exc) from exc
    return value
