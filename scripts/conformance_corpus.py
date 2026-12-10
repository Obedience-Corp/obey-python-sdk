"""Verify the vendored conformance corpus against its SHA-256 manifest.

Read-only: it hashes the fixture files and compares them with manifest.json.
It fails on a changed fixture, a fixture missing from the manifest, and a
manifest entry with no fixture file.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Mapping
from pathlib import Path

CORPUS = Path(__file__).resolve().parent.parent / "tests" / "conformance" / "corpus"


def verify(manifest: Mapping[str, object], fixtures: Mapping[str, bytes]) -> list[str]:
    hashes = manifest.get("sha256")
    if not isinstance(hashes, dict) or not hashes:
        return ["manifest has no sha256 table"]
    problems: list[str] = []
    for name in sorted(hashes):
        expected = hashes[name]
        data = fixtures.get(name)
        if data is None:
            problems.append(f"{name}: listed in manifest but missing from fixtures")
            continue
        actual = hashlib.sha256(data).hexdigest()
        if actual != expected:
            problems.append(f"{name}: sha256 {actual} does not match manifest {expected}")
    for name in sorted(set(fixtures) - set(hashes)):
        problems.append(f"{name}: fixture is not listed in manifest")
    return problems


def load(corpus: Path) -> tuple[dict[str, object], dict[str, bytes]]:
    manifest = json.loads((corpus / "manifest.json").read_bytes())
    if not isinstance(manifest, dict):
        raise ValueError("manifest.json is not a JSON object")
    fixtures = {path.name: path.read_bytes() for path in sorted((corpus / "fixtures").iterdir())}
    return manifest, fixtures


def main(argv: list[str]) -> int:
    corpus = Path(argv[1]) if len(argv) > 1 else CORPUS
    manifest, fixtures = load(corpus)
    problems = verify(manifest, fixtures)
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        print(f"conformance corpus drift: {len(problems)} problem(s)", file=sys.stderr)
        return 1
    print(f"conformance corpus ok: {len(fixtures)} fixtures match manifest.json")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
