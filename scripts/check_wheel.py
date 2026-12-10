"""Check the newest built wheel: py.typed present, no tests or scripts packaged."""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path


def problems(names: list[str]) -> list[str]:
    found: list[str] = []
    if "obey/py.typed" not in names:
        found.append("obey/py.typed is missing")
    if "obey/__init__.py" not in names:
        found.append("obey/__init__.py is missing")
    for name in names:
        top = name.split("/", 1)[0]
        if top in {"tests", "scripts"}:
            found.append(f"{name} must not be packaged")
    return found


def main(argv: list[str]) -> int:
    wheels = sorted(Path(argv[1]).glob("obey_sdk-*.whl"), key=lambda p: p.stat().st_mtime)
    if not wheels:
        print("no obey_sdk wheel found", file=sys.stderr)
        return 1
    with zipfile.ZipFile(wheels[-1]) as wheel:
        names = wheel.namelist()
    found = problems(names)
    for problem in found:
        print(problem, file=sys.stderr)
    if found:
        return 1
    print(f"{wheels[-1].name}: {len(names)} files, py.typed present, no tests packaged")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
