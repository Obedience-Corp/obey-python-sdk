"""Validate the public Festival receipts before the SDK check runs."""

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any

if os.environ.get("OBEY_SDK_TEST_CONTAINER") != "1" or not Path("/.dockerenv").is_file():
    raise SystemExit("Disposable Docker fixture required")


def require(condition: bool, detail: Any) -> None:
    if not condition:
        raise SystemExit(f"Installed release check failed: {detail}")


evidence = Path("/evidence")
installation = json.loads((evidence / "install.json").read_text())
require(installation["ok"] is True, installation)
packages = json.loads((evidence / "packages.json").read_text())["data"]["packages"]
receipt = next(p for p in packages if p["package_id"] == "obedience-corp/obey")
require(receipt["source"] == "official-obey", receipt)
require(receipt["channel"] == "stable", receipt)
expected = os.environ.get("OBEY_EXPECT_VERSION", "")
if expected and receipt["version"] != expected:
    raise SystemExit(f"Expected Obey {expected}, but Festival installed {receipt['version']}")
markets = json.loads((evidence / "marketplaces.json").read_text())["data"]
official = next(m for m in markets if m["name"] == "official-obey")
require(official["verified"] is True, official)
require(official["url"] == "https://github.com/Obedience-Corp/marketplace.git", official)
binary = Path("/demo/.obey/installer/bin/obey")
require((evidence / "obey-path.txt").read_text().strip() == str(binary), "resolved path")
require(binary.is_file(), "binary missing")
require(os.access(binary, os.X_OK), "binary not executable")
require(str(binary) in receipt["files"], receipt["files"])
version = subprocess.run(
    [str(binary), "version"], check=True, capture_output=True, text=True, timeout=10
).stdout
if version.splitlines()[0] != "obey " + receipt["version"]:
    raise SystemExit("Installed executable version does not match the Festival receipt")
summary = {
    "package": receipt["package_id"],
    "version": receipt["version"],
    "channel": receipt["channel"],
    "source": receipt["source"],
    "marketplace_verified": True,
    "marketplace_commit": official["commit"],
    "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
}
if expected:
    summary["expected_version"] = expected
(evidence / "installed-release.json").write_text(json.dumps(summary, indent=2) + "\n")
print("Festival installed Obey " + receipt["version"] + " from verified official-obey (stable).")
