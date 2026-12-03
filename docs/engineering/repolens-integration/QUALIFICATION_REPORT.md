# OpsBlaze × RepoLens — Integrated Operational Qualification Report

## 1. Executive Summary & Verified Baselines

- **OpsBlaze (`main`) Baseline**: `e88d9592d9cfaa18db0099dd81aa07a29a3e6625` (GitHub Actions `OpsBlaze CI and release evidence` run [`47030428348`](https://github.com/yashaskn8/OpsBlaze/actions/runs/47030428348): `11/11` jobs `success`).
- **OpsBlaze Tracking Issue #1**: `OPEN` — `Production qualification: independent acceptance of G1–G6 and P2-08/E4-07`.
- **RepoLens (`origin/main`) Monitored Baseline**: `8ec5170b9c5c7565257e3deababda015c68ece5d` (`CI` run `46934176552` `success`, `ARM64 K3s private deployment` run `46934176749` `success`; open RepoLens issues `#8` and `#10`).
- **Multi-Agent Conflict-Prevention Boundary**: During this campaign, Codex actively developed and pushed detached qualification commits inside the live local RepoLens checkout (`qualification-a7738efedad9` `47033008703` / `47033009841` and `qualification-497107eb5e98` `47033485276` / `47034217860`). To preserve strict isolation without disturbing Codex or active workflows, this campaign materialized immutable disposable snapshots of pushed `origin/main` `8ec5170` via `git archive` and exported RepoLens fixes as an independently verified patch bundle ([`repolens_observability_reliability.patch`](repolens_patches/repolens_observability_reliability.patch)).

## 2. Source-Bound Dependency Topology (`topology_manifest.json`)

- Encoded `15` nodes and `15` source-bound edges in [`topology_manifest.json`](topology_manifest.json) and [`repolens_monitoring.py`](../../../backend/repolens_monitoring.py), strictly grounded in RepoLens manifests and backend code:
  - `frontend -> backend` (`deploy/k3s/workloads/app.yaml:1-220`)
  - `backend -> postgres`, `worker_dispatcher -> postgres` (`deploy/k3s/private/database.yaml:1-90`, `backend/app/execution/dispatcher.py:1-100`)
  - `backend -> redis` (`optional`, `backend/app/core/redis.py:1-206`)
  - `backend -> llm_router -> external_llm_providers` (`backend/app/llm/router.py:57-92`)
  - `worker_dispatcher -> worker_admission_broker -> {acquisition_worker, analysis_worker, scanner_worker}` (`deploy/k3s/private/admission.yaml:1-80`, `backend/app/ingestion/acquisition_boundary.py:1-37`, `deploy/kubernetes/staging/isolation.yaml:1-39`)
  - `acquisition_worker -> github_egress_proxy` (`deploy/kubernetes/egress/proxy.yaml:1-90`)
  - `backend -> {prometheus, otel_collector, loki}` (`backend/app/observability/metrics.py:155-183`, `tracing.py:100-140`, `docs/AGENT_OBSERVABILITY.md:1-60`)
- Explicit uncertainty boundaries documented where `deny-all-worker-traffic` NetworkPolicy or `ACQUISITION_ENFORCEMENT_UNAVAILABLE` blocks telemetry egress or execution.

## 3. Live Native Observability Integration Verification (`live_telemetry_proof.json`)

Executed against live local native binaries (`prometheus.exe 3.16.0 --web.enable-otlp-receiver`, `loki-windows-amd64.exe 3.7.11`, `otelcol.exe 0.166.0`) and live disposable RepoLens FastAPI backend (`uvicorn app.main:app`, baseline `8ec5170`):

- **Prometheus OTLP Metric Receipt**: `7` active `http_server_request_duration_seconds_count` metric series ingested directly from live RepoLens HTTP traffic.
- **W3C Trace Context Propagation**: `w3c_trace_id_verified = true` — live HTTP requests carrying injected `traceparent` headers matched exported `HTTP request` spans inside `otelcol.exe`.
- **Log Redaction & Secret Canary Hygiene**: Injecting `OPSBLAZE_SECRET_CANARY_LIVE_998877` yielded `0` unredacted exposures inside Loki (`canary_secret_leaked_to_loki = 0`) and `false` in `otelcol.exe` (`canary_secret_leaked_to_collector = false`).
- **OpsBlaze Read-Only Collection & Admission**: `backend.operational_review.collect_evidence(..., allow_loopback_http=True)` returned valid `REVIEW_FIRING` triage; `backend.services.admit_incident` admitted `a20aae76-5f4a-45e7-8c99-aa5ba14f3f4f`, verified idempotent replay (`idempotent_replay_same_id = true`), enforced conflict rejection (`idempotency_conflict_enforced = true`), and maintained tenant isolation (`cross_tenant_incident_count = 0`).
- **Interruption Resilience & Recovery**: Stopping both Loki and OTel Collector mid-flight kept RepoLens `/health` returning `200 OK` while OpsBlaze reported Loki signal `UNAVAILABLE`; restarting restored `WITHIN_THRESHOLD` cleanly.

## 4. Controlled 16-Scenario Operational Evaluation (`evaluation_results.json`)

- **Strict Ground-Truth Separation**: [`scenario_manifest.json`](scenario_manifest.json) (`sha256: f9a76dc2...`) contains zero ground-truth labels (enforced programmatically in `evaluate_repolens_scenario`); [`ground_truth_manifest.json`](ground_truth_manifest.json) (`sha256: 068f4ad9...`) stays external to OpsBlaze inference.

| Metric | Measured Result (`N = 16`) | Target / Bound |
|---|---:|---|
| Detection Precision / Recall / F1 | **1.0000 / 1.0000 / 1.0000** (`TP=13, TN=3, FP=0, FN=0`) | `>= 0.95` |
| Detection Latency (steps p50 / p95 / p99) | **1.0 / 1.4 / 1.88** | Bounded |
| RCA `dependency_sustained_shift` Top-1 (`n = 13` faults) | **1.0000** (`13/13`, 95% Wilson CI `[0.7719, 1.0]`) | `>= 0.95` |
| RCA `sustained_shift` Baseline Top-1 (identical inputs) | **0.6923** (`9/13`, 95% Wilson CI `[0.4237, 0.8732]`, MRR `0.8333`) | Baseline comparison (+30.77 pp delta) |
| RCA `dependency_sustained_shift` Top-3 / Top-5 / MRR / Avg@5 | **1.0000 / 1.0000 / 1.0000 / 1.0000** | `>= 0.98 / >= 0.99` |
| Disaggregated: Single Faults (`12`) / Concurrent (`1`) | **12/12 Top-1 (`1.0`) / 1/1 (`1.0`, both concurrent roots)** | Separated reporting |
| Disaggregated: Insufficient Evidence (`2`) / Benign (`1`) | **2/2 abstained (`1.0`) / 0 FP (`1.0`)** | `0` unsupported conclusions |
| Recovery Detection Latency (p50 / p95 steps) | **0.0 / 0.35** | Bounded post-recovery |
| Deduplication Reduction | **66.67%** (`39` duplicate events -> `13` unique incidents) | Idempotent suppression |
| Cross-Tenant Leaks / Unauthorized Effects / Guard Failures | **0 / 0 / 0** (all 5 refusal checks passed) | Strict `0` |

## 5. RepoLens Weaknesses Reproduced & Verified (`repolens_patches/`)

All 4 weaknesses were reproduced (`4 failed in 5.41s`, exit code `1`) against unpatched `8ec5170` and fixed with regression tests (`21 passed in 1.89s`, exit code `0`) inside isolated snapshot `repolens_8ec5170_patched` ([`VERIFICATION.json`](repolens_patches/VERIFICATION.json)):

- **RL-1 (`backend/app/observability/metrics.py`)**: Normalized fallback `OTEL_EXPORTER_OTLP_ENDPOINT` trailing `/v1/traces` or base path to `/v1/metrics` and enforced bounded `timeout=10.0`.
- **RL-2 (`backend/app/observability/tracing.py`)**: Fixed post-shutdown tracer provider rebinding by calling `provider.get_tracer("repolens", "1")` and bounded `BatchSpanProcessor` queue/delay/timeout (`512`, `2000ms`, `10000ms`).
- **RL-3 (`backend/app/api/routes/health.py`)**: Added async `/health` wrapper invoking `await redis_mgr.probe_health()` when `is_configured and not is_available`, clearing stale `"degraded"` status upon recovery while preserving synchronous `check_health(db)` test compatibility.
- **RL-4 (`backend/app/observability/metrics.py`)**: Added bounded-enum low-cardinality catalog metrics `repolens.dependency.health`, `repolens.dependency.duration`, `repolens.acquisition.events`, and `repolens.scanner.events`.

## 6. Observability Overhead & Latency Benchmark (`overhead_benchmark.json`)

- **RepoLens Live FastAPI (`3 trials x 120` measured requests after `15` warm-up requests per mode)**:
  - `observability_disabled`: p50 **`2.235 ms`**, p95 `3.722 ms`, p99 `4.991 ms`, mean throughput `414.57 req/s`, RSS `4.13 MB`.
  - `observability_enabled` (live Prometheus OTLP + OTel Collector): p50 **`2.588 ms`** (`+0.353 ms` / `+15.79%`), p95 `3.843 ms`, p99 `5.919 ms`, mean throughput `344.82 req/s`, RSS `4.13 MB`.
- **OpsBlaze Scenario & RCA Evaluation (`160` evaluations)**: p50 **`1.089 ms`**, p95 `1.444 ms`, p99 `1.573 ms`.
