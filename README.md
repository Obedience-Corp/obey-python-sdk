# obey-python-sdk

Python client for the Obey daemon. It runs the installed `obey` CLI with an
argument list, writes the prompt on stdin and reads Obey's versioned JSON and
NDJSON machine protocols. Behavior follows the Go SDK
([`obey-go-sdk`](https://github.com/Obedience-Corp/obey-go-sdk)).

## Status

Pre-release. Nothing is published and there is no client API yet.

What exists today:

- Package metadata: distribution `obey-sdk`, import package `obey`, Python 3.11 or newer,
  no runtime dependencies, typed (`py.typed`).
- A vendored copy of the Go SDK's conformance corpus in `tests/conformance/corpus/`,
  pinned by SHA-256. `tests/conformance/source.json` names the Go SDK commit it came from.
- Development gates, listed below.

## Development

Requires [uv](https://docs.astral.sh/uv/) and [just](https://just.systems/).

| Command | What it does |
| --- | --- |
| `just build` | Build the sdist and wheel; check the wheel has `py.typed` and no tests |
| `just lint` | `ruff format --check`, `ruff check`, strict `mypy` |
| `just test unit` | In-memory unit tests |
| `just test conformance` | Tests over the vendored corpus |
| `just conformance check` | Recompute corpus hashes and fail on drift from `manifest.json` |

The default interpreter is Python 3.11 (`.python-version`), the supported minimum.
