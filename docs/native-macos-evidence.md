# Native macOS evidence

Recorded on 2026-12-11 on one Mac: macOS 26.5 (build 25F71), arm64, at SDK
revision `718acd1` (0.3.1) plus the test changes in the same pull request as
this page.

## Process lane, natively

The unit, conformance and process suites ran natively, outside the container,
with CPython 3.11.16 and 3.13.3. The process suite drives both clients against
the fake `obey`. Every temporary path pointed into one scratch directory:
`TMPDIR`, `pytest --basetemp`, the bytecode cache and the virtual environment.

| Python | Unit and conformance | Process suite, three runs |
| --- | --- | --- |
| 3.11.16 | 465 passed | 366 passed, 366 passed, 366 passed |
| 3.13.3 | 465 passed | 366 passed, 366 passed, 366 passed |

The first native run before the fix had two failures, the sync and async
cases of `test_socket_cwd_and_env_reach_the_child_only`. The test asserted that
the child reported `/tmp` as its working directory, and macOS resolves `/tmp`
to `/private/tmp`. The SDK passed the directory correctly. The test now uses a
directory under its own fixture root and compares resolved paths.

The leak check after each test uses `/proc` on Linux. On macOS it lists child
processes with `ps` and open pipes and sockets through `/dev/fd`, so the same
"no child, thread or pipe left behind" assertion ran natively.

The shutdown-bound tests start a CLI that ignores SIGTERM and leaves a
descendant holding its stdout and stderr. The caller deadline is 0.2 s, the
shutdown grace is 0.5 s, and the asserted bound is 1.7 s. Measured times:

| Python | Run | Sync | Async |
| --- | --- | --- | --- |
| 3.11.16 | 1 | 0.705 s | 0.702 s |
| 3.11.16 | 2 | 0.709 s | 0.703 s |
| 3.11.16 | 3 | 0.710 s | 0.702 s |
| 3.13.3 | 1 | 0.707 s | 0.702 s |
| 3.13.3 | 2 | 0.709 s | 0.703 s |
| 3.13.3 | 3 | 0.704 s | 0.702 s |

To repeat the run, create a scratch directory and point
`OBEY_SDK_TEST_NATIVE_ROOT` at it, with `TMPDIR` inside it. Then run pytest
with `--basetemp` inside it. Without that variable the process tests refuse to
run outside the container.

## Installed Obey on the same Mac

This part ran against the Obey already running on the machine. The CLI reports
`obey version 0.12.0`, and the daemon reports version `0.13.0-dirty` through
`status()`, a development build. It used CPython 3.11.16, with the read-only
calls repeated on 3.13.3. It used no provider other than `ollama` with model
`lfm3-omni:latest`, a local model and the daemon's configured default.

Read-only calls:

- `capabilities()` returned the CLI's protocols. There is no `session_timers`
  protocol, which matches CLI 0.12.0.
- `status()` returned version `0.13.0-dirty` and the daemon features.
- `providers()` listed seven providers. `on_device` is `None` for each,
  because CLI 0.12.0 predates the field.
- `models("ollama")` returned the cached catalog.
- `preflight` for `ollama` and `lfm3-omni:latest` was ready, with fidelity
  `final_only`.
- `observe(follow=True)` on the camp streamed 258 activity events until a
  6-second caller timeout ended it.

One-shot and durable work, on both `Client` and `AsyncClient`:

| Step | Sync | Async |
| --- | --- | --- |
| `run_prompt` | answered `ok`, cleanup `stopped` | answered `ok`, cleanup `stopped` |
| `create_session` | created | created |
| `send` with an idempotency key, then `turn.wait()` | accepted, answered `ok` | answered `ok` |
| `send` again with the same key | same turn ID, `deduplicated` true | same turn ID, `deduplicated` true |
| `turn.state()` | `TURN_COMPLETED` | `TURN_COMPLETED` |
| `session.transcript()` | 6 entries | 6 entries |
| `session.timers()` | refused with `unsupported_protocol` | not run |
| Interrupting a turn in flight | `turn.wait(timeout=1)` raised `ObeyTimeoutError`, then `turn.cancel()` returned `TURN_CANCELLED` | cancelling the `wait` task raised `CancelledError` |
| `session.stop()` | stopped | stopped |

After each timeout, cancellation and client close, the test process had no
child processes, checked by its own PID with `ps`. In the async run the turn
had already finished when `turn.cancel()` ran, so cancel returned
`TURN_COMPLETED`. All four sessions the run created, two one-shot and two
durable, read back as `SESSION_STATUS_STOPPED` from `obey session info`. The
run never stopped, restarted or reconfigured the daemon, and never touched
sessions it did not create.

This verifies the SDK's process handling on macOS arm64 and its use of one
installed CLI and daemon pair. It does not cover a stable Obey 0.13.0 CLI on
macOS, timers on macOS, or approvals against a real daemon on macOS.
