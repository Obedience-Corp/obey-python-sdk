"""Pool status, machine, usage rollup documents and the minimum context option."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from fleet_docs import MACHINES, POOLS, STATUS, USAGE
from obey import (
    Capabilities,
    ObeyError,
    ProtocolSupport,
    RunOptions,
    SessionOptions,
    UsageRollupRequest,
)
from obey._core import fleet
from obey._core.argv import plan_run, prepare_run, run_args
from obey._core.discovery import capability_gate
from obey._core.errors import CoreError
from obey._types import frozen_mapping


def encode(value: Any) -> bytes:
    return json.dumps(value).encode()


def test_pool_status_decodes_and_keeps_raw() -> None:
    data = encode(POOLS)
    report = fleet.decode_pool_status(data)
    assert report.raw == data
    pool, empty = report.pools
    assert (pool.name, pool.floor_tokens_per_sec, pool.total_slots, pool.queued) == (
        "team-pool",
        12.5,
        4,
        0,
    )
    assert pool.warnings == ("slow member",)
    member = pool.members[0]
    assert (member.id, member.context, member.enabled, member.slots_source) == (
        "laptop",
        32768,
        True,
        "runtime",
    )
    assert (member.live_tokens_per_sec, member.live_ttft_millis, member.live_samples) == (
        40.2,
        350,
        12,
    )
    assert (member.health_reason, member.family, member.reserved_slots) == ("", "", 0)
    assert empty.members == ()
    assert empty.warnings == ()


def test_machine_list_hides_fingerprint_and_credential() -> None:
    data = encode(MACHINES)
    listing = fleet.decode_machine_list(data)
    machine = listing.machines[0]
    assert machine.machine_id == "studio"
    assert machine.paired_at == datetime(2026, 12, 1, tzinfo=UTC)
    assert machine.expires_at == datetime(2027, 1, 1, tzinfo=UTC)
    assert not hasattr(machine, "fingerprint_sha256")
    assert not hasattr(machine, "credential_id")
    assert b"ab12" in listing.raw
    assert b"c-1" in listing.raw


def test_machine_status_keeps_report_uninterpreted() -> None:
    report = fleet.decode_machine_status(encode(STATUS))
    assert report.note == "cached"
    first, second = report.machines
    assert first.reachable
    assert first.stale
    assert first.observed_at == datetime(2026, 12, 21, 10, tzinfo=UTC)
    assert first.report is not None
    assert json.loads(first.report) == STATUS["machines"][0]["report"]
    assert (second.reachable, second.error, second.observed_at, second.report) == (
        False,
        "no route",
        None,
        None,
    )


def test_usage_rollup_decodes_int64_exactly() -> None:
    rollup = fleet.decode_usage_rollup(encode(USAGE))
    row = rollup.rows[0]
    assert row.cost_usd_ticks == 9007199254740993
    assert (row.attempts, row.tokens_input, row.agent, row.cached_tokens) == (3, 1200, "", 0)
    assert rollup.unavailable[0].reason == "not reachable"
    assert rollup.since == datetime(2026, 12, 20, 10, tzinfo=UTC)


DECODERS = [
    (fleet.decode_pool_status, POOLS),
    (fleet.decode_machine_list, MACHINES),
    (fleet.decode_machine_status, STATUS),
    (fleet.decode_usage_rollup, USAGE),
]


@pytest.mark.parametrize(("decode", "document"), DECODERS)
def test_wrong_schema_or_version_is_rejected(decode: Any, document: dict[str, Any]) -> None:
    for change in ({"schema": "obey.other"}, {"version": 2}, {"version": "1"}):
        with pytest.raises(CoreError) as caught:
            decode(encode({**document, **change}))
        assert caught.value.code == "protocol_error"


@pytest.mark.parametrize(("decode", "document"), DECODERS)
def test_malformed_and_mistyped_documents_are_rejected(
    decode: Any, document: dict[str, Any]
) -> None:
    for data in (b"{bad", b"[]", encode({**document, "pools": 1, "machines": 1, "rows": 1})):
        with pytest.raises(CoreError):
            decode(data)


def test_mistyped_member_field_is_protocol_error() -> None:
    bad = json.loads(json.dumps(POOLS))
    bad["pools"][0]["members"][0]["slots"] = "2"
    with pytest.raises(CoreError):
        fleet.decode_pool_status(encode(bad))


def test_decoded_wraps_failures_as_protocol_error_with_raw() -> None:
    with pytest.raises(ObeyError) as caught:
        fleet.decoded("pools", b"{bad", fleet.decode_pool_status)
    assert caught.value.code == "protocol_error"
    assert caught.value.raw_record == b"{bad"


def test_argument_lists() -> None:
    assert fleet.pools_args(None) == ("", ["pools", "status", "--json"])
    assert fleet.pools_args("") == ("", ["pools", "status", "--json"])
    assert fleet.pools_args("team-pool") == (
        "team-pool",
        ["pools", "status", "team-pool", "--json"],
    )
    assert fleet.machine_status_args("studio")[1] == ["machines", "status", "studio", "--json"]
    assert fleet.machine_status_args(None)[1] == ["machines", "status", "--json"]
    assert fleet.usage_rollup_args(UsageRollupRequest()) == ["usage", "rollup", "--json"]
    full = UsageRollupRequest(
        since="7d", until="1d", by=("machine", "model"), camp="my-camp", fleet=True
    )
    assert fleet.usage_rollup_args(full) == [
        "usage",
        "rollup",
        "--json",
        "--since",
        "7d",
        "--until",
        "1d",
        "--by",
        "machine,model",
        "--campaign",
        "my-camp",
        "--fleet",
    ]


@pytest.mark.parametrize(
    "request_",
    [
        UsageRollupRequest(by=("model", "tenant")),
        UsageRollupRequest(by=("",)),
        UsageRollupRequest(by="model"),  # type: ignore[arg-type]
        UsageRollupRequest(since=5),  # type: ignore[arg-type]
    ],
)
def test_bad_usage_requests_are_invalid_options(request_: UsageRollupRequest) -> None:
    with pytest.raises(ObeyError) as caught:
        fleet.usage_rollup_args(request_)
    assert caught.value.code == "invalid_options"


@pytest.mark.parametrize("name", ["  ", 5])
def test_bad_names_are_invalid_options(name: Any) -> None:
    for build in (fleet.pools_args, fleet.machine_status_args):
        with pytest.raises(ObeyError) as caught:
            build(name)
        assert caught.value.code == "invalid_options"


def test_invocation_check() -> None:
    doc = encode(POOLS)
    assert fleet.check_invocation(doc, fleet.POOLS_STATUS, "pools", 0, "") is None
    failed = fleet.check_invocation(doc, fleet.POOLS_STATUS, "pools", 3, "oops")
    assert failed is not None
    assert failed.code == "command_error"
    assert failed.exit_code == 3
    machine_error = encode(
        {
            "schema": "obey.machine.error",
            "version": 1,
            "operation": fleet.POOLS_STATUS,
            "code": "not_found",
            "message": "no pool",
        }
    )
    refused = fleet.check_invocation(machine_error, fleet.POOLS_STATUS, "pools", 2, "")
    assert refused is not None
    assert refused.code == "not_found"
    garbage = fleet.check_invocation(b"{bad", fleet.POOLS_STATUS, "pools", 0, "")
    assert garbage is not None
    assert garbage.code == "protocol_error"


def caps(*keys: tuple[str, str]) -> Capabilities:
    return Capabilities(
        schema="obey.doctor",
        report_version=3,
        protocols=frozen_mapping({k: ProtocolSupport(p, (1,)) for k, p in keys}),
        health_status="pass",
        raw=b"",
    )


RUN = ("session_run", "obey.session.run")
MIN_CONTEXT = ("session_min_context", "obey.session.min_context")


def test_min_context_flag_only_when_set() -> None:
    base = RunOptions(provider="p", model="m")
    assert "--min-context" not in run_args(base)
    assert run_args(RunOptions(provider="p", model="m", min_context=8192))[-2:] == [
        "--min-context",
        "8192",
    ]


def test_min_context_needs_its_capability() -> None:
    options = RunOptions(provider="p", model="m", min_context=8192)
    with pytest.raises(ObeyError) as caught:
        plan_run(options, caps(RUN), None)
    assert caught.value.code == "unsupported_protocol"
    assert caught.value.protocol is not None
    assert caught.value.protocol.name == "obey.session.min_context"
    plan = plan_run(options, caps(RUN, MIN_CONTEXT), None)
    assert plan.args[-2:] == ("--min-context", "8192")
    unset = plan_run(RunOptions(provider="p", model="m"), caps(RUN), None)
    assert "--min-context" not in unset.args


@pytest.mark.parametrize("value", [-1, True, 1.5, "8"])
def test_bad_min_context_is_invalid_options(value: Any) -> None:
    with pytest.raises(ObeyError) as caught:
        prepare_run(RunOptions(provider="p", model="m", min_context=value), SessionOptions())
    assert caught.value.code == "invalid_options"


def test_min_context_merges_over_defaults() -> None:
    defaults = SessionOptions(provider="p", model="m", min_context=4096)
    assert prepare_run(RunOptions(), defaults).min_context == 4096
    assert prepare_run(RunOptions(min_context=8192), defaults).min_context == 8192


def test_capability_gate_ignores_unknown_keys_and_names_the_missing_one() -> None:
    document = encode(
        {
            "schema": "obey.doctor",
            "version": 9,
            "status": "unknown",
            "capabilities": {
                "future_key": {"protocol": "obey.future.thing", "versions": [4]},
                "pools_status": {"protocol": "obey.pools.status", "versions": [1]},
            },
        }
    )
    ok = capability_gate(
        document,
        exit_code=0,
        stderr_tail="",
        key="pools_status",
        name=fleet.POOLS_STATUS,
        operation="pools",
    )
    assert ok is None
    missing = capability_gate(
        document,
        exit_code=0,
        stderr_tail="",
        key="usage_rollup",
        name=fleet.USAGE_ROLLUP,
        operation="usage_rollup",
    )
    assert missing is not None
    assert missing.code == "unsupported_protocol"
