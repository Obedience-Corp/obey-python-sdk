# Errors

Every failure raises `ObeyError`. `ObeyTimeoutError` also subclasses
`TimeoutError`, and `ObeyCanceledError` marks reported cancellation.

Fields for recovery: `code`, `message`, `operation`, `session`, `turn_id`,
`idempotency_key`, `client_ref`, `acceptance_indeterminate`,
`decision_indeterminate`, `partial` (a one-shot prompt's partial result),
`exit_code`, `stderr_tail`, `daemon_code`, `grpc_code` and `raw_record`, the
CLI record that caused the error.

Codes are plain strings, so a code a newer daemon adds can be caught without
an SDK release.

## Codes the SDK raises

| Code | Meaning |
| --- | --- |
| `binary_not_found` | The `obey` executable was not found or is not executable |
| `invalid_options` | An option, limit or timeout is invalid; nothing was started |
| `invalid_input` | A prompt, reference or ID is missing or malformed |
| `closed_client` | The client was closed |
| `unsupported_protocol` | The installed CLI does not support the operation |
| `unsupported_capability` | The running daemon does not support the operation |
| `timeout` | Your `timeout` passed |
| `canceled` | The call or turn was cancelled |
| `daemon_error`, `command_error` | The daemon or CLI reported a failure |
| `indeterminate_acceptance` | `send` may or may not have been accepted; send again with the same key |
| `indeterminate_creation` | `create_session` cannot confirm the session it created; check `session` |
| `approval_required` | A one-shot run stopped at a tool approval it cannot answer |
| `recovery_required` | `turn.wait()` found the turn in `TURN_RECOVERY_REQUIRED` |
| `result_unavailable` | The turn finished but its result cannot be read back |
| `unexpected_queue` | A one-shot run's turn was queued behind other work |
| `incomplete_stream` | A stream ended before its result |
| `scope_mismatch` | A record named a different camp, session or turn |
| `stream_misuse` | A stream was consumed from two places |
| `output_limit` | Output exceeded a configured `Limits` bound |
| `protocol_error` | A record was malformed or contradictory |

## Codes the daemon reports

These come from the daemon and are passed through unchanged. Each one means
the request was refused and nothing took effect.

| Code | Meaning |
| --- | --- |
| `daemon_unavailable` | The daemon is not running or not reachable |
| `not_found` | The session, turn or timer does not exist |
| `approval_expired`, `approval_resolved`, `stale_call` | The approval can no longer be answered |
| `undelivered_note` | The daemon recorded the message but did not deliver it to the session |
