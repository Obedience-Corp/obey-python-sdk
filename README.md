<p align="center">
  <img src="docs/images/banner.jpg" alt="Obey banner" width="400">
</p>

<h1 align="center">Obey Python SDK</h1>

<p align="center">Run and track agent work from Python through the Obey daemon.</p>

<p align="center">
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&amp;logoColor=white" alt="Python 3.11+"></a>
  <a href="https://pypi.org/project/obey-sdk/"><img src="https://img.shields.io/pypi/v/obey-sdk.svg" alt="PyPI version"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache%202.0-blue.svg" alt="License: Apache 2.0"></a>
  <a href="https://github.com/Obedience-Corp/festival"><img src="https://img.shields.io/badge/built%20with-Festival-7c3aed.svg" alt="Built with Festival"></a>
</p>

<p align="center">
  <a href="#installation">Installation</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#examples">Examples</a> ·
  <a href="docs/guide.md">API</a>
</p>

Obey is a daemon that runs on your machine and keeps one record of every agent
session there: the ones your code starts and the ones people start in their own
terminal. With this SDK your Python code can start agent work on any provider
the daemon has configured, and that work keeps going if your process restarts.
You can also answer tool approvals, handle reminders the agent schedules and
watch activity across a camp, the workspace a set of sessions belongs to.

## Installation

```sh
pip install obey-sdk
```

or, in a uv project, `uv add obey-sdk`. The package is imported as `obey`.
An unrelated PyPI package named `obey` uses the same import name, so do not
install both in one environment; see
[compatibility](docs/compatibility.md).

You also need:

