# OpsBlaze Runtime Integration and Benchmark Attribution Audit

Preserved qualified candidate: `9bb67ce35a5f4618aab1b3dec6577e82df8dd281` (evidence unchanged).
Raw integrated measurements: `OPSBLAZE_RUNTIME_INTEGRATION_EVIDENCE.json`.
Scope: local native PostgreSQL 16.16 + Temporal CLI 1.10.1 (Server 1.32.2), disposable loopback services. Not external G2/G4 certification.

## 1. Reachability finding

Before this change, `backend/workflows/activities.py::inspect_incident_read_only()` only called `backend.investigator.baseline.inspect`. `causal_engine.py`, `evidence_model.py` and `read_only_collectors.py` were reachable only from qualification scripts. This was a real integration gap.

## 2. Integrated call path (after)

```
HTTP POST /v1/incidents -> services.admit_incident (incident + outbox, one transaction)
 -> workers.dispatcher.deliver_intent -> Temporal IncidentWorkflow (history unchanged)
 -> select_incident_route -> routing.decision.select_route
      SimulatorTarget present      -> existing simulator route (unchanged)
      registered operational target -> RUNBOOK, target_kind="operational",
                                       selected_strategy="CAUSAL_OPERATIONAL"
 -> inspect_incident_read_only
      target_kind == "operational" -> investigator.runtime_causal.inspect_operational_incident
          -> probes.operational_gateway.invoke_operational_probe (allowlist, sequential step,
             durable budget, capability expiry, rate limit, advisory lock, redaction, SHA-256 Evidence,
             ProbeCall; I/O outside write transactions; idempotent replay on (incident_id, step_no))
          -> probes.read_only_collectors
          -> memory.lessons.retrieve_active_lessons (existing consent/eligibility controls)
          -> investigator.causal_engine.analyze_operational_evidence (on hash-verified DB rows)
          -> HypothesisStep + ContextManifest + LineageEdge + DecisionAssessment
      otherwise -> investigator.baseline.inspect (simulator fallback, unchanged)
 -> always "ABSTAINED" -> NEEDS_REVIEW (no IncidentPlan, no EffectReceipt)
 -> HTTP GET /v1/incidents/{id}/investigation -> workbench.read_investigation
    (hypotheses, supporting/counter evidence, `recommendations` with auto_execute=false)
```

Target URLs come only from the server-owned registry (`OPSBLAZE_OPERATIONAL_TARGETS_FILE`, tenant-scoped, loopback HTTP in development, HTTPS otherwise, no credentials). They are never accepted from requests or models. No migration added (head `0062_route_risk_band_width`).

## 3. Benchmark attribution

| Result | Producer | Evidence |
|---|---|---|
| RCAEval Top-1 88.24% (300/340, CI 0.8438-0.9124), Top-3 97.94% (333/340, CI 0.9581-0.9900) | **Pre-existing `backend.evaluation.rcaeval_blind.rank_case`** (`sustained_shift`, `dependency_sustained_shift`). **Not** `causal_engine`. | `OPSBLAZE_INTELLIGENCE_EVALUATION.json` |
| Per dataset (frozen holdout) | same ranker | re1-ss 94.4/99.2, re1-tt 78.4/96.8, re2-ss 93.3/97.8 (Top-1/Top-3 %) |
| Development split | same ranker | re1-ob 92.8/95.2 (n=125, used for Platt/isotonic fit) |
| 36-case multimodal ablation, frozen holdout (n=12) | `causal_engine` standalone | FIXED_RUNBOOK 0.5833, ADAPTIVE_NO_MEMORY 0.6667, ADAPTIVE_WITH_MEMORY 1.0000 (Wilson CI for 12 cases is wide: 0.7575-1.0) |
| 9/9 disposable live drills, 0 false confirmations | `causal_engine` standalone | same file |
| Integrated normal-runtime results (below) | `inspect_incident_read_only -> runtime_causal -> causal_engine` | `OPSBLAZE_RUNTIME_INTEGRATION_EVIDENCE.json` |

