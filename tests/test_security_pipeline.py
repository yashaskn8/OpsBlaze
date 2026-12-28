from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.evaluation.model_manifest import signing_bytes
from backend.evaluation.security_model import Approval, LinearModel, shadow_score
from backend.security_analytics import HISTORY, WINDOW, analyze, forecast
from backend.security_ingest import DOMAIN, MAX_BYTES, SecurityEvent, canonical, decode
from backend.security_rca import graph_pin, rank

END = datetime(2026, 1, 1, tzinfo=UTC)
GRAPH = [("api", "db"), ("db", "storage")]


def event(i, kind="network", action="flow", **values):
    fields = {"version": 1, "tenant": "t", "source": kind, "event_id": str(i), "kind": kind,
                  "asset": "db", "observed": END - i * WINDOW, "action": action, "outcome": "success"}
    if kind == "network":
        fields.update(peer="storage", bytes_sent=100, connections=10, loss_ratio=0.)
    return SecurityEvent(**(fields | values))


@pytest.mark.parametrize("record", [
    event(1), event(1, "dns", "query"), event(1, "firewall", "deny"),
    event(1, "endpoint", "alert", severity=9), event(1, "identity", "login"),
    event(1, "metric", "degradation"), event(1, "log", "error"), event(1, "trace", "request", peer="api"),
])
def test_domain_signature_and_scope(record):
    key = Ed25519PrivateKey.generate()
    scope = {"tenant": "t", "source": record.source, "assets": ["db"], "kind": record.kind,
                 "public_key": key.public_key().public_bytes_raw()}

    def sign(body):
        return key.sign(DOMAIN + body).hex().encode() + b" " + body

    body = canonical(record)
    line = sign(body)
    assert decode(line, scope, END)["1"][1] == body
    for mismatch in ({"tenant": "other"}, {"assets": []}, {"source": "different"}):
        with pytest.raises(ValueError):
            decode(line, scope | mismatch, END)
    for bad in (line + b" ", line + b"\n" + line, sign(body + b" "), sign(b'{"version":1,' + body[1:]),
                sign(body[:-1] + b',"raw":"private"}'), b"!" * (MAX_BYTES + 1), (line+b"\n")*501):
        with pytest.raises(ValueError):
            decode(bad, scope, END)
    for now in (END - timedelta(hours=1), END + timedelta(days=2)):
        with pytest.raises(ValueError):
            decode(line, scope, now)


@pytest.mark.parametrize("change", [
    {"loss_ratio": float("nan")}, {"loss_ratio": 2}, {"bytes_sent": True}, {"peer": None},
    {"observed": END.replace(tzinfo=None)}, {"action": "login"}, {"severity": 3},
])
def test_invalid_features(change):
    with pytest.raises(ValueError):
        event(1, **change)


def test_shift_forecast_correlation_and_gaps():
    records = [event(i, connections=10 if i > 9 else 30) for i in range(2, HISTORY + 1)]
    records.append(event(1, bytes_sent=999999))
    records.append(event(1, "endpoint", "alert", severity=9))
    result = analyze(records, "t", END)
    network = result["reports"][1]
    assert "bytes_sent" in network["signals"]
    assert network["drift"] == ["connections"]
    assert network["forecast"]["bytes_sent"]["estimate"] == 999999
    assert result["correlations"] == [{"asset": "db", "sources": ["endpoint", "network"]}]
    assert not result["promotion_eligible"]
    assert forecast([1])["state"] == "insufficient_data"
    assert analyze(records[:-2], "t", END)["reports"][0]["signals"] == ["monitoring_gap"]
    assert analyze([], "t", END)["state"] == "insufficient_evidence"
    for invalid in (records + [records[0]], [event(1, tenant="other")], [event(0)]):
        with pytest.raises(ValueError):
            analyze(invalid, "t", END)


def test_healthy_control_and_indeterminate_evidence():
    rows = [event(i) for i in range(1, HISTORY + 1)]
    assert analyze(rows, "t", END)["class_counts"] == {"benign": 1}
    assert analyze(rows[:-1], "t", END)["class_counts"] == {"insufficient_evidence": 1}
    assert analyze([event(1, outcome="unknown")] + rows[1:], "t", END)["class_counts"] == {"unknown": 1}


def test_rca_graph_time_conflicts_and_competing_explanations():
    options = {"tenant": "t", "until": END, "edges": GRAPH, "expected_pin": graph_pin("t", GRAPH)}
    failure = {"outcome": "failure"}
    rows = [event(1, loss_ratio=.15), event(1, "log", "error", **failure),
            event(1, "metric", "degradation", asset="api", **failure),
            event(1, "trace", "request", asset="api", peer="db", **failure)]
    result = rank(rows, **options)
    assert result["state"] == "review"
    assert result["ranked"][0]["hypothesis"] == "network_degradation"
    assert result["ranked"][0]["affected_callers"] == ["api"]
    assert not result["effect_authorized"]
    assert rank(rows[1:3], **options)["state"] == "insufficient_evidence"
    mixed = event(1, "trace", "request", event_id="ok", asset="api", peer="db")
    assert rank(rows + [mixed], **options)["state"] == "insufficient_evidence"
    with pytest.raises(ValueError):
        rank(rows, **(options | {"edges": [("db", "api")]}))
    rows[0] = event(1, loss_ratio=.15, observed=END - timedelta(seconds=1))
    assert not rank([rows[0], rows[-1]], **options)["ranked"][0]["affected_callers"]


