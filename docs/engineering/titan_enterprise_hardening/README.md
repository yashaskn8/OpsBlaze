# OpsBlaze — Operation Titan Enterprise Hardening

Starting commit: `a384cff6ca4d238f5527b865b9bb585730173fe8` (`main == origin/main`).
Execution mode: **single primary agent only (no subagents, no delegation)**, Windows-native PowerShell 5.1, Python 3.12 (`.venv`), pinned BLAS (`OPENBLAS_NUM_THREADS=1`, `OMP_NUM_THREADS=1`, `MKL_NUM_THREADS=1`), CPU-only. Qualification is **internally reproduced** on a shared Windows host, not externally independent.

All safety defaults remain strictly intact: `auto_execute=False`, `promotion_eligible=False`, `default_scm_mode="off"`, `real_world_effect_authorized=False`. `frontend/` has **zero modifications** (`git diff a384cff6ca4d238f5527b865b9bb585730173fe8 -- frontend/` is empty). `origin/ui-redesign` (`7aca2e762d96018ea5f76a3590f5ea2234b7be10`) and all 5 historical worktrees remain untouched.

## 1. Reproduced Architectural Defects & Surgical Fixes

| Area | Reproduced Defect on `a384cff` | Surgical Fix | Verified Result |
|---|---|---|---|
| Tiered runtime (`backend/investigator/tiered_runtime.py`) | Created a `ThreadPoolExecutor` per call; `shutdown(wait=False, cancel_futures=True)` left hung work running. Reproduced: `6` consecutive timeouts leaked **`6` live threads** (`max_surviving_workers=6`). No shared concurrency cap, no byte budget, no DAG acyclicity check, no tenant-scope check, bare Tier 3 booleans accepted. | Shared bounded killable `spawn`-process pool (`Tier2ShadowPool`, `max_workers=2`, fail-fast `FALLBACK_OVERLOADED`), strict pre-admission validation (1 MiB byte budget, dtypes, shapes, DAG cycles via `TopologicalSorter`, unknown keys, duplicate variables, finiteness), monotonic `request_id` check, OS-level `terminate → kill → join` on timeout, tenant-metadata isolation check, Tier 3 grounded attestation (`verifier_id` + 64-hex `evidence_sha256`), and narrow opt-in `build_runtime_enrichment_summary(..., enable_tier2_shadow=False)` hook in `backend/investigator/runtime_causal.py`. | `3` timeouts → **`0` alive workers, `3` terminated PIDs**, `0` leaked threads; `6` concurrent (`max=2`) → `2 FALLBACK_TIMEOUT + 4 FALLBACK_OVERLOADED`; warm `d=6` latency median **`33.749 ms`** (p95 **`34.451 ms`**, cold spawn `1,209.148 ms`); bare Tier 3 booleans → `BLOCKED_UNVERIFIED_ATTESTATION`. |
| Admission write path (`backend/services.py`) | Sequential PG `admit_incident` profiling (`50` admits, `351.6 ms`) showed 8 separate round-trips under global `pg_advisory_xact_lock(817263)` (quota upsert + incident + policy + outbox + ui_event + `pg_notify` + capacity read + lock). | Collapsed PostgreSQL quota upsert + incident insert into `_PG_ADMIT_INCIDENT_SQL` and child rows + `pg_notify` into `_PG_ADMIT_CHILDREN_SQL` inside the existing single transaction while **preserving** the advisory lock, idempotency, rate limits, and atomicity. | **`+65%` to `+73%` write RPS**, **`-47%` CPU time**, **`-34%` to `-49%` P95 latency** across all concurrency levels (details below). `82/82` native PG+Temporal pass. |
| Collector dedup (`backend/live_collector.py`) | `CollectorState.remember()` performed O(N) Python `list` membership checks over up to `8,192` items (`10,000` inserts `658.85 ms`, `2,000` full-cache dup probes `166.57 ms`). | Added lazily-synchronized `_seen_set` index + `has_seen()` checking list identity, length, head, and tail so external replacements/mutations resync automatically while keeping exact list order, eviction, and `airflow_owner`/`afscope:` invariants. | `10,000` inserts **`143.07 ms`** (`4.6×` faster; `175.91 ms` inside load lab); `2,000` full-cache dup probes **`1.57 ms`** (`106×` faster; `2.46 ms` inside load lab). `15/15` collector tests pass. |

