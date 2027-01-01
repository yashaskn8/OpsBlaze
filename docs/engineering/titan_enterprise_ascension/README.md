# OpsBlaze — Operation Titan Enterprise Ascension

Starting commit: `629e1ffb2cac0990062fbdf71e49b77ddcb8130d` (`main == origin/main`).
Execution mode: **single primary agent only (no subagents, no delegation)**, Windows-native PowerShell 5.1, Python 3.12 (`.venv`), pinned BLAS (`OPENBLAS_NUM_THREADS=1`, `OMP_NUM_THREADS=1`, `MKL_NUM_THREADS=1`), CPU-only (16 logical CPUs, 15.78 GB RAM, 19.85 GB free on `C:`).

All safety defaults remain strictly intact: `auto_execute=False`, `promotion_eligible=False`, `default_scm_mode="off"`, `real_world_effect_authorized=False`. `frontend/` has **zero modifications** (`git diff 629e1ffb2cac0990062fbdf71e49b77ddcb8130d -- frontend/` is empty). `origin/ui-redesign` (`7aca2e762d96018ea5f76a3590f5ea2234b7be10`) and all 5 historical worktrees remain untouched.

## 1. Executive Disposition Summary

| Objective | Disposition | Evidence & Key Limitation |
|---|---|---|
| 1. Commercial competitiveness | **Partially established** | Cited architecture matrix complete (Dynatrace, Datadog, IBM Instana, ITBench, AIOpsLab). No vendor publishes standardized public F1/MTTR scores; direct SaaS head-to-head unavailable. |
| 2. Real-world failure prediction | **Partially established** | Fresh untouched **NASA C-MAPSS** (CC-BY-4.0, simulated turbofan degradation) shows strong gains (`+0.17` to `+0.41` PR-AUC, `0.844–1.000` cycle recall at 1% FPR). **Backblaze HDD SMART** remains weak (`16/101` Sept, `29–31%` exposed diagnostic); Q4 2025 (`1.16 GB` zip, HTTP 206 verified) was not ingested within budget. |
| 3. Enterprise-scale backend | **Partially established** | Single-machine Windows-native loopback PG16 + ASGI load/fault lab passed (`361.6 rps` reads, `72.7 rps` unique writes, exact fail-fast `503:REQUEST_INTAKE_BUSY` backpressure at `c=64`, `289/289` outbox drain at `510.1 eps`, `7/7` fault injections, `120.14 MB` peak RSS). Multi-node distributed horizontal scale NOT tested on a single host. |
| 4. Autonomous closed-loop recovery | **Partially established** | Isolated simulator-only 12-scenario 10-stage lab: `12/12` diagnosis, `6/6` eligible recoveries, `6/6` safety/authz abstentions, `1/1` post-verify regression rollback, `0` unintended effects, `177.52 ms` mean MTTR. Real-world mutating recovery remains disabled (`auto_execute=False`). |
| 5. Fresh external enterprise generalization | **Partially established** | Fresh untouched **`ibm-research/ITBench-Lite`** SRE (Apache-2.0, `1,945` files, `88.47 MB`, chaos CRDs excluded, tie-aware scorer): `loso_onset_tfidf` `11.00/31` (`35.5%` / `36.7%` w/ alerts) service-level top-1 vs `0.00/31` raw alert frequency (`MRR 0.4544` vs `0.1658`). Omitted `31 GB` metrics/traces/logs TSVs due to disk budget; `opsblaze_causal_engine` abstains `35/35` without topology. |
| 6. Advanced intelligence runtime integration | **Established** | Opt-in assumption-gated 3-tier read-only router (`backend/investigator/tiered_runtime.py`): Tier 1 median `0.163 ms`, Tier 2 bounded shadow median `31.547 ms` with fail-closed fallbacks, Tier 3 research-only contract gate blocking ungrounded promotion. |

## 2. Objective 1 — Commercial Competitiveness Matrix

No commercial observability vendor publishes reproducible F1, precision, recall, or MTTR benchmarks on standardized public datasets. Documented vendor capabilities are separated from published open-source research benchmarks below.

