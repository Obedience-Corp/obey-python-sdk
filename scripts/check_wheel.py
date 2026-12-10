"""Check the newest built wheel and sdist.

The wheel must ship py.typed and the license, and no tests or scripts. Both
artifacts must carry LICENSE and the Apache-2.0 license expression.
"""

from __future__ import annotations

import sys
import tarfile
import zipfile
from email.parser import Parser
from pathlib import Path

LICENSE_EXPRESSION = "Apache-2.0"


def metadata_problems(text: str, what: str) -> list[str]:
    fields = Parser().parsestr(text)
    found: list[str] = []
    if fields.get("License-Expression") != LICENSE_EXPRESSION:
        found.append(f"{what} License-Expression is not {LICENSE_EXPRESSION}")
    if "LICENSE" not in fields.get_all("License-File", []):
        found.append(f"{what} does not declare License-File: LICENSE")
    return found


def problems(names: list[str]) -> list[str]:
    found: list[str] = []
    if "obey/py.typed" not in names:
        found.append("obey/py.typed is missing")
    if "obey/__init__.py" not in names:
        found.append("obey/__init__.py is missing")
    if not any(n.endswith(".dist-info/licenses/LICENSE") for n in names):
        found.append("the wheel lacks .dist-info/licenses/LICENSE")
    for name in names:
        top = name.split("/", 1)[0]
        if top in {"tests", "scripts"}:
            found.append(f"{name} must not be packaged")
    return found


def newest(dist: Path, pattern: str) -> Path | None:
    found = sorted(dist.glob(pattern), key=lambda p: p.stat().st_mtime)
    return found[-1] if found else None


def check_wheel(path: Path) -> list[str]:
    with zipfile.ZipFile(path) as wheel:
        names = wheel.namelist()
        found = problems(names)
        meta = next((n for n in names if n.endswith(".dist-info/METADATA")), None)
        if meta is None:
            return [*found, "the wheel lacks METADATA"]
        found += metadata_problems(wheel.read(meta).decode(), "wheel METADATA")
    if not found:
        print(f"{path.name}: {len(names)} files, py.typed and LICENSE present, no tests packaged")
    return found


def check_sdist(path: Path) -> list[str]:
    with tarfile.open(path) as sdist:
        names = sdist.getnames()
        root = names[0].split("/", 1)[0]
        found = [] if f"{root}/LICENSE" in names else ["the sdist lacks LICENSE"]
        member = sdist.extractfile(f"{root}/PKG-INFO")
        if member is None:
            return [*found, "the sdist lacks PKG-INFO"]
        found += metadata_problems(member.read().decode(), "sdist PKG-INFO")
    if not found:
        print(f"{path.name}: {len(names)} files, LICENSE present")
    return found


def main(argv: list[str]) -> int:
    dist = Path(argv[1])
    wheel = newest(dist, "obey_sdk-*.whl")
    if wheel is None:
        print("no obey_sdk wheel found", file=sys.stderr)
        return 1
    found = check_wheel(wheel)
    sdist = newest(dist, "obey_sdk-*.tar.gz")
    if sdist is None:
        found.append("no obey_sdk sdist found")
    else:
        found += check_sdist(sdist)
    for problem in found:
        print(problem, file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
