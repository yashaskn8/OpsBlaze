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


## Phase C Parametric & Non-Parametric Calibration (`7fa87df`)

Implemented `fit_temperature_scaling` / `apply_temperature_scaling`, `fit_platt_scaling` / `apply_platt_scaling`, `fit_isotonic_calibration` / `apply_isotonic_calibration` (PAVA with `bisect_left`), and regression `calibration_slope` / `calibration_intercept` inside [backend/evaluation/ml_quality.py](../../backend/evaluation/ml_quality.py).

### 1. Frozen `RCAEval` `re1-ob` 5-Fold Stratified Out-of-Fold CV (`n = 125`, `positive_rate = 0.928`, 5 bins)

| Calibrator | Brier Score | ECE | MCE | Calibration Slope | Calibration Intercept |
|---|---:|---:|---:|---:|---:|
| Raw heuristic confidence | `0.09990` | `0.18151` | `0.23316` | `0.49555` | `0.55808` |
| **Temperature scaling (OOF)** | `0.06487` | **`0.02803`** | `0.16417` | `0.58531` | `0.40124` |
| **Platt scaling (OOF)** | `0.06452` | **`0.01668`** | `0.13705` | `0.74431` | `0.23792` |
| **Isotonic PAVA (OOF)** | **`0.06004`** | **`0.02301`** | **`0.12500`** | **`0.80663`** | `0.17378` |

### 2. Held-Out Synthetic Miscalibrated Cohort (`n_train = 500`, `n_test = 500`, 10 bins)

| Calibrator | Brier Score | ECE | MCE | Calibration Slope | Calibration Intercept |
|---|---:|---:|---:|---:|---:|
| Raw (`test`) | `0.25088` | `0.21789` | `0.41124` | `0.43878` | `0.35406` |
| Temperature (`T=3.694`) | `0.19907` | `0.08164` | `0.20485` | `0.87625` | `0.12348` |
| **Platt (`a=0.2513, b=0.1922`)** | **`0.19545`** | **`0.05729`** | `0.15913` | **`0.94998`** | `0.04829` |
| **Isotonic PAVA (`test`)** | `0.19595` | `0.05776` | **`0.11176`** | `0.88425` | `0.09100` |

### 3. Selective Risk-Coverage Tradeoff (Platt OOF on `re1-ob`)
- `threshold = 0.50`: coverage `1.000`, selective accuracy `0.928`, selective risk `0.072` (`loss` risk `0.360`, `cpu/delay/disk/mem` risk `0.000`).
- `threshold = 0.70`: coverage `0.984`, selective accuracy `0.9350`, selective risk `0.0650`.
- `threshold = 0.85`: coverage `0.872`, selective accuracy **`0.9541`**, selective risk **`0.0459`** (`loss` coverage `0.680`, risk `0.2941`).
- `threshold = 0.90`: coverage `0.768`, selective accuracy **`0.9583`**, selective risk **`0.0417`** (`loss` risk `0.250`).
- `threshold = 0.93`: coverage `0.584`, selective accuracy **`0.9589`**, selective risk **`0.0411`**.