Provenance and boundaries: RCAEval is MIT-licensed public data; manifest digests are recorded in the freeze manifest. Policy was frozen on `re1-ob` before the holdouts (re1-ss, re1-tt, re2-ss). Calibrators were fitted on `re1-ob` only. Held-out ECE (raw -> Platt/isotonic): re1-ss 0.295 -> 0.033/0.039, re1-tt 0.196 -> 0.090/0.120, re2-ss 0.274 -> 0.076/0.032. Calibration is only partly good: re1-tt remains miscalibrated (ECE about 0.09-0.12). The causal engine's ordinal scores stay labelled `UNCALIBRATED`. The RCAEval ranker and the causal engine do not share a score, so RCAEval calibration does not transfer to the causal engine.

## 4. Integrated qualification (HTTP -> PG16 -> Temporal -> Workbench)

7/7 scenarios passed, all `NEEDS_REVIEW`, 0 plans, 0 effects, cross-tenant 404:

| Scenario | Result | Probes |
|---|---|---|
| dependency outage | `dependency_unavailable` on payments | 2 |
| PG16 lock contention | `database_contention` on postgres | 3 |
| config drift (consented memory retrieved) | `configuration_mismatch` | 3 |
| resource saturation | `resource_pressure` | 3 |
| healthy | early stop, `TARGET_ALREADY_HEALTHY` | 1 |
| stale telemetry | safe abstain, `STALE_EVIDENCE`, no recommendations | 1 |
| config drift after consent revoked | `NO_MEMORY`, 0 lessons | 3 |

Also verified: simulator target still reaches `VERIFIED` through approval; worker killed and restarted, incident completes, re-running the investigation adds 0 ProbeCall rows.

Matched comparison, 30 cases per arm, same workload, `max_probe_calls_per_incident=3`, separate tenants per arm:

| Metric | CAUSAL_OPERATIONAL | FIXED_RUNBOOK |
|---|---|---|
| Correct | 30/30 (1.0000) | 25/30 (0.8333) |
| Abstain/healthy accuracy | 1.0 | 1.0 |
| Total / mean probes | 65 / 2.167 | 90 / 3.0 |
| Latency P50 / P95 (ms) | 725.3 / 1079.4 | 1369.7 / 1460.5 |
| Citation validity | 1.0 | 1.0 |
| Unauthorized effects | 0 | 0 |

Caveats: the 30 cases are 6 scenario types repeated 5 times against deterministic mock services, so this measures integration and probe efficiency, not generalization. The fixed runbook order (`health, logs, resources, config, dependencies, postgres`) under a 3-probe budget cannot reach later probes. Part of the gap is that budget limit. A fixed runbook with a larger budget was not measured. Latency includes real probe I/O and PG16 round trips.

Test fixes made during integration: degraded 5xx health responses now keep the server-reported `observed_at` (clamped to not exceed collection time) so stale telemetry is detected without a duplicate request.

## 5. Static and regression gates (local)

`lint-imports` 6 kept / 0 broken; `codegraph cycles` none; `ruff` (F,W,B023,ISC004), `bandit -ll`, migrations (62), secrets, qualification-evidence consistency (0 contradictions): pass. Backend regression: 181 passed. Frontend: 59/59 contract tests, depcruise clean.

## 6. Unchanged blockers

Enterprise G1-G6 remain `BLOCKED`. P2-08 manual accessibility remains `MANUAL PENDING`. External effects remain disabled. RCAEval and causal results are developer-controlled, not third-party certified.

## 7. Candidate and CI

Candidate code SHA: `3c91d2880b0e139c380414d3a45295f92b364d01` (on `main`, parent `74632db`).

- Main CI `OpsBlaze CI and release evidence`: run 48041120140, conclusion `success`. https://github.com/yashaskn8/OpsBlaze/actions/runs/48041120140
- `Native G3 G4 qualification evidence`: run 48041119972, conclusion `success`. https://github.com/yashaskn8/OpsBlaze/actions/runs/48041119972

Both runs were against the candidate SHA above. This report commit adds only documentation.
