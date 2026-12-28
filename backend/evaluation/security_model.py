"""Data-only, independently signed shadow scores and model governance.

The caller owns all pins. Models serialize strictly to non-executable JSON
(linear weights or explicit decision-tree arrays). Model inference never
grants authorization or execution permission.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.evaluation.model_manifest import (
    read_bounded,
    read_envelope,
    signing_bytes,
    valid_digest,
    verify_manifest,
)

FEATURES = ("failures", "denials", "connections", "bytes_sent", "latency_ms", "loss_ratio")
MAX_TREE_ARTIFACT_BYTES = 512 * 1024
MAX_TREES = 256
MAX_TREE_NODES = 2048


class LinearModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    schema_version: str = Field(pattern="^security-deviations-v1$")
    provenance_sha256: str = Field(pattern="^[a-f0-9]{64}$")
    coefficients: dict[str, float] = Field(min_length=1, max_length=len(FEATURES))
    intercept: float = Field(ge=-100, le=100)


class FeatureSpec(BaseModel):
    """Immutable feature contract and training support statistics for drift/OOD checks."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    schema_version: Literal["feature-spec-v1"] = "feature-spec-v1"
    feature_names: list[str] = Field(min_length=1, max_length=64)
    medians: list[float]
    scales: list[float]
    mins: list[float]
    maxs: list[float]
    histogram_edges: list[list[float]]
    histogram_density: list[list[float]]

    def digest(self) -> str:
        raw = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(raw).hexdigest()


class TreeNode(BaseModel):
    """Pure-data binary decision tree node (feature_idx == -1 denotes a leaf)."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    f: int = Field(ge=-1, le=63)
    t: float = 0.0
    l: int = Field(default=-1, ge=-1, le=MAX_TREE_NODES)
    r: int = Field(default=-1, ge=-1, le=MAX_TREE_NODES)
    v: float = 0.0


class CalibrationMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    method: Literal["platt", "identity"] = "platt"
    a: float = Field(default=1.0, ge=-100.0, le=100.0)
    b: float = Field(default=0.0, ge=-100.0, le=100.0)
    validation_ece: float | None = Field(default=None, ge=0.0, le=1.0)
    validation_brier: float | None = Field(default=None, ge=0.0, le=1.0)
    decision_threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    abstain_low: float = Field(default=0.35, ge=0.0, le=1.0)
    abstain_high: float = Field(default=0.65, ge=0.0, le=1.0)


class TreeEnsembleModel(BaseModel):
    """Non-executable JSON representation of RandomForest or GradientBoosting models."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    schema_version: Literal["security-tree-ensemble-v1"] = "security-tree-ensemble-v1"
    family: Literal["random_forest", "gradient_boosting"]
    provenance_sha256: str = Field(pattern="^[a-f0-9]{64}$")
    feature_spec_sha256: str = Field(pattern="^[a-f0-9]{64}$")
    feature_spec: FeatureSpec
    base_score: float = Field(ge=-100.0, le=100.0)
    learning_rate: float = Field(gt=0.0, le=10.0)
    trees: list[list[TreeNode]] = Field(min_length=1, max_length=MAX_TREES)
    calibration: CalibrationMetadata = Field(default_factory=CalibrationMetadata)


@dataclass(frozen=True)
class Approval:
    generation: int
    key_pin: str
    dataset_pin: str
    artifact_pin: str
    provenance_pin: str
    revoked: frozenset[str]


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-50.0, min(50.0, x))))


def _eval_tree(nodes: list[TreeNode], x: list[float]) -> float:
    idx = 0
    for _ in range(len(nodes) + 1):
        node = nodes[idx]
        if node.f < 0:
            return node.v
        idx = node.l if x[node.f] <= node.t else node.r
    raise ValueError("cycle detected in decision tree")


