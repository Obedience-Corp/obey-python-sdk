# Obey Python SDK v0.4.1

```sh
pip install obey-sdk==0.4.1
```

- One-shot runs that name no camp now fill `pool_member` and `node` on `Result`.
  This needs Obey 0.15.2 or later; with an older Obey both stay empty, as before.

No API changes.

Verified live on macOS arm64 against Obey 0.15.2 with an isolated daemon: without a
camp, a run on a one-member local pool reported the member and machine, and a plain
Ollama run reported only the machine. Paired machines were not run live.

# Obey Python SDK v0.4.0

Adds pool, paired machine and usage reads, and reports which pool member and
machine served a turn.

```sh
pip install obey-sdk==0.4.0
```

- `pools()` returns pool status: slots, health and live speed per member.
- `machines()` lists the paired machines and `machine_status()` returns what
  each last reported.
- `usage_rollup()` returns token and cost totals grouped by model, provider,
  machine, member or agent.
- `min_context` on `create_session` and one-shot runs sets the smallest
  context window the session needs. A pool session is placed only on members
  whose context holds it.
- `Result` and the `Completion` event carry `pool_member` and `node`, the pool
  member and machine that served the turn. Both are empty when unknown, for
  example from Obey 0.14.0 or a hosted provider. `turn.wait` fills them for any
  turn that ran on a pool. A one-shot run fills them only when it names a camp and the installed Obey
  supports run protocol v2. Without a camp, `run_prompt` uses Obey's final-only
  run output (protocol v1), which does not carry them.

The new calls and `min_context` need Obey 0.15.0 or later. Each checks the
capability the installed Obey advertises and raises `unsupported_protocol` on
an older release before running anything.

Verified against the public Obey 0.15.0 release in two runs. On Linux, with a
loopback provider, discovery, `run_prompt`, persistent sessions, timers,
approvals and cancel all passed, and Obey 0.15.0 advertised the pool, machine,
usage and `min_context` protocols. On macOS arm64, with a one-member local
pool, `pools()` reported the member up with its slots and context, `machines()`
returned an empty list, a pool `run_prompt` with a camp and `min_context`
completed with `pool_member` and `node` set, a `min_context` larger than any
member's context was refused before a session was created, and `usage_rollup()`
returned a row for the machine. `machine_status()` and paired machines were not
run live. Python 3.11+, Apache-2.0, standard-library-only runtime.

See [compatibility](compatibility.md) for which Obey releases support which
features.

# Obey Python SDK v0.3.1

First release on PyPI. It follows the Obey Go SDK v0.3.1. Version 0.3.0 was
prepared but never published; 0.3.1 is the same release plus
`ProviderInfo.on_device`.

```sh
pip install obey-sdk==0.3.1
```

- `Client` and `AsyncClient` share one API: capabilities, daemon status,
  provider and model discovery with preflight, and one-shot prompts through
  `run_prompt` and `stream_prompt`.
- `create_session`, durable `send`/`wait`, `open_turn`, transcripts,
  `attach` and `observe`, pending approvals with `respond_approval`,
  `turn.cancel` and `session.stop`.
- `ProviderInfo.on_device` reports whether what a provider is sent stays on
  this machine. It is `None` from an Obey that predates it; treat `None` as
  not on device.
- Session timers: `timer_owner` and `timer_prompts_to_client` on sessions and
  one-shot runs, `session.timers()`, `session.cancel_timer()` and `timer_fired`
  events on attach.
- One `ObeyError` type with stable codes and the identity needed for recovery.
  Nothing is retried or approved for you.

Verified against the public Obey 0.13.0 release with a loopback provider,
including timers, approvals and cancel. Timers need an Obey that advertises the
`session_timers` protocol (version 2 for `timer_prompts_to_client`); older
releases return `unsupported_protocol` before creating anything. Python 3.11+,
Apache-2.0, standard-library-only runtime. Tested on Linux and on macOS 26.5
arm64 with Python 3.11 and 3.13; Windows is unverified.

See [compatibility](compatibility.md) for the differences from the Go SDK.
