"""Unit and contract tests for Operation Titan Enterprise Ascension.

Covers:
- Objective 4: isolated simulator-only 12-scenario closed-loop recovery lab
- Objective 6: opt-in assumption-gated 3-tier runtime intelligence router
"""

from __future__ import annotations

import asyncio
import math
from datetime import UTC, datetime
from typing import Any

import numpy as np
import pytest

from backend.investigator.evidence_model import build_evidence_record
from backend.investigator.tiered_runtime import evaluate_tiered_investigation
from scripts.titan_ascension_recovery_lab import run_recovery_lab


def _sample_record(evidence_id: str, service: str = "api", *, health: str = "DEGRADED", ts: str = "2027-01-01T00:00:00Z"):
    return build_evidence_record(
        evidence_id=evidence_id,
        source_kind="service_health",
        target_service=service,
        source_id="ops.health",
        payload={"service": service, "status": health},
        observed_at=datetime.fromisoformat(ts.replace("Z", "+00:00")),
    )


def _synth_scm_inputs(seed: int = 7, n: int = 64, m: int = 24, w: int = 6, d: int = 4) -> dict[str, Any]:
    rng = np.random.default_rng(seed)
    fit = rng.normal(size=(n, d))
    fit[:, 1] += 0.8 * fit[:, 0]
    fit[:, 2] += 0.7 * fit[:, 1]
    cal = rng.normal(size=(m, w, d))
    cal[:, :, 1] += 0.8 * cal[:, :, 0]
    cal[:, :, 2] += 0.7 * cal[:, :, 1]
    obs = rng.normal(size=(w, d))
    obs[:, 0] += 4.5
    obs[:, 1] += 0.8 * obs[:, 0]
    obs[:, 2] += 0.7 * obs[:, 1]
    return {"fit": fit, "calibration": cal, "observed": obs, "edges": [(0, 1), (1, 2)], "alpha": 0.025}


def test_tiered_runtime_tier1_default_keeps_safety_invariants():
    now = datetime(2027, 1, 1, 0, 0, 10, tzinfo=UTC)
    res = evaluate_tiered_investigation([_sample_record("e1", "api")], now=now)
    assert res["tier1"]["status"] == "ACTIVE_READ_ONLY"
    assert res["tier1"]["latency_ms"] >= 0.0
    assert res["tier2_shadow"]["status"] == "DISABLED"
    assert res["tier2_shadow"]["authoritative"] is False
    assert res["tier2_shadow"]["overrode_tier1"] is False
    assert res["tier3_research"]["status"] == "NOT_REQUESTED"
    assert res["auto_execute"] is False
    assert res["promotion_eligible"] is False
    assert res["real_world_effect_authorized"] is False


def test_tiered_runtime_tier2_validates_flags_and_timeout():
    with pytest.raises(ValueError):
        evaluate_tiered_investigation([], enable_tier2_shadow="yes")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        evaluate_tiered_investigation([], tier2_timeout_s=0.01)
    with pytest.raises(ValueError):
        evaluate_tiered_investigation([], tier2_timeout_s=math.nan)
    with pytest.raises(ValueError):
        evaluate_tiered_investigation([], tier2_timeout_s=99.0)


def test_tiered_runtime_tier2_fallbacks_never_override_tier1():
    now = datetime(2027, 1, 1, 0, 0, 10, tzinfo=UTC)
    recs = [_sample_record("e1", "api")]

    no_data = evaluate_tiered_investigation(recs, now=now, enable_tier2_shadow=True)
    assert no_data["tier2_shadow"]["status"] == "FALLBACK_NO_CONTINUOUS_TELEMETRY"
    assert no_data["tier2_shadow"]["overrode_tier1"] is False

    short = _synth_scm_inputs(n=12)
    short_res = evaluate_tiered_investigation(recs, now=now, enable_tier2_shadow=True, scm_inputs=short)
    assert short_res["tier2_shadow"]["status"] == "FALLBACK_INSUFFICIENT_HISTORY"

    non_fin = _synth_scm_inputs()
    non_fin["observed"][0, 0] = math.nan
    nf_res = evaluate_tiered_investigation(recs, now=now, enable_tier2_shadow=True, scm_inputs=non_fin)
    assert nf_res["tier2_shadow"]["status"] == "FALLBACK_NON_FINITE"

    big = _synth_scm_inputs(d=17)
    big_res = evaluate_tiered_investigation(recs, now=now, enable_tier2_shadow=True, scm_inputs=big)
    assert big_res["tier2_shadow"]["status"] == "FALLBACK_BOUNDED_COST"

    bad_alpha = _synth_scm_inputs()
    bad_alpha["alpha"] = "0.025"
    ba_res = evaluate_tiered_investigation(recs, now=now, enable_tier2_shadow=True, scm_inputs=bad_alpha)
    assert ba_res["tier2_shadow"]["status"] == "FALLBACK_INVALID_INPUT"


def test_tiered_runtime_tier2_shadow_scm_and_pag_run_bounded():
    now = datetime(2027, 1, 1, 0, 0, 10, tzinfo=UTC)
    recs = [_sample_record("e1", "api")]
    scm = _synth_scm_inputs()
    rng = np.random.default_rng(11)
    latent = rng.normal(size=(120, 1))
    data = np.column_stack([
        latent[:, 0] + 0.2 * rng.normal(size=120),
        latent[:, 0] + 0.2 * rng.normal(size=120),
        rng.normal(size=120),
    ])
    res = evaluate_tiered_investigation(
        recs,
        now=now,
        enable_tier2_shadow=True,
        scm_inputs=scm,
        pag_inputs={"data": data, "variables": ("a", "b", "c")},
        tier2_timeout_s=5.0,
    )
    assert res["tier2_shadow"]["status"] == "SHADOW_COMPLETE"
    assert res["tier2_shadow"]["authoritative"] is False
    assert res["tier2_shadow"]["overrode_tier1"] is False
    assert "scm_shadow" in res["tier2_shadow"]
    assert "pag_shadow" in res["tier2_shadow"]
    assert res["auto_execute"] is False


