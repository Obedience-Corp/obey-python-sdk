# Integration evidence

## Public installed-release check

`just test installed` mirrors the Go SDK's installed lane: the same Festival
bootstrap, the same receipt checks and the same daemon fixture.

1. **Builds the candidate.** The wheel is built from the current source; the
   build fetches its pinned backend, hatchling 1.33.0, from PyPI. The wheel is
   installed by its public name, `obey-sdk`, into a fresh virtual environment
   with no package index, and that environment must hold `obey-sdk` and nothing
   else. It is a local candidate, not a published release.
   `tests/consumer/installed/selftest.py` then checks the loopback provider and
   the daemon shutdown handling, as Go's `main_test.go` and
   `lifecycle_process_test.go` do, plus the fixture's scripted tool calls and
   held requests.
2. **Installs Obey.** Released Festival installs stable Obey from its verified
   official marketplace. This runs in a disposable, non-root Docker container.
3. **Records evidence.** The installer receipts, marketplace verification,
   versions, source revision and executable hashes go to
   `.test-output/installed/`. Runtime sockets and databases stay inside the
   container.
4. **Runs the check.** `tests/consumer/installed/check.py` imports only `obey`
   and the standard library. It owns a foreground daemon with an isolated
   configuration and a fixture camp. The only provider is an OpenAI-compatible
   loopback fixture with a dummy key, so the lane needs no credentials, private
   checkout or paid inference. The fixture answers with the fixed text by
   default; a step can script a tool call with a fresh call ID, or hold a
   request open until the check releases it.

The check asserts the following, in order:

- **Capabilities and status.** `capabilities()` returns a valid doctor document
  and `status()` reports the daemon features. `status().version` is not empty
  and matches `obey version`.
- **Discovery:**
  - `providers()` returns the daemon-owned route without contacting the provider.
  - `models()` keeps the raw model ID and leaves capabilities unknown.
  - `refresh_models()` performs exactly one fetch.
  - `preflight()` passes for the configured route and reports tools-off and live
    events as unsupported.
  - Discovery creates no session and no inference.
- **AsyncClient.** `AsyncClient` returns the same protocols, daemon features
  and provider IDs as `Client`.
- **Live events.** When the release does not advertise run protocol v2,
  requiring live events fails with `unsupported_capability` before any session
  or provider request.
- **`run_prompt`:**
  - The exact fixture answer comes back from one provider request.
  - The protocol is v1 or v2, and the result has the session and camp identity.
  - Cleanup is `stopped`, and an independent CLI readback shows the session
    stopped with one turn.
- **Persistent sessions, when advertised:**
  - `create_session`, then `send` with a caller key.
  - `wait` returns the exact answer for the original turn.
  - A same-key resend returns the original turn, marked deduplicated, with no
    second provider request.
  - `state` reports the turn completed.
  - The transcript holds the completion.
  - There are no pending approvals.
  - `attach` replays backfill up to its marker.
  - A finite `observe` ends cleanly.
  - `stop`, with a CLI readback of the stopped session and the exact session set.
- **Persistent sessions, when not advertised.** The lane requires a typed
  `unsupported_protocol` refusal with no change to the session set or the
  provider request count.
- **Session timers, when `session_timers` v2 is advertised.** A session is
  created with `timer_owner` and `timer_prompts_to_client`:
  - The fixture scripts the model's `timer` tool to set a 10 minute timer.
    `timers()` lists it on `Client` and `AsyncClient` alike.
  - `cancel_timer` returns it, `timers()` is then empty, and cancelling it
    again fails with `not_found`.
  - With `attach` open past its marker, the model sets a 2 second timer with a
    prompt. A `timer_fired` event with no turn arrives about 2 seconds later
    and carries the prompt. No provider request follows, `timers()` is empty,
    and the stopped session's readback shows two turns.
  - When not advertised, timer options fail with `unsupported_protocol`.
- **Approve, when advertised.** In a supervised session the fixture scripts a
  `camp_command` call. The call waits in `pending_approvals()` with its scripted
  call ID and arguments, and no further provider request is made. After
  `respond_approval` approves it, the turn finishes, the provider receives the
  tool's result, and nothing is left pending.
- **Cancel, when advertised.** The fixture holds the turn's provider request
  open. `turn.cancel()` reports `TURN_CANCELLED`, `wait` fails with `canceled`,
  and `state` reports the turn cancelled.