def score_tree_ensemble(model: TreeEnsembleModel, features_map: dict[str, float]) -> dict:
    """Evaluate a verified non-executable TreeEnsembleModel with support and uncertainty checks."""
    spec = model.feature_spec
    if spec.digest() != model.feature_spec_sha256:
        raise ValueError("feature specification digest mismatch")
    vec: list[float] = []
    outside_features: list[str] = []
    for i, name in enumerate(spec.feature_names):
        if name not in features_map:
            raise KeyError(f"missing feature {name}")
        raw_val = features_map[name]
        if type(raw_val) not in (int, float) or not math.isfinite(raw_val):
            raise ValueError(f"invalid feature value for {name}")
        fv = float(raw_val)
        span = max(abs(spec.maxs[i] - spec.mins[i]), spec.scales[i], 1e-6)
        if fv < spec.mins[i] - 0.5 * span or fv > spec.maxs[i] + 0.5 * span:
            outside_features.append(name)
        vec.append(fv)

    if model.family == "random_forest":
        raw_score = sum(_eval_tree(tree, vec) for tree in model.trees) / len(model.trees)
        # Convert probability in [0, 1] to bounded logit for Platt calibration.
        clipped = min(1.0 - 1e-6, max(1e-6, raw_score))
        raw_logit = math.log(clipped / (1.0 - clipped))
    else:
        raw_logit = model.base_score + model.learning_rate * sum(_eval_tree(tree, vec) for tree in model.trees)

    cal = model.calibration
    if cal.method == "platt":
        prob = _sigmoid(cal.a * raw_logit + cal.b)
    else:
        prob = _sigmoid(raw_logit)

    outside_support = bool(outside_features)
    if outside_support:
        decision = "ABSTAIN_OUTSIDE_SUPPORT"
    elif cal.abstain_low < prob < cal.abstain_high and abs(prob - cal.decision_threshold) < 0.05:
        decision = "ABSTAIN_UNCERTAIN"
    elif prob >= cal.decision_threshold:
        decision = "ALERT_CANDIDATE"
    else:
        decision = "BENIGN_CANDIDATE"

    return {
        "probability": round(prob, 6),
        "raw_logit": round(raw_logit, 6),
        "decision": decision,
        "outside_support": outside_support,
        "outside_features": outside_features,
        "effect_authorized": False,
    }


def evaluate_drift(observations: list[dict[str, float]], spec: FeatureSpec) -> dict:
    """Assess distribution shift (PSI + OOD fraction) against the pinned training FeatureSpec."""
    if not observations:
        return {"state": "insufficient_data", "samples": 0, "max_psi": 0.0, "ood_fraction": 0.0, "per_feature": {}}
    per_feature: dict[str, dict] = {}
    ood_rows = 0
    for row in observations:
        row_ood = False
        for i, name in enumerate(spec.feature_names):
            v = row.get(name)
            if type(v) not in (int, float) or not math.isfinite(v):
                row_ood = True
                break
            if v < spec.mins[i] or v > spec.maxs[i]:
                row_ood = True
                break
        if row_ood:
            ood_rows += 1

    max_psi = 0.0
    for i, name in enumerate(spec.feature_names):
        vals = [float(r[name]) for r in observations if name in r and type(r[name]) in (int, float) and math.isfinite(r[name])]
        if not vals:
            per_feature[name] = {"psi": None, "status": "missing"}
            continue
        edges = spec.histogram_edges[i]
        expected = spec.histogram_density[i]
        n_bins = len(expected)
        counts = [0] * n_bins
        for v in vals:
            placed = False
            for b in range(n_bins):
                if v <= edges[b + 1] or b == n_bins - 1:
                    counts[b] += 1
                    placed = True
                    break
            if not placed:
                counts[-1] += 1
        eps = 1e-4
        psi = 0.0
        for b in range(n_bins):
            obs_p = max(eps, counts[b] / len(vals))
            exp_p = max(eps, expected[b])
            psi += (obs_p - exp_p) * math.log(obs_p / exp_p)
        psi = max(0.0, psi)
        max_psi = max(max_psi, psi)
        per_feature[name] = {
            "psi": round(psi, 4),
            "status": "DRIFT_DETECTED" if psi >= 0.25 else ("WARNING" if psi >= 0.10 else "OK"),
        }

    ood_frac = ood_rows / len(observations)
    if max_psi >= 0.25 or ood_frac >= 0.15:
        state = "DRIFT_DETECTED"
    elif max_psi >= 0.10 or ood_frac >= 0.05:
        state = "WARNING"
    else:
        state = "OK"
    return {
        "state": state,
        "samples": len(observations),
        "max_psi": round(max_psi, 4),
        "ood_fraction": round(ood_frac, 4),
        "fallback_required": state == "DRIFT_DETECTED",
        "per_feature": per_feature,
    }


def linear_shadow_probability(
    deviations: dict[str, float], coefficients: dict[str, float], intercept: float,
) -> float | None:
    """Pure v1 linear inference; not an artifact, provenance, or authorization check."""
    logit = intercept
    for name, weight in coefficients.items():
        value = deviations.get(name)
        if (name not in FEATURES or abs(weight) > 100 or type(value) not in (int, float)
                or not -100 <= value <= 100):
            return None
        logit += value * weight
    return _sigmoid(logit)


