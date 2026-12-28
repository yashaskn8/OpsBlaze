"""Close coverage gaps across operational CLI, inventory, review, history, monitoring, and RCA modules."""

from __future__ import annotations

import hashlib
import json
import sys
from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from temporalio.exceptions import ApplicationError

from backend import kubernetes_inventory as k8s
from backend import monitoring_history as mh
from backend import operational_review as op_rev
from backend.evaluation import rcaeval_blind
from backend.workers import monitoring as mon_worker


def test_kubernetes_inventory_branches(tmp_path, monkeypatch, capsys):
    assert k8s.endpoint("https://k8s.local:6443/", "prod-ns") == "https://k8s.local:6443/apis/apps/v1/namespaces/prod-ns/deployments"
    with pytest.raises(ValueError, match="namespace"):
        k8s.endpoint("https://k8s.local", "bad.ns")
    with pytest.raises(ValueError, match="HTTPS API server"):
        k8s.endpoint("http://k8s.local", "prod")

    valid_payload = {
        "kind": "DeploymentList",
        "apiVersion": "apps/v1",
        "metadata": {"resourceVersion": "42", "continue": ""},
        "items": [
            {
                "metadata": {"name": "web", "namespace": "prod", "generation": 2},
                "spec": {"replicas": 3},
                "status": {"availableReplicas": 2, "observedGeneration": 2},
            },
            {
                "metadata": {"name": "api", "namespace": "prod", "generation": 1},
                "spec": {"replicas": 1},
                "status": {"availableReplicas": 1, "observedGeneration": 0},
            },
        ],
    }
    norm = k8s.normalize(valid_payload, "prod")
    states = {d["name"]: d["state"] for d in norm["deployments"]}
    assert states == {"api": "UNKNOWN", "web": "DEGRADED"}

    with pytest.raises(ValueError):
        k8s.normalize({"kind": "PodList"}, "prod")
    with pytest.raises(ValueError, match="oversized"):
        k8s.normalize({**valid_payload, "items": [{}] * (k8s.MAX_ITEMS + 1)}, "prod")
    with pytest.raises(ValueError, match="metadata"):
        k8s.normalize({**valid_payload, "metadata": {"resourceVersion": ""}}, "prod")
    dup = deepcopy(valid_payload)
    dup["items"][1]["metadata"]["name"] = "web"
    with pytest.raises(ValueError, match="namespace mismatch"):
        k8s.normalize(dup, "prod")

    class FakeStreamResponse:
        def __init__(self, chunks, headers=None):
            self._chunks = chunks
            self.headers = headers or {"content-encoding": "identity"}

        def raise_for_status(self):
            return None

        async def aiter_raw(self):
            for c in self._chunks:
                yield c

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    class FakeClient:
        def __init__(self, resp):
            self._resp = resp

        def stream(self, *_args, **_kwargs):
            return self._resp

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **_kw: FakeClient(FakeStreamResponse([json.dumps(valid_payload).encode()])),
    )
    monkeypatch.setenv("OPSBLAZE_KUBERNETES_TOKEN", "k8s-sa-token")
    monkeypatch.setattr(sys, "argv", ["k8s", "--api-server", "https://k8s.local", "--namespace", "prod"])
    k8s.main()
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["complete"] is True

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **_kw: FakeClient(FakeStreamResponse([b"{}"], headers={"content-encoding": "gzip"})),
    )
    with pytest.raises(SystemExit):
        k8s.main()


