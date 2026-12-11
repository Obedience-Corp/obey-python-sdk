# Sessions and recovery

## What Obey is

Obey is a local agent runtime daemon. One `obey serve` process per machine
keeps a ledger of agent sessions in SQLite. A session enters the ledger in one
of two ways:

- Your code asks Obey to start it. Obey owns that session and can drive it.
- A person starts a supported agent CLI in their own terminal, and Obey's
  bridge hooks record it. Obey lists it and follows its activity, but it stays
  observe-only.

`client.observe` covers both kinds of session in a camp. Sessions outside a
camp do not appear in a camp's stream.

Agents are composed from daemon configuration, not hard-coded in your app. The
operator defines provider profiles (adapter type, endpoint, credential
reference, default model, concurrency) and agent profiles (provider, model,
mode, tool and skill grants, budgets). A session also has an execution mode,
such as `supervised`, `plan` or `discussion`. Your code names a provider and
model, and optionally an agent, agent profile or mode. Credentials stay in
Obey's own store; the SDK never reads them.

The SDK talks to the daemon through the installed `obey` CLI: it spawns `obey`
with an argument list, writes the prompt on stdin and reads versioned JSON
records.

## What the daemon holds for you

- A session you create belongs to the daemon and outlives your process. Only
  an explicit `session.stop()` ends it.
- Each accepted turn is committed to the daemon's database, with its prompt and
  queue position, before the provider is called.
- Every `send` carries an idempotency key. Sending again on the same session
  with the same key returns the original turn instead of running new work.
- A turn sent while another is running is accepted as queued. Queued is
  success, not completion.
- If the daemon cannot tell whether interrupted work took effect, the turn
  becomes `TURN_RECOVERY_REQUIRED` and later turns in that session wait.
  Nothing is replayed silently. Obey does not promise exactly-once execution
  across providers; it makes the ambiguity durable and visible.
- In supervised mode, a gated tool call waits for an explicit decision you
  send with `respond_approval`.

## Rules

- Closing detaches. `close()` and leaving a `with` block end this client's
  child processes. They never signal the daemon or stop a session.
- There are two timeouts. `timeout` is your deadline; it ends the subprocess,
  not daemon work. `run_timeout` is forwarded to the CLI: `None` keeps its
  30-minute default and `0` disables it. `timeout=math.inf` means no deadline.
- Acceptance is not completion. `send` returns when the daemon accepts the
  turn. `turn.acceptance` reports `status`, `queue_position` and
  `deduplicated`. Call `turn.wait()` for the result.
- Persist your key first. Without an `idempotency_key`, the SDK generates one
  and reports it on the turn and on any error. To recover after a crash, store
  your own key before calling `send`.
- Run, create, send, approve, cancel and stop are never retried
  automatically. There is no auto-approval, and one-shot runs never answer
  approvals. Session creation is never retried, so save the session reference
  as soon as you have it.
- For a turn in `TURN_RECOVERY_REQUIRED`, `turn.wait()` raises `ObeyError`
  with code `recovery_required`, and `turn.state()` reports the state. Neither
  resolves or replays the turn.
- One consumer per stream. Iterating a stream from two threads or tasks raises
  `stream_misuse`.
- `turn.cancel()` cancels one turn; `session.stop()` ends the session. Async
  task cancellation re-raises `CancelledError` after the child shuts down.
- Unknown event kinds, fields and enum values are kept in the raw record,
  never dropped and never an error. The exceptions are an unknown terminal
  status and an unknown acceptance status: the outcome cannot be judged from
  them, so the call fails with `protocol_error`.

## Options

Options are frozen, keyword-only dataclasses: `SessionOptions`, `RunOptions`,
`SendOptions`, `AttachOptions`, `ObserveOptions`, `TranscriptOptions` and
`Limits`. Methods also accept their fields as keywords. `create_session` and
the prompt methods merge them over the client's `session_defaults`. An unknown
keyword raises `invalid_options`. Results, events and states are frozen
dataclasses.

## Timers

Timers are set by the session's model through its timer tool. Sessions created
with the same `timer_owner` share them. A due timer arrives on
`session.attach` as an event of kind `timer_fired` that belongs to no turn.
With `timer_prompts_to_client=True`, a timer's prompt is delivered in
`event.timer_fired.prompt` for your code to run, and the daemon does not start
a turn for it. Timers need an Obey that advertises `session_timers` (version 2
for `timer_prompts_to_client`).

## Streams

`AsyncClient` returns `AsyncSession`, `AsyncTurn` and `AsyncEventStream`
(`async for`, `aclose()`); `Client` returns `Session`, `Turn` and
`EventStream` (`for`, `close()`).
