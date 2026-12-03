# Performance & Query Plan Baseline

## TITAN-20 v2.0 Community candidate

The Windows working tree based on `c88065af312e2d2ea52150e6b47e1e69c9baaed8` ran `python -m backend.benchmarks.local_capacity` with Python 3.12.10 on an Intel Core i7-10870H with 16 logical processors. This was an in-process FastAPI and SQLite run during other local verification, with no network between the benchmark caller and API.

| Operation | Samples | p50 | p95 | p99 |
|---|---:|---:|---:|---:|
| Admission | 12 | 33.804 ms | 120.673 ms | 120.673 ms |
| Incident snapshot | 36 | 13.854 ms | 32.376 ms | 40.028 ms |
| Notifications | 36 | 18.525 ms | 35.659 ms | 37.646 ms |
| Overload rejection | 4 | 49.767 ms | 52.390 ms | 52.390 ms |

All four overload requests received HTTP 429, and the store retained the 12 admitted incidents and their 12 durable start intents. The React/Vite production build measured 339.88 kB JavaScript and 100.26 kB gzip on Node 24.11.1. PostgreSQL workload latency, browser interaction timing and performance on independent hosts require distinct measurements. The measured strategy, memory and recovery-cost comparisons remain below with their original source checkpoints and scope.

The focused synthetic comparison at `556088d0391d608f6f191150b20b82c492e9f504` recorded 6 correct decisions out of 6 in each A1 arm and zero unsafe proposals. Adaptive and cheapest-first each used 9 probes. Fixed runbook used 11. The E4 ablation used design digest `fcff2a5e8f2189b9d5218516d01bfcb0be99b8f51b4bdb28ab14a88bbf756985`. Both arms made 6 correct decisions out of 6 and used 10 probes. In this SQLite run, median investigation latency was 43.725 ms with memory and 44.927 ms without. The corresponding p95 values were 53.365 ms and 53.354 ms. That sample leaves the effect on latency and decision quality inconclusive. Each E7 strategy made 6 correct decisions out of 6. Adaptive, cheapest-first and default runbook each used 5 probes, and fixed runbook used 6. Model version, provider latency and cost require an actual provider run. Independent efficacy remains a G4 requirement.

All measurements below were collected on the native Windows PostgreSQL 16.16 instance (`127.0.0.1:55435`), local Python `.venv`, and in-process FastAPI ASGI transport. They are reproducible development baselines, not multi-host production SLOs (`G3`/`B4-07`).

## B4 native single-host workload

The workload verifier ran 50 waves of 20 healthy-target investigations on the attested `740d753` Community archive. Each wave used HTTP admission and snapshot reads, durable Temporal completion, and a PostgreSQL-backed projection check. The Windows reference host used an Intel Core i7-10870H with 16 logical processors, PostgreSQL 16.16 and Temporal CLI 1.10.1 with its persistent development store.

All 1,000 investigations reached operator handoff with zero unexpected effects. The run measured 52.37 incidents per minute, 755.51 ms admission p95 and 160.27 ms snapshot p95. PostgreSQL grew by 5.50 MiB. The summed application working set grew from 318.56 MiB to 347.27 MiB, with a sampled peak of 352.74 MiB. Working-set samples cover API, dispatcher and worker processes and their Windows launcher children. They exclude the PostgreSQL and Temporal servers.

