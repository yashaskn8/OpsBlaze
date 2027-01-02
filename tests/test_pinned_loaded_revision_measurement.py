"""Actual observed loaded revision vs registered identity, not a caller mismatch hint."""
from contextlib import closing
from datetime import UTC,datetime
import sqlite3

import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record
from backend.investigator.local_measurements import classify_pinned_local_measurement

NOW=datetime(2026,12,1,13,tzinfo=UTC)


def observed_revision(is_current):
    with closing(sqlite3.connect(":memory:")) as c:
        c.execute("CREATE TABLE loaded (revision TEXT NOT NULL)")
        c.execute("INSERT INTO loaded VALUES (?)",("release-A" if is_current else "release-B",))
        return c.execute("SELECT revision FROM loaded").fetchone()[0]


def config(*,current=False,edits=None,source="ops.config",version="registry-v1"):
    observed=observed_revision(current)
    payload={"config_measurement_available":True,"configuration_measurement_scope":"registered_loaded_revision",
        "expected_loaded_revision":"release-A","observed_loaded_revision":observed,
        "config_mismatch":observed!="release-A"}
    if edits: payload.update(edits)
    return build_evidence_record(source_kind="deployment_config_change",source_id=source,
            target_service="runtime",target_version=version,payload=payload,evidence_id="loaded",
            observed_at=NOW,ingested_at=NOW)


def health():
    return build_evidence_record(source_kind="service_health",source_id="liveness",target_service="runtime",
            payload={"healthy":True,"status_code":200},evidence_id="health",observed_at=NOW,ingested_at=NOW)


def test_actual_loaded_revision_match_and_mismatch_through_analyzer():
    for current in (True,False):
        r=config(current=current)
        proof=classify_pinned_local_measurement(r)
        assert proof.status==("NEGATIVE" if current else "POSITIVE")
        assert proof.fault_class=="configuration_mismatch"
        out=analyze_operational_evidence([r,health()],now=NOW)
        assert not out.recommendations
        if current:
            assert not out.root_causes
        else:
            assert [(x["service"],x["fault_class"]) for x in out.root_causes]==[("runtime","configuration_mismatch")]
            assert out.evidence_summary["root_set_complete"] is False


@pytest.mark.parametrize("edits",[
    {"config_measurement_available":False},{"config_measurement_available":1},
    {"configuration_measurement_scope":"other"}, {"expected_loaded_revision":""},
    {"observed_loaded_revision":"non ascii ü"},{"observed_loaded_revision":"x"*65},
    {"expected_loaded_revision":"release-B"}, {"config_mismatch":False},
    {"config_mismatch":1},{"change_detected":True},{"changed_at":"2026-12-01T12:00:00Z"},
])
def test_missing_or_contradictory_pinned_revision_withholds_not_legacy_fallback(edits):
    r=config(edits=edits)
    assert classify_pinned_local_measurement(r).status=="INVALID"
    assert not analyze_operational_evidence([r,health()],now=NOW).root_causes


def test_unregistered_source_or_missing_registry_revision_not_pinned_measurement():
    assert classify_pinned_local_measurement(config(source="unregistered")).status=="INVALID"
    assert classify_pinned_local_measurement(config(version=None)).status=="INVALID"


def test_legacy_unscoped_config_shape_is_unchanged():
    old=build_evidence_record(source_kind="deployment_config_change",source_id="ops.config",
              target_service="runtime",payload={"config_mismatch":True},
              observed_at=NOW,ingested_at=NOW)
    assert classify_pinned_local_measurement(old) is None
