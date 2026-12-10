set working-directory := '..'

# Recompute SHA-256 of the vendored corpus and fail on drift from manifest.json.
check:
    uv run --locked python scripts/conformance_corpus.py
