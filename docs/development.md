# Development

Requires [uv](https://docs.astral.sh/uv/) and [just](https://just.systems/).
`just --list` shows the recipes.

| Recipe | What it runs |
| --- | --- |
| `just lint` | `ruff format --check`, `ruff check` and strict `mypy` |
| `just test unit` | In-memory tests of the package and scripts |
| `just test conformance` | The vendored Go SDK fixture corpus, in memory |
| `just conformance check` | Recomputes the corpus hashes against `manifest.json` |
| `just test process` | Both clients against a fake `obey` in a disposable Docker container, with the source mounted read-only |
| `just test consumer` | Builds the sdist and wheel offline in that container, checks both carry the license, installs the wheel into a fresh virtual environment, type checks a standalone consumer and runs it against the fake `obey` |
| `just test installed` | Installs the public Obey release with released Festival in a disposable container and runs the SDK against the real daemon with a loopback provider; see [integration evidence](integration-evidence.md) |
| `just build` | Builds and checks the sdist and wheel |
| `just release check` | Release checks on a clean tree; see [releasing](releasing.md) |

Tests that create files or processes run only in the container lanes.

Internally, each operation is written once as a generator of process effects
and driven by both clients, so the order of checks, the arguments and the
error codes are shared code.
