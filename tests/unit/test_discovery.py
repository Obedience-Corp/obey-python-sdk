"""Discovery decoding, ported from pkg/obey/discovery_test.go."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from obey import (
    CheckState,
    ObeyError,
    ObeyTimeoutError,
    PreflightRequest,
    Readiness,
    ReadinessCheck,
    StreamFidelity,
    ToolPolicy,
)
from obey._core import discovery as disc
from obey._core.errors import CoreError

PROVIDERS: dict[str, Any] = {
    "schema": "obey.providers.list",
    "version": 1,
    "observed_at": "2026-10-30T00:00:00Z",
    "daemon_version": "0.5.0",
    "providers": [{"id": "p", "type": "openai", "revision": "r", "health": "future_state"}],
    "diagnostics": [],
}


def encode(value: Any) -> bytes:
    return json.dumps(value).encode()


def readiness(*checks: ReadinessCheck) -> Readiness:
    return Readiness(
        schema=disc.PROVIDER_CHECK,
        version=1,
        observed_at=datetime(2026, 10, 30, tzinfo=UTC),
        daemon_version="0.5.0",
        provider_id="p",
        model_id="",
        fidelity=StreamFidelity.FINAL_ONLY,
        checks=checks,
        raw=b"",
    )


def check(stage: str, code: str, state: CheckState) -> ReadinessCheck:
    return ReadinessCheck(stage=stage, code=code, state=state)


def test_provider_boolean_and_identity_validation() -> None:
    with pytest.raises(CoreError, match="enabled"):
        disc.decode_provider_catalog(encode(PROVIDERS))
    wire = json.loads(json.dumps(PROVIDERS))
    wire["providers"][0]["enabled"] = False
    catalog = disc.decode_provider_catalog(encode(wire))
    assert catalog.providers[0].health == "future_state"
    assert catalog.providers[0].model_discovery is None
    wire["providers"].append(wire["providers"][0])
    with pytest.raises(CoreError, match="duplicate"):
        disc.decode_provider_catalog(encode(wire))


def test_provider_on_device() -> None:
    def provider(pid: str, ptype: str, **extra: Any) -> dict[str, Any]:
        return {
            "id": pid,
            "type": ptype,
            "revision": "r",
            "enabled": True,
            "health": "unknown",
        } | extra

    wire = {
        **PROVIDERS,
        "daemon_version": "0.13.0",
        "providers": [
            provider("local", "openai", on_device=True),
            provider("claude-code", "claude-code", on_device=False),
            provider("old", "ollama"),
        ],
    }
    catalog = disc.decode_provider_catalog(encode(wire))
    assert [p.on_device for p in catalog.providers] == [True, False, None]
    wire["providers"][0]["on_device"] = "yes"
    with pytest.raises(CoreError, match="on_device"):
        disc.decode_provider_catalog(encode(wire))


def test_readiness_unknown_is_not_ready_or_definite_failure() -> None:
    unknown = readiness(check("provider", "model_unverified", CheckState.UNKNOWN))
    assert not unknown.ready
    assert not unknown.has_failures
    unavailable = readiness(check("provider", "model_unverified", CheckState.UNAVAILABLE))
    assert unavailable.has_failures
    assert not unavailable.ready
    ready = readiness(check("provider", "model_unverified", CheckState.READY))
    assert ready.ready
    assert not ready.has_failures


def test_error_envelope_requires_nonzero_exit_and_exact_operation() -> None:
    data = encode(
        {
            "schema": "obey.machine.error",
            "version": 1,
            "operation": "obey.providers.models",
            "code": "timeout",
            "message": "Timed out",
        }
    )
    error = disc.validate_invocation(data, disc.PROVIDER_MODELS, "models", 1, "")
    assert isinstance(error, ObeyTimeoutError)
    for name, exit_code in ((disc.PROVIDER_LIST, 1), (disc.PROVIDER_MODELS, 0)):
        error = disc.validate_invocation(data, name, "models", exit_code, "")
        assert isinstance(error, ObeyError)
        assert error.code == "protocol_error"


def test_readiness_does_not_silently_drop_requested_requirements() -> None:
    base = readiness(
        check("cli", "provider_check", CheckState.READY),
        check("daemon", "daemon_reachable", CheckState.READY),
        check("provider", "provider_catalog_reachable", CheckState.READY),
        check("model", "model_advertised", CheckState.READY),
        check("requirements", "tools_off_unsupported", CheckState.UNSUPPORTED),
    )
    request = PreflightRequest(provider="p", tool_policy=ToolPolicy.OFF, require_live_events=True)
    with pytest.raises(CoreError):
        disc.validate_readiness(base, True, request)
    live = check("requirements", "live_events_unsupported", CheckState.UNSUPPORTED)
    complete = replace(base, checks=(*base.checks, live))
    disc.validate_readiness(complete, True, request)
    contradictory = replace(
        complete,
        checks=(
            *complete.checks[:4],
            check("requirements", "tools_off_unsupported", CheckState.READY),
            live,
        ),
    )
    with pytest.raises(CoreError):
        disc.validate_readiness(contradictory, True, request)


def test_preflight_scope_is_refused_before_any_call() -> None:
    with pytest.raises(ObeyError) as caught:
        disc.prepare_preflight(PreflightRequest(provider="p", working_directory="/w"))
    assert caught.value.code == "unsupported_capability"
    with pytest.raises(ObeyError) as blank:
        disc.models_args("  ", False)
    assert blank.value.code == "invalid_options"
