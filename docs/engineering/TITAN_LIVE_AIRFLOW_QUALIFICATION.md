# TITAN OMEGA V — Live Apache Airflow 2.10.5 Qualification Report (101 Scenarios)

Machine-readable execution evidence: [TITAN_LIVE_AIRFLOW_QUALIFICATION.json](TITAN_LIVE_AIRFLOW_QUALIFICATION.json)  
Pinned installation manifest (`pip freeze` from isolated `.airflow-venv`): [AIRFLOW_2_10_5_MANIFEST.txt](AIRFLOW_2_10_5_MANIFEST.txt)

## 1. Deployment Manifest & Provenance

- **External application**: `apache/airflow` release **`2.10.5`** (commit `b93c3db6b1641b0840bd15ac7d05bc58ff2cccbf`)
- **Official constraints**: `https://raw.githubusercontent.com/apache/airflow/constraints-2.10.5/constraints-3.12.txt`
- **Runtime environment**: Disposable Ubuntu 24.04 GitHub Actions runner (`Linux-7.0.0-1018-aws-x86_64-with-glibc2.39`, Python `3.12.16`), executed in exact-commit run [`51006792029`](https://github.com/yashaskn8/OpsBlaze/actions/runs/51006792029) on commit `cf40c7234d465103e541d49d7a3b53d009ad8b2e` (prior `101/101` reference run [`50990347891`](https://github.com/yashaskn8/OpsBlaze/actions/runs/50990347891)).
- **Active native components (zero Docker, zero Kafka/Redis/Celery)**:
  - `airflow webserver` (REST API `/health`, `/api/v1/pools`, `/api/v1/dags/~/dagRuns`, `/taskInstances`)
  - `airflow scheduler` (`LocalExecutor`) + DAG processing + live Python task execution
  - Native PostgreSQL 16 (isolated Airflow metadata cluster + separate OpsBlaze `titan_ingest` cluster)
  - Real application log files (`scheduler.log`, `webserver.log`, `batch_runner.log`) tailed via durable byte offsets with `O_APPEND` redirection
  - Live OpenTelemetry OTLP export (**`5,586`** OTLP metric batches received by OpsBlaze's `LocalOTLPMetricsReceiver`)

## 2. Hardened Adjudication & End-to-End Summary

`scripts/qualify_live_airflow.py` enforces strict blind adjudication (`adjudicate_scenario_strict`) and frozen-regression gating (`frozen_regression_passed`), rejecting ordinary event presence as proof of retry, monitoring-gap, config-change, or multi-incident separation, and exits non-zero (`exit 2`) whenever `mandatory_13_passed`, `frozen_regression_passed`, or `qualification_passed` is `False`:

- **`harness_completed`**: `True`
- **`mandatory_13_passed`**: **`True` (`13/13`, `100.0%`)**
- **`frozen_regression_passed`**: **`True` (`101/101`, `100.0%`)**
- **`qualification_passed`**: **`True` (`101/101`, `100.0%`)**
- **Expanded independently parameterized live variations (`V001`–`V088`)**: **`88/88` (`100.0%`)** (including `V084_multi_disjoint_var3` restored!)
- **False alarms on normal scenarios (`44` total across steady-state, concurrent workflows, growth, post-recovery)**: **`0/44` (`0.0%`)**
- **Live Top-1 & Top-3 RCA on all 20 injected operational fault scenarios (`airflow-worker`, `airflow-scheduler`, `airflow-postgres`)**: **`20/20` (`100.0%` Top-1, `100.0%` Top-3)**
- **Strict retry + terminal recovery (`try_number > 1` + `success`)**: **`7/7` (`100.0%`)**
- **Two-phase monitoring-gap detection + durable reload recovery (`0` duplicate replays)**: **`7/7` (`100.0%`)**
- **Missing-telemetry abstention**: **`7/7` (`100.0%`)**
- **Strict config/DAG change detection (`unusual_config_change` signal)**: **`7/7` (`100.0%`)**
- **Disjoint multi-incident separation (`>= 2` distinct correlated incidents)**: **`9/9` (`100.0%`)**
- **False cyberattack misclassifications across all 101 operational scenarios**: **`0/101` (`0.0%`)**
- **Signed ingestion into PostgreSQL `titan_ingest`**: `786` accepted events across `407` signed batches, `0` replayed, `0` late, `0` rejected, `0` backpressured; `p50 = 1.433ms`, `p95 = 2.614ms`, `p99 = 4.271ms`.
- **Live Airflow forecasting (`120` samples per series, per-horizon persistence fallback)**:
  - `airflow_api_latency_ms`: `holt_damped` beat persistence at `5s (h=1)` by **`+2.55%`** MAE with **`0.9325`** width ratio (`6.75%` narrower, `87.5%` empirical 90% PI coverage vs persistence `83.33%`), and automatically retained `persistence` at `15s` and `30s`.
  - `airflow_task_duration_s` & `airflow_queue_depth`: conservatively retained `persistence` (`91.67%`–`95.65%` empirical 90% PI coverage).

## 3. All 13 Mandatory Core Regression Scenarios (`S01`–`S13`)

| Scenario | Expected Class | Expected Root | Events (In/An) | Top Ranked Roots | Distinct Incidents | Adjudication | Pass |
| --- | --- | --- | ---: | --- | ---: | --- | --- |
| `S01_healthy_steady_state` | `normal` | — | 6 / 6 | `[]` | 0 | `correct_normal` | PASS |
| `S02_successful_workflow` | `normal` | — | 7 / 7 | `[]` | 0 | `correct_normal` | PASS |
| `S03_concurrent_benign_workflows` | `normal` | — | 9 / 9 | `[]` | 0 | `correct_normal` | PASS |
| `S04_ordinary_task_failure` | `operational_failure` | `airflow-worker` | 8 / 8 | `["airflow-worker", "airflow-scheduler"]` | 1 | `correct_detection` | PASS |
| `S05_expected_task_retry` | `operational_retry_or_recovery` | `airflow-worker` | 9 / 9 | `[]` | 0 | `correct_retry_and_recovery` | PASS |
| `S06_scheduler_restart` | `operational_failure` | `airflow-scheduler` | 6 / 6 | `["airflow-scheduler"]` | 1 | `correct_detection` | PASS |
| `S07_db_maintenance_interruption` | `operational_failure` | `airflow-postgres` | 33 / 33 | `["airflow-postgres", "airflow-api", "airflow-scheduler"]` | 1 | `correct_detection` | PASS |
| `S08_recovery_after_planned_restart` | `normal` | — | 7 / 7 | `[]` | 0 | `correct_normal` | PASS |
| `S09_collector_unavailability` | `monitoring_gap_and_recovery` | — | 2 / 2 | `[]` | 0 | `correct_gap_and_recovery` | PASS |
| `S10_missing_telemetry` | `abstain_missing_telemetry` | — | 2 / 2 | `[]` | 0 | `correct_abstention` | PASS |
| `S11_normal_workload_growth` | `normal` | — | 11 / 11 | `[]` | 0 | `correct_normal` | PASS |
| `S12_config_or_dag_version_change` | `config_change` | — | 3 / 3 | `[]` | 1 | `correct_config_change_detection` | PASS |
| `S13_multiple_unrelated_incidents` | `multi_incident` | `airflow-scheduler` | 7 / 7 | `["airflow-batch-runner", "airflow-scheduler"]` | 2 | `correct_multi_incident_separation` | PASS |

## 4. Root Causes Corrected in TITAN OMEGA III–V

1. **`S03_concurrent_benign_workflows` false alarm**: `_LOG_ERROR_RE` matched benign Airflow `INFO` log lines mentioning the words `Exception`/`errors`, and single-poll CPU load bursts immediately emitted `saturation`. Fixed with structured error-level regex + `consecutive_high_load >= 2` saturation hysteresis in `backend/live_collector.py` (`0/44` normal false alarms).
2. **`S09_collector_unavailability` missed monitoring gap & `0` analyzed events**: Event-time checkpoint pagination skipped same-second/out-of-order events, and recovery re-polled before evaluating outage freshness. Fixed with monotonic `seq bigserial` checkpoint pagination in `scripts/security_ingest.sql` & `backend/security_ingest.py` and explicit two-phase outage freshness + durable reload verification (`7/7` passed, `0` duplicate replays).
3. **`S12` / expanded `config_change` misses**: Shell redirection in `.github/workflows/titan-live-airflow.yml` used `>` instead of `>>` (`O_APPEND`), causing Gunicorn's open fd on `webserver.log` to overwrite concurrent config-change appends before log tailing ran, and `splitlines()[:200]` truncated busy log chunks. Fixed with `>>` (`O_APPEND`) and full-chunk 1 MiB bounded scanning (`7/7` passed).
4. **Concurrent DAG trigger 500 & orphaned scheduler cleanup**: Simultaneous `POST /dagRuns` with empty JSON collided on Airflow's `(dag_id, logical_date)` unique index, and `_stop_scheduler()` left zombie/forked scheduler workers alive. Fixed with unique monotonic `dag_run_id`/`logical_date` + bounded retry and proper `os.waitpid`/`pkill` cleanup (`9/9` multi-incident separation passed).
5. **`V084_multi_disjoint_var3` 5-minute UTC window-boundary stranding (TITAN OMEGA V)**: Aligning `analyze(..., until=...)` to wall-clock `datetime.now(UTC)` stranded newly collected events in bucket `HISTORY - 2` whenever ingest-to-analyze crossed a 5-minute UTC boundary. Fixed by anchoring `window_end = _align_window_end(max(e.observed for e in evs))` in both `scripts/qualify_live_airflow.py` and `scripts/qualify_live_prometheus.py`, restoring `101/101` (`frozen_regression_passed = True`) in run `51006792029`.

## 5. Honest Limitations & Reproduction

- **Limitations**: Operational reliability qualification on one isolated disposable Apache Airflow 2.10.5 deployment. Does **not** certify cyberattack-detection accuracy (kept strictly separate in `TITAN_SECURITY_BENCHMARKS.json`), multi-host production HA, or live remediation authority (`G1`–`G6` and `G01`–`G15` remain **BLOCKED**).
- **Reproduction**: Trigger `.github/workflows/titan-live-airflow.yml` via `workflow_dispatch` on Ubuntu 24.04 (or run `scripts/qualify_live_airflow.py` on any Linux host with PostgreSQL 16 and an isolated Python 3.12 venv installing `apache-airflow[postgres,otel]==2.10.5` with `constraints-2.10.5/constraints-3.12.txt`).