- **After the daemon stops:**
  - Discovery fails with `daemon_unavailable`.
  - A prompt fails with a typed error and no invented session.
  - Nothing starts a daemon or sends a provider request.

Options:

- `FESTIVAL_VERSION` pins the bootstrap release; the default is `latest`.
- `OBEY_EXPECT_VERSION` fails unless Festival installs exactly that Obey version.
  The check happens before the daemon starts, and the executable's own version
  must also match the receipt.
- `OBEY_REQUIRE_PERSISTENT=1` fails when the release does not advertise the
  persistent protocols.

The SDK check stops after 150 seconds, and each install step has its own
timeout.

## Obey 0.15.0, 2026-12-21

Run with `OBEY_EXPECT_VERSION=0.15.0 OBEY_REQUIRE_PERSISTENT=1 just test
installed`. The SDK candidate was `9c85e0c86d6a69d911b2f8faaa789e645757f4fb`
with the version set to 0.4.0 and not yet committed, so the tree was dirty.
It passed on Linux arm64 (Docker on an Apple silicon host). The wheel was
`obey_sdk-0.4.0-py3-none-any.whl`, SHA-256
`5f443f6919bebca915b1e3bdf2a14adf623bd4653ca18d2cf98ad51ede7f0aea`, run on
Python 3.11.18 with uv 0.7.13. The consumer environment held only
`obey-sdk==0.4.0`, and all four self-tests passed.

| Component | Version | Provenance |
| --- | --- | --- |
| Festival | 0.3.46 | bootstrap: latest |
| camp | v0.23.0 | commit `5c081720d73c` |
| Obey | 0.15.0 (stable) | commit `a4c2a762` |

- Obey was installed from verified `official-obey`, marketplace commit
  `2d36e623135f329a9501b03f0a0cfa198819bbdc`.
- Executable SHA-256:
  `2eec2eaeb9d054c83d69045e1401060da3bb8943450a190bd442bae5c72bfd3a`.

Results:

- **Capabilities and status.** The doctor document advertised 19 protocols:
  the 14 that 0.13.0 advertised plus `session_min_context`, `pools_status`,
  `machines_list`, `machines_status` and `usage_rollup`, each at version 1.
  Status reported 17 daemon features and version `0.15.0`.
- **Discovery.** It passed every assertion above. `AsyncClient` matched
  `Client`.
- **`run_prompt`.** Protocol v2 returned the exact answer from one provider
  request, with cleanup `stopped`.
- **Persistent sessions.** Create, send, wait, same-key deduplication, state
  and stop passed. The transcript returned 6 entries; attach replayed 7 events
  up to its marker; observe returned 2 events and ended cleanly.
- **Session timers.** The model's timer was listed by both clients and
  cancelled, and a second cancel returned `not_found`. The 2 second prompt
  timer fired 2.1 seconds after its turn was sent and started no turn.
- **Approve.** The scripted `camp_command` call waited for approval under call
  ID `call_fixture_3`, then ran once after approval.
- **Cancel.** The held turn was cancelled; `wait` failed with `canceled` and the
  state read `TURN_CANCELLED`.
- **Daemon stopped.** Discovery returned `daemon_unavailable`, with no
  auto-start and no provider request. The fixture served 9 chat requests in
  total.

Not exercised by this run:

- **The 0.4.0 additions.** The check does not call `pools()`, `machines()`,
  `machine_status()` or `usage_rollup()`, does not pass `min_context`, and
  serves no pool turn. The macOS run below covers most of them.
- The refusal paths, live events, timers run by the daemon and denied
  approvals, as in the 0.13.0 run below.

## Obey 0.15.0 pool calls on macOS, 2026-12-21

A manual run, not a `just` lane. The published Obey 0.15.0 macOS arm64
executable, byte-identical to the public release archive, ran an isolated
daemon with its own home, socket and data directory. Its only pool,
`smokepool`, had one Ollama member, `local`, with a 32768 token context and 2
slots. A script ran this branch's SDK with `uv run --project` and
`Client.from_path(camp=...)`.

Results:

- `pools("smokepool")` reported member `local` up, with 2 slots and a 32768
  token context.
