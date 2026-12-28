"""Local learning and analytics validation: in-memory evidence, no deployment."""
from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend import security_analytics as analytics
from backend import verified_learning as learning
from backend.evaluation.security_model import FEATURES, load_release
from backend.security_ingest import SecurityEventV2

END = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
TENANT = "genesis-lab"


def _record(i, kind, action, **fields):
    return SecurityEventV2(**({
        "version": 2, "tenant": TENANT, "source": kind, "event_id": f"event-{i}",
        "asset": "asset", "kind": kind, "observed": END - timedelta(seconds=20),
        "action": action, "outcome": "success",
    } | fields))


@pytest.mark.parametrize(("rows", "signals", "category"), [
    ([_record(i, "dns", "nxdomain") for i in range(10)], {"abnormal_traffic_volume"}, "operational_failure"),
    ([_record(1, "dns", "query", bytes_sent=10_000_000)], {"dns_amplification_signal"}, "suspicious_observation"),
    ([_record(1, "dns", "tunnel_signal")], {"dns_tunnel_signal"}, "suspicious_observation"),
    ([_record(1, "metric", "saturation", cpu_ratio=.9)], {"resource_saturation"}, "operational_failure"),
    ([_record(1, "log", "error", outcome="failure")], {"service_degradation"}, "operational_failure"),
])
def test_dns_and_service_signals_remain_observations_not_confirmed_incidents(rows, signals, category):
    (report,) = analytics.analyze(rows, TENANT, END)["reports"]
    assert set(report["signals"]) == signals
    assert report["category"] == category
    assert report["classification"] != "confirmed"
    assert "reviewed_event" not in report


@pytest.mark.parametrize("until", [END.replace(tzinfo=None), END + timedelta(seconds=1)])
def test_analytics_rejects_non_complete_calendar_grid(until):
    with pytest.raises(ValueError, match="aligned UTC end"):
        analytics.analyze([_record(1, "metric", "recovery")], TENANT, until)


@pytest.mark.asyncio
async def test_cli_committed_window_and_invalid_shadow_release_fallback(monkeypatch, capsys, tmp_path):
    # The storage seam is replaced by a bounded local adapter; real analysis
    # and graph validation run, including the complete-window cutoff.
    from backend.security_rca import graph_pin

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return END + timedelta(seconds=91)

    class Session:
        closed = False

        async def close(self, *, timeout):
            assert timeout == 3
            self.closed = True

    session = Session()
    async def connect():
        return session

    async def rows(conn, tenant, lower, upper, *, limit):
        assert conn is session and tenant == TENANT
        assert upper == END and lower == END - analytics.HISTORY * analytics.WINDOW
        assert limit == 10000
        return [_record(1, "metric", "recovery")]

    graph = tmp_path / "graph.json"
    edges = [("asset", "db")]
    graph.write_text(json.dumps(edges))
    monkeypatch.setattr(analytics, "datetime", Clock)
    monkeypatch.setattr(analytics, "connect", connect)
    monkeypatch.setattr(analytics, "read_events", rows)
    monkeypatch.setattr("sys.argv", ["analysis", TENANT, "--graph", str(graph), "--graph-pin", graph_pin(TENANT, edges)])
    # Missing trust pin must not lead to selection of an unverified model.
    monkeypatch.setenv("OPSBLAZE_SHADOW_DIRECTORY", str(tmp_path))
    monkeypatch.delenv("OPSBLAZE_SHADOW_AUTHORITY_PIN", raising=False)
    await analytics.main()
    assert session.closed
    result = json.loads(capsys.readouterr().out)
    assert result["tenant"] == TENANT and result["until"] == END.isoformat()
    assert result["shadow_scores"] == 0 and not result["promotion_eligible"]
    assert result["rca"]["effect_authorized"] is False


def _sample(prefix, i):
    name = f"{prefix}-{i}"
    label = i % 2
    return learning.AdjudicatedOutcomeSample(
        name, TENANT, dict.fromkeys(FEATURES, 2.0 if label else -2.0),
        label, "independent-lab", True, False, hashlib.sha256(name.encode()).hexdigest(),
    )


def test_learning_incomplete_feature_schema_cannot_be_signed_as_complete():
    rows = [_sample("train", i) for i in range(12)]
    incomplete = rows[0].features.copy()
    incomplete.pop(FEATURES[0])
    rows[0] = replace(rows[0], features=incomplete)
    with pytest.raises(ValueError, match="schema mismatch"):
        learning.validate_training_corpus(rows, tenant=TENANT, protected_holdout_ids=set())


def test_shadow_publication_reload_rejects_corruption_before_returning_success(tmp_path, monkeypatch):
    training = [_sample("train", i) for i in range(12)]
    validation = [_sample("validation", i) for i in range(12)]
    digests = [learning.validate_training_corpus(rows, tenant=TENANT, protected_holdout_ids=set())[1]
               for rows in (training, validation)]
    authority, publisher, reviewer = (Ed25519PrivateKey.generate() for _ in range(3))
    actual_publish = learning.publish_signed_release

    def failed_storage(*args, **kwargs):
        release = actual_publish(*args, **kwargs)
        # A fault in the local staging directory after real signing and writing:
        # no use of a remote store or authority credential.
        (tmp_path / "release.sig").write_bytes(b"0" * 64)
        return release

    monkeypatch.setattr(learning, "publish_signed_release", failed_storage)
    with pytest.raises(learning.LearningGovernanceError, match="signed_release_reload_failed"):
        learning.train_and_publish_verified_model(
            directory=tmp_path, tenant=TENANT, revision=1, generation=1,
            train_samples=training, val_samples=validation, protected_holdout_ids=set(),
            authority_key=authority, publisher_key=publisher, custodian="local-lab", now=100,
            adjudicator_pin=reviewer.public_key(),
            adjudication_signature=reviewer.sign(learning.adjudication_statement(*digests)),
        )
    pin = hashlib.sha256(authority.public_key().public_bytes_raw()).hexdigest()
    assert load_release(tmp_path, tenant=TENANT, authority_pin=pin, revision=1, now=101) is None
