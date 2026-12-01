"""Verify independently approved, time-bounded shadow-model manifests."""

import hashlib
import json
from pathlib import Path
import re
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

DIGEST = re.compile(r"[0-9a-f]{64}\Z")
SIGNATURE = re.compile(r"[0-9a-f]{128}\Z")
MAX_MANIFEST_BYTES = 4096
MAX_VALIDITY_SECONDS = 30 * 86400
DOMAIN = b"opsblaze-shadow-model-manifest-v1\x00"
FIELDS = {"schema_version", "scope", "generation", "artifact_sha256", "dataset_sha256", "issued_at", "expires_at"}


def valid_digest(value):
    return isinstance(value, str) and DIGEST.fullmatch(value) is not None


def signing_bytes(payload):
    """Canonical UTF-8 JSON with a domain separator; sign offline."""
    return DOMAIN + json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def verify_manifest(envelope, public_key, *, key_pin, generation, artifact_pin, dataset_pin, now):
    if (type(public_key) is not bytes or len(public_key) != 32 or not valid_digest(key_pin)
            or hashlib.sha256(public_key).hexdigest() != key_pin):
        raise ValueError("untrusted signing key")
    if (not isinstance(envelope, dict) or set(envelope) != {"payload", "signature"}
            or not isinstance(envelope["signature"], str) or not SIGNATURE.fullmatch(envelope["signature"])):
        raise ValueError("invalid signed manifest")
    payload = envelope["payload"]
    if (not isinstance(payload, dict) or set(payload) != FIELDS
            or type(payload["schema_version"]) is not int or payload["schema_version"] != 1
            or payload["scope"] != "READ_ONLY_SHADOW" or type(generation) is not int or generation < 1
            or type(payload["generation"]) is not int or payload["generation"] != generation
            or not valid_digest(artifact_pin) or payload["artifact_sha256"] != artifact_pin
            or not valid_digest(dataset_pin) or payload["dataset_sha256"] != dataset_pin):
        raise ValueError("manifest identity mismatch")
    issued, expires = payload["issued_at"], payload["expires_at"]
    if (type(now) is not int or type(issued) is not int or type(expires) is not int
            or not 0 <= issued <= now < expires or not 0 < expires - issued <= MAX_VALIDITY_SECONDS):
        raise ValueError("manifest outside validity window")
    try:
        Ed25519PublicKey.from_public_bytes(public_key).verify(bytes.fromhex(envelope["signature"]), signing_bytes(payload))
    except InvalidSignature as exc:
        raise ValueError("invalid manifest signature") from exc
    return dict(payload)


def read_bounded(path, limit):
    with Path(path).open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("signed manifest input too large")
    return raw


def read_envelope(path):
    def unique(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate manifest key")
            result[key] = value
        return result
    return json.loads(read_bounded(path, MAX_MANIFEST_BYTES), object_pairs_hook=unique)


def verify_files(manifest_path, key_path, *, key_pin, generation, artifact_pin, dataset_pin):
    return verify_manifest(read_envelope(manifest_path), read_bounded(key_path, 32), key_pin=key_pin,
                    generation=generation, artifact_pin=artifact_pin, dataset_pin=dataset_pin, now=int(time.time()))