- Python 3.11 or later. The SDK has no runtime dependencies.
- The `obey` CLI on your `PATH`, installed with the
  [Festival installer](https://github.com/Obedience-Corp/festival).
- A running Obey daemon with a camp, provider and model configured. The SDK
  never starts, stops or configures the daemon.

This is a 0.x release. The API may change between minor versions before 1.0.

## Quick start

Replace the camp, provider and model with ones your daemon has configured.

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

The async client has the same methods. This one prints the answer as it arrives:

```python
import asyncio

from obey import AsyncClient, EventKind


async def main() -> None:
    async with AsyncClient.from_path(camp="my-camp") as client:
        stream = await client.stream_prompt(
            "Explain this repository", provider="your-provider", model="your-model"
        )
        async with stream:
            async for event in stream:
                if event.kind is EventKind.MESSAGE_DELTA and event.delta is not None:
                    print(event.delta.text, end="", flush=True)
            result = await stream.result()
        print(f"\n{result.usage.output_tokens} output tokens")


asyncio.run(main())
```

Some providers return only the final answer. Then the stream has no
`message_delta` events and `stream.fidelity` is `final_only`.

A one-shot prompt like these creates its own session and stops it when it
finishes. When the work has to outlive your process, create a session and send
turns to it.

## What you can do

| Task | Method |
| --- | --- |
| Run one prompt | `run_prompt`, `stream_prompt` |
| Start or reopen a durable session | `create_session`, `open_session` |
| Send work and wait for the result | `session.send`, `turn.wait`, `turn.state` |
| Recover a turn after a restart | `open_turn`, or `session.send` again with the same `idempotency_key` |
| Answer tool approvals | `session.pending_approvals`, `session.respond_approval` |
| Watch activity | `session.attach`, `client.observe` |
| Read history | `session.transcript` |
| Manage timers the model set | `session.timers`, `session.cancel_timer`, `timer_fired` events |
| Stop work | `turn.cancel`, `session.stop` |
| List providers and models | `providers`, `models`, `refresh_models`, `preflight` |
| Check the installed Obey | `capabilities`, `refresh_capabilities`, `status` |
| Read pools, paired machines and usage | `pools`, `machines`, `machine_status`, `usage_rollup` |

`Client` and `AsyncClient` have the same methods. The [guide](docs/guide.md)
walks through each one. Closing a client ends its `obey` child processes. It
never stops a session; only `session.stop()` does.

Every `send` carries an idempotency key. Store your own key before you send,
and sending again with that key after a crash returns the original turn
instead of running the work twice. The SDK never retries or approves anything
for you. [Sessions and recovery](docs/lifecycle.md)
covers queued turns, cancellation and what happens when the daemon cannot tell
whether work ran.

## Examples

| Example | Shows |
| --- | --- |
| [durable_job.py](examples/durable_job.py) | A job that survives a restart: save the key and session, send, wait |
| [approvals.py](examples/approvals.py) | Approving or denying the pending tool calls of a supervised session |
| [observe.py](examples/observe.py) | Following activity across every session in a camp |
| [timers.py](examples/timers.py) | Receiving a due timer's prompt in your code |
| [pools.py](examples/pools.py) | Running on a pool, reading its free slots and usage by machine |

## Errors

Every failure raises `ObeyError`. Its `code` is a stable string, and it carries
what you need to recover: the session, the turn, the idempotency key and, for
a one-shot prompt, the partial result.

```python
from obey import Client, ObeyError

with Client.from_path(camp="my-camp") as client:
    try:
        result = client.run_prompt(
            "Summarize the current project", provider="your-provider", model="your-model"
        )
        print(result.text)
    except ObeyError as error:
        print(error.code, error.message)
        if error.partial is not None:
            print("session:", error.partial.session.session_id)
```

`ObeyTimeoutError` is also a `TimeoutError`, and `ObeyCanceledError` marks a
cancellation. If the installed Obey cannot do what you asked, the call fails
with `unsupported_protocol` or `unsupported_capability` before anything is
created. [Errors](docs/errors.md)
lists every code.

## Pools and paired machines

A pool is a named group of local model runtimes, on this machine or on paired
ones. Use the pool's name as both provider and model. `min_context` is the
smallest context window the session needs: a pool session is placed only on
members whose context holds it, and Obey refuses the session when no member can.
The reads below are read-only. They need Obey 0.15.0 or later; an older Obey
raises `unsupported_protocol` before running anything. With Obey 0.15.0 or
later, a pool turn's `Result` (and its `Completion` event) names the member and
machine that served it in `pool_member` and `node`; both are empty when unknown.
`turn.wait` fills them for any turn that ran on a pool.
A one-shot run fills them only when it names a camp and the installed Obey
supports run protocol v2. Without a camp, `run_prompt` uses Obey's final-only
run output (protocol v1), which does not carry them.

```python
from obey import Client, UsageRollupRequest

with Client.from_path(camp="my-camp") as client:
    result = client.run_prompt(
        "Summarize the open work", provider="team-pool", model="team-pool", min_context=32768
    )
    print(result.text)

    for pool in client.pools("team-pool").pools:
        free = sum(m.available_slots for m in pool.members if m.enabled)
        print(f"{pool.name}: {free} of {pool.total_slots} slots free")

    rollup = client.usage_rollup(UsageRollupRequest(since="24h", by=("machine",)))
    for row in rollup.rows:
        print(row.machine, row.attempts, row.tokens_input + row.tokens_output)
```

`machines()` lists the paired machines and `machine_status()` returns what each
last reported, with the daemon's report left uninterpreted in `report`.
`min_context` also works on `create_session`.

## Platform support

| Platform | Status |
| --- | --- |
| Linux | Tested, including against the released Obey 0.15.0 |
| macOS | Tested on macOS 26.5 arm64 with Python 3.11 and 3.13, including against Obey CLI 0.12.0 ([evidence](docs/native-macos-evidence.md)) |
| Windows | Not yet verified. On timeout or close the CLI is killed without a graceful shutdown step |

[Compatibility](docs/compatibility.md)
covers which Obey releases support which features and how this SDK differs
from the [Obey Go SDK](https://github.com/Obedience-Corp/obey-go-sdk).
[Development](docs/development.md)
describes the test lanes.

## License

[Apache License 2.0](LICENSE).
The license covers this SDK. The Obey daemon is proprietary and distributed
separately under its own terms.
