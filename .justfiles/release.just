set working-directory := '..'

# Release preparation. Nothing here uploads, tags or pushes.

# Build the release artifacts from a clean tree, check them and print the upload command.
check:
    #!/usr/bin/env bash
    set -euo pipefail
    dirty=$(git status --porcelain)
    if [ -n "$dirty" ]; then
        printf 'release check needs a clean tree; commit or remove:\n%s\n' "$dirty" >&2
        exit 1
    fi
    version=$(uv run --locked python -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["project"]["version"])')
    rm -rf dist
    uv build --quiet --out-dir dist
    uv run --locked python scripts/check_wheel.py dist
    uv run --locked python scripts/check_release.py dist "$version"
    uv run --locked --group release twine check --strict dist/*
    printf '\nRevision %s, version %s:\n' "$(git rev-parse HEAD)" "$version"
    (cd dist && shasum -a 256 ./*)
    printf '\nNot run. To upload after review (see docs/releasing.md):\n'
    printf '  UV_PUBLISH_TOKEN=<pypi-token> uv publish dist/obey_sdk-%s.tar.gz dist/obey_sdk-%s-py3-none-any.whl\n' "$version" "$version"
