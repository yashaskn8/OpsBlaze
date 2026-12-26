"""Workstream 4 (Section 14): Verified Local Learning Without External AI Dependencies.

Trains deterministic local statistical models strictly from independently adjudicated
and verified incident outcomes ONLY:
- Rejects unverified, quarantined, cross-tenant, or holdout-contaminated records fail-closed.
- Exports non-executable JSON model artifacts signed via dual Ed25519 keys.
- Checks negative transfer against deterministic baseline before accepting any candidate.
- Enforces promotion_eligible=False and supports monotonic signed rollback.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.evaluation.security_model import (
    FEATURES,
    LinearModel,
    Provenance,
    load_release,
    publish_signed_release,
    shadow_score_governed,
)


@dataclass(frozen=True)
class AdjudicatedOutcomeSample:
    sample_id: str
    tenant: str
    features: dict[str, float]
    label: int  # 0 = benign/operational, 1 = verified_security_incident
    adjudicated_by: str
    outcome_verified: bool
    quarantined: bool
    outcome_provenance_sha256: str


class LearningGovernanceError(PermissionError):
    """Raised fail-closed on unverified labels, contamination, or negative transfer."""


def validate_training_corpus(
    samples: list[AdjudicatedOutcomeSample],
    *,
    tenant: str,
    protected_holdout_ids: set[str],
) -> tuple[list[AdjudicatedOutcomeSample], str]:
    """Fail-closed training corpus verification: provenance, tenancy, adjudication, contamination."""
    if len(samples) < 10:
        raise ValueError("insufficient adjudicated samples for local training (need >= 10)")
    seen: set[str] = set()
    for s in samples:
        if s.tenant != tenant:
            raise LearningGovernanceError("cross_tenant_training_sample_rejected")
        if s.quarantined:
            raise LearningGovernanceError("quarantined_sample_cannot_enter_training")
        if not s.outcome_verified or s.adjudicated_by.startswith("agent:"):
            raise LearningGovernanceError("unverified_or_agent_self_labeled_sample_rejected")
        if s.sample_id in protected_holdout_ids:
            raise LearningGovernanceError(f"holdout_contamination_detected:{s.sample_id}")
        if s.sample_id in seen:
            raise LearningGovernanceError(f"duplicate_training_sample:{s.sample_id}")
        seen.add(s.sample_id)
        if s.label not in (0, 1):
            raise ValueError("invalid binary label")
        for fname in FEATURES:
            val = s.features.get(fname)
            if type(val) not in (int, float) or not math.isfinite(val):
                raise ValueError(f"missing or non-finite feature {fname}")
    digest = hashlib.sha256(
        json.dumps(
            [{"id": s.sample_id, "y": s.label, "prov": s.outcome_provenance_sha256} for s in sorted(samples, key=lambda x: x.sample_id)],
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return samples, digest


def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-50.0, min(50.0, z))))


def fit_deterministic_logistic(
    samples: list[AdjudicatedOutcomeSample],
    *,
    lr: float = 0.08,
    l2: float = 0.05,
    epochs: int = 250,
) -> tuple[dict[str, float], float]:
    """Pure-Python deterministic L2-regularized logistic regression (zero external ML/LLM deps)."""
    weights = {f: 0.0 for f in FEATURES}
    intercept = 0.0
    n = len(samples)
    for _ in range(epochs):
        grad_w = {f: 0.0 for f in FEATURES}
        grad_b = 0.0
        for s in samples:
            z = intercept + sum(weights[f] * max(-10.0, min(10.0, float(s.features[f]))) for f in FEATURES)
            err = _sigmoid(z) - float(s.label)
            grad_b += err
            for f in FEATURES:
                grad_w[f] += err * max(-10.0, min(10.0, float(s.features[f])))
        intercept -= lr * (grad_b / n)
        for f in FEATURES:
            weights[f] -= lr * ((grad_w[f] / n) + l2 * weights[f])
    return {f: round(max(-50.0, min(50.0, weights[f])), 6) for f in FEATURES}, round(max(-50.0, min(50.0, intercept)), 6)


def _eval_f1(samples: list[AdjudicatedOutcomeSample], weights: dict[str, float], intercept: float) -> dict[str, float]:
    tp = fp = tn = fn = 0
    for s in samples:
        z = intercept + sum(weights[f] * max(-10.0, min(10.0, float(s.features[f]))) for f in FEATURES)
        pred = 1 if _sigmoid(z) >= 0.5 else 0
        if pred == 1 and s.label == 1:
            tp += 1
        elif pred == 1 and s.label == 0:
            fp += 1
        elif pred == 0 and s.label == 0:
            tn += 1
        else:
            fn += 1
    prec = tp / max(1, tp + fp)
    rec = tp / max(1, tp + fn)
    f1 = 2 * prec * rec / max(1e-9, prec + rec)
    return {"tp": tp, "fp": fp, "tn": tn, "fn": fn, "precision": round(prec, 4), "recall": round(rec, 4), "f1": round(f1, 4)}


def train_and_publish_verified_model(
    *,
    directory: Path,
    tenant: str,
    revision: int,
    generation: int,
    train_samples: list[AdjudicatedOutcomeSample],
    val_samples: list[AdjudicatedOutcomeSample],
    protected_holdout_ids: set[str],
    authority_key: Ed25519PrivateKey,
    publisher_key: Ed25519PrivateKey,
    custodian: str,
    now: int,
    baseline_val_f1: float = 0.5,
) -> dict[str, Any]:
    """Train, check contamination & negative transfer, dual-sign, and verify shadow artifact."""
    _, dataset_sha = validate_training_corpus(
        train_samples, tenant=tenant, protected_holdout_ids=protected_holdout_ids | {s.sample_id for s in val_samples}
    )
    validate_training_corpus(
        val_samples, tenant=tenant, protected_holdout_ids=protected_holdout_ids | {s.sample_id for s in train_samples}
    )

    weights, intercept = fit_deterministic_logistic(train_samples)
    val_metrics = _eval_f1(val_samples, weights, intercept)
    negative_transfer = val_metrics["f1"] < baseline_val_f1
    if negative_transfer:
        return {
            "published": False,
            "reason": "negative_transfer_detected_fallback_retained",
            "val_metrics": val_metrics,
            "baseline_val_f1": baseline_val_f1,
            "promotion_eligible": False,
            "effect_authorized": False,
        }

    prov = Provenance(
        tenant=tenant,
        dataset_sha256=dataset_sha,
        source_sha256=hashlib.sha256(f"{tenant}:{custodian}:{revision}".encode()).hexdigest(),
        custodian=custodian,
        status="adjudicated",
    )
    prov_sha = hashlib.sha256(prov.model_dump_json().encode()).hexdigest()
    model = LinearModel(
        schema_version="security-deviations-v1",
        provenance_sha256=prov_sha,
        coefficients=weights,
        intercept=intercept,
    )
    model_bytes = model.model_dump_json().encode()
    pub = publish_signed_release(
        directory,
        tenant=tenant,
        revision=revision,
        generation=generation,
        authority_key=authority_key,
        publisher_key=publisher_key,
        model_bytes=model_bytes,
        provenance=prov,
        dataset_sha256=dataset_sha,
        now=now,
    )

    # Immediately verify reload & governed shadow scoring
    loaded = load_release(
        directory, tenant=tenant, authority_pin=pub["authority_pin"], revision=revision, now=now + 1
    )
    if loaded is None:
        raise LearningGovernanceError("signed_release_reload_failed")
    probe = shadow_score_governed(val_samples[0].features, now=now + 1, **loaded)
    return {
        "published": True,
        "release": pub,
        "val_metrics": val_metrics,
        "baseline_val_f1": baseline_val_f1,
        "negative_transfer": False,
        "shadow_probe_state": probe["state"],
        "promotion_eligible": False,
        "effect_authorized": False,
    }
