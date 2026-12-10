"""An independent consumer that drives an installed Obey release through the SDK.

It imports only the public ``obey`` package and the standard library. It runs
inside the disposable container started by ``just test installed``: it owns a
foreground daemon with an isolated configuration, a fixture camp and an
OpenAI-compatible loopback provider with a dummy key, so no credentials or
external inference are involved. Evidence goes to ``--evidence-dir``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import datetime, timedelta
from enum import Enum
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from pathlib import Path
from typing import Any

from obey import (
    AsyncClient,
    Capabilities,
    CheckState,
    CleanupDisposition,
    Client,
    EventKind,
    ObeyError,
    PreflightRequest,
    Session,
    SessionRef,
    StreamFidelity,
    ToolPolicy,
    TurnStatus,
)

ANSWER = "deterministic fixture response"
FIXTURE_KEY = "fixture-not-a-secret"
PROVIDER = "fixture-openai"
MODEL = "fixture-model"
RUNTIME = Path("/demo/runtime")
CALL = 30.0


class CheckFailed(Exception):
    pass


def require(condition: bool, message: str) -> None:
    if not condition:
        raise CheckFailed(message)


@dataclass
class Report:
    success: bool = False
    error: str = ""
    obey_version: str = ""
    sdk_version: str = ""
    protocols: dict[str, Any] = field(default_factory=dict)
    daemon_features: dict[str, bool] = field(default_factory=dict)
    run_protocol: int = 0
    run_session: dict[str, str] = field(default_factory=dict)
    run_cleanup: str = ""
    live_events: str = "advertised_not_verified"
    live_events_error_code: str = ""
    persistent: str = "not_tested"
    persistent_error_code: str = ""
    persistent_ref: dict[str, str] | None = None
    session_ids_before: list[str] = field(default_factory=list)
    session_ids_after: list[str] = field(default_factory=list)
    async_matches_sync: bool = False
    history: dict[str, Any] = field(default_factory=dict)
    provider_requests: int = 0
    daemon_unavailable_code: str = ""
    no_auto_start: bool = False


class Fixture(BaseHTTPRequestHandler):
    """An OpenAI-compatible endpoint that streams one fixed answer."""

    lock = threading.Lock()
    requests = 0
    catalog_requests = 0

    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        if self.path != "/v1/models":
            self.send_error(404)
            return
        with Fixture.lock:
            Fixture.catalog_requests += 1
        model = {"id": MODEL, "object": "model", "created": 1, "owned_by": "fixture"}
        self.reply(200, "application/json", json.dumps({"object": "list", "data": [model]}))

    def do_POST(self) -> None:
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        if self.headers.get("Authorization") != "Bearer " + FIXTURE_KEY:
            self.send_error(401, "fixture authorization required")
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            request = json.loads(self.rfile.read(min(length, 1 << 20)))
        except ValueError:
            request = {}
        if (
            request.get("model") != MODEL
            or not request.get("stream")
            or not request.get("messages")
        ):
            self.send_error(400, "invalid fixture request")
            return
        with Fixture.lock:
            Fixture.requests += 1
        frames = []
        deltas: list[dict[str, str]] = [{"role": "assistant"}, {"content": ANSWER}, {}]
        for i, delta in enumerate(deltas):
            choice = {"index": 0, "delta": delta, "finish_reason": "stop" if i == 2 else None}
            chunk = {
                "id": "fixture-completion",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": MODEL,
                "choices": [choice],
            }
            frames.append("data: " + json.dumps(chunk) + "\n\n")
        frames.append("data: [DONE]\n\n")
        self.reply(200, "text/event-stream", "".join(frames))

    def reply(self, status: int, content_type: str, body: str) -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    @staticmethod
    def count() -> int:
        with Fixture.lock:
            return Fixture.requests

    @staticmethod
    def catalog_count() -> int:
        with Fixture.lock:
            return Fixture.catalog_requests


def plain(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return plain(asdict(value))
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [plain(v) for v in value]
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, timedelta):
        return value.total_seconds()
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)


class Probe:
    def __init__(self, args: argparse.Namespace, report: Report) -> None:
        self.binary = args.binary
        self.camp = args.camp
        self.workdir = args.workdir
        self.evidence = Path(args.evidence_dir)
        self.config = RUNTIME / "daemon.yaml"
        self.socket = RUNTIME / "daemon.sock"
        self.report = report
        self.daemon: subprocess.Popen[bytes] | None = None

    def write(self, name: str, value: Any) -> None:
        if isinstance(value, bytes):
            (self.evidence / name).write_bytes(value)
            return
        (self.evidence / name).write_text(json.dumps(plain(value), indent=2) + "\n")

    def command(self, *argv: str, timeout: float = CALL) -> bytes:
        env = {**os.environ, "OBEY_CONFIG": str(self.config)}
        done = subprocess.run(argv, env=env, capture_output=True, timeout=timeout, check=False)
        if done.returncode != 0:
            stderr = done.stderr.decode(errors="replace").strip()
            raise CheckFailed(f"{argv[0]} {argv[1]} failed with {done.returncode}: {stderr}")
        return done.stdout

    def cli(self, *args: str, timeout: float = CALL) -> bytes:
        return self.command(self.binary, "--socket", str(self.socket), *args, timeout=timeout)

    def client(self, camp: str | None = None) -> Client:
        return Client(
            self.binary,
            camp=camp or self.camp,
            cwd=self.workdir,
            socket=str(self.socket),
            env={"OBEY_CONFIG": str(self.config)},
        )

    def write_config(self, endpoint: str) -> None:
        provider = {
            "type": "openai",
            "enabled": True,
            "api_key": FIXTURE_KEY,
            "base_url": endpoint,
            "default_model": MODEL,
        }
        config = {
            "data_dir": str(RUNTIME / "daemon-data"),
            "campaigns": [self.workdir],
            "grpc": {"enabled": True, "socket": str(self.socket)},
            "features": {"enable_chat_surfaces": True},
            "network": {"enabled": False},
            "watcher": {"enabled": False},
            "auto_commits": {"enabled": False},
            "providers": {PROVIDER: provider},
            # Obey 0.6.0+ refuses a request whose context window it cannot know
            # (CONTEXT_LIMIT_UNKNOWN); the fixture model is not in its table.
            "compaction": {"enabled": True, "window_overrides": {MODEL: 32768}},
        }
        # JSON is a subset of YAML, which the configuration loader accepts.
        self.config.write_text(json.dumps(config, indent=2) + "\n")

    def start_daemon(self) -> None:
        log = (self.evidence / "daemon.log").open("wb")
        argv = [self.binary, "serve", "--config", str(self.config), "--foreground"]
        argv += [
            "--no-network",
            "--no-firewall-setup",
            "--no-watcher",
            "--socket",
            str(self.socket),
        ]
        env = {**os.environ, "OBEY_CONFIG": str(self.config)}
        self.daemon = subprocess.Popen(argv, env=env, stdout=log, stderr=log)
        log.close()

    def stop_daemon(self) -> None:
        daemon, self.daemon = self.daemon, None
        if daemon is None:
            return
        if daemon.poll() is not None:
            raise CheckFailed(f"daemon exited before intended shutdown: {daemon.returncode}")
        daemon.send_signal(signal.SIGTERM)
        try:
            code = daemon.wait(5)
        except subprocess.TimeoutExpired:
            daemon.kill()
            daemon.wait(5)
            raise CheckFailed("daemon graceful shutdown exceeded 5 seconds") from None
        if code not in (0, -signal.SIGTERM):
            raise CheckFailed(f"daemon shutdown failed with {code}")

    def ready(self, deadline: float) -> None:
        while True:
            if self.daemon is not None and self.daemon.poll() is not None:
                raise CheckFailed("fixture daemon exited before readiness")
            try:
                self.cli("session", "list", "--campaign", self.camp, "--all", "--json", timeout=1)
                return
            except (CheckFailed, subprocess.TimeoutExpired):
                if time.monotonic() > deadline:
                    raise CheckFailed("fixture daemon never became ready") from None
                time.sleep(0.1)

    def sessions(self, camp: str, name: str) -> list[dict[str, Any]]:
        raw = self.cli("session", "list", "--campaign", camp, "--all", "--json")
        rows = json.loads(raw)
        require(isinstance(rows, list), "session list must be a top-level JSON array")
        for row in rows:
            require(
                bool(row.get("id")) and bool(row.get("campaign_id")), "session list lacks scope"
            )
        self.write(name, raw)
        return list(rows)

    def stopped(self, ref: SessionRef, turns: int, name: str) -> None:
        raw = self.cli("session", "info", ref.session_id, "--campaign", ref.camp_id, "--json")
        s = json.loads(raw)["session"]
        require(
            s.get("id") == ref.session_id
            and s.get("campaign_id") == ref.camp_id
            and s.get("status") == "SESSION_STATUS_STOPPED"
            and s.get("provider") == PROVIDER
            and s.get("model") == MODEL
            and int(s.get("turn_count") or 0) == turns,
            "exact session STOPPED readback assertion failed",
        )
        self.write(name, raw)

    def discovery(self, client: Client) -> None:
        before = Fixture.catalog_count()
        providers = client.providers(timeout=CALL)
        require(
            Fixture.catalog_count() == before and Fixture.count() == 0,
            "provider inventory contacted a provider endpoint",
        )
        route = next((p for p in providers.providers if p.id == PROVIDER), None)
        require(
            route is not None
            and route.type == "openai"
            and route.enabled
            and route.default_model == MODEL
            and route.health == CheckState.UNKNOWN
            and route.revision != "",
            "provider inventory omitted the daemon-owned route",
        )
        self.write("providers.json", providers.raw)
        models = client.models(PROVIDER, timeout=CALL)
        require(
            models.provider_id == PROVIDER
            and [m.id for m in models.models] == [MODEL]
            and models.models[0].tools_off is None
            and models.models[0].assistant_deltas is None,
            "model catalog lost the raw ID or invented capability evidence",
        )
        self.write("models.json", models.raw)
        before = Fixture.catalog_count()
        refreshed = client.refresh_models(PROVIDER, timeout=CALL)
        require(
            Fixture.catalog_count() == before + 1
            and refreshed.provider_id == PROVIDER
            and [m.id for m in refreshed.models] == [MODEL],
            "explicit catalog refresh did not perform exactly one selected-profile fetch",
        )
        self.write("models-refreshed.json", refreshed.raw)
        request = PreflightRequest(
            provider=PROVIDER, model=MODEL, tool_policy=ToolPolicy.DAEMON_MANAGED
        )
        readiness = client.preflight(request, timeout=CALL)
        require(
            not readiness.has_failures and readiness.fidelity == StreamFidelity.FINAL_ONLY,
            "configured route failed preflight or claimed live fidelity",
        )
        self.write("preflight.json", readiness.raw)
        restricted_request = PreflightRequest(
            provider=PROVIDER, model=MODEL, tool_policy=ToolPolicy.OFF, require_live_events=True
        )
        restricted = client.preflight(restricted_request, timeout=CALL)
        unsupported = {c.code for c in restricted.checks if c.state == CheckState.UNSUPPORTED}
        require(
            {"tools_off_unsupported", "live_events_unsupported"} <= unsupported
            and restricted.has_failures
            and not restricted.ready,
            "preflight silently accepted unsupported execution requirements",
        )
        self.write("preflight-restricted.json", restricted.raw)
        rows = self.sessions(self.camp, "sessions-after-discovery.json")
        require(not rows and Fixture.count() == 0, "discovery created sessions or inference")
        print(
            "Discovery: daemon-owned provider and model IDs; metadata-only inventory; "
            "selected refresh; tools-off and live refusal; no sessions or inference"
        )

    async def async_discovery(self, sync: Capabilities, provider_ids: list[str]) -> None:
        async with AsyncClient(
            self.binary,
            camp=self.camp,
            cwd=self.workdir,
            socket=str(self.socket),
            env={"OBEY_CONFIG": str(self.config)},
        ) as client:
            caps = await client.capabilities(timeout=CALL)
            status = await client.status(timeout=CALL)
            providers = await client.providers(timeout=CALL)
        require(
            dict(caps.protocols) == dict(sync.protocols)
            and status.features == self.report.daemon_features
            and [p.id for p in providers.providers] == provider_ids,
            "AsyncClient disagrees with Client on capabilities, status or providers",
        )
        self.report.async_matches_sync = True

    def persistent(self, session: Session, camp: str) -> None:
        ref = session.ref
        require(ref.session_id != "" and ref.camp_id == camp, "persistent session scope mismatch")
        key = "installed-fixture-original-key"
        prompt = "persistent installed fixture prompt"
        turn = session.send(prompt, idempotency_key=key, mode="discussion", timeout=CALL)
        acceptance = turn.acceptance
        require(
            acceptance is not None
            and turn.ref.session_id == ref.session_id
            and turn.ref.camp_id == camp
            and turn.ref.turn_id != ""
            and turn.ref.idempotency_key == key,
            "missing exact durable acceptance",
        )
        result = turn.wait(timeout=60)
        require(
            result.text == ANSWER and result.turn_id == turn.ref.turn_id,
            "persistent wait returned an incorrect original result",
        )
        duplicate = session.send(prompt, idempotency_key=key, mode="discussion", timeout=CALL)
        require(
            duplicate.ref.turn_id == turn.ref.turn_id
            and duplicate.acceptance is not None
            and duplicate.acceptance.deduplicated,
            "same-key retry did not return the original deduplicated turn",
        )
        require(
            Fixture.count() == 2,
            "persistent turn and dedup did not cause exactly one more provider request",
        )
        state = turn.state(timeout=CALL)
        require(
            state.status == TurnStatus.COMPLETED and state.ref.turn_id == turn.ref.turn_id,
            "original persistent turn is not completed",
        )
        self.write("persistent-turn-state.json", state)
        self.report.persistent_ref = plain(turn.ref)
        self.history(session, turn.ref.turn_id)
        session.stop(timeout=CALL)
        self.stopped(ref, 1, "persistent-session-info.json")
        rows = self.sessions(camp, "sessions-after-persistent.json")
        self.report.session_ids_after = sorted(r["id"] for r in rows)
        expected = sorted([*self.report.session_ids_before, ref.session_id])
        require(expected == self.report.session_ids_after, "unexpected persistent session set")

    def history(self, session: Session, turn_id: str) -> None:
        """Read back the finished turn through transcript, approvals, attach and observe."""
        page = session.transcript(timeout=CALL)
        require(
            any(e.content == ANSWER and e.turn_id == turn_id for e in page.entries),
            "transcript lacks the persistent turn's completion",
        )
        self.write("persistent-transcript.json", page)
        require(session.pending_approvals(timeout=CALL) == [], "unexpected pending approvals")
        kinds = []
        with session.attach(backfill_limit=50, timeout=CALL) as stream:
            for event in stream:
                kinds.append(event.kind)
                if event.kind == EventKind.MARKER:
                    break
        require(
            kinds[-1:] == [EventKind.MARKER] and EventKind.BACKFILL in kinds,
            f"attach did not replay backfill up to its marker: {kinds}",
        )
        with self.client() as client, client.observe(tail=20, timeout=CALL) as observed:
            events = list(observed)
        self.write("persistent-observe.json", [plain(e.kind) for e in events])
        self.report.history = {
            "transcript_entries": len(page.entries),
            "attach_kinds": [str(k) for k in kinds],
            "observe_events": len(events),
        }
        print(
            f"History: transcript {len(page.entries)} entries; attach replayed "
            f"{len(kinds)} events to its marker; observe returned {len(events)} events"
        )

    def unavailable(self) -> None:
        count = Fixture.count()
        require(not reachable(self.socket), "owned daemon still reachable after stop")
        camp = self.report.run_session.get("camp_id", "")
        require(camp != "", "offline probe requires the successful run's canonical camp")
        with self.client(camp) as fresh:
            try:
                fresh.providers(timeout=5)
                raise CheckFailed("offline discovery succeeded")
            except ObeyError as exc:
                require(
                    exc.code == "daemon_unavailable",
                    f"offline discovery did not return daemon_unavailable: {exc.code}",
                )
            try:
                fresh.run_prompt(
                    "unavailable daemon must not submit",
                    provider=PROVIDER,
                    model=MODEL,
                    mode="discussion",
                    timeout=5,
                )
                raise CheckFailed("offline run succeeded")
            except ObeyError as exc:
                code = exc.code
                require(
                    code in ("create_session", "daemon_unavailable"),
                    f"expected a typed daemon-unavailable failure: {code}",
                )
                partial = exc.partial
                require(
                    partial is None or partial.session.session_id == "",
                    "unavailable daemon invented a session identity",
                )
        require(not reachable(self.socket), "SDK auto-started the daemon")
        require(Fixture.count() == count, "unavailable daemon caused a provider request")
        self.report.daemon_unavailable_code = code
        self.report.no_auto_start = True


def reachable(path: Path) -> bool:
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(0.1)
        try:
            s.connect(str(path))
        except OSError:
            return False
        return True


def execute(args: argparse.Namespace, report: Report) -> None:
    probe = Probe(args, report)
    found = shutil.which(probe.binary)
    require(found is not None, f"installed binary not found: {probe.binary}")
    assert found is not None
    probe.binary = os.path.abspath(found)
    RUNTIME.mkdir(parents=True, exist_ok=True)
    obey_version = probe.cli("version")
    report.obey_version = obey_version.decode().strip()
    probe.write("obey-version.txt", obey_version)
    probe.command(
        "camp",
        "init",
        probe.workdir,
        "--name",
        probe.camp,
        "--type",
        "product",
        "--description",
        "Released SDK integration fixture",
        "--mission",
        "Prove installed binary orchestration without real credentials",
        "--no-git",
        "--no-skills",
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        probe.write_config(f"http://127.0.0.1:{server.server_address[1]}/v1")
        probe.start_daemon()
        try:
            exercise(probe, report)
        finally:
            probe.stop_daemon()
        probe.unavailable()
    finally:
        server.shutdown()
        server.server_close()
    print("Daemon unavailable: typed failure; no auto-start or provider request")
    if args.require_persistent and report.persistent != "executed":
        raise CheckFailed("persistent execution required, but the release does not advertise it")
    print("Installed SDK integration: verified (persistent support reported separately)")


def exercise(probe: Probe, report: Report) -> None:
    probe.ready(time.monotonic() + 30)
    print("Installed daemon: ready with isolated fixture configuration")
    with probe.client() as client:
        caps = client.capabilities(timeout=CALL)
        report.protocols = plain(dict(caps.protocols))
        json.loads(caps.raw)
        probe.write("doctor.json", caps.raw)
        status = client.status(timeout=CALL)
        report.daemon_features = dict(status.features)
        probe.write("status.json", status.raw)
        require(
            status.features.get("chat_surfaces", False),
            "daemon status does not report chat surfaces with the fixture configuration",
        )
        print(
            f"Capabilities: {len(caps.protocols)} protocols; {len(status.features)} daemon features"
        )
        require(not probe.sessions(probe.camp, "sessions-initial.json"), "camp has sessions")
        probe.discovery(client)
        provider_ids = [p.id for p in client.providers(timeout=CALL).providers]
        asyncio.run(probe.async_discovery(caps, provider_ids))
        print("AsyncClient: capabilities, status and providers match Client")
        live(probe, client, caps, report)
        run = client.run_prompt(
            "public installed SDK fixture prompt",
            provider=PROVIDER,
            model=MODEL,
            mode="discussion",
            timeout=60,
        )
        require(
            run.text == ANSWER
            and run.cleanup == CleanupDisposition.STOPPED
            and run.protocol.version in (1, 2)
            and run.session.session_id != ""
            and run.session.camp_id != "",
            "run_prompt result, identity, protocol or cleanup assertion failed",
        )
        report.run_protocol = run.protocol.version
        report.run_session = plain(run.session)
        report.run_cleanup = str(run.cleanup)
        probe.stopped(run.session, 1, "run-session-info.json")
        require(Fixture.count() == 1, "run_prompt did not cause exactly one provider request")
        print(
            f"run_prompt: protocol v{run.protocol.version}; exact fixture answer; "
            "owned session STOPPED; provider requests 1"
        )
        before = probe.sessions(run.session.camp_id, "sessions-before-persistent.json")
        report.session_ids_before = sorted(r["id"] for r in before)
        require(
            report.session_ids_before == [run.session.session_id],
            "unexpected session set after the owned run",
        )
    persistent(probe, caps, report, run.session.camp_id)
    report.provider_requests = Fixture.count()


def live(probe: Probe, client: Client, caps: Capabilities, report: Report) -> None:
    if caps.supports("session_run", "obey.session.run", 2):
        return
    try:
        stream = client.stream_prompt(
            "live events must refuse before mutation",
            provider=PROVIDER,
            model=MODEL,
            mode="discussion",
            require_live_events=True,
            timeout=CALL,
        )
        stream.close()
        raise CheckFailed("unadvertised live run unexpectedly returned a stream")
    except ObeyError as exc:
        require(exc.code == "unsupported_capability", f"live run did not refuse: {exc.code}")
        code = exc.code
    after = probe.sessions(probe.camp, "sessions-after-live-refusal.json")
    require(not after and Fixture.count() == 0, "live refusal mutated sessions or inference")
    report.live_events, report.live_events_error_code = "unsupported", code
    print("Live events: not advertised; typed unsupported_capability; no mutation")


def persistent(probe: Probe, caps: Capabilities, report: Report, camp: str) -> None:
    with probe.client() as fresh:
        advertised = caps.supports("session_create", "obey.session.create", 1)
        try:
            session = fresh.create_session(
                provider=PROVIDER, model=MODEL, mode="discussion", timeout=CALL
            )
        except ObeyError as exc:
            if advertised:
                if exc.session is not None and exc.session.session_id:
                    fresh.open_session(exc.session, timeout=10).stop(timeout=10)
                raise CheckFailed(f"advertised persistent create failed: {exc.code}") from exc
            require(exc.code == "unsupported_protocol", f"create did not refuse: {exc.code}")
            report.persistent, report.persistent_error_code = "unsupported", exc.code
            after = probe.sessions(camp, "sessions-after-persistent.json")
            report.session_ids_after = sorted(r["id"] for r in after)
            require(
                report.session_ids_after == report.session_ids_before and Fixture.count() == 1,
                "persistent refusal changed sessions or the provider request count",
            )
            print("Persistent: not advertised; typed unsupported_protocol; no mutation")
            return
        require(advertised, "unadvertised persistent create succeeded")
        try:
            probe.persistent(session, camp)
        except BaseException:
            stop_quietly(lambda: session.stop(timeout=10))
            raise
    report.persistent = "executed"
    print("Persistent: create, send, wait, same-key dedup, state and stop verified")


def stop_quietly(stop: Callable[[], None]) -> None:
    try:
        stop()
    except ObeyError as exc:
        print(f"cleanup stop failed: {exc.code}", file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", default="obey")
    parser.add_argument("--camp", default="sdk-installed-check")
    parser.add_argument("--workdir", default="/demo/camp")
    parser.add_argument("--evidence-dir", default="/evidence")
    parser.add_argument("--require-persistent", action="store_true")
    args = parser.parse_args()
    # Both guards precede every fixture write, listener and child process.
    if os.environ.get("OBEY_SDK_TEST_CONTAINER") != "1" or not Path("/.dockerenv").is_file():
        print("FAIL: the installed check runs only in its disposable container", file=sys.stderr)
        return 2
    evidence = Path(args.evidence_dir)
    evidence.mkdir(parents=True, exist_ok=True)
    report = Report()
    try:
        report.sdk_version = version("obey-sdk")
        execute(args, report)
        report.success = True
    except (CheckFailed, ObeyError, OSError, subprocess.SubprocessError, ValueError) as exc:
        report.error = f"{type(exc).__name__}: {exc}"
    finally:
        (evidence / "sdk-report.json").write_text(json.dumps(plain(report), indent=2) + "\n")
    if not report.success:
        print(f"FAIL: installed SDK integration: {report.error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
