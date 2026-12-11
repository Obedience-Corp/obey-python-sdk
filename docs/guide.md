# SDK guide

This guide walks through the API by task. Each method exists on `Client` and,
as a coroutine, on `AsyncClient`. [Sessions and recovery](lifecycle.md) has the
rules behind these calls, and [errors](errors.md) lists every error code.

The samples below assume `client` is an open `Client` and `session` is a
`Session`.

## Clients

```python
from obey import Client, Limits, SessionOptions

client = Client.from_path(
    camp="my-camp",
    session_defaults=SessionOptions(provider="your-provider", model="your-model"),
    limits=Limits(shutdown_grace=5.0),
)
client.close()
```

`Client.from_path` finds `obey` on `PATH`. `Client("/path/to/obey")` uses a
specific executable. A client starts one `obey` process per call and has no
connection to keep open. `close()`, or leaving a `with` block, ends the
processes this client started. It never stops a session.

Every method takes `timeout`, your deadline in seconds. When it passes, the
call raises `ObeyTimeoutError` and the `obey` process is stopped. Work the
daemon already accepted keeps running.

## Run one prompt

```python
result = client.run_prompt("Summarize the current project", provider="your-provider")
print(result.text, result.usage.output_tokens, result.session.session_id)
```

`stream_prompt` returns a stream of events and the same result at the end. A
one-shot run creates its own session and stops it when the run ends. It cannot
answer a tool approval; it fails with `approval_required` instead.

Options come as keywords or as a `RunOptions` value: `provider`, `model`,
`agent`, `agent_profile`, `mode`, `reasoning_effort`, `working_directory`,
`files`, `run_timeout`, `require_live_events`, `timer_owner` and
`timer_prompts_to_client`.

## Durable sessions and turns

```python
from obey import SessionRef

session = client.create_session(provider="your-provider", model="your-model")
saved = (session.ref.camp_id, session.ref.session_id)

turn = session.send("Draft the release notes", idempotency_key="job-42")
print(turn.acceptance)
print(turn.wait().text)

later = client.open_session(SessionRef(*saved))
```

`send` returns once the daemon accepts the turn, which may be queued behind
another. `turn.wait()` returns the result. `turn.state()` reads the turn
without waiting. Save the session reference and your idempotency key; with
them, `open_session` and a repeated `send` pick the work up after a restart.
`client.open_turn(TurnRef(...))` reopens a turn directly.

`turn.cancel()` cancels one turn. `session.stop()` ends the session. Nothing
else stops a session.

## Approvals

Sessions in `supervised` mode stop at each gated tool call until you decide.

```python
from obey import ApprovalDecision

for approval in session.pending_approvals():
    print(approval.tool_name, approval.arguments)
    session.respond_approval(
        ApprovalDecision(call_id=approval.call_id, approve=False, reason="not in scope")
    )
```

The SDK never approves anything for you. A call that was already decided or
expired fails with `approval_resolved`, `approval_expired` or `stale_call`.

## History and live activity

```python
page = session.transcript(page_size=50)
for entry in page.entries:
    print(entry.sequence, entry.kind, entry.content)

with session.attach(no_backfill=True) as stream:
    for event in stream:
        print(event.kind)
```

`transcript` pages through the durable history; pass `page.next_cursor` to
read the next page. `attach` follows one session. `client.observe` follows
every session in a camp, including the ones people start in their own
terminal; recent history arrives in `event.history`. Closing a stream detaches;
the session keeps running.

## Timers

A session's model can set timers. Give sessions a `timer_owner` to share them,
and set `timer_prompts_to_client=True` to have a due timer's prompt delivered
to you instead of starting a turn.

```python
for timer in session.timers():
    print(timer.timer_id, timer.label, timer.due_at)
    session.cancel_timer(timer.timer_id)
```

A due timer arrives on `session.attach` as an event of kind `timer_fired`.

## Providers and models

```python
from obey import PreflightRequest

for provider in client.providers().providers:
    print(provider.id, provider.type, provider.enabled, provider.on_device)

models = client.models("your-provider")
ready = client.preflight(PreflightRequest(provider="your-provider", model="your-model"))
print([m.id for m in models.models], ready.ready)
```

These read what the daemon is configured with, so your application does not
keep its own provider list. `refresh_models` asks the provider for a fresh
model list.

`on_device` says whether what a provider is sent stays on this machine: a
local runtime or OpenAI-compatible server on a loopback address, or Apple's
on-device model. It describes the endpoint Obey calls, not where a loopback
proxy forwards. It is `None` from an Obey that predates the field; treat
`None` as not on device.

A model capability of `None` is unknown, not false. `preflight` is a snapshot,
not a reservation.

## Checking what Obey supports

```python
capabilities = client.capabilities()
status = client.status()
print(capabilities.health_status, status.version, status.features)
```

The SDK checks these itself before each call and raises
`unsupported_protocol` or `unsupported_capability` before creating anything
the installed Obey cannot serve. `capabilities()` is cached per client;
`refresh_capabilities()` reads it again. [Compatibility](compatibility.md)
lists which Obey releases support what.