*Note on `backend/effects/gateway.py`:* During recovery-lab testing, `reconcile_effect` intentionally caught `(TimeoutError, ConnectionError)` from `adapter.observe()` to return `"UNKNOWN"`, while allowing unexpected `RuntimeError` to propagate loudly without altering the persisted `CONFIRMED` receipt (never falsely marking `VERIFIED`). Left intact to avoid hiding adapter programming bugs.

## 2. P0 — Matched Backend Scalability & Latency Results

Single-machine Windows-native loopback PostgreSQL 16 + in-process ASGI (`pool_size=20, overflow=0`, peak RSS `120.25 MB` vs `120.14 MB` baseline). **Not a distributed multi-node cluster qualification.** Artifacts: baseline [`load_lab_results.json`](../titan_enterprise_ascension/load_lab_results.json), hardened [`load_lab_hardened.json`](load_lab_hardened.json).

| Workload | Conc | Requests | RPS Before → After | CPU (s) Before → After | P95 (ms) Before → After | P99 (ms) Before → After | Statuses |
|---|---:|---:|---:|---:|---:|---:|---|
| `POST /v1/incidents` (unique) | 1 | 64 | `72.67 → 125.79` (**+73%**) | `0.703 → 0.375` (**-47%**) | `12.78 → 7.82` | `14.69 → 9.94` | `202: 64` |
| `POST /v1/incidents` (unique) | 8 | 64 | `66.25 → 114.69` (**+73%**) | `0.859 → 0.531` (**-38%**) | `317.79 → 160.74` | `343.61 → 192.73` | `202: 64` |
| `POST /v1/incidents` (unique) | 32 | 64 | `41.34 → 68.28` (**+65%**) | `1.203 → 0.641` (**-47%**) | `1106.81 → 739.13` | `1158.64 → 777.44` | `202: 64` |
| `POST /v1/incidents` (unique) | 64 | 128 | `69.10 → 117.23` (**+70%**) | `1.469 → 0.766` (**-48%**) | `1465.90 → 825.23` | `1510.96 → 847.82` | `202: 96`, `503:REQUEST_INTAKE_BUSY: 32` |
| `POST /v1/incidents` (idempotent burst) | 32 | 64 | `79.18 → 92.76` (**+17%**) | `0.797 → 0.641` (**-20%**) | `618.20 → 544.47` | `645.52 → 571.21` | `202: 64` (`distinct_ids=1`) |
| `GET /v1/incidents/{id}` | 1 | 128 | `209.16 → 252.16` (**+21%**) | `0.531 → 0.453` | `6.43 → 5.13` | `8.02 → 6.25` | `200: 128` |
| `GET /v1/incidents/{id}` | 16 | 128 | `361.62 → 385.78` (**+7%**) | `0.359 → 0.328` | `58.93 → 48.71` | `61.36 → 52.47` | `200: 128` |
| `GET /v1/incidents/{id}` | 64 | 128 | `173.85 → 208.91` (**+20%**) | `0.719 → 0.641` | `573.73 → 476.96` | `627.42 → 514.87` | `200: 128` |

- **Successful-request throughput at `c=64`:** `96 / 1.852 = 51.84 rps → 96 / 1.092 = 87.91 rps` (**+70%**); the 32 `503:REQUEST_INTAKE_BUSY` responses remain intentional fail-fast intake shedding (`MAX_CONCURRENT_BODY_READS=32`).
- **Why write throughput dips from `c=8` to `c=32`:** Preserved `pg_advisory_xact_lock(817263)` strictly serializes global active-incident capacity checks across PostgreSQL processes, while `pool_size=20, overflow=0` queues excess coroutines. Removing that lock would weaken cross-process capacity safety and was intentionally rejected.
- **Outbox 4-worker drain:** `289/289` unique claimed & acknowledged, `0` duplicates, `0` remaining, **`521.24 eps`** (was `510.11 eps`). Fault injection: **`7/7` passed**.

## 3. P0 — Enterprise Causal Intelligence (Streaming ITBench-Lite + Fresh Nezha)

