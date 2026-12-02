"""Real Ed25519 signing and verification; no production credentials."""

import hashlib
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from backend.evaluation.model_manifest import (
    MAX_VALIDITY_SECONDS,
    read_envelope,
    signing_bytes,
    verify_files,
    verify_manifest,
)


@pytest.fixture
def signed():
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    payload = {"schema_version": 1, "scope": "READ_ONLY_SHADOW", "generation": 4,
               "artifact_sha256": "a" * 64, "dataset_sha256": "b" * 64,
               "issued_at": 100, "expires_at": 200}
    envelope = {"payload": payload, "signature": private.sign(signing_bytes(payload)).hex()}
    trust = {"key_pin": hashlib.sha256(public).hexdigest(), "generation": 4,
             "artifact_pin": "a" * 64, "dataset_pin": "b" * 64, "now": 150}
    return private, public, envelope, trust


def test_valid_signature(signed):
    _, public, envelope, trust = signed
    assert verify_manifest(envelope, public, **trust) == envelope['payload']


@pytest.mark.parametrize("change", [{"key_pin": "c" * 64}, {"generation": 5}, {"generation": True},
                                    {"artifact_pin": "c" * 64}, {"dataset_pin": "c" * 64},
                                    {"now": 99}, {"now": 200}, {"now": True}])
def test_trust_and_validity_boundaries(signed, change):
    _, public, envelope, trust = signed
    with pytest.raises(ValueError):
        verify_manifest(envelope, public, **{**trust, **change})


def test_tampered_signature(signed):
    _, public, envelope, trust = signed
    envelope["signature"] = "0" * 128
    with pytest.raises(ValueError, match="signature"):
        verify_manifest(envelope, public, **trust)


def test_tampered_payload(signed):
    _, public, envelope, trust = signed
    envelope["payload"]["expires_at"] += 1
    with pytest.raises(ValueError, match="signature"):
        verify_manifest(envelope, public, **trust)


@pytest.mark.parametrize("change", [{"scope": "LIVE"}, {"schema_version": True}, {"generation": True},
                                    {"expires_at": 100 + MAX_VALIDITY_SECONDS + 1}, {"extra": 1}])
def test_even_signed_invalid_policy_rejected(signed, change):
    private, public, envelope, trust = signed
    envelope["payload"].update(change)
    envelope["signature"] = private.sign(signing_bytes(envelope["payload"])).hex()
    with pytest.raises(ValueError):
        verify_manifest(envelope, public, **trust)


def test_wrong_signer_rejected(signed):
    _, public, envelope, trust = signed
    envelope["signature"] = Ed25519PrivateKey.generate().sign(signing_bytes(envelope["payload"])).hex()
    with pytest.raises(ValueError, match="signature"):
        verify_manifest(envelope, public, **trust)


def test_bounded_unique_input_and_file_verification(signed, tmp_path, monkeypatch):
    _, public, envelope, trust = signed
    key, manifest = tmp_path / "key", tmp_path / "manifest"
    key.write_bytes(public)
    manifest.write_text(json.dumps(envelope))
    monkeypatch.setattr("backend.evaluation.model_manifest.time.time", lambda: 150)
    trust.pop("now")
    verify_files(manifest, key, **trust)
    manifest.write_text('{"payload":{},"payload":{}}')
    with pytest.raises(ValueError, match="duplicate"):
        read_envelope(manifest)
    manifest.write_bytes(b" " * 4097)
    with pytest.raises(ValueError, match="too large"):
        read_envelope(manifest)


@pytest.mark.parametrize("mode", ["valid", "bad_signature", "wrong_generation", "partial", "unsigned"])
def test_shadow_cli_checks_signature_before_reading_routes(tmp_path, monkeypatch, capsys, mode):
    import sys

    from backend.evaluation import shadow_route_audit as audit
    from backend.evaluation.shadow_ml import WIDTH, digest

    model = {"schema": 1, "dataset_sha256": "b" * 64, "sklearn_version": "test",
             "weights": [0] * WIDTH, "intercept": 0, "calibration_slope": 1,
             "calibration_intercept": 0, "threshold": None,
             "baseline": {"target_available": {"1": 1}, "source_freshness": {"FRESH": 1},
                          "probe_limit": {"2-9": 1}, "unresolved_effects_on_target": {"0": 1},
                          "disputed_outcomes_on_target": {"0": 1}}}
    pin = digest(model)
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    payload = {"schema_version": 1, "scope": "READ_ONLY_SHADOW", "generation": 4,
               "artifact_sha256": pin, "dataset_sha256": model["dataset_sha256"],
               "issued_at": 100, "expires_at": 200}
    signature = private.sign(signing_bytes(payload)).hex()
    if mode == "bad_signature":
        signature = "0" * 128
    artifact, manifest, key = (tmp_path / name for name in ("model.json", "manifest.json", "key"))
    artifact.write_text(json.dumps(model))
    manifest.write_text(json.dumps({"payload": payload, "signature": signature}))
    key.write_bytes(public)
    monkeypatch.setattr("backend.evaluation.model_manifest.time.time", lambda: 150)
    called = []

    async def read(tenant, limit):
        called.append((tenant, limit))
        return []

    monkeypatch.setattr(audit, "read_routes", read)
    argv = ["audit", "--tenant", "tenant", "--artifact", str(artifact), "--pin", pin]
    if mode != "unsigned":
        argv += ["--manifest", str(manifest)]
        if mode != "partial":
            argv += ["--public-key", str(key), "--key-pin", hashlib.sha256(public).hexdigest(),
                     "--generation", "5" if mode == "wrong_generation" else "4"]
    monkeypatch.setattr(sys, "argv", argv)
    if mode == "partial":
        with pytest.raises(SystemExit) as exc:
            audit.main()
        assert exc.value.code == 2
    elif mode in ("wrong_generation", "bad_signature"):
        assert audit.main() == 2
    else:
        assert audit.main() == 0
        result = json.loads(capsys.readouterr().out)
        assert result["promotion_eligible"] is False
        assert result.get("manifest_verified") is (True if mode == "valid" else None)
        assert result.get("model_generation") == (4 if mode == "valid" else None)
    assert bool(called) == (mode in ("valid", "unsigned"))
