# Compatibility

Pre-release. This page records what the package supports as slices land.

## Python

Python 3.11 or newer. No runtime dependencies.

## Obey

No Obey operation is implemented yet. The target is the Go SDK v0.3.0 behavior,
which was verified against Obey 0.12.0. Support is decided from the capabilities
the installed CLI and daemon advertise, never from a version number.

## Conformance corpus

| Corpus | Source | Fixtures |
| --- | --- | --- |
| Vendored, unversioned | `obey-go-sdk` `internal/protocol/testdata` at `4277561` (v0.3.0) | 68 |

The corpus has no `corpus_version` yet. `just conformance check` verifies the
vendored files against the manifest hashes.
