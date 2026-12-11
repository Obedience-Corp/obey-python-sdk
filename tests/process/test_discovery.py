"""Discovery against a fake ``obey``, ported from pkg/obey/discovery_process_test.go.

Each test runs once with ``Client`` and once with ``AsyncClient``.
"""

from __future__ import annotations

import os
import signal
import threading
import time
from typing import Any

import pytest
from support import Fake

from obey import (
    Limits,
    ObeyCanceledError,
    ObeyError,
    ObeyTimeoutError,
    PreflightRequest,
    ToolPolicy,
)

SOCKET = "/selected-daemon.sock"


def catalog_client(fake: Fake, mode: str, **options: Any) -> Any:
    return fake.client(env={"SDK_CATALOG_MODE": mode}, **options)


def test_fresh_snapshots_and_socket_routing(fake: Fake) -> None:
    client = catalog_client(fake, "normal", socket=SOCKET)
    providers = client.providers()
    assert providers.default_provider == "profile-a"
    assert providers.providers[0].model_discovery is None
    assert providers.providers[0].on_device is True
    first = client.models("profile-a")
    second = client.models("profile-a")
    assert first.models[0].id != second.models[0].id, "catalog was cached"
    assert first.models[0].tools_off is None
    client.refresh_models("profile-a")
    calls = [call["argv"] for call in fake.calls()]
    for argv in calls:
        assert argv[:2] == ["--socket", SOCKET]
        if argv[2] == "doctor":
            assert argv[2:] == ["doctor", "--json", "--capabilities-only"], "broad health fallback"
    assert [argv[2] for argv in calls] == ["doctor", "providers"] * 4
    refresh = calls[-1][2:]
    assert refresh[:7] == [
        "providers",
        "models",
        "profile-a",
        "--refresh",
        "--json",
        "--protocol-version",
        "1",
    ]
    assert refresh[7] == "--timeout"
    assert refresh[8].endswith("s")
    assert len(refresh) == 9


@pytest.mark.parametrize("mode", ["legacy", "health-fallback"])
def test_old_cli_refuses_before_provider_operation(fake: Fake, mode: str) -> None:
    with pytest.raises(ObeyError) as caught:
        catalog_client(fake, mode).providers()
    assert caught.value.code == "unsupported_protocol"
    assert fake.commands() == ["doctor"]


@pytest.mark.parametrize(
    ("mode", "code"),
    [
        ("malformed", "protocol_error"),
        ("version", "unsupported_protocol"),
        ("wrong-provider", "scope_mismatch"),
        ("nonzero", "command_error"),
        ("timeout", "timeout"),
        ("canceled", "canceled"),
        ("oversize", "output_limit"),
    ],
)
def test_typed_errors_and_output_limits(fake: Fake, mode: str, code: str) -> None:
    client = catalog_client(fake, mode, limits=Limits(max_record_bytes=1024, shutdown_grace=0.1))
    with pytest.raises(ObeyError) as caught:
        client.models("profile-a")
    assert caught.value.code == code
    if mode == "timeout":
        assert isinstance(caught.value, ObeyTimeoutError)
        assert isinstance(caught.value, TimeoutError)
    if mode == "canceled":
        assert isinstance(caught.value, ObeyCanceledError)


def test_preflight_preserves_requirements(fake: Fake) -> None:
    client = catalog_client(fake, "normal")
    ready = client.preflight(PreflightRequest(provider="profile-a", model="model-a"))
    assert ready.ready
    blocked = client.preflight(
        PreflightRequest(provider="profile-a", tool_policy=ToolPolicy.OFF, require_live_events=True)
    )
    assert blocked.has_failures
    assert not blocked.ready
    bad = catalog_client(fake, "missing-requirement")
    with pytest.raises(ObeyError) as caught:
        bad.preflight(PreflightRequest(provider="profile-a"))
    assert caught.value.code == "protocol_error"


def test_unsupported_scope_and_closed_client_do_not_invoke(fake: Fake) -> None:
    client = catalog_client(fake, "normal")
    with pytest.raises(ObeyError) as scope:
        client.preflight(PreflightRequest(provider="profile-a", camp="camp-a"))
    assert scope.value.code == "unsupported_capability"
    assert fake.calls() == []
    client.close()
    with pytest.raises(ObeyError) as closed:
        client.providers()
    assert closed.value.code == "closed_client"
    assert fake.calls() == []


def test_caller_timeout_bounds_the_probe_and_the_call(fake: Fake) -> None:
    client = catalog_client(fake, "block", limits=Limits(shutdown_grace=0.1))
    started = time.monotonic()
    with pytest.raises(ObeyTimeoutError):
        client.models("profile-a", timeout=0.15)
    assert time.monotonic() - started < 2


def test_keyboard_interrupt_during_a_unary_call_ends_the_child(sync_fake: Fake) -> None:
    grace = 0.5
    client = catalog_client(sync_fake, "block", limits=Limits(shutdown_grace=grace))
    client.capabilities()
    interrupt = threading.Timer(0.3, signal.pthread_kill, (threading.get_ident(), signal.SIGINT))
    started = time.monotonic()
    interrupt.start()
    with pytest.raises(KeyboardInterrupt):
        client.providers()
    interrupt.join()
    # The blocked catalog child must be ended before the interrupt propagates,
    # not left running until its 30 second unary deadline or the client's close.
    assert time.monotonic() - started < 0.3 + grace + 1
    catalog = next(c for c in sync_fake.calls() if c["argv"][:1] == ["providers"])
    with pytest.raises(ProcessLookupError):
        os.kill(catalog["pid"], 0)
