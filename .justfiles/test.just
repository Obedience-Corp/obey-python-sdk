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

# Build the wheel, install it offline into a fresh venv in a container, type check and run a consumer.
consumer:
    bash scripts/test-container.sh consumer

# Candidate SDK against the public Obey release installed by released Festival, in a disposable container.
installed:
    bash scripts/test-installed.sh