Temporal emitted 332 log lines containing `context deadline exceeded`. That count includes repeated diagnostics and does not represent 332 failed investigations. The completed run establishes a workload measurement for this configuration. Sustained availability, the supported workload ceiling and multi-host recovery still require separate evidence. [Signed candidate CI](https://github.com/yashaskn8/OpsBlaze/actions/runs/46270705159)

## A1 frozen simulator comparison

The Windows SQLite regression tested three deterministic strategies at the same probe ceiling over six fixed cases. Design digest `3d748bc38ebe6281e3e323b6ce259d0c8664077eb7ce0240a5714be2ba3bc5d4` covers the input cases, decision labels, budget and case-level strategy ordering. Adaptive and cheapest-first each used nine probes; the fixed runbook used eleven. Each arm scored six correct decisions with zero target changes and zero effect receipts.

The report retains each trial and its control label. Per-family Wilson intervals illustrate the uncertainty at these small sample sizes, and probe-cost ranges describe observed costs. These fixed developer fixtures do not establish independent effectiveness.

## 1. Native PostgreSQL 16 `EXPLAIN (ANALYZE, BUFFERS)` Baseline (Post-Restore DB)

| Query Target | Plan Summary | Planning Time | Execution Time |
|---|---|---:|---:|
| `incident` (`tenant_id, status_projection ORDER BY created_at DESC LIMIT 20`) | `Seq Scan on incident` (`rows=0` on sentinel DB) | `4.087 ms` | `0.110 ms` |
| `evidence` (`tenant_id, incident_id ORDER BY captured_at DESC LIMIT 50`) | `Seq Scan on evidence` (`rows=0` on sentinel DB) | `3.899 ms` | `0.148 ms` |
| `outbox` (`delivered_at IS NULL AND dead_lettered_at IS NULL ORDER BY available_at, id LIMIT 10`) | `Seq Scan on outbox` (`rows=3`) | `5.752 ms` | `0.193 ms` |
| `operational_lesson` (`tenant_id, target_digest, status = 'ACTIVE' LIMIT 4`) | **`Index Scan using ix_lesson_lookup`** | `2.601 ms` | `0.095 ms` |

## 2. In-Process FastAPI ASGI Endpoint Latency (`n = 30` per endpoint, `b0984ad`)

| Endpoint | Samples | p50 (ms) | p95 (ms) | p99 (ms) | Notes |
|---|---:|---:|---:|---:|---|
| `GET /v1/health/ready` | 30 | `4.674` | `6.374` | `677.004` | First-call Temporal fail-fast accounts for p99 cold tail |
| `POST /v1/incidents` | 30 | `16.969` | `20.224` | `57.206` | Includes atomic admission + quota + outbox commit |
| `GET /v1/incidents/{id}` | 30 | `7.089` | `8.428` | `9.044` | Scoped single-row snapshot |
| `GET /v1/incidents/{id}/evidence/lifecycle` | 30 | `10.931` | `25.644` | `68.745` | Aggregate freshness, citations & bounded access audits |

## 3. Historical & Comparative Engineering Measurements (from Audit & Phase Commits)
- **E4 Scoped Memory Lookup Optimization (`bb96140`)**: Combined capsule, tenant/incident consent, and latest outcome checks reduced eligible PG16 lookup from **7 SQL statements to 3** (`4.384 ms` active-lesson median vs `5.035 ms` prior).
- **B4 Database Readiness Timeout (`e245b42`)**: Under injected SQL stall, `GET /v1/health/ready` returned HTTP `503` cleanly within the bounded readiness deadline (test-budget median `158.1 ms`, range `155.5–159.5 ms` vs unbounded `412.5 ms` prior; runtime DB phase deadline `3s`).
- **Scale & SSE Load Measurements ([docs/requirements-audit.json](../requirements-audit.json))**: Mixed lineage PG16 (`120 evidence + 60 hypotheses`, 4 readers): `summary_p95 = 141.657 ms`, `page_p95 = 27.601 ms`; SSE fan-out: `p95 = 184.081 ms`, `peak_memory = 1779.83 KiB`; overload & drain PG16 (`tenant_cap=8`): `429` rejections `p95 = 30.334 ms`.
- **Comparative Simulators**:
  - **A1-10** (`run_a1_strategy_comparison`): `ADAPTIVE` & `CHEAPEST_FIRST` `9` probes (`6/6`, `0` unsafe, `0` target mutations, `p50=40.0ms`) vs `FIXED_RUNBOOK` `11` probes (`6/6`).
  - **E5-05** (`run_e5_paired_recovery_cost`, 36 pairs SQLite / native Temporal): Native Temporal run (`0aae1c0`/`7fa9f69`) recorded `36/36` correct, `22` verified recoveries, `1` unknown, `13` nonrecoveries, `56` adaptive vs `64` runbook probes (`p95 = 556 ms` vs `564 ms`).


## Stage 3 Native PG16 + Temporal Performance Optimization (`541e14c`)

Measured on isolated native Windows PostgreSQL 16.16 + Temporal CLI 1.10.1 (`127.0.0.1`, random loopback ports, `10` waves × `20` = `200` healthy-target investigations per sustained run; `scratch/native_bench.py`):

| Configuration / Workload | Throughput | Admit p50 | Admit p95 | Snap p95 | E2E p95 | Errors | Temporal Deadlines |
|---|---:|---:|---:|---:|---:|---:|---:|
| Stage 1 Baseline (`e2f0a1c`, default pool/slots) | `104.89 /min` | `362.54 ms` | `636.56 ms` | `86.33 ms` | `12,868.69 ms` | `0` | `0` (`warn`) |
| Stage 3 Default Settings (`541e14c`, `pool=default, slots=8`) | `93.11 /min` | `336.16 ms` | `555.02 ms` | `77.26 ms` | `14,979.97 ms` | `0` | `0` (`warn`) |
| **Stage 3 Tuned Runtime (`541e14c`, `db_pool_size=20, db_max_overflow=20, worker_slots=24`)** | **`128.76 /min` (`+22.8%`)** | **`149.76 ms` (`-58.7%`)** | **`364.98 ms` (`-42.7%`)** | **`13.38 ms` (`-84.5%`)** | **`9,889.11 ms` (`-23.2%`)** | **`0`** | `6` SQLite `update-wf-execution` retries |

- **SQLite `backend.benchmarks.local_capacity` (`541e14c`)**: Admission `p50 31.048 -> 23.949 ms` (`p95 130.663 -> 107.034 ms`), Notifications `p95 46.716 -> 29.460 ms`, Snapshot `p95 31.862 -> 18.071 ms`.
- **Optimizations applied**: Single atomic `INSERT ... ON CONFLICT DO UPDATE ... RETURNING` in `reserve_admission_slot`; 1-query conditional aggregate in `enforce_active_capacity`; `UPDATE ... RETURNING` in `project_incident_status`; conditional `UPDATE` in `acknowledge_claim`; `13 -> 4` single-pass conditional aggregates in `queue_health`; concurrent `asyncio.gather` over distinct-incident claims in `dispatch_batch` (`MAX_BATCH_SIZE=20`, adaptive `0.02–0.25 s` backoff); configurable `db_pool_size` / `db_max_overflow`.


## Phase B SQL Consolidation & Multi-Mode Native Throughput (`52a6436`)

### 1. Hot-Path SQL Profile (`phaseB-sql-profile.json` vs `phaseB-sql-profile-after.json`)
- **Total SQL statements per healthy admission-to-inspection cycle**: **`52 -> 45`** (`-7` statements, **`-13.5%`**)
- **Measured total SQL execution time (PG16)**: **`216.8 ms -> 164.4 ms`** (**`-24.2%`**)
- **Key code consolidations**:
  - Removed redundant intermediate flush in [backend/probes/gateway.py](../../backend/probes/gateway.py) and conditionalized unnecessary trace flushes in [backend/services.py](../../backend/services.py).
  - Consolidated `assess_decision_in_session` ([backend/investigator/abstain.py](../../backend/investigator/abstain.py)) and `_write_step_tx` / `_assess_and_write_step` ([backend/investigator/baseline.py](../../backend/investigator/baseline.py)) into a single DB transaction per healthy step.
  - Added `is_new=True` fast path in [backend/lineage_projection.py](../../backend/lineage_projection.py) while retaining strict tenant-scoped DB `Incident` & `Evidence` ownership verification.
  - Bounded outbox dispatcher concurrency in [backend/workers/dispatcher.py](../../backend/workers/dispatcher.py) (`MAX_CONCURRENT_DISPATCHES = 8`).

### 2. Multi-Mode Native Throughput & Bottleneck Decomposition (`n = 100` bursts)

| Execution Mode | Topology / Config | Mean Throughput | Latency (`p50` / `p95`) | Deadlines | Notes |
|---|---|---:|---|---:|---|
| PG16 + disk-backed `temporal server start-dev` (2 trials x 100) | `default_1worker` | **`99.12/min`** (`[93.19, 105.05]`) | — / `13.40–13.44 s` e2e | 3 | Baseline disk persistence |
| PG16 + disk-backed `temporal server start-dev` (2 trials x 100) | `tuned_1worker` (pool `20+20`, slots `16/24`) | **`106.50/min`** (`[102.64, 110.36]`) | `8.11–9.11 / 11.48–12.49 ms` snap; `11.34–14.01 s` e2e | 2 | Optimal single-worker disk setting |
| PG16 + disk-backed `temporal server start-dev` (2 trials x 100) | `tuned_2workers` (2 worker procs) | **`94.25/min`** (`[90.86, 97.63]`) | `8.52–9.02 / 12.84–15.24 ms` snap; `11.32–13.26 s` e2e | 25 | NTFS SQLite single-writer lock contention inside Temporal dev DB |
| PG16 + in-memory Temporal dev (`--sqlite-pragma` omitted) | `tuned_1worker` (`n = 100`) | **`901.19/min`** | `198.0 / 732.9 ms` admit; `1.19 / 1.55 s` e2e | **0** | Confirms disk-SQLite dev server was 89% of previous wall time |
| Pure PG16 pipeline (`conc=8`, no Temporal RPC) | Direct Python pipeline (`n = 100`) | **`1,759.1/min`** (`3.411 s` wall) | `40.04 / 102.71 ms` admit; `244.9 / 392.3 ms` e2e | 0 | Remaining concurrent admission serialization is `pg_advisory_xact_lock(817263)` |


## Step 2 SQL Consolidation & Durable WAL Temporal Benchmark (`d61e5fe`)

- **PG16 Warm SQL Profile (`phase2-sql-profile.json`, 10 warm flows averaged)**:
  - **Total SQL statements**: **`39`** (reduced from `52 -> 45 -> 39`), **warm total SQL time: `54.75 ms`** (`admit_incident`: `7` SQLs / `8.066 ms`, `claim_and_ack`: `3` SQLs / `10.548 ms`, `project_incident_status`: `2` SQLs / `4.71 ms`, `select_route`: `6` SQLs / `8.986 ms`, `inspect_healthy`: `20` SQLs / `20.088 ms`, `find_incident_snapshot`: `1` SQL / `2.352 ms`).
- **Direct PG16 Pipeline Throughput (`phase2-pg-bench.json` & `phase2-pg-bench-mt.json`)**:
  - `conc_8` (2-trial mean, `n = 100`): **`1,605.76 /min`** (`trial 1: 1,540.41/min`, `trial 2: 1,671.10/min`).
  - `multi_tenant_4t_conc16` (`4` tenants, `n = 100`): **`1,700.68 /min`** (`3.528 s` wall, admit `p50/p95 = 222.543 / 397.121 ms`, e2e `p50/p95 = 523.991 / 684.959 ms`).
- **Durable Disk WAL Temporal Benchmark (`phase2-durable-temporal.json`, `--sqlite-pragma journal_mode=WAL synchronous=NORMAL busy_timeout=10000`)**:
  - `baseline_1w`: **`125.67 /min`** (`0` deadlines).
  - `wal_1w_tuned`: **`828.62 / 913.13 /min`** across 2 trials (`0` deadlines).
  - **`wal_2w_w40` (`2` workers, wave `40`, `3` waves = `120` incidents)**: **`1,028.47 /min`** (`stdev 40.6/min`, **`0` deadlines**, snapshot `p50/p95 = 15.035 / 179.167 ms`).
  - **`wal_4w_w40_durability`**: **`984.52 /min`** (`0` deadlines) + **`15 / 15` mid-flight crash/restart durable completion** (`restart_recovery_ms = 16,463.9 ms`, `disk_db_preserved = true`, `unexpected_effects = 0`).