def test_signed_shadow_generation_and_revocation():
    signing = Ed25519PrivateKey.generate()
    key = signing.public_key().public_bytes_raw()
    provenance = sha256(b"independent-source-v1").hexdigest()
    artifact = LinearModel(schema_version="security-deviations-v1", coefficients={"failures": 1.},
                           intercept=0., provenance_sha256=provenance).model_dump_json().encode()
    approval = Approval(3, sha256(key).hexdigest(), sha256(b"dataset").hexdigest(),
                        sha256(artifact).hexdigest(), provenance, frozenset())
    payload = {"scope": "READ_ONLY_SHADOW", "schema_version": 1, "generation": 3, "issued_at": 100,
                   "expires_at": 200, "dataset_sha256": approval.dataset_pin, "artifact_sha256": approval.artifact_pin}
    envelope = {"payload": payload, "signature": signing.sign(signing_bytes(payload)).hex()}
    args = {"now": 150, "key": key, "artifact": artifact, "approval": approval, "envelope": envelope}
    assert shadow_score({"failures": 0}, **args) == .5
    assert shadow_score({}, **args) is None
    assert shadow_score({"failures": float("nan")}, **args) is None
    for change in ({"artifact": artifact + b" "}, {"now": 200}, {"key": b"x"*32},
                   {"approval": replace(approval, generation=4)},
                   {"approval": replace(approval, revoked=frozenset({approval.dataset_pin}))}):
        assert shadow_score({"failures": 0}, **(args | change)) is None


def test_independent_shadow_release_rollback_and_quarantine(tmp_path):
    import json

    from backend.evaluation.security_model import Provenance, Release, load_release

    def digest(data):
        return sha256(data).hexdigest()

    authority, publisher = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    pub = publisher.public_key().public_bytes_raw()
    review = authority.public_key().public_bytes_raw()
    (tmp_path / "authority.pub").write_bytes(review)
    (tmp_path / "publisher.pub").write_bytes(pub)
    provenance = Provenance(tenant="t", custodian="lab", status="adjudicated",
                            source_sha256=digest(b"source"), dataset_sha256=digest(b"train"))
    record = provenance.model_dump_json().encode()
    (tmp_path / "provenance.json").write_bytes(record)
    model = LinearModel(schema_version="security-deviations-v1", coefficients={"failures": 1.0},
                        intercept=0., provenance_sha256=digest(record)).model_dump_json().encode()
    (tmp_path / "model.json").write_bytes(model)
    payload = {"scope": "READ_ONLY_SHADOW", "schema_version": 1, "generation": 2, "issued_at": 100,
                   "expires_at": 200, "dataset_sha256": digest(b"train"), "artifact_sha256": digest(model)}
    envelope = {"payload": payload, "signature": publisher.sign(signing_bytes(payload)).hex()}
    (tmp_path / "manifest.json").write_text(json.dumps(envelope))
    release = Release(revision=6, tenant="t", generation=2, publisher_pin=digest(pub),
                      dataset_pin=digest(b"train"), artifact_pin=digest(model),
                      provenance_pin=digest(record), revoked=[], expires_at=175)

    def publish(control):
        body = control.model_dump_json().encode()
        (tmp_path / "release.json").write_bytes(body)
        (tmp_path / "release.sig").write_bytes(authority.sign(b"opsblaze-shadow-release-v1\x00" + body))

    def read(revision=6):
        return load_release(tmp_path, tenant="t", authority_pin=digest(review), revision=revision, now=150)

    publish(release)
    assert shadow_score({"failures": 0}, now=150, **read()) == .5
    assert shadow_score({"failures": 0}, now=175, **read()) is None
    assert read(7) is None
    publish(release.model_copy(update={"revision": 7, "revoked": [provenance.source_sha256]}))
    assert read(7) is None
    publish(release.model_copy(update={"revision": 8, "tenant": "other"}))
    assert read(8) is None
    (tmp_path / "release.sig").write_bytes(b"a" * 64)
    assert read(8) is None


def test_only_independent_review_can_confirm_exact_event():
    from backend.security_review import Confirmation
    key = Ed25519PrivateKey.generate()
    raw = key.public_key().public_bytes_raw()
    row = event(1, "endpoint", "alert", severity=10)
    body = Confirmation(tenant="t", reviewer="analyst", issued=int(END.timestamp())-60,
                        expires=int(END.timestamp())+60,
                        observation_sha256=sha256(canonical(row)).hexdigest()).model_dump_json().encode()
    review = {"key": raw, "pin": sha256(raw).hexdigest(), "body": body,
                  "signature": key.sign(b"opsblaze-confirmed-v1\x00" + body)}
    assert analyze([row], "t", END)["class_counts"] == {"suspicious": 1}
    assert analyze([row], "t", END, review=review)["class_counts"] == {"confirmed": 1}
    with pytest.raises(ValueError):
        analyze([row], "t", END, review=review | {"pin": "0"*64})
    with pytest.raises(ValueError):
        analyze([row.model_copy(update={"severity": 8})], "t", END, review=review)
