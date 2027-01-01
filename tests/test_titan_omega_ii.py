"""Unit, mathematical, and multi-process governance tests for Titan Omega II."""

from __future__ import annotations

import json
import multiprocessing as mp
import os
import time
from pathlib import Path

from backend.investigator.multimodal_rca import (
    SpanSample,
    fuse_modalities_adaptive,
    plan_discriminating_evidence,
    score_trace_decomposition,
    summarize_spans,
)
from backend.investigator.tiered_runtime import (
    SharedTier2LeaseCoordinator,
    Tier2ShadowPool,
    run_tier2_shadow_only,
)


def _make_tree_spans(
    *,
    edge_delay_us: dict[tuple[str, str], float] | None = None,
    node_self_us: dict[str, float] | None = None,
    clock_skew_ns: int = 0,
    n_traces: int = 5,
    extra_edges: tuple[tuple[str, str], ...] = (),
) -> list[SpanSample]:
    delay = edge_delay_us or {}
    self_t = node_self_us or {}
    out: list[SpanSample] = []
    base_ns = 1_700_000_000_000_000_000
    for ti in range(n_traces):
        tid = f"t-{ti}"
        t0 = base_ns + ti * 1_000_000_000
        # hub -> {a, b, c} via 1-to-1 client/server span pairs
        root_sid = f"root-{ti}"
        out.append(SpanSample(tid, root_sid, "root", "hub", "handle", t0, t0 + 100_000_000, 100_000.0))
        for idx, callee in enumerate(("a", "b", "c")):
            d_us = delay.get(("hub", callee), 1000.0)
            c_self = self_t.get(callee, 5000.0)
            p_dur = c_self + d_us
            cs = t0 + (idx + 1) * 20_000_000
            out.append(SpanSample(tid, f"cl-{callee}-{ti}", root_sid, "hub", f"rpc.{callee}", cs, cs + int(p_dur * 1000), p_dur))
            # Child clock optionally skewed backwards by clock_skew_ns!
            ch_s = cs + int(d_us * 500) - clock_skew_ns
            ch_e = ch_s + int(c_self * 1000)
            out.append(SpanSample(tid, f"sv-{callee}-{ti}", f"cl-{callee}-{ti}", callee, f"rpc.{callee}", ch_s, ch_e, c_self))
        for u, v in extra_edges:
            d_us = delay.get((u, v), 1000.0)
            c_self = self_t.get(v, 5000.0)
            p_dur = c_self + d_us
            cs = t0 + 80_000_000
            out.append(SpanSample(tid, f"cl-{u}-{v}-{ti}", root_sid, u, f"rpc.{v}", cs, cs + int(p_dur * 1000), p_dur))
            ch_s = cs + int(d_us * 500)
            out.append(SpanSample(tid, f"sv-{u}-{v}-{ti}", f"cl-{u}-{v}-{ti}", v, f"rpc.{v}", ch_s, ch_s + int(c_self * 1000), c_self))
    return out


def test_edge_rtt_separates_network_delay_from_cpu_and_survives_clock_skew() -> None:
    base = summarize_spans(_make_tree_spans())
    # Inject 200 ms network delay ONLY on edge hub->b PLUS a 5-second inter-node clock skew!
    net_inc = summarize_spans(_make_tree_spans(edge_delay_us={("hub", "b"): 200_000.0}, clock_skew_ns=5_000_000_000))
    res_net = score_trace_decomposition(base, net_inc)
    assert res_net["clock_skew_edges"], "must flag inter-node clock skew"
    top_edge = max(res_net["edge_rtt"].items(), key=lambda x: x[1])[0]
    assert top_edge == "b", f"expected callee b, got {res_net['edge_rtt']}"
    assert res_net["self_time"]["b"] < 0.05, "flat self-time must distinguish network delay from CPU"

    # Inject 200 ms CPU self-time delay ONLY on node b with flat network RTT!
    cpu_inc = summarize_spans(_make_tree_spans(node_self_us={"b": 200_000.0}))
    res_cpu = score_trace_decomposition(base, cpu_inc)
    top_self = max(res_cpu["self_time"].items(), key=lambda x: x[1])[0]
    assert top_self == "b"
    assert res_cpu["edge_rtt"]["b"] < 0.05, "flat edge RTT must distinguish CPU stall from network delay"


def test_fanout_network_tomography_attributes_delayed_hub_not_callees() -> None:
    base = summarize_spans(_make_tree_spans())
    # Hub experiences egress tc netem delay to ALL 3 callees simultaneously!
    inc = summarize_spans(_make_tree_spans(edge_delay_us={("hub", "a"): 150_000.0, ("hub", "b"): 150_000.0, ("hub", "c"): 150_000.0}))
    res = score_trace_decomposition(base, inc)
    top = sorted(res["edge_rtt"].items(), key=lambda x: (-x[1], x[0]))[0][0]
    assert top == "hub", f"expected hub egress blame, got {res['edge_rtt']}"