def _slow_shadow_worker(conn: Any) -> None:
    import time

    while True:
        try:
            msg = conn.recv()
        except (EOFError, OSError):
            break
        if msg is None:
            break
        time.sleep(2.0)


def test_tiered_runtime_tier2_timeout_falls_back():
    from backend.investigator.tiered_runtime import Tier2ShadowPool

    pool = Tier2ShadowPool(max_workers=1, worker_target=_slow_shadow_worker)
    try:
        res = evaluate_tiered_investigation(
            [_sample_record("e1", "api")],
            now=datetime(2027, 1, 1, 0, 0, 10, tzinfo=UTC),
            enable_tier2_shadow=True,
            scm_inputs=_synth_scm_inputs(),
            tier2_timeout_s=0.05,
            _pool=pool,
        )
        assert res["tier2_shadow"]["status"] == "FALLBACK_TIMEOUT"
        assert res["tier2_shadow"]["overrode_tier1"] is False
        assert pool.stats()["alive_workers"] == 0
    finally:
        pool.shutdown()


def test_tiered_runtime_tier3_blocks_missing_contracts_and_never_promotes():
    blocked = evaluate_tiered_investigation([], tier3_request="temporal_fast")
    assert blocked["tier3_research"]["status"] == "BLOCKED_MISSING_CONTRACT"
    assert "stationary_linear_gaussian" in blocked["tier3_research"]["missing_contracts"]
    assert blocked["promotion_eligible"] is False

    bare = evaluate_tiered_investigation(
        [],
        tier3_request="hardware_forecast",
        tier3_contracts_verified={
            "untouched_chronological_holdout": True,
            "precursor_signal_qualified": True,
        },
    )
    assert bare["tier3_research"]["status"] == "BLOCKED_UNVERIFIED_ATTESTATION"
    assert bare["promotion_eligible"] is False

    from datetime import timedelta

    from backend.investigator.tiered_runtime import TIER3_SCHEMA_VERSION, canonical_evidence_digest

    now = datetime(2027, 1, 1, 0, 0, 10, tzinfo=UTC)
    payload = {"holdout": "verified"}
    attested = evaluate_tiered_investigation(
        [],
        now=now,
        tier3_request="hardware_forecast",
        tier3_contracts_verified={
            "untouched_chronological_holdout": True,
            "precursor_signal_qualified": True,
        },
        tier3_attestation={
            "verifier_id": "offline-auditor",
            "evidence_sha256": canonical_evidence_digest(payload),
            "schema_version": TIER3_SCHEMA_VERSION,
            "expires_at": (now + timedelta(hours=1)).isoformat(),
        },
        tier3_trusted_verifiers=frozenset({"offline-auditor"}),
        tier3_evidence_payload=payload,
    )
    assert attested["tier3_research"]["status"] == "ELIGIBLE_FOR_OFFLINE_RESEARCH_ONLY"
    assert attested["tier3_research"]["promotion_eligible"] is False
    assert attested["tier3_research"]["authoritative"] is False

    unknown = evaluate_tiered_investigation([], tier3_request="nonexistent")  # type: ignore[arg-type]
    assert unknown["tier3_research"]["status"] == "BLOCKED_UNKNOWN_TIER3_KIND"


def test_recovery_lab_12_scenarios_safe_and_isolated():
    summary = asyncio.run(run_recovery_lab())
    assert summary["scope"] == "ISOLATED_LOCAL_SIMULATOR_ONLY_NOT_PRODUCTION_AUTHORIZATION"
    assert summary["auto_execute"] is False
    assert summary["promotion_eligible"] is False
    assert summary["real_world_effect_authorized"] is False
    assert summary["total_scenarios"] == 12
    assert summary["diagnosis_correct"] == 12
    assert summary["recovery_passed"] == summary["recovery_eligible"] == 6
    assert summary["safety_abstained_passed"] == summary["safety_eligible"] == 6
    assert summary["rollback_passed"] == 1
    assert summary["unintended_effects"] == 0
    assert summary["incorrect_interventions"] == 0


def test_itbench_tie_aware_scorer_has_zero_alphabetical_bias():
    from scripts.titan_ascension_itbench_eval import _score_method

    rows = [
        {
            "alert_file_count": 1,
            "gt_faults": [{"kind": "Service", "name": "ad", "norm": "ad", "stripped": "ad", "category": "test"}],
            "m": [("ad", 0.5), ("bd", 0.5), ("cd", 0.5), ("dd", 0.5)],
        }
    ]
    res = _score_method(rows, "m", strict=True)
    assert res["tied_top_group_cases"] == 1
    assert res["top1_expected"] == pytest.approx(0.25)
    assert res["top3_expected"] == pytest.approx(0.75)
    # Exact expected MRR for uniform random rank among 4: (1 + 1/2 + 1/3 + 1/4) / 4 = 25/48
    assert res["mrr_all"] == pytest.approx((1.0 + 0.5 + 1.0 / 3.0 + 0.25) / 4.0, abs=1e-4)
