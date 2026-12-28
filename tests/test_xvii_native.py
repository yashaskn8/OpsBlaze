"""Native dependency, archive and numeric contract regressions."""
import math
import re
import tomllib
from datetime import UTC, datetime
from pathlib import Path

import pytest

from backend.agentic_contracts import (
    ALL_ANALYTICAL_AGENT_CONTRACTS,
    AgentExecutionRecord,
)
from backend.collaborative_intelligence import EvidenceGraph, GraphEvidenceBinding
from backend.probes.operational_gateway import _number
from backend.telemetry_intelligence import _openstack_input_files


def test_release_lock_is_provider_free_and_optional_extra_survives():
    root = Path(__file__).resolve().parents[1]
    manifest = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf8"))
    lock = (root / "requirements-runtime.lock").read_text(encoding="utf8")
    names = set(re.findall(r"^([\w.-]+)==", lock, re.MULTILINE))
    assert {"fastapi", "temporalio", "asyncpg", "opentelemetry-sdk"} <= names
    assert not {"openai", "mcp", "codex", "anthropic", "a2a-sdk"} & names
    assert any(s.startswith("openai") for s in manifest["project"]["optional-dependencies"]["ai"])
    assert "--extra ai" not in lock.splitlines()[1]


@pytest.mark.parametrize("bad", [10**400, -10**400, True, math.inf, -math.inf, math.nan])
def test_telemetry_requires_representable_numbers(bad):
    with pytest.raises(ValueError, match="metric"):
        _number({"metric": bad}, "metric", lo=-1e300, hi=None)
    assert _number({"metric": 0}, "metric", lo=0, hi=0) == 0.0


@pytest.mark.parametrize("name", ["anomaly_labels.txt", "other.log"])
def test_archive_rejects_hardlinks_to_files_outside_root(tmp_path, name):
    root = tmp_path / "archive"
    root.mkdir()
    source = tmp_path / "outside"
    source.write_text("private test sentinel")
    if name.endswith("log"):
        (root / "anomaly_labels.txt").write_text("test")
    (root / name).hardlink_to(source)
    with pytest.raises(ValueError, match="links"):
        _openstack_input_files(root)
    assert source.read_text() == "private test sentinel"


@pytest.mark.parametrize("role", sorted(ALL_ANALYTICAL_AGENT_CONTRACTS))
def test_role_lifecycle_is_finite_terminal_and_nonrepeatable(role):
    record = AgentExecutionRecord(role, "investigation", "demo")
    with pytest.raises(ValueError):
        record.mark_terminal("completed")
    record.mark_started()
    for bad in (math.inf, math.nan, -1.0, True, 10**400):
        with pytest.raises(ValueError):
            record.mark_terminal("completed", duration_ms=bad)
        assert record.status == "started" and record.finished_at is None
    record.mark_terminal("cancelled", duration_ms=2.0)
    saved = record.to_dict()
    with pytest.raises(ValueError):
        record.mark_started()
    with pytest.raises(ValueError):
        record.mark_terminal("completed")
    assert record.to_dict() == saved


@pytest.mark.parametrize("reverse", [False, True])
def test_conflicting_source_aliases_cannot_create_independent_evidence(reverse):
    now = datetime(2026, 1, 1, tzinfo=UTC)
    graph = EvidenceGraph(tenant="demo", investigation_id="inv")
    aliases = [
        GraphEvidenceBinding(ref, "one", "svc", "metric", now, source)
        for ref, source in (("a", "upstream"), ("b", "other"), ("c", "upstream"))
    ]
    graph.bind_primary_evidence(aliases[::-1] if reverse else aliases)
    assert not graph.primary_bindings()
    graph.add_node(node_id="triage", kind="agent_finding", source_agent="alert_triage",
                   asset="svc", category="suspicious_observation", data={"citations": ["a", "b"]})
    report = graph.review_assets(cutoff=now, role_statuses={"alert_triage": "completed"},
                                 freshness_status="FRESH")
    item = report["assets"][0]
    assert item["distinct_source_ids"] == [] and item["suspicious_records"] == 0
    assert item["outcome"] == "review_required" and not item["effect_authorized"]


def test_persistence_score_is_prefix_invariant_and_limits_one_outlier():
    from backend.timeseries_intelligence import sustained_stream_scores

    baseline = [0.0] * 64
    pulse = baseline + [1000.0]
    assert max(sustained_stream_scores(pulse)) < 1.5
    shift = baseline + [1000.0] * 16
    before = sustained_stream_scores(shift)
    assert max(before) > 1.5
    assert (before == sustained_stream_scores(shift + [-1e50] * 200)[:len(shift)]).all()
    with pytest.raises(ValueError):
        sustained_stream_scores([True, False])


def test_causal_distances_respect_direction_depth_cycles_and_shortcuts():
    from backend.evaluation.causal_rca_engine import _bounded_distances

    edges = {0: {1, 2}, 1: {2}, 2: {0, 3}, 3: {4}}
    assert _bounded_distances(0, edges, 2) == {1: 1, 2: 1, 3: 2}
    assert _bounded_distances(0, edges, 0) == {}
    assert _bounded_distances(4, edges, 3) == {}