- `machines()` succeeded and returned no machines; none were paired.
- `run_prompt` with provider and model `smokepool` and `min_context=8192`
  completed, with `pool_member` `local` and `node` `local`.
- `run_prompt` with `min_context=2000000` raised `ObeyError` with code
  `indeterminate_creation`; Obey reported that no pool member can serve the
  session.
- `usage_rollup(UsageRollupRequest(since="24h", by=("machine",)))` returned a
  row for machine `local`.

Not exercised: `machine_status()`, entries for paired machines, a pool member
on another machine, and Windows.

## Obey 0.13.0, 2026-12-09

SDK candidate `e5e20f44c172f594c9f489f15763a3d350a5e8b1` (clean tree) passed on
Linux arm64 (Docker on an Apple silicon host). The wheel was
`obey_sdk-0.0.0-py3-none-any.whl`, SHA-256
`15f21d2b0e0b293c5e5706abb1446396b81f60b2ffccd1033fd574427998ef64`, run on
Python 3.11.18 with uv 0.7.13. The consumer environment held only
`obey-sdk==0.0.0`, and all four self-tests passed.

| Component | Version | Provenance |
| --- | --- | --- |
| Festival | 0.3.43 | bootstrap: latest |
| camp | v0.22.0 | commit `25d1bd061394` |
| Obey | 0.13.0 (stable) | commit `72756a38` |

- Obey was installed from verified `official-obey`, marketplace commit
  `84151d79cfeb15a3d88f3a1367c5a1538743c5c8`.
- Executable SHA-256:
  `21f233ece4ad242bf56e78aa358c9714d2eb7499b0a05419a28d7d612ce88549`.

Results:

- **Capabilities and status.** The doctor document advertised 14 protocols:
  run v1 and v2, create, send, attach, approve, stop, turn cancel, observe,
  machine read errors, daemon status, the three provider protocols, and session
  timers v1 and v2. Status reported 17 daemon features and version `0.13.0`.
- **Discovery.** It passed every assertion above, with no endpoint request
  during inventory and one catalog fetch for the explicit refresh.
- **`run_prompt`.** Protocol v2 returned the exact answer from one provider
  request, with cleanup `stopped`. The CLI readback showed the session stopped
  with one turn.
- **Persistent sessions.** Create, send, wait, same-key deduplication and state
  passed, with two provider requests in total. The transcript returned 6
  entries, including the completion; attach replayed 7 events up to its marker;
  observe returned 2 events and ended cleanly. Stop and the CLI readback passed.
- **Session timers.** The model's timer was listed identically by both clients,
  cancelled, and a second cancel returned `not_found`. The 2 second prompt
  timer fired 2.1 seconds after its turn was sent, as a `timer_fired` event
  carrying the prompt, with no provider request after it. The readback showed
  two turns.
- **Approve.** The scripted `camp_command` call waited for approval under call
  ID `call_fixture_3`; after approval the provider received the tool result and
  the turn finished.
- **Cancel.** The held turn was cancelled; `wait` failed with `canceled` and the
  state read `TURN_CANCELLED`.
- **Daemon stopped.** Discovery returned `daemon_unavailable`, with no
  auto-start and no provider request. The fixture served 9 chat requests in
  total.

Not exercised by this run:

- **Refusal paths.** Because 0.13.0 advertises run v2, the persistent
  protocols, session timers, approve and cancel, their refusal branches did not
  run against a real CLI. The process lane covers them.
- **Live events.** These were not streamed; the run used `run_prompt` only.
- **Timers run by the daemon.** Every timer session used
  `timer_prompts_to_client`, so a prompt timer that starts a daemon turn, a
  plain reminder firing, and repeating timers were not exercised.
- **Denied approvals.** Only the approve decision ran.

This proves orchestration against the public daemon with a loopback provider. It
does not prove model quality, enforcement of tools-off, live event streaming from
a real provider, or automatic service setup: Docker has no systemd, so the check
owns its foreground daemon.

### Observations

- Obey 0.13.0 names the Ping field `daemon_version`. The SDK reads it and falls
  back to `version`; Go reads only `version`. See
  [compatibility](compatibility.md).
- Obey records tool call IDs per session. A provider that reuses a call ID in a
  later turn of the same session makes that turn fail to persist ("duplicate
  call identity") and leaves it running, so the fixture numbers its calls.
