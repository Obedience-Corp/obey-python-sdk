#!/usr/bin/env bash
# Build the candidate wheel, install it into a fresh venv by its public name and
# bootstrap released Festival. Obey itself is installed by install-obey.sh.
set -euo pipefail
[ "${OBEY_SDK_TEST_CONTAINER:-}" = 1 ] && [ -f /.dockerenv ] || { echo 'Disposable Docker fixture required' >&2; exit 2; }
[ "$(id -u)" != 0 ] || { echo 'Non-root fixture user required' >&2; exit 2; }
mkdir -p "$HOME/.local/bin" /demo/build/source /demo/build/dist /demo/check /evidence
if command -v obey >/dev/null; then echo 'Fixture is not fresh: Obey exists before installation' >&2; exit 1; fi
cp -R /sdk/pyproject.toml /sdk/README.md /sdk/LICENSE /sdk/src /demo/build/source/
uv build --quiet --wheel --out-dir /demo/build/dist /demo/build/source
uv venv --quiet --python /usr/local/bin/python3 /demo/venv
uv pip install --quiet --no-index --find-links /demo/build/dist --python /demo/venv/bin/python obey-sdk
installed=$(/demo/venv/bin/python -I -c 'import obey; print(obey.__file__)')
case "$installed" in
 /demo/venv/*) ;;
 *) echo "obey resolved outside the venv: $installed" >&2; exit 1 ;;
esac
packages=$(uv pip list --python /demo/venv/bin/python --format freeze)
printf '%s\n' "$packages" > /evidence/python-packages.txt
case "$packages" in
 obey-sdk==*) [ "$(printf '%s\n' "$packages" | wc -l)" -eq 1 ] || { echo "unexpected consumer dependencies: $packages" >&2; exit 1; } ;;
 *) echo "unexpected consumer dependencies: $packages" >&2; exit 1 ;;
esac
cp /sdk/tests/consumer/installed/check.py /sdk/tests/consumer/installed/selftest.py /demo/check/
/demo/venv/bin/python -E -s -W error /demo/check/selftest.py
printf '%s\n' "revision=$SDK_SOURCE_REVISION" "dirty=$SDK_SOURCE_DIRTY" > /evidence/sdk-source.txt
basename /demo/build/dist/*.whl > /evidence/sdk-wheel.txt
sha256sum /demo/build/dist/*.whl | cut -d' ' -f1 >> /evidence/sdk-wheel.txt
curl --fail --silent --show-error --location --retry 3 --connect-timeout 15 --max-time 120 \
 https://raw.githubusercontent.com/Obedience-Corp/festival/main/install.sh -o /demo/festival-install.sh
VERSION="${FESTIVAL_VERSION:-latest}" INSTALL_DIR="$HOME/.local/bin" \
 bash /demo/festival-install.sh --no-shell > /evidence/festival-bootstrap.log 2>&1
festival version > /evidence/festival-version.txt
camp --version > /evidence/camp-version.txt
/demo/venv/bin/python --version > /evidence/python-version.txt
uv --version > /evidence/uv-version.txt
sha256sum "$HOME/.local/bin/festival" > /evidence/festival-binary.sha256
printf 'Candidate wheel installed; released Festival prepared; Obey is not installed yet.\n'
