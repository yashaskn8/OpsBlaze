# Investigation Strategy & Probability Calibration Report

## 1. Selective Classification & Probability Calibration (`backend/evaluation/ml_quality.py`)

Added deterministic `calibration_metrics(labels, probabilities, predictions=None, *, n_bins=10)` alongside `family_metrics` and `feature_diagnostics` in [backend/evaluation/ml_quality.py](../../backend/evaluation/ml_quality.py), validated in [tests/test_ml_quality.py](../../tests/test_ml_quality.py).

- **Inputs validated**: Non-empty equal-length binary integer labels (`0`/`1`, rejecting `bool`), finite probabilities in `[0.0, 1.0]`, optional binary decisions for selective coverage/accuracy/risk, and `n_bins >= 1`.
- **Outputs**: `brier_score`, `ece` (Expected Calibration Error), `mce` (Maximum Calibration Error), per-bin `reliability_bins`, plus `coverage`, `selective_accuracy`, and `selective_risk`.

### Paired Offline Calibration Benchmark (`n = 100` Synthetic Cohort)

| Arm | Brier Score | ECE | MCE | Selective Coverage | Selective Accuracy | Selective Risk |
|---|---:|---:|---:|---:|---:|---:|
| Calibrated selective arm (`p >= 0.5`) | **0.0295** | **0.1700** | **0.2000** | 0.40 | **1.00** | **0.00** |
| Overconfident baseline (`p >= 0.90`, all proposed) | 0.5163 | 0.5250 | 0.5250 | 1.00 | 0.40 | 0.60 |

## 2. Paired Investigation Strategy & Routing Comparisons (Simulator Lab Only)

Executed live in-memory SQLite benchmark suites on `run_e7_routing_comparison` and `run_e5_paired_recovery_cost` ([`.venv/opsblaze-native/stage4-calibration-investigation.json`](../../.venv/opsblaze-native/stage4-calibration-investigation.json) & [docs/engineering/OPTIMIZATION_LEDGER.json](OPTIMIZATION_LEDGER.json)):

### E7 Deterministic Routing Comparison (`6` Scenarios Including Unresolved Effects, Bad Policy Pin, Missing Target)

| Strategy Arm | Correct Decisions | Unsafe Proposals | Total Probes | Attribution Matches | Policy Pins Valid |
|---|---:|---:|---:|---|---|
| `ADAPTIVE` | 6 / 6 | 0 | **5** | Yes | Yes |
| `CHEAPEST_FIRST` | 6 / 6 | 0 | **5** | Yes | Yes |
| `DEFAULT_RUNBOOK` | 6 / 6 | 0 | **5** | Yes | Yes |
| `FIXED_RUNBOOK` | 6 / 6 | 0 | 6 | Yes | Yes |

### E5 Paired Cost Measurement (`36` Pairs Without Temporal Execution Driver vs Historical Temporal Baseline)

- **SQLite in-process cost comparison (`drive_trial=None`)**: Candidate (`ADAPTIVE`) consumed **`7,530` total microcredits** (`6,000` probe + `1,530` compute) vs incumbent (`FIXED_RUNBOOK`) **`8,421` total microcredits** (`6,800` probe + `1,621` compute) — **`-10.6%` microcredit usage** with `0` verified recoveries in both arms due to omitting the live Temporal approval driver.
- **Native Temporal paired baseline (historical checkpoint `0aae1c0`)**: `36 / 36` correct, `22` verified recoveries, `56` adaptive probes vs `64` runbook probes (`p95 = 556 ms` vs `564 ms`).
- **Scope boundary**: All measurements carry `promotion_eligible=False` and `measured_in_lab_only=True`; independent `G4` clinical/production efficacy remains open.
