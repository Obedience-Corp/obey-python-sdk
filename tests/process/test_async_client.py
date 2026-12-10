"""Async-only behavior of ``AsyncClient``: task cancellation, event loops and tasks.

The scenarios shared with ``Client`` live in test_client.py and run on both.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Callable, Coroutine
from typing import Any

import pytest
from support import SESSION_FEATURES, Fake, session_doctor

from obey import (
    AsyncClient,
    CleanupDisposition,
    EventKind,
    Limits,
    ObeyCanceledError,
    ObeyError,
    SessionRef,
    TurnRef,
)
from obey._async.process import AsyncProcess, AsyncRunner
from obey._outcome import Canceled, OutputLimit

FAST = Limits(shutdown_grace=2.0)
ROUTE: dict[str, Any] = {"provider": "p", "model": "m"}


def run(fake: Fake, scenario: Callable[[Fake], Coroutine[Any, Any, None]]) -> None:
    # The process lane's SIGALRM cannot interrupt a stuck event loop; this bound can.
    asyncio.run(asyncio.wait_for(scenario(fake), 20))


def client(fake: Fake, mode: str, limits: Limits = FAST) -> AsyncClient:
    return AsyncClient(str(fake.binary), env=fake.env(SDK_MODE=mode), limits=limits)


def test_task_cancelled_mid_stream_lets_the_cli_clean_up(sync_fake: Fake) -> None:
    async def scenario(fake: Fake) -> None:
        async with client(fake, "graceful") as c:
            stream = await c.stream_prompt("hi", **ROUTE)
            assert (await stream.__anext__()).kind is EventKind.SESSION_CREATED
            task = asyncio.create_task(stream.__anext__())
            await asyncio.sleep(0.2)
            started = time.monotonic()
            task.cancel()
            with pytest.raises(asyncio.CancelledError) as caught:
                await task
            assert type(caught.value) is asyncio.CancelledError
            assert task.cancelled()
            assert time.monotonic() - started < FAST.shutdown_grace
            with pytest.raises(ObeyCanceledError) as error:
                await stream.result()
            assert error.value.partial is not None
            assert error.value.partial.cleanup is CleanupDisposition.STOPPED
            assert error.value.exit_code == 7

    run(sync_fake, scenario)


def test_second_cancellation_during_grace_kills_at_once(sync_fake: Fake) -> None:
    async def scenario(fake: Fake) -> None:
        async with client(fake, "slow-cleanup", Limits(shutdown_grace=10.0)) as c:
            stream = await c.stream_prompt("hi", **ROUTE)
            await stream.__anext__()
            task = asyncio.create_task(stream.__anext__())
            await asyncio.sleep(0.2)
            started = time.monotonic()
            task.cancel()
            await asyncio.sleep(0.2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert time.monotonic() - started < 3
            with pytest.raises(ObeyCanceledError) as error:
                await stream.result()
            assert error.value.exit_code == -1
            assert error.value.partial is not None
            assert error.value.partial.cleanup is CleanupDisposition.UNKNOWN

    run(sync_fake, scenario)


def test_cancelling_a_unary_call_reaps_the_child(sync_fake: Fake) -> None:
    async def scenario(fake: Fake) -> None:
        c = AsyncClient(
            str(fake.binary),
            env=fake.env(SDK_CATALOG_MODE="block"),
            limits=Limits(shutdown_grace=0.2),
        )
        task = asyncio.create_task(c.providers())
        await asyncio.sleep(0.5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not c._runner.active()
        await c.aclose()

    run(sync_fake, scenario)


def test_second_event_loop_is_a_clear_error(sync_fake: Fake) -> None:
    c = AsyncClient(str(sync_fake.binary), env=sync_fake.env())
    asyncio.run(c.capabilities())
    with pytest.raises(RuntimeError, match="bound to the event loop"):
        asyncio.run(c.capabilities())


def test_aclose_from_another_task_unblocks_consumer(sync_fake: Fake) -> None:
    async def scenario(fake: Fake) -> None:
        c = client(fake, "block")
        stream = await c.stream_prompt("hi", **ROUTE)
        await stream.__anext__()

        async def close_later() -> None:
            await asyncio.sleep(0.2)
            await c.aclose()

        closer = asyncio.create_task(close_later())
        started = time.monotonic()
        with pytest.raises(ObeyCanceledError):
            await stream.__anext__()
        await closer
        assert time.monotonic() - started < FAST.shutdown_grace
        with pytest.raises(ObeyError) as closed:
            await c.run_prompt("hi", **ROUTE)
        assert closed.value.code == "closed_client"

    run(sync_fake, scenario)


def test_second_consumer_task_is_stream_misuse(sync_fake: Fake) -> None:
    async def scenario(fake: Fake) -> None:
        async with client(fake, "block") as c, await c.stream_prompt("hi", **ROUTE) as stream:
            await stream.__anext__()
            first = asyncio.create_task(stream.__anext__())
            await asyncio.sleep(0.2)
            with pytest.raises(ObeyError) as misuse:
                await stream.__anext__()
            assert misuse.value.code == "stream_misuse"
            await stream.aclose()
            with pytest.raises(ObeyCanceledError):
                await first

    run(sync_fake, scenario)


def test_tasks_share_one_client(sync_fake: Fake) -> None:
    async def scenario(fake: Fake) -> None:
        async with AsyncClient(str(fake.binary), env=fake.env()) as c:
            results = await asyncio.gather(*(c.run_prompt("hi", **ROUTE) for _ in range(4)))
        assert [r.text for r in results] == ["Done"] * 4
        assert len({call["pid"] for call in fake.calls()}) == len(fake.calls())

    run(sync_fake, scenario)


async def start(fake: Fake, mode: str, limits: Limits) -> tuple[AsyncRunner, AsyncProcess]:
    runner = AsyncRunner(str(fake.binary), limits)
    env = {**os.environ, **fake.env(SDK_MODE=mode)}
    process = await runner.start(["run"], cwd=None, env=env, stdin=b"", deadline=None)
    return runner, process


def test_reader_backpressure_drops_nothing(sync_fake: Fake) -> None:
    async def scenario(fake: Fake) -> None:
        runner, process = await start(fake, "flood", Limits(event_queue_size=2))
        await asyncio.sleep(0.3)
        assert len(process._queue) <= 2
        count = 0
        while await process.next() is not None:
            count += 1
        assert count == 5001
        assert (await process.wait()).ok
        await runner.close()

    run(sync_fake, scenario)


def test_shutdown_spool_keeps_cleanup_records_in_order(sync_fake: Fake) -> None:
    async def scenario(fake: Fake) -> None:
        runner, process = await start(fake, "term-flood", Limits(event_queue_size=1))
        assert await process.next() is not None
        process.cancel(Canceled("test"))
        records = []
        while (record := await process.drain_next()) is not None:
            records.append(record)
        outcome = await process.wait()
        assert outcome.canceled
        assert outcome.exit_code == 7
        messages = [r for r in records if b'"message"' in r]
        assert len(messages) == 200
        assert messages == sorted(messages)
        await runner.close()

    run(sync_fake, scenario)


def test_shutdown_spool_is_bounded(sync_fake: Fake) -> None:
    async def scenario(fake: Fake) -> None:
        limits = Limits(event_queue_size=1, max_shutdown_bytes=1024)
        runner, process = await start(fake, "term-flood", limits)
        assert await process.next() is not None
        process.cancel(Canceled("test"))
        while await process.drain_next() is not None:
            pass
        outcome = await process.wait()
        assert isinstance(outcome.read_error, OutputLimit)
        assert outcome.output_limit
        await runner.close()

    run(sync_fake, scenario)


def session_client(fake: Fake) -> AsyncClient:
    env = fake.env(
        SDK_DOCTOR=session_doctor(),
        SDK_FEATURES=json.dumps(dict.fromkeys(SESSION_FEATURES, True)),
        SDK_SCRIPT=str(fake.script_path),
    )
    return AsyncClient(str(fake.binary), env=env, limits=FAST)


def test_cancelled_wait_ends_attach_and_leaves_the_session(sync_fake: Fake) -> None:
    marker = {
        "protocol": "obey.session.attach",
        "version": 1,
        "type": "event",
        "payload_type": "local.v1.AttachSessionResponse",
        "payload": {"marker": {"type": "ATTACH_MARKER_TYPE_BACKFILL_COMPLETE"}},
        "campaign_id": "c1",
        "session_id": "s1",
        "requested_session_id": "s1",
        "observed_session_id": "s1",
    }
    running = {
        "schema_version": "obey.turn.v1",
        "turn": {"id": "t1", "session_id": "s1", "campaign_id": "c1", "status": "running"},
    }
    sync_fake.script(
        turn_show=[{"document": running}],
        session_attach=[{"records": [marker], "block": True}],
    )

    async def scenario(fake: Fake) -> None:
        async with session_client(fake) as c:
            turn = await c.open_turn(TurnRef("c1", "s1", "t1"))
            task = asyncio.create_task(turn.wait())
            while not any(call["argv"][:2] == ["session", "attach"] for call in fake.calls()):
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert not c._runner.active()
        argv = [call["argv"][:2] for call in fake.calls()]
        assert ["session", "stop"] not in argv
        assert ["turn", "cancel"] not in argv
        attach = next(c for c in fake.calls() if c["argv"][:2] == ["session", "attach"])
        with pytest.raises(ProcessLookupError):
            os.kill(attach["pid"], 0)

    run(sync_fake, scenario)


def test_open_session_rejects_a_foreign_session(sync_fake: Fake) -> None:
    info = {"session": {"id": "other", "campaign_id": "c1"}}
    sync_fake.script(session_info=[{"document": info}])

    async def scenario(fake: Fake) -> None:
        async with session_client(fake) as c:
            with pytest.raises(ObeyError) as caught:
                await c.open_session(SessionRef("c1", "s1"))
            assert caught.value.code == "scope_mismatch"

    run(sync_fake, scenario)


def test_cancelled_event_stream_task_detaches(sync_fake: Fake) -> None:
    marker = {
        "protocol": "obey.session.attach",
        "version": 1,
        "type": "event",
        "payload_type": "local.v1.AttachSessionResponse",
        "payload": {"marker": {"type": "ATTACH_MARKER_TYPE_BACKFILL_COMPLETE"}},
        "campaign_id": "c1",
        "session_id": "s1",
        "requested_session_id": "s1",
        "observed_session_id": "s1",
    }
    sync_fake.script(
        session_info=[{"document": {"session": {"id": "s1", "campaign_id": "c1"}}}],
        session_attach=[{"records": [marker], "block": True}],
    )

    async def scenario(fake: Fake) -> None:
        async with session_client(fake) as c:
            session = await c.open_session(SessionRef("c1", "s1"))
            stream = await session.attach()
            assert (await stream.__anext__()).kind is EventKind.MARKER
            task = asyncio.create_task(stream.__anext__())
            await asyncio.sleep(0.2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert not c._runner.active()
            with pytest.raises(ObeyError) as caught:
                await asyncio.wait_for(stream.__anext__(), 5)
            assert caught.value.code == "canceled"
            await stream.aclose()
        attach = next(c for c in fake.calls() if c["argv"][:2] == ["session", "attach"])
        with pytest.raises(ProcessLookupError):
            os.kill(attach["pid"], 0)
        assert ["session", "stop"] not in [call["argv"][:2] for call in fake.calls()]

    run(sync_fake, scenario)


def test_event_stream_outlives_its_establishment_window(
    sync_fake: Fake, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The blocking wrapper idles the loop between calls, so this runs on a live loop.
    monkeypatch.setattr("obey._async.session.UNARY_TIMEOUT", 0.5)
    marker = {
        "protocol": "obey.session.attach",
        "version": 1,
        "type": "event",
        "payload_type": "local.v1.AttachSessionResponse",
        "payload": {"marker": {"type": "ATTACH_MARKER_TYPE_BACKFILL_COMPLETE"}},
        "campaign_id": "c1",
        "session_id": "s1",
        "requested_session_id": "s1",
        "observed_session_id": "s1",
    }
    sync_fake.script(
        session_info=[{"document": {"session": {"id": "s1", "campaign_id": "c1"}}}],
        session_attach=[{"records": [marker], "block": True}],
    )

    async def scenario(fake: Fake) -> None:
        async with session_client(fake) as c:
            session = await c.open_session(SessionRef("c1", "s1"))
            async with await session.attach() as stream:
                assert (await stream.__anext__()).kind is EventKind.MARKER
                await asyncio.sleep(1.0)
                assert c._runner.active()
                attach = next(x for x in fake.calls() if x["argv"][:2] == ["session", "attach"])
                os.kill(attach["pid"], 0)
            assert not c._runner.active()

    run(sync_fake, scenario)


def test_a_wake_before_the_waiter_runs_is_not_lost(sync_fake: Fake) -> None:
    # The shutdown watcher waited out the whole grace period when the child was
    # reaped after it chose to wait but before its waiter first ran.
    async def scenario(fake: Fake) -> None:
        runner, process = await start(fake, "graceful", FAST)
        change: object = process._changed()
        process._wake()
        registered = isinstance(change, asyncio.Future) and change.done()
        if not registered:
            getattr(change, "close", lambda: None)()
        assert registered, "a waiter taken before a wake must observe it"
        process.cancel(Canceled("test"))
        while await process.drain_next() is not None:
            pass
        await process.wait()
        await runner.close()

    run(sync_fake, scenario)
