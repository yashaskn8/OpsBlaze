"""Tests for Phase 5 reproducible ML engine and Phase 10 model safety/governance."""

from __future__ import annotations

import hashlib
import random
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

pytest.importorskip("sklearn")

from backend.evaluation.ml_engine import (  # noqa: E402
    build_feature_spec,
    split_grouped_temporal,
    train_and_evaluate_suite,
    validate_dataset,
)
from backend.evaluation.security_model import (  # noqa: E402
    Provenance,
    TreeEnsembleModel,
    evaluate_drift,
    load_release,
    publish_signed_release,
    shadow_score,
    shadow_score_governed,
)

FEATURES = ["failures", "denials", "connections", "bytes_sent", "latency_ms", "loss_ratio"]


def _synthetic_grouped_dataset(seed: int = 7) -> list[dict]:
    rng = random.Random(seed)
    rows = []
    specs = [
        ("train", ["env-a", "env-b"], 0, 140),
        ("validation", ["env-c"], 200, 60),
        ("test", ["env-d"], 400, 80),
    ]
    idx = 0
    for split, groups, ts_base, count in specs:
        for i in range(count):
            idx += 1
            grp = groups[i % len(groups)]
            label = 1 if i % 3 == 0 else 0
            fam = "benign_baseline" if label == 0 else ("net_flood" if i % 2 == 0 else "auth_burst")
            if label == 0:
                feats = {
                    "failures": rng.uniform(0, 2),
                    "denials": rng.uniform(0, 3),
                    "connections": rng.uniform(5, 30),
                    "bytes_sent": rng.uniform(1000, 8000),
                    "latency_ms": rng.uniform(5, 45),
                    "loss_ratio": rng.uniform(0.0, 0.02),
                }
            elif fam == "net_flood":
                feats = {
                    "failures": rng.uniform(1, 5),
                    "denials": rng.uniform(10, 40),
                    "connections": rng.uniform(120, 400),
                    "bytes_sent": rng.uniform(50000, 200000),
                    "latency_ms": rng.uniform(80, 400),
                    "loss_ratio": rng.uniform(0.12, 0.45),
                }
            else:
                feats = {
                    "failures": rng.uniform(15, 60),
                    "denials": rng.uniform(12, 50),
                    "connections": rng.uniform(20, 80),
                    "bytes_sent": rng.uniform(2000, 12000),
                    "latency_ms": rng.uniform(25, 90),
                    "loss_ratio": rng.uniform(0.0, 0.04),
                }
            rows.append({
                "case_id": f"case-{idx}",
                "split": split,
                "group": grp,
                "family": fam,
                "timestamp": ts_base + i,
                "label": label,
                "label_source": "adjudicated",
                "features": feats,
            })
    return rows


def test_ml_engine_rejects_contaminated_labels_and_group_temporal_leakage():
    rows = _synthetic_grouped_dataset()
    # Contamination check: unverified model outputs cannot enter training.
    contaminated = [dict(rows[0], label_source="unverified_model"), *rows[1:]]
    with pytest.raises(ValueError, match="contaminated"):
        validate_dataset(contaminated, FEATURES)

    # Group leakage check
    leaked_group = [*rows[:-1], dict(rows[-1], group="env-a")]
    with pytest.raises(ValueError, match="group leakage"):
        split_grouped_temporal(leaked_group, enforce_group_disjoint=True)

    # Temporal leakage check
    leaked_time = [*rows[:-1], dict(rows[-1], timestamp=10)]
    with pytest.raises(ValueError, match="temporal leakage"):
        split_grouped_temporal(leaked_time, enforce_temporal_order=True)


