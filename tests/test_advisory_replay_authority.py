"""An offline study must never publish an authorized role output as read-only."""
from types import SimpleNamespace

import pytest

from scripts import replay_owned_advisory_roles as study


def _manifest():
    cutoff = "2026-01-01T00:00:00+00:00"
    return {"schema": "opsblaze-role-advisory-v1", "cases": [{
        "case_id": "local-control", "package": "example-lib", "version": "1.0",
        "cutoff": cutoff, "artifact_sha256": "a" * 64,
        "advisory": {"advisory_id": "local-control", "source_feed": "osv", "ecosystem": "pypi",
                     "package": "example-lib", "affected_versions": ["1.0"], "severity_score": 1.0,
                     "published_at": cutoff, "source_digest": "b" * 64},
    }]}


@pytest.mark.parametrize("index,wrong", [(0, True), (1, True), (2, True), (3, True), (0, None), (1, 0)])
def test_replay_refuses_non_false_authority_in_either_role_or_envelope(monkeypatch, index, wrong):
    flags = [False] * 4
    flags[index] = wrong
    monkeypatch.setattr(study, "assess_threat_intelligence", lambda **kw: (
        {"effect_authorized": flags[0], "matched_threats": []},
        SimpleNamespace(effect_authorized=flags[2], execution_status="completed")))
    monkeypatch.setattr(study, "analyze_exposure_posture", lambda **kw: (
        {"effect_authorized": flags[1], "findings": []},
        SimpleNamespace(effect_authorized=flags[3], execution_status="completed")))
    with pytest.raises(RuntimeError, match="read-only authority"):
        study.replay(_manifest(), arm="candidate")


def test_real_read_only_roles_still_replay():
    [row] = study.replay(_manifest(), arm="candidate")
    assert row["role01"] == row["role07"] == "affected"
    assert row["effect_authorized"] is False
