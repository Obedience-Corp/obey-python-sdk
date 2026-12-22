# Compatibility

This page records what `obey-sdk` 0.4.1 supports and where it differs from the Go SDK.

## Python

Python 3.11 or newer. No runtime dependencies.

The distribution is `obey-sdk` and the import name is `obey`. The unrelated
PyPI distribution `obey` (0.0.1, a command line interface helper) also installs
a top-level `obey` package. Installing both into one environment makes one
overwrite the other's files, so they cannot be used together.

## Obey

`Client` and `AsyncClient` implement discovery, status, one-shot prompts,
sessions, turns, approvals, observation and session timers. Every operation is
tested against a fake `obey` executable (`just test process`). `just test
installed` drives the released Obey 0.15.0 through the built wheel; see
[integration evidence](integration-evidence.md) for what that run covers. The
target is the Go SDK behavior at `obey-go-sdk` `origin/main`. Support is
decided from the capabilities the installed CLI and daemon advertise, never
from a version number. CLI capabilities come from `obey doctor --json`, as the
Go SDK client reads them. Discovery first runs
`obey doctor --json --capabilities-only`, as the Go SDK does, and refuses with
`unsupported_protocol` when the CLI does not support that flag.

An operation the installed Obey cannot serve fails with `unsupported_protocol`
(the CLI lacks the machine protocol) or `unsupported_capability` (the daemon
lacks the feature) before anything is created.

`ProviderInfo.on_device`, added in the Go SDK v0.3.1, says whether what a
provider is sent stays on this machine. It is `None` from an Obey CLI that
predates the field; treat `None` as not on device.

| Obey | Support |
| --- | --- |
| 0.12.0 | One-shot prompts with live events, discovery, sessions, approvals and controls. Timers raise `unsupported_protocol`. Verified by the Go SDK. This SDK ran against Obey CLI 0.12.0 on macOS, where timers refused with `unsupported_protocol`; see [native macOS evidence](native-macos-evidence.md) |
| 0.13.0 | All of the above, plus session timers (`session_timers` v1 and v2). Verified against the stable release. `pool_member` and `node` are empty |
| 0.14.0 | Advertises `session_timers` v1 and v2. None of the pool contracts below. `pool_member` and `node` are empty |
| 0.15.0 or later | Adds `session_min_context`, `pools_status`, `machines_list`, `machines_status` and `usage_rollup` (all v1): `min_context` on sessions and one-shot runs, `pools`, `machines`, `machine_status` and `usage_rollup`. `Result` and `Completion` name the serving pool member and machine in `pool_member` and `node`. `turn.wait` fills them for any turn that ran on a pool. A one-shot run that names a camp fills `pool_member` and `node` when run protocol v2 is available; without a camp it uses Obey's final-only run output (protocol v1), which carries them from Obey 0.15.2 on. The stable 0.15.0 release passed `just test installed` and advertised these protocols. Against 0.15.0 on macOS arm64, `pools`, `machines` (with no paired machine), `usage_rollup`, `min_context` and a pool run reporting `pool_member` and `node` ran live; `machine_status` and paired machines are tested against a fake `obey` only |

## Platforms

Process handling is tested on Linux, in the container lane, and natively on
macOS 26.5 arm64 with Python 3.11 and 3.13. On macOS the SDK also ran against
Obey CLI 0.12.0. See [native macOS evidence](native-macos-evidence.md). On Windows there is
no graceful shutdown step: on timeout, cancellation or close the SDK waits the
shutdown grace for the CLI to exit, then kills it, and cleanup is unknown. This
matches the Go SDK and is untested.

## Conformance corpus

| Corpus | Source | Fixtures |
| --- | --- | --- |
| Vendored, unversioned | `obey-go-sdk` `internal/protocol/testdata` at `89d8d2c` (v0.3.1; unchanged since v0.3.0) | 68 |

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
- `DaemonStatus.version` reads the Ping payload's `daemon_version`, which Obey
  sends, and falls back to `version`. Go reads only `version`, so its
  `DaemonStatus.Version` is empty against Obey 0.13.0. This is a deliberate fix.
- Millisecond durations on the wire (timer length, repeat interval and
  lateness, and one-shot usage latency) outside the range of a Go
  `time.Duration` are a `protocol_error`. Go converts them without a check and
  the value wraps.
- Unknown option keywords and options objects of the wrong type raise
  `ObeyError` with code `invalid_options`. Go has no keyword options.
- `DaemonStatus.raw` is the bytes of the CLI record that carried the Ping
  response; Go's `DaemonStatus.Raw` is the payload alone.
- Raw payloads and error details are kept as parsed JSON values, not as the
  original bytes. Integers stay exact. The complete original record is kept as
  bytes in `Event.raw_record` and `ObeyError.raw_record`.
- Go returns a partial `*Turn` or `*Session` together with an error from
  `Send` and `CreateSession`. Python raises `ObeyError`; the identity the
  daemon reported is on the error (`turn_id`, `session`, `idempotency_key`),
  so `client.open_turn(TurnRef(...))` recovers it.
- `Approval.raw` and `Timer.raw` hold the parsed object; Go keeps its bytes.
  When one approval or a cancel snapshot is rejected, `raw_record` is that
  object re-encoded as compact JSON, not the CLI's original bytes.
- Discovery results carry the catalog metadata (`schema`, `version`,
  `observed_at`, `daemon_version`) as fields of each result; Go embeds a
  `CatalogMetadata` struct.

## Async client

`AsyncClient` runs the same operations as `Client`; the order of checks, the
arguments and the error codes are shared code. Differences that come from
asyncio:

- Stdout is read in 32 KiB chunks and split by the SDK's bounded splitter, so
  the asyncio `StreamReader` line limit does not apply to large records.
- Cancelling the task inside a call sends SIGTERM, waits for the CLI's cleanup
  under `asyncio.shield` up to the shutdown grace, and re-raises the original
  `CancelledError`. Cancelling again during the grace kills the child at once.
  The cleanup records read during the grace stay available from
  `stream.result()`, which then raises `ObeyCanceledError`.
- A client is bound to the event loop that first uses it. Using it from
  another loop raises `RuntimeError`.
- If the event loop ends while a stream is open, for example when
  `asyncio.run()` returns, the child is killed and a `ResourceWarning` names
  the client.
- With `SIGCHLD` set to `SIG_IGN`, asyncio cannot read the child's exit status
  and reports 255, so runs fail with `protocol_error`. The sync client reports
  0 in that case, as `subprocess` does.

At interpreter exit, a client that was not closed and still has children emits
a `ResourceWarning` that names it. `Client` then closes gracefully; for
`AsyncClient` no event loop is running, so its children are killed.
