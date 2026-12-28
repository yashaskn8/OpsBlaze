"""TITAN OMEGA XIX: Genuine critical-branch qualification for telemetry_intelligence and operational_gateway."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from backend.models import Evidence, Incident, ProbeCall, ProbeCapability
from backend.probes.gateway import ProbeDenied
from backend.probes.operational_gateway import (
    OPS_KIND,
    OPS_SOURCE_VERSION,
    _build_excerpt,
    _collect_operational_payload,
    _number,
    _source_time,
    invoke_operational_probe,
    project_runtime_source_location,
    recover_abandoned_reservations,
)
from backend.probes.operational_targets import OperationalTargetConfig, RuntimeDiagnosticsSource, RuntimeSourceLocation
from backend.schemas import IncidentCreate
from backend.services import admit_incident
from backend.telemetry_intelligence import (
    DrainStyleParser,
    SpellStyleParser,
    _bounded_log_lines,
    _openstack_input_files,
    binary_confusion_metrics,
    classify_observation_state,
    evaluate_log_parsers_on_ground_truth,
    parse_raw_openstack_sessions,
    run_bgl_precision_recovery,
    run_hadoop_generalization,
    run_openstack_sequence_recovery,
    sanitize_log_line,
    select_threshold_on_val,
)


def test_observation_states_all_six_and_strict_clock_validation():
    assert classify_observation_state(
        source_id="s", entity_id="e", raw_value=1.0, source_enrolled_and_reporting=False,
        observed_ts=10.0, expected_ts=10.0,
    ).state == "MISSING_SOURCE"
    assert classify_observation_state(
        source_id="s", entity_id="e", raw_value="  ", source_enrolled_and_reporting=True,
        observed_ts=10.0, expected_ts=10.0,
    ).state == "MISSING_OBSERVATION"
    assert classify_observation_state(
        source_id="s", entity_id="e", raw_value=True, source_enrolled_and_reporting=True,
        observed_ts=10.0, expected_ts=10.0,
    ).state == "INVALID_OBSERVATION"
    assert classify_observation_state(
        source_id="s", entity_id="e", raw_value="not-a-num", source_enrolled_and_reporting=True,
        observed_ts=10.0, expected_ts=10.0,
    ).state == "INVALID_OBSERVATION"
    assert classify_observation_state(
        source_id="s", entity_id="e", raw_value=float("nan"), source_enrolled_and_reporting=True,
        observed_ts=10.0, expected_ts=10.0,
    ).state == "INVALID_OBSERVATION"
    assert classify_observation_state(
        source_id="s", entity_id="e", raw_value=5.0, source_enrolled_and_reporting=True,
        observed_ts=None, expected_ts=10.0,
    ).state == "INVALID_OBSERVATION"
    assert classify_observation_state(
        source_id="s", entity_id="e", raw_value=5.0, source_enrolled_and_reporting=True,
        observed_ts=400.0, expected_ts=10.0, max_delay_seconds=60.0,
    ).state == "DELAYED_OBSERVATION"
    assert classify_observation_state(
        source_id="s", entity_id="e", raw_value=0, source_enrolled_and_reporting=True,
        observed_ts=12.0, expected_ts=10.0,
    ).state == "OBSERVED_ZERO"
    assert classify_observation_state(
        source_id="s", entity_id="e", raw_value=42.5, source_enrolled_and_reporting=True,
        observed_ts=12.0, expected_ts=10.0,
    ).state == "HEALTHY_OBSERVED"

    with pytest.raises(ValueError, match="max_delay_seconds"):
        classify_observation_state(
            source_id="s", entity_id="e", raw_value=1.0, source_enrolled_and_reporting=True,
            observed_ts=1.0, expected_ts=1.0, max_delay_seconds=-1.0,
        )
    with pytest.raises(TypeError, match="boolean"):
        classify_observation_state(
            source_id="s", entity_id="e", raw_value=1.0, source_enrolled_and_reporting=1,  # type: ignore[arg-type]
            observed_ts=1.0, expected_ts=1.0,
        )


def test_log_parsers_sanitization_and_metrics_helpers():
    redacted = sanitize_log_line(
        "2026-12-28T12:00:00Z ERROR password=supersecret req-abcdef12-3456 10.0.0.1:8080 /var/log/app.log 999"
    )
    assert "supersecret" not in redacted
    assert "<REDACTED_CRED>" in redacted and "<TS>" in redacted and "<IP>" in redacted and "<PATH>" in redacted

    drain = DrainStyleParser()
    spell = SpellStyleParser()
    assert drain.parse("   ") == ""
    assert spell.parse("   ") == ""
    lines = [
        "INFO Starting worker 101 on 10.0.0.1",
        "INFO Starting worker 102 on 10.0.0.2",
        "INFO Starting worker 103 on 10.0.0.3",
        "INFO Starting worker 104 on 10.0.0.4",
        "ERROR Kernel panic at 0xdeadbeef",
    ]
    ids = ["E1", "E1", "E1", "E1", "E2"]
    bench = evaluate_log_parsers_on_ground_truth(lines, ids)
    assert bench["lines"] == 5
    assert bench["parsers"]["drain_style"]["rare_event_preservation_rate"] == 1.0
    assert evaluate_log_parsers_on_ground_truth([], []) == {"lines": 0, "parsers": {}}

    cm_undef = binary_confusion_metrics([0, 0], [0, 0])
    assert "precision" in cm_undef["undefined_metrics"] and "recall" in cm_undef["undefined_metrics"]
    cm_full = binary_confusion_metrics([0, 1, 0, 1], [0, 1, 0, 0], [0.1, 0.9, 0.2, 0.4])
    assert cm_full["pr_auc"] == 1.0
    assert select_threshold_on_val([0, 1, 0, 1], [0.1, 0.8, 0.3, 0.9], min_recall=0.9, max_fpr=0.1) >= 0.8
    assert select_threshold_on_val([0, 1], [0.5, 0.5]) == 0.5


def test_bgl_hadoop_and_openstack_pipelines_on_small_synthetic_corpora(tmp_path):
    # BGL synthetic pipeline (dev/val/heldout, zero label-derived keys)
    def _bgl_row(anom: bool, idx: int) -> dict:
        return {
            "lines": 20,
            "levels": {"FATAL": 4 if anom else 0, "ERROR": 3 if anom else 0, "INFO": 13 if anom else 20},
            "components": {"KERNEL": 10 if anom else 0, "APP": 10 if anom else 20},
            "subsystems": {"RAS": 5 if anom else 0, "CIOD": 0},
            "distinct_templates": 4 if anom else 1,
            "distinct_nodes_capped": 2,
            "top_templates": {("RAS fatal machine check " if anom else "APP heartbeat ok ") + str(idx % 2): 10},
            "label_is_anomaly": anom,
        }

    bgl_dev = [_bgl_row(i % 2 == 0, i) for i in range(44)]
    bgl_val = [_bgl_row(i % 2 == 0, i) for i in range(20)]
    bgl_test = [_bgl_row(i % 2 == 0, i) for i in range(20)]
    bgl_out = run_bgl_precision_recovery(bgl_dev, bgl_val, bgl_test)
    assert bgl_out["zero_label_leakage_verified"] is True
    assert bgl_out["selected_heldout_metrics"]["f1"] >= 0.95

    # Hadoop synthetic pipeline
    def _had_row(anom: bool) -> dict:
        return {
            "total_lines": 50, "container_count": 3, "distinct_templates": 6 if anom else 2,
            "levels": {"ERROR": 8 if anom else 0, "WARN": 4 if anom else 1, "INFO": 38 if anom else 49},
            "top_templates": {"disk read failure" if anom else "task completed": 10},
            "sample_warnings_errors": ["ERROR disk timeout"] if anom else [],
            "label_is_anomaly": anom,
        }

    had_out = run_hadoop_generalization(
        [_had_row(i % 2 == 0) for i in range(24)],
        [_had_row(i % 2 == 0) for i in range(12)],
        [_had_row(i % 2 == 0) for i in range(12)],
    )
    assert had_out["zero_fault_label_leakage_verified"] is True
    assert had_out["selected_heldout_metrics"]["f1"] >= 0.95

    # OpenStack archival parser + sequence recovery on tiny valid corpus
    abn_id = "11111111-1111-1111-1111-111111111111"
    (tmp_path / "anomaly_labels.txt").write_text(abn_id + "\n", encoding="utf-8")
    norm_lines = []
    for i in range(12):
        iid = f"00000000-0000-0000-0000-{i:012d}"
        norm_lines.append(f"2026-01-01 00:00:01.000 INFO [instance: {iid}] Claim successful Took 0.50 seconds")
        norm_lines.append(f"2026-01-01 00:00:02.000 INFO [instance: {iid}] VM started successfully")
    (tmp_path / "openstack_normal.log").write_text("\n".join(norm_lines), encoding="utf-8")
    (tmp_path / "openstack_abnormal.log").write_text(
        f"2026-01-01 00:01:01.000 ERROR [instance: {abn_id}] Disk attach failed Took 90.0 seconds\n",
        encoding="utf-8",
    )
    normals, abnormals = parse_raw_openstack_sessions(tmp_path)
    assert len(normals) == 12 and len(abnormals) == 1
    os_res = run_openstack_sequence_recovery(normals, abnormals)
    assert len(os_res["models_compared"]) == 5

    # Guardrails: oversized line & missing label manifest rejected
    big_log = tmp_path / "big.log"
    big_log.write_text("x" * 70000, encoding="utf-8")
    with pytest.raises(ValueError, match="line exceeds"):
        list(_bounded_log_lines(big_log))
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    with pytest.raises(ValueError, match="VM-label manifest"):
        _openstack_input_files(empty_dir)


@pytest.mark.asyncio
async def test_operational_gateway_collectors_excerpt_and_abandoned_recovery(sessions_fixture, monkeypatch):
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    assert _number({"v": 0.5}, "v", lo=0.0, hi=1.0) == 0.5
    assert _number({}, "v", lo=0.0, hi=1.0) is None
    for bad in (True, float("nan"), -1.0, 2.0, 10**400):
        with pytest.raises(ValueError):
            _number({"v": bad}, "v", lo=0.0, hi=1.0)

    # _source_time handles absent and invalid timestamp
    ts_ok, err_ok = _source_time({}, now)
    assert ts_ok == now and err_ok is None
    _, err_bad = _source_time({"observed_at": "not-iso"}, now)
    assert err_bad is not None

    # _build_excerpt drops optional runtime source_location before truncating
    big_body = {
        "kind": OPS_KIND["ops.runtime"], "service": "api", "process_running": True,
        "source_location": {"repository": "org/repo", "commit": "a" * 40, "path": "x/" * 150 + "a.py", "line": 1, "function": "f"},
    }
    exc, ok = _build_excerpt(
        big_body, catalog_id="ops.runtime", target_id="t", revision="r1",
        observed=now, collected=now, max_bytes=256,
    )
    assert ok is True and "source_location" not in exc
    exc_tr, ok_tr = _build_excerpt(
        {"kind": "application_logs", "pad": "z" * 400}, catalog_id="ops.logs", target_id="t", revision="r1",
        observed=now, collected=now, max_bytes=120,
    )
    assert ok_tr is False and "TRUNCATED" in exc_tr

    # project_runtime_source_location rejects tampered SHA-256 and projects valid receipt
    loc = RuntimeSourceLocation(repository="yashaskn8/OpsBlaze", commit="a" * 40, path="backend/api.py", line=10, function="health")
    cfg = OperationalTargetConfig(
        tenant_id="t1", target_id="checkout", service_archetype="service", revision="rev1",
        services=("api",), health_endpoints={}, dependencies=(),
        runtime_diagnostics=RuntimeDiagnosticsSource(
            endpoint="http://127.0.0.1:9999/rt", service="api", database_engine=None, source_location=loc,
        ),
        config_endpoint="http://127.0.0.1:9999/cfg",
        resources_endpoint="http://127.0.0.1:9999/res",
        logs_endpoint="http://127.0.0.1:9999/logs",
    )
    monkeypatch.setattr("backend.probes.operational_gateway.get_operational_target", lambda t, tid: cfg if (t, tid) == ("t1", "checkout") else None)
    rt_exc, _ = _build_excerpt(
        {"kind": OPS_KIND["ops.runtime"], "service": "api", "process_running": True,
         "source_location": {"repository": loc.repository, "commit": loc.commit, "path": loc.path, "line": loc.line, "function": loc.function}},
        catalog_id="ops.runtime", target_id="checkout", revision="rev1",
        observed=now, collected=now, max_bytes=512,
    )
    ev = Evidence(
        id=uuid4(), tenant_id="t1", incident_id=uuid4(), target_id="checkout",
        source="ops.runtime", source_version=OPS_SOURCE_VERSION, target_version=None,
        observed_at=now, expires_at=now + timedelta(days=1),
        sha256=hashlib.sha256(rt_exc.encode("utf-8")).hexdigest(),
        redacted_excerpt=rt_exc, classification="INTERNAL", validity="VALID",
    )
    proj = project_runtime_source_location(ev)
    assert proj is not None and proj["status"] == "RUNTIME_LOCATION_ONLY"
    ev.sha256 = "0" * 64
    assert project_runtime_source_location(ev) is None

    # Collector dispatch: dependencies, config, resources, logs, runtime (with mocked HTTP fetch)
    dep_p, dep_v, _ = await _collect_operational_payload(sessions_fixture, "ops.dependencies", cfg, now, 1000)
    assert dep_v == "VALID" and dep_p["kind"] == "service_dependencies"

    monkeypatch.setattr(
        "backend.probes.operational_gateway._fetch_object",
        AsyncMock(return_value=({"service": "api", "change_detected": True, "config_mismatch": False, "change_type": "rollout"}, "")),
    )
    cfg_p, cfg_v, _ = await _collect_operational_payload(sessions_fixture, "ops.config", cfg, now, 1000)
    assert cfg_v == "VALID" and cfg_p["changed"] is True

    monkeypatch.setattr(
        "backend.probes.operational_gateway._fetch_object",
        AsyncMock(return_value=({"service": "api", "cpu_utilization": 0.92, "queue_depth": 60}, "")),
    )
    res_p, res_v, _ = await _collect_operational_payload(sessions_fixture, "ops.resources", cfg, now, 1000)
    assert res_v == "VALID" and res_p["sat"] is True

    monkeypatch.setattr(
        "backend.probes.operational_gateway._fetch_object",
        AsyncMock(return_value=({"service": "api", "entries": [{"level": "ERROR", "category": "timeout"}]}, "")),
    )
    log_p, log_v, _ = await _collect_operational_payload(sessions_fixture, "ops.logs", cfg, now, 1000)
    assert log_v == "VALID" and log_p["errors"] == 1

    # Unauthorized service fails closed
    monkeypatch.setattr(
        "backend.probes.operational_gateway._fetch_object",
        AsyncMock(return_value=({"service": "evil"}, "")),
    )
    bad_p, bad_v, _ = await _collect_operational_payload(sessions_fixture, "ops.resources", cfg, now, 1000)
    assert bad_v == "INVALID" and bad_p["why"] == "SERVICE_NOT_AUTHORIZED"

    # Full invoke_operational_probe + recover_abandoned_reservations lifecycle
    with pytest.raises(ProbeDenied, match="allowlisted"):
        await invoke_operational_probe(sessions_fixture, "t1", uuid4(), 1, "ops.shell", cfg)
    async with sessions_fixture() as s:
        inc = await admit_incident(s, "t1", "idem-opg-xix-1", IncidentCreate(target_id="checkout"))
    res_ok = await invoke_operational_probe(sessions_fixture, "t1", inc.id, 1, "ops.dependencies", cfg)
    assert res_ok.outcome == "OK" and res_ok.evidence_id is not None
    # Replay step 1 verifies stored SHA-256 digest and returns identical evidence_id
    res_rep = await invoke_operational_probe(sessions_fixture, "t1", inc.id, 1, "ops.dependencies", cfg)
    assert res_rep.evidence_id == res_ok.evidence_id

    # Abandoned RESERVED probe past lease expires cleanly into UNAVAILABLE without re-running
    async with sessions_fixture() as s, s.begin():
        row_inc = await s.get(Incident, inc.id)
        row_inc.probe_used = 2
        old_stamp = datetime.now(UTC) - timedelta(seconds=30)
        s.add(ProbeCall(
            id=uuid4(), incident_id=inc.id, step_no=2, catalog_id="ops.dependencies",
            outcome="RESERVED", evidence_id=None, created_at=old_stamp,
        ))
        s.add(ProbeCapability(
            id=uuid4(), tenant_id="t1", incident_id=inc.id, catalog_id="ops.config",
            catalog_version="ops-catalog-v1", version=1, max_calls=2, used_calls=0,
            max_response_bytes=512, timeout_ms=1000, expires_at=old_stamp,
        ))
    n_rec = await recover_abandoned_reservations(sessions_fixture, "t1", inc.id, now=datetime.now(UTC), wait=False)
    assert n_rec == 1
    assert json.loads(res_ok.excerpt)["kind"] == "service_dependencies"