def shadow_score(deviations, *, approval: Approval, artifact: bytes, envelope, key: bytes, now: int, release_expiry=None):
    """Recheck expiry and revocations for every use. Return no score on any failure."""
    try:
        if release_expiry is not None and now >= release_expiry:
            return None
        pins = {approval.key_pin, approval.dataset_pin, approval.artifact_pin, approval.provenance_pin}
        if pins & approval.revoked or type(artifact) is not bytes or not 0 < len(artifact) <= MAX_TREE_ARTIFACT_BYTES:
            return None
        digest = hashlib.sha256(artifact).hexdigest()
        if digest != approval.artifact_pin:
            return None
        verify_manifest(envelope, key, key_pin=approval.key_pin, generation=approval.generation,
                        dataset_pin=approval.dataset_pin, artifact_pin=digest, now=now)
        raw_obj = json.loads(artifact)
        sv = raw_obj.get("schema_version") if isinstance(raw_obj, dict) else None
        if sv == "security-tree-ensemble-v1":
            model = TreeEnsembleModel.model_validate_json(artifact)
            if (model.provenance_sha256 != approval.provenance_pin
                    or model.feature_spec.digest() != model.feature_spec_sha256
                    or model.model_dump_json().encode() != artifact):
                return None
            out = score_tree_ensemble(model, deviations)
            return None if out["outside_support"] else out["probability"]
        if len(artifact) > 4096:
            return None
        model = LinearModel.model_validate_json(artifact)
        if model.provenance_sha256 != approval.provenance_pin or model.model_dump_json().encode() != artifact:
            return None
        return linear_shadow_probability(deviations, model.coefficients, model.intercept)
    except (AttributeError, ValueError, TypeError, KeyError, OverflowError, UnsupportedAlgorithm, ValidationError):
        return None


def shadow_score_governed(
    features_map: dict[str, float],
    *,
    approval: Approval,
    artifact: bytes,
    envelope: dict,
    key: bytes,
    now: int,
    release_expiry: int | None = None,
) -> dict:
    """Governed shadow evaluation returning explicit fallback state and zero effect authority."""
    try:
        if release_expiry is not None and now >= release_expiry:
            return {"state": "FALLBACK_EXPIRED", "probability": None, "effect_authorized": False}
        pins = {approval.key_pin, approval.dataset_pin, approval.artifact_pin, approval.provenance_pin}
        if pins & approval.revoked:
            return {"state": "FALLBACK_REVOKED", "probability": None, "effect_authorized": False}
        if type(artifact) is not bytes or not 0 < len(artifact) <= MAX_TREE_ARTIFACT_BYTES:
            return {"state": "FALLBACK_INVALID_ARTIFACT", "probability": None, "effect_authorized": False}
        digest = hashlib.sha256(artifact).hexdigest()
        if digest != approval.artifact_pin:
            return {"state": "FALLBACK_DIGEST_MISMATCH", "probability": None, "effect_authorized": False}
        verify_manifest(envelope, key, key_pin=approval.key_pin, generation=approval.generation,
                        dataset_pin=approval.dataset_pin, artifact_pin=digest, now=now)
        raw_obj = json.loads(artifact)
        sv = raw_obj.get("schema_version") if isinstance(raw_obj, dict) else None
        if sv == "security-tree-ensemble-v1":
            model = TreeEnsembleModel.model_validate_json(artifact)
            if (model.provenance_sha256 != approval.provenance_pin
                    or model.feature_spec.digest() != model.feature_spec_sha256
                    or model.model_dump_json().encode() != artifact):
                return {"state": "FALLBACK_CANONICAL_MISMATCH", "probability": None, "effect_authorized": False}
            out = score_tree_ensemble(model, features_map)
            return {"state": "SCORED", **out}
        prob = shadow_score(features_map, approval=approval, artifact=artifact, envelope=envelope,
                            key=key, now=now, release_expiry=release_expiry)
        if prob is None:
            return {"state": "FALLBACK_INVALID_INPUT", "probability": None, "effect_authorized": False}
        return {"state": "SCORED", "probability": prob, "decision": "SHADOW_LINEAR", "effect_authorized": False}
    except (AttributeError, ValueError, TypeError, KeyError, OverflowError, UnsupportedAlgorithm, ValidationError):
        return {"state": "FALLBACK_VERIFICATION_FAILED", "probability": None, "effect_authorized": False}


class Release(BaseModel):
    """A new signed revision is required even when reverting to an older artifact."""
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=1)
    tenant: str = Field(min_length=1, max_length=96)
    generation: int = Field(ge=1)
    publisher_pin: str
    dataset_pin: str
    artifact_pin: str
    provenance_pin: str
    revoked: list[str] = Field(max_length=1024)
    expires_at: int


