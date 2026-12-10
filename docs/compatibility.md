# Compatibility

Pre-release. This page records what the package supports as slices land.

## Python

Python 3.11 or newer. No runtime dependencies.

The import name `obey` is also used by an unrelated PyPI package (`obey` 0.0.1, 2022); the owner decides whether to keep it.

## Obey

No Obey operation is implemented yet. The target is the Go SDK v0.3.0 behavior,
which was verified against Obey 0.12.0. Support is decided from the capabilities
the installed CLI and daemon advertise, never from a version number.

## Conformance corpus

| Corpus | Source | Fixtures |
| --- | --- | --- |
| Vendored, unversioned | `obey-go-sdk` `internal/protocol/testdata` at `4277561` (v0.3.0) | 68 |

The corpus has no `corpus_version` yet. `just conformance check` verifies the
vendored files against the manifest hashes. `just test conformance` drives every
fixture through the core except `legacy_read_failure`, which needs the read
transport.

## Known differences from the Go SDK core

- Go's `encoding/json` matches object keys case-insensitively (`"Type"` fills
  `type`). This package matches keys exactly.
- Timestamps are `datetime` values with microsecond precision; Go keeps
  nanoseconds. Digits past the sixth are dropped.
- Raw payloads and error details are kept as parsed JSON values, not as the
  original bytes. Integers stay exact. The complete original record is kept as
  bytes in `Event.raw_record` and `ObeyError.raw_record`.
