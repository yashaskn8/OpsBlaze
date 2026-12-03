# Observability Overhead & Proposed Service-Level Objectives

## 1. OpenTelemetry Instrumentation Audit & Latency Measurement

Measured end-to-end span overhead across `admit_incident`, `opsblaze.outbox.deliver`, and `opsblaze.incident.project` (`backend/telemetry.py` + `backend/services.py`) over `60` iterations per configuration using SQLite + in-memory `SimpleSpanProcessor` (`InMemorySpanExporter`, synchronous export worst case):

| Configuration | Iterations | Mean Total Latency | p95 Total Latency | Spans Emitted | Emitted Span Names |
|---|---:|---:|---:|---:|---|
| Tracing disabled (`otel_traces_endpoint=""`) | 60 | `7.951 ms` | `8.750 ms` | 0 | `[]` |
| Tracing enabled (`SimpleSpanProcessor`, 100% sampled in-memory) | 60 | `9.768 ms` | `11.091 ms` | 180 (`3/incident`) | `opsblaze.incident.admit`, `opsblaze.outbox.deliver`, `opsblaze.incident.project` |

- **Measured synchronous in-memory overhead**: **`+1.817 ms`** mean (`+22.85%`) across a 3-span incident trace; when tracing is disabled (`otel_traces_endpoint=""`, the default), zero spans are created or exported.
- **Privacy enforcement**: [backend/telemetry.py](../../backend/telemetry.py) exports only allowlisted IDs (`incident_id`, `event_id`) and scheduling metrics with `record_exception=False` and `set_status_on_exception=False`.

## 2. Measured Queue Health Query Consolidation (`backend/operations.py`)

Consolidated `queue_health()` from **13 separate SQL scalar queries into 4 single-pass conditional aggregates** (preserving exact `OFFSET` nearest-rank `p95` queries and `100.00%` statement/branch test coverage across `77/77` statements and `10/10` branches).

## 3. Proposed Single-Host Engineering Target SLOs (Uncertified Development Targets)

The values below are **proposed engineering targets grounded in Stage 3–4 single-host PostgreSQL 16 + Temporal measurements**. Multi-host production SLOs remain uncertified pending independent `G3` infrastructure evidence.

| SLI | Measured Stage 3/4 Value | Proposed Target SLO | Window / Scope |
|---|---|---|---|
| `POST /v1/incidents` admission latency (`p95`) | `364.98 ms` (`conc=20`, tuned pool) / `16.67 ms` (`conc=1`) | `<= 400 ms` at `c <= 20` | Rolling 10-wave native PG16 burst |
| `GET /v1/incidents/{id}` snapshot read latency (`p95`) | `13.38 ms` (tuned pool) / `77.26 ms` (default pool) | `<= 50 ms` (with `db_pool_size >= 20`) | Rolling read requests under load |
| Sustained healthy investigation handoff throughput | `128.76 incidents/min` (tuned pool) | `>= 120 incidents/min` | Single-host PG16 + Temporal dev server |
| Outbox -> Temporal handoff error rate (non-overload) | `0.00%` (`0 / 200` errors) | `< 0.1%` HTTP 5xx | Excludes intentional `429` overload |
| Logical backup/restore sentinel data loss (`RPO`) | `0` lost sentinels (`2,610 ms` quiesced window bound) | `0` committed sentinel loss | Quiesced single-host `pg_dump` drill |
| Worker crash failover completion (`RTO`) | `10.728 s` (live kill + restart of `5` incidents) | `<= 30 s` | Single-host replacement worker restart |


## Phase C Recording Guard & Multi-Trial Telemetry Benchmark (`7fa87df`)

Added precomputed component lookup (`_COMPONENTS`) and `if span.is_recording():` short-circuiting in [backend/telemetry.py](../../backend/telemetry.py) (`phaseC-otel-overhead.json`, 5 trials x 80 iterations each):

| Telemetry Mode | Mean Flow (ms) | Delta vs Disabled (ms) | In-Process SQLite Overhead | Projected PG16 Overhead (164.4 ms Flow) | Spans Emitted (Last Trial) |
|---|---:|---:|---:|---:|---:|
| `disabled` | `6.2252` | `0.0000` | `0.00%` | `0.00%` | `0` |
| `batch_10pct` (`TraceIdRatioBased(0.1)` + `BatchSpanProcessor`) | `6.2857` | `+0.0605` | **`+0.97%`** | **`+0.04%`** | `41` |
| `batch_100pct` (`BatchSpanProcessor`, 100% sampled) | `7.8600` | `+1.6348` | `+26.26%` | **`+0.99%`** | `430` |
| `simple_100pct` (`SimpleSpanProcessor`, 100% sampled) | `7.9124` | `+1.6872` | `+27.10%` | **`+1.03%`** | `400` |

- **Note on SQLite delta**: Recording spans triggers `trace_ref` persistence inside `admit_incident`, explaining the fixed `~1.63 ms` DB write delta at 100% sampling on in-process SQLite (`< 1.0%` against native PostgreSQL 16 healthy flow `164.4 ms`).
- **W3C `traceparent` continuity**: Verified `admit_span_id == deliver.parent.span_id == inspect.parent.span_id` across outbox delivery and investigation spans (`opsblaze.incident.admit`, `opsblaze.outbox.deliver`, `opsblaze.incident.project`, `opsblaze.incident.route`, `opsblaze.incident.inspect`).


## Step 4 Live Loopback OTLP Collector & Continuous Drift Monitoring (`be9b7fd`)

- **Real Loopback HTTP/Protobuf OTLP Collector Benchmark (`phase4-otel-live.json`, PG16, `200` iterations/mode)**:
  - `disabled`: `6.536 ms` mean (`p95 = 7.592 ms`); `disabled_tail`: `6.117 ms` (`p95 = 7.111 ms`); **pooled disabled baseline mean = `(6.536 + 6.117) / 2 = 6.3265 ms`**.
  - `live_otlp_10pct` (`TraceIdRatioBased(0.1)` + bounded `BatchSpanProcessor(max_queue_size=512)`): **`6.613 ms`** mean (`p95 = 9.096 ms`), **`+4.53%`** vs pooled disabled baseline (`(6.613 - 6.3265) / 6.3265`; `+1.18%` vs leading `disabled` `6.536 ms`, `+8.11%` vs trailing `disabled_tail` `6.117 ms`), `38` spans (`3` trace HTTP posts) + `6` metrics (`3` metric HTTP posts).
  - `live_otlp_100pct`: **`7.667 ms`** mean (`p95 = 9.276 ms`), **`+21.19%`** vs pooled disabled baseline (`(7.667 - 6.3265) / 6.3265`; `+17.30%` vs `6.536 ms`, `+25.34%` vs `6.117 ms`), **`400` spans + `6` metrics** captured over real protobuf HTTP export.
- **OTLP Collector Resilience & Drift Monitoring (`tests/test_otlp_collector_e2e.py`, `tests/test_shadow_drift_and_recovery.py`)**:
  - Verified bounded queue drop under `>512` span bursts, `503`/refused collector resilience, secret canary absence, bounded counter exports, and `psi` / `jsd` / `max_total_variation` / `abstention_rate` drift alerts in `backend/evaluation/shadow_ml.py` (`promotion_eligible = false`).
