# Compatibility

Pre-release. This page records what the package supports as slices land.

## Python

Python 3.11 or newer. No runtime dependencies.

The import name `obey` is also used by an unrelated PyPI package (`obey` 0.0.1, 2022); the owner decides whether to keep it.

## Obey

The sync `Client` implements `capabilities`, `refresh_capabilities`, `status`,
`run_prompt` and `stream_prompt`. These are verified against a fake `obey`
executable (`just test process`), not yet against a real CLI and daemon. The
target is the Go SDK v0.3.0 behavior, which was verified against Obey 0.12.0.
Support is decided from the capabilities the installed CLI and daemon advertise,
never from a version number. CLI capabilities come from `obey doctor --json`,
as the Go SDK client reads them.

## Platforms

Process handling is tested on Linux, in the container lane. On Windows there is
no graceful shutdown step: on timeout, cancellation or close the SDK waits the
shutdown grace for the CLI to exit, then kills it, and cleanup is unknown. This
matches the Go SDK and is untested.

## Conformance corpus

| Corpus | Source | Fixtures |
| --- | --- | --- |
| Vendored, unversioned | `obey-go-sdk` `internal/protocol/testdata` at `4277561` (v0.3.0) | 68 |

The corpus has no `corpus_version` yet. `just conformance check` verifies the
vendored files against the manifest hashes. `just test conformance` drives every
fixture through the core except `legacy_read_failure`, which needs the read
transport.

## Known differences from the Go SDK

- Go's `encoding/json` matches object keys case-insensitively (`"Type"` fills
  `type`). This package matches keys exactly.
- Invalid UTF-8 and unpaired `\u` surrogate escapes in a record become U+FFFD,
  one per invalid byte, as in Go. The original bytes stay on `raw_record`.
- Timestamps are `datetime` values with microsecond precision; Go keeps
  nanoseconds. Digits past the sixth are dropped.
- After the shutdown grace the Go SDK force-closes the child's pipes. Python
  cannot close a pipe under a blocked reader, so on POSIX the reader threads
  wait on a wake pipe as well and stop when the child is killed. On Windows the
  readers block until every holder of the pipe exits.
- `DaemonStatus.raw` is the bytes of the CLI record that carried the Ping
  response; Go's `DaemonStatus.Raw` is the payload alone.
- Raw payloads and error details are kept as parsed JSON values, not as the
  original bytes. Integers stay exact. The complete original record is kept as
  bytes in `Event.raw_record` and `ObeyError.raw_record`.