All scoring uses exact hypergeometric tie-aware combinatorics (zero alphabetical bias) and issues **`0` unsupported causal certifications**.

### A. ITBench-Lite bounded-memory trace streaming (**EXPOSED diagnostic — NOT fresh holdout**)
Script: [`titan_hardening_itbench_stream.py`](../../../scripts/titan_hardening_itbench_stream.py), artifact: [`itbench_trace_topology_results.json`](itbench_trace_topology_results.json).
Streamed **`350.02 MB`** (`10 MB`/scenario prefix) across all 35 scenarios in `80.04 s` with **`0` bytes of raw TSV written to disk** (`94.2 KB` summary cache), reconstructing **`17.14` runtime service-call edges/scenario**.

| Method | Strict Top-1 (31) | Strict MRR | Service Top-1 (31) | Service Top-3 (31) | Service MRR |
|---|---:|---:|---:|---:|---:|
| `raw_alert_frequency` | `0.00/31` (`0.0%`) | `0.0829` | `0.00/31` (`0.0%`) | `5.00/31` (`16.1%`) | `0.1658` |
| `loso_onset_tfidf` | **`4.00/31` (`12.9%`)** | **`0.1810`** | **`11.00/31` (`35.5%`)** | **`15.00/31` (`48.4%`)** | **`0.4544`** |
| `trace_topology_causal` (10 MB prefix) | `3.00/31` (`9.7%`) | `0.1537` | `11.00/31` (`35.5%`) | `14.00/31` (`45.2%`) | `0.4373` |

**Disposition: REJECTED — NOT PROMOTED.** A 10 MB leading prefix of a 160–300 MB trace TSV skews toward pre-fault spans and `load-generator`/`frontend-proxy` timeouts (`Scenario-21` had only 3 error spans in the prefix), degrading top-3 and MRR.

### B. Fresh untouched **Nezha** (`FSE'23`, MIT, `101` incidents across 2 architectures)
Script: [`titan_hardening_nezha_eval.py`](../../../scripts/titan_hardening_nezha_eval.py), artifact: [`nezha_results.json`](nezha_results.json).
`122` metric/dependency files (`33.46 MB`, zero prior OpsBlaze exposure; `trace` `734 MB` and `log` `2.19 GB` omitted for disk budget). Strictly uses `Time` string alignment against `inject_time` (avoiding shifted epoch columns in `2022-08-22`).

| System | `raw_max_z` Top-1 (MRR) | `mean_top3_z` Top-1 / Top-3 (MRR) | `topology_suppressed_z` Top-1 (MRR) |
|---|---|---|---|
| **Online Boutique (`n=56`)** | `13.68/56` (`24.4%`, `0.4539`) | **`17.31/56` (`30.9%` / `54.3%`, `0.4889`)** — `cpu_contention` `61.3%` | `15.83/56` (`28.3%`, `0.4434`) |
| **TrainTicket (`n=45`)** | `1.34/45` (`3.0%`, `0.0951`) | `1.20/45` (`2.7%` / `9.1%`, `0.0934`) | `1.20/45` (`2.7%`, `0.0934`) |
| Overall (`n=101`) | `15.03/101` (`14.9%`, `0.2940`) | `18.51/101` (`18.3%` / `34.2%`, `0.3127`) | `17.03/101` (`16.9%`, `0.2875`) |

