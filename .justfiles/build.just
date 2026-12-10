# Build the sdist and wheel, then check both carry LICENSE and the wheel ships py.typed and no tests.
build:
    uv build --quiet --out-dir dist
    uv run --locked python scripts/check_wheel.py dist
