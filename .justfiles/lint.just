# Format check, lint and strict type check.
lint:
    uv run --locked ruff format --check .
    uv run --locked ruff check .
    uv run --locked mypy