**Honest scientific finding:** On Online Boutique, `mean_top3_z` lifts metrics-only top-1 from `24.4% → 30.9%` (`cpu_contention` `61.3%`, `network_delay` `25.0%`), while naive caller attenuation hurt `cpu_contention` (`61.3% → 52.1%`, rejected). On TrainTicket, `return` (`11`), `exception` (`13`), and `network_delay` (`14`) faults across 45 services do not produce dominant metric shifts and require **trace + log** modalities (matching Nezha's paper thesis).

## 4. P1 — Forecasting Calibration (`C-MAPSS`) & Backblaze Q4 2025 Status

Script: [`titan_hardening_cmapss_cal.py`](../../../scripts/titan_hardening_cmapss_cal.py), artifact: [`cmapss_cal_hardened.json`](cmapss_cal_hardened.json).
Eliminated retrospective test-matched FPR thresholds by enforcing a **strict 75/25 engine-disjoint `fit`/`cal` split inside `train_FD00X`** (`test_FD00X` untouched until final scoring). **Distinct from real-world HDD failure prediction.**

| Split | `baseline_regime_linear` PR-AUC (`@cal1%`: realFPR / rec) | `candidate_longitudinal_hgb` PR-AUC (`@cal1%`: realFPR / rec / prec) | `@cal5%`: realFPR / rec / snap |
|---|---:|---:|---:|
| `FD001` | `0.7842` (`0.0005` / `0.4036`) | **`0.9512`** (`0.0016` / `0.7681` / `0.9273`) | `0.0124` / `0.9819` / `25/25` |
| `FD002` | `0.7385` (`0.0045` / `0.5051`) | **`0.9608`** (`0.0035` / `0.8684` / `0.8914`) | `0.0182` / `0.9890` / `61/61` |
| `FD003` | `0.7168` (`0.0021` / `0.4983`) | **`0.9564`** (`0.0018` / `0.8522` / `0.8921`) | `0.0106` / `1.0000` / `20/20` |
| `FD004` | `0.4743` (`0.0051` / `0.3241`) | **`0.8879`** (`0.0031` / `0.7940` / `0.8438`) | `0.0161` / `0.9537` / `52/53` |
| `FD001 → FD003` | `0.2354` (`0.0004` / `0.0825`) | **`0.8470`** (`0.0006` / `0.2337` / `0.8831`) | `0.0032` / `0.7491` / `18/20` |
| `FD002 → FD004` | `0.4665` (`0.0013` / `0.2153`) | **`0.8601`** (`0.0016` / `0.6065` / `0.8912`) | `0.0074` / `0.7963` / `46/53` |

Realized test FPR stayed strictly **below** target calibration FPR on every subset (`0.0006–0.0035` vs `1%`, `0.0032–0.0182` vs `5%`), showing conservative calibration drift without alert storms.

**Backblaze Q4 2025 status:** Confirmed HTTP Range (`206`) + ZIP EOCD/Central Directory access (`92` daily CSVs, `~12.4 MB` compressed each inside `1.16 GB` zip); full ingestion/training deferred within this bounded campaign (historical Sept `16/101` and exposed Q1–Q3 `29–31%` remain unchanged; **no 95% HDD prediction claimed**).

## 5. P1 — 18-Scenario Failure-Boundary Recovery Lab (Simulator Only)

Script: [`titan_hardening_recovery_lab.py`](../../../scripts/titan_hardening_recovery_lab.py). Scope: **`ISOLATED_LOCAL_SIMULATOR_ONLY_NOT_PRODUCTION_AUTHORIZATION`**.
Result: **`18/18` passed | `0` falsely verified | `0` unintended effects | mean `127.58 ms`**.
Covered all 14 hardening boundaries: `worker_crash_mid_execution` (`CRASHED,receipt=SENT`), `db_interruption_post_dispatch_reconcile` (`UNKNOWN->VERIFIED`), `lost_execution_ack_reconcile` (`UNKNOWN->VERIFIED,receipts=1`), `duplicate_delivery_idempotent` (`receipts=1,v=2`), `expired_reservation_stale_fence_blocked` (`old=FAILED,new=VERIFIED,f=1->2`), `stale_fencing_token_rejected` (`FAILED,v=1`), `concurrent_conflicting_plans` (`VERIFIED,NEEDS_REVIEW,v=6`), `approval_revocation_blocks_effect`, `rollback_failure_escalates_explicitly`, `unavailable_postcondition_stays_unknown` (`UNKNOWN,receipt=CONFIRMED`), `healthy_target_abstained`, `restart_durable_reconciliation` (file-backed SQLite restart), `sod_self_approval_blocked`, `cross_tenant_approval_blocked`, `emergency_stop_post_reserve_blocks_dispatch`, `degraded_telemetry_blocks_plan`, `multi_root_leaf_first_plan`, and `precondition_version_drift_lease_release`.

## 6. P1 — Commercial Capability Matrix (Status-Classified)

| Capability | Status in OpsBlaze | Reference Vendors / Benchmarks |
|---|---|---|
| Deterministic read-only evidence & SHA-256 provenance | **Locally qualified** (`ABSTAIN` on missing topology) | Dynatrace Davis AI (Grail), Datadog Agent Trace |
| Killable OS-isolated shadow inference (`Tier2ShadowPool`) | **Locally qualified** (`0` leaked PIDs/threads) | Datadog Scout 1.0 test-time scaling (internal SaaS) |
| High-efficiency admission + PG/Temporal durability | **Locally qualified** (`125.8 rps` c=1, `82/82` PG+Temporal) | Single-host only (not multi-node SaaS scale) |
| Simulator-only recovery safety (fencing, SoD, restart) | **Locally qualified** (`18/18`, `auto_execute=False`) | AIOpsLab (`arXiv:2501.06706`) live cluster eval |
| External microservice RCA (ITBench-Lite, Nezha) | **Externally evaluated** (limited w/o full traces/logs) | ITBench ICML (~11.4–13.8% unassisted LLM), Nezha FSE'23 |
| Continuous degradation forecasting (`C-MAPSS`) | **Experimentally demonstrated** (`0.888–0.961` PR-AUC, frozen cal) | Simulated turbofan only (distinct from HDD) |
| Real-world HDD failure prediction (`Backblaze`) | **Not established** (weak SMART precursor) | Sept `16/101` baseline; Q4 2025 deferred |
| Full-stack auto-discovery APM & multi-node HA SaaS | **Not established** | Dynatrace Smartscape, Instana Dynamic Graph |

## 7. Complete Verification Matrix

| Gate | Result |
|---|---|
| Primary backend `pytest` (`--ignore=tests/test_genesis34_forward_trajectory.py`) | **`5,429 passed, 2 skipped, 82 deselected, 11 warnings, 785 subtests passed`** (`1404.96 s`) |
| Targeted ascension + hardening `pytest` | **`15 passed`** (`25.58 s`) |
| Collector + plans + dispatch + G10 + G11 + hardening `pytest` | **`66 passed`** |
| Isolated `scikit-learn 1.8.0` (`.venv\sklearn18`) | **`5 passed`** (`4.52 s`) |
| Isolated native PostgreSQL + Temporal (`-m "integration or pg_e2e"`) | **`82 passed`** (`178.92 s`) |
| `compileall -q backend scripts tests` | **EXIT 0** |
| `ruff check backend tests scripts/titan_hardening_*.py --select F,W,B023,ISC004` | **EXIT 0** |
| `bandit -q -ll -r backend` | **EXIT 0** |
| `lint-imports.exe` | **6 kept, 0 broken** |
| `scripts/check_python_imports.py` | **1,493 modules, 4,006 edges, 0 cycles** |
| `scripts/check_migrations.py` | **64 migrations, head `0064_durable_agentic_defense`** |
| `scripts/check_secrets.py` | **3,055 tracked paths clean** |
| Frontend freeze (`git diff a384cff -- frontend/`) | **0 lines changed** |
| `npm --prefix frontend run build` | **EXIT 0** (`1.98 s`) |
| `node --experimental-strip-types --test frontend/tests/*.test.mjs` | **`72/72` passed** |
| `depcruise --config frontend/.dependency-cruiser.cjs frontend/src` | **0 violations** (`37` modules, `85` deps) |

## 8. Honest Limitations & Rejected Candidates

1. **`trace_topology_causal` (10 MB ITBench trace prefix): REJECTED** — did not beat `loso_onset_tfidf` (`MRR 0.4373` vs `0.4544`) due to pre-fault prefix window bias.
2. **Nezha `topology_suppressed_z` (caller dampening): REJECTED** — regressed Online Boutique `cpu_contention` (`61.3% → 52.1%`).
3. **TrainTicket metrics-only RCA (`1.20/45`):** Application-level `return`/`exception`/`network_delay` faults require full traces + logs (`2.9 GB` omitted for disk budget).
4. **Global admission advisory lock retained:** Preserves cross-process capacity safety at the cost of `c=32` write contention (`68.28 rps`).
5. **Backblaze Q4 2025:** HTTP Range verified, not ingested within this bounded pass; no high-recall HDD forecasting claimed.
6. **Single-agent local host:** Internally reproduced on Windows-native CPU-only hardware; raw datasets remain strictly outside Git/OneDrive under `%LOCALAPPDATA%\OpsBlazeCache\`.
