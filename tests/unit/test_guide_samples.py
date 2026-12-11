"""Every Python sample in docs/guide.md type checks against the real API in strict mode.

The samples share `client` and `session`, so each runs as the body of a function
that receives them. mypy reads the program from a string; nothing is written.
"""

from __future__ import annotations

import re
import textwrap
from pathlib import Path

from mypy import api

GUIDE = Path(__file__).parents[2] / "docs" / "guide.md"


def program() -> str:
    blocks = re.findall(r"```python\n(.*?)```", GUIDE.read_text(), re.DOTALL)
    assert len(blocks) == 8
    parts = ["from obey import Client, Session\n"]
    for index, block in enumerate(blocks):
        body = textwrap.indent(block, "    ")
        parts.append(f"\n\ndef sample_{index}(client: Client, session: Session) -> None:\n{body}")
    return "".join(parts)


def test_guide_samples_type_check() -> None:
    out, err, status = api.run(
        ["--config-file=", "--strict", "--no-incremental", "--cache-dir=/dev/null", "-c", program()]
    )
    assert status == 0, out + err
