"""Check built release artifacts against pyproject: one sdist and one wheel of the
expected version, publishable classifiers and the metadata PyPI shows."""

from __future__ import annotations

import sys
import tarfile
import zipfile
from email.message import Message
from email.parser import Parser
from pathlib import Path

REQUIRED = ("Name", "Version", "Summary", "Requires-Python", "License-Expression")


def wheel_metadata(path: Path) -> Message:
    with zipfile.ZipFile(path) as wheel:
        name = next(n for n in wheel.namelist() if n.endswith(".dist-info/METADATA"))
        return Parser().parsestr(wheel.read(name).decode())


def sdist_metadata(path: Path) -> Message:
    with tarfile.open(path) as sdist:
        root = sdist.getnames()[0].split("/", 1)[0]
        member = sdist.extractfile(f"{root}/PKG-INFO")
        assert member is not None
        return Parser().parsestr(member.read().decode())


def problems(meta: Message, version: str, what: str) -> list[str]:
    found = [f"{what} lacks {key}" for key in REQUIRED if not meta.get(key)]
    if meta.get("Name") != "obey-sdk":
        found.append(f"{what} Name is {meta.get('Name')!r}, not 'obey-sdk'")
    if meta.get("Version") != version:
        found.append(f"{what} Version is {meta.get('Version')!r}, not {version!r}")
    classifiers = meta.get_all("Classifier", [])
    if any(c.startswith("Private ::") for c in classifiers):
        found.append(f"{what} has a Private classifier, which PyPI refuses")
    if not meta.get_all("Project-URL"):
        found.append(f"{what} has no Project-URL")
    if meta.get("Description-Content-Type") != "text/markdown":
        found.append(f"{what} README is not declared as Markdown")
    return found


def main(argv: list[str]) -> int:
    dist, version = Path(argv[1]), argv[2]
    # uv build writes its own .gitignore into the output directory.
    names = sorted(p.name for p in dist.iterdir() if not p.name.startswith("."))
    expected = [f"obey_sdk-{version}-py3-none-any.whl", f"obey_sdk-{version}.tar.gz"]
    found = [] if names == sorted(expected) else [f"dist holds {names}, expected {expected}"]
    if not found:
        found += problems(wheel_metadata(dist / expected[0]), version, "wheel")
        found += problems(sdist_metadata(dist / expected[1]), version, "sdist")
    for problem in found:
        print(problem, file=sys.stderr)
    if found:
        return 1
    print(f"obey-sdk {version}: one wheel and one sdist; release metadata complete")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