def test_operational_review_config_validation_branches(tmp_path):
    valid = {
        "source_id": "prom-main",
        "base_url": "https://prom.local:9090",
        "services": {
            "checkout": {
                "errors": {"query": "rate(http_5xx[5m])", "threshold": 0.05, "direction": "above"},
                "loki_errors": {"query": '{app="checkout"}', "threshold": 5, "direction": "above"},
            },
        },
        "loki": {"base_url": "https://loki.local:3100", "tenant_id": "tenant-a"},
        "slos": {
            "checkout": {
                "objective": 0.99,
                "queries": {"5m": "q1", "30m": "q2", "1h": "q3", "6h": "q4"},
            }
        },
    }
    op_rev.validate_config(valid)

    bad_cases = [
        lambda c: c.__setitem__("source_id", "../bad"),
        lambda c: c.__setitem__("base_url", "x" * 2100),
        lambda c: c["loki"].__setitem__("tenant_id", "../bad"),
        lambda c: c.pop("loki"),
        lambda c: c["services"]["checkout"].pop("loki_errors"),
        lambda c: c.__setitem__("services", {}),
        lambda c: c["services"]["checkout"]["errors"].__setitem__("threshold", float("nan")),
        lambda c: c["services"]["checkout"]["errors"].__setitem__("direction", "sideways"),
        lambda c: c["slos"]["checkout"].__setitem__("objective", 1.5),
        lambda c: c["slos"]["checkout"]["queries"].pop("6h"),
    ]
    for fn in bad_cases:
        cfg = deepcopy(valid)
        fn(cfg)
        with pytest.raises(ValueError):
            op_rev.validate_config(cfg)

    oversized = tmp_path / "big.json"
    oversized.write_bytes(b"{" + b" " * (op_rev.MAX_CONFIG_BYTES + 10) + b"}")
    with pytest.raises(ValueError, match="too large"):
        op_rev.read_config(oversized)


@pytest.mark.asyncio
async def test_monitoring_history_fetch_and_cli_branches(tmp_path, monkeypatch, capsys):
    end = 7200
    matrix_payload = {
        "status": "success",
        "data": {
            "resultType": "matrix",
            "result": [{"metric": {}, "values": [[t, "1"] for t in range(end - mh.WINDOW * mh.STEP, end + mh.STEP, mh.STEP)]}],
        },
    }

    class FakeResp:
        def __init__(self, chunks, encoding="identity"):
            self._chunks = chunks
            self.headers = {"content-encoding": encoding}

        def raise_for_status(self):
            return None

        async def aiter_raw(self):
            for c in self._chunks:
                yield c

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    class FakeClient:
        def __init__(self, resp):
            self._resp = resp

        def stream(self, *_a, **_kw):
            return self._resp

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    res = await mh.fetch_history(FakeClient(FakeResp([json.dumps(matrix_payload).encode()])), "http://127.0.0.1:9090/api/v1/query_range", "up", end)
    assert res["state"] == "NO_ANOMALY_DETECTED"

    with pytest.raises(ValueError, match="encoding"):
        await mh.fetch_history(FakeClient(FakeResp([b"{}"], encoding="gzip")), "http://127.0.0.1:9090/api/v1/query_range", "up", end)
    with pytest.raises(ValueError, match="too large"):
        await mh.fetch_history(FakeClient(FakeResp([b"x" * (mh.MAX_BYTES + 5)])), "http://127.0.0.1:9090/api/v1/query_range", "up", end)

    cfg = {
        "source_id": "prom-h",
        "base_url": "https://prom.local:9090",
        "services": {"api": {"errors": {"query": "rate(err[5m])", "threshold": 0.1, "direction": "above"}}},
    }
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

    @asynccontextmanager
    async def fake_session():
        yield SimpleNamespace()

    monkeypatch.setattr("backend.database.get_session_maker", lambda: fake_session)
    monkeypatch.setattr("backend.monitoring_store.check_source", AsyncMock(return_value=None))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **_kw: FakeClient(FakeResp([json.dumps(matrix_payload).encode()])))
    monkeypatch.setattr("backend.monitoring_history.time.time", lambda: end + 5)

    run_res = await mh.run(SimpleNamespace(
        config=str(cfg_path), tenant="t1", service="api", signal="errors",
    ))
    assert run_res["scope"] == "READ_ONLY_HISTORICAL_ANOMALY"
    assert run_res["promotion_eligible"] is False


