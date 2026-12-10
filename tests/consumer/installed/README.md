# Public installed-release consumer

Run from the repository root:

```sh
just test installed
```

The driver builds the candidate wheel and installs it by its public name into a
fresh virtual environment. It then bootstraps released Festival and installs
stable Obey from the verified official marketplace. `check.py` runs the actual
daemon with an isolated camp and a deterministic OpenAI-compatible loopback
provider with a dummy key. All configuration, sockets, databases and child
processes belong to a disposable non-root Docker container. Only evidence is
exported, and the driver removes its own container on success or failure.

`check.py` requires both `OBEY_SDK_TEST_CONTAINER=1` and Docker's isolation
marker before any fixture write. Do not run it on the host.

The check covers:

- capabilities and daemon status
- provider and model discovery without inference
- `run_prompt` through the owned session's cleanup
- persistent create, send, wait, same-key deduplication, state, transcript,
  pending approvals, attach, observe and stop when advertised, and a safe
  refusal otherwise
- session timers: list on both clients, cancel, `not_found`, and a 2 second
  prompt timer delivered to the client as a `timer_fired` event
- a supervised tool call approved through `respond_approval`
- a held turn cancelled through `turn.cancel`
- a typed failure without automatic daemon startup after its own daemon stops

`FESTIVAL_VERSION` selects the bootstrap version (`latest` by default).
`OBEY_EXPECT_VERSION` fails unless Festival installs exactly that Obey version.
`OBEY_REQUIRE_PERSISTENT=1` fails when stable Obey lacks the persistent APIs.
`OBEY_SDK_INSTALLED_OUTPUT` selects the evidence directory (default
`.test-output/installed`); use a new directory to keep several runs.

See [integration evidence](../../../docs/integration-evidence.md) for results.
