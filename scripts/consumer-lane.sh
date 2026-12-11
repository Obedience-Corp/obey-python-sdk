#!/usr/bin/env bash
# The consumer lane. Runs inside the disposable container started by `just test consumer`:
# build the sdist and wheel offline and check both carry the license, install the wheel by
# its public name into a fresh venv with no index,
# type check the standalone consumer project in strict mode and run it against the fake CLI.
set -euo pipefail
[ "${OBEY_SDK_TEST_CONTAINER:-}" = 1 ] || { echo 'the consumer lane runs only in the container: just test consumer' >&2; exit 1; }
unset PYTHONPATH
work=$TMPDIR/consumer
mkdir -p "$work/source" "$work/dist" "$work/bin"
cp -R /workspace/pyproject.toml /workspace/README.md /workspace/LICENSE /workspace/src "$work/source/"
cp -R /workspace/tests/consumer/basic "$work/app"

uv build --quiet --offline --no-build-isolation --python /opt/venv/bin/python \
 --out-dir "$work/dist" "$work/source"
/opt/venv/bin/python -I /workspace/scripts/check_wheel.py "$work/dist"
uv venv --quiet --offline --python /usr/local/bin/python3 "$work/venv"
uv pip install --quiet --offline --no-index --find-links "$work/dist" \
 --python "$work/venv/bin/python" obey-sdk
installed=$("$work/venv/bin/python" -I -c 'import obey; print(obey.__file__)')
expected=$(/opt/venv/bin/python -I -c 'import tomllib; print(tomllib.load(open("/workspace/pyproject.toml", "rb"))["project"]["version"])')
version=$("$work/venv/bin/python" -I -c 'from importlib.metadata import version; print(version("obey-sdk"))')
[ "$version" = "$expected" ] || { echo "installed obey-sdk $version, expected $expected" >&2; exit 1; }
license=$("$work/venv/bin/python" -I -c 'from importlib.metadata import metadata; print(metadata("obey-sdk")["License-Expression"])')
[ "$license" = Apache-2.0 ] || { echo "installed License-Expression is $license" >&2; exit 1; }
case "$installed" in
 "$work/venv/"*) printf 'Installed: %s\n' "$(basename "$work"/dist/*.whl)" ;;
 *) echo "obey resolved outside the venv: $installed" >&2; exit 1 ;;
esac

cd "$work/app"
MYPY_CACHE_DIR=$work/mypy-cache /opt/venv/bin/mypy --strict --no-incremental \
 --python-executable "$work/venv/bin/python" consumer.py

printf '#!/usr/local/bin/python3\nimport runpy\nrunpy.run_path("/workspace/tests/process/fake_obey.py", run_name="__main__")\n' >"$work/bin/obey"
chmod 755 "$work/bin/obey"
SDK_CORPUS=/workspace/tests/conformance/corpus/fixtures \
 "$work/venv/bin/python" -I -W error consumer.py --binary "$work/bin/obey"