def test_monitoring_history_cli_main(tmp_path, monkeypatch):
    end = 7200
    matrix_payload = {
        "status": "success",
        "data": {
            "resultType": "matrix",
            "result": [{"metric": {}, "values": [[t, "1"] for t in range(end - mh.WINDOW * mh.STEP, end + mh.STEP, mh.STEP)]}],
        },
    }

    class FakeResp:
        def __init__(self):
            self.headers = {"content-encoding": "identity"}

        def raise_for_status(self):
            return None

        async def aiter_raw(self):
            yield json.dumps(matrix_payload).encode()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    class FakeClient:
        def stream(self, *_a, **_kw):
            return FakeResp()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    cfg = {
        "source_id": "prom-h",
        "base_url": "https://prom.local:9090",
        "services": {"api": {"errors": {"query": "rate(err[5m])", "threshold": 0.1, "direction": "above"}}},
    }
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

    @asynccontextmanager
    async def fake_session():
        yield SimpleNamespace()

    monkeypatch.setattr("backend.database.get_session_maker", lambda: fake_session)
    monkeypatch.setattr("backend.monitoring_store.check_source", AsyncMock(return_value=None))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **_kw: FakeClient())
    monkeypatch.setattr("backend.monitoring_history.time.time", lambda: end + 5)
    out_file = tmp_path / "hist.json"
    monkeypatch.setenv("OPSBLAZE_PROMETHEUS_TOKEN", "prom-tok")
    monkeypatch.setattr(sys, "argv", [
        "monitoring_history", "--config", str(cfg_path), "--tenant", "t1",
        "--service", "api", "--signal", "errors", "--output", str(out_file),
    ])
    mh.main()
    written = json.loads(out_file.read_text(encoding="utf-8"))
    assert written["scope"] == "READ_ONLY_HISTORICAL_ANOMALY"
    assert written["promotion_eligible"] is False


def test_rcaeval_blind_cli_main_and_edge_cases(tmp_path, monkeypatch):
    tasks_dir = tmp_path / "tasks"
    case_dir = tasks_dir / "cases" / "case-001"
    case_dir.mkdir(parents=True)
    # Continuous 1s timestamps across window [95..103], fault at t=100 on db
    rows = ["time,frontend_cpu,db_cpu"]
    for t in range(95, 104):
        rows.append(f"{t},10.0,{10.0 if t < 100 else 95.0}")
    (case_dir / "metrics.csv").write_text("\n".join(rows), encoding="utf-8")
    (case_dir / "traces.csv").write_text(
        "time,traceID,spanID,parentSpanID,serviceName\n"
        "100000,tr1,s1,,frontend\n"
        "100001,tr1,s2,s1,db\n",
        encoding="utf-8",
    )
    (case_dir / "task.json").write_text(
        json.dumps({
            "schema_version": 1,
            "case_id": "case-001",
            "inject_time": 100,
            "standard_window": {"start": 95, "end": 103},
            "candidate_indicators": ["frontend_cpu", "db_cpu"],
            "dataset": "synth",
            "files": {"metrics": "metrics.csv", "traces": "traces.csv"},
        }),
        encoding="utf-8",
    )
    manifest_bytes = json.dumps({
        "schema_version": 1,
        "dataset": "synth",
        "case_ids": ["case-001"],
        "n_cases": 1,
    }).encode("utf-8")
    (tasks_dir / "manifest.json").write_bytes(manifest_bytes)
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()

    out_jsonl = tmp_path / "preds.jsonl"
    monkeypatch.setattr(sys, "argv", [
        "rcaeval_blind",
        "--tasks", str(tasks_dir),
        "--manifest-sha256", manifest_sha,
        "--output", str(out_jsonl),
        "--strategy", "dependency_sustained_shift",
        "--window", "5", "--horizon", "3", "--persistence", "2",
        "--threshold", "3.0", "--relative-floor", "0.25", "--floor", "2.0",
    ])
    rcaeval_blind.main()
    pred = json.loads(out_jsonl.read_text(encoding="utf-8").splitlines()[0])
    assert pred["ranks"][0] == "db_cpu"


@pytest.mark.asyncio
async def test_monitoring_worker_activity_validation_paths(monkeypatch):
    cfg = {
        "source_id": "prom-w",
        "base_url": "http://127.0.0.1:9090",
        "services": {"api": {"errors": {"query": "up", "threshold": 1.0, "direction": "below"}}},
    }
    act = mon_worker.MonitoringActivities(cfg, "tenant-w", AsyncMock())
    monkeypatch.setattr(mon_worker.activity, "info", lambda: SimpleNamespace(workflow_id="monitoring-wrong"))
    with pytest.raises(ApplicationError, match="invalid"):
        await act.collect_monitoring_review({
            "run_id": "run-1",
            "tenant": "tenant-w",
            "source": "prom-w",
            "config_sha256": act.pin,
        })

    monkeypatch.setattr(mon_worker.activity, "info", lambda: SimpleNamespace(workflow_id="monitoring-run-1"))
    with pytest.raises(ApplicationError, match="invalid"):
        await act.collect_monitoring_review({
            "run_id": "run-1",
            "tenant": "wrong-tenant",
            "source": "prom-w",
            "config_sha256": act.pin,
        })
