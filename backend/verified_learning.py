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
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from backend.evaluation.security_model import (
    FEATURES,
    LinearModel,
    Provenance,
    linear_shadow_probability,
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


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def validate_training_corpus(
    samples: list[AdjudicatedOutcomeSample],
    *,
    tenant: str,
    protected_holdout_ids: set[str],
) -> tuple[list[AdjudicatedOutcomeSample], str]:
    """Fail-closed training corpus verification: provenance, tenancy, adjudication, contamination."""
    if len(samples) < 10:
        raise ValueError("insufficient adjudicated samples for local training (need >= 10)")
    ordered = sorted((replace(s, features=s.features.copy()) for s in samples), key=lambda x: x.sample_id)
    seen: set[str] = set()
    seen_outcomes: set[str] = set()
    for s in ordered:
        if s.tenant != tenant:
            raise LearningGovernanceError("cross_tenant_training_sample_rejected")
        if s.quarantined is not False:
            raise LearningGovernanceError("quarantined_sample_cannot_enter_training")
        if (s.outcome_verified is not True or not s.adjudicated_by.strip()
                or s.adjudicated_by.strip().casefold().startswith("agent:")):
            raise LearningGovernanceError("unverified_or_agent_self_labeled_sample_rejected")
        if not s.sample_id.strip() or not re.fullmatch(r"[0-9a-f]{64}", s.outcome_provenance_sha256):
            raise LearningGovernanceError("invalid_outcome_identity")
        if s.sample_id in protected_holdout_ids:
            raise LearningGovernanceError(f"holdout_contamination_detected:{s.sample_id}")
        if s.sample_id in seen:
            raise LearningGovernanceError(f"duplicate_training_sample:{s.sample_id}")
        seen.add(s.sample_id)
        # One independently adjudicated outcome is one validation/training
        # observation. A differently named alias of that same outcome must
        # not give it extra weight, even if the split was signed by a reviewer.
        if s.outcome_provenance_sha256 in seen_outcomes:
            raise LearningGovernanceError("duplicate_outcome_provenance")
        seen_outcomes.add(s.outcome_provenance_sha256)
        if type(s.label) is not int or s.label not in (0, 1):
            raise ValueError("invalid binary label")
        if s.features.keys() != set(FEATURES):
            raise ValueError("feature schema mismatch")
        for fname in FEATURES:
            val = s.features.get(fname)
            if type(val) not in (int, float) or not -1e308 <= val <= 1e308:
                raise ValueError(f"missing or non-finite feature {fname}")
    digest = hashlib.sha256(_canonical({
        "schema": "security-deviations-v1", "features": FEATURES, "tenant": tenant,
        "rows": [vars(s) for s in ordered],
    })).hexdigest()
    return ordered, digest


def adjudication_statement(training_sha256: str, validation_sha256: str) -> bytes:
    """Independent reviewer signs the actual split, including features and verified outcomes."""
    return _canonical({"purpose": "opsblaze-outcome-split-v1", "train": training_sha256,
                       "validation": validation_sha256})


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
    rows = [(tuple(max(-10.0, min(10.0, float(s.features[f]))) for f in FEATURES), s.label)
            for s in samples]
    for _ in range(epochs):
        grad_w = {f: 0.0 for f in FEATURES}
        grad_b = 0.0
        for values, label in rows:
            z = intercept + sum(weights[f] * value for f, value in zip(FEATURES, values))
            err = _sigmoid(z) - label
            grad_b += err
            for f, value in zip(FEATURES, values):
                grad_w[f] += err * value
        intercept -= lr * (grad_b / n)
        for f in FEATURES:
            weights[f] -= lr * ((grad_w[f] / n) + l2 * weights[f])
    return {f: round(max(-50.0, min(50.0, weights[f])), 6) for f in FEATURES}, round(max(-50.0, min(50.0, intercept)), 6)


def _eval_f1(samples: list[AdjudicatedOutcomeSample], weights: dict[str, float], intercept: float) -> dict[str, float]:
    tp = fp = tn = fn = 0
    for s in samples:
        # Fitting clips gradients' inputs; the released v1 model scores raw deviations.
        probability = linear_shadow_probability(s.features, weights, intercept)
        if probability is None:
            raise LearningGovernanceError("validation_outside_shadow_support")
        pred = int(probability >= 0.5)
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
    f1 = 2 * tp / max(1, 2 * tp + fp + fn)
    return {"tp": tp, "fp": fp, "tn": tn, "fn": fn, "precision": prec, "recall": rec, "f1": f1}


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
    adjudicator_pin: Ed25519PublicKey | None = None,
    adjudication_signature: bytes | None = None,
) -> dict[str, Any]:
    """Require a separately trusted reviewer. baseline_val_f1 is only a stricter floor."""
    if type(baseline_val_f1) not in (float, int) or not 0 <= baseline_val_f1 <= 1:
        raise ValueError("invalid F1 floor")
    train_samples, dataset_sha = validate_training_corpus(
        train_samples, tenant=tenant, protected_holdout_ids=protected_holdout_ids | {s.sample_id for s in val_samples}
    )
    val_samples, validation_sha = validate_training_corpus(
        val_samples, tenant=tenant, protected_holdout_ids=protected_holdout_ids | {s.sample_id for s in train_samples}
    )
    outcomes = {sample.outcome_provenance_sha256 for sample in train_samples}
    if any(sample.outcome_provenance_sha256 in outcomes for sample in val_samples):
        raise LearningGovernanceError("outcome_contamination_across_splits")

    if (not isinstance(adjudicator_pin, Ed25519PublicKey) or not adjudication_signature
            or adjudicator_pin in (authority_key.public_key(), publisher_key.public_key())):
        raise LearningGovernanceError("independent_adjudication_required")
    statement = adjudication_statement(dataset_sha, validation_sha)
    try:
        adjudicator_pin.verify(adjudication_signature, statement)
    except InvalidSignature as exc:
        raise LearningGovernanceError("adjudication_mismatch") from exc
    if {s.label for s in train_samples} != {0, 1} or {s.label for s in val_samples} != {0, 1}:
        raise LearningGovernanceError("both_classes_required")

    weights, intercept = fit_deterministic_logistic(train_samples)
    val_metrics = _eval_f1(val_samples, weights, intercept)
    # An all-positive classifier is a reproducible binary F1 control on this exact population.
    control = _eval_f1(val_samples, dict.fromkeys(FEATURES, 0.0), 0.0)
    negative_transfer = val_metrics["f1"] < max(baseline_val_f1, control["f1"])
    # Round only for presentation, after deciding the gate on the measured rates.
    val_metrics = {name: round(value, 4) for name, value in val_metrics.items()}
    control = {name: round(value, 4) for name, value in control.items()}
    comparison = {
        "training_sha256": dataset_sha, "validation_sha256": validation_sha,
        "reviewer_pin_sha256": hashlib.sha256(adjudicator_pin.public_bytes_raw()).hexdigest(),
        "adjudication_signature": adjudication_signature.hex(),
        "baseline": "always_positive", "baseline_metrics": control,
        "minimum_f1": baseline_val_f1, "candidate_metrics": val_metrics,
        "schema": "security-deviations-v1",
    }
    if negative_transfer:
        return {
            "published": False,
            "reason": "negative_transfer_detected_fallback_retained",
            "val_metrics": val_metrics,
            "baseline_val_f1": control["f1"],
            "comparison": comparison,
            "promotion_eligible": False,
            "effect_authorized": False,
        }

    prov = Provenance(
        tenant=tenant,
        dataset_sha256=dataset_sha,
        source_sha256=hashlib.sha256(_canonical(comparison)).hexdigest(),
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
        "baseline_val_f1": control["f1"],
        "comparison": comparison,
        "negative_transfer": False,
        "shadow_probe_state": probe["state"],
        "promotion_eligible": False,
        "effect_authorized": False,
    }
