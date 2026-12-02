# Alert Intelligence & SLO Burn-Rate Correlation Report

## 1. Deterministic Read-Only Alert Correlation (`backend/alert_triage.py`)

Added pure read-only `correlate_alerts(report, *, min_pending_seconds=60, slo_burn_services=None)` in [backend/alert_triage.py](../../backend/alert_triage.py) without weakening any Prometheus snapshot schema invariant or automated approval boundary.

### Correlation & Suppression Rules

1. **Multi-instance deduplication**: Groups alerts sharing `(service, alertname, severity, state)` across pod/instance replicas while tracking `count`, `earliest_active_at`, `latest_active_at`, and `max_age_seconds`.
2. **Transient pending suppression**: Suppresses non-critical `pending` groups younger than `min_pending_seconds` (`TRANSIENT_PENDING`) unless their service has an active `slo_burn` breach.
3. **Low-severity noise suppression**: Suppresses non-escalated `info`/`other` alerts (`LOW_SEVERITY_NOISE`) when neither `critical` nor experiencing `slo_burn`.
4. **Hard safety recall guarantee**: `severity == "critical"` alerts and services with `slo_burn.breached == True` are **never suppressed** and are sorted first by SLO-burn breach, severity, state, and blast-radius count.

## 2. Measured Noise Suppression & Recall Benchmarks

| Evaluation | Raw Input Alerts | Actionable Groups | Suppressed Raw Alerts | Noise Reduction Ratio | Raw Suppression Ratio | Critical Recall | Runtime |
|---|---:|---:|---:|---:|---:|---:|---:|
| `tests/test_alert_deduplication.py` storm test | 500 | 3 | >= 400 (dup + transient + info) | **99.4%** (`>= 0.95`) | **>= 80%** | **100.0%** (`12 / 12`) | — |
| 1,000-alert storm benchmark (`stage4-alert-intelligence.json`) | 1,000 | **6** | **971** | **99.4%** (`0.994`) | **97.1%** (`0.971`) | **100.0%** (`25 / 25`) | **2.886 ms** |

- Tested `tests/test_alert_deduplication.py`, `tests/test_alert_triage.py`, `tests/test_alert_triage_eval.py`, `tests/test_prometheus_alerts.py`, and `tests/test_ml_quality.py`: **81 passed in 8.36 s**.
- Targeted mutation tests in [backend/alert_triage.py](../../backend/alert_triage.py) killed **4 / 4 (100%)** mutants protecting critical alert recall, SLO-burn escalation, transient pending age threshold, and noise-reduction calculation.
