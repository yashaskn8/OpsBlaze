import multiprocessing as mp
import time

import numpy as np
import pytest

from backend.investigator.tiered_runtime import (
    SharedTier2LeaseCoordinator,
    Tier2ShadowPool,
    _worker_fence,
    run_tier2_shadow_only,
)


def _compete(root, tenant, start, hold, results):
    coord = SharedTier2LeaseCoordinator(root, global_max_workers=2, per_tenant_max_workers=1, lease_ttl_s=0.2)
    start.wait(timeout=30)
    slot, token, reason = coord.try_acquire(tenant)
    results.put((tenant, slot, reason))
    if slot:
        hold.wait(timeout=30)
        assert coord.release(slot, token)


def test_synchronized_limits_survive_expiry_and_crash(tmp_path):
    ctx = mp.get_context("spawn")
    start, hold, results = ctx.Barrier(7), ctx.Event(), ctx.Queue()
    procs = [
        ctx.Process(target=_compete, args=(tmp_path, str(i % 2), start, hold, results)) for i in range(6)
    ]
    coord = SharedTier2LeaseCoordinator(
        tmp_path, global_max_workers=2, per_tenant_max_workers=1, lease_ttl_s=0.2
    )
    try:
        for proc in procs:
            proc.start()
        start.wait(timeout=30)
        wins = [t for t, s, _ in (results.get(timeout=10) for _ in procs) if s]
        assert sorted(wins) == ["0", "1"]
        time.sleep(0.25)
        assert coord.try_acquire("third")[0] is None
        assert coord.snapshot()["active_slots"] == 2
    finally:
        for proc in procs:
            if proc.is_alive():
                proc.terminate()
            proc.join(10)
            assert not proc.is_alive()
            proc.close()
        results.close()
    assert coord.snapshot()["active_slots"] == 0
    slot, token, _ = coord.try_acquire("new")
    assert slot and coord.release(slot, token)
    new_slot, new_token, _ = coord.try_acquire("different")
    assert new_slot == slot and not coord.release(slot, token)
    assert coord.release(new_slot, new_token)


def test_new_coordinator_cannot_reap_expired_live_owner(tmp_path):
    a = SharedTier2LeaseCoordinator(tmp_path, global_max_workers=1, lease_ttl_s=0.2)
    b = SharedTier2LeaseCoordinator(tmp_path, global_max_workers=1)
    slot, token, _ = a.try_acquire("a")
    time.sleep(0.24)
    assert b.try_acquire("b")[0] is None
    assert a.release(slot, token)


def test_worker_pin_fences_after_parent_release_and_delayed_messages(tmp_path):
    gate = SharedTier2LeaseCoordinator(tmp_path, global_max_workers=1)
    path, token, _ = gate.try_acquire("a")
    with _worker_fence(path, token):
        assert gate.release(path, token)
        assert gate.try_acquire("b")[0] is None
    new_path, new_token, _ = gate.try_acquire("b")
    with pytest.raises(RuntimeError, match="stale"):
        _worker_fence(path, token)
    assert gate.release(new_path, new_token)


def test_broken_metadata_fails_closed_during_ownership(tmp_path, monkeypatch):
    from pathlib import Path

    gate = SharedTier2LeaseCoordinator(tmp_path)
    path, token, _ = gate.try_acquire("first")
    Path(path).write_text("{")
    assert gate.try_acquire("second")[0] is None
    assert gate.release(path, token)
    monkeypatch.setattr(time, "time", lambda: -1e12)
    new, owned, _ = gate.try_acquire("second")
    assert gate.release(new, owned)
    mismatch = SharedTier2LeaseCoordinator(tmp_path, global_max_workers=1)
    assert mismatch.try_acquire("a")[0] is None


def test_real_shared_dispatch_releases_capacity_but_retains_idle_worker(tmp_path):
    gate = SharedTier2LeaseCoordinator(tmp_path, global_max_workers=1)
    pool = Tier2ShadowPool(max_workers=1)
    try:
        result = run_tier2_shadow_only(
            pag_inputs={"data": np.random.default_rng(215).normal(size=(80, 3))},
            tenant_id="alpha",
            coordinator=gate,
            pool=pool,
            timeout_s=10,
        )
        assert result["status"] == "SHADOW_COMPLETE"
        assert not result["authoritative"] and not result["overrode_tier1"]
        assert result["total_caller_ms"] >= result["compute_ms"] + result["lease_wait_ms"]
        assert gate.snapshot()["active_slots"] == 0
        assert pool.stats()["alive_workers"] == 1
    finally:
        pool.shutdown()
