#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mode=${1:?expected process or consumer}
case "$mode" in
 process) command=(env PYTHONPATH=/workspace/src python -m pytest -p no:cacheprovider -W error::ResourceWarning -W error::pytest.PytestUnraisableExceptionWarning -W error::pytest.PytestUnhandledThreadExceptionWarning tests/process) ;;
 consumer) command=(bash scripts/consumer-lane.sh) ;;
 *) echo 'expected process or consumer' >&2; exit 2 ;;
esac
shift
command -v docker >/dev/null || { echo 'Docker is required; start Docker/Colima then retry just test $mode' >&2; exit 1; }
docker info >/dev/null 2>&1 || { echo 'Docker daemon unavailable; start Docker/Colima then retry' >&2; exit 1; }
files=(scripts/test-container.Dockerfile pyproject.toml uv.lock)
image="obey-python-sdk-test:$(cat "${files[@]}" | git hash-object --stdin | cut -c1-12)"
if ! docker image inspect "$image" >/dev/null 2>&1; then
 tar -cf - "${files[@]}" | docker build --quiet -t "$image" -f scripts/test-container.Dockerfile - >/dev/null
fi
printf 'Test image: %s\n' "$image"
docker run --init --rm --read-only --network=none \
 --tmpfs /tmp:rw,exec,nosuid,nodev,size=1g \
 -e HOME=/tmp/sdk-home -e TMPDIR=/tmp/scratch -e PYTHONPYCACHEPREFIX=/tmp/pycache \
 -e OBEY_SDK_TEST_CONTAINER=1 -v "$PWD:/workspace:ro" -w /workspace \
 "$image" bash -c 'set -e; mkdir -p "$HOME" "$TMPDIR"; exec timeout -k 10 600 "$@"' sdk "${command[@]}" "$@"