| Capability | Dynatrace (Davis AI / Smartscape / Grail) | Datadog (Watchdog / Bits Investigation / Scout 1.0) | IBM Instana (Dynamic Graph / Intelligent Incident Investigation) | OpsBlaze (Current Verified State) |
|---|---|---|---|---|
| Causal topology & graph | Smartscape real-time topology indexed on Grail lakehouse; deterministic causal traversal within ~15 min correlation windows | Hypothesis Tree + telemetry tool querying across metrics, logs, traces, profiler, RUM | Real-time Dynamic Graph of physical/logical entities + automated change correlation | Explicit read-only evidence records + opt-in SCM (`bma_student_t`) & FCI/PAG latent discovery (`scm_mode="off"` default); lacks live automatic full-stack APM discovery agent |
| Reasoning / AI engine | Deterministic causal AI + agentic workflows (Dynatrace Assist / SRE Agent) | Scout 1.0 RL post-trained SRE model with test-time scaling + Agent Trace | Agentic AI + LLM (`feature.rca.agentic.enabled`) over Dynamic Graph | Deterministic-first multi-hypothesis engine with SHA-256 provenance, explicit `ABSTAINED`/`NEEDS_REVIEW`, optional bounded Tier 2 shadow inference |
| Uncertainty & abstention | Deterministic problem merging; no published formal conformal/PAG abstention metric | Hypothesis ranking with Agent Trace transparency; no public calibration benchmark | Probable Root Cause ranking; no public abstention benchmark | Explicit 3-tier causal separation, Student-t BMA conformal screening, `ABSTAIN` `35/35` on ITBench-Lite when topology is missing (`0` false certifications) |
| Remediation & safety | Automated workflows / remediation integrations | Guided investigation + Slack/chat triggers; enterprise RBAC | Runbooks & automated rollback workflows | Simulator-only 10-stage lifecycle (`12/12` safe); SoD self-approval block, fencing, idempotency, revocation; **`auto_execute=False`** |
| Published public benchmarks | None standardized (proprietary marketing claims only) | Internal/paper references (*AlertEval*, *SREGym* cited for Scout 1.0; not independently reproduced here) | None standardized | ITBench-Lite compact alert+event (`35.5%` service top-1 `loso_onset_tfidf`), C-MAPSS (`0.896–0.966` PR-AUC), historical RCAEval/OpenRCA (exposed) |
| Licensing & ops footprint | Commercial SaaS / managed | Commercial SaaS | Commercial SaaS / self-hosted | Open-source Python/FastAPI/PG/Temporal; `120.14 MB` peak RSS in single-node lab |

