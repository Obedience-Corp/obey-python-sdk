# Obey Python SDK

Run agent work through the Obey daemon from Python: one-shot prompts, streamed
activity, and durable sessions that keep running after your process exits.

> **Status: 0.3.0, a 0.x release.** The API may change between minor
> releases before 1.0. `Client` and `AsyncClient` run one-shot prompts, read
> capabilities and daemon status, discover providers and models, and drive
> sessions, turns, approvals, observation and session timers. The SDK is tested
> on Linux; macOS and Windows are unverified. See [API overview](#api-overview).

## What Obey is

Obey is the overseer in the Festival tools: a local agent runtime daemon. One
`obey serve` process per machine keeps a ledger of agent sessions in SQLite.
A session enters the ledger in one of two ways:

- Your code asks Obey to start it. Obey owns that session and can drive it.
- A person starts a supported agent CLI in their own terminal, and Obey's
  bridge hooks record it. Obey lists it and follows its activity, but it stays
  observe-only.

Agents are composed from daemon configuration, not hard-coded in your app. The
operator defines provider profiles (adapter type, endpoint, credential
reference, default model, concurrency) and agent profiles (provider, model,
mode, tool and skill grants, budgets). A session also has an execution mode,
such as `supervised`, `plan` or `discussion`. Your code names a provider and
model, and optionally an agent, agent profile or mode.

The Obey daemon is proprietary and installed separately through the Festival
installer. This SDK talks to it through the installed `obey` CLI: it spawns
`obey` with an argument list, writes the prompt on stdin and reads versioned
JSON records.

## Why build on the daemon

Take one scenario: your service accepts a request, starts an agent on it, and
is redeployed halfway through. If you call a model API or shell out to an
agent CLI yourself, you write:

- process supervision for the agent, and cleanup when your service dies first
- a record of each prompt before dispatch, so a crash does not lose it
- retries that cannot start the same agent work twice
- a queue for prompts that arrive while the agent is still busy
- a rule for when the provider call may have run but you never saw the result
- plumbing that carries a tool approval to a person and the answer back
- an adapter, a credential store and a model list for each provider
- a history store, and a way to watch sessions you did not start

With the SDK, the daemon holds that state:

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
- In supervised mode, a gated tool call waits for an explicit decision you send
  with `respond_approval`.
- One call shape reaches every provider profile the operator configured: agent
  CLIs, local model runtimes and HTTP model endpoints. Credentials stay in
  Obey's own store. The SDK never reads or collects them.

The redeploy, with the SDK. Your service stores the session reference
and an idempotency key it generated before sending:

```python
from obey import Client, SessionRef

with Client.from_path(camp="my-camp") as client:
    job = jobs.load(job_id)  # your store: prompt, key, saved session ref
    if job.camp_id is None:
        session = client.create_session(provider="your-provider", model="your-model")
        jobs.save_session(job_id, session.ref.camp_id, session.ref.session_id)
    else:
        session = client.open_session(SessionRef(job.camp_id, job.session_id))

    turn = session.send(job.prompt, idempotency_key=job.key)
    result = turn.wait()
    print(result.text)
```

After a restart the same code runs again. `send` with the saved key returns
the turn the daemon already accepted, and `wait` returns its result, whether it
finished while your service was down or is still running. Session creation is
never retried for you, so save the reference as soon as you have it.

## What you can build

1. **A job service that survives restarts.** Persist an idempotency key per
   job, `send`, and `wait`. A redeploy neither loses nor repeats accepted work.
2. **An approval inbox.** Create sessions in `supervised` mode, list
   `session.pending_approvals()`, and let a person approve or deny each call.
3. **A camp activity monitor.** `client.observe(follow=True)` streams activity
   across the sessions in a camp, including sessions people started in their own
   terminal that the bridge recorded. Those stay observe-only, and sessions
   outside a camp do not appear in a camp's stream.
4. **A provider and model picker.** `client.providers()`, `client.models(provider)` and
   `client.preflight(request)` read what the operator configured, so your UI never
   keeps its own provider list.
5. **A transcript exporter.** Page through `session.transcript()` with its
   opaque cursor and write the history wherever you need it.

## Installation

```sh
pip install obey-sdk
```

or, in a uv project:

```sh
uv add obey-sdk
```

The distribution is `obey-sdk`; the import name is `obey`. An unrelated PyPI
distribution named `obey` also installs a top-level `obey` package, so do not
install both into one environment.

Requirements:

- Python 3.11 or later. The runtime uses the standard library only and ships
  type information (`py.typed`).
- The `obey` CLI on `PATH`, installed through the Festival installer.
- A running Obey daemon with your camp, provider and model configured. The SDK
  never starts, stops or configures the daemon.

## Quick start

Use a camp, provider and model configured in your daemon.

```python
from obey import Client

with Client.from_path(camp="my-camp") as client:
    result = client.run_prompt(
        "Summarize the current project",
        provider="your-provider",
        model="your-model",
        timeout=120,
    )
    print(result.text)
```

Streaming, with the async client:

```python
import asyncio
from obey import AsyncClient


async def main() -> None:
    async with AsyncClient.from_path(camp="my-camp") as client:
        async with await client.stream_prompt(
            "Explain this repo", provider="p", model="m"
        ) as stream:
            async for event in stream:
                print(event.kind)
            result = await stream.result()
            print(result.text)


asyncio.run(main())
```

A one-shot run creates its own session and cleans it up when it finishes. Use
sessions when the work must outlive your process.

Answering approvals on a supervised session:

```python
from obey import ApprovalDecision

for approval in session.pending_approvals():
    print(approval.call_id, approval.tool_name)

# After a person picks a call and decides:
session.respond_approval(
    ApprovalDecision(call_id=chosen_call_id, approve=False, reason="outside this task")
)
```

## API overview

`Client` and `AsyncClient` have the same methods; async methods are coroutines.

Available on both clients:

| Workflow | API |
| --- | --- |
| Discover routes | `providers`, `models`, `refresh_models`, `preflight` |
| Check the daemon | `capabilities`, `refresh_capabilities`, `status` |
| Run a prompt | `run_prompt`, `stream_prompt` |
| Create or reopen a session | `create_session`, `open_session` |
| Submit durable work | `session.send` |
| Inspect or recover a turn | `open_turn`, `turn.state`, `turn.wait` |
| Read history and activity | `session.transcript`, `session.attach`, `client.observe` |
| Handle approvals | `session.pending_approvals`, `session.respond_approval` |
| Control work explicitly | `turn.cancel`, `session.stop` |
| Session timers | `timer_owner`, `timer_prompts_to_client`, `session.timers`, `session.cancel_timer`, `timer_fired` events |

`AsyncClient` returns `AsyncSession`, `AsyncTurn` and `AsyncEventStream`
(`async for`, `aclose()`); `Client` returns `Session`, `Turn` and
`EventStream` (`for`, `close()`).

Timers are set by the session's model through its timer tool. Sessions created
with the same `timer_owner` share them. A due timer arrives on `session.attach`
as an event of kind `timer_fired` that belongs to no turn. With
`timer_prompts_to_client=True`, a timer's prompt is delivered in
`event.timer_fired.prompt` for your code to run, and the daemon does not start
a turn for it.

Options are frozen, keyword-only dataclasses: `SessionOptions`, `RunOptions`,
`SendOptions`, `AttachOptions`, `ObserveOptions`, `TranscriptOptions` and
`Limits`. Methods also accept their fields as keywords. `create_session` and
the prompt methods merge them over the client's `session_defaults`. Results,
events and states are frozen dataclasses.

Errors are one exception type, `ObeyError`, with a stable `code` and the
context needed for recovery: `session`, `turn_id`, `idempotency_key`,
`acceptance_indeterminate`, `decision_indeterminate`, `stderr_tail` and the raw
record (`raw_record`). `ObeyTimeoutError` also subclasses `TimeoutError`, and
`ObeyCanceledError` marks reported cancellation. Codes are data, so a new daemon
code is catchable without an SDK release:

`binary_not_found`, `canceled`, `closed_client`, `command_error`,
`daemon_error`, `indeterminate_acceptance`, `indeterminate_creation`,
`invalid_input`, `invalid_options`, `output_limit`, `protocol_error`,
`scope_mismatch`, `stream_misuse`, `timeout`, `unsupported_capability`,
`unsupported_protocol`, `incomplete_stream`, `approval_required`,
`unexpected_queue`, `result_unavailable`, `recovery_required`.

## Lifecycle rules worth knowing

- **Closing detaches.** `close()` and leaving a `with` block end this client's
  child processes. They never signal the daemon or stop a session.
- **Two timeouts.** `timeout` is your deadline; it ends the subprocess, not
  daemon work. `run_timeout` is forwarded to the CLI: `None` keeps its
  30-minute default and `0` disables it.
- **Acceptance is not completion.** `send` returns when the daemon accepts the
  turn. `turn.acceptance` reports `status`, `queue_position` and
  `deduplicated`. Call `turn.wait()` for the result.
- **Persist your key first.** Without an `idempotency_key`, the SDK generates
  one and reports it on the turn and on any error. To recover after a crash,
  store your own key before calling `send`.
- **Nothing is retried or approved for you.** Run, create, send, approve,
  cancel and stop are never retried automatically. There is no auto-approval,
  and one-shot runs never answer approvals.
- **Recovery is reported, not resolved.** For a turn in
  `TURN_RECOVERY_REQUIRED`, `turn.wait()` raises `ObeyError` with code
  `recovery_required`, and `turn.state()` reports the state. Neither resolves
  or replays the turn.
- **One consumer per stream.** Iterating a stream from two threads or tasks
  raises `stream_misuse`.
- **Cancellation is explicit.** `turn.cancel()` cancels one turn;
  `session.stop()` ends the session. Async task cancellation re-raises
  `CancelledError` after the child shuts down.
- **Unknowns are kept.** Unknown event kinds, fields and enum values are
  preserved in the raw record, never dropped and never an error. The exceptions
  are an unknown terminal status and an unknown acceptance status: the outcome
  cannot be judged from them, so the call fails with a protocol error.

## Compatibility

The SDK reads the CLI's advertised protocols and the daemon's features before
each operation. It never infers support from a version number. An operation the
installed Obey cannot serve fails with `unsupported_protocol` or
`unsupported_capability` before anything is created.

| Obey | Support |
| --- | --- |
| 0.12.0 | One-shot prompts with live events, discovery, sessions, approvals and controls. Timers raise `unsupported_protocol`. Verified by the Go SDK; this SDK has not been run against 0.12.0 |
| 0.13.0 | All of the above, plus session timers (`session_timers` v1 and v2). Verified against the stable release |

Platforms: the SDK is tested on Linux. macOS and Windows are unverified. On
Windows there is no graceful shutdown step: on timeout or close the CLI is
killed after the shutdown grace.

Behavior matches the [Obey Go SDK](https://github.com/Obedience-Corp/obey-go-sdk).
The TypeScript SDK, `@obedience-corp/obey-sdk`, is in development against the
same contract.

## Development

Requires [uv](https://docs.astral.sh/uv/) and [just](https://just.systems/).
`just --list` shows the recipes: `build`, `lint`, `test unit`,
`test conformance`, `test process`, `test consumer`, `test installed` and
`conformance check`.
`test process` runs the subprocess tests for both clients against a fake
`obey` in a disposable Docker container with the source mounted read-only.
`test consumer` builds the sdist and wheel in that container without network
access, checks that both carry the license, installs the wheel into a fresh
virtual environment, type checks a standalone consumer in strict mode and runs
it against the fake `obey`.
`test installed` installs the public Obey release with released Festival in a
disposable container and runs the SDK against a real daemon with a loopback
provider; see [integration evidence](https://github.com/Obedience-Corp/obey-python-sdk/blob/main/docs/integration-evidence.md).
[Releasing](https://github.com/Obedience-Corp/obey-python-sdk/blob/main/docs/releasing.md) describes the manual publish
steps.

## License

[Apache License 2.0](https://github.com/Obedience-Corp/obey-python-sdk/blob/main/LICENSE). The license covers this SDK; the Obey daemon is
distributed separately under its own terms.