class Provenance(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tenant: str
    dataset_sha256: str = Field(pattern="^[a-f0-9]{64}$")
    source_sha256: str = Field(pattern="^[a-f0-9]{64}$")
    custodian: str = Field(min_length=1, max_length=128)
    status: str


def publish_signed_release(
    directory: Path,
    *,
    tenant: str,
    revision: int,
    generation: int,
    authority_key: Ed25519PrivateKey,
    publisher_key: Ed25519PrivateKey,
    model_bytes: bytes,
    provenance: Provenance,
    dataset_sha256: str,
    now: int,
    ttl_seconds: int = 86400 * 14,
    revoked: tuple[str, ...] = (),
) -> dict:
    """Write a complete dual-signed shadow release bundle (also used for monotonic rollback)."""
    if not 0 < ttl_seconds <= 30 * 86400:
        raise ValueError("ttl_seconds must be within 1..30 days")
    auth_pub = authority_key.public_key().public_bytes_raw()
    pub_pub = publisher_key.public_key().public_bytes_raw()
    if auth_pub == pub_pub:
        raise ValueError("authority and publisher must be independent identities")
    prov_bytes = provenance.model_dump_json().encode()
    art_pin = hashlib.sha256(model_bytes).hexdigest()
    prov_pin = hashlib.sha256(prov_bytes).hexdigest()
    pub_pin = hashlib.sha256(pub_pub).hexdigest()
    auth_pin = hashlib.sha256(auth_pub).hexdigest()

    manifest_payload = {
        "schema_version": 1,
        "scope": "READ_ONLY_SHADOW",
        "generation": generation,
        "issued_at": now,
        "expires_at": now + ttl_seconds,
        "dataset_sha256": dataset_sha256,
        "artifact_sha256": art_pin,
    }
    envelope = {
        "payload": manifest_payload,
        "signature": publisher_key.sign(signing_bytes(manifest_payload)).hex(),
    }
    release = Release(
        revision=revision, tenant=tenant, generation=generation,
        publisher_pin=pub_pin, dataset_pin=dataset_sha256,
        artifact_pin=art_pin, provenance_pin=prov_pin,
        revoked=list(revoked), expires_at=now + ttl_seconds,
    )
    rel_bytes = release.model_dump_json().encode()
    rel_sig = authority_key.sign(b"opsblaze-shadow-release-v1\x00" + rel_bytes)

    directory.mkdir(parents=True, exist_ok=True)
    (directory / "authority.pub").write_bytes(auth_pub)
    (directory / "publisher.pub").write_bytes(pub_pub)
    (directory / "provenance.json").write_bytes(prov_bytes)
    (directory / "model.json").write_bytes(model_bytes)
    (directory / "manifest.json").write_text(json.dumps(envelope, sort_keys=True), encoding="utf-8")
    (directory / "release.json").write_bytes(rel_bytes)
    (directory / "release.sig").write_bytes(rel_sig)
    return {
        "authority_pin": auth_pin,
        "publisher_pin": pub_pin,
        "artifact_pin": art_pin,
        "provenance_pin": prov_pin,
        "revision": revision,
        "generation": generation,
        "expires_at": now + ttl_seconds,
    }


def load_release(directory, *, tenant, authority_pin, revision, now):
    """Load fixed filenames only. Authority and monotonic revision come from the operator."""
    try:
        authority = read_bounded(directory / "authority.pub", 32)
        if hashlib.sha256(authority).hexdigest() != authority_pin:
            return None
        raw = read_bounded(directory / "release.json", 98304)
        Ed25519PublicKey.from_public_bytes(authority).verify(
            read_bounded(directory / "release.sig", 64), b"opsblaze-shadow-release-v1\x00" + raw)
        release = Release.model_validate_json(raw)
        if (release.model_dump_json().encode() != raw or release.tenant != tenant
                or type(revision) is not int or release.revision != revision
                or not now < release.expires_at <= now + 30 * 86400
                or release.publisher_pin == authority_pin or authority_pin in release.revoked
                or not all(valid_digest(v) for v in release.revoked)):
            return None
        provenance = read_bounded(directory / "provenance.json", 16384)
        if hashlib.sha256(provenance).hexdigest() != release.provenance_pin:
            return None
        record = Provenance.model_validate_json(provenance)
        if (record.dataset_sha256 != release.dataset_pin or record.tenant != tenant
                or record.status != "adjudicated" or record.source_sha256 in release.revoked):
            return None
        approval = Approval(release.generation, release.publisher_pin, release.dataset_pin,
                            release.artifact_pin, release.provenance_pin, frozenset(release.revoked))
        return {"approval": approval, "envelope": read_envelope(directory / "manifest.json"),
                    "artifact": read_bounded(directory / "model.json", MAX_TREE_ARTIFACT_BYTES),
                    "key": read_bounded(directory / "publisher.pub", 32), "release_expiry": release.expires_at}
    except (OSError, ValueError, InvalidSignature, RecursionError, UnsupportedAlgorithm):
        return None
