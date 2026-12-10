# Integration evidence

## Public installed-release check

`just test installed` mirrors the Go SDK's installed lane: the same Festival
bootstrap, the same receipt checks and the same daemon fixture.

1. **Builds the candidate.** The wheel is built from the current source and
   installed by its public name, `obey-sdk`, into a fresh virtual environment
   with no package index. It is a local candidate, not a published release.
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
   checkout or paid inference.

The check asserts the following, in order:

- **Capabilities and status.** `capabilities()` returns a valid doctor document
  and `status()` reports the daemon features.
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

## Obey 0.13.0, 2026-12-09

SDK candidate `f3a891594ffe50da6998c4849f2b380f7592426a` (clean tree) passed on
Linux arm64 (Docker on an Apple silicon host). The wheel was
`obey_sdk-0.0.0-py3-none-any.whl`, SHA-256
`f70c29187c8b402e402e8c4b3348ad53f5fe31a3f3bb54f44041c4945ffe2095`, run on
Python 3.11.18 with uv 0.7.13.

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

- **Capabilities and status.** The doctor document advertised 14 protocols,
  including run protocol v2 and every persistent protocol. Status reported 17
  daemon features.
- **Discovery.** It passed every assertion above, with no endpoint request
  during inventory and one catalog fetch for the explicit refresh.
- **`run_prompt`.** Protocol v2 returned the exact answer from one provider
  request, with cleanup `stopped`. The CLI readback showed the session stopped
  with one turn.
- **Persistent sessions.** Create, send, wait, same-key deduplication and state
  passed, with two provider requests in total. The transcript returned 6
  entries, including the completion; attach replayed 7 events up to its marker;
  observe returned 2 events and ended cleanly. Stop and the CLI readback passed.
- **Daemon stopped.** Discovery returned `daemon_unavailable`, with no
  auto-start and no provider request.
- **Version mismatch (negative check).** `OBEY_EXPECT_VERSION=0.0.1` failed
  with `Expected Obey 0.0.1, but Festival installed 0.13.0` before any daemon
  or SDK check ran. The container was removed.

This proves orchestration against the public daemon with a loopback provider. It
does not prove model quality, enforcement of tools-off, live event streaming from
a real provider, or automatic service setup: Docker has no systemd, so the check
owns its foreground daemon.

### Observation

`DaemonStatus.version` is empty against Obey 0.13.0. The daemon's Ping payload
names the field `daemon_version`, and the SDK reads `version`, as the Go SDK's
`Status` does. The daemon features and hostname decode correctly. Both SDKs
need the same change, so it is left to a change made in Go first.
