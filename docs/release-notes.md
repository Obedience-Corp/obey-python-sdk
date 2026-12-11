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
