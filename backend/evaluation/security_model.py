"""Data-only, independently signed shadow scores. The caller owns the pins."""

import hashlib
import math
from dataclasses import dataclass

from cryptography.exceptions import UnsupportedAlgorithm
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.evaluation.model_manifest import verify_manifest

FEATURES = ("failures", "denials", "connections", "bytes_sent", "latency_ms", "loss_ratio")


class LinearModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    schema_version: str = Field(pattern="^security-deviations-v1$")
    provenance_sha256: str = Field(pattern="^[a-f0-9]{64}$")
    coefficients: dict[str, float] = Field(min_length=1, max_length=len(FEATURES))
    intercept: float = Field(ge=-100, le=100)


@dataclass(frozen=True)
class Approval:
    generation: int
    key_pin: str
    dataset_pin: str
    artifact_pin: str
    provenance_pin: str
    revoked: frozenset[str]


def shadow_score(deviations, *, approval: Approval, artifact: bytes, envelope, key: bytes, now: int, release_expiry=None):
    """Recheck expiry and revocations for every use. Return no score on any failure."""
    try:
        if release_expiry is not None and now >= release_expiry:
            return None
        pins = {approval.key_pin, approval.dataset_pin, approval.artifact_pin, approval.provenance_pin}
        if pins & approval.revoked or type(artifact) is not bytes or not 0 < len(artifact) <= 4096:
            return None
        digest = hashlib.sha256(artifact).hexdigest()
        if digest != approval.artifact_pin:
            return None
        verify_manifest(envelope, key, key_pin=approval.key_pin, generation=approval.generation,
                        dataset_pin=approval.dataset_pin, artifact_pin=digest, now=now)
        model = LinearModel.model_validate_json(artifact)
        if model.provenance_sha256 != approval.provenance_pin or model.model_dump_json().encode() != artifact:
            return None
        logit = model.intercept
        for name, weight in model.coefficients.items():
            value = deviations[name]
            if (name not in FEATURES or abs(weight) > 100 or type(value) not in (int, float)
                    or not -100 <= value <= 100):
                return None
            logit += value * weight
        return 1 / (1 + math.exp(-max(-50, min(logit, 50))))
    except (AttributeError, ValueError, TypeError, KeyError, OverflowError, UnsupportedAlgorithm, ValidationError):
        return None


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


def load_release(directory, *, tenant, authority_pin, revision, now):
    """Load fixed filenames only. Authority and monotonic revision come from the operator."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    from backend.evaluation.model_manifest import read_bounded, read_envelope, valid_digest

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
        return dict(approval=approval, envelope=read_envelope(directory / "manifest.json"),
                    artifact=read_bounded(directory / "model.json", 4096),
                    key=read_bounded(directory / "publisher.pub", 32), release_expiry=release.expires_at)
    except (OSError, ValueError, InvalidSignature, RecursionError, UnsupportedAlgorithm):
        return None


class Provenance(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tenant: str
    dataset_sha256: str = Field(pattern="^[a-f0-9]{64}$")
    source_sha256: str = Field(pattern="^[a-f0-9]{64}$")
    custodian: str = Field(min_length=1, max_length=128)
    status: str