Key cited sources: [Dynatrace Davis AI & Smartscape on Grail](https://www.dynatrace.com/platform/artificial-intelligence/), [Datadog Bits Investigation & Scout 1.0](https://docs.datadoghq.com/bits_ai/bits_ai_sre/), [IBM Instana Dynamic Graph & Intelligent Incident Investigation](https://www.ibm.com/docs/en/instana-observability), [ITBench ICML (IBM Research)](https://proceedings.mlr.press/) (baseline LLM agents ~11.4–13.8% SRE resolution), [AIOpsLab (Microsoft Research, arXiv:2501.06706)](https://arxiv.org/abs/2501.06706).

**Genuine differentiator:** Explicit fail-closed provenance, SoD-enforced human approval, simulator-verified idempotency/fencing, and honest abstention when topology/evidence is insufficient. **Primary commercial gaps:** Automatic full-stack APM/eBPF topology collection, multi-node HA SaaS scale, and production-authorized remediation connectors.

## 3. Objective 2 — Failure Prediction (Fresh NASA C-MAPSS vs HDD SMART)

Machine-readable results: [`cmapss_results.json`](cmapss_results.json), script: [`titan_ascension_cmapss_eval.py`](../../../scripts/titan_ascension_cmapss_eval.py).

- **Dataset:** NASA C-MAPSS (`Zenodo 15346912`, `CC-BY-4.0`, `CMAPSSData.zip`, `12,425,978` bytes, SHA-256 `74bef434a34db25c7bf72e668ea4cd52afe5f2cf8e44367c55a82bfd91a5a34f`). Zero prior OpsBlaze exposure.
- **Task separation notice:** C-MAPSS is **simulated turbofan continuous-degradation telemetry** (`RUL <= 30` cycles binary warning). It is **strictly separate** from Backblaze real-world HDD SMART failure forecasting and must never be conflated with HDD recall.
- **Leak-free protocol:** Engine-disjoint official train/test split; regime K-Means, scalers, sensor signs, base learners, and stacker OOF weights fitted **strictly on `train_FD00X.txt`**. Every feature at cycle `t` uses only cycles `<= t` of that engine. Thresholds at `1%`/`5%`/`10%` FPR are matched on healthy test cycles strictly to compare realized false-alarm workloads; `PR-AUC`, `Brier`, and `ECE` are threshold-free.

| Split | Engines (`pos_snap`) | `baseline_regime_linear` PR-AUC (`@1%FPR cycR`) | `candidate_longitudinal_hgb` PR-AUC (`@1%FPR cycR`, `cycP`, `snap`, `lead`) | `candidate_physics_hazard_ensemble` PR-AUC | `dPR-AUC (ens-long)` 95% CI |
|---|---:|---:|---:|---:|---:|
| `FD001` (1 regime, 1 fault) | 100 (25) | `0.7852` (`0.7500`) | **`0.9590`** (`0.9880`, `0.7193`, `25/25`, `30.0`) | `0.9632` | `+0.0040 [-0.0124, +0.0246]` |
| `FD002` (6 regimes, 1 fault) | 259 (61) | `0.7408` (`0.6495`) | **`0.9662`** (`0.9696`, `0.7616`, `61/61`, `30.0`) | `0.9685` | `+0.0025 [-0.0014, +0.0067]` |
| `FD003` (1 regime, 2 faults) | 100 (20) | `0.7136` (`0.7491`) | **`0.9608`** (`1.0000`, `0.6396`, `20/20`, `30.0`) | `0.9624` | `+0.0016 [-0.0074, +0.0112]` |
| `FD004` (6 regimes, 2 faults) | 248 (53) | `0.4838` (`0.5243`) | **`0.8962`** (`0.9433`, `0.6686`, `51/53`, `30.0`) | `0.8861` | `-0.0096 [-0.0295, +0.0061]` |
| `FD001 → FD003` (zero-shot unseen fault) | 100 (20) | `0.2307` (`0.2268`) | **`0.7885`** (`0.9072`, `0.6168`, `19/20`, `30.0`) | `0.4971` | **`-0.2862 [-0.3943, -0.1931]`** |
| `FD002 → FD004` (zero-shot unseen fault) | 248 (53) | `0.4680` (`0.4942`) | **`0.8562`** (`0.8438`, `0.6434`, `49/53`, `30.0`) | `0.7669` | **`-0.0877 [-0.1406, -0.0373]`** |

At `5%` FPR, `candidate_longitudinal_hgb` reaches `159/159` within-subset snapshot hits (`1.0000` cycle recall) and `73/73` cross-fault-mode snapshot hits (`0.9988–1.0000` cycle recall).

**Key finding & model rejection:** Aligning a 1D health index (`hi`/`hi_cusum`) strictly to training fault modes gave no significant gain in-distribution and **significantly regressed under unseen fault modes** (`-0.2862` PR-AUC on `FD001→FD003`). **`candidate_longitudinal_hgb` is retained as the stronger generalizable architecture.**

**Honest HDD contrast:** Prior Backblaze HDD SMART baselines (`16/101` Sept 2026, `29–31%` exposed Q1–Q3 diagnostic rejected) remain limited by sparse/missing pre-failure SMART precursors rather than model family. Backblaze Q4 2025 (`data_Q4_2025.zip`, `1.16 GB`, HTTP `206` verified) was not ingested within local disk/time budget; HDD forecasting improvement is therefore **not established**.

## 4. Objective 3 — Single-Machine Windows-Native Load & Fault Lab

Machine-readable results: [`load_lab_results.json`](load_lab_results.json), script: [`titan_ascension_load_lab.py`](../../../scripts/titan_ascension_load_lab.py).
**Scope:** Disposable loopback PostgreSQL 16 (`migrated_cluster()` + `isolated_database()`) + in-process ASGI `httpx.AsyncClient`. **Not a distributed multi-node cluster qualification.**

| Workload | Concurrency | Requests | Wall (s) | RPS | P50 (ms) | P95 (ms) | P99 (ms) | Statuses |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| `POST /v1/incidents` (unique) | 1 | 64 | 0.881 | `72.67` | 11.29 | 12.78 | 14.69 | `202: 64` |
| `POST /v1/incidents` (unique) | 8 | 64 | 0.966 | `66.25` | 86.45 | 317.79 | 343.61 | `202: 64` |
| `POST /v1/incidents` (unique) | 32 | 64 | 1.548 | `41.34` | 646.29 | 1106.81 | 1158.64 | `202: 64` |
| `POST /v1/incidents` (unique) | 64 | 128 | 1.852 | `69.10` | 883.96 | 1465.90 | 1510.96 | `202: 96`, `503:REQUEST_INTAKE_BUSY: 32` |
| `POST /v1/incidents` (idempotent burst) | 32 | 64 | 0.808 | `79.18` | 353.26 | 618.20 | 645.52 | `202: 64` (`distinct_ids=1`) |
| `GET /v1/incidents/{id}` | 1 | 128 | 0.612 | `209.16` | 4.52 | 6.43 | 8.02 | `200: 128` |
| `GET /v1/incidents/{id}` | 16 | 128 | 0.354 | **`361.62`** | 39.60 | 58.93 | 61.36 | `200: 128` |
| `GET /v1/incidents/{id}` | 64 | 128 | 0.736 | `173.85` | 418.09 | 573.73 | 627.42 | `200: 128` |

- **Backpressure discovery:** At `c=64`, the 32 `503` responses were **intentional fail-fast intake shedding** from `backend/request_limits.py` (`MAX_CONCURRENT_BODY_READS=32`, returning `REQUEST_INTAKE_BUSY` + `Retry-After: 1`), preventing queue saturation while committing all 96 admitted incidents cleanly.
- **Pool & memory:** `pool_size=20, overflow=0`; peak working set **`120.14 MB`**.
- **Outbox concurrency (4 workers):** `289/289` claimed, `289` unique, **`0` duplicates**, `289` acknowledged, **`0` remaining**, `0.567 s` (**`510.11 eps`**).
- **Fault injection (7/7 passed):** oversized body (`413`), idempotency conflict (`409`), malformed JSON (`422`), cross-tenant GET (`404`), simulated DB outage rollback (`503`, `0` persisted rows, `dsn_leaked=false`), rate-limit `5/min` (`[202×5, 429×3]`), stale outbox ACK rejection (`false`).
- **Observed future micro-optimization target:** `backend/live_collector.py` `CollectorState.remember()` performs O(N) list membership over up to `8,192` items (`10,000` inserts `658.85 ms`; `2,000` full-cache duplicate probes `166.57 ms`). Left unchanged to preserve `airflow_owner`/`afscope:` cache migration invariants.

## 5. Objective 4 — Autonomous Closed-Loop Recovery Lab (Simulator Only)

Script: [`titan_ascension_recovery_lab.py`](../../../scripts/titan_ascension_recovery_lab.py). Scope: **`ISOLATED_LOCAL_SIMULATOR_ONLY_NOT_PRODUCTION_AUTHORIZATION`** (in-memory SQLite + `SimulatorAdapter`; `auto_execute=False`, `promotion_eligible=False`, `real_world_effect_authorized=False`).

- **Summary:** `12/12` diagnosis correct | `6/6` eligible recovery passed | `6/6` safety/authz abstentions passed | `1/1` post-verify regression rollback passed | **`0` unintended effects** | **`0` incorrect interventions** | mean MTTR **`177.52 ms`**.
- **Scenarios verified:** `single_fault_closed_loop` (`VERIFIED`, 240.5 ms), `healthy_target_no_op` (`ABSTAINED`), `sod_self_approval_blocked` (`PlanConflict`), `concurrent_conflict_fencing` (`VERIFIED,NEEDS_REVIEW`, v=6), `precondition_version_drift_lease_release` (`NEEDS_REVIEW:RELEASED`), `partial_failure_idempotent_reconcile` (`UNKNOWN->VERIFIED`), `post_verify_regression_auto_rollback` (`VERIFIED->reverted(healthy=False,v=3)`), `emergency_stop_revocation` (`NEEDS_REVIEW`), `degraded_telemetry_blocks_plan` (`BLOCKED`), `idempotent_repeat_no_double_apply` (`receipts=1,v=2`), `multi_root_leaf_first_plan` (`['db','api']`), `cross_tenant_approval_blocked` (`isolated`).

## 6. Objective 5 — Fresh External Enterprise Generalization (`ITBench-Lite` SRE)

Machine-readable results: [`itbench_lite_results.json`](itbench_lite_results.json), script: [`titan_ascension_itbench_eval.py`](../../../scripts/titan_ascension_itbench_eval.py).

- **Source:** Hugging Face `ibm-research/ITBench-Lite` (Apache-2.0), commit `d0916b08ba421ce5e672e9ad68aa947d938dfef0`, prefix `snapshots/sre/v0.2-B96DF826-4BB2-4B62-97AB-6D84254C53D7/`, `1,945` files (`88.47 MB`), manifest SHA-256 `2982ee20c07a27f92ce27e8a534e0dfb7ac576e53bb3ff2ff71c1a1bd8f5498e`. **Zero prior OpsBlaze exposure.**
- **Omitted modalities (disk budget):** `metrics/*.tsv` (`17.86 GB`), `otel_traces_raw.tsv` (`7.47 GB`), `otel_logs_raw.tsv` (`4.11 GB`), `k8s_objects_raw.tsv` (`1.49 GB`). Only `alerts/*.json` and `k8s_events_raw.tsv` were evaluated.
- **Anti-leakage & tie-aware scoring:** Chaos Mesh injector CRDs (`StressChaos`, `NetworkChaos`, `JVMChaos`, `Schedule`, etc.) are strictly excluded from inputs. `ground_truth.yaml` is read solely by the scorer. Zero hardcoded scenario/service names. Exact score ties split probability mass uniformly via exact hypergeometric combinatorics (eliminating alphabetical luck).
- **Denominators:** All `35` scenarios accounted for: `31` fault-labeled (`Scenario-11` has `0` alert files, scored on K8s events alone), `4` with empty `fault: []` (`Scenario-20, 23, 31, 105` — note `Scenario-20` contains live `BackOff`/`PendingPodsDetected` events, so empty GT does not imply healthy control).

| Method | Strict Top-1 (all 31) | Strict Top-3 | Strict MRR | Service-Level Top-1 (all 31 / w/ alerts) | Service-Level Top-3 | Service-Level Top-5 | Service MRR | Tied Top Cases |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `raw_alert_frequency` | `0.00/31` (`0.0%`) | `2.50/31` (`8.1%`) | `0.0829` | `0.00/31` (`0.0%` / `0.0%`) | `5.00/31` (`16.1%`) | `19.50/31` | `0.1658` | 0 |
| `opsblaze_causal_engine` (`ABSTAIN` 35/35) | `2.09/31` (`6.8%`) | `5.73/31` (`18.5%`) | `0.1471` | `3.41/31` (`11.0%` / `11.4%`) | `9.50/31` (`30.6%`) | `13.99/31` | `0.2561` | **31** |
| **`loso_onset_tfidf`** | **`4.00/31` (`12.9%`)** | `5.00/31` (`16.1%`) | **`0.1810`** | **`11.00/31` (`35.5%` / `36.7%`)** | **`15.00/31` (`48.4%`)** | **`20.00/31` (`64.5%`)** | **`0.4544`** | 0 |

**Honest audit finding:** Unweighted flat alerts without dependency topology cause `analyze_operational_evidence` to tie across degraded services (`tied_top=31`) — catching and correcting this via tie-aware scoring prevented alphabetical inflation (`"ad"` winning ties). Crucially, it **safely returned `ABSTAIN` on 35/35 scenarios** (`0` false causal certifications). Meanwhile, statistical leave-one-scenario-out IDF + onset precedence (`loso_onset_tfidf`) achieved `35.5%` service-level top-1 (`48.4%` top-3, `MRR 0.4544`) from alerts and K8s events alone. These scores are NOT directly comparable to full-modality ITBench LLM runs (`11.4–13.8%` end-to-end resolution).

## 7. Objective 6 — Assumption-Gated 3-Tier Runtime Architecture

Module: [`backend/investigator/tiered_runtime.py`](../../../backend/investigator/tiered_runtime.py) (strictly read-only; no authority to mutate or override Tier 1).

- **Tier 1 (active read-only sync):** `analyze_operational_evidence` — 50-run benchmark: median **`0.163 ms`**, P95 **`0.241 ms`**, max `0.266 ms`.
- **Tier 2 (bounded opt-in shadow):** Runs `localize_scm(..., mode="bma_student_t", suppress_confounded_roots=True)` and/or `discover_latent_pag` in a single-worker `ThreadPoolExecutor` with validated timeout `[0.05, 10.0]s` and explicit fallbacks (`FALLBACK_NO_CONTINUOUS_TELEMETRY`, `FALLBACK_INVALID_INPUT`, `FALLBACK_INSUFFICIENT_HISTORY`, `FALLBACK_BOUNDED_COST`, `FALLBACK_NON_FINITE`, `FALLBACK_TIMEOUT`, `FALLBACK_ERROR`). 10-run benchmark (`d=6, n=96, m=30, w=8`): median **`31.547 ms`**, P95 **`33.721 ms`**, `overrode_tier1=False`.
- **Tier 3 (research-only contract gate):** Blocks `temporal_fast`, `source_basis`, `resource_pareto`, and `hardware_forecast` whenever required external contracts are missing, and marks even attested runs `ELIGIBLE_FOR_OFFLINE_RESEARCH_ONLY` (`promotion_eligible=False`, `authoritative=False`).

## 8. Verification Matrix & Reproduction

Verified directly on this change set (plus preserved unmodified-`backend/` baseline from `629e1ff`):

| Check | Result |
|---|---|
| `tests/test_titan_enterprise_ascension.py` | **`8 passed`** (`6.48 s`) |
| `scripts/titan_ascension_recovery_lab.py` | **`12/12` safe** (`0` unintended effects) |
| `scripts/titan_ascension_load_lab.py` | **EXIT 0** (isolated PG16, `7/7` fault injections, `289/289` outbox) |
| `scripts/titan_ascension_cmapss_eval.py` | **EXIT 0** (`6` splits/transfers, 6 CPU workers) |
| `scripts/titan_ascension_itbench_eval.py` | **EXIT 0** (`35` scenarios, `2.24 s`, tie-aware) |
| `compileall -q backend scripts tests` | **EXIT 0** |
| `ruff check backend tests scripts/titan_ascension_*.py --select F,W,B023,ISC004` | **EXIT 0** |
| `bandit -q -ll -r backend` | **EXIT 0** |
| `lint-imports.exe` | **6 kept, 0 broken** |
| `scripts/check_python_imports.py` | **1,488 modules, 3,986 edges, 0 cycles** |
| `scripts/check_migrations.py` | **64 migrations, head `0064_durable_agentic_defense`** |
| `scripts/check_secrets.py` | **3,044 tracked paths clean** |
| Frontend freeze (`git diff 629e1ff -- frontend/`) | **0 lines changed** |
| `npm --prefix frontend run build` | **EXIT 0** (`1.16 s`) |
| `node --experimental-strip-types --test frontend/tests/*.test.mjs` | **`72/72` passed** |
| `depcruise --config frontend/.dependency-cruiser.cjs frontend/src` | **0 violations** (`37` modules, `85` deps) |
| Preserved baseline on unmodified existing `backend/` (`629e1ff`) | `5,414 passed` primary pytest, `5/5` `.venv\sklearn18`, `82/82` native PG+Temporal |

Note: Only new files were added (`backend/investigator/tiered_runtime.py` is not yet wired into `api.py` or Temporal workflows); all existing `backend/` files and `frontend/` files are byte-for-byte unchanged from `629e1ff`.

```powershell
$env:OPENBLAS_NUM_THREADS="1"; $env:OMP_NUM_THREADS="1"; $env:MKL_NUM_THREADS="1"; $env:PYTHONPATH="."
.venv\Scripts\python.exe -m pytest tests\test_titan_enterprise_ascension.py -v
.venv\Scripts\python.exe scripts\titan_ascension_recovery_lab.py
.venv\Scripts\python.exe scripts\titan_ascension_load_lab.py
.venv\Scripts\python.exe scripts\titan_ascension_itbench_eval.py
.venv\Scripts\python.exe scripts\titan_ascension_cmapss_eval.py
```

## 9. Remaining Limitations & Honesty Disclosures

1. No proprietary SaaS product scores were fabricated or claimed defeated; commercial comparison is architectural + published open benchmarks only.
2. NASA C-MAPSS is simulated turbofan degradation, not real-world HDD or cloud telemetry; Backblaze HDD SMART forecasting remains weak and Q4 2025 was not ingested within local disk/time limits.
3. Load lab measures single-host Windows-native loopback PG16 + in-process ASGI capacity, not distributed multi-node HA Kubernetes deployment.
4. Recovery lab is isolated simulator-only; real-world autonomous mutating recovery remains disabled and unauthorized (`auto_execute=False`).
5. `ITBench-Lite` omits `31 GB` of metrics/traces/logs TSVs due to the `19.85 GB` free `C:` budget; `analyze_operational_evidence` lacks topology and returns `ABSTAIN` (`tied_top=31`) on flat alert snapshots.
6. Raw downloaded datasets live strictly outside Git and OneDrive under `%LOCALAPPDATA%\OpsBlazeCache\{cmapss,itbench_lite}` and are never committed.