def test_full_ml_lifecycle_json_serialization_signed_release_drift_and_rollback(tmp_path: Path):
    rows = _synthetic_grouped_dataset()
    prov_hash = hashlib.sha256(b"independent-adjudicated-provenance").hexdigest()
    result = train_and_evaluate_suite(
        rows,
        FEATURES,
        provenance_sha256=prov_hash,
        enforce_group_disjoint=True,
        enforce_temporal_order=True,
        asset_days_test=10.0,
    )
    assert result["promotion_eligible"] is False
    assert result["effect_authorized"] is False
    assert set(result["models"]) == {
        "robust_statistical",
        "logistic_regression",
        "random_forest",
        "gradient_boosting",
        "isolation_forest_unsupervised",
    }
    # Verify non-executable JSON parity against scikit-learn on both tree ensembles
    for m_name in ("random_forest", "gradient_boosting"):
        m_rep = result["models"][m_name]
        assert m_rep["json_parity_max_error"] is not None
        assert m_rep["json_parity_max_error"] <= 1e-4
        assert m_rep["test"]["macro_f1"] >= 0.85
        assert m_rep["test"]["pr_auc"] >= 0.90
        assert len(m_rep["test"]["f1_ci95"]) == 2
        assert m_rep["peak_ram_kb"] > 0

    # Governance: publish dual-signed GBDT JSON release, score, verify OOD abstention, drift, and monotonic rollback!
    gbdt_bytes = result["_artifact_bytes"]["gradient_boosting"]
    rf_bytes = result["_artifact_bytes"]["random_forest"]
    auth_key = Ed25519PrivateKey.generate()
    pub_key = Ed25519PrivateKey.generate()
    now = 1_750_000_000

    prov_obj = Provenance(
        tenant="t-ml", custodian="independent-eval", status="adjudicated",
        source_sha256=hashlib.sha256(b"src-v1").hexdigest(),
        dataset_sha256=result["dataset_sha256"],
    )
    # Re-serialize model binding exact provenance bytes hash so load_release verifies provenance_pin!
    prov_pin = hashlib.sha256(prov_obj.model_dump_json().encode()).hexdigest()
    gbdt_model = TreeEnsembleModel.model_validate_json(gbdt_bytes).model_copy(update={"provenance_sha256": prov_pin})
    rf_model = TreeEnsembleModel.model_validate_json(rf_bytes).model_copy(update={"provenance_sha256": prov_pin})
    gbdt_final = gbdt_model.model_dump_json().encode()
    rf_final = rf_model.model_dump_json().encode()

    meta1 = publish_signed_release(
        tmp_path, tenant="t-ml", revision=1, generation=1,
        authority_key=auth_key, publisher_key=pub_key,
        model_bytes=gbdt_final, provenance=prov_obj,
        dataset_sha256=result["dataset_sha256"], now=now,
    )
    loaded1 = load_release(tmp_path, tenant="t-ml", authority_pin=meta1["authority_pin"], revision=1, now=now + 60)
    assert loaded1 is not None

    in_support = rows[-1]["features"]
    scored = shadow_score_governed(in_support, now=now + 60, **loaded1)
    assert scored["state"] == "SCORED" and scored["effect_authorized"] is False
    assert 0.0 <= scored["probability"] <= 1.0
    assert shadow_score(in_support, now=now + 60, **loaded1) == scored["probability"]

    # Outside training support MUST abstain / fail-closed!
    extreme_ood = {k: 9999999.0 for k in FEATURES}
    ood_res = shadow_score_governed(extreme_ood, now=now + 60, **loaded1)
    assert ood_res["decision"] == "ABSTAIN_OUTSIDE_SUPPORT"
    assert shadow_score(extreme_ood, now=now + 60, **loaded1) is None

    # Drift detection catches distribution shift cleanly
    spec = build_feature_spec([r for r in rows if r["split"] == "train"], FEATURES)
    shifted = [{k: v * 20.0 + 500.0 for k, v in r["features"].items()} for r in rows if r["split"] == "test"]
    drift = evaluate_drift(shifted, spec)
    assert drift["state"] == "DRIFT_DETECTED" and drift["fallback_required"] is True

    # Controlled monotonic rollback to RF artifact at revision=2 while revoking GBDT artifact!
    meta2 = publish_signed_release(
        tmp_path, tenant="t-ml", revision=2, generation=2,
        authority_key=auth_key, publisher_key=pub_key,
        model_bytes=rf_final, provenance=prov_obj,
        dataset_sha256=result["dataset_sha256"], now=now + 120,
        revoked=(meta1["artifact_pin"],),
    )
    assert load_release(tmp_path, tenant="t-ml", authority_pin=meta2["authority_pin"], revision=1, now=now + 180) is None
    loaded2 = load_release(tmp_path, tenant="t-ml", authority_pin=meta2["authority_pin"], revision=2, now=now + 180)
    assert loaded2 is not None
    assert shadow_score_governed(in_support, now=now + 180, **loaded2)["state"] == "SCORED"
