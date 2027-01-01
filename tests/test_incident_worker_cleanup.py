"""Local worker lifecycle controls, no actual signal delivery or Temporal service."""

import asyncio
import signal
from types import SimpleNamespace

import pytest

from backend.workers import incident_worker


class PrimaryFailure(RuntimeError):
    pass


class ShutdownFailure(RuntimeError):
    pass


def _scope(monkeypatch, *, mode, partial=False):
    callbacks, removed, tasks = {}, [], []
    heartbeat_started = asyncio.Event()
    heartbeat_done = asyncio.Event()
    shutdown_started = asyncio.Event()
    run_left = asyncio.Event()
    release = asyncio.Event()
    shutdown_calls = 0
    loop = asyncio.get_running_loop()

    def add(sig, fn):
        if partial and sig == signal.SIGINT:
            raise NotImplementedError
        callbacks[sig] = fn

    def remove(sig):
        removed.append(sig)
        return True

    async def heartbeat(role):
        assert role == "incident_worker"
        tasks.append(asyncio.current_task())
        heartbeat_started.set()
        try:
            await asyncio.Future()
        finally:
            heartbeat_done.set()

    async def connect(_settings):
        return object()

    class Worker:
        def __init__(self, *args, **kwargs):
            pass

        async def run(self):
            await heartbeat_started.wait()
            if mode == "worker_cancel":
                await asyncio.Future()
            if mode != "no_signal":
                callbacks[signal.SIGTERM]()
                callbacks[signal.SIGTERM]()  # repeated graceful request is idempotent
                await shutdown_started.wait()
            run_left.set()
            if mode == "primary":
                raise PrimaryFailure("primary-local")
            return None

        async def shutdown(self):
            nonlocal shutdown_calls
            shutdown_calls += 1
            shutdown_started.set()
            if mode in ("shutdown_error", "primary"):
                raise ShutdownFailure("cleanup-local")
            if mode == "child_cancel":
                raise asyncio.CancelledError
            await release.wait()

    monkeypatch.setattr(loop, "add_signal_handler", add)
    monkeypatch.setattr(loop, "remove_signal_handler", remove)
    monkeypatch.setattr(incident_worker, "get_settings", lambda: SimpleNamespace(
        temporal_task_queue="unit", worker_workflow_slots=1, worker_activity_slots=1,
        worker_workflow_polls=1, worker_activity_polls=1,
    ))
    monkeypatch.setattr(incident_worker, "initialize_tracing", lambda _: None)
    monkeypatch.setattr(incident_worker, "connect_temporal", connect)
    monkeypatch.setattr(incident_worker, "Worker", Worker)
    monkeypatch.setattr(incident_worker, "heartbeat_loop", heartbeat)
    return SimpleNamespace(
        callbacks=callbacks, removed=removed, tasks=tasks, run_left=run_left,
        heartbeat_started=heartbeat_started, heartbeat_done=heartbeat_done,
        shutdown_started=shutdown_started, release=release,
        calls=lambda: shutdown_calls,
    )


async def _cleanup(fixture, main):
    fixture.release.set()
    if not main.done():
        main.cancel()
    await asyncio.gather(main, return_exceptions=True)
    for task in fixture.tasks:
        if not task.done():
            task.cancel()
    await asyncio.gather(*fixture.tasks, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,exception", [
    ("shutdown_error", ShutdownFailure), ("primary", PrimaryFailure),
    ("child_cancel", None), ("normal", None), ("no_signal", None),
])
async def test_shutdown_paths_cleanup_presence_and_handlers(monkeypatch, mode, exception):
    fixture = _scope(monkeypatch, mode=mode)
    main = asyncio.create_task(incident_worker.main())
    try:
        await asyncio.wait_for(fixture.run_left.wait(), 2)
        fixture.release.set()
        if exception is None:
            await asyncio.wait_for(main, 2)
        else:
            with pytest.raises(exception):
                await asyncio.wait_for(main, 2)
        assert fixture.heartbeat_done.is_set()
        assert fixture.removed == [signal.SIGINT, signal.SIGTERM]
        assert fixture.calls() == int(mode != "no_signal")
        # A previously queued/stale callback cannot create a task after exit.
        fixture.callbacks[signal.SIGTERM]()
        await asyncio.sleep(0)
        assert fixture.calls() == int(mode != "no_signal")
    finally:
        await _cleanup(fixture, main)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["normal", "worker_cancel"])
async def test_caller_cancel_propagates_with_cleanup(monkeypatch, mode):
    fixture = _scope(monkeypatch, mode=mode)
    main = asyncio.create_task(incident_worker.main())
    try:
        waited = fixture.run_left if mode == "normal" else fixture.heartbeat_started
        await asyncio.wait_for(waited.wait(), 2)
        for _ in range(4):
            await asyncio.sleep(0)
        main.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(main, 2)
        assert fixture.heartbeat_done.is_set()
        assert fixture.removed == [signal.SIGINT, signal.SIGTERM]
    finally:
        await _cleanup(fixture, main)


@pytest.mark.asyncio
async def test_only_installed_signal_handlers_removed(monkeypatch):
    fixture = _scope(monkeypatch, mode="no_signal", partial=True)
    main = asyncio.create_task(incident_worker.main())
    try:
        await asyncio.wait_for(main, 2)
        assert fixture.heartbeat_done.is_set()
        assert fixture.removed == [signal.SIGTERM]
    finally:
        await _cleanup(fixture, main)
