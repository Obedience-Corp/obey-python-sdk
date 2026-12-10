set working-directory := '..'

# Pure in-memory tests of the package and scripts.
unit:
    uv run --locked pytest tests/unit

# Vendored conformance corpus tests, in memory after a read-only load.
conformance:
    uv run --locked pytest tests/conformance

# Fake-executable process tests in a disposable container; extra args go to pytest.
process *args:
    bash scripts/test-container.sh process {{args}}