def test_single_caller_leaf_edge_flags_endpoint_ambiguity_and_zero_certs() -> None:
    base_sp = [
        SpanSample(f"t{i}", f"p{i}", "root", "solo-a", "call", 1000, 10_000_000, 10_000.0)
        for i in range(4)
    ] + [
        SpanSample(f"t{i}", f"c{i}", f"p{i}", "solo-b", "call", 500_000, 9_500_000, 9_000.0)
        for i in range(4)
    ]
    inc_sp = [
        SpanSample(f"t{i}", f"p{i}", "root", "solo-a", "call", 1000, 210_000_000, 210_000.0)
        for i in range(4)
    ] + [
        SpanSample(f"t{i}", f"c{i}", f"p{i}", "solo-b", "call", 100_000_000, 109_000_000, 9_000.0)
        for i in range(4)
    ]
    decomp = score_trace_decomposition(summarize_spans(base_sp), summarize_spans(inc_sp))
    assert decomp["edge_hypotheses"][0]["endpoint_ambiguous"] is True
    plan = plan_discriminating_evidence(
        [("solo-b", 1.0), ("solo-a", 0.95)],
        available_modalities=("metrics",),
        edge_hypotheses=decomp["edge_hypotheses"],
    )
    assert plan["endpoint_ambiguous_edges"] == ["solo-a->solo-b"]
    assert plan["auto_execute"] is False and plan["authoritative"] is False


def test_adaptive_fusion_suppresses_flat_noise_and_abstains_when_silent() -> None:
    # Diffuse flat noisy metrics vs razor-sharp log spike on svc-x
    noisy_metrics = {f"s{i}": 10.0 + (0.2 if i == 0 else 0.0) for i in range(10)}
    sharp_logs = {"svc-x": 4.2, "s1": 0.1}
    res = fuse_modalities_adaptive(
        {"metrics": noisy_metrics, "logs": sharp_logs},
        scale_floors={"metrics": 1.2, "logs": 0.35},
    )
    assert not res["abstained"]
    assert res["ranked"][0][0] == "svc-x"
    assert res["modality_weights"]["logs"]["effective_weight"] > res["modality_weights"]["metrics"]["effective_weight"]
    assert res["causal_certifications"] == []

    # Silent evidence must abstain honestly
    empty = fuse_modalities_adaptive({"metrics": {"s0": 0.1}, "logs": {}})
    assert empty["abstained"] is True and empty["ranked"] == []


def _lease_holder_proc(lease_dir: str, tenant: str, hold_s: float, q: object) -> None:
    coord = SharedTier2LeaseCoordinator(lease_dir, global_max_workers=2, per_tenant_max_workers=1, lease_ttl_s=10.0)
    sp, tok, err = coord.try_acquire(tenant)
    q.put(("acquired" if sp else "denied", err))  # type: ignore[attr-defined]
    if sp:
        time.sleep(hold_s)
        coord.release(sp, tok)


def test_shared_lease_coordinator_caps_tenants_and_reclaims_dead_and_stale(tmp_path: Path) -> None:
    coord = SharedTier2LeaseCoordinator(tmp_path, global_max_workers=2, per_tenant_max_workers=1, lease_ttl_s=5.0)
    # 1. Cross-process fairness: same tenant denied 2nd slot, different tenant allowed 2nd slot!
    ctx = mp.get_context("spawn")
    q = ctx.Queue()
    p1 = ctx.Process(target=_lease_holder_proc, args=(str(tmp_path), "noisy", 0.6, q))
    p1.start()
    assert q.get(timeout=10) == ("acquired", "")
    # Noisy tenant denied second slot while first OS process holds it.
    sp_n, _, err_n = coord.try_acquire("noisy")
    assert sp_n is None and "tenant" in err_n
    # Other tenant gets the second slot cleanly.
    sp_o, tok_o, err_o = coord.try_acquire("other")
    assert sp_o is not None and err_o == ""
    # Third tenant denied global cap.
    sp_g, _, err_g = coord.try_acquire("third")
    assert sp_g is None and "global" in err_g
    # Wrong ownership token cannot release `other`'s lease.
    assert coord.release(sp_o, "forged-token") is False
    assert coord.release(sp_o, tok_o) is True
    p1.join(timeout=10)

    # 2. Stale / dead-PID lease is reclaimed automatically!
    dead_slot = tmp_path / "tier2_slot_0.lock"
    dead_slot.write_text(json.dumps({"pid": 99999999, "tenant_id": "dead", "token": "abc", "expires_at_epoch": time.time() + 60.0}), encoding="utf-8")
    sp_r, tok_r, err_r = coord.try_acquire("fresh")
    assert sp_r is not None and err_r == ""
    assert coord.release(sp_r, tok_r) is True
    snap = coord.snapshot()
    assert snap["scope"] == "host_shared_lease_dir" and snap["active_slots"] == 0

    # 3. `run_tier2_shadow_only` respects shared tenant quota without launching worker!
    import numpy as np

    sp_hold, tok_hold, _ = coord.try_acquire("t-busy")
    pool = Tier2ShadowPool(max_workers=1)
    try:
        res = run_tier2_shadow_only(
            pag_inputs={"data": np.array([[float(i), float(i * 2)] for i in range(25)], dtype=np.float64)},
            tenant_id="t-busy",
            coordinator=coord,
            pool=pool,
        )
        assert res["status"] == "FALLBACK_TENANT_QUOTA"
        assert res["governance_scope"] == "host_shared_lease_dir"
        assert res["authoritative"] is False and pool.stats()["alive_workers"] == 0
    finally:
        coord.release(sp_hold, tok_hold)
        pool.shutdown()


def test_env_configured_shared_coordinator_invalid_values(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OPSBLAZE_TIER2_LEASE_DIR", str(tmp_path))
    monkeypatch.setenv("OPSBLAZE_TIER2_GLOBAL_MAX_WORKERS", "bad")
    pool = Tier2ShadowPool(max_workers=1)
    try:
        res = run_tier2_shadow_only(scm_inputs=None, pag_inputs=None, tenant_id="t1", pool=pool)
        assert res["status"] == "FALLBACK_NO_CONTINUOUS_TELEMETRY"
        assert os.path.isdir(tmp_path)
    finally:
        pool.shutdown()
