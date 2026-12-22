# TITAN OMEGA II — Live Apache Airflow 2.10.5 Qualification Report

Machine-readable execution evidence: [TITAN_LIVE_AIRFLOW_QUALIFICATION.json](TITAN_LIVE_AIRFLOW_QUALIFICATION.json)  
Pinned installation manifest (`pip freeze` from isolated `.airflow-venv`): [AIRFLOW_2_10_5_MANIFEST.txt](AIRFLOW_2_10_5_MANIFEST.txt)

## 1. Deployment Manifest & Provenance

- **External application**: `apache/airflow` release **`2.10.5`** (commit `b93c3db6b1641b0840bd15ac7d05bc58ff2cccbf`)
- **Official constraints**: `https://raw.githubusercontent.com/apache/airflow/constraints-2.10.5/constraints-3.12.txt`
- **Runtime environment**: Disposable Ubuntu 24.04 GitHub Actions runner (`Linux-7.0.0-1018-aws-x86_64-with-glibc2.39`, Python `3.12.16`), executed in exact-commit run [`50976624869`](https://github.com/yashaskn8/OpsBlaze/actions/runs/50976624869) on commit `a36c2cd71049b990c3e0d10862dd95c8e985c746` *(local bare Windows host lacked WSL2 Hyper-V `HCS_E_SERVICE_NOT_AVAILABLE`, so native Linux execution ran via authorized GitHub Actions Ubuntu 24.04 without Docker)*.
- **Active native components (zero Docker, zero Kafka/Redis/Celery)**:
  - `airflow webserver` (REST API `/health`, `/api/v1/pools`, `/api/v1/dags/~/dagRuns`)
  - `airflow scheduler` (`LocalExecutor`) + DAG processing + live Python task execution
  - Native PostgreSQL 16 (isolated Airflow metadata cluster + separate OpsBlaze `titan_ingest` cluster)
  - Real application log files (`scheduler.log`, `webserver.log`) tailed via durable byte offsets
  - Live OpenTelemetry OTLP export (`917` OTLP metric batches received by OpsBlaze's `LocalOTLPMetricsReceiver`)

## 2. End-to-End Pipeline Summary

- **Total scenarios evaluated**: `13` (`11` passed / **`84.62%`**, `2` failed — reported transparently below)
- **Live Top-1 RCA on injected operational faults (`S04` worker, `S06` scheduler, `S07` postgres)**: **`3/3` (`100.0%`)**
- **False alarms on normal scenarios (`S01`, `S02`, `S03`, `S08`, `S11`)**: `1/5` (`S03_concurrent_benign_workflows`)
- **False cyberattack misclassifications across all 13 operational scenarios**: **`0/13` (`0.0%`)**
- **Signed ingestion latency into PostgreSQL `titan_ingest`**: `110` accepted events across `54` batches, `0` rejected, `0` backpressured, `p50 = 1.408ms`, `p95 = 2.598ms`, `p99 = 3.208ms`.
- **Live Airflow forecasting (`live_airflow_forecasting`)**:
  - `airflow_task_duration_s` (`80` real task-duration samples): `holt_damped` beat persistence by **`+7.98%`** h=1 MAE (`0.5575` vs `0.6059`) with **`91.67%`** empirical 90% PI coverage.
  - `airflow_api_latency_ms` (`39` live samples): `persistence` retained conservatively with **`100.0%`** empirical 90% PI coverage.

## 3. All 13 Live Scenario Results

| Scenario | Expected Class | Expected Root | Events | Freshness | Top Ranked Roots | Adjudication | Pass |
| --- | --- | --- | ---: | --- | --- | --- | --- |
| `S01_healthy_steady_state` | `normal` | — | 12 | All fresh | `[]` | `correct_normal` | PASS |
| `S02_successful_workflow` | `normal` | — | 7 | All fresh | `[]` | `correct_normal` | PASS |
| `S03_concurrent_benign_workflows` | `normal` | — | 9 | All fresh | `["airflow-scheduler"]` | `false_alarm` | **FAIL** |
| `S04_ordinary_task_failure` | `operational_failure` | `airflow-worker` | 8 | All fresh | `["airflow-worker", "airflow-scheduler"]` | `correct_detection` | PASS |
| `S05_expected_task_retry` | `operational_retry_or_recovery` | `airflow-worker` | 8 | All fresh | `[]` | `correct_detection` | PASS |
| `S06_scheduler_restart` | `operational_failure` | `airflow-scheduler` | 6 | All fresh | `["airflow-scheduler"]` | `correct_detection` | PASS |
| `S07_db_maintenance_interruption` | `operational_failure` | `airflow-postgres` | 22 | All fresh | `["airflow-postgres", "airflow-api", "airflow-scheduler"]` | `correct_detection` | PASS |
| `S08_recovery_after_planned_restart` | `normal` | — | 9 | All fresh | `[]` | `correct_normal` | PASS |
| `S09_collector_unavailability` | `monitoring_gap_and_recovery` | — | 2 (0 new analyzed) | All fresh (re-polled immediately) | `[]` | `missed_monitoring_gap` | **FAIL** |
| `S10_missing_telemetry` | `abstain_missing_telemetry` | — | 2 (0 new analyzed) | Missing `af-pg`, `af-logs` | `[]` | `correct_abstention` | PASS |
| `S11_normal_workload_growth` | `normal` | — | 11 | All fresh | `[]` | `correct_normal` | PASS |
| `S12_config_or_dag_version_change` | `config_change` | — | 6 | All fresh | `[]` | `correct_detection` | PASS |
| `S13_multiple_unrelated_incidents` | `multi_incident` | `airflow-scheduler` | 8 | All fresh | `["airflow-worker", "airflow-scheduler"]` | `correct_detection` | PASS |

## 4. Honest Limitations & Reproduction

- **Limitations**: Operational reliability qualification on one isolated disposable Apache Airflow 2.10.5 deployment. Does **not** certify cyberattack-detection accuracy, multi-host production HA, or live remediation authority (`G1`–`G6` and `G01`–`G15` remain **BLOCKED**).
- **Reproduction**: Trigger `.github/workflows/titan-live-airflow.yml` via `workflow_dispatch` on Ubuntu 24.04 (or run `scripts/qualify_live_airflow.py` on any Linux host with PostgreSQL 16 and an isolated Python 3.12 venv installing `apache-airflow[postgres,otel]==2.10.5` with `constraints-2.10.5/constraints-3.12.txt`).
