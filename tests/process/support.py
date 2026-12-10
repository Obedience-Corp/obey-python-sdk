"""Helpers for the process lane: the fake executable and its call ledger."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from obey import Client

FAKE = Path(__file__).with_name("fake_obey.py")
CORPUS = Path(__file__).parents[1] / "conformance" / "corpus" / "fixtures"


@dataclass
class Fake:
    root: Path
    clients: list[Client] = field(default_factory=list)

    @property
    def binary(self) -> Path:
        return self.root / "obey"

    @property
    def ledger_path(self) -> Path:
        return self.root / "ledger.jsonl"

    @property
    def stdin_path(self) -> Path:
        return self.root / "stdin.bin"

    def env(self, **values: str) -> dict[str, str]:
        return {
            "SDK_LEDGER": str(self.ledger_path),
            "SDK_STDIN": str(self.stdin_path),
            "SDK_CORPUS": str(CORPUS),
            **values,
        }

    def client(self, env: dict[str, str] | None = None, **options: Any) -> Client:
        client = Client(str(self.binary), env=self.env(**(env or {})), **options)
        self.clients.append(client)
        return client

    def calls(self) -> list[dict[str, Any]]:
        if not self.ledger_path.exists():
            return []
        return [json.loads(line) for line in self.ledger_path.read_text().splitlines()]

    def commands(self) -> list[str]:
        out = []
        for call in self.calls():
            argv = call["argv"]
            out.append(argv[2] if argv[:1] == ["--socket"] else argv[0])
        return out


def doctor(*run_versions: int, status: bool = True) -> str:
    capabilities: dict[str, Any] = {
        "session_run": {"protocol": "obey.session.run", "versions": list(run_versions)}
    }
    if status:
        capabilities["daemon_status"] = {"protocol": "obey.daemon.status", "versions": [1]}
    return json.dumps(
        {"schema": "obey.doctor", "version": 3, "status": "fail", "capabilities": capabilities}
    )
