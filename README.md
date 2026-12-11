<p align="center">
  <img src="https://raw.githubusercontent.com/Obedience-Corp/obey-python-sdk/main/docs/images/banner.jpg" alt="Obey banner" width="400">
</p>

<h1 align="center">Obey Python SDK</h1>

<p align="center">Run and track agent work from Python through the Obey daemon.</p>

<p align="center">
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&amp;logoColor=white" alt="Python 3.11+"></a>
  <a href="https://pypi.org/project/obey-sdk/"><img src="https://img.shields.io/pypi/v/obey-sdk.svg" alt="PyPI version"></a>
  <a href="https://github.com/Obedience-Corp/obey-python-sdk/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-Apache%202.0-blue.svg" alt="License: Apache 2.0"></a>
  <a href="https://github.com/Obedience-Corp/festival"><img src="https://img.shields.io/badge/built%20with-Festival-7c3aed.svg" alt="Built with Festival"></a>
</p>

<p align="center">
  <a href="#installation">Installation</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#examples">Examples</a> ·
  <a href="#what-you-can-do">API</a>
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
[compatibility](https://github.com/Obedience-Corp/obey-python-sdk/blob/main/docs/compatibility.md).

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

The async client has the same methods. This one streams events as they arrive:

```python
import asyncio

from obey import AsyncClient


async def main() -> None:
    async with AsyncClient.from_path(camp="my-camp") as client:
        stream = await client.stream_prompt(
            "Explain this repository", provider="your-provider", model="your-model"
        )
        async with stream:
            async for event in stream:
                print(event.kind)
            result = await stream.result()
        print(result.text)


asyncio.run(main())
```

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

`Client` and `AsyncClient` have the same methods. Closing a client ends its
`obey` child processes. It never stops a session; only `session.stop()` does.

Every `send` carries an idempotency key. Store your own key before you send,
and sending again with that key after a crash returns the original turn
instead of running the work twice. The SDK never retries or approves anything
for you. [Sessions and recovery](https://github.com/Obedience-Corp/obey-python-sdk/blob/main/docs/lifecycle.md)
covers queued turns, cancellation and what happens when the daemon cannot tell
whether work ran.

## Examples

| Example | Shows |
| --- | --- |
| [durable_job.py](https://github.com/Obedience-Corp/obey-python-sdk/blob/main/examples/durable_job.py) | A job that survives a restart: save the key and session, send, wait |
| [approvals.py](https://github.com/Obedience-Corp/obey-python-sdk/blob/main/examples/approvals.py) | Approving or denying the pending tool calls of a supervised session |
| [observe.py](https://github.com/Obedience-Corp/obey-python-sdk/blob/main/examples/observe.py) | Following activity across every session in a camp |
| [timers.py](https://github.com/Obedience-Corp/obey-python-sdk/blob/main/examples/timers.py) | Receiving a due timer's prompt in your code |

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
created. [Errors](https://github.com/Obedience-Corp/obey-python-sdk/blob/main/docs/errors.md)
lists every code.

## Platform support

| Platform | Status |
| --- | --- |
| Linux | Tested, including against the released Obey 0.13.0 |
| macOS | Not yet verified |
| Windows | Not yet verified. On timeout or close the CLI is killed without a graceful shutdown step |

[Compatibility](https://github.com/Obedience-Corp/obey-python-sdk/blob/main/docs/compatibility.md)
covers which Obey releases support which features and how this SDK differs
from the [Obey Go SDK](https://github.com/Obedience-Corp/obey-go-sdk).
[Development](https://github.com/Obedience-Corp/obey-python-sdk/blob/main/docs/development.md)
describes the test lanes.

## License

[Apache License 2.0](https://github.com/Obedience-Corp/obey-python-sdk/blob/main/LICENSE).
The license covers this SDK. The Obey daemon is proprietary and distributed
separately under its own terms.
