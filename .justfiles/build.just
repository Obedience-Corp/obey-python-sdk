# Build the sdist and wheel, then check the wheel ships py.typed and no tests.
build:
    uv build --quiet --out-dir dist
    uv run --locked python scripts/check_wheel.py dist
