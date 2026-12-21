"""Invented pool, machine and usage documents shared by the unit and process tests."""

from __future__ import annotations

from typing import Any

POOLS: dict[str, Any] = {
    "schema": "obey.pools.status",
    "version": 1,
    "pools": [
        {
            "pool": "team-pool",
            "floor_tokens_per_sec": 12.5,
            "total_slots": 4,
            "in_flight": 1,
            "future_field": {"x": 1},
            "members": [
                {
                    "id": "laptop",
                    "node": "laptop",
                    "runtime": "ollama",
                    "model": "example-model:latest",
                    "endpoint": "http://127.0.0.1:11434",
                    "transport": "direct",
                    "context": 32768,
                    "enabled": True,
                    "slots": 2,
                    "slots_source": "runtime",
                    "health": "up",
                    "in_flight": 1,
                    "bound_sessions": 1,
                    "available_slots": 1,
                    "loaded_context": 32768,
                    "live_tps": 40.2,
                    "live_ttft_ms": 350,
                    "live_samples": 12,
                }
            ],
            "warnings": ["slow member"],
        },
        {"pool": "empty-pool"},
    ],
}
MACHINES: dict[str, Any] = {
    "schema": "obey.machines.list",
    "version": 1,
    "machines": [
        {
            "machine_id": "studio",
            "daemon_id": "d-1",
            "display_name": "Studio",
            "transport": "direct",
            "address": "192.0.2.10:47443",
            "fingerprint_sha256": "ab12",
            "credential_id": "c-1",
            "expires_at": "2027-01-01T00:00:00Z",
            "paired_at": "2026-12-01T00:00:00Z",
        }
    ],
}
STATUS: dict[str, Any] = {
    "schema": "obey.machines.status",
    "version": 1,
    "note": "cached",
    "machines": [
        {
            "machine_id": "studio",
            "reachable": True,
            "observed_at": "2026-12-21T10:00:00Z",
            "stale": True,
            "report": {"runtimes": [{"name": "ollama"}], "n": 1},
        },
        {"machine_id": "laptop", "error": "no route", "code": 14},
    ],
}
USAGE: dict[str, Any] = {
    "schema": "obey.usage.rollup",
    "version": 1,
    "since": "2026-12-20T10:00:00Z",
    "until": "2026-12-21T10:00:00Z",
    "rows": [
        {
            "model": "example-model",
            "provider": "team-pool",
            "machine": "laptop",
            "member": "laptop",
            "attempts": 3,
            "tokens_input": 1200,
            "tokens_output": 300,
            "cost_usd_ticks": 9007199254740993,
        }
    ],
    "unavailable": [{"machine": "studio", "reason": "not reachable"}],
}
